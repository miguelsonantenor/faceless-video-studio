"""Cue resolution, plain cuts, speed, the video size and error messages (DS 5.3, EDT-2,
EDT-3, EDT-5, EDT-9)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fvs.errors import ErrorCode, FvsError
from fvs.spec.models import EditSpec
from fvs.spec.resolve import Context, resolve
from tests.conftest import TIMINGS

CLIPS = {1: {"id": "c1", "duration_s": 20.0, "content_hash": "h1"},
         2: {"id": "c2", "duration_s": 3.0, "content_hash": "h2"}}


def ctx(**kw: object) -> Context:
    base = {"timings": TIMINGS, "clips": CLIPS, "caption_styles": {"bold_yellow"},
            "script_hook": "Volcanoes make lightning"}
    return Context(**{**base, **kw})  # type: ignore[arg-type]


def spec(*segments: dict, **over: object) -> EditSpec:
    return EditSpec.model_validate({"project": 1, "timeline": {"segments": list(segments)},
                                    **over})


def seg(cue: dict, clip: int = 1, at: float = 0.0, **kw: object) -> dict:
    return {"clip": clip, "in": at, "cue": cue, **kw}


def errors_of(s: EditSpec, c: Context | None = None) -> FvsError:
    with pytest.raises(FvsError) as info:
        resolve(s, c or ctx())
    return info.value


def test_sentence_cues_follow_the_slots_and_carry_their_text() -> None:
    t = resolve(spec(seg({"sentences": [1]}), seg({"sentences": [2, 3]}, at=5)), ctx())
    assert t["duration_s"] == 4.9 and t["fps"] == 30
    a, b = t["segments"]
    assert (a["out_start"], a["out_end"], a["src_in"], a["src_out"]) == (0.0, 1.5, 0.0, 1.5)
    assert (b["out_start"], b["out_end"], b["src_in"], b["src_out"]) == (1.5, 4.9, 5.0, 8.4)
    assert b["sentences"] == [2, 3] and b["text"] == "It happens often. Nobody knows why."


def test_word_cues_line_up_with_sentence_starts() -> None:
    t = resolve(spec(seg({"words": [1, 2]}), seg({"words": [3, 3]}),
                     seg({"words": [4, 6]}), seg({"until": "end"})), ctx())
    bounds = [(s["out_start"], s["out_end"]) for s in t["segments"]]
    # Word 1 starts sentence 1 (slot 0.0); word 4 starts sentence 2 (slot 1.5);
    # words 4–6 end where word 7, the first of sentence 3, starts its slot (3.2).
    assert bounds == [(0.0, 0.8), (0.8, 1.5), (1.5, 3.2), (3.2, 4.9)]


def test_seconds_and_until_end() -> None:
    t = resolve(spec(seg({"seconds": 2}), seg({"seconds": 1.5}), seg({"until": "end"})), ctx())
    assert [(s["out_start"], s["out_end"]) for s in t["segments"]] == [
        (0.0, 2.0), (2.0, 3.5), (3.5, 4.9)]


def test_boundaries_snap_to_the_frame_grid() -> None:
    t = resolve(spec(seg({"seconds": 1.01}), seg({"until": "end"})), ctx())
    edge = t["segments"][0]["out_end"]
    assert edge == 1.0 and abs(edge * 30 - round(edge * 30)) < 1e-6


def test_specs_saved_with_plain_values_still_load() -> None:
    s = spec(seg({"sentences": [1]}, motion="none", fit="error",
                 transition_in={"type": "cut", "seconds": 0.3}),
             seg({"until": "end"}, at=5, transition_in="cut"),
             reframe={"mode": "center_crop", "focus_x": 0.5, "zoom": 1})
    t = resolve(s, ctx())
    assert len(t["segments"]) == 2 and "speed" not in t["segments"][0]


@pytest.mark.parametrize("bad", [
    {"motion": "zoom_in"}, {"motion": "pan_left"}, {"fit": "slow"}, {"fit": "hold_last"},
    {"fit": "loop"}, {"transition_in": "fade"}, {"transition_in": {"type": "fade"}}])
def test_zoom_pan_fade_and_speed_tricks_are_refused(bad: dict) -> None:
    """FVS only cuts: every frame keeps the clip's own picture."""
    with pytest.raises(ValidationError, match="FVS only cuts"):
        spec(seg({"until": "end"}, **bad))


