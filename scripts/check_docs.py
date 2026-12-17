#!/usr/bin/env python3
"""文档准入门禁。

定位：**这是 gate，不是质量保障。**

它只查「客观且必须为真」的事——判错不会逼人改坏内容，且能进 git hook / CI：

1. 链接可达（断链）
2. 空文件 / 读取失败（不能当作通过）
3. 孤儿文档（docs/ 下有文件但索引没列）
4. ADR 状态一致性（文件头状态 vs docs/README.md 索引行）
5. supersede 双向一致（A 声明取代 B 决策 i ↔ B 决策 i 标注被取代，两处必须成对）

**它查不出结构腐化**：分层错位、判据冲突、ADR 粒度失控、缺层、改写式复述、
术语漂移——那些靠 SKILL.md 的 review checklist 自查。

已删除的旧检查（及原因）：
- 行数 / 条数上限 —— 代理指标，会逼人为过检查而压缩内容
- 关键词措辞匹配 —— 误伤故意写的「明确排除的方案」，漏检改写式复述
- plan↔ADR 逐字重复 —— 真复述几乎都是改写的，且不查 spec↔ADR

用法：
    python3 check_docs.py [项目根目录]

退出码：0 = 通过；1 = 有问题；2 = 目录不存在
零依赖，只用标准库。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

LINK = re.compile(r"\]\(([^)\s]+\.md)(?:#[^)\s]*)?\)")
STATUS_WORDS = ("proposed", "accepted", "rejected", "deprecated", "superseded")
# 取代方声明：## supersede 节内的加粗「**ADR-x 决策 N**」。「不受影响」条目无加粗，天然排除。
SUP_CLAIM = re.compile(r"\*\*ADR-(\d+)\s*决策\s*(\d+)\*\*")
# 被取代方标注：「本决策 N 已被 [ADR-x](...) supersede」。
SUP_ANNOT = re.compile(r"本决策\s*(\d+)\s*已被\s*\[?ADR-(\d+)\]?")
SUP_SECTION = re.compile(r"^##\s+supersede\s*$", re.I | re.M)
PROBLEMS: list[str] = []


def bad(f: Path, msg: str) -> None:
    PROBLEMS.append(f"{f}: {msg}")


def read(f: Path) -> str | None:
    try:
        text = f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        bad(f, f"读取失败（{type(e).__name__}）—— 不能当作通过")
        return None
    if not text.strip():
        bad(f, "空文件")
        return None
    return text


def check_links(files: list[Path]) -> None:
    for f in files:
        text = read(f)
        if text is None:
            continue
        body = re.sub(r"```.*?```", "", text, flags=re.S)  # 代码块里的路径不是链接
        for m in LINK.finditer(body):
            target = m.group(1)
            if "://" in target:
                continue
            if not (f.parent / target).resolve().exists():
                bad(f, f"断链 → {target}")


def check_orphans(root: Path) -> None:
    idx = read(root / "docs" / "README.md")
    if idx is None:
        return
    for d in ("adr", "standards", "research"):
        p = root / "docs" / d
        if not p.is_dir():
            continue
        for f in sorted(p.glob("*.md")):
            if f.name != "README.md" and f.name not in idx:
                bad(f, "孤儿文档 —— docs/README.md 未索引")


def check_adr_status(root: Path) -> None:
    adr_dir = root / "docs" / "adr"
    idx = read(root / "docs" / "README.md")
    if not adr_dir.is_dir() or idx is None:
        return
    for f in sorted(adr_dir.glob("[0-9][0-9][0-9]-*.md")):
        text = read(f)
        if text is None:
            continue
        head = "\n".join(text.splitlines()[:15]).lower()
        own = next((w for w in STATUS_WORDS if w in head), None)
        if own is None:
            bad(f, "头部 15 行内找不到状态词（proposed / accepted / rejected / deprecated / superseded）")
            continue
        row = next((ln for ln in idx.splitlines() if f.name in ln), None)
        if row is not None and own not in row.lower():
            bad(f, f"状态不一致 —— 文件头是「{own}」，docs/README.md 索引行里没有")


def check_supersede_bidirectional(root: Path) -> None:
    """决策级 supersede 双向一致。

    取代方（ADR-X 的 ## supersede 节）写「**ADR-Y 决策 N**」→ 被取代方（ADR-Y 决策 N）
    必须写「本决策 N 已被 ADR-X supersede」，反之亦然。只查「改一边忘另一边」的对称性错误，
    查不出「两边都忘了翻」——那靠 review checklist。文件级 supersede（状态行 superseded by）
    不查双向，目标文件存在性已由断链检查兜住。
    """
    adr_dir = root / "docs" / "adr"
    if not adr_dir.is_dir():
        return
    claims: set[tuple[int, int, int]] = set()  # (superseder, target, decision)
    annots: set[tuple[int, int, int]] = set()  # (target, decision, superseder)
    num2path: dict[int, Path] = {}
    for f in sorted(adr_dir.glob("[0-9][0-9][0-9]-*.md")):
        text = read(f)
        if text is None:
            continue
        m = re.match(r"(\d+)", f.name)
        if not m:
            continue
        self_num = int(m.group(1))
        num2path[self_num] = f
        for sec in SUP_SECTION.finditer(text):
            body = text[sec.end():]
            nxt = re.search(r"^##\s", body, re.M)
            if nxt:
                body = body[:nxt.start()]
            for cm in SUP_CLAIM.finditer(body):
                claims.add((self_num, int(cm.group(1)), int(cm.group(2))))
        for am in SUP_ANNOT.finditer(text):
            annots.add((self_num, int(am.group(1)), int(am.group(2))))

    for sup, tgt, dec in sorted(claims):
        if (tgt, dec, sup) not in annots:
            bad(num2path.get(sup, Path(f"ADR-{sup:03d}")),
                f"声明取代 ADR-{tgt:03d} 决策 {dec}，但 ADR-{tgt:03d} 决策 {dec} 无「本决策 N 已被 ADR-x supersede」标注")
    for tgt, dec, sup in sorted(annots):
        if (sup, tgt, dec) not in claims:
            bad(num2path.get(tgt, Path(f"ADR-{tgt:03d}")),
                f"决策 {dec} 标注「已被 ADR-{sup:03d} supersede」，但 ADR-{sup:03d} 的 ## supersede 节无对应「**ADR-{tgt:03d} 决策 {dec}**」条目")


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    root = Path(args[0]).resolve() if args else Path.cwd()
    if not root.is_dir():
        print(f"目录不存在：{root}", file=sys.stderr)
        return 2

    # 检查范围显式声明，不扫 poc / 代码目录
    # 注意：根目录的项目级文档（README / RELEASE_NOTES / CHANGELOG）同样受断链保护 ——
    # 它们是对外可见的入口，坏链接最容易被外部读者先撞到。
    files: list[Path] = []
    for pat in ("docs/**/*.md", "specs/**/*.md"):
        files += [f for f in root.glob(pat) if "templates" not in f.parts]
    # 根目录的项目级文档（对外可见，同样要受断链保护）
    for name in ("CHANGELOG.md", "README.md", "RELEASE_NOTES.md"):
        files.append(root / name)
    files = sorted(f for f in files if f.is_file())

    check_links(files)
    check_orphans(root)
    check_adr_status(root)
    check_supersede_bidirectional(root)

    print(f"检查目录：{root}（{len(files)} 个文档）\n")
    if PROBLEMS:
        print(f"❌ 未通过（{len(PROBLEMS)}）")
        for p in PROBLEMS:
            print(f"  {p}")
        print("\n注意：门禁通过 ≠ 文档没问题。结构问题见 SKILL.md 的 review checklist。")
        return 1
    print("✅ 门禁通过（断链 / 空文件 / 孤儿文档 / ADR 状态 / supersede 双向一致）")
    print("注意：门禁通过 ≠ 文档没问题。结构问题见 SKILL.md 的 review checklist。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
