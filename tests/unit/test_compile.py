"""Compiler structure, graph escaping and the caption file (RND-1, CAP-1–6, EDT-6–8,
AUD-1–3, DS 5.5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from fvs.compile.ass import build_ass, colour, ts
from fvs.compile.compiler import Inputs, compile_render, duck_volume, output_fps, parse_loudnorm
from fvs.compile.graph import Graph, f, value
from fvs.media import encoders
from fvs.settings import SafeZoneSettings
from fvs.spec.models import Captions, EditSpec
from fvs.spec.resolve import Context, resolve
from fvs.spec.templates import CAPTION_STYLES
from tests.conftest import TIMINGS

CLIPS = {1: {"id": "c1", "duration_s": 20.0, "content_hash": "h1", "path": "/in/a.mp4",
             "has_audio": 1, "width": 1080, "height": 1920},
         2: {"id": "c2", "duration_s": 3.0, "content_hash": "h2", "path": "/in/b.mp4",
             "has_audio": 0, "width": 1080, "height": 1920}}


MUSIC = {"id": "a1", "name": "rain", "duration_s": 60.0, "path": "/assets/music/rain.mp3"}


def _plan(measured: dict | None = None, music: dict | None = None, encoder: str = "libx264",
          video: encoders.VideoFormat = encoders.SDR_H264, fps: object = 30,
          clips: dict | None = None, video_size: str = "clips",
          hdr_clips: frozenset[int] = frozenset(), **over: object):
    clips = clips or CLIPS
    spec = EditSpec.model_validate({"project": 1, "timeline": {"segments": [
        {"clip": 1, "in": 2, "cue": {"sentences": [1]}},
        {"clip": 2, "in": 0.5, "cue": {"sentences": [2]}},
        {"clip": 1, "in": 9, "cue": {"until": "end"}}]}, **over})
    timeline = resolve(spec, Context(timings=TIMINGS, clips=clips,
                                     caption_styles=set(CAPTION_STYLES),
                                     assets={MUSIC["name"]: MUSIC} if music else {},
                                     video_size=video_size))
    inputs = Inputs(clips=clips, voice_path=Path("voice/v.wav"), timings=TIMINGS,
                    style=CAPTION_STYLES["bold_yellow"], font="Montserrat",
                    safe=SafeZoneSettings(), hook_text="Volcanoes make lightning",
                    fonts_dir="../../assets/fonts", music=music, encoder=encoder,
                    video=video, fps=fps, size=tuple(timeline["size"]), hdr_clips=hdr_clips)
    return compile_render(spec, timeline, inputs, ass_name="captions/x.ass",
                          out_name="renders/x.mp4", measured=measured)


def test_the_encoder_follows_the_choice() -> None:
    """RND-6: libx264 on the CPU, or a hardware encoder; the rest of the command is the
    same."""
    cpu, gpu = _plan().args, _plan(encoder="h264_nvenc").args
    assert cpu[cpu.index("-c:v") + 1] == "libx264" and cpu[cpu.index("-crf") + 1] == "17"
    assert "-maxrate" not in cpu and "-maxrate" not in gpu  # quality is not capped
    assert gpu[gpu.index("-c:v") + 1] == "h264_nvenc" and "-cq" in gpu
    assert cpu[cpu.index("-pix_fmt"):] == gpu[gpu.index("-pix_fmt"):]


def test_output_frame_rate_follows_the_clips_at_tiktok_rates() -> None:
    """60 fps phone footage stays 60 fps; nothing goes over TikTok's 60."""
    assert output_fps([59.96]) == 60 and output_fps([29.97, 59.94]) == 60
    assert output_fps([23.976]) == 24 and output_fps([25.0]) == 25
    assert output_fps([120.0]) == 60 and output_fps([None]) == 30 and output_fps([]) == 30
    assert output_fps([59.96], setting=30) == 30  # Settings → Video can fix one rate


def test_pick_encoder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(encoders, "gpu_encoder", lambda fmt: f"{fmt.codec}_nvenc")
    assert encoders.pick_encoder("gpu") == "h264_nvenc"
    assert encoders.pick_encoder("gpu", encoders.VideoFormat("hevc")) == "hevc_nvenc"
    assert encoders.pick_encoder("cpu") == "libx264"
    assert encoders.pick_encoder("cpu", encoders.VideoFormat("hevc")) == "libx265"
    monkeypatch.setattr(encoders, "gpu_encoder", lambda fmt: None)  # no usable GPU encoder
    assert encoders.pick_encoder("gpu") == "libx264"


