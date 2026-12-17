"""抓取调度：网页 -> 候选源 -> 下载转 MP4；含微信小程序视频源识别。"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field

from .downloader import Progress, fetch_media
from .extract import (MediaItem, dedupe, extract_from_html, extract_from_json_obj,
                      extract_title, rank)
from .util import (Logger, UA, UA_WECHAT, http_get, is_url, sanitize,
                   unique_path)

# 微信小程序视频常见域名特征
WX_VIDEO_HOSTS = (
    "wxapp.tc.qq.com", "wxsnsdy.tc.qq.com", "wxsnsdy.video.qq.com",
    "video.qq.com", "res.wx.qq.com", "mmbiz.qpic.cn", "mpvideo.qpic.cn",
    "findermp.video.qq.com", "finder.video.qq.com", "wxv.tc.qq.com",
    "vweixinf.tc.qq.com", "dldir1.qq.com", "wxapp.v.qq.com",
)

# 小程序页面里常见的视频字段
WX_KEYS = ("videoUrl", "video_url", "videoSrc", "playUrl", "play_url",
           "src", "url", "videoPath", "video_path", "fileUrl", "file_url",
           "downloadUrl", "download_url", "mp4Url", "mp4_url")

_RE_MP_VIDEO = re.compile(
    r'<mpvideo\b[^>]*>|<wx-video\b[^>]*>|<video\b[^>]*>', re.I)


@dataclass
class GrabResult:
    ok: bool
    path: str = ""
    title: str = ""
    source_url: str = ""
    candidates: int = 0
    message: str = ""
    files: list[str] = field(default_factory=list)


def _looks_wechat(url: str, html_text: str) -> bool:
    low = url.lower()
    if any(h in low for h in ("mp.weixin.qq.com", "weixin.qq.com", "wx.qq.com",
                              "servicewechat.com", "wxaurl.cn")):
        return True
    if "MicroMessenger" in html_text:
        return True
    if "wx." in html_text and "video" in html_text.lower():
        return True
    return False


def collect_candidates(url: str, log: Logger, cookie: str | None = None,
                       ua: str | None = None, depth: int = 0,
                       max_depth: int = 2, seen_pages: set | None = None
                       ) -> tuple[list[MediaItem], str, str]:
    """抓取一个页面，返回 (候选媒体, 标题, 页面 HTML)。"""
    seen_pages = seen_pages if seen_pages is not None else set()
    if depth > max_depth or url in seen_pages:
        return [], "", ""
    seen_pages.add(url)

    log.info(f"抓取页面: {url[:120]}")

    # 先 HEAD 探测：URL 本身是媒体文件时不要读整个响应体（可能几十 MB）
    from .util import http_head
    head = http_head(url, referer=None, timeout=20, ua=ua, cookie=cookie)
    hctype = (head.get("content-type") or "").lower()
    if any(k in hctype for k in ("video/", "mpegurl", "octet-stream", "mp2t")):
        name = os.path.basename(urllib.parse.urlparse(url).path) or "video"
        name = urllib.parse.unquote(name)
        log.ok(f"URL 本身就是媒体文件 ({hctype})")
        return [MediaItem(url=url,
                          kind="hls" if "mpegurl" in hctype else "video",
                          source="direct", title=name, referer=url)], name, ""

    try:
        data, hdrs = http_get(url, cookie=cookie, ua=ua, timeout=25,
                              max_bytes=8 * 1024 * 1024)
    except Exception as e:
        log.warn(f"页面请求失败: {e}")
        return [], "", ""

    ctype = hdrs.get("content-type", "")
    # 直接就是媒体文件（HEAD 未命中时的兜底）
    if any(k in ctype.lower() for k in ("video/", "mpegurl", "octet-stream")):
        name = os.path.basename(urllib.parse.urlparse(url).path) or "video"
        name = urllib.parse.unquote(name)
        log.ok(f"URL 本身就是媒体文件 ({ctype})")
        return [MediaItem(url=url, kind="hls" if "mpegurl" in ctype.lower() else "video",
                          source="direct", title=name, referer=url)], name, ""

    html_text = data.decode("utf-8", errors="replace")
    if len(html_text) < 50:
        try:
            html_text = data.decode("gbk", errors="replace")
        except Exception:
            pass

    title = extract_title(html_text, "")
    items = extract_from_html(html_text, url, title)

    # 微信小程序：额外按小程序字段再扫一遍
    if _looks_wechat(url, html_text):
        log.info("检测到微信/小程序页面特征，启用小程序视频源提取")
        for m in re.finditer(
                r'"(?:' + "|".join(WX_KEYS) + r')"\s*:\s*"([^"]{10,2000})"',
                html_text):
            v = m.group(1).replace("\\/", "/").replace("\\u002F", "/")
            if v.startswith("http") or v.startswith("//"):
                from .extract import absolutize
                items.append(MediaItem(url=absolutize(v, url), kind="video",
                                       source="wx-json", title=title, referer=url))

    # 内嵌 JSON 脚本块
    for m in re.finditer(r'<script[^>]*type=["\']application/(?:ld\+)?json["\'][^>]*>'
                         r'(.*?)</script>', html_text, re.I | re.S):
        try:
            obj = json.loads(m.group(1))
            items.extend(extract_from_json_obj(obj, url, title))
        except Exception:
            pass

    # 递归抓 iframe
    pages = [it for it in items if it.kind == "page"]
    media = [it for it in items if it.kind != "page"]
    for p in pages[:4]:
        log.info(f"跟进内嵌页面: {p.url[:100]}")
        sub, _, _ = collect_candidates(p.url, log, cookie=cookie, ua=ua,
                                       depth=depth + 1, max_depth=max_depth,
                                       seen_pages=seen_pages)
        media.extend(sub)

    return dedupe(rank(media)), title, html_text


def grab(url: str, out_dir: str, log: Logger | None = None,
         cookie: str | None = None, ua: str | None = None,
         progress: Progress | None = None, all_matches: bool = False,
         name: str | None = None, keep_temp: bool = False) -> GrabResult:
    """一键抓取：给一个 URL，自动识别并下载转成 MP4。

    也接受本地文件路径（小程序缓存文件等），直接转码。
    """
    log = log or Logger()
    url = (url or "").strip().strip('"').strip("'")
    if not url:
        return GrabResult(False, message="请输入 http(s):// 开头的链接")

    # 本地文件：直接转码（小程序缓存、抓包保存的文件等）
    if not is_url(url) and os.path.isfile(url):
        log.info(f"本地文件: {url}")
        os.makedirs(out_dir, exist_ok=True)
        base = sanitize(name or os.path.splitext(os.path.basename(url))[0])
        dest = unique_path(os.path.join(out_dir, base + ".mp4"))
        try:
            from .downloader import to_mp4
            if progress:
                progress.set_stage("转码中")
            to_mp4(url, dest, log=log, progress=progress)
            return GrabResult(True, path=dest, title=base,
                              source_url=url, candidates=1,
                              files=[dest], message="完成")
        except Exception as e:
            log.err(f"转码失败: {e}")
            return GrabResult(False, message=f"转码失败: {e}")

    if not is_url(url):
        return GrabResult(False, message="请输入 http(s):// 开头的链接，或本地视频文件路径")

    # 微信链接默认用微信 UA
    if ua is None and any(h in url.lower() for h in
                          ("mp.weixin.qq.com", "weixin.qq.com", "wxaurl.cn",
                           "servicewechat.com")):
        ua = UA_WECHAT
        log.info("使用微信内置浏览器 UA")

    items, title, _ = collect_candidates(url, log, cookie=cookie, ua=ua)
    if not items:
        # 换微信 UA 再试一次
        if ua != UA_WECHAT:
            log.info("未找到视频源，换用微信 UA 重试")
            items, title, _ = collect_candidates(url, log, cookie=cookie,
                                                 ua=UA_WECHAT)
    if not items:
        return GrabResult(False, message="未在该页面找到可下载的视频源")

    log.ok(f"发现 {len(items)} 个候选视频源")
    for i, it in enumerate(items[:8], 1):
        log.info(f"  [{i}] {it.kind:<5} {it.source:<22} {it.url[:90]}")

    targets = items if all_matches else items[:1]
    files: list[str] = []
    for it in targets:
        try:
            p = fetch_media(it, out_dir, log, progress=progress, cookie=cookie,
                            ua=ua, keep_temp=keep_temp,
                            name=name or it.title or title)
            files.append(p)
        except Exception as e:
            log.err(f"处理失败: {e}")
            continue

    if not files:
        return GrabResult(False, message="下载或转码失败，详见日志",
                          candidates=len(items), title=title)
    return GrabResult(True, path=files[0], title=title or items[0].title,
                      source_url=items[0].url, candidates=len(items),
                      files=files, message="完成")


def probe_only(url: str, log: Logger | None = None, cookie: str | None = None,
               ua: str | None = None) -> list[MediaItem]:
    """只探测不下载，返回候选列表。"""
    log = log or Logger()
    items, _, _ = collect_candidates(url, log, cookie=cookie, ua=ua)
    return items
