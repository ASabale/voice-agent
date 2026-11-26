"""Ambient-adaptive gates (spec 10): room percentiles, SNR speech gate, take end, wake hardening."""

import importlib.machinery
import importlib.util
import queue
import sys
from pathlib import Path

import numpy as np
import pytest

_PATH = Path(__file__).resolve().parents[1] / "bin" / "omp-voice-controller"
_loader = importlib.machinery.SourceFileLoader("omp_voice_controller_adaptive", str(_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
controller = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = controller
_spec.loader.exec_module(controller)

MIC = controller.MIC_CHUNK
STEP = MIC / controller.MIC_RATE  # 80 ms


class _Clock:
    """Stands in for the time module so frames advance a controlled clock."""

    def __init__(self, real) -> None:
        self._real = real
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        pass

    def __getattr__(self, name: str):
        return getattr(self._real, name)


class _Vad:
    def __init__(self, score: float) -> None:
        self.score = score

    def predict(self, _frame) -> float:
        return self.score

    def reset_states(self) -> None:
        pass


class _Oww:
    def predict(self, _frame) -> dict:
        return {"hey_jarvis": 0.0}

    def reset(self) -> None:
        pass


def _frame(rms: float) -> np.ndarray:
    return np.full(MIC, rms, dtype=np.int16)


def _quiet_io(monkeypatch) -> None:
    for name in (
        "refresh_render_reference",
        "publish_listening",
        "silence_speech",
        "kill_tts_clips",
        "play_cue",
        "write_status",
        "handy_start_recording",
        "handy_cancel",
        "pause_tts_clips",
        "resume_tts_clips",
        "barge_note",
    ):
        monkeypatch.setattr(controller, name, lambda *a, **k: None)
    monkeypatch.setattr(controller, "handy_stop_recording", lambda *a, **k: True)
    monkeypatch.setattr(controller, "is_voicebox_speaking", lambda: False)
    monkeypatch.setattr(controller, "fn_held", lambda: False)
    monkeypatch.setattr(controller, "latest_history_row", lambda: (0, ""))
    monkeypatch.setattr(controller, "cancel_playback_echo", lambda raw, _at: raw)


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock(controller.time)
    monkeypatch.setattr(controller, "time", fake)
    _quiet_io(monkeypatch)
    return fake


def _dictating(monkeypatch, clock, babble: float, words: str = "") -> tuple:
    """A DICTATING mic in a room whose babble is `babble`. Returns (mic, idles)."""
    monkeypatch.setenv("OMP_VOICE_HANDY", "transcribe-file")
    monkeypatch.setattr(controller, "transcribe_handy_file", lambda frames: words)
    monkeypatch.setattr(controller, "dispatch_transcript", lambda text: {"action": "appended", "draft": text})
    mic = controller.MicState()
    mic.last_manual_check = 1e12
    for _ in range(controller.ROOM_WINDOW_FRAMES):
        mic.room.observe(babble)
    mic.state = "DICTATING"
    mic.chunk_started_at = clock.now
    mic.last_speech_at = clock.now
    mic.last_real_speech_at = clock.now
    idles: list[str] = []

    def _idle(reason, *_a, **_k):
        idles.append(reason)
        mic.state = "IDLE"

    monkeypatch.setattr(mic, "transition_to_idle", _idle)
    return mic, idles


def _run(mic, clock, jobs, seconds: float, rms: float, vad: float) -> None:
    end = clock.now + seconds
    while clock.now < end and mic.state == "DICTATING":
        clock.now += STEP
        controller.handle_captured_frame(
            mic, _frame(rms), clock.now, "fixture", _Oww(), _Vad(vad),
            0.40, "hey_jarvis", 0.5, 2.0, 15.0, jobs,
        )


def test_room_percentiles_are_reported_in_status_fields() -> None:
    mic = controller.MicState()
    for level in (100.0, 200.0, 300.0, 400.0, 500.0):
        mic.update_acoustic_estimates(level, 0.1)
    fields = mic.acoustic_fields()
    assert fields["room_floor"] == mic.room.floor
    assert fields["room_babble"] == mic.room.babble == 300.0
    assert fields["room_loud"] == mic.room.loud == 400.0
    assert fields["ambient_rms"] == fields["room_babble"]


def test_babble_at_its_own_level_does_not_keep_a_take_open(monkeypatch, clock) -> None:
    """Steady speech-like babble at rms 400, VAD 0.6, no user louder than 2x babble: the take ends."""
    mic, idles = _dictating(monkeypatch, clock, babble=400.0)
    jobs: queue.Queue = queue.Queue(maxsize=1)
    _run(mic, clock, jobs, seconds=controller.END_SILENCE_SECONDS + 1.0, rms=400.0, vad=0.6)
    assert idles == ["silence_end"]


def test_a_user_at_three_times_babble_keeps_the_take_open(monkeypatch, clock) -> None:
    mic, idles = _dictating(monkeypatch, clock, babble=400.0)
    jobs: queue.Queue = queue.Queue(maxsize=1)
    _run(mic, clock, jobs, seconds=controller.END_SILENCE_SECONDS + 3.0, rms=1200.0, vad=0.6)
    assert idles == []


def test_barge_gate_fires_for_the_louder_voice_only(monkeypatch, clock) -> None:
    """Over a reply in a 400-babble room, only a voice above the SNR gate opens a hold."""
    jobs: queue.Queue = queue.Queue(maxsize=1)
    monkeypatch.setattr(controller, "is_voicebox_speaking", lambda: True)
    monkeypatch.setattr(controller, "stop_playback", lambda reason: None)

    def _hold(rms: float) -> bool:
        mic = controller.MicState()
        mic.last_manual_check = 1e12
        mic.state = "IDLE"
        for _ in range(controller.ROOM_WINDOW_FRAMES):
            mic.room.observe(400.0)
        for _ in range(3):
            clock.now += STEP
            controller.handle_captured_frame(
                mic, _frame(rms), clock.now, "fixture", _Oww(), _Vad(0.9),
                0.40, "hey_jarvis", 0.5, 2.0, 15.0, jobs,
            )
        return mic.tts_barge_held

    assert _hold(400.0) is False  # babble: below the SNR gate
    assert _hold(1200.0) is True  # the person: 3x babble


def test_bare_jarvis_idle_whisper_result_does_not_wake(monkeypatch, clock) -> None:
    woke: list[str] = []
    mic = controller.MicState()
    mic.state = "IDLE"
    monkeypatch.setattr(mic, "enter_dictating", lambda reason, *_a: woke.append(reason))
    assert mic.apply_whisper("idle_verify", "Jarvis.", _Oww(), _Vad(0.0)) is False
    assert woke == []
    assert mic.apply_whisper("idle_verify", "Hey Jarvis.", _Oww(), _Vad(0.0)) is True
    assert len(woke) == 1


def test_first_chunk_of_a_false_wake_is_discarded_and_not_delivered(monkeypatch, clock) -> None:
    delivered: list[str] = []
    mic, idles = _dictating(monkeypatch, clock, babble=40.0, words="The")
    monkeypatch.setattr(controller, "dispatch_transcript", lambda text: delivered.append(text) or {"action": "appended"})
    jobs: queue.Queue = queue.Queue(maxsize=1)
    _run(mic, clock, jobs, seconds=1.0, rms=1000.0, vad=0.9)  # a user word, then silence
    _run(mic, clock, jobs, seconds=3.0, rms=0.0, vad=0.0)  # the 2 s pause flushes the chunk
    assert delivered == []
    assert idles == ["false_wake"]


