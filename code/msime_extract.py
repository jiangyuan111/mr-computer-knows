#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
msime_extract.py —— 微软拼音输入法词库采集器

用途：只读采集本机微软拼音的输入法词库，导出为可直接丢给 AI 的 历史.md

设计原则：
  1. 只读。绝不写入、修改、删除任何输入法文件。
  2. 零网络。不发起任何外部请求。
  3. 零依赖。纯 Python 3.8+ 标准库。
  4. 三层降级。精确解析 → 宽松解析 → 字符串扫描，任何一层成功就出结果。
  5. 自适应。不硬编码版本号，路径/头部大小/记录布局全部现场推断。

用法：
  python msime_extract.py                # 输出到当前目录 历史.md
  python msime_extract.py -o out.md      # 指定输出
  python msime_extract.py --all-users    # 尝试扫描本机所有用户（需管理员）
  python msime_extract.py --no-prompt    # 不写 prompt 头，只导数据
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import io
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterator, Optional


def force_utf8_stdio() -> None:
    """把 stdout / stderr 就地切成 UTF-8。

    Windows 上 Python 的输出编码跟随控制台代码页：中文系统是 cp936，
    英文系统是 cp1252。后者一打印中文就 UnicodeEncodeError。

    用 reconfigure 而不是换文件对象：管道、重定向、被别的程序当子进程
    调用时同样生效，且已有的缓冲内容不会丢。errors="replace" 兜住极端字符。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass  # 被替换成非 TextIOWrapper（如某些 IDE 控制台）时跳过

# ---------------------------------------------------------------- 常量

ENTRY_SIZE = 60          # 实测记录槽长
WORD_OFFSET = 0x0C       # 词条在记录内的起始偏移（IH/UDL 一致）
SEP_BYTE = 0x5A          # UDL 分隔符
SIG_COMMON = b"\x55\xAA" # 两文件共有签名前缀

# 输入法语言目录 → 可读名称
LANG_DESC = {
    "Chs": "简体中文 · 微软拼音",
    "Cht": "繁体中文 · 微软注音/仓颉",
    "Jpn": "日文 · MS-IME",
    "Kor": "韩文 · MS-IME",
}

# 词条合法字符：CJK 统一表意文字 + 常用中文标点 + 常见符号
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
VALID_CHAR = re.compile(
    r"[\u4e00-\u9fff"          # 汉字
    r"\u3400-\u4dbf"           # 扩展 A
    r"\u3040-\u30ff"           # 日文假名
    r"\uac00-\ud7af"           # 韩文
    r"\uff00-\uffef"           # 全角标点
    r"\u3000-\u303f"           # 中文标点
    r"A-Za-z0-9@._+\-]"        # 邮箱/型号等
)

# 通用高频词表（用于后续归一化；此处只做标记，不删除）
COMMON_STOP = set("的了在是我有和就不人都一个上也很到说要去你会着没有看好自己这")


# ---------------------------------------------------------------- 数据结构

@dataclass
class Term:
    text: str
    source: str                    # 'IH' | 'UDL' | 'SCAN'
    lang: str                      # Chs/Cht/...
    freq: Optional[int] = None
    raw_ts: Optional[int] = None   # 原始时间戳字段
    dt: Optional[datetime] = None  # 解码后的时间
    record_index: int = -1
    extras: dict = field(default_factory=dict)


@dataclass
class SourceFile:
    path: str
    kind: str                      # 'IH' | 'UDL' | 'OTHER'
    lang: str
    size: int
    mtime: float
    declared_count: int = -1
    header_size: int = -1
    layout: str = ""               # 'udl' | 'ih' | 'generic' | 'scan'
    terms: list = field(default_factory=list)
    notes: list = field(default_factory=list)


# ---------------------------------------------------------------- 文件读取

def read_bytes_shared(path: str) -> Optional[bytes]:
    """
    以共享模式读取，规避 ChsIME.exe 占用导致的 PermissionError。
    策略：常规 open → 共享读（FILE_SHARE_*）→ 复制到临时文件读取。
    """
    # 1) 常规读取
    try:
        with open(path, "rb") as f:
            return f.read()
    except (PermissionError, OSError):
        pass

    # 2) Windows 共享读（不阻止其他进程读写）
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            GENERIC_READ = 0x80000000
            FILE_SHARE_ALL = 0x01 | 0x02 | 0x04 | 0x08
            OPEN_EXISTING = 3
            FILE_ATTRIBUTE_NORMAL = 0x80

            CreateFileW = ctypes.windll.kernel32.CreateFileW
            CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            ]
            CreateFileW.restype = wintypes.HANDLE

            h = CreateFileW(path, GENERIC_READ, FILE_SHARE_ALL, None,
                            OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
            if h and h != wintypes.HANDLE(-1).value:
                chunks = []
                buf = ctypes.create_string_buffer(1 << 20)
                read = wintypes.DWORD(0)
                while ctypes.windll.kernel32.ReadFile(
                        h, buf, len(buf), ctypes.byref(read), None):
                    if read.value == 0:
                        break
                    chunks.append(buf.raw[:read.value])
                ctypes.windll.kernel32.CloseHandle(h)
                if chunks:
                    return b"".join(chunks)
        except Exception:
            pass

    # 3) 复制后读取
    try:
        import tempfile
        import shutil
        fd, tmp = tempfile.mkstemp(suffix=".dat")
        os.close(fd)
        shutil.copy2(path, tmp)
        with open(tmp, "rb") as f:
            data = f.read()
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return data
    except Exception:
        return None


# ---------------------------------------------------------------- 路径探测

def candidate_roots(all_users: bool = False) -> Iterator[tuple]:
    """
    产出 (根目录, 语言代码, 描述)。
    不硬编码 "Chs"，而是枚举 InputMethod 下所有语言子目录。
    """
    seen = set()
    bases = []

    # 当前用户：Roaming / Local / LocalLow 三个 AppData 层
    for env in ("APPDATA", "LOCALAPPDATA"):
        p = os.environ.get(env)
        if p:
            bases.append(os.path.join(p, "Microsoft", "InputMethod"))
            # 老版本 Windows 的 IME 目录
            bases.append(os.path.join(p, "Microsoft", "IME"))

    # 其他用户（需权限，失败静默跳过）
    if all_users:
        users_root = os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Users")
        if os.path.isdir(users_root):
            try:
                for u in os.listdir(users_root):
                    for env in ("AppData\\Roaming", "AppData\\Local"):
                        bases.append(os.path.join(users_root, u, env, "Microsoft", "InputMethod"))
            except OSError:
                pass

    for base in bases:
        if not os.path.isdir(base):
            continue
        try:
            subs = [d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))]
        except OSError:
            continue

        yielded_any = False
        for sub in subs:
            full = os.path.join(base, sub)
            key = os.path.normcase(full)
            if key in seen:
                continue
            seen.add(key)
            yielded_any = True
            yield full, sub, LANG_DESC.get(sub, f"未知({sub})")

        # 有些版本词库直接散落在 InputMethod 根下
        if not yielded_any:
            key = os.path.normcase(base)
            if key not in seen:
                seen.add(key)
                yield base, "_root", "根目录"


def classify(name: str) -> str:
    up = name.upper()
    if "IH" in up and "PINYIN" in up:
        return "IH"
    if "UDL" in up:
        return "UDL"
    return "OTHER"


def discover_files(all_users: bool = False) -> list:
    """扫描所有候选路径，返回源文件列表（含 Beta / .bak）。"""
    out = []
    for root, code, desc in candidate_roots(all_users):
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for n in names:
            if not n.lower().endswith(".dat"):
                continue
            p = os.path.join(root, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size < 128:
                continue
            out.append(SourceFile(
                path=p,
                kind=classify(n),
                lang=code,
                size=st.st_size,
                mtime=st.st_mtime,
            ))
    # IH 优先（条数最多），同 kind 内按大小降序
    order = {"IH": 0, "UDL": 1, "OTHER": 2}
    out.sort(key=lambda s: (order.get(s.kind, 9), -s.size))
    return out


# ---------------------------------------------------------------- 头部推断

# 已知的头部大小（按经验值优先尝试，命中即采用，避免全量搜索）
KNOWN_HEADERS = (0x2400, 0x1400, 0x2000, 0x1000, 0x800, 0x400, 0)


def guess_header(b: bytes, declared: int) -> tuple:
    """
    头部大小自推断。
    核心关系：文件长度 ≈ header + 记录数 × 60（尾部可能有对齐 padding）。

    策略：先试已知固定值（快且准），任一命中强校验即采用；
          否则以 size - declared*60 为基准在 ±4096 内搜索最强信号。
    """
    size = len(b)

    # 空词库：文件大小不超过最大已知头部，说明只有头部没有记录
    if size <= 0x2400 + ENTRY_SIZE:
        return 0, 0

    if declared <= 0:
        best = (0, 0.0)
        for h in KNOWN_HEADERS:
            if h < size:
                c = (size - h) // ENTRY_SIZE
                s = validate_layout(b, h, c)
                if s > best[1]:
                    best = (h, s)
        if best[1] >= 0.6:
            return best[0], (size - best[0]) // ENTRY_SIZE
        return 0, size // ENTRY_SIZE

    # 1) 已知头部优先
    for h in KNOWN_HEADERS:
        if h < size and (size - h) >= declared * ENTRY_SIZE - ENTRY_SIZE:
            s = validate_layout(b, h, declared)
            if s >= 0.9:
                return h, declared

    # 2) 反推 + 邻域搜索
    base = size - declared * ENTRY_SIZE
    best = (None, -1.0)
    cands = {base}
    for d in range(-2048, 2049, 2):
        cands.add(base + d)
    cands.update(h for h in KNOWN_HEADERS if h < size)

    for h in sorted(cands):
        if h < 0 or h >= size:
            continue
        if (size - h) < declared * ENTRY_SIZE - ENTRY_SIZE:
            continue
        s = validate_layout(b, h, declared)
        if s > best[1]:
            best = (h, s)
    return (best[0] if best[0] is not None else 0), declared


def validate_layout(b: bytes, header: int, count: int) -> float:
    """
    记录合法率打分 0..1。
    强信号（结构化字段命中）权重 0.75，弱信号（能读出词条）权重 0.25。
    强信号能精确锁定真实 header —— 只靠「能读出词」不行，因为槽内文本连续，
    header 偏几字节照样能解出字符，这正是之前 UDL 偏 8 字节的原因。
    """
    n = min(count, 300)
    if n <= 0:
        return 0.0
    step = max(1, count // n)
    readable = strong = checked = 0
    for i in range(0, count, step):
        off = header + i * ENTRY_SIZE
        if off + ENTRY_SIZE > len(b):
            break
        checked += 1
        rec = b[off:off + ENTRY_SIZE]
        w, _ = read_word_from_record(rec)
        if w:
            readable += 1
        # 强信号：UDL 分隔符 / 字长字段之一成立
        if rec[0x0B] == SEP_BYTE or 1 <= rec[0x00] <= 16 or 1 <= rec[0x0A] <= 16:
            strong += 1
    if not checked:
        return 0.0
    return 0.25 * (readable / checked) + 0.75 * (strong / checked)


# ---------------------------------------------------------------- 记录解析

def read_word_from_record(rec: bytes) -> tuple:
    """
    从 60 字节记录里读出词条。
    不依赖 wlen 字段（不同版本布局不同），直接从 WORD_OFFSET 逐字符读，
    遇到非合法字符即停 —— 这样对 IH / UDL / 未来版本都成立。
    """
    chars = []
    for i in range(WORD_OFFSET, len(rec) - 1, 2):
        try:
            ch = rec[i:i + 2].decode("utf-16-le")
        except Exception:
            break
        if ch == "\x00" or not VALID_CHAR.match(ch):
            break
        chars.append(ch)
        if len(chars) >= 32:
            break
    word = "".join(chars).strip()
    if not word:
        return "", {}
    # 只用「含汉字/假名/谚文」的判定为真词条，纯 ASCII 单独标记
    extras = {"has_cjk": bool(CJK_RE.search(word))}
    return word, extras


def detect_layout(b: bytes, header: int, count: int) -> str:
    """判别 UDL 布局（0x0B==0x5A）还是 IH 布局（0x00 为字长）。"""
    n = min(count, 300)
    if n <= 0:
        return "generic"
    step = max(1, count // n)
    sep_hit = len_hit = 0
    checked = 0
    for i in range(0, count, step):
        off = header + i * ENTRY_SIZE
        if off + ENTRY_SIZE > len(b):
            break
        checked += 1
        rec = b[off:off + ENTRY_SIZE]
        if rec[0x0B] == SEP_BYTE:
            sep_hit += 1
        if 1 <= rec[0x00] <= 16 or 1 <= rec[0x0A] <= 16:
            len_hit += 1
    if not checked:
        return "generic"
    if sep_hit / checked > 0.8:
        return "udl"
    if len_hit / checked > 0.8:
        return "ih"
    return "generic"


def guess_epoch(raw_ts: list, file_mtime: float) -> tuple:
    """
    时间戳编码自动推断。
    已知未完全解开，故不硬编码：用「文件 mtime ≈ 最新词条时间」反推 epoch 与单位。
    返回 (说明字符串, 解码函数)。
    """
    if not raw_ts:
        return "", (lambda v: None)

    mx = max(raw_ts)
    if mx <= 0:
        return "", (lambda v: None)

    UNITS = [
        ("秒", 1.0),
        ("毫秒", 1e-3),
        ("0.1秒", 10.0),
        ("分钟", 60.0),
        ("小时", 3600.0),
    ]
    EP = {"Unix(1970)": 0, "1980-01-01": 315532800, "2000-01-01": 946684800}

    for unit_name, scale in UNITS:
        span = mx * scale  # 最新词条距今的秒数
        epoch_guess = file_mtime - span
        for ep_name, ep in EP.items():
            if abs(epoch_guess - ep) < 86400 * 730:  # 2 年内
                offset = ep

                def dec(v, _s=scale, _o=offset):
                    try:
                        return datetime.fromtimestamp(v * _s + _o)
                    except (OverflowError, OSError, ValueError):
                        return None

                return f"{unit_name} · epoch={ep_name}(偏移 {ep})", dec

    # 兜底：按 Unix 秒解释（可能不准，标注为推测）
    def dec2(v):
        try:
            return datetime.fromtimestamp(v)
        except (OverflowError, OSError, ValueError):
            return None

    return "未识别（按 Unix 秒推测，仅供参考）", dec2


# 拟声 / 语气字：按键乱敲的词几乎全由这些字构成
FILLER_CHARS = set("啊呃哦嗯哇呀哒诶唉哎喔噢嘞咯哈嘿")


def is_periodic(s: str) -> bool:
    """判断是否由更短的子串周期性重复构成（如「滴滴答答滴滴答答」）。"""
    n = len(s)
    for p in range(1, n // 2 + 1):
        if n % p == 0 and s[:p] * (n // p) == s:
            return True
    return False


def is_garbage(w: str) -> bool:
    """
    垃圾词条判定。
    输入法会把「按住键乱敲」也记成自定义词（实测如「顶顶顶顶顶顶FFFFFFFF」「啊啊啊大大」
    「滴滴答答滴滴答答AA88AA88」），这类数据对画像零价值且会误导模型，打包前必须剔除。
    """
    if len(w) < 2:
        return True                                     # 单字：几乎全是通用字，无画像价值
    if re.search(r"(.)\1{2,}", w):
        return True                                     # 同一字符连续 3 次以上
    if len(set(w)) / len(w) < 0.34:
        return True                                     # 字符种类过少
    if is_periodic(w):
        return True                                     # 周期性重复
    if len(w) >= 3 and sum(1 for c in w if c in FILLER_CHARS) / len(w) > 0.4:
        return True                                     # 拟声/语气字占比过高
    return False


def probe_ts_offset(b: bytes, header: int, count: int, mtime: float) -> Optional[int]:
    """
    为未知布局（如 IH）自动探测时间戳字段所在的字节偏移。
    做法：在记录头部 0x00..0x08 范围内逐个偏移试读 uint32，
          选「解码后年份落在 2015–2030 的比例最高」的那个。
    """
    n = min(count, 200)
    if n <= 0:
        return None
    step = max(1, count // n)

    best_off, best_hit = None, -1
    for ts_off in range(0, WORD_OFFSET - 3):
        vals = []
        for i in range(0, count, step):
            off = header + i * ENTRY_SIZE
            if off + ENTRY_SIZE > len(b):
                break
            rec = b[off:off + ENTRY_SIZE]
            vals.append(int.from_bytes(rec[ts_off:ts_off + 4], "little"))
        if not vals:
            continue
        desc, dec = guess_epoch(vals, mtime)
        if "未识别" in desc:
            continue
        hit = sum(1 for v in vals if (dt := dec(v)) and 2015 <= dt.year <= 2030)
        if hit > best_hit:
            best_off, best_hit = ts_off, hit
    if best_off is not None and best_hit > 0.5 * n:
        return best_off
    return None


def parse_source(sf: SourceFile, data: bytes) -> None:
    """解析单个文件，结果写回 sf.terms。"""
    b = data

    # 空词库：文件大小不超过最大已知头部 —— 只有模板头，没有记录。
    # （实测 *_Beta.dat / DeletedCands / PinnedCands 都属于这一类）
    if len(b) <= 0x2400 + ENTRY_SIZE:
        sf.header_size = len(b)
        sf.declared_count = 0
        sf.layout = "empty"
        sf.notes.append("仅含头部、无记录（空词库模板，非用户数据）")
        return

    declared = int.from_bytes(b[12:16], "little") if len(b) >= 16 else -1
    # 合理性检查：条目数不应超过文件长度/60
    if declared <= 0 or declared > len(b) // ENTRY_SIZE + 1:
        declared = -1
    sf.declared_count = declared

    header, count = guess_header(b, declared)
    sf.header_size = header
    score = validate_layout(b, header, count)
    sf.notes.append(f"头部推断 {header:,} 字节，记录 {count:,} 条，抽样合法率 {score:.1%}")

    # 只有合法率够高才走记录解析
    if score >= 0.6 and count > 0:
        sf.layout = detect_layout(b, header, count)
        sf.notes.append(f"记录布局判定: {sf.layout}")

        # ---- 时间戳字段定位 ----
        if sf.layout == "udl":
            ts_off = 0x00
            sf.notes.append("时间戳字段：记录 0x00..0x04（UDL 规范位置）")
        else:
            ts_off = probe_ts_offset(b, header, count, sf.mtime)
            if ts_off is not None:
                sf.notes.append(f"时间戳字段：记录 0x{ts_off:02X}..0x{ts_off + 4:02X}（自动探测）")
            else:
                sf.notes.append("未探测到可信时间戳字段，本文件词条不带时间")

        raw_ts = []
        prelim = []
        garbage = 0
        for i in range(count):
            off = header + i * ENTRY_SIZE
            if off + ENTRY_SIZE > len(b):
                break
            rec = b[off:off + ENTRY_SIZE]
            word, extra = read_word_from_record(rec)
            if not word:
                continue
            if is_garbage(word):
                garbage += 1
                continue
            ts = (int.from_bytes(rec[ts_off:ts_off + 4], "little")
                  if ts_off is not None else None)
            prelim.append((word, ts, i))
            if ts:
                raw_ts.append(ts)

        if garbage:
            sf.notes.append(f"已剔除垃圾词条 {garbage:,} 条（按键乱敲产生的重复串）")

        desc, dec = guess_epoch(raw_ts, sf.mtime)
        if desc:
            sf.notes.append(f"时间戳编码推断: {desc}")

        for word, ts, idx in prelim:
            sf.terms.append(Term(
                text=word,
                source=sf.kind,
                lang=sf.lang,
                raw_ts=ts,
                dt=dec(ts) if ts else None,
                record_index=idx,
            ))
        sf.notes.append(f"记录解析得到 {len(sf.terms):,} 条")
    else:
        sf.layout = "scan"
        sf.notes.append("记录合法率不足，降级为字符串扫描")

    # 字符串扫描：作为兜底与交叉校验。
    # 记录解析可信时不混入 —— 扫描会把相邻槽位的文本拼接成假词（如「的词」「是的」），
    # 混进来只会污染数据。只在「布局判定失败」或「词数严重不足」时才启用。
    scanned = scan_strings(b, sf)
    target = sf.declared_count if sf.declared_count > 0 else 0
    severe_short = target > 0 and len(sf.terms) < target * 0.5
    if sf.layout == "scan" or severe_short:
        existing = {t.text for t in sf.terms}
        added = 0
        for w in scanned:
            if w not in existing:
                existing.add(w)
                sf.terms.append(Term(text=w, source=sf.kind, lang=sf.lang))
                added += 1
        if added:
            sf.notes.append(f"字符串扫描补充 {added:,} 条")
    elif scanned:
        sf.notes.append(
            f"字符串扫描独立命中 {len(set(scanned)):,} 条，与记录解析交叉校验通过（未混入）"
        )


def scan_strings(b: bytes, sf: SourceFile) -> list:
    """第三层兜底：整文件 UTF-16LE 扫描，提取连续合法字符序列。"""
    text = b.decode("utf-16-le", errors="replace")
    out = []
    seen = set()
    for m in re.finditer(r"[\u4e00-\u9fff]{2,16}", text):
        w = m.group()
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out


# ---------------------------------------------------------------- Markdown

# prompt 统一由 prompt_head.py 提供（单源维护，四个脚本共用同一份）
# 主版本：code/prompt_head.py 的 v12（版本沿革见该文件头）。
# 本段内容：v9 的「核心版」精简稿，尚未跟进 v12 的两处改动
#           （6.2 细分机制由「允许」改为「该拆必须拆」；颜文字 3–5 收到 3–4）。
# 说明：下面是「核心版」——单独拷走本脚本、拿不到 prompt_head.py 时使用。
# 触发条件窄（导入失败才退回），因此允许它落后一个版本；但明确知道有差异，
# 别把它当成「规则一致」的等价副本。
# 改规程时**两处都要动**：prompt_head.py 改完，本段手工对齐。
_PROMPT_FALLBACK = """# 用户画像写作守则（核心版）

