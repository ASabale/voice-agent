# Target speaker extraction, personalized VAD, and system-audio AEC for omp-voice-controller

Read date for every source below: 2026-12-04. Repo state read from `/Users/akshay/Development/voice-agent` (`bin/omp-voice-controller`, 6,274 lines). No code, installs, or live-device tests were run for this report; every performance number is either a published figure (labelled with its source) or `[UNVERIFIED]`.

Conventions match `docs/research/voice-stack-components.md`: `[UNVERIFIED]` = not confirmed against a primary source in this pass; `[INFERENCE]` = reasoning from verified facts; "self-reported" = numbers the authors published, not reproduced here.

This file replaces the earlier draft at this path. Several of that draft's claims failed verification; section 2 lists them.

Scope note: the assignment named a background agent. No spawn tool was available in this session, so the research was done inline and the file was written directly.

---

## 1. Summary

- **Target-speaker extraction (TSE) is worth one measured prototype, not a rewrite.** The best-documented open candidate is VoxLock (Apache-2.0, 27.3M parameters, streaming ONNX, arXiv 2610.40727). Its benchmark numbers are self-reported. Nothing here is measured on Apple Silicon or in this room.
- **Two draft candidates are wrong as described, and REAL-TSE is not a drop-in runtime.** The `livekit-plugins-speakerbeamss` PyPI URL returns 404. The real OpenSpeakerBeam-SS repo is an MIT reimplementation that reports a test SI-SNR loss of -5.8925, lists no ONNX artifact, and says its own quality is unvalidated. The `open-voicefilter-lite` package exists, but the source repo its README links returns 404, and the README contains no evaluation.
- **Not drop-in:** WeSep v0.1 (its README lists pretrained models, CLI, ONNX, and wheel as "coming soon") and REAL-TSE (PyTorch inference script with checkpoints on Google Drive; no ONNX or wheel). **No release found:** pDeepFilterNet2 (paper plus audio-samples page), TEA-PSE (paper only), and VoiceFilter-Lite (paper only in what I checked).
- **The biggest gap is the echo reference.** The controller only cancels audio it renders itself, reconstructed from the WAV files it plays. Other system audio (YouTube, Zoom, browser media) is not in the reference. VoiceBox replies are a clone of Akshay's voice (repo comment at `bin/omp-voice-controller` lines 314-317), so any speaker-based gate or TSE will pass the reply unless the echo is cancelled first.
- **Two decision paths skip the speaker gate entirely.** The strong openWakeWord path (score >= 0.50, line 5093-5099) and Handy's dictation transcripts (lines 5279-5294) are never speaker-checked. Handy captures the microphone itself, so background speech reaches it regardless of anything the controller does.
- **macOS:** Core Audio process taps (macOS 14.2+) are the only verified way to get all system output as a sample stream, which makes them the right far-end reference for AEC. VPIO cancels only the app's own engine output. The app can observe Voice Isolation but cannot set it.
- **Recommended chain:** system-tap reference, then the existing WebRTC AEC, then a VoxLock front-end (shadow mode first), then the existing detectors on the isolated stream, then utterance-level speaker verification, then Handy file-mode or a streaming ASR on isolated PCM. Section 8 has the full ordering.

---

## 2. Verification of the draft's candidates

