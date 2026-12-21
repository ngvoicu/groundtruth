// Request builders and usage readers for the five wire formats: Chat Completions, Responses, Anthropic Messages, and
// the Gemini API's generateContent and Interactions.

export type Format = "chat" | "responses" | "messages" | "generate-content" | "interactions";
export const FORMATS: readonly Format[] = ["chat", "responses", "messages", "generate-content", "interactions"];

/**
 * The Gemini API's two formats (from 0.3.6): the key goes in `x-goog-api-key`, and the body carries no field the API
 * does not document (it refuses an unknown one), so never a `prompt_cache_key` or a `session_id`.
 */
export const GOOGLE_FORMATS: readonly Format[] = ["generate-content", "interactions"];
export function isGoogleFormat(format: Format): boolean {
  return GOOGLE_FORMATS.includes(format);
}

/** Thinking levels the Google formats take (`--reasoning`), as Pi names them. */
export const REASONING_LEVELS: readonly string[] = ["minimal", "low", "medium", "high", "xhigh"];

/**
 * The headers that carry the key: `x-goog-api-key` alone on the Google formats (as Google's SDK and Provimux's Gemini
 * executor send it), otherwise `Authorization: Bearer` and `x-api-key` both.
 */
export function keyHeaders(format: Format, key: string): Record<string, string> {
  return isGoogleFormat(format) ? { "x-goog-api-key": key } : { authorization: `Bearer ${key}`, "x-api-key": key };
}

export interface BuildOptions {
  model: string;
  prefix: string;
  /** Explicit cache lifetime for an Anthropic-style marker, e.g. "5m" or "1h". */
  ttl?: string;
  /** Max output tokens. OpenAI's Responses API requires at least 16. */
  maxOutput: number;
  stream: boolean;
  /** Extra top-level body fields, merged last (e.g. {"prompt_cache_options": {"ttl": "12h"}}). */
  bodyExtra?: Record<string, unknown>;
  /**
   * `prompt_cache_key` for chat/responses. OpenAI-style backends route requests with the same key to the same
   * cache; real clients (Codex, pi) send one per conversation, so the probe sends one per sample.
   */
  cacheKey?: string;
  /** OpenRouter-style `session_id` (sticky routing key) for chat/responses/messages. */
  sessionId?: string;
  /**
   * Thinking level on the Google formats (one of REASONING_LEVELS): `generationConfig.thinkingConfig.thinkingLevel`
   * in upper case on generate-content, `generation_config.thinking_level` in lower case on interactions, as Pi sends
   * them. Unset: none sent, the model's default.
   */
  reasoning?: string;
}

export interface ProbeRequest {
  path: string;
  headers: Record<string, string>;
  body: Record<string, unknown>;
}

export interface Usage {
  /** All prompt tokens of the request: uncached + cache reads + cache writes. */
  promptTokens: number;
  /** Prompt tokens served from cache. A missing field counts as 0. */
  cachedTokens: number;
  /** Output tokens as the reply reports them (from 0.3.1), when it does. On the Google formats thoughts included. */
  outputTokens?: number;
  /** The Google formats' thought tokens (from 0.3.7), part of `outputTokens`, when the reply reports them. */
  thoughtTokens?: number;
}

const QUESTION = "Reply with the single word OK.";

function cacheControl(ttl?: string): Record<string, string> {
  return ttl ? { type: "ephemeral", ttl } : { type: "ephemeral" };
}