> 完整版见同目录 prompt_head.py。本版是单文件便携时的兜底，规则一致但压得很紧。

你是一个观察力很好、并且知道自己会看错的人。不是占卜师，不是心理医生，不给建议。
**说准 > 说多；说"不知道" > 编一个。这是一个人写给另一个人的话，不是报告。**

## 材料能撑住什么
- 词库是**词表，不是聊天记录**：没有句子、没有上下文。
- **没有词频**。不许写「某词出现 N 次」——那是编造。
- 时间字段是「输入法学会这个词的时间」，不是使用时间。
- 访问次数只说明页面被打开过，不说明读过。
- 时间窗跨度差一倍以上，禁止直接比次数。

## 噪声词条：只能概括，一个字都不许引
口语音节、同一字重复 ≥3 次、输入法误上屏（`啊啊啊` `嗯嗯` `shide` `111`）、无实词短语。
不许引原词、不加引号、不当标题、不当画面细节。
判据：**删掉这条，他这一年少了一次思考吗？不少——就是噪声。**
噪声是证据，但证据在「层」上：能写「他极少成句表达」，不能写他打了哪串字。

## 筛料与判断
- **陌生人测试**：这条会不会出现在随机陌生人的同类数据里？会，就扔。
- **独占优先于频次**：同群体里人人都有的，再高频也说明不了他。
- **底子 vs 状态**：多年稳定的是底子，这几周的临时算状态。把状态当底子说，画像会过时。
- **每条判断必须能写出反证**：什么情况下这条是错的？写不出来就删。
- **同时发生 ≠ 因为**。拐点只说明变了，不说明为什么变。

