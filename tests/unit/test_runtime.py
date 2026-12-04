"""Starting FVS again and finding FFmpeg, from source and as the built Windows app."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from fvs import runtime


def test_from_source_fvs_is_a_python_module() -> None:
    assert runtime.self_command("serve") == [sys.executable, "-m", "fvs", "serve"]


def test_the_built_app_is_one_program_with_ffmpeg_beside_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "fvs.exe"
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(runtime.shutil, "which", lambda name: f"/path/{name}")
    assert runtime.self_command("mcp") == [str(exe), "mcp"]
    assert runtime.find_tool("ffmpeg") == "/path/ffmpeg"  # not bundled: the PATH
    (tmp_path / "ffmpeg").mkdir()
    (tmp_path / "ffmpeg" / "ffmpeg.exe").write_bytes(b"")
    assert runtime.find_tool("ffmpeg") == str(tmp_path / "ffmpeg" / "ffmpeg.exe")
    assert runtime.find_tool("ffprobe") == "/path/ffprobe"
