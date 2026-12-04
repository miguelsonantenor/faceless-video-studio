"""How FVS starts itself again, and where its tools are.

Run from source, FVS is ``python -m fvs``. Built as the Windows app it is one program,
``fvs.exe``, with FFmpeg in an ``ffmpeg`` folder beside it, so nothing has to be installed
or put on the PATH.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def self_command(*args: str) -> list[str]:
    """The command line that runs ``fvs <args>`` with this same installation."""
    return [sys.executable, *args] if FROZEN else [sys.executable, "-m", "fvs", *args]


def find_tool(name: str) -> str | None:
    """``ffmpeg`` or ``ffprobe``: the copy that ships with the app, else the PATH."""
    if FROZEN:
        suffix = ".exe" if sys.platform == "win32" else ""
        bundled = Path(sys.executable).parent / "ffmpeg" / f"{name}{suffix}"
        if bundled.is_file():
            return str(bundled)
    return shutil.which(name)
