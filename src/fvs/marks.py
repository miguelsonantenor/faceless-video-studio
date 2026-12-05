"""Marks on clips: named moments and named ranges.

A moment is one time in the clip ("the pour", 31.4 s); a range is a part of it ("second
product", 40–82 s). An Edit Spec can show a moment by name at a chosen time of the video,
and a project can be made from one range of a long recording, so the same clip gives
several videos without anyone keeping the times by hand.
"""

from __future__ import annotations

from typing import Any

from fvs.activity import ActivityLog, Source
from fvs.errors import ErrorCode, FvsError
from fvs.library import Library
from fvs.store import Database
from fvs.timeutil import now_iso

NAME_MAX = 40
NOTE_MAX = 200
MIN_RANGE_S = 1.0
EXAMPLE = ('{"clip": 7, "set": [{"name": "the pour", "at": 31.4}, '
           '{"name": "second product", "from": 40, "to": 82}]}')


def mark_public(row: Any) -> dict[str, Any]:
    r = dict(row)
    out: dict[str, Any] = {"name": r["name"]}
    if r["end_s"] is None:
        out["at"] = r["start_s"]
    else:
        out |= {"from": r["start_s"], "to": r["end_s"]}
    if r["note"]:
        out["note"] = r["note"]
    return out


def _bad(problem: str, fix: str) -> FvsError:
    return FvsError(ErrorCode.SPEC_INVALID, problem, fix, example=EXAMPLE)


def _row(clip: dict[str, Any], item: dict[str, Any]) -> tuple[str, float, float | None, str | None]:
    """(name, start, end or None, note) from one mark as given, checked against the clip."""
    name = str(item.get("name") or "").strip()
    if not name or len(name) > NAME_MAX:
        raise _bad(f"A mark needs a name of 1 to {NAME_MAX} characters.", "Give it a short name.")
    unknown = set(item) - {"name", "at", "from", "to", "note"}
    if unknown:
        raise _bad(f"Mark {name!r} has unknown field(s): {', '.join(sorted(unknown))}.",
                   'Use "at" for a moment, or "from" and "to" for a range.')
    moment, both = item.get("at") is not None, [item.get("from"), item.get("to")]
    if moment == any(v is not None for v in both) or (not moment and None in both):
        raise _bad(f"Mark {name!r} needs either \"at\" or both \"from\" and \"to\".",
                   'Use "at" for a moment, or "from" and "to" for a range.')
    duration = float(clip["duration_s"] or 0)
    start, end = (float(item["at"]), None) if moment else (float(both[0]), float(both[1]))
    last = start if end is None else end
    if start < 0 or last > duration + 0.05:
        raise _bad(f"Mark {name!r} lies outside clip #{clip['number']} ({duration:.1f} s).",
                   f"Use times from 0 to {duration:.1f}.")
    if end is not None and end - start < MIN_RANGE_S:
        raise _bad(f"Range {name!r} is shorter than {MIN_RANGE_S:g} s.",
                   'Give a longer range, or mark a moment with "at".')
    note = str(item.get("note") or "").strip()[:NOTE_MAX] or None
    return name, round(start, 3), None if end is None else round(min(end, duration), 3), note


class Marks:
    def __init__(self, db: Database, library: Library, activity: ActivityLog) -> None:
        self.db = db
        self.library = library
        self.activity = activity

    def of(self, clip_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Each clip's marks in time order; a range also lists the projects made from it."""
        if not clip_ids:
            return {}
        marks = ",".join("?" * len(clip_ids))
        with self.db.connect() as conn:
            rows = conn.execute(f"SELECT * FROM clip_marks WHERE clip_id IN ({marks}) "
                                "ORDER BY start_s, name", clip_ids).fetchall()
            used = conn.execute(
                "SELECT pc.clip_id, pc.mark, p.number FROM project_clips pc "
                "JOIN projects p ON p.id = pc.project_id "
                f"WHERE pc.mark IS NOT NULL AND pc.clip_id IN ({marks}) ORDER BY p.number",
                clip_ids).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            mark = mark_public(r)
            if "from" in mark:
                mark["projects"] = [u["number"] for u in used if u["clip_id"] == r["clip_id"]
                                    and u["mark"].lower() == r["name"].lower()]
            out.setdefault(r["clip_id"], []).append(mark)
        return out

    def save(self, clip_ref: int | str, *, set_: list[dict[str, Any]] | None = None,
             remove: list[str] | None = None, source: Source = "claude") -> dict[str, Any]:
        """Add or replace the marks in ``set_`` (by name), delete those in ``remove``."""
        clip = self.library.get_row(clip_ref)
        rows = [_row(clip, item) for item in set_ or []]
        at = now_iso()
        with self.db.transaction() as conn:
            for name in remove or []:
                conn.execute("DELETE FROM clip_marks WHERE clip_id = ? AND name = ?",
                             (clip["id"], name.strip()))
            for name, start, end, note in rows:
                conn.execute(
                    "INSERT INTO clip_marks (clip_id, name, start_s, end_s, note, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (clip_id, name) DO UPDATE SET "
                    "name = excluded.name, start_s = excluded.start_s, end_s = excluded.end_s, "
                    "note = excluded.note", (clip["id"], name, start, end, note, at))
        marks = self.of([clip["id"]]).get(clip["id"], [])
        summary = f"Clip #{clip['number']} has {len(marks)} mark(s)."
        if rows or remove:
            self.activity.add(f"Changed the marks of clip #{clip['number']}; it now has "
                              f"{len(marks)}.", source=source,
                              tool="fvs_clip_marks" if source == "claude" else None)
        return {"clip": clip["number"], "marks": marks, "summary": summary}
