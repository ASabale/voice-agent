"""Core Audio system output tap for non-VoiceBox AEC far-end reference."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np

MIC_RENDER_RATE = 16000
SYSTEM_TAP_RING_SAMPLES = MIC_RENDER_RATE * 2  # 2.0 s rolling far-end reference


class SystemAudioTap:
    """Streams 16 kHz mono system output from omp-system-audio-tap for AEC."""

    def __init__(
        self,
        binary: Path,
        log_once_fn: Callable[[str, str], None] | None = None,
    ) -> None:
        self._binary = binary
        self._log_once = log_once_fn or (lambda _k, _m: None)
        self._lock = threading.Lock()
        self._ring = np.zeros(SYSTEM_TAP_RING_SAMPLES, dtype=np.int16)
        self._pos = 0
        self._filled = 0
        self._last_read = 0.0
        self._proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if os.environ.get("OMP_VOICE_SYSTEM_TAP", "1") == "0":
            return False
        if not self._binary.is_file():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _append(self, samples: np.ndarray) -> None:
        n = len(samples)
        if n == 0:
            return
        with self._lock:
            if n >= SYSTEM_TAP_RING_SAMPLES:
                self._ring[:] = samples[-SYSTEM_TAP_RING_SAMPLES:]
                self._pos = 0
                self._filled = SYSTEM_TAP_RING_SAMPLES
            else:
                end = self._pos + n
                if end <= SYSTEM_TAP_RING_SAMPLES:
                    self._ring[self._pos:end] = samples
                else:
                    first = SYSTEM_TAP_RING_SAMPLES - self._pos
                    self._ring[self._pos:] = samples[:first]
                    self._ring[: n - first] = samples[first:]
                self._pos = end % SYSTEM_TAP_RING_SAMPLES
                self._filled = min(SYSTEM_TAP_RING_SAMPLES, self._filled + n)
            self._last_read = time.monotonic()

    def _loop(self) -> None:
        chunk_bytes = 320  # 160 int16 samples (10 ms at 16 kHz)
        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    [str(self._binary)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                self._proc = proc
                self._log_once("system-tap-start", f"System audio tap started ({self._binary.name})")
                assert proc.stdout is not None
                while not self._stop.is_set():
                    raw = proc.stdout.read(chunk_bytes)
                    if not raw:
                        break
                    usable = (len(raw) // 2) * 2
                    if usable > 0:
                        self._append(np.frombuffer(raw[:usable], dtype=np.int16))
            except Exception as exc:
                self._log_once("system-tap-err", f"System audio tap error: {exc}")
            finally:
                if self._proc is not None:
                    try:
                        self._proc.terminate()
                        self._proc.wait(timeout=1.0)
                    except Exception:
                        pass
                    self._proc = None
            if not self._stop.is_set():
                time.sleep(1.0)

    def recent(self, n: int) -> np.ndarray | None:
        with self._lock:
            if self._filled < n or (time.monotonic() - self._last_read) > 0.5:
                return None
            start = (self._pos - n) % SYSTEM_TAP_RING_SAMPLES
            if start + n <= SYSTEM_TAP_RING_SAMPLES:
                return self._ring[start : start + n].copy()
            first = SYSTEM_TAP_RING_SAMPLES - start
            return np.concatenate((self._ring[start:], self._ring[: n - first]))
