"""Smart Turn v3.2 wrapper: window handling, output range, and end-of-turn decisions on recordings."""

import importlib.util
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_PATH = _ROOT / "bin" / "smart_turn.py"
_spec = importlib.util.spec_from_file_location("smart_turn", _PATH)
pytestmark = pytest.mark.real_smart_turn
assert _spec and _spec.loader
smart_turn = importlib.util.module_from_spec(_spec)
sys.modules["smart_turn"] = smart_turn
_spec.loader.exec_module(smart_turn)

RATE = 16000
WAV_DIR = Path(os.path.expanduser("~/.local/state/omp-voice/wake-test"))
# Window ends (seconds into quiet.wav). A finished phrase ends in a quiet tail; the
# others end mid-word, in loud speech.
FINISHED_ENDS = (10.0, 150.6)
MID_SPEECH_ENDS = (43.3, 135.8)


def _recording(name: str) -> np.ndarray:
    data = (WAV_DIR / name).read_bytes()[44:]
    return np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


def _window_ending_at(pcm: np.ndarray, seconds: float) -> np.ndarray:
    end = int(seconds * RATE)
    return pcm[end - 8 * RATE : end]


def _need_recordings() -> None:
    if not (WAV_DIR / "quiet.wav").exists():
        pytest.skip("wake recordings not present")


def test_model_is_vendored():
    assert smart_turn.MODEL_PATH.exists()
    assert smart_turn.MODEL_PATH.stat().st_size > 8_000_000


def test_probability_is_in_unit_range_and_deterministic():
    clip = np.random.default_rng(0).standard_normal(RATE * 2).astype(np.float32) * 0.05
    first = smart_turn.endpoint_probability(clip)
    assert 0.0 <= first <= 1.0
    assert smart_turn.endpoint_probability(clip) == pytest.approx(first)


def test_only_the_last_eight_seconds_are_scored():
    rng = np.random.default_rng(1)
    tail = rng.standard_normal(RATE * 8).astype(np.float32) * 0.05
    longer = np.concatenate([rng.standard_normal(RATE * 6).astype(np.float32) * 0.9, tail])
    assert smart_turn.endpoint_probability(longer) == pytest.approx(smart_turn.endpoint_probability(tail), abs=1e-5)


def test_finished_phrase_window_is_complete():
    _need_recordings()
    pcm = _recording("quiet.wav")
    for seconds in FINISHED_ENDS:
        assert smart_turn.turn_complete(_window_ending_at(pcm, seconds)), seconds


def test_mid_speech_window_is_incomplete():
    _need_recordings()
    pcm = _recording("quiet.wav")
    for seconds in MID_SPEECH_ENDS:
        assert not smart_turn.turn_complete(_window_ending_at(pcm, seconds)), seconds


def test_decision_call_stays_fast():
    _need_recordings()
    clip = _window_ending_at(_recording("quiet.wav"), 10.0)
    smart_turn.endpoint_probability(clip)
    started = time.perf_counter()
    runs = 10
    for _ in range(runs):
        smart_turn.endpoint_probability(clip)
    per_call_ms = (time.perf_counter() - started) / runs * 1000
    assert per_call_ms < 50