@pytest.mark.parametrize("reframe", [{"zoom": 1.5}, {"mode": "blur_fill"},
                                     {"mode": "fit_bars"}, {"mode": "manual", "zoom": 1.2}])
def test_zoom_and_resizing_reframes_are_refused(reframe: dict) -> None:
    with pytest.raises(ValidationError, match="not available"):
        spec(seg({"until": "end"}), reframe=reframe)


def test_a_clip_too_short_for_its_cue_is_an_error_never_slowed_or_frozen() -> None:
    err = errors_of(spec(seg({"sentences": [1]}), seg({"sentences": [2, 3]}, clip=2)))
    (d,) = err.details
    assert d["problem"] == "clip #2 has 3.0 s left after 0 s but sentences 2–3 need 3.4 s."
    assert d["fix"] == "Cue less; or use another clip."


def test_a_faster_segment_shows_more_of_its_clip_in_the_same_time() -> None:
    """EDT-9: speed 2 plays two seconds of footage per second of video."""
    t = resolve(spec(seg({"sentences": [1]}, at=2, speed=2), seg({"until": "end"}, at=8)), ctx())
    fast, plain = t["segments"]
    assert (fast["out_start"], fast["out_end"], fast["src_in"], fast["src_out"]) == (
        0.0, 1.5, 2.0, 5.0)
    assert fast["speed"] == 2 and "speed" not in plain


def test_a_fast_segment_still_has_to_fit_in_its_clip() -> None:
    err = errors_of(spec(seg({"sentences": [1]}, clip=2, speed=2.5), seg({"until": "end"})))
    assert err.details[0]["problem"] == (
        "clip #2 has 3.0 s left after 0 s but sentence 1 needs 3.8 s.")


def test_a_shown_moment_at_speed_counts_clip_seconds() -> None:
    t = resolve(spec({"clip": 1, "show": {"moment": 10, "after": 1}, "speed": 2,
                      "cue": {"sentences": [1]}}, seg({"until": "end"})), ctx())
    assert t["segments"][0]["src_in"] == 8.0  # 1 s of video is 2 s of clip before it


@pytest.mark.parametrize("speed", [0.5, 0.99, 4.5])
def test_speed_is_only_faster_and_at_most_four(speed: float) -> None:
    """EDT-9: never slow motion (the creator's rule of 2026-12-11)."""
    with pytest.raises(ValidationError):
        spec(seg({"until": "end"}, speed=speed))


def _sized(*sizes: tuple[int, int]) -> dict:
    return {n + 1: {"id": f"c{n + 1}", "duration_s": 20.0, "content_hash": f"h{n}",
                    "width": w, "height": h} for n, (w, h) in enumerate(sizes)}


def test_the_video_has_its_clips_own_size() -> None:
    two = spec(seg({"sentences": [1]}), seg({"until": "end"}, clip=2))
    assert resolve(two, ctx(clips=_sized((1080, 1920), (1080, 1920))))["size"] == [1080, 1920]
    uhd = resolve(two, ctx(clips=_sized((2160, 3840), (2160, 3840))))
    assert uhd["size"] == [2160, 3840] and uhd["warnings"] == []
    # Mixed: the largest wins, and the smaller clip is named because it would be enlarged.
    mixed = resolve(two, ctx(clips=_sized((2160, 3840), (1080, 1920))))
    assert mixed["size"] == [2160, 3840]
    assert any("Clip #2 is 1080×1920" in w and "enlarged" in w for w in mixed["warnings"])
    # Equal pixel counts: vertical, as TikTok shows it.
    tie = resolve(two, ctx(clips=_sized((1920, 1080), (1080, 1920))))
    assert tie["size"] == [1080, 1920]


def test_the_size_setting_sets_the_short_side() -> None:
    """Settings → Video → Size: 4K clips make a 1080p video with no warning (they are
    only made smaller); 1080p clips in a 4K video are named, since they are enlarged."""
    two = spec(seg({"sentences": [1]}), seg({"until": "end"}, clip=2))
    uhd = _sized((2160, 3840), (2160, 3840))
    small = resolve(two, ctx(clips=uhd, video_size="1080p"))
    assert small["size"] == [1080, 1920] and small["warnings"] == []
    hd = _sized((1080, 1920), (1080, 1920))
    big = resolve(two, ctx(clips=hd, video_size="2160p"))
    assert big["size"] == [2160, 3840]
    assert any("Clip #1 is 1080×1920" in w and "Settings → Video → Size 2160p" in w
               for w in big["warnings"])
    assert resolve(two, ctx(clips=hd, video_size="1440p"))["size"] == [1440, 2560]
    # A landscape project keeps its shape: the setting is the short side.
    wide = resolve(two, ctx(clips=_sized((3840, 2160), (3840, 2160)), video_size="1080p"))
    assert wide["size"] == [1920, 1080]


