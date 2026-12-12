"""A browser-playable copy of a render for the web app's player (RND-6).

Renders keep the clips' own format: HEVC, and 10-bit HDR for HDR clips. The player shows
the render itself; Chromium (and so the desktop app) plays HEVC only with hardware decoding,
so on a PC without it the render shows a black picture with sound, and the player falls
back to this 8-bit H.264 copy, at the render's own size and near-lossless quality, made
once and kept beside the render; an HDR render is tone-mapped to SDR for it. The export is
always the render itself, never this copy.

The copy is decoded and encoded on the graphics card when there is one, like the renders
(``performance.device``), so it costs seconds rather than minutes under FVS's CPU cap; only
the HDR tone mapping runs on the CPU. One copy is made at a time: the render job and the
player may ask for the same one at once.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from fvs.analyze.probe import Probe, probe
from fvs.errors import ErrorCode, FvsError
from fvs.media.encoders import CPU_ENCODER, HDR_TRANSFERS, SDR_H264, output_args, pick_encoder
from fvs.media.tools import run_tool

# HDR (HLG or PQ) to SDR for the preview only: linear light in BT.709 primaries (one zscale
# pass), then the Hable curve.
TONEMAP = ("zscale=t=linear:npl=100:p=bt709,format=gbrpf32le,"
           "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
_ONE_AT_A_TIME = threading.Lock()


def needs_preview(info: Probe) -> bool:
    """True when the render is not 8-bit H.264, which every browser plays."""
    return info.video_codec != "h264" or info.pix_fmt != "yuv420p"


def preview_path(render: Path) -> Path:
    return render.with_name(f"{render.stem}.preview.mp4")


def preview_args(render: Path, info: Probe, out: Path, encoder: str = CPU_ENCODER) -> list[str]:
    """FFmpeg arguments for the copy: hardware decoding where it works (FFmpeg falls back
    to the CPU by itself), the render's size and frame rate, the encoder's visually
    lossless 8-bit H.264 settings."""
    hdr = info.color_transfer in HDR_TRANSFERS
    chain = [TONEMAP, "format=yuv420p"] if hdr else ["format=yuv420p"]
    return ["-hide_banner", "-loglevel", "error", "-y", "-hwaccel", "auto", "-i", str(render),
            "-vf", ",".join(chain), *output_args(encoder, SDR_H264),
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-c:a", "copy", "-movflags", "+faststart", str(out)]


def playable(render: Path, device: str = "gpu") -> Path:
    """The file the player should load: the render itself when it is 8-bit H.264, else its
    H.264 preview copy, made now if it is missing or older than the render. ``device`` is
    ``performance.device``; a copy the GPU cannot encode is made on the CPU."""
    info = probe(render)
    if not needs_preview(info):
        return render
    out = preview_path(render)
    with _ONE_AT_A_TIME:
        if out.exists() and out.stat().st_mtime >= render.stat().st_mtime:
            return out
        tmp = out.with_name(f"{out.stem}.part.mp4")
        for encoder in dict.fromkeys((pick_encoder(device, SDR_H264), CPU_ENCODER)):
            result = run_tool("ffmpeg", preview_args(render, info, tmp, encoder), timeout=600)
            if result.returncode == 0 and tmp.exists():
                os.replace(tmp, out)
                return out
        tmp.unlink(missing_ok=True)
    raise FvsError(ErrorCode.RENDER_FAILED,
                   "The preview copy of this render could not be made.",
                   "The render itself is fine and exports as usual; run `fvs doctor`.")
