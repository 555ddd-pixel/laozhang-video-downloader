#!/usr/bin/env python
"""老张的视频下载器 启动器：无参数启动 GUI，有参数走 CLI。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    if len(sys.argv) > 1:
        from vgrab.cli import main as cli_main
        return cli_main(sys.argv[1:])
    from vgrab.gui import main as gui_main
    gui_main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
