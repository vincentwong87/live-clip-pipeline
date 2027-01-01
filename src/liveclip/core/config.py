"""配置加载：``tomllib``（标准库）→ frozen dataclass。

STD-002 §1 / STD-004 §2 的规则：

- **默认值只允许出现在 dataclass 定义处。** ``config.toml`` 省略即用默认，
  避免"默认值有两处真相"。
- **一个步骤一个 config dataclass，不共用。** 共用会让无关字段互相污染。
- **顺序、开关步骤不进 config。** ADR-006：``config.toml`` 只放参数，不放顺序。
- **业务判据阈值必须进 config**（``min_gap_seconds`` / ``floor`` / ``quota`` 等）——
  判据："改这个值等于改产品定义吗？"

不引 pydantic（STD-002 §1：产物只有 5 个，新依赖 + mypy strict 额外配置不划算）。
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, TypeVar, get_origin, get_type_hints

from liveclip.package import TitleOverlay

__all__ = [
    "AccountConfig",
    "AnalyzeConfig",
    "AsrConfig",
    "CleanupConfig",
    "ConfigError",
    "CopyConfig",
    "CutConfig",
    "DenseMergeConfig",
    "DownloadConfig",
    "EntrypointConfig",
    "GalleryConfig",
    "GapCompositeConfig",
    "GateConfig",
    "KuaishouSegmentConfig",
    "LedgerConfig",
    "MatchConfig",
    "PackageConfig",
    "PrescreenConfig",
    "PreselectConfig",
    "ScanConfig",
    "SegmentConfig",
    "SkuLayout",
    "SubCopyConfig",
    "SubclipConfig",
    "TrimConfig",
    "UploadConfig",
    "load_account_config",
    "load_config",
    "load_default_account",
    "load_sku_layout",
    "load_step_config",
]


class ConfigError(ValueError):
    """配置文件缺失或字段非法。"""


@dataclass(frozen=True, slots=True)
class DownloadConfig:
    """环节 1 下载（ADR-004 决策 5）。

    :param chunk_bytes: 分片大小。8MB 起点：单片重试代价小，812MB ≈ 102 片
    :param max_attempts: 单片重试上限（**仅对可重试错误**：超时 / 连接重置 / 5xx）
    :param backoff_base: 指数退避基数
    :param connect_timeout: 建连超时（秒）
    :param read_timeout: 读超时（秒）—— 卡住判定线，浏览器没有这条线
    :param user_agent: 请求 UA。httpx 默认库 UA 会被 CDN 回 503
    :param concurrency: **mp4 直链分片并发数**（HLS 走 ffmpeg 拉流，不走这里）。

        ⚠️ 2026-12-15 起由**内存 tier** 决定（``liveclip.core.memguard``）：
        low=2 / mid=4 / high=6。**默认值 = high 档**（= 原来的代码常量
        ``DEFAULT_HLS_CONCURRENCY = 6``，不改变现有行为）。
        ⇒ **别再留两套默认值** —— 代码常量已改为引用本字段。
    :param cleanup_parts: 下载成功后**是否删掉 ``.parts/`` 分片缓存**。

        ⚠️ **默认 False**（2026-12-15 实测，RES-046 §5）：沙箱的批量删除
        护栏是「**同 tool_call 内累计删除数 ≥50 ⇒ 拦**」⇒ 删 987 个分片
        会把**整条 run_batch 链的删除额度用光** ⇒ 后续步骤连删 1 个文件
        都被拦 ⇒ 整条链退 1（且报错原文一行都没有）。

        ⇒ **.parts/ 留着无害**（下次下载幂等命中 mp4），代价 1.7GB 磁盘。
        人工清理请**单独一次**跑（别和主链路同 turn）。
    """

    chunk_bytes: int = 8 * 1024 * 1024
    max_attempts: int = 3
    backoff_base: float = 2.0
    connect_timeout: float = 15.0
    read_timeout: float = 30.0
    concurrency: int = 6
    cleanup_parts: bool = False
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )


@dataclass(frozen=True, slots=True)
class ScanConfig:
    """环节 2 前置：抽帧。

    :param interval_seconds: 抽帧间隔（秒）。越小越能抓到短空档，但越慢
    :param frame_width: 抽帧宽度（像素）。高度按原比例
    :param motion_threshold: 帧间运动量阈值（归一化后）。
        低于此值视为"画面静止"。**首跑只记录分布，不设门槛**（ADR-011 代价表），
        因此默认值取得较宽松，避免误切
    """

    interval_seconds: float = 1.0
    frame_width: int = 160
    motion_threshold: float = 0.012


@dataclass(frozen=True, slots=True)
class GapCompositeConfig:
    """空档检测策略 ``gap_composite`` 的参数（ADR-011 决策 3）。

    :param signals: 信号检测器列表。``signals`` 列表即插拔点：
        新场景只需增删信号或改组合方式，不动切分逻辑
    :param combine: 信号组合方式。``all`` = 交集（宁漏勿错）/ ``any`` = 并集（宁多勿漏）
    :param min_gap_seconds: 空档至少多久才算换款。来自用户口述的领域事实
    :param motion_threshold: 帧间运动量阈值。**低于**此值视为画面静止。
        2.0 的实测依据见 :mod:`liveclip.gap` 模块文档
    :param sample_fps: 运动量采样帧率。1.0 = 每秒一帧
    """

    signals: tuple[str, ...] = ("static_frame",)
    combine: str = "all"
    min_gap_seconds: float = 5.0
    motion_threshold: float = 2.0
    sample_fps: float = 1.0


@dataclass(frozen=True, slots=True)
class SegmentConfig:
    """环节 2：款边界识别。

    :param strategy: 切分策略名。``gap_composite`` = 空档两端即边界（ADR-011 决策 1）
    :param min_style_seconds: 单款时长下界（秒）。低于此值记警告
    :param max_style_seconds: 单款时长上界（秒）。高于此值记警告
    :param gap_composite: 策略参数
    """

    strategy: str = "gap_composite"
    min_style_seconds: float = 300.0
    max_style_seconds: float = 1200.0
    gap_composite: GapCompositeConfig = field(default_factory=GapCompositeConfig)


@dataclass(frozen=True, slots=True)
class PrescreenConfig:
    """A-1 本地预筛的判定阈值（ADR-024）。

    **这些值是业务判据**（STD-002：改这个值等于改产品定义），但 ADR-024
    明确「阈值不落 ADR，03 实测调参」⇒ 全部落 ``config.toml`` 的
    ``[steps.prescreen]`` 段，**改值不改代码**。

    默认值按「**宁漏勿杀**」取保守值（ADR-024 代价表：误杀丢的是款，
    漏杀只多花一点 A-2 调用钱）。实测依据见
    ``docs/research/010-prescreen-signal-distribution.md``。

    :param enabled: **特性开关**（Q-3：每个新能力可独立开关）。
        关掉时步骤直接跳过，不改动任何文件。
    :param dark_threshold: 暗帧判定的平均亮度上限（``YAVG < 此值`` 算暗帧）
    :param flat_threshold: 纯色帧判定的对比度上限（``YMAX-YMIN < 此值`` 算纯色）
    :param dead_min_run_seconds: 连续低信息画面的**最短**时长（秒）。
        短于此的孤立黑闪不算「低信息画面」。
    :param reject_low_info_ratio: 硬淘汰的低信息占比阈值
    :param flag_low_info_ratio: 软标记的低信息占比阈值
    :param reject_static_ratio: 硬淘汰的静止占比阈值
    :param flag_static_ratio: 软标记的静止占比阈值
    :param reject_min_seconds: 硬淘汰的段时长下界（秒）
    :param flag_min_seconds: 软标记的段时长下界（秒）
    :param flag_style_overlap: 款边界重叠是否软标记
    :param sample_fps: 信号采样帧率（运动量与低信息共用）
    :param static_threshold: 静止判定的运动量阈值（与 gap 的同值）
    :param static_min_run_seconds: 静止判定要求的**连续**时长
    :param reject_low_resolution: 分辨率低于主流是否硬淘汰（P4；2.1 B-1）
    """

    enabled: bool = True
    dark_threshold: float = 30.0
    flat_threshold: float = 15.0
    dead_min_run_seconds: float = 3.0
    reject_low_info_ratio: float = 0.90
    flag_low_info_ratio: float = 0.50
    reject_static_ratio: float = 0.90
    flag_static_ratio: float = 0.50
    reject_min_seconds: float = 15.0
    flag_min_seconds: float = 60.0
    flag_style_overlap: bool = True
    sample_fps: float = 1.0
    static_threshold: float = 2.0
    static_min_run_seconds: float = 5.0
    reject_low_resolution: bool = True


@dataclass(frozen=True, slots=True)
class AsrConfig:
    """A-2a 本地 ASR 转写的参数（ADR-031 模型选型 / ADR-033 接入方式）。

    :param enabled: **特性开关**（Q-3：每个新能力可独立开关）。
        关掉时步骤直接跳过，不改动任何文件。
    :param model_id: FunASR 模型 ID。SenseVoice-Small（ADR-031 决策 1）
    :param sample_rate: 抽取音频的采样率。SenseVoice 要求 16k
    :param use_itn: 是否做逆文本正则化（数字归一）
    :param batch_size_s: FunASR 内部批处理窗口（秒）
    :param keep_audio: 是否保留抽出的中间 wav（默认 False —— 抽完即用完即删）
    :param chunk_seconds: **分片长度（秒）**。整场音频一次性喂模型 ⇒ 特征张量
        常驻内存，实测 **67 分钟音频被 SIGKILL（退出码 137）** ⇒ 必须分片。
        180s = 「内存 × 输出质量」的平衡点（实测峰值 4.3GB、输出 4.2–5.6 字/秒）。
        ⚠️ 600s **不稳**：输出明显退化（1.7–1.8 字/秒、句末标点消失）。
        ⚠️ **片长必须 > overlap_seconds**
    :param overlap_seconds: **分片重叠长度（秒）**。分片边界会切碎句子 ⇒
        相邻片重叠这么多秒，跨界句在两片都出现（靠去重逻辑只留一句）
    :param seed: 随机种子。**SenseVoice 推理含随机 LID 分支**，不固定种子则
        同一音频两次转写可能差 1–2 字、正词命中数在 25/27 间波动
        （见 :mod:`liveclip.asr` 的 docstring）。改这个值等于改转写结果
    :param glossary_path: 术语表文档路径（STD-005）。``""`` = 用内置基线表。
        ⚠️ **注入目标**：正常由 ``load_step_config`` 从 ``[accounts.<active>].glossary``
        注入（账号级唯一真源，ADR-048 决策 6）；步骤段不再单独配。
    """

    enabled: bool = True
    model_id: str = "iic/SenseVoiceSmall"
    sample_rate: int = 16000
    use_itn: bool = True
    batch_size_s: int = 60
    keep_audio: bool = False
    chunk_seconds: float = 180.0
    overlap_seconds: float = 15.0
    seed: int = 42
    glossary_path: str = ""


@dataclass(frozen=True, slots=True)
class AnalyzeConfig:
    """A-2b LLM 理解的参数（ADR-034）。

    :param enabled: **特性开关**（Q-3：每个新能力可独立开关）。
        关掉时步骤直接跳过，不改动任何文件。
    :param model: 模型 ID。**复用既有 MiniMax 客户端**（不新增依赖，ADR-034 前置）
    :param max_tokens: 单次调用的输出上限。**必须 ≥8000** —— 实测 3000 时
        reasoning token 撞上限、content 返回空（ADR-007 代价表）
    :param max_retry: 输出不合规时的重试次数。只读操作允许重试（spec §3.4）
    :param reasoning_effort: 思考档位。``""`` = **不传** = 服务端默认（max）。
        ⚠️ **本任务不动分析阶段**（prompt §4：分析质量是整条链路基石），
        字段留着只为接口一致
    """

    enabled: bool = True
    model: str = "MiniMax-M4"
    max_tokens: int = 8000
    max_retry: int = 1
    reasoning_effort: str = ""


@dataclass(frozen=True, slots=True)
class EntrypointConfig:
    """A-3 切入点选择的参数（ADR-026）。

    ⚠️ **词表与权重都是业务判据** —— 改「什么算悬空」「钩子性怎么加权」
    等于改「什么样的开头算好」，属产品定义（STD-002），必须人审。
    ⇒ 全部落 ``config.toml`` 的 ``[steps.entrypoint]`` 段。

    :param enabled: **特性开关**（Q-3：每个新能力可独立开关）
    :param max_candidates: 每个 dense 区间给几个候选（ADR-026 决策 4：2–3 个）
    :param head_window_seconds: **dense 区间头几秒**算首选选点范围（秒）。
        A-3 的定位是「dense 区间**头几秒**里选最适合当开头的句」（spec §9.3）。

        ⚠️ **实测依据**（2026-12-11，真实回放 56 个 dense 区间）：
        ASR 句均长 ≈ 9.9s（407 句 / 4040s）⇒ 窗口太小只跨 1 句，
        候选数达不到 ADR-026 决策 4 要求的「2–3 个」。

        | 窗口 | 候选数分布（1/2/3 个的区间数） |
        |---|---|
        | 10s | 31 / 15 / 9 |
        | 15s | 19 / 16 / 20 |
        | **20s** | **13 / 18 / 24** |
        | 30s | 11 / 11 / 33 |

        ⇒ 默认 20s（覆盖约 2–3 句，且仍在区间头部三分之一内）
    :param fallback_to_whole_range: 头几秒内一个候选都没有时，是否放宽到整个
        dense 区间（True）还是留空（False）。**默认 True** —— 宁给候选、
        不留空（人抽检要看得到备选）
    :param min_tail_seconds: **候选之后 dense 区间至少要剩多少内容**（秒）。
        防止选点落在区间末尾 —— 那样切出来是空片。
        ⚠️ **只作用于放宽路径**（首选范围不受限）—— 首选范围本来就在区间头部
    :param use_frame_signals: 是否启用「起始帧非废帧」硬约束。
        ⚠️ **2026-12-11 语义变更**（ADR-035 决策 4，收口 T34）：
        原名 ``scan_frames``、语义是「A-3 自己扫一遍全场」——
        实测 67 分钟视频 **1 分 44 秒**，每场都付这个固定成本。
        现在改成**读 A-1 落盘的 ``segments/frame_signals.json``**
        （A-1 扫帧时顺手落盘，**零额外扫描**）⇒ **每场省一次全场扫描**。
        ⚠️ 字段名一并改了（``scan_frames`` → ``use_frame_signals``）——
        名字不匹配语义会误导后来人。**帧级信号文件不存在 ⇒ 该硬约束跳过**
        （不是「通过」）
    :param sample_fps: 采样帧率（读帧级信号时用不到；保留作兼容默认值）
    :param hanging_openers: **强悬空词表**（句首出现即否决）。
        句首代词/指示词（ADR-026 决策 2 的硬约束「无语义悬空」）。
        ⚠️ **只收多字指代词 + 「它」** —— 实测直播口语里单字「那/这」
        九成是**连接词**（「那我们…」「那么…」「这面料…」），不是指代；
        收进强表会大量误杀（实测 56 个 dense 区间里误杀 20 条）
    :param hanging_exceptions: **悬空例外前缀**（句首以此开头则不算悬空）。
        区分**连词用法**与**指代用法**：「那么在这个基础上…」的「那」是连词
    :param weak_openers: **弱悬空词表**（句首出现只降独立性得分，不否决）
    :param address_words: 互动称呼（如「姐妹们」）—— 悬念互动的钩子来源
    :param min_chars: 句长下界（太短 ⇒ 信息量不足）
    :param max_chars: 句长上界（太长 ⇒ 不像一个「开头」）
    :param weight_information: 钩子性 · 信息量权重
    :param weight_curiosity: 钩子性 · 悬念互动权重
    :param weight_independence: 钩子性 · 独立性权重
    """

    enabled: bool = True
    max_candidates: int = 3
    head_window_seconds: float = 20.0
    fallback_to_whole_range: bool = True
    min_tail_seconds: float = 10.0
    use_frame_signals: bool = True
    sample_fps: float = 1.0
    hanging_openers: tuple[str, ...] = (
        "它",
        "这个",
        "那个",
        "这种",
        "那种",
        "这样",
        "那样",
        "刚才",
        "刚刚",
    )
    hanging_exceptions: tuple[str, ...] = ("那么", "这么", "那我们", "这我们")
    weak_openers: tuple[str, ...] = (
        "那",
        "这",
        "然后",
        "所以",
        "但是",
        "而且",
        "因为",
        "接着",
        "还有",
        "就是",
        "另外",
    )
    address_words: tuple[str, ...] = ("姐妹们", "家人们", "宝宝们", "大家")
    min_chars: int = 8
    max_chars: int = 60
    weight_information: float = 0.5
    weight_curiosity: float = 0.3
    weight_independence: float = 0.2


@dataclass(frozen=True, slots=True)
class CleanupConfig:
    """中间产出清理的参数（ADR-035 决策 4 的清理纪律）。

    :param enabled: **特性开关**（Q-3）。关掉时不删任何东西
    :param targets: **删除目标白名单**（相对场次目录的路径）。
        ⚠️ 白名单式硬编码在配置里，**不扫目录** ——
        避免「顺手归档/删了交付物」。越出场次目录的路径会被拒绝。
    """

    enabled: bool = True
    targets: tuple[str, ...] = ("segments/frame_signals.json",)


@dataclass(frozen=True, slots=True)
class SubclipConfig:
    """阶段 1 收尾：续切（按 dense_ranges 精切）的参数（ADR-035）。

    ⚠️ **最短子片段阈值是业务判据** —— 改「多短的片段算废」等于改
    「什么样的片段值得出片」，属产品定义（STD-002），必须人审。

    :param enabled: **特性开关**（Q-3：每个新能力可独立开关）。
        关掉时步骤直接跳过，不改动任何文件
    :param min_duration_seconds: **最短子片段时长**（秒）。
        吸附句边界后仍短于此的子片段 ⇒ 与相邻 dense 合并或丢弃（合并优先）。

        ⚠️ **实测依据**（2026-12-11，真实回放 56 个 dense 区间）：
        吸附句边界后子片段时长 min 10.2s / p25 25.5s / 中位 44.0s / max 115.0s
        ⇒ **默认 5s 不触发任何丢弃**（0 个区间被丢）。留这个阈值是防
        「上游给出一堆 1 句碎片」的情况，不是为了现在砍东西
    :param merge_overlaps: 是否合并同段内**重叠**的 dense 区间。
        ⚠️ **实测重叠率不低**：56 个区间里 **14 对**吸附后头尾重叠，
        最大重叠 **54.5s** ⇒ 不合并会切出重复素材（ADR-035「最可能错的地方」3）
    :param reencode: True = 重编码（切点精确）；False = 流复制（快但受关键帧限制）
    :param preset: ffmpeg 编码预设
    :param crf: ffmpeg 质量参数（越小越好）
    :param audio_codec: 音频编码
    """

    enabled: bool = True
    min_duration_seconds: float = 5.0
    merge_overlaps: bool = True
    reencode: bool = True
    preset: str = "veryfast"
    crf: int = 20
    audio_codec: str = "aac"


@dataclass(frozen=True, slots=True)
class PreselectConfig:
    """环节 2.5：预选择（ADR-013 决策 6）。

    **业务判据阈值全在这里** —— 改这些值等于改产品定义（STD-002），
    必须人审。

    :param quota: 每场配额。**上限而非目标**（ADR-013 决策 2）
    :param empty_ratio_threshold: R2 空镜占比阈值
    :param chat_ratio_threshold: R3 闲聊占比阈值
    :param min_dense_seconds: R4 卖点密集区间最短秒数
    :param min_final_duration: R6 门槛 —— 卖点密集区间短于此值即剔除。
        **TODO：未进 ADR-013 决策 6 Step 1**，见 docs/README.md P-15
    :param min_final_duration: R6 门槛 —— 卖点密集区间短于此值即剔除。
        **TODO：未进 ADR-013 决策 6 Step 1**，见 docs/README.md P-15
    :param static_threshold: 静止判定的运动量阈值（与 ADR-011 的 gap 同值）
    :param static_min_run_seconds: 静止判定要求的**连续**时长
    :param target_min_seconds: 理想时长下界（超出即产生 dur_penalty）
    :param target_max_seconds: 理想时长上界
    :param weight_dense: 打分权重 —— 卖点密度
    :param weight_style: 打分权重 —— 主推时长
    :param weight_chat: 打分权重 —— 闲聊占比
    :param weight_dur: 时长偏离惩罚权重
    :param weight_repeat: 「上次选中的款」降权权重。**软信号** ——
        降权不排除（排除是 R5 的活）
    """

    quota: int = 5
    empty_ratio_threshold: float = 0.30
    chat_ratio_threshold: float = 0.50
    min_dense_seconds: float = 3.0
    min_final_duration: float = 20.0
    static_threshold: float = 2.0
    static_min_run_seconds: float = 5.0
    target_min_seconds: float = 25.0
    target_max_seconds: float = 60.0
    weight_dense: float = 0.5
    weight_style: float = 0.3
    weight_chat: float = 0.2
    weight_dur: float = 0.2
    weight_repeat: float = 0.3


@dataclass(frozen=True, slots=True)
class GroupingConfig:
    """**切组参数单一来源**（prompt-03-v2-wrapup 任务五 / T68 收尾）。

    配置落 ``config.toml [steps.grouping]``；recut_candidates / subcopy /
    scoring / trim15concat 都经 :func:`load_step_config` 的注入读同一份值，
    不再各自带一份默认值（三处不一致 = 组号错位 = 张冠李戴）。

    :param gap_seconds: 相邻话题单元归一组的最大间隔（秒）
    :param max_group_duration: 单组 unit 时长和上限 N（秒）—— 超时仅展示、
        不淘汰（prompt-03-v2-wrapup 任务一）
    :param min_selling_points: 孤组判据：卖点并集少于此数 ⇒ 孤组（硬淘汰）
    """

    gap_seconds: float = 50.0
    max_group_duration: float = 60.0
    min_selling_points: int = 3


@dataclass(frozen=True, slots=True)
class ScoreConfig:
    """环节 4（正式 step ``scoring``）：选片八维质量分（ADR-036 决策 3，第 1 轮校准）。

    ⚠️ **本段是「运行参数」的载体，不是词库** —— 词库在
    **STD-005 md 文档**（ADR-037 决策 1「配置方便人改，不方便代码」：
    运行参数 → config.toml；知识数据 → md）。

    **八维权重**（校准后：节奏 50% > 内容 40% > 时长 10%）：

    ================  ======  ==========================================
    维度                权重    满分线（校准值）
    ================  ======  ==========================================
    duration_fit        10%    30–60s = 10（**未改**）
    selling_density    15%    ≥12 个/分（原 ≥3）
    topic_entry        17%    <5s = 10（**未改**）
    unit_switch        10%    3–5 个/分（原 2–4）
    silence_ratio       8%    <3%（原 <8%）
    selling_richness   15%    ≥10（原 ≥6；3 处 = 5）
    strong_selling     15%    ≥60%（**未改**）
    topic_completeness 10%    2–4 单元（**未改**）
    ================  ======  ==========================================

    :param weight_*: 八维权重。**合计应为 1.0**（探针启动时校验）。
    :param selling_density_full: 卖点密度满分线（个/分）
    :param selling_density_low: 卖点密度「拖」区上限（个/分），低于此恒 2 分
    :param unit_switch_full_min: 单元切换满分区间下沿（个/分）
    :param unit_switch_full_max: 单元切换满分区间上沿（个/分）
    :param unit_switch_high: 单元切换「碎」区下限（个/分），高于此恒 4 分
    :param silence_full: 气口占比满分线（比例），低于此恒 10 分
    :param silence_low: 气口占比下限（比例），高于此恒 3 分
    :param richness_full: 卖点丰富度满分线（并集数）
    :param richness_base: 卖点丰富度线性段起点（并集数），此处 = 5 分
    :param richness_base_score: 线性段起点的分数
    :param strong_full: 强卖点占比满分线（比例）
    :param strong_low: 强卖点占比下限（比例），低于此恒 3 分
    :param duration_ideal_min: 时长适配理想区间下沿（秒）
    :param duration_ideal_max: 时长适配理想区间上沿（秒）
    :param duration_short: 短于 ideal_min 的时长得分
    :param duration_mid_min: 中段（20–30s）得分
    :param duration_long_decay: 超出 ideal_max 后每超 1 秒扣分
    :param duration_long_min: 扣分递减段下沿（秒）
    :param duration_long_max: 扣分递减段上沿（秒）
    :param duration_long_score_max: 递减段起点分
    :param duration_long_score_min: 递减段终点分
    :param duration_overlong_score: 超长段固定分
    :param style: **打分风格**（plan §6.6 A 方案，2026-12-19 定案）——
        ``original`` = 时长适配看「组时长」（现状，分段不改）；
        ``dense`` = 时长适配看「dense 精剪预估时长」（卖点锚定子句总时长，
        见 :func:`liveclip.dense_anchor.dense_estimated_seconds`）；**默认 ``dense``**
        （2027-01-01 用户裁决，065 包 E 后续；此前默认 ``original``）。
        与 ``[steps.trim15concat].style`` 同构（CLI ``--style`` > 这里 > 默认）
    :param dense_duration_floor: dense 时长适配地板（秒）—— 精剪预估低于它记 under_floor_score
      （默认 15s = 挑句层地板 ``_DENSE_MIN_OUT_SECONDS`` / 成片下限 B-2）
    :param dense_duration_under_floor_score: 低于地板的得分（默认 0）
    :param dense_duration_short_score: 地板–ideal_min 之间的「贴线」得分（默认 4）
    :param dense_duration_ideal_min: dense 时长适配理想区间下沿（秒，默认 18）
    :param dense_duration_ideal_max: dense 时长适配理想区间上沿（秒，默认 30）
    :param dense_duration_long_decay: 超出 ideal_max 后每超 1 秒扣分（默认 0.2）
    :param dense_duration_long_floor: 超长段得分下限（默认 3）
    :param entry_fast: 进题速度满分线（秒）
    :param entry_slow: 进题速度下限（秒），超过此恒 3 分
    :param entry_slow_score: 进题速度下限分数
    :param freshness_*: 同款发布间隔调权（ADR-036 决策 4）——
        「该不该发」**不混进质量分**。
    """

    weight_duration_fit: float = 0.10
    weight_selling_density: float = 0.15
    weight_topic_entry: float = 0.17
    weight_unit_switch: float = 0.10
    weight_silence_ratio: float = 0.08
    weight_selling_richness: float = 0.15
    weight_strong_selling: float = 0.15
    weight_topic_completeness: float = 0.10

    selling_density_full: float = 12.0
    selling_density_low: float = 1.0
    unit_switch_full_min: float = 3.0
    unit_switch_full_max: float = 5.0
    unit_switch_high: float = 6.0
    silence_full: float = 0.03
    silence_low: float = 0.30
    richness_full: float = 10.0
    richness_base: float = 3.0
    richness_base_score: float = 5.0
    strong_full: float = 0.60
    strong_low: float = 0.40

    duration_ideal_min: float = 30.0
    duration_ideal_max: float = 60.0
    duration_short: float = 4.0
    duration_mid_min: float = 7.0
    duration_long_decay: float = 0.2
    duration_long_min: float = 75.0
    duration_long_max: float = 90.0
    duration_long_score_max: float = 7.0
    duration_long_score_min: float = 3.0
    duration_overlong_score: float = 2.0

    # ── dense 风格（plan §6.6 A 方案）：时长适配看「dense 精剪预估时长」──
    # 默认风格 = dense（2027-01-01 用户裁决，065 包 E 后续）
    style: str = "dense"
    dense_duration_floor: float = 15.0
    dense_duration_under_floor_score: float = 0.0
    dense_duration_short_score: float = 4.0
    dense_duration_ideal_min: float = 18.0
    dense_duration_ideal_max: float = 30.0
    dense_duration_long_decay: float = 0.2
    dense_duration_long_floor: float = 3.0

    entry_fast: float = 5.0
    entry_slow: float = 20.0
    entry_slow_score: float = 3.0

    freshness_over_30_days: float = 1.0
    freshness_15_to_30_days: float = 0.95
    freshness_7_to_15_days: float = 0.90
    freshness_under_7_days: float = 0.80
    # ── 切组参数（由 [steps.grouping] 注入，单一来源 —— 任务五）──────
    group_gap_seconds: float = 50.0
    max_group_duration: float = 60.0
    min_selling_points: int = 3


@dataclass(frozen=True, slots=True)
class PackageConfig:
    """环节 3：包装与标题覆盖（ADR-012）。

    :param enable_quick_cut: 文字快剪。1 = 开（实测精简 19%）
    :param lang: 客户端语言（**不影响字幕语言**）
    :param template_material_id: 模板 ID。**默认空 = 随机**
        （用户 2026-12-08 定：锁未经比选的模板是伪确定性）
    :param wait_timeout: 等成片的超时秒数。超时返回 ``submitted``，**不重发**
    :param dry_run: 默认 True —— 只预检，不提交不扣费
    :param overlay: 标题覆盖矩形（**必须可配置** —— 随机模板下位置不同）
    :param min_final_duration_seconds: **成片时长下限（秒，2.1 B-2）** ——
        smartedit 成片实测时长低于此值判异常 **直接丢弃**（``dropped``）：
        不记账、不产出、不停批。⚠️ 与 prescreen P3（粗切段 15s）、
        preselect R6（卖点密集区间 20s）是**不同阶段**的判据，各自独立。
        2026-12-20 由 15s 改为 3s：只兜废片，卡在剪辑前（挑句层 15s，B-2）。
    """

    enable_quick_cut: int = 1
    lang: str = "zh-Hans"
    template_material_id: str = ""
    wait_timeout: float = 600.0
    dry_run: bool = True
    overlay: TitleOverlay = field(default_factory=TitleOverlay)
    min_final_duration_seconds: float = 3.0


@dataclass(frozen=True, slots=True)
class AccountConfig:
    """**账号配置实体**（ADR-048 决策 1）—— ``[accounts.<name>]`` 每账号一段。

    「账号 = 平台 × 地区」（品类固定 ⇒ 结构不含品类维度）。换账号 =
    加一段 ``[accounts.<新账号>]`` + 传 ``--account 新账号``，代码 / prompt 零改动。
    **默认值只在 dataclass 定义处** —— 段内字段省略即用默认。

    :param platform: 平台身份标识。2.1 只实现 ``tiktok``，其它值加载即报
        「平台 <x> 未实现」（分发点只在 :func:`load_account_config` 一处）
    :param hashtag_base: **账号级 hashtag 固定格**（ADR-017 回填）。
        固定格**本地拼，绝不经过 LLM**；**空元组 = 不拼固定格**（合法语义）
    :param location: **发布位置**（账号级）。空 = 不填位置（合法语义）
    :param location_expect: **位置候选的期望显示文本**。空 = 退回取第一条
    :param schedule_slots: **错峰定时的时间槽**（``HH:MM``），依次交替使用
    :param max_per_day: 每天最多排几条（账号级约束）
    :param glossary: 词库**路径指针**（唯一真源，不复制内容；ADR-046/048）。
        经 ``load_step_config`` 注入声明了 ``glossary_path`` 的步骤
    :param language: 3.0 多语言预留，2.1 不启用（只建字段不接消费）
    :param cdp_port: 该账号登录态所在 Chrome CDP 端口（默认 9222，仅快手商品
        反查源消费；每个 ``platform == "kuaishou"`` 账号段各用一个实例）
    """

    platform: str = "tiktok"
    hashtag_base: tuple[str, ...] = ()
    location: str = ""
    location_expect: str = ""
    schedule_slots: tuple[str, ...] = ("12:00", "20:00")
    max_per_day: int = 1
    glossary: str = "docs/standards/005-fabric-glossary.md"
    language: str = "zh"
    cdp_port: int = 9222


@dataclass(frozen=True, slots=True)
class SkuLayout:
    """商品编码（SKU）分段规则（ADR-063）—— ``config.toml`` 顶层 ``[sku]`` 段。

    聚水潭口径：完整 SKU = ``<款式编码>-<颜色/花型>-<尺码>``；款式编码 =
    ``<供应商>-<供应商款号>``（供应商款号不定长、可含 ``-`` 与 ``/``，均当款式编码
    字符，不拆不识别）。

    :param separator: 分段分隔符（默认 ``"-"``）
    :param trailing: **从右向左**的尾部段字段名：``trailing[i]`` = 从右边数
        第 ``i+1`` 段。``("size", "color")`` ⇒ 最右 = ``size``、次右 = ``color``，
        其余全部 = ``style_code``
    """

    separator: str = "-"
    trailing: tuple[str, ...] = ("size", "color")


@dataclass(frozen=True, slots=True)
class CopyConfig:
    """环节 2.6：文案生成（ADR-016）。

    :param language: 语言判定。``auto`` = 走判定链（smartedit lang →
        analysis._source → 转写文本 → 本项）；**显式值**则直接用。
        ⚠️ **没有兜底语言** —— 四级全落空即停该款（ADR-016 决策 3b）
    :param title_max_chars: 标题字符上限。**待 T20 实测平台上限后校准**
    :param hashtag_base: **账号级 hashtag 固定格**（ADR-017 回填）。
        固定格**本地拼**、LLM 只填「特有词」1 个 ⇒ 最终 hashtags =
        ``base + [特有词]``（特有词为空则只有 base）。**默认空** = 旧行为
    :param hashtag_extra_languages: 额外语言的话题标签。**默认空** ——
        如需英文 tag 提高搜索覆盖，届时填，不默认开
    :param model: 模型 ID。复用既有 MiniMax 客户端，**不新增依赖**
    :param max_retry: 输出不合规时的重试次数。只读操作允许重试（spec §3.4）
    :param reasoning_effort: 思考档位（``low`` / ``medium`` / ``high`` /
        ``xhigh`` / ``max``）。``""`` = **不传** = 服务端默认（max）。
        ⚠️ **降耗主杠杆**（RES-019 实测：MiniMax M4 的 low 档
        completion_tokens 269 vs max 档 363，约省 26%）
    """

    language: str = "auto"
    title_max_chars: int = 40
    hashtag_base: tuple[str, ...] = ()
    hashtag_extra_languages: tuple[str, ...] = ()
    model: str = "MiniMax-M4"
    max_retry: int = 1
    reasoning_effort: str = ""


@dataclass(frozen=True, slots=True)
class SubCopyConfig:
    """阶段 2 · 文字侧：子片段级文案生成（ADR-016 的 2.0 版 + ADR-027）。

    :param enabled: **特性开关**（Q-3）。关掉时步骤直接跳过，不改动任何文件
    :param language: 语言判定。``auto`` = 走判定链（smartedit lang →
        **转写文本本身** → 本项）。⚠️ **没有兜底语言** —— 全落空即停该场
        （ADR-016 决策 3b）
    :param smartedit_lang: ``smartedit`` 的 ``lang`` 参数（判定链第 1 级）。
        2.0 没有开拍 chat，默认空
    :param title_max_chars: 标题字符上限（同 1.0）
    :param hashtag_base: **账号级 hashtag 固定格**（ADR-017 回填）。
        固定格**本地拼**、LLM 只填「特有词」1 个 ⇒ 最终 hashtags =
        ``base + [特有词]``（特有词为空则只有 base）。**默认空** = 旧行为
    :param hashtag_extra_languages: 额外语言的话题标签。**默认空**
    :param model: 模型 ID。复用既有 MiniMax 客户端，**不新增依赖**。
        可换轻模型（降耗杠杆之一）
    :param max_tokens: 输出 token 上限。⚠️ **必须实测不截断的最小值** ——
        ADR-007 教训：拍低了 reasoning 撞上限、content 返回空。
        文案是结构化输出，不需要分析任务那 8000 的 reasoning 余量
    :param max_retry: 输出不合规时的重试次数。只读操作允许重试（spec §3.4）
    :param glossary_path: 术语表文档路径（STD-005）。``""`` = 用内置基线表。
        ⚠️ **注入目标**：正常由 ``load_step_config`` 从 ``[accounts.<active>].glossary``
        注入（账号级唯一真源，ADR-048 决策 6）；步骤段不再单独配。
    :param resume: **续跑开关**。True 时读已有 ``copy.json``，跳过已成功的
        子片段，只补缺的。⚠️ **不重做已成功的** —— 一次 LLM 调用是真金白银，
        限流后重跑全量等于重复付费
    :param rate_limit_backoff_seconds: 限流（HTTP 429）后的退避秒数。
        第 n 次重试等 ``n × 本值``。⚠️ **限流不是内容错误** ——
        立刻重试只会再吃一个 429（实测 RES-018）
    :param reasoning_effort: 思考档位（``low`` / ``medium`` / ``high`` /
        ``xhigh`` / ``max``）。``""`` = **不传** = 服务端默认（max）。
        ⚠️ **降耗主杠杆**（RES-019 实测：MiniMax M4 的 low 档
        completion_tokens 269 vs max 档 363，约省 26%）
    :param group_gap_seconds: **相邻卖点组的 gap 阈值**（秒）。gap ≤ 本值
        归一组，> 本值断开（**宁拆不并**）。
        ⚠️ **默认 50s**（prompt §17 定档）—— RES-022 曲线显示 30s 卡在新 gap
        分布中位附近（偏紧）⇒ 组被切碎（16→20 组、每条更碎）。
        ⚠️ **可配置**（prompt §10）—— 中间态口径，异常时回报 02 不自己拍板
    :param max_group_duration: **单条成片时长上限 N**（秒，unit 口径 =
        组内话题单元时长和，不是区间跨度）。
        ⚠️ **默认 60.0**（ADR-035 决策 8.2 定档，否决 45）——
        N=60 下本场 **0 个组超限**、成片 max 59.1s；N=45 则有 6 个话题单元
        本身 > 45s（最长 58.0s）⇒ 边界问题。
        ⚠️ **闸门作用在 dense 层**（决策 8.1）——加在子片段层会被单片段击穿
        （RES-027：N=60 仍有 9–17 组超限、最长 127.8s）。
        ⚠️ **可配置**（prompt §10）
    :param top_selling_points: 每组喂给 LLM 的**卖点个数**（Top-N）。
        prompt §12.3 / §9 L4 默认 3。⚠️ **可配置**（prompt §10）
    """

    enabled: bool = True
    resume: bool = True
    rate_limit_backoff_seconds: float = 60.0
    language: str = "auto"
    smartedit_lang: str = ""
    title_max_chars: int = 40
    hashtag_base: tuple[str, ...] = ()
    hashtag_extra_languages: tuple[str, ...] = ()
    model: str = "MiniMax-M4"
    max_tokens: int = 8000
    max_retry: int = 1
    reasoning_effort: str = ""
    glossary_path: str = ""
    group_gap_seconds: float = 50.0
    max_group_duration: float = 60.0
    min_selling_points: int = 3
    top_selling_points: int = 3


@dataclass(frozen=True, slots=True)
class OpeningCutConfig:
    """快手「违禁句硬剪」规则引擎 + 短片段口径（**ADR-062 决策 3**，瘦身后）。

    :param enabled: 特性开关（关掉时步骤跳过，不写任何产物）
    :param banned_words: **开价 / 营销敏感词表**（规则命中 ⇒ **该句整句硬剪**，
        产出违禁句区间；不再「最早命中后全剪」——ADR-062 决策 3 取代）。
        默认值只在本 dataclass 定义处 —— 这份是**初始词表**（prompt 指定的 4 个 +
        12-28 真实 ASR 里发现的明显开价词），完整清单由 02 后续补。
    :param min_video_seconds: **短片段口径阈值**（秒，ADR-058 决策 5）：
        讲解回放时长 < 本值 ⇒ 低价值信号，降级/淘汰并如实记录（**不设直接成片档**）
    :param min_keep_seconds: **违禁句硬剪后**剩余可用内容下限（秒）：低于本值 ⇒
        记「硬剪后无可用内容」，不出片（不猜）
    """

    enabled: bool = True
    banned_words: tuple[str, ...] = (
        # prompt 指定的 4 个
        "上车",
        "开价",
        "倒计时",
        "321",  # 归一后覆盖「3 2 1」/「3、2、1」
        "三二一",
        # 12-28 真实 ASR 里发现的明显开价词
        "改价",
        "小黄车",
        "一号链接",
        "秒杀",
    )
    min_video_seconds: float = 60.0
    min_keep_seconds: float = 5.0


@dataclass(frozen=True, slots=True)
class ProductResolveConfig:
    """快手商品反查配置（ADR-061 决策 5）。

    :param enabled: 特性开关
    :param accounts_config: 数据源来源配置（读其中 ``platform == "kuaishou"`` 的账号段 =
        数据源列表，谁先命中用谁；**加源 = 加一段配置**）
    """

    enabled: bool = True
    accounts_config: str = "config.toml"


@dataclass(frozen=True, slots=True)
class KuaishouSegmentConfig:
    """快手切段（按静音 gap，产 prescreen 同契约；**ADR-062 决策 2**）。

    :param enabled: 特性开关（关掉时步骤跳过，不写 prescreen.json）
    :param gap_seconds: **静音 gap 阈值**（秒）：ASR 相邻句之间静音 ≥ 本值 ⇒ 断段。
        默认 1.5s（初值，真跑后按粒度调参由 02 定）
    :param min_segment_seconds: 相邻两段都短于本值 ⇒ 合并（复用
        ``gap.segments_from_gaps`` 的假阳性缓解，防切出一堆碎片）
    """

    enabled: bool = True
    gap_seconds: float = 1.5
    min_segment_seconds: float = 30.0


@dataclass(frozen=True, slots=True)
class DenseMergeConfig:
    """快手 dense 合并：``dense_ranges`` 减违禁句区间（**ADR-062 决策 3**，规则优先）。

    :param enabled: 特性开关（关掉时步骤跳过，不写 dense_final.json）
    :param min_piece_seconds: 减违禁句后**保留碎片的下限**（秒）—— 短于此的碎片丢弃
        （避免毫秒残渣；被丢的碎片记进 trace 的 ``cut_away``，不静默丢）
    """

    enabled: bool = True
    min_piece_seconds: float = 0.5


@dataclass(frozen=True, slots=True)
class TrimConfig:
    """剪辑侧：**话题单元 × 硬切拼接 + 静音去气口**（ADR-035 成片形态）。

    ⚠️ **参数全部在这里，不硬编码在代码里**（prompt §23.2）——
    改「剪多长停顿」「压到多短」等于改成片观感 ⇒ 属业务判据（STD-002），
    必须人审后改配置。

    :param enabled: **特性开关**（Q-3）
    :param noise_db: ``silencedetect`` 噪声阈值（dB）。**越大越敏感**
        （-25dB 检出的停顿比 -30dB 长）
    :param min_silence_dur: ``silencedetect`` 自身判定的最短静音时长（秒）
    :param cut_threshold: **超过**这个长度的静音才剪（秒）
    :param keep: 剪完后保留多长（秒）—— 保留静音**尾部**这一段
    :param only_sentence_gaps: True 时**只剪 ASR 句间**的静音。
        ⚠️ **默认 False** —— ASR 句是**语义块**（实测 5–16s）不是声学边界，
        「句间长停顿」几乎为 0 ⇒ 严格按句间剪等于**几乎不剪**。
        而 >0.5s 的静音（无论在不在 ASR 语义块内部）**恰恰是真气口**
        （``silencedetect`` 已保证低于 ``noise_db``）⇒ 默认按**静音长度**判。
    :param snap_tolerance: 句边界比较容差（秒）—— **必须有 ≥0.05**。
        ASR 句边界带小数（``581.37``）而 dense 区间是整数（``581.4``），
        不带容差会把「句间」误判成「句内」⇒ **吞掉下一话题单元的引入语**。
    :param min_duration_seconds: **最短话题单元时长**（秒）—— 短于此的单元丢弃。
        ⚠️ 业务判据（多短的单元算废）⇒ 人审
    :param reencode: True = 重编码（切点精确）
    :param preset: ffmpeg 编码预设
    :param crf: ffmpeg 质量参数
    """

    enabled: bool = True
    noise_db: float = -25.0
    min_silence_dur: float = 0.3
    cut_threshold: float = 0.5
    keep: float = 0.15
    only_sentence_gaps: bool = False
    snap_tolerance: float = 0.05
    min_duration_seconds: float = 3.0
    reencode: bool = True
    preset: str = "veryfast"
    crf: int = 20


@dataclass(frozen=True, slots=True)
class Trim15ConcatConfig:
    """阶段 2 · 形态侧：**组内 Top3 卖点 × 15s 精剪 + concat**（ADR-028 转正）。

    ⚠️ **这是「组素材 → 精剪成片」这一步** —— 输入是
    ``data/work/<unit_id>/recut/group<NN>_素材.mp4``（recut_candidates 的产出），
    输出是 ``data/work/<unit_id>/recut/trimmed/group<NN>_精剪.mp4``。

    :param enabled: **特性开关**（Q-3）。关掉时步骤直接跳过。
    :param window_seconds: 单个卖点的**精剪窗口长度**（秒）。
        ADR-028 决策 1 = **15s**（Top3 × 15s 拼接成 ~45s）。
    :param max_seconds: 吸附句边界后的**软上限**（秒）—— 超出的部分从尾部砍。
        ⚠️ **不硬砍到 15s** —— 吸附是为了不切断话，宁可略长。
    :param top_selling_points: 每组取**几个**卖点做精剪（Top-N）。
        ⚠️ **与 ``subcopy`` 的 Top-N 同口径**（都是 3）—— 文案覆盖的卖点
        与成片聚焦的卖点**必须一致**，否则文案说的东西不在成片里。
    :param group_gap_seconds: 切组的 gap 阈值（秒）。⚠️ **必须与
        ``subcopy`` / ``recut_candidates`` 完全一致** —— 切组口径不同 ⇒
        组号错位 ⇒ 精剪到别的组的区间。
    :param max_group_duration: 单条成片时长上限 N（秒，unit 口径）。
        ⚠️ **同样必须与 subcopy / recut_candidates 一致**（同上）。
    :param preset: ffmpeg 编码预设
    :param crf: ffmpeg 质量参数
    :param reencode: True = 重编码（GOP 对齐可靠，RES-023 §2.3 实测必须）
    :param style: **剪辑风格**（ADR-048 修订 2026-12-18）—— ``dense`` =
        卖点锚定子句精剪 + 硬切快接（**默认**，2027-01-01 用户裁决）；``original`` =
        Top3×15s 滑窗。⚠️ 属**本次需求级**
        （和 ``mode`` 同构），不是账号策略 ⇒ 放步骤配置不放 ``[accounts.*]``。
        只支持这两档，非法值在消费处硬报错。
    :param dense_min_out_seconds: **dense 精剪最终成片下限**（秒，默认 10.0）——
        子句拼接总时长 < 此值则跳过不出片（不送开拍）。⚠️ 与
        ``[steps.package].min_final_duration_seconds``（package 兜底 3s）是**两层**，不要混。
        2026-12-21 从写死 15s 改为可配（收口：15s 把 11.99/14.40/14.62s 的精剪全跳了）。
    """

    enabled: bool = True
    window_seconds: float = 15.0
    max_seconds: float = 30.0
    top_selling_points: int = 3
    group_gap_seconds: float = 50.0
    max_group_duration: float = 60.0
    min_selling_points: int = 3
    preset: str = "veryfast"
    crf: int = 20
    reencode: bool = True
    # 默认风格 = dense（2027-01-01 用户裁决，065 包 E 后续）
    style: str = "dense"
    dense_min_out_seconds: float = 10.0


@dataclass(frozen=True, slots=True)
class UploadConfig:
    """环节 5：上传准备（ADR-015）—— **只放纯技术参数**。

    ⚠️ **账号级策略已迁出**（ADR-048）：目标账号 / 位置 / 错峰槽位 / 每天上限
    全部在 ``[accounts.<name>]``（见 :class:`AccountConfig`），本类不再有
    ``account`` / ``location`` / ``location_expect`` / ``schedule_slots`` /
    ``max_per_day``。

    :param cover_seconds: 封面卡时长（秒）。**替换**原片前 N 秒，
        不是追加（ADR-014）。2026-12-30 起默认 1.0（原 0.5）。
        ⚠️ 2026-12-31 起 upload_prepare 的封面头改用 ``liveclip.freeze.freeze_frame_head``
        （定帧秒数见 ``freeze.FREEZE_SECONDS``）⇒ 本项**不再被读取**，保留仅兼容旧配置
    :param cover_image_suffix: 封面图文件名后缀约定
    :param allow_reupload: **用户明确选择重发**的显式开关。
        默认 False —— 默认行为仍是不上传（spec §3.5）
    :param duration_tolerance: 时长校验容差（秒）。⚠️ 与 ``burn.burn_cover`` 默认
        值 0.05 一致 —— 烧帧补封面帧后成片可比原片多报（30fps 一帧 33.3ms；
        0.5s=15 帧时实测 ~0.019s），0.01 比一帧还紧 ⇒ 真片必被拒（2026-12-21 g08
        实测差 0.014s）
    :param mode: **发布 mode**（ADR-042 决策 2）—— ``recheck``（默认，停点发布前）
        / ``auto``（AI 点发布，**必须人显式授权**）。⚠️ **auto 不是默认** ——
        批量自动发布只在人明确要时才开。⚠️ **运行模式，不是账号策略** ⇒ 留本处。
    """

    cover_seconds: float = 1.0
    cover_image_suffix: str = ".cover.jpg"
    allow_reupload: bool = False
    duration_tolerance: float = 0.05
    mode: str = "recheck"


@dataclass(frozen=True, slots=True)
class CutConfig:
    """环节 3：切片落盘。

    :param reencode: True = 重编码（切点精确，兼容任意输入）；False = 流复制（快，但切点受关键帧限制）
    :param preset: x264 preset
    :param crf: x264 质量。越小越清晰、文件越大
    :param audio_codec: 音频编码
    """

    reencode: bool = True
    preset: str = "veryfast"
    crf: int = 20
    audio_codec: str = "aac"


@dataclass(frozen=True, slots=True)
class LedgerConfig:
    """序 6：款账本与重复款提醒（spec §3.7）。

    :param min_clip_count: 累计出片数提醒阈值。同款 ≥ 此值 → 提醒
    :param min_gap_days: 时间间隔强提醒阈值（天）。**None = 不启用** ——
        首跑无基线，只记录间隔天数分布，第二场起启用（台账 T18）
    """

    min_clip_count: int = 3
    min_gap_days: float | None = None


@dataclass(frozen=True, slots=True)
class GalleryConfig:
    """序 4：款图库同步（飞书只读，ADR-007 决策 4）。

    :param base_id: 飞书 Base ID（留空则读环境变量 ``FEISHU_BASE_ID``）
    :param table_id: 飞书表 ID（留空则读环境变量 ``FEISHU_TABLE_ID``）
    :param page_size: 每页条数
    :param download_images: 是否下载主图。False = 只拉清单不下图（省时间）
    """

    base_id: str = ""
    table_id: str = ""
    page_size: int = 100
    download_images: bool = True


@dataclass(frozen=True, slots=True)
class CoverConfig:
    """封面生成的参数（ADR-040 封面整体方案）。

    :param model: **钩子文案生成**的模型 ID。默认 **Flash**
        （``MiniMax-M3.1-Flash``）—— 钩子是结构化输出（JSON），不需要旗舰推理；
        且封面是高频环节，用 Flash 边际成本≈0（RES-021 已实证 Flash+low 质量够用）。
        ⚠️ **不碰视觉 M4** —— M4 仍只用于视觉匹配（match 档）。
    :param max_tokens: 钩子生成的输出上限
    :param reasoning_effort: 思考档位。默认 ``low``
    :param gallery_dir: 款图库目录（**商品图参考**的查找位置，ADR-040 决策 2）
    :param vision_model: **视觉识别**模型（双图 M4 调用）。与钩子文案分开 ——
        钩子是 Flash（结构化输出够用），视觉识别要旗舰推理。
    :param vision_max_tokens: 视觉识别输出上限。**必须 ≥8000** ——
        实测 2000 时 reasoning token 撞上限、content 返回空（ADR-007 代价表）
    :param vision_reasoning_effort: 视觉识别思考档位
    :param torso_frame_count: 定位人台帧时抽几帧候选
    :param torso_cell_px: 人台帧网格单格边长（px）
    """

    model: str = "MiniMax-M3.1-Flash"
    max_tokens: int = 4000
    reasoning_effort: str = "low"
    gallery_dir: str = "data/cache/feishu_img"
    vision_model: str = "MiniMax-M4"
    vision_max_tokens: int = 8000
    vision_reasoning_effort: str = "low"
    torso_frame_count: int = 6
    torso_cell_px: int = 300


@dataclass(frozen=True, slots=True)
class MatchConfig:
    """环节 2 后处理：LLM 款匹配（ADR-007）+ 视觉一次调用（ADR-038）。

    :param mode: ``manual`` / ``llm`` / ``embedding``。运行时可改（ADR-038 决策 6）。
        - ``manual``（**兜底档**，ADR-044 决策 3 supersede 后不再是默认）：款号由
          **对话层交互标注**取得（段1 出待标注清单，段2 用 ``--apply-labels`` 回填），
          **零 LLM** —— 匹配失败 / 需人复核时用
        - ``llm``（**生产默认档**，2026-12-16 D-2 定）：LLM 识别款号 + 画面语义
          （决策 1~5 全保留）；无「款号标注」关口
        - ``embedding``：未来兜底路线，未实现
        - ⚠️ **``off`` 已取消**（ADR-038 决策 6）—— 款号在当前流程必填
          （同款去重 / 选片新鲜度调权 / 发布回填账本三处依赖），
          「款号为空」是非法状态；``off`` 的「不烧 LLM」已被 ``manual`` 接管
    :param max_tokens: **必须 ≥8000** —— 实测 3000 时 reasoning token 撞上限、
        推理被截断、content 返回空（ADR-007 代价表）
    :param frames_per_call: **已停用**（ADR-038 取代 ADR-009 决策 1/3）——
        帧选择改 LLM 自选，不再有「一次喂几帧」的物理量预筛。
        **保留字段只为兼容既有 config.toml**（删掉会让旧配置文件报未知字段）
    :param candidates_per_page: 候选拼图每页几格。**默认 16** ——
        48 格/页时拼图缩放后每格只剩 ~196px，门襟扣型看不清，
        证据链对不上账（RES-036 §4 实测：42 组两次 full 调用一次误匹配、
        一次判无匹配）。**分辨率优先于页数**（推翻了 ADR-007 决策 5 的 48 格/页）
    :param candidate_cell_px: 候选拼图单格边长（px）。默认 460
    :param top_n: 一次匹配多少个组（默认 10）—— 留缓冲给「同款去重 + 7 天发过款过滤」
    :param recent_publish_days: 发过款硬过滤窗口（天，默认 7）——
        ``upload.json`` 账本里 7 天内「已发过 / 预约中」的款号在 match 侧直接淘汰
        （2026-12-20 用户定，发布历史新鲜度从 scoring 调权移到 match 硬过滤）
    :param keep_top_n: 过滤 + 同款去重后最终保留的出片组上限（默认 5，2026-12-20 用户定）——
        按 ``final_score`` 降序截断，超出进 ``dedup.dropped``。**5 就是上限**：
        跑出来太少大概率是直播质量 / 词库 / 代码 bug，不应放宽去掩盖
    :param frame_interval: 抽帧间隔（秒）。**1.0 = 全片密集抽帧**（ADR-038 决策 2）
    :param retry_frame_interval: **已废弃**（ADR-038 决策 6）——「无匹配」时的加密抽帧间隔（秒）。
        保留仅为兼容既有 config.toml（删字段会让旧配置报未知字段）
    :param retry_on_no_match: **已废弃**（ADR-038 决策 6）—— 无匹配时是否加密重跑。
        **llm 档失败直接交人工，不再自动重跑**（重跑还是 LLM 猜，且多烧一次 M4）。
        保留字段仅为兼容既有 config.toml
    :param reasoning_effort: 思考档位。默认 ``low`` —— 降耗主杠杆
    :param model: 模型 ID
    :param endpoint: 兼容 OpenAI 的 chat completions 端点
    """

    mode: str = "llm"
    max_tokens: int = 8000
    frames_per_call: int = 6  # 已停用（ADR-038），仅保留兼容
    candidates_per_page: int = 16
    candidate_cell_px: int = 460
    top_n: int = 10
    recent_publish_days: int = 7
    keep_top_n: int = 5
    frame_interval: float = 1.0
    retry_frame_interval: float = 0.5
    retry_on_no_match: bool = False  # 已废弃（ADR-038 决策 6）
    reasoning_effort: str = "low"
    model: str = "MiniMax-M4"
    endpoint: str = "https://api.minimaxi.com/v1/chat/completions"


@dataclass(frozen=True, slots=True)
class GateConfig:
    """AI 质检 role ——「上传点发布」条件关口的放行判据（默认值必须配置化）。

    ⚠️ **放行条件定义权在人（红线 5）** —— 判据默认值 = 用户 2026-12-16 拍板
    「机械全过 + verdict=✅自动放行」，用户可改 ``config.toml [steps.gate]``，
    代码不硬编码。

    :param pass_verdict: 主观层通过档（质检清单 verdict 必须等于它才自动放行）
    :param forbid_verdicts: 机械层硬淘汰档（命中任一 ⇒ 停关口交人）
    :param require_sku: 机械层：款号非空（match ``confirmed`` 且有 sku、非 no_match）
    :param require_cover: 机械层：封面产物存在（``_packaged/<key>.cover.jpg``）
    :param require_checklist: 机械层：质检清单能找到该组成片条目（缺清单不自动放行）
    """

    pass_verdict: str = "✅ 自动放行"
    forbid_verdicts: tuple[str, ...] = ("❌ 故障", "❌ 孤组")
    require_sku: bool = True
    require_cover: bool = True
    require_checklist: bool = True


_T = TypeVar("_T")


def _coerce(raw: Any, target_type: Any, path: str) -> Any:
    """把 TOML 值转成 dataclass 字段声明的类型。"""
    if target_type is float:
        # TOML 里 5 是 int，转 float 不该报错
        return float(raw)
    if target_type is int:
        if isinstance(raw, bool):
            raise ConfigError(f"{path} 应为整数，得到布尔值")
        return int(raw)
    if target_type is bool:
        return bool(raw)
    if target_type is str:
        return str(raw)
    return raw


def _build(cls: type[_T], raw: dict[str, Any], prefix: str) -> _T:
    """按 dataclass 字段声明构造实例，未知字段报错（防拼写错误静默失效）。

    **类型解析用 ``get_type_hints``**：本文件开了 ``from __future__ import annotations``，
    此时 ``dataclasses.fields()`` 返回的 ``field.type`` 是**字符串**而不是类型对象，
    直接拿它做 ``is float`` 判断会全部失配 —— 静默跳过了类型转换与嵌套 dataclass 构建。
    """
    known = {f.name: f for f in fields(cls)}  # type: ignore[arg-type]
    hints = get_type_hints(cls)
    unknown = set(raw) - set(known)
    if unknown:
        raise ConfigError(
            f"{prefix} 含未知字段：{', '.join(sorted(unknown))}；"
            f"可用字段：{', '.join(sorted(known))}"
        )

    kwargs: dict[str, Any] = {}
    for name, f in known.items():
        if name not in raw:
            continue  # 省略即用默认值（默认值只在 dataclass 定义处）
        value = raw[name]
        target = hints.get(name, f.type)
        if is_dataclass(target) and isinstance(value, dict):
            kwargs[name] = _build(target, value, f"{prefix}.{name}")  # type: ignore[arg-type]
        elif get_origin(target) is tuple:
            kwargs[name] = tuple(str(v) for v in value)
        else:
            kwargs[name] = _coerce(value, target, f"{prefix}.{name}")
    return cls(**kwargs)


def load_config(path: Path) -> dict[str, Any]:
    """读取整个 ``config.toml``。

    :raises ConfigError: 文件不存在或 TOML 语法错误
    """
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"配置文件 TOML 语法错误 ({path}): {exc}") from exc


def load_default_account(path: Path) -> str:
    """读 ``config.toml`` 顶层 ``default_account``（ADR-048 决策 3 缺省指针）。

    CLI 不传 ``--account`` 时用它兜底。

    :raises ConfigError: 未配置 default_account（不静默用空账号）或类型非法
    """
    payload = load_config(path)
    raw = payload.get("default_account")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise ConfigError(
            "未配置 default_account —— 必须在 config.toml 顶层指定默认账号，或 CLI 传 --account"
        )
    if not isinstance(raw, str):
        raise ConfigError(
            f"config.toml 的 default_account 必须是字符串，实际是 {type(raw).__name__}"
        )
    return raw


#: 已实现的平台白名单（平台分发点只此一处，ADR-048 决策 7；3.0 加 kuaishou）
_SUPPORTED_PLATFORMS: tuple[str, ...] = ("tiktok", "kuaishou")


def load_account_config(path: Path, name: str) -> AccountConfig:
    """读 ``config.toml`` 的 ``[accounts.<name>]`` 段（ADR-048 决策 1/3/7）。

    ⚠️ **缺段硬报错，绝不静默回退到别的账号** —— 「不静默用错账号」的第一道机制。
    ⚠️ **platform 分发点只此一处**：非 ``tiktok`` ⇒ 「平台 <x> 未实现」。

    :param path: ``config.toml`` 路径
    :param name: 账号名（``[accounts.<name>]`` 的 key，也是幂等键的一半）
    :raises ConfigError: 缺段 / 段类型非法 / 字段非法 / 平台未实现
    """
    payload = load_config(path)
    accounts = payload.get("accounts")
    if not isinstance(accounts, dict) or name not in accounts:
        raise ConfigError(f"未配置账号 {name}")
    raw = accounts[name]
    if not isinstance(raw, dict):
        raise ConfigError(f"config.toml 的 [accounts.{name}] 必须是表，实际是 {type(raw).__name__}")
    cfg = _build(AccountConfig, raw, f"accounts.{name}")
    if cfg.platform not in _SUPPORTED_PLATFORMS:
        raise ConfigError(f"平台 {cfg.platform} 未实现（3.0 支持 tiktok / kuaishou）")
    return cfg


def load_sku_layout(path: Path) -> SkuLayout:
    """读 config.toml 顶层 ``[sku]`` 段 → :class:`SkuLayout`。

    缺段 / 字段省略 ⇒ 用默认值（不报错）；段类型非法 / 含未知字段 ⇒ ``ConfigError``。
    """
    payload = load_config(path)
    raw = payload.get("sku", {})
    if not isinstance(raw, dict):
        raise ConfigError(f"config.toml 的 [sku] 必须是表，实际是 {type(raw).__name__}")
    return _build(SkuLayout, raw, "sku")


def load_step_config(
    path: Path,
    step_name: str,
    config_cls: type[_T],
    account: str | None = None,
) -> _T:
    """从 ``config.toml`` 的 ``[steps.<step_name>]`` 段构造配置对象。

    段不存在则全部用默认值（不是错误 —— 配置只需写要改的）。

    :param account: 账号名（``[accounts.<name>]`` 的 key）。``None`` ⇒ 用
        ``default_account`` 指向的账号段。仅用于把账号级字段注入步骤配置。
    :raises ConfigError: 段存在但字段非法 / 需要账号注入但账号缺配
    """
    payload = load_config(path)
    steps = payload.get("steps", {})
    if not isinstance(steps, dict):
        raise ConfigError(f"config.toml 的 [steps] 必须是表，实际是 {type(steps).__name__}")
    raw = steps.get(step_name, {})
    if not isinstance(raw, dict):
        raise ConfigError(
            f"config.toml 的 [steps.{step_name}] 必须是表，实际是 {type(raw).__name__}"
        )
    # ⚠️ **账号级字段注入**（ADR-048 决策 6）：hashtag 固定格 + 词库路径
    # 的唯一真源是 `[accounts.<active>]`（active = 显式 account 或 default_account）。
    # - ``hashtag_base`` 注入给声明了该字段的 config_cls（copy/subcopy）
    # - ``glossary_path`` 注入给声明了该字段的 config_cls（asr/subcopy）
    # ⚠️ **步骤段显式写了就以步骤段为准**（便于单步临时覆盖）。
    names = {f.name for f in fields(config_cls)}  # type: ignore[arg-type]
    has_base_field = "hashtag_base" in names
    has_glossary_field = "glossary_path" in names
    need_base = has_base_field and "hashtag_base" not in raw
    need_glossary = has_glossary_field and "glossary_path" not in raw
    if need_base or need_glossary:
        active = account if account is not None else load_default_account(path)
        acct = load_account_config(path, active)
        if need_base:
            raw = {**raw, "hashtag_base": acct.hashtag_base}
        if need_glossary:
            raw = {**raw, "glossary_path": acct.glossary}
    # ⚠️ **切组参数单一来源 = [steps.grouping]**（任务五 / T68）——
    # 只注入 config_cls 声明了的字段，且**步骤段显式写过则以步骤段为准**
    # （便于单步临时覆盖；config.toml 已删掉各步骤段里的重复值）。
    grouping = steps.get("grouping")
    if step_name != "grouping" and isinstance(grouping, dict):
        grouping_fields = {
            "group_gap_seconds": "gap_seconds",
            "max_group_duration": "max_group_duration",
            "min_selling_points": "min_selling_points",
        }
        for field_name, grouping_key in grouping_fields.items():
            if field_name in names and field_name not in raw and grouping_key in grouping:
                raw = {**raw, field_name: grouping[grouping_key]}
    return _build(config_cls, raw, f"steps.{step_name}")
