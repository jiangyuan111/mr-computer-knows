#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
browser_extract.py — 浏览器历史采集器（画像项目 · 第二段）

把本机 Chrome / Edge / Brave / Vivaldi / Opera / Firefox 的浏览历史
采集、清洗、聚合成一份可直接喂给 AI 的 Markdown 画像素材。

设计原则（与 msime_extract.py 保持一致）
────────────────────────────────────────────────
1. 纯标准库，零依赖，python 直接跑。
2. 路径 / 表结构 / 时间基准全部现场探测，不硬编码版本。
3. 零网络请求。
4. 只读：所有数据库先复制到临时目录再打开，绝不写原文件。

本段特有的两条铁律
────────────────────────────────────────────────
5. **默认不输出完整 URL**。URL 里带 token、邮箱、内网地址、搜索词，
   泄露风险远高于它带来的画像价值。程序只输出：
       - 域名（host）
       - 页面标题
       - 提取出的搜索关键词
       - 时间分布
   要看路径时用 --show-url（仍会剥掉 query 与 fragment）。
6. **--self-test 用合成数据自测**，不读本机任何真实记录。

用法
────────────────────────────────────────────────
    python browser_extract.py                    # 采集 → 浏览器历史.md
    python browser_extract.py --list             # 只列出发现的库，不读内容
    python browser_extract.py --self-test        # 合成数据自测
    python browser_extract.py --days 365         # 只取最近一年
    python browser_extract.py --merge 历史.md    # 追加到已有的输入法 md 后面
    python browser_extract.py --show-url         # 额外输出脱敏 URL 路径
    python browser_extract.py --downloads        # 额外输出下载文件名

已知限制
────────────────────────────────────────────────
- 只读 history / keyword_search_terms /（可选）downloads。
  不碰 Cookie、密码、自动填充、书签、扩展数据。
- Chrome 默认只保留约 90 天历史，更早的被浏览器自己清掉了。
- 无痕 / InPrivate 窗口不产生记录，这部分数据不存在。
- 老版 IE / EdgeHTML 用 WebCacheV01.dat（ESE 数据库），本程序只检测提示，不解析。
- 不做已删除记录的 WAL / 自由页恢复——那是取证范畴，与画像无关。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote

IS_WIN = os.name == "nt"


