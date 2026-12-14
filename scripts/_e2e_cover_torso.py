"""临时验证：build_cover_prompt（新代码 + 上人台要求）→ 开拍 chat 出封面。

只跑封面（15 豆），不跑出片。跑通后删。
"""

from pathlib import Path

from liveclip.cover import build_cover_prompt, cover_lines, generate_cover, resolve_cover_reference

SESSION = "7716544547778398996"
LEDGER_KEY = f"{SESSION}@3721.500"
OUT_DIR = Path(f"data/sessions/{SESSION}/clips/_packaged")
SKU = "101-25B31"
COLOR = "black"
TITLE = "四经绞罗小衫，版型合体还有省"
HASHTAGS = ["四经绞罗", "版型", "省", "女装"]


def main() -> None:
    product_img = resolve_cover_reference(SKU, COLOR)
    print("【封面】参考图（商品图）:", product_img)

    lines = cover_lines(TITLE, HASHTAGS)
    print("【封面】两行文案:", " / ".join(lines))

    prompt = build_cover_prompt(
        lines,
        fabric_term="四经绞罗",
        color_and_style="版型合体的小衫",
        product_reference=True,
    )
    dest = OUT_DIR / f"{LEDGER_KEY}.cover_torso.jpg"
    assert product_img is not None, "商品图不存在"
    out = generate_cover(
        product_img, prompt, dest, work_dir=OUT_DIR / "_cover" / (LEDGER_KEY + "_torso")
    )
    print("【封面】落盘:", out)


if __name__ == "__main__":
    main()
