"""Full renders of real clips (RND-1–5, AC-2 to AC-7, NFR-P1)."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from fvs.analyze.detect import detect
from fvs.core import Core
from fvs.media.encoders import ENCODER_ARGS, gpu_encoder
from fvs.qa.checks import caption_events
from fvs.render import service as render_service
from fvs.see.listen import clipped_samples
from tests.conftest import wait_for
from tests.fake_elevenlabs import FakeElevenLabs, sine_mp3
from tests.media.conftest import number_of, open_core

pytestmark = pytest.mark.media

SCRIPT = ("This volcano makes its own lightning.\n"
          "Ash rubs together and builds a huge electric charge. [pause 0.4]\n"
          "Then the whole sky lights up at once.")


def _ready(core: Core, files: list[str], **plan_changes: object) -> int:
    """A project with a voiceover and a saved planned spec."""
    p = core.projects.create(clips=[number_of(core, f) for f in files], title="Volcano")
    n = p["number"]
    core.scripts.save(n, voiceover=SCRIPT, hook="This volcano makes lightning")
    job = core.voice.generate(n)
    if "job_id" in job:  # otherwise every sentence came from the cache, made inline
        wait_for(lambda: core.jobs.get(job["job_id"])["state"] == "done", timeout=30)
    plan = core.planner.propose(n, changes=plan_changes or None)
    assert plan["problems"] == [], plan["problems"]
    core.specs.save(n, spec=plan["spec"])
    return n


def _render(core: Core, n: int) -> dict:
    started = core.renders.start([n])["items"][0]
    assert started["status"] == "rendering"
    wait_for(lambda: core.jobs.get(started["job_id"])["state"] in ("done", "failed",
                                                                    "cancelled"), timeout=180)
    job = core.jobs.get(started["job_id"])
    assert job["state"] == "done", job["error"]
    return job["result"]


@pytest.fixture(scope="module")
def rcore(clips: dict[str, Path], tmp_path_factory: pytest.TempPathFactory) -> Iterator[Core]:
    base = tmp_path_factory.mktemp("render")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("FVS_HOME", str(base / "dot-fvs"))
        mp.setenv("FVS_ROOT", str(base / "FVS"))
        core = open_core(base / "dot-fvs", base / "FVS", clips)
        core.library.scan()
        core.voice.client = FakeElevenLabs(mp3=sine_mp3).client()
        core.jobs.start()
        yield core
        core.jobs.stop(timeout=5)


@pytest.fixture(scope="module")
def rendered(rcore: Core) -> dict:
    n = _ready(rcore, ["landscape.mp4", "portrait.mp4", "phone_vfr.mov"])
    return {"n": n, **_render(rcore, n)}


def _ffprobe(path: str) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of",
                          "json", path], capture_output=True, check=True, text=True).stdout
    return json.loads(out)


def test_ac2_output_format(rendered: dict) -> None:
    info = _ffprobe(rendered["path"])
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (v["codec_name"], v["profile"], v["pix_fmt"]) == ("h264", "High", "yuv420p")
    assert (v["width"], v["height"], v["r_frame_rate"]) == (1080, 1920, "30/1")
    assert (a["codec_name"], a["sample_rate"]) == ("aac", "48000")
    data = Path(rendered["path"]).read_bytes()
    assert data.find(b"moov") < data.find(b"mdat")  # fast start


def test_a_4k_vertical_clip_gives_a_4k_video_with_no_resizing(rcore: Core) -> None:
    """The creator's rule: the video keeps the clip's own size, so 4K stays 4K."""
    n = _ready(rcore, ["uhd_portrait.mp4"])
    proj = rcore.projects.get_row(n)
    timeline = rcore.specs.check(proj, rcore.specs.current(proj)["spec"])[1]
    assert timeline["size"] == [2160, 3840] and timeline["warnings"] == []
    result = _render(rcore, n)
    v = next(s for s in _ffprobe(result["path"])["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (2160, 3840)
    assert result["qa"]["status"] != "fail", result["qa"]
    with rcore.db.connect() as conn:
        graph = json.loads(conn.execute("SELECT command_log FROM renders WHERE id = ?",
                                        (result["render_id"],)).fetchone()[0])["render"]
    assert "scale=" not in graph and "crop=" not in graph  # nothing resized or cropped


def test_the_tiktok_settings_make_a_1080p_standard_video(rcore: Core) -> None:
    """Settings → Video at 1080p, standard colour and TikTok's bitrate: a 4K clip gives a
    1080×1920 8-bit H.264 video, scaled down whole (not cropped), still true to its clip."""
    tiktok = {"video.size": "1080p", "video.color": "sdr", "video.quality": "tiktok"}
    rcore.settings.update(tiktok)
    try:
        result = _render(rcore, _ready(rcore, ["uhd_portrait.mp4"]))
    finally:
        rcore.settings.update({"video.size": "clips", "video.color": "clips",
                               "video.quality": "visually_lossless"})
    v = next(s for s in _ffprobe(result["path"])["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"], v["codec_name"], v["pix_fmt"]) == (1080, 1920, "h264",
                                                                        "yuv420p")
    assert result["qa"]["status"] != "fail", result["qa"]
    with rcore.db.connect() as conn:
        command = json.loads(conn.execute("SELECT command_log FROM renders WHERE id = ?",
                                          (result["render_id"],)).fetchone()[0])["render"]
    assert "scale=w=1080:h=1920" in command and "-maxrate 15M" in command


def test_check_9_finds_the_render_true_to_its_clips(rcore: Core, rendered: dict) -> None:
    """Even with two of its three clips enlarged (a mixed-size project), each segment
    matches its clip's frames taken through the same fit and captions."""
    with rcore.db.connect() as conn:
        report = json.loads(conn.execute("SELECT qa_report FROM renders WHERE id = ?",
                                         (rendered["render_id"],)).fetchone()[0])
    picture = next(c for c in report["checks"] if c["id"] == "picture")
    assert picture["status"] == "pass", picture
    assert len(report["checks"]) == 9