def _probe(codec: str = "hevc", transfer: str | None = "bt709", pix: str = "yuv420p"):
    from fvs.analyze.probe import Probe
    return Probe(duration_s=5.0, start_s=0, width=1080, height=1920, rotation=0, fps=60.0,
                 is_vfr=False, video_codec=codec, pix_fmt=pix, bit_rate=None,
                 has_audio=True, audio_codec="aac", sample_rate=48_000, channels=2,
                 container="mov,mp4", color_transfer=transfer,
                 color_primaries="bt2020" if transfer == "arib-std-b67" else "bt709",
                 color_space="bt2020nc" if transfer == "arib-std-b67" else "bt709")


def test_the_output_keeps_the_clips_video_properties() -> None:
    """HDR clips give a 10-bit HDR video with their colour tags, HEVC clips stay HEVC,
    anything else is 8-bit H.264."""
    hlg = _probe(transfer="arib-std-b67", pix="yuv420p10le")
    hdr = encoders.video_format([hlg, hlg])
    assert (hdr.codec, hdr.ten_bit, hdr.pix_fmt) == ("hevc", True, "yuv420p10le")
    assert (hdr.primaries, hdr.transfer, hdr.matrix) == ("bt2020", "arib-std-b67", "bt2020nc")
    assert encoders.video_format([_probe()]) == encoders.VideoFormat("hevc")
    assert encoders.video_format([_probe(), _probe("h264")]) == encoders.SDR_H264
    # Mixed: not HDR; the HDR clip is tone-mapped, so the video is tagged standard colour.
    mixed = encoders.video_format([hlg, _probe()])
    assert not mixed.hdr and mixed.transfer == "bt709"
    assert encoders.video_format([]) == encoders.SDR_H264


def test_standard_colour_is_8_bit_h264_whatever_the_clips() -> None:
    """Settings → Video → Colour "sdr": 8-bit H.264; tagged BT.709 when HDR clips were
    tone-mapped into it, untouched otherwise."""
    hlg = _probe(transfer="arib-std-b67", pix="yuv420p10le")
    sdr = encoders.video_format([hlg, hlg], "sdr")
    assert (sdr.codec, sdr.ten_bit, sdr.hdr) == ("h264", False, False)
    assert (sdr.primaries, sdr.transfer, sdr.matrix) == ("bt709", "bt709", "bt709")
    assert encoders.video_format([_probe()], "sdr") == encoders.SDR_H264  # HEVC SDR clip


def test_output_args_set_profile_pixel_format_and_colour() -> None:
    hdr = encoders.VideoFormat("hevc", True, "bt2020", "arib-std-b67", "bt2020nc")
    gpu = encoders.output_args("hevc_nvenc", hdr)
    assert gpu[gpu.index("-profile:v") + 1] == "main10" and "hvc1" in gpu
    assert gpu[gpu.index("-pix_fmt") + 1] == "p010le"
    assert gpu[gpu.index("-color_trc") + 1] == "arib-std-b67"
    assert gpu[gpu.index("-colorspace") + 1] == "bt2020nc"
    cpu = encoders.output_args("libx265", hdr)
    assert cpu[cpu.index("-pix_fmt") + 1] == "yuv420p10le"
    sdr = encoders.output_args("h264_nvenc", encoders.SDR_H264)
    assert sdr == [*encoders.ENCODER_ARGS["h264_nvenc"],
                   *encoders.CONSTANT_QUALITY["h264_nvenc"], "-pix_fmt", "yuv420p"]
    hevc = encoders.output_args("hevc_nvenc", encoders.VideoFormat("hevc"))
    assert hevc[hevc.index("-profile:v") + 1] == "main" and "-color_trc" not in hevc


def test_renders_use_uncapped_constant_quality() -> None:
    """Constant quality for every format; hevc_nvenc gets an explicit maxrate, since NVENC
    otherwise caps HEVC at about 16 Mb/s whatever -cq says."""
    hevc = encoders.output_args("hevc_nvenc", encoders.VideoFormat("hevc"))
    assert "-cq" in hevc and hevc[hevc.index("-b:v") + 1] == "0"
    assert hevc[hevc.index("-maxrate") + 1] == "80M"
    # A 4K video has 4 times the pixels, so it gets 4 times the room, not a 1080p squeeze.
    uhd = encoders.output_args("hevc_nvenc", encoders.VideoFormat("hevc"), (2160, 3840))
    assert uhd[uhd.index("-maxrate") + 1] == "320M" and uhd[uhd.index("-bufsize") + 1] == "640M"
    h264 = encoders.output_args("h264_nvenc", encoders.SDR_H264)
    assert h264[h264.index("-cq") + 1] == "18" and h264[h264.index("-b:v") + 1] == "0"


