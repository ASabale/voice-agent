// Speak sentence by sentence via VoiceBox and accept hands-free dictated chunks
// + voice submit ("send prompt") + Barge-in from omp-voice-controller.
//
// One HTTP server per omp session, on an ephemeral 127.0.0.1 port.
// The controller reads ~/.local/state/omp-voice/sessions/<pid>.json and
// sends /transcript to the focused session, not to whichever process
// happened to bind a single shared port. Every request must carry the
// per-session token written into that registry file as `token` via the
// header `X-OMP-Voice-Token`; requests with an Origin header or a Host
// other than 127.0.0.1:<port> are refused (403), unauthenticated ones 401.
// - GET  /status     -> { speaking, draft, draftLength, pid }
// - POST /barge-in   -> kills active afplay and flushes pending TTS queue
// - POST /transcript -> { text, wake } -> appends to OMP editor Draft or submits on command phrase

import { type ChildProcess, spawn } from "node:child_process";
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
import * as path from "node:path";
import { commitBegin, commitEnd, wavReference, type WavReference } from "./playback-state.ts";

// Overridable so tests can point generate() at a mock VoiceBox without
// touching the real one on 17493.
// Resolved per call so each test scenario can point at its own mock port; a
// single fixed origin would let Node's keep-alive pool leak a dead socket from
// one mock into the next test's fresh server.
function apiBase(): string {
  return process.env.OMP_VOICEBOX_API ?? "http://127.0.0.1:17493";
}
export const VOICEBOX_REFUSAL_SECONDS = 5;
// The memory guardian writes ~/.local/state/strata/pressure.json every poll.
// Speaking is the cheapest thing to shed on a 64 GiB machine, so the voice path
// backs off before the engine is ever killed.
const DEFAULT_PRESSURE_FILE = path.join(os.homedir(), ".local", "state", "strata", "pressure.json");
export const MEMORY_DEFER_HEADROOM_GIB = Number(process.env.OMP_VOICE_DEFER_HEADROOM_GIB ?? "3");
export const MEMORY_WAIT_MS = 8000;
// The guardian rewrites the file every poll (<= 2 s while it runs). A file
// older than this means the guardian is gone: its kill logic is gone with it,
// so its last "shed voice" instruction must not defer speech forever.
export const PRESSURE_STALE_MS = 30000;

export interface MemoryPressure {
  shedVoice: boolean;
  headroomGiB: number;
}

export function readMemoryPressure(): MemoryPressure | undefined {
  const file = process.env.OMP_VOICE_PRESSURE_FILE || DEFAULT_PRESSURE_FILE;
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8")) as Record<string, unknown>;
    const at = Date.parse(String(raw.at ?? ""));
    if (Number.isFinite(at) && Date.now() - at > PRESSURE_STALE_MS) {
      return undefined;
    }
    const headroom = Number(raw.headroomGiB);
    return {
      shedVoice: Boolean(raw.shedVoice),
      headroomGiB: Number.isFinite(headroom) ? headroom : Number.MAX_SAFE_INTEGER,
    };
  } catch {
    // No guardian state: the voice path runs normally.
    return undefined;
  }
}

export function isMemoryTight(pressure: MemoryPressure | undefined): boolean {
  if (!pressure) return false;
  return pressure.shedVoice || pressure.headroomGiB < MEMORY_DEFER_HEADROOM_GIB;
}

/** Wait up to MEMORY_WAIT_MS for headroom to come back, then say whether to speak. */
export async function waitForHeadroom(
  waitMs = MEMORY_WAIT_MS,
  read: () => MemoryPressure | undefined = readMemoryPressure,
  nap = (ms: number) => {
    const { promise, resolve } = Promise.withResolvers<void>();
    setTimeout(resolve, ms);
    return promise;
  },
): Promise<{ ok: boolean; headroomGiB: number; waitedMs: number }> {
  let waited = 0;
  let pressure = read();
  while (isMemoryTight(pressure) && waited < waitMs) {
    await nap(1000);
    waited += 1000;
    pressure = read();
  }
  return { ok: !isMemoryTight(pressure), headroomGiB: pressure?.headroomGiB ?? 0, waitedMs: waited };
}

let voiceboxRetryAt = 0;
const BRIDGE_HOST = "127.0.0.1";
// Header names arrive lowercased on the Node side; the controller sends
// `X-OMP-Voice-Token` and Node normalizes it to this key.
export const BRIDGE_TOKEN_HEADER = "x-omp-voice-token";
// A send phrase submits only when a wake fired this recently (or the wake
// word is spoken inside the phrase). Ambient "send prompt" from media audio
// must never submit the draft.
export const WAKE_GATE_MS = 30000;

export function newBridgeToken(): string {
  return crypto.randomBytes(32).toString("hex");
}

