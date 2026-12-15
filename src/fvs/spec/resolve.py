"""Cue resolution and validation (DS 5.3, EDT-2, EDT-3, EDT-5, EDT-9, AC-6).

The voiceover's sentence timings define the output timeline:

1. Each sentence owns a slot from its start to the next sentence's start (pauses belong
   to the sentence before them). The last slot ends at the last word plus the tail.
2. ``sentences [a, b]`` covers slots a..b; ``words [f, t]`` runs from word f's start to
   the start of word t+1 (a word that begins a sentence starts at its slot start, so
   word and sentence cues line up); ``seconds d`` runs d seconds from the previous
   segment's end; ``until "end"`` runs to the end of the timeline.
3. Segments follow each other with no gap or overlap and cover the whole timeline;
   every join is a cut.
4. A segment's source runs ``in`` to ``in + length × speed`` (speed 1 unless the segment
   sets a faster one, EDT-9); it must end inside the clip. With ``show`` the ``in`` is
   worked out so that a moment of the clip is on screen at a chosen time.
5. Every boundary is snapped to the 30 fps frame grid.
6. The video has the size of its clips (``size``): a 4K clip gives a 4K video. When the
   clips differ, it takes the largest. Settings → Video → Size can set the short side
   instead (1080p, 1440p, 2160p). Clips smaller than the video are reported, since they
   would be enlarged.
7. Rules: hook ≤ 8 words, caption style and music asset exist, override words exist,
   cover inside the video, total within ``output.max_seconds``.

Every problem comes back with its JSON path, what is wrong and how to fix it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fvs.errors import ErrorCode, FvsError
from fvs.settings import VideoSize
from fvs.spec.models import EditSpec

FPS = 30
HALF_FRAME = 0.5 / FPS
HOOK_MAX_WORDS = 8
SHORT_SIDES = {"1080p": 1080, "1440p": 1440, "2160p": 2160}  # Settings → Video → Size


def _even(n: float) -> int:
    """``n`` rounded down to an even number of pixels, as 4:2:0 video needs."""
    return int(n) // 2 * 2


def clip_size(clip: dict[str, Any]) -> tuple[int, int]:
    """A clip's upright size (what the decoder gives after rotation) in even numbers."""
    return _even(clip.get("width") or 0), _even(clip.get("height") or 0)


def frame_size(clips: list[dict[str, Any]], setting: VideoSize = "clips") -> tuple[int, int]:
    """The video's width and height: the largest clip's own upright size (between equal
    sizes, vertical), so nothing is scaled down; with a size setting, that shape with the
    setting's short side."""
    sized = [s for s in map(clip_size, clips) if s[0] and s[1]]
    w, h = max(sized, key=lambda s: (s[0] * s[1], s[1] > s[0])) if sized else (1080, 1920)
    if setting == "clips":
        return w, h
    scale = SHORT_SIDES[setting] / min(w, h)
    return _even(w * scale), _even(h * scale)


def snap(t: float) -> float:
    return round(round(t * FPS) / FPS, 4)


@dataclass
class Context:
    timings: dict[str, Any]  # the voiceover timings file (WP2)
    clips: dict[int, dict[str, Any]]  # the project's clips by number
    caption_styles: set[str]
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)  # music by name and ID
    script_hook: str | None = None
    video_size: VideoSize = "clips"  # Settings → Video → Size
    # each clip's marked moments: clip number -> name in lower case -> clip time
    moments: dict[int, dict[str, float]] = field(default_factory=dict)

    def clip_number(self, ref: int | str) -> int | None:
        text = str(ref).strip().lstrip("#")
        if text.isdigit():
            return int(text) if int(text) in self.clips else None
        return next((n for n, c in self.clips.items() if c["id"] == text), None)


def _span(a: int, b: int, word: str) -> str:
    return f"{word} {a}" if a == b else f"{word}s {a}–{b}"


