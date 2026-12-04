"""ANA-4: speech in a clip's own audio, with word timings, by local faster-whisper.

The ``small`` model (DS 10.5) lives in ``~/.fvs/models``. It is never downloaded
implicitly: ``fvs whisper-download`` fetches it once. It runs on an NVIDIA GPU in float16
when one and the ``gpu`` extra's CUDA libraries are present and Settings → Performance
is GPU (the default), otherwise on the CPU in int8.

Whisper runs in a helper process (:mod:`fvs.analyze.whisper_worker`), because the CUDA
libraries can never be unloaded from a process: the helper starts on first use, keeps
the model loaded between clips, and is ended after a few idle minutes, or at once on a
cancel, which gives all of its memory back. One transcription runs at a time.
"""

from __future__ import annotations

import functools
import queue
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from fvs.analyze.whisper_worker import CPU, DEVICES, GPU, Device, receive, send
from fvs.errors import ErrorCode, FvsError
from fvs.jobs import JobCancelled
from fvs.logs import get_logger
from fvs.media.audio import decode_pcm
from fvs.runtime import FROZEN, self_command

__all__ = ["CPU", "GPU", "MODEL_SIZE", "Device", "Whisper", "best_device"]

MODEL_SIZE = "small"
MODEL_FOLDER = "models--Systran--faster-whisper-small"  # Hugging Face's cache layout
IDLE_UNLOAD_S = 300.0
SAMPLE_RATE = 16_000
# From source the helper is its own small module; in the built app it is ``fvs.exe``.
WORKER = (self_command("whisper-worker") if FROZEN
          else [sys.executable, "-m", "fvs.analyze.whisper_worker"])
POLL_S = 0.2  # how often a running transcription checks for a cancel
STOP_WAIT_S = 5.0
PROBE_TIMEOUT_S = 120.0
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

log = get_logger(__name__)


