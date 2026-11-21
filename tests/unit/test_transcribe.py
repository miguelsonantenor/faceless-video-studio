"""Whisper: the device it picks, and the helper process that holds the model.

The helper exists so the CUDA libraries, which can never be unloaded from a process,
never load into the core: it ends after a few idle minutes, at once on a cancel, and
when FVS stops.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from pathlib import Path

import ctranslate2
import faster_whisper
import pytest

from fvs.analyze import transcribe, whisper_worker
from fvs.analyze.transcribe import CPU, GPU, Whisper
from fvs.analyze.whisper_worker import Engine, probe
from fvs.errors import FvsError
from fvs.jobs import JobCancelled

FAKE = Path(__file__).resolve().parents[1] / "fake_whisper_worker.py"


@pytest.fixture(autouse=True)
def fresh_device(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("PATH", whisper_worker.os.environ.get("PATH", ""))  # restored after
    real = transcribe.best_device  # a test may swap it for a plain function
    real.cache_clear()
    yield
    real.cache_clear()


# ---- the device (in the helper) ------------------------------------------------------

def test_no_nvidia_gpu_means_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    assert probe() is CPU


@pytest.mark.skipif(sys.platform != "win32", reason="DLL loading is Windows-only")
def test_missing_cuda_libraries_mean_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_dll(name: str) -> None:
        raise OSError(f"{name} not found")

    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    monkeypatch.setattr(whisper_worker.ctypes, "WinDLL", no_dll)
    assert probe() is CPU


def test_the_core_asks_a_helper_for_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe runs in its own process, so CUDA never loads into the core."""
    calls: list[list[str]] = []

    def run(cmd: list[str], **kw: object) -> object:
        calls.append(cmd)
        return type("R", (), {"returncode": 0, "stdout": "some warning\ncuda\n"})()

    monkeypatch.setattr(transcribe.subprocess, "run", run)
    assert transcribe.best_device() is GPU
    assert transcribe.best_device() is GPU  # asked once
    assert calls == [[*transcribe.WORKER, "probe"]]


def test_a_failing_probe_means_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcribe.subprocess, "run", lambda *a, **k: type(
        "R", (), {"returncode": 1, "stdout": ""})())
    assert transcribe.best_device() is CPU


# ---- the model (in the helper) -------------------------------------------------------

def test_gpu_load_failure_falls_back_to_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: list[tuple[str, str]] = []

    class FakeModel:
        def __init__(self, path: str, *, device: str, compute_type: str) -> None:
            if device == "cuda":
                raise RuntimeError("CUDA failed with error out of memory")
            loaded.append((device, compute_type))

    monkeypatch.setattr(whisper_worker, "probe", lambda: GPU)
    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeModel)
    device, warning = Engine("model").load(gpu=True)
    assert loaded == [("cpu", "int8")] and device is CPU
    assert warning is not None and "out of memory" in warning


def test_the_cpu_setting_keeps_whisper_off_the_gpu(monkeypatch: pytest.MonkeyPatch,
                                                   tmp_path: Path) -> None:
    """Settings → Performance: GPU by default, CPU when the creator picks it."""
    loaded: list[str] = []

    class FakeModel:
        def __init__(self, path: str, *, device: str, compute_type: str) -> None:
            loaded.append(device)

    monkeypatch.setattr(whisper_worker, "probe", lambda: GPU)
    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeModel)
    engine = Engine("model")
    engine.load(gpu=True)
    engine.load(gpu=False)
    engine.load(gpu=False)  # loaded once per change, not on every request
    assert loaded == ["cuda", "cpu"]

    monkeypatch.setattr(transcribe, "best_device", lambda: GPU)
    setting = {"gpu": True}
    w = Whisper(tmp_path, use_gpu=lambda: setting["gpu"])
    assert w.device is GPU
    setting["gpu"] = False
    assert w.device is CPU  # what the next transcription will use


# ---- the helper process, driven by the core ------------------------------------------

def installed(tmp_path: Path) -> Path:
    """A models folder laid out the way faster-whisper's download leaves it."""
    repo = tmp_path / transcribe.MODEL_FOLDER
    (repo / "refs").mkdir(parents=True)
    (repo / "refs" / "main").write_text("abc123\n", encoding="utf-8")
    (repo / "snapshots" / "abc123").mkdir(parents=True)
    (repo / "snapshots" / "abc123" / "model.bin").write_bytes(b"")
    return tmp_path


def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
         idle_unload_s: float = 60) -> Whisper:
    monkeypatch.setattr(transcribe, "decode_pcm", lambda *a, **k: [0.0] * 16)
    return Whisper(installed(tmp_path), idle_unload_s=idle_unload_s,
                   worker=[sys.executable, str(FAKE), mode])


def alive(w: Whisper) -> bool:
    """Whether the helper process (and the memory it holds) exists."""
    return w._proc is not None and w._proc.poll() is None


def test_the_model_path_comes_from_the_download_layout(tmp_path: Path) -> None:
    assert Whisper(tmp_path).model_path() is None
    path = Whisper(installed(tmp_path)).model_path()
    assert path is not None and path.name == "abc123"


def test_a_transcription_runs_in_the_helper(monkeypatch: pytest.MonkeyPatch,
                                            tmp_path: Path) -> None:
    w = fake(tmp_path, monkeypatch, "ok")
    seen: list[float] = []
    try:
        r = w.transcribe(tmp_path / "a.wav", duration_s=2.0, progress=seen.append)
        assert r["text"] == "word0 word1" and r["device"] == "cpu" and r["has_speech"]
        assert seen == [0.5, 1.0]
        first = w._proc
        w.transcribe(tmp_path / "a.wav")
        assert w._proc is first  # the model stays loaded between clips
    finally:
        w.unload()
    assert not alive(w)


def test_the_helper_ends_after_the_idle_time(monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
    """Its memory (about 1 GB with CUDA) goes back to Windows, not at FVS close."""
    w = fake(tmp_path, monkeypatch, "ok", idle_unload_s=0.2)
    w.transcribe(tmp_path / "a.wav")
    proc = w._proc
    assert proc is not None and alive(w)
    deadline = time.monotonic() + 10
    while alive(w) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(w) and proc.poll() is not None


def test_a_cancel_ends_the_helper_at_once(monkeypatch: pytest.MonkeyPatch,
                                          tmp_path: Path) -> None:
    w = fake(tmp_path, monkeypatch, "hang")
    started = time.monotonic()
    checks = iter([False, False, False, True])
    with pytest.raises(JobCancelled):
        w.transcribe(tmp_path / "a.wav", cancelled=lambda: next(checks, True))
    assert not alive(w) and time.monotonic() - started < 10


def test_a_crashed_helper_is_an_error_not_a_hang(monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path) -> None:
    w = fake(tmp_path, monkeypatch, "crash")
    with pytest.raises(FvsError, match="helper stopped"):
        w.transcribe(tmp_path / "a.wav")
    assert not alive(w)


def test_no_model_means_no_helper(tmp_path: Path) -> None:
    w = Whisper(tmp_path, worker=[sys.executable, str(FAKE), "ok"])
    with pytest.raises(FvsError, match="not installed"):
        w.transcribe(tmp_path / "a.wav")
    assert w._proc is None
