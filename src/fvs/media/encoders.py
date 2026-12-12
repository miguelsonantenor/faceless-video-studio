"""Video encoders for renders, and the output format they write (RND-6).

The output keeps the clips' own video properties: HEVC clips give an HEVC video, HDR clips
(HLG or PQ, 10-bit, BT.2020) give a 10-bit HDR video with the same colour tags, anything
else is H.264, 8-bit. Every encoder runs at constant, visually lossless quality with no
bitrate target (a clip's own bitrate is too low for a re-encode: it loses detail).

``performance.device`` in Settings picks ``gpu`` (the default) or ``cpu``. On ``gpu`` the
first hardware encoder that passes a short test encode is used, in the order NVIDIA,
Intel, AMD, Apple. A render whose GPU encode fails is made again once on the CPU.
Filters (scaling, captions, mixing) run on the CPU either way; the GPU does the encode.
"""

from __future__ import annotations

import functools
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction

from fvs.analyze.probe import Probe
from fvs.errors import FvsError
from fvs.media.tools import run_tool

CPU_ENCODERS = {"h264": "libx264", "hevc": "libx265"}
CPU_ENCODER = CPU_ENCODERS["h264"]
GPU_ORDER = {
    "h264": ("h264_nvenc", "h264_qsv", "h264_amf", "h264_videotoolbox"),
    "hevc": ("hevc_nvenc", "hevc_qsv", "hevc_amf", "hevc_videotoolbox"),
}
HDR_TRANSFERS = frozenset({"arib-std-b67", "smpte2084"})  # HLG, PQ

# Constant quality with no bitrate cap, at about libx264 CRF 17 ("visually lossless"),
# so the upload keeps the detail of the source clips; TikTok re-encodes it anyway.
# hevc_nvenc needs an explicit maxrate: with "-b:v 0" alone NVENC caps HEVC at about
# 16 Mb/s whatever -cq says, which costs detail; CQ 17 uncapped measures as well as
# h264_nvenc CQ 18 (VMAF) at a lower bitrate.
ENCODER_ARGS: dict[str, list[str]] = {
    "libx264": ["-c:v", "libx264", "-profile:v", "high", "-preset", "fast", "-crf", "17"],
    "h264_nvenc": ["-c:v", "h264_nvenc", "-profile:v", "high", "-preset", "p6",
                   "-tune", "hq", "-rc", "vbr", "-cq", "18", "-b:v", "0",
                   "-spatial-aq", "1"],
    "h264_qsv": ["-c:v", "h264_qsv", "-profile:v", "high", "-preset", "slow",
                 "-global_quality", "18"],
    "h264_amf": ["-c:v", "h264_amf", "-profile:v", "high", "-quality", "quality",
                 "-rc", "cqp", "-qp_i", "17", "-qp_p", "19"],
    "h264_videotoolbox": ["-c:v", "h264_videotoolbox", "-profile:v", "high", "-q:v", "75"],
    "libx265": ["-c:v", "libx265", "-preset", "fast", "-crf", "17",
                "-x265-params", "log-level=error"],
    "hevc_nvenc": ["-c:v", "hevc_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr",
                   "-cq", "17", "-b:v", "0", "-maxrate", "80M", "-bufsize", "160M",
                   "-tier", "high", "-spatial-aq", "1"],
    "hevc_qsv": ["-c:v", "hevc_qsv", "-preset", "slow", "-global_quality", "18"],
    "hevc_amf": ["-c:v", "hevc_amf", "-quality", "quality", "-rc", "cqp",
                 "-qp_i", "17", "-qp_p", "19"],
    "hevc_videotoolbox": ["-c:v", "hevc_videotoolbox", "-q:v", "75"],
}

@dataclass(frozen=True)
class VideoFormat:
    """What the render writes: codec, bit depth and (for HDR) the colour tags."""
    codec: str = "h264"  # "h264" or "hevc"
    ten_bit: bool = False
    primaries: str | None = None  # set only for HDR, copied from the clips
    transfer: str | None = None
    matrix: str | None = None
    fps: Fraction | None = None  # the clips' exact frame rate, when they share one

    @property
    def pix_fmt(self) -> str:
        """The pixel format the filters work in, and what a probe of the render shows."""
        return "yuv420p10le" if self.ten_bit else "yuv420p"


