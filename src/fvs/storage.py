"""How much disk FVS uses and what can safely be freed (the Storage card in Settings).

Only one thing is ever removed here: renders no project uses any more. The creator's
clips, exported videos and every project's current render are counted, never touched.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from fvs.core import Core
from fvs.projects import folder_bytes


def usage(core: Core) -> dict[str, Any]:
    folders = core.config.folders.expanded()
    with core.db.connect() as conn:
        old = [Path(r["path"]) for r in conn.execute(
            "SELECT r.path FROM renders r JOIN projects p ON p.id = r.project_id "
            "WHERE r.id IS NOT p.render_id")]
    old_bytes = sum(f.stat().st_size for p in old for f in (p, p.with_suffix(".jpg"))
                    if f.is_file())
    return {
        "folders": [{"name": name, "path": str(path), "bytes": folder_bytes(path)}
                    for name, path in (("workspace", folders.workspace),
                                       ("output", folders.output), ("input", folders.input),
                                       ("inspiration", folders.inspiration))],
        "old_renders": {"count": len(old), "bytes": old_bytes},
        "free_bytes": shutil.disk_usage(folders.workspace).free,
    }


def clean(core: Core) -> dict[str, Any]:
    out = core.renders.prune()
    if out["renders"]:
        core.activity.add(out["summary"], source="creator")
    return out
