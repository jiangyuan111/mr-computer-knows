#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py — 本机画像素材生成器（图形界面）

把 msime_extract.py / browser_extract.py 两个采集器包成一层图形界面：
勾选数据源 → 点「生成 MD」 → 得到一份可直接喂给 AI 的 markdown。

设计原则
------------------------------------------------
1. **纯标准库**：tkinter，和两个采集器保持同一标准，零依赖。
2. **界面层不重写采集逻辑**：以子进程方式调用两个脚本，
   复用它们的自动探测与降级能力；只在自己的线程里收日志、拼结果。
3. **零网络请求**：本文件不含 socket / urllib.request / http 调用。
4. **只读**：不修改任何原始数据，只写你指定的 md。

两源如何合成一份 md
------------------------------------------------
    python msime_extract.py          -o 画像.md      # 带 prompt 头 + 词库数据
    python browser_extract.py --no-prompt -o part2.tmp.md   # 纯数据段
    → 本程序把 part2 追加到 画像.md 后面，并补一段跨源分析边界说明

两个采集器各自的 prompt 头是分开写的（一个讲词库、一个讲浏览记录），
直接 merge 会出现「第二部分没有分析指示」的问题，所以这里自己补。

用法
------------------------------------------------
    python app.py

已知限制
------------------------------------------------
- 只做 Windows 上的常见场景；其他平台采集器本身也支持，但未验证。
- 采集在子进程里跑，界面只负责调度；子进程异常退出时以退出码判断。
- 不支持预览渲染（不内置 markdown 渲染器），生成后用系统默认程序打开。
"""

from __future__ import annotations

import ctypes
import io
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

# ──────────────────────────────────────────────────────────────────────
# 零、环境与常量
# ──────────────────────────────────────────────────────────────────────

# 打包成 exe 后 __file__ 指向解包临时目录，不能拿来当程序位置；
# 用户看到的「程序所在目录」永远是 exe 自己那一层。
FROZEN = bool(getattr(sys, "frozen", False))
HERE = Path(__file__).resolve().parent
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else HERE
IS_WIN = os.name == "nt"


def _ensure_stdio() -> None:
    """把打包后的 stdout/stderr 统一成 UTF-8 文本流。

    打包成 exe 有两个坑，源码运行时都不会遇到：

    1. **windowed 模式下 sys.stdout 可能是 None**。主进程无所谓（日志走
       队列），但本 exe 还会被自己当子进程调用，那时 fd 1 是父进程给的
       管道 —— 不重开的话采集器的 print 全部丢失，界面一个进度都看不到。
    2. **PYTHONIOENCODING 对 frozen exe 无效**（它不是解释器）。子进程的
       stdout 会按系统 locale 走 GBK，界面按 UTF-8 读 → 满屏乱码。

    所以这里不看 sys.stdout 是否存在，而是直接按 fd 重开成 UTF-8。
    fd 不可用（真正的 GUI 主进程）就退到 devnull，保证 print 不炸。
    """
    if not FROZEN:
        return
    for name, fd in (("stdout", 1), ("stderr", 2)):
        try:
            raw = os.fdopen(os.dup(fd), "wb")
            setattr(sys, name, io.TextIOWrapper(raw, encoding="utf-8",
                                                errors="replace",
                                                line_buffering=True))
        except OSError:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def _dispatch_internal(argv: list[str]) -> int | None:
    """exe 兼作两个采集器的入口。

    打包后没有 .py 文件可以交给 subprocess 去跑，所以用同一个可执行
    文件加内部开关：

        exe --run-ime -o 画像.md
        exe --run-brw -o part2.md --no-prompt

    返回 None 表示这不是内部命令，继续启动图形界面。
    """
    if not argv or argv[0] not in ("--run-ime", "--run-brw"):
        return None
    which, rest = argv[0], argv[1:]
    saved = sys.argv
    try:
        sys.argv = ["msime_extract.py" if which == "--run-ime"
                    else "browser_extract.py"] + rest
        if which == "--run-ime":
            import msime_extract
            return msime_extract.main()
        import browser_extract
        return browser_extract.main()
    finally:
        sys.argv = saved


def default_out_dir() -> Path:
    """生成物的默认落点。

    源码运行时：程序目录下的「输出」文件夹（不存在就建），产物不混进源码树；
    打包成 exe 后：就写 exe 旁边 —— 解压到哪就在哪，行为可预测。
    两处都不写系统目录，也不需要管理员权限。
    """
    if FROZEN:
        return APP_DIR
    out = HERE / "输出"
    try:
        out.mkdir(exist_ok=True)
    except OSError:
        return HERE          # 目录不可写时退回程序目录，不让程序直接崩
    return out


def collector_cmd(which: str) -> list[str]:
    """构造采集器命令行。打包态跑自己，源码态跑同目录的 .py。"""
    if FROZEN:
        return [sys.executable, "--run-ime" if which == "ime" else "--run-brw"]
    name = "msime_extract.py" if which == "ime" else "browser_extract.py"
    return [sys.executable, "-u", str(HERE / name)]

# prompt 头统一由 prompt_head.py 提供（和两个采集器共用同一份）
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

# 子进程：不弹黑框
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

APP_TITLE = "画像素材生成器"
APP_SUB = "只在本地读取 · 零网络请求 · 不写入任何原始数据"

# 全局缩放系数（高 DPI 下把像素尺寸等比放大）
SCALE = 1.0


def px(n: float) -> int:
    """把设计稿上的像素值换算成当前 DPI 下的实际像素。"""
    return max(1, int(round(n * SCALE)))


# ──────────────────────────────────────────────────────────────────────
# 一、主题
# ──────────────────────────────────────────────────────────────────────

class C:
    BG        = "#16171a"   # 窗口底色
    CARD      = "#1e1f23"   # 卡片
    CARD2     = "#26272c"   # 卡片内输入框
    BORDER    = "#31333a"   # 描边
    TEXT      = "#e6e8eb"   # 主文字
    MUTED     = "#8b909a"   # 次文字
    FAINT     = "#5c616b"   # 更弱的文字
    ACCENT    = "#4d8dff"   # 强调色
    ACCENT_HI = "#6ba0ff"   # 强调色 hover
    OK        = "#3ddc9a"
    WARN      = "#f2c14e"
    ERR       = "#ff6b6b"
    LOG_BG    = "#121316"


FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


# ──────────────────────────────────────────────────────────────────────
# 二、拨杆开关（tkinter 无原生控件，用 Canvas 画）
# ──────────────────────────────────────────────────────────────────────

class Switch(tk.Canvas):
    """
    iOS 风格拨杆。

    为什么不用 Checkbutton：原生复选框在深色主题下由系统绘制，
    bg 改了也不生效，会突兀地亮一块白底。Canvas 自绘可控。
    """

    def __init__(self, master, variable: tk.BooleanVar,
                 bg: str = None, command=None):
        # 注意：不能用 self._w / self._h，tkinter 的 Misc 用 _w 存 widget 路径名，
        # 赋值会被 Tk 内部覆盖成字符串，之后做算术直接 TypeError。
        self._sw, self._sh = px(44), px(24)
        super().__init__(
            master, width=self._sw, height=self._sh,
            bg=bg or master["bg"], highlightthickness=0, bd=0, cursor="hand2",
        )
        self.var = variable
        self.command = command
        self._pos = 1.0 if variable.get() else 0.0   # 0=off 1=on，用于插值
        self._anim = None
        self._enabled = True
        self.bind("<Button-1>", self._on_click)
        self._draw()

    # -- 绘制 --
    @staticmethod
    def _mix(c1: str, c2: str, t: float) -> str:
        a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
        return "#" + "".join(f"{int(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))

    def _draw(self) -> None:
        self.delete("all")
        w, h, t = self._sw, self._sh, self._pos
        r = h / 2
        # 禁用时只是压暗，形状不变——用底色盖块会像个洞
        on_col = C.ACCENT if self._enabled else self._mix(C.BORDER, C.ACCENT, 0.25)
        track = self._mix(C.BORDER, on_col, t)
        knob = "#ffffff" if self._enabled else "#9aa0aa"
        # 胶囊：左右两个半圆 + 中间矩形
        self.create_oval(0, 0, 2 * r, h, fill=track, outline=track)
        self.create_oval(w - 2 * r, 0, w, h, fill=track, outline=track)
        self.create_rectangle(r * 0.6, 0, w - r * 0.6, h, fill=track, outline=track)
        # 滑块
        pad = px(3)
        d = h - 2 * pad
        x = pad + (w - d - 2 * pad) * t
        self.create_oval(x, pad, x + d, pad + d, fill=knob, outline="")

    def _animate_to(self, target: float) -> None:
        if self._anim is not None:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
            self._anim = None

        def step():
            delta = target - self._pos
            if abs(delta) < 0.02:
                self._pos = target
                self._draw()
                self._anim = None
                return
            self._pos += delta * 0.45
            self._draw()
            self._anim = self.after(16, step)

        step()

    # -- 交互 --
    def _on_click(self, _evt=None) -> None:
        if not self._enabled:
            return
        self.var.set(not self.var.get())
        self._animate_to(1.0 if self.var.get() else 0.0)
        if self.command:
            self.command()

    def set_enabled(self, on: bool) -> None:
        self._enabled = on
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()


# ──────────────────────────────────────────────────────────────────────
# 三、主应用
# ──────────────────────────────────────────────────────────────────────

class App(tk.Tk):

    STEPS_IME = "输入法词库"
    STEPS_BRW = "浏览器历史"

    def __init__(self):
        super().__init__()

        # 缩放必须在建任何控件之前定下来：tk 的 point→pixel 换算在控件创建时就固化了，
        # 之后改 scaling 对已存在的字体无效。px() 读的全局 SCALE 同理。
        self._apply_scaling()

        self.title(APP_TITLE)
        self.configure(bg=C.BG)
        self.minsize(px(660), px(700))

        # 状态
        self.q: queue.Queue = queue.Queue()
        self._proc: subprocess.Popen | None = None
        self._running = False
        self._aborting = False
        self._closing = False
        self._poll_id = None
        self._hide_id = None
        self._last_out: Path | None = None

        # 变量
        self.var_ime = tk.BooleanVar(value=True)
        self.var_brw = tk.BooleanVar(value=True)
        self.var_days = tk.StringVar(value="全部记录")
        self.var_out = tk.StringVar(value=str(default_out_dir() / "画像.md"))

        # 探测结果文案（异步填充）
        self._probe_ime = "正在检测…"
        self._probe_brw = "正在检测…"

        self._init_style()
        self._build()
        self._center()
        self.update_idletasks()
        self._dark_titlebar()

        # 启动即开始探测，但不阻塞界面
        threading.Thread(target=self._probe, daemon=True).start()
        self._poll_id = self.after(60, self._poll)
        self._log(f"工作目录：{APP_DIR}", "faint")
        self._log("准备就绪。选择数据源后点「生成 MD」。", "info")

    # ── 基础设置 ──
    def _apply_scaling(self) -> None:
        """
        按真实 DPI 设定 tk 缩放与像素系数。

        两个通道要分别处理：
          - 字体：tk 的 scaling 管（point → pixel）
          - Canvas / padding 这类裸像素：px() 用全局 SCALE 手动乘
        两者都必须在建控件之前完成。
        """
        global SCALE
        try:
            dpi = self.winfo_fpixels("1i")
        except Exception:
            dpi = 96.0
        if not (72 <= dpi <= 480):
            dpi = 96.0
        try:
            self.tk.call("tk", "scaling", dpi / 72.0)
        except Exception:
            pass
        SCALE = dpi / 96.0

    def _init_style(self) -> None:
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure("TSizegrip", background=C.BG)
        # 滚动条：clam 主题可完全改色，Windows 原生样式不行
        st.configure("Dark.Vertical.TScrollbar",
                     background=C.BORDER, troughcolor=C.LOG_BG,
                     bordercolor=C.LOG_BG, arrowcolor=C.MUTED,
                     darkcolor=C.BORDER, lightcolor=C.BORDER,
                     relief="flat", arrowsize=px(8), width=px(9))
        st.map("Dark.Vertical.TScrollbar",
               background=[("active", C.FAINT)])
        # 下拉框
        st.configure("Dark.TCombobox",
                     fieldbackground=C.CARD2, background=C.CARD2,
                     foreground=C.TEXT, arrowcolor=C.MUTED,
                     bordercolor=C.BORDER, lightcolor=C.CARD2,
                     darkcolor=C.CARD2, selectbackground=C.CARD2,
                     selectforeground=C.TEXT, padding=px(4))
        st.map("Dark.TCombobox",
               fieldbackground=[("readonly", C.CARD2)],
               foreground=[("readonly", C.TEXT)],
               background=[("active", C.CARD2)],
               bordercolor=[("focus", C.ACCENT)])
        # 进度条
        st.configure("Dark.Horizontal.TProgressbar",
                     troughcolor=C.CARD2, background=C.ACCENT,
                     bordercolor=C.CARD2, lightcolor=C.ACCENT,
                     darkcolor=C.ACCENT, thickness=px(3))
        # 下拉列表（Listbox 走 option 数据库，只能全局设）
        self.option_add("*TCombobox*Listbox.background", C.CARD2)
        self.option_add("*TCombobox*Listbox.foreground", C.TEXT)
        self.option_add("*TCombobox*Listbox.selectBackground", C.ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.borderWidth", "0")

    def _center(self) -> None:
        w, h = px(720), px(790)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - px(20))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _dark_titlebar(self) -> None:
        """
        把 Windows 原生标题栏改成深色。

        tkinter 画不了标题栏，但 DWM 支持：属性 20 是 Win10 20H1+/Win11 的
        DWMWA_USE_IMMERSIVE_DARK_MODE，早期版本用 19。两个都试一遍。
        失败就算了，只是标题栏保持白色，不影响功能。
        """
        if not IS_WIN:
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            value = ctypes.c_int(1)
            for attr in (20, 19):
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
                )
        except Exception:
            pass

    # ── 构建界面 ──
    def _build(self) -> None:
        root = tk.Frame(self, bg=C.BG)
        root.pack(fill="both", expand=True, padx=px(22), pady=px(18))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)     # 日志区吃掉剩余高度

        self._build_header(root)
        self._build_sources(root)
        self._build_output(root)
        self._build_action(root)
        self._build_log(root)

    def _build_header(self, p) -> None:
        f = tk.Frame(p, bg=C.BG)
        f.grid(row=0, column=0, sticky="ew", pady=(0, px(16)))

        tk.Label(f, text=APP_TITLE, bg=C.BG, fg=C.TEXT,
                 font=(FONT_UI, 17, "bold")).pack(anchor="w")
        tk.Label(f, text=APP_SUB, bg=C.BG, fg=C.MUTED,
                 font=(FONT_UI, 9)).pack(anchor="w", pady=(px(3), 0))

    def _card(self, parent, title: str, extra: str = "") -> tk.Frame:
        """带 1px 描边的卡片容器：外层做边框，内层做填充。"""
        outer = tk.Frame(parent, bg=C.BORDER)
        inner = tk.Frame(outer, bg=C.CARD)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(inner, bg=C.CARD)
        head.pack(fill="x", padx=px(16), pady=(px(12), px(2)))
        tk.Label(head, text=title, bg=C.CARD, fg=C.FAINT,
                 font=(FONT_UI, 9, "bold")).pack(side="left")
        if extra:
            tk.Label(head, text=extra, bg=C.CARD, fg=C.FAINT,
                     font=(FONT_UI, 8)).pack(side="right")
        return inner

    def _build_sources(self, p) -> None:
        card = self._card(p, "数据源", "至少选一个")
        card.master.grid(row=1, column=0, sticky="ew")

        # ---- 输入法 ----
        row1 = tk.Frame(card, bg=C.CARD)
        row1.pack(fill="x", padx=px(16), pady=(px(6), px(10)))
        self.sw_ime = Switch(row1, self.var_ime, bg=C.CARD,
                             command=lambda: self._log_switch("输入法词库", self.var_ime))
        self.sw_ime.pack(side="left", pady=px(4))

        txt1 = tk.Frame(row1, bg=C.CARD)
        txt1.pack(side="left", padx=(px(14), 0), fill="x", expand=True)
        tk.Label(txt1, text="输入法记录", bg=C.CARD, fg=C.TEXT,
                 font=(FONT_UI, 11, "bold")).pack(anchor="w")
        self.lbl_ime = tk.Label(txt1, text=self._probe_ime, bg=C.CARD, fg=C.MUTED,
                                font=(FONT_UI, 9), anchor="w", justify="left")
        self.lbl_ime.pack(anchor="w", pady=(px(2), 0))

        sep = tk.Frame(card, bg=C.BORDER, height=1)
        sep.pack(fill="x", padx=px(16))

        # ---- 浏览器 ----
        row2 = tk.Frame(card, bg=C.CARD)
        row2.pack(fill="x", padx=px(16), pady=(px(10), px(14)))
        self.sw_brw = Switch(row2, self.var_brw, bg=C.CARD,
                             command=lambda: self._log_switch("浏览器历史", self.var_brw))
        self.sw_brw.pack(side="left", pady=px(4))

        txt2 = tk.Frame(row2, bg=C.CARD)
        txt2.pack(side="left", padx=(px(14), 0), fill="x", expand=True)
        tk.Label(txt2, text="浏览器记录", bg=C.CARD, fg=C.TEXT,
                 font=(FONT_UI, 11, "bold")).pack(anchor="w")
        self.lbl_brw = tk.Label(txt2, text=self._probe_brw, bg=C.CARD, fg=C.MUTED,
                                font=(FONT_UI, 9), anchor="w", justify="left")
        self.lbl_brw.pack(anchor="w", pady=(px(2), 0))

    def _build_output(self, p) -> None:
        card = self._card(p, "输出", "生成一个 md 文件")
        card.master.grid(row=2, column=0, sticky="ew", pady=(px(12), 0))

        # 路径行
        row = tk.Frame(card, bg=C.CARD)
        row.pack(fill="x", padx=px(16), pady=(px(8), px(6)))

        # 注意 pack 顺序：先占右边的按钮，再让输入框吃掉剩余宽度。
        # 反过来的话 expand=True 的输入框会把按钮顶出可视区（实测过）。
        self.btn_browse = self._small_button(row, "浏览", self._on_browse)
        self.btn_browse.pack(side="right", padx=(px(8), 0))

        box = tk.Frame(row, bg=C.CARD2)
        box.pack(side="left", fill="x", expand=True)
        self.e_out = tk.Entry(
            box, textvariable=self.var_out, bg=C.CARD2, fg=C.TEXT,
            insertbackground=C.TEXT, relief="flat", bd=0,
            font=(FONT_UI, 9), highlightthickness=px(1),
            highlightbackground=C.BORDER, highlightcolor=C.ACCENT,
        )
        self.e_out.pack(fill="x", padx=px(8), pady=px(6))

        # 选项行
        opt = tk.Frame(card, bg=C.CARD)
        opt.pack(fill="x", padx=px(16), pady=(0, px(12)))

        tk.Label(opt, text="时间范围", bg=C.CARD, fg=C.MUTED,
                 font=(FONT_UI, 9)).pack(side="left")
        self.cb_days = ttk.Combobox(
            opt, textvariable=self.var_days, state="readonly",
            values=["全部记录", "最近 30 天", "最近 90 天", "最近一年"],
            style="Dark.TCombobox", font=(FONT_UI, 9), width=10,
        )
        self.cb_days.pack(side="left", padx=(px(8), 0))
        tk.Label(opt, text="（仅对浏览器生效）", bg=C.CARD, fg=C.FAINT,
                 font=(FONT_UI, 8)).pack(side="left", padx=(px(6), 0))

    def _build_action(self, p) -> None:
        f = tk.Frame(p, bg=C.BG)
        f.grid(row=3, column=0, sticky="ew", pady=(px(14), px(10)))

        self.btn_run = tk.Button(
            f, text="生成 MD", command=self._on_generate,
            bg=C.ACCENT, fg="#ffffff", activebackground=C.ACCENT_HI,
            activeforeground="#ffffff", relief="flat", bd=0,
            font=(FONT_UI, 11, "bold"), cursor="hand2",
            highlightthickness=0,
        )
        self.btn_run.pack(fill="x", ipady=px(7))
        self.btn_run.bind("<Enter>", lambda e: self._hover(True))
        self.btn_run.bind("<Leave>", lambda e: self._hover(False))

        self.pb = ttk.Progressbar(f, style="Dark.Horizontal.TProgressbar",
                                  mode="determinate", maximum=100)
        # 平时不显示，运行时才 pack

    def _build_log(self, p) -> None:
        outer = tk.Frame(p, bg=C.BORDER)
        outer.grid(row=4, column=0, sticky="nsew")

        inner = tk.Frame(outer, bg=C.LOG_BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(inner, bg=C.LOG_BG)
        head.pack(fill="x", padx=px(12), pady=(px(8), 0))
        tk.Label(head, text="运行日志", bg=C.LOG_BG, fg=C.FAINT,
                 font=(FONT_UI, 8, "bold")).pack(side="left")

        self.btn_open = tk.Label(head, text="打开所在文件夹", bg=C.LOG_BG,
                                 fg=C.ACCENT, font=(FONT_UI, 8, "underline"),
                                 cursor="hand2")
        self.btn_open.bind("<Button-1>", lambda e: self._open_folder())

        body = tk.Frame(inner, bg=C.LOG_BG)
        body.pack(fill="both", expand=True, padx=px(4), pady=(px(2), px(4)))

        self.txt = tk.Text(
            body, bg=C.LOG_BG, fg=C.MUTED, insertbackground=C.TEXT,
            relief="flat", bd=0, font=(FONT_MONO, 9), wrap="char",
            padx=px(8), pady=px(4), highlightthickness=0, state="disabled",
            height=8,   # 行数；默认 24 行会把窗口请求高度顶到 880px 以上
        )
        sb = ttk.Scrollbar(body, orient="vertical", command=self.txt.yview,
                           style="Dark.Vertical.TScrollbar")
        self.txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True)

        self.txt.tag_configure("info", foreground=C.MUTED)
        self.txt.tag_configure("faint", foreground=C.FAINT)
        self.txt.tag_configure("cmd", foreground=C.ACCENT)
        self.txt.tag_configure("ok", foreground=C.OK)
        self.txt.tag_configure("warn", foreground=C.WARN)
        self.txt.tag_configure("err", foreground=C.ERR)

    def _small_button(self, parent, text: str, cmd) -> tk.Label:
        """
        链接样式的小按钮。

        底色必须比输入框亮一档：两者都用 CARD2 时，按钮和输入框会在视觉上
        连成一整条，看起来像根本没有按钮（第一版就是这样，截图里找不到）。
        """
        lbl = tk.Label(parent, text=text, bg=C.BORDER, fg=C.TEXT,
                       font=(FONT_UI, 9), padx=px(12), pady=px(6),
                       cursor="hand2")
        lbl.bind("<Button-1>", lambda e: cmd())
        lbl.bind("<Enter>", lambda e: lbl.configure(fg="#ffffff", bg=C.FAINT))
        lbl.bind("<Leave>", lambda e: lbl.configure(fg=C.TEXT, bg=C.BORDER))
        return lbl

    def _hover(self, on: bool) -> None:
        if self._running:
            return
        self.btn_run.configure(bg=C.ACCENT_HI if on else C.ACCENT)

    # ── 探测数据源（后台线程）──
    def _probe(self) -> None:
        ime_txt = "未检测到（需要安装微软拼音并开启自学习）"
        brw_txt = "未检测到浏览器配置"

        try:
            sys.path.insert(0, str(HERE))
            import msime_extract as M
            files = M.discover_files(False)
            if files:
                total = sum(f.size for f in files)
                kinds = sorted({f.kind for f in files if f.kind in ("IH", "UDL")})
                ime_txt = f"检测到 {len(files)} 个文件 · {total / 1024:.0f} KB · {'/'.join(kinds)}"
        except Exception as e:                                        # noqa: BLE001
            ime_txt = f"检测失败：{e.__class__.__name__}"

        try:
            sys.path.insert(0, str(HERE))
            import browser_extract as B
            profs = B.discover_profiles()
            if profs:
                names = sorted({p.browser for p in profs})
                brw_txt = f"检测到 {' / '.join(names)} · {len(profs)} 个配置"
        except Exception as e:                                        # noqa: BLE001
            brw_txt = f"检测失败：{e.__class__.__name__}"

        # 走队列而不是 self.after：tkinter 控件只能由创建它的主线程碰，
        # 从工作线程直接调 after / configure 会有竞态。
        self.q.put(("probe", ime_txt, brw_txt))

    def _apply_probe(self, ime_txt: str, brw_txt: str) -> None:
        self._probe_ime, self._probe_brw = ime_txt, brw_txt
        self.lbl_ime.configure(text=ime_txt)
        self.lbl_brw.configure(text=brw_txt)
        # 探不到就默认关掉，避免用户第一次点下去必然失败
        if ime_txt.startswith("未检测到") or ime_txt.startswith("检测失败"):
            self.var_ime.set(False)
            self.sw_ime._animate_to(0.0)
        if brw_txt.startswith("未检测到") or brw_txt.startswith("检测失败"):
            self.var_brw.set(False)
            self.sw_brw._animate_to(0.0)

    # ── 日志 ──
    def _log(self, text: str, tag: str = "info") -> None:
        self.txt.configure(state="normal")
        self.txt.insert("end", text.rstrip() + "\n", tag)
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def _log_switch(self, name: str, var: tk.BooleanVar) -> None:
        self._log(f"{'已启用' if var.get() else '已关闭'}：{name}", "faint")

    def _poll(self) -> None:
        """主线程消费子线程消息。tkinter 控件只能在主线程碰。"""
        if self._closing:
            return
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self._log(msg[1], msg[2])
                elif kind == "probe":
                    self._apply_probe(msg[1], msg[2])
                elif kind == "progress":
                    self._set_progress(msg[1])
                elif kind == "done":
                    self._finish(msg[1], msg[2])
        except queue.Empty:
            pass
        self._poll_id = self.after(60, self._poll)

    def _hide_progress(self) -> None:
        if not self._closing:
            self.pb.pack_forget()

    def destroy(self) -> None:
        """
        关闭前先摘掉排队的 after 回调。

        不这么做的话，窗口销毁后 tk 仍会去执行 _poll，报
        `invalid command name "...._poll"`——功能没影响但是噪音。
        """
        self._closing = True
        for attr in ("_poll_id", "_hide_id"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    self.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, attr, None)
        p = self._proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
        try:
            super().destroy()
        except Exception:
            pass

    def _set_progress(self, pct: float) -> None:
        if not self.pb.winfo_ismapped():
            self.pb.pack(fill="x", pady=(px(8), 0))
        self.pb.configure(mode="determinate", value=max(0, min(100, pct)))

    # ── 交互 ──
    def _on_browse(self) -> None:
        cur = Path(self.var_out.get())
        path = filedialog.asksaveasfilename(
            title="选择输出位置",
            defaultextension=".md",
            initialfile=cur.name,
            initialdir=str(cur.parent) if cur.parent.is_dir() else str(HERE),
            filetypes=[("Markdown", "*.md"), ("所有文件", "*.*")],
        )
        if path:
            self.var_out.set(path)

    def _open_folder(self) -> None:
        target = self._last_out
        if target and target.exists():
            try:
                if IS_WIN:
                    os.startfile(str(target.parent))     # noqa: S606
                else:
                    subprocess.run(["open" if sys.platform == "darwin" else "xdg-open",
                                    str(target.parent)], check=False)
            except Exception as e:                        # noqa: BLE001
                self._log(f"打开失败：{e}", "err")

    def _on_generate(self) -> None:
        if self._running:
            self._abort()
            return

        use_ime = self.var_ime.get()
        use_brw = self.var_brw.get()
        if not use_ime and not use_brw:
            messagebox.showwarning("没有选择数据源", "请至少打开一个数据源。")
            return

        out = Path(self.var_out.get().strip() or (default_out_dir() / "画像.md"))
        if out.suffix.lower() != ".md":
            out = out.with_suffix(".md")
            self.var_out.set(str(out))
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:                            # noqa: BLE001
            messagebox.showerror("输出路径不可用", f"无法创建目录：\n{out.parent}\n\n{e}")
            return

        # 覆盖确认
        if out.exists():
            if not messagebox.askyesno("文件已存在",
                                       f"{out.name} 已存在，会被覆盖。\n继续吗？"):
                return

        self._running = True
        self._aborting = False
        self._last_out = None
        self.btn_run.configure(text="中止", bg=C.BORDER, activebackground=C.BORDER)
        self.sw_ime.set_enabled(False)
        self.sw_brw.set_enabled(False)
        self.cb_days.configure(state="disabled")
        self._set_progress(3)

        days = {"全部记录": 0, "最近 30 天": 30,
                "最近 90 天": 90, "最近一年": 365}.get(self.var_days.get(), 0)

        threading.Thread(target=self._worker, args=(out, use_ime, use_brw, days),
                         daemon=True).start()

    def _abort(self) -> None:
        self._log("正在中止…", "warn")
        self._aborting = True
        p = self._proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass

    # ── 采集流程（子线程）──
    def _emit(self, text: str, tag: str = "info") -> None:
        self.q.put(("log", text, tag))

    def _run_cmd(self, cmd: list[str], env: dict, cwd: str) -> int:
        """跑一个子进程，逐行把输出送进日志队列。返回退出码。"""
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            cwd=cwd, env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        assert self._proc.stdout is not None
        for raw in self._proc.stdout:
            line = raw.rstrip("\r\n")
            if not line.strip():
                continue
            tag = "info"
            low = line.lower()
            if "错误" in line or "失败" in line or "error" in low or "traceback" in low:
                tag = "err"
            elif "警告" in line or "未找到" in line or "跳过" in line:
                tag = "warn"
            elif line.startswith("[完成]") or "完成：" in line:
                tag = "ok"
            self._emit("  " + line, tag)
        code = self._proc.wait()
        self._proc = None
        return code

    def _cleanup_partial(self, out: Path) -> None:
        """
        中止或失败时删掉半成品。

        输入法那一段是先写盘的，如果卡在浏览器阶段被中止，
        留下的是一个只有前半部分、却看起来正常的 md——
        比没有文件更糟，用户会拿它去喂 AI。
        """
        try:
            if out.is_file():
                out.unlink()
                self._emit(f"已删除未完成的 {out.name}", "faint")
        except Exception:
            pass

    def _worker(self, out: Path, use_ime: bool, use_brw: bool, days: int) -> None:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"     # 防止中文输出在管道里乱码
        env["PYTHONUTF8"] = "1"
        env.pop("PYTHONHOME", None)

        py = sys.executable
        ime_py = HERE / "msime_extract.py"
        brw_py = HERE / "browser_extract.py"

        # 子进程的工作目录：打包态不能用 HERE（那是解包临时目录，
        # 主进程一退出就会被删），改用 exe 自己所在的目录。
        work_dir = str(APP_DIR)

        # 临时分段文件（放在输出目录，避免跨盘）
        stem = out.stem
        p_brw = out.with_name(f".{stem}.browser.tmp.md")

        try:
            # 源码运行时才需要检查脚本文件；打包后它们已在 exe 内部
            if not FROZEN:
                for need, path in ((use_ime, ime_py), (use_brw, brw_py)):
                    if need and not path.is_file():
                        self._emit(f"缺少脚本：{path.name}，请确认它和 app.py 在同一目录。", "err")
                        self.q.put(("done", False, None))
                        return

            total_steps = int(use_ime) + int(use_brw)
            step = 0

            # ---- 第一段：输入法 ----
            if use_ime:
                step += 1
                self._emit(f"[{step}/{total_steps}] 输入法词库 → 正在读取…", "cmd")
                self.q.put(("progress", 8))
                code = self._run_cmd(collector_cmd("ime") + ["-o", str(out)],
                                     env, work_dir)
                if code != 0:
                    if self._aborting:
                        self._emit("已中止。", "warn")
                    else:
                        self._emit(f"输入法采集失败（退出码 {code}）。", "err")
                        if code == 2:
                            self._emit("原因通常是：未安装微软拼音，"
                                       "或「词库和自学习」里自学习被关闭。", "warn")
                    self._cleanup_partial(out)
                    self.q.put(("done", False, None))
                    return
                self.q.put(("progress", 55 if use_brw else 92))
                self._emit("输入法部分完成。", "ok")

            # ---- 第二段：浏览器 ----
            if use_brw:
                step += 1
                self._emit(f"[{step}/{total_steps}] 浏览器历史 → 正在读取…", "cmd")
                self.q.put(("progress", 60 if use_ime else 10))
                cmd = collector_cmd("brw") + ["-o", str(p_brw if use_ime else out)]
                # 只有需要自己拼接时才去掉它自带的 prompt 头；
                # 单独输出浏览器时那个头必须留着，否则成品没有分析指示。
                if use_ime:
                    cmd.append("--no-prompt")
                if days:
                    cmd += ["--days", str(days)]
                code = self._run_cmd(cmd, env, work_dir)
                if code != 0:
                    if self._aborting:
                        self._emit("已中止。", "warn")
                    else:
                        self._emit(f"浏览器采集失败（退出码 {code}）。", "err")
                    self._cleanup_partial(out)
                    self.q.put(("done", False, None))
                    return
                self.q.put(("progress", 90))
                self._emit("浏览器部分完成。", "ok")

            # ---- 组装 ----
            self._emit("正在组装最终文件…", "cmd")
            self.q.put(("progress", 94))
            if use_ime and use_brw:
                self._assemble(out, p_brw)
            self.q.put(("progress", 100))
            self.q.put(("done", True, str(out)))

        except Exception as e:                                # noqa: BLE001
            self._emit(f"意外错误：{e.__class__.__name__}: {e}", "err")
            self._cleanup_partial(out)
            self.q.put(("done", False, None))
        finally:
            try:
                if p_brw.is_file():
                    p_brw.unlink()
            except Exception:
                pass

    # ── 组装两份 md ──
    BROWSER_HEAD = """# 第二部分：浏览器历史

