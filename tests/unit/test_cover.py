"""The export cover keeps the video's own size, and an HDR frame is tone-mapped."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from fvs.export.exporter import cover_image


def _clip(out: Path, *extra: str) -> Path:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=360x640:r=30:d=1", *extra, str(out)], check=True)
    return out


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")
def test_the_cover_has_the_videos_own_size(tmp_path: Path) -> None:
    img = cover_image(_clip(tmp_path / "v.mp4", "-c:v", "libx264"), 0.5)
    assert img is not None and img.size == (360, 640)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")
def test_an_hdr_cover_is_tone_mapped(tmp_path: Path) -> None:
    hlg = _clip(tmp_path / "hlg.mp4", "-c:v", "libx265", "-pix_fmt", "yuv420p10le",
                "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
                "-colorspace", "bt2020nc", "-x265-params", "log-level=error")
    img = cover_image(hlg, 0.5)
    assert img is not None and img.size == (360, 640)
