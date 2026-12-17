"""下载与转码引擎：直链下载、HLS 分片下载合并、ffmpeg 转 MP4。"""
from __future__ import annotations

import concurrent.futures as cf
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from .extract import MediaItem, parse_m3u8_master, pick_best_variant
from .util import (DEFAULT_HEADERS, Logger, UA, build_opener, find_ffmpeg,
                   guess_ext, http_get, human_size, run_hidden, sanitize,
                   unique_path)

CHUNK = 256 * 1024


class Progress:
    """进度回调封装，线程安全。"""

    def __init__(self, cb: Callable[[int, int, str], None] | None = None):
        self.cb = cb
        self._lock = threading.Lock()
        self.done = 0
        self.total = 0
        self.stage = ""

    def set_total(self, total: int, stage: str = ""):
        with self._lock:
            self.total = total
            if stage:
                self.stage = stage
        self._emit()

    def add(self, n: int):
        with self._lock:
            self.done += n
        self._emit()

    def set_stage(self, stage: str):
        with self._lock:
            self.stage = stage
        self._emit()

    def _emit(self):
        if self.cb:
            try:
                self.cb(self.done, self.total, self.stage)
            except Exception:
                pass


def _headers_for(item: MediaItem, cookie: str | None = None,
                 ua: str | None = None) -> dict:
    h = dict(DEFAULT_HEADERS)
    if ua:
        h["User-Agent"] = ua
    if item.referer:
        h["Referer"] = item.referer
    if cookie:
        h["Cookie"] = cookie
    return h


def download_direct(url: str, dest: str, referer: str = "", cookie: str | None = None,
                    ua: str | None = None, progress: Progress | None = None,
                    log: Logger | None = None, timeout: int = 30,
                    retries: int = 3, insecure: bool = False) -> str:
    """带进度与重试的直链下载，支持 Range 续传。"""
    headers = dict(DEFAULT_HEADERS)
    if ua:
        headers["User-Agent"] = ua
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie

    from .util import _ssl_context, build_opener
    ssl_ctx = _ssl_context(insecure)
    opener = build_opener(referer=referer, cookie=cookie, ua=ua,
                          insecure=insecure)

    # 先探测大小
    total = 0
    try:
        req = urllib.request.Request(url, method="HEAD")
        for k, v in headers.items():
            req.add_header(k, v)
        with opener.open(req, timeout=timeout) as r:
            total = int(r.headers.get("Content-Length") or 0)
    except Exception:
        total = 0
    if progress:
        progress.set_total(total, "下载中")

    for attempt in range(1, retries + 1):
        have = os.path.getsize(dest) if os.path.exists(dest) else 0
        if total and have >= total:
            return dest
        h = dict(headers)
        if have:
            h["Range"] = f"bytes={have}-"
        try:
            req = urllib.request.Request(url)
            for k, v in h.items():
                req.add_header(k, v)
            with opener.open(req, timeout=timeout) as resp:
                mode = "ab" if (have and resp.status == 206) else "wb"
                if mode == "wb":
                    have = 0
                    if progress:
                        progress.done = 0
                with open(dest, mode) as f:
                    while True:
                        buf = resp.read(CHUNK)
                        if not buf:
                            break
                        f.write(buf)
                        if progress:
                            progress.add(len(buf))
            if log:
                log.ok(f"下载完成 {os.path.basename(dest)} "
                       f"({human_size(os.path.getsize(dest))})")
            return dest
        except Exception as e:
            if log:
                log.warn(f"下载第 {attempt}/{retries} 次失败: {e}")
            if attempt == retries:
                raise
            time.sleep(1.5 * attempt)
    return dest


def _fetch_text(url: str, referer: str = "", cookie: str | None = None,
                ua: str | None = None, timeout: int = 20,
                insecure: bool = False) -> str:
    data, _ = http_get(url, referer=referer, cookie=cookie, ua=ua,
                       timeout=timeout, insecure=insecure)
    return data.decode("utf-8", errors="replace")


def _decrypt_segment(data: bytes, key: bytes, iv: bytes | None) -> bytes:
    """AES-128-CBC 解密一个 TS 分片。"""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if iv is None:
        iv = b"\x00" * 16
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return dec.update(data) + dec.finalize()


