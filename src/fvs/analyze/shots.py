"""Where a clip is held steady, and where the picture moves fast.

FFmpeg decodes the clip into very small grey frames, ``FRAMES_PER_S`` a second (on the
graphics card when there is one). Movement is how much a frame differs from the one
before, as a percentage of the full range, averaged into samples of a quarter second.

A held shot stays under ``STILL``; taking a cap off, turning the product round or
swinging the camera goes over ``FAST``. ``stretches`` names both kinds, so a cut can be
built from the steady ones and kept clear of the in-between moments. In a clip that
never rests, only what moves well above its usual counts as fast.

Sharpness is left out on purpose: measured on real clips it followed what was in the
picture (a plain box against a patterned bottle), not the focus.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from fvs.errors import ErrorCode, FvsError
from fvs.media.tools import run_tool

SAMPLES_PER_S = 4
STEP_S = 1 / SAMPLES_PER_S
PER_SAMPLE = 5            # frames averaged into one sample
FRAMES_PER_S = SAMPLES_PER_S * PER_SAMPLE
FRAME_LONG = 96           # long side of the frames compared, in pixels
WINDOW_S = 120.0          # decoded per FFmpeg run, which bounds memory

STILL = 2.0               # steady: movement at or under this
FAST = 4.0                # fast movement: at or over this, and
FAST_FOR_CLIP = 1.5       # at or over this many times the clip's usual movement
MIN_STEADY_S = 1.0
MIN_FAST_S = 0.5
MIN_CROSSED_S = 0.5       # a segment "runs through" fast movement from this much overlap


def frame_size(width: int, height: int) -> tuple[int, int]:
    scale = FRAME_LONG / max(width, height, 1)
    return max(2, round(width * scale / 2) * 2), max(2, round(height * scale / 2) * 2)


def movement(frames: np.ndarray) -> list[float]:
    """Mean change from each frame to the next, as a percentage of the full range; the
    first frame gets the second one's value."""
    if len(frames) < 2:
        return [0.0] * len(frames)
    diff = np.abs(np.diff(frames.astype(np.int16), axis=0)).mean(axis=(1, 2)) / 255 * 100
    return [float(diff[0]), *map(float, diff)]


def samples(per_frame: list[float]) -> list[float]:
    """Frames averaged into samples of ``STEP_S``; a last, incomplete one is kept."""
    return [round(float(np.mean(per_frame[i:i + PER_SAMPLE])), 2)
            for i in range(0, len(per_frame), PER_SAMPLE)]


def measure(path: Path, *, width: int, height: int, duration_s: float,
            cancelled: Callable[[], bool] | None = None,
            progress: Callable[[float], None] | None = None) -> list[float]:
    """Movement for every quarter second of the clip."""
    w, h = frame_size(width, height)
    kept: list[np.ndarray] = []
    start = 0.0
    while start < duration_s - STEP_S / 2:
        length = min(WINDOW_S, duration_s - start)
        res = run_tool("ffmpeg", [
            "-hide_banner", "-loglevel", "error", "-hwaccel", "auto", "-threads", "2",
            "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(path), "-map", "0:v:0",
            "-vf", f"fps={FRAMES_PER_S},scale={w}:{h}:flags=area,format=gray",
            "-f", "rawvideo", "-"],
            cancelled=cancelled, timeout=max(120.0, length * 8))
        if res.returncode != 0:
            raise FvsError(
                ErrorCode.CLIP_UNREADABLE,
                f"FFmpeg could not read {path.name} (exit code {res.returncode}): "
                f"{res.stderr_tail(3)}",
                "Check that the clip plays; re-export it as MP4 (H.264) if it does not.")
        frames = np.frombuffer(res.stdout, np.uint8)
        kept.append(frames[:frames.size // (w * h) * (w * h)].reshape(-1, h, w))
        start += WINDOW_S
        if progress is not None:
            progress(min(1.0, start / duration_s))
    return samples(movement(np.concatenate(kept))) if kept else []


def _runs(flags: np.ndarray, min_s: float) -> list[dict[str, float]]:
    """The stretches where ``flags`` holds for ``min_s`` or longer, in seconds."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], flags.astype(np.int8), [0]))))
    return [{"start": round(float(a) * STEP_S, 2), "end": round(float(z) * STEP_S, 2)}
            for a, z in zip(edges[::2], edges[1::2], strict=True)
            if (z - a) * STEP_S >= min_s - 1e-9]


def stretches(moved: list[float]) -> dict[str, Any]:
    """The steady and the fast-moving stretches, in seconds from the clip's start."""
    m = np.asarray(moved, np.float64)
    if m.size == 0:
        return {"steady": [], "fast": []}
    fast = max(FAST, FAST_FOR_CLIP * float(np.median(m)))  # a restless clip is not all "fast"
    return {"steady": _runs(m <= STILL, MIN_STEADY_S), "fast": _runs(m >= fast, MIN_FAST_S)}


def crossed(fast: list[dict[str, float]], start: float, end: float) -> list[dict[str, float]]:
    """The fast-moving stretches that ``start``–``end`` of the clip runs through."""
    return [f for f in fast if min(end, f["end"]) - max(start, f["start"]) >= MIN_CROSSED_S]


def steady_for(steady: list[dict[str, float]], t: float,
               length: float) -> dict[str, float] | None:
    """The steady stretch closest to ``t`` that could hold ``length`` seconds."""
    return min((s for s in steady if s["end"] - s["start"] >= length),
               key=lambda s: max(s["start"] - t, t - s["end"], 0.0), default=None)
