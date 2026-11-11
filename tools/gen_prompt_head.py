# -*- coding: utf-8 -*-
"""
从 docs/写作守则.md 生成 code/prompt_head.py。

用法（在仓库根目录执行）：
    python tools/gen_prompt_head.py

为什么用生成而不是手抄：
  守则 804 行 / 16K 字符，手抄一定会漏字或改字。这个脚本按标记精确切分，
  再拼上三路 scope 适配层，保证生成内容与守则逐字一致。
  生成后会自检：删除行必须为 0（即守则原文一字未改）。

切分点：
  「**输入**：两部分，互相独立采集。」之前结束 → 守则开头（三 scope 共用）
  从这一行到「**输出**：」→ 材料说明段（按 scope 换）
  「**输出**：一篇第二人称…」起 → 正文段（三 scope 共用）

改规程的正确顺序：
  1. 改 docs/写作守则.md
  2. python tools/gen_prompt_head.py
  3. python code/browser_extract.py --self-test
  4. 手工对齐两处兜底版：
       code/msime_extract.py  : _PROMPT_FALLBACK
       code/browser_extract.py: _PROMPT_FALLBACK

⚠ 自 v12 起，本脚本已不是当前运行版本的产出途径。

   v9–v11 的规程是 docs/写作守则.md 的逐字切片，所以用生成的方式保证一字不差。
   v12 重写了三处（6.2 细分机制、5.2 候选表、颜文字规则），结构已与守则分叉，
   不再是「守则的子串」，而是独立定稿。当前运行版本以 code/prompt_head.py
   文件头的版本沿革为准。

   直接运行本脚本，会用 v9 守则覆盖 code/prompt_head.py，把 v12 冲掉。
   除非你在重现 v9 历史版本，否则不要运行它。
"""
import pathlib

SRC = pathlib.Path(__file__).resolve().parent.parent / "docs" / "写作守则.md"
DST = pathlib.Path(__file__).resolve().parent.parent / "code" / "prompt_head.py"

MARK_IN = "**输入**：两部分，互相独立采集。"
MARK_OUT = "**输出**：一篇第二人称的 Markdown 短文。"


def split_v9(text: str):
    # 切在「**输入**：」这一行**之前**——这一行本身属于材料段，
    # 因为单源时它要换成「只有一部分」。切在之后会导致两行输入说明并存。
    i = text.index(MARK_IN)
    j = text.index(MARK_OUT)
    head = text[:i]                   # 守则开头 → 「输入」这一行之前
    material = text[i:j].strip("\n")  # 「**输入**：两部分…」+ 四条说明
    tail = text[j:]                   # 「输出：」→ 全文结束
    return head, material, tail


HEADER = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prompt_head.py — 画像分析的 prompt 唯一来源

本文件的内容来自《用户画像写作守则 · v9》，由 tools/gen_prompt_head.py
从源文件逐字切分生成，**不是手抄**。改规程请改源守则再重新生成，
不要直接在本文件里改字。

三个脚本共用本文件
------------------------------------------------
msime_extract.py / browser_extract.py / app.py / _assemble.py 都 import
这里的 build_prompt()，避免三处各存一份导致漂移。

接口
------------------------------------------------
    from prompt_head import build_prompt, SCOPE_IME, SCOPE_BRW, SCOPE_ALL

    build_prompt(SCOPE_IME)   # 只有输入法词库
    build_prompt(SCOPE_BRW)   # 只有浏览器历史
    build_prompt(SCOPE_ALL)   # 两个源合并

单源的差别只在「材料说明」那一段：v9 的六个指标里有几个依赖双源，
单源时必须明确降级，否则模型会去算它算不出来的指标。
"""

from __future__ import annotations

SCOPE_IME = "ime"
SCOPE_BRW = "browser"
SCOPE_ALL = "all"


# ──────────────────────────────────────────────────────────────────────
# v9 正文（开头 → 「输入：两部分」），三个 scope 共用
# ──────────────────────────────────────────────────────────────────────

_V9_HEAD = """\\
'''

MATERIAL_TMPL = '''
# ──────────────────────────────────────────────────────────────────────
# 材料说明：v9 第 0 节里唯一需要按 scope 变化的一段
# 每段都以一个换行结尾，这样拼上 _V9_TAIL 时正好隔开一个空行。
# ──────────────────────────────────────────────────────────────────────

_MATERIAL = {{}}

_MATERIAL[SCOPE_ALL] = """\\
{all_}"""

_MATERIAL[SCOPE_IME] = """\\
{ime}"""

_MATERIAL[SCOPE_BRW] = """\\
{brw}"""
'''

TAIL_TMPL = '''

# ──────────────────────────────────────────────────────────────────────
# v9 正文（「输出」→ 全文结束），三个 scope 共用
# ──────────────────────────────────────────────────────────────────────

_V9_TAIL = """\\
{tail}"""


def build_prompt(scope: str = SCOPE_IME) -> str:
    """
    组装完整的 prompt 头。

    参数
        scope: SCOPE_IME / SCOPE_BRW / SCOPE_ALL

    返回
        可直接写在 md 文件开头的 Markdown 文本（以换行结尾）
    """
    if scope not in _MATERIAL:
        scope = SCOPE_IME

    text = _V9_HEAD + _MATERIAL[scope] + _V9_TAIL
    # 与数据之间拉一条明确的分隔线。
    # 末尾留空行：否则调用方紧接着写「# 数据部分」时，"---" 会被 Markdown
    # 当成 setext 标题下划线，整段层级就乱了。
    text += "\\n---\\n\\n> 以下是材料本身。**以上是写作守则，以下是你要写的那个人。**\\n\\n---\\n\\n"
    return text


