# 001 — 视觉 embedding 模型选型调研（环节 2「帧 ↔ 主图匹配」）

**状态**：调研报告（供决策，不含实现）
**日期**：2026-12-06
**作者**：vision-researcher
**回答的问题**：`specs/001-live-clip-pipeline/spec.md` §3.8 的域差风险 —— 主图是平铺/模特图，直播画面是上身/挂拍/细节特写，用哪个预训练视觉模型做「帧 ↔ SKU 主图」的相似度匹配？

**证据分级约定**（全文严格遵守）：

| 标记 | 含义 |
|---|---|
| ✅ **事实** | 已查证，附来源 URL |
| 🔶 **推断** | 基于原理或已知数字的推算，**不是实测**，需本地验证 |
| ❓ **查无实据** | 找不到可信来源，不要当成结论用 |

---

## 0. 一页结论（先看这个）

| # | 结论 | 证据 |
|---|---|---|
| 1 | **ImageNet 分类模型（MobileNetV3 / ResNet50 / ConvNeXt）不要用**。它们不是为「同一件衣服的不同拍法」训练的 | 🔶 原理 + ✅ 间接证据（比它们更强的 DINOv2 跨域只有 10.2% R@10） |
| 2 | **DINOv2 也不适合作主模型**。它同域检索很强（shop→shop 55.7%，超过 CLIP-L/14 的 49.3%），但跨域掉到 10.2%，**域差 45.4 个点，是全部 7 个模型里最差的** | ✅ [arXiv:2611.41388](https://arxiv.org/abs/2611.41388) |
| 3 | **首选 Marqo-FashionSigLIP**（Apache-2.0，768 维，官方仓库自带 `onnx/vision_model.onnx`）。跨域 R@10 46.6%，是 CLIP ViT-B/32 的 **5.9 倍** | ✅ 同上 + [HF Marqo/marqo-fashionSigLIP](https://huggingface.co/Marqo/marqo-fashionSigLIP) |
| 4 | **保底/对照组用 google/siglip-base-patch16-224**（Apache-2.0，768 维，官方 `onnx/model.onnx`）。R@10 35.7%，与 Marqo-FashionCLIP 打成平手 —— **说明底座预训练比领域微调更重要** | ✅ 同上 |
| 5 | **「服饰专用模型」不是纯营销，但也不是关键**。FashionCLIP（Farfetch 80 万商品微调）R@10 20.6%，**打不过没做任何服饰微调的通用 SigLIP-B/16（35.7%）** | ✅ 同上 |
| 6 | **最大风险不是模型，是你的数据**：100 个 SKU 全是香云纱（乌黑/棕红、垂坠、廓形接近），而决定模型排名的公开基准靠的是颜色/图案差异。**这个推荐可能反转**，必须用你自己的数据验证（§5） | 🔶 推断 |
| 7 | **`spec.md` §3.8 的 N=0.75 / 地板 0.45 一定要重新标定**。余弦相似度的绝对值跨模型不可比，SigLIP 系同款跨域通常落在 0.5–0.8。建议改用 **top1−top2 间隔（margin）** 定阈值 | 🔶 推断 + ✅ 分布依据见 §4.4 |
| 8 | **`plan.md` §2.2.3 写「模型制品几十 MB」是错的**。Marqo fp32 视觉塔 370 MB / fp16 190 MB / int8 90 MB，差 1–2 个数量级，plan 需要改 | ✅ [gridpup 镜像清单](https://gridpup.com/models/Marqo/marqo-fashionSigLIP) |
| 9 | **onnxruntime 没有 `py.typed`**（issue 2026-09-15 提的，至今未合）。`plan.md` §2.2.2 选 onnxruntime 是对的，但**必须加 mypy override** | ✅ [onnxruntime#32615](https://github.com/microsoft/onnxruntime/issues/32615) |

---

## 1. 术语速查（给不了解视觉模型的读者）

| 术语 | 一句话解释 |
|---|---|
| **embedding / 特征向量** | 把一张图压成一串数字（比如 768 个小数）。两张图「像不像」= 这两串数字的方向有多接近。 |
| **余弦相似度** | 衡量两串数字「方向有多接近」的指标，范围 −1~1，越大越像。**它的绝对值不能跨模型比较** —— 模型 A 的 0.75 和模型 B 的 0.75 含义完全不同。 |
| **域差（domain gap）** | 同一个东西，两种拍法看起来差很多。你的主图是「白底平铺 / 棚拍模特」，直播画面是「上身 / 挂拍 / 细节特写 / 主播手持 + 弹幕 + 贴纸 + 暖光」。模型没见过「同款跨拍法」的配对训练，就认不出来。 |
| **倒数第二层（penultimate layer）** | 分类模型在最后输出「这是哪一类」之前的那一层特征。传统做法是拿它当 embedding 用。 |
| **ImageNet** | 一个 1000 类的图片分类数据集（猫、狗、汽车、衬衫…）。「ImageNet 预训练模型」= 在这个数据集上学过「这是哪一类」的模型。 |
| **对比学习（contrastive learning）** | 一种训练方式：给模型看「成对的东西」（一张图 + 一句描述），要求它把配对的拉近、不配对的推远。CLIP / SigLIP 属于这一类。 |
| **自监督（self-supervised）** | 不用任何人工标签，只靠「同一张图的不同裁剪应该得到相同特征」来训练。DINOv2 属于这一类。 |
| **ViT-B/16、ViT-B/32** | Vision Transformer 的规格。「B」= Base 规模（约 8600 万参数）；「/16」= 把 224×224 的图切成 16×16 像素的小块。**16 比 32 切得细，看得清细节，但慢约 4 倍**。 |
| **ONNX** | 一种模型文件的通用格式。用 ONNX Runtime 加载就不需要装 PyTorch（PyTorch 有 2GB+）。 |
| **R@K（Recall@K，召回率@K）** | 正确答案排进前 K 名的比例。R@1 = 一次就猜对的比例。 |
| **`py.typed`** | 一个空文件，告诉 mypy「这个库带类型标注，可以检查它」。没有它，mypy strict 会报错。 |

---

## 2. 候选模型逐个对比

### 2.1 先看最重要的那张表：实测跨域检索成绩

✅ **全部数字来自同一篇论文**，可复现（代码开源）：
*The Photo Gap: How Much Retrieval Accuracy Consumer Photographs Cost Zero-Shot Fashion Encoders*，R. Mohanty，arXiv:2611.41388（2026-11-30）
- 论文：<https://arxiv.org/abs/2611.41388>
- 代码与完整 CSV：<https://github.com/reemmohanty16/resale-retrieval-bench>（`results/summary.csv`）
- 基准：**DeepFashion Consumer-to-Shop**（这是「买家实拍 → 商家商品图」的标准基准，和你的场景几乎同构）
- 规模：47,434 张实拍图作查询，22,669 张商品图作图库，16,941 个不同商品
- 协议：**全部零样本（不微调）**，图像裁到衣服框，L2 归一化后算余弦相似度，**不用文本**
- 硬件：1 块 T4 GPU

| 模型 | 家族 | R@1 | R@10 | R@20 | MRR | shop→shop R@10（对照组） | 实拍→商品 R@10 | **域差（gap）** |
|---|---|---|---|---|---|---|---|---|
| CLIP ViT-B/32 | 通用图文 | 3.7% | 7.9% | 9.8% | 0.051 | 45.8% | 10.2% | 35.7 |
| CLIP ViT-L/14 | 通用图文 | 5.4% | 10.9% | 13.1% | 0.073 | 49.3% | 14.1% | 35.2 |
| DINOv2 ViT-B/14 | 自监督（纯图像） | 4.0% | 8.3% | 10.2% | 0.054 | **55.7%** | 10.2% | **45.4**（最差） |
| FashionCLIP | 服饰专用 | 8.7% | 20.6% | 25.2% | 0.127 | 63.7% | 24.0% | 39.7 |
| Marqo-FashionCLIP | 服饰专用 | 15.5% | 35.7% | 42.6% | 0.222 | 68.9% | 40.0% | 28.9 |
| **SigLIP ViT-B/16** | 通用图文 | 15.6% | 35.7% | 42.2% | 0.223 | 72.4% | 39.8% | 32.6 |
| **Marqo-FashionSigLIP** | 服饰专用 | **22.2%** | **46.6%** | **53.4%** | **0.304** | **75.7%** | **50.5%** | **25.2**（最好） |

**怎么读这张表（三个关键点）：**

1. **「对照组」那一列是理解域差的关键。** 作者做了一个漂亮的对照：拿**同一批衣服**的商品图当查询去检索同一个图库，得到 shop→shop 成绩；再拿这些衣服的实拍图当查询，得到实拍→商品成绩。两者之差就是「纯粹因为拍摄方式不同而损失的准确率」。最好的模型损失 25 个点，最差的（DINOv2）损失 45 个点。

2. **绝对数字不能直接搬到你的项目。** 这里图库有 22,669 张图、16,941 个商品，充满了近似重复款；你的图库只有约 100 个 SKU，**难度低两个数量级**。所以你不会只拿到 22% 的 R@1。**能搬的是排名，不是绝对值。**

3. **CLIP ViT-L/14 比 ViT-B/32 只高 1.7 个 R@1 点，但模型大 6 倍、慢 6 倍。** 论文原话："model scale buys little"。**不要为了精度上大模型。**

### 2.2 完整选型维度表

| 模型 | embedding 维度 | 权重体积 | CPU 单帧耗时（macOS arm64） | 许可（本地商用） | 官方 ONNX | `py.typed` | 平铺 vs 上身 域差适配 | 需要微调？ |
|---|---|---|---|---|---|---|---|---|
| **torchvision MobileNetV3-Large**（倒数第二层） | 1280（池化后）/ 960（卷积后）✅ | ~14 MB（fp32）✅ | ~180 ms（M1，WebAssembly 后端，非原生）✅ | 代码 BSD-3-Clause ✅；**权重许可需逐个核对**，SWAG 系列是 CC-BY-NC 4.0 禁商用 ✅ | ❌ 无官方，需自行导出 | ❓ 需本地核实 | 🔶 **预计最差**（见 §3.1） | 🔶 很可能需要 |
| **torchvision ResNet50**（倒数第二层） | 2048 ✅ | ~98 MB（fp32）✅ | ❓ 查无实据（macOS arm64 原生）；🔶 按 FLOPs 推算 ~60–120 ms | 同上 | ❌ 无官方 | ❓ 需本地核实 | 🔶 预计差 | 🔶 很可能需要 |
| **torchvision ConvNeXt-Tiny**（倒数第二层） | 768 ✅ | ~109 MB（fp32）✅ | ❓ 查无实据 | 同上 | ❌ 无官方 | ❓ 需本地核实 | 🔶 预计差 | 🔶 很可能需要 |
| **CLIP ViT-B/32**（OpenAI 权重） | 512 ✅ | 图像塔 ~351 MB（fp32）/ 176 MB（fp16）✅ | **19.0 ms**（Mac arm64，XNNPACK fp32，中位数 10 次）；torch eager 同机 18.5 ms ✅ | MIT ✅ | ✅ 社区/官方均有（`Xenova/clip-vit-base-patch32`、ExecuTorch `.pte`） | ❓ open_clip 需核实 | ✅ **实测最差**（R@10 7.9%） | ❌ 不需要（微调也难救） |
| **SigLIP ViT-B/16**（`google/siglip-base-patch16-224`） | 768 ✅ | 全模型 203M 参数 / ~355 MB；视觉塔 fp32 ~352 MB ✅ | ❓ 查无实据（macOS arm64）。🔶 按 FLOPs 推算 **~70–90 ms**（依据见 §2.3） | **Apache-2.0** ✅ | ✅ **官方**：`onnx/model.onnx` ✅ | ❓ transformers 需核实 | ✅ 实测 R@10 35.7%，**通用模型里最好** | ❌ 不需要 |
| **SigLIP 2 ViT-B/16**（`google/siglip2-base-patch16-224`） | 768 ✅ | 视觉塔 fp32 352 MB / w8a16 92.8 MB ✅ | ❓ 查无实据 | **Apache-2.0** ✅ | ✅ 社区：`onnx-community/siglip2-base-patch16-224-ONNX`（`onnx/vision_model.onnx`） | ❓ | 🔶 **未在服饰基准上测过**（论文把它列为 optional，未给数字） | ❌ 不需要 |
| **DINOv2 ViT-B/14**（`facebook/dinov2-base`） | 768（CLS token）✅ | 347 MB（ONNX fp32）/ 173 MB（fp16）/ 91 MB（int8）✅ | ❓ 查无实据；🔶 推算 ~70–100 ms | **Apache-2.0** ✅（模型卡明写） | ✅ 社区：`Xenova/dinov2-base`、`onnx-community/dinov2-base-ONNX` | ❓ | ✅ **实测域差最大（45.4）**，同域最强（55.7%） | ❌ 不需要，但**单独用会失败** |
| **FashionCLIP**（`patrickjohncyh/fashion-clip`） | 512 ✅ | `model.safetensors` 605 MB；`onnx/model.onnx` 606 MB ✅ | ❓ 查无实据；🔶 同 CLIP B/32 架构（ViT-B/32），推算 ~20–25 ms | **MIT** ✅ | ✅ 仓库自带 `onnx/model.onnx` ✅ | ❓ | ✅ R@10 20.6%，**输给了通用 SigLIP** | ❌ 不需要 |
| **Marqo-FashionCLIP**（`Marqo/marqo-fashionCLIP`） | 512 ✅ | ~150M 参数 ✅；ONNX 体积 ❓ 查无实据 | ❓ 查无实据 | **Apache-2.0** ✅ | ❓ 未确认有官方 ONNX | ❓ | ✅ R@10 35.7% | ❌ 不需要 |
| **Marqo-FashionSigLIP**（`Marqo/marqo-fashionSigLIP`）⭐ | 768 ✅ | 视觉塔 **fp32 370 MB / fp16 190 MB / int8 90 MB / q4f16 50 MB** ✅ | ❓ 查无实据；🔶 推算 **~70–90 ms**（ViT-B/16 架构） | **Apache-2.0** ✅（模型卡 + 仓库 LICENSE） | ✅ **官方仓库自带** `onnx/vision_model.onnx` ✅ | ❓ | ✅ **实测最好 R@10 46.6%，域差最小 25.2** | ❌ 不需要 |
| **ONNX Model Zoo / ONNX 生态现成 embedding** | — | — | — | — | — | — | — | — |
| └ `Xenova/*` 系列（CLIP / SigLIP / DINOv2 的 ONNX 转制） | 随底座 | 见各条 | 同底座 | **随底座**（Xenova 仓库本身不改变底座许可） | ✅ 这就是 ONNX 生态本身 | — | 同底座 | — |
| └ **⚠️ ONNX Model Zoo 里没有「服饰/商品检索专用」模型** | — | — | — | — | — | — | — | — |

### 2.3 关于 CPU 耗时：为什么我给不出实测数字，以及怎么自己测

**已查证的锚点**（可以用来做量级判断）：

| 数字 | 来源 |
|---|---|
| CLIP ViT-B/32 fp32，Mac arm64，XNNPACK：19.0 ms/帧（中位数 10 次）；同机 torch eager fp32：18.5 ms | ✅ [CLIP-ViT-B32-ExecuTorch 模型卡](https://pirateface.co/zh/mlboydaisuke/CLIP-ViT-B32-ExecuTorch) |
| SigLIP base fp32，AMD EPYC，1–4 线程：**0.26–0.56 s/帧**；共享 Intel Xeon 超线程约 1.3 s/帧 | ✅ [Mixpeek 指南](https://mixpeek.com/guides/why-is-my-image-embedding-model-so-slow-on-cpu) |
| 同一篇还给了个重要坑：**在无 bf16 硬件的 CPU 上开 `torch.autocast`，SigLIP base 从 0.555 s 变成 13.0 s/帧（慢 23 倍）** | ✅ 同上 |
| SigLIP2-B 8-bit CoreML（Apple ANE）：~139 img/s；PyTorch+MPS 基线 ~51 img/s | ✅ [batmac/ViT-B-16-SigLIP2-Image-CoreML](https://huggingface.co/batmac/ViT-B-16-SigLIP2-Image-CoreML) |

🔶 **推算**：CLIP ViT-B/32 约 4.4 GFLOPs，ViT-B/16 约 17.6 GFLOPs，比值约 4 倍 → Apple Silicon 原生 CPU 上 ViT-B/16 约 **70–90 ms/帧**。

**这对你的项目意味着什么**（🔶 推算，需实测确认）：

| 抽帧密度 | 1 小时回放的帧数 | 按 80 ms/帧 | 按 200 ms/帧（悲观） |
|---|---|---|---|
| 1 fps | 3,600 | ~4.8 分钟 | ~12 分钟 |
| 2 fps | 7,200 | ~9.6 分钟 | ~24 分钟 |
| 0.5 fps | 1,800 | ~2.4 分钟 | ~6 分钟 |

**结论：算力完全不是瓶颈。** 就算按最悲观的 200 ms/帧、2 fps，也只要 24 分钟。这个约束（纯 CPU、macOS arm64）在选型上**不构成区分度** —— 排除的只有 ViT-L 级别的大模型。

**必须本地实测**（50 行脚本即可）：本机没有装 torch/onnxruntime（我确认过 `.venv` 里都没有），所以我给不出你机器上的真实数字。测法：装 onnxruntime + 下一个 ONNX 权重，随机取 50 张 1080p 帧，循环跑 3 遍取第 2、3 遍的中位数（**第 1 遍会有 warmup 尖峰**，上面那篇 ExecuTorch 卡也提到 torch eager 首帧 245 ms、后续 50–80 ms）。

### 2.4 「商品检索 / 服饰检索专用模型」到底存不存在？

这是你特别点名要查的。**结论：真实存在、可下载、许可干净，但——数量比想象中少，而且没有一个是「阿里/京东开源的工业级商品表征模型」。**

| 候选 | 真实性 | 可下载 | 许可 | 备注 |
|---|---|---|---|---|
| **FashionCLIP** | ✅ 真实。论文发在 *Nature Scientific Reports* 12, 18958 (2022) | ✅ [HF: patrickjohncyh/fashion-clip](https://huggingface.co/patrickjohncyh/fashion-clip)，月下载 37 万 | ✅ **MIT** | 底座 CLIP ViT-B/32，在 Farfetch 80 万商品图文对上微调。**模型卡自己承认**："FashionCLIP is also biased towards standard product images (centered, white background)" —— 也就是**它偏好的正是你主图那一侧，不是直播画面那一侧** |
| **Marqo-FashionCLIP / Marqo-FashionSigLIP** | ✅ 真实。Marqo 公司 2024-08 发布，150M 参数 | ✅ [HF: Marqo/marqo-fashionSigLIP](https://huggingface.co/Marqo/marqo-fashionSigLIP) | ✅ **Apache-2.0**（模型卡 + 仓库 LICENSE + [LICENSE 全文](https://deepwiki.com/marqo-ai/marqo-FashionCLIP/1.3-license-and-citation)） | 用 GCL（Generalized Contrastive Learning）在 100 万+ 商品上微调，损失函数拆成描述/标题/颜色/细节/类目/关键词/材质 7 个分量。**自报比 FashionCLIP2.0 提升最高 +57% recall@1** |
| **OpenFashionCLIP / FashionCLIP 2.0** | ✅ 真实存在（Marqo 的对比基线） | ✅ | ❓ 未逐一核实 | 在 Marqo 的表里 **垫底**（Text-to-Image Recall@1 0.060，低于通用 ViT-B-16-laion 的 0.088）—— 又一个「服饰微调不一定赢通用底座」的证据 |
| **阿里 Product1M / CAPTURE** | ⚠️ **数据集真实，模型不可用**。论文 [arXiv:2107.14572](https://arxiv.org/abs/2107.14572)（CVPR 2022），代码在 [github.com/zhanxlin/Product1M](https://github.com/zhanxlin/Product1M) | ❌ **没有可下载的预训练权重** | ❓ | 而且 Product1M 是**化妆品**数据集（100 万图文对、458 个细分类目），不是服饰。**不要指望它** |
| **阿里/京东/拼多多开源的工业级商品表征模型** | ❌ **查无实据**。我没找到任何大厂开源的、可下载的、许可清晰的商品图像检索 backbone | — | — | 大厂的拍立淘/图搜模型都是闭源服务。**这类模型在你的场景里不存在** |
| **ONNX Model Zoo 里的商品/服饰专用模型** | ❌ **不存在**。ONNX Model Zoo 只有通用分类/检测模型 | — | — | 想走 ONNX 就只能转制 CLIP/SigLIP/DINOv2 |

✅ **FashionCLIP 论文自报成绩**（[arXiv:2204.03972](https://arxiv.org/abs/2204.03972)）：同域测试集 HITS@5 = 0.61，通用 CLIP = 0.22。**但注意这是「同域」成绩** —— 在跨域的 DeepFashion 基准上它只有 20.6% R@10（§2.1）。这正好印证了 FashionCLIP 模型卡自己那句话：它擅长商品图，不擅长实拍图。

---

## 3. 关键判断：为什么分类模型不行、对比学习为什么行、专用模型是不是营销

### 3.1 ImageNet 分类模型的 embedding 为什么在「同一件衣服的不同拍法」上会差？

**先讲原理（🔶 推断，基于训练目标的性质）：**

ImageNet 分类模型的训练目标只有一个：**把 1000 个类别分开**。它的损失函数只关心「这只猫和那只狗要分开」，**完全不关心「同一只猫的两张照片要接近」**。这带来三个具体后果：

1. **特征被优化成「够用就好」，不是「无死角」**。为了区分 1000 类，模型只需要学到「能区分类别」的那部分信息。ImageNet 里跟服饰相关的类只有 coarse 的几个（`jersey`、`cardigan`、`sarong`、`poncho`、`trench coat`、`miniskirt`、`wool`…）。区分它们靠的是**大类轮廓 + 背景线索**（比如 `jersey` 的图大量是球衣在球场上）。这些「背景线索」对「认出这一件」来说是纯噪声。

2. **没有 invariance（不变性）约束**。分类模型从来没见过「同款平铺图 + 同款上身图」这样配对的训练样本，所以它的特征空间里，「平铺的连衣裙」和「穿在身上的同一条连衣裙」可以离得很远 —— 因为在它看来这两张图分属不同的视觉模式（一张是「物体特写」，一张是「人像」）。

3. **倒数第二层 ≠ 为检索设计的特征**。这是最容易被忽略的一点：倒数第二层是**给最后一层线性分类器喂的中间产物**，它的几何结构（哪些维度重要、类内紧凑度）是为「被一个超平面切开」服务的，不是为「余弦相似度排序」服务的。🔶 这也是为什么业界的共识是「做检索要用度量学习/对比学习目标训练过的模型」。

**再给间接证据（✅ 事实）：**

我**没有**找到任何论文直接测「ImageNet 分类模型在 DeepFashion Consumer-to-Shop 上的零样本成绩」。但有一个强力的替代证据：

> **DINOv2 ViT-B/14 是一个在「视觉特征质量」上公认远超任何 ImageNet 分类模型的 backbone（ImageNet k-NN 82.1%，比 ResNet50 高十几个点）。它在同域 shop→shop 上拿到 55.7% R@10（比 CLIP ViT-L/14 的 49.3% 还高），但跨域实拍→商品只有 10.2% R@10，域差 45.4 个点，是 7 个模型里最大的。**

🔶 **推论**：如果连 DINOv2 这样「特征质量极高、且训练目标本身就包含同图不同裁剪的一致性约束（这本身就是一种 invariance）」的模型跨域都掉到 10%，那么**训练目标里完全没有 invariance 约束的 ImageNet 分类模型只会更差**。所以我判断 MobileNetV3 / ResNet50 / ConvNeXt 在这个任务上大概率不如 DINOv2，也就是 R@10 ≤ 10%。**但这是推断，不是实测 —— 如果你想彻底排除这个选项，可以花 20 分钟跑一次 ResNet50 的对照（它有现成的 ONNX），我建议在 §5 的验证里顺手做掉。**

**还有一个针对你项目的具体问题（🔶 推断，但很关键）：**

> 香云纱是一种**纹理细节决定身份**的面料（乌黑/棕红的植物染色、特殊的龟裂纹理、珍珠般的反光）。ImageNet 分类模型的标准输入是 **224×224**。一张 1080p 的直播帧缩到 224×224，**衣服在画面里可能只占 100×150 像素**，面料纹理基本被抹平了。
>
> 这个问题**对所有 224×224 的模型都存在**，包括 CLIP/SigLIP。这直接引出 §4.1 的「先裁主体再编码」——**裁剪对纹理密集型面料的价值可能远高于论文里那个「+21~23%」的通用数字**。

### 3.2 对比学习（CLIP / SigLIP）为什么可能更好？

**原理（🔶 推断）：**

CLIP / SigLIP 的训练方式是：给模型看几亿甚至几十亿对「图 + 一句描述」，要求配对的图和文字在向量空间里靠近。**这带来两个对跨域检索至关重要的性质：**

1. **监督信号来自「描述外观的文字」，而不是「类别标签」**。一句商品描述会同时提到「黑色」「长袖」「丝绸」「圆领」「收腰」—— 模型被迫把**属性级语义**编码进特征，而不是只编码「这是上衣」。属性级特征天然对「拍摄方式」更鲁棒：无论平铺还是上身，「黑色 + 长袖 + 丝绸」这些属性不变。

2. **训练数据里天然包含海量「同物体不同视角」**。网络图文对里，一件衣服会以平铺图、模特图、街拍图、买家秀等各种形式出现，各自配着不同的文字。模型在把「文字」当作锚点的过程中，**间接学会了把不同视角的同一物体拉到相近的位置**。这正是 ImageNet 分类完全没有的 invariance。

**但 CLIP 有个著名的弱点（✅ 事实 + 🔶 解释）：**

CLIP 的训练目标是「图 ↔ 文字」对齐，**不是「图 ↔ 图」对齐**。它从来没被直接训练过「两张图是同一个东西」。所以它的图像特征在「细粒度实例区分」上偏弱 —— 论文里 CLIP ViT-B/32 的 R@1 只有 **3.7%**，是全部 7 个模型里最差的。

**SigLIP 为什么比 CLIP 好这么多（R@10 7.9% → 35.7%，4.5 倍）？** ✅ 事实 + 🔶 解释：

| 差异 | 说明 |
|---|---|
| 训练数据 | CLIP 用 OpenAI 私有的 WIT（4 亿对，**未公开**）；SigLIP 用 Google 的 **WebLI**（规模大得多，公开描述） |
| 损失函数 | CLIP 用 softmax 对比损失（要求「一个 batch 内互相比」）；SigLIP 用 **sigmoid 成对损失**（每一对独立判断「配不配」）。后者在小 batch 下更稳、能scale 到更大数据 |
| 训练配方 | SigLIP 在同算力预算下零样本精度更高（论文原话："improved zero-shot accuracy at a fixed compute budget"） |
| 架构 | CLIP ViT-B/32 切 32×32 的块（粗）；SigLIP ViT-B/16 切 16×16 的块（细 4 倍）→ **对纹理/细节更敏感**。这对你的香云纱场景尤其重要 |

🔶 **注意最后一条**：CLIP B/32 vs SigLIP B/16 的差距里，有一部分来自**分辨率/块大小**，不只是训练数据。而论文也说了「模型规模买不到什么」（ViT-L/14 只比 B/32 高 1.7 点）—— **说明关键是「看得细」+「训练配方」，不是「模型大」**。

### 3.3 服饰专用模型：真解决域差，还是营销？

**结论（✅ 事实支撑）：既不是纯营销，也不是关键。领域微调确实有用，但底座预训练更重要。**

看 §2.1 的数字，把「同底座、不同微调」和「同微调、不同底座」拆开：

| 对比 | 数字 | 读法 |
|---|---|---|
| **同底座（CLIP B/32），加服饰微调**：CLIP B/32 → FashionCLIP | R@10 7.9% → 20.6% | ✅ 服饰微调**有 2.6 倍提升**，不是营销 |
| **同底座（SigLIP B/16），加服饰微调**：SigLIP B/16 → Marqo-FashionSigLIP | R@10 35.7% → 46.6% | ✅ 服饰微调**再加 30% 相对提升** |
| **同微调（服饰 GCL），换底座**：Marqo-FashionCLIP → Marqo-FashionSigLIP | R@10 35.7% → 46.6% | ✅ 换底座（CLIP→SigLIP）**同样 +30%** |
| **最关键的一行：FashionCLIP（服饰微调，CLIP 底座）vs SigLIP B/16（无任何服饰微调）** | R@10 20.6% vs **35.7%** | ✅ **通用 SigLIP 完胜服饰专用的 FashionCLIP** |

论文自己的结论原话：

> "the pretraining recipe of the base model is worth as much as fashion fine-tuning (a general SigLIP ViT-B/16 matches the fashion-tuned Marqo-FashionCLIP)"

**为什么服饰微调不能「解决」域差？** ✅ 事实（FashionCLIP 模型卡原文）：

> "From the image modality, FashionCLIP is also biased towards standard product images (centered, white background)."

FashionCLIP 是在 **Farfetch 的商品图**（白底、居中、无人物）上微调的。也就是说，**它在「商品图」这一侧变得更专，而不是在「实拍图」那一侧变得更 Robust**。它学到的是「如何更好地理解白底商品图」，不是「如何跨越商品图和实拍图的鸿沟」。

🔶 **对你的直接含义**：你的主图正是白底/平铺/棚拍这一侧。所以 FashionCLIP 系会**更好地编码你的主图**，但**不会更好地理解你的直播帧**。它的域差（39.7）比通用 SigLIP（32.6）还大 —— 这和上面的推断完全吻合。

**那 Marqo-FashionSigLIP 为什么域差最小（25.2）？** 🔶 推断：它继承 SigLIP 的 WebLI 底座（已经见过海量实拍/街拍/买家秀的图文对），再用 GCL 在 7 个维度（描述/标题/颜色/细节/类目/关键词/材质）上做多任务对齐。**多维度的监督信号让它的特征更接近「属性空间」而不是「图片风格空间」，所以对拍摄方式更不敏感。** 这也解释了为什么它的 MRR（0.304）显著高于所有其他模型 —— 排序质量好，不只是 top-K 命中。

---

## 4. 域差到底有多严重 / 不换模型的补救办法

### 4.1 纯靠换模型能解决多少？

✅ **事实**：从最差（CLIP B/32）到最好（Marqo-FashionSigLIP），跨域 R@10 从 **7.9% → 46.6%**，**约 5.9 倍**。域差从 45.4（DINOv2）→ 25.2（Marqo-FashionSigLIP）。

**但注意：换模型不能消灭域差，最好的模型也还剩 25 个点。** 而且这 25 个点是「在 16,941 个商品的图库里」。你的图库只有约 100 个 SKU，🔶 **域差的实际代价会小得多**（干扰项少 170 倍），但**不会为零** —— 因为干扰项虽然少了，剩下的 100 个 SKU 彼此可能更像（都是香云纱）。

### 4.2 工程侧补救手段：逐条评估效果与代价

| # | 手段 | 效果 | 代价 | 证据 |
|---|---|---|---|---|
| **1** | **先裁主体再编码**（把衣服从直播画面里框出来） | ✅ **实测：裁到衣服框 vs 整图，跨域 R@10 从 37.9% → 46.6%（Marqo-FashionSigLIP），相对 +23%；CLIP B/32 从 6.5% → 7.9%，相对 +21%。论文原话："cropping to the garment box recovers about a quarter of the gap"** | 需要一个「人/衣服检测」模型。🔶 论文用的是**数据集自带的真值框**，生产环境用检测器，效果会打折 | ✅ [arXiv:2611.41388](https://arxiv.org/abs/2611.41388) + `results/summary.csv` |
| **1b** | └ 上面那条的**免费替代**：不做检测，直接多裁几刀（整图 + 中心裁 + 上下半裁），每个 crop 都编码，取最高分 | 🔶 推断：能吃掉一部分收益（衣服通常在画面中部），但会引入误匹配（背景/弹幕也可能高分） | **零额外模型**，只多几次前向（×3~4 计算量，仍在可接受范围） | 🔶 推断 |
| **1c** | └ 另一个免费替代：**用 DINOv2 的 patch token 做显著性定位**。DINOv2 的自监督特征自带「物体分割」能力（论文里有 PCA 可视化），取 patch 特征的主成分就能粗定位衣服 | 🔶 推断：DINOv2 同域最强（shop→shop 55.7%），说明它的 patch 特征质量高 | 需要额外加载一个 DINOv2 模型（347 MB ONNX），复杂度上升 | ✅ DINOv2 论文的 PCA 可视化 + 🔶 定位用法为推断 |
| **2** | **多主图取 max**（一个 SKU 有 N 张主图，帧对每张算相似度，取最大） | 🔶 原理上：SKU 的分数是它 N 张主图分数的 max，**增加主图只会抬高正确 SKU 的分数，不会压低它** → 对召回单调有利。但会**降低精确率**（错误 SKU 也可能靠某张图「碰巧」高分）。净效果取决于主图质量 | **几乎零成本**（只是矩阵取 max）。你的清单里 SKU 本来就有 1–N 张主图 | 🔶 原理推断。❓ 定量效果查无实据 |
| **3** | **颜色直方图 / 形状特征融合** | ⚠️ **对你这个品类，我判断价值很低，甚至有害** | 低 | 🔶 推断，见下方警告 |
| **4** | **时序平滑 / 多帧投票** | 🔶 **这是你最大的杠杆**，见 §4.3 | 低（纯后处理，numpy 即可） | 🔶 原理推断 |
| **5** | **先粗排再精排（两阶段）** | 🔶 有价值，见 §4.4 | 中（多一个模型 + 多一层代码） | 🔶 推断 |

#### ⚠️ 关于「颜色直方图」：为什么我建议你**不要**把它当排序特征

🔶 推断（基于品类知识 + 场景特性）：

1. **香云纱本身就是「颜色高度同质」的品类**。它是薯莨汁染色的丝绸，典型色就是乌黑、棕红、深褐。100 个 SKU 放在一起，颜色直方图几乎无法区分。**颜色在 DeepFashion 基准上是个强特征（那个数据集里衣服五颜六色），在你的数据上不是。** 这也是 §0 结论 6 说的「最大风险」。
2. **直播灯光会破坏颜色**。直播间普遍用暖光 + 美颜/滤镜，主播还会用手机自动白平衡。同一件衣服在同一直播间的不同时刻，颜色直方图都可能差很多。
3. **如果一定要用，只当「否决器」，不当排序器**：比如「如果候选 SKU 的主色与帧的主色的色相差 > 60°，直接排除」。这样它不会引入误排序，但能砍掉明显不可能的候选。🔶 但这需要先验证它不会误杀。

#### ⚠️ 关于「形状特征」

🔶 推断：平铺图的轮廓 ≠ 上身图的轮廓（肩线、腰线、下摆全部变形），形状特征**同样受域差影响**。除非做人体关键点对齐（那是另一个量级的工程），否则形状特征在这条链路上性价比很低。

### 4.3 时序平滑 / 多帧投票：为什么这是你最大的杠杆

**关键洞察（🔶 推断，但逻辑很硬）：**

你的任务**不是**「这一帧属于第几款」，而是「**这一段**在讲哪一款」。`spec.md` §3.2 的验收标准写的是「每款片段起止落在回放时间轴内、不重叠」，是**段级**判据。

算一笔账（🔶 推算）：

| 场景 | 单帧 R@1 | 一段 60 秒 @1fps 的帧数 | 多数投票后的段级准确率 |
|---|---|---|---|
| DeepFashion 基准（论文） | 22.2% | — | — |
| **你的项目**（🔶 假设帧级 R@1 只有 30%） | 30% | 60 帧 | **接近 100%**（若误差独立） |

**为什么「若误差独立」这个前提要打折**：模型在同一场直播里犯的错往往是**系统性**的（同样的灯光、同样的背景、同一个主播），所以错误会反复偏向同一个错误 SKU，实际有效独立样本数远小于 60。🔶 **但即便把有效独立样本数砍到 5，5 帧里对 2 帧以上 + 转移惩罚，段级准确率仍然远高于帧级。**

**具体建议（按性价比排序）：**

| 手段 | 做法 | 代价 |
|---|---|---|
| **① 滑动窗口多数投票** | 每帧得到 100 维分数向量 → 对时间窗（如 ±5 秒）内的分数取**均值**再 argmax。**比「先 argmax 再投票」更好**，因为保留了置信度信息 | 极低 |
| **② 最小持续时长约束** | 一个 SKU 段至少持续 T 秒（比如 5 秒），短于 T 的抖动直接并入相邻段 | 极低 |
| **③ Viterbi / HMM 状态机** | 状态 = 100 个 SKU + 1 个「无商品」状态；转移概率设高自转移、低跨状态转移。天然处理「主播闲聊/换装/镜头切换」 | 中（几十行代码，但需要理解） |
| **④ 镜头切换检测辅助** | 用帧间差分找镜头切换点，把切换点作为段的硬边界。`plan.md` 已经在算「镜头切换密度」这个 L1 指标了，**复用即可** | 低（已有基础设施） |

✅ **`plan.md` §2.3 已经在落「镜头切换密度」这个 L1 指标** —— 建议直接把它接进切分逻辑，而不是只当报告里的一个数字。

### 4.4 先粗排再精排（两阶段）：值得考虑，但优先级低于 §4.3

**架构（🔶 推断）：**

```
粗排：整帧 embedding × 100 SKU 主图 embedding → 余弦 → 取 Top-3      [便宜，370 MB 模型]
精排：只对 Top-3 候选做更贵的验证                                        [贵，但只跑 3/100]
```

**精排可以是什么？**

| 精排方案 | 原理 | 代价 | 我的评价 |
|---|---|---|---|
| **A. 裁主体后重编码** | 对 Top-3 的主图 + 帧，裁到衣服区域，用**更高分辨率**（如 384×384）重新编码再比 | 需要检测器 + 更高分辨率的模型（SigLIP2 有 384 变体） | 🔶 **最值得做**。它同时解决「域差」和「香云纱纹理被 224 抹平」两个问题 |
| **B. DINOv2 patch 级局部匹配** | 不看全局 CLS token，而是把帧和主图都切成 patch，找「互相最近邻」的 patch 对，统计匹配数量 | 需要加载 DINOv2（+347 MB），代码量中等 | 🔶 **理论最优雅**。依据：DINOv2 同域 shop→shop 55.7% 是 7 个模型里第 3 高，说明它的 patch 特征做同域匹配很强；一旦粗排把候选缩到 3 个，域差问题被大幅削弱 |
| **C. 用 VLM（Qwen2.5-VL 等）做判别** | 把 Top-3 主图 + 帧一起喂给多模态大模型，问「哪个是同一件」 | **CPU 上不可行**。❓ 没有找到 3B 级 VLM 在纯 CPU 上实用的证据 | ❌ **排除**。而且 `spec.md` 约束 2 明确「不引向量库/不建服务」，引入 LLM 也违背「Step 1 刻意不装 LLM SDK」的规划 |
| **D. 颜色/纹理直方图重排** | 见 §4.2 警告 | 低 | 🔶 对香云纱品类**不建议** |

**我的建议：先做 §4.3（时序平滑），再考虑 §4.4 的 A 方案。** 理由：时序平滑几乎零成本且效果最大；两阶段会增加一个模型 + 一层代码 + 一套新的阈值要标定。如果 §5 的验证结果已经达标，就不要做两阶段。

---

## 5. 落地建议

### 5.1 推荐方案

**主选：Marqo-FashionSigLIP 视觉塔（ONNX Runtime）**

| 项 | 内容 |
|---|---|
| 模型 | `Marqo/marqo-fashionSigLIP` → `onnx/vision_model.onnx` |
| 理由 | ✅ 跨域 R@10 46.6%（7 个模型里最高），MRR 0.304（最高），域差 25.2（最小）；✅ Apache-2.0；✅ 官方仓库自带 ONNX，不需要 torch；✅ 768 维 |
| 预处理 | 🔶 需按 SigLIP-B/16 的 `preprocessor_config.json` 来：resize 到 224×224（SigLIP 用 **squash/resize 不保持宽高比**，这点和 CLIP 的 center-crop 不同，**配错会静默掉精度**）；归一化 `(pixel/255 - 0.5)/0.5` 即 `pixel/127.5 - 1.0`；RGB 通道序 |
| 依赖 | **只需 `onnxruntime` + `numpy`**（+ `pillow` 或 `imageio` 做解码）。**不装 torch、不装 open_clip、不装 transformers** —— 这对 `plan.md` §2.2.2 的「onnxruntime 倾向」和 §0.4「Step 1 刻意不装的东西」都是完美契合 |
| 体积 | fp32 **370 MB** / fp16 190 MB / int8 90 MB / q4f16 50 MB。**⚠️ 与 `plan.md` §2.2.3「几十 MB」的假设冲突，见 §5.4** |
| 权重管理 | 沿用 `plan.md` §2.2.3 已定的约定：`models/`（入 `.gitignore`）+ `scripts/fetch_model.py` + `config.toml` 里写 URL + sha256 + 下载后校验 hash，不匹配即硬失败 |

**对照组 / 保底：`google/siglip-base-patch16-224` → `onnx/model.onnx`**

| 为什么需要它 |
|---|
| ✅ 跨域 R@10 35.7%，**与 Marqo-FashionCLIP 打成平手**，是通用模型里最好的 |
| ✅ 官方 ONNX 权重，Apache-2.0，provenance 比第三方转制干净 |
| ✅ **它必须作为对照组存在**：如果在你的数据上 Marqo-FashionSigLIP 只比它高一点点，说明「服饰微调」在你的场景里没价值，那就选更简单、provenance 更干净的 SigLIP |
| 🔶 而且如果 Marqo 的 ONNX 有兼容性问题，SigLIP 是现成的退路 |

**明确排除：**

| 模型 | 排除理由 |
|---|---|
| torchvision MobileNetV3 / ResNet50 / ConvNeXt | 🔶 训练目标不含 invariance（§3.1）；✅ 间接证据：比它们强得多的 DINOv2 跨域只有 10.2% R@10。**建议在 §5.2 的验证里顺手跑一次 ResNet50 做实证排除（20 分钟）** |
| **DINOv2 作为主模型** | ✅ 域差 45.4，7 个模型里最差。**但可作为精排的第二意见（§4.4 B 方案）** |
| CLIP ViT-B/32 | ✅ R@10 7.9%，垫底。ViT-B/32 的 32×32 粗块对纹理是硬伤 |
| CLIP ViT-L/14 | ✅ 只比 B/32 高 1.7 个 R@1 点，但大 6 倍、慢 6 倍。论文："model scale buys little" |
| FashionCLIP | ✅ R@10 20.6%，输给通用 SigLIP 的 35.7%。模型卡自认偏向白底商品图 |
| SigLIP 2 | 🔶 论文把它列为 optional 但**没给跨域数字**。它可能在多语言/密集特征上更好，但**没有服饰基准证据**，不要在没验证的情况下换 |

### 5.2 什么情况下这个推荐会反转

**这是本报告最重要的部分。请逐条对照。**

| # | 反转条件 | 会反转成什么 | 怎么提前判断 |
|---|---|---|---|
| **R1** | **100 个 SKU 全是香云纱（乌黑/棕红、垂坠、廓形接近）** | ⚠️ **最可能的反转**。决定模型排名的 DeepFashion 基准靠颜色/图案差异取胜；你的数据里颜色几乎无区分度。属性级语义（Marqo 的强项）可能失效。这时需要**纹理/细节级判别** → 更高分辨率（SigLIP2-384 变体）、patch 级匹配（§4.4 B），或者**必须微调**（这会推翻「不打算微调」的前提） | 抽 20 个 SKU 主图放一起看：如果肉眼下「说不出哪件是哪件」，就触发了 |
| **R2** | **主图其实是模特上身图，不是白底/平铺图** | 域差大幅缩小 → **通用 SigLIP 就够了，不需要 Marqo 的服饰微调**（Marqo 训练在商品图上，对上身图没有额外优势） | 统计 100 个 SKU 的主图类型占比 |
| **R3** | **SKU 里有大量下装（裤子/半裙）** | ✅ 论文实测：**所有模型的下装召回率都只有上装的约一半**（Marqo-FashionSigLIP：上装 52.5% vs 下装 27.1% R@10；R@1 更悬殊，25.8% vs 9.8%）。如果下装占比高，整体准确率会显著低于预期 | 统计清单里下装 SKU 占比 |
| **R4** | **N=0.75 这个阈值没重新标定** | 不换模型，但「自动采纳率」会接近 0（全部落到待确认）或错款率飙升 | 见 §5.3 |
| **R5** | **int8 量化版改变了排序** | 不换模型，但**必须用 fp32**（体积从 90 MB 涨到 370 MB） | ✅ 有前车之鉴：一个 CLIP 的 int8 构建曾因「把一对分数移动了 0.0404，而最接近的决策间隔只有 0.0071（占可用余量的 567%）」而被作者**撤回**。**如果要用 int8，必须在你的数据上验证排序不变** |
| **R6** | **onnxruntime 的 mypy override 让你无法接受** | 不影响模型选择。替代方案：把 embedding 提取封装成一个独立脚本/子进程，主项目只传文件路径 | 见 §5.4 |

### 5.3 怎么用项目自己的数据验证

#### 抽帧与标注

| 项 | 建议 | 理由 |
|---|---|---|
| **回放场次** | **2–3 场**（不同主播/不同时间/不同灯光） | 一场会过拟合到那个直播间的灯光和背景 |
| **抽帧密度（验证用）** | **1 fps**（1 小时 = 3600 帧） | 🔶 算力不是瓶颈（§2.3），1 fps 足够做段级验证。**不要为了验证去标 3600 帧** —— 见下一行 |
| **标注单位** | ⚠️ **标段，不标帧**：标 `(起始秒, 结束秒, SKU 或 "无商品")` | 段级标注成本低 100 倍，而且**段级才是真正的验收指标**（`spec.md` §3.2） |
| **标注量目标** | **≥150 个讲解段，覆盖 ≥30 个不同 SKU** | 30 个 SKU 才能看出「哪类 SKU 难」 |
| **必须覆盖的拍摄方式** | 上身 / 挂拍 / 细节特写 / 主播手持，**每种 ≥30 段** | 这是域差的四个主要来源，缺一种就测不出真实分布 |
| **必须包含负样本** | 「无商品」段（主播闲聊、镜头切走、只拍脸）≥20 段 | 否则 `spec.md` §3.8 的「地板值」无法标定 |
| **标注成本** | 🔶 3 场 × 1 小时，看回放标段，估 2–3 小时人工 | 一次性投入，换来所有后续决策的依据 |

#### 指标（按重要性排序）

| # | 指标 | 定义 | 为什么重要 |
|---|---|---|---|
| **1** | **段级自动采纳正确率** | 相似度 ≥ N 的段里，SKU 归属正确的比例 | **`spec.md` §3.8 的核心判据。** 错款代价远大于「落到待确认」（spec 原话："代价不对称，所以宁可偏高"） |
| **2** | **待确认比例** | 相似度落在 [地板, N) 的段占比 | 人工审核工作量。太高 → 流水线等于没自动化 |
| **3** | **段级归属准确率** | 经时序平滑/投票后，段级 SKU 正确的比例 | 端到端效果 |
| **4** | **帧级 Recall@1 / Recall@3** | 单帧直接 argmax 的准确率 | 健康指标。🔶 预期远高于论文的 22.2%（图库小 170 倍），**如果低于 50% 说明有问题** |
| **5** | **相似度 vs 正确率校准曲线** | 按相似度分 10 桶，每桶算正确率 | **用来定 N 和地板。** 这比拍脑袋定 0.75 强得多 |
| **6** | **分拍摄方式的准确率** | 上身/挂拍/特写/手持 各自的段级准确率 | 找出最难的拍摄方式，指导后续优化 |
| **7** | **分品类的准确率** | 上装/下装/连衣裙 各自 | ✅ 论文实测下装只有上装一半（§5.2 R3），你要确认自己中招没有 |

#### 达到什么水平算可用

🔶 **建议的验收线（我的判断，不是行业标准，你可以调整）**：

| 指标 | 可用线 | 理由 |
|---|---|---|
| **段级自动采纳正确率** | **≥ 95%** | 错款 = 成片挂错 SKU，代价大。5% 的错款率是「人工审核能兜住」的上限 |
| **待确认比例** | **≤ 30%** | 超过 30% 说明自动化程度太低，人工审核量接近全量 |
| **段级归属准确率（含待确认被人工修正后）** | **≥ 90%** | 端到端 |
| **帧级 Recall@3** | **≥ 70%** | 健康指标。低于此说明域差比预期严重，考虑 §4.4 两阶段或 R1 的微调路线 |

#### ⚠️ 关于 N=0.75 和地板 0.45：必须重新标定

**问题（🔶 推断，但依据充分）：**

`spec.md` §3.8 定的 N=0.75 / 地板 0.45 是「起始值」，spec 自己也说了「这两个数是起始值，不是结论」。我要强调的是**为什么它们几乎肯定不对**：

1. **余弦相似度的绝对值跨模型不可比。** SigLIP 系模型的图像-图像余弦分布比 CLIP 窄得多（🔶 SigLIP 的 sigmoid 分数普遍偏低 —— 有资料提到「SigLIP 的 sigmoid 分数跑得低，一个真匹配可能在 0.2–0.5 而不是 0.9」）。0.75 在 CLIP 上可能意味着「很像」，在 SigLIP 上可能意味着「几乎一样」。
2. **跨域同款的余弦会显著低于同域同款。** 论文里 shop→shop 和实拍→商品差 25–45 个点的召回，说明这两个分布的余弦值本身也差很远。**你的主图是商品图，帧是实拍图 —— 你测的正好是「跨域」那一侧。**
3. **图库大小影响分布。** 100 个 SKU 的 top-1 分数分布，和 16,941 个商品的完全不同（候选越少，最高分越容易被抬高）。

**建议（🔶 强烈建议采纳）：**

| 做法 | 说明 |
|---|---|
| **① 用 margin 而不是绝对值** | 对每一帧，算出对 100 个 SKU 的分数，取 `top1 − top2`（或 `top1 − mean(top2..top10)`）。**margin 是无量纲的、跨模型可比的、对图库大小不敏感的**。N 定在 margin 上 |
| **② 或用 z-score** | 对每一帧的 100 个分数做标准化，取 `z = (top1 − mean) / std`。同理无量纲 |
| **③ 用校准曲线定 N** | 画「margin 分桶 vs 正确率」曲线，取「正确率刚好 ≥95%」的那个 margin 作为 N；取「正确率 ≥50%」的作为地板 |
| **④ 保留绝对值做二次闸门** | margin 负责「哪个最像」，绝对余弦负责「到底像不像」（比如主播闲聊帧，margin 可能不小但 top1 绝对值很低） |
| **⑤ 逐场校准** | 第一场跑完标定，之后每场跑完**记录分布但不自动改 N**，累积 3–5 场后再决定是否调 |

### 5.4 模型权重从哪下载、怎么校验、许可要核什么

#### 下载与校验

| 步骤 | 做法 |
|---|---|
| **下载源** | ✅ 首选 **Hugging Face 官方仓库**（`Marqo/marqo-fashionSigLIP`、`google/siglip-base-patch16-224`）。⚠️ 避开第三方转制仓库（`Ilikepizza/marqo-fashionSigLip-onnx`、`abdullahceylan/marqo-fashionSigLIP` 等）—— 它们明确写了「非 Marqo 官方发布、Marqo 不背书」，provenance 差 |
| **HF 镜像** | 🔶 如果 `huggingface.co` 在你的网络下不通，用 `hf-mirror.com` 或 `modelscope`。**但必须记录你实际用的 URL**，因为 `config.toml` 里的 sha256 要跟那个源对上 |
| **校验** | HF 的 LFS 文件带 sha256（可通过 `https://huggingface.co/<repo>/resolve/main/<path>` 的 LFS pointer 或 HF API 的 `lfs.oid` 字段拿到）。沿用 `plan.md` §2.2.3 的约定：**URL + sha256 写进 `config.toml`，`scripts/fetch_model.py` 下载后校验，不匹配即硬失败** |
| **⚠️ pin revision** | HF 仓库的 `main` 分支会变。**在 `config.toml` 里记录 commit sha，不只记 URL**。否则「重跑一次结果不一样」会变成无法排查的 bug |
| **本地路径** | `models/marqo-fashionsiglip-vision-fp32-<commit7>.onnx`（文件名带版本和 commit 前 7 位） |
| **⚠️ 体积冲突** | **`plan.md` §2.2.3 写「模型制品（几十 MB）」是错的。** Marqo fp32 视觉塔 370 MB，fp16 190 MB，int8 90 MB。**plan 需要更新**。若要控制在 100 MB 以内，用 int8（90 MB），但**必须先按 §5.2 R5 验证排序不变** |

#### 许可核对清单（逐项打勾，不要跳）

| # | 核什么 | Marqo-FashionSigLIP 的情况 | SigLIP base 的情况 |
|---|---|---|---|
| 1 | **模型卡的 `license` 字段** | ✅ `apache-2.0`（[模型卡](https://huggingface.co/Marqo/marqo-fashionSigLIP)） | ✅ `apache-2.0` |
| 2 | **仓库里的 LICENSE 文件** | ✅ Apache-2.0 全文（[LICENSE](https://deepwiki.com/marqo-ai/marqo-FashionCLIP/1.3-license-and-citation)） | ✅ |
| **3** | **⚠️ 底座模型的许可**（微调模型继承底座） | ✅ 底座 `ViT-B-16-SigLIP (webli)` = Apache-2.0 | ✅ 本身即 Google 原始发布 |
| **4** | **⚠️ 训练数据的许可** | ⚠️ **需要你自己判断**。Marqo 的训练数据含 DeepFashion / Fashion200K / iMaterialist / Polyvore / KAGL / Atlas。**DeepFashion 明确是「非商业研究用途」**（✅ 论文原文："The dataset is released for non-commercial research use"）。**模型权重许可是 Apache-2.0，但训练数据许可是研究用途 —— 这是业界常见情形，法律上模型权重通常被视为独立于训练数据，但存在争议。** | ✅ WebLI（Google 内部数据集，未公开细节，但 Google 以 Apache-2.0 发布权重） |
| 5 | **署名要求** | ✅ Apache-2.0 第 4 条：分发时须保留版权声明 + 包含许可副本 + 标注修改。**内部使用不触发**；公开部署/分发才触发（[归属要求表](https://deepwiki.com/marqo-ai/marqo-FashionCLIP/1.3-license-and-citation)） | ✅ 同 |
| 6 | **商标条款** | ✅ Apache-2.0 第 6 条：不授予商标许可。**不要在产品里用 Marqo / Google 的名字或 logo** | ✅ 同 |
| 7 | **是否 gated / 需要点同意** | ✅ 无 gating（开放下载） | ✅ 无 gating |
| **8** | **⚠️ 你的用法是否触发「分发」** | 你的项目是**本地运行**（`spec.md` 约束 1「本地运行不进容器」），权重不出你的机器 → **不构成分发**，Apache-2.0 的署名/许可副本义务不触发。**但如果将来把模型打包进 Docker 镜像分发，就触发了** | ✅ 同 |

**🔶 我的建议：把这份清单的核对结果写进 `docs/adr/`。** 理由：`plan.md` §2.2.3 已经写了「许可：选型时必须核对该权重的许可允许本地商用（**待核实**）」—— 这个「待核实」现在可以关掉了，而且第 4 项（训练数据许可）是个真实的、需要留痕的判断，不是简单的是/否。

**⚠️ 额外提醒：不要把 DeepFashion 的图片用进产品。** DeepFashion 是非商业研究许可，本报告只引用了它的**数字**（论文发表的指标），没有也建议永远不要把它的图片用进你的流水线（哪怕做测试集）。你的验证集必须用**你自己直播间的真实数据**。

#### mypy strict 的具体影响

| 库 | `py.typed` | 结论 |
|---|---|---|
| **`onnxruntime`** | ❌ **没有**。✅ [issue #32615](https://github.com/microsoft/onnxruntime/issues/32615) 2026-09-15 提出「Add py.typed and type annotations」，**至今未合**；讨论里维护者指出 Python 表面大部分是 pybind11 生成的，加 `py.typed` 等于向用户声称「类型可信」，需要先定方案 | **必须在 `pyproject.toml` 的 `[[tool.mypy.overrides]]` 里加 `module = "onnxruntime.*"` + `ignore_missing_imports = true`**。这和 `plan.md` §2.2.1「新增依赖若无 `py.typed`，必须显式加 mypy override（现仅放开 `imageio_ffmpeg.*` / `av.*`）」的约定一致 |
| `torch` / `torchvision` | ❓ **来源冲突**。有资料称 PyTorch 1.12+ 官方 wheel 已含 `torch/py.typed`；也有资料称需装 `torch-stubs`。**我没能在本机核实（沙箱无 torch，网络也拿不到仓库文件）** | 若最终选 torch 路线，**必须本地跑一次**：`python -c "import torch,os;print(os.path.exists(os.path.join(os.path.dirname(torch.__file__),'py.typed')))"` |
| `open_clip_torch` | ❓ **未能核实**（网络不稳，没拿到仓库文件） | 同上，本地一条命令即可 |
| `transformers` | ❓ **未能核实** | 同上 |
| `numpy` | ✅ 有 `py.typed` | 无需 override |

🔶 **`plan.md` §2.2.2 选择 onnxruntime（而非 torch）的判断是对的**：onnxruntime 体积小、无需 torch（省 2 GB+），且它是唯一「只要 numpy 就能跑完整个 embedding 提取」的方案。**代价就是加一条 mypy override**，这很划算。

---

## 6. 附：完整来源清单

| # | 来源 | 用在哪 |
|---|---|---|
| 1 | **The Photo Gap**（arXiv:2611.41388，2026-11-30）<br>论文 <https://arxiv.org/abs/2611.41388> ｜ HTML <https://arxiv.org/html/2611.41388v1><br>代码+CSV <https://github.com/reemmohanty16/resale-retrieval-bench> | §2.1 全部数字、§4.2 裁剪消融、§5.2 R3 下装劣势 |
| 2 | **DINOv2 模型卡** <https://github.com/facebookresearch/dinov2/blob/main/MODEL_CARD.md> | embedding 维度、Apache-2.0、ImageNet k-NN 82.1% |
| 3 | **DINOv2 官方 README** <https://github.com/facebookresearch/dinov2> | 参数量、with-registers 变体 |
| 4 | **FashionCLIP 模型卡** <https://huggingface.co/patrickjohncyh/fashion-clip> | MIT 许可、Farfetch 80 万、**自认偏向白底商品图**、文件体积 |
| 5 | **FashionCLIP 论文**（Sci Rep 12, 18958, 2022）<https://arxiv.org/abs/2204.03972> | HITS@5 0.61 vs CLIP 0.22、分类 F1 |
| 6 | **Marqo-FashionSigLIP 模型卡** <https://huggingface.co/Marqo/marqo-fashionSigLIP> | Apache-2.0、GCL、6 数据集 benchmark、ONNX 文件存在 |
| 7 | **Marqo 官方博客** <https://marqo.ai/blog/search-model-for-fashion> | 150M 参数、7 个 fashion 维度、Apache-2.0、+57% recall@1 |
| 8 | **Marqo 许可与引用** <https://deepwiki.com/marqo-ai/marqo-FashionCLIP/1.3-license-and-citation> | Apache-2.0 归属要求表 |
| 9 | **Marqo ONNX 文件体积清单** <https://gridpup.com/models/Marqo/marqo-fashionSigLIP> | fp32 370MB / fp16 190MB / int8 90MB / q4f16 50MB |
| 10 | **SigLIP base CoreML 卡**（引用官方 ONNX）<https://huggingface.co/h9899/siglip-base-patch16-224-coreml> | 768 维、**官方 `onnx/model.onnx` 存在**、归一化公式、Apache-2.0、~176MB |
| 11 | **SigLIP2 高通 AI Hub** <https://aihub.qualcomm.com/compute/models/siglip2> | SigLIP2 视觉塔 fp32 352MB / w8a16 92.8MB、Apache-2.0 |
| 12 | **onnx-community/siglip2-base-patch16-224-ONNX**（经 <https://huggingface.co/rleo/vision-rs-models> 引用） | 社区 ONNX 存在、`vision_model.onnx`、COCO R@1 52.0 |
| 13 | **Xenova/dinov2-base ONNX 清单** <https://huggingface.co/Xenova/dinov2-base/tree/main/onnx> | 347MB fp32 / 173MB fp16 / 91MB int8 |
| 14 | **onnxruntime py.typed issue** <https://github.com/microsoft/onnxruntime/issues/32615> | **无 py.typed**、2026-09-15 至今未合 |
| 15 | **CLIP-ViT-B32-ExecuTorch 卡** <https://pirateface.co/zh/mlboydaisuke/CLIP-ViT-B32-ExecuTorch> | **Mac arm64 19.0ms**、torch eager 18.5ms、**int8 撤回案例** |
| 16 | **Mixpeek CPU 性能指南** <https://mixpeek.com/guides/why-is-my-image-embedding-model-so-slow-on-cpu> | SigLIP base fp32 0.26–0.56 s/帧（EPYC）、**autocast 慢 23 倍的坑** |
| 17 | **batmac/ViT-B-16-SigLIP2-Image-CoreML** <https://huggingface.co/batmac/ViT-B-16-SigLIP2-Image-CoreML> | Apple M 系 139 img/s（8-bit CoreML）、4-bit 太损被排除 |
| 18 | **torchvision 许可分层** <https://zendot.org/en/posts/pytorch-vision> | 代码 BSD-3-Clause、**权重可能继承数据集许可、SWAG 为 CC-BY-NC 4.0** |
| 19 | **Product1M 论文** <https://arxiv.org/abs/2107.14572> ｜ 代码 <https://github.com/zhanxlin/Product1M> | 阿里参与但**无可下载权重**、且是化妆品数据集 |
| 20 | **OpenCLIP README** <https://github.com/mlfoundations/open_clip> | MIT、可用 checkpoint、quickgelu 陷阱 |
| 21 | **Fashion200K 文检图 SOTA 表** <https://www.wizwand.com/sota/text-to-image-retrieval-on-fashion200k> | FashionCLIP 零样本 R@1 4.92 低于 CLIP oracle 34.9（文检图，非本场景，仅作参考） |

---

## 7. 未解决 / 需要下一步确认

| # | 事项 | 谁来定 |
|---|---|---|
| **T-a** | **本机 CPU 实测耗时**（我给不出，因为 `.venv` 里没有 onnxruntime/torch）。50 行脚本即可 | 实现阶段第一步 |
| **T-b** | **`torch` / `open_clip_torch` / `transformers` 是否有 `py.typed`** —— 来源冲突，一条命令可核实 | 若走 torch 路线才需要 |
| **T-c** | **`plan.md` §2.2.3「几十 MB」的假设要改**（实际 90–370 MB） | 需要更新 plan |
| **T-d** | **onnxruntime 的 mypy override 要加进 `pyproject.toml`**（现有 override 只放开了 `imageio_ffmpeg.*` / `av.*`） | 实现阶段 |
| **T-e** | **`spec.md` §3.8 的 N=0.75 / 地板 0.45 必须重新标定**，且建议改用 margin | 首场跑完后（§5.3） |
| **T-f** | **R1（香云纱同质化）是否成立** —— 这是推荐反转的最大风险，抽 20 个主图看一眼就能判断 | **建议现在就做** |
| **T-g** | **许可清单第 4 项（训练数据许可）需要留痕** —— 建议写成 ADR | 决策时 |
| **T-h** | ❓ **Marqo-FashionCLIP 是否有官方 ONNX** —— 未确认（只确认了 FashionSigLIP 有） | 若要对比两个 Marqo 模型才需要 |
| **T-i** | ❓ **SigLIP2 在服饰跨域检索上的成绩** —— 论文列为 optional 但没给数字 | 若 SigLIP 2 看起来更合适，需要自己测 |
