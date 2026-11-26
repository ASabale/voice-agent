#!/usr/bin/env python3
"""Replay a recording through the controller's real frame path and report wake events.

The controller module is loaded fresh per replay. Handy, delivery, cues, Whisper,
logging and status writes are stubbed; the openWakeWord and VAD models are real
unless a caller passes fakes. Time is a deterministic clock advanced 80 ms per
1280-sample frame, so the result does not depend on wall time.

Whisper is answered with an empty transcript at once, so only the openWakeWord
score path can wake. Wakes that Whisper would have produced are excluded.

Usage:
    scripts/run_wake_replay.py quiet2.wav --start 2026-11-25T22:26:45 \
        [--tts 22:26:53-22:26:55] [--quiet-after 22:28:40]
"""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import os
import queue
import sys
import time as _real_time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FRAME = 1280
RATE = 16000
WAKE_WORD = "hey_jarvis"


def load_controller():
    """A fresh controller module. Loading runs its top-level code only."""
    os.environ.setdefault("OMP_VOICE_HANDY", "transcribe-file")
    path = ROOT / "bin" / "omp-voice-controller"
    loader = importlib.machinery.SourceFileLoader("omp_voice_controller_replay", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ReplayClock:
    """Stands in for the `time` module. Only the clock functions are controlled."""

    def __init__(self, start: float) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        return None

    def __getattr__(self, name: str):
        return getattr(_real_time, name)


class InstantWhisper(queue.Queue):
    """Answers every Whisper job with empty text at once."""

    def put_nowait(self, job) -> None:  # type: ignore[override]
        job["slot"].put_nowait("")


class RecordingOww:
    """Wraps a wake model and records the score the controller saw on each frame."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.last = 0.0

    def predict(self, frame: np.ndarray) -> dict:
        preds = self.inner.predict(frame)
        self.last = float(preds.get(WAKE_WORD, 0.0) or 0.0)
        return preds

    def reset(self) -> None:
        self.inner.reset()


@dataclass
class ReplayResult:
    start: float
    wakes: list[tuple[float, str]] = field(default_factory=list)
    stops: list[tuple[float, str]] = field(default_factory=list)
    logs: list[tuple[float, str]] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    scores: list[float] = field(default_factory=list)
    dispatched: list[str] = field(default_factory=list)


def _install_stubs(ctl, clock: ReplayClock, flags: dict, result: ReplayResult) -> None:
    def noop(*_a, **_k):
        return None

    for name in (
        "refresh_render_reference",
        "publish_listening",
        "silence_speech",
        "kill_tts_clips",
        "play_cue",
        "write_status",
        "pause_tts_clips",
        "resume_tts_clips",
        "barge_note",
        "restore_output_volume",
        "duck_output_volume",
        "handy_cancel",
    ):
        setattr(ctl, name, noop)
    ctl.handy_start_recording = lambda *_a, **_k: True
    ctl.handy_stop_recording = lambda *_a, **_k: True
    ctl.fn_held = lambda: False
    ctl.latest_history_row = lambda: (0, "")
    ctl.is_voicebox_speaking = lambda: flags["tts"]
    ctl.transcribe_handy_file = lambda _frames: ""
    ctl.speaker_admits = lambda _audio: True
    ctl.stop_playback = lambda _reason: None

    def dispatch(text: str) -> dict:
        result.dispatched.append(text)
        return {"action": "appended"}

    ctl.dispatch_transcript = dispatch
    ctl.log = lambda msg: result.logs.append((clock.now, msg))


def replay(
    pcm: np.ndarray,
    start: float,
    *,
    oww,
    vad,
    raw_oww=None,
    tts: tuple[tuple[float, float], ...] = (),
    pause_seconds: float = 2.0,
    idle_timeout_seconds: float = 15.0,
) -> ReplayResult:
    """Feed `pcm` (int16 mono, 16 kHz) through handle_captured_frame, one 80 ms frame at a time.

    `start` is the epoch time of the first sample. `tts` lists [a, b) epoch windows
    in which VoiceBox counts as speaking. Pass `raw_oww` to score the raw mic
    frame on the TTS path, as the live controller does.
    """
    ctl = load_controller()
    clock = ReplayClock(start)
    ctl.time = clock
    flags = {"tts": False}
    result = ReplayResult(start=start)
    _install_stubs(ctl, clock, flags, result)

    original_enter = ctl.MicState.enter_dictating
    original_stop = ctl.MicState.barge_stop

    def enter(self, reason, oww_, vad_):
        result.wakes.append((clock.now, reason))
        return original_enter(self, reason, oww_, vad_)

    def stop(self, message, heard, **note):
        result.stops.append((clock.now, heard))
        return original_stop(self, message, heard, **note)

    ctl.MicState.enter_dictating = enter
    ctl.MicState.barge_stop = stop

    mic = ctl.MicState()
    mic.last_manual_check = 1e12
    mic.raw_oww = raw_oww
    jobs = InstantWhisper(maxsize=1)
    recorder = RecordingOww(oww)

    pad = (-len(pcm)) % FRAME
    if pad:
        pcm = np.concatenate([pcm, np.zeros(pad, dtype=np.int16)])
    for index in range(len(pcm) // FRAME):
        t = start + index * FRAME / RATE
        clock.now = t
        flags["tts"] = any(a <= t < b for a, b in tts)
        frame = pcm[index * FRAME : (index + 1) * FRAME]
        result.states.append(mic.state)
        recorder.last = 0.0
        ctl.handle_captured_frame(
            mic,
            frame,
            t,
            "replay",
            recorder,
            vad,
            ctl.VAD_THRESHOLD,
            WAKE_WORD,
            ctl.WAKE_SCORE_THRESHOLD,
            pause_seconds,
            idle_timeout_seconds,
            jobs,
        )
        result.scores.append(recorder.last)
    return result


def offline_peaks(pcm: np.ndarray, oww, start: float, threshold: float = 0.5) -> list[tuple[float, float]]:
    """Peak (time, score) of each run of frames scoring at least `threshold`, with no gain."""
    runs: list[tuple[float, float]] = []
    best: tuple[float, float] | None = None
    for index in range(len(pcm) // FRAME):
        score = float(oww.predict(pcm[index * FRAME : (index + 1) * FRAME]).get(WAKE_WORD, 0.0) or 0.0)
        t = start + index * FRAME / RATE
        if score >= threshold:
            if best is None or score > best[1]:
                best = (t, score)
        elif best is not None:
            runs.append(best)
            best = None
    if best is not None:
        runs.append(best)
    return runs


def _wall(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M:%S.%f")[:-3]


def _parse_clock(text: str, day: datetime) -> float:
    for fmt in ("%H:%M:%S.%f", "%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            return day.replace(hour=parsed.hour, minute=parsed.minute, second=parsed.second, microsecond=parsed.microsecond).timestamp()
        except ValueError:
            continue
    raise SystemExit(f"bad clock time {text!r}")


def _read_pcm(path: Path) -> np.ndarray:
    """Raw PCM after the 44-byte header. The RIFF sizes of this recording can be stale."""
    data = path.read_bytes()[44:]
    data = data[: len(data) // 2 * 2]
    return np.frombuffer(data, dtype="<i2").copy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("wav", type=Path)
    parser.add_argument("--start", default="2026-11-25T22:26:45", help="local wall time of the first sample")
    parser.add_argument("--tts", action="append", default=[], help="HH:MM:SS-HH:MM:SS window with VoiceBox speaking")
    parser.add_argument("--pause", type=float, default=2.0)
    parser.add_argument("--idle-timeout", type=float, default=15.0)
    parser.add_argument("--quiet-after", default="22:28:40", help="wall time after which every wake is a false wake")
    parser.add_argument("--logs", action="store_true", help="print every controller log line with its time")
    args = parser.parse_args(argv)

    from openwakeword.model import Model
    from openwakeword.vad import VAD

    ctl = load_controller()
    ctl.ensure_wake_models()
    pcm = _read_pcm(args.wav)
    start_dt = datetime.fromisoformat(args.start)
    start = start_dt.timestamp()
    day = start_dt
    tts = []
    for window in args.tts:
        a, b = window.split("-", 1)
        tts.append((_parse_clock(a, day), _parse_clock(b, day)))
    quiet_after = _parse_clock(args.quiet_after, day)

    peaks = offline_peaks(pcm, Model(wakeword_models=[WAKE_WORD], inference_framework="onnx"), start)

    result = replay(
        pcm,
        start,
        oww=Model(wakeword_models=[WAKE_WORD], inference_framework="onnx"),
        raw_oww=Model(wakeword_models=[WAKE_WORD], inference_framework="onnx"),
        vad=VAD(),
        tts=tuple(tts),
        pause_seconds=args.pause,
        idle_timeout_seconds=args.idle_timeout,
    )

    wake_times = [t for t, _ in result.wakes]
    print("== Live wake events ==")
    for t, reason in result.wakes:
        print(f"{_wall(t)}  WAKE  {reason}")
    for t, heard in result.stops:
        print(f"{_wall(t)}  STOP  over TTS ({heard})")

    print("\n== Offline peaks >= 0.8 (no gain) ==")
    in_idle = caught = 0
    stop_times = [t for t, _ in result.stops]
    for t, score in peaks:
        if score < 0.8:
            continue
        index = int(round((t - start) * RATE / FRAME))
        state = result.states[index] if index < len(result.states) else "?"
        hit = any(t - 0.6 <= w <= t + 1.5 for w in [*wake_times, *stop_times])
        if state == "IDLE":
            in_idle += 1
            caught += int(hit)
        print(f"{_wall(t)}  offline={score:.2f}  state={state}  live_wake={'yes' if hit else 'NO'}")
    print(f"\nIDLE peaks >= 0.8: {in_idle}; live wakes on them: {caught}")

    noise = [w for w in wake_times if w >= quiet_after]
    print(f"Wakes at or after {args.quiet_after}: {len(noise)}")
    for w in noise:
        print(f"  {_wall(w)}")
    if args.logs:
        print("\n== Controller log ==")
        for t, msg in result.logs:
            print(f"{_wall(t)}  {msg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
