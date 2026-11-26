"""A dictation take ends when Smart Turn says the turn is complete at a silence onset.

A pause still flushes the chunk (2 s), and END_SILENCE (5 s) is the safety cap. The model call
is stubbed here so each test states the turn it means: complete or incomplete.
"""

import importlib.machinery
import importlib.util
import queue
import sys
from pathlib import Path

import numpy as np
import pytest

_PATH = Path(__file__).resolve().parents[1] / "bin" / "omp-voice-controller"
_loader = importlib.machinery.SourceFileLoader("omp_voice_controller_dictation_silence", str(_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
controller = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = controller
_spec.loader.exec_module(controller)

FRAME = np.full(controller.MIC_CHUNK, 1000, dtype=np.int16)
STEP = controller.MIC_CHUNK / controller.MIC_RATE
END_CAP = controller.END_SILENCE_SECONDS


class _Vad:
    def reset_states(self) -> None:
        pass


@pytest.fixture
def rig(monkeypatch):
    turn = {"p": 0.0}
    monkeypatch.setenv("OMP_VOICE_HANDY", "transcribe-file")
    monkeypatch.setattr(controller, "transcribe_handy_file", lambda frames: "hello there, this is a real chunk")
    monkeypatch.setattr(controller, "dispatch_transcript", lambda text: {"action": "appended", "draft": text})
    monkeypatch.setattr(controller, "is_voicebox_speaking", lambda: False)
    monkeypatch.setattr(controller, "play_cue", lambda *a, **k: None)
    monkeypatch.setattr(controller, "write_status", lambda *a, **k: None)
    monkeypatch.setattr(controller.time, "sleep", lambda s: None)
    monkeypatch.setattr(controller, "smart_turn_probability", lambda frames: turn["p"])
    mic = controller.MicState()
    mic.state = "DICTATING"
    mic.chunk_started_at = 0.0
    mic.last_speech_at = 0.0
    mic.last_real_speech_at = 0.0
    idles: list[str] = []
    monkeypatch.setattr(
        mic, "transition_to_idle", lambda reason, *a, **k: (idles.append(reason), setattr(mic, "state", "IDLE"))
    )
    jobs: queue.Queue = queue.Queue(maxsize=1)

    def feed(now: float, speech: bool) -> None:
        if mic.state != "DICTATING":
            return
        mic.handle_dictating_frame(
            FRAME, now, 1000.0 if speech else 0.0, 0.9 if speech else 0.0, speech, None, _Vad(), 2.0, 15.0, jobs
        )

    return mic, idles, feed, turn


def _run(feed, start: float, seconds: float, speech: bool) -> float:
    now = start
    while now < start + seconds:
        now += STEP
        feed(now, speech)
    return now


def test_complete_turn_flushes_at_the_silence_onset_and_keeps_listening(rig) -> None:
    """A finished sentence is delivered within a second; the take stays open for the next one."""
    mic, idles, feed, turn = rig
    turn["p"] = 0.9
    now = _run(feed, 0.0, 1.0, True)
    _run(feed, now, 1.0, False)
    assert mic.flushed_this_turn is True
    assert idles == []


def test_incomplete_turn_flushes_the_pause_but_keeps_the_take_open(rig) -> None:
    mic, idles, feed, turn = rig
    turn["p"] = 0.1
    now = _run(feed, 0.0, 1.0, True)
    _run(feed, now, 3.0, False)
    assert mic.flushed_this_turn is True
    assert idles == []


def test_safety_cap_ends_an_incomplete_take(rig) -> None:
    mic, idles, feed, turn = rig
    turn["p"] = 0.1
    now = _run(feed, 0.0, 1.0, True)
    _run(feed, now, END_CAP + 0.5, False)
    assert idles == ["silence_end"]


def test_speech_after_an_incomplete_check_clears_the_turn(rig) -> None:
    mic, idles, feed, turn = rig
    turn["p"] = 0.1
    now = _run(feed, 0.0, 1.0, True)
    now = _run(feed, now, 1.0, False)
    assert mic.flushed_this_turn is False
    turn["p"] = 0.9
    now = _run(feed, now, 1.0, True)
    assert mic.turn_done is False
    _run(feed, now, 0.6, False)
    assert mic.flushed_this_turn is True
    assert idles == []


def test_a_slow_flush_does_not_eat_the_listening_window(rig) -> None:
    """Time spent transcribing and delivering a chunk is not counted as the user's silence."""
    mic, idles, feed, turn = rig
    turn["p"] = 0.1
    now = _run(feed, 0.0, 1.0, True)
    while not mic.flushed_this_turn:
        now += STEP
        feed(now, False)
    # Delivery stalled for 4 s; the first frame after the flush arrives late.
    now = _run(feed, now + 4.0, 1.0, False)
    assert idles == []
