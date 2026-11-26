"""The user's "Hey Jarvis" over a live reply must still be able to stop it.

Fixture (real-level bleed, about 87 rms at the mic): the reply clip delayed 400 ms, plus a user
wake cut from quiet.wav. Driven through cancel_playback_echo with the render reference.
Before the fix the canceller's residual matched the reply on 10 of 25 wake frames, and
that blocked the barge hold. Skipped without the recordings or the WebRTC wheel.
"""

import os
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import test_echo_lag as lag_harness  # noqa: E402

controller = lag_harness.controller
WAV_DIR = Path(os.path.expanduser("~/.local/state/omp-voice/wake-test"))
RATE = 16000
BLOCK = lag_harness._BLOCK
TARGET_BLEED_RMS = 150.0
ECHO_LAG_SECONDS = 0.4

aec_required = lag_harness.aec_required


def _fixture():
    from run_wake_replay import _read_pcm

    quiet = _read_pcm(WAV_DIR / "quiet.wav").astype(np.float64)
    wake = quiet[int(7.0 * RATE) : int(9.0 * RATE)]
    render = lag_harness._tile(lag_harness._wav("sentence-stop-say.wav"), 6.0)
    gain = 0.6 * TARGET_BLEED_RMS / lag_harness._rms(render)
    lag = int(ECHO_LAG_SECONDS * RATE)
    echo = np.zeros(len(render))
    echo[lag:] = gain * render[: len(render) - lag]
    start = RATE
    echo[start : start + len(wake)] += wake
    mic = np.clip(np.rint(echo), -32768, 32767).astype(np.int16)
    return render, mic, start, len(wake)


@pytest.fixture(scope="module")
def replay():
    if not (WAV_DIR / "quiet.wav").exists():
        pytest.skip("wake recordings not present")
    from openwakeword.model import Model

    render, mic, start, wake_len = _fixture()
    lag_harness._reset()
    lag_harness._install_render(render)
    raw = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    frames = []
    for i in range(len(mic) // BLOCK):
        offset = i * BLOCK
        captured = 100.0 + (i + 1) * (BLOCK / RATE)
        block = mic[offset : offset + BLOCK]
        raw_score = float(raw.predict(block).get("hey_jarvis", 0.0) or 0.0)
        controller.cancel_playback_echo(block, captured)
        if start <= offset < start + wake_len:
            frames.append(
                {
                    "raw": raw_score,
                    "residual": controller._last_residual_corr,
                    "ref_rms": controller._last_ref_rms,
                }
            )
    lag_harness._reset()
    return frames


@aec_required
def test_raw_wake_score_clears_the_tts_stop_threshold(replay):
    assert max(f["raw"] for f in replay) >= controller.TTS_WAKE_THRESHOLD


@aec_required
def test_residual_gate_never_blocks_a_frame_that_is_the_wake(replay):
    wake_frames = [f for f in replay if f["raw"] >= controller.TTS_WAKE_THRESHOLD]
    assert wake_frames, "wake did not score on the raw mic"
    blocked = [
        f for f in wake_frames if controller.echo_left_blocks_hold(f["residual"], f["ref_rms"], f["raw"])
    ]
    assert blocked == []


@aec_required
def test_residual_gate_still_blocks_echo_left_behind_without_a_wake():
    lag_harness._install_render(np.full(RATE, 3000.0))
    try:
        assert controller.echo_left_blocks_hold(0.9, 2000.0, 0.0) is True
        assert controller.echo_left_blocks_hold(0.2, 2000.0, 0.0) is False
    finally:
        lag_harness._reset()
