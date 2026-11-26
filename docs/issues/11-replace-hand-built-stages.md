# 11 — Replace hand-built voice stages with existing components

Status: open 2026-11-25. 2026-11-26: T2 done; T1 root cause not reproduced (regression test added); 11b verifier not trained; 11c model vendored, controller wiring not done.
Issue 10 (ambient-adaptive gates) is a stopgap; this plan removes most of its thresholds.

Goal: just talk and get work done — fast, reliable, no false wakes, takes that end, replies only interrupted by the user.

## Keep

- Handy + Parakeet 0.6B (ASR), omp bridge/extension delivery, grammar.json commands, VoiceBox TTS.
- Silero VAD (speech presence).
- WebRTC APM (`aec-audio-processing`) for echo: TTS plays from another process, and Apple VPIO only cancels the app's own render stream.
- openWakeWord base model.

## Replace, in build order

### 11a. Speaker gate: "is this Akshay" (SpeechBrain ECAPA-TDNN, Apache-2.0)

- **Enrollment command** (`omp-voice-controller enroll`): record about 30 s of the user reading, and store a mean embedding under ~/.local/share/omp-voice/.
- **Gate:** a VAD-positive segment of 1 s or more counts as user speech only if its cosine to the enrollment is ≥ threshold. Use the gate for:
  - barge-in during replies;
  - keeping a dictation take open;
  - confirming a wake.
- **Remove:** the SNR/near-end/correlation heuristics this makes redundant.
- **Measure first:** per-1 s CPU latency, and false-accept/false-reject on the user's voice vs room voices (use `unmatched.jsonl` clips and Handy recordings).

### 11b. Wake: openWakeWord custom verifier

- **Train:** `openwakeword.train_custom_verifier` on:
  - the user's "Hey Jarvis" clips;
  - negatives: ~10 s of the user's other speech, room background, and real false activations.
- **Run:** with `custom_verifier_threshold` ~0.3, AND the 11a speaker gate.
- **Delete:** the Whisper idle-verify wake path.

### 11c. End of turn: Pipecat Smart Turn v3.2 (BSD-2, 8 MB int8 ONNX, CPU)

- Vendor `smart-turn-v3.2-cpu.onnx` + `inference.py`; no Pipecat dependency.
- At each Silero silence onset in a take, run `predict_endpoint` on the last ≤8 s of user audio:
  - complete → flush and end;
  - incomplete → keep listening.
- **Replace:** `--pause-seconds` / `END_SILENCE_SECONDS` timers, keeping a long safety timeout only.

### 11d. Capture via Apple VPIO (deferred)

- Only if TTS playback moves into the same AVAudioEngine process as capture.
- Then VPIO's echo cancellation and `voiceProcessingOtherAudioDuckingConfiguration` replace WebRTC APM, the correlation guard and custom ducking.
- First test whether VPIO cancels another process's output on this macOS.

## Not adopted

- **LiveKit turn detector:** its model license restricts it to LiveKit Agents.
- **Krisp BVC:** commercial license; the speaker gate addresses the same failure by identity.
- **Porcupine/Eagle:** need an online AccessKey.
- **Pipecat/LiveKit as the whole pipeline:** would mean rewriting the Handy/omp/VoiceBox glue.

## Acceptance per ticket

- Python and bun suites are green (bun speech-queue failures predate this work).
- A live probe in the noisy room:
  - zero false wakes in 30 min of background talk;
  - a take ends within 1.5 s after the user finishes;
  - background voices never stop a reply;
  - the user saying "stop" does.