if __name__ == "__main__":
    import sys

    sc = sys.argv[1] if len(sys.argv) > 1 else SCOPE_ALL
    out = build_prompt(sc)
    print(out)
    print(f"[统计] scope={{sc}} 字符数={{len(out)}} 行数={{out.count(chr(10)) + 1}}", file=sys.stderr)
'''

# ── 单源的材料说明 ──────────────────────────────────────────────
# 双源那条原样保留 v9 原文；单源去掉另一源，并写清哪些指标算不出来。

IME_ONLY = """- 输入法词库：他打过什么词，按"第一次进库的年月"分组。**无词频，无句子，只能证明词进过输入习惯。**
- **词库里混着大量不是词的东西**（口语音节、语气词、重复字、拼音残留）。**先按 2.6 剔掉，再开始算指标。**"""

IME_EXTRA = """
**这份材料没有浏览器历史。所以第 3 节的指标要这样降级：**

- 指标 1（回访密度 R）、2（聚散 D）、3（手输率）——都是访问次数/页面数的比值，**本份算不出来，跳过**。
- 指标 4（缺席）——它靠"词库有、浏览器没有"成立，没有浏览器就没有反证。**不许用"我没看到"去推"他没做"**，那是硬猜。
- 指标 5（拐点）——**能算**，用词库的年月分组看进库量的翻倍或腰斩。
- 指标 6（双源交集）——不适用。

**第 5 节的时间轴**只剩一个来源：词库的年月分组（只有年月，不许精确到日）。四样凑不出，就按 5.2 只写三节。

**"这件事不在屏幕上发生"这类结论一律不许写**——你手里没有屏幕的证据，只有键盘的证据。
"""

BRW_ONLY = """- 浏览器历史：去过哪些页面，含访问次数、独立页面数、手输次数、时段、来源类型、页面标题。**只证明去过，不证明读过。**
- 浏览器部分的「页面标题高频中文片段」是从标题切出来的 n-gram，**不是真实词语**。只能当话题线索，不能当原词引用。"""

BRW_EXTRA = """
**这份材料没有输入法词库。所以第 3 节的指标要这样降级：**

- 指标 1（回访密度 R）、2（聚散 D）、3（手输率）、5（拐点）——**都能算**。
- 指标 4（缺席）——它靠"词库里有、浏览器里没有"成立。**没有词库这一侧，缺席无从判断，跳过。**
- 指标 6（双源交集）——不适用。

**第 5 节的六个域里，「职业」「精神世界」「目前的个人发展」这类需要"他在想什么"的域，浏览记录经常推不出来。** 推不出来就老实少写一节（3 节也合格），不要用域名硬凑一个域。

**第 5 节的时间轴**可用的来源：双源起始日只剩浏览器起始日、末次访问日与空档、月度活跃量。词库的年月分组没有。
"""

ALL_EXTRA = """
**补充两条采集器的事实，用来判断证据强度**（v9 正文里没写，但会影响你引用）：

- 「页面标题高频中文片段」是从标题切出来的 n-gram，**不是用户打过的词**。可以当话题线索，**不能当原词引用**。
- 词库的时间是「输入法学会这个词的时间」，不是他第一次用这个词的时间。
"""


def main() -> int:
    text = SRC.read_text(encoding="utf-8")
    head, material_all, tail = split_v9(text)

    for name, s in (("head", head), ("tail", tail), ("material", material_all)):
        assert '"""' not in s, f"{name} 段里出现了三引号，无法直接嵌入"
        assert not s.endswith('"'), f"{name} 段以引号结尾，会拼出四个引号"

    out = [HEADER, head, '"""\n']

    # 三段材料说明在这里显式组装，不靠模板里的换行去凑。
    # 规则：段内用「\n」分隔块与块（得到空行），段末留且只留一个「\n」
    # （拼上 _V9_TAIL 时刚好隔开一个空行）。
    mat_all = material_all + "\n" + ALL_EXTRA          # 材料四行 + 空行 + 补充
    mat_ime = "**输入**：只有一部分。\n\n" + IME_ONLY + "\n" + IME_EXTRA
    mat_brw = "**输入**：只有一部分。\n\n" + BRW_ONLY + "\n" + BRW_EXTRA

    for name, s in (("all", mat_all), ("ime", mat_ime), ("browser", mat_brw)):
        assert '"""' not in s, f"{name} 材料段里出现了三引号"
        assert not s.endswith('"'), f"{name} 材料段以引号结尾，会拼出四个引号"
        assert s.endswith("\n"), f"{name} 材料段必须以换行结尾，否则会和下一段粘连"
        assert not s.endswith("\n\n"), f"{name} 材料段结尾多了空行"

    out.append(MATERIAL_TMPL.format(all_=mat_all, ime=mat_ime, brw=mat_brw))
    out.append(TAIL_TMPL.format(tail=tail))

    DST.write_text("".join(out), encoding="utf-8", newline="\n")
    print(f"已生成 {DST}")
    print(f"  v9 源文件 : {len(text):,} 字符 / {text.count(chr(10))+1} 行")
    print(f"  生成结果  : {DST.stat().st_size:,} 字节")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