> 本部分与第一部分**互相独立采集**，覆盖的时间范围往往不同——浏览器一般只保留
> 最近几十天，而词库能追溯数年。比较两部分的活跃度之前，先确认时间窗是否可比，
> 否则会得出「近期比过去活跃」这类由采样偏差造成的假结论。
>
> 各条的解读边界已在开头总说明里写过，不重复。这里只需额外记住一句：
> **这一部分记录的是「去过哪里」，不是「读过什么」。**

"""

    _DATA_MARK = "# 数据部分"

    def _all_prompt(self) -> str:
        """双源时用的跨源版 prompt。取不到就返回空串（退化为原行为）。"""
        try:
            from prompt_head import build_prompt, SCOPE_ALL
            return build_prompt(SCOPE_ALL)
        except Exception:
            return ""

    def _assemble(self, out: Path, part_browser: Path) -> None:
        """
        把浏览器数据段接到输入法数据段后面，并把开头换成跨源版 prompt。

        为什么不用 `browser_extract.py --merge`：
        merge 只会把数据追加过去，开头仍然是「输入法专用」的指示——
        那份指示完全没提浏览记录该如何解读，也没说两个源冲突时以谁为准。
        双源时那套指示是错的，必须换成跨源版。
        """
        text = out.read_text(encoding="utf-8")
        body = part_browser.read_text(encoding="utf-8").lstrip()

        # 1) 换头：输入法段自带的是「单源版」prompt，双源要换成跨源版
        idx = text.find(self._DATA_MARK)
        if idx > 0:
            head = self._all_prompt()
            if head:
                text = head + text[idx:]

        # 2) 浏览器段：剥掉它自己的「# 数据部分」和那句重复的说明
        if body.startswith(self._DATA_MARK):
            body = body[len(self._DATA_MARK):].lstrip()
            lead = "以下全部为程序自动统计，未经人工修改。"
            if body.startswith(lead):
                body = body[len(lead):].lstrip()

        text = text.rstrip() + "\n\n---\n\n" + self.BROWSER_HEAD + body
        out.write_text(text, encoding="utf-8")

    # ── 收尾 ──
    def _finish(self, ok: bool, path) -> None:
        self._running = False
        self._proc = None
        self.btn_run.configure(text="生成 MD", bg=C.ACCENT,
                               activebackground=C.ACCENT_HI)
        try:
            self.btn_run.configure(cursor="hand2")
        except Exception:
            pass
        self.sw_ime.set_enabled(True)
        self.sw_brw.set_enabled(True)
        self.cb_days.configure(state="readonly")

        if ok and path:
            p = Path(path)
            self._last_out = p
            try:
                size = p.stat().st_size / 1024
                lines = sum(1 for _ in p.open(encoding="utf-8", errors="ignore"))
                self._log("", "info")
                self._log(f"完成：{p}", "ok")
                self._log(f"       {size:.1f} KB · {lines:,} 行", "ok")
                self._log("下一步：把这份 md 整个贴给任意 AI 模型，即可得到画像。", "info")
                self._log("注意：文件里有真实痕迹，不要直接推到公开仓库。", "warn")
            except Exception:
                self._log(f"完成：{p}", "ok")
            self.btn_open.place(relx=1.0, rely=0.5, anchor="e", x=-px(12))
        else:
            self.btn_open.place_forget()
            self._log("已中止，未生成文件。" if self._aborting else "未生成文件。", "err")

        # 进度条收起来，避免静止在 100% 或半途
        self._hide_id = self.after(900, self._hide_progress)


# ──────────────────────────────────────────────────────────────────────
# 四、入口
# ──────────────────────────────────────────────────────────────────────

def _setup_dpi() -> float:
    """
    高 DPI 适配。

    必须在 Tk() 之前声明 DPI 感知，否则 Windows 会把整个窗口位图拉伸，
    界面发虚。声明之后字体由 tk 的 scaling 处理，Canvas 像素尺寸由 px() 处理。
    """
    global SCALE
    if not IS_WIN:
        return 1.0
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # PROCESS_SYSTEM_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if 72 <= dpi <= 480:
            SCALE = dpi / 96.0
    except Exception:
        SCALE = 1.0
    return SCALE


def _dev_capture(app: "App", path: str) -> None:
    """
    开发自检用：抓自己窗口存成 BMP。

    不在产品路径上，仅当环境变量 APP_SHOT 存在时由 main() 调用。
    为什么要自己抓：外部截屏进程和 Tk 的 DPI 虚拟化不一致，
    屏幕坐标对不上，抓出来经常裁偏。同进程内 GetWindowRect 才准。
    """
    try:
        import struct

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        # GA_ROOT=2：拿真正的顶层窗口。GetParent 只往上跳一层，
        # Tk 的 wrapper 有多层，拿到的会是个子窗口，抓出来是别的东西。
        hwnd = user32.GetAncestor(app.winfo_id(), 2)
        r = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        x, y = r.left, r.top
        w, h = r.right - r.left, r.bottom - r.top
        print(f"[shot] hwnd={hwnd} rect=({r.left},{r.top},{r.right},{r.bottom}) "
              f"size={w}x{h}", file=sys.stderr)
        if w <= 0 or h <= 0:
            return

        hdc = user32.GetDC(0)
        mdc = gdi32.CreateCompatibleDC(hdc)
        bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
        gdi32.SelectObject(mdc, bmp)
        # 用 PrintWindow 而不是 BitBlt：BitBlt 是从屏幕 DC 复制，
        # 窗口只要被别的窗口盖住，抓到的就是遮挡物。
        # PW_RENDERFULLCONTENT=2 让窗口把自己渲染出来，不受遮挡影响。
        user32.SetForegroundWindow(hwnd)
        if not user32.PrintWindow(hwnd, mdc, 2):
            gdi32.BitBlt(mdc, 0, 0, w, h, hdc, x, y, 0x00CC0020)

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_long),
                        ("biHeight", ctypes.c_long), ("biPlanes", ctypes.c_uint16),
                        ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_long),
                        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", ctypes.c_uint32),
                        ("biClrImportant", ctypes.c_uint32)]

        bi = BIH()
        bi.biSize = ctypes.sizeof(BIH)
        bi.biWidth, bi.biHeight = w, -h
        bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
        bi.biSizeImage = w * h * 4
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)

        data = buf.raw
        head = b"BM" + struct.pack("<IHHI", 54 + len(data), 0, 0, 54)
        info = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, len(data), 0, 0, 0, 0)
        with open(path, "wb") as f:
            f.write(head + info + data)

        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mdc)
        user32.ReleaseDC(0, hdc)
        print(f"[shot] saved {path} {w}x{h}", file=sys.stderr)
    except Exception as e:                                        # noqa: BLE001
        print(f"[shot] failed: {e}", file=sys.stderr)


def main() -> int:
    # 打包成 windowed exe 后 stdout/stderr 可能是 None，而这个 exe 还会
    # 被自己当采集器调用，必须先把管道接上（详见 _ensure_stdio）。
    _ensure_stdio()

    # 同一个可执行文件兼作采集器入口；不是内部命令才继续开界面
    code = _dispatch_internal(sys.argv[1:])
    if code is not None:
        return code

    # 必须先声明 DPI 感知，再创建 Tk；顺序反了 Windows 会按 96dpi 位图拉伸
    _setup_dpi()
    app = App()

    shot = os.environ.get("APP_SHOT")
    if shot:
        def _do():
            _dev_capture(app, shot)
            app.destroy()
        app.after(1400, _do)

    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