def test_maximum_quality_is_five_steps_better_everywhere() -> None:
    """Settings → Video → Quality: maximum lowers CRF/CQ/QP by 5 and doubles the ceiling."""
    best = encoders.output_args("hevc_nvenc", encoders.VideoFormat("hevc"), quality="maximum")
    assert best[best.index("-cq") + 1] == "12" and best[best.index("-maxrate") + 1] == "160M"
    x264 = encoders.output_args("libx264", encoders.SDR_H264, quality="maximum")
    assert x264[x264.index("-crf") + 1] == "12"
    amf = encoders.output_args("h264_amf", encoders.SDR_H264, quality="maximum")
    assert (amf[amf.index("-qp_i") + 1], amf[amf.index("-qp_p") + 1]) == ("12", "14")
    vt = encoders.output_args("hevc_videotoolbox", encoders.VideoFormat("hevc"),
                              quality="maximum")
    assert vt[vt.index("-q:v") + 1] == "90"
    assert "maximum" not in "".join(_plan().args)  # the default stays visually lossless


def test_tiktok_quality_is_a_10_to_15_mbps_bitrate() -> None:
    """Settings → Video → Quality "tiktok": 12 Mb/s average, 15 peak at 1080p, in place of
    constant quality; more for a larger picture."""
    x264 = encoders.output_args("libx264", encoders.SDR_H264, quality="tiktok")
    assert "-crf" not in x264
    assert x264[x264.index("-b:v"):x264.index("-b:v") + 6] == ["-b:v", "12M", "-maxrate",
                                                               "15M", "-bufsize", "30M"]
    nvenc = encoders.output_args("h264_nvenc", encoders.SDR_H264, quality="tiktok")
    assert "-cq" not in nvenc and nvenc[nvenc.index("-rc") + 1] == "vbr"
    amf = encoders.output_args("hevc_amf", encoders.VideoFormat("hevc"), quality="tiktok")
    assert "-qp_i" not in amf and amf[amf.index("-rc") + 1] == "vbr_peak"
    uhd = encoders.output_args("hevc_nvenc", encoders.VideoFormat("hevc"), (2160, 3840),
                               quality="tiktok")
    assert (uhd[uhd.index("-b:v") + 1], uhd[uhd.index("-maxrate") + 1]) == ("48M", "60M")


def test_the_output_keeps_the_clips_exact_frame_rate() -> None:
    """59.94 fps phone footage stays 60000/1001, not rounded to 60; mixed or faster
    clips fall back to output_fps."""
    from fractions import Fraction

    from fvs.analyze.probe import Probe
    ntsc = Probe(**{**_probe().__dict__, "rate": "60000/1001"})
    assert encoders.video_format([ntsc, ntsc]).fps == Fraction(60000, 1001)
    sixty = Probe(**{**ntsc.__dict__, "rate": "60/1"})
    assert encoders.video_format([ntsc, sixty]).fps is None
    assert encoders.video_format([Probe(**{**ntsc.__dict__, "rate": "120/1"})]).fps is None
    args = _plan(fps=Fraction(60000, 1001)).args
    assert args[args.index("-r") + 1] == "60000/1001"
    graph = args[args.index("-filter_complex") + 1]
    assert "fps=60000/1001" in graph or "fps='60000/1001'" in graph


def test_an_hdr_render_works_in_ten_bit() -> None:
    hdr = encoders.VideoFormat("hevc", True, "bt2020", "arib-std-b67", "bt2020nc")
    args = _plan(encoder="hevc_nvenc", video=hdr).args
    graph = args[args.index("-filter_complex") + 1]
    assert "format=yuv420p10le" in graph and "format=yuv420p," not in graph
    assert args[args.index("-c:v") + 1] == "hevc_nvenc"


def test_values_are_quoted_only_when_needed() -> None:
    assert value(1080) == "1080" and value(0.5) == "0.5" and value(2.0) == "2"
    assert value("if(gt(t,1),2,3)") == "'if(gt(t,1),2,3)'"
    assert value("it's") == "'it'\\''s'"
    assert f("scale", 1080, 1920, force_original_aspect_ratio="increase") == \
        "scale=1080:1920:force_original_aspect_ratio=increase"


