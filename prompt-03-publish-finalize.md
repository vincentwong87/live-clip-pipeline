# 交 03：发布环节收尾（hashtag 判据澄清 + 防堆 tab）

> **范围**：一处代码改动 + 一次干净的重跑验证。**不写测试**。
> **定性**：这不是机制调研（STD-009 §2 机制已钉死），是「跑通了但 03 误判 + 反复跑堆 tab」的收尾。

---

## 一、先看清楚现状（已连 9222 实测，别重新调研）

1. **hashtag 点选已经成功**。浏览器里 8 个跑完的 upload tab，编辑器 DOM 实测：

   ```
   span.mention = 4    data-testid="mentionText" = 4
   内容：#四经绞罗  #版型  #省  #女装
   HTML：<span class="mention" data-testid="mentionText"><span data-text="true">#女装</span></span>
   ```

   「必须点选」的三通道（输 `#` → 输中文词 → 真实鼠标点选）**是对的，03 也做对了**。

2. **「截图里 hashtag 是黑色」是误判** —— TikTok **草稿态的 mention 就是黑色普通文本**，蓝色是发布后作品页的样式。**判据永远看 `_mention_count()` 回读值（`span.mention` 数量），不看截图颜色。** 代码里 `run()` 的 `if mention_count != len(hashtags): raise PublishError` 这条校验**通过 = hashtag 正确**，不需要再人工看颜色确认。

3. **「不停重试」不是代码死循环**（dismiss 已修好，所有 while 都有 deadline）。真相 = 03 反复跑同一条 `101-25B31`，而 **recheck 成功后不关 tab**，每跑一遍留一个 tab，堆了 10 个。

## 二、代码改动（一处）：recheck 成功后关 tab

**现状**：`scripts/run_publish.py` 的 `_publish_one`，recheck 模式停在点发布前时 `return result`，**不关 tab**。

**改**：recheck 成功分支里，`return result` 之前关掉当前 tab。

```python
    if not should_publish:
        result.status = "pending"
        result.message = (
            result.message + " ｜ " if result.message else ""
        ) + "已停在点发布前（recheck 模式 / auto 未授权）—— 等人确认"
        publisher.close_tab()   # ← 新增：recheck 成功后关 tab，防反复跑堆 tab
        return result
```

**理由**：recheck 的产物已经齐了——截图留档（`before_publish.png`）+ 回读打印（`_echo_form`）+ 账本 `pending`。tab 留着没有意义，只会越堆越多。

**不改的边界**：
- auto 模式**保持现状**（点发布 + 读 `video_id` 都要在同一个 tab 上，不能关）；
- 失败分支的 `close_tab()` 保留（已在 `except PublishError` 里）；
- 不碰 `set_caption` / `add_hashtag` 的通道分工（已正确）。

## 三、认知（给 03，不用写进代码）

- **recheck 成功 = 有效结论，不是失败**。跑到「已停在点发布前」就该停，**不要**因为截图里 hashtag 是黑色就重跑。
- hashtag 是否成功，**只看 `_mention_count()` == len(hashtags)**，这条成立就收工。
- 如果确实要重跑验证，先把旧的 upload tab 清干净（连 9222 关掉所有 `tiktokstudio/upload` tab），再跑一次。

## 四、验证要点（改完自测）

1. 跑一次 recheck（用现有 `_packaged` 里的 `101-25B31`）：日志走到「已停在点发布前」，**回读打印的 hashtag 是 `mention = 4`**（不是 0）；
2. 跑完连 9222 确认：upload tab **没有新增堆积**（recheck 成功后 tab 被关掉）；
3. 连续跑两次同一条，确认第二次**不会**又堆一个新 tab；
4. 确认 auto 模式不受影响（auto 分支没动，点发布 + 读 video_id 仍在同一 tab）。

## 五、边界（本 prompt 不碰）

- **hashtag 词源「固定 5 格」不在此列** —— 那属于 copy 环节（改 `copy.py` 产出），走独立的 `prompt-03-hashtag-fixed5.md`。本 prompt 只保证「发布环节把 **meta 里给的 hashtags 正确点选成 mention**」，词源对不对由 copy 环节负责。
- 不写测试、不碰 dismiss（已修好）、不碰开关区（STD-009 §4 已定）。

## 参考

- 机制权威：STD-009 §2.2 / §2.3（填正文三通道 + hashtag 点选）。
- 现场实锤：2026-12-14 晚连 9222 实测 10 个 upload tab（8 个 mention=4 成功态、1 个正文重复残留、1 个文件名态）；账本 1 条 `pending`（`101-25B31`，19:31）。
