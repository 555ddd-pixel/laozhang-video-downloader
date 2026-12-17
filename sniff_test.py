"""嗅探模块端到端测试：本地 HTTPS 站点 -> 代理 -> 自动下载转 MP4。

不依赖外网。用 ffmpeg 生成测试视频，起本地 HTTPS 服务，
客户端走代理访问，验证：
  1. 根 CA 生成与证书签发
  2. HTTPS 中间人解密
  3. 媒体 URL 嗅探（响应头 + 响应体）
  4. 自动下载并转成 MP4
"""
from __future__ import annotations

import http.server
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from vgrab import certs  # noqa: E402
from vgrab.sniffer import SniffSession  # noqa: E402
from vgrab.util import Logger, find_ffmpeg, run_hidden  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_video(path: str, seconds: int = 3) -> bool:
    ff = find_ffmpeg()
    if not ff:
        return False
    r = run_hidden([
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=15:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", path,
    ], timeout=120)
    return r.returncode == 0 and os.path.isfile(path)


def make_https_cert(host: str, crt: str, key: str):
    """用自签 CA 给本地站点签证书（复用 certs 模块）。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    import datetime as dt

    ca_crt, ca_key = certs.ensure_ca()
    with open(ca_crt, "rb") as f:
        ca = x509.load_pem_x509_certificate(f.read())
    with open(ca_key, "rb") as f:
        cak = serialization.load_pem_private_key(f.read(), password=None)

    pk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
        .issuer_name(ca.subject)
        .public_key(pk.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]),
                       critical=False)
        .sign(cak, hashes.SHA256())
    )
    with open(crt, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key, "wb") as f:
        f.write(pk.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption()))


def main():
    print("=== 老张的视频下载器 嗅探模块端到端测试 ===")
    tmp = tempfile.mkdtemp(prefix="vgrab_sniff_")
    out_dir = os.path.join(tmp, "out")
    os.makedirs(out_dir, exist_ok=True)

    # 1) 根 CA
    print("\n[1] 根 CA 生成")
    ca_crt, ca_key = certs.ensure_ca()
    check("CA 证书存在", os.path.isfile(ca_crt))
    check("CA 私钥存在", os.path.isfile(ca_key))
    fp = certs.ca_fingerprint()
    check("CA 指纹可读", len(fp) > 20, fp[:20])

    # 2) 动态签发
    print("\n[2] 按域名签发证书")
    lc, lk = certs.leaf_for("localhost")
    check("leaf 证书生成", os.path.isfile(lc) and os.path.isfile(lk))
    ctx = certs.server_ssl_context("localhost")
    check("SSLContext 可用", ctx is not None)

    # 3) 准备测试视频
    print("\n[3] 生成测试视频")
    video = os.path.join(tmp, "sample.mp4")
    ok = make_video(video, 3)
    check("ffmpeg 生成测试视频", ok)
    if not ok:
        print("  无法生成测试视频，跳过后续")
        return 1
    vsize = os.path.getsize(video)
    check("测试视频非空", vsize > 1000, f"{vsize}B")

    # 4) 本地 HTTPS 站点
    print("\n[4] 启动本地 HTTPS 站点")
    site_dir = os.path.join(tmp, "site")
    os.makedirs(site_dir, exist_ok=True)
    shutil.copy(video, os.path.join(site_dir, "movie.mp4"))
    site_port = free_port()
    with open(os.path.join(site_dir, "page.html"), "w", encoding="utf-8") as f:
        f.write("""<!doctype html><html><head><title>测试页</title></head>
<body><h1>测试</h1>
<video src="/movie.mp4" controls></video>
<script>var cfg={"videoUrl":"https://localhost:%d/movie.mp4"};</script>
</body></html>""" % site_port)

    cert_file, key_file = certs.leaf_for("localhost")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=site_dir, **kw)

        def log_message(self, *a):
            pass

    class DualStackServer(http.server.ThreadingHTTPServer):
        address_family = socket.AF_INET6
        allow_reuse_address = True

        def server_bind(self):
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            super().server_bind()

    httpd = DualStackServer(("::", site_port), Handler)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(cert_file, key_file)
    httpd.socket = sctx.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    check("HTTPS 站点已启动", True, f"port {site_port}")

    # 5) 启动嗅探代理
    print("\n[5] 启动嗅探代理")
    proxy_port = free_port()
    found: list = []
    done: list = []
    log = Logger(lambda line: None)

    def on_media(item):
        found.append(item)

    def on_done(ok, path, item):
        done.append((ok, path))

    sess = SniffSession(out_dir, port=proxy_port, auto_download=True,
                        log=log, on_media=on_media, on_done=on_done)
    ok, msg = sess.start()
    check("代理启动成功", ok, msg)
    if not ok:
        return 1

    # 6) 客户端走代理访问 HTTPS 页面
    print("\n[6] 客户端经代理访问 HTTPS 页面")
    proxy_url = f"http://127.0.0.1:{proxy_port}"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
        urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
    )
    page_url = f"https://localhost:{site_port}/page.html"
    try:
        with opener.open(page_url, timeout=20) as r:
            body = r.read()
        check("经代理取到页面", b"<video" in body, f"{len(body)}B")
    except Exception as e:
        check("经代理取到页面", False, str(e))

    # 7) 直接请求视频（触发媒体响应头嗅探）
    print("\n[7] 经代理请求视频直链")
    try:
        with opener.open(f"https://localhost:{site_port}/movie.mp4",
                         timeout=30) as r:
            data = r.read()
        check("经代理取到视频", len(data) == vsize, f"{len(data)}B")
    except Exception as e:
        check("经代理取到视频", False, str(e))

    # 8) 等待自动下载完成
    print("\n[8] 等待自动下载转码")
    deadline = time.time() + 90
    while time.time() < deadline:
        if done:
            break
        time.sleep(0.5)
    check("嗅探到媒体", len(found) > 0, f"{len(found)} 条")
    print("  嗅探到的 URL:", [(f.url, f.kind) for f in found])
    print("  下载结果:", done)
    check("自动下载完成", len(done) > 0, f"{len(done)} 条")
    if done:
        okd, path = done[0]
        check("下载成功", okd, path)
        check("输出文件存在", os.path.isfile(path), path)
        if os.path.isfile(path):
            check("输出为 MP4", path.lower().endswith(".mp4"))
            check("输出非空", os.path.getsize(path) > 1000,
                  f"{os.path.getsize(path)}B")

    sess.stop()
    httpd.shutdown()

    print(f"\n=== 结果: {PASS} 通过, {FAIL} 失败 ===")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