def test_graph_labels_and_chains() -> None:
    g = Graph()
    a, b = g.chain(["0:v"], ["split"], 2, "s")
    out = g.one([a, b], ["hstack"])
    assert g.render() == f"[0:v]split[{a}][{b}];[{a}][{b}]hstack[{out}]"


def test_inputs_are_cut_at_the_source_with_a_margin() -> None:
    args = _plan().args
    i = [k for k, a in enumerate(args) if a == "-i"]
    assert [args[k + 1] for k in i] == ["/in/a.mp4", "/in/b.mp4", "/in/a.mp4",
                                        str(Path("voice/v.wav"))]
    assert args[i[0] - 6:i[0]] == ["-threads", "4", "-ss", "2.0000", "-t", "1.7500"]


def test_each_clip_decoder_gets_a_few_threads_not_one_per_cpu_thread() -> None:
    """Each segment is its own input; unlimited, a 6-segment render took 1.55 GB."""
    plan = _plan()
    assert plan.args.count("-threads") == 3  # the three clip inputs, not the voice
    assert "-threads" not in plan.measure_args  # the loudness pass decodes no video


def test_stages_appear_in_the_graph() -> None:
    plan = _plan()
    graph = plan.args[plan.args.index("-filter_complex") + 1]
    # Only cuts: no zoom, pan, fade, slow motion, freeze or blurred fill.
    for gone in ("boxblur", "xfade", "setpts=PTS/", "tpad", "loop=", "zoompan", "pad="):
        assert gone not in graph
    # Clips the size of the video are not resized or cropped at all.
    assert "scale=" not in graph and "crop=" not in graph
    assert graph.count("format=yuv420p,setsar=1,sidedata=mode=delete:type=DISPLAYMATRIX") == 3
    # (no phone rotation tag in the output)
    assert "concat=n=3:v=1:a=0" in graph
    assert "subtitles=filename=captions/x.ass:fontsdir=../../assets/fonts" in graph
    assert graph.count("aevalsrc") == 1  # clip 2 has no sound: silence for its segment
    assert plan.args[-1] == "renders/x.mp4" and "+faststart" in plan.args
    measure = plan.measure_args[plan.measure_args.index("-filter_complex") + 1]
    assert "print_format=json" in measure and "scale" not in measure
    assert plan.measure_args.count("-vn") == 3


def test_a_4k_project_stays_4k() -> None:
    uhd = {n: {**c, "width": 2160, "height": 3840} for n, c in CLIPS.items()}
    plan = _plan(clips=uhd, encoder="hevc_nvenc", video=encoders.VideoFormat("hevc"))
    graph = plan.args[plan.args.index("-filter_complex") + 1]
    assert "scale=" not in graph and "crop=" not in graph
    assert plan.args[plan.args.index("-maxrate") + 1] == "320M"


def test_a_4k_clip_in_a_1080p_video_is_made_smaller_not_cropped() -> None:
    """Settings → Video → Size 1080p with 4K clips: the whole picture is scaled down with
    Lanczos; nothing is cut off."""
    uhd = {n: {**c, "width": 2160, "height": 3840} for n, c in CLIPS.items()}
    graph = _graph(clips=uhd, video_size="1080p")
    assert graph.count("scale=w=1080:h=1920:force_original_aspect_ratio=increase:"
                       "flags=lanczos,crop=1080:1920") == 3


def test_hdr_clips_in_a_standard_video_are_tone_mapped() -> None:
    """An HDR clip in a standard-colour video is tone-mapped; in an HDR video, or an SDR
    clip, it is not."""
    bt709 = encoders.VideoFormat(**encoders.BT709)
    graph = _graph(video=bt709, hdr_clips=frozenset({1}))
    assert graph.count("tonemap=tonemap=hable") == 2  # clip 1 has two segments, clip 2 none
    hdr = encoders.VideoFormat("hevc", True, "bt2020", "arib-std-b67", "bt2020nc")
    assert "tonemap" not in _graph(video=hdr, hdr_clips=frozenset({1, 2}))


