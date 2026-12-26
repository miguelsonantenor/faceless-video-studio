"""Does the render keep its clips' picture? (QA-1, check 9; the creator's rule of 2026-12-11)

For a few frames in the middle of each segment the render is compared with a reference:
the same clip frames taken through the same picture filters (size, tone mapping) and
caption layer as the render, but never encoded. The score (SSIM, 1 = identical) therefore
measures only what the render's encoding lost, not the footage itself: a soft moment of
the clip is soft in both.

A cut lands on the nearest frame of the clip, so the reference is compared one frame early,
on time and one frame late, and the best of the three counts. The render's frames are also
counted, so a dropped or added frame shows.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

from fvs.compile.compiler import Inputs, picture, speed_up
from fvs.compile.graph import Graph, f
from fvs.media.tools import run_tool
from fvs.spec.models import EditSpec

SAMPLE_FRAMES = 8  # compared per segment, from its middle
_SSIM = re.compile(r"SSIM .*All:([0-9.]+)")


def segment_score(render: Path, seg: dict[str, Any], spec: EditSpec, inputs: Inputs, *,
                  folder: Path, ass_name: str | None,
                  cancelled: Callable[[], bool] | None = None) -> float | None:
    """The best SSIM of a few of the segment's frames against the clip's own (None when
    the segment is too short to sample or the comparison could not run)."""
    fps = Fraction(inputs.fps)
    frames = int((seg["out_end"] - seg["out_start"]) * fps)
    n = min(SAMPLE_FRAMES, frames - 4)
    if n < 2:
        return None
    first = round((seg["out_start"] + (seg["out_end"] - seg["out_start"]) / 2) * fps) - n // 2
    t0 = float(first / fps)  # on the render's frame grid
    early = float(t0 - seg["out_start"] - 1 / fps)  # the reference starts a frame early
    g = Graph()
    ref = [speed_up(seg), f("fps", inputs.fps),
           *picture(seg["clip"], inputs, spec.reframe),
           f"setpts=PTS-STARTPTS+{float(first - 1) / float(fps):.4f}/TB"]
    if ass_name is not None:
        sub = f"subtitles=filename={ass_name}"
        if inputs.fonts_dir:
            sub += f":fontsdir={inputs.fonts_dir}"
        ref.append(sub)
    ref.append(f("format", inputs.video.pix_fmt))
    refs = g.chain(["1:v"], ref + ["split=3"], 3, "r")
    outs = g.chain(["0:v"], [f("trim", end_frame=n), "setpts=PTS-STARTPTS",
                             f("format", inputs.video.pix_fmt), "split=3"], 3, "o")
    measured = []
    for k, (r, o) in enumerate(zip(refs, outs, strict=True)):
        shifted = g.one([r], [f("trim", start_frame=k, end_frame=k + n),
                              "setpts=PTS-STARTPTS"], "s")
        measured.append(g.one([o, shifted], ["ssim"], "m"))
    clip = inputs.clips[seg["clip"]]["path"]
    res = run_tool("ffmpeg", [
        "-hide_banner", "-nostats", "-ss", f"{t0:.4f}", "-i", str(render),
        "-ss", f"{seg['src_in'] + max(0.0, early) * seg.get('speed', 1):.4f}", "-i", clip,
        "-filter_complex", g.render(), *[arg for m in measured for arg in ("-map", f"[{m}]")],
        "-f", "null", "-"], cwd=folder, cancelled=cancelled, timeout=180)
    scores = [float(m.group(1)) for m in _SSIM.finditer(res.stderr or "")]
    return round(max(scores), 4) if res.returncode == 0 and scores else None


def frame_count(render: Path, cancelled: Callable[[], bool] | None = None) -> int | None:
    """The render's video frames, counted from its packets (fast: nothing is decoded)."""
    res = run_tool("ffprobe", ["-v", "error", "-select_streams", "v:0", "-count_packets",
                               "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
                               str(render)], cancelled=cancelled, timeout=60)
    try:
        return int(res.stdout.decode().strip().split(",")[0])
    except (ValueError, IndexError):
        return None
