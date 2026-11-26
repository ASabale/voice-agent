# Research: Existing components to replace the hand-built voice stages (macOS, Apple Silicon, fully local)

Question: for each stage, which existing, maintained component should replace the hand-built version on macOS Apple Silicon, fully local, callable from Python (or a small Swift helper)?

Read date for every source below: 2026-11-25. Sources are primary (Apple developer docs, repository LICENSE/README, Hugging Face model metadata and cards, PyPI metadata, vendor docs). Where a claim could not be verified from a primary source it is marked `[UNVERIFIED]`. Reasoning, not observation, is marked `[INFERENCE]`.

Blocked-fetch note: Krisp developer docs (`developers-docs.krisp.ai`, `sdk-docs.krisp.ai`) returned HTTP 403 to the fetcher. Krisp licensing text below comes from a search-result excerpt of the Krisp licensing page and is marked accordingly. Apple's forum thread 733733 was not readable.

Current controller baseline (for context, from the repo docs): WebRTC `aec-audio-processing` (pinned 1.0.0), a custom correlation guard, fixed RMS/VAD thresholds, fixed 2 s / 5 s silence timers, openWakeWord "Hey Jarvis" with a Whisper check.

---

## Stage 1: Capture AEC, noise suppression, ducking

### Verified facts

- **Voice processing on the input node.** `AVAudioIONode.setVoiceProcessingEnabled(_:)` is available on macOS 10.15.0+. Source: https://developer.apple.com/documentation/avfaudio/avaudioionode/setvoiceprocessingenabled(_:).md (read 2026-11-25). `AVAudioInputNode` inherits it; see https://developer.apple.com/documentation/avfaudio/avaudioionode.md (read 2026-11-25).
- **What it does.** WWDC23 session 10235, "What's new in voice processing": Apple's voice processing provides echo cancellation, noise suppression, and automatic gain control, tuned per device model and per accessory. The talk recommends it for VoIP apps. Source: https://developer.apple.com/videos/play/wwdc2023/10235 (read 2026-11-25).
- **Mic mode (Voice Isolation).** `AVCaptureDevice.MicrophoneMode` has cases `standard`, `wideSpectrum`, `voiceIsolation`; availability macOS 12.0+. Source: https://developer.apple.com/documentation/avfoundation/avcapturedevice/microphonemode.md (read 2026-11-25). The WWDC23 talk says the user controls mic mode for the app. The property that sets the mode per app is `[UNVERIFIED]` (not read in this pass).
- **Other-audio ducking.** `AVAudioInputNode.voiceProcessingOtherAudioDuckingConfiguration` (type `AVAudioVoiceProcessingOtherAudioDuckingConfiguration`) is available on macOS 14.0+. Fields: `enableAdvancedDucking` (ducks by local and remote voice activity) and `duckingLevel` (`default`, `min`, `mid`, `max`). Default is advanced ducking disabled, level Default. Sources: https://developer.apple.com/documentation/avfaudio/avaudioinputnode/voiceprocessingotheraudioduckingconfiguration.md and https://developer.apple.com/documentation/avfaudio/avaudiovoiceprocessingotheraudioduckingconfiguration.md (both macOS 14.0+, read 2026-11-25). WWDC23 code sample (10235 at 7:31): `inputNode.setVoiceProcessingEnabled(true)` then set the config on `inputNode`.
- **Muted-talker and VAD.** WWDC23: a muted-talker listener is available on macOS 14+ (AVAudioEngine); a HAL voice-activity-detection property is available on macOS for echo-cancelled input. Source: WWDC23 10235 (read 2026-11-25).
- **Latency.** `AVAudioIONode.presentationLatency` is the documented latency read-out (https://developer.apple.com/documentation/avfaudio/avaudioionode.md). No primary-source number was found. Measure on this machine.
- **WebRTC APM wrapper (current controller dependency).** PyPI `aec-audio-processing` 1.0.1, license BSD-3-Clause, Python >=3.11, wheels for macOS 15 arm64 (cp312), one maintainer. It exposes `set_reverse_stream_format(...)` and `set_stream_delay(ms)`, i.e. an explicit far-end (render) reference stream, plus AEC/NS/AGC/VAD. Source: https://pypi.org/pypi/aec-audio-processing/json (read 2026-11-25).

### Key finding: the echo reference scope

- WWDC23 describes the voice-processing reference as the app's own voice stream: "Your app is providing a voice chat audio stream processed with Apple's voice processing and played to the output device." Every other stream, including other apps' audio, is "other audio" that is ducked and mixed. Source: WWDC23 10235, 3:19 onward.
- `[INFERENCE]` VPIO therefore cannot be assumed to cancel the output of a separate process such as `afplay` or VoiceBox playback. The VPIO reference is the audio the app itself renders through the engine.
- `[UNVERIFIED]` An Apple-engineer forum answer on this (thread 733733) could not be read.
- Consequence: if TTS plays from a separate process, keep an explicit reference-based canceller (WebRTC APM with `set_reverse_stream_format` fed the TTS PCM, which is what the controller does now). Moving TTS into the same AVAudioEngine process would let VPIO cancel it. That is a bigger change than the controller needs unless the echo problem persists after the lag fix.

### Verdict for stage 1

- **Keep WebRTC APM for cross-process TTS reference cancellation** (already in the stack, explicit reverse stream, verified API). Replace the custom ducking with Apple's ducking config only if the TTS path moves into the engine process.
- **Adopt VPIO** (`setVoiceProcessingEnabled`, macOS 10.15+) when capture and TTS render share one AVAudioEngine process. Use `voiceProcessingOtherAudioDuckingConfiguration` (macOS 14+) for ducking other audio instead of per-stream volume hacks. Keep the mic mode at `standard` for dictation unless Voice Isolation is measured to help.

---

## Stage 2: Target-speaker / personal VAD ("is this the enrolled user speaking")

### Candidate comparison

| Component | License (primary source) | Enrollment | CPU latency per 1 s segment |
|---|---|---|---|
| SpeechBrain `speechbrain/spkrec-ecapa-voxceleb` (ECAPA-TDNN, VoxCeleb1+2) | apache-2.0 (HF metadata, https://huggingface.co/api/models/speechbrain/spkrec-ecapa-voxceleb, read 2026-11-25) | Average embeddings of several user clips; cosine threshold. Card documents `EncoderClassifier.from_hparams(...).encode_batch` and `SpeakerRecognition.verify_files` | Not published on card. `[UNVERIFIED]`. Measure. |
| WeSpeaker toolkit (`wenet-e2e/wespeaker`, `pip install wespeaker`) | Apache-2.0 for the code (https://github.com/wenet-e2e/wespeaker, read 2026-11-25). Each pretrained model has its own license. | `model.extract_embedding(wav)` then cosine (README). | Not published in README. `[UNVERIFIED]` |
| pyannote `pyannote/embedding` | mit (HF metadata, https://huggingface.co/api/models/pyannote/embedding, read 2026-11-25). Gated: requires access request. | Embedding + cosine | Not published. `[UNVERIFIED]` |
| pyannote `pyannote/wespeaker-voxceleb-resnet34-LM` | cc-by-4.0 (HF metadata, https://huggingface.co/api/models/pyannote/wespeaker-voxceleb-resnet34-LM, read 2026-11-25) | Embedding + cosine | Not published. `[UNVERIFIED]` |
| NVIDIA NeMo `nvidia/speakerverification_en_titanet_large` (TitaNet) | cc-by-4.0 (HF metadata, https://huggingface.co/api/models/nvidia/speakerverification_en_titanet_large, read 2026-11-25). Card reports VoxCeleb1-O EER 0.66. | Embedding + cosine (NeMo framework) | Not published. `[UNVERIFIED]` |
| Picovoice Eagle (`pveagle`) | Eagle SDK repo Apache-2.0 (https://github.com/Picovoice/eagle, read 2026-11-25). Every run validates an AccessKey with Picovoice license servers over the internet: "You would need internet connectivity to validate your AccessKey" (same README). Not fully offline. | Built-in: `create_profiler`, `enroll()` until 100%, `export()` (https://picovoice.ai/docs/quick-start/eagle-python/, read 2026-11-25) | Not stated. `[UNVERIFIED]` |

### Findings

- The **ECAPA-TDNN** card is the cleanest fit: Apache-2.0 weights, a published EER (0.80% on VoxCeleb1 cleaned, release 05-03-21), and a documented Python API. It publishes no CPU latency. Measure per-second latency on this Mac before committing.
- **Eagle** gives a managed enrollment flow but breaks "fully local": the AccessKey check needs internet. Treat it as a fallback, not the default.
- `[INFERENCE]` All these are text-independent speaker verification models. They need roughly 1 s or more of speech per decision; short fragments are unreliable. This is a design constraint, not a measured number.
- openWakeWord's custom verifier (stage 4) is **not** a substitute for this stage. Its docs say the verifier "is not intended to perform the task of speaker verification directly" (https://github.com/dscripka/openWakeWord/blob/main/docs/custom_verifier_models.md, read 2026-11-25).

### Verdict for stage 2

- **Replace** the "is this me" part of the wake and silence logic with a speaker-embedding gate. Default candidate: SpeechBrain ECAPA-TDNN (Apache-2.0). Alternative: WeSpeaker (Apache-2.0 code; check the license of the specific pretrained checkpoint). Enroll from several of the user's own clips, then gate on cosine score over the VAD-gated segment.
- Measure latency and false-accept/false-reject on the actual room (background voices) before setting the threshold.

---

## Stage 3: End-of-turn detection

### Pipecat Smart Turn (current: v3.2 bundled)

- **License.** BSD-2-Clause for the model and code (HF card `license: bsd-2-clause`, https://huggingface.co/api/models/pipecat-ai/smart-turn-v3, read 2026-11-25; repo license, https://github.com/pipecat-ai/smart-turn, read 2026-11-25).
- **Version.** The repo README is titled "Smart Turn v3.2" and says the CPU build is 8 MB int8 ONNX (https://github.com/pipecat-ai/smart-turn, read 2026-11-25). The HF repo ships `smart-turn-v3.2-cpu.onnx`, `smart-turn-v3.1-cpu.onnx`, and `smart-turn-v3.0.onnx` (https://huggingface.co/api/models/pipecat-ai/smart-turn-v3, read 2026-11-25). Pipecat's bundled model is `smart-turn-v3.2-cpu.onnx` (`local_smart_turn_v3.py`, https://raw.githubusercontent.com/pipecat-ai/pipecat/main/src/pipecat/audio/turn/smart_turn/local_smart_turn_v3.py, read 2026-11-25).
- **Audio-only.** Yes. The model "works directly with PCM audio samples, rather than text transcriptions" (smart-turn README). Input: 16 kHz mono, up to 8 s, meant to run after a Silero VAD detects silence (smart-turn README; Pipecat docs, read 2026-11-25).
- **Architecture.** Whisper Tiny encoder (~8M params) plus a linear head; ONNX, int8 CPU build (HF card, read 2026-11-25).
- **CPU latency.**
  - v3.0 (Sep 2025 blog, https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms, read 2026-11-25): 12.6 ms on AWS c7a.2xlarge; 15.2 ms on c8g.2xlarge; 59.8 ms on c8g.medium; 94.8 ms on t3.medium. Preprocessing ~3 ms. These are per inference call, not per second of audio.
  - The Pipecat docs say "under 100 ms" on cheap cloud instances (https://docs.pipecat.ai/server/utilities/turn-detection/smart-turn-overview, read 2026-11-25).
  - `[UNVERIFIED]` v3.2 CPU latency: the `smart-turn-v3.2-cpu.md` benchmark file exists on HF but its latency section was not read.
  - `[UNVERIFIED]` MLX / Apple Silicon build: none found in primary sources. CPU ONNX via onnxruntime is the supported path.
- **Standalone use.** The smart-turn README says you can copy `model.py` and `inference.py` from the repo and call `predict_endpoint()` without Pipecat. Dependencies: onnxruntime, numpy (and the Whisper-style log-mel code vendored in `_whisper_features` inside Pipecat).
- **Pipecat requirement.** `LocalSmartTurnAnalyzerV3` needs Pipecat (Python 3.11–3.14; `onnxruntime` has no 3.15 wheels per Pipecat README). Default turn strategy since v0.0.102 (Pipecat Smart Turn docs).

### LiveKit turn detector

- **Two versions, conflicting descriptions.** The HF card (https://huggingface.co/livekit/turn-detector, read 2026-11-25) describes a **text-only** model: it takes STT output, runs a Qwen2.5-0.5B-Instruct distilled classifier, INT8 ONNX, and says it "cannot incorporate prosodic cues." The LiveKit docs (https://docs.livekit.io/agents/logic/turns/turn-detector/, read 2026-11-25) describe a **multimodal** `TurnDetector` with `v1` (full, LiveKit Inference) and `v1-mini` (local CPU) whose local model "uses audio only." The HF text card and the docs disagree; do not assume which artifact `v1-mini` is without checking the package.
- **Deprecation.** LiveKit's docs say the text turn detector is deprecated and slated for removal in Agents SDK 2.0 (https://docs.livekit.io/agents/logic/turns/turn-detector, read 2026-11-25 as the "text turn detector" section).
- **License (blocking).** `MODEL_LICENSE` (https://raw.githubusercontent.com/livekit/agents/main/MODEL_LICENSE, last updated 2024-11-25): "you may use these LiveKit models freely but can only use them together with the LiveKit Agents framework … not to use any LiveKit Models on a standalone basis or with any frameworks other than LiveKit Agents." Permissive in every other respect, but it prohibits use in this controller unless the controller is built on LiveKit Agents.
- **Local CPU latency.** Not published for v1-mini. `[UNVERIFIED]`. LiveKit recommends compute-optimized cloud instances to avoid timeouts.

### Verdict for stage 3

- **Use Pipecat Smart Turn v3.2 (BSD-2, audio-only, 16 kHz ONNX, CPU)** to replace the fixed 2 s / 5 s silence timers for end-of-turn decisions. Pair it with Silero VAD as the gate (Smart Turn runs only at silence).
- **Do not use LiveKit's turn detector** in this stack: its license limits it to LiveKit Agents.

---

## Stage 4: Wake word robustness

### openWakeWord (current)

- **License.** Apache-2.0 (https://github.com/dscripka/openWakeWord, read 2026-11-25).
- **Custom verifier (per-user).** Documented in `docs/custom_verifier_models.md` (read 2026-11-25):
  - Positive: at least 3 clips of the wake phrase per speaker, as close as possible to deployment conditions, including background noise if relevant. Keep it small: "not advised to train on a large number of positive examples or for more than a few speakers."
  - Negative: at least about 10 s of that speaker's speech not containing the wake phrase; optionally about 5 s of typical room background, or prior false activations (the docs call this "one of the most effective ways to reduce false activations").
  - Train: `openwakeword.train_custom_verifier(positive_reference_clips=[...], negative_reference_clips=[...], output_path="model.pkl", model_name="hey_jarvis.onnx")`.
  - Use: `openwakeword.Model(custom_verifier_models={"hey_jarvis": "model.pkl"}, custom_verifier_threshold=0.3)`.
  - The verifier is a logistic regression over the shared openWakeWord features (same doc).
- **Base models synthetic.** The pre-trained models were trained on synthetic TTS speech (`README`, read 2026-11-25; `docs/synthetic_data_generation.md` names WaveGlow and VITS as the TTS sources). Robustness to unfamiliar speakers is therefore a question to measure, not assume.
- **Noise options.** Silero VAD gating via `vad_threshold` is in the README. Speex noise suppression is Linux-only per the README, so it does not apply to macOS.
- **Benchmark claim.** The README says openWakeWord's `alexa` model beats Porcupine on Picovoice's test set, with caveats about test preparation (README "Performance and Evaluation"). Treat as vendor-neutral context, not a guarantee.

### Porcupine (Picovoice)

- **License.** Apache-2.0 SDK (https://github.com/Picovoice/porcupine, read 2026-11-25).
- **Access.** Requires a Picovoice AccessKey from the console (https://picovoice.ai/docs/quick-start/porcupine-python/, read 2026-11-25). Custom keywords are created in the Console or via the training API, which also needs the AccessKey (same page). Not fully offline at setup and licensing time.
- **Pricing.** The Picovoice pricing page (https://picovoice.ai/pricing/, read 2026-11-25) is sales-led with a free trial; no public per-unit price was found.

### Verdict for stage 4

- **Keep openWakeWord** (Apache-2.0, fully local, custom verifier trained from user clips). Add the custom verifier for the enrolled speaker and feed it the false activations from the room (the docs' recommended negatives). Porcupine adds a cloud dependency for no fully-local gain.
- Verify verifier thresholds on the actual room. The verifier does not solve the "other voices" problem by itself. Stage 2 is the mechanism for that.

---

## Stage 5: Background-voice cancellation

### Krisp (commercial, local SDK)

- **Local on-device.** Krisp VIVA is a local SDK. Pipecat's integration docs (https://docs.pipecat.ai/pipecat/features/krisp-viva.md, read 2026-11-25) say it isolates "the user's voice by filtering out background noise and other voices," and that the SDK ships a Python wheel for macOS ARM64 (example: `krisp_audio-1.8.0-cp312-cp312-macosx_12_0_arm64.whl`). Models are `.kef` files; the SDK needs a `KRISP_VIVA_API_KEY` (v1.6.1+).
- **Licensing.** Krisp's licensing page (`developers-docs.krisp.ai/docs/licensing-information`) states: "Krisp SDK is a commercial product. Developers will need to obtain a commercial license from Krisp Technologies, Inc to integrate the SDK into their products." Source read via search excerpt; direct fetch returned HTTP 403 `[UNVERIFIED in full text]`.
- **Krisp BVC specifics.** Krisp's model selection guide says BVC requires audio above 8 kHz and a headset or device on the BVC device list; otherwise use regular NC models (https://sdk-docs.krisp.ai/docs/krisp-audio-sdk-model-selection-guide, search excerpt; direct fetch 403). `[UNVERIFIED in full text]`.
- **Krisp turn model.** Krisp's turn model is proprietary (https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms, read 2026-11-25, comparison table: "Proprietary"). Not needed if Smart Turn is used.

### Open alternatives

- **Pipecat's open filters.** RNNoise (`RNNoiseFilter`) is listed as an audio filter in Pipecat's services list (https://github.com/pipecat-ai/pipecat, read 2026-11-25). RNNoise is noise suppression, not voice separation. Koala and ai-coustics are also listed; both are Picovoice/vendor products (ai-coustics license not checked).
- **No open, verified target-speech extraction** was found in primary sources in this pass. `[UNVERIFIED]` gap.

### Verdict for stage 5

- **Do not adopt Krisp for this** unless the commercial license is acceptable. It is a paid local SDK with a developer key. Its main value is removing other voices, and that problem is better solved by stage 2 (speaker gate on the enrolled user). Speaker gating rejects other voices by identity; BVC only attenuates them.
- Keep RNNoise-class noise suppression optional. The WebRTC NS already in the stack covers noise.

---

## Stage 6: Adopt Pipecat or LiveKit Agents as the whole pipeline?

### Pipecat (BSD-2-Clause framework)

- Framework license BSD-2-Clause (https://github.com/pipecat-ai/pipecat, read 2026-11-25). Python 3.11–3.14 (its README; no 3.15 because onnxruntime lacks wheels).
- Transports include a "Local" transport, and services include Silero VAD, Smart Turn, Krisp VIVA, RNNoise, Koala, and ai-coustics (Pipecat README "Available services", read 2026-11-25).
- `[INFERENCE]` Fit for this loop: Pipecat's turn and VAD pieces are standalone modules, so borrowing Smart Turn works without adopting the framework. Adopting the whole framework would mean replacing the Handy hook, the omp terminal typing path, and the VoiceBox bridge with Pipecat transports and services. That is a rewrite, and the custom parts are the product.

### LiveKit Agents (Apache-2.0 framework; models under a restrictive model license)

- Framework license Apache-2.0 (https://github.com/livekit/agents, read 2026-11-25). Default inference runs on LiveKit Cloud (`inference.STT`, `inference.LLM`, `inference.TurnDetector` in the README and docs).
- Turn detector models are restricted to LiveKit Agents use (see Stage 3). Using LiveKit Agents would also push the local loop into LiveKit's room/session model.
- `[INFERENCE]` Not a fit for a fully local mic-to-terminal loop without a rewrite.

### Verdict for stage 6

- **Borrow models and modules, do not adopt either framework as the whole pipeline.** Take Smart Turn v3.2 (BSD-2) as an ONNX module; take WebRTC APM (already in use) for AEC; take Apple VPIO only if TTS moves into the engine process; keep Handy and the omp bridge as the product's own glue.

---

## Recommended stack

| Stage | Keep / replace | Component | Why | Risk |
|---|---|---|---|---|
| 1. Capture AEC + NS + ducking | Keep WebRTC APM for cross-process TTS reference; replace custom ducking only if TTS moves into the engine process | WebRTC APM via `aec-audio-processing` (already pinned), reverse-stream API; Apple VPIO (`setVoiceProcessingEnabled`, macOS 10.15+) and `voiceProcessingOtherAudioDuckingConfiguration` (macOS 14+) for the in-process case | VPIO's echo reference is the app's own engine output (WWDC23); a separate process's output is "other audio", so VPIO cannot cancel `afplay` output `[INFERENCE]`. WebRTC APM takes an explicit reverse stream, which fits cross-process playback. | `aec-audio-processing` is one maintainer's wrapper (PyPI); VPIO cross-process behavior `[UNVERIFIED]`; measure before removing the correlation guard. |
| 2. Enrolled-user (target speaker) gate | Replace the custom "is this me" heuristics with a speaker-embedding gate | SpeechBrain `spkrec-ecapa-voxceleb` (Apache-2.0); alternative WeSpeaker (Apache-2.0 code) | Apache-2.0 weights; published EER 0.80% on VoxCeleb1-cleaned; runs in Python; no cloud | No published CPU latency `[UNVERIFIED]`; needs ≥1 s segments; threshold must be tuned on this room; PyTorch dependency. |
| 3. End-of-turn | Replace fixed 2 s / 5 s silence timers | Pipecat Smart Turn v3.2 CPU ONNX (`smart-turn-v3.2-cpu.onnx`), gated by Silero VAD | BSD-2; audio-only (prosody, not text); 8 MB int8 CPU; v3.0 measured 12.6 ms per call on c7a.2xlarge (Sep 2025 blog) | v3.2 latency not read `[UNVERIFIED]`; 23 languages with Chinese/Vietnamese/Bengali lower accuracy (v3.2 CPU benchmark); no MLX build found. |
| 3b. LiveKit turn detector | Do not adopt | — | Model license limits use to LiveKit Agents (MODEL_LICENSE); docs and HF card disagree on whether v1-mini is audio or text | Would require rebuilding on LiveKit Agents. |
| 4. Wake word | Keep openWakeWord; add the per-user custom verifier | openWakeWord (Apache-2.0) with `train_custom_verifier`, threshold ~0.3 | Fully local; verifier trains from ~3 positive and ~10 s negative clips; negatives can include real false activations | Base models synthetic-only; verifier is not speaker verification; verify on this room. |
| 4b. Porcupine | Do not adopt | — | Needs a Picovoice AccessKey from the console, and custom keywords go through the Console | Cloud dependency for keyword training and licensing. |
| 5. Background-voice cancellation | Do not adopt Krisp unless licensing is acceptable; use stage 2 instead | Krisp VIVA (commercial, local SDK, macOS ARM64 wheel, developer API key); no open target-speech separator verified | Speaker gating rejects other voices by identity, which is the actual failure mode | Krisp commercial license `[verified via excerpt; full page 403]`; no open BVC alternative verified. |
| 6. Whole-pipeline framework | Do not adopt Pipecat or LiveKit Agents as the pipeline | Borrow Pipecat Smart Turn (BSD-2) as a module; Pipecat's services are optional | Handy hook, omp terminal typing, and VoiceBox bridge are the product's glue; both frameworks would be rewrites | Pipecat's Smart Turn module import path depends on the Pipecat package version; vendor the ONNX + `inference.py` pair if needed. |

### Immediate next measurements (not run in this pass; the research did not execute anything)

1. ECAPA-TDNN and WeSpeaker per-1 s CPU latency and enrolled-vs-other EER on this room (`[UNVERIFIED]` for both).
2. Smart Turn v3.2 CPU latency from `benchmarks/smart-turn-v3.2-cpu.md` on the HF repo (latency section not read).
3. Whether VPIO cancels another process's output on this macOS version (Apple forum 733733 unreadable; test directly).
4. Confirm the artifact behind LiveKit `v1-mini` (audio or text) from the installed package before any decision that depends on it; moot if the license blocks use.
