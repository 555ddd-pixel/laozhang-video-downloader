"""打包成单文件 exe：python build.py"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _safe_stdout():
    """Windows 控制台默认 GBK，避免打印符号时 UnicodeEncodeError。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main():
    _safe_stdout()
    os.chdir(HERE)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile",
        "--windowed",
        "--name", "老张的视频下载器",
        "--add-data", f"vgrab{os.pathsep}vgrab",
        "--hidden-import", "vgrab.gui",
        "--hidden-import", "vgrab.cli",
        "--hidden-import", "vgrab.fetcher",
        "--hidden-import", "vgrab.downloader",
        "--hidden-import", "vgrab.extract",
        "--hidden-import", "vgrab.util",
        "--hidden-import", "vgrab.proxy",
        "--hidden-import", "vgrab.sniffer",
        "--hidden-import", "vgrab.certs",
        "--hidden-import", "cryptography",
        "--hidden-import", "cryptography.x509",
        "--hidden-import", "cryptography.hazmat.primitives.ciphers",
        "--exclude-module", "numpy",
        "--exclude-module", "PIL",
        "--exclude-module", "matplotlib",
        "--exclude-module", "pandas",
        "--exclude-module", "scipy",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--exclude-module", "test",
        "vgrab.py",
    ]
    print(" ".join(cmd))
    r = subprocess.run(cmd)
    if r.returncode == 0:
        exe = os.path.join(HERE, "dist", "老张的视频下载器.exe")
        size = os.path.getsize(exe) / 1024 / 1024 if os.path.exists(exe) else 0
        print(f"\n[OK] 打包完成: dist\\老张的视频下载器.exe ({size:.1f} MB)")
    else:
        print(f"\n[FAIL] 打包失败，退出码 {r.returncode}")
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