SDR_H264 = VideoFormat()


def video_format(clips: Iterable[Probe]) -> VideoFormat:
    """The output format that keeps the clips' own properties: HDR when every clip is HDR
    with the same transfer, HEVC when every clip is HEVC (and always for HDR), else
    8-bit H.264."""
    probes = list(clips)
    if not probes:
        return SDR_H264
    fps = _shared_rate(probes)
    first = probes[0]
    hdr = (first.color_transfer in HDR_TRANSFERS
           and all(p.color_transfer == first.color_transfer for p in probes))
    if hdr:
        return VideoFormat("hevc", True, first.color_primaries or "bt2020",
                           first.color_transfer, first.color_space or "bt2020nc", fps)
    if all(p.video_codec == "hevc" for p in probes):
        return VideoFormat("hevc", fps=fps)
    return VideoFormat(fps=fps)


def _shared_rate(probes: list[Probe]) -> Fraction | None:
    """The clips' exact frame rate (60000/1001 stays 59.94) when they all share one at
    TikTok's 60 fps or less, else None."""
    try:
        rates = {Fraction(p.rate) for p in probes if p.rate}
    except (ValueError, ZeroDivisionError):
        return None
    if len(rates) != 1 or any(not p.rate for p in probes):
        return None
    rate = rates.pop()
    return rate if 0 < rate <= 60 else None


HD_PIXELS = 1080 * 1920
# Settings → Video → Quality "maximum": each encoder's quality value 5 steps better (a
# lower CRF, CQ or QP, a higher VideoToolbox q) and twice the HEVC NVENC ceiling.
MAXIMUM_STEPS = 5
_QUALITY_FLAGS = ("-crf", "-cq", "-global_quality", "-qp_i", "-qp_p")


def output_args(encoder: str, fmt: VideoFormat, size: tuple[int, int] = (1080, 1920),
                quality: str = "visually_lossless") -> list[str]:
    """Encoder, constant quality, profile, pixel format and colour tags for one render.
    The HEVC NVENC ceiling grows with the picture (a 4K frame has 4 times the pixels of
    1080x1920), so a larger video is never squeezed into a 1080p data rate."""
    args = list(ENCODER_ARGS[encoder])
    best = quality == "maximum"
    if best:
        for flag in _QUALITY_FLAGS:
            if flag in args:
                i = args.index(flag) + 1
                args[i] = str(int(args[i]) - MAXIMUM_STEPS)
        if "-q:v" in args:
            args[args.index("-q:v") + 1] = "90"
    if "-maxrate" in args:
        scale = max(1.0, size[0] * size[1] / HD_PIXELS) * (2 if best else 1)
        for flag in ("-maxrate", "-bufsize"):
            i = args.index(flag) + 1
            args[i] = f"{round(int(args[i].rstrip('M')) * scale)}M"
    if fmt.codec == "hevc":
        args += ["-profile:v", "main10" if fmt.ten_bit else "main", "-tag:v", "hvc1"]
    if fmt.ten_bit:
        args += ["-pix_fmt", "yuv420p10le" if encoder == "libx265" else "p010le"]
    else:
        args += ["-pix_fmt", "yuv420p"]
    if fmt.transfer:
        args += ["-color_primaries", fmt.primaries or "bt2020", "-color_trc", fmt.transfer,
                 "-colorspace", fmt.matrix or "bt2020nc"]
    return args


def _works(encoder: str, fmt: VideoFormat) -> bool:
    args = ["-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=c=black:s=256x256:r=30:d=0.2", *output_args(encoder, fmt),
            "-f", "null", "-"]
    try:
        return run_tool("ffmpeg", args, timeout=30).returncode == 0
    except (FvsError, OSError):
        return False


@functools.cache
def gpu_encoder(fmt: VideoFormat = SDR_H264) -> str | None:
    """The first hardware encoder that really encodes ``fmt`` here, tested once per run."""
    return next((e for e in GPU_ORDER[fmt.codec] if _works(e, fmt)), None)


def pick_encoder(device: str, fmt: VideoFormat = SDR_H264) -> str:
    """The encoder for ``performance.device`` (``gpu`` or ``cpu``) and the format."""
    return (gpu_encoder(fmt) if device == "gpu" else None) or CPU_ENCODERS[fmt.codec]
