# 001 — 视觉 embedding 模型选型调研（环节 2「帧 ↔ 主图匹配」）

**状态**：⛔ **结论已失效** —— 主推荐（Marqo-FashionSigLIP）被 [ADR-007](../adr/007-llm-sku-matching.md) 推翻，改为 LLM n×m 批量判定；本路线降为 `match.mode=embedding` 兜底（[ADR-005](../adr/005-vision-matching.md)）。**Step 1 不装 embedding 依赖**（P-8 已关闭）。
**日期**：2026-12-06（2026-12-07 压缩）
**作者**：vision-researcher
**术语**：本文写于 [STD-003](../standards/domain-glossary.md) 之前，**文中 "SKU" 一律读作"款（款式编号）"**。未做回溯替换，保留时间点原文。
**回答的问题**：主图是平铺/模特图，直播画面是上身/挂拍/细节特写，用哪个预训练视觉模型做「帧 ↔ 款主图」的相似度匹配？

**保留什么、删了什么**（2026-12-07 压缩，495 → 本文件）：

| 保留 | 为什么 |
|---|---|
| 实测跨域成绩表（§1） | 唯一可复现的量化证据；"为什么 embedding 在飞书图库不可用"要靠它解释 |
| 服饰微调 vs 底座的判断（§2） | 结论独立于路线存亡；ADR-007 的 prompt 特征优先级也受它影响 |
| 推荐反转条件（§3） | embedding 路线若复活，这 6 条仍是最先要查的 |
| 训练数据许可争议（§4） | 需要留痕的法律判断，不是简单是/否 |
| 来源清单（§6） | 证据可追溯 |

| 删除 | 为什么 |
|---|---|
| 术语速查、原理讲解（分类模型为什么不行、对比学习为什么行） | 科普内容，结论已由 §1 的数字承载 |
| 完整选型维度表、CPU 耗时推算、专用模型盘点 | 选型已作废；"算力不是瓶颈"这一条结论保留在 §1 读法里 |
| 工程补救手段（裁主体 / 多主图 / 时序平滑 / 两阶段） | 依赖 embedding 路线，路线已降级 |
| 落地建议与验证方法（N=0.75 重新标定、标注方案） | ADR-007 改用 LLM 置信度，无相似度阈值可标定 |
| §7 未解决事项 | 已并入 [docs/README.md](../README.md) 未决项台账 |

**证据分级约定**（全文严格遵守）：

| 标记 | 含义 |
|---|---|
| ✅ **事实** | 已查证，附来源 URL |
| 🔶 **推断** | 基于原理或已知数字的推算，**不是实测**，需本地验证 |
| ❓ **查无实据** | 找不到可信来源，不要当成结论用 |

---

## 1. 核心证据：实测跨域检索成绩

✅ **全部数字来自同一篇论文**，可复现（代码开源）：
*The Photo Gap: How Much Retrieval Accuracy Consumer Photographs Cost Zero-Shot Fashion Encoders*，R. Mohanty，arXiv:2611.41388（2026-11-30）
论文 <https://arxiv.org/abs/2611.41388> ｜ 代码与 CSV <https://github.com/reemmohanty16/resale-retrieval-bench>（`results/summary.csv`）

- 基准：**DeepFashion Consumer-to-Shop**（「买家实拍 → 商家商品图」，与本场景几乎同构）
- 规模：47,434 张实拍图作查询，22,669 张商品图作图库，16,941 个不同商品
- 协议：**全部零样本**（不微调），图像裁到衣服框，L2 归一化后算余弦相似度，**不用文本**
- 硬件：1 块 T4 GPU

| 模型 | 家族 | R@1 | R@10 | R@20 | MRR | shop→shop R@10（对照） | 实拍→商品 R@10 | **域差（gap）** |
|---|---|---|---|---|---|---|---|---|
| CLIP ViT-B/32 | 通用图文 | 3.7% | 7.9% | 9.8% | 0.051 | 45.8% | 10.2% | 35.7 |
| CLIP ViT-L/14 | 通用图文 | 5.4% | 10.9% | 13.1% | 0.073 | 49.3% | 14.1% | 35.2 |
| DINOv2 ViT-B/14 | 自监督（纯图像） | 4.0% | 8.3% | 10.2% | 0.054 | **55.7%** | 10.2% | **45.4**（最差） |
| FashionCLIP | 服饰专用 | 8.7% | 20.6% | 25.2% | 0.127 | 63.7% | 24.0% | 39.7 |
| Marqo-FashionCLIP | 服饰专用 | 15.5% | 35.7% | 42.6% | 0.222 | 68.9% | 40.0% | 28.9 |
| **SigLIP ViT-B/16** | 通用图文 | 15.6% | 35.7% | 42.2% | 0.223 | 72.4% | 39.8% | 32.6 |
| **Marqo-FashionSigLIP** | 服饰专用 | **22.2%** | **46.6%** | **53.4%** | **0.304** | **75.7%** | **50.5%** | **25.2**（最好） |

