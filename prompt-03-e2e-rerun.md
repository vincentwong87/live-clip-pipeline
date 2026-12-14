# prompt-03：端到端重跑全流程验证 2.0（replay 7716544547778398996）

## 目标
用 replay `7716544547778398996`（`data/live_list.json` 里唯一的场次，12-07 直播「新加坡姐妹的香云纱工坊」）从 download 起端到端重跑一遍 2.0 全流程，验证链路可用。**跑到「填表·停在点发布前」为止，不真发布**——是否发布由人检查后决定。

## 前置条件（已确认，无需你再验证）
- replay_id / session = `7716544547778398996`
- 回放直链 = `data/live_list.json` 的 `m3u8_url` 字段（**12-15 01:10 已实测 HTTP 200 有效**，直接读这个文件取，不要再抓）
- account = `local-test`
- 浏览器：`run_publish` 需要本机 Chrome 已开 `--remote-debugging-port=9222`（沿用 B31 那次的环境）

## 第一步：清理中间产物（先列后删，删除清单贴进报告）
先 `ls` 确认存在，再删。**删除前把待删目录清单打印进报告**：

删除：
- `data/sessions/7716544547778398996/`
- `data/segments/7716544547778398996/`
- `data/clips/7716544547778398996/`
- `data/recut/s25/`
- `data/reports/`
- `data/cache/frames/`、`data/cache/measure/`、`data/cache/measure2/`

**红线（一律不碰）**：`data/ledger/`（账本，含 B31 succeeded + C23 pending）、`data/cache/feishu_img/`（商品图库）、`data/live_list.json`、`data/archive/`。

## 第二步：改 config（跑完恢复）
- `[steps.match].mode`：`manual` → `llm`（本次验证用 LLM 视觉匹配）
- `[steps.upload].mode` 已是 `recheck`，**不动**
- `[steps.upload].account` 保持空（仓库公开不写真值），用 CLI `--account local-test` 传

## 第三步：跑全流程（两个关口会停，属正常）
```bash
# 全链路到【关口1：预选确认】停下（--submit 让 package 真出片，否则 upload 卡 needs）
uv run python scripts/run_batch.py --root data --session 7716544547778398996 \
  --replay 7716544547778398996 \
  --url "$(python3 -c "import json;print(json.load(open('data/live_list.json'))[0]['m3u8_url'])")" \
  --account local-test --submit
```
- 在【关口1：预选确认】停 → 把 `data/sessions/7716544547778398996/segments/preselect.json` 交给人确认；人确认后再：
```bash
uv run python scripts/run_batch.py --root data --session 7716544547778398996 --resume-from copy --submit
```
- 跑到【关口2：上传点发布】停（`upload_prepare` 完成，产出 `data/reports/upload-prepare-*.json`）

## 第四步：发布填表（recheck，停在点发布前）
```bash
uv run python scripts/run_publish.py --root data --session 7716544547778398996 --account local-test
```
- 每个成片填好表单后**停在点发布前，保留 tab**（不要加 `--close-tab`），每个款一个 tab 供人检查
- **绝不点发布**；hashtag mention 数必须 =5（沿用 B31 的判据）；位置=滨海湾、AI 生成的内容=开

## 约束（红线）
1. recheck 一律不点发布；是否发布由人检查后决定
2. 账本不删、不改（reconcile 回填要等人真发布后才单独跑，本次不跑）
3. 任何一步失败：记退出码 + 报错原文，**不静默跳过、不自己改断言**
4. `[steps.match].mode` 跑完**恢复 `manual`**（除非人另有指示）

## 报告要求（贴回给我）
- 每步退出码 + 关键产物路径
- 清理清单（删了哪些目录）
- 两个关口的停点是否正常
- 最终 `upload-prepare` 报告里共几款 pending、各自 title / 款号
- 任何偏离上述约束的地方
