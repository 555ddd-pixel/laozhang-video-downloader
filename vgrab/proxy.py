"""本地 MITM 代理：嗅探 HTTP/HTTPS 流量里的视频地址。

工作方式：
  1. 起一个本地 HTTP 代理（默认 127.0.0.1:8888）。
  2. 客户端（微信/浏览器）把代理指向它。
  3. 对 CONNECT 请求做 TLS 中间人：用自签 CA 动态签发目标域名证书，
     解密后按普通 HTTP 转发，同时解析响应头与响应体。
  4. 命中媒体特征（Content-Type / URL 后缀 / m3u8 内容）就回调上报。

只做「发现 URL」，下载与转码交给 fetcher/downloader。
"""
from __future__ import annotations

import http.client
import os
import re
import socket
import socketserver
import ssl
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable

from . import certs

MEDIA_CT = (
    "video/", "audio/", "mpegurl", "octet-stream", "mp2t",
    "x-flv", "dash+xml", "vnd.apple.mpegurl",
)
MEDIA_EXT = (".mp4", ".m4v", ".mov", ".webm", ".flv", ".mkv", ".ts",
             ".avi", ".3gp", ".m3u8", ".mpd", ".f4v", ".m4s")

# 这些域名/路径不是视频，避免误报
_SKIP_EXT = (".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".webp",
             ".svg", ".ico", ".woff", ".woff2", ".ttf", ".map", ".json",
             ".html", ".htm", ".xml", ".txt")

_RE_M3U8_URL = re.compile(
    r'(?:https?:)?//[^\s"\'<>\\]+?\.m3u8(?:\?[^\s"\'<>\\]*)?', re.I)
_RE_MEDIA_URL = re.compile(
    r'(?:https?:)?//[^\s"\'<>\\]+?(?:' +
    "|".join(re.escape(e) for e in MEDIA_EXT) +
    r')(?:\?[^\s"\'<>\\]*)?', re.I)


@dataclass
class Sniffed:
    """一条嗅探到的媒体记录。"""
    url: str
    kind: str = "video"          # video | hls | dash
    content_type: str = ""
    size: int = 0
    referer: str = ""
    page_url: str = ""
    title: str = ""
    host: str = ""
    ts: float = field(default_factory=time.time)
    source: str = "proxy"        # proxy | body | m3u8

    def key(self) -> str:
        return self.url.split("#")[0]


def _is_media_ct(ct: str) -> bool:
    ct = (ct or "").lower()
    return any(k in ct for k in MEDIA_CT)


def _is_media_url(url: str) -> bool:
    low = url.lower().split("?")[0]
    if any(low.endswith(e) for e in _SKIP_EXT):
        return False
    if any(low.endswith(e) for e in MEDIA_EXT):
        return True
    return "m3u8" in url.lower()


def _classify(url: str, ct: str = "") -> str:
    low = url.lower().split("?")[0]
    ct = (ct or "").lower()
    if low.endswith(".m3u8") or "mpegurl" in ct or "m3u8" in url.lower():
        return "hls"
    if low.endswith(".mpd") or "dash+xml" in ct:
        return "dash"
    return "video"


