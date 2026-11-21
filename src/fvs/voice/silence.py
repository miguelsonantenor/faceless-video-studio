"""Taking ElevenLabs' dead air out of sentence audio.

Each sentence comes back with its own silence before and after the words, and sometimes
a long pause in the middle. Joined sentence by sentence, that added 3–4 s of dead air to
a 30 s voiceover (gaps up to 0.9 s). :func:`tighten` keeps a short natural breath at
each end, shortens long pauses inside the sentence, and reports the cuts so word
timings can follow them. Pauses the script asks for (``[pause 0.5s]``) are added
afterwards and are never cut.
"""

from __future__ import annotations

from typing import Any

FRAME_S = 0.01
QUIET_DB = -40.0  # this far below the sentence's loudest 10 ms counts as silence
LEAD_KEEP_S = 0.02  # kept before the first word
TAIL_KEEP_S = 0.12  # kept after the last word: with the next lead, a ~0.14 s breath
INNER_MAX_S = 0.25  # a pause inside the sentence is shortened to this

Cuts = list[tuple[int, int]]  # removed sample ranges [start, end) of the original audio


def tighten(pcm: Any, rate: int) -> tuple[Any, Cuts]:
    """The sentence audio without its dead air, and the sample ranges that were cut."""
    import numpy as np

    n = int(rate * FRAME_S)
    count = len(pcm) // n
    if count == 0:
        return pcm, []
    rms = np.sqrt(np.square(pcm[: count * n].reshape(count, n), dtype=np.float64).mean(axis=1))
    voiced = rms >= max(float(rms.max()) * 10 ** (QUIET_DB / 20), 1e-4)
    if not voiced.any():
        return pcm, []
    spoken = np.flatnonzero(voiced)
    first, last = int(spoken[0]), int(spoken[-1])

    cuts: Cuts = []
    start = max(0, first * n - int(LEAD_KEEP_S * rate))
    if start > 0:
        cuts.append((0, start))
    keep_half = int(INNER_MAX_S * rate) // 2
    gaps = np.flatnonzero(np.diff(spoken) > 1)  # quiet runs between voiced frames
    for g in gaps:
        a, b = (int(spoken[g]) + 1) * n, int(spoken[g + 1]) * n
        if b - a > 2 * keep_half:
            cuts.append((a + keep_half, b - keep_half))
    end = min(len(pcm), (last + 1) * n + int(TAIL_KEEP_S * rate))
    if end < len(pcm):
        cuts.append((end, len(pcm)))
    if not cuts:
        return pcm, []

    pieces, at = [], 0
    for a, b in cuts:
        pieces.append(pcm[at:a])
        at = b
    pieces.append(pcm[at:])
    return np.concatenate(pieces), cuts


def moved(t: float, cuts: Cuts, rate: int) -> float:
    """Where a time of the original sentence audio lands after the cuts."""
    s = t * rate
    removed = sum(min(max(s - a, 0.0), b - a) for a, b in cuts)
    return (s - removed) / rate


def move_alignment(alignment: dict[str, list[Any]], cuts: Cuts, rate: int
                   ) -> dict[str, list[Any]]:
    """ElevenLabs character timings, moved to match the tightened audio."""
    if not cuts:
        return alignment
    return {**alignment, **{key: [round(moved(float(t), cuts, rate), 4) for t in alignment[key]]
                            for key in ("character_start_times_seconds",
                                        "character_end_times_seconds")}}
