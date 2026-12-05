"""Does a new script say what earlier ones already said? (SCR-6)

A script is held against each other project's current script, in two groups. Those about
the same subject (a clip in common, or the same title apart from a number at the end):
any line said again is reported. And the latest ``WINDOW`` scripts: a line is reported
once ``OVERUSED`` of them carry it. The last sentence is the call to action, which is
meant to stay the same from video to video, so it is never compared.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

WINDOW = 20      # how many of the latest scripts a new one is held against
OVERUSED = 3     # a line in this many of them has been said too often
ALIKE = 0.7      # two lines sharing this much of their words, in order, are one line
MIN_WORDS = 4    # shorter lines count only when they are word for word the same

_WORD = re.compile(r"[a-z0-9']+")
_NUMBER_AT_END = re.compile(r"\s*\d+$")


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("’", "'"))


def subject(title: str) -> str:
    """The title without a number at the end: "Volcano 2" is about "volcano" again."""
    return _NUMBER_AT_END.sub("", title.strip().lower())


def alike(a: list[str], b: list[str]) -> bool:
    if min(len(a), len(b)) < MIN_WORDS:
        return a == b
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= ALIKE


def _body(lines: list[str]) -> list[list[str]]:
    """Each line as words, without the call to action at the end."""
    return [words(line) for line in (lines[:-1] if len(lines) > 1 else lines)]


def check(lines: list[str], same_subject: dict[int, list[str]],
          latest: dict[int, list[str]]) -> list[dict[str, Any]]:
    """The sentences of ``lines`` (numbered from 1) that repeat a line of the scripts
    given by project number, with the projects they repeat."""
    groups = [("same_subject", {n: _body(v) for n, v in same_subject.items()}, 1),
              ("overused", {n: _body(v) for n, v in latest.items()}, OVERUSED)]
    found = []
    for i, line in enumerate(_body(lines), 1):
        for reason, scripts, enough in groups:
            projects = sorted(n for n, theirs in scripts.items()
                              if any(alike(line, other) for other in theirs))
            if len(projects) >= enough:
                found.append({"sentence": i, "reason": reason, "projects": projects})
                break
    return found


def warning(finding: dict[str, Any], latest: int) -> str:
    refs = ", ".join(f"#{n}" for n in finding["projects"][:5])
    more = len(finding["projects"]) - 5
    refs += f" and {more} more" if more > 0 else ""
    if finding["reason"] == "same_subject":
        return (f"Sentence {finding['sentence']} repeats a line from {refs}, about the "
                "same subject. Say it another way.")
    return (f"Sentence {finding['sentence']} is close to a line in "
            f"{len(finding['projects'])} of the latest {latest} scripts ({refs}). "
            "Say it another way.")
