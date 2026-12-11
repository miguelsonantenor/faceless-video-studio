"""Projects, script versions, length estimate and lifecycle (PRJ-1, PRJ-2, PRJ-5, SCR-1–5,
DS 7)."""

from __future__ import annotations

import json

import pytest

from fvs.core import Core
from fvs.errors import ErrorCode, FvsError
from fvs.projects import next_state, slugify
from fvs.script.numbers import digits, say, spoken_units
from fvs.script.variety import alike, subject, words
from tests.conftest import add_clip, make_project, voiced_project

SCRIPT = ("The volcano makes its own *lightning*.\n"
          "It happens {1,000|one thousand} times a year. [pause 0.6]\n"
          "Nobody knows exactly why.")


def _words(n: int) -> str:
    """n words, 10 per line."""
    words = [f"word{i}" for i in range(n)]
    return "\n".join(" ".join(words[i:i + 10]) + "." for i in range(0, n, 10))


def _state(core: Core, number: int) -> str:
    return core.projects.get_row(number)["state"]


def test_create_project_from_clips(core: Core) -> None:
    a, b = add_clip(core, "Volcano_Lightning_04.mp4"), add_clip(core)
    p = core.projects.create(clips=[a, b, a])
    assert (p["number"], p["title"], p["slug"], p["state"]) == (
        1, "Volcano Lightning", "volcano-lightning", "new")
    assert [c["number"] for c in core.projects.clips(p["id"])] == [a, b]
    assert core.projects.folder(core.projects.get_row(1)).name == "01-volcano-lightning"


def test_slugify() -> None:
    assert slugify("Crème Brûlée: 5 Facts!") == "creme-brulee-5-facts"
    assert slugify("火山") == "video"


def test_save_numbers_sentences_estimates_and_moves_to_scripted(core: Core) -> None:
    p = make_project(core, "Volcano")
    r = core.scripts.save(p["number"], voiceover=SCRIPT, hook="This volcano makes lightning",
                          hashtags="volcano, #science science", post_caption="Wow")
    assert (r["version"], r["unchanged"], r["title"]) == (1, False, "Volcano")
    assert [s["i"] for s in r["sentences"]] == [1, 2, 3]
    assert r["sentences"][1] == {"i": 2, "caption": "It happens 1,000 times a year.",
                                 "spoken": "It happens one thousand times a year.",
                                 "pause_after_s": 0.6, "emphasis": []}
    assert r["sentences"][0]["emphasis"] == [5]
    assert r["hashtags"] == ["#volcano", "#science"]
    # 17 spoken words at 150 wpm = 6.8 s, plus the 0.6 s pause.
    assert r["est_seconds"] == 7.4 and r["fit"] == "too_short"
    assert "Add about" in r["warnings"][0]
    assert _state(core, p["number"]) == "scripted"
    assert core.activity.recent(1)[0]["summary"].startswith("Saved script v1 for #1")


def test_same_script_twice_is_one_version(core: Core) -> None:
    p = make_project(core)
    core.scripts.save(p["number"], voiceover=SCRIPT)
    again = core.scripts.save(p["number"], voiceover=SCRIPT)
    assert (again["version"], again["unchanged"]) == (1, True)
    changed = core.scripts.save(p["number"], voiceover=SCRIPT + "\nOne more.")
    assert (changed["version"], changed["unchanged"]) == (2, False)


def test_versions_are_never_changed(core: Core) -> None:
    p = make_project(core)
    core.scripts.save(p["number"], voiceover=SCRIPT)
    with core.db.connect() as conn, pytest.raises(Exception, match="never changed"):
        conn.execute("UPDATE script_versions SET title = 'x'")


def test_fit_uses_the_settings(core: Core) -> None:
    p = make_project(core)
    r = core.scripts.save(p["number"], voiceover=_words(90))  # 36 s
    assert (r["est_seconds"], r["fit"], r["warnings"]) == (36.0, "fits", [
        "No hook: add one of 8 words or fewer to show in the first seconds (CAP-4)."])
    core.settings.update({"video.target_max_seconds": 32})
    r = core.scripts.save(p["number"], voiceover=_words(90) + "\nAgain.")
    assert r["fit"] == "too_long" and "Cut about" in r["warnings"][0]
    assert r["target"] == {"min_seconds": 30, "max_seconds": 32, "hard_max_seconds": 60}


def test_longer_than_the_maximum_is_refused_with_words_to_cut(core: Core) -> None:
    p = make_project(core)
    with pytest.raises(FvsError) as info:
        core.scripts.save(p["number"], voiceover=_words(170))  # 68 s > 60 s
    assert info.value.code == ErrorCode.SCRIPT_TOO_LONG
    assert "Cut about 20 words" in info.value.fix
    assert _state(core, p["number"]) == "new"