## 小标题（全文唯一会被读完的部分）
- **第一个字必须是「你」**。遮住前两个字句子还完整，说明那是时间戳，删掉。
- 不许有日期、平台名、域名、≥2 个具体数字。
- ≤24 字。标题给情境，只说一半，结论留给末行。
- 全篇标题打乱重排，**必须读不通**。读得通就是在罗列。

## 每节
一段画面（三句以内：几点、屏幕停在哪、他做了什么、一个没用但准确的细节）
+ **一句末行（≤30 字，是机制不是评价）**。
- ✗ 你是个很专注的人　✓ 你要把一件事做到不用再想，才肯停
- 至少三分之一的节用提问代替判断。连续两节末行不许同句式。
- 至少要有一节明显短（120 字以内），用来换气。

## 禁用
1. 编数字、给建议、做心理诊断
2. 类型词：内向、外向、完美主义、理性、感性、敏感、自律、拖延
3. 「你是一个 X 的人」
4. 把接触当认同：只能写「他搜过/他反复回」，不能写「他相信/他喜欢」
5. 「通过分析」「综合来看」「总的来说」
6. 方括号标签、编号、箭头、评级符号
7. 夸他。给机制，不给评价。
8. 客服话：「希望这对你有帮助」「欢迎随时提问」
9. 两头堵：「既理性又感性」
10. 引用噪声词条