def test_edt9_a_faster_segment_is_still_true_to_its_clip(rcore: Core) -> None:
    """A segment at speed 2 shows its clip's frames at twice the pace: the picture check
    compares it with the clip played at that speed, and it passes."""
    n = _ready(rcore, ["portrait.mp4"])
    clip = number_of(rcore, "portrait.mp4")
    rcore.specs.save(n, spec={"project": n, "timeline": {"segments": [
        {"clip": clip, "in": 0, "cue": {"sentences": [1]}, "speed": 2},
        {"clip": clip, "in": 0, "cue": {"until": "end"}}]}})
    result = _render(rcore, n)
    with rcore.db.connect() as conn:
        row = conn.execute("SELECT command_log, qa_report FROM renders WHERE id = ?",
                           (result["render_id"],)).fetchone()
    assert "setpts=(PTS-STARTPTS)/2" in json.loads(row[0])["render"]
    picture = next(c for c in json.loads(row[1])["checks"] if c["id"] == "picture")
    assert picture["status"] == "pass", picture


def test_duration_matches_the_timeline(rcore: Core, rendered: dict) -> None:
    proj = rcore.projects.get_row(rendered["n"])
    timeline = rcore.specs.check(proj, rcore.specs.current(proj)["spec"])[1]
    assert abs(rendered["duration_s"] - timeline["duration_s"]) <= 2 / 30


def test_ac3_loudness_and_true_peak(rendered: dict) -> None:
    loud = detect(Path(rendered["path"]), duration_s=rendered["duration_s"], start_s=0,
                  has_audio=True).loudness
    assert abs(loud["integrated_lufs"] + 14) <= 1.0, loud
    assert loud["true_peak_dbtp"] <= -1.0, loud
    assert clipped_samples(Path(rendered["path"])) == 0  # as decoded from the AAC


def test_state_render_row_command_log_and_reuse(rcore: Core, rendered: dict) -> None:
    proj = rcore.projects.get_row(rendered["n"])
    assert proj["state"] == "claude_check" and proj["render_id"] == rendered["render_id"]
    with rcore.db.connect() as conn:
        row = dict(conn.execute("SELECT * FROM renders WHERE id = ?",
                                (rendered["render_id"],)).fetchone())
    log = json.loads(row["command_log"])
    assert rendered["encoder"] in log["render"] and "loudnorm" in log["measure"]
    assert Path(log["log"]).exists()
    again = rcore.renders.start([rendered["n"]])
    assert again["items"][0]["status"] == "reused"
    assert not list(Path(rendered["path"]).parent.glob("*.fvs-tmp"))


