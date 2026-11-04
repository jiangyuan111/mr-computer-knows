# -*- coding: utf-8 -*-
"""CI 静态检查：这个项目有两条硬约束，靠人和靠文档都守不住，得让机器守。

1. 不引入第三方依赖 —— 只用标准库
2. 不引入网络 I/O   —— 唯一的例外是 urllib.parse（纯字符串解析）

用法：
    python tools/ci_checks.py

退出码 0 表示通过，1 表示发现问题。
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

# 会发起网络 I/O 的模块。urllib.parse 是例外，单独放行
BANNED_NET = {
    "socket", "ssl", "http", "urllib3", "requests", "httpx", "aiohttp",
    "ftplib", "smtplib", "poplib", "imaplib", "telnetlib", "xmlrpc",
    "webbrowser", "asyncio", "selectors", "socketserver",
}

# 允许的具体子模块（纯工具函数，不碰网络）
ALLOWED_SUBMODULES = {"urllib.parse"}

# 同仓库内的本地模块，不算第三方依赖
LOCAL_MODULES = {
    "prompt_head", "msime_extract", "browser_extract", "_assemble", "app",
}


def module_name(node: ast.AST) -> list[str]:
    """取出 ImportFrom 的完整模块名（含子模块）。"""
    if isinstance(node, ast.ImportFrom):
        base = node.module or ""
        # 相对导入（from . import x）跳过
        if node.level:
            return []
        return [base]
    return []


def check_file(path: pathlib.Path) -> list[str]:
    problems: list[str] = []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError) as exc:
        return [f"{path}: 无法解析 → {exc}"]

    for node in ast.walk(tree):
        names: list[str] = []

        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = module_name(node)

        for full in names:
            top = full.split(".")[0]

            # ① 网络 I/O
            if full in ALLOWED_SUBMODULES:
                continue
            if top in BANNED_NET:
                problems.append(
                    f"{path}:{node.lineno} 引入了网络模块 `{full}` "
                    f"（本项目承诺零网络 I/O）"
                )
                continue

            # ② 第三方依赖
            if top in LOCAL_MODULES or top in sys.stdlib_module_names:
                continue
            problems.append(
                f"{path}:{node.lineno} 引入了非标准库模块 `{full}` "
                f"（本项目承诺零第三方依赖）"
            )

    return problems


def main() -> int:
    targets = sorted(ROOT.glob("code/*.py")) + sorted(ROOT.glob("tools/*.py"))
    if not targets:
        print("没有找到任何 .py 文件，路径可能不对", file=sys.stderr)
        return 1

    problems: list[str] = []
    for path in targets:
        problems += check_file(path)

    if problems:
        print("发现以下问题：\n")
        for item in problems:
            print("  ✗", item)
        print(f"\n共 {len(problems)} 处。请修正后再提交。")
        return 1

    print(f"✓ 检查通过：{len(targets)} 个文件，无网络模块、无非标准库依赖")
    return 0


if __name__ == "__main__":
    sys.exit(main())
