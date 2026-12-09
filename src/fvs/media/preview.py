"""A browser-playable copy of a render for the web app's player (RND-6).

Renders keep the clips' own format: HEVC, and 10-bit HDR for HDR clips. Chromium (and so
the desktop app) plays HEVC only with hardware decoding, so such a render shows a black
picture with sound. The player gets an 8-bit H.264 copy instead, at the render's own size
and near-lossless quality so what the creator checks looks like what exports, made once and
kept beside the render; an HDR render is tone-mapped to SDR for it. The export is always
the render itself, never this copy.
"""

from __future__ import annotations

import os
from pathlib import Path

from fvs.analyze.probe import Probe, probe
from fvs.errors import ErrorCode, FvsError
from fvs.media.encoders import HDR_TRANSFERS
from fvs.media.tools import run_tool

# H.264 at CRF 18 is visually lossless; the copy keeps the render's size and frame rate.
PREVIEW_QUALITY = ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]
# HDR (HLG or PQ) to SDR for the preview only: linear light, BT.709 primaries and the
# Hable curve.
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
           "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")


def needs_preview(info: Probe) -> bool:
    """True when the render is not 8-bit H.264, which every browser plays."""
    return info.video_codec != "h264" or info.pix_fmt != "yuv420p"


def preview_path(render: Path) -> Path:
    return render.with_name(f"{render.stem}.preview.mp4")


def preview_args(render: Path, info: Probe, out: Path) -> list[str]:
    hdr = info.color_transfer in HDR_TRANSFERS
    chain = [TONEMAP, "format=yuv420p"] if hdr else ["format=yuv420p"]
    return ["-hide_banner", "-loglevel", "error", "-y", "-i", str(render),
            "-vf", ",".join(chain), *PREVIEW_QUALITY,
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-c:a", "copy", "-movflags", "+faststart", str(out)]


def playable(render: Path) -> Path:
    """The file the player should load: the render itself when it is 8-bit H.264, else its
    H.264 preview copy, made now if it is missing or older than the render."""
    info = probe(render)
    if not needs_preview(info):
        return render
    out = preview_path(render)
    if out.exists() and out.stat().st_mtime >= render.stat().st_mtime:
        return out
    tmp = out.with_name(f"{out.stem}.part.mp4")
    result = run_tool("ffmpeg", preview_args(render, info, tmp), timeout=600)
    if result.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise FvsError(ErrorCode.RENDER_FAILED,
                       "The preview copy of this render could not be made.",
                       "The render itself is fine and exports as usual; run `fvs doctor`.")
    os.replace(tmp, out)
    return out