**三个读法**：

1. **「对照组」那列是理解域差的关键。** 作者拿同一批衣服的商品图当查询得到 shop→shop 成绩，再拿实拍图得到实拍→商品成绩，两者之差就是"纯粹因拍摄方式不同而损失的准确率"。最好的模型损失 25 个点，最差的损失 45 个点。
2. **绝对数字不能直接搬。** 论文图库有 16,941 个商品、充满近似重复款；本项目图库约 170 款，**难度低两个数量级**。**能搬的是排名，不是绝对值。**
3. **模型规模买不到什么。** CLIP ViT-L/14 只比 ViT-B/32 高 1.7 个 R@1 点，但大 6 倍、慢 6 倍。论文原话："model scale buys little"。

**算力不是瓶颈**（🔶 推算）：按 ViT-B/16 约 70–90 ms/帧估算，1 小时回放 1 fps = 3600 帧约 5 分钟，2 fps 约 10 分钟。纯 CPU / macOS arm64 这个约束**在选型上不构成区分度**，只排除 ViT-L 级别大模型。已查证锚点：CLIP ViT-B/32 fp32 在 Mac arm64 上 19.0 ms/帧（[来源](https://pirateface.co/zh/mlboydaisuke/CLIP-ViT-B32-ExecuTorch)）。

**为什么这条路线在本项目实测失败**：ADR-005 记录了在真实飞书图库上的结果 —— **正确答案排到第 158 名**。原因在 §3 R1（品类同质化）。

---

## 2. 仍然有效的判断

### 2.1 服饰微调有用，但底座预训练更重要

| 对比 | 数字 | 读法 |
|---|---|---|
| 同底座（CLIP B/32）+ 服饰微调：CLIP B/32 → FashionCLIP | R@10 7.9% → 20.6% | ✅ 微调有 2.6 倍提升，不是营销 |
| 同底座（SigLIP B/16）+ 服饰微调：SigLIP → Marqo-FashionSigLIP | R@10 35.7% → 46.6% | ✅ 再加 30% 相对提升 |
| 同微调（服饰 GCL）换底座：Marqo-FashionCLIP → Marqo-FashionSigLIP | R@10 35.7% → 46.6% | ✅ 换底座同样 +30% |
| **最关键一行：FashionCLIP（服饰微调）vs SigLIP B/16（无任何服饰微调）** | R@10 20.6% vs **35.7%** | ✅ **通用 SigLIP 完胜服饰专用 FashionCLIP** |

论文结论原话："the pretraining recipe of the base model is worth as much as fashion fine-tuning"。

**为什么微调不能"解决"域差**（✅ FashionCLIP 模型卡原文）：

> "From the image modality, FashionCLIP is also biased towards standard product images (centered, white background)."

FashionCLIP 在 Farfetch 商品图（白底、居中、无人物）上微调，**它在商品图那一侧更专，而不是在实拍图那一侧更鲁棒**。本项目主图正是白底/平铺一侧，所以这类模型会更好地编码主图，但不会更好地理解直播帧。

### 2.2 颜色特征对本品类可能有害（对 ADR-007 仍有参考价值）

🔶 推断，基于品类知识 + 场景特性：

1. **香云纱颜色高度同质**。薯莨汁染色的丝绸，典型色就是乌黑、棕红、深褐。170 款放一起，颜色直方图几乎无法区分。**颜色在 DeepFashion 基准上是强特征（那里衣服五颜六色），在本项目数据上不是。**
2. **直播灯光会破坏颜色**。暖光 + 美颜/滤镜 + 手机自动白平衡，同一件衣服在同一直播间不同时刻颜色都可能差很多。
3. **一款多色、但图库每款只有 1 张图**（[STD-003](../standards/domain-glossary.md) 推论 5）—— 那张图只代表其中一个色。主播讲同款的另一个色时，颜色特征会把两个色判成不匹配。

⇒ **ADR-007 的 prompt 特征优先级「面料图案 > 颜色组合 > 款式廓形」里，颜色排第二位在这个事实下需要复核**（STD-003 已标"需复核"）。prompt 具体怎么改属 02。

### 2.3 下装召回率只有上装约一半

✅ 论文实测：Marqo-FashionSigLIP 上装 52.5% vs 下装 27.1% R@10；R@1 更悬殊（25.8% vs 9.8%）。**若清单里下装占比高，整体准确率会显著低于预期** —— 这一条对 LLM 路线同样成立（LLM 也靠视觉特征判断）。

---

## 3. 推荐反转条件（路线若复活，先查这 6 条）

| # | 反转条件 | 会反转成什么 | 怎么提前判断 |
|---|---|---|---|
| **R1** | **款全是香云纱（乌黑/棕红、垂坠、廓形接近）** | ⚠️ **最可能的反转，且已在本项目成立**。决定模型排名的 DeepFashion 基准靠颜色/图案差异取胜；本项目颜色几乎无区分度，属性级语义失效。需要纹理/细节级判别 → 更高分辨率、patch 级匹配，或必须微调 | 抽 20 个主图放一起看：肉眼下"说不出哪件是哪件"就触发了 |
| **R2** | **主图其实是模特上身图，不是白底/平铺图** | 域差大幅缩小 → 通用 SigLIP 就够，不需要服饰微调 | 统计主图类型占比 |
| **R3** | **清单里有大量下装（裤子/半裙）** | 整体准确率显著低于预期（§2.3） | 统计下装占比 |
| **R4** | **相似度阈值没重新标定** | 自动采纳率接近 0（全部落待确认）或错款率飙升。余弦相似度绝对值跨模型不可比；建议用 `top1 − top2` margin 或 z-score 定阈值 | 首场跑完画「margin 分桶 vs 正确率」曲线 |
| **R5** | **int8 量化版改变了排序** | 必须用 fp32（体积 90 MB → 370 MB） | ✅ 前车之鉴：一个 CLIP 的 int8 构建曾因"把一对分数移动了 0.0404，而最接近的决策间隔只有 0.0071"被作者撤回。**用 int8 必须在自有数据上验证排序不变** |
| **R6** | **onnxruntime 的 mypy override 不可接受** | 不影响模型选择。替代：把 embedding 提取封成独立脚本/子进程，主项目只传文件路径 | ✅ onnxruntime 无 `py.typed`（[issue #32615](https://github.com/microsoft/onnxruntime/issues/32615)，2026-09-15 至今未合） |

---

## 4. 许可留痕：训练数据许可争议

⚠️ **这条需要留痕，不是简单的是/否。**

| 项 | Marqo-FashionSigLIP | google/siglip-base-patch16-224 |
|---|---|---|
| 模型卡 `license` 字段 | ✅ apache-2.0 | ✅ apache-2.0 |
| 仓库 LICENSE 文件 | ✅ Apache-2.0 全文 | ✅ |
| 底座模型许可（微调继承底座） | ✅ ViT-B-16-SigLIP (webli) = Apache-2.0 | ✅ Google 原始发布 |
| **训练数据许可** | ⚠️ **需自行判断**。Marqo 训练数据含 DeepFashion / Fashion200K / iMaterialist / Polyvore / KAGL / Atlas。**DeepFashion 明确是「非商业研究用途」**（论文原文："released for non-commercial research use"）。**模型权重许可是 Apache-2.0，但训练数据许可是研究用途** —— 业界常见情形，法律上模型权重通常被视为独立于训练数据，但存在争议 | ✅ WebLI（Google 内部数据集，未公开细节，但以 Apache-2.0 发布权重） |
| 署名要求 | ✅ Apache-2.0 第 4 条；**内部使用不触发**，公开部署/分发才触发 | ✅ 同 |
| 商标条款 | ✅ 不授予商标许可，不要在产品里用 Marqo / Google 名字或 logo | ✅ 同 |
| 本项目用法是否触发「分发」 | ✅ **不触发** —— 本地运行、权重不出机器（[STD-001](../standards/dependency-admission.md)「本地运行不进容器」）。**若将来把模型打包进镜像分发就触发** | ✅ 同 |

**⚠️ 额外提醒：不要把 DeepFashion 的图片用进产品。** 本报告只引用它的**数字**，没有也建议永远不要把它的图片用进流水线（哪怕做测试集）。验证集必须用自己直播间的真实数据。

---

## 5. 失效说明与仍可复用的部分

| 部分 | 状态 | 复用方式 |
|---|---|---|
| 主推荐（Marqo-FashionSigLIP + ONNX Runtime） | ⛔ **失效** —— 被 ADR-007 的 LLM n×m 路线取代 | 降为 `match.mode=embedding` 兜底实现（ADR-005） |
| §1 实测表 | ✅ 仍有效 | 解释"为什么 embedding 在飞书图库不可用"；未来评估任何 embedding 方案时的对照基线 |
| §2 三个判断 | ✅ 仍有效 | §2.2 颜色特征警告已影响 ADR-007 的 prompt 设计 |
| §3 反转条件 | ✅ 仍有效 | R1 已在本项目成立（这正是路线切换的原因）；R2/R3/R5 对兜底实现仍需查 |
| §4 许可留痕 | ✅ 仍有效 | 兜底实现引入 onnxruntime 前必读 |
| 验证方法（标段不标帧、≥150 段 / ≥30 款） | 🔶 方法论仍可复用 | LLM 路线验证"库外商品误判率"（T16）时可沿用同样的标注方案 |

---

## 6. 来源清单

| # | 来源 | 用在哪 |
|---|---|---|
| 1 | **The Photo Gap**（arXiv:2611.41388，2026-11-30）<br>论文 <https://arxiv.org/abs/2611.41388> ｜ 代码+CSV <https://github.com/reemmohanty16/resale-retrieval-bench> | §1 全部数字、§2.3 下装劣势 |
| 2 | **DINOv2 模型卡** <https://github.com/facebookresearch/dinov2/blob/main/MODEL_CARD.md> | embedding 维度、Apache-2.0、ImageNet k-NN 82.1% |
| 3 | **FashionCLIP 模型卡** <https://huggingface.co/patrickjohncyh/fashion-clip> | MIT 许可、Farfetch 80 万、**自认偏向白底商品图** |
| 4 | **FashionCLIP 论文**（Sci Rep 12, 18958, 2022）<https://arxiv.org/abs/2204.03972> | 同域 HITS@5 0.61 vs CLIP 0.22 |
| 5 | **Marqo-FashionSigLIP 模型卡** <https://huggingface.co/Marqo/marqo-fashionSigLIP> | Apache-2.0、GCL、官方 ONNX 存在 |
| 6 | **Marqo 官方博客** <https://marqo.ai/blog/search-model-for-fashion> | 150M 参数、7 个 fashion 维度、+57% recall@1 |
| 7 | **Marqo 许可与引用** <https://deepwiki.com/marqo-ai/marqo-FashionCLIP/1.3-license-and-citation> | Apache-2.0 归属要求表 |
| 8 | **Marqo ONNX 体积清单** <https://gridpup.com/models/Marqo/marqo-fashionSigLIP> | fp32 370MB / fp16 190MB / int8 90MB / q4f16 50MB |
| 9 | **SigLIP base CoreML 卡** <https://huggingface.co/h9899/siglip-base-patch16-224-coreml> | 768 维、官方 `onnx/model.onnx` 存在、归一化公式、Apache-2.0 |
| 10 | **onnxruntime py.typed issue** <https://github.com/microsoft/onnxruntime/issues/32615> | **无 py.typed**、2026-09-15 至今未合 |
| 11 | **CLIP-ViT-B32-ExecuTorch 卡** <https://pirateface.co/zh/mlboydaisuke/CLIP-ViT-B32-ExecuTorch> | Mac arm64 19.0ms、**int8 撤回案例**（§3 R5） |
| 12 | **Mixpeek CPU 性能指南** <https://mixpeek.com/guides/why-is-my-image-embedding-model-so-slow-on-cpu> | SigLIP base fp32 0.26–0.56 s/帧（EPYC）；无 bf16 硬件上开 autocast 慢 23 倍 |
| 13 | **Product1M 论文** <https://arxiv.org/abs/2107.14572> ｜ 代码 <https://github.com/zhanxlin/Product1M> | 阿里参与但**无可下载权重**、且是化妆品数据集 |
| 14 | **OpenCLIP README** <https://github.com/mlfoundations/open_clip> | MIT、可用 checkpoint、quickgelu 陷阱 |