def test_only_a_smaller_clip_of_a_mixed_project_is_enlarged_sharply() -> None:
    """The video takes the largest clip's size; only the smaller one is enlarged, with
    Lanczos, and the focus sets where the crop sits."""
    mixed = {1: {**CLIPS[1], "width": 2160, "height": 3840}, 2: CLIPS[2]}
    graph = _graph(clips=mixed, reframe={"focus_x": 0.2})
    assert graph.count("scale=") == 1
    assert ("scale=w=2160:h=3840:force_original_aspect_ratio=increase:flags=lanczos,"
            "crop=2160:3840:x=(iw-ow)*0.2:y=(ih-oh)*0.5") in graph


def test_second_pass_applies_the_measurement() -> None:
    m = parse_loudnorm('noise {\n "input_i" : "-23.5", "input_tp" : "-4.0", '
                       '"input_lra" : "3.1", "input_thresh" : "-34.0", '
                       '"target_offset" : "0.4" }\n')
    plan = _plan(measured=m)
    graph = plan.args[plan.args.index("-filter_complex") + 1]
    assert ("loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-23.5:measured_TP=-4.0:"
            "measured_LRA=3.1:measured_thresh=-34.0:offset=0.4:linear=true") in graph


def test_a_limiter_after_resampling_keeps_peaks_under_the_limit() -> None:
    """loudnorm limits at 192 kHz; going back to 48 kHz and AAC let true peaks creep past
    the limit, so the last step holds them 1 dB under it (-1 dBTP)."""
    graph = _plan(measured=parse_loudnorm(
        '{"input_i": "-20", "input_tp": "-0.5", "input_lra": "3", "input_thresh": "-30",'
        ' "target_offset": "0"}')).args
    chain = graph[graph.index("-filter_complex") + 1]
    tail = chain[chain.index("loudnorm"):]
    assert tail.index("aformat") < tail.index("alimiter")  # at the output rate
    assert "alimiter=limit=0.7943:attack=1:release=50:level=false:latency=true" in tail


def test_a_faster_segment_reads_more_clip_and_plays_it_faster() -> None:
    """EDT-9: speed 2 reads twice the footage, and its picture and sound play twice as
    fast; the other segments are untouched."""
    plan = _plan(timeline={"segments": [
        {"clip": 1, "in": 2, "cue": {"sentences": [1]}, "speed": 2},
        {"clip": 2, "in": 0.5, "cue": {"sentences": [2]}},
        {"clip": 1, "in": 9, "cue": {"until": "end"}}]})
    i = plan.args.index("-i")
    assert plan.args[i - 4:i] == ["-ss", "2.0000", "-t", "3.2500"]  # 1.5 s at 2x + margin
    graph = plan.args[plan.args.index("-filter_complex") + 1]
    assert graph.count("setpts=(PTS-STARTPTS)/2,fps=30") == 1
    assert graph.count("setpts=PTS-STARTPTS,fps=30") == 2
    assert graph.count("atempo=2") == 1


def test_mute_drops_the_original_sound() -> None:
    graph = " ".join(_plan(audio={"original": {"mode": "mute"}}).args)
    assert "[orig" not in graph and "[voice" in graph


def _graph(**over: object) -> str:
    plan = _plan(**over)
    return plan.args[plan.args.index("-filter_complex") + 1]


def test_music_is_mixed_faded_and_ducked_under_the_voice() -> None:
    plan = _plan(music=MUSIC, audio={"music": {"asset": "rain", "start_at": 12,
                                                "gain_db": -20, "fade_in": 1}})
    args = plan.args
    k = args.index("/assets/music/rain.mp3")
    assert args[k - 5:k] == ["-stream_loop", "-1", "-ss", "12.000", "-i"]
    graph = args[args.index("-filter_complex") + 1]
    music = graph[graph.index("[4:a]"):]
    assert "volume=-20dB" in music and "afade=t=in:d=1" in music and "afade=t=out" in music
    assert "volume=volume='1-0.80047*" in music  # lowered while the voice speaks (AUD-2)
    assert "amix=inputs=3" in graph  # voice, original sound and music (AUD-1)


def test_duck_volume_expression() -> None:
    expr = duck_volume([(1.0, 2.0)], -14)
    assert expr.startswith("1-0.80047*clip(") and duck_volume([], -14) == "1"


def _ass(**captions: object) -> str:
    return build_ass(timings=TIMINGS, captions=Captions(**captions),
                     style=CAPTION_STYLES["bold_yellow"], font="Montserrat",
                     hook_text="Volcanoes make lightning", hook_seconds=2.5, end_s=4.9,
                     safe=SafeZoneSettings())


