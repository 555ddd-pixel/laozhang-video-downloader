"""离线自测：不依赖外网，验证解析、HLS 合并、转码三条链路。"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from vgrab.downloader import to_mp4, probe_duration
from vgrab.extract import (extract_from_html, parse_m3u8_master,
                           pick_best_variant, rank, dedupe)
from vgrab.util import find_ffmpeg, human_size

PASS, FAIL = "  [PASS]", "  [FAIL]"
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"{PASS if cond else FAIL} {name}" + (f" — {detail}" if detail else ""))


def test_extract():
    print("\n=== 1. HTML 视频源提取 ===")
    html = """
    <html><head><title>测试视频页</title>
    <meta property="og:video" content="https://cdn.example.com/og.mp4">
    </head><body>
    <video src="/media/main.mp4" poster="p.jpg"></video>
    <video><source src="https://cdn.example.com/hd.mp4" label="1080p"></video>
    <script>var cfg = {"videoUrl":"https:\\/\\/cdn.example.com\\/json.mp4",
      "playUrl":"https://cdn.example.com/play.m3u8"};</script>
    <div style="background:url('/bg/clip.mp4')"></div>
    <iframe src="https://player.example.com/embed/123"></iframe>
    </body></html>
    """
    items = dedupe(rank(extract_from_html(html, "https://site.example.com/page/1")))
    urls = [i.url for i in items]
    check("提取到 video 标签源", "https://site.example.com/media/main.mp4" in urls)
    check("相对路径补全", any("site.example.com/media/main.mp4" in u for u in urls))
    check("提取 source 标签", "https://cdn.example.com/hd.mp4" in urls)
    check("提取 og:video", "https://cdn.example.com/og.mp4" in urls)
    check("提取 JSON videoUrl", "https://cdn.example.com/json.mp4" in urls)
    check("提取 JSON playUrl(m3u8)", "https://cdn.example.com/play.m3u8" in urls)
    check("识别 m3u8 类型", any(i.kind == "hls" for i in items))
    check("提取 CSS 背景", any("bg/clip.mp4" in u for u in urls))
    check("提取 iframe 页面", any(i.kind == "page" for i in items))
    check("标题提取", items[0].title == "测试视频页", items[0].title)
    check("video-tag 排在最前", items[0].source in ("video-tag", "source-tag"),
          items[0].source)


def test_m3u8():
    print("\n=== 2. m3u8 解析 ===")
    master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
low/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080
high/index.m3u8
"""
    v, s = parse_m3u8_master(master, "https://cdn.example.com/v/master.m3u8")
    check("解析出 2 个变体", len(v) == 2, f"{len(v)}")
    best = pick_best_variant(v)
    check("选中最高码率", best["bandwidth"] == 5000000, str(best))
    check("变体 URL 补全", best["url"] == "https://cdn.example.com/v/high/index.m3u8",
          best["url"])

    media = """#EXTM3U
#EXT-X-TARGETDURATION:10
#EXTINF:10.0,
seg0.ts
#EXTINF:10.0,
seg1.ts
#EXT-X-ENDLIST
"""
    v2, s2 = parse_m3u8_master(media, "https://cdn.example.com/v/high/index.m3u8")
    check("解析出 2 个分片", len(s2) == 2, f"{len(s2)}")
    check("分片 URL 补全", s2[0] == "https://cdn.example.com/v/high/seg0.ts", s2[0])


def test_transcode():
    print("\n=== 3. ffmpeg 转码链路 ===")
    ff = find_ffmpeg()
    check("找到 ffmpeg", bool(ff), str(ff))
    if not ff:
        return
    tmp = tempfile.mkdtemp(prefix="vgrab_selftest_")
    try:
        # 生成一个 2 秒的测试视频（webm 容器，验证转 mp4）
        src = os.path.join(tmp, "src.webm")
        r = subprocess.run(
            [ff, "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
             "-c:v", "libvpx", "-c:a", "libvorbis", src],
            capture_output=True, timeout=120)
        check("生成测试源(webm)", r.returncode == 0 and os.path.exists(src),
              r.stderr.decode()[:120] if r.returncode else human_size(os.path.getsize(src)))

        dest = os.path.join(tmp, "out.mp4")
        to_mp4(src, dest)
        check("转出 mp4 文件", os.path.exists(dest) and os.path.getsize(dest) > 1000,
              human_size(os.path.getsize(dest)) if os.path.exists(dest) else "无")

        dur = probe_duration(dest)
        check("时长约 2 秒", 1.5 < dur < 2.6, f"{dur:.2f}s")

        # 验证是真正的 mp4（ftyp box）
        with open(dest, "rb") as f:
            head = f.read(12)
        check("容器为 MP4 (ftyp)", b"ftyp" in head, head[:12].hex())

        # 验证 faststart（moov 在 mdat 之前）
        with open(dest, "rb") as f:
            data = f.read(4096)
        moov = data.find(b"moov")
        mdat = data.find(b"mdat")
        check("faststart (moov 前置)", moov != -1 and (mdat == -1 or moov < mdat),
              f"moov@{moov} mdat@{mdat}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print(f"老张的视频下载器 自测 — Python {sys.version.split()[0]}")
    test_extract()
    test_m3u8()
    test_transcode()
    ok = sum(1 for _, c in results if c)
    total = len(results)
    print(f"\n=== 结果: {ok}/{total} 通过 ===")
    if ok < total:
        print("失败项:")
        for n, c in results:
            if not c:
                print("  -", n)
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
