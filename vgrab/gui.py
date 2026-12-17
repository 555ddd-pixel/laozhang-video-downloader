"""老张的视频下载器 图形界面（tkinter，纯标准库）。"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .downloader import Progress
from .fetcher import grab, probe_only
from .util import Logger, find_ffmpeg, human_size

BG = "#1e1f26"
BG2 = "#262832"
FG = "#e6e6e6"
ACCENT = "#3d8bfd"
OKC = "#4caf50"
WARNC = "#ffb300"
ERRC = "#ef5350"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"老张的视频下载器 {__version__} — 网页/小程序视频一键转 MP4")
        self.geometry("980x720")
        self.minsize(860, 620)
        self.configure(bg=BG)

        self.q: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.out_dir = tk.StringVar(value=os.path.join(
            os.path.expanduser("~"), "Downloads", "老张的视频下载器"))
        self.url_var = tk.StringVar()
        self.cookie_var = tk.StringVar()
        self.ua_var = tk.StringVar(value="auto")
        self.all_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="就绪")
        self.progress_var = tk.DoubleVar(value=0.0)

        self._build_style()
        self._build_ui()
        self.after(100, self._pump)
        self._check_env()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_close(self):
        sess = getattr(self, "sniff_sess", None)
        if sess:
            try:
                sess.stop()
            except Exception:
                pass
        self.destroy()

    # ---------- 样式 ----------
    def _build_style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=BG, foreground=FG, fieldbackground=BG2,
                     bordercolor="#3a3d4a", lightcolor=BG2, darkcolor=BG2)
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("TButton", background=BG2, foreground=FG, padding=8,
                     borderwidth=0)
        st.map("TButton", background=[("active", ACCENT)])
        st.configure("Accent.TButton", background=ACCENT, foreground="#fff",
                     padding=10, font=("Segoe UI", 10, "bold"))
        st.map("Accent.TButton", background=[("active", "#2f6fd0")])
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.map("TCheckbutton", background=[("active", BG)])
        st.configure("TEntry", fieldbackground=BG2, foreground=FG,
                     insertcolor=FG, padding=6)
        st.configure("TCombobox", fieldbackground=BG2, foreground=FG, padding=4)
        st.configure("Horizontal.TProgressbar", background=ACCENT,
                     troughcolor=BG2, borderwidth=0, thickness=16)

    # ---------- 界面 ----------
    def _build_ui(self):
        pad = {"padx": 14, "pady": 6}

        head = ttk.Frame(self)
        head.pack(fill="x", **pad)
        ttk.Label(head, text="老张的视频下载器",
                  font=("Segoe UI", 18, "bold")).pack(side="left")
        ttk.Label(head, text="  网页 / 微信小程序视频 → MP4",
                  foreground="#8a8f9e").pack(side="left", pady=(8, 0))

        # 链接输入
        box = ttk.Frame(self)
        box.pack(fill="x", **pad)
        ttk.Label(box, text="视频链接（网页地址 / 小程序页面 / 直链 / m3u8）").pack(anchor="w")
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(4, 0))
        self.url_entry = ttk.Entry(row, textvariable=self.url_var, font=("Consolas", 10))
        self.url_entry.pack(side="left", fill="x", expand=True)
        self.url_entry.bind("<Return>", lambda e: self.on_grab())
        ttk.Button(row, text="粘贴", width=7,
                   command=self.on_paste).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="本地文件", width=9,
                   command=self.on_pick_file).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="探测", width=7,
                   command=self.on_probe).pack(side="left", padx=(6, 0))

        # 输出目录
        out = ttk.Frame(self)
        out.pack(fill="x", **pad)
        ttk.Label(out, text="保存到").pack(anchor="w")
        r2 = ttk.Frame(out)
        r2.pack(fill="x", pady=(4, 0))
        ttk.Entry(r2, textvariable=self.out_dir, font=("Consolas", 10)).pack(
            side="left", fill="x", expand=True)
        ttk.Button(r2, text="浏览…", width=8,
                   command=self.on_browse).pack(side="left", padx=(6, 0))
        ttk.Button(r2, text="打开", width=6,
                   command=self.on_open_dir).pack(side="left", padx=(6, 0))

        # 高级选项
        adv = ttk.LabelFrame(self, text=" 高级选项 ")
        adv.pack(fill="x", **pad)
        r3 = ttk.Frame(adv)
        r3.pack(fill="x", padx=10, pady=8)
        ttk.Label(r3, text="User-Agent").grid(row=0, column=0, sticky="w")
        cb = ttk.Combobox(r3, textvariable=self.ua_var, width=28, state="readonly",
                          values=["auto", "微信内置浏览器", "桌面 Chrome"])
        cb.grid(row=0, column=1, padx=(8, 20))
        ttk.Label(r3, text="Cookie（可选，需登录的页面）").grid(row=0, column=2, sticky="w")
        ttk.Entry(r3, textvariable=self.cookie_var, width=40).grid(
            row=0, column=3, padx=(8, 0), sticky="ew")
        r3.columnconfigure(3, weight=1)
        ttk.Checkbutton(r3, text="下载页面上所有候选视频（默认只下最优的一个）",
                        variable=self.all_var).grid(row=1, column=0, columnspan=4,
                                                    sticky="w", pady=(8, 0))

        # 操作按钮
        act = ttk.Frame(self)
        act.pack(fill="x", **pad)
        self.btn_grab = ttk.Button(act, text="⬇  一键抓取并转 MP4",
                                   style="Accent.TButton", command=self.on_grab)
        self.btn_grab.pack(side="left")
        ttk.Button(act, text="清空日志", command=self.on_clear).pack(side="left", padx=(10, 0))

        # 嗅探代理
        sn = ttk.LabelFrame(self, text=" 自动嗅探（微信小程序 / 浏览器流量） ")
        sn.pack(fill="x", **pad)
        sr = ttk.Frame(sn)
        sr.pack(fill="x", padx=10, pady=8)
        self.btn_sniff = ttk.Button(sr, text="▶  启动嗅探代理",
                                    command=self.on_sniff_toggle)
        self.btn_sniff.pack(side="left")
        ttk.Label(sr, text="端口").pack(side="left", padx=(12, 4))
        self.port_var = tk.StringVar(value="8888")
        ttk.Entry(sr, textvariable=self.port_var, width=7).pack(side="left")
        ttk.Button(sr, text="安装根 CA", width=10,
                   command=self.on_install_ca).pack(side="left", padx=(12, 0))
        ttk.Button(sr, text="打开 CA 目录", width=12,
                   command=self.on_open_ca_dir).pack(side="left", padx=(6, 0))
        self.sniff_var = tk.StringVar(value="未启动")
        ttk.Label(sr, textvariable=self.sniff_var,
                  foreground="#8a8f9e").pack(side="left", padx=(12, 0))

        # 进度
        pf = ttk.Frame(self)
        pf.pack(fill="x", **pad)
        self.pbar = ttk.Progressbar(pf, variable=self.progress_var, maximum=100,
                                    style="Horizontal.TProgressbar")
        self.pbar.pack(fill="x")
        ttk.Label(pf, textvariable=self.status_var,
                  foreground="#8a8f9e").pack(anchor="w", pady=(4, 0))

        # 日志
        lf = ttk.Frame(self)
        lf.pack(fill="both", expand=True, **pad)
        self.log = tk.Text(lf, bg="#15161c", fg=FG, insertbackground=FG,
                           font=("Consolas", 9), wrap="word", relief="flat",
                           state="disabled", padx=10, pady=8)
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log.tag_config("OK", foreground=OKC)
        self.log.tag_config("WARN", foreground=WARNC)
        self.log.tag_config("ERROR", foreground=ERRC)
        self.log.tag_config("INFO", foreground=FG)

    # ---------- 环境检查 ----------
    def _check_env(self):
        ff = find_ffmpeg()
        if ff:
            self._log(f"[环境] ffmpeg: {ff}")
        else:
            self._log("[环境] 未检测到 ffmpeg，转码将失败。请安装 ffmpeg 并加入 PATH。",
                      "ERROR")
        self._log(f"[环境] 输出目录: {self.out_dir.get()}")
        self._auto_install_ca()

    def _auto_install_ca(self):
        """启动时自动检测并安装根 CA（静默，不弹窗）。"""
        try:
            from . import certs
            ca_crt, _ = certs.ensure_ca()
            if certs.is_ca_installed():
                self._log("[嗅探] 根 CA 已受信任，无需安装", "OK")
                return
            ok, msg = certs.install_ca_windows()
            if ok:
                self._log(f"[嗅探] 根 CA 已自动安装: {ca_crt}", "OK")
            else:
                self._log(f"[嗅探] 根 CA 自动安装失败: {msg}", "WARN")
        except Exception as e:
            self._log(f"[嗅探] 根 CA 自动安装异常: {e}", "WARN")

    # ---------- 日志 ----------
    def _log(self, line: str, tag: str = "INFO"):
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _sink(self, line: str):
        tag = "INFO"
        if " ERROR " in line:
            tag = "ERROR"
        elif " WARN " in line:
            tag = "WARN"
        elif " OK " in line:
            tag = "OK"
        self.q.put(("log", line, tag))

    def _pump(self):
        try:
            while True:
                kind, *rest = self.q.get_nowait()
                if kind == "log":
                    self._log(rest[0], rest[1])
                elif kind == "progress":
                    done, total, stage = rest
                    if total > 0:
                        self.progress_var.set(min(100.0, done * 100.0 / total))
                        self.status_var.set(
                            f"{stage}  {done}/{total}  ({done*100//max(total,1)}%)")
                    else:
                        self.status_var.set(stage)
                elif kind == "done":
                    ok, msg, path = rest
                    self._finish(ok, msg, path)
                elif kind == "sniff_progress":
                    done, total, stage = rest
                    if total > 0:
                        self.progress_var.set(min(100.0, done * 100.0 / total))
                        self.status_var.set(
                            f"{stage}  {done}/{total}  ({done*100//max(total,1)}%)")
                    else:
                        self.status_var.set(stage)
        except queue.Empty:
            pass
        self.after(80, self._pump)

    # ---------- 事件 ----------
    def on_paste(self):
        try:
            self.url_var.set(self.clipboard_get().strip())
        except Exception:
            pass

    def on_browse(self):
        d = filedialog.askdirectory(initialdir=self.out_dir.get() or os.path.expanduser("~"))
        if d:
            self.out_dir.set(d)

    def on_pick_file(self):
        """选择本地视频文件（小程序缓存、抓包保存的文件等）直接转 MP4。"""
        f = filedialog.askopenfilename(
            title="选择本地视频文件",
            filetypes=[("视频文件", "*.mp4 *.m4v *.mov *.webm *.flv *.mkv *.ts *.avi *.wmv *.3gp"),
                       ("所有文件", "*.*")])
        if f:
            self.url_var.set(f)

    def on_open_dir(self):
        d = self.out_dir.get()
        os.makedirs(d, exist_ok=True)
        try:
            os.startfile(d)  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", d])

    def on_clear(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.progress_var.set(0)
        self.status_var.set("就绪")

    def _ua(self):
        from .util import UA, UA_WECHAT
        v = self.ua_var.get()
        if v == "微信内置浏览器":
            return UA_WECHAT
        if v == "桌面 Chrome":
            return UA
        return None

    def _busy(self, busy: bool):
        self.btn_grab.configure(state="disabled" if busy else "normal")
        self.url_entry.configure(state="disabled" if busy else "normal")

    def on_probe(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showinfo("提示", "请先填写视频链接")
            return
        if self.worker and self.worker.is_alive():
            return
        self._busy(True)
        self.status_var.set("探测中…")

        def run():
            log = Logger(self._sink)
            try:
                items = probe_only(url, log=log, cookie=self.cookie_var.get().strip() or None,
                                   ua=self._ua())
                if not items:
                    self.q.put(("log", "未发现视频源", "WARN"))
                else:
                    for i, it in enumerate(items, 1):
                        self.q.put(("log", f"  [{i}] {it.kind:<5} {it.source:<20} {it.url}",
                                    "OK"))
            except Exception as e:
                self.q.put(("log", f"探测异常: {e}", "ERROR"))
            finally:
                self.q.put(("done", True, "探测结束", ""))

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def on_grab(self):
        url = self.url_var.get().strip().strip('"').strip("'")
        if not url:
            messagebox.showinfo("提示", "请先填写视频链接，或选择一个本地视频文件")
            return
        # 本地文件（小程序缓存等）直接转码，不需要网络
        if not url.lower().startswith(("http://", "https://")) and not os.path.isfile(url):
            messagebox.showinfo("提示", "请输入 http(s):// 开头的链接，或已存在的本地视频文件路径")
            return
        if self.worker and self.worker.is_alive():
            return
        out_dir = self.out_dir.get().strip() or os.path.join(
            os.path.expanduser("~"), "Downloads", "老张的视频下载器")
        os.makedirs(out_dir, exist_ok=True)
        self._busy(True)
        self.progress_var.set(0)
        self.status_var.set("开始…")
        self._log(f"\n=== 开始抓取: {url} ===")

        def run():
            log = Logger(self._sink)
            prog = Progress(lambda d, t, s: self.q.put(("progress", d, t, s)))
            try:
                r = grab(url, out_dir, log=log, cookie=self.cookie_var.get().strip() or None,
                         ua=self._ua(), progress=prog, all_matches=self.all_var.get())
                if r.ok:
                    self.q.put(("log", f"成功: {r.path}", "OK"))
                    self.q.put(("done", True, "完成", r.path))
                else:
                    self.q.put(("log", f"失败: {r.message}", "ERROR"))
                    self.q.put(("done", False, r.message, ""))
            except Exception as e:
                self.q.put(("log", f"异常: {e}", "ERROR"))
                self.q.put(("done", False, str(e), ""))

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _finish(self, ok: bool, msg: str, path: str):
        self._busy(False)
        if ok:
            self.progress_var.set(100)
            self.status_var.set(f"完成 — {path}")
        else:
            self.status_var.set(f"失败 — {msg}")

    # ---------- 嗅探代理 ----------
    def on_sniff_toggle(self):
        if getattr(self, "sniff_sess", None) and self.sniff_sess.running:
            self._stop_sniff()
        else:
            self._start_sniff()

    def _start_sniff(self):
        from . import certs
        from .sniffer import SniffSession

        try:
            port = int(self.port_var.get().strip() or "8888")
        except ValueError:
            messagebox.showinfo("提示", "端口必须是数字")
            return
        out_dir = self.out_dir.get().strip() or os.path.join(
            os.path.expanduser("~"), "Downloads", "老张的视频下载器")
        os.makedirs(out_dir, exist_ok=True)

        ca_crt, _ = certs.ensure_ca()
        log = Logger(self._sink)

        def on_media(item):
            self.q.put(("log", f"[发现] {item.kind:<5} {item.url[:110]}", "OK"))

        def on_done(ok, path, item):
            if ok:
                self.q.put(("log", f"[已保存] {path}", "OK"))
            else:
                self.q.put(("log", f"[下载失败] {path}", "ERROR"))

        def on_progress(done, total, stage):
            self.q.put(("sniff_progress", done, total, stage))

        sess = SniffSession(out_dir, port=port, auto_download=True,
                            log=log, on_media=on_media, on_done=on_done,
                            on_progress=on_progress)
        ok, msg = sess.start()
        if not ok:
            self._log(f"[嗅探] 启动失败: {msg}", "ERROR")
            messagebox.showerror("嗅探启动失败", msg)
            return
        self.sniff_sess = sess
        self.btn_sniff.configure(text="■  停止嗅探代理")
        self.sniff_var.set(f"运行中 127.0.0.1:{port}")
        self._log(f"[嗅探] 代理已启动: 127.0.0.1:{port}", "OK")
        self._log(f"[嗅探] 根 CA: {ca_crt}")
        self._log("[嗅探] 请把根 CA 安装到受信任根证书，并把微信/系统代理设为 "
                  f"127.0.0.1:{port}")

    def _stop_sniff(self):
        sess = getattr(self, "sniff_sess", None)
        if sess:
            try:
                sess.stop()
            except Exception:
                pass
        self.sniff_sess = None
        self.btn_sniff.configure(text="▶  启动嗅探代理")
        self.sniff_var.set("未启动")
        self._log("[嗅探] 代理已停止", "WARN")

    def on_install_ca(self):
        """把根 CA 安装到当前用户的受信任根证书颁发机构。"""
        from . import certs
        ca_crt, _ = certs.ensure_ca()
        try:
            ok, msg = certs.install_ca_windows()
            if ok:
                self._log(f"[嗅探] 根 CA 已安装: {ca_crt}", "OK")
                messagebox.showinfo("完成", "根 CA 已安装到受信任根证书颁发机构。\n"
                                            "现在可以设置代理并抓取 HTTPS 流量。")
            else:
                self._log(f"[嗅探] CA 安装失败: {msg}", "ERROR")
                messagebox.showerror("安装失败", msg or "certutil 返回非 0")
        except Exception as e:
            self._log(f"[嗅探] CA 安装异常: {e}", "ERROR")
            messagebox.showerror("安装失败", str(e))

    def on_open_ca_dir(self):
        from . import certs
        ca_crt, _ = certs.ensure_ca()
        d = os.path.dirname(ca_crt)
        try:
            os.startfile(d)  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", d])


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
