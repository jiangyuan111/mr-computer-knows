# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置 —— Computer-TELL-you-who-you-are

用法（仓库根目录）::

    python -m PyInstaller --noconfirm --clean tools/app.spec

或直接双击 ``tools/build.bat``（推荐，它会先自检 Python 与 tkinter）。

为什么用 spec 而不是一串命令行参数
------------------------------------------------
体积优化里有两件事命令行参数表达不了：

1. ``excludes=["_hashlib"]``——命令行能传，但单独传没意义，见下；
2. **剔除 PyInstaller 自动收集的 Tcl 数据文件**——只能在 Analysis 之后动
   ``a.datas``，命令行没有这个入口。

所以把规则固化进 spec，任何人 clone 下来双击 build.bat 都能复现同样的体积。

体积从哪省下来的（11.1 MB → 8.3 MB，−25%）
------------------------------------------------
**第一刀 5 MB，是真正的意外收获。** 包里混进了 ``libcrypto-3.dll``（4.99 MB），
可本程序零网络、连 ``import ssl`` 都没有。它是这样被绕进来的::

    tempfile（复制 sqlite 文件要用）
       └─ random └─ hashlib └─ _hashlib.pyd ──► libcrypto-3.dll

``hashlib`` 在缺 C 加速版时自带纯 Python 兜底实现，``random`` / ``tempfile``
照常工作，所以直接排除 ``_hashlib``。

**第二刀是 Tcl 的多语言数据**，从 4.4 MB 降到 0.68 MB：

===========================  =========  ================================
目录                          原始体积   用途（本程序都用不到）
===========================  =========  ================================
``_tcl_data/tzdata``          2.1 MB     Tcl ``clock`` 命令的时区名表
``_tcl_data/encoding``×82     1.7 MB     各国字符编码换算表，只留 7 张
``_tcl_data/msgs``            353 KB     Tcl 内部错误的多语言翻译
``tcl8/*/tcltest``            110 KB     Tcl 自带测试框架
===========================  =========  ================================

Tk 内部一律走 Unicode，显示中文不依赖这些编码表。

**第三刀 ``optimize=2``** 再省 284 KB：编译字节码时去掉 docstring 与 assert。
本仓库零第三方依赖，唯一一处 ``assert`` 是类型收窄
（``assert self._proc.stdout is not None``），去掉无副作用。

不做什么
------------------------------------------------
不用 UPX 加壳。它还能再压到约 7.2 MB，但 UPX 是恶意软件的常用壳，
会让杀毒软件误报率显著上升——对公开项目是负分。
"""

import os

# PyInstaller 执行 spec 时会注入 SPECPATH；用 python 直接跑本文件时退化为 __file__。
_HERE = globals().get("SPECPATH") or os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)  # 仓库根目录


# ────────────────────────────────────────────────────────────────────
# 一、分析：排除被间接引入、但本程序用不到的 C 扩展
# ────────────────────────────────────────────────────────────────────

EXCLUDES = ["_hashlib"]

a = Analysis(
    [os.path.join(ROOT, "code", "app.py")],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=2,
)


# ────────────────────────────────────────────────────────────────────
# 二、裁剪 Tcl/Tk 运行时数据
# ────────────────────────────────────────────────────────────────────
# 保留的编码表：UTF-8 与系统 ANSI（中文 GBK 系、西文 CP1252）——
# 其余 75 张是日韩、阿拉伯、希伯来、EBCDIC 等，本程序永远用不到。
KEEP_ENCODINGS = frozenset(
    {
        "utf-8.enc",
        "utf8.enc",
        "ascii.enc",
        "iso8859-1.enc",
        "cp936.enc",     # 简体中文 GBK
        "gb2312.enc",
        "gb12345.enc",
        "gb1988.enc",
        "cp1252.enc",    # 西欧
        "unicode.enc",
    }
)


def _keep(name: str) -> bool:
    """判断某个打包条目要不要保留。"""
    low = name.replace("\\", "/").lower()

    # 时区库：只服务于 Tcl clock 命令的 %Z
    if "/tzdata" in low:
        return False
    # 国际化消息：Tcl 内部错误文本，tkinter 不会展示
    if "/msgs/" in low:
        return False
    # 编码表白名单。注意 datas 里的键是相对路径（无前导 /），
    # 写成 "/_tcl_data/encoding/" 会静默匹配失败——这个坑踩过一次。
    if "tcl_data/encoding/" in low:
        return os.path.basename(low) in KEEP_ENCODINGS
    # Tcl 自带的测试框架
    if "tcltest" in low:
        return False
    return True


_before = len(a.datas) + len(a.binaries)
a.datas = [d for d in a.datas if _keep(d[0])]
a.binaries = [d for d in a.binaries if _keep(d[0])]
_dropped = _before - (len(a.datas) + len(a.binaries))
print(f"[build] bundled entries: {_before} -> {_before - _dropped} (dropped {_dropped})")


# ────────────────────────────────────────────────────────────────────
# 三、打包为单文件 exe
# ────────────────────────────────────────────────────────────────────

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Computer-TELL-you-who-you-are",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,               # 见文件头「不做什么」
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,           # 图形界面程序，不弹控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