class _Resolver:
    def __init__(self, spec: EditSpec, ctx: Context) -> None:
        self.spec, self.ctx = spec, ctx
        self.errors: list[dict[str, str]] = []
        self.shortfalls = 0
        self.warnings: list[str] = []
        sents = ctx.timings["sentences"]
        self.sentences = sents
        self.words: list[dict[str, Any]] = []
        self.word_sentence: list[int] = []
        self.first_word: dict[int, int] = {}
        for si, s in enumerate(sents):
            for w in s["words"]:
                self.first_word.setdefault(si, len(self.words) + 1)
                self.words.append(w)
                self.word_sentence.append(si)
        last_end = self.words[-1]["end"] if self.words else sents[-1]["end"]
        self.end = snap(last_end + spec.end.tail_seconds)
        starts = [s["start"] for s in sents]
        self.slots = [(starts[k], starts[k + 1] if k + 1 < len(sents) else self.end)
                      for k in range(len(sents))]

    def error(self, path: str, problem: str, fix: str) -> None:
        self.errors.append({"path": path, "problem": problem, "fix": fix})

    def _word_start(self, g: int) -> float:
        si = self.word_sentence[g - 1]
        return self.slots[si][0] if self.first_word[si] == g else self.words[g - 1]["start"]

    def _cue_bounds(self, k: int, seg: Any, cursor: float
                    ) -> tuple[float, float, str] | None:
        cue, path = seg.cue, f"timeline.segments[{k}].cue"
        n, nw = len(self.sentences), len(self.words)
        if cue.sentences is not None:
            a, b = cue.sentences[0], cue.sentences[-1]
            if b > n:
                self.error(path, f"sentence {b} does not exist; the voiceover has {n}.",
                           f"Use sentence numbers from 1 to {n}.")
                return None
            return self.slots[a - 1][0], self.slots[b - 1][1], _span(a, b, "sentence")
        if cue.words is not None:
            f, t = cue.words
            if t > nw:
                self.error(path, f"word {t} does not exist; the voiceover has {nw} words.",
                           f"Use word numbers from 1 to {nw} (see fvs_project_get).")
                return None
            end = self.end if t == nw else self._word_start(t + 1)
            return self._word_start(f), end, _span(f, t, "word")
        if cue.seconds is not None:
            return cursor, cursor + cue.seconds, f"{cue.seconds:g} s"
        return cursor, self.end, "the rest of the video"

    def _in(self, k: int, seg: Any, number: int, video_start: float, end: float
            ) -> tuple[float, float | None]:
        """(the clip time the segment starts at, how long after its start the shown
        moment comes, or None without ``show``)."""
        show, path = seg.show, f"timeline.segments[{k}]"
        if show is None:
            return seg.in_, None
        if seg.in_:
            self.error(f"{path}.in", '"in" and "show" both say where the clip starts.',
                       'Leave out "in" when using "show".')
        moment = show.moment
        if show.mark is not None:
            known = self.ctx.moments.get(number, {})
            moment = known.get(show.mark.strip().lower())
            if moment is None:
                have = ", ".join(repr(n) for n in sorted(known)) or "none"
                self.error(f"{path}.show.mark", f"clip #{number} has no moment called "
                           f"{show.mark!r} (it has: {have}).",
                           "Add it with fvs_clip_marks, or give the clip time as "
                           "show.moment.")
                return 0.0, None
        lead = show.after if show.after is not None else round(show.at - video_start, 4)
        length = end - video_start
        footage = lead * seg.pace  # clip seconds before the moment
        if not 0 <= lead < length:
            self.error(f"{path}.show", f"this segment is on screen from {video_start:.2f} to "
                       f"{end:.2f} s, so the moment cannot show {lead:.2f} s after it starts.",
                       f"Use an at from {video_start:.2f} to below {end:.2f} (after from 0 "
                       f"to below {length:.2f}), or cue the segment differently.")
            return 0.0, None
        if moment < footage:
            latest = moment / seg.pace
            self.error(f"{path}.show", f"the moment is {moment:g} s into clip #{number}, so "
                       f"it cannot show {lead:.2f} s after the segment starts.",
                       f"Use an after of at most {latest:g} (an at of at most "
                       f"{video_start + latest:.2f}).")
            return 0.0, None
        return round(moment - footage, 3), lead

    def _fit(self, k: int, start: float, number: int, length: float, what: str) -> float:
        """Where ``length`` seconds of footage that start ``start`` seconds into the clip
        end in it; they have to end inside it."""
        clip = self.ctx.clips[number]
        duration = float(clip["duration_s"] or 0)
        path = f"timeline.segments[{k}]"
        if start >= duration:
            self.error(f"{path}.in", f"in {start:g} s is at or past the end of clip "
                       f"#{number} ({duration:.1f} s).",
                       f"Use an in below {duration:.1f}.")
            return start
        have = duration - start
        if length <= have + 1e-6:
            return round(start + length, 4)
        options = []
        if duration >= length:
            options.append(f"use an earlier in (≤ {duration - length:.1f})")
        options += ["cue less", "or use another clip"]
        self.shortfalls += 1
        verb = "need" if what.startswith(("sentences", "words")) else "needs"
        self.error(path, f"clip #{number} has {have:.1f} s left after {start:g} s but {what} "
                   f"{verb} {length:.1f} s.", ("; ".join(options) + ".").capitalize())
        return duration

    def run(self) -> dict[str, Any]:
        spec, out, cursor = self.spec, [], 0.0
        for k, seg in enumerate(spec.timeline.segments):
            path = f"timeline.segments[{k}]"
            number = self.ctx.clip_number(seg.clip)
            bounds = self._cue_bounds(k, seg, cursor)
            if number is None:
                allowed = ", ".join(f"#{n}" for n in sorted(self.ctx.clips))
                self.error(f"{path}.clip", f"clip {seg.clip!r} is not one of this project's "
                           f"clips ({allowed}).", f"Use one of {allowed}.")
            if bounds is None or number is None:
                cursor = snap(bounds[1]) if bounds else cursor
                continue
            start, end, what = snap(bounds[0]), snap(bounds[1]), bounds[2]
            if abs(start - cursor) > HALF_FRAME:
                gap = "a gap" if start > cursor else "an overlap"
                self.error(f"{path}.cue", f"this segment starts at {start:.2f} s but the "
                           f"previous one ends at {cursor:.2f} s ({gap}).",
                           "Cue segments in order so each starts where the last ended, "
                           "e.g. sentences [1], [2, 3], [4] …")
            if end > self.end + HALF_FRAME:
                self.error(f"{path}.cue", f"{what} runs to {end:.2f} s, past the end of the "
                           f"video at {self.end:.2f} s.", 'Shorten it or use {"until": "end"}.')
                end = self.end
            if end - start < 1 / FPS:
                self.error(f"{path}.cue", "this segment covers no time.",
                           "Remove it or give it a cue with some length.")
                cursor = max(cursor, end)
                continue
            footage = round((end - start) * seg.pace, 4)
            src_in, lead = self._in(k, seg, number, start, end)
            src_out = self._fit(k, src_in, number, footage, what)
            if end - start < 0.4:
                self.warnings.append(f"{path} lasts only {end - start:.2f} s.")
            clip = self.ctx.clips[number]
            if clip.get("range_to") is not None and (
                    src_in < clip["range_from"] - 0.05 or src_out > clip["range_to"] + 0.05):
                self.warnings.append(
                    f"{path} shows clip #{number} at {round(src_in, 2):g}–"
                    f"{round(src_out, 2):g} s, outside the "
                    f"range this project is made from, {clip['mark']!r} "
                    f"({clip['range_from']:g}–{clip['range_to']:g} s).")
            spoken = [s for s, (a, b) in zip(self.sentences, self.slots, strict=True)
                      if a < end - HALF_FRAME and b > start + HALF_FRAME]
            out.append({
                "index": k, "clip": number, "clip_id": self.ctx.clips[number]["id"],
                "out_start": start, "out_end": end, "src_in": src_in, "src_out": src_out,
                **({} if seg.pace == 1 else {"speed": seg.pace}),
                **({} if lead is None else {"moment_at": snap(start + lead)}),
                "sentences": [s["i"] for s in spoken],
                "text": " ".join(s["spoken"] for s in spoken),
            })
            cursor = end
        if cursor < self.end - HALF_FRAME and not self.errors:
            self.error("timeline.segments", f"the segments stop at {cursor:.2f} s but the "
                       f"voiceover needs the video to run to {self.end:.2f} s.",
                       'End the last segment with {"until": "end"}, or add segments.')
        size = self._size(out)
        self._rules()
        return {"duration_s": self.end, "fps": FPS, "size": list(size),
                "voiceover_id": self.ctx.timings.get("voiceover_id"),
                "segments": out, "warnings": self.warnings}

    def _size(self, segments: list[dict[str, Any]]) -> tuple[int, int]:
        """The video's size, with a warning for each clip that would be enlarged."""
        used = {s["clip"]: self.ctx.clips[s["clip"]] for s in segments}
        setting = self.ctx.video_size
        w, h = frame_size(list(used.values()), setting)
        why, fix = (("the size of its largest clip", "Use clips of one size")
                    if setting == "clips" else
                    (f"Settings → Video → Size {setting}",
                     "Choose a smaller size, or the clips' own, in Settings → Video"))
        for number, clip in used.items():
            cw, ch = clip_size(clip)
            if cw and ch and (cw < w or ch < h):
                self.warnings.append(
                    f"Clip #{number} is {cw}×{ch}, so to fill this {w}×{h} video ({why}) "
                    f"it would be enlarged and look softer. {fix} to keep every shot sharp.")
        return w, h

    def _rules(self) -> None:
        spec, ctx = self.spec, self.ctx
        if self.end > spec.output.max_seconds:
            self.error("output.max_seconds", f"the video would last {self.end:.1f} s, more "
                       f"than the maximum of {spec.output.max_seconds:g} s.",
                       "Shorten the script, or raise the maximum in Settings.")
        if spec.captions.style not in ctx.caption_styles:
            styles = ", ".join(sorted(ctx.caption_styles))
            self.error("captions.style", f"there is no caption style "
                       f"{spec.captions.style!r}.", f"Use one of: {styles}.")
        for j, o in enumerate(spec.captions.overrides):
            if o.word > len(self.words):
                self.error(f"captions.overrides[{j}].word", f"word {o.word} does not exist; "
                           f"the voiceover has {len(self.words)} caption words.",
                           f"Use a word number from 1 to {len(self.words)}.")
        hook = spec.hook.text if spec.hook.text is not None else ctx.script_hook
        if hook and len(hook.split()) > HOOK_MAX_WORDS:
            self.error("hook.text", f"the hook has {len(hook.split())} words; the limit "
                       f"is {HOOK_MAX_WORDS}.", "Shorten the hook to 8 words or fewer.")
        if spec.hook.seconds > self.end:
            self.error("hook.seconds", "the hook would show longer than the video.",
                       f"Use at most {self.end:.1f} s.")
        if spec.cover.at_seconds >= self.end:
            self.error("cover.at_seconds", f"{spec.cover.at_seconds:g} s is past the end of "
                       f"the video ({self.end:.1f} s).", f"Pick a time below {self.end:.1f}.")
        music = spec.audio.music
        if music is not None:
            asset = ctx.assets.get(music.asset)
            if asset is None:
                self.error("audio.music.asset", f"there is no music asset {music.asset!r}.",
                           "List music with fvs_assets_list, or import a track with "
                           "fvs_asset_import.")
            elif asset["duration_s"] and music.start_at >= asset["duration_s"]:
                self.error("audio.music.start_at", f"start_at {music.start_at:g} s is past "
                           f"the end of {music.asset} ({asset['duration_s']:.1f} s).",
                           f"Use a start_at below {asset['duration_s']:.1f}.")


def resolve(spec: EditSpec, ctx: Context) -> dict[str, Any]:
    """The resolved timeline, or an FvsError listing every problem."""
    r = _Resolver(spec, ctx)
    timeline = r.run()
    if r.errors:
        only_short = r.shortfalls == len(r.errors)
        first = r.errors[0]
        raise FvsError(
            ErrorCode.CUE_UNRESOLVED if only_short else ErrorCode.SPEC_INVALID,
            f"The Edit Spec has {len(r.errors)} problem(s); first, {first['path']}: "
            f"{first['problem']}",
            "Fix each problem in details (each has a path and a fix). Nothing was saved.",
            details=r.errors)
    return timeline
