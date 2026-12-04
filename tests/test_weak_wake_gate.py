"""Weak wakes (score between --wake-threshold and WAKE_SCORE_THRESHOLD) need speech and the enrolled user.

Live 2026-12-02 19:30: a video outro scored 0.46, opened Handy, and its words were pasted.
"""

import importlib.machinery
import importlib.util
import queue
import sys
from pathlib import Path

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_loader = importlib.machinery.SourceFileLoader("omp_voice_controller_weak_wake", str(_ROOT / "bin" / "omp-voice-controller"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
controller = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = controller
_spec.loader.exec_module(controller)

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")


class _Scripted:
    def __init__(self, scores: list[float]) -> None:
        self.scores = iter(scores)

    def predict(self, _frame: np.ndarray) -> dict[str, float]:
        return {"hey_jarvis": next(self.scores, 0.0)}

    def reset(self) -> None:
        return None


def _run(monkeypatch: pytest.MonkeyPatch, peak: float, vad: float, is_user: bool) -> tuple[list[str], list[int]]:
    monkeypatch.setattr(controller, "fn_held", lambda: False)
    monkeypatch.setattr(controller, "is_voicebox_speaking", lambda: False)
    speaker_calls: list[int] = []

    def admits(audio: np.ndarray) -> bool:
        speaker_calls.append(len(audio))
        return is_user

    monkeypatch.setattr(controller, "speaker_admits", admits)
    mic = controller.MicState()
    mic.last_manual_check = 1e12
    mic.last_tts_check = 1e12
    reasons: list[str] = []

    def fake_enter(reason: str, _oww: object, _vad: object) -> None:
        reasons.append(reason)
        mic.state = "DICTATING"

    mic.enter_dictating = fake_enter  # type: ignore[method-assign]
    frames = 12
    oww = _Scripted([0.0] * (frames - 1) + [peak])
    frame = np.full(1280, 3000, dtype=np.int16)  # loud
    now = 10.0
    for _ in range(frames):
        mic.handle_idle_frame(frame, now, 3000.0, vad, False, "test", oww, None, "hey_jarvis", 0.35, queue.Queue())
        now += 0.08
        if mic.state == "DICTATING":
            break
    return reasons, speaker_calls


def test_loud_non_speech_weak_wake_does_not_open_handy(monkeypatch: pytest.MonkeyPatch) -> None:
    reasons, speaker_calls = _run(monkeypatch, peak=0.46, vad=0.0, is_user=True)
    assert reasons == []
    assert speaker_calls == []


def test_weak_wake_from_another_voice_does_not_open_handy(monkeypatch: pytest.MonkeyPatch) -> None:
    reasons, speaker_calls = _run(monkeypatch, peak=0.46, vad=0.9, is_user=False)
    assert reasons == []
    assert len(speaker_calls) == 1


def test_weak_wake_from_the_user_opens_handy(monkeypatch: pytest.MonkeyPatch) -> None:
    reasons, _ = _run(monkeypatch, peak=0.40, vad=0.9, is_user=True)
    assert reasons == ["openWakeWord score=0.40"]


def test_strong_wake_skips_the_weak_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    reasons, speaker_calls = _run(monkeypatch, peak=0.9, vad=0.0, is_user=False)
    assert reasons == ["openWakeWord score=0.90"]
    assert speaker_calls == []