def test_hook_over_8_words_is_refused(core: Core) -> None:
    p = make_project(core)
    with pytest.raises(FvsError, match="at most 8"):
        core.scripts.save(p["number"], voiceover=SCRIPT,
                          hook="one two three four five six seven eight nine")


def test_new_script_marks_voiceover_and_render_stale(core: Core) -> None:
    p = make_project(core)
    core.scripts.save(p["number"], voiceover=SCRIPT)
    with core.db.connect() as conn:
        conn.execute("UPDATE projects SET state = 'in_review', voiceover_id = 'v', "
                     "render_id = 'r' WHERE id = ?", (p["id"],))
    core.scripts.save(p["number"], voiceover=SCRIPT + "\nRevised.")
    row = core.projects.get_row(p["number"])
    assert row["state"] == "scripted"
    assert json.loads(row["stale_flags"]) == ["render", "voiceover"]


@pytest.mark.parametrize("state", ["exported", "skipped"])
def test_exported_or_skipped_projects_refuse_a_script(core: Core, state: str) -> None:
    p = make_project(core)
    with core.db.connect() as conn:
        conn.execute("UPDATE projects SET state = ? WHERE id = ?", (state, p["id"]))
    with pytest.raises(FvsError) as info:
        core.scripts.save(p["number"], voiceover=SCRIPT)
    assert info.value.code == ErrorCode.WRONG_STATE and "Reopen #1" in info.value.fix


def test_lifecycle_table_matches_the_diagram() -> None:
    def go(state: str, event: str) -> str:
        return next_state({"state": state, "number": 1}, event)

    assert go("new", "script_saved") == "scripted"
    assert go("scripted", "voiceover_made") == "voiced"
    assert go("in_review", "voiceover_made") == "planned"
    assert go("voiced", "spec_saved") == "planned"
    assert go("changes_requested", "spec_saved") == "planned"
    assert go("planned", "render_started") == "rendering"
    assert go("rendering", "render_done") == "claude_check"
    assert go("claude_check", "ready") == "in_review"
    assert go("in_review", "approve") == "exported"
    assert go("in_review", "reject") == "changes_requested"
    assert go("changes_requested", "script_saved") == "scripted"
    assert go("exported", "reopen") == "planned"
    assert go("skipped", "reopen") == "new"
    assert go("rendering", "render_cancelled") == "planned"
    assert {go(s, "skip") for s in ("new", "scripted", "rendering", "in_review")} == {"skipped"}
    for state, event in [("exported", "skip"), ("new", "voiceover_made"),
                         ("scripted", "spec_saved"), ("exported", "spec_saved")]:
        with pytest.raises(FvsError):
            go(state, event)


def test_unknown_project_is_not_found(core: Core) -> None:
    with pytest.raises(FvsError) as info:
        core.scripts.save(9, voiceover=SCRIPT)
    assert info.value.code == ErrorCode.NOT_FOUND


def test_a_field_left_out_of_a_new_version_is_kept(core: Core) -> None:
    """A re-save with only new words must not lose the banner, caption and hashtags."""
    p = make_project(core)
    core.scripts.save(p["number"], voiceover=SCRIPT, hook="Volcano lightning!!",
                      post_caption="Wow", hashtags=["#volcano"], notes="first try")
    r = core.scripts.save(p["number"], voiceover=SCRIPT + "\nOne more.")
    assert (r["version"], r["hook"], r["post_caption"], r["hashtags"], r["notes"]) == \
        (2, "Volcano lightning!!", "Wow", ["#volcano"], "first try")
    assert not any("No hook" in w for w in r["warnings"])
    cleared = core.scripts.save(p["number"], voiceover=SCRIPT, hook="", hashtags=[])
    assert (cleared["hook"], cleared["hashtags"], cleared["post_caption"]) == (None, [], "Wow")


def test_numbers_as_spoken() -> None:
    assert (say(540), say(21), say(1999)) == (
        "five hundred forty", "twenty one", "one thousand nine hundred ninety nine")
    assert spoken_units("9 to 10 hours.") == len("nine to ten hours.")

    def read(text: str) -> str:
        return " ".join(w for w, _, _ in digits(text.split()))

    for said, written in [("five forty", "540"), ("five hundred and forty two", "542"),
                          ("nine pm", "9pm"), ("one thousand", "1 000"),
                          ("twenty twenty six", "2026"), ("two twelve", "212"),
                          ("five thousand three hundred", "5300")]:
        assert read(said) == read(written), said
    assert read("ten to twelve hours, the one and only") == "10 to 12 hours, the 1 and only"
    assert digits("up to five forty".split())[-1] == ("540", 2, 3)


