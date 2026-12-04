"""The Whisper helper process: everything that loads CUDA runs here, not in the core.

CUDA, cuBLAS and cuDNN cannot be unloaded from a process once loaded: after one
transcription the core kept about 860 MB of memory until FVS closed, even with the model
unloaded. So the core starts this helper instead:

- ``python -m fvs.analyze.whisper_worker probe`` prints the device Whisper can use
  (``cuda`` or ``cpu``) and exits.
- ``python -m fvs.analyze.whisper_worker serve`` transcribes the requests it reads from
  stdin until it is told to stop or stdin closes. The core ends it after a few idle
  minutes, or at once on a cancel, and Windows gets every byte back.

Messages are pickled and length-prefixed in both directions (the core started this
process, so it trusts what comes back). Replies for one request: ``device``, then one
``segment`` per transcribed segment, then ``done`` (or ``error``).
"""

from __future__ import annotations

import ctypes
import os
import pickle
import struct
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

CUDA_DLLS = ("cublas64_12.dll", "cudnn64_9.dll")
_HEAD = struct.Struct("<Q")


@dataclass(frozen=True)
class Device:
    name: str  # "cuda" or "cpu"
    compute_type: str
    x_realtime: float  # seconds of speech transcribed per second of work (estimates only)

    @property
    def label(self) -> str:
        return f"{'GPU' if self.name == 'cuda' else 'CPU'}, {self.compute_type}"


# Measured on 61 s of continuous speech: desktop CPU 129 s, RTX 3060 17 s.
CPU = Device("cpu", "int8", 0.45)
GPU = Device("cuda", "float16", 3.0)
DEVICES = {d.name: d for d in (CPU, GPU)}


# ---- messages ------------------------------------------------------------------------

def send(stream: BinaryIO, message: dict[str, Any]) -> None:
    data = pickle.dumps(message, protocol=pickle.HIGHEST_PROTOCOL)
    stream.write(_HEAD.pack(len(data)) + data)
    stream.flush()


def _read_exactly(stream: BinaryIO, n: int) -> bytes | None:
    chunks, left = [], n
    while left:
        chunk = stream.read(left)
        if not chunk:
            return None
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def receive(stream: BinaryIO) -> dict[str, Any] | None:
    """The next message, or None when the other side has closed the stream."""
    head = _read_exactly(stream, _HEAD.size)
    if head is None:
        return None
    data = _read_exactly(stream, _HEAD.unpack(head)[0])
    return None if data is None else pickle.loads(data)  # noqa: S301 - our own child


# ---- device and model ----------------------------------------------------------------

def _cuda_dll_dirs() -> list[Path]:
    """The ``bin`` folders of the nvidia-cublas-cu12 and nvidia-cudnn-cu12 wheels. The
    built app ships without them (2 GB); a ``cuda`` folder beside ``fvs.exe`` holding the
    same DLLs turns the GPU on there."""
    if getattr(sys, "frozen", False):
        local = Path(sys.executable).parent / "cuda"
        return [local] if local.is_dir() else []
    try:
        import nvidia  # namespace package installed by the wheels
    except ImportError:
        return []
    return [d for root in map(Path, nvidia.__path__)
            for d in (root / "cublas" / "bin", root / "cudnn" / "bin") if d.is_dir()]


def probe() -> Device:
    """The GPU when CTranslate2 sees an NVIDIA card and its CUDA libraries load, else CPU."""
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() == 0:
            return CPU
    except Exception:  # noqa: BLE001 - a broken driver must not stop transcription
        return CPU
    if sys.platform == "win32":
        dirs = _cuda_dll_dirs()
        for d in dirs:
            os.add_dll_directory(str(d))
        # cuDNN loads its sub-libraries by plain name, which searches PATH.
        os.environ["PATH"] = os.pathsep.join([*map(str, dirs), os.environ.get("PATH", "")])
        try:
            for dll in CUDA_DLLS:
                ctypes.WinDLL(dll)
        except OSError:
            return CPU
    return GPU


class Engine:
    """The faster-whisper model, loaded on first use for the device asked for."""

    def __init__(self, model_path: str) -> None:
        self.model_path = model_path
        self.model: Any = None
        self.device: Device | None = None
        self._for_gpu: bool | None = None

    def load(self, gpu: bool) -> tuple[Device, str | None]:
        """Load for the GPU setting (again only when it changed). Returns the device and
        a warning when the GPU failed and the CPU is used instead."""
        if self.model is not None and self.device is not None and self._for_gpu == gpu:
            return self.device, None
        from faster_whisper import WhisperModel

        self.model = None
        device, warning = probe() if gpu else CPU, None
        try:
            self.model = WhisperModel(self.model_path, device=device.name,
                                      compute_type=device.compute_type)
        except (RuntimeError, ValueError) as exc:
            if device is CPU:
                raise
            warning, device = str(exc), CPU
            self.model = WhisperModel(self.model_path, device="cpu",
                                      compute_type=CPU.compute_type)
        self.device, self._for_gpu = device, gpu
        return device, warning

    def transcribe(self, audio: Any, language: str | None
                   ) -> Iterator[dict[str, Any]]:
        """Segment messages as they are decoded, then a ``done`` message."""
        segments, info = self.model.transcribe(
            audio, language=language, word_timestamps=True, vad_filter=True,
            condition_on_previous_text=False)
        for seg in segments:  # decoding happens lazily, segment by segment
            yield {"kind": "segment", "segment": {  # plain floats, not numpy scalars
                "start": round(float(seg.start), 3), "end": round(float(seg.end), 3),
                "text": seg.text.strip(),
                "words": [{"start": round(float(w.start), 3), "end": round(float(w.end), 3),
                           "word": w.word.strip(), "p": round(float(w.probability), 3)}
                          for w in (seg.words or [])]}}
        yield {"kind": "done", "language": info.language,
               "language_probability": round(float(info.language_probability), 3)}


def serve(inp: BinaryIO, out: BinaryIO) -> None:
    """Answer transcription requests until told to stop or the core goes away."""
    engine: Engine | None = None
    while (request := receive(inp)) is not None and request["op"] == "transcribe":
        try:
            if engine is None or engine.model_path != request["model_path"]:
                engine = Engine(request["model_path"])
            device, warning = engine.load(request["gpu"])
            send(out, {"kind": "device", "device": device.name, "warning": warning})
            for message in engine.transcribe(request["audio"], request["language"]):
                send(out, message)
        except Exception as exc:  # noqa: BLE001 - reported to the core, which decides
            send(out, {"kind": "error", "message": f"{type(exc).__name__}: {exc}"})


def main(argv: list[str]) -> int:
    if argv == ["probe"]:
        print(probe().name)
        return 0
    if argv == ["serve"]:
        # Only messages may reach the core on stdout: anything a library prints (C code
        # included) goes to stderr instead.
        out = os.fdopen(os.dup(1), "wb")
        os.dup2(2, 1)
        sys.stdout = sys.stderr
        serve(sys.stdin.buffer, out)
        return 0
    print("usage: python -m fvs.analyze.whisper_worker probe|serve", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
