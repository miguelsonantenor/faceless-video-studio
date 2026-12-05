"""Projects and their lifecycle (PRJ-1–3, DS 7, BUILD_PLAN 4.1).

A project is one video to publish. Its state follows the 10-state lifecycle; every
service moves it through ``Projects.advance`` so the rules live in one place. Failure is
a flag (``failed``, ``last_error``), never a state. ``stale_flags`` lists the parts that
no longer match the current script or spec ("voiceover", "render").
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from fvs.activity import ActivityLog, Source
from fvs.errors import ErrorCode, FvsError
from fvs.library import Library, title_from_name
from fvs.timeutil import now_iso

STATE_LABELS = {"new": "New", "scripted": "Scripted", "voiced": "Voiced",
                "planned": "Planned", "rendering": "Rendering", "claude_check": "Claude check",
                "in_review": "In review", "changes_requested": "Changes requested",
                "exported": "Exported", "skipped": "Skipped"}

_WORKING = ("scripted", "voiced", "planned", "rendering", "claude_check", "in_review",
            "changes_requested")

# event -> {from state: to state}. A state missing from an event's map refuses the event.
TRANSITIONS: dict[str, dict[str, str]] = {
    # A new script from any state up to In review returns to Scripted (DS 7, going back).
    "script_saved": {s: "scripted" for s in ("new", *_WORKING)},
    # A new voiceover: Scripted → Voiced; once a spec exists the project needs a new
    # render, so later states return to Planned.
    "voiceover_made": {"scripted": "voiced", "voiced": "voiced",
                       **{s: "planned" for s in _WORKING[2:]}},
    "spec_saved": {s: "planned" for s in _WORKING[1:]},
    "render_started": {"planned": "rendering", "rendering": "rendering"},  # retry after a fail
    "render_done": {"rendering": "claude_check"},
    "render_cancelled": {"rendering": "planned"},
    "ready": {"claude_check": "in_review"},
    "approve": {"in_review": "exported"},
    "reject": {"in_review": "changes_requested"},
    # Skip from any state before Exported; reopening a skipped project puts it back
    # where its saved work allows (see ``resume_state``).
    "skip": {s: "skipped" for s in ("new", *_WORKING)},
    "reopen": {"skipped": "new", "exported": "planned"},
}

EVENT_WORDS = {"script_saved": "save a script", "voiceover_made": "make a voiceover",
               "spec_saved": "save an Edit Spec", "render_started": "start a render",
               "render_done": "finish a render", "render_cancelled": "cancel a render",
               "ready": "mark it ready",
               "approve": "approve it", "reject": "reject it", "skip": "skip it",
               "reopen": "reopen it"}


def slugify(title: str, max_len: int = 50) -> str:
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].rstrip("-") or "video"


def next_state(project: dict[str, Any], event: str) -> str:
    """The state after ``event``, or WRONG_STATE explaining what to do instead."""
    state = project["state"]
    to = TRANSITIONS[event].get(state)
    if to is not None:
        return to
    ref = f"#{project['number']}"
    fix = {
        "exported": f"Reopen {ref} first (fvs_project_review with decision 'reopen').",
        "skipped": f"Reopen {ref} first (fvs_project_review with decision 'reopen').",
        "new": f"Save a script for {ref} first with fvs_script_save.",
        "scripted": f"Make the voiceover for {ref} first with fvs_voiceover_generate.",
        "voiced": f"Save an Edit Spec for {ref} first with fvs_edit_save.",
    }.get(state, f"Check {ref}'s state with fvs_project_get.")
    raise FvsError(ErrorCode.WRONG_STATE,
                   f"Project {ref} is {STATE_LABELS[state]}, so you cannot "
                   f"{EVENT_WORDS[event]} now.", fix)


def resume_state(row: dict[str, Any]) -> str:
    """Where a reopened skipped project continues: as far as its saved work goes."""
    voiced = row["voiceover_id"] and "voiceover" not in json.loads(row["stale_flags"])
    if voiced and row["spec_v"]:
        return "planned"
    if voiced:
        return "voiced"
    return "scripted" if row["script_v"] else "new"


def folder_bytes(path: Path) -> int:
    """The size of everything under ``path`` (0 when it is not there)."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass  # removed while we were counting
    return total