def test_shortfall_names_the_numbers_and_the_options() -> None:
    err = errors_of(spec(seg({"sentences": [1]}), seg({"sentences": [2, 3]}, clip=1, at=17.5)))
    assert err.code == ErrorCode.CUE_UNRESOLVED
    (d,) = err.details
    assert d["path"] == "timeline.segments[1]"
    assert d["problem"] == "clip #1 has 2.5 s left after 17.5 s but sentences 2–3 need 3.4 s."
    assert d["fix"] == "Use an earlier in (≤ 16.6); cue less; or use another clip."


@pytest.mark.parametrize(("segments", "path", "needle"), [
    ([seg({"sentences": [1]}), seg({"sentences": [3]})], "timeline.segments[1].cue", "a gap"),
    ([seg({"sentences": [1, 2]}), seg({"sentences": [2, 3]})], "timeline.segments[1].cue",
     "an overlap"),
    ([seg({"sentences": [1]}), seg({"sentences": [2]})], "timeline.segments", "stop at 3.20"),
    ([seg({"sentences": [1, 4]})], "timeline.segments[0].cue", "sentence 4 does not exist"),
    ([seg({"words": [1, 12]})], "timeline.segments[0].cue", "word 12 does not exist"),
    ([seg({"seconds": 9})], "timeline.segments[0].cue", "past the end of the video"),
    ([seg({"until": "end"}, clip=7)], "timeline.segments[0].clip", "#1, #2"),
    ([seg({"until": "end"}, at=25)], "timeline.segments[0].in", "past the end of clip #1"),
])
def test_timeline_errors(segments: list[dict], path: str, needle: str) -> None:
    err = errors_of(spec(*segments))
    assert err.code == ErrorCode.SPEC_INVALID
    found = [d for d in err.details if d["path"] == path]
    assert found and needle in found[0]["problem"] and found[0]["fix"]


def test_rules_are_all_reported_together() -> None:
    s = spec(seg({"until": "end"}), output={"max_seconds": 5},
             captions={"style": "neon", "overrides": [{"word": 99, "text": "x"}]},
             hook={"text": "one two three four five six seven eight nine"},
             cover={"at_seconds": 6})
    err = errors_of(s, ctx(timings={**TIMINGS, "sentences": TIMINGS["sentences"]}))
    paths = {d["path"] for d in err.details}
    assert paths == {"captions.style", "captions.overrides[0].word", "hook.text",
                     "cover.at_seconds"}
    long = errors_of(spec(seg({"until": "end"}), output={"max_seconds": 5},
                          end={"tail_seconds": 1.0}),
                     ctx(timings={"sentences": [{**TIMINGS["sentences"][0],
                                                 "words": [{"word": "x", "start": 0,
                                                            "end": 4.5, "emph": False}]}]}))
    assert long.details[0]["path"] == "output.max_seconds"


def test_unknown_music_asset_and_start_past_its_end() -> None:
    music = {"m1": {"id": "m1", "name": "ambient", "duration_s": 30.0, "path": "/a.mp3"}}
    err = errors_of(spec(seg({"until": "end"}), audio={"music": {"asset": "nope"}}),
                    ctx(assets=music))
    assert err.details[0]["path"] == "audio.music.asset"
    err = errors_of(spec(seg({"until": "end"}), audio={"music": {"asset": "m1",
                                                                  "start_at": 40}}),
                    ctx(assets=music))
    assert err.details[0]["path"] == "audio.music.start_at"


def test_schema_refuses_unknown_fields_and_bad_cues() -> None:
    from pydantic import ValidationError

    from fvs.spec.models import schema_errors

    with pytest.raises(ValidationError) as info:
        EditSpec.model_validate({"project": 1, "ffmpeg_args": "-y", "timeline": {"segments": [
            {"clip": 1, "in": -1, "cue": {"sentences": [2], "seconds": 3}}]}})
    paths = {e["path"]: e for e in schema_errors(info.value)}
    assert "Remove this field" in paths["ffmpeg_args"]["fix"]
    assert paths["timeline.segments[0].in"]["fix"] == "Use a value at least 0."
    assert "exactly one" in paths["timeline.segments[0].cue"]["problem"]
