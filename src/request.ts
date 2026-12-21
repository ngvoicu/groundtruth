// Request contracts, request building and run-file request descriptions (no HTTP execution).

import { buildRequest, type Format, isGoogleFormat, type ProbeRequest, type Usage } from "./formats.ts";
import { type Filler } from "./prefix.ts";

import type { FileBudgetGuard } from "./spendcap.ts";

export interface RunOptions {
  baseUrl: string;
  format: Format;
  model: string;
  ttl?: string;
  headers: Record<string, string>;
  bodyExtra?: Record<string, unknown>;
  ages: number[];
  replicas: number;
  maxOutput: number;
  stream: boolean;
  prefixTokens: number;
  /** Filler text of the prefixes (default `words`, the filler of every earlier run). */
  filler?: Filler;
  runSalt: string;
  concurrency: number;
  label: string;
  /** Fraction of the prompt that must come from cache for a warm check (default 0.5). */
  warmFraction?: number;
  /** Send a per-sample `prompt_cache_key` (chat/responses). Default true. */
  cacheKey?: boolean;
  /** Send a per-sample `session_id` (OpenRouter sticky routing). Default false. */
  sessionId?: boolean;
  /** Thinking level on the Google formats (from 0.3.6; formats.ts BuildOptions.reasoning). Unset: none sent. */
  reasoning?: string;
  /**
   * End the run at the first quota or rate refusal (HTTP 429, or an answer that names a quota or usage limit) instead
   * of retrying it. For a subscription whose quota must not be pressed again (from 0.3.1). From 0.3.7 a Google answer
   * that ends before its completion (a stream cut off) ends the run too, never sent again. Default false.
   */
  stopOnRefusal?: boolean;
  /** Wait this long after each priming request (ms), to stay under a request-rate limit (from 0.3.2). Default 0. */
  primePauseMs?: number;
  /**
   * The control alone (from 0.3.7, `--schedule control`): one priming and one immediate re-send, each sent once, then
   * the run ends; no sample is primed. Its result is the control's warm or cold, the cached share and the output
   * tokens of both answers (a smoke that re-prices a ladder from real output). Default false.
   */
  controlOnly?: boolean;
  /**
   * Response headers whose value is recorded for every reply (from 0.3.3), lower case. Default
   * DEFAULT_REPLY_HEADERS: CLIProxyAPI's `x-cpa-auth-kind` (`oauth` or `apikey`, the kind of credential that
   * answered). A reply without the header is counted as `(absent)`.
   */
  replyHeaders?: string[];
  /** A shared file guard is mandatory for Google API calls. */
  budget?: FileBudgetGuard;
  /** Hard limit on dispatched POSTs, including retries, control and replacement primes. */
  maxRequests?: number;
  noRetry?: boolean;
}

export interface SendResult {
  status: number;
  text: string;
  /** The response headers, names in lower case (from 0.3.3; a sender may leave them out). */
  headers?: Record<string, string>;
}

/** Reply headers recorded by default: the kind of credential CLIProxyAPI answered with (`oauth` or `apikey`). */
export const DEFAULT_REPLY_HEADERS: readonly string[] = ["x-cpa-auth-kind"];

export interface Deps {
  now: () => number;
  sleep: (ms: number) => Promise<void>;
  /** Performs one HTTP POST. Must never log the request headers (they carry the API key). */
  send: (url: string, headers: Record<string, string>, body: string) => Promise<SendResult>;
  log: (line: string) => void;
  /** Called after every check with the partial result, so long runs can be inspected. */
  onProgress?: (result: RunResult) => void;
}

/** Only generateContent carries an observed model version in the run file. */
export type Measurement = Usage & { modelVersion?: string };

export interface Check {
  sampleId: string;
  /** Set when the check request failed after all retries; such checks count neither warm nor cold. */
  error?: string;
  targetAgeMs: number;
  actualAgeMs: number;
  /** Set when the check ran too long after its planned age; such checks count neither warm nor cold. */
  late?: boolean;
  promptTokens: number;
  cachedTokens: number;
  /** Answering model and the corresponding priming evidence for a measured generateContent check. */
  modelVersion?: string;
  prime?: { modelVersion: string; promptTokens: number; cachedTokens: number };
  warm: boolean;
  /** The recorded reply headers of this check's answer (from 0.3.3; `replyHeaders`). */
  replyHeaders?: Record<string, string>;
}

/**
 * What was sent, as far as it can change caching: written into every run file (from 0.3.0), so two runs that differ
 * only in a setting differ in the file, not only in their label. Never a key: a header's value is recorded only for
 * the headers in RECORDED_HEADERS; every other header is named, its value not recorded.
 */
