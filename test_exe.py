"""用打包好的 exe 跑一次本地端到端抓取，验证打包版功能完整。"""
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

from vgrab.util import find_ffmpeg, human_size

EXE = os.path.join(HERE, "dist", "老张的视频下载器.exe")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main():
    if not os.path.exists(EXE):
        print("exe 不存在:", EXE)
        return 1
    ff = find_ffmpeg()
    root = tempfile.mkdtemp(prefix="vgrab_exe_")
    out = os.path.join(root, "out")
    os.makedirs(out, exist_ok=True)
    try:
        clip = os.path.join(root, "clip.mp4")
        subprocess.run(
            [ff, "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=15",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
             "-movflags", "+faststart", clip],
            capture_output=True, timeout=180)

        with open(os.path.join(root, "page.html"), "w", encoding="utf-8") as f:
            f.write('<html><head><title>EXE测试</title></head>'
                    '<body><video src="/clip.mp4"></video></body></html>')

        handler = lambda *a, **kw: Quiet(*a, directory=root, **kw)
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        url = f"http://127.0.0.1:{port}/page.html"
        print("目标:", url)
        r = subprocess.run([EXE, url, "-o", out], capture_output=True, timeout=300)
        print("exit:", r.returncode)
        print(r.stdout.decode("utf-8", errors="replace")[-900:])
        if r.stderr:
            print("STDERR:", r.stderr.decode("utf-8", errors="replace")[:400])

        files = os.listdir(out)
        print("输出文件:", [(f, human_size(os.path.getsize(os.path.join(out, f))))
                            for f in files])
        ok = r.returncode == 0 and any(f.endswith(".mp4") for f in files)
        print("\n=== exe 端到端:", "PASS" if ok else "FAIL", "===")
        srv.shutdown()
        return 0 if ok else 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
