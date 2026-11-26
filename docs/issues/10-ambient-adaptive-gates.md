# 10 — Ambient-adaptive speech gates

Status: open 2026-11-25

## Problem (evidence, 2026-11-25 logs)

- The room is noisy and the noise often sounds like speech (people, video). On 2026-11-25 the idle listener sent 3,856 background snippets to Whisper (about 350 an hour), for example "Thank you for watching." and "Okay.".
- Handy never closes during dictation. The end-of-take rule needs `END_SILENCE_SECONDS = 5.0` of non-speech, and `is_speech = vad >= thr or rms >= RMS_SPEECH_FLOOR` (bin/omp-voice-controller ~5225) is true on background voices. So the take keeps reopening Handy ("Continuing DICTATING for next chunk...") and chains garbage chunks ("I submitted", "Haiku charged 18").
- The ambient estimator (~4273) only updates on frames with `vad < 0.35` and rms ≤ `AMBIENT_TRANSIENT_FACTOR` × ambient. Speech-like noise is never counted, so `ambient_rms` reads ~28 while the room is full of voices. Ducking (~1972), the near-end/barge margin (~4250, ~4441) and dictation all trust that underestimated floor.
- False wakes: 29 of 50 came from the Whisper idle check, whose initial prompt (~4694) begins "Hey Jarvis, Jarvis". Whisper repeats prompt words on unclear audio: 19 background snippets contained "Jarvis", and a bare "Jarvis." counts as a wake. The wake model also boosts quiet frames 3× (~4658), which amplifies room noise.

## Change

1. **Room noise model.** Keep a rolling window (about 30 s) of per-frame mic rms taken while TTS is not playing and while not in DICTATING, and do not exclude speech-like frames. Expose:
   - `room_floor` = 20th percentile of the window.
   - `room_babble` = median of the window.
   - `room_loud` = 90th percentile of the window.

   Report them in status.json next to ambient_rms. One module-level dataclass/function; no second estimator convention. `ambient_short`/`ambient_long` either feed from this or are replaced, with every reader migrated.
2. **Near-end speech gate.** "The user is speaking" = VAD ≥ threshold **and** rms ≥ max(RMS_SPEECH_FLOOR, SNR_FACTOR × room_babble). Choose SNR_FACTOR from tests (start around 2.0 ≈ +6 dB). Drop the bare `rms >= RMS_SPEECH_FLOOR` OR-branch. Use this gate everywhere the code decides "user speech": dictation pause/flush, END_SILENCE, idle utterance capture, the barge/near-end check, and ducking depth (duck relative to `room_loud`).
3. **Takes must end in noise.** During DICTATING, also end the take when Handy's transcript has not grown for END_SILENCE_SECONDS, whatever the energy says. Use the live preview, `--transcribe` results or the chunk text, whichever the controller already sees. Add a hard cap on how long a take runs with no new words.
4. **Wake hardening.**
   - Remove "Hey Jarvis, Jarvis" from the idle-verify Whisper prompt.
   - A Whisper idle wake needs the two-word "hey jarvis" (or an existing multi-word grammar wake), never a bare "Jarvis".
   - Skip the 3× gain boost when room_floor shows the room is not quiet.
5. **First-chunk discard.** If the first chunk after a wake is empty, or is 1–2 words with no grammar command, cancel Handy, deliver nothing, return to IDLE, and log `false wake discarded`.

## Non-goals

No new dependencies, no Handy settings changes, no grammar.json edits beyond what (4) strictly needs.

## Acceptance

- Unit tests with synthetic frames:
  - Steady speech-like babble at rms 400 and VAD 0.6, with no user louder than 2× babble: a DICTATING take ends within END_SILENCE_SECONDS + 1 s.
  - A user at 3× babble keeps the take open.
  - The barge/near-end check fires only for the louder voice.
- A Whisper idle result of "Jarvis." no longer wakes; "Hey Jarvis." still does.
- A first chunk of "The" after a wake is discarded and not delivered.
- `~/.local/share/omp-voice/venv/bin/python -m pytest tests -q` and `bun test` pass. Fix tests that pinned the old fixed-floor behavior rather than deleting coverage.
