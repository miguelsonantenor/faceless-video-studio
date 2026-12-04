"""Numbers as they are spoken.

A voice says "540" as three words and Whisper may write "five forty" as "540", so both
the length estimate and the transcript comparison need numbers in one form.
"""

from __future__ import annotations

import re

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
         "fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "- - twenty thirty forty fifty sixty seventy eighty ninety".split()
_VALUE = {w: n for n, w in enumerate(_ONES)} | {w: 10 * n for n, w in enumerate(_TENS) if n > 1}
_SCALE = {"hundred": 100, "thousand": 1000}
_GROUPING = re.compile(r"(?<=\d),(?=\d{3})")
_DIGITS = re.compile(r"\d+")
_PIECE = re.compile(r"\d+|\D+")  # "9pm" is 9 and pm; "don't" stays one word


def say(n: int) -> str:
    """How a number is read aloud: 540 is "five hundred forty"."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")
    if n < 1000:
        return f"{_ONES[n // 100]} hundred" + (f" {say(n % 100)}" if n % 100 else "")
    if n < 1_000_000:
        return f"{say(n // 1000)} thousand" + (f" {say(n % 1000)}" if n % 1000 else "")
    return " ".join(_ONES[int(d)] for d in str(n))


def spoken_units(text: str) -> int:
    """Characters of ``text`` with its numbers spelled out: what a voice has to say."""
    text = _DIGITS.sub(lambda m: f" {say(int(m.group()))} ", _GROUPING.sub("", text))
    return len(" ".join(text.split()))


def digits(words: list[str]) -> list[tuple[str, int, int]]:
    """``words`` with every run of number words or digits as one digit string, each
    with the first and last index it came from: ["five", "forty"] and ["540"] both give
    "540", ["9pm"] gives "9" and "pm", ["one", "thousand"] gives "1000"."""
    out: list[tuple[str, int, int]] = []
    run: list[str] = []  # the numbers of the run so far, read left to right
    thousands = below = 0  # the number being read: 5,300 is thousands 5000, below 300
    open_ = False  # a number is being read
    room = 0  # how much it can still take: after "forty" 9, after "hundred" 99
    first = 0

    def close() -> None:
        nonlocal thousands, below, open_, room
        if open_:
            run.append(str(thousands + below))
        thousands = below = room = 0
        open_ = False

    def flush(last: int) -> None:
        close()
        if run:
            out.append(("".join(run), first, last))
            run.clear()

    for i, word in enumerate(words):
        for piece in _PIECE.findall(word) or [word]:
            scale, value = _SCALE.get(piece), _VALUE.get(piece)
            if piece == "and" and room >= 99:
                continue  # "five hundred and forty"
            if not (piece.isdigit() or scale or value is not None):
                flush(i - 1)
                out.append((piece, i, i))
                continue
            if not (run or open_):
                first = i
            if piece.isdigit():
                close()
                run.append(piece)
            elif scale == 100 and open_ and 0 < below < 100 and room in (0, 9):
                below, room = below * 100, 99
            elif scale == 1000 and open_ and below and not thousands:
                thousands, below, room = below * 1000, 0, 999
            elif value is not None and open_ and 0 < value <= room:
                below, room = below + value, 9 if value >= 20 else 0
            else:
                close()
                below, open_ = scale or value, True
                room = scale - 1 if scale else 9 if value >= 20 else 0
    flush(len(words) - 1)
    return out