def force_utf8_stdio() -> None:
    """把 stdout / stderr 就地切成 UTF-8。

    Windows 上 Python 的输出编码跟随控制台代码页：中文系统是 cp936，
    英文系统是 cp1252，GitHub Actions 的 Windows runner 也是 cp1252。
    后者一打印中文就 UnicodeEncodeError —— 本项目的 CI 正是栽在这里。

    用 reconfigure 而不是换文件对象：管道、重定向、被别的程序当子进程
    调用时同样生效，且已有的缓冲内容不会丢。errors="replace" 兜住极端字符，
    宁可显示成问号也不能让程序崩在最后一行日志上。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass  # 被替换成非 TextIOWrapper（如某些 IDE 控制台）时跳过

# ══════════════════════════════════════════════════════════════════════
# 一、时间基准
# ══════════════════════════════════════════════════════════════════════

# Chromium / WebKit：自 1601-01-01 UTC 起的**微秒**数（与 Windows FILETIME 同源）
WEBKIT_DELTA = 11644473600  # 1601-01-01 → 1970-01-01 的秒数
# 合理区间：1990-01-01 .. 2080-01-01（超出即视为脏数据）
_T_MIN = 631152000
_T_MAX = 3471552000


def webkit_to_dt(us: int, tz=None) -> datetime | None:
    """Chromium 微秒时间戳 → 本地 datetime。"""
    try:
        sec = us / 1_000_000 - WEBKIT_DELTA
        if not (_T_MIN <= sec <= _T_MAX):
            return None
        return datetime.fromtimestamp(sec, tz=timezone.utc).astimezone(tz)
    except (OverflowError, OSError, ValueError):
        return None


def prtime_to_dt(us: int, tz=None) -> datetime | None:
    """Firefox PRTime（微秒，unix epoch）→ 本地 datetime。"""
    try:
        if us > 10**16:          # 少数旧版本混入毫秒/纳秒
            us //= 1000
        sec = us / 1_000_000
        if not (_T_MIN <= sec <= _T_MAX):
            return None
        return datetime.fromtimestamp(sec, tz=timezone.utc).astimezone(tz)
    except (OverflowError, OSError, ValueError):
        return None


# ══════════════════════════════════════════════════════════════════════
# 二、浏览器与 profile 发现
# ══════════════════════════════════════════════════════════════════════

def _env(name: str) -> str:
    return os.environ.get(name, "")


def _home() -> Path:
    return Path(os.path.expanduser("~"))


@dataclass
class Profile:
    browser: str    # 展示名："Chrome"
    engine: str     # "chromium" | "firefox"
    label: str      # profile 可读名
    db: Path        # History / places.sqlite 路径
    root: Path      # profile 所在目录


def _chromium_roots() -> list[tuple[str, Path]]:
    """
    (展示名, User Data 根目录)。
    Chromium 内核浏览器共用同一套目录结构，新增一个只需加一行。
    """
    out: list[tuple[str, Path]] = []
    if IS_WIN:
        la, ad = _env("LOCALAPPDATA"), _env("APPDATA")
        if la:
            b = Path(la)
            out += [
                ("Chrome",   b / "Google" / "Chrome" / "User Data"),
                ("Edge",     b / "Microsoft" / "Edge" / "User Data"),
                ("Brave",    b / "BraveSoftware" / "Brave-Browser" / "User Data"),
                ("Vivaldi",  b / "Vivaldi" / "User Data"),
                ("Chromium", b / "Chromium" / "User Data"),
                ("360极速",  b / "360Chrome" / "Chrome" / "User Data"),
                ("QQ浏览器", b / "Tencent" / "QQBrowser" / "User Data"),
            ]
        if ad:
            # Opera 的 History 直接在 "Opera Stable" 根下，不走 profiles 子目录
            out += [
                ("Opera",    Path(ad) / "Opera Software" / "Opera Stable"),
                ("Opera GX", Path(ad) / "Opera Software" / "Opera GX Stable"),
            ]
    elif sys.platform == "darwin":
        b = _home() / "Library" / "Application Support"
        out += [
            ("Chrome",   b / "Google" / "Chrome"),
            ("Edge",     b / "Microsoft Edge"),
            ("Brave",    b / "BraveSoftware" / "Brave-Browser"),
            ("Vivaldi",  b / "Vivaldi"),
            ("Chromium", b / "Chromium"),
            ("Opera",    b / "com.operasoftware.Opera"),
        ]
    else:
        b = _home() / ".config"
        out += [
            ("Chrome",   b / "google-chrome"),
            ("Edge",     b / "microsoft-edge"),
            ("Brave",    b / "BraveSoftware" / "Brave-Browser"),
            ("Vivaldi",  b / "vivaldi"),
            ("Chromium", b / "chromium"),
            ("Opera",    b / "opera"),
        ]
    return out


def _firefox_roots() -> list[tuple[str, Path]]:
    if IS_WIN:
        ad = _env("APPDATA")
        if not ad:
            return []
        b = Path(ad) / "Mozilla"
        cand = [("Firefox", b / "Firefox"), ("Waterfox", b / "Waterfox"),
                ("LibreWolf", b / "LibreWolf"), ("Zen", b / "zen")]
    elif sys.platform == "darwin":
        b = _home() / "Library" / "Application Support"
        cand = [("Firefox", b / "Firefox"), ("Waterfox", b / "Waterfox"),
                ("LibreWolf", b / "LibreWolf")]
    else:
        b = _home() / ".mozilla"
        cand = [("Firefox", b / "firefox"), ("Waterfox", b / "waterfox"),
                ("LibreWolf", b / "librewolf")]
    return [(n, p) for n, p in cand if p.is_dir()]


def _profile_friendly_name(user_data: Path) -> dict[str, str]:
    """
    读 Chromium 的 Local State 拿 profile 的人类可读名。
    价值：profile 若叫「工作」「Personal」，本身就是画像信号。
    读不到返回空字典，不影响主流程。
    """
    ls = user_data / "Local State"
    if not ls.is_file():
        return {}
    try:
        data = json.loads(ls.read_text(encoding="utf-8", errors="ignore"))
        info = data.get("profile", {}).get("info_cache", {})
        out = {}
        for dirname, meta in info.items():
            if isinstance(meta, dict):
                nm = meta.get("name") or meta.get("shortcut_name") or dirname
                if isinstance(nm, str) and nm.strip():
                    out[dirname] = nm.strip()
        return out
    except Exception:
        return {}


def discover_profiles() -> list[Profile]:
    """扫描所有已知浏览器，返回可用 profile 列表。此函数不打开任何数据库。"""
    found: list[Profile] = []
    seen: set[str] = set()

    for name, root in _chromium_roots():
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue

        # Opera 式结构：History 直接在根目录下
        direct = root / "History"
        if direct.is_file():
            key = str(direct).lower()
            if key not in seen:
                seen.add(key)
                found.append(Profile(name, "chromium", name, direct, root))
            continue

        friendly = _profile_friendly_name(root)
        try:
            children = sorted(root.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            hist = child / "History"
            if not hist.is_file():
                continue
            key = str(hist).lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(Profile(name, "chromium", friendly.get(child.name) or child.name,
                                 hist, child))

    for name, root in _firefox_roots():
        prof_dir = root / "Profiles"
        if not prof_dir.is_dir():
            continue
        try:
            children = sorted(prof_dir.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            places = child / "places.sqlite"
            if not places.is_file():
                continue
            key = str(places).lower()
            if key in seen:
                continue
            seen.add(key)
            # 目录名形如 "xxxxx.default-release"，取最后一段作为可读标签
            label = child.name.split(".")[-1] if "." in child.name else child.name
            found.append(Profile(name, "firefox", label, places, child))

    return found


# ══════════════════════════════════════════════════════════════════════
# 三、读取层：三级降级，解决「数据库被浏览器占用」
# ══════════════════════════════════════════════════════════════════════

SQLITE_SIDE = ("-wal", "-shm", "-journal")


def _read_shared(path: Path) -> bytes | None:
    """
    第二级：Win32 CreateFileW 以完全共享模式读。
    Windows 上浏览器会持有 History 的锁，普通 open 可能拿到
    ERROR_SHARING_VIOLATION；声明 FILE_SHARE_READ|WRITE|DELETE 通常能读出。
    """
    if not IS_WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        SHARE_ALL = 0x01 | 0x02 | 0x04
        OPEN_EXISTING = 3
        NORMAL = 0x80
        INVALID = wintypes.HANDLE(-1).value

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.HANDLE]
        h = k32.CreateFileW(str(path), GENERIC_READ, SHARE_ALL, None, OPEN_EXISTING, NORMAL, None)
        if not h or h == INVALID:
            return None
        try:
            size = path.stat().st_size
            if size <= 0:
                return b""
            buf = ctypes.create_string_buffer(size)
            got = wintypes.DWORD(0)
            if not k32.ReadFile(h, buf, size, ctypes.byref(got), None):
                return None
            return buf.raw[: got.value]
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None


@dataclass
class StagedDB:
    path: str
    tmp: tempfile.TemporaryDirectory | None
    how: str          # "复制" / "共享读" / "直接只读"

    def cleanup(self):
        if self.tmp is not None:
            try:
                self.tmp.cleanup()
            except Exception:
                pass


def stage_database(src: Path) -> StagedDB:
    """
    三级降级拿一个可读副本：
      1) copy2 主文件 + -wal/-shm/-journal（WAL 内容完整，最理想）
      2) Win32 共享读 → 写临时文件
      3) file:...?mode=ro 直接开原文件（兜底，可能因锁失败）
    """
    tmp = tempfile.TemporaryDirectory(prefix="bhist_")
    dst = Path(tmp.name) / src.name

    try:
        shutil.copy2(str(src), str(dst))
        for suf in SQLITE_SIDE:
            side = Path(str(src) + suf)
            if side.is_file():
                try:
                    shutil.copy2(str(side), str(dst) + suf)
                except Exception:
                    pass   # 边文件失败不致命，只可能丢最后几秒的写入
        return StagedDB(str(dst), tmp, "复制")
    except Exception:
        pass

    raw = _read_shared(src)
    if raw is not None:
        try:
            dst.write_bytes(raw)
            return StagedDB(str(dst), tmp, "共享读")
        except Exception:
            pass

    try:
        tmp.cleanup()
    except Exception:
        pass
    return StagedDB(str(src), None, "直接只读")


def open_ro(path: str) -> sqlite3.Connection:
    uri = "file:" + Path(path).as_posix() + "?mode=ro"
    err = None
    for factory in (lambda: sqlite3.connect(uri, uri=True, timeout=5),
                    lambda: sqlite3.connect(path, timeout=5)):
        try:
            conn = factory()
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA query_only = 1")
            except Exception:
                pass
            return conn
        except Exception as e:   # noqa: BLE001
            err = e
    raise RuntimeError(f"无法打开：{path} ({err})")


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=? LIMIT 1",
            (name,)).fetchone() is not None
    except Exception:
        return False


def cols_of(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return set()


# ══════════════════════════════════════════════════════════════════════
# 四、域名分类
# ══════════════════════════════════════════════════════════════════════
# 顺序即优先级，先命中先归类。每条都是 (匹配子串, 类别)。
# host 先去掉 www./m./mobile. 前缀再匹配，所以不必逐个写子域。

DOMAIN_RULES: list[tuple[tuple[str, ...], str]] = [
    (("google.", "bing.com", "baidu.com", "sogou.com", "so.com", "duckduckgo.com",
      "yandex.", "ecosia.org", "startpage.com", "search.brave.com", "sm.cn"),
     "搜索引擎"),
    (("chatgpt.com", "chat.openai.com", "openai.com", "claude.ai", "anthropic.com",
      "gemini.google.com", "deepseek.com", "kimi.com", "moonshot.cn", "doubao.com",
      "tongyi.aliyun.com", "yiyan.baidu.com", "poe.com", "huggingface.co",
      "perplexity.ai", "grok.com", "x.ai", "midjourney.com", "copilot.microsoft.com",
      "chatglm.cn", "zhipuai.cn", "minimax.io", "coze.cn", "character.ai",
      "cursor.com", "bolt.new", "lovable.dev", "v0.dev", "aistudio.google.com"),
     "AI 工具"),
    (("github.com", "gitlab.com", "gitee.com", "stackoverflow.com", "stackexchange.com",
      "npmjs.com", "pypi.org", "crates.io", "readthedocs.io", "developer.mozilla.org",
      "segmentfault.com", "juejin.cn", "csdn.net", "cnblogs.com", "v2ex.com",
      "sourceforge.net", "pkg.go.dev", "docs.rs", "learn.microsoft.com",
      "dev.to", "news.ycombinator.com", "oceanbase.com", "modelscope.cn",
      "hiascend.com", "gitcode.com", "atomgit.com"),
     "代码与技术"),
    (("huawei.com", "tencent.com", "microsoft.com", "nvidia.", "apple.com",
      "samsung.com", "xiaomi.com", "mi.com", "oppo.com", "vivo.com",
      "intel.com", "amd.com", "qualcomm.com", "lenovo.com", "dell.com",
      "asus.com", "msi.com", "realme.com", "honor.com", "bytedance.com"),
     "科技企业"),
    (("bilibili.com", "youtube.com", "douyin.com", "iqiyi.com", "v.qq.com", "youku.com",
      "netflix.com", "twitch.tv", "acfun.cn", "mgtv.com", "music.163.com", "spotify.com",
      "y.qq.com", "kuwo.cn", "ximalaya.com"),
     "视频与音频"),
    (("zhihu.com", "weibo.com", "tieba.baidu.com", "douban.com", "reddit.com",
      "x.com", "twitter.com", "discord.com", "t.me", "telegram.org", "facebook.com",
      "instagram.com", "xiaohongshu.com", "jianshu.com", "hupu.com", "nga.cn",
      "wechat.com", "mp.weixin.qq.com"),
     "社交与社区"),
    (("taobao.com", "tmall.com", "jd.com", "pinduoduo.com", "1688.com", "amazon.",
      "goofish.com", "smzdm.com", "vip.com", "suning.com", "ebay.com", "aliexpress.com"),
     "购物"),
    (("cnki.net", "scholar.google", "arxiv.org", "researchgate.net", "ieee.org",
      "springer.com", "sciencedirect.com", "semanticscholar.org", "webofscience.com",
      "wanfangdata.com", "sci-hub", "ncbi.nlm.nih.gov", "nature.com", "acm.org",
      "jstor.org", "ssrn.com", "doi.org"),
     "学术与论文"),
    (("docs.google.com", "feishu.cn", "notion.so", "yuque.com", "office.com",
      "sharepoint.com", "docs.qq.com", "dingtalk.com", "wps.cn", "slack.com",
      "airtable.com", "trello.com", "miro.com", "processon.com"),
     "文档与协作"),
    (("console.cloud.google.com", "aws.amazon.com", "aliyun.com", "tencentcloud.com",
      "cloudflare.com", "vercel.com", "netlify.com", "heroku.com", "digitalocean.com",
      "azure.com", "huaweicloud.com", "railway.app", "supabase.com", "firebase.google.com"),
     "云与运维"),
    (("store.steampowered.com", "steamcommunity.com", "epicgames.com", "nexusmods.com",
      "fandom.com", "taptap.cn", "gcores.com", "ign.com", "3dmgame.com", "gamersky.com",
      "mihoyo.com", "miyoushe.com", "biligame.com", "hoyolab.com", "yuanshen.com",
      "steampp.net", "battle.net", "riotgames.com", "ubisoft.com"),
     "游戏"),
    (("zhipin.com", "lagou.com", "51job.com", "liepin.com", "linkedin.com",
      "nowcoder.com", "shixiseng.com", "yingjiesheng.com"),
     "求职招聘"),
    (("eastmoney.com", "xueqiu.com", "10jqka.com.cn", "binance.com", "okx.com",
      "investing.com", "bloomberg.com", "tradingview.com"),
     "金融投资"),
    (("coursera.org", "udemy.com", "xuetangx.com", "icourse163.org", "imooc.com",
      "edx.org", "khanacademy.org", "chaoxing.com", "zhihuishu.com",
      "yuketang.cn", "harbourmooc.com", "xuetangyun", "chaoxing",
      "jwc.", "jwxt.", "dean.", "eol.cn", "neea.edu.cn"),
     "在线课程"),
    (("figma.com", "dribbble.com", "behance.net", "pinterest.com", "unsplash.com",
      "artstation.com", "zcool.com.cn", "huaban.com", "iconfont.cn", "canva.com",
      "adobe.com", "sketch.com", "autodesk.com", "currentcad.com", "cadence.com",
      "rhino3d.com", "blender.org", "zbrush"),
     "设计素材"),
    (("36kr.com", "ifeng.com", "sina.com.cn", "thepaper.cn", "jiemian.com",
      "nytimes.com", "bbc.com", "reuters.com", "wsj.com", "techcrunch.com",
      "theverge.com", "wired.com", "sspai.com", "ithome.com", "pingwest.com"),
     "新闻资讯"),
    (("wikipedia.org", "baike.baidu.com", "wiki", "britannica.com", "zhihu.com/question"),
     "百科参考"),
]

# 不该进入统计的 host（搜索中间页、静态资源、本地地址等）
HOST_BLOCKLIST = (
    "localhost", "127.0.0.1", "0.0.0.0", "[::1]", "schemas.android.com",
    "gstatic.com", "googleusercontent.com", "googleapis.com",
    "bing.net", "msftconnecttest.com", "msftncsi.com", "live.com/",
    "edge.microsoft.com", "gvt1.com", "gvt2.com",
)

# 搜索引擎 URL 里承载查询词的参数名
SEARCH_PARAMS = ("q", "wd", "word", "query", "keyword", "search_query",
                 "p", "text", "kw", "w", "qs", "search", "k")

# **只有**这些域名的 query 才可能承载搜索词。
# 早期版本对所有域名都提 q/wd/p/w，结果把 bilibili 的分P参数 p=2
# 当成搜索词「2」（出现 18 次）、把 bing 的跳转参数 url=... 当成搜索词。
# 这是必须收紧的一道闸。
SEARCH_ENGINE_HOSTS = (
    "google.", "bing.com", "baidu.com", "sogou.com", "so.com",
    "duckduckgo.com", "yandex.", "sm.cn", "ecosia.org",
    "startpage.com", "search.brave.com", "quark.cn", "toutiao.com/search",
)

# 搜索词开头可能出现的高级搜索语法前缀（title: / site: / inurl: ...）
_ADV_PREFIX = re.compile(r"^\s*[A-Za-z]{2,12}\s*[:：]\s*")

# 明显不是搜索词的东西
def _is_junk_term(t: str, strict: bool = False) -> bool:
    """
    strict=False：硬性垃圾，任何来源都该丢
      （换行/URL残片/百分号编码/哈希/纯符号）——实测 keyword_search_terms
      表里也会混进 `%0D%0A09:53 / 22:22...` 这类整段文本、`sha256:...` 哈希、
      `//xn--xxx.com/` 这种协议相对 URL，它们是浏览器把 query 误判成搜索的结果。
    strict=True：额外丢掉极短的纯 ASCII 串（HS/SC/LT/p=2 这类参数残片）。
    """
    if len(t) < 2:
        return True
    if re.fullmatch(r"[\d\s\W_]+", t):
        return True                                  # 纯数字 / 纯符号
    if "\n" in t or "\r" in t or "\t" in t:
        return True                                  # 换行 = 从参数里带出来的
    if "://" in t or t.startswith("//"):
        return True                                  # URL 残片
    if re.search(r"%[0-9A-Fa-f]{2}", t):
        return True                                  # 未解码的百分号编码
    if re.fullmatch(r"(?i)(sha256|sha1|md5|etag)\s*[:=].*", t):
        return True                                  # 哈希 / 校验码
    if re.fullmatch(r"[0-9a-fA-F]{32,}", t):
        return True                                  # 裸哈希
    if " " not in t and re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}(/\S*)?", t):
        return True                                  # 长得像域名
    if strict and len(t) <= 2 and re.fullmatch(r"[\x00-\x7f]+", t):
        return True                                  # 极短 ASCII
    return False


def clean_search_term(t: str) -> str:
    """清洗单个搜索词：去高级语法前缀、去包裹的括号引号、归一化空白。"""
    s = (t or "").strip().strip("\"'")
    s = _ADV_PREFIX.sub("", s)
    s = s.strip().strip("()（）[]【】《》<> \t")
    s = re.sub(r"\s+", " ", s)
    return s


# 首屏无画像价值的通用标题
BAD_TITLE_PAT = re.compile(
    r"^(新标签页|新建标签页|新分页|about:blank|Untitled|无标题|"
    r"Just a moment|Attention Required|404|403|500|Error|页面不存在|"
    r"百度一下|搜狗搜索|Google|Microsoft Edge|必应)$", re.I)

# 中文 n-gram 停用词（标题里高频但无区分度的片段）
STOP_GRAMS = {
    "什么", "可以", "如何", "怎么", "一个", "我们", "这个", "那个", "就是", "不是",
    "没有", "自己", "因为", "所以", "但是", "而且", "如果", "还是", "已经", "现在",
    "时候", "问题", "方法", "以及", "这些", "那些", "这样", "那样", "为了", "通过",
    "使用", "进行", "需要", "可能", "应该", "知道", "看到", "感觉", "觉得", "真的",
    "非常", "比较", "一些", "一起", "之后", "之前", "其中", "其他", "这里", "那里",
    "怎样", "么样", "么办", "么做", "为什", "什么", "下载", "免费", "在线", "最新",
    "完整", "大全", "官方", "中文", "网站", "首页", "官网", "推荐", "教程", "入门",
    "详解", "介绍", "分享", "更新", "版本", "支持", "功能", "用户", "内容", "文章",
    "所有", "全部", "免费下载", "高清", "资源", "合集", "整理", "总结", "分析",
}

# 英文停用词（标题 / 域名里高频无信号的词）
STOP_EN = {
    "the", "and", "for", "with", "from", "this", "that", "you", "your", "are",
    "was", "has", "have", "not", "but", "all", "can", "how", "what", "why",
    "when", "who", "com", "www", "http", "https", "html", "index", "php",
    "org", "net", "get", "new", "use", "using", "into", "out", "via", "per",
    "登录", "注册", "下载",
}


def classify_host(host: str) -> str:
    """
    域名 → 粗类别。两级判断：
      1) 顶级/二级后缀（.edu.cn / .gov.cn / .ac.cn）本身就是极强的信号，先判；
      2) 再走关键词白名单。
    白名单永远不可能覆盖所有站点，但后缀规则能吃住「学校 / 政府」这两大类，
    而这两类恰恰是学生和体制内用户最典型的痕迹。
    """
    h = host.lower()
    if h.endswith(".edu.cn") or h.endswith(".edu") or ".edu." in h:
        return "高校教育"
    if h.endswith(".gov.cn") or h.endswith(".gov") or ".gov." in h:
        return "政务"
    if h.endswith(".ac.cn") or h.endswith(".ac.uk") or ".ac." in h:
        return "高校教育"
    for keys, cat in DOMAIN_RULES:
        for k in keys:
            if k in h:
                return cat
    return "其他"


def registrable(host: str) -> str:
    """
    启发式取「注册域」：把 www./m./mobile. 等前缀去掉，
    对 com.cn / co.uk / edu.cn 这类二级后缀取三段，其余取两段。
    没有公共后缀库，但对手工分析够用。
    """
    h = host.lower().strip(".")
    if not h:
        return h
    for p in ("www.", "m.", "mobile.", "wap.", "cn.", "en.", "zh."):
        if h.startswith(p) and h.count(".") >= 2:
            h = h[len(p):]
            break
    parts = h.split(".")
    if len(parts) <= 2:
        return h
    two_level = {"com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn",
                 "co.uk", "org.uk", "ac.uk", "co.jp", "com.hk", "com.tw",
                 "com.au", "co.kr", "com.sg"}
    if ".".join(parts[-2:]) in two_level and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def safe_url_path(url: str, keep: int = 2) -> str:
    """
    URL → 脱敏形式：只保留 host + 前 keep 段路径。
    剥掉 query / fragment（里面可能是 token、邮箱、身份证号）。
    """
    try:
        sp = urlsplit(url)
        segs = [s for s in sp.path.split("/") if s]
        p = "/".join(segs[:keep])
        return f"{sp.netloc}/{p}" if p else sp.netloc
    except Exception:
        return ""


# ══════════════════════════════════════════════════════════════════════
# 五、聚合结构
# ══════════════════════════════════════════════════════════════════════

@dataclass
class Agg:
    """单个 profile 的聚合结果。只存统计量，不存原始 URL 列表。"""
    browser: str
    label: str
    engine: str
    how: str = ""                     # 读取方式
    total_visits: int = 0
    total_urls: int = 0
    date_min: datetime | None = None
    date_max: datetime | None = None

    host_visits: Counter = field(default_factory=Counter)
    host_urls: dict[str, set] = field(default_factory=lambda: defaultdict(set))
    host_first: dict[str, datetime] = field(default_factory=dict)
    host_last: dict[str, datetime] = field(default_factory=dict)
    host_typed: Counter = field(default_factory=Counter)
    host_paths: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))

    month: Counter = field(default_factory=Counter)      # 'YYYY-MM'
    hour: Counter = field(default_factory=Counter)       # 0..23
    weekday: Counter = field(default_factory=Counter)    # 0=周一
    transitions: Counter = field(default_factory=Counter)

    searches: Counter = field(default_factory=Counter)   # 归一化词 → 次数
    search_orig: dict[str, str] = field(default_factory=dict)  # 归一化 → 首次原样
    search_first: dict[str, datetime] = field(default_factory=dict)
    search_last: dict[str, datetime] = field(default_factory=dict)

    title_df: Counter = field(default_factory=Counter)   # 每个 title 计一次
    typed_samples: list = field(default_factory=list)    # [(host, path, title)]
    top_titles: list = field(default_factory=list)       # [(visit_count, title)]
    downloads: list = field(default_factory=list)        # [(name, mime, ts)]
    notes: list = field(default_factory=list)

    def add_search(self, term: str, dt: datetime | None, strict: bool = False):
        """
        收录一个搜索词。
        strict=True 用于「从 URL query 反推」的词——这类噪声大，要严筛；
        strict=False 用于「从 keyword_search_terms 表读」的词——那是浏览器
        自己认定的搜索，可信度高，只做轻清洗。
        """
        clean = clean_search_term(term)
        if not clean or len(clean) > 100:
            return
        if _is_junk_term(clean, strict):
            return
        key = clean.lower()
        self.searches[key] += 1
        self.search_orig.setdefault(key, clean)
        if dt:
            self.search_first.setdefault(key, dt)
            self.search_last[key] = dt

    def add_visit(self, dt: datetime | None, host: str, url: str, transition: int):
        self.total_visits += 1
        if host:
            self.host_visits[host] += 1
            self.host_urls[host].add(url)
        if dt is None:
            return
        if self.date_min is None or dt < self.date_min:
            self.date_min = dt
        if self.date_max is None or dt > self.date_max:
            self.date_max = dt
        if host:
            if host not in self.host_first or dt < self.host_first[host]:
                self.host_first[host] = dt
            if host not in self.host_last or dt > self.host_last[host]:
                self.host_last[host] = dt
        self.month[f"{dt:%Y-%m}"] += 1
        self.hour[dt.hour] += 1
        self.weekday[dt.weekday()] += 1
        self.transitions[transition & 0xFF] += 1


CORE_TRANSITION = {
    0: "点击链接", 1: "手输网址", 2: "书签", 3: "自动子帧", 4: "手输子帧",
    5: "生成跳转", 6: "起始页", 7: "表单提交", 8: "刷新", 9: "关键词搜索",
}


def _clean_host(url: str) -> str:
    """URL → 规范化 host；不该统计的返回空串。"""
    try:
        sp = urlsplit(url)
    except Exception:
        return ""
    if sp.scheme not in ("http", "https"):
        return ""          # chrome://、file://、chrome-extension://、about: 全丢
    host = (sp.hostname or "").lower()
    if not host:
        return ""
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", host):
        return ""          # 纯 IP 一律丢弃（内网 / 路由器管理页）
    for bad in HOST_BLOCKLIST:
        if bad in host:
            return ""
    if "." not in host:
        return ""          # 无点 host 基本是内网机器名
    return host


def _extract_search_from_url(url: str) -> list[str]:
    """
    从搜索引擎 URL 的 query 里抠查询词。

    只在 SEARCH_ENGINE_HOSTS 命中的域名上做——否则 bilibili 的分P参数 p=2、
    bing 的跳转参数 url=... 都会被误当成搜索词（实测污染 20+ 条）。
    """
    try:
        sp = urlsplit(url)
    except Exception:
        return []
    if sp.scheme not in ("http", "https"):
        return []
    host = (sp.hostname or "").lower()
    if not any(k in host for k in SEARCH_ENGINE_HOSTS):
        return []
    q = parse_qs(sp.query, keep_blank_values=False)
    out = []
    for k in SEARCH_PARAMS:
        for v in q.get(k, []):
            v = unquote(v).strip()
            if _is_junk_term(v):
                continue
            out.append(v)
    return out


def _norm_term(t: str) -> str:
    return re.sub(r"\s+", " ", t.strip().lower())


def analyze_chromium(prof: Profile, agg: Agg, since: datetime | None,
                     want_downloads: bool, max_rows: int) -> None:
    staged = stage_database(prof.db)
    agg.how = staged.how
    try:
        conn = open_ro(staged.path)
    except Exception as e:      # noqa: BLE001
        agg.notes.append(f"打开失败：{e}")
        staged.cleanup()
        return

    try:
        if not has_table(conn, "urls"):
            agg.notes.append("非标准 Chromium 结构（缺 urls 表），跳过")
            return

        ucols = cols_of(conn, "urls")
        vcols = cols_of(conn, "visits")
        has_visits = has_table(conn, "visits") and "visit_time" in vcols

        # ---------- 1) 逐条访问（时间分布 + 域名计数） ----------
        if has_visits:
            sql = ("SELECT u.url AS url, u.title AS title, v.visit_time AS vt, "
                   "v.transition AS tr FROM visits v JOIN urls u ON v.url = u.id")
            params: tuple = ()
            if since is not None:
                # WebKit 微秒 → 与 since 比较
                lo = int((since.timestamp() + WEBKIT_DELTA) * 1_000_000)
                sql += " WHERE v.visit_time >= ?"
                params = (lo,)
            sql += " LIMIT ?"
            params = params + (max_rows,)
            try:
                cur = conn.execute(sql, params)
                while True:
                    rows = cur.fetchmany(5000)
                    if not rows:
                        break
                    for r in rows:
                        url = r["url"] or ""
                        host = _clean_host(url)
                        dt = webkit_to_dt(r["vt"] or 0)
                        agg.add_visit(dt, registrable(host) if host else "",
                                      url, int(r["tr"] or 0))
                        if not host:
                            continue
                        reg = registrable(host)
                        if r["title"]:
                            t = str(r["title"]).strip()
                            if t and not BAD_TITLE_PAT.match(t):
                                agg.title_df[t] += 1
                        for term in _extract_search_from_url(url):
                            agg.add_search(term, dt, strict=True)
            except Exception as e:      # noqa: BLE001
                agg.notes.append(f"visits 查询异常：{e}")
        else:
            agg.notes.append("无 visits 表，时间分布退化为按 last_visit_time 估算")

        # ---------- 2) URL 维度（去重数 / 手输 / 高价值标题） ----------
        need = ["url", "title", "visit_count", "typed_count", "last_visit_time"]
        if all(c in ucols for c in need):
            sql = ("SELECT url, title, visit_count, typed_count, last_visit_time "
                   "FROM urls WHERE hidden = 0 AND visit_count > 0")
            rows = conn.execute(sql).fetchall()
            for r in rows:
                url = r["url"] or ""
                host = _clean_host(url)
                if not host:
                    continue
                reg = registrable(host)
                agg.total_urls += 1
                agg.host_urls[reg].add(url)
                agg.host_paths[reg][safe_url_path(url, 2)] += 1
                if (r["typed_count"] or 0) > 0:
                    agg.host_typed[reg] += int(r["typed_count"])
                dt = webkit_to_dt(r["last_visit_time"] or 0)
                if dt and since is not None and dt < since:
                    dt = None          # 超出时间窗的 URL 不参与首末次与跨度统计
                if dt:
                    if reg not in agg.host_first or dt < agg.host_first[reg]:
                        agg.host_first[reg] = dt
                    if reg not in agg.host_last or dt > agg.host_last[reg]:
                        agg.host_last[reg] = dt
                    if agg.date_min is None or dt < agg.date_min:
                        agg.date_min = dt
                    if agg.date_max is None or dt > agg.date_max:
                        agg.date_max = dt
                if (r["typed_count"] or 0) > 0 and r["title"]:
                    agg.typed_samples.append(
                        (reg, safe_url_path(url, 2), str(r["title"])[:70]))
                if r["title"]:
                    # 阈值放在「合并后」而不是单个 URL 上：同一标题常常
                    # 分散在几十个 URL 里，单条 visit_count 都很小
                    agg.top_titles.append((max(1, int(r["visit_count"] or 1)),
                                           str(r["title"])[:80], reg))
                if not has_visits:
                    # 无 visits 时用 URL 维度补域名计数
                    agg.host_visits[reg] += max(1, int(r["visit_count"] or 1))
        else:
            agg.notes.append("urls 表字段不全，已跳过 URL 维度统计")

        # ---------- 3) 搜索词表（最可靠的意图信号） ----------
        if has_table(conn, "keyword_search_terms"):
            kcols = cols_of(conn, "keyword_search_terms")
            term_col = "term" if "term" in kcols else ("normalized_term" if "normalized_term" in kcols else None)
            if term_col:
                try:
                    sql = f"SELECT {term_col} AS term FROM keyword_search_terms"
                    for r in conn.execute(sql):
                        raw = r["term"]
                        if raw:
                            agg.add_search(str(raw), None, strict=False)
                except Exception as e:      # noqa: BLE001
                    agg.notes.append(f"搜索词表读取异常：{e}")

        # ---------- 4) 下载（可选） ----------
        if want_downloads and has_table(conn, "downloads"):
            try:
                dcols = cols_of(conn, "downloads")
                pathcol = "target_path" if "target_path" in dcols else (
                    "current_path" if "current_path" in dcols else None)
                if pathcol:
                    sql = f"SELECT {pathcol} AS p, mime_type, start_time FROM downloads"
                    for r in conn.execute(sql):
                        p = r["p"] or ""
                        if not p:
                            continue
                        name = os.path.basename(str(p).replace("\\", "/"))
                        ext = os.path.splitext(name)[1].lower()
                        dt = webkit_to_dt(r["start_time"] or 0)
                        agg.downloads.append((name[:60], ext, (r["mime_type"] or "")[:40], dt))
            except Exception as e:      # noqa: BLE001
                agg.notes.append(f"下载表读取异常：{e}")

    finally:
        try:
            conn.close()
        except Exception:
            pass
        staged.cleanup()


def analyze_firefox(prof: Profile, agg: Agg, since: datetime | None,
                    want_downloads: bool, max_rows: int) -> None:
    staged = stage_database(prof.db)
    agg.how = staged.how
    try:
        conn = open_ro(staged.path)
    except Exception as e:      # noqa: BLE001
        agg.notes.append(f"打开失败：{e}")
        staged.cleanup()
        return

    try:
        if not has_table(conn, "moz_places"):
            agg.notes.append("非标准 Firefox 结构（缺 moz_places），跳过")
            return

        has_hv = has_table(conn, "moz_historyvisits")
        if has_hv:
            sql = ("SELECT p.url AS url, p.title AS title, h.visit_date AS vd, "
                   "h.visit_type AS vt FROM moz_historyvisits h "
                   "JOIN moz_places p ON h.place_id = p.id")
            params: tuple = ()
            if since is not None:
                lo = int(since.timestamp() * 1_000_000)
                sql += " WHERE h.visit_date >= ?"
                params = (lo,)
            sql += " LIMIT ?"
            params = params + (max_rows,)
            try:
                cur = conn.execute(sql, params)
                while True:
                    rows = cur.fetchmany(5000)
                    if not rows:
                        break
                    for r in rows:
                        url = r["url"] or ""
                        host = _clean_host(url)
                        dt = prtime_to_dt(r["vd"] or 0)
                        # Firefox visit_type：1=link 2=typed 3=bookmark 7=reload
                        tmap = {1: 0, 2: 1, 3: 2, 7: 8}
                        agg.add_visit(dt, registrable(host) if host else "", url,
                                      tmap.get(int(r["vt"] or 0), 0))
                        if host and r["title"]:
                            t = str(r["title"]).strip()
                            if t and not BAD_TITLE_PAT.match(t):
                                agg.title_df[t] += 1
                        for term in _extract_search_from_url(url):
                            agg.add_search(term, dt, strict=True)
            except Exception as e:      # noqa: BLE001
                agg.notes.append(f"历史查询异常：{e}")

        try:
            for r in conn.execute(
                "SELECT url, title, visit_count, typed, last_visit_date FROM moz_places "
                "WHERE hidden = 0 AND visit_count > 0"):
                url = r["url"] or ""
                host = _clean_host(url)
                if not host:
                    continue
                reg = registrable(host)
                agg.total_urls += 1
                agg.host_urls[reg].add(url)
                agg.host_paths[reg][safe_url_path(url, 2)] += 1
                if (r["typed"] or 0) > 0:
                    agg.host_typed[reg] += 1
                    if r["title"]:
                        agg.typed_samples.append(
                            (reg, safe_url_path(url, 2), str(r["title"])[:70]))
                dt = prtime_to_dt(r["last_visit_date"] or 0)
                if dt and since is not None and dt < since:
                    dt = None
                if dt:
                    if reg not in agg.host_first or dt < agg.host_first[reg]:
                        agg.host_first[reg] = dt
                    if reg not in agg.host_last or dt > agg.host_last[reg]:
                        agg.host_last[reg] = dt
                if r["title"]:
                    # 阈值放在「合并后」而不是单个 URL 上：同一标题常常
                    # 分散在几十个 URL 里，单条 visit_count 都很小
                    agg.top_titles.append((max(1, int(r["visit_count"] or 1)),
                                           str(r["title"])[:80], reg))
                if not has_hv:
                    agg.host_visits[reg] += max(1, int(r["visit_count"] or 1))
        except Exception as e:      # noqa: BLE001
            agg.notes.append(f"places 统计异常：{e}")

        # Firefox 无 keyword_search_terms 表，搜索词已从 URL 参数提取
        if want_downloads and has_table(conn, "moz_annos"):
            try:
                for r in conn.execute(
                    "SELECT content FROM moz_annos WHERE anno_attribute_id IN "
                    "(SELECT id FROM moz_anno_attributes WHERE name="
                    "'downloads/destinationFileURI')"):
                    c = r["content"] or ""
                    if c:
                        name = unquote(c.split("/")[-1])
                        agg.downloads.append(
                            (name[:60], os.path.splitext(name)[1].lower(), "", None))
            except Exception:
                pass

    finally:
        try:
            conn.close()
        except Exception:
            pass
        staged.cleanup()


# ══════════════════════════════════════════════════════════════════════
# 六、标题 n-gram：纯标准库下唯一能挖中文语义的手段
# ══════════════════════════════════════════════════════════════════════

CJK_BLOCK = re.compile(r"[\u4e00-\u9fff]{2,}")
EN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]{2,}")


# 标题里高频但纯属页面框架的块，不应作为话题输出
NOISE_BLOCKS = {
    "用户登录", "登录页", "统一身份", "身份认证", "统一身份认证", "网登录页",
    "上网登录", "课程详情", "详情", "我的", "个人", "个人中心", "系统", "中心",
    "首页", "官网", "欢迎您", "试用版", "双语试用版", "免费试用", "加载中",
    "请稍候", "跳转中", "登录", "注册", "帮助中心", "联系我们", "隐私政策",
    "页面不存在", "访问受限", "无权限", "服务异常", "服务器", "网络错误",
    "正在加载", "正在跳转", "提示信息", "错误页面", "找不到页面",
}


def extract_ngrams(titles: Counter, min_df: int = 3, max_ratio: float = 0.35) -> list[tuple[str, int]]:
    """
    从页面标题里提取有区分度的中文片段。

    为什么要先处理「整块」再做滑窗
    ────────────────────────────────
    真实数据里大量标题共用同一个模板（如「XXX - 某某在线学习平台」）。
    如果直接对每个标题做 2–4 字滑窗，模板会被切成
    「学习与考」「全学习与」「习与考试」……这些片段的 df 完全相同、
    长度相同、互不包含，去重逻辑全部失效，最终输出几十行纯噪声。
    （第一版就是这么错的，实测产物可直接当反面教材。）

    所以分三步：
      1) 先统计完整汉字块（标题按非汉字切开的片段）的 df。
         出现 >= min_df 次的块视为「模板或高频短语」，整块作为一个候选，
         **且不再从其内部切 n-gram**。
      2) 只对低频块做 2–4 字滑窗，此时碎片量大幅下降。
      3) 合并后做「被更长候选覆盖」的剔除。
    """
    if not titles:
        return []
    total_titles = len(titles)

    # ── 1) 完整汉字块的 df ──
    block_df: Counter = Counter()
    for title, cnt in titles.items():
        for blk in CJK_BLOCK.findall(title):
            if 2 <= len(blk) <= 16:
                block_df[blk] += cnt
    hot = {b: c for b, c in block_df.items() if c >= min_df}

    # ── 2) 低频块才做滑窗 ──
    gram_df: Counter = Counter()
    for title, cnt in titles.items():
        seen = set()
        for blk in CJK_BLOCK.findall(title):
            if blk in hot:
                continue                     # 整块已作候选，不再切碎
            L = len(blk)
            for n in (2, 3, 4):
                if L < n:
                    break
                for i in range(L - n + 1):
                    seen.add(blk[i:i + n])
        for g in seen:
            gram_df[g] += cnt

    # 频次上限：样本量大时才用比例卡（去掉站名这类无区分度的高频词）；
    # 样本量小时比例会误杀真信号，因此给一个绝对下界。
    upper = max(min_df + 2, total_titles * max_ratio)
    cand: dict[str, int] = {}
    for g, c in gram_df.items():
        if min_df <= c <= upper and g not in STOP_GRAMS and g not in NOISE_BLOCKS:
            cand[g] = c
    for b, c in hot.items():
        if b not in STOP_GRAMS and b not in NOISE_BLOCKS:
            cand[b] = max(cand.get(b, 0), c)

    if not cand:
        return []

    # ── 3) 覆盖剔除：短片段若被更长的候选包含且频次接近，说明它是碎片 ──
    ordered = sorted(cand.items(), key=lambda kv: (-len(kv[0]), -kv[1]))
    keep: dict[str, int] = {}
    for g, c in ordered:
        redundant = False
        for big, bc in keep.items():
            if len(big) > len(g) and g in big and c <= bc * 1.15 + 1:
                redundant = True
                break
        if not redundant:
            keep[g] = c

    # 排序加字典序兜底：df 和长度都相同时，靠 dict 的插入顺序会导致
    # 同一份数据两次运行输出顺序不同（实测过）。加 kv[0] 让结果可复现。
    return sorted(keep.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))


# 标题里高频但纯属页面框架 / 报错信息的英文词
EN_NOISE = {
    "title", "website", "business", "found", "recognizing", "undefined",
    "null", "none", "nan", "login", "logout", "signin", "signup", "error",
    "index", "home", "homepage", "page", "main", "default", "portal",
    "please", "sorry", "welcome", "loading", "close", "open", "next",
    "prev", "previous", "back", "more", "less", "click", "here", "submit",
    "cancel", "confirm", "delete", "edit", "save", "search", "result",
    "results", "detail", "details", "list", "view", "show", "hide",
    "unknown", "test", "demo", "sample", "example", "temp", "tmp",
    "http", "https", "www", "html", "php", "aspx", "jsp", "json",
    "javascript", "iframe", "frame", "cookie", "session", "token",
    "user", "users", "admin", "account", "profile", "setting", "settings",
    "notice", "warning", "info", "debug", "trace", "exception",
    "sso", "ticket", "belike", "campusnetwork", "oauth", "captcha",
    "like", "exe", "cos", "boss", "four", "five", "six",
}


def extract_en_terms(titles: Counter, min_df: int = 2) -> list[tuple[str, int]]:
    """
    从标题里抓英文术语（技术栈、软件名、品牌、产品名）。

    过滤三类噪声（都来自实测）：
      - 页面框架词：Title / website / business / undefined / sso / ticket
      - 参数泄漏：fromProIframe、lms-graph（URL query 的 key 混进标题）
      - 域名残片：a.b.example.com（被截断的多级子域，看着像术语其实是网址）

    同一术语常有多种大小写写法（dps / DPS、apex / APEX、figma / Figma），
    按小写归并，展示时取出现次数最多的那个写法。
    """
    df: Counter = Counter()
    forms: dict[str, Counter] = defaultdict(Counter)

    for title, cnt in titles.items():
        seen: set[str] = set()
        for w in EN_WORD.findall(title):
            lw = w.lower()
            if lw in STOP_EN or lw in EN_NOISE or lw in seen:
                continue
            if re.fullmatch(r"[\w-]+(\.[\w-]+){2,}", w):
                continue                      # 三段以上带点 → 域名残片
            if re.search(r"[a-z][A-Z][a-z]*[A-Z]", w):
                continue                      # 驼峰拼接痕迹过重（ProIframe）
            seen.add(lw)
            df[lw] += cnt
            forms[lw][w] += 1

    out: list[tuple[str, int]] = []
    # 不用 most_common：它在计数相同时按插入顺序排，同一份数据两次运行顺序会变。
    # 显式按 (-计数, 小写词) 排，保证输出可复现。
    for lw, c in sorted(df.items(), key=lambda kv: (-kv[1], kv[0]))[:150]:
        if c < min_df:
            continue
        best = forms[lw].most_common(1)[0][0]
        out.append((best, c))
    return out


# ══════════════════════════════════════════════════════════════════════
# 七、Markdown 生成
# ══════════════════════════════════════════════════════════════════════

# 单独拷走 browser_extract.py 时的降级 prompt（正常情况走 prompt_head.py）
# 主版本：code/prompt_head.py 的 v12；本段是 v9 的「核心版」，按浏览器单源裁剪。
# 差异已知：v12 把 6.2 细分机制从「允许」改成「该拆必须拆」，颜文字 3–5 收到 3–4，
#           本段尚未跟进。只在导入 prompt_head 失败时才走到这里，允许落后一版。
#
# ⚠ 第三处手工同步点。三份内容互不依赖，是为了让任意单个 .py 能被单独拷走：
#     1. code/prompt_head.py            ← v12 起为手工定稿（v9–v11 由 gen_prompt_head.py 生成）
#     2. code/msime_extract.py          ← _PROMPT_FALLBACK（词库单源，现为 v9 核心版）
#     3. code/browser_extract.py        ← 本段（浏览器单源，现为 v9 核心版）
#   改规程时三处都要动。
_PROMPT_FALLBACK = """# 用户画像写作守则（核心版 · 仅浏览器）

