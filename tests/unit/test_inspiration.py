"""Inspiration sets (INS-1, INS-2): the folder, notes, the fingerprint and the measures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fvs.core import Core
from fvs.errors import FvsError
from fvs.inspiration import ROOT_SET, measure
from tests.conftest import add_clip, voiced_project, word


def _folder(core: Core) -> Path:
    return core.config.folders.expanded().inspiration


def test_measures_of_one_video() -> None:
    words = [word("Is", 0.4, 0.6), word("this", 0.6, 0.8), word("it?", 0.8, 1.2),
             word("Yes.", 1.5, 2.0), word("Follow", 9.0, 9.4), word("me.", 9.4, 9.8)]
    result = {"scenes": [{"start": 0, "end": 2}, {"start": 2, "end": 4},
                         {"start": 4, "end": 10}],
              "loudness": {"integrated_lufs": -14.2},
              "transcript": {"available": True, "segments": [
                  {"start": 0.4, "end": 2.0, "words": words[:4]},
                  {"start": 9.0, "end": 9.8, "words": words[4:]}]}}
    m = measure({"duration_s": 10.0}, result)
    assert (m["length_s"], m["shots"], m["median_shot_s"], m["cuts_per_s"]) == (10.0, 3, 2,
                                                                               0.2)
    assert m["first_word_s"] == 0.4 and m["words_per_minute"] == round(6 / 9.4 * 60)
    assert (m["hook"], m["hook_words"], m["hook_seconds"]) == ("Is this it?", 3, 0.8)
    assert m["ending"] == "Follow me." and m["words_per_sentence"] == 2
    assert m["speech_share"] == 0.24 and m["loudness_lufs"] == -14.2
    silent = measure({"duration_s": 5.0}, {"scenes": None, "transcript": None})
    assert silent["shots"] == 1 and silent["words_per_minute"] is None


def test_sets_are_subfolders_and_notes_survive_a_rename(core: Core) -> None:
    root = _folder(core)
    (root / "perfume").mkdir(parents=True)
    (root / "loose.mp4").write_bytes(b"one")
    (root / "perfume" / "b.mp4").write_bytes(b"two")
    (root / "perfume" / "a.mov").write_bytes(b"three")
    (root / "perfume" / "notes.txt").write_text("not a video")
    sets = {s["name"]: s for s in core.inspiration.scan()}
    assert set(sets) == {ROOT_SET, "perfume"}
    assert [v["file_name"] for v in sets["perfume"]["videos"]] == ["a.mov", "b.mp4"]

    core.inspiration.set_note("perfume", 2, "the fast hook")
    (root / "perfume" / "b.mp4").rename(root / "perfume" / "c.mp4")
    (root / "perfume" / "a.mov").unlink()
    videos = core.inspiration.scan()[1]["videos"]
    assert [(v["file_name"], v["note"]) for v in videos] == [("c.mp4", "the fast hook")]
    assert "the fast hook" in core.activity.recent(1)[0]["summary"]
    with pytest.raises(FvsError):
        core.inspiration.set_note("perfume", 5, "x")
    with pytest.raises(FvsError):
        core.inspiration.get("nope")


def test_the_fingerprint_follows_videos_and_notes(core: Core) -> None:
    root = _folder(core)
    (root / "a.mp4").write_bytes(b"one")
    core.inspiration.scan()
    fp = core.inspiration._fingerprint
    first = fp(core.inspiration.get(ROOT_SET))
    core.inspiration.set_note(ROOT_SET, 1, "captions")
    second = fp(core.inspiration.get(ROOT_SET))
    (root / "b.mp4").write_bytes(b"two")
    core.inspiration.scan()
    assert len({first, second, fp(core.inspiration.get(ROOT_SET))}) == 3
    assert core.inspiration.cached_profile(ROOT_SET) is None  # never computed on a read


def test_choosing_a_set(core: Core) -> None:
    assert core.inspiration.choose(None) is None  # nothing there yet
    data, sheet = core.inspiration.profile(None)
    assert data["status"] == "choose_set" and sheet is None and "No inspiration" in \
        data["summary"]
    (_folder(core) / "storytime").mkdir()
    (_folder(core) / "storytime" / "a.mp4").write_bytes(b"one")
    assert core.inspiration.choose(None) == "storytime"  # the only set with videos
    core.settings.update({"defaults.inspiration_set": "main"})
    assert core.inspiration.choose(None) == "main" and core.inspiration.choose("x") == "x"


def test_inspiration_videos_are_never_clips(core: Core) -> None:
    (_folder(core) / "a.mp4").write_bytes(b"one")
    core.inspiration.scan()
    core.library.scan()
    assert core.library.list()["items"] == []


def test_the_planner_paces_shots_like_the_examples(core: Core) -> None:
    """INS-3: the set's median shot replaces the template's longest shot."""
    long = {"sentences": [{"i": 1, "start": 0.0, "end": 8.0, "caption": "x", "spoken": "x",
                           "pause_after_s": 0.0,
                           "words": [word(f"w{k}", k * 0.8, k * 0.8 + 0.7) for k in range(10)]}]}
    voiced_project(core, [add_clip(core, duration_s=30)], timings=long)
    before = core.planner.propose(1)["spec"]["timeline"]["segments"]
    (_folder(core) / "a.mp4").write_bytes(b"one")
    core.inspiration.scan()
    s = core.inspiration.get(ROOT_SET)
    cache = core.inspiration._cache(s) / f"{core.inspiration._fingerprint(s)}.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"set": ROOT_SET, "target_shot_s": 0.8}), encoding="utf-8")
    core.settings.update({"defaults.inspiration_set": ROOT_SET})
    r = core.planner.propose(1)
    assert len(r["spec"]["timeline"]["segments"]) > len(before)
    assert any("median shot of the inspiration set" in n for n in r["notes"])


def test_a_set_keeps_its_written_guideline_with_a_number(core: Core) -> None:
    root = _folder(core)
    for name in ("storytime", "facts"):
        (root / name).mkdir(parents=True)
    insp = core.inspiration
    assert insp.guidelines() == [] and insp.scan()[1]["guideline"] is None
    insp.save_guideline("storytime", " Start in the middle of the story. ", source="claude")
    insp.save_guideline("facts", "One fact a sentence.")
    again = insp.save_guideline("storytime", "Start in the middle. End on a question.")
    assert (again["guideline"]["number"], again["guideline"]["version"]) == (1, 2)
    insp.save_guideline("storytime", "Start in the middle. End on a question.")  # no change
    assert [(g["number"], g["set"], g["version"], g["words"]) for g in insp.guidelines()] == [
        (1, "storytime", 2, 8), (2, "facts", 1, 4)]
    first = insp.guideline("storytime", version=1)
    assert first is not None and (first["text"], first["author"]) == (
        "Start in the middle of the story.", "claude")
    assert insp.with_guideline(2) == insp.with_guideline("facts") == "facts"
    assert "guideline 1" in core.activity.recent(1)[0]["summary"]
    for bad in (lambda: insp.with_guideline(7), lambda: insp.save_guideline("facts", "  "),
                lambda: insp.save_guideline("nope", "text")):
        with pytest.raises(FvsError):
            bad()
    # the folder moved away and back: the guideline is still the set's
    (root / "facts").rename(root.parent / "facts-away")
    assert [s["name"] for s in insp.scan()] == [ROOT_SET, "storytime"]
    (root.parent / "facts-away").rename(root / "facts")
    assert insp.scan()[1]["guideline"]["text"] == "One fact a sentence."


def _studied(core: Core, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Two example videos whose analysis and profile are already cached (no media)."""
    root = _folder(core)
    (root / "a.mp4").write_bytes(b"one")
    (root / "b.mp4").write_bytes(b"two")
    insp = core.inspiration
    monkeypatch.setattr(insp, "_clip", lambda v: {"content_hash": v["content_hash"],
                                                  "path": v["path"]})
    insp.scan()
    s = insp.get(ROOT_SET)
    for v in s["videos"]:
        folder = core.analyzer.folder(v)
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("probe.json", "analysis.json", "transcript.json"):
            (folder / name).write_text("{}", encoding="utf-8")
    profile = insp._cache(s) / f"{insp._fingerprint(s)}.json"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(json.dumps({"set": ROOT_SET, "status": "ready"}), encoding="utf-8")
    (insp._cache(s) / "x_p1.jpg").write_bytes(b"sheet")
    return [core.analyzer.folder(v) for v in s["videos"]]


