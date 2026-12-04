# Voice-Agent First-Principles UX Rebuild & Quality Plan

**Started:** 2026-12-04
**Goal:** Turn `voice-agent` (`omp-voice-controller` + `Handy` + `omp/voicebox-speech.ts` + `VoiceBox` + `VoxLock`) into a rock-solid, zero-regression, normal-volume voice product — and clean up the architecture so any user can install and calibrate it seamlessly.

---

## 1. Baseline Audit (2026-12-04)

### Test Health
- **Node/TS (`extension/`):** 150/150 passing (`node --experimental-strip-types --test ...`).
- **Python (`bin/omp-voice-controller`):** 499/500 passing, **1 failing**:
  - `tests/test_wake_replay.py::test_a_barge_stop_does_not_block_the_next_wake_for_45_seconds` (broken by `6cb20b3` changing wake-word-over-TTS to immediately open Handy).

### Live Telemetry Findings (`~/.local/state/omp-voice/controller-restart.log`)
- **2,317 `SpeakerGate` rejections** (`score=0.29–0.36 < 0.40`) — need to verify whether enrolled user's normal-volume voice is being rejected or if it's background audio.
- **176 `whisper busy; held idle utterance`** — `7030413` added `_voxlock.isolate_clip()` inside `_whisper_text()` for *all* Whisper jobs, slowing down the single-worker queue.
- **Only 10 wake triggers vs 33 manual Handy (`fn`) uses** — confirms user's report that normal-volume hands-free wake/actions are unreliable.
- **`fn edge: reply stop took 2.71s`** — barge-in / reply stop latency is too high on `fn`.
- **Codebase maintainability:** `bin/omp-voice-controller` is a **6,510-line single-file monolith**; `extension/voicebox-speech.ts` is 1,889 lines.

### Available Real Hardware Audio Corpus (`~/.local/state/omp-voice/wake-test/` & `barge-clips/`)
- Quiet room: `quiet.wav`, `quiet2.wav`, `ab-baseline-a.wav`, `ab-baseline-a2.wav`, `ab-fresh-1.wav`
- Playback / Barge-in: `playback.wav`, `ab-barge-mic.wav` (+ `render` + `meta`), `ab-stop-mic.wav`, `ab-stop-mic2.wav` (+ `render` + `meta`)
- Noisy room + Tap + VoxLock: `ab-noisy-mic.wav`, `ab-noisy-speech-mic.wav`, `ab-listen-{raw,aec,voxlock,aec-voxlock,tap}.wav`
- Enrollment: `voxlock-enroll.wav`
- Plus 1,240+ historical `barge-clips/`

---

## 2. Workstreams (One at a Time, A/B Tested, Committed Incrementally)

### Phase 1: Ground-Truth Audio Eval Harness (Zero-Regression Gate)
- [ ] Build a reproducible CLI eval harness (`scripts/eval_voice_matrix.py`) that runs the real controller pipeline across the labeled WAV corpus:
  - Quiet normal-volume wake recall
  - Soft/casual-volume wake recall
  - Noisy-room wake & command recall (with and without VoxLock)
  - Bystander / non-speech false-wake rate (0 target)
  - Pure TTS echo false-barge rate (0 target)
  - Normal-volume "Stop" & "Hey Jarvis" barge-in recall + latency
  - `SpeakerGate` score distribution on user vs noise
- [ ] Fix the 1 broken regression test (`test_a_barge_stop_does_not_block_the_next_wake_for_45_seconds`) or align contract + test intentionally.

### Phase 2: Wake-Up & Normal-Volume Sensitivity (No More Shouting)
- [ ] Diagnose why normal-volume "Hey Jarvis" and idle commands fail to open Handy.
- [ ] Audit `wake_threshold`, `weak_wake_is_user`, `SpeakerGate` (threshold 0.40, enrollment quality, RMS/SNR), and `room_floor`/`room_babble` adaptation.
- [ ] A/B test on corpus + live mic; verify normal & soft volume open Handy on first try without false wakes.

### Phase 3: VoxLock & Noise Adaptation
- [ ] Benchmark VoxLock latency, CPU, and accuracy (stream vs clip-only, barge-only vs idle+barge).
- [ ] Eliminate `whisper busy` contention (don't run heavy VoxLock on noise clips that shouldn't reach Whisper).
- [ ] Verify VoxLock improves noisy-room SNR without degrading clean/quiet normal-volume recognition.

### Phase 4: Barge-In, AEC & `fn` Latency
- [ ] Audit `echo_over_cancels` (`AEC_CORRELATION_GUARD=0.55`), `_last_ref_rms` lag alignment, and `fn` 2.71s stop latency.
- [ ] A/B test pure echo vs normal-volume "Stop" vs "Hey Jarvis" over TTS.

### Phase 5: Dictation, Smart Turn & Conversation Flow
- [ ] Audit chunking, pause/end-of-turn timing, command matching, and bridge/TTS reliability.

### Phase 6: Modularization & Generic Onboarding
- [ ] Decompose `bin/omp-voice-controller` (6,510 lines) into clean, testable Python modules (audio/AEC, wake/VAD, speaker-gate/VoxLock, dictation/Handy, bridge/delivery, daemon).
- [ ] Make installation & calibration generic (`bin/install` + guided mic/enrollment/VoiceBox setup, no hardcoded personal paths/thresholds).

---

## 3. Progress Log
- **2026-12-04**:
  - **Phase 1 (`2a2fdff`)**: Built `scripts/eval_voice_matrix.py`, aligned `test_wake_replay.py` to wake-over-TTS immediate dictation contract (500/500 Py, 150/150 TS).
  - **Phase 2 (`426d18b`)**: Lowered `SPEAKER_THRESHOLD` `0.40 -> 0.30` (env-overridable via `OMP_VOICE_SPEAKER_THRESHOLD`), scoped VoxLock clip isolation in `_whisper_text` to `tts_barge*` jobs only. Restarted controller; Akshay confirmed normal-volume wake works on first try.
  - **Phase 4A (`3bc8975`)**: Parallelized `/barge-in` fan-out in `silence_speech` (0.5s join ceiling) to eliminate 2.71s `fn` reply-stop stalls.
  - **Phase 4B (A/B verified)**: Swept `AEC_CORRELATION_GUARD` (`0.55` vs `0.45` vs `0.40`) on `ab-barge-meta.json` (pure echo) and `ab-stop-meta*.json` (TTS + normal "Stop") with WebRTC AEC + VoxLock + Whisper:
    - `0.55` (current): **2/2 clean "Stop." hits**, **0/1 false stops** (`'Stay quiet.'`).
    - `0.45` / `0.40`: **LOST "Stop."** on `ab-stop-meta.json` (WebRTC AEC over-cancelled the user's "Stop").
    - Decision: **Keep `AEC_CORRELATION_GUARD = 0.55`**. Do not lower it.
