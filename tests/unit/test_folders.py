"""Changing the input, output and inspiration folders in Settings (REV-4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from fvs.config import load_config, save_config
from fvs.core import Core
from fvs.errors import FvsError
from fvs.pathguard import Area
from tests.conftest import make_project


def _refused(core: Core, **changes: str) -> str:
    before = core.config.folders
    with pytest.raises(FvsError) as err:
        core.change_folders(changes)
    assert core.config.folders == before == load_config(core.home).folders
    return err.value.message


def test_new_folders_are_used_at_once_and_kept(core: Core, tmp_path: Path) -> None:
    new = {name: tmp_path / "new" / name for name in ("input", "output", "inspiration")}
    for name in ("input", "inspiration"):
        new[name].mkdir(parents=True)
    workspace = core.config.folders.workspace

    core.change_folders({name: f'"{path}"' for name, path in new.items()})  # quotes: pasted
    assert core.guard.roots[Area.INPUT] == new["input"].resolve()
    assert core.library.scan().folder == str(new["input"])
    assert core.exporter.output == new["output"] and new["output"].is_dir()
    assert core.inspiration.scan()[0]["folder"] == str(new["inspiration"])

    saved = load_config(core.home).folders
    assert (saved.input, saved.output, saved.inspiration, saved.workspace) == (
        new["input"], new["output"], new["inspiration"], workspace)


def test_folders_that_will_not_do_are_refused(core: Core, tmp_path: Path) -> None:
    folders = core.config.folders
    (tmp_path / "a-file").write_text("x")
    assert "empty" in _refused(core, output="  ")
    assert "not a full path" in _refused(core, output="videos")
    assert "does not exist" in _refused(core, input=str(tmp_path / "typo"))
    assert "does not exist" in _refused(core, inspiration=str(tmp_path / "a-file"))
    assert "cannot write" in _refused(core, output=str(tmp_path / "a-file"))
    assert "overlap" in _refused(core, output=str(folders.input))
    assert "overlap" in _refused(core, output=str(folders.input / "done"))
    assert "overlap" in _refused(core, input=str(tmp_path / "FVS"))  # holds the workspace
    assert "Unknown folder: workspace" in _refused(core, workspace=str(tmp_path))
    assert "none given" in _refused(core)


def test_notes_stay_with_videos_copied_to_the_new_inspiration_folder(core: Core,
                                                                     tmp_path: Path) -> None:
    old, new = core.config.folders.inspiration, tmp_path / "examples"
    new.mkdir()
    for folder in (old, new):
        (folder / "a.mp4").write_bytes(b"one")
    core.inspiration.scan()
    core.inspiration.set_note("main", 1, "the hook")
    core.change_folders({"inspiration": str(new)})
    video = core.inspiration.scan()[0]["videos"][0]
    assert video["note"] == "the hook" and video["path"] == str(new / "a.mp4")


def test_fvs_starts_when_a_folders_drive_is_gone(core: Core, tmp_path: Path) -> None:
    """Settings must still open, and an unplugged drive must not erase the saved notes."""
    (core.config.folders.inspiration / "a.mp4").write_bytes(b"one")
    core.inspiration.scan()
    core.inspiration.set_note("main", 1, "the hook")
    (tmp_path / "gone").write_text("a file, so no folder can be made below it")
    gone = {name: tmp_path / "gone" / name for name in ("input", "output", "inspiration")}
    config = core.config.model_copy(
        update={"folders": core.config.folders.model_copy(update=gone)})
    save_config(config, core.home)

    again = Core.open(core.home, configure_logs=False)
    with pytest.raises(FvsError, match="cannot be reached"):
        again.inspiration.scan()
    assert again.inspiration.get("main")["videos"][0]["note"] == "the hook"
    assert again.exporter.latest(make_project(again)) is None
