"""Measure the speaker gate: embedding latency on 1 s segments and score distributions.

User audio: Handy recordings (the enrolled user). Enrollment uses even-indexed files;
scoring uses odd-indexed files, so no scored segment came from an enrollment file.
Non-user audio: repo `say` fixtures (clean synthetic voices) and barge clips
(mic captures during TTS playback; may contain echo and occasionally the user).

Writes its enrollment to a temp dir. It never touches ~/.local/share/omp-voice/speaker.npy.

Usage: ~/.local/share/omp-voice/venv/bin/python scripts/run_speaker_gate_probe.py
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import statistics
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HANDY_DIR = Path.home() / "Library" / "Application Support" / "com.pais.handy" / "recordings"
BARGE_DIR = Path.home() / ".local" / "state" / "omp-voice" / "barge-clips"
FIXTURE_DIR = ROOT / "tests" / "fixtures"
MAX_BARGE_CLIPS = 150
WINDOW_S = 1.0
VAD_RMS_FLOOR = 0.01
TIMING_WINDOWS = 60
THRESHOLDS = [0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60]


def load_controller():
    path = ROOT / "bin" / "omp-voice-controller"
    loader = importlib.machinery.SourceFileLoader("omp_voice_controller_probe", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def read_wav_16k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"{path}: unsupported sample width {width}")
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    if rate != 16000:
        t_out = np.arange(int(len(x) * 16000 / rate)) / 16000.0
        x = np.interp(t_out, np.arange(len(x)) / rate, x).astype(np.float32)
    return x


def windows(audio: np.ndarray, seconds: float = WINDOW_S) -> list[np.ndarray]:
    """Non-overlapping 1 s windows. Windows under the RMS floor are dropped: a stand-in for VAD-positive."""
    n = int(seconds * 16000)
    out = [audio[i : i + n] for i in range(0, len(audio) - n + 1, n)]
    return [w for w in out if float(np.sqrt(np.mean(w.astype(np.float64) ** 2))) >= VAD_RMS_FLOOR]


def pct(values: list[float], q: float) -> float:
    return float(np.percentile(np.asarray(values), q))


def describe(name: str, scores: list[float]) -> dict:
    if not scores:
        print(f"{name:<22} n=0")
        return {"n": 0}
    s = np.asarray(scores)
    row = {
        "n": len(scores),
        "min": float(s.min()),
        "p5": pct(scores, 5),
        "p25": pct(scores, 25),
        "p50": pct(scores, 50),
        "p75": pct(scores, 75),
        "p95": pct(scores, 95),
        "max": float(s.max()),
    }
    print(f"{name:<22} n={row['n']:<5} min={row['min']:+.3f} p5={row['p5']:+.3f} p25={row['p25']:+.3f} "
          f"p50={row['p50']:+.3f} p75={row['p75']:+.3f} p95={row['p95']:+.3f} max={row['max']:+.3f}")
    return row


def main() -> int:
    ctrl = load_controller()
    embed = ctrl._ecapa_embedder()

    handy = sorted(HANDY_DIR.glob("*.wav"))
    if len(handy) < 4:
        raise SystemExit(f"need at least 4 Handy recordings in {HANDY_DIR}, found {len(handy)}")
    enroll_files = handy[0::2]
    holdout_files = handy[1::2]
    barge = sorted(BARGE_DIR.glob("*.wav"))[:MAX_BARGE_CLIPS]
    fixtures = sorted(FIXTURE_DIR.glob("*.wav"))
    print(f"handy recordings: {len(handy)} (enroll {len(enroll_files)}, holdout {len(holdout_files)}); "
          f"barge clips: {len(barge)}; say fixtures: {len(fixtures)}")

    # Latency: one 1 s segment per call, after warm-up. CPU is process time for this process.
    timing_src = read_wav_16k(holdout_files[0])
    seg1 = [w for w in (timing_src[i : i + 16000] for i in range(0, len(timing_src), 16000)) if len(w) == 16000]
    seg1 = (seg1 * (TIMING_WINDOWS // max(1, len(seg1)) + 1))[:TIMING_WINDOWS]
    for w in seg1[:3]:
        embed(w)
    wall_ms, cpu_ms = [], []
    for w in seg1:
        t0, c0 = time.perf_counter(), time.process_time()
        embed(w)
        cpu_ms.append((time.process_time() - c0) * 1000.0)
        wall_ms.append((time.perf_counter() - t0) * 1000.0)
    print(f"embed 1 s segment: CPU median {statistics.median(cpu_ms):.1f} ms, p95 {pct(cpu_ms, 95):.1f} ms; "
          f"wall median {statistics.median(wall_ms):.1f} ms, p95 {pct(wall_ms, 95):.1f} ms (n={len(seg1)})")

    enroll_clips = [read_wav_16k(p) for p in enroll_files]
    enrollment = ctrl.build_enrollment(enroll_clips, embed)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "speaker.npy"
        np.save(path, enrollment)
        gate = ctrl.SpeakerGate(path=path, embedder=embed, threshold=ctrl.SPEAKER_THRESHOLD)

        def scores_for(clips: list[Path]) -> list[float]:
            out = []
            for p in clips:
                for w in windows(read_wav_16k(p)):
                    out.append(gate.is_user(w)[1])
            return out

        user_scores = scores_for(holdout_files)
        fixture_scores = scores_for(fixtures)
        barge_scores = scores_for(barge)

    print()
    print("cosine score distributions (1 s VAD-like windows, enrolled mean):")
    summary = {
        "user_holdout": describe("user holdout", user_scores),
        "say_fixtures": describe("non-user: say fixtures", fixture_scores),
        "barge_clips": describe("non-user: barge clips", barge_scores),
    }
    non_user = fixture_scores + barge_scores
    print()
    print(f"{'threshold':>9} {'FRR user':>10} {'FAR say':>9} {'FAR barge':>10} {'FAR all':>9}")
    sweep = []
    for t in THRESHOLDS:
        frr = float(np.mean(np.asarray(user_scores) < t))
        far_say = float(np.mean(np.asarray(fixture_scores) >= t)) if fixture_scores else float("nan")
        far_barge = float(np.mean(np.asarray(barge_scores) >= t)) if barge_scores else float("nan")
        far_all = float(np.mean(np.asarray(non_user) >= t))
        sweep.append({"threshold": t, "frr_user": frr, "far_say": far_say, "far_barge": far_barge, "far_all": far_all})
        print(f"{t:>9.2f} {frr:>10.3f} {far_say:>9.3f} {far_barge:>10.3f} {far_all:>9.3f}")

    print()
    print(json.dumps({
        "latency_ms": {"cpu_median": statistics.median(cpu_ms), "cpu_p95": pct(cpu_ms, 95),
                       "wall_median": statistics.median(wall_ms), "wall_p95": pct(wall_ms, 95)},
        "distributions": summary,
        "sweep": sweep,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
