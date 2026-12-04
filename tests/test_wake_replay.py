"""Regressions for wake losses found by replaying quiet2.wav through the live frame path.

Each test feeds a synthetic sequence through scripts/run_wake_replay.replay, which calls
the real handle_captured_frame. A frame whose first sample is MARK scores 0.9 on the
wake model; every other frame scores 0.0.
"""

import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[1]
_loader = importlib.machinery.SourceFileLoader("run_wake_replay_tests", str(_ROOT / "scripts" / "run_wake_replay.py"))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
replay = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = replay
_spec.loader.exec_module(replay)

FRAME = 1280
MARK = 7777
START = 1_000_000.0


class _Marked:
    """Scores 0.9 on marked frames, 0.0 otherwise."""

    def predict(self, frame: np.ndarray) -> dict[str, float]:
        return {"hey_jarvis": 0.9 if int(frame[0]) == MARK else 0.0}

    def reset(self) -> None:
        return None


class _Silent:
    def predict(self, _frame: np.ndarray) -> dict[str, float]:
        return {"hey_jarvis": 0.0}

    def reset(self) -> None:
        return None


class _WarmingRaw:
    """Scores a marked frame only once it has been fed 20 frames since its last reset."""

    def __init__(self) -> None:
        self.fed = 0

    def predict(self, frame: np.ndarray) -> dict[str, float]:
        self.fed += 1
        hot = int(frame[0]) == MARK and self.fed >= 20
        return {"hey_jarvis": 0.9 if hot else 0.0}

    def reset(self) -> None:
        self.fed = 0


class _Vad:
    def predict(self, _frame: np.ndarray) -> float:
        return 0.0

    def reset_states(self) -> None:
        return None


def _pcm(frames: int, marks: tuple[int, ...]) -> np.ndarray:
    pcm = np.zeros(frames * FRAME, dtype=np.int16)
    for index in marks:
        pcm[index * FRAME] = MARK
    return pcm


def _window(first: int, last: int) -> tuple[tuple[float, float], ...]:
    """VoiceBox counts as speaking for frames first..last (80 ms each)."""
    return ((START + first * 0.08, START + last * 0.08),)


def test_a_barge_stop_does_not_block_the_next_wake_for_45_seconds() -> None:
    """quiet2.wav 22:26:54: a TTS barge on "Hey Jarvis" stops playback and immediately opens Handy (no 45 s wake block)."""
    pcm = _pcm(70, marks=(10, 48))  # barge at 0.8 s during TTS
    result = replay.replay(pcm, START, oww=_Marked(), vad=_Vad(), raw_oww=_Marked(), tts=_window(2, 18))
    assert len(result.stops) == 1
    assert [t for t, _ in result.wakes] == [START + 10 * 0.08]


def test_the_raw_wake_model_is_warm_when_the_reply_starts() -> None:
    """quiet2.wav 22:26:53: the raw model was fed only while VoiceBox played, so it started cold on the reply's first frames."""
    pcm = _pcm(40, marks=(35,))
    result = replay.replay(pcm, START, oww=_Silent(), vad=_Vad(), raw_oww=_WarmingRaw(), tts=_window(29, 39))
    assert len(result.stops) == 1