def test_ac4_ac7_caption_timing_safe_zone_and_ending(rcore: Core, rendered: dict) -> None:
    proj = rcore.projects.get_row(rendered["n"])
    words = [w for s in rcore.voice.timings(proj)["sentences"] for w in s["words"]]
    ass = next((rcore.projects.folder(proj) / "captions").glob(
        f"{Path(rendered['path']).stem}.ass"))
    starts = [e["start"] for e in caption_events(ass.read_text(encoding="utf-8"))
              if e["style"] == "cap"]
    sample = words[:: max(1, len(words) // 20)][:20]
    for w in sample:  # AC-4: each word is lit within 100 ms of being spoken
        assert min(abs(s - w["start"]) for s in starts) <= 0.1, w
    with rcore.db.connect() as conn:
        report = json.loads(conn.execute("SELECT qa_report FROM renders WHERE id = ?",
                                         (rendered["render_id"],)).fetchone()[0])
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["safe_zone"]["status"] == "pass", checks["safe_zone"]
    assert checks["tail"]["status"] == "pass", checks["tail"]  # AC-7: ends 0.3–1.0 s after


def test_nfr_p1_render_time(rendered: dict) -> None:
    # NFR-P1: at most 60 s for a 60 s video, so at most the video's own length.
    assert rendered["render_seconds"] <= max(10.0, rendered["duration_s"]), rendered


def _band_db(path: str, start: float, length: float, freq: int) -> float:
    """RMS level of a narrow band; four stacked band-passes keep the 300 Hz voice out."""
    band = ",".join([f"bandpass=f={freq}:width_type=h:w=8"] * 4)
    err = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
         "-i", path, "-af", f"{band},astats=metadata=0", "-f", "null", "-"],
        capture_output=True, text=True).stderr
    return float(re.findall(r"RMS level dB:\s*(-?[\d.]+|-inf)", err)[-1])


def test_ac5_original_sound_drops_under_the_voice(rcore: Core) -> None:
    n = _ready(rcore, ["landscape.mp4"])  # 440 Hz tone; the fake voice is 300 Hz
    result = _render(rcore, n)
    timings = rcore.voice.timings(rcore.projects.get_row(n))
    first = timings["sentences"][0]["words"]
    last_word = timings["sentences"][-1]["words"][-1]["end"]
    speaking = _band_db(result["path"], first[1]["start"], 0.5, 440)
    tail = _band_db(result["path"], last_word + 0.2, 0.3, 440)  # after the duck ramps
    assert tail - speaking >= 10, (speaking, tail)


def test_rnd6_gpu_by_default_and_cpu_when_the_gpu_encode_fails(
        rcore: Core, rendered: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    assert rendered["encoder"] == (gpu_encoder() or "libx264")
    # A GPU encoder that fails: the render is made again on the CPU, with a warning.
    monkeypatch.setattr(render_service, "pick_encoder", lambda device, fmt=None: "h264_nvenc")
    monkeypatch.setitem(ENCODER_ARGS, "h264_nvenc", ["-c:v", "fvs_no_such_encoder"])
    result = _render(rcore, _ready(rcore, ["portrait.mp4"]))
    assert result["encoder"] == "libx264"
    assert any("GPU encoder (h264_nvenc) failed" in w for w in result["warnings"])


def test_the_render_is_saved_before_the_players_copy(
        rcore: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    """The player's copy once ran before the render was saved, so a finished HDR render
    sat at 96 % "Checking captions" for minutes (2026-12-09)."""
    seen: list[tuple[str, str | None, str | None]] = []

    def copy(final: Path, device: str = "gpu") -> Path:
        row = rcore.projects.get_row(n)
        job = rcore.jobs.get(job_id)
        seen.append((row["state"], row["render_id"], job["progress_note"]))
        return final

    monkeypatch.setattr(render_service, "playable", copy)
    n = _ready(rcore, ["portrait.mp4"])
    job_id = rcore.renders.start([n])["items"][0]["job_id"]
    wait_for(lambda: rcore.jobs.get(job_id)["state"] in ("done", "failed"), timeout=180)
    assert rcore.jobs.get(job_id)["state"] == "done"
    [(state, render_id, note)] = seen
    assert state == "claude_check" and render_id == rcore.jobs.get(job_id)["result"]["render_id"]
    assert note == "Making the player's copy"


def test_cancel_removes_the_partial_file(rcore: Core) -> None:
    n = _ready(rcore, ["long_3min.mp4"])
    job = rcore.renders.start([n])["items"][0]["job_id"]
    wait_for(lambda: (rcore.jobs.get(job)["progress"] or 0) > 0.1
             or rcore.jobs.get(job)["state"] != "running", timeout=60)
    rcore.jobs.cancel(job)
    wait_for(lambda: rcore.jobs.get(job)["state"] in ("cancelled", "done"), timeout=30)
    if rcore.jobs.get(job)["state"] == "cancelled":
        folder = rcore.projects.folder(rcore.projects.get_row(n)) / "renders"
        assert not list(folder.glob("*.fvs-tmp"))
        # A cancelled render puts its project back to Planned, ready to start again (just
        # after the job shows as cancelled: the queue releases the project next).
        wait_for(lambda: rcore.projects.get_row(n)["state"] == "planned", timeout=10)
