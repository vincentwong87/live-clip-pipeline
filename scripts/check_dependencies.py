#!/usr/bin/env python
"""依赖准入检查（ADR-001 的机械化门禁）。

ADR-001 把依赖准入从「技术名词黑名单」改成了一条判定标准：

> 每引入一个依赖或基础设施，必须在 `plan.md` 里回答：
> **它被哪个环节用到？去掉它会怎样？**
> 答不出来 → 不引。

ADR-001 同时承认这条标准「无法机械执行」，代价是需要 review 纪律。
本脚本做的是**能机械化的那一半**：检查 `pyproject.toml` 里每个运行期依赖
是否都写明了「用在哪 + 去掉会怎样」。缺说明 = 门禁拦下。

这不是对 ADR-001 的否定，而是把「主观但必须回答」变成「回答必须落在文件里」。

用法::

    uv run python scripts/check_dependencies.py
    uv run python scripts/check_dependencies.py --pyproject pyproject.toml

退出码：
- 0 = 全部依赖都写明了
- 1 = 有依赖缺说明
- 2 = 参数/解析错误
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

#: 说明文字里必须出现的「用途」线索。
#: 刻意不含 "环节" —— 「会导致下载环节失败」提到环节但没说这个包用在哪，不算合格。
USAGE_MARKERS = ("用于", "用途", "用在", "负责")
#: 说明文字里必须出现的「去掉会怎样」线索
RATIONALE_MARKERS = ("去掉", "移除", "没有它", "缺少", "无法", "不可控")

#: 依赖名 → 正则（PEP 508 名称 + 可选 extras / 版本约束）
_NAME_RE = re.compile(r"^\s*([A-Za-z0-9._-]+)")

#: 运行时依赖清单里允许出现的行尾注释形式（不是真正的注释，是同行说明）
_INLINE_COMMENT_RE = re.compile(r"\s+#\s*(?P<text>.+)$")


def _dependency_names(specs: list[str]) -> list[str]:
    """从 PEP 508 依赖串里取出包名。"""
    names: list[str] = []
    for spec in specs:
        match = _NAME_RE.match(spec)
        if match:
            names.append(match.group(1))
    return names


def _comment_blocks(text: str) -> list[tuple[str, list[str]]]:
    """扫描原始文本，返回 [(包名, 其上方的注释行列表)]。

    只认「紧邻在依赖条目上方」的注释块 —— 中间隔了别的内容就不算。

    注意依赖数组可能写成 ``dependencies = [...]``（同一行）或跨行展开，
    两种都要能识别。
    """
    lines = text.splitlines()
    result: list[tuple[str, list[str]]] = []
    pending: list[str] = []
    in_deps = False

    for raw in lines:
        stripped = raw.strip()

        # 数组开始：`dependencies = [` 或 `[project.dependencies]`
        if stripped.startswith("dependencies") and "=" in stripped:
            in_deps = True
            # 数组**上方**紧邻的注释块同样算 —— 说明常写在数组前
            inline_after_bracket = stripped.split("[", 1)[1] if "[" in stripped else ""
            if inline_after_bracket.strip() and not inline_after_bracket.strip().startswith("]"):
                # 单行数组：dependencies = ["a>=1", "b>=2"]
                for part in inline_after_bracket.rstrip("]").split(","):
                    spec = part.strip().strip('"').strip("'")
                    if spec:
                        result.append((spec, list(pending)))
            continue

        # 数组结束：单独的 `]`
        if stripped.startswith("]"):
            in_deps = False
            pending = []
            continue

        # 其他段（[tool.xxx] 之类）—— 若在依赖数组内则不该出现，这里宽松跳过
        if stripped.startswith("[") and not in_deps:
            pending = []
            continue

        if not in_deps:
            # 数组外的注释：若紧邻下一个依赖数组就留给 pending，否则丢弃
            if stripped.startswith("#"):
                pending.append(stripped.lstrip("#").strip())
            elif not stripped:
                pending = []
            else:
                pending = []
            continue

        if stripped.startswith("#"):
            pending.append(stripped.lstrip("#").strip())
            continue

        if not stripped:
            pending = []
            continue

        inline = _INLINE_COMMENT_RE.search(raw)
        spec = _INLINE_COMMENT_RE.sub("", raw).strip().rstrip(",").strip().strip('"').strip("'")
        if spec:
            inline_text = inline.group("text").strip() if inline else ""
            block = [*pending, inline_text]
            result.append((spec, [b for b in block if b]))
        pending = []
    return result


def _has_all_markers(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def check(pyproject: Path) -> list[str]:
    """返回问题列表，空列表表示全部通过。"""
    text = pyproject.read_text(encoding="utf-8")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"pyproject.toml 解析失败: {exc}") from exc

    deps = data.get("project", {}).get("dependencies", [])
    if not deps:
        return ["pyproject.toml 里没有任何运行期依赖 —— 若确为空，请确认后再提交"]

    names = _dependency_names(deps)
    blocks = _comment_blocks(text)
    by_name = {}
    for spec, comment in blocks:
        match = _NAME_RE.match(spec)
        if match:
            by_name[match.group(1)] = comment

    problems: list[str] = []
    for name in names:
        comment = by_name.get(name, [])
        if not comment:
            problems.append(f"依赖 `{name}` 没有写明「用在哪 / 去掉会怎样」")
            continue
        joined = " ".join(comment)
        if not _has_all_markers(joined, USAGE_MARKERS):
            problems.append(f"依赖 `{name}` 的说明里没写明用于哪个环节")
            continue
        if not _has_all_markers(joined, RATIONALE_MARKERS):
            problems.append(f"依赖 `{name}` 的说明里没写明去掉它会怎样")

    return problems


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="依赖准入检查（ADR-001）")
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=Path("pyproject.toml"),
        help="pyproject.toml 路径",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if not args.pyproject.exists():
        print(f"[error] 文件不存在: {args.pyproject}", file=sys.stderr)
        return 2

    try:
        problems = check(args.pyproject)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2

    if problems:
        print("[error] 依赖准入检查未通过（ADR-001：每个依赖必须写明用在哪 + 去掉会怎样）:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print(f"[ok] 依赖准入检查通过: {args.pyproject}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
