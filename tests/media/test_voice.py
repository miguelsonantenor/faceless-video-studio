"""Voiceovers against a fake ElevenLabs (VO-1–7, AC-8). Needs FFmpeg to join audio."""

from __future__ import annotations

import json
import shutil
import wave
from collections.abc import Iterator
from pathlib import Path

import pytest

from fvs.core import Core
from fvs.errors import ErrorCode, FvsError
from tests.conftest import make_project, wait_for
from tests.fake_elevenlabs import FakeElevenLabs, sine_mp3

pytestmark = pytest.mark.media

SCRIPT = ("The volcano makes its own lightning.\n"
          "It happens {1,000|one thousand} times a year. [pause 0.5]\n"
          "Nobody knows exactly why.")
CHARS = [36, 37, 25]  # spoken characters per sentence
WHOLE = sum(CHARS) + len(CHARS) - 1  # the whole script in one request, joined by spaces
SPOKEN = ("The volcano makes its own lightning. It happens one thousand times a year. "
          "Nobody knows exactly why.")


@pytest.fixture
def fake() -> FakeElevenLabs:
    if shutil.which("ffmpeg") is None:
        pytest.skip("FFmpeg not installed")
    return FakeElevenLabs(mp3=sine_mp3)


@pytest.fixture
def vcore(core: Core, fake: FakeElevenLabs) -> Iterator[Core]:
    core.voice.client = fake.client()
    core.jobs.start()
    yield core


def _scripted(core: Core, text: str = SCRIPT) -> int:
    n = make_project(core, "Volcano")["number"]
    core.scripts.save(n, voiceover=text)
    return n


def _voice(core: Core, n: int, **kw: object) -> dict:
    r = core.voice.generate(n, **kw)
    if r.get("job_id"):
        wait_for(lambda: core.jobs.get(r["job_id"])["state"] in ("done", "failed"),
                 timeout=30)
        job = core.jobs.get(r["job_id"])
        if job["error"]:
            raise FvsError(ErrorCode(job["error"]["code"]), job["error"]["message"],
                           job["error"]["fix"])
        return job["result"]
    return r


def _ledger(core: Core) -> list[dict]:
    with core.db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM cost_ledger ORDER BY id")]


def test_dry_run_reports_cost_budget_and_quota(vcore: Core, fake: FakeElevenLabs) -> None:
    n = _scripted(vcore)
    r = vcore.voice.generate(n, dry_run=True)
    assert (r["to_make"], r["chars_to_bill"], r["chars_reused"]) == (1, WHOLE, 0)
    assert r["budget"]["limit"] == 20_000 and r["budget"]["left"] == 20_000
    assert r["quota"] == {"available": True, "limit": 100_000, "left": 99_000,
                          "resets_at": "2026-01-01T00:00:00+00:00"}
    assert not r["over_budget"] and not fake.calls


