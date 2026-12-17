"""通用工具：HTTP 会话、文件名净化、日志、ffmpeg 定位。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Iterable

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 微信内置浏览器 / 小程序 webview 常见 UA，部分站点按 UA 下发不同清晰度
UA_WECHAT = ("Mozilla/5.0 (Linux; Android 13; V2241A Build/TP1A.220624.014; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/122.0.6261.120 "
             "Mobile Safari/537.36 MicroMessenger/8.0.49.2600(0x28003133) WeChat/arm64 "
             "Weixin NetType/WIFI Language/zh_CN ABI/arm64")

DEFAULT_HEADERS = {
    "User-Agent": UA,
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "identity",
    "Connection": "close",
}

_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_WS = re.compile(r"\s+")


def sanitize(name: str, maxlen: int = 120) -> str:
    """把任意标题净化成合法 Windows 文件名。"""
    if not name:
        return "video"
    name = urllib.parse.unquote(name)
    name = _ILLEGAL.sub("_", name)
    name = _WS.sub(" ", name).strip(" .")
    name = name.strip("_ ")
    if not name:
        name = "video"
    if len(name) > maxlen:
        name = name[:maxlen].rstrip(" ._")
    return name or "video"


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024.0
    return f"{n:.1f}TB"


def _exists(path: str) -> bool:
    """文件存在判断，兼容符号链接（WinGet 的 shim 是 symlink）。

    悬空符号链接（目标已删除）返回 False，避免选中无法执行的路径。
    """
    if not path:
        return False
    try:
        if os.path.islink(path):
            return os.path.isfile(os.path.realpath(path))
        return os.path.isfile(path)
    except OSError:
        return False


def _resolve(path: str) -> str:
    """解析符号链接到真实路径，失败则原样返回。"""
    try:
        return os.path.realpath(path) if os.path.islink(path) else path
    except OSError:
        return path


def find_ffmpeg() -> str | None:
    """定位 ffmpeg：环境变量 -> PATH -> 常见安装位置 -> 程序同级目录。"""
    env = os.environ.get("FFMPEG_BIN")
    if _exists(env):
        return _resolve(env)
    exe = shutil.which("ffmpeg")
    if exe:
        return _resolve(exe)
    here = os.path.dirname(os.path.abspath(sys.argv[0]))
    cands = [
        os.path.join(here, "ffmpeg.exe"),
        os.path.join(here, "bin", "ffmpeg.exe"),
        os.path.join(here, "ffmpeg", "bin", "ffmpeg.exe"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe"),
        os.path.expandvars(r"%USERPROFILE%\scoop\shims\ffmpeg.exe"),
        os.path.expandvars(r"%USERPROFILE%\.dsh-wallpaper-engine\ffmpeg\ffmpeg.exe"),
        os.path.expandvars(r"%APPDATA%\Wand\ffmpeg\ffmpeg.exe"),
    ]
    for c in cands:
        if _exists(c):
            return _resolve(c)
    # 兜底 1：扫 WinGet 包目录
    try:
        base = os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages")
        if os.path.isdir(base):
            for name in os.listdir(base):
                if "ffmpeg" in name.lower():
                    for root, _dirs, files in os.walk(os.path.join(base, name)):
                        if "ffmpeg.exe" in files:
                            p = os.path.join(root, "ffmpeg.exe")
                            if _exists(p):
                                return p
    except OSError:
        pass
    # 兜底 2：常见应用自带的 ffmpeg（Electron 应用、录屏工具等）
    try:
        for base in (os.path.expandvars(r"%LOCALAPPDATA%"),
                     os.path.expandvars(r"%APPDATA%"),
                     os.path.expandvars(r"%USERPROFILE%")):
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                low = name.lower()
                if not any(k in low for k in ("ffmpeg", "wand", "wallpaper",
                                              "obs", "ffmpeg")):
                    continue
                for root, dirs, files in os.walk(os.path.join(base, name)):
                    dirs[:] = [d for d in dirs if d not in
                               ("node_modules", ".git", "Cache", "cache")]
                    if "ffmpeg.exe" in files:
                        p = os.path.join(root, "ffmpeg.exe")
                        if _exists(p):
                            return p
    except OSError:
        pass
    return None


def find_ffprobe() -> str | None:
    exe = shutil.which("ffprobe")
    if exe:
        return _resolve(exe)
    ff = find_ffmpeg()
    if ff:
        p = os.path.join(os.path.dirname(ff), "ffprobe.exe")
        if _exists(p):
            return _resolve(p)
    for c in (os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffprobe.exe"),
              r"C:\ffmpeg\bin\ffprobe.exe",
              r"C:\Program Files\ffmpeg\bin\ffprobe.exe",
              os.path.expandvars(r"%USERPROFILE%\.dsh-wallpaper-engine\ffmpeg\ffprobe.exe"),
              os.path.expandvars(r"%USERPROFILE%\scoop\shims\ffprobe.exe")):
        if _exists(c):
            return _resolve(c)
    # 兜底：常见应用自带的 ffprobe
    try:
        for base in (os.path.expandvars(r"%LOCALAPPDATA%"),
                     os.path.expandvars(r"%APPDATA%")):
            if not os.path.isdir(base):
                continue
            for name in os.listdir(base):
                low = name.lower()
                if not any(k in low for k in ("ffmpeg", "wand", "wallpaper", "obs")):
                    continue
                for root, dirs, files in os.walk(os.path.join(base, name)):
                    dirs[:] = [d for d in dirs if d not in
                               ("node_modules", ".git", "Cache", "cache")]
                    if "ffprobe.exe" in files:
                        p = os.path.join(root, "ffprobe.exe")
                        if _exists(p):
                            return p
    except OSError:
        pass
    return None


def run_hidden(cmd: list[str], timeout: int | None = None,
               capture: bool = True) -> subprocess.CompletedProcess:
    """非交互执行子进程，Windows 下不弹黑框。"""
    kw: dict = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kw["startupinfo"] = si
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
        timeout=timeout,
        **kw,
    )


class Logger:
    """线程安全的日志收集器，供 GUI 与 CLI 共用。"""

    def __init__(self, sink=None):
        self._sink = sink
        self._lock = threading.Lock()
        self.lines: list[str] = []

    def __call__(self, msg: str, level: str = "INFO"):
        line = f"[{time.strftime('%H:%M:%S')}] {level:<5} {msg}"
        with self._lock:
            self.lines.append(line)
        if self._sink:
            try:
                self._sink(line)
            except Exception:
                pass

    def info(self, m): self(m, "INFO")
    def warn(self, m): self(m, "WARN")
    def err(self, m): self(m, "ERROR")
    def ok(self, m): self(m, "OK")


def _ssl_context(insecure: bool = False):
    """构造 SSL 上下文；insecure=True 时跳过证书校验（自签/内网/嗅探场景）。"""
    import ssl
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


def build_opener(referer: str | None = None, cookie: str | None = None,
                 ua: str | None = None,
                 insecure: bool = False) -> urllib.request.OpenerDirector:
    """构造带自定义头的 opener（支持 https 与重定向）。"""
    headers = dict(DEFAULT_HEADERS)
    if ua:
        headers["User-Agent"] = ua
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie
    handlers = [
        urllib.request.HTTPCookieProcessor(),
        urllib.request.HTTPSHandler(context=_ssl_context(insecure)),
    ]
    if insecure:
        # 嗅探/内网场景：绕过系统代理，直连目标，避免 localhost/内网地址被代理劫持
        handlers.insert(0, urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = list(headers.items())
    return opener


def http_get(url: str, referer: str | None = None, cookie: str | None = None,
             ua: str | None = None, timeout: int = 20,
             max_bytes: int | None = None,
             insecure: bool = False) -> tuple[bytes, dict]:
    """GET 一个 URL，返回 (body, headers)。"""
    opener = build_opener(referer=referer, cookie=cookie, ua=ua,
                          insecure=insecure)
    req = urllib.request.Request(url)
    if referer:
        req.add_header("Referer", referer)
    if cookie:
        req.add_header("Cookie", cookie)
    if ua:
        req.add_header("User-Agent", ua)
    with opener.open(req, timeout=timeout) as resp:
        if max_bytes:
            data = resp.read(max_bytes)
        else:
            data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        return data, hdrs


def http_head(url: str, referer: str | None = None, timeout: int = 15,
              ua: str | None = None, cookie: str | None = None,
              insecure: bool = False) -> dict:
    """HEAD 探测，失败返回空 dict。"""
    try:
        opener = build_opener(referer=referer, cookie=cookie, ua=ua,
                              insecure=insecure)
        req = urllib.request.Request(url, method="HEAD")
        if referer:
            req.add_header("Referer", referer)
        if cookie:
            req.add_header("Cookie", cookie)
        if ua:
            req.add_header("User-Agent", ua)
        with opener.open(req, timeout=timeout) as resp:
            return {k.lower(): v for k, v in resp.headers.items()}
    except Exception:
        return {}


def guess_ext(url: str, content_type: str = "") -> str:
    """从 URL 或 Content-Type 推断扩展名。"""
    ct = (content_type or "").lower()
    if "mpegurl" in ct or url.lower().split("?")[0].endswith(".m3u8"):
        return ".m3u8"
    if "mp4" in ct:
        return ".mp4"
    if "webm" in ct:
        return ".webm"
    if "flv" in ct:
        return ".flv"
    if "quicktime" in ct:
        return ".mov"
    path = urllib.parse.urlparse(url).path
    ext = os.path.splitext(path)[1].lower()
    if ext in (".mp4", ".m4v", ".mov", ".webm", ".flv", ".mkv", ".ts", ".avi", ".3gp"):
        return ext
    return ".mp4"


def unique_path(path: str) -> str:
    """若文件已存在则追加 _1 _2 ..."""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while True:
        p = f"{base}_{i}{ext}"
        if not os.path.exists(p):
            return p
        i += 1


def is_url(s: str) -> bool:
    return bool(re.match(r"^https?://", (s or "").strip(), re.I))
