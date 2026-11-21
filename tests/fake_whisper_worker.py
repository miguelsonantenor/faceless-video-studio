"""A stand-in for ``fvs.analyze.whisper_worker serve`` that speaks the same messages.

Run as ``python fake_whisper_worker.py <mode> serve``:
  ok     answers each request with two segments
  hang   starts a transcription and never finishes it (for cancels)
  crash  exits as soon as a request arrives
"""

import sys
import time

from fvs.analyze.whisper_worker import receive, send


def main(mode: str) -> None:
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    while (request := receive(inp)) is not None and request["op"] == "transcribe":
        if mode == "crash":
            sys.exit(3)
        send(out, {"kind": "device", "device": "cpu", "warning": None})
        if mode == "hang":
            time.sleep(600)
        for i in range(2):
            send(out, {"kind": "segment", "segment": {
                "start": float(i), "end": i + 1.0, "text": f"word{i}", "words": []}})
        send(out, {"kind": "done", "language": request["language"] or "en",
                   "language_probability": 1.0})


if __name__ == "__main__":
    main(sys.argv[1])
