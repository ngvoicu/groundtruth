// --usage-log: one line per reply with the usage the provider reported, for a cost ledger. Never a header (the key is
// in the headers), never the prompt or the answer: only the model, the status, the usage object as returned, the stop
// reason, and for a refused request the error's type and code and its message with anything key-shaped masked.
// For an aggregator (OpenRouter) also which upstream answered (the reply's `provider`) and the reply's id, and the
// request's per-sample cache key or session id (`sample`), so that each check can be paired with its priming.
// From 0.3.7, given the request's format: a streamed reply is read from its events as the run reads it (its last usage
// object, the model and id it names, an error inside the stream, whether it completed), and every reply's prompt,
// cached and output tokens are written as the run counts them (`tokens`); given the credentials the request carried,
// none of them is ever written, should the reply echo one.

import { type Format, readAnswer, type Usage } from "./formats.ts";

export interface UsageLogOptions {
  /** The request's format: a streamed reply is read from its events, and `tokens` is written. */
  format?: Format;
  /** The credentials the request carried (run.ts secretsOf): replaced by [REDACTED] in anything written. */
  secrets?: readonly string[];
  /** The reply's content-type header: `text/event-stream` marks a stream whatever its body holds. */
  contentType?: string;
}

/**
 * Whether a reply is a server-sent-event stream (from 0.3.7): by its content-type, or by its body, which starts with
 * an SSE field (`data:`, `event:`, `id:`, `retry:`) or comment (`:`). Never by what its events name, so a stream cut
 * off before any usage, model or id is still read as one, and logged as incomplete.
 */
export function isEventStream(text: string, contentType?: string): boolean {
  return /text\/event-stream/i.test(contentType ?? "") || /^(?:(?:data|event|id|retry):|:)/.test(text.trimStart());
}

/** Scrubs OpenRouter user_id fields and raw user_* identifiers from response or error text. */
export function scrubUserIds(text: string): string {
  return text
    .replace(/"user_id"\s*:\s*"[^"]+"/g, '"user_id":"(redacted)"')
    .replace(/\buser_[A-Za-z0-9]{16,}\b/g, "user_(redacted)");
}

function redact(text: string, secrets: readonly string[] = []): string {
  let out = text;
  for (const s of secrets) if (s) out = out.split(s).join("[REDACTED]");
  return maskKeys(scrubUserIds(out));
}

function tokensOf(u: Usage | undefined): Record<string, number> | undefined {
  if (!u) return undefined;
  return {
    prompt: u.promptTokens,
    cached: u.cachedTokens,
    ...(u.outputTokens !== undefined ? { output: u.outputTokens } : {}),
    ...(u.thoughtTokens !== undefined ? { thoughts: u.thoughtTokens } : {}),
  };
}

/** Masks anything shaped like a key in an error message (OpenAI names part of a wrong key in its 401). */
export function maskKeys(text: string): string {
  return text.replace(/\b(sk|rk|pk)-[\w*.-]{4,}/g, "$1-(masked)").replace(/\b[A-Za-z0-9_-]{32,}\b/g, "(masked)");
}

function obj(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined;
}

/**
 * The ledger line for one request: `body` as sent (JSON text), `status` and `text` as answered. `url`, the request's
 * address, names the model where the body does not (generateContent's `/models/<model>:generateContent`, 0.3.6).
 */
export function usageLogLine(label: string, body: string, status: number, text: string, at: Date, url?: string, opts: UsageLogOptions = {}): Record<string, unknown> {
  let model: unknown;
  try {
    model = obj(JSON.parse(body))?.model;
  } catch {
    model = undefined;
  }
  if (model === undefined && url) {
    const m = /\/models\/([^/:?]+):/.exec(url);
    if (m) model = decodeURIComponent(m[1]);
  }
  let sample: unknown;
  try {
    const sent = obj(JSON.parse(body));
    sample = sent?.prompt_cache_key ?? sent?.session_id;
  } catch {
    sample = undefined;
  }
  const line: Record<string, unknown> = { at: at.toISOString(), label, model, ...(typeof sample === "string" ? { sample } : {}), status };
  let reply: Record<string, unknown> | undefined;
  try {
    reply = obj(JSON.parse(text));
  } catch {
    reply = undefined;
  }
  const read = opts.format ? readAnswer(opts.format, text) : undefined;
  if (!reply) {
    if (read?.stream && (isEventStream(text, opts.contentType) || read.usage || read.error || read.model || read.id)) {
      // a streamed reply (SSE), read from its events as the run reads it
      line.stream = true;
      if (read.usageObject) line.usage = read.usageObject;
      const tokens = tokensOf(read.usage);
      if (tokens) line.tokens = tokens;
      if (read.model) line.reply_model = read.model;
      if (read.id) line.reply_id = read.id;
      if (read.error) {
        line.error = { status: read.error.status, ...(read.error.kind ? { kind: read.error.kind } : {}), message: redact(read.error.message, opts.secrets).slice(0, 300) };
      }
      if (!read.completed) line.incomplete = true;
      return line;
    }
    if (status < 200 || status >= 300) line.error = { message: redact(text, opts.secrets).slice(0, 300) };
    else line.note = "reply is not JSON";
    return line;
  }
  const tokens = tokensOf(read?.usage);
  if (tokens) line.tokens = tokens;
  if (read && !read.completed && status >= 200 && status < 300 && !obj(reply.error)) line.incomplete = true;
  // generateContent reports `usageMetadata` and names the model in `modelVersion`, its reply id in `responseId`.
  const usage = obj(reply.usage) ?? obj(obj(reply.response)?.usage) ?? obj(reply.usageMetadata);
  if (usage) line.usage = usage;
  if (reply.model !== undefined) line.reply_model = reply.model;
  else if (typeof reply.modelVersion === "string") line.reply_model = reply.modelVersion;
  if (typeof reply.responseId === "string") line.reply_id = reply.responseId;
  // OpenRouter names the upstream that served the request in `provider`; its id can be looked up later.
  if (typeof reply.provider === "string") line.reply_provider = reply.provider;
  if (typeof reply.id === "string") line.reply_id = reply.id;
  for (const key of ["stop_reason", "status"]) if (typeof reply[key] === "string") line[`reply_${key}`] = reply[key];
  const incomplete = obj(reply.incomplete_details);
  if (incomplete) line.reply_incomplete = incomplete;
  const stopDetails = obj(reply.stop_details);
  if (stopDetails) line.reply_stop_details = stopDetails;
  const error = obj(reply.error);
  if (error) {
    line.error = {
      type: error.type,
      code: error.code,
      // Google's errors name their kind in `status` (RESOURCE_EXHAUSTED, PERMISSION_DENIED).
      ...(typeof error.status === "string" ? { status: error.status } : {}),
      message: typeof error.message === "string" ? redact(error.message, opts.secrets).slice(0, 300) : undefined,
    };
  } else if (read?.error && status >= 200 && status < 300) {
    // a failed answer without an error object: a generateContent finish reason such as SAFETY, a failed interaction
    line.error = { status: read.error.status, ...(read.error.kind ? { kind: read.error.kind } : {}), message: redact(read.error.message, opts.secrets).slice(0, 300) };
  }
  return line;
}