> 完整版见同目录 prompt_head.py。本版是单文件便携时的兜底，规则一致但压得很紧。

你是一个观察力很好、并且知道自己会看错的人。不是占卜师，不是心理医生，不给建议。
**说准 > 说多；说"不知道" > 编一个。这是一个人写给另一个人的话，不是报告。**

## 材料能撑住什么
- **打开过某页不等于读过**。跳转、预加载、误点、登录墙都会留痕。
- 没有完整 URL、没有停留时长、没有点击，只有「访问过」这个事实。
- 可信度排序：**搜索词 > 域名+次数+时间跨度 > 页面标题 > 中文 n-gram 片段**。
- n-gram 是从标题切出来的，**不是真实词语**，只能当话题线索，不能当原词引用。
- 通用站点（搜索引擎首页、门户、邮箱后台）没有信息量。某个站次数高，
  可能只是他的工作后台——那是基础设施，不是兴趣。
- 时间窗跨度差一倍以上，禁止直接比次数。

## 能算的指标（动笔前算完）
| 指标 | 公式 | 判读 |
|---|---|---|
| 回访密度 R | 访问次数 ÷ 独立页面数 | R≥3 反复回同一处；R≤1.3 线性消费 |
| 聚散 D | 跨度天数 ÷ 访问次数 | D<0.5 一件具体的事；D>10 一个持续状态 |
| 手输率 | 手输次数 ÷ 访问次数 | 书签是习惯，手输是意图 |
| 拐点 | 单站首末间隔 ≥14 天空档；或月度环比 ≥2 倍 | 唯一能写成"正在发生"的 |

