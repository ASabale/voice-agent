"""VoxLock INT8 ONNX target-speaker isolator for barge-in clips and optional streaming."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

import numpy as np

MIC_RENDER_RATE = 16000


class VoxLockIsolator:
    """Target-speaker isolator (VoxLock INT8 ONNX) for barge-in clips and optional streaming."""

    def __init__(
        self,
        state_dir: Path,
        enroll_file: Path | None = None,
        log_fn: Callable[[str], None] | None = None,
        log_once_fn: Callable[[str, str], None] | None = None,
    ) -> None:
        self._state_dir = state_dir
        self._enroll_file = enroll_file or (state_dir / "voxlock-enroll.wav")
        self._log = log_fn or (lambda _m: None)
        self._log_once = log_once_fn or (lambda _k, _m: None)
        self._vl = None
        self._enroll: np.ndarray | None = None
        self._stream = None
        self._buf = np.zeros(0, dtype=np.float32)

    def start(self) -> bool:
        stream_on = os.environ.get("OMP_VOICE_VOXLOCK", "0") == "1"
        barge_on = os.environ.get("OMP_VOICE_VOXLOCK_BARGE", "1") != "0"
        if not stream_on and not barge_on:
            return False
        enroll_path = Path(os.environ.get("OMP_VOICE_VOXLOCK_ENROLL", str(self._enroll_file)))
        if not enroll_path.is_file():
            fallback = self._state_dir / "wake-test" / "ab-fresh-1.wav"
            if fallback.is_file():
                enroll_path = fallback
            else:
                self._log_once("voxlock-no-enroll", f"VoxLock disabled: enrollment clip missing ({enroll_path})")
                return False
        try:
            import soundfile as sf
            import voxlock

            enroll, sr = sf.read(str(enroll_path), dtype="float32")
            if enroll.ndim > 1:
                enroll = enroll.mean(axis=1)
            if sr != MIC_RENDER_RATE:
                self._log_once("voxlock-sr", f"VoxLock disabled: enrollment sample rate {sr} != {MIC_RENDER_RATE}")
                return False
            precision = os.environ.get("OMP_VOICE_VOXLOCK_PRECISION", "int8")
            threads = int(os.environ.get("OMP_VOICE_VOXLOCK_THREADS", "4"))
            self._vl = voxlock.VoxLock(precision=precision, threads=threads)
            self._enroll = enroll
            if stream_on:
                self._stream = self._vl.stream(enroll)
                self._buf = np.zeros(0, dtype=np.float32)
            mode = "stream+barge" if stream_on else "barge-only"
            self._log(f"VoxLock isolator active (mode={mode}, precision={precision}, threads={threads}, enroll={enroll_path.name})")
            return True
        except Exception as exc:
            self._log_once("voxlock-err", f"VoxLock disabled: {exc}")
            self._vl = None
            self._enroll = None
            self._stream = None
            return False

    def isolate_clip(self, audio_f32: np.ndarray) -> np.ndarray:
        """Isolate target speaker on a short clip inside the background Whisper worker."""
        if self._vl is None or self._enroll is None or len(audio_f32) == 0:
            return audio_f32
        try:
            return np.asarray(self._vl.isolate(np.asarray(audio_f32, dtype=np.float32), sample=self._enroll), dtype=np.float32)
        except Exception as exc:
            self._log_once("voxlock-clip-err", f"VoxLock clip isolation error: {exc}")
            return audio_f32

    def process(self, frame: np.ndarray) -> np.ndarray:
        if self._stream is None:
            return frame
        n = len(frame)
        if n == 0:
            return frame
        try:
            f32 = np.asarray(frame, dtype=np.float32) / 32768.0
            out = self._stream.push(f32)
            if len(out):
                self._buf = np.concatenate((self._buf, out)) if len(self._buf) else out
            if len(self._buf) >= n:
                chunk = self._buf[:n]
                self._buf = self._buf[n:]
            elif len(self._buf) > 0:
                chunk = np.pad(self._buf, (n - len(self._buf), 0))
                self._buf = np.zeros(0, dtype=np.float32)
            else:
                return np.zeros(n, dtype=np.int16)
            return np.clip(chunk * 32768.0, -32768, 32767).astype(np.int16)
        except Exception as exc:
            self._log_once("voxlock-step-err", f"VoxLock frame error: {exc}")
            return frame
