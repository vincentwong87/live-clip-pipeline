# 开拍提示词模板（环节 3）

**状态**：草案（待 03/04 实现时固化进代码）
**日期**：2026-12-08
**用途**：环节 3 调用开拍 `chat`（分析）与 `smartedit`（包装）时的 prompt / 参数模板
**关联**：[ADR-012](../adr/012-kaipai-default-edit-route.md)｜[STD-005 术语表](005-fabric-glossary.md)｜[RES-004 §9](../research/004-kaipai-edit-capability-measured.md)
**维护**：术语表更新 → 同步本模板的「术语表」段。**改 prompt 等于改产品定义，须人审**（spec §4.1）

---

## 0. 硬约束（先看这个）

| 约束 | 事实 | 影响 |
|---|---|---|
| **`smartedit` 无 prompt 参数** | 契约字段只有 `videoFile` / `templateMaterialId` / `enableQuickCut` / `lang` / `detach` | 术语表无法从**输入侧**注入标题生成。输出侧覆盖可行且已实测，但**默认不做**（[ADR-012 决策 4](../adr/012-kaipai-default-edit-route.md) 2026-12-08 修订）—— 勿把「可覆盖」误读成「该覆盖」 |
| **`chat` 有 `-p`，是唯一可注入术语的入口** | — | 但 `chat` 出片 40 豆且质量更差 ⇒ **术语注入只作用于分析环节** |
| **`chat` 分析 0 豆，出片 40 豆** | 扣费发生在出片那步 | prompt 里「不要出片 / 等我确认」两句**必需**，少了它 agent 会自行编排扣 40 豆 |
| **`chat` 无 `--validate-only`** | 仅 `smartedit` / `mixed-cut` / `tool` 有 | 扣费前无法本地校验，分析请求失败要查 `history` 再决定是否重发 |
| **`quick_replies` 不可编程** | `reply --answer` 三种格式全 `no pending interrupt` | 变通：同 session 发 `chat -r` 把选择当新消息 |
| **英文字幕吞空格** | 英文 word-level 拼接缺陷 | **英文字幕必须本地自建**，不可 prompt 规避 |

---

## 1. `chat` 分析 prompt（0 豆）

### 1.1 模板

```
这是一段直播讲解切片（{{duration}} 秒）。请只做内容分析，不要生成任何成片，不要调用混剪或模板，不要出片。

【术语表 · 字幕与文字必须使用以下正词】
{{glossary_block}}

【禁止出现的词】
功效词：antibacterial / antimicrobial / anti-odor / UV / UPF / skincare / cooling / ice-feel / quick-dry / heating / hypoallergenic
绝对化：only / the only / No.1 / leading / the finest / award-winning
无源数字：姆米数、克重、透气率、抗菌率、洗涤保持率
材质虚标：商品名强调高价纤维但含量极低时，标题改走版型/手感/图案，痕量纤维不进标题

【任务】
把语音内容按三类标注，给出起止时间戳（精确到秒）：
1. 闲聊：与商品无关的寒暄、个人闲聊、中英文切换尝试、直播控场、观众互动。短视频必须剔除。
2. 香云纱知识讲解：面料工艺、历史故事、文化背景、保养方法等科普内容。可保留。
3. 衣服讲解：具体某款的版型、材质、卖点、上身效果。短视频主体。

【款数判定 · 独立于术语】
- 每款必须给出画面里可辨识的**颜色**与**轮廓**（如「黑色上衣橙边」「白色蕾丝衬衫」）。
- **颜色或轮廓不同即为两款**，即使面料术语相同也不得合并。
- 逐款列出起止时间，**不得因面料相同而合并**。
- 画面描述只写你确实看到的：主播是「穿着」还是「手持」要分清；空镜（无人）单独标注。

同时标注：一共出现几款衣服？每款起止时间？每款"卖点最密集"是哪几秒？

输出 JSON：
{
  "segments": [{"start": 秒, "end": 秒, "category": "闲聊|知识讲解|衣服讲解", "summary": "..."}],
  "styles": [{
    "style_index": 1,
    "start": 秒, "end": 秒,
    "fabric_term": "术语表正词",
    "color_and_style": "画面可见的颜色与轮廓",
    "carried_or_worn": "穿着|手持|人台|衣架",
    "selling_point_dense_range": [起, 止]
  }],
  "empty_frames": [{"start": 秒, "end": 秒}]
}

只输出分析结果，等我确认后再决定是否出片。
```