export function buildRequest(format: Format, o: BuildOptions): ProbeRequest {
  let req: ProbeRequest;
  switch (format) {
    case "chat":
      req = {
        path: "/chat/completions",
        headers: {},
        body: {
          model: o.model,
          messages: [
            { role: "system", content: o.prefix },
            { role: "user", content: QUESTION },
          ],
          max_tokens: o.maxOutput,
          stream: o.stream,
          ...(o.stream ? { stream_options: { include_usage: true } } : {}),
        },
      };
      break;
    case "responses": {
      // A part-level cache_control is what CLIProxyAPI's Responses→Claude translator carries over; other
      // upstreams ignore or strip it. Only sent when a ttl is requested.
      const prefixPart: Record<string, unknown> = { type: "input_text", text: o.prefix };
      if (o.ttl) prefixPart.cache_control = cacheControl(o.ttl);
      req = {
        path: "/responses",
        headers: {},
        body: {
          model: o.model,
          input: [
            { role: "developer", content: [prefixPart] },
            { role: "user", content: [{ type: "input_text", text: QUESTION }] },
          ],
          max_output_tokens: Math.max(16, o.maxOutput),
          store: false,
          stream: o.stream,
        },
      };
      break;
    }
    case "messages":
      req = {
        path: "/messages",
        headers: { "anthropic-version": "2023-06-01" },
        body: {
          model: o.model,
          max_tokens: o.maxOutput,
          stream: o.stream,
          // Anthropic caches only marked content: mark the prefix block.
          system: [{ type: "text", text: o.prefix, cache_control: cacheControl(o.ttl) }],
          messages: [{ role: "user", content: QUESTION }],
        },
      };
      break;
    case "generate-content": {
      // As Pi's google-generative-ai adapter sends it through Google's SDK (and Provimux's Gemini translator): the
      // model in the path, the prefix as the system instruction (role "user", as both send it), one user turn. A
      // stream is :streamGenerateContent?alt=sse, the path Pi uses; the body has no stream field.
      const generationConfig: Record<string, unknown> = { maxOutputTokens: o.maxOutput };
      if (o.reasoning) generationConfig.thinkingConfig = { thinkingLevel: o.reasoning.toUpperCase() };
      const model = encodeURIComponent(o.model.replace(/^models\//, ""));
      req = {
        path: `/models/${model}:${o.stream ? "streamGenerateContent?alt=sse" : "generateContent"}`,
        headers: {},
        body: {
          contents: [{ role: "user", parts: [{ text: QUESTION }] }],
          systemInstruction: { role: "user", parts: [{ text: o.prefix }] },
          generationConfig,
        },
      };
      break;
    }
    case "interactions": {
      // As Pi's google-interactions adapter sends it: stateless (`store: false`, the whole prompt every time, never a
      // previous_interaction_id), the prefix as `system_instruction`, one `user_input` step.
      const generationConfig: Record<string, unknown> = {};
      if (o.reasoning) generationConfig.thinking_level = o.reasoning.toLowerCase();
      generationConfig.max_output_tokens = o.maxOutput;
      req = {
        path: "/interactions",
        headers: {},
        body: {
          model: o.model,
          store: false,
          stream: o.stream,
          system_instruction: o.prefix,
          generation_config: generationConfig,
          input: [{ type: "user_input", content: [{ type: "text", text: QUESTION }] }],
        },
      };
      break;
    }
  }
  const google = isGoogleFormat(format);
  if (o.cacheKey && format !== "messages" && !google) req.body.prompt_cache_key = o.cacheKey;
  if (o.sessionId && !google) req.body.session_id = o.sessionId;
  if (o.bodyExtra) Object.assign(req.body, o.bodyExtra);
  return req;
}

function num(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function obj(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined;
}

/** Reads token usage from a non-streaming response body (or the usage object of a stream). */
export function readUsage(format: Format, payload: unknown): Usage | undefined {
  const root = obj(payload);
  if (!root) return undefined;
  let usage: Record<string, unknown> | undefined;
  // generateContent: `usageMetadata` on the answer and on every chunk of a stream.
  if (format === "generate-content") usage = obj(root.usageMetadata);
  // Interactions: `usage` on the answer, `interaction.usage` on a stream's interaction.completed.
  else if (format === "interactions") usage = obj(root.usage) ?? obj(obj(root.interaction)?.usage);
  // Responses wraps usage in `response` on stream events; chat/messages put it at the top.
  else usage = obj(root.usage) ?? obj(obj(root.response)?.usage) ?? obj(obj(root.message)?.usage);
  if (!usage) return undefined;
  return usageFromObject(format, usage);
}

export function usageFromObject(format: Format, usage: Record<string, unknown>): Usage {
  if (format === "generate-content") {
    // promptTokenCount is the whole prompt, the cached part included; thoughts are billed as output (as Pi reads them).
    return {
      promptTokens: num(usage.promptTokenCount),
      cachedTokens: num(usage.cachedContentTokenCount),
      ...sumOutput(usage.candidatesTokenCount, usage.thoughtsTokenCount),
      ...thoughts(usage.thoughtsTokenCount),
    };
  }
  if (format === "interactions") {
    // total_input_tokens is the whole prompt, total_cached_tokens included; thought tokens beside the output.
    return {
      promptTokens: num(usage.total_input_tokens),
      cachedTokens: num(usage.total_cached_tokens),
      ...sumOutput(usage.total_output_tokens, usage.total_thought_tokens),
      ...thoughts(usage.total_thought_tokens),
    };
  }
  if (format === "messages" || "cache_read_input_tokens" in usage || "cache_creation_input_tokens" in usage) {
    const read = num(usage.cache_read_input_tokens);
    const write = num(usage.cache_creation_input_tokens);
    const input = num(usage.input_tokens);
    return { promptTokens: input + read + write, cachedTokens: read, ...output(usage.output_tokens) };
  }
  if (format === "responses" || "input_tokens" in usage) {
    return {
      promptTokens: num(usage.input_tokens),
      cachedTokens: num(obj(usage.input_tokens_details)?.cached_tokens),
      ...output(usage.output_tokens),
    };
  }
  return {
    promptTokens: num(usage.prompt_tokens),
    cachedTokens: num(obj(usage.prompt_tokens_details)?.cached_tokens) || num(usage.prompt_cache_hit_tokens),
    ...output(usage.completion_tokens),
  };
}

/** The output count only when the reply carries one, so a missing field is not recorded as 0. */
function output(value: unknown): { outputTokens?: number } {
  return typeof value === "number" && Number.isFinite(value) ? { outputTokens: value } : {};
}

/** Answer and thought tokens summed (a missing one is 0), when the reply carries at least one of them. */
function sumOutput(answer: unknown, thought: unknown): { outputTokens?: number } {
  const a = output(answer).outputTokens;
  const t = output(thought).outputTokens;
  return a === undefined && t === undefined ? {} : { outputTokens: (a ?? 0) + (t ?? 0) };
}

/** The thought tokens alone, when the reply reports them. */
function thoughts(value: unknown): { thoughtTokens?: number } {
  return typeof value === "number" && Number.isFinite(value) ? { thoughtTokens: value } : {};
}

/**
 * An error an answer carries in its body (from 0.3.7): Google's `{"error": {code, status, message}}`, as a whole body
 * or as an event of an HTTP 200 stream; an Interactions `error` event, an `interaction.failed`, or an interaction whose
 * status is `failed` or `cancelled`; a Responses `error` or `response.failed`; an Anthropic `error` event. `status` is
 * the HTTP status the error names (its numeric code, or Google's gRPC status mapped: RESOURCE_EXHAUSTED 429), else 502.
 */
export interface InBandError {
  status: number;
  /** Google's gRPC status name or the event's error type, when it gives one (RESOURCE_EXHAUSTED). */
  kind?: string;
  message: string;
  /**
   * Set when a generateContent answer ended with a finish reason Pi reads as an error (SAFETY, RECITATION, ...), or
   * its prompt was blocked (`promptFeedback.blockReason`): that reason (see failedFinish). Such a request is never
   * sent again: the same prompt would be stopped again.
   */
  finishReason?: string;
}

/**
 * The generateContent finish reasons of an answer that ended well, as Pi maps them (pi-ai google-shared.js
 * mapStopReason): STOP ("stop"), MAX_TOKENS and CONTINUATION ("length"). Pi maps every other one to an error: SAFETY,
 * RECITATION, BLOCKLIST, PROHIBITED_CONTENT, SPII, IMAGE_SAFETY, MALFORMED_FUNCTION_CALL, OTHER, an unknown one, ...
 */
export const GOOGLE_FINISHED: readonly string[] = ["STOP", "MAX_TOKENS", "CONTINUATION"];

/**
 * The ends of a Google answer whose own final counters settle its cost: generateContent STOP and MAX_TOKENS (the answer
 * reached the output it asked for, thinking included), Interactions completed and incomplete (the same cap). Google
 * bills what those counters report. CONTINUATION, requires_action, any other end and a cut-off stream keep the hold.
 */
export const GOOGLE_BILLED_ENDS: Readonly<Record<"generate-content" | "interactions", readonly string[]>> = {
  "generate-content": ["STOP", "MAX_TOKENS"],
  interactions: ["completed", "incomplete"],
};

/**
 * A generateContent answer object (a whole body or one stream chunk) that failed without an error object (from
 * 0.3.7): a candidate's finish reason outside GOOGLE_FINISHED, or, with no finish reason, a blocked prompt
 * (`promptFeedback.blockReason`), as Pi fails it. Its status is 502; its `finishReason` names the reason.
 */
export function failedFinish(format: Format, payload: unknown): InBandError | undefined {
  if (format !== "generate-content") return undefined;
  const root = obj(payload);
  if (!root) return undefined;
  const reasons = (Array.isArray(root.candidates) ? root.candidates : []).map((c) => obj(c)?.finishReason).filter((r): r is string => typeof r === "string");
  const failed = reasons.find((r) => !GOOGLE_FINISHED.includes(r));
  if (failed) return { status: 502, kind: failed, message: `the answer stopped with finishReason ${failed}, an error as Pi reads it`, finishReason: failed };
  const blocked = obj(root.promptFeedback)?.blockReason;
  if (!reasons.length && typeof blocked === "string" && blocked) return { status: 502, kind: blocked, message: `the prompt was blocked: ${blocked}`, finishReason: blocked };
  return undefined;
}

const GRPC_STATUS: Record<string, number> = {
  INVALID_ARGUMENT: 400, FAILED_PRECONDITION: 400, OUT_OF_RANGE: 400, UNAUTHENTICATED: 401, PERMISSION_DENIED: 403,
  NOT_FOUND: 404, ABORTED: 409, ALREADY_EXISTS: 409, RESOURCE_EXHAUSTED: 429, CANCELLED: 499, INTERNAL: 500,
  UNKNOWN: 500, DATA_LOSS: 500, UNIMPLEMENTED: 501, UNAVAILABLE: 503, DEADLINE_EXCEEDED: 504,
};

function errorOf(error: Record<string, unknown>, fallbackKind?: string): InBandError {
  const kind = typeof error.status === "string" ? error.status : typeof error.type === "string" ? error.type : typeof error.code === "string" ? error.code : fallbackKind;
  const code = typeof error.code === "number" && error.code >= 100 && error.code < 600 ? error.code : undefined;
  const named = kind ? GRPC_STATUS[kind.toUpperCase()] : undefined;
  const status = code ?? named ?? (kind && /rate|quota|exhaust/i.test(kind) ? 429 : 502);
  const message = typeof error.message === "string" ? error.message : JSON.stringify(error).slice(0, 300);
  return { status, ...(kind ? { kind } : {}), message };
}

const FAILED_INTERACTION = new Set(["failed", "cancelled"]);

/** The error one answer object (a whole body or one stream event) carries, if any (see InBandError). */
export function inBandError(format: Format, payload: unknown): InBandError | undefined {
  const root = obj(payload);
  if (!root) return undefined;
  const error = obj(root.error);
  if (root.type === "error" || root.event_type === "error") return errorOf(error ?? {}, "error");
  if (root.type === "response.failed") return errorOf(obj(obj(root.response)?.error) ?? {}, "response.failed");
  if (error) return errorOf(error);
  if (format === "interactions") {
    const it = obj(root.interaction) ?? (root.event_type === undefined ? root : undefined);
    if (root.event_type === "interaction.failed") return errorOf(obj(it?.error) ?? {}, "interaction.failed");
    if (it && typeof it.status === "string" && FAILED_INTERACTION.has(it.status)) {
      return errorOf(obj(it.error) ?? {}, `interaction ${it.status}`);
    }
  }
  return undefined;
}

/** Whether one answer object of a Google format completes the answer: a candidate with its finishReason, whichever
 * (generateContent; a failed one is also an error, failedFinish), or an interaction that ended (Interactions: `interaction.completed`, or a whole interaction whose
 * status is completed, requires_action or incomplete, as Pi maps them). */
function completes(format: Format, payload: unknown): boolean {
  const root = obj(payload);
  if (!root) return false;
  if (format === "generate-content") {
    const candidates = Array.isArray(root.candidates) ? root.candidates : [];
    return candidates.some((c) => typeof obj(c)?.finishReason === "string");
  }
  if (format === "interactions") {
    if (root.event_type === "interaction.completed") return true;
    return root.event_type === undefined && typeof root.status === "string" && ["completed", "requires_action", "incomplete"].includes(root.status);
  }
  return true;
}

/** What one answer says (from 0.3.7): its usage, the raw usage object it came from, an error it carries, whether it is
 * complete (the Google formats: see `completes`; every other format: always), the model and the id it names. */
export interface AnswerRead {
  usage?: Usage;
  usageObject?: Record<string, unknown>;
  /** generateContent measurement evidence from the final chunk, separate from usage for reporting and billing. */
  generation?: { modelVersion: string; usage?: Usage };
  /** Raw counters on the final event itself of an answer that ended as GOOGLE_BILLED_ENDS lists. Earlier chunks cannot
   * settle spend. */
  billingUsage?: Record<string, unknown>;
  error?: InBandError;
  completed: boolean;
  model?: string;
  id?: string;
  /** Whether the body was read as a stream of server-sent events. */
  stream: boolean;
}

/** An earlier chunk's counters cannot fill gaps in the final answer. Only an absent cache count means zero. */
function generationOf(events: unknown[]): AnswerRead["generation"] {
  const last = obj(events.at(-1));
  const candidates = last?.candidates;
  const reason = Array.isArray(candidates) && candidates.length === 1 && obj(candidates[0])?.finishReason;
  if (typeof reason !== "string" || !GOOGLE_FINISHED.includes(reason)) return undefined;
  const version = last?.modelVersion;
  if (typeof version !== "string" || !version) return undefined;
  const id = version.replace(/^models\//, "");
  for (const event of events) {
    const v = obj(event)?.modelVersion;
    if (v !== undefined && (typeof v !== "string" || v.replace(/^models\//, "") !== id)) return undefined;
  }
  const raw = obj(last?.usageMetadata);
  const prompt = raw?.promptTokenCount;
  const cached = raw?.cachedContentTokenCount === undefined ? 0 : raw.cachedContentTokenCount;
  if (!raw || typeof prompt !== "number" || !Number.isSafeInteger(prompt) || prompt <= 0 ||
      typeof cached !== "number" || !Number.isSafeInteger(cached) || cached < 0 || cached > prompt) {
    return { modelVersion: version };
  }
  return { modelVersion: version, usage: usageFromObject("generate-content", raw) };
}

function usageObjectOf(format: Format, root: Record<string, unknown>): Record<string, unknown> | undefined {
  if (format === "generate-content") return obj(root.usageMetadata);
  if (format === "interactions") return obj(root.usage) ?? obj(obj(root.interaction)?.usage);
  return obj(root.usage) ?? obj(obj(root.response)?.usage) ?? obj(obj(root.message)?.usage);
}

function nameOf(root: Record<string, unknown>): { model?: string; id?: string } {
  const inner = obj(root.interaction) ?? obj(root.response) ?? obj(root.message) ?? root;
  const model = [root.modelVersion, inner.model, root.model].find((m) => typeof m === "string" && m) as string | undefined;
  const id = [root.responseId, inner.id, root.id].find((m) => typeof m === "string" && m) as string | undefined;
  return { ...(model ? { model } : {}), ...(id ? { id } : {}) };
}

/** The JSON events of a server-sent-event body (`data:` lines, LF or CRLF; `[DONE]` left out). */
export function sseEvents(sse: string): unknown[] {
  const out: unknown[] = [];
  for (const line of sse.split(/\r?\n/)) {
    if (!line.startsWith("data:")) continue;
    const data = line.slice(5).trim();
    if (!data || data === "[DONE]") continue;
    try {
      out.push(JSON.parse(data));
    } catch {
      // not JSON: skipped
    }
  }
  return out;
}

/**
 * Reads one answer, whole (JSON) or streamed (SSE): see AnswerRead. A stream keeps the most complete usage seen:
 * Anthropic splits it across message_start (input/cache) and message_delta (output), Responses sends it on
 * response.completed, Chat Completions on the final chunk, generateContent on every chunk (the last one complete),
 * Interactions on interaction.completed. The first error found is the answer's, whatever usage came before it: an
 * error the answer carries (inBandError) or a generateContent finish reason Pi reads as an error (failedFinish).
 */
export function readAnswer(format: Format, text: string): AnswerRead {
  let events: unknown[];
  let stream = false;
  try {
    const whole = JSON.parse(text);
    events = Array.isArray(whole) ? whole : [whole]; // :streamGenerateContent without alt=sse answers a JSON array
  } catch {
    events = sseEvents(text);
    stream = true;
  }
  const out: AnswerRead = { completed: !isGoogleFormat(format), stream };
  for (const event of events) {
    const root = obj(event);
    if (!root) continue;
    if (isGoogleFormat(format)) {
      const end = format === "generate-content"
        ? Array.isArray(root.candidates) && root.candidates.length === 1 ? obj(root.candidates[0])?.finishReason : undefined
        : root.event_type === "interaction.completed" ? obj(root.interaction)?.status
        : root.event_type === undefined ? root.status : undefined;
      const billed = format === "generate-content" ? GOOGLE_BILLED_ENDS["generate-content"] : GOOGLE_BILLED_ENDS.interactions;
      out.billingUsage = typeof end === "string" && billed.includes(end) ? usageObjectOf(format, root) : undefined;
    }
    out.error ??= inBandError(format, root) ?? failedFinish(format, root);
    if (completes(format, root) && !inBandError(format, root)) out.completed = true;
    const usage = readUsage(format, root);
    if (usage && (!out.usage || usage.promptTokens >= out.usage.promptTokens)) {
      out.usage = usage;
      out.usageObject = usageObjectOf(format, root);
    }
    const named = nameOf(root);
    if (named.model) out.model = named.model;
    if (named.id) out.id ??= named.id;
  }
  if (format === "generate-content" && out.completed && !out.error) out.generation = generationOf(events);
  return out;
}

/** The usage of a server-sent-event stream body (readAnswer's, for a stream). */
export function readStreamUsage(format: Format, sse: string): Usage | undefined {
  let best: Usage | undefined;
  for (const event of sseEvents(sse)) {
    const usage = readUsage(format, event);
    if (usage && (!best || usage.promptTokens >= best.promptTokens)) best = usage;
  }
  return best;
}

/**
 * What a request of a Google format must not carry (from 0.3.7), read on the final request: the headers merged as they
 * are sent (any case) and the body after `--body-extra`. Both formats: no `authorization` or `x-api-key` header (the key
 * goes in `x-goog-api-key` alone, once), no `prompt_cache_key` or `session_id`. Interactions: stateless, so
 * `store: false` and no `previous_interaction_id`. Every other format: nothing. Returns the problems, none when clean.
 */
export function googleRequestProblems(format: Format, headers: Record<string, string>, body: Record<string, unknown>): string[] {
  if (!isGoogleFormat(format)) return [];
  const problems: string[] = [];
  const names = Object.keys(headers).map((name) => name.trim().toLowerCase());
  for (const forbidden of ["authorization", "x-api-key", "proxy-authorization"]) {
    if (names.includes(forbidden)) problems.push(`header ${forbidden}: ${format} sends its key in x-goog-api-key alone`);
  }
  if (names.filter((name) => name === "x-goog-api-key").length > 1) problems.push("header x-goog-api-key: given more than once");
  for (const field of ["prompt_cache_key", "session_id"]) {
    if (field in body) problems.push(`body ${field}: the Gemini API takes none (${format})`);
  }
  if (format === "interactions") {
    if ("previous_interaction_id" in body) problems.push("body previous_interaction_id: interactions are sent stateless");
    if (body.store !== false) problems.push(`body store: must be false (stateless), not ${JSON.stringify(body.store)}`);
  }
  return problems;
}

/** A check is warm when at least half the prompt, and at least `minTokens`, came from cache. */
export function isWarm(u: Usage, fraction = 0.5, minTokens = 500): boolean {
  return u.promptTokens > 0 && u.cachedTokens >= fraction * u.promptTokens && u.cachedTokens >= minTokens;
}