def project_public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"], "number": row["number"], "title": row["title"],
        "slug": row["slug"], "series": row["series"], "part": row["part"],
        "state": row["state"], "template": row["template"], "guideline": row["guideline"],
        "script_version": row["script_v"], "voiceover_id": row["voiceover_id"],
        "spec_version": row["spec_v"], "render_id": row["render_id"],
        "failed": bool(row["failed"]),
        "last_error": json.loads(row["last_error"]) if row["last_error"] else None,
        "stale": json.loads(row["stale_flags"]),
    }


class Projects:
    def __init__(self, db: Any, library: Library, activity: ActivityLog,
                 workspace: Path) -> None:
        self.db = db
        self.library = library
        self.activity = activity
        self.workspace = workspace

    def folder(self, project: dict[str, Any]) -> Path:
        """``workspace/projects/<NN>-<slug>`` (DS 6.2)."""
        return self.workspace / "projects" / f"{project['number']:02d}-{project['slug']}"

    def _remove(self, proj: dict[str, Any]) -> tuple[int, bool]:
        """Take a project out of the database and its folder off the disk: (bytes freed,
        whether the folder is still there because another program holds a file open)."""
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE project_id = ? AND state IN "
                            "('queued', 'running')", (proj["id"],)).fetchone():
                raise FvsError(ErrorCode.WRONG_STATE,
                               f"Project #{proj['number']} has work running.",
                               "Wait for it to finish, or cancel its job first.")
            conn.execute("DELETE FROM projects WHERE id = ?", (proj["id"],))
        folder = self.folder(proj)
        before = folder_bytes(folder)
        shutil.rmtree(folder, ignore_errors=True)
        return before - folder_bytes(folder), folder.exists()

    def delete(self, ref: int | str, *, source: Source = "creator") -> dict[str, Any]:
        """Remove a project for good: its scripts, voiceover, edits and renders. A video
        already exported stays in the output folder; the clips are never touched."""
        proj = self.get_row(ref)
        freed, left = self._remove(proj)
        summary = (f"Deleted project #{proj['number']} “{proj['title']}”, freeing "
                   f"{freed / 1e6:.0f} MB.")
        if left:
            summary += (" A file in its folder is open in another program, so the folder "
                        f"is still there: {self.folder(proj)}")
        self.activity.add(summary, source=source)
        return {"project": proj["number"], "bytes": freed, "summary": summary}

    def delete_many(self, refs: list[int | str], *,
                    source: Source = "creator") -> dict[str, Any]:
        """Remove several projects at once. One that cannot go (work running, or not
        found) is left as it is and named with the reason."""
        deleted: list[int] = []
        kept: list[dict[str, Any]] = []
        folders: list[str] = []
        freed = 0
        for ref in refs:
            try:
                proj = self.get_row(ref)
                gone, left = self._remove(proj)
            except FvsError as exc:
                kept.append({"project": ref, "why": exc.message})
                continue
            deleted.append(proj["number"])
            freed += gone
            if left:
                folders.append(str(self.folder(proj)))
        summary = f"Deleted {len(deleted)} project(s), freeing {freed / 1e6:.0f} MB."
        if kept:
            summary += f" {len(kept)} could not be deleted: {kept[0]['why']}"
        if folders:
            summary += (f" {len(folders)} folder(s) are still there because a file is open "
                        f"in another program, the first: {folders[0]}")
        if deleted:
            self.activity.add(summary, source=source)
        return {"deleted": deleted, "kept": kept, "folders_left": folders, "bytes": freed,
                "summary": summary}

    def create(self, *, clips: list[int | str], title: str | None = None,
               series: str | None = None, part: int | None = None,
               template: str | None = None, guideline: str | None = None,
               range_name: str | None = None, source: Source = "claude") -> dict[str, Any]:
        """One project from one or more clips (PRJ-1, PRJ-2, PRJ-3). ``guideline`` is the
        inspiration set whose written guideline the video follows, when one is named;
        ``range_name`` is the marked range of its one clip the video is made from."""
        if not clips:
            raise FvsError(ErrorCode.NOT_FOUND, "A project needs at least one clip.",
                           "Pass the clip numbers from fvs_library_scan, e.g. clips=[3].")
        rows = [self.library.get_row(c) for c in clips]
        ids = list(dict.fromkeys(r["id"] for r in rows))
        title = (title or title_from_name(rows[0]["file_name"])).strip()
        at = now_iso()
        if range_name is not None and len(ids) != 1:
            raise FvsError(ErrorCode.SPEC_INVALID, "A range belongs to one clip.",
                           "Make the project from one clip, or leave the range out.")
        with self.db.transaction() as conn:
            if range_name is not None:
                found = conn.execute(
                    "SELECT name FROM clip_marks WHERE clip_id = ? AND name = ? "
                    "AND end_s IS NOT NULL", (ids[0], range_name.strip())).fetchone()
                if found is None:
                    raise FvsError(
                        ErrorCode.NOT_FOUND,
                        f"Clip #{rows[0]['number']} has no range called {range_name!r}.",
                        "List its marks with fvs_clip_marks, or add the range there first.")
                range_name = found["name"]
            number = conn.execute(
                "SELECT COALESCE(MAX(number), 0) + 1 FROM projects").fetchone()[0]
            pid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO projects (id, number, title, slug, series, part, template, "
                "guideline, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, number, title, slugify(title), series, part, template, guideline,
                 at, at))
            conn.executemany(
                "INSERT INTO project_clips (project_id, clip_id, position, mark) "
                "VALUES (?, ?, ?, ?)", [(pid, cid, i, range_name) for i, cid in enumerate(ids)])
            row = dict(conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())
        clip_refs = ", ".join(f"#{r['number']}" for r in rows)
        self.activity.add(f"Created project #{number} “{title}” from clip {clip_refs}.",
                          source=source, project_id=pid,
                          tool="fvs_project_create" if source == "claude" else None)
        return project_public(row)

    def get_row(self, ref: int | str, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
        """A project by number (3, "3", "#3") or ID."""
        text = str(ref).strip().lstrip("#")
        query, arg = (("SELECT * FROM projects WHERE number = ?", int(text))
                      if text.isdigit() else ("SELECT * FROM projects WHERE id = ?", text))
        if conn is not None:
            row = conn.execute(query, (arg,)).fetchone()
        else:
            with self.db.connect() as c:
                row = c.execute(query, (arg,)).fetchone()
        if row is None:
            raise FvsError(ErrorCode.NOT_FOUND, f"There is no project {ref!r}.",
                           "Call fvs_projects_list to see the projects and their numbers.")
        return dict(row)

    def clips(self, project_id: str) -> list[dict[str, Any]]:
        """The project's clips in order. One the project uses a marked range of also has
        ``mark``, ``range_from`` and ``range_to``; for the others these are None."""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT c.*, pc.mark AS mark, m.start_s AS range_from, m.end_s AS range_to "
                "FROM project_clips pc JOIN clips c ON c.id = pc.clip_id "
                "LEFT JOIN clip_marks m ON m.clip_id = pc.clip_id AND m.name = pc.mark "
                "AND m.end_s IS NOT NULL "
                "WHERE pc.project_id = ? ORDER BY pc.position", (project_id,)).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def advance(conn: sqlite3.Connection, project: dict[str, Any], event: str, *,
                fields: dict[str, Any] | None = None, stale_add: tuple[str, ...] = (),
                stale_remove: tuple[str, ...] = ()) -> str:
        """Move a project on ``event`` inside the caller's transaction; returns the state."""
        state = next_state(project, event)
        stale = set(json.loads(project["stale_flags"]))
        stale = (stale | set(stale_add)) - set(stale_remove)
        values = {"state": state, "stale_flags": json.dumps(sorted(stale)),
                  "updated_at": now_iso(), **(fields or {})}
        sets = ", ".join(f"{k} = ?" for k in values)
        conn.execute(f"UPDATE projects SET {sets} WHERE id = ?",
                     (*values.values(), project["id"]))
        return state