### 1.2 `{{glossary_block}}` 展开规则

从 [STD-005](005-fabric-glossary.md) §2–§3 生成，每条一行：

```
四经绞罗（英文 Si Jing Jiao Luo gauze weave）—— ASR 常误识为：似锦角罗、四阴角罗、丝巾角落、市井角楼、市井角罗
绞罗（Jiao Luo gauze weave）—— 未标"四经"时禁写 Si Jing
花罗（Hua Luo / floral leno）—— 底布织法，非染整工艺
重缎（heavyweight satin）—— "重锻"是笔误，禁写
老缎（Lao Duan）—— 禁写 vintage/1970s/reclaimed/antique
顺纡绉（crinkled silk）
香云纱（Xiangyunsha / Gambiered Silk）
红云纱（Hongyunsha / red gambiered silk）
油丝（Yousi）—— 禁自造 oil silk
薯莨（shuliang）
浮光锦（Shu brocade）—— 禁写 Xiangyunsha
绵羊毛（Wool）—— ≠ Merino，写 Merino = 材质虚标
水溶羊毛 —— 禁写 Water-Soluble Wool，改 100% Wool + Water-soluble spun
```

**注入量控制**：全量约 13 行。**不要把 37K 知识库原文塞进 prompt** —— 知识库是叙述性文本，术语表才是可注入投影。

### 1.3 已验证效果（n=1，谨慎采信）

| 项 | 结果 |
|---|---|
| 术语纠偏 | ✅ agent 明确回报「已按术语表校正 ASR 误识词」，`fabric_term` 全为正词 |
| 款数判定 | ❌ **注入后 3 款误报为 2 款**（款 1 黑色上衣被并入款 2） |
| 画面描述 | ❌ 写「主播身上穿着的衬衫」，实际是**手持** |

⇒ §1.1 的「款数判定 · 独立于术语」段就是为修这个问题加的，**但该修正尚未验证**。

> ⚠️ **样本量警告**：n=1。术语注入的净效果需 2–3 次重复验证才能确认是系统性问题还是单次波动。

---

## 2. `smartedit` 包装参数（8 豆）

```bash
kaipai smartedit \
  --video-file <本地切片路径> \
  --enable-quick-cut 1
# --template-material-id 省略 → 服务端随机（用户 2026-12-08 定：不锁模板）
```

| 参数 | 取值 | 说明 |
|---|---|---|
| `--video-file` | 本地单款切片 | 30–50s；服务端限制 600s / 300MB / 4096px（[RES-004 §7](../research/004-kaipai-edit-capability-measured.md)） |
| `--template-material-id` | **省略**（用户 2026-12-08 定） | 随机模板。理由：无法 CLI 枚举模板、无法评估哪个最优，锁一个未经比选的模板是伪确定性。实测 `SEC0094` 固定后**可复现**，需要复现时再显式传 |
| `--enable-quick-cut` | `1` | 文字快剪，实测 39s → 31.7s（精简 19%，不做大幅压缩） |
| `--lang` | `zh-Hans`（默认） | 客户端语言，**不影响字幕语言** |

**术语表在此环节无输入侧注入点**（契约无 prompt 字段）⇒ 纠偏只能走输出侧覆盖，
而**输出侧覆盖默认不做**（[ADR-012 决策 4](../adr/012-kaipai-default-edit-route.md) 2026-12-08 修订）。
**开拍出片即终态。**

### 2.1 标题本地覆盖 —— 例外工具，默认不执行

> **⚠️ 2026-12-08 降级**：本节原为「标准流程」，用户推翻。
> 事故：03 按本节在开拍成片上叠了 300px 黑底条 + 两条文案，**画蛇添足**。
> 用户原话：「剪辑的事情交给开拍，我们只需要用好提示词即可……万不得已下载下来再后处理」。

