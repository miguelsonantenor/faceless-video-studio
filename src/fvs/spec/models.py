"""The Edit Spec v1 schema (DS 5.1, 5.2; P1 fields only).

Claude can set anything this schema allows and nothing else (``extra="forbid"``
everywhere). The same models are the validator's first step and, in WP6, the JSON schema
``fvs_guide`` shows Claude.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SCHEMA_VERSION = 1


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Cue(_M):
    """Exactly one of: sentences [a] or [a, b], words [from, to], seconds, until "end"."""

    sentences: list[int] | None = Field(None, min_length=1, max_length=2)
    words: list[int] | None = Field(None, min_length=2, max_length=2)
    seconds: float | None = Field(None, gt=0, le=60)
    until: Literal["end"] | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Cue:
        set_ = [k for k in ("sentences", "words", "seconds", "until")
                if getattr(self, k) is not None]
        if len(set_) != 1:
            raise ValueError('a cue needs exactly one of "sentences", "words", "seconds" '
                             'or "until"')
        for name in ("sentences", "words"):
            pair = getattr(self, name)
            if pair is not None and (min(pair) < 1 or pair[0] > pair[-1]):
                raise ValueError(f"{name} must be numbers from 1, in order [from, to]")
        return self


class Show(_M):
    """Put one moment of the clip on screen at a chosen time, instead of giving ``in``.

    The moment is a mark's name (``mark``) or a clip time in seconds (``moment``). It
    shows when the video is at ``at`` seconds, or ``after`` seconds into this segment.
    """

    mark: str | None = Field(None, min_length=1, max_length=40)
    moment: float | None = Field(None, ge=0)
    at: float | None = Field(None, ge=0)
    after: float | None = Field(None, ge=0)

    @model_validator(mode="after")
    def _one_of_each(self) -> Show:
        if (self.mark is None) == (self.moment is None):
            raise ValueError('show needs exactly one of "mark" (a moment\'s name) or '
                             '"moment" (a clip time in seconds)')
        if (self.at is None) == (self.after is None):
            raise ValueError('show needs exactly one of "at" (a time of the video) or '
                             '"after" (seconds into this segment)')
        return self


# FVS only cuts: the picture of every frame stays exactly as filmed (no zoom, pan, fade,
# slow motion, freeze or loop). Specs saved before these were removed still load when
# they only used the plain values; anything else is refused with what to change.
_PLAIN = {"motion": "none", "fit": "error", "transition_in": "cut"}


def _only_plain(data: Any, what: dict[str, str]) -> Any:
    if not isinstance(data, dict):
        return data
    data = dict(data)
    for key, plain in what.items():
        value = data.pop(key, plain)
        if isinstance(value, dict):  # transition_in was {"type": ..., "seconds": ...}
            value = value.get("type", plain)
        if value != plain:
            raise ValueError(
                f'{key} {value!r} is not available: FVS only cuts, so every frame keeps '
                f'the clip\'s own picture (no zoom, pan, fade, slow motion, freeze or loop). '
                f'Remove "{key}".')
    return data


SPEED_MAX = 4.0


class Segment(_M):
    clip: int | str
    in_: float = Field(0.0, alias="in", ge=0)
    show: Show | None = None
    cue: Cue
    # How fast the footage plays: 2 shows twice as much of the clip in the same time. Only
    # faster, and only when the creator asks for it (2026-12-14); never slower. Left out
    # (None) means normal speed, so specs without it keep their content hash.
    speed: float | None = Field(None, ge=1.0, le=SPEED_MAX)

    @property
    def pace(self) -> float:
        """Clip seconds shown per second of video."""
        return self.speed or 1.0

    @model_validator(mode="before")
    @classmethod
    def _plain_cut(cls, data: Any) -> Any:
        return _only_plain(data, _PLAIN)


class Timeline(_M):
    segments: list[Segment] = Field(min_length=1, max_length=200)


class Reframe(_M):
    """Where to crop when a clip is larger than the video in one direction; the picture
    is never scaled to fit or zoomed."""
    focus_x: float = Field(0.5, ge=0, le=1)
    focus_y: float = Field(0.5, ge=0, le=1)

    @model_validator(mode="before")
    @classmethod
    def _no_zoom(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("zoom", 1) != 1:
            raise ValueError("zoom is not available: FVS never enlarges the picture. "
                             'Remove "zoom".')
        data = _only_plain(data, {"mode": "center_crop"})
        if isinstance(data, dict):
            data.pop("zoom", None)
        return data


class OriginalAudio(_M):
    mode: Literal["mute", "duck", "keep"] = "duck"
    duck_db: float = Field(-14.0, ge=-40, le=0)  # level under the voice when ducking


class Music(_M):
    asset: str = Field(min_length=1)
    start_at: float = Field(0.0, ge=0)
    gain_db: float = Field(-18.0, ge=-40, le=0)
    duck: bool = True
    fade_in: float = Field(0.0, ge=0, le=10)
    fade_out: float = Field(1.5, ge=0, le=10)


class Loudness(_M):
    target_lufs: float = Field(-14.0, ge=-24, le=-9)
    true_peak_db: float = Field(-1.0, ge=-3, le=0)


class Audio(_M):
    original: OriginalAudio = Field(default_factory=OriginalAudio)
    music: Music | None = None
    loudness: Loudness = Field(default_factory=Loudness)


class Override(_M):
    word: int = Field(ge=1)  # caption word number across the whole voiceover
    text: str = Field(max_length=60)


class Captions(_M):
    style: str = "bold_yellow"
    mode: Literal["word_highlight", "chunks", "line", "off"] = "word_highlight"
    max_words: int = Field(3, ge=1, le=3)
    position: Literal["lower_third", "center", "upper_third"] = "lower_third"
    overrides: list[Override] = Field(default_factory=list)


class Hook(_M):
    text: str | None = Field(None, max_length=80)  # None: the script's hook
    seconds: float = Field(2.5, ge=0.5, le=5)


class End(_M):
    tail_seconds: float = Field(0.6, ge=0.3, le=1.0)


class Cover(_M):
    at_seconds: float = Field(1.0, ge=0)


class Output(_M):
    max_seconds: float = Field(60, ge=5, le=600)


class EditSpec(_M):
    schema_version: Literal[1] = SCHEMA_VERSION
    project: int | str
    template: str | None = None
    output: Output = Field(default_factory=Output)
    timeline: Timeline
    reframe: Reframe = Field(default_factory=Reframe)
    audio: Audio = Field(default_factory=Audio)
    captions: Captions = Field(default_factory=Captions)
    hook: Hook = Field(default_factory=Hook)
    end: End = Field(default_factory=End)
    cover: Cover = Field(default_factory=Cover)

    def dump(self) -> dict[str, Any]:
        """The canonical JSON form (``in``, not ``in_``; unset optional fields left out)."""
        return self.model_dump(by_alias=True, mode="json", exclude_none=True)


def json_path(loc: tuple[Any, ...]) -> str:
    out = ""
    for part in loc:
        part = "in" if part == "in_" else part
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out or "spec"


def _fix(err: dict[str, Any]) -> str:
    kind = err["type"]
    if kind == "extra_forbidden":
        return "Remove this field: the Edit Spec allows only the fields in fvs_guide's schema."
    if kind == "missing":
        return "Add this field."
    if kind == "literal_error":
        return f"Use one of: {err.get('ctx', {}).get('expected', 'the allowed values')}."
    ctx = err.get("ctx") or {}
    for key, word in (("ge", "at least"), ("gt", "more than"), ("le", "at most"),
                      ("lt", "less than")):
        if key in ctx:
            limit = ctx[key]
            return f"Use a value {word} {limit:g}." if isinstance(limit, int | float) \
                else f"Use a value {word} {limit}."
    return "See the problem and the example spec in fvs_guide."


def schema_errors(exc: ValidationError) -> list[dict[str, str]]:
    """Pydantic errors as {path, problem, fix} (DS 5.3 step 6)."""
    return [{"path": json_path(e["loc"]), "problem": e["msg"].removeprefix("Value error, "),
             "fix": _fix(e)} for e in exc.errors()]


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Bring an older spec up to the current schema (NFR-M1). v1 is the first."""
    data = dict(data)
    data.setdefault("schema_version", SCHEMA_VERSION)
    return data
