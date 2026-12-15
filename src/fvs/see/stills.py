"""Still frames of an Edit Spec without a full render (SEE-2, NFR-P2; DS 5.5).

A still at output time ``t`` renders only the segment under ``t``: the clip is read from
the matching source time and goes through the same picture filters as the render (none
when the clip already has the video's size and colour), then the caption layer at ``t``,
then is shrunk to a small picture for viewing (only the still, never the video).
"""

from __future__ import annotations

from typing import Any

from fvs.compile.compiler import FPS, Inputs, picture
from fvs.compile.graph import Graph, f
from fvs.spec.models import EditSpec

STILL_W, STILL_H = 288, 512


def segment_at(timeline: dict[str, Any], t: float) -> dict[str, Any]:
    """The segment on screen at ``t``."""
    current = timeline["segments"][0]
    for seg in timeline["segments"]:
        if seg["out_start"] <= t + 1e-6:
            current = seg
    return current


def footage_time(seg: dict[str, Any], local: float) -> float:
    """How far into the segment's footage ``local`` seconds of video are, at the
    segment's speed (kept inside it)."""
    return max(0.0, min(local * seg.get("speed", 1), seg["src_out"] - seg["src_in"] - 1 / FPS))


def still_args(spec: EditSpec, timeline: dict[str, Any], inputs: Inputs, t: float, *,
               ass_name: str | None) -> list[str]:
    """FFmpeg arguments that write one PNG of the edit at ``t`` to stdout."""
    seg = segment_at(timeline, t)
    m = footage_time(seg, max(0.0, t - seg["out_start"]))
    clip = inputs.clips[seg["clip"]]
    g = Graph()
    chain = [f"setpts=PTS-STARTPTS+{m:.4f}/TB", f("fps", FPS),
             *picture(seg["clip"], inputs, spec.reframe),
             f"setpts=PTS-STARTPTS+{t:.4f}/TB"]
    if ass_name is not None:
        sub = f"subtitles=filename={ass_name}"
        if inputs.fonts_dir:
            sub += f":fontsdir={inputs.fonts_dir}"
        chain.append(sub)
    chain.append(f("scale", STILL_W, STILL_H, force_original_aspect_ratio="decrease"))
    g.chain(["0:v"], chain, ["out"])
    return ["-hide_banner", "-loglevel", "error", "-ss", f"{seg['src_in'] + m:.4f}",
            "-i", clip["path"], "-filter_complex", g.render(), "-map", "[out]",
            "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"]