def test_voiceover_track_timings_ledger_and_state(vcore: Core, fake: FakeElevenLabs) -> None:
    n = _scripted(vcore)
    r = _voice(vcore, n)
    assert (r["chars_billed"], r["chars_reused"], r["state"]) == (WHOLE, 0, "voiced")
    assert [c["text"] for c in fake.calls] == [SPOKEN]
    assert [row["chars"] for row in _ledger(vcore)] == [WHOLE]

    row = vcore.projects.get_row(n)
    with vcore.db.connect() as conn:
        vo = dict(conn.execute("SELECT * FROM voiceovers WHERE id = ?",
                               (row["voiceover_id"],)).fetchone())
    with wave.open(vo["audio_path"]) as w:
        assert (w.getframerate(), w.getnchannels()) == (48_000, 1)
        assert abs(w.getnframes() / 48_000 - r["duration_s"]) < 0.002
    timings = json.loads(Path(vo["timings_path"]).read_text(encoding="utf-8"))
    s1, s2, s3 = timings["sentences"]
    # Sentences follow each other, split in the middle of the breath between them; the
    # pause after sentence 2 is exact silence.
    assert s1["start"] == 0 and abs(s2["start"] - s1["end"]) < 0.002
    assert abs(s3["start"] - s2["end"] - 0.5) < 0.002
    assert abs(r["duration_s"] - s3["end"]) < 0.002
    assert abs(s1["end"] - 0.05 * (CHARS[0] + 0.5)) < 0.002
    # The pair is one caption word timed over "one thousand", shifted by the offset
    # (sentence 2 starts half a character, half the space, before its first word).
    w = next(w for w in s2["words"] if w["word"] == "1,000")
    spoken = s2["spoken"]
    assert abs(w["start"] - (s2["start"] + (spoken.index("one") + 0.5) * 0.05)) < 0.002
    assert [x["word"] for x in s2["words"]] == "It happens 1,000 times a year.".split()
    assert r["sentences"] == [{"i": s["i"], "start": s["start"], "end": s["end"]}
                              for s in timings["sentences"]]


@pytest.mark.parametrize("model", ["eleven_multilingual_v2", "eleven_v3", "eleven_v4"])
def test_every_model_speaks_the_whole_script_in_one_request(vcore: Core,
                                                           fake: FakeElevenLabs,
                                                           model: str) -> None:
    vcore.profiles.save({"alias": "new", "voice_id": "abc", "model_id": model})
    _voice(vcore, _scripted(vcore), voice="new")
    assert [(c["text"], c["model_id"]) for c in fake.calls] == [(SPOKEN, model)]
    assert "previous_request_ids" not in fake.calls[0]


def test_ac8_unchanged_script_bills_nothing(vcore: Core, fake: FakeElevenLabs) -> None:
    n = _scripted(vcore)
    first = _voice(vcore, n)
    again = vcore.voice.generate(n)
    assert again["unchanged"] and again["voiceover_id"] == first["voiceover_id"]
    assert vcore.voice.generate(n, dry_run=True)["chars_to_bill"] == 0
    assert len(fake.calls) == 1 and len(_ledger(vcore)) == 1


def test_ac8_a_changed_sentence_records_the_whole_script_again(vcore: Core,
                                                               fake: FakeElevenLabs) -> None:
    n = _scripted(vcore)
    _voice(vcore, n)
    vcore.scripts.save(n, voiceover=SCRIPT.replace("exactly why", "why at all"))
    assert vcore.projects.get_row(n)["state"] == "scripted"
    dry = vcore.voice.generate(n, dry_run=True)
    assert (dry["to_make"], dry["chars_to_bill"]) == (1, WHOLE - 1)
    r = _voice(vcore, n)
    assert (r["chars_billed"], r["chars_reused"]) == (WHOLE - 1, 0)
    assert [c["text"] for c in fake.calls[1:]] == [
        SPOKEN.replace("exactly why", "why at all")]
    assert [row["chars"] for row in _ledger(vcore)] == [WHOLE, WHOLE - 1]
    # Going back to the first wording reuses its recording at no cost.
    vcore.scripts.save(n, voiceover=SCRIPT)
    back = _voice(vcore, n)
    assert (back["chars_billed"], back["chars_reused"]) == (0, WHOLE)
    assert len(fake.calls) == 2


def test_ac8_over_budget_is_refused_without_the_flag(vcore: Core, fake: FakeElevenLabs) -> None:
    n = _scripted(vcore)
    vcore.settings.update({"voice.daily_budget_chars": 50})
    with pytest.raises(FvsError) as info:
        vcore.voice.generate(n)
    assert info.value.code == ErrorCode.BUDGET_EXCEEDED
    assert "allow_over_budget" in info.value.fix and not fake.calls

    r = _voice(vcore, n, allow_over_budget=True)
    assert r["chars_billed"] == WHOLE
    assert [row["over_budget_approved"] for row in _ledger(vcore)] == [1]
    assert any("as the creator agreed" in a["summary"] for a in vcore.activity.recent(10))


