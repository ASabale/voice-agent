"""A user's "Hey Jarvis" over a delayed echo of the reply must still score as a wake over TTS.

The fixture is cut from recordings on this machine: quiet.wav holds the user's wake, and
playback.wav holds a reply under the user's voice. The echo is re-timed 400 ms late, as the
speaker sends it back. Skipped when the recordings are absent.
"""

import os
from pathlib import Path

import numpy as np
import pytest

WAKE_WORD = "hey_jarvis"
RATE = 16000
FRAME = 1280
WAV_DIR = Path(os.path.expanduser("~/.local/state/omp-voice/wake-test"))
ECHO_DELAY_SECONDS = 0.4
# Same floor the controller uses to stop speech over a reply (TTS_WAKE_THRESHOLD).
TTS_WAKE_THRESHOLD = 0.25


def read_pcm(path: Path) -> np.ndarray:
    """Raw int16 PCM after the 44-byte header."""
    data = path.read_bytes()[44:]
    return np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").copy()


def _max_score(model, pcm: np.ndarray) -> float:
    best = 0.0
    for index in range(len(pcm) // FRAME):
        frame = pcm[index * FRAME : (index + 1) * FRAME]
        best = max(best, float(model.predict(frame).get(WAKE_WORD, 0.0) or 0.0))
    return best


def _fixture(echo_gain: float) -> tuple[np.ndarray, np.ndarray]:
    quiet = read_pcm(WAV_DIR / "quiet.wav").astype(np.float32)
    playback = read_pcm(WAV_DIR / "playback.wav").astype(np.float32)
    wake = quiet[int(7.0 * RATE) : int(9.0 * RATE)]
    echo = playback[int(5.0 * RATE) : int(15.0 * RATE)]
    delay = int(ECHO_DELAY_SECONDS * RATE)
    mixed = np.zeros(len(wake) + delay, np.float32)
    mixed[: len(wake)] += wake
    usable = min(len(echo), len(mixed) - delay)
    mixed[delay : delay + usable] += echo[:usable] * echo_gain
    pad = np.zeros(RATE, np.float32)
    mixed = np.concatenate([pad, mixed, pad])
    return wake, np.clip(mixed, -32768, 32767).astype(np.int16)


@pytest.fixture(scope="module")
def wake_model():
    if not (WAV_DIR / "quiet.wav").exists() or not (WAV_DIR / "playback.wav").exists():
        pytest.skip("wake recordings not present")
    from openwakeword.model import Model

    return Model(wakeword_models=[WAKE_WORD], inference_framework="onnx")


def test_wake_over_delayed_echo_still_clears_tts_threshold(wake_model):
    wake, mixed = _fixture(echo_gain=0.6)
    alone = _max_score(wake_model, wake.astype(np.int16))
    wake_model.reset()
    over_echo = _max_score(wake_model, mixed)
    assert alone > TTS_WAKE_THRESHOLD
    assert over_echo >= TTS_WAKE_THRESHOLD
    assert over_echo >= 0.9 * alone
