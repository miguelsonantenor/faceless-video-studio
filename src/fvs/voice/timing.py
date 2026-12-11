"""From ElevenLabs character timings to sentence and caption word timings (DS 5.4 step 5)."""

from __future__ import annotations

from typing import Any

from fvs.script.markup import is_direction, without_directions


def word_times(alignment: dict[str, list[Any]]) -> list[tuple[str, float, float]]:
    """(word, start, end) for each whitespace-separated word of the spoken text. Voice
    directions in brackets (``[laughs]``) are not words and are left out."""
    words: list[tuple[str, float, float]] = []
    current: list[tuple[str, float, float]] = []
    inside = False
    triples = zip(alignment["characters"], alignment["character_start_times_seconds"],
                  alignment["character_end_times_seconds"], strict=False)
    for ch, start, end in [*triples, (" ", 0.0, 0.0)]:
        if ch == "[":
            inside = True
        if inside or ch.isspace():
            if current:
                words.append(("".join(c for c, _, _ in current),
                              float(current[0][1]), float(current[-1][2])))
                current = []
            inside = inside and ch != "]"
        else:
            current.append((ch, start, end))
    return words


def joined(spoken: list[str]) -> tuple[str, list[tuple[int, int]]]:
    """The sentences as one text, joined by single spaces, and each one's character span."""
    parts: list[str] = []
    spans: list[tuple[int, int]] = []
    at = 0
    for text in spoken:
        text = text.strip()
        if parts and text:
            at += 1  # the space before it
        spans.append((at, at + len(text)))
        if text:
            parts.append(text)
            at += len(text)
    return " ".join(parts), spans


def split_sentences(alignment: dict[str, list[Any]], spans: list[tuple[int, int]],
                    duration_s: float) -> list[tuple[float, float, dict[str, list[Any]]]]:
    """Each sentence's (start, end) in a recording of the whole script, with its own
    character timings counted from its start.

    Sentences meet in the middle of the breath between them, so together they cover the
    whole recording. If ElevenLabs returned more or fewer characters than were sent (it
    can normalise text), the spans are scaled to fit.
    """
    chars = alignment["characters"]
    starts = alignment["character_start_times_seconds"]
    ends = alignment["character_end_times_seconds"]
    scale = len(chars) / max(1, spans[-1][1]) if spans else 1.0
    ranges = [(round(a * scale), round(b * scale)) for a, b in spans]

    def spoken(a: int, b: int) -> tuple[float, float] | None:
        idx = [i for i in range(a, min(b, len(chars))) if not chars[i].isspace()]
        return (float(starts[idx[0]]), float(ends[idx[-1]])) if idx else None

    times = [spoken(a, b) for a, b in ranges]
    cuts = [0.0]
    for k in range(len(spans) - 1):
        before = next((t[1] for t in reversed(times[:k + 1]) if t), cuts[-1])
        after = next((t[0] for t in times[k + 1:] if t), duration_s)
        cuts.append(min(max((before + after) / 2, cuts[-1]), duration_s))
    cuts.append(duration_s)

    out = []
    for k, (a, b) in enumerate(ranges):
        t0 = cuts[k]
        sub = {"characters": chars[a:b],
               "character_start_times_seconds": [float(t) - t0 for t in starts[a:b]],
               "character_end_times_seconds": [float(t) - t0 for t in ends[a:b]]}
        out.append((t0, cuts[k + 1], sub))
    return out


def _spread(out: list[dict[str, Any]], group: dict[str, Any], start: float,
            end: float) -> None:
    """Share a group's time span evenly among its caption words."""
    words = group["caption"].split()
    if not words:
        return
    step = (end - start) / len(words)
    for k, w in enumerate(words):
        out.append({"word": w, "start": round(start + k * step, 3),
                    "end": round(start + (k + 1) * step, 3), "emph": group["emph"]})


def caption_words(groups: list[dict[str, Any]], alignment: dict[str, list[Any]],
                  duration_s: float) -> list[dict[str, Any]]:
    """Caption words with times, relative to the start of the sentence audio.

    Spoken words are matched to the script's token groups in order: a ``{1,000|one
    thousand}`` group spans the times of "one" and "thousand". If ElevenLabs returned a
    different number of words than the script has (it can normalise text), the caption
    words are spread over the speech in proportion to their length instead.
    """
    spoken = word_times(alignment)
    counts = [len(without_directions(g["spoken"]).split()) for g in groups]
    out: list[dict[str, Any]] = []
    if spoken and sum(counts) == len(spoken):
        i = 0
        for g, n in zip(groups, counts, strict=True):
            if n:
                start, end = spoken[i][1], spoken[i + n - 1][2]
                i += n
            else:  # shown but not spoken: no time of its own
                start = end = out[-1]["end"] if out else spoken[0][1]
            _spread(out, g, start, end)
        return out

    first = spoken[0][1] if spoken else 0.0
    last = spoken[-1][2] if spoken else duration_s
    weights = [0 if is_direction(g) else max(1, len(g["spoken"] or g["caption"]))
               for g in groups]
    total, t = float(sum(weights)), first
    for g, w in zip(groups, weights, strict=True):
        span = (last - first) * w / total
        _spread(out, g, t, t + span)
        t += span
    return out
