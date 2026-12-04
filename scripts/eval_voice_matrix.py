#!/usr/bin/env python3
"""Zero-regression A/B audio evaluation harness for omp-voice-controller.

Evaluates the real controller models (openWakeWord, Silero VAD, SpeakerGate,
VoxLockIsolator) across the labeled hardware WAV corpus in
~/.local/state/omp-voice/wake-test/ and prints a Markdown summary table.
"""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from openwakeword.model import Model as OWWModel

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CORPUS_DIR = Path.home() / ".local/state/omp-voice/wake-test"

# (filename, category, expected_wake)
CORPUS_SPEC: list[tuple[str, str, bool]] = [
    ("ab-baseline-a.wav", "quiet-normal-wake", True),
    ("ab-fresh-1.wav", "quiet-normal-wake", True),
    ("ab-whisper.wav", "quiet-soft-wake", True),
    ("ab-baseline-a2.wav", "quiet-silence", False),
    ("ab-noisy-mic.wav", "noisy-silence", False),
    ("ab-noisy-speech-mic.wav", "noisy-normal-wake", True),
    ("ab-barge-mic.wav", "tts-pure-echo", False),
    ("ab-stop-mic.wav", "tts-plus-stop", False),
    ("ab-stop-mic2.wav", "tts-plus-stop", False),
]


def _load_controller():
    loader = importlib.machinery.SourceFileLoader("omp_ctrl_eval", str(ROOT / "bin" / "omp-voice-controller"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@dataclass
class ClipResult:
    name: str
    category: str
    expected_wake: bool
    duration_s: float
    speech_s: float
    raw_rms: float
    vl_rms: float
    raw_oww_max: float
    raw_oww_ge35: int
    raw_oww_ge50: int
    vl_oww_max: float
    vl_oww_ge35: int
    vl_oww_ge50: int
    sg_score: float | None
    sg_admits: bool
    vl_ms: float


def _oww_stats(audio_f32: np.ndarray) -> tuple[float, int, int]:
    model = OWWModel(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    pcm = np.clip(audio_f32 * 32768.0, -32768, 32767).astype(np.int16)
    scores: list[float] = []
    for i in range(0, len(pcm) - 1280 + 1, 1280):
        pred = model.predict(pcm[i : i + 1280])
        scores.append(float(max(pred.values())) if pred else 0.0)
    if not scores:
        return 0.0, 0, 0
    return max(scores), sum(1 for s in scores if s >= 0.35), sum(1 for s in scores if s >= 0.50)


def run_eval(corpus_dir: Path, use_voxlock: bool = True) -> list[ClipResult]:
    ctrl = _load_controller()
    sg = ctrl.SpeakerGate()
    vl = ctrl.VoxLockIsolator()
    vl_ok = vl.start() if use_voxlock else False

    results: list[ClipResult] = []
    for name, category, expected_wake in CORPUS_SPEC:
        wav_path = corpus_dir / name
        if not wav_path.is_file():
            continue
        audio = ctrl.load_wav_16k(str(wav_path))
        dur = len(audio) / 16000.0
        speech = ctrl.speech_only(audio)
        sdur = len(speech) / 16000.0

        raw_rms = float(np.sqrt(np.mean(audio**2))) * 32768.0 if len(audio) else 0.0
        raw_max, raw_35, raw_50 = _oww_stats(audio)

        t0 = time.perf_counter()
        iso = vl.isolate_clip(audio) if vl_ok else audio
        vl_ms = (time.perf_counter() - t0) * 1000.0
        vl_rms = float(np.sqrt(np.mean(iso**2))) * 32768.0 if len(iso) else 0.0
        vl_max, vl_35, vl_50 = _oww_stats(iso) if vl_ok else (raw_max, raw_35, raw_50)

        sg_score: float | None = None
        if sg.enabled and sdur >= 1.0:
            sg_admits, sg_score = sg.is_user(speech)
        else:
            sg_admits = True

        results.append(
            ClipResult(
                name=name,
                category=category,
                expected_wake=expected_wake,
                duration_s=round(dur, 2),
                speech_s=round(sdur, 2),
                raw_rms=round(raw_rms, 1),
                vl_rms=round(vl_rms, 1),
                raw_oww_max=round(raw_max, 3),
                raw_oww_ge35=raw_35,
                raw_oww_ge50=raw_50,
                vl_oww_max=round(vl_max, 3),
                vl_oww_ge35=vl_35,
                vl_oww_ge50=vl_50,
                sg_score=round(sg_score, 3) if sg_score is not None else None,
                sg_admits=sg_admits,
                vl_ms=round(vl_ms, 1),
            )
        )
    return results


def print_markdown(results: list[ClipResult]) -> None:
    print("| Clip | Category | Dur | Speech | Raw RMS | VL RMS | Raw OWW (>=.35) | VL OWW (>=.35) | SG Score | VL ms |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in results:
        sg_str = f"{r.sg_score:.3f} ({'OK' if r.sg_admits else 'REJ'})" if r.sg_score is not None else "short(OK)"
        print(
            f"| `{r.name}` | {r.category} | {r.duration_s:.1f}s | {r.speech_s:.1f}s "
            f"| {r.raw_rms:.0f} | {r.vl_rms:.0f} "
            f"| {r.raw_oww_max:.3f} ({r.raw_oww_ge35}) | {r.vl_oww_max:.3f} ({r.vl_oww_ge35}) "
            f"| {sg_str} | {r.vl_ms:.0f} |"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run voice-agent A/B audio evaluation matrix.")
    parser.add_argument("--corpus-dir", type=Path, default=DEFAULT_CORPUS_DIR)
    parser.add_argument("--no-voxlock", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    results = run_eval(args.corpus_dir, use_voxlock=not args.no_voxlock)
    print_markdown(results)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps([asdict(r) for r in results], indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