**触发条件（唯一）**：人工判定开拍标题出现**术语错词**（如「四经绞罗」被认成「丝巾角落」）。
未触发时**不得执行本节任何命令**。

触发后须同时满足：① 显式开 `--apply-overlay`（默认 `False`）② 人工核对覆盖矩形不遮主播面部 ③ 记进 CHANGELOG。

```bash
ffmpeg -i <smartedit 成片> -vf "\
  drawbox=x=100:y=140:w=940:h=300:color=black@0.9:t=fill,\
  drawtext=fontfile=/System/Library/Fonts/STHeiti\ Medium.ttc:text='<正词标题>':fontsize=110:fontcolor=white:x=(w-text_w)/2:y=165:borderw=4,\
  drawtext=fontfile=/System/Library/Fonts/STHeiti\ Medium.ttc:text='<副标题>':fontsize=96:fontcolor=0xFFE08A:x=(w-text_w)/2:y=305:borderw=4" \
  -c:v libx264 -crf 20 -c:a copy <输出>
```

**正词来源**：`chat` 分析的 `styles[].fabric_term`（术语表注入后已为正词）+ 人工确认的标题文案。

**实测结论**（`evidence/004-title-override-test.jpg`）：原错词标题完全遮住、无残影；同一模板内标题区位置固定（5s / 20s 两帧一致）。

**⚠️ 三个残留问题**：

| 问题 | 现状 | 选项 |
|---|---|---|
| 底条遮脸 | 300px 底条（1080×1920 的 15.6%）遮住主播面部上缘 | ① 按帧微调高度 ② 同色描边字精确覆盖原字（无底条）|
| 随机模板 → 覆盖矩形不可预知 | 模板随机后标题行数/字号/位置都不同，**矩形不能写死** | ① 人工审时顺手确认矩形（不新增卡点）② 本地 OCR 定位（macOS Vision，未验证）③ 通用顶部横幅（遮脸更重）|
| 风格不一致 | 本地 drawtext 与模板原生花字观感不同 | 接受，或后续找无标题模板 |
| **模板固定装饰管不到** | 如「我的城市我的家」是模板自带文案，与内容无关 | 换模板或接受 —— **覆盖也修不掉** |

---

## 3. 模板 ID 管理

**决策（用户 2026-12-08）**：**不锁模板，服务端随机。**

理由：CLI 无法枚举模板列表（只能网页 `kaipai.com/developers#templates` 人工看），无法比选；在不能评估「哪个最优」的前提下锁一个 ID 是伪确定性。随机模板换来的多样性对带货矩阵号反而是收益。

**已验证**：显式传 `SEC0094` 时服务端回传 `template_material_id: SEC0094` + `formula_id`，**可复现** —— 需要复现某条时可用，不作为默认。

---

## 4. 失败处理

| 现象 | 处理 |
|---|---|
| HTTP 504 / 网关超时 | CLI 会警告「可能已被接受，先查 history」。**先 `kaipai history` 查会话状态，确认未提交再重发**，避免重复扣费 |
| `no pending interrupt` | `quick_replies` 不可编程。改用 `chat -r <session>` 把选择当新消息发 |
| 本地超时被 kill | 任务在服务端继续跑，用 `kaipai history-detail -r <session> --watch` 追 |
| 扣费与预期不符 | 先 `kaipai user-info` 对账余额，再查 `history-detail` 里的扣费记录 |

---

## 5. 待验证清单

| # | 待验证 | 成本 | 决定什么 |
|---|---|---|---|
| 1 | §1.1 的「款数判定独立段」能否修掉漏款 | 0 豆 | prompt 定稿 |
| 2 | 术语注入净效果重复验证（n=1 → n=3） | 0 豆 | 是系统性问题还是波动 |
| 3 | 是否存在无标题模板 | 8 豆/次 | 能否去掉人工审标题卡点 |
| 4 | 本地能否覆盖 smartedit 烧录的标题 | 0（本地） | 同上 |
| 5 | 候选模板风格对比（挑 2–3 个） | 8 豆/个 | 系列默认模板 |
EOF
echo "模板已写" && wc -l docs/standards/006-kaipai-prompt-templates.md