def test_the_study_is_redone_from_scratch(core: Core,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    insp = core.inspiration
    folders = _studied(core, monkeypatch)
    insp.save_guideline(ROOT_SET, "Old study: cut fast.", source="claude")
    assert insp.cached_profile(ROOT_SET) is not None
    assert insp.guideline(ROOT_SET)["before_redo"] is False

    s = insp.redo(ROOT_SET, source="claude")
    assert insp.cached_profile(ROOT_SET) is None  # the next call analyses again
    assert not insp._cache(s).exists()  # look sheets and thumbs too
    for folder in folders:  # the scenes, loudness and words are gone; the probe stays
        assert sorted(p.name for p in folder.iterdir()) == ["probe.json"]
    old = s["guideline"]
    assert old["text"] == "Old study: cut fast." and old["before_redo"] is True
    assert insp.guidelines()[0]["before_redo"] is True
    assert "again from scratch (2 videos)" in core.activity.recent(1)[0]["summary"]
    assert "guideline 1 (version 1) is from the old study" in \
        core.activity.recent(1)[0]["summary"]

    new = insp.save_guideline(ROOT_SET, "New study: let the footage breathe.")["guideline"]
    assert (new["version"], new["before_redo"]) == (2, False)
    assert insp.guideline(ROOT_SET, version=1)["before_redo"] is True  # history kept


def test_a_redo_waits_for_a_running_study_and_needs_videos(
        core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    insp = core.inspiration
    _studied(core, monkeypatch)
    job = core.jobs.submit("inspiration", {"set": ROOT_SET})  # queued: jobs not started
    with pytest.raises(FvsError) as busy:
        insp.redo(ROOT_SET)
    assert busy.value.code.value == "WRONG_STATE" and job["id"] in busy.value.fix
    assert insp.cached_profile(ROOT_SET) is not None  # nothing was thrown away
    core.jobs.cancel(job["id"])
    (_folder(core) / "empty").mkdir()
    for bad in ("empty", "nope"):
        with pytest.raises(FvsError):
            insp.redo(bad)