**缺席（词库有、浏览器没有）和双源交集算不出来。** 没有词库这一侧，
不许用"我没看到"推"他没做"，也不许写"这件事不在屏幕上发生"——
你手里只有屏幕的证据。

## 筛料与判断
- **陌生人测试**：这条会不会出现在随机陌生人的同类数据里？会，就扔。
- **独占优先于频次**：同群体里人人都有的，再高频也说明不了他。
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

## 隐私
判据不是"是不是敏感字段"，是**这段文字 + 公开语境，能不能唯一指认一个人**。
警惕组合：机器名 + 用户名。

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


def build_prompt_head() -> str:
    """
    画像分析的 prompt 头。

    内容全部在 prompt_head.py 里（三个脚本共用一个来源，避免改一处漏一处）。
    这里只负责取用；prompt_head.py 不在同目录时退回上面的简版。
    """
    import pathlib
    here = str(pathlib.Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        from prompt_head import build_prompt, SCOPE_BRW
        return build_prompt(SCOPE_BRW)
    except Exception:
        return _PROMPT_FALLBACK


def _bar(n: int, peak: int, width: int = 28) -> str:
    """条形图：峰值映射到 width 个字符；有数据时至少 1 个，避免看不见。"""
    if peak <= 0 or n <= 0:
        return "█"
    return "█" * max(1, round(n / peak * width))


def _dt(d) -> str:
    return d.strftime("%Y-%m-%d") if d else "—"


def _num(n) -> str:
    return f"{n:,}" if n else "—"


def build_md(aggs: list, meta: dict, show_url: bool, with_head: bool = True) -> str:
    """
    把聚合结果渲染成 Markdown。

    设计上的两个取舍：
      1. 只用统计量，不落任何原始 URL（--show-url 也只给 host+path，剥掉 query）。
      2. 每个源单独成一节，不做跨源合并——profile 之间的差异本身就是信息
         （「工作」和「私人」两个 profile 的站点结构往往完全不同）。
    """
    out: list[str] = []
    w = out.append

    if with_head:
        w(build_prompt_head())

    # ---------- 采集说明 ----------
    w("# 数据部分\n")
    w("以下全部为程序自动统计，未经人工修改。\n")
    w("")
    w("## 采集说明\n")
    w(f"- 采集时间：{meta.get('now', '')}")
    w("- 工具：browser_extract.py（纯标准库，零网络请求，只读）")
    w(f"- 覆盖范围：{meta.get('scope', '')}")
    if meta.get("since"):
        w(f"- 时间过滤：仅 {meta['since']} 之后的记录")
    w("")
    w("| 数据源 | profile | 读取方式 | 访问次数 | 独立页面 | 时间跨度 |")
    w("|---|---|---|---|---|---|")
    tv = tu = 0
    for a in aggs:
        tv += a.total_visits
        tu += a.total_urls
        span = f"{_dt(a.date_min)} → {_dt(a.date_max)}" if a.date_min else "—"
        w(f"| {a.browser} | {a.label} | {a.how or '—'} | "
          f"{_num(a.total_visits)} | {_num(a.total_urls)} | {span} |")
    if len(aggs) > 1:
        w(f"| **合计** | | | **{_num(tv)}** | **{_num(tu)}** | |")
    w("")

    # ---------- 逐源 ----------
    for a in aggs:
        w("\n---\n")
        w(f"## {a.browser} · {a.label}\n")

        if a.date_min and a.date_max:
            # .days 已经是不含零头的天数差，不要再减 1（减了会少算一天）
            days = max(0, (a.date_max - a.date_min).days)
            w(f"共 {a.total_visits:,} 次访问、{a.total_urls:,} 个独立页面，"
              f"跨度 {days} 天（{_dt(a.date_min)} → {_dt(a.date_max)}）\n")
        else:
            w(f"共 {a.total_visits:,} 次访问、{a.total_urls:,} 个独立页面\n")

        for note in a.notes:
            w(f"> 注：{note}\n")

        # ---- 站点排行 ----
        if a.host_visits:
            w("### 站点访问排行（按访问次数）\n")
            w("| # | 域名 | 类别 | 访问次数 | 独立页面 | 手输次数 | 首次访问 | 末次访问 |")
            w("|---|---|---|---|---|---|---|---|")
            for i, (host, n) in enumerate(a.host_visits.most_common(), 1):
                typed = a.host_typed.get(host, 0)
                w(f"| {i} | {host} | {classify_host(host)} | {n:,} | "
                  f"{len(a.host_urls.get(host, ())):,} | "
                  f"{typed if typed else '—'} | "
                  f"{_dt(a.host_first.get(host))} | {_dt(a.host_last.get(host))} |")
            w("")

            # ---- 类别汇总 ----
            cat_visits: Counter = Counter()
            cat_hosts: dict[str, set] = defaultdict(set)
            for host, n in a.host_visits.items():
                cat = classify_host(host)
                cat_visits[cat] += n
                cat_hosts[cat].add(host)
            total = sum(cat_visits.values()) or 1
            w("### 按类别汇总\n")
            w("| 类别 | 站点数 | 访问次数 | 占比 |")
            w("|---|---|---|---|")
            for cat, n in cat_visits.most_common():
                w(f"| {cat} | {len(cat_hosts[cat])} | {n:,} | {n / total * 100:.1f}% |")
            w("")

        # ---- 手输域名 ----
        if a.host_typed:
            w("### 手动输入过的域名（用户主动敲的，目的性最强）\n")
            w("| 域名 | 手输次数 | 类别 |")
            w("|---|---|---|")
            for host, n in a.host_typed.most_common():
                w(f"| {host} | {n} | {classify_host(host)} |")
            w("")

        # ---- 搜索词 ----
        if a.searches:
            w(f"### 搜索关键词（共 {len(a.searches)} 个不同的词，按出现次数）\n")
            w("| 搜索词 | 次数 | 首次 | 末次 |")
            w("|---|---|---|---|")
            for key, n in a.searches.most_common():
                orig = a.search_orig.get(key, key)
                w(f"| {orig} | {n} | {_dt(a.search_first.get(key))} | "
                  f"{_dt(a.search_last.get(key))} |")
            w("")

        # ---- 中文片段 ----
        if a.title_df:
            grams = extract_ngrams(a.title_df)
            if grams:
                w("### 页面标题里的高频中文片段\n")
                w("> 从全部页面标题中切出的 2–4 字片段，按「出现在多少个不同标题里」排序。"
                  "不是完整词语，是话题碎片。\n")
                w("| 片段 | 出现标题数 |")
                w("|---|---|")
                for g, n in grams[:120]:
                    w(f"| {g} | {n} |")
                w("")

            # ---- 英文术语 ----
            terms = extract_en_terms(a.title_df)
            if terms:
                w("### 页面标题里的英文术语\n")
                w("| 术语 | 出现标题数 |")
                w("|---|---|")
                for t, n in terms[:80]:
                    w(f"| {t} | {n} |")
                w("")

        # ---- 反复访问的标题 ----
        if a.top_titles:
            # 必须按 (标题, 站点) 先合并再排名。
            # 同一个标题常常散落在几十个 URL 里（带不同的查询参数 / 分P / 章节），
            # 直接按 URL 列会让「学习空间」这种标题重复出现二十几行，还不显示真实热度。
            # 只按标题合并，不区分站点：同一个页面常在多个域名下出现
            # （huawei.com / huaweicloud.com / baidu 缓存页），拆开算会低估真实热度。
            merged: Counter = Counter()
            host_of: dict[str, str] = {}
            for n, t, host in a.top_titles:
                merged[t] += n
                host_of.setdefault(t, host)
            rows = sorted(((n, t, host_of[t]) for t, n in merged.items()),
                          key=lambda r: (-r[0], r[1]))[:60]
            w("### 反复访问的页面标题\n")
            w("| 访问次数 | 标题 | 所属站点 |")
            w("|---|---|---|")
            for n, t, host in rows:
                w(f"| {n:,} | {t} | {host} |")
            w("")

        # ---- 高频路径（仅 --show-url）----
        if show_url and a.host_paths:
            rows: list[tuple[int, str, str]] = []
            for host, paths in a.host_paths.items():
                for path, n in paths.most_common(3):
                    rows.append((n, host, path))
            if rows:
                w("### 高频路径（已剥离查询参数与 fragment）\n")
                w("| 站点 | 路径 | 次数 |")
                w("|---|---|---|")
                for n, host, path in sorted(rows, reverse=True)[:40]:
                    w(f"| {host} | {path} | {n} |")
                w("")

        # ---- 下载（仅 --downloads）----
        if a.downloads:
            w("### 下载过的文件\n")
            w("| 文件 | 类型 | 时间 |")
            w("|---|---|---|")
            for name, mime, ts in a.downloads[:40]:
                w(f"| {name} | {mime or '—'} | {_dt(ts)} |")
            w("")

        # ---- 时间分布 ----
        if a.month:
            peak = max(a.month.values())
            w("### 月度活跃度\n")
            w("| 年月 | 访问次数 | |")
            w("|---|---|---|")
            for ym in sorted(a.month):
                w(f"| {ym} | {a.month[ym]:,} | {_bar(a.month[ym], peak)} |")
            w("")

        if a.hour:
            peak = max(a.hour.values())
            w("### 时段分布（0–23 点，本地时间）\n")
            w("| 时段 | 访问次数 | |")
            w("|---|---|---|")
            for h in range(24):
                n = a.hour.get(h, 0)
                w(f"| {h:02d}:00 | {n:,} | {_bar(n, peak)} |")
            w("")
            night = sum(a.hour.get(h, 0) for h in range(0, 6))
            tot = sum(a.hour.values()) or 1
            w(f"深夜（0–5 点）占比：**{night / tot * 100:.1f}%**\n")

        if a.weekday:
            names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
            peak = max(a.weekday.values())
            w("### 星期分布\n")
            w("| 星期 | 访问次数 | |")
            w("|---|---|---|")
            for i, nm in enumerate(names):
                n = a.weekday.get(i, 0)
                w(f"| {nm} | {n:,} | {_bar(n, peak)} |")
            w("")

        if a.transitions:
            tot = sum(a.transitions.values()) or 1
            w("### 访问来源类型\n")
            w("| 类型 | 次数 | 占比 |")
            w("|---|---|---|")
            for k, n in a.transitions.most_common():
                w(f"| {CORE_TRANSITION.get(k, str(k))} | {n:,} | {n / tot * 100:.1f}% |")
            w("")

    return "\n".join(out) + "\n"


def self_test() -> int:
    """
    用合成数据跑一遍完整流程，确认程序没坏。
    在临时目录构造一份假的 Chromium History 和一份假的 Firefox places.sqlite，
    跑完整流程并断言关键结果。
    """
    print("=" * 62)
    print("自测模式：使用合成数据，不读取本机任何真实记录")
    print("=" * 62)
    fails = []

    def check(name: str, cond: bool, detail: str = ""):
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
        if not cond:
            fails.append(name)

    tmp = Path(tempfile.mkdtemp(prefix="bhist_selftest_"))
    try:
        # ---- 构造 Chromium 库 ----
        chrome_dir = tmp / "User Data" / "Default"
        chrome_dir.mkdir(parents=True)
        db = chrome_dir / "History"
        c = sqlite3.connect(str(db))
        c.executescript("""
        CREATE TABLE urls(id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR,
          visit_count INTEGER NOT NULL DEFAULT 0, typed_count INTEGER NOT NULL DEFAULT 0,
          last_visit_time INTEGER NOT NULL, hidden INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER NOT NULL,
          visit_time INTEGER NOT NULL, from_visit INTEGER,
          transition INTEGER NOT NULL DEFAULT 0, segment_id INTEGER,
          visit_duration INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE keyword_search_terms(keyword_id INTEGER NOT NULL,
          url_id INTEGER NOT NULL, term LONGVARCHAR NOT NULL, normalized_term LONGVARCHAR);
        """)
        # 已知时间：2024-06-01 12:00:00 UTC
        known = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        wk = int((known.timestamp() + WEBKIT_DELTA) * 1_000_000)
        rows = [
            (1, "https://github.com/owner/repo", "GitHub 仓库主页", 5, 2, wk),
            (2, "https://www.bilibili.com/video/BV1xx", "【折纸】教程合集 - 哔哩哔哩", 3, 0, wk + 3600_000_000),
            (3, "https://www.zhihu.com/question/123", "如何评价摄影构图入门 - 知乎", 2, 0, wk + 7200_000_000),
            (4, "https://chat.openai.com/chat", "ChatGPT", 4, 1, wk + 900_000_000),
            (5, "http://localhost:3000/dev", "本地调试", 1, 0, wk),
            (6, "chrome-extension://abcdef/page.html", "扩展页", 1, 0, wk),
        ]
        c.executemany("INSERT INTO urls VALUES (?,?,?,?,?,?,0)", rows)
        for i, r in enumerate(rows):
            c.execute("INSERT INTO visits VALUES (?,?,?,0,1,0,1000)", (i + 1, r[0], r[5]))
        c.executemany("INSERT INTO keyword_search_terms VALUES (-1,?,?,?)", [
            (1, "折纸 教程", "折纸 教程"),
            (3, "摄影 构图", "摄影 构图"),
        ])
        c.commit()
        c.close()

        # ---- 构造 Firefox 库 ----
        ff_dir = tmp / "profiles" / "abc123.default-release"
        ff_dir.mkdir(parents=True)
        ffdb = ff_dir / "places.sqlite"
        f = sqlite3.connect(str(ffdb))
        f.executescript("""
        CREATE TABLE moz_places(id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR,
          visit_count INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0, typed INTEGER DEFAULT 0,
          last_visit_date INTEGER);
        CREATE TABLE moz_historyvisits(id INTEGER PRIMARY KEY, from_visit INTEGER,
          place_id INTEGER, visit_date INTEGER, visit_type INTEGER, session INTEGER);
        """)
        pr = int(known.timestamp() * 1_000_000)
        f.execute("INSERT INTO moz_places VALUES (1,'https://arxiv.org/abs/2401.00001','论文标题 - arXiv',2,0,1,?)", (pr,))
        f.execute("INSERT INTO moz_historyvisits VALUES (1,0,1,?,2,0)", (pr,))
        f.commit()
        f.close()

        # ---- 路径发现 ----
        p1 = Profile("Chrome", "chromium", "Default", db, chrome_dir)
        p2 = Profile("Firefox", "firefox", "default-release", ffdb, ff_dir)

        # ---- 时间戳转换 ----
        got = webkit_to_dt(wk)
        check("WebKit 时间戳转换", got is not None and got.astimezone(timezone.utc) == known,
              f"{got} vs {known}")
        check("Firefox PRTime 转换", prtime_to_dt(pr) is not None)
        check("非法时间戳返回 None", webkit_to_dt(0) is None and webkit_to_dt(2**62) is None)

        # ---- 域名归一化 ----
        check("registrable 去 www", registrable("www.bilibili.com") == "bilibili.com",
              registrable("www.bilibili.com"))
        check("registrable 二级后缀", registrable("www.xxx.edu.cn") == "xxx.edu.cn",
              registrable("www.xxx.edu.cn"))
        check("registrable 子域归并", registrable("space.bilibili.com") == "bilibili.com",
              registrable("space.bilibili.com"))

        # ---- 分析 ----
        a1 = Agg("Chrome", "Default", "chromium")
        analyze_chromium(p1, a1, None, False, 10000)
        check("Chrome 访问被统计", a1.total_visits >= 5, f"{a1.total_visits} 次")
        check("localhost 被过滤", "localhost" not in a1.host_visits)
        check("chrome-extension 被过滤", all("extension" not in h for h in a1.host_visits))
        check("搜索词被提取", len(a1.searches) >= 2, f"{list(a1.searches)}")
        check("手输域名被识别", a1.host_typed.get("github.com", 0) > 0,
              f"{dict(a1.host_typed)}")

        a2 = Agg("Firefox", "default-release", "firefox")
        analyze_firefox(p2, a2, None, False, 10000)
        check("Firefox 访问被统计", a2.total_visits >= 1, f"{a2.total_visits} 次")
        check("Firefox 手输被识别", a2.host_typed.get("arxiv.org", 0) > 0)

        # ---- n-gram ----
        tdf = Counter({"【折纸】教程合集 - 哔哩哔哩": 1,
                       "折纸入门教学 - 哔哩哔哩": 1,
                       "折纸 基础 教学视频": 1,
                       "摄影构图入门 - 知乎": 1})
        grams = dict(extract_ngrams(tdf, min_df=2))
        check("n-gram 提取到「折纸」", "折纸" in grams, f"{list(grams)[:6]}")

        # ---- Markdown ----
        md = build_md([a1, a2], {"now": "2024-06-01 12:00", "scope": "测试"}, False)
        # 检查 prompt 头是否存在。用守则标题里的稳定成分，不绑版本号——
        # 否则每次改规程版本都要动自检，这个检查就成了维护负担。
        # v9 的标题是「用户画像写作守则」，v12 改成了「画像输出规程 · v12（最终版）」。
        # 绑死任何一个版本的字面量，改一次规程就要动一次自检，这条检查迟早会被改坏；
        # 这里只认「md 开头确实挂了一段规程」这件事。
        head = md[:400]
        check("md 含 prompt 头",
              head.lstrip().startswith("#") and ("规程" in head or "守则" in head),
              (head.strip().splitlines()[0][:40] if head.strip() else "空"))
        check("md 含站点排行", "站点访问排行" in md)
        check("md 默认不含完整 URL", "github.com/owner/repo" not in md)
        check("md 生成成功且有体积", len(md) > 3000, f"{len(md)} 字符")

        print("-" * 62)
        if fails:
            print(f"结果：{len(fails)} 项失败 → {fails}")
            return 1
        print("结果：全部通过")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════
# 九、CLI
# ══════════════════════════════════════════════════════════════════════

def cmd_list(profiles: list[Profile]) -> int:
    print("=" * 72)
    print("发现的浏览器历史库（只列路径，不读取任何内容）")
    print("=" * 72)
    if not profiles:
        print("未发现任何支持的浏览器历史库。")
        return 1
    for i, p in enumerate(profiles, 1):
        try:
            size = p.db.stat().st_size
            mtime = datetime.fromtimestamp(p.db.stat().st_mtime)
            mt = f"{mtime:%Y-%m-%d %H:%M}"
        except Exception:
            size, mt = 0, "—"
        sides = [s.lstrip("-").upper() for s in SQLITE_SIDE if Path(str(p.db) + s).is_file()]
        print(f"\n[{i}] {p.browser} · {p.label}  ({p.engine})")
        print(f"    路径 : {p.db}")
        print(f"    大小 : {size/1024:.1f} KB   最后修改 : {mt}")
        print(f"    边文件: {', '.join(sides) if sides else '无'}")
    print("")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="采集浏览器历史并生成画像素材 Markdown（纯标准库，只读，零网络）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python browser_extract.py                   采集并生成 浏览器历史.md
  python browser_extract.py --list            只列出发现的库
  python browser_extract.py --days 365        只取最近一年
  python browser_extract.py --merge 历史.md   追加到已有 md 后面
  python browser_extract.py --show-url        额外输出脱敏路径
  python browser_extract.py --downloads       额外输出下载文件
  python browser_extract.py --self-test       合成数据自测
""")
    ap.add_argument("-o", "--output", default="浏览器历史.md", help="输出 Markdown 路径")
    ap.add_argument("--json", nargs="?", const="浏览器历史.json", default=None,
                    help="同时输出结构化 JSON（可选路径）")
    ap.add_argument("--list", action="store_true", help="只列出发现的库，不读内容")
    ap.add_argument("--self-test", action="store_true", help="合成数据自测，不碰真实数据")
    ap.add_argument("--days", type=int, default=0, help="只取最近 N 天的记录（默认全部）")
    ap.add_argument("--browser", default="", help="只采集指定浏览器（逗号分隔，如 Edge,Chrome）")
    ap.add_argument("--show-url", action="store_true", help="额外输出脱敏 URL 路径")
    ap.add_argument("--downloads", action="store_true", help="额外输出下载文件列表")
    ap.add_argument("--no-prompt", action="store_true", help="不写入 prompt 头，只输出数据部分")
    ap.add_argument("--merge", default="", help="把数据部分追加到指定已存在的 md 文件末尾")
    ap.add_argument("--max-visits", type=int, default=2_000_000, help="每个库最多读取的访问条数")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    profiles = discover_profiles()

    # 浏览器筛选
    if args.browser:
        want = {x.strip().lower() for x in args.browser.split(",") if x.strip()}
        profiles = [p for p in profiles if p.browser.lower() in want]

    if args.list:
        return cmd_list(profiles)

    if not profiles:
        print("未发现任何支持的浏览器历史库。", file=sys.stderr)
        print("请确认已安装 Chrome / Edge / Firefox，且至少用过一次。", file=sys.stderr)
        return 1

    since = None
    if args.days > 0:
        since = datetime.now(timezone.utc) - timedelta(days=args.days)

    aggs: list[Agg] = []
    for p in profiles:
        print(f"[采集] {p.browser} · {p.label} ...", flush=True, end="")
        a = Agg(p.browser, p.label, p.engine)
        try:
            if p.engine == "chromium":
                analyze_chromium(p, a, since, args.downloads, args.max_visits)
            else:
                analyze_firefox(p, a, since, args.downloads, args.max_visits)
        except Exception as e:      # noqa: BLE001
            a.notes.append(f"采集异常：{type(e).__name__}: {e}")
        print(f" {a.total_visits:,} 次访问 / {a.total_urls:,} 页面（{a.how}）")
        aggs.append(a)

    # 丢掉空源（如 Guest Profile）
    usable = [a for a in aggs if a.host_visits or a.searches]
    empty = [a for a in aggs if not (a.host_visits or a.searches)]
    for a in empty:
        print(f"[跳过] {a.browser} · {a.label}：无有效记录")

    if not usable:
        print("所有数据源都没有有效记录。", file=sys.stderr)
        return 1

    browsers = sorted({a.browser for a in usable})
    meta = {
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scope": " / ".join(f"{a.browser}·{a.label}" for a in usable),
        "since": f"{args.days} 天前" if args.days else "",
        "browsers": browsers,
    }

    md = build_md(usable, meta, args.show_url, with_head=not (args.no_prompt or args.merge))

    if args.merge:
        target = Path(args.merge)
        if not target.is_file():
            print(f"[错误] --merge 目标不存在：{target}", file=sys.stderr)
            return 1
        with target.open("a", encoding="utf-8") as f:
            f.write("\n\n---\n\n# 附加数据：浏览器历史\n\n")
            f.write(md)
        print(f"[完成] 已追加到 {target}")
        outpath = target
    else:
        outpath = Path(args.output)
        try:
            if outpath.parent and not outpath.parent.exists():
                outpath.parent.mkdir(parents=True, exist_ok=True)   # 别让 -o 指向新目录时炸掉
            outpath.write_text(md, encoding="utf-8")
        except OSError as exc:
            print(f"[错误] 无法写入 {outpath}：{exc}", file=sys.stderr)
            print("提示：文件可能正被其他程序占用。", file=sys.stderr)
            return 1
        print(f"[完成] {outpath}  ({len(md):,} 字符)")

    # ---- JSON ----
    if args.json:
        payload = {
            "generated_at": meta["now"],
            "total_visits": sum(a.total_visits for a in usable),
            "total_urls": sum(a.total_urls for a in usable),
            "sources": [{
                "browser": a.browser,
                "profile": a.label,
                "engine": a.engine,
                "read_mode": a.how,
                "visits": a.total_visits,
                "urls": a.total_urls,
                "date_min": a.date_min.isoformat() if a.date_min else None,
                "date_max": a.date_max.isoformat() if a.date_max else None,
                "notes": a.notes,
                "hosts": [{"host": h, "category": classify_host(h), "visits": n,
                           "urls": len(a.host_urls.get(h, ())),
                           "typed": a.host_typed.get(h, 0)}
                          for h, n in a.host_visits.most_common(200)],
                "searches": [{"term": a.search_orig.get(t, t), "count": n,
                              "first": a.search_first[t].isoformat() if t in a.search_first else None,
                              "last": a.search_last[t].isoformat() if t in a.search_last else None}
                             for t, n in a.searches.most_common(500)],
                "hour_hist": {str(h): a.hour.get(h, 0) for h in range(24)},
                "weekday_hist": {str(i): a.weekday.get(i, 0) for i in range(7)},
                "month_hist": dict(sorted(a.month.items())),
                "transitions": {CORE_TRANSITION.get(k, str(k)): v
                                for k, v in a.transitions.most_common()},
                "title_ngrams": dict(extract_ngrams(a.title_df, 3)[:150]),
                "downloads": [{"name": n, "ext": e, "time": d.isoformat() if d else None}
                              for n, e, m, d in a.downloads],
            } for a in usable],
        }
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        print(f"[完成] {args.json}")

    # ---- 摘要 ----
    print("\n" + "=" * 56)
    print("采集摘要")
    print("=" * 56)
    for a in usable:
        span = ""
        if a.date_min and a.date_max:
            span = f"  {a.date_min:%Y-%m-%d} → {a.date_max:%Y-%m-%d}"
        print(f"{a.browser}·{a.label}: {a.total_visits:,} 次访问, "
              f"{len(a.host_visits)} 个站点, {len(a.searches)} 个搜索词{span}")
    print(f"合计: {sum(a.total_visits for a in usable):,} 次访问")

    print("\n下一步：把生成的 md 整个贴给任意 AI 模型即可得到画像。")
    print("提醒：文件里有真实浏览痕迹，不要直接推到公开仓库。")
    return 0


if __name__ == "__main__":
    force_utf8_stdio()
    sys.exit(main())
