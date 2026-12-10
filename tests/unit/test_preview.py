"""The player's copy of a render (fvs.media.preview)."""

from dataclasses import replace
from pathlib import Path

from fvs.analyze.probe import Probe
from fvs.media import preview


def _probe(**over: object) -> Probe:
    base = Probe(duration_s=20.0, start_s=0.0, width=1080, height=1920, rotation=0, fps=59.94,
                 is_vfr=False, video_codec="hevc", pix_fmt="yuv420p", bit_rate=35_000_000,
                 has_audio=True, audio_codec="aac", sample_rate=48_000, channels=2,
                 container="mov,mp4,m4a,3gp,3g2,mj2", color_transfer="bt709")
    return replace(base, **over)


def test_only_h264_8bit_plays_as_is() -> None:
    assert not preview.needs_preview(_probe(video_codec="h264"))
    assert preview.needs_preview(_probe())
    assert preview.needs_preview(_probe(video_codec="h264", pix_fmt="yuv420p10le"))


def test_the_copy_sits_beside_the_render() -> None:
    assert preview.preview_path(Path("r/abc.mp4")) == Path("r/abc.preview.mp4")


def test_hdr_is_tone_mapped_for_the_preview_only() -> None:
    out = Path("x.mp4")
    sdr = preview.preview_args(Path("r.mp4"), _probe(), out)
    hdr = preview.preview_args(Path("r.mp4"), _probe(pix_fmt="yuv420p10le",
                                                    color_transfer="arib-std-b67"), out)
    assert "tonemap" not in sdr[sdr.index("-vf") + 1]
    assert "tonemap" in hdr[hdr.index("-vf") + 1]
    assert hdr[hdr.index("-c:v") + 1] == "libx264" and "format=yuv420p" in hdr[hdr.index("-vf") + 1]


def test_the_copy_keeps_full_size_and_near_lossless_quality() -> None:
    for info in (_probe(), _probe(pix_fmt="yuv420p10le", color_transfer="arib-std-b67")):
        for encoder, quality in (("libx264", "-crf"), ("h264_nvenc", "-cq")):
            args = preview.preview_args(Path("r.mp4"), info, Path("x.mp4"), encoder)
            vf = args[args.index("-vf") + 1]
            assert "scale" not in vf.replace("zscale", "") and "w=" not in vf
            assert int(args[args.index(quality) + 1]) <= 18
            assert "-r" not in args


def test_the_copy_uses_the_gpu_like_renders() -> None:
    """Decoding and encoding on the CPU under FVS's CPU cap took minutes (2026-12-09)."""
    args = preview.preview_args(Path("r.mp4"), _probe(), Path("x.mp4"), "h264_nvenc")
    assert args[args.index("-hwaccel") + 1] == "auto"
    assert args.index("-hwaccel") < args.index("-i")
    assert args[args.index("-c:v") + 1] == "h264_nvenc"


def test_a_failed_gpu_copy_is_made_again_on_the_cpu(tmp_path: Path, monkeypatch) -> None:
    render = tmp_path / "r.mp4"
    render.write_bytes(b"x")
    used: list[str] = []

    def fake_run(_name: str, args: list[str], **_kw: object) -> object:
        encoder = args[args.index("-c:v") + 1]
        used.append(encoder)
        if encoder == "libx264":
            Path(args[-1]).write_bytes(b"copy")
        return type("R", (), {"returncode": 0 if encoder == "libx264" else 1})()

    monkeypatch.setattr(preview, "probe", lambda _p: _probe())
    monkeypatch.setattr(preview, "pick_encoder", lambda _d, _f: "h264_nvenc")
    monkeypatch.setattr(preview, "run_tool", fake_run)
    out = preview.playable(render, "gpu")
    assert used == ["h264_nvenc", "libx264"]
    assert out == preview.preview_path(render) and out.read_bytes() == b"copy"
