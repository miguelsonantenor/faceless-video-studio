"""Dead air is cut from sentence audio, and word timings follow the cuts."""

import numpy as np
import pytest

from fvs.voice.silence import (
    INNER_MAX_S,
    LEAD_KEEP_S,
    TAIL_KEEP_S,
    move_alignment,
    moved,
    tighten,
)

RATE = 48_000


def tone(s: float) -> np.ndarray:
    t = np.arange(int(s * RATE)) / RATE
    return (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def quiet(s: float, level: float = 0.0) -> np.ndarray:
    return np.full(int(s * RATE), level, dtype=np.float32)


def test_long_padding_and_inner_pause_are_shortened():
    # 0.5 s before, word, 0.8 s pause, word, 0.6 s after
    pcm = np.concatenate([quiet(0.5), tone(0.3), quiet(0.8), tone(0.3), quiet(0.6)])
    out, cuts = tighten(pcm, RATE)
    expected = LEAD_KEEP_S + 0.3 + INNER_MAX_S + 0.3 + TAIL_KEEP_S
    assert len(out) / RATE == pytest.approx(expected, abs=0.02)
    assert len(cuts) == 3
    assert out.dtype == np.float32


def test_speech_and_short_pauses_are_kept():
    pcm = np.concatenate([tone(0.3), quiet(0.15), tone(0.3)])
    out, cuts = tighten(pcm, RATE)
    assert cuts == []
    assert out is pcm


def test_room_noise_counts_as_silence():
    pcm = np.concatenate([quiet(0.6, 0.001), tone(0.4), quiet(0.6, 0.001)])
    out, _ = tighten(pcm, RATE)
    assert len(out) / RATE == pytest.approx(LEAD_KEEP_S + 0.4 + TAIL_KEEP_S, abs=0.02)


@pytest.mark.parametrize("pcm", [quiet(1.0), quiet(0.005), np.zeros(0, np.float32)])
def test_silent_or_tiny_audio_is_left_alone(pcm):
    out, cuts = tighten(pcm, RATE)
    assert cuts == [] and len(out) == len(pcm)


def test_times_move_with_the_cuts():
    cuts = [(0, RATE // 2), (RATE, RATE + RATE // 4)]  # 0–0.5 s and 1.0–1.25 s cut
    assert moved(0.2, cuts, RATE) == 0.0  # inside the first cut: where it ended
    assert moved(0.75, cuts, RATE) == pytest.approx(0.25)
    assert moved(1.5, cuts, RATE) == pytest.approx(0.75)
    alignment = {"characters": ["a", "b"], "character_start_times_seconds": [0.6, 1.3],
                 "character_end_times_seconds": [0.9, 1.4]}
    out = move_alignment(alignment, cuts, RATE)
    assert out["character_start_times_seconds"] == [0.1, 0.55]
    assert out["character_end_times_seconds"] == [0.4, 0.65]
    assert out["characters"] == ["a", "b"]
    assert move_alignment(alignment, [], RATE) is alignment


def test_word_times_land_on_the_tightened_audio():
    """A word that starts after a long pause still lines up with its sound."""
    pcm = np.concatenate([quiet(0.5), tone(0.3), quiet(1.0), tone(0.3)])
    out, cuts = tighten(pcm, RATE)
    second_word = moved(1.8, cuts, RATE)
    frame = out[int(second_word * RATE): int((second_word + 0.05) * RATE)]
    assert np.abs(frame).max() > 0.3  # sound right where the word now starts
    gap = out[int((second_word - 0.1) * RATE): int((second_word - 0.02) * RATE)]
    assert np.abs(gap).max() < 0.01
