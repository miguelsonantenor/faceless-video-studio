"""Script versions (SCR-1–5, PRJ-5).

Each save is a new, never-changed version with its numbered sentences. Saving moves the
project to Scripted and marks an existing voiceover and render stale (DS 7). Saving the
same script again is a no-op, so a retried call never creates a duplicate version.
A field left out of a save (hook, post caption, hashtags, notes, title, language) keeps
its value from the version before; an empty value clears it. A save also says which
sentences repeat a line of other projects' scripts (``variety``).
"""

from __future__ import annotations

import json
import math
import statistics
import uuid
from typing import Any

from fvs.activity import ActivityLog, Source
from fvs.errors import ErrorCode, FvsError
from fvs.projects import Projects, next_state
from fvs.script import variety
from fvs.script.markup import Sentence, check_language, parse_script, without_directions
from fvs.script.numbers import spoken_units
from fvs.settings import SettingsService
from fvs.store import Database
from fvs.timeutil import now_iso
from fvs.voice.profiles import VoiceProfiles

HOOK_MAX_WORDS = 8
_FIELDS = ("title", "voiceover_text", "hook", "post_caption", "hashtags", "language", "notes")


PACE_SAMPLES = 30  # a voice's pace is learnt from its latest voiceovers
PACE_MIN_SAMPLES = 3


def estimate_seconds(sentences: list[Sentence], words_per_minute: int,
                     pace: float | None = None) -> float:
    """Words at the profile's rate, or, once the voice has made voiceovers, what it has
    to say (``spoken_units``) at the pace it really speaks (``pace``, seconds a unit)."""
    pauses = sum(s.pause_after_s for s in sentences)
    if pace is not None:
        return round(sum(spoken_units(without_directions(s.spoken)) for s in sentences)
                     * pace + pauses, 1)
    words = sum(s.word_count for s in sentences)
    return round(words * 60.0 / words_per_minute + pauses, 1)


def fit_of(seconds: float, settings: Any) -> str:
    v = settings.video
    if seconds < v.target_min_seconds:
        return "too_short"
    return "too_long" if seconds > v.target_max_seconds else "fits"


def fit_note(seconds: float, settings: Any, words_per_minute: int) -> str | None:
    """A plain sentence saying how far from the target length the script is."""
    v = settings.video
    target = f"the target is {v.target_min_seconds}–{v.target_max_seconds} s"
    if seconds < v.target_min_seconds:
        add = math.ceil((v.target_min_seconds - seconds) * words_per_minute / 60)
        return f"About {seconds:.0f} s; {target}. Add about {add} words."
    if seconds > v.target_max_seconds:
        cut = math.ceil((seconds - v.target_max_seconds) * words_per_minute / 60)
        return f"About {seconds:.0f} s; {target}. Cut about {cut} words."
    return None


def _hashtags(tags: list[str] | str | None) -> list[str]:
    if tags is None:
        return []
    items = tags.replace(",", " ").split() if isinstance(tags, str) else tags
    out = []
    for t in items:
        t = "#" + str(t).strip().lstrip("#").replace(" ", "")
        if len(t) > 1 and t not in out:
            out.append(t)
    return out


def _kept(new: str | None, previous: str | None) -> str | None:
    """A text field of a new version: left out keeps the last one, "" clears it."""
    return previous if new is None else new.strip() or None


def sentence_public(i: int, s: dict[str, Any]) -> dict[str, Any]:
    return {"i": i, "caption": s["caption_text"], "spoken": s["spoken_text"],
            "pause_after_s": s["pause_after_s"], "emphasis": json.loads(s["emphasis"])}


