"""封面烧首帧（ADR-014）。

**产物** = 「封面卡 N 秒」+「原片 N 秒之后」的拼接。滤镜链与编码参数来自
[RES-006](../../docs/research/006-cover-generation-routes.md) §2.4 的实测。

**为什么要烧而不是用平台封面字段**：一次烧帧同时解决两个位置 ——
平台默认封面取第 0 帧 ⇒ 缩略图是封面卡；自动播放开头也是封面卡 ⇒
开头不是台标画面。走平台封面字段只解决第一个位置（ADR-014 决策 1）。

**三条不可让步的性质**：

1. **原片永不覆盖**（ADR-014 决策 2）—— 重烧需要原片；且**原片 hash 是上传
   幂等身份**（ADR-015 决策 5），覆盖即不可逆。
2. **保持 HEVC**：``libx265`` + ``-tag:v hvc1``，不转 H.264（RES-006 §2.4 实测）。
3. **时长不变**：封面卡是**替换**原片前 N 秒，不是追加 ⇒ 成品时长 = 原片时长。

⚠️ **「替换」不是「叠加」**：滤镜链用 ``trim`` + ``concat``，前 N 秒被封面卡
顶掉。原片 N 秒之后的内容、音频、时长均不变。

纯计算 + IO 模块：不含落盘策略决策，落盘由调用方决定。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from liveclip.core.ffmpeg import FfmpegError, run_ffmpeg

__all__ = [
    "BurnError",
    "BurnResult",
    "build_cover_burn_args",
    "burn_cover",
    "verify_burn",
]


class BurnError(RuntimeError):
    """封面烧帧失败。"""


@dataclass(frozen=True, slots=True)
class BurnResult:
    """一次烧帧的结果。

    :param output_path: 产物路径
    :param duration_before: 原片时长（秒）
    :param duration_after: 产物时长（秒）
    :param duration_delta: 时长差（秒）—— 应为 0（替换不追加）
    :param video_codec: 产物视频编码（应仍为 ``hevc``）
    :param audio_codec: 产物音频编码（应与原片一致 = 未重编码）
    """

    output_path: Path
    duration_before: float
    duration_after: float
    duration_delta: float
    video_codec: str
    audio_codec: str

    def to_dict(self) -> dict[str, object]:
        return {
            "output_path": str(self.output_path),
            "duration_before": round(self.duration_before, 3),
            "duration_after": round(self.duration_after, 3),
            "duration_delta": round(self.duration_delta, 3),
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
        }


def build_cover_burn_args(
    raw: Path,
    cover: Path,
    out: Path,
    *,
    seconds: float = 1.0,
    width: int = 1080,
    height: int = 1920,
    fps: int = 30,
    preset: str = "medium",
    crf: int = 20,
) -> list[str]:
    """生成 ffmpeg 参数（滤镜链照 RES-006 §2.4 实测，**不重写**）。

    滤镜链：

    ```
    [1:v]scale=1080:1920:flags=lanczos,fps=30,format=yuv420p[cv];
    [cv]trim=duration=1.0,setpts=PTS-STARTPTS[cover];
    [0:v]trim=start=1.0,setpts=PTS-STARTPTS[rest];
    [cover][rest]concat=n=2:v=1:a=0[v]
    ```

    ⚠️ 封面图是**静态图**，靠 ``-loop 1``（输入选项）+ ``fps=30`` 变成 1.0s（30 帧）的视频片段。
    ⚠️ ``concat`` 只接视频（``a=0``）⇒ 音频从原片整条 ``-c:a copy`` 保留 ⇒
    **前 1.0s 画面是封面卡、听到的是原片开头的声音**（ADR-014 代价表：
    封面卡时长内多为「呃 / 大家好」类起手话，V1 接受）。
    """
    return [
        "-i",
        str(raw),
        # ⚠️ **封面静态图必须 ``-loop 1``**（B-3 / ADR-050 决策 4）：不加时单帧 jpg
        # 只输出 1 帧，``fps=30`` 也只拿到 1 帧 ⇒ ``trim=duration=1.0`` 只得 33ms
        # 封面卡，成片视频比音频短 448ms（音画错位）。``-loop 1`` 是 image2
        # demuxer 输入选项，必须紧贴放在封面 ``-i`` 之前（只对它生效）。
        "-loop",
        "1",
        "-i",
        str(cover),
        "-filter_complex",
        (
            # ⚠️ **setsar=1 必须加** —— concat 同时要求尺寸与 SAR 一致；实测
            # 新 smartedit 原片（异常 SAR/0:1）与封面图 scale 后 SAR 512:513
            # 不一致会报 `SAR 0:1 do not match ... SAR 512:513`（2026-12-15
            # 任务七 @2305.400 实踩）。两侧统一置 1:1。
            f"[1:v]scale={width}:{height}:flags=lanczos,fps={fps},format=yuv420p,setsar=1[cv];"
            f"[cv]trim=duration={seconds},setpts=PTS-STARTPTS[cover];"
            # ⚠️ **原片也必须 scale** —— concat 要求两侧尺寸一致。
            # 实测 smartedit 成片是 1080×**2160**（不是 1920），
            # 不 scale 会报 `Input link in0:v0 parameters (size 1080x2160)
            # do not match the corresponding output link (1080x1920)`。
            f"[0:v]scale={width}:{height}:flags=lanczos,fps={fps},format=yuv420p,setsar=1[restv];"
            f"[restv]trim=start={seconds},setpts=PTS-STARTPTS[rest];"
            "[cover][rest]concat=n=2:v=1:a=0[v]"
        ),
        "-map",
        "[v]",
        "-map",
        "0:a",
        "-c:v",
        "libx265",
        "-preset",
        preset,
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-tag:v",
        "hvc1",
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        "-y",
        str(out),
    ]


def burn_cover(
    raw: Path,
    cover: Path,
    out: Path,
    *,
    seconds: float = 1.0,
    # ⚠️ B-3 实测（2026-12-18，当时封面卡 0.5s=15 帧）：封面补帧（`-loop 1`）后成片视频
    # 帧数多出封面帧数，30fps 帧网格下探测时长会比原片多报 ~19ms（15 帧时
    # duration_delta = +0.019s）。原容差 0.01s 比 30fps 一帧（33.3ms）还紧 ⇒ 真片必被拒。
    # 放到 0.05s（≈1.5 帧），仍能拦住「时长明显变化」（漏封面/截错时长）。
    # 2026-12-30 封面卡 0.5s → 1.0s（30 帧）。
    tolerance: float = 0.05,
    **kwargs: object,
) -> Path:
    """把封面烧进视频首帧。

    ⚠️ **``raw`` 只读，绝不覆盖**（ADR-014 决策 2）。``out`` 可以是同目录
    ``<key>.mp4`` —— 那是**待发布产物**，允许重烧覆盖。

    :param raw: 开拍原片（``_packaged/_raw/`` 里的文件）
    :param cover: 封面图
    :param out: 输出路径（待发布产物）
    :param seconds: 封面卡时长（秒）。**替换**原片前 N 秒
    :param tolerance: 时长校验容差（秒）
    :raises BurnError: 输入缺失 / ffmpeg 失败 / 产物校验不通过
    """
    if not raw.exists():
        raise BurnError(f"原片不存在：{raw}")
    if not cover.exists():
        raise BurnError(f"封面图不存在：{cover}")
    if out.exists() and out.resolve() == raw.resolve():
        raise BurnError(f"拒绝覆盖原片：{raw} —— 原片 hash 是上传幂等身份（ADR-015 决策 5）")
    if seconds <= 0:
        raise BurnError(f"封面卡时长必须为正：{seconds}")

    out.parent.mkdir(parents=True, exist_ok=True)
    args = build_cover_burn_args(raw, cover, out, seconds=seconds, **kwargs)  # type: ignore[arg-type]

    try:
        run_ffmpeg(args, timeout=3600.0)
    except FfmpegError as exc:
        raise BurnError(f"封面烧帧失败：{exc}") from exc

    if not out.exists():
        raise BurnError(f"封面烧帧未产出文件：{out}")

    result = verify_burn(raw, out)
    if abs(result.duration_delta) > tolerance:
        raise BurnError(
            f"产物时长与原片差 {result.duration_delta:.3f}s（容差 {tolerance}s）—— "
            f"原片 {result.duration_before:.3f}s / 产物 {result.duration_after:.3f}s"
        )
    return out


def verify_burn(
    raw: Path,
    out: Path,
) -> BurnResult:
    """校验烧帧产物（时长 / 编码）。

    三条判据（ADR-014 验证方式 1）：

    1. **时长 = 原片**（± 容差，由调用方判）—— 封面卡是替换不是追加
    2. **编码仍 HEVC** —— 没转 H.264
    3. **音频流未重编码** —— 编码名与原片一致

    ⚠️ 本函数**只探测不判定** —— 容差由调用方决定（``burn_cover`` 传
    ``tolerance`` 判失败）。拆开是因为「探测」与「判定」是两件事：
    报告要拿到原始数值供人核对。

    :raises BurnError: 探测失败
    """
    from liveclip.core.probe import ProbeError, probe

    try:
        before = probe(raw)
        after = probe(out)
    except ProbeError as exc:
        raise BurnError(f"媒体探测失败：{exc}") from exc

    return BurnResult(
        output_path=out,
        duration_before=before.duration_seconds,
        duration_after=after.duration_seconds,
        duration_delta=after.duration_seconds - before.duration_seconds,
        video_codec=after.video_codec,
        audio_codec=after.audio_codec,
    )
