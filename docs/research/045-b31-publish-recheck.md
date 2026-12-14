# RES-045 四经绞罗小衫（101-25B31）补固定 5 格文案 + publish recheck

> 交办：[prompt-03-publish-b31.md](../../prompt-03-publish-b31.md)
> 目标：用「四经绞罗小衫」这个款走一遍完整发布（recheck，人点发布）+ 对账回填。
> 状态：**步骤 1、2 完成**；步骤 3（人点发布）待用户；步骤 4（reconcile）等「发完了」再跑。

## §1 为什么要单独补文案

这个款在视频 **62 分钟处（3721.5s）**，而本次 dense 只覆盖到 ~1415.7s ⇒ **不在 subclip 范围**
⇒ `run_copy.py` / `run_step.py subcopy` 的款级入口**跑不到它**（它们按本次 dense 组生成）。

⚠️ 但**不是「规则补，非 LLM」** —— 复用了既有接口构造了一个**单组** `StyleMaterial`，
走**真 LLM 生成**（复用 `build_style_prompt` + `parse_style_response` + `make_usage_client`，
与 `subcopy.py` 同一路径），**既有代码零改动**。

新增一次性脚本：`scripts/gen_single_style_copy.py`
（⚠️ 它**不碰任何既有模块**，只读 `copy.py` 的接口 + 写目标 meta 的 4 个字段）。

## §2 步骤 1：固定 5 格新文案（LLM 生成）

### 取材

`transcript.json` 里 **3721.5–3763.4s** 的 **6 句口播原话**（照抄，未发挥）：

| 区间 | 原话 |
|---|---|
| 3721.5–3739.5 | 最后给大家讲一讲这件小衫嘛…这件衣服可能是丝巾角落做的，所以四巾角落大家知道贵嘛… |
| 3739.7–3748.3 | 为首先这个版型真的太无敌的看到吧很合体很漂亮。 |
| 3748.8–3754.6 | 就是你们哪怕有点肉肉的，你也是穿上身之后也很显瘦，但是它也不会很你看实它的余量还是有的。 |
| 3754.9–3758.5 | 所以好的衣服它的版型都是千锤百炼出来的。 |
| 3758.6–3760.9 | 我们这件衣服的版型其实也打扮了很多次的。 |
| 3761.1–3763.4 | 然后我们在很多细节上花了很多心思的。 |

### LLM 输出（Flash，`reasoning_effort=low`）

```
[{"style_index":0,"title":"四经绞罗小衫，修身有量更显瘦",
  "description":"小衫可能是四经绞罗材质，版型合体但仍留有余量，上身看起来更显瘦；主播提到这件衣服的版型经过多次打磨。",
  "specific_tag":"四经绞罗","basis":[...]}]
```

usage：input 1317 / output 660 / reasoning 463 / total 1977。

### 落盘结果（meta 只改 4 个字段，其余原样）

| 字段 | 值 |
|---|---|
| `title` | 四经绞罗小衫，修身有量更显瘦 |
| `description` | 小衫可能是四经绞罗材质，版型合体但仍留有余量，上身看起来更显瘦；主播提到这件衣服的版型经过多次打磨。 |
| `hashtags` | `["香云纱","丝绸","新加坡","马来西亚","四经绞罗"]`（固定 4 格 + 特有词） |
| `specific_tag` | 四经绞罗 |

**禁词检查通过** —— title / description / hashtags **均不含「省」**（制版词，用户明确禁）。

⚠️ **固定格是本地拼的**（ADR-017）：`merge_hashtags(specific_tag, cfg.hashtag_base)`，
`hashtag_base` 从 `config [hashtag].base` 读，**不硬编码**。
（踩坑：`parse_style_response` 只带出 `specific_tag`，最终 hashtags 要自己 merge —— 与 `subcopy.py` 同一路径。）

## §3 步骤 2：publish recheck（一次通过，未点发布）

```bash
uv run python scripts/run_publish.py --root data --session 7716544547778398996 \
    --account local-test --only 7716544547778398996@3721.500 --close-old-tabs
```

**`read_form()` 回读**：

