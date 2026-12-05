"""Steady and fast-moving stretches of a clip: the arithmetic, on made-up frames."""

from __future__ import annotations

import numpy as np

from fvs.analyze.shots import (
    PER_SAMPLE,
    crossed,
    frame_size,
    movement,
    samples,
    steady_for,
    stretches,
)


def test_frames_keep_the_clip_shape_and_even_sides() -> None:
    assert frame_size(1080, 1920) == (54, 96)
    assert frame_size(3840, 2160) == (96, 54)
    assert frame_size(1, 5000) == (2, 96)


def test_movement_is_the_share_of_the_range_that_changed() -> None:
    still = np.full((3, 4, 4), 100, np.uint8)
    assert movement(still) == [0.0, 0.0, 0.0]
    jump = np.stack([np.zeros((4, 4), np.uint8), np.full((4, 4), 255, np.uint8),
                     np.full((4, 4), 255, np.uint8)])
    assert movement(jump) == [100.0, 100.0, 0.0]  # the first frame takes the second's value
    assert movement(still[:1]) == [0.0]


def test_frames_are_averaged_into_quarter_second_samples() -> None:
    per_frame = [1.0] * PER_SAMPLE + [3.0] * PER_SAMPLE + [5.0, 7.0]
    assert samples(per_frame) == [1.0, 3.0, 6.0]


def test_steady_and_fast_stretches_need_their_minimum_length() -> None:
    moved = [1.0] * 8 + [6.0] * 4 + [3.0] * 4 + [1.0] * 2 + [9.0] + [1.0] * 6
    found = stretches(moved)
    assert found["steady"] == [{"start": 0.0, "end": 2.0}, {"start": 4.75, "end": 6.25}]
    assert found["fast"] == [{"start": 2.0, "end": 3.0}]  # one fast sample is not a stretch
    assert stretches([]) == {"steady": [], "fast": []}


def test_a_restless_clip_is_not_fast_all_the_way() -> None:
    moved = [5.0] * 40 + [9.0] * 4
    assert stretches(moved)["fast"] == [{"start": 10.0, "end": 11.0}]


def test_what_a_segment_runs_through_and_where_it_could_go() -> None:
    fast = [{"start": 6.0, "end": 7.5}]
    assert crossed(fast, 5.0, 8.4) == fast
    assert crossed(fast, 2.0, 6.25) == []  # a quarter second of it does not count
    steady = [{"start": 0.0, "end": 2.0}, {"start": 9.0, "end": 14.0}]
    assert steady_for(steady, 5.0, 3.0) == steady[1]
    assert steady_for(steady, 5.0, 1.5) == steady[0]
    assert steady_for(steady, 5.0, 8.0) is None