def test_ass_header_style_and_hook() -> None:
    text = _ass()
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text
    # A 4K vertical video gets the same 1080×1920 layout drawn at 4K; a wider one is wider.
    def play_res_y(size: tuple[int, int]) -> str:
        return next(ln for ln in build_ass(
            timings=TIMINGS, captions=Captions(), style=CAPTION_STYLES["bold_yellow"],
            font="M", hook_text=None, hook_seconds=2, end_s=4.9, safe=SafeZoneSettings(),
            size=size).splitlines() if ln.startswith("PlayResY"))
    assert play_res_y((2160, 3840)) == "PlayResY: 1920"
    landscape = build_ass(timings=TIMINGS, captions=Captions(),
                          style=CAPTION_STYLES["bold_yellow"], font="M", hook_text=None,
                          hook_seconds=2, end_s=4.9, safe=SafeZoneSettings(), size=(1920, 1080))
    assert "PlayResX: 3413" in landscape and "PlayResY: 1920" in landscape
    assert "Style: cap,Montserrat,86,&H00FFFFFF,&H004DE1FF" in text
    assert ",2,60,120,420,1" in text  # bottom centre, safe-zone margins
    assert "Dialogue: 0,0:00:00.00,0:00:02.50,hook,,0,0,0,,VOLCANOES MAKE LIGHTNING" in text


def test_ass_hook_banner_is_a_solid_box() -> None:
    """red_banner: white text on a red box, like the creator's own videos."""
    text = build_ass(timings=TIMINGS, captions=Captions(mode="off"),
                     style=CAPTION_STYLES["red_banner"], font="Inter",
                     hook_text="Best value for money!!", hook_seconds=5.0, end_s=4.9,
                     safe=SafeZoneSettings())
    hook = next(line for line in text.splitlines() if line.startswith("Style: hook"))
    assert ",&H002B26E3,&H002B26E3,-1,0,0,0,100,100,0,0,3,14,0,8," in hook
    events = [line for line in text.splitlines() if line.startswith("Dialogue")]
    assert events == ["Dialogue: 0,0:00:00.00,0:00:04.90,hook,,0,0,0,,Best value for money!!"]


def test_ass_word_highlight_moves_through_each_chunk() -> None:
    lines = [ln for ln in _ass().splitlines() if ",cap,," in ln]
    first = lines[:3]
    assert first[0].startswith("Dialogue: 0,0:00:00.05,0:00:00.30,cap")
    assert "{\\c&H004DE1FF}THE{\\c&H00FFFFFF} VOLCANO ERUPTS." in first[0]
    assert "THE {\\c&H004DE1FF}VOLCANO{\\c&H00FFFFFF} ERUPTS." in first[1]
    # Sentence 2 starts a new chunk; the last chunk stays 0.4 s after its last word.
    assert any("0:00:01.55" in ln and "IT" in ln for ln in lines)
    assert lines[-1].split(",")[2] == "0:00:04.70"


def test_ass_chunks_overrides_and_emphasis() -> None:
    timings_emph = {"sentences": [{**TIMINGS["sentences"][0], "words": [
        {**w, "emph": w["word"] == "volcano"} for w in TIMINGS["sentences"][0]["words"]]}]}
    text = build_ass(timings=timings_emph,
                     captions=Captions(mode="chunks", max_words=2,
                                       overrides=[{"word": 3, "text": "BLOWS {UP}"}]),
                     style=CAPTION_STYLES["bold_yellow"], font="F", hook_text=None,
                     hook_seconds=2, end_s=2.0, safe=SafeZoneSettings())
    events = [ln.split(",,", 1)[1].split(",,", 1)[1] for ln in text.splitlines()
              if ln.startswith("Dialogue")]
    # #FF5A4D (emphasis red) in ASS byte order is &H004D5AFF.
    assert events == ["THE {\\c&H004D5AFF}VOLCANO{\\c&H00FFFFFF}", "BLOWS (UP)"]


def test_ass_line_mode_and_off() -> None:
    lines = [ln for ln in _ass(mode="line").splitlines() if ",cap,," in ln]
    assert len(lines) == 3 and lines[0].endswith("THE VOLCANO ERUPTS.")
    assert ",cap,," not in _ass(mode="off")


def test_colour_and_time_formats() -> None:
    assert colour("#FFE14D") == "&H004DE1FF" and ts(3725.456) == "1:02:05.46"