function tokenMatches(candidate: string, expected: string): boolean {
  const a = Buffer.from(candidate, "utf8");
  const b = Buffer.from(expected, "utf8");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

export interface BridgeHandlers {
  status: () => Record<string, unknown>;
  transcript: (text: string, wake: boolean, literal?: boolean) => Record<string, unknown>;
  takeover: () => Record<string, unknown>;
  bargeIn: (body: string) => Record<string, unknown>;
}

// The bridge seam: all four routes behind one authenticated http.Server.
// Refuses cross-origin/rebinding requests and anything without the session
// token before touching any session state.
export function createBridgeServer(handlers: BridgeHandlers, token: string): http.Server {
  return http.createServer((req, res) => {
    const sendJson = (code: number, payload: unknown) => {
      res.writeHead(code, { "content-type": "application/json" });
      res.end(JSON.stringify(payload));
    };
    if (req.headers.origin) {
      sendJson(403, { ok: false, error: "origin_not_allowed" });
      return;
    }
    const localPort = req.socket.localPort;
    if (req.headers.host !== `${BRIDGE_HOST}:${localPort}`) {
      sendJson(403, { ok: false, error: "host_not_allowed" });
      return;
    }
    const rawToken = req.headers[BRIDGE_TOKEN_HEADER];
    const candidate = Array.isArray(rawToken) ? rawToken[0] : rawToken;
    if (typeof candidate !== "string" || !tokenMatches(candidate, token)) {
      sendJson(401, { ok: false, error: "missing_or_bad_token" });
      return;
    }
    if (req.method === "POST" && !/^application\/json/i.test(String(req.headers["content-type"] ?? ""))) {
      sendJson(415, { ok: false, error: "content_type_not_allowed" });
      return;
    }
    if (req.method === "GET" && req.url === "/status") {
      sendJson(200, handlers.status());
      return;
    }
    if (req.method === "POST" && req.url === "/takeover") {
      sendJson(200, handlers.takeover());
      return;
    }
    if (req.method === "POST" && req.url === "/barge-in") {
      readBody(req, (body) => sendJson(200, handlers.bargeIn(body)));
      return;
    }
    if (req.method === "POST" && req.url === "/transcript") {
      readBody(req, (body) => {
        try {
          const parsed = JSON.parse(body || "{}") as { text?: unknown; wake?: unknown; literal?: unknown };
          const text = typeof parsed.text === "string" ? parsed.text : "";
          const wake = Boolean(parsed.wake);
          const literal = parsed.literal === true;
          // The controller treats a reply without ok:true as a failed post and pastes the text itself.
          sendJson(200, { ok: true, ...handlers.transcript(text, wake, literal) });
        } catch (err) {
          sendJson(400, { ok: false, error: String(err) });
        }
      });
      return;
    }
    sendJson(404, { ok: false, error: "not_found" });
  });
}
const HTTP_BODY_CAP = 65536;
let boundBridgePort = 0;
// TTS clips live in a private per-session directory (0700) instead of
// predictable names directly in tmpdir, so another local user cannot race a
// symlink against a clip write.
let clipDir: string | undefined;
function sessionClipDir(): string {
  if (!clipDir) clipDir = fs.mkdtempSync(path.join(os.tmpdir(), "omp-vb-"), { mode: 0o700 });
  return clipDir;
}
function ttsModelSize(): "0.6B" | "1.7B" {
  try {
    const raw = fs
      .readFileSync(path.join(os.homedir(), ".local", "state", "omp-voice", "tts-model"), "utf8")
      .trim();
    if (raw === "0.6B" || raw === "1.7B") return raw;
  } catch {
    // controller writes this when Strata starts or stops
  }
  return "0.6B";
}

function profileName(): string {
  const fromEnv = process.env.OMP_VOICEBOX_PROFILE?.trim();
  if (fromEnv) return fromEnv;
  try {
    return fs
      .readFileSync(path.join(os.homedir(), ".local", "state", "omp-voice", "profile"), "utf8")
      .trim();
  } catch {
    return "";
  }
}

// A sentence held because the guardian said "shed voice" or because VoiceBox
// itself is unreachable or unhealthy. It is retried every DEFER_RETRY_MS while
// the reply is still current, and dropped when a new reply takes over or after
// DEFER_EXPIRY_MS of continuous unavailability.
export interface DeferredSpeech {
  text: string;
  epoch: number;
  at: number;
}

export type SpeechClip = {
  wav: string;
  sentence: string;
  clip: number;
  reference: WavReference | null;
};
export type GenResult = { clip: SpeechClip } | { deferred: true } | undefined;
export type ClipGenerator = (text: string, epoch: number) => Promise<GenResult>;
export type ClipPlayer = (clip: SpeechClip, epoch: number) => Promise<{ heard?: boolean } | void>;

export const DEFER_RETRY_MS = 5000;
export const DEFER_EXPIRY_MS = 120000;

// Watchdog for a hung VoiceBox: headers arrive but the audio body never ends.
// Configurable so tests can exercise the path without waiting 90 s.
export function ttsTimeoutMs(): number {
  const raw = Number(process.env.OMP_VOICE_TTS_TIMEOUT_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : 90000;
}

// Watchdog for a hung player process: afplay spawned but never exits.
// Configurable so tests can exercise the path without waiting 45 s.
export function playWatchdogMs(): number {
  const raw = Number(process.env.OMP_PLAY_WATCHDOG_MS);
  return Number.isFinite(raw) && raw > 0 ? raw : 45000;
}

export class VoiceSession {
  playbackRate = Number(process.env.OMP_VOICE_RATE ?? "1.18") || 1.18;
  queued = "";
  readonly deferred: DeferredSpeech[] = [];
  // Sentences held during an outage that expired unspoken this session. They
  // are on screen but never spoken; the status surface reports them so silence
  // during an outage is explainable instead of mysterious.
  expiredSpeech = 0;
  readonly spoken = new Set<string>();
  // Sentences whose audio finished. Aborted clips stay out of this list so a later
  // reply can speak them. `inflight` is the queue that stopPlayback rolls back.
  readonly committed: string[] = [];
  readonly inflight: string[] = [];
  spokenText = "";
  genTail: Promise<void> = Promise.resolve();
  playTail: Promise<void> = Promise.resolve();
  speechEpoch = 0;
  lastPlain = "";
  // Set on barge-in to the reply that was playing. Later deltas of that same
  // reply must not be spoken after Handy closes. A different reply clears it.
  droppedPlain: string | null = null;
  clipSeq = 0;
  replyKey = "";
  activeTurn = 0;
  activeClip = 0;
  activeAfplay: ChildProcess | null = null;
  activeAbort: AbortController | null = null;
  isSpeaking = false;
  readonly loggedOnce = new Set<string>();

  reset(): void {
    this.playbackRate = Number(process.env.OMP_VOICE_RATE ?? "1.18") || 1.18;
    this.queued = "";
    this.deferred.length = 0;
    this.expiredSpeech = 0;
    this.spoken.clear();
    this.committed.length = 0;
    this.inflight.length = 0;
    this.spokenText = "";
    this.genTail = Promise.resolve();
    this.playTail = Promise.resolve();
    this.speechEpoch = 0;
    this.lastPlain = "";
    this.droppedPlain = null;
    this.clipSeq = 0;
    this.replyKey = "";
    this.activeTurn = 0;
    this.activeClip = 0;
    this.activeAfplay = null;
    this.activeAbort = null;
    this.isSpeaking = false;
    this.loggedOnce.clear();
  }
}

const session = new VoiceSession();

export function resetSpeechSession(): void {
  voiceboxRetryAt = 0;
  session.reset();
}

function logOnce(key: string, err: unknown): void {
  if (session.loggedOnce.has(key)) return;
  session.loggedOnce.add(key);
  logSpeech("error", key, { error: String(err) });
}

function readBody(req: http.IncomingMessage, onEnd: (body: string) => void): void {
  let body = "";
  let tooBig = false;
  req.on("data", (chunk) => {
    if (tooBig) return;
    body += String(chunk);
    if (body.length > HTTP_BODY_CAP) {
      tooBig = true;
      req.destroy();
    }
  });
  req.on("end", () => {
    if (!tooBig) onEnd(body);
  });
}

export type TranscriptAction =
  | { action: "sent"; draft: string; strippedCommand: string }
  | { action: "paused"; draft: string; strippedCommand: string }
  | { action: "cancelled"; draft: string; strippedCommand: string }
  | { action: "scratched"; draft: string; strippedCommand: string }
  | { action: "cleared"; draft: string; strippedCommand: string }
  | { action: "appended"; draft: string }
  | { action: "noop"; draft: string };

type GrammarAction = {
  action:
    | "sent"
    | "paused"
    | "cancelled"
    | "scratched"
    | "cleared"
    | "scroll_up"
    | "scroll_down"
    | "scroll_end"
    | "scroll_top"
    | "page_down"
    | "page_up"
    | "play_video"
    | "pause_video"
    | "full_screen"
    | "exit_full_screen"
    | "go_back"
    | "go_forward"
    | "next_tab"
    | "previous_tab"
    | "new_tab"
    | "close_tab"
    | "zoom_in"
    | "zoom_out"
    | "previous_app"
    | "switch_to_app";
  slots: string[][];
  // Up to N free words may follow the slots ("switch to <app name>").
  tail?: number;
};

// Actions the controller's actuator performs; they never reach the draft.
const ACTUATOR_ACTIONS: Record<string, true> = {
  scroll_up: true,
  scroll_down: true,
  scroll_end: true,
  scroll_top: true,
  page_down: true,
  page_up: true,
  play_video: true,
  pause_video: true,
  full_screen: true,
  exit_full_screen: true,
  go_back: true,
  go_forward: true,
  next_tab: true,
  previous_tab: true,
  new_tab: true,
  close_tab: true,
  zoom_in: true,
  zoom_out: true,
  previous_app: true,
  switch_to_app: true,
};
type CommandGrammar = { wake: string[][]; actions: GrammarAction[] };

let commandGrammar: CommandGrammar | null = null;

function loadCommandGrammar(): CommandGrammar {
  if (commandGrammar) return commandGrammar;
  // bin/install links grammar.json into ~/.local/share/omp-voice. A checkout
  // that has never been installed, CI included, uses the copy next to this file.
  const installed = path.join(os.homedir(), ".local", "share", "omp-voice", "grammar.json");
  const grammarPath = fs.existsSync(installed) ? installed : new URL("../grammar.json", import.meta.url);
  commandGrammar = JSON.parse(fs.readFileSync(grammarPath, "utf8")) as CommandGrammar;
  commandGrammar.wake.sort((a, b) => b.length - a.length);
  return commandGrammar;
}

export type CommandMatch = {
  action: GrammarAction["action"];
  prefix: string;
  phrase: string;
  tail: string;
  // True when the matched span itself started with the wake word.
  wakeIncluded: boolean;
};

function sameTokens(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((token, i) => token === b[i]);
}

function slotsMatch(words: string[], slots: string[][]): boolean {
  return words.length === slots.length && slots.every((choices, i) => choices.includes(words[i] ?? ""));
}

/** Longest suffix that is an optional wake plus one word from each slot, in order. */
export function matchCommand(raw: string, grammar: CommandGrammar = loadCommandGrammar()): CommandMatch | null {
  const tokens = raw
    .toLowerCase()
    .replace(/[\s.,!?;:]+/g, " ")
    .trim()
    .split(" ")
    .filter(Boolean);
  let best: {
    span: number;
    action: GrammarAction["action"];
    prefix: string;
    phrase: string;
    tail: string;
    wakeIncluded: boolean;
  } | null = null;
  for (let i = 0; i < tokens.length; i++) {
    const span = tokens.slice(i);
    for (const wake of [[] as string[], ...grammar.wake]) {
      if (wake.length > 0 && !sameTokens(span.slice(0, wake.length), wake)) continue;
      const rest = span.slice(wake.length);
      for (const group of grammar.actions) {
        if (rest.length < group.slots.length) continue;
        if (!slotsMatch(rest.slice(0, group.slots.length), group.slots)) continue;
        const tailWords = rest.slice(group.slots.length);
        if (tailWords.length > 0) {
          if (!group.tail || tailWords.length > group.tail) continue;
        }
        if (best === null || span.length > best.span) {
          best = {
            span: span.length,
            action: group.action,
            prefix: tokens.slice(0, i).join(" "),
            phrase: span.join(" "),
            tail: tailWords.join(" "),
            wakeIncluded: wake.length > 0,
          };
        }
      }
    }
  }
  if (!best) return null;
  return { action: best.action, prefix: best.prefix, phrase: best.phrase, tail: best.tail, wakeIncluded: best.wakeIncluded };
}

export function deduplicateHandyPaste(currentEditorText: string, rawTranscript: string): string {
  const trimmedRaw = rawTranscript.trim();
  if (!trimmedRaw) return currentEditorText;
  const trimmedEditor = currentEditorText.trimEnd();
  if (trimmedEditor.endsWith(trimmedRaw)) {
    return trimmedEditor.slice(0, trimmedEditor.length - trimmedRaw.length).trimEnd();
  }
  return currentEditorText;
}

export function parseVoiceTranscript(
  rawTranscript: string,
  currentDraft: string,
  previousDraft?: string,
  // literal: the controller already decided this text is dictation (an app-switch
  // phrase whose app does not exist), so command matching must not drop it.
  opts?: { wakeActive?: boolean; literal?: boolean },
): { result: TranscriptAction; nextEditorText: string; submitText?: string } {
  const baseDraft = deduplicateHandyPaste(currentDraft, rawTranscript);
  const cleaned = rawTranscript.replace(/\s+/g, " ").trim();
  if (!cleaned) {
    return {
      result: { action: "noop", draft: baseDraft },
      nextEditorText: baseDraft,
    };
  }

  const command = opts?.literal ? null : matchCommand(cleaned);
  if (command && ACTUATOR_ACTIONS[command.action] === true) {
    // The controller's actuator already ran this; the draft keeps what was typed.
    return { result: { action: "noop", draft: baseDraft }, nextEditorText: baseDraft };
  }
  if (command?.action === "cleared") {
    return {
      result: { action: "cleared", draft: "", strippedCommand: command.phrase },
      nextEditorText: "",
    };
  }
  if (command?.action === "scratched") {
    const revertedDraft = command.prefix
      ? baseDraft
      : previousDraft !== undefined
        ? previousDraft
        : baseDraft.replace(/(?:^|\s+)\S+[^.!?\n]*[.!?]*\s*$/, "").trimEnd();
    return {
      result: { action: "scratched", draft: revertedDraft, strippedCommand: command.phrase },
      nextEditorText: revertedDraft,
    };
  }
  if (command?.action === "cancelled") {
    return {
      result: { action: "cancelled", draft: baseDraft, strippedCommand: command.phrase },
      nextEditorText: baseDraft,
    };
  }
  if (command?.action === "paused") {
    const nextDraft = command.prefix
      ? baseDraft.trim()
        ? `${baseDraft.trimEnd()} ${command.prefix}`
        : command.prefix
      : baseDraft;
    return {
      result: { action: "paused", draft: nextDraft, strippedCommand: command.phrase },
      nextEditorText: nextDraft,
    };
  }
  if (command?.action === "sent") {
    // F2: a bare send phrase submits only when the controller reports a wake
    // within the last 30 s; otherwise it is ambient audio and does nothing.
    if (!command.wakeIncluded && opts?.wakeActive === false) {
      return { result: { action: "noop", draft: baseDraft }, nextEditorText: baseDraft };
    }
    const combined = command.prefix
      ? baseDraft.trim()
        ? `${baseDraft.trimEnd()} ${command.prefix}`
        : command.prefix
      : baseDraft.trim();
    return {
      result: { action: "sent", draft: combined, strippedCommand: command.phrase },
      nextEditorText: "",
      submitText: combined,
    };
  }

  // 4. Normal chunk -> append to Draft without submitting
  const nextDraft = baseDraft.trim()
    ? `${baseDraft.trimEnd()} ${cleaned}`
    : cleaned;
  return {
    result: { action: "appended", draft: nextDraft },
    nextEditorText: nextDraft,
  };
}

function spokenWords(text: string): string {
  return text
    .trim()
    .replace(/[.!?;:]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function continuesDroppedReply(dropped: string | null, plain: string): boolean {
  if (dropped === null || dropped.length === 0) return false;
  const prior = spokenWords(dropped);
  const next = spokenWords(plain);
  if (!prior || !next) return false;
  return next === prior || next.startsWith(`${prior} `) || prior.startsWith(`${next} `);
}

export function messageKey(message: unknown): string {
  if (!message || typeof message !== "object" || !("id" in message)) return "";
  const id = message.id;
  return typeof id === "string" ? id : "";
}

export function isNewReply(previousKey: string, nextKey: string): boolean {
  return previousKey.length > 0 && nextKey.length > 0 && previousKey !== nextKey;
}

export function beginReplyStopsPlayback(
  previousKey: string,
  nextKey: string,
  previousPlain: string,
  nextPlain: string,
): boolean {
  return isNewReply(previousKey, nextKey) && !continuesDroppedReply(previousPlain, nextPlain);
}

export function speechAfterSpoken(already: readonly string[], sentence: string): string {
  const incomingWords = spokenWords(sentence);
  if (!incomingWords) return "";
  const parts = already.map((part) => spokenWords(part)).filter(Boolean);
  if (parts.length === 0) return sentence.trim();
  for (let start = 0; start < parts.length; start++) {
    const covered = parts.slice(start).join(" ");
    if (incomingWords === covered || covered.startsWith(`${incomingWords} `)) return "";
    if (incomingWords.startsWith(`${covered} `)) return incomingWords.slice(covered.length).trim();
  }
  return sentence.trim();
}

/** Exact chunk, or several consecutive chunks joined in order. Not a substring. */
export function isSpokenChunk(chunks: readonly string[], sentence: string): boolean {
  const target = sentence.trim();
  if (!target) return true;
  const parts = chunks.map((chunk) => chunk.trim()).filter(Boolean);
  if (parts.some((part) => part === target)) return true;
  const joined = parts.join(" ");
  if (!joined) return false;
  if (joined === target || joined.startsWith(`${target} `)) return true;
  for (let start = 0; start < parts.length; start++) {
    let acc = "";
    for (let index = start; index < parts.length; index++) {
      acc = acc ? `${acc} ${parts[index]}` : parts[index]!;
      if (acc === target) return true;
      if (acc.length > target.length) break;
    }
  }
  return false;
}

export function queuedAfterRewrite(queued: string, spokenText: string, plain: string): string {
  if (!queued || plain.startsWith(queued)) return queued;
  const covered = spokenText.trim();
  const head = covered.slice(0, 48);
  const at = head ? plain.indexOf(head) : -1;
  if (at < 0) return "";
  let index = 0;
  while (index < covered.length && at + index < plain.length && plain[at + index] === covered[index]) index++;
  return plain.slice(0, at + index);
}

export function dropUnspokenChunk(inflight: readonly string[], chunk: string): string[] {
  const trimmed = chunk.trim();
  if (!trimmed) return [...inflight];
  return inflight.filter((item) => item.trim() !== trimmed);
}

export function rewindQueuedPastChunk(queued: string, chunk: string): string {
  const trimmed = chunk.trim();
  const end = queued.trimEnd();
  if (!trimmed || end === trimmed) return trimmed && end === trimmed ? "" : queued;
  const suffix = ` ${trimmed}`;
  if (end.endsWith(suffix)) return end.slice(0, -suffix.length);
  return queued;
}

export function playbackHeard(code: number | null, signal: string | null, spawnError: boolean): boolean {
  if (spawnError) return false;
  if (signal) return true;
  return code === 0;
}

export function noteUnspoken(
  inflight: readonly string[],
  committed: readonly string[],
  queued: string,
  chunk: string,
): { inflight: string[]; spokenText: string; queued: string; forget: boolean } {
  const next = dropUnspokenChunk(inflight, chunk);
  const trimmed = chunk.trim();
  const forget = trimmed.length > 0 && !committed.some((item) => item.trim() === trimmed);
  return {
    inflight: next,
    spokenText: [...committed, ...next].join(" "),
    queued: rewindQueuedPastChunk(queued, chunk),
    forget,
  };
}

function releaseUnspoken(chunk: string): void {
  const next = noteUnspoken(session.inflight, session.committed, session.queued, chunk);
  session.inflight.length = 0;
  session.inflight.push(...next.inflight);
  if (next.forget) session.spoken.delete(chunk);
  session.spokenText = next.spokenText;
  session.queued = next.queued;
}

function rollbackInflight(): void {
  for (const sentence of session.inflight) session.spoken.delete(sentence);
  session.inflight.length = 0;
  session.spokenText = session.committed.join(" ");
}

function commitSpoken(sentence: string): void {
  const index = session.inflight.indexOf(sentence);
  if (index >= 0) session.inflight.splice(index, 1);
  if (!session.committed.includes(sentence)) session.committed.push(sentence);
  session.spoken.add(sentence);
  session.spokenText = [...session.committed, ...session.inflight].join(" ");
}

function voiceStateDir(): string {
  // OMP_VOICE_STATE_DIR mirrors the controller's Python STATE_DIR. Test suites
  // set it to a temp directory so mock generate/deferral traffic never lands in
  // the production speech.log or playback-slot directory (VA-LOG-004).
  return process.env.OMP_VOICE_STATE_DIR
    ? path.resolve(process.env.OMP_VOICE_STATE_DIR)
    : path.join(os.homedir(), ".local", "state", "omp-voice");
}

export function stopPlayback(): boolean {
  const wasSpeaking = session.isSpeaking || session.activeAfplay !== null || session.activeAbort !== null;
  const turn = session.activeTurn;
  const clip = session.activeClip;
  if (clip > 0) {
    try {
      commitEnd(voiceStateDir(), String(process.pid), turn, clip, Date.now() / 1000);
    } catch (err) {
      logOnce("tts-playing-write", err);
    }
  }
  session.activeTurn = 0;
  session.activeClip = 0;
  session.speechEpoch++;
  // A new turn or a barge-in aborts clips that have not finished. Forgetting
  // them here is what left the next reply silent when it repeated that text.
  rollbackInflight();
  session.queued = "";
  session.genTail = Promise.resolve();
  session.playTail = Promise.resolve();
  if (session.activeAbort) {
    try {
      session.activeAbort.abort();
    } catch {
      // ignore
    }
    session.activeAbort = null;
  }
  if (session.activeAfplay) {
    try {
      session.activeAfplay.kill("SIGTERM");
    } catch {
      // ignore
    }
    session.activeAfplay = null;
  }
  session.isSpeaking = false;
  return wasSpeaking;
}

export function currentSpeechEpoch(): number {
  return session.speechEpoch;
}

export function onTurnStart(): void {
  // A tool round and a streamed reply both start a turn. Stopping here aborts
  // the clip, drops the queue, and the same sentences play again. The mic then
  // hears that replay. A user interrupt already calls bargeIn.
}

export function bargeIn(): boolean {
  // A real interrupt (wake, fn, typed stop). Remember the reply so it does not resume.
  // Do not forget sentences already spoken: a sub-agent turn replays the parent text,
  // and clearing this set makes that text play again from the start.
  session.droppedPlain = session.lastPlain.length > 0 ? session.lastPlain : null;
  return stopPlayback();
}

function textBlocks(message: unknown): string[] {
  if (!message || typeof message !== "object") return [];
  const content = "content" in message ? message.content : undefined;
  if (typeof content === "string") return [content];
  if (!Array.isArray(content)) return [];
  let start = 0;
  content.forEach((block, index) => {
    if (!block || typeof block !== "object" || !("type" in block)) return;
    const type = String(block.type);
    if (type === "toolCall" || type === "tool_use") start = index + 1;
  });
  const lines: string[] = [];
  for (const block of content.slice(start)) {
    if (!block || typeof block !== "object" || !("type" in block) || !("text" in block)) continue;
    if (block.type === "text" && typeof block.text === "string") lines.push(block.text);
  }
  return lines;
}

let speechCacheRaw = "";
let speechCachePlain = "";

export function forSpeech(raw: string): string {
  if (raw === speechCacheRaw) return speechCachePlain;
  // 1. If the assistant emitted a dedicated spoken summary (<voice>...</voice> or **Voice:** ...),
  //    speak ONLY that human-friendly summary instead of reading tables/paths/commands out loud!
  const voiceTagMatch = raw.match(/<voice>([\s\S]*?)<\/voice>/i);
  const voiceLineMatch = !voiceTagMatch
    ? raw.match(/(?:^|\n)\s*(?:\*\*|__)?(?:🔊\s*)?(?:Voice|Spoken|Audio\s+summary)(?:\*\*|__)?\s*:\s*([^\n]+(?:\n(?![\s\n]*[-*#|`<\d])[^\n]+)*)/i)
    : null;
  const source = voiceTagMatch ? voiceTagMatch[1]! : voiceLineMatch ? voiceLineMatch[1]! : raw;

  const plain = source
    .replace(/\r\n/g, "\n")
    // Strip fenced code blocks and markdown tables completely
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/^[ \t]*\|.*\|[ \t]*$/gm, " ")
    // Strip URLs and file:// links
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/https?:\/\/\S+/gi, " ")
    .replace(/file:\/\/\S+/gi, " ")
    // Collapse long unix paths (/Users/name/foo/bar.ts -> bar.ts) so TTS doesn't read every slash
    .replace(/(?:~|\/Users\/[A-Za-z0-9._-]+|\/opt\/homebrew)(?:\/[A-Za-z0-9._-]+)+\/([A-Za-z0-9._-]+)/g, "$1")
    // Strip ISO timestamps, log bracket timestamps ([2026-11-07 17:30:11]), and hex hashes/UUIDs
    .replace(/\[\d{4}-\d{2}-\d{2}[^\]]*\]/g, " ")
    .replace(/\b\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z?)?\b/g, " ")
    .replace(/\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, " ")
    // Clean parenthetical metadata like (pid 32894) or (score=0.94) when reading full prose
    .replace(/\((?:pid|score|vad|rms|id|line|lines)\s*[^)]*\)/gi, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    // Strip leading emojis/bullet symbols and pronunciation-heavy paths/identifiers
    .replace(/[\p{Emoji_Presentation}\p{Extended_Pictographic}]/gu, " ")
    // Prevent VoiceBox TTS from ever speaking the wake word or command phrases out loud into the room mic
    .replace(/\bhey[\s,]+jarvis\b/gi, "the wake phrase")
    .replace(/\bjarvis\b/gi, "the wake word")
    .replace(/\bsend[\s,]+(prompt|that|it|message)\b/gi, "the send phrase")
    .replace(/\bprompt[\s,]+this\b/gi, "the send phrase")
    .replace(/\bstop(?:[\s,]+(?:it|that|talking|speaking|listening|dictation))?\b/gi, "the pause command")
    .replace(/\b(scratch|undo|delete|erase)[\s,]+(that|last|all)\b/gi, "the undo phrase")
    .replace(/\bclear[\s,]+(draft|all|text|box)\b/gi, "the clear phrase")
    .replace(/[*_~>|]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  speechCacheRaw = raw;
  speechCachePlain = plain;
  return plain;
}

function endsSentence(text: string, index: number, flush: boolean): boolean {
  const mark = text[index];
  if (mark !== "." && mark !== "!" && mark !== "?" && mark !== ":" && mark !== ";") return false;
  const prev = text[index - 1] ?? "";
  const next = text[index + 1] ?? "";
  // 1.25, or a streamed "1." whose next digit has not arrived yet, or "127.0.0.1:17494"
  if ((mark === "." || mark === ":") && /\d/.test(prev) && (/\d/.test(next) || (next === "" && !flush))) return false;
  if (next !== "" && !/\s/.test(next)) return false;
  return text.slice(0, index).trim().length >= 2;
}

export function takeSentences(fresh: string, flush: boolean): string[] {
  const out: string[] = [];
  let rest = fresh.trimStart();
  while (rest.length >= 12) {
    let cut = -1;
    for (let i = 0; i < rest.length; i++) {
      if (!endsSentence(rest, i, flush)) continue;
      cut = i + 1;
      while (rest[cut] === " ") cut++;
      break;
    }
    if (cut === -1) break;
    out.push(rest.slice(0, cut).trim());
    rest = rest.slice(cut).trimStart();
  }
  if (flush && rest.length >= 8) {
    out.push(rest.trim());
  }
  return out;
}

let cachedProfileId = "";
let cachedProfileName = "";

async function profileId(): Promise<string | undefined> {
  const name = profileName();
  if (!name) return undefined;
  if (cachedProfileId && cachedProfileName === name) return cachedProfileId;
  const res = await fetch(`${apiBase()}/profiles`);
  const rows: unknown = await res.json().catch(() => null);
  if (!Array.isArray(rows)) return undefined;
  for (const row of rows) {
    if (!row || typeof row !== "object" || !("name" in row) || !("id" in row)) continue;
    if (row.name === name && typeof row.id === "string") {
      cachedProfileName = name;
      cachedProfileId = row.id;
      return row.id;
    }
  }
  return undefined;
}

const SPEECH_LOG_LIMIT = 1_048_576;

export function rotateLogFile(file: string, limitBytes: number): boolean {
  let size = 0;
  try {
    size = fs.statSync(file).size;
  } catch {
    return false;
  }
  if (size <= limitBytes) return false;
  const backup = `${file}.1`;
  try {
    fs.rmSync(backup, { force: true });
    fs.renameSync(file, backup);
  } catch {
    return false;
  }
  return true;
}

export function refusalHold(now: number, retryAt: number): boolean {
  return now < retryAt;
}

// Transport-level failures all mean "VoiceBox is not reachable right now":
// ECONNREFUSED when nothing is listening, ECONNRESET when a keep-alive
// connection dies mid-request, ETIMEDOUT/ENOTFOUND for the rest. All of them
// must hold the sentence instead of losing it. Node 26's fetch wraps a peer
// that accepts the connection and then closes the socket before responding
// (the VoiceBox GUI dying mid-generation) as TypeError("fetch failed") with
// cause SocketError("other side closed", code UND_ERR_SOCKET) — none of the
// classic errno strings appear, so that shape is matched explicitly.
export function isConnectionRefusal(err: unknown): boolean {
  const parts = [String(err)];
  if (err && typeof err === "object" && "cause" in err) parts.push(String((err as { cause?: unknown }).cause));
  const text = parts.join(" ");
  return (
    text.includes("ECONNREFUSED") ||
    text.includes("ECONNRESET") ||
    text.includes("ETIMEDOUT") ||
    text.includes("ENOTFOUND") ||
    text.includes("Unable to connect") ||
    text.includes("other side closed") ||
    text.includes("UND_ERR_SOCKET") ||
    text.includes("socket hang up")
  );
}

export function speechLogRecord(
  event: string,
  text: string,
  extra: Record<string, unknown> = {},
  includeText = process.env.OMP_VOICE_LOG_TEXT === "1",
): Record<string, unknown> {
  const record: Record<string, unknown> = { t: new Date().toISOString(), event, chars: text.length, ...extra };
  if (includeText) record.text = text;
  return record;
}

function logSpeech(event: string, text: string, extra: Record<string, unknown> = {}): void {
  try {
    const dir = voiceStateDir();
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const file = path.join(dir, "speech.log");
    rotateLogFile(file, SPEECH_LOG_LIMIT);
    const fd = fs.openSync(file, "a", 0o600);
    try {
      fs.writeSync(fd, `${JSON.stringify(speechLogRecord(event, text, extra))}\n`);
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    // ignore
  }
}

// Exported so the memory-deferral contract (waitForHeadroom gating the HTTP
// call) is testable against a mock VoiceBox without re-implementing generate.
export async function generate(
  text: string,
  epoch: number,
): Promise<GenResult> {
  if (epoch !== session.speechEpoch) {
    logSpeech("dropped", text, { reason: "epoch" });
    return undefined;
  }
  const now = Date.now() / 1000;
  if (refusalHold(now, voiceboxRetryAt)) {
    logOnce("voicebox-refused", "VoiceBox refused; speech request held");
    logSpeech("deferred", text, { reason: "voicebox-refused" });
    return { deferred: true };
  }
  const headroom = await waitForHeadroom();
  if (!headroom.ok) {
    // The reply text is still on screen; only the utterance is skipped so the
    // TTS weights do not push the machine over the guardian's kill line. The
    // retry timer speaks it when the guardian reports headroom again.
    logSpeech("deferred", text, { headroomGiB: headroom.headroomGiB, waitedMs: headroom.waitedMs });
    return { deferred: true };
  }
  if (epoch !== session.speechEpoch) {
    logSpeech("dropped", text, { reason: "epoch" });
    return undefined;
  }
  const controller = new AbortController();
  session.activeAbort = controller;
  let watchdogFired = false;
  const timeoutMs = ttsTimeoutMs();
  const timer = setTimeout(() => {
    watchdogFired = true;
    controller.abort();
  }, timeoutMs);
  try {
    const id = await profileId();
    if (!id || epoch !== session.speechEpoch) {
      logSpeech("dropped", text, { reason: id ? "epoch" : "profile" });
      return undefined;
    }
    logSpeech("requested", text);
    // Use /generate/stream directly to eliminate 200ms polling latency + SQLite history churn
    const requestStream = (modelSize: "0.6B" | "1.7B") =>
      fetch(`${apiBase()}/generate/stream`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          profile_id: id,
          text,
          language: "en",
          engine: "qwen",
          model_size: modelSize,
          personality: false,
          crossfade_ms: 25,
        }),
        signal: controller.signal,
      });
    const wanted = ttsModelSize();
    let res = await requestStream(wanted);
    if (res.status === 400 && /not downloaded/i.test(await res.clone().text())) {
      // VoiceBox lost the pinned tier from its cache. Speaking on the other
      // tier beats holding every sentence until DEFER_EXPIRY_MS drops it.
      const other = wanted === "0.6B" ? "1.7B" : "0.6B";
      logOnce("voicebox-tier-missing", `VoiceBox has no ${wanted} model; speaking on ${other}`);
      res = await requestStream(other);
    }
    if (!res.ok) {
      // A live but unhealthy VoiceBox (e.g. 500 with the TTS model unloaded)
      // is the same speech-loss problem as a dead one: hold the sentence and
      // let the retry timer try again, bounded by DEFER_EXPIRY_MS.
      logSpeech("deferred", text, { reason: "http", status: res.status });
      return { deferred: true };
    }
    const arrayBuf = await res.arrayBuffer();
    if (epoch !== session.speechEpoch) {
      logSpeech("dropped", text, { reason: "epoch" });
      return undefined;
    }
    if (arrayBuf.byteLength < 100) {
      // A live but unhealthy VoiceBox can answer 200 with a truncated payload
      // (model unloaded mid-stream). That is the same speech-loss problem as a
      // 500: hold the sentence, retry on the timer (which already paces every
      // 5 s), and expire after DEFER_EXPIRY_MS. The connection-refusal hold
      // window is not armed here because the service is reachable.
      logSpeech("deferred", text, { reason: "short-audio", bytes: arrayBuf.byteLength });
      return { deferred: true };
    }
    const clipNo = ++session.clipSeq;
    const wavPath = path.join(sessionClipDir(), `clip-${clipNo}.wav`);
    const wavBytes = Buffer.from(arrayBuf);
    const reference = wavReference(wavBytes, wavPath);
    if (!reference || reference.frames < Math.floor(reference.sample_rate * 0.1)) {
      // A 200 whose body is not playable PCM (error JSON, truncated header,
      // or a valid header with effectively no audio) is the same speech-loss
      // class as a 500: afplay would fail or play silence and the sentence
      // would be counted as delivered. Hold it for the retry chain instead.
      logSpeech("deferred", text, { reason: "invalid-audio", bytes: wavBytes.byteLength });
      return { deferred: true };
    }
    const fd = fs.openSync(wavPath, "w", 0o600);
    try {
      fs.writeSync(fd, wavBytes);
    } finally {
      fs.closeSync(fd);
    }
    logSpeech("generated", text, {
      bytes: wavBytes.byteLength,
      wav: path.basename(wavPath),
      reference: reference ? { sample_rate: reference.sample_rate, channels: reference.channels, frames: reference.frames } : null,
    });
    voiceboxRetryAt = 0;
    session.loggedOnce.delete("voicebox-refused");
    return { clip: { wav: wavPath, sentence: text, clip: clipNo, reference } };
  } catch (err) {
    if (isConnectionRefusal(err)) {
      voiceboxRetryAt = now + VOICEBOX_REFUSAL_SECONDS;
      logSpeech("deferred", text, { reason: "connection-refused" });
      return { deferred: true };
    }
    if (err instanceof Error && err.name === "AbortError") {
      // Two sources of abort: the watchdog (VoiceBox hung mid-stream) and a
      // real stop/barge-in. A watchdog abort on the current reply is a
      // transient failure like a 500: hold the sentence for the retry chain.
      // An abort because the reply was replaced is an intentional drop.
      if (watchdogFired && epoch === session.speechEpoch) {
        logSpeech("deferred", text, { reason: "generation-timeout", timeoutMs });
        return { deferred: true };
      }
      logSpeech("dropped", text, { reason: watchdogFired ? "epoch" : "abort" });
      return undefined;
    }
    logSpeech("failed", text, { reason: String(err) });
    return undefined;
  } finally {
    clearTimeout(timer);
    if (session.activeAbort === controller) session.activeAbort = null;
  }
}

// The controller refreshes listening.json while Handy records (wake dictation
// or fn held). Starting a clip then puts the reply into the user's transcript.
function userIsTalking(): boolean {
  try {
    const raw = fs.readFileSync(path.join(os.homedir(), ".local", "state", "omp-voice", "listening.json"), "utf8");
    const parsed: unknown = JSON.parse(raw);
    const until = parsed && typeof parsed === "object" && "until" in parsed ? Number(parsed.until) : 0;
    return Date.now() / 1000 < until;
  } catch {
    return false;
  }
}

async function play(
  clip: { wav: string; sentence: string; clip: number; reference?: { sample_rate: number; channels: number; frames: number; wav: string } | null },
  epoch: number,
): Promise<{ heard: boolean } | undefined> {
  if (epoch !== session.speechEpoch) {
    try {
      fs.unlinkSync(clip.wav);
    } catch {
      // ignore
    }
    return;
  }
  session.isSpeaking = true;
  const { promise, resolve } = Promise.withResolvers<void>();
  if (epoch !== session.speechEpoch || userIsTalking()) {
    if (epoch === session.speechEpoch) logSpeech("dropped", clip.sentence, { reason: "listening" });
    session.isSpeaking = false;
    try {
      fs.unlinkSync(clip.wav);
    } catch {
      // ignore
    }
    return;
  }
  // voice-play reads the controller's stream-gain file, so ducking a reply
  // never changes the macOS master volume or any other app's level.
  const child = spawn(
    path.join(os.homedir(), ".local", "bin", "voice-play"),
    [clip.wav, "--speed", String(session.playbackRate)],
    { stdio: "ignore" },
  );
  if (epoch !== session.speechEpoch) {
    try {
      child.kill("SIGKILL");
    } catch {
      // ignore
    }
    session.isSpeaking = false;
    try {
      fs.unlinkSync(clip.wav);
    } catch {
      // ignore
    }
    return;
  }
  session.activeAfplay = child;
  session.activeTurn = epoch;
  session.activeClip = clip.clip;
  try {
    commitBegin(
      voiceStateDir(),
      String(process.pid),
      epoch,
      clip.clip,
      process.pid,
      child.pid,
      Date.now() / 1000,
      clip.reference,
      session.playbackRate,
    );
  } catch (err) {
    logOnce("tts-playing-write", err);
  }
  let settled = false;
  let spawnError = false;
  let watchdogFired = false;
  let exitCode: number | null = null;
  let exitSignal: string | null = null;
  const finish = (code?: number | null, signal?: NodeJS.Signals | null) => {
    if (typeof code === "number") exitCode = code;
    if (signal) exitSignal = signal;
    if (settled) return;
    settled = true;
    resolve();
  };
  const watchdog = setTimeout(() => {
    watchdogFired = true;
    try {
      child.kill("SIGKILL");
    } catch {
      // ignore
    }
    finish(null, "SIGKILL");
  }, playWatchdogMs());
  child.on("exit", (code, signal) => finish(code, signal));
  child.on("close", (code, signal) => finish(code, signal));
  child.on("error", () => {
    spawnError = true;
    finish();
  });
  await promise;
  let heard = false;
  if (epoch === session.speechEpoch) {
    // A watchdog kill means the player hung: the sentence was never heard and
    // must stay recoverable, exactly like a failed spawn. A barge-in kill
    // (signal without the watchdog) still counts as heard.
    heard = playbackHeard(exitCode, exitSignal, spawnError) && !watchdogFired;
    if (heard) commitSpoken(clip.sentence);
    else releaseUnspoken(clip.sentence);
  }
  clearTimeout(watchdog);
  if (session.activeAfplay === child) {
    session.activeAfplay = null;
    session.isSpeaking = false;
    try {
      commitEnd(voiceStateDir(), String(process.pid), epoch, clip.clip, Date.now() / 1000);
    } catch (err) {
      logOnce("tts-playing-write", err);
    }
    if (session.activeTurn === epoch && session.activeClip === clip.clip) {
      session.activeTurn = 0;
      session.activeClip = 0;
    }
  }
  try {
    fs.unlinkSync(clip.wav);
  } catch {
    // ignore
  }
  return { heard };
}

function speakChunk(
  speak: string,
  epoch: number,
  gen: ClipGenerator,
  player: ClipPlayer,
  at: number = Date.now(),
): Promise<boolean> {
  session.spoken.add(speak);
  session.inflight.push(speak);
  session.spokenText = [...session.committed, ...session.inflight].join(" ");
  const ready = session.genTail.then(() => gen(speak, epoch));
  session.genTail = ready.then(() => undefined);
  const done = session.playTail.then(async () => {
    const result = await ready;
    if (result?.clip) {
      const played = await player(result.clip, epoch);
      if (played && played.heard === false && epoch === session.speechEpoch) {
        // Nothing came out of the player (it hung, exited with an error, or
        // failed to spawn): hold the sentence in the retry chain exactly like
        // a hung generation, keeping the FIRST deferral time so the 120 s
        // expiry bounds retries against a permanently broken player.
        session.deferred.push({ text: speak, epoch, at });
        startDeferredRetry();
        logSpeech("deferred", speak, { reason: "player-failure", timeoutMs: playWatchdogMs() });
        return true;
      }
      return false;
    }
    if (epoch === session.speechEpoch) {
      // Never counted as spoken: the barge-in rollback and dedupe logic must be
      // able to say this sentence later.
      releaseUnspoken(speak);
      if (result?.deferred) {
        // `at` is the first time this sentence was held, not the time of the
        // latest failed attempt: re-deferring must not reset the expiry clock,
        // or a permanently unreachable VoiceBox retries a sentence forever.
        session.deferred.push({ text: speak, epoch, at });
        startDeferredRetry();
        return true;
      }
    }
    return false;
  });
  session.playTail = done.then(() => undefined);
  return done;
}

export function enqueue(sentence: string, gen: ClipGenerator = generate, player: ClipPlayer = play): void {
  const chunks = [...session.committed, ...session.inflight];
  const speak = speechAfterSpoken(chunks, sentence);
  if (!speak || isSpokenChunk(chunks, speak) || isSpokenChunk(chunks, sentence)) return;
  if (session.deferred.length > 0) {
    // An earlier sentence of this reply is still held. Holding this one behind
    // it keeps the reply in its original order when the service recovers.
    if (!session.deferred.some((item) => item.text === speak && item.epoch === session.speechEpoch)) {
      session.deferred.push({ text: speak, epoch: session.speechEpoch, at: Date.now() });
      startDeferredRetry();
    }
    return;
  }
  speakChunk(speak, session.speechEpoch, gen, player);
}

/**
 * Re-speak sentences the guardian deferred, oldest first. Sentences are dropped
 * when the reply they belong to is gone (epoch changed) or pressure has lasted
 * longer than DEFER_EXPIRY_MS. The pass stops at the first sentence that is
 * still held: nothing behind it may play out of order. Returns how many
 * sentences were handed back to the TTS pipeline.
 */
export async function retryDeferredSpeech(
  gen: ClipGenerator = generate,
  player: ClipPlayer = play,
  now: number = Date.now(),
): Promise<number> {
  if (session.deferred.length === 0) return 0;
  const pending = session.deferred.slice();
  session.deferred.length = 0;
  let retried = 0;
  for (let i = 0; i < pending.length; i++) {
    const item = pending[i];
    if (item.epoch !== session.speechEpoch) {
      logSpeech("dropped", item.text, { reason: "defer-stale" });
      continue;
    }
    if (now - item.at > DEFER_EXPIRY_MS) {
      session.expiredSpeech++;
      logSpeech("dropped", item.text, { reason: "defer-expired" });
      continue;
    }
    const chunks = [...session.committed, ...session.inflight];
    const speak = speechAfterSpoken(chunks, item.text);
    if (!speak || isSpokenChunk(chunks, speak)) continue;
    const deferredAgain = await speakChunk(speak, item.epoch, gen, player, item.at);
    retried++;
    if (deferredAgain) {
      // Keep the remainder queued behind the held sentence so the reply
      // replays on the next retry tick in its original order.
      session.deferred.push(...pending.slice(i + 1));
      break;
    }
  }
  return retried;
}

/**
 * Speech state for the status surfaces. Silence during an outage or a guardian
 * voice-shed must be explainable: `deferred` counts sentences currently held,
 * `deferredOldestAgeMs` how long the oldest has waited, and `expiredSpeech`
 * counts sentences that expired unspoken in this session — text on screen that
 * was never spoken.
 */
export function currentSpeechStatus(): {
  speaking: boolean;
  deferred: number;
  deferredOldestAgeMs: number;
  expiredSpeech: number;
} {
  const oldest = session.deferred.reduce(
    (min, item) => Math.min(min, item.at),
    Number.POSITIVE_INFINITY,
  );
  return {
    speaking: session.isSpeaking || session.activeAfplay !== null,
    deferred: session.deferred.length,
    deferredOldestAgeMs: Number.isFinite(oldest) ? Date.now() - oldest : 0,
    expiredSpeech: session.expiredSpeech,
  };
}

let retryTimer: ReturnType<typeof setTimeout> | null = null;

// One-shot reschedule: each deferral arms the next attempt. If a retry defers
// again, speakChunk arms it once more; if it succeeds the chain ends by itself,
// so no timer outlives the deferrals.
function startDeferredRetry(): void {
  if (retryTimer) return;
  retryTimer = setTimeout(() => {
    retryTimer = null;
    void retryDeferredSpeech();
  }, DEFER_RETRY_MS);
}

export function stopDeferredRetry(): void {
  if (retryTimer) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
}

export function currentDeferred(): DeferredSpeech[] {
  return [...session.deferred];
}

export function speechSettled(): Promise<void> {
  return session.playTail;
}

export function currentSpokenText(): string {
  return session.spokenText;
}

const VOICE_SYSTEM_INSTRUCTION = `
<voice-output-contract>
Your response will be read aloud by VoiceBox TTS while the user is away from the screen, AND displayed in the terminal.
- Keep your normal detailed visual response (tables, file paths, code blocks, timestamps) on screen as usual.
- Whenever your reply contains tables, file paths, shell commands, code blocks, timestamps, or more than 3 sentences, START your reply with a **Voice:** line (1–3 natural, conversational sentences summarizing the takeaway in plain human English with zero file paths, zero commands, zero timestamps, and zero symbols):
  **Voice:** <concise human-friendly spoken summary>
- The VoiceBox TTS engine automatically reads ONLY the **Voice:** summary when present, while leaving the full technical details below it on screen.
</voice-output-contract>`.trim();

function push(message: unknown, flush: boolean): void {
  const raw = textBlocks(message).join("\n");
  // If the assistant started with "**Voice:** ...", wait until that paragraph finishes (newline or flush)
  // and speak ONLY the Voice summary so tables/commands below it are never read aloud!
  const hasVoiceHeader = /(?:^|\n)\s*(?:\*\*|__)?(?:🔊\s*)?(?:Voice|Spoken|Audio\s+summary)(?:\*\*|__)?\s*:/i.test(raw);
  if (hasVoiceHeader && !flush) {
    const afterHeader = raw.split(/(?:^|\n)\s*(?:\*\*|__)?(?:🔊\s*)?(?:Voice|Spoken|Audio\s+summary)(?:\*\*|__)?\s*:/i)[1] ?? "";
    if (!afterHeader.includes("\n")) {
      // Wait until the single-paragraph **Voice:** line completes before synthesizing it
      return;
    }
  }
  const plain = forSpeech(raw);
  if (!plain) return;
  const key = messageKey(message);
  if (beginReplyStopsPlayback(session.replyKey, key, session.lastPlain, plain)) {
    // A different reply. Stop the old clip and forget its chunks so a repeated
    // sentence can be spoken. The same message id, or a new id whose words
    // extend the reply already playing, leaves that clip alone. A period in
    // "I will leave." must not make "I will leave the player." look new.
    stopPlayback();
    session.spoken.clear();
    session.committed.length = 0;
    session.inflight.length = 0;
    session.spokenText = "";
    session.queued = "";
    session.droppedPlain = null;
  }
  if (key) session.replyKey = key;
  if (continuesDroppedReply(session.droppedPlain, plain)) return;
  session.lastPlain = plain;
  if (session.queued && !plain.startsWith(session.queued)) {
    // forSpeech rewrites command words as the message grows, so the normalized
    // text no longer starts with what we already queued. Keep the spoken chunks.
    // Clearing them here replayed the reply.
    session.queued = queuedAfterRewrite(session.queued, session.spokenText, plain);
  }
  const base = session.queued.length;
  const fresh = plain.slice(base);
  const rawSentences = takeSentences(fresh, flush);
  if (rawSentences.length === 0) return;

  // Coalesce consecutive ready sentences into up to ~200 chars, EXCEPT only emit a coalesced group
  // once the NEXT sentence after it has also started/completed (or on flush=true), so a group's text
  // NEVER grows on subsequent streaming deltas (which previously caused "A" then "A B" to both play!).
  let consumedLen = 0;
  let rest = fresh.trimStart();
  const leadingWs = fresh.length - rest.length;
  consumedLen += leadingWs;

  let group = "";
  let groupEndOffset = consumedLen;

  for (let i = 0; i < rawSentences.length; i++) {
    const s = rawSentences[i]!;
    const at = rest.indexOf(s);
    if (at < 0) break;
    const afterSentenceOffset = groupEndOffset + at + s.length;
    const trailing = rest.slice(at + s.length);
    const wsAfter = trailing.length - trailing.trimStart().length;
    const nextOffset = afterSentenceOffset + wsAfter;

    const targetMax = session.spoken.size === 0 ? 85 : 190;
    if (!group) {
      group = s;
      groupEndOffset = nextOffset;
    } else if (group.length + 1 + s.length <= targetMax) {
      group = `${group} ${s}`;
      groupEndOffset = nextOffset;
    } else {
      enqueue(group);
      session.queued = plain.slice(0, base + groupEndOffset);
      group = s;
      groupEndOffset = nextOffset;
    }
    rest = trailing.trimStart();
  }

  if (group) {
    // Wait for the next sentence or the end of the message. Speaking the first
    // short sentence immediately is what said "I will leave" and then said
    // "I will leave the player" when that sentence grew.
    if (flush || group.length >= 110) {
      enqueue(group);
      session.queued = plain.slice(0, base + groupEndOffset);
    }
  }
}

type VoiceUiCtx = {
  hasUI?: boolean;
  isIdle?: () => boolean;
  abort?: () => void;
  ui?: {
    getEditorText?: () => string;
    setEditorText?: (text: string) => void;
    notify?: (message: string, level?: string) => void;
    setStatus?: (key: string, text: string | undefined) => void;
  };
};

export default function voiceboxSpeech(pi: {
  on: (event: string, handler: (event: unknown, ctx?: VoiceUiCtx) => void) => void;
  sendUserMessage?: (content: string, options?: { deliverAs?: "steer" | "followUp" }) => void;
  registerCommand?: (
    name: string,
    spec: { description: string; handler: (args: string, ctx: VoiceUiCtx) => Promise<void> | void },
  ) => void;
}): void {
  let latestCtx: VoiceUiCtx | undefined;
  // Task subagents load this extension in the same process. Only the session
  // with a UI owns the bridge, the registry file, and the speaker; otherwise a
  // subagent rebinds the bridge and the user's voice lands in the subagent.
  let inert = false;
  let server: http.Server | undefined;
  let humanizeMode = false;
  const draftHistory: string[] = [];
  const registryFile = path.join(
    os.homedir(),
    ".local",
    "state",
    "omp-voice",
    "sessions",
    `${process.pid}.json`,
  );
  const clearSessionRegistry = () => {
    try {
      fs.unlinkSync(registryFile);
    } catch {
      // ignore
    }
    if (clipDir) {
      try {
        fs.rmSync(clipDir, { recursive: true, force: true });
      } catch {
        // ignore
      }
      clipDir = undefined;
    }
  };
  const sessionTty = (): string | null => {
    try {
      const dest = fs.readlinkSync("/dev/fd/0");
      return dest.startsWith("/dev/tty") ? dest : null;
    } catch {
      return null;
    }
  };

  void fetch(`${apiBase()}/settings/generation`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ autoplay_on_generate: false }),
  }).catch(() => undefined);

  const bridgeToken = newBridgeToken();
  let lastWakeAt = 0;

  const applyTranscript = (text: string, wake: boolean, literal = false): TranscriptAction => {
    if (wake) lastWakeAt = Date.now();
    const wakeActive = wake || Date.now() - lastWakeAt <= WAKE_GATE_MS;
    const currentDraft = latestCtx?.ui?.getEditorText?.() ?? "";
    const baseDraft = deduplicateHandyPaste(currentDraft, text);
    const prevDraft = draftHistory.length > 0 ? draftHistory[draftHistory.length - 1] : "";
    const { result, nextEditorText, submitText } = parseVoiceTranscript(text, currentDraft, prevDraft, { wakeActive, literal });
    if (result.action === "appended") {
      draftHistory.push(baseDraft);
      if (draftHistory.length > 30) draftHistory.shift();
      latestCtx?.ui?.setEditorText?.(nextEditorText);
    } else if (result.action === "scratched") {
      if (draftHistory.length > 0 && nextEditorText === prevDraft) {
        draftHistory.pop();
      }
      latestCtx?.ui?.setEditorText?.(nextEditorText);
    } else if (result.action === "cleared") {
      draftHistory.length = 0;
      latestCtx?.ui?.setEditorText?.("");
    } else if (result.action === "paused" || result.action === "cancelled") {
      latestCtx?.ui?.setEditorText?.(nextEditorText);
    } else if (result.action === "sent") {
      if (submitText && typeof pi.sendUserMessage === "function") {
        // Mid-turn, a plain send is dropped: deliver it as a steer so the
        // running agent sees it now. Clear the editor only once it is sent.
        const busy = !(latestCtx?.isIdle?.() ?? true);
        try {
          pi.sendUserMessage(submitText, busy ? { deliverAs: "steer" } : undefined);
        } catch (err) {
          logOnce("voice-send", `voice send failed, draft kept: ${String(err)}`);
          latestCtx?.ui?.setEditorText?.(submitText);
          return result;
        }
      }
      draftHistory.length = 0;
      latestCtx?.ui?.setEditorText?.("");
    }
    return result;
  };

  const startBridgeServer = () => {
    if (server) return;
    server = createBridgeServer(
      {
        status: () => {
          const draft = latestCtx?.ui?.getEditorText?.() ?? "";
          const idle = latestCtx?.isIdle?.() ?? true;
          return {
            ok: true,
            version: 2,
            pid: process.pid,
            ...currentSpeechStatus(),
            agentBusy: !idle,
            draft,
            draftLength: draft.length,
          };
        },
        transcript: (text, wake, literal) => applyTranscript(text, wake, literal),
        takeover: () => {
          bargeIn();
          if (server) {
            try {
              server.close();
            } catch {
              // ignore
            }
            server = undefined;
          }
          return { ok: true, releasedBy: process.pid };
        },
        bargeIn: (body) => {
          let abortAgent = false;
          try {
            const parsed = JSON.parse(body || "{}") as { abortAgent?: boolean };
            abortAgent = Boolean(parsed.abortAgent);
          } catch {
            // ignore
          }
          const stopped = bargeIn();
          let abortedTurn = false;
          if (abortAgent && latestCtx?.isIdle && !latestCtx.isIdle()) {
            try {
              latestCtx.abort?.();
              abortedTurn = true;
            } catch {
              // ignore
            }
          }
          return { ok: true, stopped, abortedTurn };
        },
      },
      bridgeToken,
    );
    server.on("error", () => {
      clearSessionRegistry();
    });
    server.listen(0, BRIDGE_HOST, () => {
      const addr = server.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      boundBridgePort = port;
      fs.mkdirSync(path.dirname(registryFile), { recursive: true, mode: 0o700 });
      fs.chmodSync(path.dirname(registryFile), 0o700);
      // The token is the bridge's only credential: registry dir 0700, file 0600.
      const fd = fs.openSync(registryFile, "w", 0o600);
      try {
        fs.writeSync(
          fd,
          JSON.stringify({
            pid: process.pid,
            port,
            token: bridgeToken,
            tty: sessionTty(),
            startedAt: Date.now() / 1000,
          }),
        );
      } finally {
        fs.closeSync(fd);
      }
      server.unref();
    });
  };

  pi.on("session_start", (_event, ctx) => {
    if (ctx?.hasUI === false) {
      inert = true;
      return;
    }
    latestCtx = ctx;
    startBridgeServer();
    const child = spawn(
      `${os.homedir()}/.local/bin/omp-voice-controller`,
      ["start"],
      { stdio: "ignore", detached: true },
    );
    child.unref();
  });

  pi.on("session_shutdown", () => {
    if (inert) return;
    bargeIn();
    clearSessionRegistry();
    if (server) {
      try {
        server.close();
      } catch {
        // ignore
      }
      server = undefined;
    }
  });

  pi.on("before_agent_start", (event, ctx) => {
    if (inert) return undefined;
    if (ctx) latestCtx = ctx;
    // A new user prompt supersedes any previous reply still playing or queued.
    stopPlayback();
    if (humanizeMode && event && typeof event === "object" && "systemPrompt" in event && Array.isArray(event.systemPrompt)) {
      return {
        systemPrompt: [...(event.systemPrompt as string[]), VOICE_SYSTEM_INSTRUCTION],
      };
    }
    return undefined;
  });

  pi.on("turn_start", (_event, ctx) => {
    if (inert) return;
    if (ctx) latestCtx = ctx;
    onTurnStart();
  });

  // If any assistant speech occurs while Handy is recording in DICTATING, silence it immediately!
  let dictatingCacheAt = 0;
  let dictatingCache = false;
  const isControllerDictating = (): boolean => {
    const now = Date.now();
    if (now - dictatingCacheAt < 200) return dictatingCache;
    dictatingCacheAt = now;
    try {
      const ctrlPath = path.join(os.homedir(), ".local", "state", "omp-voice", "status.json");
      if (!fs.existsSync(ctrlPath)) {
        dictatingCache = false;
        return false;
      }
      const parsed = JSON.parse(fs.readFileSync(ctrlPath, "utf8")) as { state?: string; updated_at?: number };
      dictatingCache = parsed.state === "DICTATING" && Date.now() / 1000 - (parsed.updated_at ?? 0) < 60;
      return dictatingCache;
    } catch (err) {
      logOnce("status-read", err);
      dictatingCache = false;
      return false;
    }
  };

  pi.on("message_update", (event, ctx) => {
    if (inert) return;
    if (ctx) latestCtx = ctx;
    if (isControllerDictating()) return;
    if (!event || typeof event !== "object" || !("message" in event)) return;
    const kind =
      "assistantMessageEvent" in event &&
      event.assistantMessageEvent &&
      typeof event.assistantMessageEvent === "object" &&
      "type" in event.assistantMessageEvent
        ? String(event.assistantMessageEvent.type)
        : "";
    if (kind === "thinking_delta" || kind === "thinking_end" || kind === "toolcall_delta" || kind === "text_end") return;
    push(event.message, false);
  });

  pi.on("message_end", (event, ctx) => {
    if (inert) return;
    if (ctx) latestCtx = ctx;
    if (isControllerDictating()) return;
    if (!event || typeof event !== "object" || !("message" in event)) return;
    const message = event.message;
    if (!message || typeof message !== "object" || !("role" in message) || message.role !== "assistant") return;
    push(message, true);
  });

  if (typeof pi.registerCommand === "function") {
    pi.registerCommand("voice", {
      description: "Control OMP hands-free voice loop (status | stop-tts | send)",
      handler: async (args, ctx) => {
        latestCtx = ctx;
        const sub = args.trim().toLowerCase();
      if (sub === "start") {
          const child = spawn(
            `${os.homedir()}/.local/bin/omp-voice-controller`,
            ["start"],
            { stdio: "ignore", detached: true },
          );
          child.unref();
          ctx.ui?.notify?.("Started OMP Voice Controller ('Hey Jarvis' -> 5s pause -> 'send prompt').", "info");
          return;
        }
        if (sub === "stop-daemon") {
          const child = spawn(
            `${os.homedir()}/.local/bin/omp-voice-controller`,
            ["stop"],
            { stdio: "ignore", detached: true },
          );
          child.unref();
          ctx.ui?.notify?.("Stopped OMP Voice Controller daemon.", "info");
          return;
        }
        if (sub === "stop" || sub === "stop-tts" || sub === "barge-in") {
          const stopped = bargeIn();
          ctx.ui?.notify?.(stopped ? "Stopped VoiceBox speech." : "VoiceBox was not speaking.", "info");
          return;
        }
        if (sub === "scratch" || sub === "undo") {
          const out = applyTranscript("scratch that");
          ctx.ui?.notify?.(`Scratched last chunk (draft is now ${out.draft.length} chars).`, "info");
          return;
        }
        if (sub === "clear") {
          applyTranscript("clear draft");
          ctx.ui?.notify?.("Cleared editor draft.", "info");
          return;
        }
        if (sub === "send") {
          const draft = (ctx.ui?.getEditorText?.() ?? "").trim();
          if (!draft) {
            ctx.ui?.notify?.("Draft is empty.", "warning");
            return;
          }
          ctx.ui?.setEditorText?.("");
          pi.sendUserMessage?.(draft);
          return;
        }
        if (sub === "human" || sub === "humanize" || sub === "summary" || sub === "concise") {
          humanizeMode = !humanizeMode;
          ctx.ui?.notify?.(
            `Voice humanize/summary mode is now ${humanizeMode ? "ON" : "OFF"} for this session.`,
            "info",
          );
          return;
        }
        if (sub === "human on" || sub === "humanize on" || sub === "summary on") {
          humanizeMode = true;
          ctx.ui?.notify?.("Voice humanize/summary mode enabled for this session.", "info");
          return;
        }
        if (sub === "human off" || sub === "humanize off" || sub === "summary off") {
          humanizeMode = false;
          ctx.ui?.notify?.("Voice humanize/summary mode disabled for this session.", "info");
          return;
        }
        if (sub.startsWith("rate") || sub.startsWith("speed")) {
          const val = Number(sub.split(/\s+/)[1]);
          if (Number.isFinite(val) && val >= 0.7 && val <= 2.0) {
            session.playbackRate = val;
            ctx.ui?.notify?.(`Set VoiceBox playback speed to ${session.playbackRate}x (afplay -r ${session.playbackRate} -q 1).`, "info");
          } else {
            ctx.ui?.notify?.(`Current playback speed: ${session.playbackRate}x. Usage: /voice speed 1.2`, "info");
          }
          return;
        }
        const draft = ctx.ui?.getEditorText?.() ?? "";
        const st = currentSpeechStatus();
        const heldNote = st.deferred > 0
          ? `, held=${st.deferred} (${Math.round(st.deferredOldestAgeMs / 1000)}s oldest)`
          : "";
        const expiredNote = st.expiredSpeech > 0 ? `, expired=${st.expiredSpeech}` : "";
        ctx.ui?.notify?.(
          `OMP Voice Bridge listening on http://${BRIDGE_HOST}:${boundBridgePort} (speaking=${st.speaking}${heldNote}${expiredNote}, rate=${session.playbackRate}x, humanize=${humanizeMode}, draft=${draft.length} chars)`,
          "info",
        );
      },
    });
  }
}
