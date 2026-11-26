"""Echo that trails the render cursor by 400-600 ms must still be cancelled.

Physical echo on this machine lags the render cursor further than the 300 ms
filter guard. The canceller has to measure that lag from the audio itself and
align the reference to it; a fixed magic offset would not adapt to the room.
"""

import importlib.machinery
import importlib.util
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

_PATH = Path(__file__).resolve().parents[1] / "bin" / "omp-voice-controller"
_loader = importlib.machinery.SourceFileLoader("omp_voice_controller_echo_lag", str(_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
controller = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = controller
_spec.loader.exec_module(controller)

_HAS_AEC = importlib.util.find_spec("aec_audio_processing") is not None
aec_required = pytest.mark.skipif(not _HAS_AEC, reason="WebRTC canceller wheel absent")

_FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
_RATE = 16000
_BLOCK = 1280


def _wav(name: str) -> np.ndarray:
    with wave.open(str(_FIXTURES / name)) as handle:
        return np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16).copy()


def _tile(pcm: np.ndarray, seconds: float) -> np.ndarray:
    need = int(seconds * _RATE)
    return np.tile(pcm, int(np.ceil(need / len(pcm))))[:need]


def _rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))


def _erle_db(mic: np.ndarray, cleaned: np.ndarray, tail: int = _RATE) -> float:
    return 20.0 * float(np.log10(_rms(mic[-tail:]) / max(_rms(cleaned[-tail:]), 1.0)))


def _reset() -> None:
    controller._echo_ap = None
    controller._echo_key = None
    controller._echo_unavailable = False
    controller._render_samples = None
    controller._render_parsed = None
    controller._render_file_key = None
    controller._render_paused_at = None
    controller._render_paused_seconds = 0.0
    controller._echo_lag_recent.clear()
    controller._echo_lag_applied = 0
    controller._echo_trail_ms = 0


@pytest.fixture(autouse=True)
def _reset_echo_state() -> None:
    _reset()
    yield
    _reset()


def _install_render(render: np.ndarray) -> None:
    controller._render_samples = render
    controller._render_file_key = ("lag-fixture", len(render))
    controller._render_parsed = {
        "aligned": True,
        "started_at": 100.0,
        "playback_rate": 1.0,
        "sample_rate": _RATE,
        "channels": 1,
        "frames": len(render),
    }


def _run_blocks(mic: np.ndarray) -> np.ndarray:
    cleaned = []
    for i in range(len(mic) // _BLOCK):
        captured = 100.0 + (i + 1) * (_BLOCK / _RATE)
        cleaned.append(controller.cancel_playback_echo(mic[i * _BLOCK : (i + 1) * _BLOCK], captured))
    return np.concatenate(cleaned)


@aec_required
@pytest.mark.parametrize("lag_ms", [400, 500, 600])
def test_delayed_attenuated_echo_is_cancelled_by_15_db(lag_ms: int) -> None:
    speech = _tile(_wav("sentence-stop-say.wav"), 4.0)
    _install_render(speech)
    lag = lag_ms * _RATE // 1000
    echo = np.zeros(len(speech) + lag, dtype=np.float64)
    echo[lag:] = 0.5 * speech
    mic = np.clip(np.rint(echo), -32768, 32767).astype(np.int16)
    cleaned = _run_blocks(mic)
    assert _erle_db(mic, cleaned) >= 15.0


def test_settled_lag_recovers_the_fixture_delay() -> None:
    speech = _tile(_wav("sentence-stop-say.wav"), 4.0)
    _install_render(speech)
    lag = 600 * _RATE // 1000
    echo = np.zeros(len(speech) + lag, dtype=np.float64)
    echo[lag:] = 0.5 * speech
    mic = np.clip(np.rint(echo), -32768, 32767).astype(np.int16)
    _run_blocks(mic)
    assert int(np.median(controller._echo_lag_recent)) == lag
