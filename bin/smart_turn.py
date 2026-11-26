"""Pipecat Smart Turn v3.2 end-of-turn model, CPU ONNX, without the Pipecat dependency.

Vendored model: models/smart-turn-v3.2-cpu.onnx (pipecat-ai/smart-turn-v3, BSD-2-Clause).
Input is the last 8 s of 16 kHz mono float audio, turned into Whisper log-mel features
(80 bins, 800 frames) the same way the upstream inference script does. Output is the
probability that the speaker has finished their turn.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
WINDOW_SECONDS = 8
COMPLETE_THRESHOLD = 0.5
MODEL_PATH = Path(__file__).resolve().parents[1] / "models" / "smart-turn-v3.2-cpu.onnx"

_lock = threading.Lock()
_session = None
_extractor = None


def _load():
    global _session, _extractor
    with _lock:
        if _session is None:
            import onnxruntime as ort
            from transformers import WhisperFeatureExtractor

            _extractor = WhisperFeatureExtractor(chunk_length=WINDOW_SECONDS)
            _session = ort.InferenceSession(str(MODEL_PATH), providers=["CPUExecutionProvider"])
    return _session, _extractor


def endpoint_probability(audio_f32: np.ndarray) -> float:
    """P(turn complete) for the last 8 s of a 16 kHz float clip in [-1, 1]."""
    session, extractor = _load()
    audio = np.asarray(audio_f32, dtype=np.float32).reshape(-1)[-WINDOW_SECONDS * SAMPLE_RATE :]
    features = extractor(
        audio,
        sampling_rate=SAMPLE_RATE,
        return_tensors="np",
        padding="max_length",
        max_length=WINDOW_SECONDS * SAMPLE_RATE,
        truncation=True,
        do_normalize=True,
    )["input_features"].astype(np.float32)
    # The exported model already ends in a sigmoid: the output is P(complete).
    return float(session.run(None, {"input_features": features})[0].reshape(-1)[0])


def turn_complete(audio_f32: np.ndarray) -> bool:
    return endpoint_probability(audio_f32) >= COMPLETE_THRESHOLD