def test_the_budget_is_checked_again_right_before_the_request(vcore: Core,
                                                             fake: FakeElevenLabs) -> None:
    """A budget lowered after the plan stops the run before anything is billed."""
    n = _scripted(vcore)
    vcore.settings.update({"voice.daily_budget_chars": 40})
    with pytest.raises(FvsError) as info:
        vcore.voice._build(vcore.projects.get_row(n), vcore.profiles.get(),
                           allow_over_budget=False, source="claude")
    assert info.value.code == ErrorCode.BUDGET_EXCEEDED
    assert not fake.calls and vcore.projects.get_row(n)["state"] == "scripted"
    vcore.settings.update({"voice.daily_budget_chars": 20_000})
    assert _voice(vcore, n)["chars_billed"] == WHOLE


def test_a_different_voice_makes_new_audio(vcore: Core, fake: FakeElevenLabs) -> None:
    n = _scripted(vcore)
    _voice(vcore, n)
    vcore.profiles.save({"alias": "calm", "voice_id": "other", "stability": 0.8})
    r = _voice(vcore, n, voice="calm")
    assert r["voice"] == "calm" and r["chars_billed"] == WHOLE
    assert {c["path"] for c in fake.calls[1:]} == {"/v1/text-to-speech/other/with-timestamps"}


def test_voice_errors_fail_the_job_and_flag_the_project(vcore: Core,
                                                        fake: FakeElevenLabs) -> None:
    from tests.fake_elevenlabs import error

    n = _scripted(vcore)
    fake.queued = [error(401, {"status": "invalid_api_key", "message": "bad"})]
    with pytest.raises(FvsError) as info:
        _voice(vcore, n)
    assert info.value.code == ErrorCode.VOICE_AUTH
    row = vcore.projects.get_row(n)
    assert row["failed"] == 1 and row["state"] == "scripted"
    assert json.loads(row["last_error"])["code"] == "VOICE_AUTH"
    assert vcore.scripts.current(row)["version"] == 1  # the script is never lost


def test_voice_directions_reach_the_voice_but_not_the_timings(vcore: Core,
                                                              fake: FakeElevenLabs) -> None:
    n = _scripted(vcore, "[excited] The volcano makes its own lightning.\n"
                         "Nobody knows [laughs] why.")
    _voice(vcore, n)
    assert [c["text"] for c in fake.calls] == [
        "[excited] The volcano makes its own lightning. Nobody knows [laughs] why."]
    timings = vcore.voice.timings(vcore.projects.get_row(n))
    words = [w["word"] for s in timings["sentences"] for w in s["words"]]
    assert words == "The volcano makes its own lightning. Nobody knows why.".split()


def test_a_voiceover_made_sentence_by_sentence_stays_current(vcore: Core,
                                                              fake: FakeElevenLabs) -> None:
    """Voiceovers made before one-take recordings list a key per sentence; an unchanged
    script must not be recorded and billed again."""
    n = _scripted(vcore)
    _voice(vcore, n)
    row = vcore.projects.get_row(n)
    with vcore.db.connect() as conn:
        path = Path(conn.execute("SELECT timings_path FROM voiceovers WHERE id = ?",
                                 (row["voiceover_id"],)).fetchone()[0])
    timings = json.loads(path.read_text(encoding="utf-8"))
    profile = vcore.profiles.get()
    timings["cache_keys"] = [profile.cache_key(s["spoken"])
                             for s in vcore.scripts.sentences_for_voice(row)]
    path.write_text(json.dumps(timings), encoding="utf-8")
    assert vcore.voice.generate(n, dry_run=True)["chars_to_bill"] == 0
    again = vcore.voice.generate(n)
    assert again["unchanged"] and len(fake.calls) == 1