def download_hls(url: str, dest_ts: str, referer: str = "",
                 cookie: str | None = None, ua: str | None = None,
                 progress: Progress | None = None, log: Logger | None = None,
                 workers: int = 8, timeout: int = 25,
                 insecure: bool = False) -> str:
    """下载 m3u8 全部分片并合并为单个 TS 文件。"""
    text = _fetch_text(url, referer, cookie, ua, timeout, insecure)
    variants, segments = parse_m3u8_master(text, url)

    if variants and not segments:
        best = pick_best_variant(variants)
        if best and best.get("url"):
            if log:
                log.info(f"选择最高码率变体: {best.get('resolution') or best.get('bandwidth')}")
            text = _fetch_text(best["url"], referer, cookie, ua, timeout, insecure)
            variants, segments = parse_m3u8_master(text, best["url"])
            url = best["url"]

    if not segments:
        raise RuntimeError("m3u8 中未找到分片")

    # 解析 EXT-X-KEY
    key_uri = None
    iv_hex = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-KEY"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                key_uri = m.group(1)
            m = re.search(r"IV=0x([0-9a-fA-F]+)", line)
            if m:
                iv_hex = m.group(1)
            break

    key_bytes = None
    if key_uri:
        from .extract import absolutize
        ku = absolutize(key_uri, url)
        key_bytes, _ = http_get(ku, referer=referer, cookie=cookie, ua=ua,
                                timeout=timeout, insecure=insecure)
        if log:
            log.info(f"HLS 加密流，已获取密钥 ({len(key_bytes)} 字节)")

    if progress:
        progress.set_total(len(segments), "下载分片")
        progress.done = 0

    tmpdir = tempfile.mkdtemp(prefix="vgrab_hls_")
    results: dict[int, str] = {}
    lock = threading.Lock()

    def fetch(idx_seg):
        idx, seg_url = idx_seg
        for attempt in range(3):
            try:
                data, _ = http_get(seg_url, referer=referer, cookie=cookie,
                                   ua=ua, timeout=timeout, insecure=insecure)
                if key_bytes:
                    iv = bytes.fromhex(iv_hex) if iv_hex else idx.to_bytes(16, "big")
                    data = _decrypt_segment(data, key_bytes, iv)
                p = os.path.join(tmpdir, f"{idx:06d}.ts")
                with open(p, "wb") as f:
                    f.write(data)
                with lock:
                    results[idx] = p
                    if progress:
                        progress.add(1)
                return idx
            except Exception as e:
                if attempt == 2:
                    if log:
                        log.warn(f"分片 {idx} 下载失败: {e}")
                    return None
                time.sleep(1.0 * (attempt + 1))

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(fetch, enumerate(segments)))

    missing = [i for i in range(len(segments)) if i not in results]
    if missing:
        if log:
            log.warn(f"{len(missing)} 个分片失败，尝试顺序重试")
        for i in missing:
            fetch((i, segments[i]))

    ordered = [results[i] for i in sorted(results)]
    if not ordered:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise RuntimeError("所有分片下载失败")

    with open(dest_ts, "wb") as out:
        for p in ordered:
            with open(p, "rb") as f:
                shutil.copyfileobj(f, out, CHUNK)

    shutil.rmtree(tmpdir, ignore_errors=True)
    if log:
        log.ok(f"HLS 合并完成：{len(ordered)}/{len(segments)} 分片，"
               f"{human_size(os.path.getsize(dest_ts))}")
    return dest_ts


def probe_duration(path: str) -> float:
    """取时长（秒）。优先 ffprobe，缺失时用 ffmpeg 解析，失败返回 0。"""
    from .util import find_ffprobe
    fp = find_ffprobe()
    if fp:
        try:
            r = run_hidden([fp, "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", path], timeout=30)
            v = r.stdout.decode(errors="replace").strip()
            if v:
                return float(v)
        except Exception:
            pass
    # 兜底：ffmpeg -i 的 stderr 里有 Duration: HH:MM:SS.ss
    ff = find_ffmpeg()
    if ff:
        try:
            r = run_hidden([ff, "-hide_banner", "-i", path], timeout=30)
            err = (r.stderr or b"").decode("utf-8", errors="replace")
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
            if m:
                h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
                return h * 3600 + mi * 60 + s
        except Exception:
            pass
    return 0.0


def to_mp4(src: str, dest: str, log: Logger | None = None,
           progress: Progress | None = None, copy_codec: bool = True,
           timeout: int = 3600) -> str:
    """用 ffmpeg 把任意容器转成标准 MP4（H.264/AAC，faststart）。"""
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("未找到 ffmpeg，请安装后重试")

    dur = probe_duration(src)
    if progress:
        progress.set_total(0, "转码中")

    def build(copy: bool):
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", src]
        if copy:
            cmd += ["-c", "copy"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                    "-c:a", "aac", "-b:a", "128k"]
        cmd += ["-movflags", "+faststart", "-f", "mp4", dest]
        return cmd

    cmd = build(copy_codec)
    r = run_hidden(cmd, timeout=timeout)
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", errors="replace")[:400]
        if log:
            log.warn(f"流复制失败，改用重编码: {err.strip()[:200]}")
        cmd = build(False)
        r = run_hidden(cmd, timeout=timeout)
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"ffmpeg 转码失败: {err.strip()}")

    if progress:
        progress.set_stage("完成")
    if log:
        log.ok(f"已输出 MP4: {os.path.basename(dest)} "
               f"({human_size(os.path.getsize(dest))})")
    return dest


def fetch_media(item: MediaItem, out_dir: str, log: Logger,
                progress: Progress | None = None,
                cookie: str | None = None, ua: str | None = None,
                keep_temp: bool = False, name: str | None = None,
                insecure: bool = False) -> str:
    """下载单个 MediaItem 并转成 MP4，返回最终文件路径。"""
    os.makedirs(out_dir, exist_ok=True)
    base = sanitize(name or item.title or "video")
    tmpdir = tempfile.mkdtemp(prefix="vgrab_")
    try:
        if item.kind == "hls":
            log.info(f"检测到 HLS 流，开始下载分片: {item.url[:100]}")
            ts = os.path.join(tmpdir, "stream.ts")
            download_hls(item.url, ts, referer=item.referer, cookie=cookie,
                         ua=ua, progress=progress, log=log, insecure=insecure)
            src = ts
        else:
            ext = guess_ext(item.url)
            raw = os.path.join(tmpdir, "raw" + ext)
            log.info(f"开始下载: {item.url[:100]}")
            download_direct(item.url, raw, referer=item.referer, cookie=cookie,
                            ua=ua, progress=progress, log=log, insecure=insecure)
            src = raw

        dest = unique_path(os.path.join(out_dir, base + ".mp4"))
        if progress:
            progress.set_stage("转码中")
        to_mp4(src, dest, log=log, progress=progress)
        return dest
    finally:
        if not keep_temp:
            shutil.rmtree(tmpdir, ignore_errors=True)