def test_the_estimate_learns_the_pace_of_the_voice(core: Core) -> None:
    """Three voiceovers of 4.4 s for 53 spoken units: later scripts use that pace."""
    first = voiced_project(core, [add_clip(core)])
    assert core.scripts.pace("narrator") is None  # one voiceover is too few to go by
    with core.db.connect() as conn:
        for k in (2, 3):
            conn.execute(
                "INSERT INTO voiceovers (id, project_id, script_version, voice_alias, "
                "audio_path, timings_path, duration_s, created_at) VALUES (?, ?, 1, "
                "'narrator', '', '', 4.4, ?)", (f"vo{k}", first["id"], f"2026-01-0{k}"))
    pace = core.scripts.pace("narrator")
    assert pace == pytest.approx(4.4 / 53, abs=1e-6)
    p = make_project(core)
    r = core.scripts.save(p["number"], voiceover="It lasts 9 to 10 hours.")
    assert r["est_seconds"] == round(len("It lasts nine to ten hours.") * pace, 1)


def test_lines_alike_and_not() -> None:
    def same(a: str, b: str) -> bool:
        return alike(words(a), words(b))

    # a line with another name in it is the same line; a shared way in is not
    assert same("If you have seen Etna, you know the feeling.",
                "If you have seen Stromboli, you know the feeling.")
    assert not same("The second part is ash, steam and falling rock.",
                    "The second part is a slow river of lava.")
    # short lines only when word for word the same
    assert same("Loud, bright, fast.", "loud, bright, fast")
    assert not same("Loud, bright, fast.", "Loud, bright, slow.")
    assert subject(" Volcano Lightning 2") == subject("volcano lightning") != subject("Etna")


def test_a_line_said_again_about_the_same_subject_is_reported(core: Core) -> None:
    make_project(core, "Volcano Lightning")
    core.scripts.save(1, voiceover="This volcano makes its own lightning.\n"
                                   "Ash rubs against ash until the sky cracks open.\n"
                                   "Follow for more.")
    make_project(core, "Volcano Lightning 2")
    r = core.scripts.save(2, voiceover="You will not believe this mountain.\n"
                                       "Ash rubs against ash until the whole sky cracks "
                                       "open.\nFollow for more.")
    assert r["repeats"] == [{"sentence": 2, "reason": "same_subject", "projects": [1]}]
    assert any("Sentence 2" in w and "#1" in w for w in r["warnings"])
    # the call to action at the end may stay the same; another title is another subject
    make_project(core, "Geysers")
    r = core.scripts.save(3, voiceover="Water this hot should not exist.\n"
                                       "Ash rubs against ash until the sky cracks open.\n"
                                       "Follow for more.")
    assert r["repeats"] == []


def test_a_repeat_is_found_through_voice_directions(core: Core) -> None:
    make_project(core, "Volcano Lightning")
    core.scripts.save(1, voiceover="[excited] This volcano makes its own lightning.\n"
                                   "Ash rubs against ash until the sky [laughs] cracks open.\n"
                                   "Follow for more.")
    make_project(core, "Volcano Lightning 2")
    r = core.scripts.save(2, voiceover="You will not believe this mountain.\n"
                                       "Ash rubs against ash until the sky cracks open.\n"
                                       "Follow for more.")
    assert r["repeats"] == [{"sentence": 2, "reason": "same_subject", "projects": [1]}]


def test_a_clip_in_common_is_the_same_subject(core: Core) -> None:
    clip = add_clip(core)
    for title in ("Lightning", "Storm"):
        core.projects.create(clips=[clip], title=title)
    core.scripts.save(1, voiceover="The sky turns purple before it strikes.\nFollow me.")
    r = core.scripts.save(2, voiceover="The sky turns purple before it strikes.\nBye.")
    assert r["repeats"] == [{"sentence": 1, "reason": "same_subject", "projects": [1]}]


def test_a_line_in_three_of_the_latest_scripts_is_overused(core: Core) -> None:
    def save(number: int, place: str) -> dict:
        make_project(core, place)
        return core.scripts.save(number, voiceover=(
            f"{place} is louder than you think.\n"
            f"If you have seen {place}, you know the feeling.\nFollow for more."))

    assert save(1, "Etna")["repeats"] == []
    assert save(2, "Stromboli")["repeats"] == []
    assert save(3, "Krakatoa")["repeats"] == []
    r = save(4, "Fuji")
    assert r["repeats"] == [
        {"sentence": 1, "reason": "overused", "projects": [1, 2, 3]},
        {"sentence": 2, "reason": "overused", "projects": [1, 2, 3]}]
    assert "3 of the latest 3 scripts (#1, #2, #3)" in r["warnings"][-1]