export interface RequestRecord {
  method: "POST";
  /** Path after the base URL, e.g. /responses. */
  path: string;
  /** `--body-extra` as given, merged last into every request body. Null = none. */
  bodyExtra: Record<string, unknown> | null;
  /** Approximate size of each prefix, in tokens (`--prefix-tokens`). */
  prefixTokens: number;
  /** `--max-output`, as asked (the Responses format sends at least 16). */
  maxOutput: number;
  stream: boolean;
  /** `prompt_cache_key`: one per sample, or none. */
  cacheKey: "per-sample" | "none";
  /** `session_id`: one per sample, or none. */
  sessionId: "per-sample" | "none";
  /** Share of the prompt that must be cached for a warm check. */
  warmFraction: number;
  /** Every header sent, by name: its value where it can't carry a credential, otherwise "(not recorded)". */
  headers: Record<string, string>;
  /** The body of one request, the prefix and the per-sample ids written as placeholders. */
  body: Record<string, unknown>;
}

/** Headers whose value goes into a run file. Any other header may carry a key and is named only. */
export const RECORDED_HEADERS: readonly string[] = ["content-type", "anthropic-version", "anthropic-beta"];
const NOT_RECORDED = "(not recorded)";

/** Whether a run sends a per-sample `prompt_cache_key`: by default, never on the Google formats (0.3.6). */
export function sendsCacheKey(o: RunOptions): boolean {
  return o.cacheKey !== false && !isGoogleFormat(o.format);
}

/** Whether a run sends a per-sample `session_id`: when asked, never on the Google formats (0.3.6). */
function sendsSessionId(o: RunOptions): boolean {
  return Boolean(o.sessionId) && !isGoogleFormat(o.format);
}

/** Builds the path, headers and body of one probe request for a given prefix and sample id. */
export function buildProbeRequest(o: RunOptions, prefix: string, sampleId: string): ProbeRequest {
  // sampleId also keys the prompt cache and the session, so a re-primed sample (id~2) starts on fresh keys.
  const sample = `groundtruth-${o.runSalt}-${sampleId}`;
  const req = buildRequest(o.format, {
    cacheKey: sendsCacheKey(o) ? sample : undefined,
    sessionId: sendsSessionId(o) ? sample : undefined,
    model: o.model,
    prefix,
    ttl: o.ttl,
    maxOutput: o.maxOutput,
    stream: o.stream,
    bodyExtra: o.bodyExtra,
    reasoning: o.reasoning,
  });
  return {
    path: req.path,
    headers: { "content-type": "application/json", ...req.headers, ...o.headers },
    body: req.body,
  };
}

/** The record of what every request of a run sends (see RequestRecord). */
export function describeRequest(o: RunOptions): RequestRecord {
  const req = buildProbeRequest(
    o,
    `<prefix: about ${o.prefixTokens} tokens of ${o.filler ?? "words"} filler, one per sample>`,
    "<sample>",
  );
  const headers: Record<string, string> = {};
  for (const [name, value] of Object.entries(req.headers)) {
    headers[name] = RECORDED_HEADERS.includes(name.toLowerCase()) ? value : NOT_RECORDED;
  }
  return {
    method: "POST",
    path: req.path,
    bodyExtra: o.bodyExtra ?? null,
    prefixTokens: o.prefixTokens,
    maxOutput: o.maxOutput,
    stream: o.stream,
    cacheKey: sendsCacheKey(o) ? "per-sample" : "none",
    sessionId: sendsSessionId(o) ? "per-sample" : "none",
    warmFraction: o.warmFraction ?? 0.5,
    headers,
    body: req.body,
  };
}

export interface RunResult {
  probeVersion: string;
  label: string;
  baseUrl: string;
  format: Format;
  model: string;
  ttl?: string;
  /** The thinking level asked on a Google format (from 0.3.6), set only when one was. */
  reasoning?: string;
  /** Set only when a filler other than the default was used. */
  filler?: Filler;
  /** What every request sent (from 0.3.0; absent in older files). */
  request?: RequestRecord;
  runSalt: string;
  replicas: number;
  cacheKey: boolean;
  plannedAges: number[];
  startedAt: string;
  finishedAt?: string;
  control?: {
    prime: Measurement;
    check: Measurement;
    warm: boolean;
    /** The re-send's cached tokens over its prompt tokens (from 0.3.7), 4 decimals. */
    cachedShare?: number;
    replyHeaders?: { prime: Record<string, string>; check: Record<string, string> };
  };
  /** The control alone was asked (from 0.3.7, `--schedule control`): no sample was primed. */
  controlOnly?: boolean;
  status: "running" | "completed" | "stopped-early" | "no-observable-cache" | "failed";
  error?: string;
  /** Every answered request of the run, its token counts as the replies report them (from 0.3.1). */
  spent?: Spent;
  /** Attempts, independent of answered usage and the shared spend ledger. */
  requests?: { cap: number | null; sent: number; refused: number };
  checks: Check[];
}

export interface Spent {
  requests: number;
  promptTokens: number;
  cachedTokens: number;
  /** Summed over the replies that report an output count; `requestsWithoutOutput` counts the others. */
  outputTokens: number;
  requestsWithoutOutput: number;
  /** The Google formats' thought tokens, part of `outputTokens` (from 0.3.7), where the replies report them. */
  thoughtTokens?: number;
  /**
   * Every answered request, counted by the value of each recorded reply header (from 0.3.3), e.g.
   * `{ "x-cpa-auth-kind": { "oauth": 45 } }`. A reply without the header counts as `(absent)`.
   */
  replyHeaders?: Record<string, Record<string, number>>;
}
