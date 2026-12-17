"""嗅探会话管理：把代理发现的媒体自动入队下载转 MP4。

Sniffer 只负责「发现」，这里负责「发现 → 去重 → 自动下载 → 转码」，
并把结果通过回调抛给 GUI / CLI。
"""
from __future__ import annotations

import os
import queue
import threading
import time
import urllib.parse

from .downloader import Progress, fetch_media
from .extract import MediaItem
from .proxy import Sniffed, Sniffer
from .util import Logger, sanitize, unique_path

# 这些域名是广告/统计，直接忽略
_BLOCK_HOSTS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net",
    "facebook.com", "sentry.io", "umeng.com", "cnzz.com", "baidu.com",
    "gtimg.com", "qpic.cn", "mmbiz.qpic.cn",
)

# 太小的「视频」多半是广告或占位
MIN_SIZE = 8 * 1024


class SniffSession:
    """一次嗅探会话：代理 + 自动下载队列。"""

    def __init__(self, out_dir: str, port: int = 8888,
                 auto_download: bool = True,
                 log: Logger | None = None,
                 on_media=None, on_done=None, on_progress=None):
        self.out_dir = out_dir
        self.port = port
        self.auto_download = auto_download
        self.log = log or Logger()
        self.on_media = on_media
        self.on_done = on_done
        self.on_progress = on_progress

        self._q: queue.Queue[Sniffed] = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._seen: set[str] = set()
        self._lock = threading.Lock()
        self.results: list[str] = []
        self.failed: list[tuple[str, str]] = []

        self.sniffer = Sniffer(port=port, on_media=self._on_media,
                               log=self._log_sink)

    # ---- 日志 ----
    def _log_sink(self, msg: str, level: str = "INFO"):
        getattr(self.log, level.lower(), self.log.info)(msg)

    # ---- 启停 ----
    def start(self) -> tuple[bool, str]:
        os.makedirs(self.out_dir, exist_ok=True)
        ok, msg = self.sniffer.start()
        if not ok:
            return False, msg
        self._stop.clear()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()
        return True, msg

    def stop(self):
        self._stop.set()
        self.sniffer.stop()
        try:
            self._q.put_nowait(None)  # type: ignore[arg-type]
        except Exception:
            pass
        self._worker = None

    @property
    def running(self) -> bool:
        return self.sniffer.running

    # ---- 媒体回调 ----
    def _on_media(self, item: Sniffed):
        host = (item.host or "").lower()
        if any(host.endswith(h) for h in _BLOCK_HOSTS):
            return
        if item.size and item.size < MIN_SIZE:
            return
        # 只处理视频类，忽略音频
        ct = (item.content_type or "").lower()
        if ct.startswith("audio/") and item.kind == "video":
            return
        with self._lock:
            if item.key() in self._seen:
                return
            self._seen.add(item.key())
        if self.on_media:
            try:
                self.on_media(item)
            except Exception:
                pass
        if self.auto_download:
            self._q.put(item)

    # ---- 下载线程 ----
    def _run(self):
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            self._download(item)

    def _download(self, item: Sniffed):
        name = self._name_for(item)
        mi = MediaItem(url=item.url, kind=item.kind, source="sniff",
                       title=name, referer=item.referer or item.page_url)
        prog = None
        if self.on_progress:
            prog = Progress(lambda d, t, s: self.on_progress(d, t, s))
        try:
            self.log.info(f"开始下载嗅探到的媒体: {item.url[:100]}")
            path = fetch_media(mi, self.out_dir, self.log, progress=prog,
                               name=name, insecure=True)
            with self._lock:
                self.results.append(path)
            self.log.ok(f"已保存: {path}")
            if self.on_done:
                try:
                    self.on_done(True, path, item)
                except Exception:
                    pass
        except Exception as e:
            with self._lock:
                self.failed.append((item.url, str(e)))
            self.log.err(f"下载失败 {item.url[:80]}: {e}")
            if self.on_done:
                try:
                    self.on_done(False, str(e), item)
                except Exception:
                    pass

    @staticmethod
    def _name_for(item: Sniffed) -> str:
        path = urllib.parse.urlparse(item.url).path
        base = os.path.basename(path)
        base = urllib.parse.unquote(base)
        stem = os.path.splitext(base)[0]
        if not stem or len(stem) < 3:
            stem = f"sniff_{time.strftime('%H%M%S')}"
        return sanitize(stem)

    # ---- 查询 ----
    def snapshot(self) -> list[Sniffed]:
        return self.sniffer.snapshot()

    def clear(self):
        self.sniffer.clear()
        with self._lock:
            self._seen.clear()
            self.results.clear()
            self.failed.clear()


def proxy_hint(port: int = 8888) -> str:
    """给用户的代理设置提示。"""
    return (f"把设备/微信的 HTTP 代理设为 127.0.0.1:{port}，"
            f"并安装根证书后开始播放视频")
