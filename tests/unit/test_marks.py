"""Marks on clips: named moments and ranges, a moment shown at a chosen time of the video,
and a project made from one range of a long recording."""

from __future__ import annotations

import pytest

from fvs.core import Core
from fvs.errors import ErrorCode, FvsError
from fvs.spec.service import merge_patch
from tests.conftest import add_clip, voiced_project
from tests.unit.test_spec_service import SPEC, _analysed


def test_moments_and_ranges_are_kept_in_time_order_and_replaced_by_name(core: Core) -> None:
    n = add_clip(core, duration_s=90)
    r = core.marks.save(n, set_=[{"name": "second part", "from": 40, "to": 82},
                                 {"name": "The pour", "at": 31.4, "note": "liquid in the air"}])
    assert r["marks"] == [
        {"name": "The pour", "at": 31.4, "note": "liquid in the air"},
        {"name": "second part", "from": 40.0, "to": 82.0, "projects": []}]
    r = core.marks.save(n, set_=[{"name": "the pour", "at": 30.9}], remove=["SECOND PART"])
    assert r["marks"] == [{"name": "the pour", "at": 30.9}]
    assert core.marks.save(n)["summary"] == f"Clip #{n} has 1 mark(s)."
    assert core.marks.of([]) == {}


@pytest.mark.parametrize("mark, said", [
    ({"name": "", "at": 1}, "needs a name"),
    ({"name": "x", "at": 1, "from": 0, "to": 5}, 'either "at" or both'),
    ({"name": "x", "from": 3}, 'either "at" or both'),
    ({"name": "x", "at": 95}, "lies outside clip"),
    ({"name": "x", "from": 3, "to": 3.5}, "shorter than"),
    ({"name": "x", "at": 1, "colour": "red"}, "unknown field(s): colour"),
])
def test_a_mark_that_makes_no_sense_is_refused(core: Core, mark: dict, said: str) -> None:
    n = add_clip(core, duration_s=90)
    with pytest.raises(FvsError) as info:
        core.marks.save(n, set_=[{"name": "kept", "at": 2}, mark])
    assert info.value.code == ErrorCode.SPEC_INVALID and said in info.value.message
    assert core.marks.save(n)["marks"] == []  # nothing of a refused save is kept


def test_a_project_can_be_made_from_one_range_of_a_clip(core: Core) -> None:
    n = add_clip(core, duration_s=90)
    core.marks.save(n, set_=[{"name": "first", "from": 0, "to": 40},
                             {"name": "second", "from": 40, "to": 82}])
    p = core.projects.create(clips=[n], range_name="SECOND")
    (clip,) = core.projects.clips(p["id"])
    assert (clip["mark"], clip["range_from"], clip["range_to"]) == ("second", 40.0, 82.0)
    by_range = {m["name"]: m["projects"] for m in core.marks.save(n)["marks"]}
    assert by_range == {"first": [], "second": [p["number"]]}  # what is still to make
    (whole,) = core.projects.clips(core.projects.create(clips=[n])["id"])
    assert whole["range_to"] is None
    with pytest.raises(FvsError) as info:
        core.projects.create(clips=[n], range_name="third")
    assert info.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(FvsError) as info:
        core.projects.create(clips=[n, add_clip(core)], range_name="first")
    assert info.value.code == ErrorCode.SPEC_INVALID


def _shown(show: dict, cue: dict | None = None) -> dict:
    return merge_patch(SPEC, {"timeline": {"segments": [
        SPEC["timeline"]["segments"][0],
        {"clip": 1, "show": show, "cue": cue or {"until": "end"}}]}})


def test_a_segment_shows_a_marked_moment_at_a_chosen_time(core: Core) -> None:
    voiced_project(core, [add_clip(core, duration_s=20)])
    core.marks.save(1, set_=[{"name": "The pour", "at": 9.0}])
    by_name = core.specs.save(1, spec=_shown({"mark": "the pour", "at": 2.5}), dry_run=True)
    seg = by_name["timeline"]["segments"][1]  # on screen from 1.5 s: the pour comes 1 s in
    assert (seg["src_in"], seg["moment_at"]) == (8.0, 2.5)
    by_time = core.specs.save(1, spec=_shown({"moment": 9.0, "after": 1.0}), dry_run=True)
    assert by_time["timeline"]["segments"][1]["src_in"] == 8.0
    assert "moment_at" not in by_name["timeline"]["segments"][0]
    saved = core.specs.save(1, spec=_shown({"mark": "the pour", "at": 2.5}))
    assert core.specs.current(core.projects.get_row(1))["spec"]["timeline"]["segments"][1][
        "show"] == {"mark": "the pour", "at": 2.5}
    core.marks.save(1, set_=[{"name": "the pour", "at": 9.4}])  # the mark is corrected
    again = core.specs.save(1, spec=_shown({"mark": "the pour", "at": 2.5}))
    assert again["version"] == saved["version"] + 1  # so it is another video
    assert again["timeline"]["segments"][1]["src_in"] == 8.4


@pytest.mark.parametrize("show, path, said", [
    ({"mark": "the splash", "at": 2.5}, "timeline.segments[1].show.mark", "it has: 'the pour'"),
    ({"mark": "the pour", "at": 1.0}, "timeline.segments[1].show", "on screen from 1.50"),
    ({"moment": 0.5, "after": 2.0}, "timeline.segments[1].show", "0.5 s into clip #1"),
    ({"mark": "the pour", "moment": 3, "at": 2}, "timeline.segments[1].show", "exactly one"),
    ({"mark": "the pour"}, "timeline.segments[1].show", "exactly one"),
])
def test_a_show_that_cannot_work_says_why(core: Core, show: dict, path: str,
                                          said: str) -> None:
    voiced_project(core, [add_clip(core, duration_s=20)])
    core.marks.save(1, set_=[{"name": "the pour", "at": 9.0}])
    r = core.specs.save(1, spec=_shown(show), dry_run=True)
    assert r["valid"] is False
    assert (r["errors"][0]["path"], said in r["errors"][0]["problem"]) == (path, True)


def test_in_and_show_together_are_refused(core: Core) -> None:
    voiced_project(core, [add_clip(core, duration_s=20)])
    spec = _shown({"moment": 9.0, "at": 2.5})
    spec["timeline"]["segments"][1]["in"] = 4
    r = core.specs.save(1, spec=spec, dry_run=True)
    assert r["errors"][0]["path"] == "timeline.segments[1].in"


def test_a_project_made_from_a_range_stays_inside_it(core: Core) -> None:
    n = add_clip(core, duration_s=90)
    _analysed(core, n, [(0, 30), (30, 60), (60, 90)])
    core.marks.save(n, set_=[{"name": "second", "from": 40, "to": 82}])
    proj = voiced_project(core, [n])
    with core.db.connect() as conn:
        conn.execute("UPDATE project_clips SET mark = 'second' WHERE project_id = ?",
                     (proj["id"],))
    (warning,) = core.specs.save(1, spec=SPEC, dry_run=True)["warnings"][:1]
    assert warning == ("timeline.segments[0] shows clip #1 at 0–1.5 s, outside the range "
                       "this project is made from, 'second' (40–82 s).")
    plan = core.planner.propose(1)
    assert plan["problems"] == [] and plan["timeline"]["warnings"] == []
    assert all(40 <= s["src_in"] and s["src_out"] <= 82 for s in plan["timeline"]["segments"])
