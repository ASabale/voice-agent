"""Speaker gate seam: enrolled-user decision on 1 s+ segments, with a stubbed embedder."""

import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_PATH = _ROOT / "bin" / "omp-voice-controller"
_loader = importlib.machinery.SourceFileLoader("omp_voice_controller_speaker", str(_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec and _spec.loader
controller = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = controller
_spec.loader.exec_module(controller)

SR = controller.SPEAKER_SAMPLE_RATE
USER_DIR = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
OTHER_DIR = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)


def _stub(vec: np.ndarray):
    calls = []

    def embed(audio: np.ndarray) -> np.ndarray:
        calls.append(len(audio))
        return vec

    embed.calls = calls
    return embed


def _enroll(path: Path, vec: np.ndarray) -> Path:
    np.save(path, vec)
    return path


def _seconds(s: float) -> np.ndarray:
    return np.zeros(int(s * SR), dtype=np.float32)


def test_gate_on_accepts_enrolled_user(tmp_path: Path) -> None:
    gate = controller.SpeakerGate(_enroll(tmp_path / "speaker.npy", USER_DIR), embedder=_stub(USER_DIR * 3.0))
    assert gate.enabled
    ok, score = gate.is_user(_seconds(1.5))
    assert ok is True
    assert score == pytest.approx(1.0, abs=1e-5)
    assert gate.admits(_seconds(1.5)) is True


def test_gate_on_rejects_other_voice(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(controller, "speech_only", lambda audio: audio)
    gate = controller.SpeakerGate(_enroll(tmp_path / "speaker.npy", USER_DIR), embedder=_stub(OTHER_DIR))
    ok, score = gate.is_user(_seconds(2.0))
    assert ok is False
    assert score == pytest.approx(0.0, abs=1e-5)
    assert gate.admits(_seconds(2.0)) is False


def test_a_clip_that_is_mostly_pause_is_not_judged(tmp_path: Path, monkeypatch) -> None:
    """'send that' plus its 2 s pause: only 0.5 s is speech, so the pause is never scored as a voice."""
    monkeypatch.setattr(controller, "speech_only", lambda audio: audio[: int(0.5 * SR)])
    embed = _stub(OTHER_DIR)
    gate = controller.SpeakerGate(_enroll(tmp_path / "speaker.npy", USER_DIR), embedder=embed)
    assert gate.admits(_seconds(2.5)) is True
    assert embed.calls == []


def test_threshold_separates_accept_and_reject(tmp_path: Path) -> None:
    threshold = controller.SPEAKER_THRESHOLD
    path = _enroll(tmp_path / "speaker.npy", USER_DIR)
    for side, expect in ((+0.01, True), (-0.01, False)):
        t = threshold + side
        vec = np.array([t, np.sqrt(1 - t**2), 0, 0], dtype=np.float32)
        ok, score = controller.SpeakerGate(path, embedder=_stub(vec)).is_user(_seconds(1.0))
        assert score == pytest.approx(t, abs=1e-5)
        assert ok is expect


def test_short_segment_is_not_judged_and_is_admitted(tmp_path: Path) -> None:
    embed = _stub(OTHER_DIR)
    gate = controller.SpeakerGate(_enroll(tmp_path / "speaker.npy", USER_DIR), embedder=embed)
    with pytest.raises(ValueError):
        gate.is_user(_seconds(0.9))
    assert gate.admits(_seconds(0.9)) is True
    assert embed.calls == []


def test_missing_enrollment_disables_gate_without_embedding(tmp_path: Path) -> None:
    embed = _stub(OTHER_DIR)
    gate = controller.SpeakerGate(tmp_path / "absent.npy", embedder=embed)
    assert not gate.enabled
    assert gate.admits(_seconds(2.0)) is True
    assert embed.calls == []
    with pytest.raises(RuntimeError):
        gate.is_user(_seconds(2.0))


def test_lazy_embedder_not_built_when_disabled(tmp_path: Path, monkeypatch) -> None:
    def boom():
        raise AssertionError("SpeechBrain must not load when the gate is disabled")

    monkeypatch.setattr(controller, "_ecapa_embedder", boom)
    gate = controller.SpeakerGate(tmp_path / "absent.npy")
    assert gate.admits(_seconds(2.0)) is True


def test_build_enrollment_averages_unit_windows_and_drops_short_tail() -> None:
    a = np.array([1.0, 0.0], dtype=np.float32)
    b = np.array([0.0, 1.0], dtype=np.float32)
    clip = np.zeros(int(7.5 * SR), dtype=np.float32)  # windows: 3 s, 3 s, 1.5 s (kept, >= 1 s)
    seen = []

    def embed(w: np.ndarray) -> np.ndarray:
        seen.append(len(w))
        return a if len(seen) % 2 else b

    mean = controller.build_enrollment([clip], embed)
    assert seen == [3 * SR, 3 * SR, int(1.5 * SR)]
    assert np.linalg.norm(mean) == pytest.approx(1.0, abs=1e-6)
    assert mean == pytest.approx(np.array([2.0, 1.0]) / np.sqrt(5.0), abs=1e-6)


def test_build_enrollment_rejects_clips_under_one_second() -> None:
    with pytest.raises(ValueError):
        controller.build_enrollment([_seconds(0.5)], _stub(USER_DIR))


def _write_wav(path: Path, seconds: float) -> None:
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.zeros(int(seconds * SR), dtype="<i2")).tobytes())


def test_cmd_enroll_from_wavs_writes_speaker_file(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "speaker.npy"
    monkeypatch.setattr(controller, "SPEAKER_FILE", target)
    monkeypatch.setattr(controller, "_ecapa_embedder", lambda: _stub(USER_DIR))
    monkeypatch.setattr(controller, "speech_only", lambda audio: audio)
    wav = tmp_path / "clip.wav"
    _write_wav(wav, 12.0)
    assert controller.cmd_enroll([str(wav)]) == 0
    stored = np.load(target)
    assert np.allclose(stored, USER_DIR)


def test_cmd_enroll_refuses_a_take_without_enough_speech(tmp_path: Path, monkeypatch) -> None:
    """Pauses and room noise must never become the voiceprint (the 2026-11-25 bad enrollment)."""
    target = tmp_path / "speaker.npy"
    monkeypatch.setattr(controller, "SPEAKER_FILE", target)
    monkeypatch.setattr(controller, "_ecapa_embedder", lambda: _stub(USER_DIR))
    wav = tmp_path / "silence.wav"
    _write_wav(wav, 30.0)
    assert controller.cmd_enroll([str(wav)]) == 1
    assert not target.exists()


def test_load_wav_rejects_wrong_format(tmp_path: Path) -> None:
    import wave

    wav = tmp_path / "bad.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\x00\x00" * 4)
    with pytest.raises(ValueError):
        controller.load_wav_16k(str(wav))