class _ProxyHandler(socketserver.StreamRequestHandler):
    """处理单个客户端连接。"""

    timeout = 60

    # ---- 入口 ----
    def handle(self):
        try:
            line = self.rfile.readline(65536)
            if not line:
                return
            try:
                text = line.decode("latin-1").strip()
            except Exception:
                return
            parts = text.split()
            if len(parts) < 3:
                return
            method, target, version = parts[0], parts[1], parts[2]
            headers = self._read_headers()

            if method.upper() == "CONNECT":
                self._do_connect(target, headers)
            else:
                self._do_http(method, target, headers)
        except (ConnectionResetError, BrokenPipeError, socket.timeout,
                TimeoutError, OSError):
            pass
        except Exception as e:
            self.server.log(f"代理处理异常: {e}", "WARN")

    # ---- 头部读取 ----
    def _read_headers(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        while True:
            line = self.rfile.readline(65536)
            if not line or line in (b"\r\n", b"\n"):
                break
            try:
                s = line.decode("latin-1").rstrip("\r\n")
            except Exception:
                continue
            if ":" in s:
                k, v = s.split(":", 1)
                out.append((k.strip(), v.strip()))
        return out

    @staticmethod
    def _hget(headers, name: str, default: str = "") -> str:
        low = name.lower()
        for k, v in headers:
            if k.lower() == low:
                return v
        return default

    # ---- HTTPS 中间人 ----
    def _do_connect(self, target: str, headers):
        host, _, port_s = target.partition(":")
        port = int(port_s or 443)
        self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        self.wfile.flush()

        try:
            ctx = certs.server_ssl_context(host)
        except Exception as e:
            self.server.log(f"签发证书失败 {host}: {e}", "WARN")
            return

        try:
            tls = ctx.wrap_socket(self.connection, server_side=True)
        except Exception as e:
            self.server.log(f"TLS 握手失败 {host}: {e}", "WARN")
            return

        try:
            self._serve_tls(tls, host, port)
        finally:
            try:
                tls.close()
            except Exception:
                pass

    def _serve_tls(self, tls: ssl.SSLSocket, host: str, port: int):
        """在已解密的 TLS 连接上循环处理 HTTP 请求。"""
        rfile = tls.makefile("rb")
        wfile = tls.makefile("wb")
        try:
            while True:
                line = rfile.readline(65536)
                if not line:
                    break
                try:
                    text = line.decode("latin-1").strip()
                except Exception:
                    break
                parts = text.split()
                if len(parts) < 3:
                    break
                method, target, version = parts[0], parts[1], parts[2]
                headers = []
                while True:
                    hl = rfile.readline(65536)
                    if not hl or hl in (b"\r\n", b"\n"):
                        break
                    try:
                        s = hl.decode("latin-1").rstrip("\r\n")
                    except Exception:
                        continue
                    if ":" in s:
                        k, v = s.split(":", 1)
                        headers.append((k.strip(), v.strip()))

                body = self._read_body(rfile, headers)
                self._forward(method, target, headers, body, host, port,
                              wfile, scheme="https")
                if self._hget(headers, "connection").lower() == "close":
                    break
        except (ConnectionResetError, BrokenPipeError, socket.timeout,
                TimeoutError, OSError, ssl.SSLError):
            pass
        finally:
            try:
                rfile.close()
                wfile.close()
            except Exception:
                pass

    # ---- 普通 HTTP 代理 ----
    def _do_http(self, method: str, target: str, headers):
        u = urllib.parse.urlparse(target)
        host = u.hostname or ""
        port = u.port or (443 if u.scheme == "https" else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        body = self._read_body(self.rfile, headers)
        self._forward(method, path, headers, body, host, port, self.wfile,
                      scheme=u.scheme or "http")

    # ---- 请求体 ----
    def _read_body(self, rfile, headers) -> bytes:
        te = self._hget(headers, "transfer-encoding").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = rfile.readline(65536)
                if not line:
                    break
                try:
                    n = int(line.strip().split(b";")[0], 16)
                except Exception:
                    break
                if n == 0:
                    rfile.readline(65536)
                    break
                chunks.append(rfile.read(n))
                rfile.readline(65536)
            return b"".join(chunks)
        try:
            n = int(self._hget(headers, "content-length") or 0)
        except ValueError:
            n = 0
        return rfile.read(n) if n > 0 else b""

    # ---- 转发 + 嗅探 ----
    def _forward(self, method: str, path: str, headers, body: bytes,
                 host: str, port: int, wfile, scheme: str = "http"):
        full_url = f"{scheme}://{host}{path}"
        if port not in (80, 443):
            full_url = f"{scheme}://{host}:{port}{path}"

        # 过滤逐跳头
        drop = {"proxy-connection", "proxy-authorization", "connection",
                "keep-alive", "transfer-encoding", "upgrade"}
        out_headers = [(k, v) for k, v in headers if k.lower() not in drop]
        if not any(k.lower() == "host" for k, _ in out_headers):
            out_headers.append(("Host", host if port in (80, 443)
                                else f"{host}:{port}"))
        out_headers.append(("Connection", "close"))

        conn = None
        try:
            if scheme == "https":
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                conn = http.client.HTTPSConnection(host, port, timeout=30,
                                                   context=ctx)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=30)
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in out_headers:
                conn.putheader(k, v)
            if body:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders()
            if body:
                conn.send(body)
            resp = conn.getresponse()
        except Exception as e:
            self.server.log(f"转发失败 {full_url[:100]}: {e}", "WARN")
            try:
                wfile.write(b"HTTP/1.1 502 Bad Gateway\r\n"
                            b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                wfile.flush()
            except Exception:
                pass
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass
            return

        try:
            ct = resp.getheader("Content-Type") or ""
            clen = resp.getheader("Content-Length") or ""
            try:
                size = int(clen)
            except ValueError:
                size = 0

            # ---- 嗅探判定 ----
            self._sniff(full_url, ct, size, headers, host)

            # ---- 回写响应 ----
            status = resp.status
            reason = resp.reason or ""
            wfile.write(f"HTTP/1.1 {status} {reason}\r\n".encode("latin-1"))
            for k, v in resp.getheaders():
                if k.lower() in ("transfer-encoding", "connection",
                                 "content-length"):
                    continue
                wfile.write(f"{k}: {v}\r\n".encode("latin-1", "replace"))
            wfile.write(b"Connection: close\r\n\r\n")

            # 媒体类响应边转发边嗅探；其余直接透传
            if _is_media_ct(ct) or _is_media_url(full_url):
                total = 0
                while True:
                    buf = resp.read(65536)
                    if not buf:
                        break
                    total += len(buf)
                    wfile.write(buf)
                wfile.flush()
                if total and not size:
                    self.server.log(f"媒体流 {full_url[:90]} "
                                    f"({total} 字节)", "INFO")
            else:
                data = resp.read()
                # 页面/JSON 里可能藏着视频地址
                if data and len(data) < 4 * 1024 * 1024 and \
                        any(k in ct.lower() for k in
                            ("html", "json", "javascript", "text/plain",
                             "xml", "")):
                    self._sniff_body(full_url, data, headers)
                wfile.write(data)
                wfile.flush()
        except (ConnectionResetError, BrokenPipeError, socket.timeout,
                TimeoutError, OSError):
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ---- 嗅探：响应头 ----
    def _sniff(self, url: str, ct: str, size: int, req_headers, host: str):
        if not (_is_media_ct(ct) or _is_media_url(url)):
            return
        if any(url.lower().split("?")[0].endswith(e) for e in _SKIP_EXT):
            return
        referer = self._hget(req_headers, "referer")
        self.server.report(Sniffed(
            url=url, kind=_classify(url, ct), content_type=ct, size=size,
            referer=referer, host=host, source="proxy"))

    # ---- 嗅探：响应体里的地址 ----
    def _sniff_body(self, page_url: str, data: bytes, req_headers):
        try:
            text = data.decode("utf-8", errors="replace")
        except Exception:
            return
        referer = self._hget(req_headers, "referer")
        found: list[str] = []
        for m in _RE_M3U8_URL.finditer(text):
            found.append(m.group(0))
        for m in _RE_MEDIA_URL.finditer(text):
            found.append(m.group(0))
        if not found:
            return
        seen = set()
        for raw in found[:60]:
            u = raw.strip().strip('"\'')
            if u.startswith("//"):
                u = "https:" + u
            elif not u.lower().startswith("http"):
                u = urllib.parse.urljoin(page_url, u)
            if u in seen:
                continue
            seen.add(u)
            if any(u.lower().split("?")[0].endswith(e) for e in _SKIP_EXT):
                continue
            self.server.report(Sniffed(
                url=u, kind=_classify(u), referer=page_url or referer,
                page_url=page_url, host=urllib.parse.urlparse(u).hostname or "",
                source="body"))


class SniffServer(socketserver.ThreadingTCPServer):
    """多线程代理服务器。"""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, on_media: Callable[[Sniffed], None],
                 log: Callable[[str, str], None] | None = None):
        self.on_media = on_media
        self._log = log or (lambda m, l="INFO": None)
        self._seen: set[str] = set()
        self._lock = threading.Lock()
        super().__init__(addr, _ProxyHandler)

    def log(self, msg: str, level: str = "INFO"):
        try:
            self._log(msg, level)
        except Exception:
            pass

    def report(self, item: Sniffed):
        k = item.key()
        with self._lock:
            if k in self._seen:
                return
            self._seen.add(k)
        try:
            self.on_media(item)
        except Exception as e:
            self.log(f"上报回调异常: {e}", "WARN")


class Sniffer:
    """嗅探会话：启停代理、收集结果。"""

    def __init__(self, port: int = 8888, host: str = "127.0.0.1",
                 on_media: Callable[[Sniffed], None] | None = None,
                 log: Callable[[str, str], None] | None = None):
        self.host = host
        self.port = port
        self.on_media = on_media
        self.log = log or (lambda m, l="INFO": None)
        self._server: SniffServer | None = None
        self._thread: threading.Thread | None = None
        self.items: list[Sniffed] = []
        self._lock = threading.Lock()

    # ---- 生命周期 ----
    def start(self) -> tuple[bool, str]:
        if self._server is not None:
            return True, f"已在运行 {self.host}:{self.port}"
        try:
            certs.ensure_ca()
        except Exception as e:
            return False, f"生成根证书失败: {e}"
        try:
            self._server = SniffServer(
                (self.host, self.port), self._handle, self.log)
        except OSError as e:
            return False, f"端口 {self.port} 无法监听: {e}"
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.3},
                                        daemon=True)
        self._thread.start()
        self.log(f"嗅探代理已启动: {self.host}:{self.port}", "OK")
        return True, f"{self.host}:{self.port}"

    def stop(self):
        srv = self._server
        self._server = None
        if srv:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self._thread = None
        self.log("嗅探代理已停止", "INFO")

    @property
    def running(self) -> bool:
        return self._server is not None

    # ---- 结果 ----
    def _handle(self, item: Sniffed):
        with self._lock:
            self.items.append(item)
        self.log(f"嗅探到媒体 [{item.kind}] {item.url[:110]}", "OK")
        if self.on_media:
            try:
                self.on_media(item)
            except Exception:
                pass

    def snapshot(self) -> list[Sniffed]:
        with self._lock:
            return list(self.items)

    def clear(self):
        with self._lock:
            self.items.clear()
        if self._server:
            with self._server._lock:
                self._server._seen.clear()
