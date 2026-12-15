"""Edit Spec → FFmpeg render plan (RND-1, EDT-6–8, CAP-1–6, AUD-1–4; DS 5.5).

Stages, each a function so a new edit feature means one schema field and one stage
change (NFR-M2):

1. Resolve: done by ``fvs.spec.resolve`` before this module is called.
2. Video per segment: seek and cut at the input, the output frame rate, the picture
   (``picture``), exact trim. A clip the size of the video passes untouched; otherwise it
   is scaled with Lanczos until it covers the video (smaller only for a smaller
   Settings → Video → Size, larger only for a smaller clip or a larger setting) and the
   rest cropped. An HDR clip in a standard-colour video is tone-mapped. There is no zoom,
   pan, fade, slow motion, freeze or loop. A segment with a ``speed`` above 1 plays its
   footage that much faster (only when the creator asks), its own sound too.
3. Join: every segment follows the last with a cut (``concat``).
4. (P2 overlays.)
5. Captions and hook: one ASS file, burned in last with ``subtitles``.
6. Audio: voice; the clips' own sound per segment (mute, duck or keep); music from
   ``start_at``, looped, faded; ducking under the voice; mix; loudness in two passes
   (an audio-only pass measures, the render applies the measured values).
7. Output: by default the clips' own size (``timeline["size"]``: 4K stays 4K) and
   settings (``video_format``): their exact frame rate (60000/1001 stays 59.94; else
   ``output_fps``), codec, bit depth and colour (HEVC clips stay HEVC, HDR clips stay
   10-bit HDR, else H.264 8-bit) at constant, visually lossless quality. Settings → Video
   can set the frame rate, size, standard colour and TikTok's bitrate instead. AAC
   48 kHz, fast start, progress. Cuts sit on the 1/30 s timeline grid.

Ducking uses a volume envelope built from the voiceover's sentence times (0.15 s ramps)
rather than a compressor keyed by the voice: the times are known exactly, so the drop
is exactly ``duck_db`` and AC-5 does not depend on how loud the voice happens to be.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from fvs.compile.ass import build_ass
from fvs.compile.graph import Graph, f
from fvs.media.encoders import CPU_ENCODER, SDR_H264, TONEMAP, VideoFormat, output_args
from fvs.settings import SafeZoneSettings, VideoQuality
from fvs.spec.models import EditSpec, Reframe
from fvs.spec.resolve import clip_size

FPS = 30
TIKTOK_RATES = (24, 25, 30, 50, 60)
SAMPLE_RATE = 48_000
DUCK_RAMP_S = 0.15
INPUT_MARGIN_S = 0.25  # read a little past the cut so the trim, not the input, ends it
AUDIO_FMT = f("aformat", sample_rates=SAMPLE_RATE, channel_layouts="stereo")
DECODE_THREADS = 4  # per clip input (see input_args)


def output_fps(clip_rates: list[float | None], setting: int = 0) -> int:
    """The render's frame rate: the setting when it names one, else the fastest clip's
    rate as the nearest TikTok rate (24-60 fps), so 60 fps footage stays 60 fps."""
    if setting:
        return setting
    rates = [r for r in clip_rates if r]
    if not rates:
        return FPS
    return min(TIKTOK_RATES, key=lambda r: abs(r - min(max(rates), 60.0)))


@dataclass
class Inputs:
    clips: dict[int, dict[str, Any]]  # number → clip row (path, has_audio, duration_s)
    voice_path: Path
    timings: dict[str, Any]
    style: dict[str, Any]
    font: str
    safe: SafeZoneSettings
    hook_text: str | None
    music: dict[str, Any] | None = None  # asset row
    fonts_dir: str | None = None  # relative to the working folder
    encoder: str = CPU_ENCODER  # a key of ENCODER_ARGS
    fps: int | Fraction = FPS  # output frame rate: the clips' exact one, else output_fps
    video: VideoFormat = SDR_H264  # output codec, bit depth and colour, from video_format
    size: tuple[int, int] = (1080, 1920)  # output width and height (timeline["size"])
    quality: VideoQuality = "visually_lossless"  # Settings → Video → Quality
    hdr_clips: frozenset[int] = frozenset()  # numbers of the clips filmed in HDR


@dataclass
class RenderPlan:
    args: list[str]  # the final render, after "ffmpeg"
    measure_args: list[str]  # the audio-only loudness pass
    ass: str | None  # caption file text, to write at ``ass_name``
    duration_s: float


# ---- stage 2: video per segment ----------------------------------------------------------


def fit_frame(clip: tuple[int, int], size: tuple[int, int], r: Reframe) -> list[str]:
    """The filters that bring a clip's upright picture to the video's ``size``: none when
    they match; else a Lanczos scale (the sharpest scaler) until the picture just covers
    the video, when that changes its size, and a crop of the rest at the focus point."""
    (cw, ch), (w, h) = clip, size
    if (cw, ch) == (w, h) or not cw or not ch:  # same size, or unknown: never scale
        return []
    chain = []
    if max(w / cw, h / ch) != 1:
        chain.append(f("scale", w=w, h=h, force_original_aspect_ratio="increase",
                       flags="lanczos"))
    chain.append(f("crop", w, h, x=f"(iw-ow)*{r.focus_x:g}", y=f"(ih-oh)*{r.focus_y:g}"))
    return chain


def picture(number: int, inputs: Inputs, r: Reframe) -> list[str]:
    """The filters that make clip ``number``'s upright frames the video's picture: its
    size (``fit_frame``), then the tone mapping when an HDR clip goes into a
    standard-colour video. The render, its picture check and the stills all use it."""
    chain = fit_frame(clip_size(inputs.clips[number]), inputs.size, r)
    if number in inputs.hdr_clips and not inputs.video.hdr:
        chain.append(TONEMAP)
    return chain


def speed_up(seg: dict[str, Any]) -> str:
    """The timestamp filter that starts the segment at 0 and plays it at its speed."""
    speed = seg.get("speed", 1)
    return "setpts=PTS-STARTPTS" if speed == 1 else f"setpts=(PTS-STARTPTS)/{speed:g}"


def _segment_video(g: Graph, idx: int, seg: dict[str, Any], spec: EditSpec,
                   inputs: Inputs) -> str:
    length = round(seg["out_end"] - seg["out_start"], 4)
    chain = [speed_up(seg), f("fps", inputs.fps),
             *picture(seg["clip"], inputs, spec.reframe),
             # The picture is already upright, so a phone's rotation tag must not reach
             # the output (it would turn the video sideways in players).
             f("trim", duration=length), "setpts=PTS-STARTPTS",
             f("format", inputs.video.pix_fmt), f("setsar", 1),
             f("sidedata", mode="delete", type="DISPLAYMATRIX")]
    return g.one([f"{idx}:v"], chain, "seg")


# ---- stage 3: join -----------------------------------------------------------------------


def _join(g: Graph, labels: list[str]) -> str:
    if len(labels) == 1:
        return labels[0]
    return g.one(labels, [f("concat", n=len(labels), v=1, a=0)], "j")


# ---- stage 6: audio ----------------------------------------------------------------------


def speech_windows(timings: dict[str, Any]) -> list[tuple[float, float]]:
    out = []
    for s in timings["sentences"]:
        if s["words"]:
            out.append((s["words"][0]["start"], s["words"][-1]["end"]))
    return out


def duck_volume(windows: list[tuple[float, float]], duck_db: float) -> str:
    """A ``volume`` expression: ``duck_db`` while the voice speaks, 0 dB otherwise."""
    if not windows:
        return "1"
    r = DUCK_RAMP_S
    parts = [f"clip(min((t-{a - r:.3f})/{r},({b + r:.3f}-t)/{r}),0,1)" for a, b in windows]
    env = parts[0]
    for p in parts[1:]:
        env = f"max({env},{p})"
    gain = 10 ** (duck_db / 20)
    return f"1-{1 - gain:.5f}*{env}"


def audio_stems(g: Graph, spec: EditSpec, timeline: dict[str, Any], inputs: Inputs,
                voice_idx: int, music_idx: int | None) -> dict[str, str]:
    """Each track as it goes into the mix (after ducking): voice, original, music."""
    total = timeline["duration_s"]
    windows = speech_windows(inputs.timings)
    stems = {"voice": g.one([f"{voice_idx}:a"], [AUDIO_FMT, "apad", f("atrim", duration=total),
                                                 "asetpts=PTS-STARTPTS"], "voice")}

    orig = spec.audio.original
    if orig.mode != "mute" and any(inputs.clips[s["clip"]]["has_audio"]
                                   for s in timeline["segments"]):
        parts = []
        for idx, seg in enumerate(timeline["segments"]):
            length = round(seg["out_end"] - seg["out_start"], 4)
            if inputs.clips[seg["clip"]]["has_audio"]:
                faster = [f("atempo", seg["speed"])] if "speed" in seg else []
                chain = ["asetpts=PTS-STARTPTS", *faster, AUDIO_FMT, "apad",
                         f("atrim", duration=length), "asetpts=PTS-STARTPTS"]
                parts.append(g.one([f"{idx}:a"], chain, "oa"))
            else:
                parts.append(g.one([], [f("aevalsrc", "0", d=length, s=SAMPLE_RATE),
                                        AUDIO_FMT], "oa"))
        original = g.one(parts, [f("concat", n=len(parts), v=0, a=1)], "orig")
        if orig.mode == "duck":
            original = g.one([original], [f("volume", volume=duck_volume(windows,
                                                                         orig.duck_db),
                                            eval="frame")], "orig")
        stems["original"] = original

    music = spec.audio.music
    if music is not None and music_idx is not None:
        chain = [AUDIO_FMT, f("atrim", duration=total), "asetpts=PTS-STARTPTS",
                 f("volume", f"{music.gain_db:g}dB")]
        if music.fade_in:
            chain.append(f("afade", t="in", d=music.fade_in))
        if music.fade_out:
            chain.append(f("afade", t="out", st=max(0.0, total - music.fade_out),
                           d=music.fade_out))
        if music.duck:
            chain.append(f("volume", volume=duck_volume(windows, -14.0), eval="frame"))
        stems["music"] = g.one([f"{music_idx}:a"], chain, "music")
    return stems


def _audio(g: Graph, spec: EditSpec, timeline: dict[str, Any], inputs: Inputs,
           voice_idx: int, music_idx: int | None) -> str:
    mix = list(audio_stems(g, spec, timeline, inputs, voice_idx, music_idx).values())
    if len(mix) == 1:
        return mix[0]
    return g.one(mix, [f("amix", inputs=len(mix), normalize=0, duration="first")], "mix")


def loudnorm(spec: EditSpec, measured: dict[str, Any] | None) -> str:
    """Pass 1 (``measured`` None) prints the measurement; pass 2 applies it linearly."""
    target = spec.audio.loudness
    # Aim 0.5 dB under the true-peak limit: AAC encoding can add a little.
    opts: dict[str, object] = {"I": target.target_lufs, "TP": target.true_peak_db - 0.5,
                               "LRA": 11}
    if measured is None:
        return f("loudnorm", **opts, print_format="json")
    return f("loudnorm", **opts, measured_I=measured["input_i"],
             measured_TP=measured["input_tp"], measured_LRA=measured["input_lra"],
             measured_thresh=measured["input_thresh"], offset=measured["target_offset"],
             linear="true")


def peak_limiter(spec: EditSpec) -> str:
    """The last audio step, at the output rate. When loudnorm has to limit, it does so at
    192 kHz; resampling to 48 kHz and AAC then let true peaks creep past the limit
    (-0.7 dBTP against -1 on a dense ElevenLabs voice). This holds them 1 dB under the
    limit, leaving AAC its margin; it only touches peaks (no auto level) and keeps the
    audio in sync with the picture (latency compensated)."""
    limit = 10 ** ((spec.audio.loudness.true_peak_db - 1.0) / 20)
    return f("alimiter", limit=round(limit, 4), attack=1, release=50, level="false",
             latency="true")


def parse_loudnorm(stderr: str) -> dict[str, Any]:
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, re.DOTALL)
    if match is None:
        raise ValueError("loudnorm printed no measurement")
    return json.loads(match.group(0))


# ---- the whole plan ----------------------------------------------------------------------


def input_args(timeline: dict[str, Any], spec: EditSpec, inputs: Inputs, *,
                audio_only: bool) -> tuple[list[str], int, int | None]:
    args: list[str] = []
    for seg in timeline["segments"]:
        clip = inputs.clips[seg["clip"]]
        src_len = seg["src_out"] - seg["src_in"] + INPUT_MARGIN_S
        if audio_only:
            args.append("-vn")
        else:
            # Every segment is its own input, and each decoder otherwise takes a thread and
            # frame buffers per CPU thread although only one plays at a time: a 6-segment
            # 1080×1920 60 fps render peaked at 1.55 GB and 114 threads; with 4 per input
            # 1.14 GB and 60 threads, 10 % slower.
            args += ["-threads", str(DECODE_THREADS)]
        args += ["-ss", f"{seg['src_in']:.4f}", "-t", f"{src_len:.4f}", "-i", clip["path"]]
    voice_idx = len(timeline["segments"])
    args += ["-i", str(inputs.voice_path)]
    music_idx = None
    if spec.audio.music is not None and inputs.music is not None:
        music_idx = voice_idx + 1
        args += ["-stream_loop", "-1", "-ss", f"{spec.audio.music.start_at:.3f}",
                 "-i", inputs.music["path"]]
    return args, voice_idx, music_idx


def caption_ass(spec: EditSpec, inputs: Inputs, total: float) -> str | None:
    """The caption and hook layer as ASS text, or None when there is nothing to show."""
    hook = spec.hook.text if spec.hook.text is not None else inputs.hook_text
    if spec.captions.mode == "off" and not hook:
        return None
    return build_ass(timings=inputs.timings, captions=spec.captions, style=inputs.style,
                     font=inputs.font, hook_text=hook, hook_seconds=spec.hook.seconds,
                     end_s=total, safe=inputs.safe, size=inputs.size)


def compile_render(spec: EditSpec, timeline: dict[str, Any], inputs: Inputs, *,
                   ass_name: str, out_name: str,
                   measured: dict[str, Any] | None = None) -> RenderPlan:
    total = timeline["duration_s"]
    ass_text = caption_ass(spec, inputs, total)

    # Pass 1: audio only, measure loudness.
    ga = Graph()
    in_args, v_idx, m_idx = input_args(timeline, spec, inputs, audio_only=True)
    measured_out = ga.one([_audio(ga, spec, timeline, inputs, v_idx, m_idx)],
                          [loudnorm(spec, None)], "aout")
    measure = ["-hide_banner", "-nostats", *in_args, "-filter_complex", ga.render(),
               "-map", f"[{measured_out}]", "-f", "null", "-"]

    # Pass 2: the render.
    g = Graph()
    in_args, v_idx, m_idx = input_args(timeline, spec, inputs, audio_only=False)
    video = _join(g, [_segment_video(g, i, s, spec, inputs)
                      for i, s in enumerate(timeline["segments"])])
    if ass_text is not None:
        sub = f"subtitles=filename={ass_name}"
        if inputs.fonts_dir:
            sub += f":fontsdir={inputs.fonts_dir}"
        video = g.one([video], [sub, f("format", inputs.video.pix_fmt)], "cap")
    g.chain([video], ["null"], ["vout"])
    mixed = _audio(g, spec, timeline, inputs, v_idx, m_idx)
    g.chain([mixed], [loudnorm(spec, measured), AUDIO_FMT, peak_limiter(spec)], ["aout"])
    args = ["-y", "-hide_banner", "-nostats", "-progress", "pipe:1", *in_args,
            "-filter_complex", g.render(), "-map", "[vout]", "-map", "[aout]",
            *output_args(inputs.encoder, inputs.video, inputs.size, inputs.quality),
            "-r", str(inputs.fps),
            "-c:a", "aac", "-b:a", "192k",
            "-ar", str(SAMPLE_RATE), "-ac", "2", "-movflags", "+faststart",
            "-t", f"{total:.4f}", out_name]
    return RenderPlan(args=args, measure_args=measure, ass=ass_text, duration_s=total)