| Draft claim | Primary-source finding (read 2026-12-04) | Verdict |
|---|---|---|
| VoxLock: `arbazsiddiqui/voxlock`, ONNX, 24 ms algorithmic latency, 0.61 RTF on one x86 core at 80 ms chunks, `vl.stream(sample)` takes a >=3 s sample | Real. [GitHub README](https://github.com/arbazsiddiqui/voxlock): Apache-2.0; 24 ms algorithmic latency; int8 model 74 MB; RTF 0.61 at 80 ms chunks on one thread of a Google Cloud g2-standard-8 Xeon. `vl.stream(sample)` and `stream.push(chunk)` match the README. | Real and mostly accurate, but the draft's headline numbers are the int8 row, not the headline fp32 row (see below). |
| VoxLock: "5.11% WER, 0.12 background words/min" | The README's headline is fp32 4.95% WER and 0.11 leaked words/min on 265 Krisp recordings. 5.11 / 0.12 is the default int8 row. [arXiv 2610.40727](https://arxiv.org/abs/2610.40727) (published 2026-10-29) reports 4.95% WER against 23.21% unprocessed. | Draft mixed rows. Use fp32 4.95 / 0.11 for the headline, int8 5.11 / 0.12 for the shipped model. |
| VoxLock: "~150-250 MB RAM" | Not in the README, paper, or model card. | [UNVERIFIED] |
| VoxLock: "27M params" | Hugging Face: 27,258,122 F32 parameters, Apache-2.0, last modified 2026-11-02 ([HF API](https://huggingface.co/api/models/arbazsiddiqui/voxlock)). | Verified |
| VoxLock AMI figure | HF model card says 10.12% WER on AMI (Parakeet v3, 134 held-out windows). arXiv abstract says 42.95% to 10.63% on 400 AMI windows. These disagree. | Flag. Use the arXiv figure only after reading the paper's methods section. |
| open-voicefilter-lite: "`pip install`, torch-free, 10 ms hop, `set_enrollment(pcm)`, `step(pcm)`" | Real. [PyPI JSON](https://pypi.org/pypi/open-voicefilter-lite/json): v0.2.0, Apache-2.0, Python >= 3.11, depends on onnxruntime, librosa, onnx, soundfile, pyyaml (no torch). Wheel is 15.8 MB with bundled ONNX. The README API (`StreamingVoiceFilter`, `set_enrollment`, `step`, 160-sample hop) matches the draft. | Real. Note: librosa is a heavier dependency than the draft implies. |
| open-voicefilter-lite: "~50-100 MB RAM" | Not stated anywhere. | [UNVERIFIED] |
| open-voicefilter-lite: quality | The README has no benchmark. The "Source / docs" link points to `github.com/linsan/open-voicefilter-lite`, which returns HTTP 404 on read. The PyPI owner account was created 2026-06-02. The package describes itself as a reimplementation of VoiceFilter-Lite. | No quality evidence. Treat as experimental. |
| OpenSpeakerBeam-SS: "`livekit-plugins-speakerbeamss` 0.2.0 on PyPI, bundled INT8 ONNX ~13 MB, Resemblyzer enrollment, 1.0 s window" | PyPI URL returns HTTP 404 on read. The real project is [helloooideeeeea/OpenSpeakerBeam-SS](https://github.com/helloooideeeeea/OpenSpeakerBeam-SS): MIT; self-described as an independent reimplementation; 7.64M parameters; 21.60 GFLOPs per 1 s of 16 kHz input; checkpoint `checkpoints/best_model.pth`; test loss "-5.8925" (SI-SNR loss convention); speaker embeddings from Resemblyzer; README says quality "modest" and lists "Validate output quality" as TODO. No ONNX file or 13 MB artifact appears in the repo tree. | Draft is wrong on package, ONNX, and window. Not viable as shipped. |
| SpeakerBeam-SS (paper) | [arXiv 2407.01857](https://arxiv.org/abs/2407.01857) (2024-07-01): Conv-TasNet with state-space blocks for real-time TSE; the abstract claims a 78% real-time-factor reduction relative to causal Conv-TasNet TSE while matching its performance. No official weights were found. | Paper-level evidence. The MIT reimplementation above is not the authors' release. |
| REAL-TSE / WeSep: "PyTorch (ONNX-exportable), Apache-2.0, 32 ms theoretical, no turnkey wheel" | [REAL-TSE/wesep-real-tse](https://github.com/REAL-TSE/wesep-real-tse): Apache-2.0 inference code; checkpoints only via Google Drive (not on Hugging Face); the README says third-party WeSpeaker ECAPA weights stay under their own licenses. Requires torch 2.7.1 and a pinned WeSpeaker commit. "32 ms" does not appear in the README. | Real toolkit. Latency claim [UNVERIFIED]. Not a drop-in runtime. |
| WeSep (wenet-e2e) | [wenet-e2e/wesep](https://github.com/wenet-e2e/wesep) (Apache-2.0): v0.1 is a research preview. Its status table lists "Local-model CLI inference: Coming soon", "Official pretrained models: Coming soon", "ONNX export: To be updated", "Python wheel: Planned". Pretrained inference lives on the `wesep_2024` branch. | Not deployable from the current branch. |
| pDeepFilterNet2 / pDCCRN: "research papers only" | pDeepFilterNet2 exists as a paper ([arXiv 2404.08022](https://arxiv.org/abs/2404.08022), 2024-04) plus an audio-samples page. No code or weights found. pDCCRN was not searched. | Paper-only for pDeepFilterNet2 in this pass. pDCCRN [UNVERIFIED]. |
| Draft: pDeepFilterNet2 / pDCCRN have no pretrained ONNX in sherpa-onnx or PyPI | sherpa-onnx's enhancement docs list `gtcrn_simple`, DPDFNet (8/16/48 kHz), and (per its README) VoxLock, but not pDeepFilterNet. PyPI was not searched for pDeepFilterNet. | [UNVERIFIED] for pDeepFilterNet and pDCCRN. |

Draft claims that cannot be verified are marked `[UNVERIFIED]` above. The draft's "Immediate next steps" (benchmark VoxLock then open-voicefilter-lite on the saved clips) is still the right first action, as section 9 describes.

---

## 3. Baseline audit of `bin/omp-voice-controller`

All line numbers are in `/Users/akshay/Development/voice-agent/bin/omp-voice-controller`.

| Stage | What the code does | Verified at |
|---|---|---|
| Mic capture | `sounddevice.InputStream` on the default input, 16 kHz mono, 1280-sample (80 ms) frames. Not VPIO, not a Voice Isolation request. | `sd.InputStream` ~5442; backend name ~5411; frame size in `speech_only` 444 |
| Echo canceller | WebRTC APM via `aec_audio_processing.AudioProcessor`, with NS, AGC, and VAD disabled. Far-end reference set with `set_reverse_stream_format`; delay via `set_stream_delay`. Pinned `aec-audio-processing==1.0.0`. | `make_echo_canceller` 969-986; `requirements-aec.txt` |
| Reference source | The controller reconstructs the far-end block from the WAV it plays, using a wall-clock render cursor and a settled lag estimate. It does not read the output device. Other system audio is not in the reference. | `render_block_at` 989-1003; `cancel_playback_echo` 1263-1336 |
| Guard | `echo_over_cancels` keeps the raw block when the filter removes more than 75% of energy and the mic block does not correlate with the reference. `AEC_CORRELATION_GUARD = 0.55`. Sample-resolution FFT correlation, lag window 4800 samples (300 ms). | `echo_over_cancels` 1239-1260; constants 240, 1134 |
| Wake, strong band | openWakeWord `hey_jarvis` scored on the echo-cancelled frame. Score >= 0.50 enters DICTATING with no speaker check. | 5089-5099 (`WAKE_SCORE_THRESHOLD = 0.50`, line 98) |
| Wake, weak band | Scores between the live `--wake-threshold` and 0.50 need >= 3 Silero speech frames in the last 25, and `SpeakerGate` must accept. | 5096-5097; `weak_wake_is_user` 4337-4349; constants 104-105 |
| Live wake threshold | The LaunchAgent at `~/Library/LaunchAgents/com.akshay.omp-voice-controller.plist` passes `--wake-threshold 0.35`. The argparse default is 0.50. `docs/architecture` and `docs/ops/controller-supervision.md` still say 0.5, which is stale. | `~/Library/LaunchAgents/...plist` lines 13-14; argparse default 6217 |
| VAD | `openwakeword.vad.VAD` (Silero) at 0.40 for `speech_only`; the frame gate also needs an RMS floor. | `speech_only` 435-446; `handle_captured_frame` 5703 |
| Speaker gate | SpeechBrain ECAPA-TDNN `speechbrain/spkrec-ecapa-voxceleb` on CPU, cosine >= 0.40 to a 30 s enrollment mean, segments >= 1 s after `speech_only`. The raw 30 s enrollment take is kept beside the vector at `~/.local/share/omp-voice/speaker.wav`. | Config 309-322; embedder 345-357; class 360-408; enrollment save 461 |
| Speaker gate call sites | Exactly four: weak wake (4345), idle Whisper verifier clip (5129), fast-command tail (5255), local-fallback transcript (5299). None on the strong wake path, the barge-in path (`apply_whisper`, `release_barge_clip`), or Handy's transcript path. | grep for `speaker_admits(` |
| Dictation | Handy captures the mic itself. The controller sends `handy --toggle-transcription` (2444) and `handy --cancel` (2465), then reads the new row from Handy's `history.db` (5277) and forwards its text (5289) without a speaker check. | 2444, 2465, 5272-5294 |
| File-mode alternative | `transcribe_handy_file` writes captured frames to a WAV and runs `handy --transcribe-file <wav> --json`. Off by default; enabled by `OMP_VOICE_HANDY=transcribe-file`. The flag is not in Handy's README (only a 0.10.0 release-note image), so it is [UNVERIFIED] against the installed binary. | 2480-2513 |
| End of turn | Smart Turn v3.2 ONNX (`models/smart-turn-v3.2-cpu.onnx`) scores the last 8 s at each pause flush. | `smart_turn_probability` 144-155; flush 5243 |
| Barge-in / verifier ASR | faster-whisper `tiny.en`, int8, CPU. | `WhisperModel("tiny.en", ...)` 5761, 5824 |
| Handy binary path | Controller uses `/Applications/Handy.app/Contents/MacOS/handy` (lowercase). Handy's README documents `Handy` (capital H). macOS APFS is case-insensitive by default, so this probably works [INFERENCE]. | `HANDY_BIN` line 86; Handy README |
| Voice Isolation | Not used. | none |
| Process tap / ScreenCaptureKit | Not used. | none |
| Plan of record | `docs/issues/11-replace-hand-built-stages.md` already plans 11a (ECAPA gate on barge, dictation take, wake confirmation), 11b (openWakeWord custom verifier), 11c (Smart Turn), and 11d (VPIO, deferred until TTS moves into the engine process). TSE and the system-tap reference are not in that plan. |

Two consequences drive most of the recommendations:

1. **The reference signal is the wrong one for system audio.** Anything played by another process that the controller does not render is invisible to the canceller. This is the source of the "YouTube gets through" problem in the repo's notes.
2. **Speaker identity is only checked on a subset of paths.** The strong wake path and Handy's dictation transcript are the two paths that reach the user-visible actions most directly, and neither is gated.

---

## 4. Candidate evaluations

Latency, RTF, CPU, and RAM figures are the authors' published numbers unless marked otherwise. Hardware is stated where the source gives it.

### 4.1 Target-speaker / personalized speech extraction (waveform output)

| Candidate | Source | License | Weights and size | Runtime | Streaming latency and cost | Enrollment | Known artifacts and risks |
|---|---|---|---|---|---|---|---|
| **VoxLock** | [GitHub](https://github.com/arbazsiddiqui/voxlock), [PyPI `voxlock` 1.3.1](https://pypi.org/pypi/voxlock/json), [HF](https://huggingface.co/arbazsiddiqui/voxlock), [arXiv 2610.40727](https://arxiv.org/abs/2610.40727) | Apache-2.0 (code and model card) | int8 74 MB, fp16 47 MB, fp32 94 MB (README). ONNX under `onnx/v2/`. PyTorch `model.safetensors` also published. | ONNX Runtime (pip deps: numpy, onnxruntime >= 1.17, huggingface_hub, soundfile, soxr). Also in sherpa-onnx 2.0.1+ (C++ and Python). | 24 ms algorithmic latency plus chunk size. Self-reported: int8 at 20/40/80 ms chunks uses 110/77/61% of one Xeon core (RTF 1.10/0.77/0.61) on Google Cloud g2-standard-8. README reports 124 ms (LiveKit filter) and 184 ms (Pipecat filter) delay at 16 kHz. Not measured on Apple Silicon. | `vl.stream(sample)` with >= 3 s of the target speaker; `isolate()` takes the first 15 s by default. The repo's existing 30 s `speaker.wav` can supply it. | Self-reported 4.95% WER on Krisp (265 recordings, fp32). Single-author. HF `verified: false` on both metrics. Card lists WeSpeaker ECAPA-TDNN512 as base model; README says fine-tuned from REAL-TSE; both have upstream licenses. AMI figures disagree (section 2). Not tested on wake words, whispers, or TTS clones. |
| **open-voicefilter-lite** | [PyPI](https://pypi.org/project/open-voicefilter-lite/), [JSON](https://pypi.org/pypi/open-voicefilter-lite/json), [Google VoiceFilter-Lite paper](https://arxiv.org/abs/2009.04323) | Apache-2.0 (PyPI metadata) | Bundled `voicefilter_lite.onnx` and `embedder.int8.onnx`; wheel 15.8 MB | ONNX Runtime; no torch | 10 ms hop (160 samples at 16 kHz), per README. No latency or RAM number published. | `set_enrollment(float32 PCM)`; `set_enrollment(None)` bypasses. | Third-party reimplementation of Google's VoiceFilter-Lite. Source repo link returns 404. No benchmark. Heavy dep set (librosa, onnx). |
| **OpenSpeakerBeam-SS** (MIT reimplementation) | [GitHub](https://github.com/helloooideeeeea/OpenSpeakerBeam-SS) | MIT | `best_model.pth` (not in repo tree); test data on HF | PyTorch (ONNX inference claimed, not in tree) | 21.60 GFLOPs per 1 s input, 7.64M parameters (README). "Expected to run in real time on modern CPUs." Not measured. | Resemblyzer d-vector from reference WAV | Test SI-SNR loss -5.89; quality "modest"; TODO list includes "Validate output quality". Not viable without serious work. |
| **REAL-TSE / WeSep baseline (causal BSRNN)** | [GitHub](https://github.com/REAL-TSE/wesep-real-tse), [WeSep](https://github.com/wenet-e2e/wesep) | Apache-2.0 code; checkpoints via Google Drive; third-party WeSpeaker weights under their own licenses | Not on HF; sizes not stated in fetched README | PyTorch 2.7.1 | Not stated in README. | WeSpeaker ECAPA-TDNN speaker embedding | VoxLock was fine-tuned from this baseline (its README). No export path in the repo. |
| **ClearerVoice-Studio TSE** | [GitHub](https://github.com/modelscope/ClearerVoice-Studio), [model table](https://raw.githubusercontent.com/modelscope/ClearerVoice-Studio/main/clearvoice/README.md) | Apache-2.0 | Only the audio-visual TSE checkpoint (`AV_MossFormer2_TSE_16K`) is published for inference. Audio-only TSE is in the training recipes only. | PyTorch | Not stated | Audio-visual: needs face or lip video | Not usable on laptop audio alone. |
| **SpEx+ / TF-GridNet / SpeakerBeam recipes** | [WeSep recipes](https://github.com/wenet-e2e/wesep) | Apache-2.0 | None released for inference in WeSep v0.1 | PyTorch | — | — | Training recipes only. |
| **VoiceFilter-Lite** | [arXiv 2009.04323](https://arxiv.org/abs/2009.04323), [Google blog](https://research.google/blog/improving-on-device-speech-recognition-with-voicefilter-lite/) | Not stated | No release found; paper says 2.2 MB quantized TFLite | TFLite (paper) | Paper says real time on device; no numbers in abstract | d-vector of target | Paper-only in what was checked. Google's blog reports a 25.1% WER improvement on overlapping speech. |
| **pDeepFilterNet2** | [arXiv 2404.08022](https://arxiv.org/abs/2404.08022), [samples](https://pdeepfilternet2.github.io/) | Not stated | No code or weights found | — | Paper: real-time, low-complexity | [UNVERIFIED] | Paper-only in this pass. |
| **TEA-PSE 2.0/3.0** | IEEE ICASSP 2022 DNS system paper; [arXiv 2303.07704](https://arxiv.org/abs/2303.07704) (TEA-PSE 3.0) | Not stated | No code found; guessed GitHub URL returns 404 | — | Paper | [UNVERIFIED] | Paper-only in this pass. |
| **SpeakerBeam-SS (paper)** | [arXiv 2407.01857](https://arxiv.org/abs/2407.01857) | Not stated | None released that was found | — | Abstract claims 78% RTF reduction vs causal Conv-TasNet TSE | Reference speech | Paper-level evidence only. |

Take-away: VoxLock is the only candidate with a release that is (a) Apache-2.0, (b) pip-installable on macOS with a standard ONNX runtime, (c) streaming with a published enrollment API, and (d) evaluated on a public benchmark with numbers the authors released. Its evidence still comes from the authors. It has not been evaluated on keyword or whisper audio.

### 4.2 Denoisers (no speaker identity; useful as optional preprocessing)

| Candidate | Source | License | Size and cost | Streaming | Notes |
|---|---|---|---|---|---|
| **GTCRN** | [GitHub](https://github.com/Xiaobin-Rong/gtcrn) (ICASSP 2024), sherpa-onnx `gtcrn_simple` | MIT | 48.2K parameters, 33.0 MMACs/s (repo). Streaming RTF 0.07 on an i5-12400 (repo). | Yes (`stream/` folder, ONNX included) | Lowest cost of any option here. Denoises only; cannot pick out a speaker. |
| **DPDFNet** | [GitHub](https://github.com/ceva-ip/DPDFNet), [arXiv 2512.16420](https://arxiv.org/abs/2512.16420), [sherpa docs](https://k2-fsa.github.io/sherpa/onnx/speech-enhancement/dpdfnet.html) | Apache-2.0 | 2.31-3.63M params depending on variant; 16 kHz `dpdfnet2`: 1.35 GMACs/s. ONNX and TFLite on HF (`Ceva-IP/DPDFNet`). | Yes; `StreamEnhancer` API; first output after ~20 ms, then 10 ms blocks (README) | Causal. Paper reports real-time on Ceva NPN32 NPU. CPU timings on Apple Silicon not published. |
| **DeepFilterNet (2/3)** | [GitHub](https://github.com/Rikorose/DeepFilterNet) | Dual MIT or Apache-2.0 (LICENSE-MIT/LICENSE-APACHE; GitHub API shows "Other") | Pretrained models in repo; `deep-filter` binary takes 48 kHz WAV only | Real-time supported; Python and Rust paths | Denoiser only. MLX port listed in mlx-audio. |
| **MossFormer2 SE (48 kHz)** | [HF alibabasglab/MossFormer2_SE_48K](https://huggingface.co/api/models/alibabasglab/MossFormer2_SE_48K) (Apache-2.0, ~221 MB storage), [MLX port](https://github.com/Blaizzy/mlx-audio) | Apache-2.0 | ~221 MB | Not verified as causal | Offline-style denoiser. Not a streaming candidate without verification. |

### 4.3 Speaker verification, embedding, and diarization

| Candidate | Source | License | Weights and size | Runtime | Latency / cost (source) | EER or quality (source) | Use here |
|---|---|---|---|---|---|---|---|
| **ECAPA-TDNN (current)** | [HF speechbrain/spkrec-ecapa-voxceleb](https://huggingface.co/api/models/speechbrain/spkrec-ecapa-voxceleb) | Apache-2.0 | ~178 MB storage | PyTorch (SpeechBrain) | diart's table: 41 ms CPU / 14 ms GPU per call, hardware unstated | 20.8M params (3D-Speaker table) | Already in use |
| **CAM++ (3D-Speaker)** | [GitHub modelscope/3D-Speaker](https://github.com/modelscope/3D-Speaker) (Apache-2.0; ONNX runtime folder per README) | Apache-2.0 code; model weights on ModelScope with their own terms [UNVERIFIED] | 7.2M params (repo table) | ONNX Runtime (per repo) | Not published for CPU | VoxCeleb1-O EER 0.65%, vs ECAPA 0.86% (3D-Speaker table, self-reported) | **Candidate to replace torch-ECAPA**: about 1/3 the parameters, runs under ONNX Runtime. Verify on this room first. |
| **WeSpeaker** | [GitHub wenet-e2e/wespeaker](https://github.com/wenet-e2e/wespeaker) | Apache-2.0 code; each pretrained model has its own license (docs/pretrained.md, not read) | Varies | PyTorch; C++ runtime per repo | Not published in README | Recipes report EER; not compared here | Alternative embedding family. |
| **sherpa-onnx speaker models** | [sherpa-onnx speaker ID docs](https://k2-fsa.github.io/sherpa/onnx/speaker-identification/index.html), [release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) | Apache-2.0 runtime; "Each model has its own license" (release text) | Asset list not read in this pass | ONNX Runtime; macOS arm64 supported (sherpa README) | — | — | Single-runtime option if the stack moves to sherpa-onnx. |
| **Sortformer v2.1 (NVIDIA)** | [HF nvidia/diar_streaming_sortformer_4spk-v2.1](https://huggingface.co/api/models/nvidia/diar_streaming_sortformer_4spk-v2.1); MLX port in mlx-audio | `license:other` (NVIDIA open model terms; full text not read) | Not read | NeMo; MLX port | 1.04 s input buffer (model index) | DER values in model index are self-reported (`verified: false`) | Who-spoke-when labelling. Not a wake gate. |
| **diart (pyannote pipeline)** | [GitHub juanmc2005/diart](https://github.com/juanmc2005/diart) | MIT | Depends on gated pyannote models | PyTorch; ONNX embedding variants listed | README table: segmentation 11-12 ms CPU; embedding 26-41 ms CPU (hardware unstated). Install needs ffmpeg < 4.4 and portaudio 19.6 (README). | — | Streaming diarization at 0.5-5 s granularity. Too coarse for wake gating. |
| **pyannote/segmentation-3.0** | [HF](https://huggingface.co/api/models/pyannote/segmentation-3.0) | MIT, `gated: auto` (accept conditions first) | ~5.9 MB storage | PyTorch | — | — | Gate friction only. |
| **Personal VAD (Google)** | [arXiv 1908.04284](https://arxiv.org/abs/1908.04284) (revised through v7, 2026-10-19), [Personal VAD 2.0 arXiv 2204.03793](https://arxiv.org/abs/2204.03793) | Not stated | No public weights found | Not stated | Paper: 130K-parameter frame-level model, three classes (non-speech / target / non-target) | Paper: outperforms separate VAD + speaker-verification baseline | Ideal shape (frame-level gate, no audio distortion) but **no release found**. Would have to be trained. |
| **TS-VAD** | [arXiv 2005.07272](https://arxiv.org/abs/2005.07272) | Not stated | No release checked | — | Needs i-vectors from a clustering diarizer; offline | >30% DER abs. improvement over x-vector baseline on CHiME-6 (abstract) | Diarization pipeline component, not a streaming gate. |

### 4.4 Streaming ASR and VAD (for the dictation path)

| Candidate | Source | License | Weights and size | Runtime | Streaming? | Notes |
|---|---|---|---|---|---|---|
| **Handy (current dictation)** | [GitHub cjpais/Handy](https://github.com/cjpais/Handy) | MIT | Models chosen in the app (Parakeet V3, Whisper family) | Rust/Tauri app | Handy chunks by its own VAD (Silero) | Documented CLI: `--toggle-transcription`, `--toggle-post-process`, `--cancel`, `--start-hidden`, `--no-tray`. `--transcribe-file` is in a release-note image only [UNVERIFIED]. |
| **Nemotron Speech Streaming 0.6B (EN)** | [HF nvidia/nemotron-speech-streaming-en-0.6b](https://huggingface.co/api/models/nvidia/nemotron-speech-streaming-en-0.6b) | `nvidia-open-model-license` (review before use) | ~0.6B; `gguf` and `safetensors` tags | NeMo / PyTorch; mlx-audio lists this NVIDIA checkpoint in its STT table with a README (its MLX conversion path not verified here) | Yes: cache-aware FastConformer-RNNT, 80/160/560/1120 ms modes (mlx-audio README) | Card WER values are self-reported (`verified: false`), e.g. 2.32% LibriSpeech test-clean. |
| **parakeet-mlx** | [GitHub senstella/parakeet-mlx](https://github.com/senstella/parakeet-mlx) | Apache-2.0 | `mlx-community/parakeet-tdt-0.6b-v3` default | MLX | README documents file and chunked transcription (default 120 s chunks, 15 s overlap). No streaming API documented. | Good as file ASR; not a streaming candidate from the README [INFERENCE]. |
| **Silero VAD** | [GitHub snakers4/silero-vad](https://github.com/snakers4/silero-vad) | GitHub API: MIT. The README badge alt text says "CC BY-NC 4.0" while the badge image says MIT. | JIT ~2 MB (README) | PyTorch or ONNX | Yes; README claims < 1 ms per 30 ms chunk on one CPU thread (self-reported). | Check the LICENSE file before any redistribution. Also bundled in faster-whisper (`silero_vad_v6.onnx`). |
| **faster-whisper** | [GitHub SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper) | MIT | CTranslate2 weights | CTranslate2 | Batch; used here for short clips | Already in use. |
| **BlackHole** (virtual loopback) | [GitHub ExistentialAudio/BlackHole](https://github.com/ExistentialAudio/BlackHole) | "Other" on GitHub; README: "A license is required for all non-GPLv3 projects" | Driver install (2/16/64 ch) | HAL driver | Zero added driver latency (README claim) | Adds a licensed driver and a second routing layer. Not recommended below. |

---

## 5. Full waveform TSE vs frame-level personalized VAD vs hybrid

| Approach | What it outputs | Strengths | Weaknesses for this stack | Verified status |
|---|---|---|---|---|
| **Waveform TSE** (VoxLock, open-voicefilter-lite) | Cleaned audio containing only the enrolled voice | One stage can feed openWakeWord, Silero, Smart Turn, Whisper, and Handy; removes overlapping voices, not just gates them | Distorts consonants, which can hurt wake phrases and Whisper; over-suppression is the main failure mode in the VoiceFilter-Lite paper; adds 24 ms plus chunk latency; compute; a TTS clone of the user passes unless AEC runs first | VoxLock, open-voicefilter-lite verified as releases; distortion effects not measured by anyone in the sources |
| **Frame-level pVAD** (Personal VAD 1/2) | Per-frame probabilities for {non-speech, target, non-target} | Does not alter audio, so wake and ASR see the original; tiny model (130K params in the paper) | No public weights; must be trained on the user's and others' data; the paper's gains are measured on on-device ASR, not wake words | Paper-only |
| **Utterance-level verification** (ECAPA now; CAM++ candidate) | Accept/reject for a whole segment | Cheap per call; the current SpeakerGate already works (repo comments: user min 0.49 / median 0.64, other voice max 0.07, measured 2026-11-25) | Needs >= 1 s of speech; cannot help with overlap; cannot filter the wake-phrase onset | Verified in code |
| **Hybrid cascade** (recommended) | AEC, then optional denoiser, then TSE, then detectors on the isolated stream, then utterance-level verification for actions | Each stage covers the failure of the last; TSE handles overlap, verification handles identity, AEC handles the reply | More stages to tune; latency adds up; the TSE stage must run after AEC because a nonlinear mask before AEC breaks the linear echo path (the ordering note in this report's earlier draft; [INFERENCE]) | [INFERENCE] |

Recommendation for the controller: use the hybrid. Keep utterance verification for actions, because that is where identity matters, and add a TSE front-end for the detectors. Do not rely on the TSE alone to decide identity.

---

## 6. macOS native approaches

| Option | What it can do | Limits (verified) | Fit |
|---|---|---|---|
| **VPIO** (`AVAudioIONode.setVoiceProcessingEnabled`, macOS 10.15+) | Built-in AEC, NS, AGC on the input node. Its echo reference is the app's own engine output. | WWDC23 (carried from `docs/research/voice-stack-components.md`, read 2026-11-25): reference is the app's voice stream; other audio is "other audio". Repo's `testing/AEC-DECISION.md` already records that `afplay` is not covered. Apple forum 733733 unreadable. | Only if TTS moves into the same AVAudioEngine process, as `docs/issues/11-...` (11d) says. |
| **Voice Isolation mic mode** (`AVCaptureDevice.MicrophoneMode.voiceIsolation`, macOS 12.0+) | System-level mic processing | `preferredMicrophoneMode` is the mode the user selects in Control Center and is read-only for the app ([Apple doc](https://developer.apple.com/documentation/avfoundation/avcapturedevice/preferredmicrophonemode.md)). `activeMicrophoneMode` may differ from the preferred mode if the audio route does not support it ([Apple doc](https://developer.apple.com/documentation/avfoundation/avcapturedevice/activemicrophonemode.md)). | The app cannot enforce it. Useful as a user setting; not a pipeline stage. |
| **Core Audio process tap** (`CATapDescription`, `AudioHardwareCreateProcessTap`; macOS 14.2+) | Captures the mixed output of selected processes, or of all processes except excluded ones. Can be added to an aggregate device as an input source. | Apple sample requires macOS 14.2+ and `NSAudioCaptureUsageDescription`; the first start prompts the user for system-audio permission ([Apple sample](https://developer.apple.com/documentation/CoreAudio/capturing-system-audio-with-core-audio-taps.md)). `CATapDescription` has `init(monoGlobalTapButExcludeProcesses:)` and `muteBehavior` ([class doc](https://developer.apple.com/documentation/coreaudio/catapdescription.md)). | **Best fit for the far-end reference.** See below. |
| **ScreenCaptureKit audio** (`SCStreamConfiguration.capturesAudio`, macOS 13.0+) | Captures app audio alongside screen content | Off by default; macOS 13.0+ per the [Apple doc](https://developer.apple.com/documentation/screencapturekit/scstreamconfiguration/capturesaudio). Screen-recording permission and frame-level overhead are [UNVERIFIED] for this use. | Fallback for macOS 13 to 14.1. Heavier than taps. |
| **BlackHole** | Virtual loopback device | Licensed; extra routing | Not recommended (section 4.4). |

### 6.1 Core Audio taps as the AEC reference

The verified facts: a tap is created from a `CATapDescription` with `AudioHardwareCreateProcessTap`; it gets a UID via `kAudioTapPropertyUID`; and it can be appended to an aggregate device's tap list with `kAudioAggregateDevicePropertyTapList` ([Apple sample](https://developer.apple.com/documentation/CoreAudio/capturing-system-audio-with-core-audio-taps.md)).

What follows is [INFERENCE] and must be tested:

1. Build one aggregate device containing the built-in mic and the tap. Both then share a clock, so mic frames and reference frames arrive aligned without the wall-clock reconstruction the controller uses now (`render_block_at`, `settled_echo_lag`). The AEC's required delay estimate then becomes small and stable.
2. Use `monoGlobalTapButExcludeProcesses` with the controller's own process excluded, so the controller's output is not fed back twice. Getting the process object ID is [UNVERIFIED] for the exclusion.
3. Confirm the tap's `muteBehavior` default (the user must still hear audio) [UNVERIFIED].
4. Confirm whether the tap samples are before or after system volume. If after, the reference gain tracks volume. If before, the gain must be matched [UNVERIFIED].
5. Python access: the controller already calls CoreAudio through `ctypes` (line 493). A small Swift helper that writes PCM to a pipe is the boring path. Permission prompts attach to that helper's bundle, not to the Python process.

What this removes: YouTube, Zoom, and browser audio enter the reference, so the AEC removes them before any detector sees them. The VoiceBox clone is also covered because VoiceBox plays through the system output.

What it does not remove: non-linear distortion and any gain change the tap does not capture. The downstream TSE then handles the remainder.

---

## 7. Dictation isolation and addressed speech

### 7.1 Options for dictation

| Option | Path | Speaker isolation | Latency and cost | Risk | Verdict |
|---|---|---|---|---|---|
| A. Status quo | Handy captures the mic; controller forwards Handy's row | None. Handy transcribes background speech, which the repo notes confirm. | Lowest | Background voices become prompts | Replace |
| B. Handy file-mode with isolated PCM | Controller captures frames, runs TSE, writes WAV, calls `handy --transcribe-file --json` | Full, because Handy sees only the isolated WAV | One file write and one process spawn per chunk [INFERENCE]; batch decode each time | `--transcribe-file` not confirmed in Handy README (only a release note); verify with the installed binary's `--help` | **First step.** Code already exists behind `OMP_VOICE_HANDY=transcribe-file`. |
| C. Local streaming ASR on isolated PCM | Controller feeds isolated 80 ms chunks to Nemotron Speech Streaming 0.6B (MLX via mlx-audio) | Full | Cache-aware RNNT; latency mode choice 80-1120 ms (mlx-audio README). Not measured. | NVIDIA open-model license; English only; new runtime | Second step. |
| D. Virtual mic into Handy | Controller writes isolated PCM to BlackHole; Handy listens to BlackHole | Full | Adds driver buffer | BlackHole license; double routing; Handy's device setting must be changed | Not recommended. |
| E. parakeet-mlx on chunks | Controller sends isolated chunks to parakeet-mlx | Full | README documents chunked file transcription, not streaming | No streaming API documented | Use only for batch re-transcription, not live dictation. |

### 7.2 Addressed-speech (device-directed) detection

What the verified literature shows:

- [arXiv 2111.10639](https://arxiv.org/abs/2111.10639) (Cornell et al., 2021): implicit echo cancellation for device-directed detection; the abstract reports a 56% reduction in false-reject rate for device-directed detection during device playback. Relevant to the controller because it combines echo handling with the directedness decision.
- [arXiv 2508.02801](https://arxiv.org/abs/2508.02801) (2025): adaptive distillation for device-directed speech detection; the abstract reports +26% (keyword) and +19% (follow-up) EER improvement over the student without distillation. Teacher is a large pre-trained ASR encoder with frozen adapters. Model size and latency not stated in the abstract.
- [arXiv 2604.08412](https://arxiv.org/abs/2604.08412) (2026-04-09), "Selective Attention System": F1 0.86 audio-only and 0.95 with video, on a proprietary 60-hour multi-speaker set, with "<150 ms latency, <20 MB footprint" on ARM Cortex-A. The dataset is proprietary and the paper says the evaluation is internal, so these figures are [UNVERIFIED] for our purposes.

What the controller already does:

- A send phrase only submits if a wake fired within `WAKE_SEND_WINDOW_SECONDS = 30.0` (lines 305-307), and the wake session dismisses after 45 s (`DISMISS_WAKE_SECONDS`, line 121). That is a wake-gated follow-up window, which is the simplest form of addressed-speech detection.

Recommendation: keep the follow-up window as the primary addressed-speech mechanism. Treat a learned device-directed model as a later option once the isolated stream exists. Do not add an LLM-based directedness classifier to the hot path without a latency budget.

---

## 8. Recommended signal chain

Ordering, with the reason for each stage:

1. **Capture.** Built-in mic. Once the aggregate device exists (section 6.1), capture the mic and the system tap together.
2. **Far-end reference from the system tap** (new). Reason: the reference must include every output source, including the VoiceBox clone. Without this, the TSE and speaker gate pass echo.
3. **WebRTC AEC** (existing `aec-audio-processing` 1.0.0, NS/AGC/VAD off). Reason: TSE must not see the linear echo; [INFERENCE] a nonlinear mask before AEC breaks cancellation.
4. **Optional denoiser.** GTCRN (MIT, 48.2K parameters) or DPDFNet (Apache-2.0, causal). Reason: reduces stationary noise cheaply. Adopt only if wake recall does not drop. Not a speaker tool.
5. **Target-speaker front-end.** VoxLock int8 with the existing 30 s enrollment WAV (or a 3-15 s excerpt). Output: isolated stream S_t, plus the raw stream R_t kept for barge-in fallback.
6. **Detectors on S_t.** openWakeWord `hey_jarvis` (keep the raw-frame scoring on R_t as a fallback for barge-in), Silero VAD, Smart Turn at pause flush. Reason: these see only the user.
7. **Utterance-level verification.** ECAPA now (existing), CAM++ ONNX as a candidate replacement. Apply to commands, the weak wake band, and the strong wake path if the policy changes (section 10, decision 1). Reason: TSE is not identity verification.
8. **Barge-in** on S_t via faster-whisper `tiny.en` (existing), with RMS gate retained.
9. **ASR.** Handy file-mode on S_t (step B), then streaming ASR on S_t (step C) if latency allows.

Latency budget [INFERENCE]: the TSE stage adds about 24 ms plus chunk (80 ms), roughly 104 ms, before detectors. Wake latency is the most sensitive. Measure on the M5 Pro before accepting.

---

## 9. Ranked shortlist

### 9.1 VoxLock as the target-speaker front-end (rank 1)

- **Why:** Apache-2.0, pip-installable, streaming, enrollment API that matches the repo's 30 s WAV, and the best-documented open candidate.
- **Install (not executed):**
  ```
  python3.12 -m venv /tmp/voxlock-trial && /tmp/voxlock-trial/bin/pip install voxlock
  /tmp/voxlock-trial/bin/voxlock download
  ```
- **Smoke test (not executed):**
  ```python
  import numpy as np, voxlock
  from pathlib import Path
  enroll = voxlock.load_audio(str(Path.home() / ".local/share/omp-voice/speaker.wav"))  # 16 kHz mono float32
  mix = voxlock.load_audio("/path/to/mixture_16k.wav")
  vl = voxlock.VoxLock(threads=1)
  stream = vl.stream(enroll[: 15 * 16000])        # README: about 3 s of the caller; try 3-15 s
  out = []
  for i in range(0, len(mix), 1280):               # 80 ms chunks
      out.append(stream.push(mix[i : i + 1280]))
  out.append(stream.flush())
  ```
  Measure: wall-clock RTF on the M5 Pro for 80 ms chunks, resident memory of the process, and the output delay.
- **Acceptance tests before any production change:** wake recall and false-accept on the existing replay probes (`scripts/run_wake_replay.py`, `scripts/run_speaker_gate_probe.py`), barge-in recall on `scripts/run_human_barge_probe.py`, and ECAPA score shift on isolated vs raw clips.
- **Tradeoffs:** no independent evaluation; wake-phrase distortion unmeasured; latency adds ~104 ms; model is 74 MB int8, RAM unmeasured; training chain includes third-party weights.
- **Risks:** TTS clone pass-through (mitigated only by AEC step 2 and 3); enrollment drift; over-suppression of quiet speech.

### 9.2 Core Audio process-tap far-end reference (rank 2)

- **Why:** The only verified macOS mechanism that puts all system output into the AEC reference. Eliminates the render-file reconstruction problem for YouTube and Zoom.
- **Install and smoke test (not executed):** a small Swift command-line helper with `CATapDescription(monoGlobalTapButExcludeProcesses:)` followed by `AudioHardwareCreateProcessTap`, then an aggregate device containing the built-in mic and the tap. Play a YouTube clip; verify tap RMS is nonzero and that the mic and tap timestamps line up on one IOProc. Confirm the `NSAudioCaptureUsageDescription` prompt on first use.
- **Tradeoffs:** macOS 14.2+ only (ScreenCaptureKit fallback for 13.x); permission prompt; a new helper binary to ship and sign.
- **Risks:** unknown behavior of `muteBehavior` default; volume-relative gain; aggregate-device drift compensation; process exclusion API details [UNVERIFIED].

### 9.3 Handy file-mode for dictation, with CAM++ as verifier candidate (rank 3)

- **Why:** The code path exists (`transcribe_handy_file`, behind `OMP_VOICE_HANDY=transcribe-file`). It closes the dictation gap without a new ASR. CAM++ (7.2M parameters, ONNX, Apache-2.0 code) could replace the torch-based ECAPA and remove a large dependency.
- **Smoke test (not executed):** `/Applications/Handy.app/Contents/MacOS/Handy --help` to confirm `--transcribe-file`; then transcribe one isolated WAV. For CAM++, read `runtime/onnxruntime/README` in the 3D-Speaker repo before installing (not read in this pass).
- **Tradeoffs:** batch latency per chunk; CAM++ quality on this room unmeasured; model-specific license terms on ModelScope weights [UNVERIFIED].
- **Risks:** the `--transcribe-file` flag may not exist in the installed build; CAM++ may score lower than ECAPA on this room.

---

## 10. Phased rollout

Each phase has a gate and a rollback. Any change to `bin/omp-voice-controller`, the LaunchAgent plist, Handy settings, or the extension requires reconciliation and a restart with `pgrep` verification, per the standing instruction.

| Phase | Work | Gate to proceed | Rollback |
|---|---|---|---|
| 0 | Measure only. Collect replay clips (existing `unmatched.jsonl`, Handy recordings, `ab-whisper.wav`, `ab-fresh-1.wav` [UNVERIFIED names, from the earlier draft], a mixed YouTube + "Hey Jarvis" clip). Measure ECAPA score distribution on raw clips. | Baseline numbers recorded | None needed |
| 1 | VoxLock shadow mode: run TSE in parallel, log scores and RTF, change no decision. | RTF < 0.5 on M5 at 80 ms chunks; RSS within budget; wake recall not worse than raw on replay | Disable shadow |
| 2 | Process-tap reference shadow: build the aggregate device and compare residual echo on YouTube, Zoom, and VoiceBox playback probes against the current canceller. | Lower residual echo with no barge-in regression | Keep the render-file path |
| 3 | Route wake, VAD, and barge-in to S_t (keep R_t as fallback for barge-in). | Recall and false-accept acceptable on replay and live probes | Switch back to R_t |
| 4 | Dictation: isolated PCM to Handy file-mode (step B). Keep the Handy row path only behind a flag until file-mode is proven. | Accuracy and latency acceptable for dictation | Set the env var back to live mode |
| 5 | Evaluate CAM++ ONNX as verifier replacement for ECAPA. Remove torch dependency only if quality holds. | EER and repo-specific false-accept no worse | Keep ECAPA |

---

## 11. Open decisions for Akshay

1. **Strong wake path.** Score >= 0.50 currently opens Handy with no speaker check. Should the strong path require the speaker gate, the TSE agreement, or neither? This is a policy decision.
2. **Live wake threshold.** The LaunchAgent uses 0.35 and the argparse default is 0.50. The supervision note says 0.5. Confirm 0.35 is intended.
3. **Handy file-mode.** Confirm that the installed Handy has `--transcribe-file` (`handy --help`).
4. **Licenses to review before shipping:** NVIDIA open model license (Nemotron, Sortformer); BlackHole ("license required for non-GPLv3 projects"); Silero VAD (README badge says CC BY-NC 4.0, API says MIT).
5. **Enrollment excerpt length** for VoxLock (3 s minimum per README; the repo has 30 s).

---

## 12. Source log (all read 2026-12-04)

- Repo: `bin/omp-voice-controller` (lines cited inline); `requirements.txt`; `requirements-aec.txt`; `docs/research/voice-stack-components.md`; `docs/issues/11-replace-hand-built-stages.md`; `docs/ops/com.akshay.omp-voice-controller.plist`; `~/Library/LaunchAgents/com.akshay.omp-voice-controller.plist`.
- VoxLock: [GitHub README](https://github.com/arbazsiddiqui/voxlock); [PyPI JSON](https://pypi.org/pypi/voxlock/json); [HF API](https://huggingface.co/api/models/arbazsiddiqui/voxlock); [arXiv 2610.40727](https://arxiv.org/abs/2610.40727).
- open-voicefilter-lite: [PyPI JSON](https://pypi.org/pypi/open-voicefilter-lite/json) (source repo link returns 404).
- OpenSpeakerBeam-SS: [GitHub](https://github.com/helloooideeeeea/OpenSpeakerBeam-SS); PyPI `livekit-plugins-speakerbeamss` returns 404; [arXiv 2407.01857](https://arxiv.org/abs/2407.01857).
- REAL-TSE / WeSep: [REAL-TSE/wesep-real-tse](https://github.com/REAL-TSE/wesep-real-tse); [wenet-e2e/wesep](https://github.com/wenet-e2e/wesep).
- VoiceFilter-Lite: [arXiv 2009.04323](https://arxiv.org/abs/2009.04323); [Google Research blog](https://research.google/blog/improving-on-device-speech-recognition-with-voicefilter-lite/).
- pDeepFilterNet2: [arXiv 2404.08022](https://arxiv.org/abs/2404.08022); samples page.
- TEA-PSE: [arXiv 2303.07704](https://arxiv.org/abs/2303.07704); guessed GitHub URL returns 404.
- ClearerVoice-Studio: [GitHub](https://github.com/modelscope/ClearerVoice-Studio); [model table](https://raw.githubusercontent.com/modelscope/ClearerVoice-Studio/main/clearvoice/README.md); [MossFormer2 SE HF API](https://huggingface.co/api/models/alibabasglab/MossFormer2_SE_48K).
- sherpa-onnx: [GitHub](https://github.com/k2-fsa/sherpa-onnx); [speech enhancement docs](https://k2-fsa.github.io/sherpa/onnx/speech-enhancement/index.html); [speaker ID docs](https://k2-fsa.github.io/sherpa/onnx/speaker-identification/index.html); [speaker models release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models).
- GTCRN: [GitHub](https://github.com/Xiaobin-Rong/gtcrn).
- DPDFNet: [GitHub](https://github.com/ceva-ip/DPDFNet); [arXiv 2512.16420](https://arxiv.org/abs/2512.16420).
- DeepFilterNet: [GitHub](https://github.com/Rikorose/DeepFilterNet).
- mlx-audio: [GitHub](https://github.com/Blaizzy/mlx-audio) (model tables: MossFormer2 SE, DeepFilterNet, Silero VAD, Sortformer, Nemotron streaming, SAM-Audio).
- parakeet-mlx: [GitHub](https://github.com/senstella/parakeet-mlx).
- Nemotron Speech Streaming: [HF API](https://huggingface.co/api/models/nvidia/nemotron-speech-streaming-en-0.6b).
- Sortformer v2.1: [HF API](https://huggingface.co/api/models/nvidia/diar_streaming_sortformer_4spk-v2.1).
- diart: [GitHub](https://github.com/juanmc2005/diart); [pyannote/segmentation-3.0 HF API](https://huggingface.co/api/models/pyannote/segmentation-3.0).
- ECAPA-TDNN: [HF API](https://huggingface.co/api/models/speechbrain/spkrec-ecapa-voxceleb) (Apache-2.0).
- 3D-Speaker / CAM++: [GitHub](https://github.com/modelscope/3D-Speaker).
- WeSpeaker: [GitHub](https://github.com/wenet-e2e/wespeaker).
- Personal VAD: [arXiv 1908.04284](https://arxiv.org/abs/1908.04284); [Personal VAD 2.0 arXiv 2204.03793](https://arxiv.org/abs/2204.03793).
- TS-VAD: [arXiv 2005.07272](https://arxiv.org/abs/2005.07272).
- Device-directed speech: [arXiv 2111.10639](https://arxiv.org/abs/2111.10639); [arXiv 2508.02801](https://arxiv.org/abs/2508.02801); [arXiv 2604.08412](https://arxiv.org/abs/2604.08412).
- Silero VAD: [GitHub](https://github.com/snakers4/silero-vad).
- faster-whisper: [GitHub](https://github.com/SYSTRAN/faster-whisper).
- Handy: [GitHub](https://github.com/cjpais/Handy) (CLI flags; MIT).
- BlackHole: [GitHub](https://github.com/ExistentialAudio/BlackHole).
- Apple: [`AudioHardwareCreateProcessTap`](https://developer.apple.com/documentation/coreaudio/audiohardwarecreateprocesstap(_:_:).md); [`CATapDescription`](https://developer.apple.com/documentation/coreaudio/catapdescription.md); [Capturing system audio with Core Audio taps](https://developer.apple.com/documentation/CoreAudio/capturing-system-audio-with-core-audio-taps.md); [`SCStreamConfiguration.capturesAudio`](https://developer.apple.com/documentation/screencapturekit/scstreamconfiguration/capturesaudio.md); [`AVCaptureDevice.preferredMicrophoneMode`](https://developer.apple.com/documentation/avfoundation/avcapturedevice/preferredmicrophonemode.md); [`AVCaptureDevice.activeMicrophoneMode`](https://developer.apple.com/documentation/avfoundation/avcapturedevice/activemicrophonemode.md).

Not verified in this pass: Krisp (commercial; earlier research hit HTTP 403 on its docs), ai-coustics, Sanas, ElevenLabs (competitor numbers appear only inside VoxLock's README), Apple forum 733733, WWDC23 session 10235 (carried from the earlier research note), Eagle (online AccessKey, per earlier note).
