"""本地 HTTP 服务端到端测试：验证网页解析 + HLS 分片下载合并 + 转 MP4。

不依赖外网：用 ffmpeg 生成测试视频，切成 TS 分片，起本地 HTTP 服务，
再用 vgrab 的 grab() 走完整流程。
"""
import http.server
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from vgrab.fetcher import grab, probe_only
from vgrab.util import Logger, find_ffmpeg, human_size

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def make_hls(root: str):
    """用 ffmpeg 生成一个 4 秒的 HLS 流（含 master playlist）。"""
    ff = find_ffmpeg()
    hls_dir = os.path.join(root, "hls")
    os.makedirs(hls_dir, exist_ok=True)
    out = os.path.join(hls_dir, "index.m3u8")
    r = subprocess.run(
        [ff, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=4:size=320x240:rate=15",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
         "-c:v", "libx264", "-preset", "ultrafast", "-g", "15",
         "-c:a", "aac", "-b:a", "64k",
         "-f", "hls", "-hls_time", "2", "-hls_playlist_type", "vod",
         "-hls_segment_filename", os.path.join(hls_dir, "seg%03d.ts"),
         out],
        capture_output=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode()[:300])
    return hls_dir


def make_mp4(root: str):
    ff = find_ffmpeg()
    p = os.path.join(root, "clip.mp4")
    r = subprocess.run(
        [ff, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=15",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
         "-movflags", "+faststart", p],
        capture_output=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode()[:300])
    return p


def make_page(root: str):
    """写一个包含 video 标签和 JSON 字段的测试页面。"""
    page = os.path.join(root, "page.html")
    with open(page, "w", encoding="utf-8") as f:
        f.write("""<!DOCTYPE html><html><head><title>本地测试视频</title>
<meta property="og:video" content="/clip.mp4">
</head><body>
<video src="/clip.mp4" controls></video>
<script>
var data = {"videoUrl":"/clip.mp4","playUrl":"/hls/index.m3u8"};
</script>
</body></html>""")
    return page


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_HEAD(self):
        super().do_HEAD()


def serve(root: str):
    os.chdir(root)
    handler = lambda *a, **kw: Handler(*a, directory=root, **kw)
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    httpd.allow_reuse_address = True
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def main():
    print(f"老张的视频下载器 本地端到端测试 — Python {sys.version.split()[0]}")
    if not find_ffmpeg():
        print("  [SKIP] 未找到 ffmpeg，跳过")
        return 1

    root = tempfile.mkdtemp(prefix="vgrab_e2e_")
    out_dir = os.path.join(root, "out")
    os.makedirs(out_dir, exist_ok=True)
    try:
        print("\n=== 准备测试素材 ===")
        make_hls(root)
        make_mp4(root)
        make_page(root)
        print("  HLS 分片:", [f for f in os.listdir(os.path.join(root, "hls"))][:6])

        httpd, port = serve(root)
        base = f"http://127.0.0.1:{port}"
        print(f"  本地服务: {base}")

        # --- 1. 探测网页 ---
        print("\n=== 1. 网页视频源探测 ===")
        log = Logger(lambda l: None)
        items = probe_only(base + "/page.html", log=log)
        check("发现候选源", len(items) >= 2, f"{len(items)} 个")
        kinds = {i.kind for i in items}
        check("识别出 hls 类型", "hls" in kinds, str(kinds))
        check("识别出 video 类型", "video" in kinds, str(kinds))

        # --- 2. 网页 -> 下载转 MP4 ---
        print("\n=== 2. 网页一键抓取 ===")
        log2 = Logger(lambda l: None)
        r = grab(base + "/page.html", out_dir, log=log2, name="from_page")
        check("抓取成功", r.ok, r.message)
        if r.ok:
            check("输出为 mp4", r.path.endswith(".mp4"), r.path)
            check("文件非空", os.path.getsize(r.path) > 1000,
                  human_size(os.path.getsize(r.path)))

        # --- 3. HLS 直链 -> 分片下载合并转 MP4 ---
        print("\n=== 3. HLS 分片下载合并 ===")
        log3 = Logger(lambda l: None)
        r2 = grab(base + "/hls/index.m3u8", out_dir, log=log3, name="from_hls")
        check("HLS 抓取成功", r2.ok, r2.message)
        if r2.ok:
            check("HLS 输出为 mp4", r2.path.endswith(".mp4"), r2.path)
            check("HLS 文件非空", os.path.getsize(r2.path) > 1000,
                  human_size(os.path.getsize(r2.path)))
            from vgrab.downloader import probe_duration
            dur = probe_duration(r2.path)
            check("HLS 时长约 4 秒", 3.0 < dur < 5.5, f"{dur:.2f}s")

        # --- 4. 直链 mp4 ---
        print("\n=== 4. 直链 MP4 ===")
        log4 = Logger(lambda l: None)
        r3 = grab(base + "/clip.mp4", out_dir, log=log4, name="from_direct")
        check("直链抓取成功", r3.ok, r3.message)
        if r3.ok:
            check("直链输出非空", os.path.getsize(r3.path) > 1000,
                  human_size(os.path.getsize(r3.path)))

        httpd.shutdown()
    finally:
        shutil.rmtree(root, ignore_errors=True)

    ok = sum(1 for _, c in results if c)
    total = len(results)
    print(f"\n=== 结果: {ok}/{total} 通过 ===")
    for n, c in results:
        if not c:
            print("  失败:", n)
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
