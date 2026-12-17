"""从 HTML / JSON / 文本中提取视频地址。"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
from dataclasses import dataclass, field

VIDEO_EXT = (".mp4", ".m4v", ".mov", ".webm", ".flv", ".mkv", ".ts",
             ".avi", ".3gp", ".m3u8", ".mpd", ".f4v")

# 常见视频字段名（微信小程序 / 短视频站 / 通用 CMS）
VIDEO_KEYS = (
    "videoUrl", "video_url", "videoSrc", "video_src", "videoPath", "video_path",
    "src", "url", "playUrl", "play_url", "playAddr", "play_addr",
    "downloadUrl", "download_url", "downloadAddr", "download_addr",
    "mp4", "mp4Url", "mp4_url", "h264", "h265", "video", "mediaUrl",
    "media_url", "fileUrl", "file_url", "streamUrl", "stream_url",
    "contentUrl", "content_url", "originUrl", "origin_url",
    "backupUrl", "backup_url", "mainUrl", "main_url",
    "videoPlayUrl", "videoPlayURL", "videoDownloadUrl",
    "playUrlH264", "playUrlH265", "videoUrlH264", "videoUrlH265",
    "hdUrl", "hd_url", "sdUrl", "sd_url", "flvUrl", "flv_url",
    "hlsUrl", "hls_url", "m3u8", "m3u8Url", "m3u8_url",
)

# 直接匹配带视频扩展名的 URL
_RE_URL = re.compile(
    r'(?:https?:)?//[^\s"\'<>\\\)\]]+?(?:' +
    "|".join(re.escape(e) for e in VIDEO_EXT) +
    r')(?:\?[^\s"\'<>\\\)\]]*)?',
    re.I,
)

# 匹配 JSON 里的 "key": "value"
_RE_KV = re.compile(
    r'"(' + "|".join(re.escape(k) for k in VIDEO_KEYS) + r')"\s*:\s*"([^"]{8,2000})"',
    re.I,
)

_RE_VIDEO_TAG = re.compile(r"<video\b[^>]*>", re.I | re.S)
_RE_SOURCE_TAG = re.compile(r"<source\b[^>]*>", re.I | re.S)
_RE_ATTR = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*"([^"]*)"|'
                      r"([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*'([^']*)'")
_RE_META = re.compile(r"<meta\b[^>]*>", re.I | re.S)
_RE_IFRAME = re.compile(r'<iframe\b[^>]*src\s*=\s*["\']([^"\']+)["\']', re.I)
_RE_SCRIPT_SRC = re.compile(r'<script\b[^>]*src\s*=\s*["\']([^"\']+)["\']', re.I)
_RE_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_RE_OG_TITLE = re.compile(
    r'<meta[^>]+property\s*=\s*["\']og:title["\'][^>]+content\s*=\s*["\']([^"\']*)["\']',
    re.I)
_RE_OG_VIDEO = re.compile(
    r'<meta[^>]+property\s*=\s*["\']og:video(?::url|:secure_url)?["\'][^>]+'
    r'content\s*=\s*["\']([^"\']*)["\']', re.I)
_RE_CSS_BG = re.compile(r'url\(["\']?([^)"\']+\.(?:mp4|m3u8)[^)"\']*)["\']?\)', re.I)


@dataclass
class MediaItem:
    """一个候选媒体源。"""
    url: str
    kind: str = "video"          # video | hls | dash | page
    source: str = ""             # 发现位置：video-tag / json / regex / og:video ...
    quality: str = ""
    title: str = ""
    referer: str = ""
    extra: dict = field(default_factory=dict)

    def key(self) -> str:
        return self.url.split("#")[0]


def _attrs(tag: str) -> dict:
    out = {}
    for m in _RE_ATTR.finditer(tag):
        if m.group(1):
            out[m.group(1).lower()] = html.unescape(m.group(2))
        elif m.group(3):
            out[m.group(3).lower()] = html.unescape(m.group(4))
    return out


def absolutize(url: str, base: str) -> str:
    """把相对地址补全为绝对地址。"""
    url = (url or "").strip()
    if not url:
        return ""
    url = url.replace("\\/", "/").replace("\\u002F", "/")
    url = html.unescape(url)
    if url.startswith("//"):
        scheme = urllib.parse.urlparse(base).scheme or "https"
        return f"{scheme}:{url}"
    if re.match(r"^https?://", url, re.I):
        return url
    if url.startswith("data:") or url.startswith("blob:"):
        return ""
    return urllib.parse.urljoin(base, url)


def _classify(url: str) -> str:
    low = url.lower().split("?")[0]
    if low.endswith(".m3u8") or "m3u8" in url.lower():
        return "hls"
    if low.endswith(".mpd"):
        return "dash"
    return "video"


def extract_title(html_text: str, fallback: str = "") -> str:
    m = _RE_OG_TITLE.search(html_text)
    if m and m.group(1).strip():
        return html.unescape(m.group(1)).strip()
    m = _RE_TITLE.search(html_text)
    if m and m.group(1).strip():
        t = re.sub(r"<[^>]+>", "", m.group(1))
        t = html.unescape(t).strip()
        if t:
            return t
    return fallback


def extract_from_html(html_text: str, base_url: str,
                      title: str = "") -> list[MediaItem]:
    """从 HTML 文本中提取所有候选媒体源，按可信度排序。"""
    items: list[MediaItem] = []
    seen: set[str] = set()
    page_title = title or extract_title(html_text, "")

    def add(url: str, source: str, kind: str | None = None, quality: str = ""):
        u = absolutize(url, base_url)
        if not u or len(u) < 12:
            return
        if not re.match(r"^https?://", u, re.I):
            return
        k = u.split("#")[0]
        if k in seen:
            return
        seen.add(k)
        items.append(MediaItem(
            url=u, kind=kind or _classify(u), source=source,
            quality=quality, title=page_title, referer=base_url,
        ))

    # 1) <video src=...> 与 <video><source src=...>
    for tag in _RE_VIDEO_TAG.findall(html_text):
        a = _attrs(tag)
        for k in ("src", "data-src", "data-url", "data-video", "data-original"):
            if a.get(k):
                add(a[k], "video-tag", quality=a.get("label", ""))
                break
    for tag in _RE_SOURCE_TAG.findall(html_text):
        a = _attrs(tag)
        if a.get("src"):
            add(a["src"], "source-tag", quality=a.get("label") or a.get("size", ""))

    # 2) og:video / twitter:player:stream
    for m in _RE_OG_VIDEO.finditer(html_text):
        add(m.group(1), "og:video")
    for m in re.finditer(
            r'<meta[^>]+(?:property|name)\s*=\s*["\']twitter:player:stream["\']'
            r'[^>]+content\s*=\s*["\']([^"\']+)["\']', html_text, re.I):
        add(m.group(1), "twitter:player:stream")

    # 3) JSON 字段（含微信小程序 wx.video / videoUrl 等）
    for m in _RE_KV.finditer(html_text):
        key, val = m.group(1), m.group(2)
        val = val.replace("\\/", "/").replace("\\u002F", "/")
        if len(val) < 8:
            continue
        add(val, f"json:{key}")

    # 4) 裸 URL 正则兜底
    for m in _RE_URL.finditer(html_text):
        add(m.group(0), "regex")

    # 5) CSS background
    for m in _RE_CSS_BG.finditer(html_text):
        add(m.group(1), "css-bg")

    # 6) 内嵌 iframe 页面（交给上层继续抓）
    for m in _RE_IFRAME.finditer(html_text):
        u = absolutize(m.group(1), base_url)
        if u and re.match(r"^https?://", u, re.I):
            k = u.split("#")[0]
            if k not in seen:
                seen.add(k)
                items.append(MediaItem(url=u, kind="page", source="iframe",
                                       title=page_title, referer=base_url))

    return items


def extract_from_json_obj(obj, base_url: str, title: str = "",
                          path: str = "") -> list[MediaItem]:
    """递归遍历任意 JSON 对象，收集视频地址。"""
    items: list[MediaItem] = []
    seen: set[str] = set()

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        elif isinstance(node, str):
            s = node.strip()
            if len(s) < 8 or len(s) > 4000:
                return
            low = s.lower().split("?")[0]
            hit = low.endswith(VIDEO_EXT) or "m3u8" in s.lower()
            if not hit:
                # 字段名命中且看起来像 URL
                leaf = path.split(".")[-1].split("[")[0]
                if leaf in VIDEO_KEYS and (s.startswith("http") or s.startswith("//")
                                           or s.startswith("/")):
                    hit = True
            if not hit:
                return
            u = absolutize(s, base_url)
            if not u or not re.match(r"^https?://", u, re.I):
                return
            k = u.split("#")[0]
            if k in seen:
                return
            seen.add(k)
            items.append(MediaItem(url=u, kind=_classify(u), source=f"json:{path}",
                                   title=title, referer=base_url))

    walk(obj, path)
    return items


def parse_m3u8_master(text: str, base_url: str) -> tuple[list[dict], list[str]]:
    """解析 m3u8。返回 (变体列表, 分片列表)。

    变体: [{"url":..., "bandwidth":int, "resolution":"1920x1080"}]
    分片: [绝对 URL, ...]
    """
    variants: list[dict] = []
    segments: list[str] = []
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    pending: dict | None = None
    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF"):
            pending = {"bandwidth": 0, "resolution": "", "url": ""}
            m = re.search(r"BANDWIDTH=(\d+)", line)
            if m:
                pending["bandwidth"] = int(m.group(1))
            m = re.search(r"RESOLUTION=(\d+x\d+)", line)
            if m:
                pending["resolution"] = m.group(1)
        elif line.startswith("#EXT-X-MEDIA"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                variants.append({"url": absolutize(m.group(1), base_url),
                                 "bandwidth": 0, "resolution": "audio"})
        elif line.startswith("#"):
            continue
        else:
            if pending is not None:
                pending["url"] = absolutize(line, base_url)
                variants.append(pending)
                pending = None
            else:
                segments.append(absolutize(line, base_url))
    return variants, segments


def pick_best_variant(variants: list[dict]) -> dict | None:
    """选带宽最高的变体。"""
    if not variants:
        return None
    def score(v):
        res = v.get("resolution") or ""
        w = 0
        if "x" in res:
            try:
                w = int(res.split("x")[0])
            except ValueError:
                w = 0
        return (v.get("bandwidth", 0), w)
    return max(variants, key=score)


def dedupe(items: list[MediaItem]) -> list[MediaItem]:
    """按 URL 去重，保留首次出现。"""
    out, seen = [], set()
    for it in items:
        k = it.key()
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    return out


def rank(items: list[MediaItem]) -> list[MediaItem]:
    """按可信度排序：video-tag > og:video > json > regex。"""
    weight = {"video-tag": 0, "source-tag": 1, "og:video": 2,
              "twitter:player:stream": 3, "css-bg": 4}
    def w(it: MediaItem):
        if it.source in weight:
            return weight[it.source]
        if it.source.startswith("json:"):
            return 5
        if it.source == "regex":
            return 8
        return 9
    return sorted(items, key=w)
