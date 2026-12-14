# prompt-03 视觉侧真跑复验 + 端到端出片

> 背景：commit `a88bd6e` 三个改动已落地（match 候选帧 N 张 / `cover_sec`、concat `fps=30`、cover 四函数改造），但 llm 档真跑复验、封面真出图因欠额度未做（RES-039 §6 遗留 1/2）。现额度已恢复，补跑。
> 红线：**不写测试**（单测交 04、自动化交 05，RES-039 §5 补测清单已就绪）；真跑结果回填 RES-039（遗留 1/2 标关闭）。

## 任务

### 1. llm 档真跑复验（RES-039 遗留 1）

把 `config.toml` `[steps.match]` 的 `mode` 临时从 `"manual"` 切回 `"llm"`，跑：

```bash
.venv/bin/python scripts/run_step.py match --root data --session s25 --only-styles 42,22,18
```

**验收**：42 → `101-25B31`；22/18 → 同款 `101-25C10`；日志**无第二次抽帧**。跑完把 mode 切回 `"manual"`。

### 2. 封面真出图（RES-039 遗留 2）

用 `_e2e_cover_product.py`（商品图 `101-25B31_black.jpg` 参考 + 完整保真清单 → 开拍 chat 出封面），真提交烧 15 豆。

**验收**：出图**不虚构**、颜色/款式对得上商品图、门襟下半部偏移保住。

### 3. 端到端出片（推进下一步）

用 `_e2e_group42.py` 跑 group42 完整链路（match → 精剪 → concat → cover）。

**验收**：成片 **CFR 30fps**（probe 确认，smartedit 一次通过）、封面不虚构。

## 完成后

- RES-039 §6 遗留 1/2 标「✅ 已关闭」+ 附真跑结果；
- CHANGELOG 追加一条；
- 临时脚本 `_e2e_group42.py` / `_e2e_cover_product.py` 若已固化进正式接线桥则删，否则保留并标注「待固化」。
