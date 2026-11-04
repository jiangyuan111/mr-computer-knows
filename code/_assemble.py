# -*- coding: utf-8 -*-
"""
复刻 app.py 的 _assemble 逻辑，把两段合并成一份完整 md。
与界面唯一的差别是：这里从命令行参数拿路径，方便脚本化验证。
"""
import sys
import pathlib

from prompt_head import build_prompt, SCOPE_ALL


def force_utf8_stdio() -> None:
    """把 stdout / stderr 就地切成 UTF-8。

    与两个采集器里的同名函数一致：Windows 英文系统的控制台代码页是 cp1252，
    打印中文会 UnicodeEncodeError。reconfigure 不换文件对象，管道与重定向同样有效。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass

DATA_MARK = "# 数据部分"

BROWSER_HEAD = """# 第二部分：浏览器历史

> 本部分与第一部分**互相独立采集**，覆盖的时间范围往往不同——浏览器一般只保留
> 最近几十天，而词库能追溯数年。比较两部分的活跃度之前，先确认时间窗是否可比，
> 否则会得出「近期比过去活跃」这类由采样偏差造成的假结论。
>
> 各条的解读边界已在开头总说明里写过，不重复。这里只需额外记住一句：
> **这一部分记录的是「去过哪里」，不是「读过什么」。**

"""


def main(out_path: str, part_path: str) -> int:
    out = pathlib.Path(out_path)
    part = pathlib.Path(part_path)

    text = out.read_text(encoding="utf-8")
    body = part.read_text(encoding="utf-8").lstrip()

    # 1) 换头：输入法段带的「单源版」prompt 换成跨源版
    idx = text.find(DATA_MARK)
    if idx <= 0:
        print("ERROR: 输入法段里找不到数据标记", file=sys.stderr)
        return 2
    head = build_prompt(SCOPE_ALL)
    if head:
        text = head + text[idx:]

    # 2) 浏览器段：剥掉它自己的「# 数据部分」与重复的那句说明
    if body.startswith(DATA_MARK):
        body = body[len(DATA_MARK):].lstrip()
        lead = "以下全部为程序自动统计，未经人工修改。"
        if body.startswith(lead):
            body = body[len(lead):].lstrip()

    text = text.rstrip() + "\n\n---\n\n" + BROWSER_HEAD + body
    out.write_text(text, encoding="utf-8")

    print(f"组装完成：{len(text)} 字符 → {out.resolve()}")
    return 0


if __name__ == "__main__":
    force_utf8_stdio()
    if len(sys.argv) != 3:
        print("用法: python _assemble.py <主输出.md> <浏览器段.md>", file=sys.stderr)
        sys.exit(1)
    sys.exit(main(sys.argv[1], sys.argv[2]))
