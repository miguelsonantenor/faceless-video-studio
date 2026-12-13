"""Changing the folders the creator may choose: input, output and inspiration (REV-4).

The workspace is not one of them: it holds the database and everything FVS is working on.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from pathlib import Path

from fvs.config import Folders
from fvs.errors import ErrorCode, FvsError

CHANGEABLE = ("input", "output", "inspiration")


def with_changes(current: Folders, changes: Mapping[str, str]) -> Folders:
    """``current`` with the named folders replaced, or an ``FvsError`` when one will not do.

    A missing output folder is created. The other two must exist: FVS only reads them, so a
    missing one is a typing mistake."""
    unknown = set(changes) - set(CHANGEABLE)
    if unknown or not changes:
        raise FvsError(ErrorCode.SETTINGS_INVALID,
                       f"Unknown folder: {', '.join(sorted(unknown)) or 'none given'}.",
                       f"Use one of: {', '.join(CHANGEABLE)}.",
                       example='{"output": "D:/Videos/finished"}')
    new = current.expanded().model_copy(
        update={name: _absolute(name, str(text)) for name, text in changes.items()})
    for name in changes:
        _refuse_overlap(new, name)
    for name in changes:
        _check_usable(name, getattr(new, name))
    return new


def _absolute(name: str, text: str) -> Path:
    text = text.strip().strip('"').strip()  # Explorer's "Copy as path" adds quotes
    if not text:
        raise FvsError(ErrorCode.SETTINGS_INVALID, f"The {name} folder is empty.",
                       "Choose a folder, or type its full path.")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise FvsError(ErrorCode.SETTINGS_INVALID, f"{text!r} is not a full path.",
                       "Type the whole path, with the drive.", example="D:\\Videos\\clips")
    return path


def _refuse_overlap(folders: Folders, name: str) -> None:
    """A folder inside another would mix them up: an exported video found as a new clip, or
    files written into a folder FVS promises only to read."""
    path = getattr(folders, name).resolve()
    for other in Folders.model_fields:
        if other == name:
            continue
        other_path = getattr(folders, other).resolve()
        if path.is_relative_to(other_path) or other_path.is_relative_to(path):
            raise FvsError(
                ErrorCode.SETTINGS_INVALID,
                f"The {name} folder ({path}) and the {other} folder ({other_path}) overlap.",
                "Choose folders that are not the same and not inside each other.")


def _check_usable(name: str, path: Path) -> None:
    if name != "output":
        if not path.is_dir():
            raise FvsError(ErrorCode.SETTINGS_INVALID, f"The folder {path} does not exist.",
                           "Check the path, or create the folder first.")
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as exc:
        raise FvsError(ErrorCode.SETTINGS_INVALID, f"FVS cannot write in {path}: "
                       f"{exc.strerror or exc}.",
                       "Choose a folder on a connected drive that you can save files in.") from exc
