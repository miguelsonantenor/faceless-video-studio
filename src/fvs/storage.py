"""How much disk FVS uses and what can safely be freed (the Storage card in Settings).

Two things are removed here, never anything else: renders no project uses any more, and
what deleted projects left behind (``leftovers``). The creator's clips, exported videos
and every project's current render are counted, never touched.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from fvs.core import Core
from fvs.projects import folder_bytes

_CLIP_CACHE = re.compile(r"[0-9a-f]{64}")


def _size(path: Path) -> int:
    return folder_bytes(path) if path.is_dir() else path.stat().st_size


def leftovers(core: Core) -> tuple[list[Path], list[str]]:
    """What is still on disk for projects that are gone, and the keys of the sentence
    audio among it: project folders without a project (one stays when a file in it was
    open during the delete), sentence audio no voiceover uses, transcripts of media that
    is gone, and the analysis of clips no longer in the library."""
    workspace = core.config.folders.expanded().workspace
    with core.db.connect() as conn:
        kept = {core.projects.folder(dict(r)).name for r in conn.execute(
            "SELECT * FROM projects")}
        voiceovers = conn.execute("SELECT audio_path, timings_path FROM voiceovers").fetchall()
        sentences = conn.execute("SELECT * FROM voice_sentences").fetchall()
        videos = [r[0] for r in conn.execute(
            "SELECT path FROM clips UNION ALL SELECT path FROM inspiration_videos "
            "UNION ALL SELECT path FROM renders")]
        hashes = {r[0] for r in conn.execute(
            "SELECT content_hash FROM clips UNION SELECT content_hash FROM "
            "inspiration_videos")}
    found = [d for d in (workspace / "projects").iterdir()
             if d.is_dir() and d.name not in kept]

    used: set[str] = set()
    for v in voiceovers:
        timings = Path(v["timings_path"])
        if timings.is_file():
            used.update(json.loads(timings.read_text(encoding="utf-8")).get("cache_keys", []))
    keys = [s["cache_key"] for s in sentences if s["cache_key"] not in used]
    current = {s["cache_key"] for s in sentences} - set(keys)
    found += [f for f in (workspace / "voice").iterdir()
              if f.is_file() and f.stem not in current]

    media = [Path(p) for p in videos] + [Path(v["audio_path"]) for v in voiceovers]
    found += core.renders.transcripts.stale(media)
    found += [d for d in (workspace / "cache").iterdir()
              if d.is_dir() and _CLIP_CACHE.fullmatch(d.name) and d.name not in hashes]
    return found, keys


def sweep(core: Core) -> dict[str, Any]:
    """Remove the leftovers for good. A file another program holds open stays for the
    next time."""
    found, keys = leftovers(core)
    removed = freed = 0
    for path in found:
        size = _size(path)
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
        if not path.exists():
            removed += 1
            freed += size
    with core.db.transaction() as conn:
        conn.executemany("DELETE FROM voice_sentences WHERE cache_key = ?",
                         [(k,) for k in keys])
    return {"removed": removed, "bytes": freed,
            "summary": f"Removed {removed} leftover file(s) and folder(s) of deleted "
                       f"projects, freeing {freed / 1e6:.0f} MB."}


def delete_projects(core: Core, refs: list[int | str]) -> dict[str, Any]:
    """Delete projects and everything that was cached only for them."""
    out = core.projects.delete_many(refs)
    if out["deleted"]:
        swept = sweep(core)
        out["bytes"] += swept["bytes"]
        if swept["removed"]:
            out["summary"] += (f" Their cached files went too ({swept['removed']} "
                               f"item(s), {swept['bytes'] / 1e6:.0f} MB).")
    return out


def usage(core: Core) -> dict[str, Any]:
    folders = core.config.folders.expanded()
    with core.db.connect() as conn:
        old = [Path(r["path"]) for r in conn.execute(
            "SELECT r.path FROM renders r JOIN projects p ON p.id = r.project_id "
            "WHERE r.id IS NOT p.render_id")]
    old_bytes = sum(f.stat().st_size for p in old for f in (p, p.with_suffix(".jpg"))
                    if f.is_file())
    left = leftovers(core)[0]
    return {
        "folders": [{"name": name, "path": str(path), "bytes": folder_bytes(path)}
                    for name, path in (("workspace", folders.workspace),
                                       ("output", folders.output), ("input", folders.input),
                                       ("inspiration", folders.inspiration))],
        "old_renders": {"count": len(old), "bytes": old_bytes},
        "leftovers": {"count": len(left), "bytes": sum(_size(p) for p in left)},
        "free_bytes": shutil.disk_usage(folders.workspace).free,
    }


def clean(core: Core) -> dict[str, Any]:
    out = core.renders.prune()
    swept = sweep(core)
    if swept["removed"]:
        out = {**out, "leftovers": swept["removed"], "bytes": out["bytes"] + swept["bytes"],
               "summary": f"{out['summary']} {swept['summary']}"}
    if out["renders"] or swept["removed"]:
        core.activity.add(out["summary"], source="creator")
    return out