class ScriptService:
    def __init__(self, db: Database, projects: Projects, profiles: VoiceProfiles,
                 settings: SettingsService, activity: ActivityLog) -> None:
        self.db = db
        self.projects = projects
        self.profiles = profiles
        self.settings = settings
        self.activity = activity

    def save(self, project: int | str, *, voiceover: str, title: str | None = None,
             hook: str | None = None, post_caption: str | None = None,
             hashtags: list[str] | str | None = None, language: str | None = None,
             notes: str | None = None, voice: str | None = None,
             source: Source = "claude") -> dict[str, Any]:
        proj = self.projects.get_row(project)
        next_state(proj, "script_saved")  # refuse early, before any parsing work
        check_language(voiceover)
        sentences = parse_script(voiceover)
        previous = self.current(proj) if proj["script_v"] else {}
        hook = _kept(hook, previous.get("hook"))
        if hook and len(hook.split()) > HOOK_MAX_WORDS:
            raise FvsError(ErrorCode.SCRIPT_INVALID,
                           f"The hook has {len(hook.split())} words; it may have at most "
                           f"{HOOK_MAX_WORDS} (SCR-1).",
                           "Shorten the hook to 8 words or fewer.",
                           example='"hook": "This volcano makes its own lightning"')
        profile = self.profiles.get(voice)
        settings = self.settings.get()
        est = estimate_seconds(sentences, profile.words_per_minute, self.pace(profile.alias))
        if est > settings.video.max_seconds:
            cut = math.ceil((est - settings.video.max_seconds) * profile.words_per_minute / 60)
            raise FvsError(ErrorCode.SCRIPT_TOO_LONG,
                           f"The voiceover would last about {est:.0f} s, longer than the "
                           f"maximum of {settings.video.max_seconds} s. Nothing was saved.",
                           f"Cut about {cut} words, then save again.")

        fields = {
            "title": (title or previous.get("title") or proj["title"]).strip(),
            "voiceover_text": voiceover.strip(),
            "hook": hook,
            "post_caption": _kept(post_caption, previous.get("post_caption")),
            "hashtags": json.dumps(_hashtags(
                previous.get("hashtags") if hashtags is None else hashtags)),
            "language": language or previous.get("language") or profile.language,
            "notes": _kept(notes, previous.get("notes")),
        }
        with self.db.transaction() as conn:
            proj = self.projects.get_row(proj["id"], conn)
            current = None
            if proj["script_v"]:
                current = conn.execute(
                    "SELECT * FROM script_versions WHERE project_id = ? AND version = ?",
                    (proj["id"], proj["script_v"])).fetchone()
            if current is not None and all(current[k] == fields[k] for k in _FIELDS):
                unchanged, version = True, proj["script_v"]
            else:
                unchanged = False
                version = conn.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM script_versions "
                    "WHERE project_id = ?", (proj["id"],)).fetchone()[0]
                sv_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO script_versions (id, project_id, version, title, "
                    "voiceover_text, hook, post_caption, hashtags, language, notes, "
                    "est_seconds, author, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "?, ?, ?, ?)",
                    (sv_id, proj["id"], version, *(fields[k] for k in _FIELDS), est,
                     "creator" if source == "creator" else "claude", now_iso()))
                conn.executemany(
                    "INSERT INTO sentences (script_version_id, i, spoken_text, caption_text, "
                    "pause_after_s, emphasis, tokens) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(sv_id, i, s.spoken, s.caption, s.pause_after_s, json.dumps(s.emphasis),
                      json.dumps(s.groups, ensure_ascii=False))
                     for i, s in enumerate(sentences, 1)])
                stale = tuple(part for part, col in (("voiceover", "voiceover_id"),
                                                     ("render", "render_id")) if proj[col])
                self.projects.advance(conn, proj, "script_saved",
                                      fields={"script_v": version}, stale_add=stale)

        fit = fit_of(est, settings)
        note = fit_note(est, settings, profile.words_per_minute)
        warnings = [note] if note else []
        if not hook:
            warnings.append("No hook: add one of 8 words or fewer to show in the first "
                            "seconds (CAP-4).")
        summary = (f"Script v{version} for #{proj['number']} is unchanged."
                   if unchanged else
                   f"Saved script v{version} for #{proj['number']} “{fields['title']}”: "
                   f"{len(sentences)} sentences, about {est:.0f} s"
                   f" ({fit.replace('_', ' ')}).")
        if not unchanged:
            self.activity.add(summary, source=source, project_id=proj["id"],
                              tool="fvs_script_save" if source == "claude" else None)
        script = self.current(self.projects.get_row(proj["id"]))
        repeats, latest = self.repeats(proj["id"], fields["title"],
                                       [without_directions(s.spoken) for s in sentences])
        warnings += [variety.warning(r, latest) for r in repeats]
        return {**script, "unchanged": unchanged, "fit": fit, "repeats": repeats,
                "target": {"min_seconds": settings.video.target_min_seconds,
                           "max_seconds": settings.video.target_max_seconds,
                           "hard_max_seconds": settings.video.max_seconds},
                "warnings": warnings, "summary": summary}

    def repeats(self, project_id: str, title: str,
                lines: list[str]) -> tuple[list[dict[str, Any]], int]:
        """The sentences of a script that other projects' current scripts already say
        (see ``variety``), and how many of the latest scripts it was held against."""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT p.id, p.number, sv.title, s.spoken_text FROM projects p "
                "JOIN script_versions sv ON sv.project_id = p.id AND sv.version = "
                "p.script_v JOIN sentences s ON s.script_version_id = sv.id "
                "WHERE p.id != ? ORDER BY sv.created_at DESC, p.number DESC, s.i",
                (project_id,)).fetchall()
            shared = {r[0] for r in conn.execute(
                "SELECT DISTINCT project_id FROM project_clips WHERE clip_id IN "
                "(SELECT clip_id FROM project_clips WHERE project_id = ?)",
                (project_id,))}
        scripts: dict[int, list[str]] = {}
        same: set[int] = set()
        for r in rows:
            scripts.setdefault(r["number"], []).append(without_directions(r["spoken_text"]))
            if r["id"] in shared or variety.subject(r["title"]) == variety.subject(title):
                same.add(r["number"])
        latest = dict(list(scripts.items())[:variety.WINDOW])
        return variety.check(lines, {n: scripts[n] for n in same}, latest), len(latest)

    def pace(self, voice_alias: str) -> float | None:
        """Seconds per spoken unit over the voice's latest voiceovers (the median), or
        None while it has made too few. The profile's words a minute is only a guess;
        measured this way the estimate lands within a few percent of the real length."""
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT v.id, v.duration_s, s.spoken_text, s.pause_after_s FROM "
                "(SELECT * FROM voiceovers WHERE voice_alias = ? ORDER BY created_at DESC "
                "LIMIT ?) v JOIN script_versions sv ON sv.project_id = v.project_id AND "
                "sv.version = v.script_version JOIN sentences s ON "
                "s.script_version_id = sv.id", (voice_alias, PACE_SAMPLES)).fetchall()
        said: dict[str, list[float]] = {}
        for r in rows:
            total = said.setdefault(r["id"], [r["duration_s"], 0.0])
            total[0] -= r["pause_after_s"]
            total[1] += spoken_units(without_directions(r["spoken_text"]))
        paces = [seconds / units for seconds, units in said.values() if units]
        return statistics.median(paces) if len(paces) >= PACE_MIN_SAMPLES else None

    def current(self, proj: dict[str, Any]) -> dict[str, Any]:
        """The project's current script version with its sentences."""
        if not proj["script_v"]:
            raise FvsError(ErrorCode.NOT_FOUND,
                           f"Project #{proj['number']} has no script yet.",
                           "Save one with fvs_script_save.")
        with self.db.connect() as conn:
            row = dict(conn.execute(
                "SELECT * FROM script_versions WHERE project_id = ? AND version = ?",
                (proj["id"], proj["script_v"])).fetchone())
            sents = conn.execute("SELECT * FROM sentences WHERE script_version_id = ? "
                                 "ORDER BY i", (row["id"],)).fetchall()
        return {
            "project": proj["number"], "version": row["version"], "title": row["title"],
            "voiceover": row["voiceover_text"], "hook": row["hook"],
            "post_caption": row["post_caption"], "hashtags": json.loads(row["hashtags"]),
            "language": row["language"], "notes": row["notes"], "author": row["author"],
            "est_seconds": row["est_seconds"],
            "sentences": [sentence_public(s["i"], dict(s)) for s in sents],
        }

    def sentences_for_voice(self, proj: dict[str, Any]) -> list[dict[str, Any]]:
        """The current version's sentences with their token groups, for the voice."""
        self.current(proj)  # NOT_FOUND when there is no script
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT s.* FROM sentences s JOIN script_versions v "
                "ON v.id = s.script_version_id WHERE v.project_id = ? AND v.version = ? "
                "ORDER BY s.i", (proj["id"], proj["script_v"])).fetchall()
        return [{"i": r["i"], "spoken": r["spoken_text"], "caption": r["caption_text"],
                 "pause_after_s": r["pause_after_s"], "groups": json.loads(r["tokens"])}
                for r in rows]