@functools.cache
def best_device() -> Device:
    """The GPU when Whisper can run there, else the CPU. Checked once, in a short-lived
    helper, so the CUDA libraries never load into the core."""
    try:
        res = subprocess.run([*WORKER, "probe"], capture_output=True, text=True,
                             timeout=PROBE_TIMEOUT_S, creationflags=NO_WINDOW, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return CPU
    lines = res.stdout.split()
    return DEVICES.get(lines[-1], CPU) if res.returncode == 0 and lines else CPU


def _read(stream: IO[bytes], messages: queue.Queue[dict[str, Any] | None]) -> None:
    """Pass the helper's messages on; None marks the end of the stream."""
    try:
        while (message := receive(stream)) is not None:
            messages.put(message)
    except (OSError, ValueError, EOFError):
        pass
    finally:
        messages.put(None)
        stream.close()


class Whisper:
    def __init__(self, models_dir: Path, *, idle_unload_s: float = IDLE_UNLOAD_S,
                 use_gpu: Callable[[], bool] = lambda: True,
                 worker: list[str] = WORKER) -> None:
        self.models_dir = models_dir
        self.idle_unload_s = idle_unload_s
        self.use_gpu = use_gpu  # Settings → Performance, read at each transcription
        self.worker = worker
        self._proc: subprocess.Popen[bytes] | None = None
        self._messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._device: Device | None = None  # where the helper last ran the model
        self._for_gpu = True  # the preference it ran under
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._uses = 0  # an idle timer only ends the helper if nothing used it since

    # ---- model files ---------------------------------------------------------------

    def model_path(self) -> Path | None:
        """The local model folder, or None if it has not been downloaded. Read from the
        folder layout, so checking does not load faster-whisper into the core."""
        repo = self.models_dir / MODEL_FOLDER
        try:
            revision = (repo / "refs" / "main").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        path = repo / "snapshots" / revision
        return path if (path / "model.bin").is_file() else None

    def download(self) -> Path:
        from faster_whisper.utils import download_model

        self.models_dir.mkdir(parents=True, exist_ok=True)
        return Path(download_model(MODEL_SIZE, cache_dir=str(self.models_dir)))

    @property
    def available(self) -> bool:
        return self.model_path() is not None

    # ---- the helper process --------------------------------------------------------

    @property
    def device(self) -> Device:
        """Where transcription runs: where the model last ran, else where the setting
        points."""
        if self._device is not None and self._for_gpu == self.use_gpu():
            return self._device
        return best_device() if self.use_gpu() else CPU

    def _start(self) -> subprocess.Popen[bytes]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen([*self.worker, "serve"], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          creationflags=NO_WINDOW)
            self._messages = queue.Queue()
            assert self._proc.stdout is not None
            threading.Thread(target=_read, args=(self._proc.stdout, self._messages),
                             daemon=True, name="whisper-reader").start()
        return self._proc

    def _end(self, *, kill: bool = False) -> None:
        """End the helper: politely when idle, at once when it is busy (a cancel). It is
        forgotten only once it has exited. Callers hold the lock."""
        proc = self._proc
        if proc is None:
            return
        if not kill and proc.stdin is not None:
            try:
                send(proc.stdin, {"op": "stop"})
            except OSError:
                pass
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(0 if kill else STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        self._proc = None

    def _schedule_unload(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self.idle_unload_s, self._idle, args=(self._uses,))
        self._timer.daemon = True
        self._timer.start()

    def _idle(self, uses: int) -> None:
        with self._lock:
            if uses == self._uses:  # not used since this timer was set
                self._end()
                self._timer = None

    def unload(self) -> None:
        """End the helper now (FVS stopping)."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._end()

    def _next(self, cancelled: Callable[[], bool] | None) -> dict[str, Any]:
        while True:
            if cancelled is not None and cancelled():
                self._end(kill=True)
                raise JobCancelled()
            try:
                message = self._messages.get(timeout=POLL_S)
            except queue.Empty:
                continue
            if message is None:
                self._end(kill=True)
                raise FvsError(ErrorCode.INTERNAL,
                               "The Whisper helper stopped in the middle of a transcription.",
                               "Try again. If it keeps stopping, switch Settings → "
                               "Performance to CPU.")
            return message

    # ---- transcription -------------------------------------------------------------

    def transcribe(self, media: Path, *, language: str | None = None,
                   cancelled: Callable[[], bool] | None = None,
                   progress: Callable[[float], None] | None = None,
                   duration_s: float | None = None) -> dict[str, Any]:
        path = self.model_path()
        if path is None:
            raise FvsError(
                ErrorCode.WHISPER_MODEL_MISSING,
                "The Whisper speech model is not installed, so speech cannot be "
                "transcribed.",
                "Run `fvs whisper-download` once (about 500 MB), then try again.",
            )
        # Whisper gets samples, not a file, so all decoding stays with the FFmpeg that
        # `fvs doctor` checks (faster-whisper's own PyAV path breaks across PyAV versions).
        audio = decode_pcm(media, SAMPLE_RATE, cancelled)
        with self._lock:
            self._uses += 1
            gpu = self.use_gpu()
            try:
                proc = self._start()
                assert proc.stdin is not None
                try:
                    send(proc.stdin, {"op": "transcribe", "audio": audio,
                                      "language": language, "gpu": gpu,
                                      "model_path": str(path)})
                except OSError:
                    pass  # it ended: _next reports that
                del audio
                segments: list[dict[str, Any]] = []
                while (message := self._next(cancelled))["kind"] != "done":
                    if message["kind"] == "error":
                        raise FvsError(ErrorCode.INTERNAL,
                                       f"Whisper could not transcribe {media.name}: "
                                       f"{message['message']}",
                                       "Try again. If it keeps failing, switch Settings → "
                                       "Performance to CPU.")
                    if message["kind"] == "device":
                        self._device, self._for_gpu = DEVICES[message["device"]], gpu
                        if message["warning"]:
                            log.warning("whisper_gpu_failed", error=message["warning"])
                        continue
                    seg = message["segment"]
                    segments.append(seg)
                    if progress is not None and duration_s:
                        progress(min(1.0, seg["end"] / duration_s))
            finally:
                # Also after a cancel or an error: the helper and its memory must not
                # stay until FVS closes.
                if self._proc is not None:
                    self._schedule_unload()
        text = " ".join(s["text"] for s in segments).strip()
        return {
            "model": f"{MODEL_SIZE}-{self.device.compute_type}",
            "device": self.device.name,
            "language": message["language"],
            "language_probability": message["language_probability"],
            "has_speech": bool(text),
            "text": text,
            "segments": segments,
        }
