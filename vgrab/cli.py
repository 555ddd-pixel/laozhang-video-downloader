"""命令行入口。"""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .downloader import Progress
from .fetcher import grab, probe_only
from .util import Logger, UA, UA_WECHAT, human_size


def _force_utf8():
    """强制 stdout/stderr 使用 UTF-8，避免 Windows GBK 控制台编码崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                import io
                if stream is sys.stdout:
                    sys.stdout = io.TextIOWrapper(
                        stream.buffer, encoding="utf-8", errors="replace")
                else:
                    sys.stderr = io.TextIOWrapper(
                        stream.buffer, encoding="utf-8", errors="replace")
            except Exception:
                pass


def _bar(done: int, total: int, stage: str):
    if total > 0:
        pct = done * 100 // total
        filled = pct // 2
        sys.stdout.write(f"\r  {stage:<10} [{'#'*filled}{'.'*(50-filled)}] {pct:3d}% "
                         f"{done}/{total}")
    else:
        sys.stdout.write(f"\r  {stage:<10}")
    sys.stdout.flush()


def _sniff_mode(args) -> int:
    """代理嗅探模式：启动代理，等待媒体自动下载转 MP4。"""
    import time
    from . import certs
    from .sniffer import SniffSession

    log = Logger(lambda line: print(line, flush=True))
    os.makedirs(args.out, exist_ok=True)

    ca_crt, _ = certs.ensure_ca()
    print("=" * 60)
    print("老张的视频下载器 嗅探模式")
    print("=" * 60)
    print(f"代理地址: 127.0.0.1:{args.port}")
    print(f"输出目录: {args.out}")
    print(f"根 CA:    {ca_crt}")
    # 自动安装根 CA（已安装则跳过）
    try:
        if certs.is_ca_installed():
            print("根 CA 状态: 已受信任，无需安装")
        else:
            ok_ca, msg_ca = certs.install_ca_windows()
            print(f"根 CA 状态: {'已自动安装' if ok_ca else '安装失败 - ' + msg_ca}")
    except Exception as e:
        print(f"根 CA 状态: 自动安装异常 - {e}")
    print("")
    print("使用步骤:")
    print("  1. 微信/浏览器/系统代理设置为 127.0.0.1:%d" % args.port)
    print("  2. 在小程序或网页里播放视频，本程序自动抓取并转 MP4")
    print("  3. 按 Ctrl+C 结束")
    print("=" * 60)

    done: list[tuple[bool, str]] = []

    def on_media(item):
        print(f"  [发现] {item.kind:<5} {item.url[:110]}", flush=True)

    def on_done(ok, path, item):
        done.append((ok, path))
        if ok:
            print(f"  [OK] 已保存: {path}", flush=True)
        else:
            print(f"  [FAIL] {path}", flush=True)

    sess = SniffSession(args.out, port=args.port, auto_download=True,
                        log=log, on_media=on_media, on_done=on_done)
    ok, msg = sess.start()
    if not ok:
        print(f"[FAIL] 代理启动失败: {msg}")
        return 1
    print(f"[OK] 代理已启动: {msg}\n", flush=True)

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n正在停止...")
    finally:
        sess.stop()

    print(f"\n本次共保存 {len(done)} 个文件:")
    for okd, path in done:
        print(f"  {'[OK]' if okd else '[FAIL]'} {path}")
    return 0


def main(argv=None):
    _force_utf8()
    ap = argparse.ArgumentParser(
        prog="vgrab",
        description="老张的视频下载器 — 网页 / 微信小程序视频一键抓取并转 MP4",
    )
    ap.add_argument("url", nargs="?", help="视频页面或直链地址")
    ap.add_argument("-o", "--out", default=os.path.join(
        os.path.expanduser("~"), "Downloads", "老张的视频下载器"), help="输出目录")
    ap.add_argument("-n", "--name", default=None, help="输出文件名（不含扩展名）")
    ap.add_argument("--cookie", default=None, help="Cookie 字符串")
    ap.add_argument("--ua", default="auto",
                    choices=["auto", "wechat", "chrome"], help="User-Agent 模式")
    ap.add_argument("--all", action="store_true", help="下载所有候选视频")
    ap.add_argument("--probe", action="store_true", help="只探测不下载")
    ap.add_argument("--keep-temp", action="store_true", help="保留临时文件")
    ap.add_argument("--sniff", action="store_true",
                    help="启动代理嗅探模式：微信/浏览器走本代理，自动抓取媒体并转 MP4")
    ap.add_argument("--port", type=int, default=8888, help="嗅探代理监听端口")
    ap.add_argument("-v", "--version", action="version",
                    version=f"老张的视频下载器 {__version__}")
    args = ap.parse_args(argv)

    if args.sniff:
        return _sniff_mode(args)

    if not args.url:
        ap.print_help()
        return 1

    log = Logger(lambda line: print(line, flush=True))
    ua = {"auto": None, "wechat": UA_WECHAT, "chrome": UA}[args.ua]

    if args.probe:
        items = probe_only(args.url, log=log, cookie=args.cookie, ua=ua)
        if not items:
            print("未发现视频源")
            return 2
        print(f"\n发现 {len(items)} 个候选：")
        for i, it in enumerate(items, 1):
            print(f"  [{i}] {it.kind:<5} {it.source:<22} {it.url}")
        return 0

    os.makedirs(args.out, exist_ok=True)
    prog = Progress(_bar)
    r = grab(args.url, args.out, log=log, cookie=args.cookie, ua=ua,
             progress=prog, all_matches=args.all, name=args.name,
             keep_temp=args.keep_temp)
    print()
    if r.ok:
        print(f"\n[OK] 完成: {r.path}")
        print(f"  大小: {human_size(os.path.getsize(r.path))}")
        return 0
    print(f"\n[FAIL] 失败: {r.message}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