```
款号：101-25B31
视频：…/_packaged/7716544547778398996@3721.500.published.mp4
→ status = pending  video_id = (未读到)
→ 已停在点发布前（recheck 模式 / auto 未授权）—— 等人确认（tab 已保留）

正文（93 字）：
  四经绞罗小衫，修身有量更显瘦
  小衫可能是四经绞罗材质，版型合体但仍留有余量，上身看起来更显瘦；主播提到这件衣服的版型经过多次打磨。
  #香云纱 #丝绸 #新加坡 #马来西亚 #四经绞罗
话题：5 个 mention —— #香云纱, #丝绸, #新加坡, #马来西亚, #四经绞罗
位置：滨海湾
开关：
  高清上传 = 开
  披露作品内容 = 关
  AI 生成的内容 = 开
  观众控制 = 关
  音乐版权检查 = 关
  内容快速检查 = 关
```

✅ **mention=5**（`_mention_count()` 回读，非截图颜色）｜位置=滨海湾｜AI 声明=开｜正文含新 title。

**封面沿用现成的**（`7721.500.cover.jpg`，14:21 版）：短袖小衫（真品就是短袖小衫，
**没有 T52 的「下装长出袖子」问题**），文字「小衫贴身不勒，反而更显瘦 / 上身柔软，贴身不闷」
与新文案口径一致、零错字；`.published.mp4`（17:12）烧的就是这一版 ⇒ **不需重烧封面帧**。

## §4 账本现状（⚠️ 一条历史脏数据）

recheck 写了一条**新记录**（`source_sha256` 有值 = B31 的开拍原片 hash `8ccdb3d5…` ⇒ 幂等键正确）：

```json
{"style_code":"101-25B31","source_sha256":"8ccdb3d5…","status":"pending",
 "title":"四经绞罗小衫，修身有量更显瘦","published_sha256":"bc47fad2…"}
```

⚠️ **旧记录仍在**（12-14 早期跑的，`source_sha256` **空串**、`title` 空、同一个 `published_sha256`）。
`UploadLedger.with_record` 按幂等键 `(source_sha256, account)` 去重 ⇒ **空 sha 的旧记录键不同 ⇒ 没被替换** ⇒
**同款两条 pending 并存**。

⇒ 影响：`reconcile_upload.py` 会把两条都列进「交人处理」（**不会回填错**，只是多一条噪音）。
⇒ **处置：AI 未擅自删账本记录**（账本是不可逆数据操作）—— 待用户决定是否清掉那条空 sha 的历史残留。
（顺带说明：**这不是新 bug**，是 12-14 早期「开拍原片 hash 还没落盘」时的历史残留。）

## §5 步骤 4：reconcile（等用户点发布后跑）

当前 dry-run 预览（**此时不该有匹配** —— 视频还没发布）：

```
PENDING 3 条（账号：local-test）
作品列表读到 7 条（19 位 ID + 链接文本）
⚠️ 未回填 3 条 —— 交人处理（保持 PENDING）：
   101-25B31（title='四经绞罗小衫，修身有量更显瘦'）—— 作品列表里找不到匹配
   101-25C23（title='宋锦织造，叠加螺钿工艺'）—— 作品列表里找不到匹配
   101-25B31（title='四经绞罗小衫，修身有量更显瘦'）—— 作品列表里找不到匹配
```

**用户点发布后**再跑（先 `--dry-run` 预览、再真跑）：

```bash
uv run python scripts/reconcile_upload.py --ledger data/ledger/upload.json --dry-run
uv run python scripts/reconcile_upload.py --ledger data/ledger/upload.json
```

## §6 遗留

| # | 事项 | 性质 |
|---|---|---|
| 1 | 账本里 101-25B31 的**空 sha 历史残留**与新记录并存 ⇒ reconcile 会多列一条交人项 | 待用户决定是否清理 |
| 2 | `scripts/gen_single_style_copy.py` 是**一次性脚本**（为「不在本次 subclip 范围的款」补文案）⇒ 将来同类需求可复用 | 已就位 |
| 3 | **T55 仍在** —— hashtag 候选「存在但点击不生效」，本次 recheck 一次过（样本仍少） | 待 02 定边界 |
| 4 | **不写测试**（03 不碰测试）—— 补测清单交 04/05：① 单款文案生成的固定格 merge ② 禁词「省」检查 ③ meta 只改 4 字段 | — |