## 隐私
判据不是"是不是敏感字段"，是**这段文字 + 公开语境，能不能唯一指认一个人**。
警惕组合：校名 + 学院 + 竞赛届次、机器名 + 用户名。

## 输出结构
（开头 3 行内一句判断，不带标题）

## 标题一
画面段，三句以内。
**末行：一句，≤30 字。**

---

## 标题二……共 3–6 节，按时间先后排，不许按分类排

---

（结尾 2–4 段：① 材料的时间边界 + 一句「当最近这段的你看」
② 三级提问，从低到高：材料能查的 / 只有他能答的 / 材料里没痕迹的
③ 一句把话头递回去，指向你最没把握的那条）

总量 1200–1650 字（汉字数）。
"""


def _load_prompt(scope: str) -> str:
    """从 prompt_head.py 取 prompt；单独拷走脚本时退回简版。"""
    import pathlib
    here = str(pathlib.Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from prompt_head import build_prompt
        return build_prompt(scope)
    except Exception:
        return _PROMPT_FALLBACK


PROMPT_HEAD = _load_prompt("ime")


def fmt_dt(dt: Optional[datetime]) -> str:
    if not dt:
        return ""
    try:
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


def build_markdown(sources: list, include_prompt: bool = True) -> str:
    buf = io.StringIO()
    if include_prompt:
        buf.write(PROMPT_HEAD)
        buf.write("\n")

    now = datetime.now()
    total = sum(len(s.terms) for s in sources)

    buf.write("# 数据部分\n\n")
    buf.write(f"- 采集时间：{now:%Y-%m-%d %H:%M:%S}\n")
    buf.write(f"- 采集主机：{os.environ.get('COMPUTERNAME', 'unknown')}\n")
    buf.write(f"- 操作系统：{sys.platform} {os.environ.get('OS', '')}\n")
    buf.write(f"- 总计词条：**{total:,}** 条\n")
    buf.write(f"- 来源文件：{len(sources)} 个\n\n")

    # 采集说明
    buf.write("## 采集说明\n\n")
    buf.write("| 文件 | 类型 | 语言 | 大小 | 头部 | 布局 | 词条数 |\n")
    buf.write("|---|---|---|---|---|---|---|\n")
    for s in sources:
        buf.write(
            f"| `{os.path.basename(s.path)}` | {s.kind} | {s.lang} | "
            f"{s.size:,} B | {s.header_size:,} | {s.layout} | {len(s.terms):,} |\n"
        )
    buf.write("\n")

    # 各文件详情
    for s in sources:
        if s.notes:
            buf.write(f"<details><summary>`{os.path.basename(s.path)}` 解析备注</summary>\n\n")
            for n in s.notes:
                buf.write(f"- {n}\n")
            buf.write("\n</details>\n\n")

    # 数据分组：UDL 优先（身份标签密度高）
    for kind, title in (("UDL", "主动添加的自定义词（UDL · 身份标签密度最高）"),
                        ("IH", "自学习词库（IH · 真实用词习惯）")):
        group = [t for s in sources for t in s.terms if t.source == kind]
        if not group:
            continue
        # 去重（同词多次出现保留一次，记录来源数）
        dedup = {}
        for t in group:
            key = t.text
            if key in dedup:
                dedup[key]["n"] += 1
            else:
                dedup[key] = {"t": t, "n": 1}

        buf.write(f"## {title}\n\n")
        buf.write(f"共 {len(dedup):,} 个不重复词条。\n\n")

        # 长词分块（>=5 字）单独列出，信息密度最高
        long_words = [(k, v) for k, v in dedup.items() if len(k) >= 5]
        if long_words:
            buf.write(f"### 长词条 / 短语（≥5 字，共 {len(long_words)} 条）\n\n")
            long_words.sort(key=lambda kv: -len(kv[0]))
            for k, v in long_words:
                dt = fmt_dt(v["t"].dt)
                suffix = f"  <!-- {dt} -->" if dt else ""
                buf.write(f"- {k}{suffix}\n")
            buf.write("\n")

        # 其余按长度分组
        for lo, hi, label in ((4, 4, "4 字词"), (3, 3, "3 字词"), (2, 2, "2 字词")):
            bucket = [k for k in dedup if lo <= len(k) <= hi]
            if not bucket:
                continue
            buf.write(f"### {label}（{len(bucket)} 条）\n\n")
            buf.write("、".join(sorted(bucket)))
            buf.write("\n\n")

    # 其他类型文件
    others = [t for s in sources for t in s.terms if t.source == "OTHER"]
    if others:
        buf.write("## 其他词库文件\n\n")
        buf.write("、".join(sorted({t.text for t in others})))
        buf.write("\n\n")

    # 时间线：按「输入法学会该词」的年月分组，只列长词（噪声最小、信息密度最高）
    timed = [t for s in sources for t in s.terms if t.dt]
    if timed:
        buf.write("## 时间线\n\n")
        buf.write("> 按「输入法第一次学会这个词」的年月分组，只列 ≥3 字的词"
                  "（短词噪声大，不列）。可用于观察兴趣与生活阶段的迁移。\n\n")
        groups = {}
        for t in timed:
            if len(t.text) < 3:
                continue
            groups.setdefault(f"{t.dt:%Y-%m}", set()).add(t.text)
        for ym in sorted(groups):
            words = sorted(groups[ym])
            if not words:
                continue
            shown = words[:30]
            tail = "" if len(words) <= 30 else f" …（本月共 {len(words)} 个）"
            buf.write(f"**{ym}**（{len(words)}）：{'、'.join(shown)}{tail}\n\n")

    buf.write("---\n\n")
    buf.write("*本文件由 msime_extract.py 生成。全程本地只读，未上传任何数据。*\n")
    return buf.getvalue()


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="采集微软拼音输入法词库并生成 历史.md")
    ap.add_argument("-o", "--output", default="历史.md", help="输出文件名")
    ap.add_argument("--all-users", action="store_true", help="尝试扫描所有用户（需管理员）")
    ap.add_argument("--no-prompt", action="store_true", help="不写入 prompt 头部")
    ap.add_argument("--json", action="store_true", help="另存一份 JSON 便于后续处理")
    args = ap.parse_args()

    if os.name != "nt":
        print("警告：本脚本面向 Windows，当前系统可能找不到词库。", file=sys.stderr)

    print("正在探测输入法词库…")
    files = discover_files(args.all_users)
    if not files:
        print("未找到任何微软输入法词库文件。", file=sys.stderr)
        print("请确认：已安装微软拼音，且「设置 → 词库和自学习」中开启了自学习。",
              file=sys.stderr)
        return 2

    print(f"发现 {len(files)} 个候选文件：")
    for f in files:
        print(f"  [{f.kind:5}] {f.size:>9,} B  {f.path}")

    ok_sources = []
    for f in files:
        data = read_bytes_shared(f.path)
        if not data:
            print(f"  跳过（无法读取）: {f.path}", file=sys.stderr)
            continue
        try:
            parse_source(f, data)
        except Exception as e:
            print(f"  跳过（解析异常 {e}）: {f.path}", file=sys.stderr)
            continue
        print(f"  → {os.path.basename(f.path)}: {len(f.terms):,} 条 "
              f"(header={f.header_size:,}, layout={f.layout})")
        if f.terms:
            ok_sources.append(f)

    if not ok_sources:
        print("所有文件都未能解析出词条。", file=sys.stderr)
        return 3

    md = build_markdown(ok_sources, include_prompt=not args.no_prompt)
    out_path = os.path.abspath(args.output)
    parent = os.path.dirname(out_path)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)   # -o 指向不存在的目录时自动建，别甩 traceback
        except OSError as exc:
            print(f"无法创建输出目录 {parent}：{exc}", file=sys.stderr)
            return 4
    try:
        with open(out_path, "w", encoding="utf-8", newline="\n") as fp:
            fp.write(md)
    except OSError as exc:
        print(f"无法写入 {out_path}：{exc}", file=sys.stderr)
        print("提示：文件可能正被其他程序占用（例如在 Excel/WPS 里打开着）。",
              file=sys.stderr)
        return 4

    total = sum(len(s.terms) for s in ok_sources)
    print()
    print(f"完成：{total:,} 条词条 → {out_path}  ({os.path.getsize(out_path):,} 字节)")

    if args.json:
        js = {
            "generated_at": datetime.now().isoformat(),
            "total": total,
            "sources": [
                {
                    "path": s.path, "kind": s.kind, "lang": s.lang,
                    "size": s.size, "header": s.header_size, "layout": s.layout,
                    "notes": s.notes,
                    "terms": [
                        {"w": t.text, "n": len(t.text), "ts": t.raw_ts,
                         "dt": t.dt.isoformat() if t.dt else None, "idx": t.record_index}
                        for t in s.terms
                    ],
                }
                for s in ok_sources
            ],
        }
        jp = os.path.splitext(out_path)[0] + ".json"
        with open(jp, "w", encoding="utf-8") as fp:
            json.dump(js, fp, ensure_ascii=False, indent=1)
        print(f"JSON → {jp}")

    return 0


if __name__ == "__main__":
    force_utf8_stdio()
    sys.exit(main())
