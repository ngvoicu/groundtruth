// The measurement loop: control round, prime every sample, check each exactly once at its age.

import { googleRequestProblems, isGoogleFormat, isWarm, readAnswer, type Usage } from "./formats.ts";
import { makePrefix } from "./prefix.ts";
import {
  buildProbeRequest,
  sendsCacheKey,
  type Measurement,
  DEFAULT_REPLY_HEADERS,
  describeRequest,
  type Check,
  type Deps,
  type RunOptions,
  type RunResult,
  type Spent,
} from "./request.ts";
import { formatDuration, planSamples, type Sample, shouldStop } from "./schedule.ts";

import { googleDestination } from "./ports.ts";
import { BudgetCapError, campaignBudget, FileBudgetGuard, GOOGLE_LIMITS, UnpricedModelError } from "./spendcap.ts";
import { scrubUserIds } from "./usagelog.ts";

export {
  DEFAULT_REPLY_HEADERS,
  describeRequest,
  RECORDED_HEADERS,
  type Check,
  type Deps,
  type RequestRecord,
  type RunOptions,
  type RunResult,
  type SendResult,
  type Spent,
} from "./request.ts";

const ABSENT = "(absent)";

export const PROBE_VERSION = "0.3.7";

const REDACTED = "[REDACTED]";
const CREDENTIAL_HEADERS = new Set(["authorization", "proxy-authorization", "x-api-key", "x-goog-api-key", "cookie"]);

/**
 * The credentials a run sends (from 0.3.7): the value of each credential header, a Bearer token also alone, each
 * also URL-encoded. An answer may echo one (an HTTP 400 naming the key it refused): `redactSecrets` takes them out of
 * every error, log line, run file and report before anything is written.
 */
export function secretsOf(headers: Record<string, string>): string[] {
  const out = new Set<string>();
  for (const [name, value] of Object.entries(headers)) {
    if (!CREDENTIAL_HEADERS.has(name.trim().toLowerCase()) || typeof value !== "string") continue;
    const values = [value.trim(), value.trim().replace(/^(bearer|basic)\s+/i, "")];
    for (const v of values) {
      if (v.length < 6) continue;
      out.add(v);
      out.add(encodeURIComponent(v));
    }
  }
  // the longest first, so that a token inside its "Bearer <token>" form is replaced as a whole
  return [...out].sort((a, b) => b.length - a.length);
}

/** `text` with every credential of `secrets` replaced by [REDACTED] and OpenRouter user IDs scrubbed. */
export function redactSecrets(text: string, secrets: readonly string[]): string {
  let out = text;
  for (const s of secrets) if (s) out = out.split(s).join(REDACTED);
  return scrubUserIds(out);
}

/** How long after its planned age a check may still run: 30 s, or 10 % of the age when longer. */
export function lateAfterMs(ageMs: number): number {
  return Math.max(30_000, Math.round(ageMs * 0.1));
}
/** A sample found overdue is primed again (with a fresh prompt) at most this often, then checked late. */
const MAX_REPRIMES = 2;
const RETRY_DELAYS_MS = [2_000, 5_000, 15_000, 30_000, 60_000, 60_000, 120_000];

export class HttpError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function retryable(err: unknown): boolean {
  if (err instanceof RequestRefused || err instanceof AnswerStopped || err instanceof RefusalStop || err instanceof BudgetCapError || err instanceof UnpricedModelError) return false;
  if (err instanceof HttpError) return err.status === 408 || err.status === 429 || err.status >= 500;
  return true; // network errors
}

function isTerminalStop(err: unknown): boolean {
  return err instanceof RequestLimit || err instanceof RefusalStop || err instanceof BudgetCapError || err instanceof UnpricedModelError;
}

class RequestLimit extends Error {}

interface RunState {
  cause?: Error;
  requests: NonNullable<RunResult["requests"]>;
  spent: Spent;
}

// Check before waiting as well as at dispatch, so an exhausted run never sleeps until a later age.
function requirePermit(state: RunState): void {
  if (state.cause) throw state.cause;
  const { cap, sent } = state.requests;
  if (cap !== null && sent >= cap) {
    state.requests.refused++;
    state.cause = new RequestLimit(`--max-requests ${cap} reached`);
    throw state.cause;
  }
}

/** What the run's requests must not carry, read on the final request (googleRequestProblems); none when clean. */
export function requestProblems(o: RunOptions): string[] {
  const req = buildProbeRequest(o, "<prefix>", "control");
  const { headers } = req;
  const problems = googleRequestProblems(o.format, headers, req.body);
  if (!isGoogleFormat(o.format)) {
    if (googleDestination(o.baseUrl)) problems.push("Google API requires generate-content or interactions and a spend guard");
    return problems;
  }
  if (!/^https:\/\/generativelanguage\.googleapis\.com\/v1(?:beta)?\/*$/.test(o.baseUrl)) {
    problems.push("paid Google requests require the direct Gemini API, without a gateway or URL overrides");
  }
  if (o.bodyExtra !== undefined) problems.push("--body-extra is disabled for paid Google requests");
  if (!/^(models\/)?[a-z0-9-]+$/.test(o.model)) problems.push("unsupported Google model path");
  if (!Number.isSafeInteger(o.maxOutput) || o.maxOutput < 1 || o.maxOutput > GOOGLE_LIMITS.maxOutputTokens) {
    problems.push("Google max output outside the published range");
  }
  if (Object.keys(o.headers).some((h) => !["x-goog-api-key", "api-revision"].includes(h.toLowerCase()))) {
    problems.push("unsupported extra header on a paid Google request");
  }
  if (Object.entries(o.headers).some(([h, value]) => h.toLowerCase() === "api-revision" &&
      (o.format !== "interactions" || value !== "2026-05-20"))) {
    problems.push("unsupported paid Google API revision");
  }
  return problems;
}

/** A quota or rate refusal, with `stopOnRefusal`: never retried, it ends the run. */
export class RefusalStop extends HttpError {}

/** A request refused before it is sent (from 0.3.7): what a Google format must not carry (googleRequestProblems). */
export class RequestRefused extends Error {}

/**
 * An answer the model stopped with a finish reason Pi reads as an error, or whose prompt was blocked (from 0.3.7,
 * generateContent: SAFETY, RECITATION, ...; formats.ts failedFinish): a failed request, never warm or cold, and never
 * sent again. This also covers a completed generateContent answer with unusable measurement evidence.
 */
export class AnswerStopped extends HttpError {}
const QUOTA = /quota|rate.?limit|usage.?limit|resource.?exhausted|too many requests|model_cooldown|exceeded your|insufficient credits|more credits|key limit/i;

/** HTTP 429, or 402 (payment required: no credit left, or a key's spending limit, as OpenRouter answers), or a 4xx naming a quota. */
export function isRefusal(err: unknown): boolean {
  return err instanceof HttpError && (err.status === 429 || err.status === 402 || (err.status >= 400 && QUOTA.test(err.message)));
}

/**
 * Sends one request for a prefix and returns its usage. A priming is retried on a transient failure; a check
 * (`once`) never is: if the first try reached the model, a second one measures a re-send, not the age (0.3.5).
 * A terminal failure is shared as soon as it is found, before its reservation is settled, and no
 * attempt starts once one is there: a worker that waited to retry ends with the same failure, nothing reserved or sent.
 */
async function call(o: RunOptions, deps: Deps, prefix: string, sampleId: string, state: RunState, once = false): Promise<{ usage: Measurement; startedAt: number; replyHeaders: Record<string, string> }> {
  const { spent, requests } = state;
  const req = buildProbeRequest(o, prefix, sampleId);
  // A request a Google format must not send is never sent (0.3.7): the final headers and body, whatever the flags.
  const { headers } = req;
  const problems = googleRequestProblems(o.format, headers, req.body);
  if (problems.length) throw new RequestRefused(`refused before sending: ${problems.join("; ")}`);
  const url = o.baseUrl.replace(/\/+$/, "") + req.path;
  const body = JSON.stringify(req.body);
  const secrets = secretsOf(headers);
  const clean = (text: string) => redactSecrets(text, secrets);
  const failed = (err: unknown) => {
    if (isTerminalStop(err)) state.cause ??= err as Error;
    return err;
  };
  for (let attempt = 0; ; attempt++) {
    // No await from the permit check through synchronous USD reservation and dispatch.
    // A refused reservation leaves the permit unused. A lost reply still costs one POST.
    requirePermit(state);
    const startedAt = deps.now();
    let reservationId: string | undefined;
    try {
      reservationId = o.budget?.reserve({ model: o.model, ...GOOGLE_LIMITS, sampleId });
    } catch (err) {
      requests.refused++;
      throw failed(err);
    }
    let settleUsage: Record<string, unknown> | undefined;
    let settleComplete = false;
    let settleStatus: number | undefined;
    try {
      requests.sent++;
      const res = await deps.send(url, headers, body);
      settleStatus = res.status;
      if (res.status < 200 || res.status >= 300) throw new HttpError(res.status, `HTTP ${res.status}: ${clean(res.text).slice(0, 300)}`);
      // A stream that answered HTTP 200 may still fail inside it (0.3.7): an error event, a failed interaction, or a
      // Google stream that ended before its completion. Such an answer is a failed request, never a warm or cold one.
      const answer = readAnswer(o.format, res.text);
      const usage = answer.usage;
      settleUsage = answer.billingUsage;
      settleComplete = Boolean(answer.completed && !answer.error && settleUsage && settleUsage === answer.usageObject && (!answer.model ||
        answer.model.replace(/^models\//, "") === o.model.replace(/^models\//, "")));
      const replyHeaders: Record<string, string> = {};
      for (const name of o.replyHeaders ?? DEFAULT_REPLY_HEADERS) {
        const n = name.toLowerCase();
        replyHeaders[n] = res.headers?.[n] ?? ABSENT;
      }
      // what the answer used is spent, a failed one's too (its usage was billed)
      if (usage) {
        spent.replyHeaders ??= {};
        for (const [n, v] of Object.entries(replyHeaders)) {
          const tally = (spent.replyHeaders[n] ??= {});
          tally[v] = (tally[v] ?? 0) + 1;
        }
        spent.requests++;
        spent.promptTokens += usage.promptTokens;
        spent.cachedTokens += usage.cachedTokens;
        if (usage.outputTokens === undefined) spent.requestsWithoutOutput++;
        else spent.outputTokens += usage.outputTokens;
        if (usage.thoughtTokens !== undefined) spent.thoughtTokens = (spent.thoughtTokens ?? 0) + usage.thoughtTokens;
      }
      if (answer.error) {
        const e = answer.error;
        if (e.finishReason) throw new AnswerStopped(e.status, `HTTP 200, a failed answer, not sent again: ${clean(e.message).slice(0, 300)}`);
        throw new HttpError(e.status, `HTTP 200 with an error inside the answer: ${e.status}${e.kind ? ` ${e.kind}` : ""}: ${clean(e.message).slice(0, 300)}`);
      }
      if (!answer.completed) {
        const message = "the answer ended before its completion (no finishReason, no interaction.completed)";
        // With --stop-on-refusal a cut-off answer is final: it ends the run, never sent again (a quota may have cut it).
        if (o.stopOnRefusal) throw new RefusalStop(502, `${message}, not retried (--stop-on-refusal)`);
        throw new HttpError(502, message);
      }
      if (o.format === "generate-content") {
        const { modelVersion, usage: measured } = answer.generation ?? {};
        // Accept Google's resource prefix and the harness's eight-digit snapshot suffix. A numbered
        // revision such as -001 has no established mapping. Settlement keeps its stricter pricing rule.
        const id = modelVersion?.replace(/^models\//, "").replace(/-\d{8}$/, "");
        if (!modelVersion || id !== o.model.replace(/^models\//, "")) {
          throw new AnswerStopped(502, "generateContent did not confirm the requested modelVersion");
        }
        if (!measured || measured.promptTokens > GOOGLE_LIMITS.promptTokens) {
          throw new AnswerStopped(502, "generateContent reported missing or invalid final prompt/cache counts");
        }
        return { usage: { ...measured, modelVersion }, startedAt, replyHeaders };
      }
      if (!usage) throw new HttpError(502, `no usage in response: ${clean(res.text).slice(0, 200)}`);
      return { usage, startedAt, replyHeaders };
    } catch (err) {
      if (o.stopOnRefusal && isRefusal(err)) {
        const e = err as HttpError;
        throw failed(new RefusalStop(e.status, `quota or rate refusal, not retried: ${e.message}`));
      }
      if (once || o.noRetry || attempt >= RETRY_DELAYS_MS.length || !retryable(err)) throw failed(err);
      if (requests.cap !== null) requirePermit(state);
      deps.log(`  retry in ${RETRY_DELAYS_MS[attempt] / 1000}s: ${(err as Error).message}`);
      await deps.sleep(RETRY_DELAYS_MS[attempt]);
    } finally {
      if (o.budget && reservationId !== undefined) {
        try {
          await o.budget.settle(reservationId, { model: o.model, usage: settleUsage, complete: settleComplete, status: settleStatus });
        } catch (err) {
          throw failed(err);
        }
      }
    }
  }
}

async function pool<T>(items: T[], limit: number, fn: (item: T) => Promise<void>): Promise<void> {
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) await fn(items[next++]);
  });
  await Promise.all(workers);
}

export async function runProbe(o: RunOptions, given: Deps): Promise<RunResult> {
  // Snapshot the options before awaiting user-supplied callbacks.
  o = { ...o, headers: { ...o.headers } };
  const warmOf = (u: Usage) => isWarm(u, o.warmFraction ?? 0.5);
  // Nothing the run writes or logs holds a credential it sends, should an answer echo one (0.3.7).
  const secrets = secretsOf(o.headers);
  const clean = (text: string) => redactSecrets(text, secrets);
  const deps: Deps = { ...given, log: (line) => given.log(clean(line)) };
  const result: RunResult = {
    probeVersion: PROBE_VERSION,
    label: o.label,
    baseUrl: o.baseUrl,
    format: o.format,
    model: o.model,
    ttl: o.ttl,
    ...(o.reasoning ? { reasoning: o.reasoning } : {}),
    ...(o.filler && o.filler !== "words" ? { filler: o.filler } : {}),
    request: describeRequest(o),
    runSalt: o.runSalt,
    replicas: o.replicas,
    cacheKey: sendsCacheKey(o),
    plannedAges: o.ages,
    startedAt: new Date(deps.now()).toISOString(),
    status: "running",
    spent: { requests: 0, promptTokens: 0, cachedTokens: 0, outputTokens: 0, requestsWithoutOutput: 0, replyHeaders: {} },
    checks: [],
  };
  const state: RunState = {
    requests: { cap: o.maxRequests ?? null, sent: 0, refused: 0 },
    spent: result.spent!,
  };
  const progress = () => {
    result.requests = { ...state.requests };
    deps.onProgress?.(result);
  };
  if (o.controlOnly) result.controlOnly = true;
  const finish = (status: RunResult["status"], error?: string) => {
    result.status = status;
    if (error) result.error = clean(error);
    for (const c of result.checks) if (c.error) c.error = clean(c.error);
    result.finishedAt = new Date(deps.now()).toISOString();
    progress();
    return result;
  };

  if (o.maxRequests !== undefined && (!Number.isSafeInteger(o.maxRequests) || o.maxRequests < 1)) {
    return finish("failed", "--max-requests must be a positive integer");
  }
  // A request that must not be sent fails the run before anything is sent (0.3.7).
  const problems = requestProblems(o);
  if (problems.length) return finish("failed", `refused before sending: ${problems.join("; ")}`);

  try {
    if (isGoogleFormat(o.format)) {
      if (!(o.budget instanceof FileBudgetGuard)) throw new BudgetCapError("paid Google requests require a shared spend guard");
      // Reconstruct from the campaign rules. A custom guard or alternate path cannot bypass the ceiling.
      o.budget = campaignBudget(o.budget.budgetFile, o.budget.maxSpendUsd);
      o.budget.preflight({ model: o.model, ...GOOGLE_LIMITS });
    }
    // Control: an immediate re-send must hit the cache, otherwise nothing below can be measured.
    deps.log(`control: ${o.label}${o.controlOnly ? " (the control alone: one priming and one re-send)" : ""}`);
    const controlPrefix = makePrefix(o.runSalt, "control", o.prefixTokens, o.filler);
    // The control alone sends exactly two requests: its priming is not retried either.
    const prime = await call(o, deps, controlPrefix, "control", state, Boolean(o.controlOnly));
    // One re-send, sent once (0.3.5): a second one after a cold or lost answer would read what the first wrote.
    requirePermit(state);
    await deps.sleep(3_000);
    let check: Measurement | undefined;
    let checkHeaders: Record<string, string> = {};
    try {
      const got = await call(o, deps, controlPrefix, "control", state, true);
      check = got.usage;
      checkHeaders = got.replyHeaders;
    } catch (err) {
      if (isTerminalStop(err)) throw err;
      return finish("failed", `the control's re-send failed and is not sent again: ${(err as Error).message.slice(0, 300)}`);
    }
    const warm = check !== undefined && warmOf(check);
    const cachedShare = check && check.promptTokens > 0 ? Math.round((check.cachedTokens / check.promptTokens) * 10_000) / 10_000 : 0;
    result.control = { prime: prime.usage, check, warm, cachedShare, replyHeaders: { prime: prime.replyHeaders, check: checkHeaders } };
    const out = (u?: Usage) => (u?.outputTokens === undefined ? "output not reported" : `output ${u.outputTokens}${u.thoughtTokens !== undefined ? ` (thoughts ${u.thoughtTokens})` : ""}`);
    deps.log(`  control ${warm ? "warm" : "COLD"} (cached ${check?.cachedTokens}/${check?.promptTokens}, ${(cachedShare * 100).toFixed(1)}%; priming ${out(prime.usage)}, re-send ${out(check)})`);
    if (!warm) return finish("no-observable-cache", "an immediate re-send was not served from cache");
    if (o.controlOnly) return finish("completed");

    // Prime every sample once.
    const samples = planSamples(o.ages, o.replicas);
    // Keep the evidence with the actual prefix, including after a fresh priming of an overdue sample.
    const primed = new Map<string, { id: string; startedAt: number; prime?: Check["prime"] }>();
    // A terminal failure (a refusal under stopOnRefusal, the spend guard's) ends the priming of every worker: no
    // further request is sent, a retry already waiting included.
    const primeSample = async (s: Sample, id = s.id) => {
      const { usage, startedAt } = await call(o, deps, makePrefix(o.runSalt, id, o.prefixTokens, o.filler), id, state);
      const { modelVersion, promptTokens, cachedTokens } = usage;
      const prime = modelVersion ? { modelVersion, promptTokens, cachedTokens } : undefined;
      primed.set(s.id, { id, startedAt, prime });
      return startedAt;
    };
    deps.log(`priming ${samples.length} samples`);
    await pool(samples, o.concurrency, async (s) => {
      if (state.cause) return;
      try {
        await primeSample(s);
        if (o.primePauseMs) await deps.sleep(o.primePauseMs);
      } catch (err) {
        if (isTerminalStop(err)) {
          state.cause ??= err as Error;
          return;
        }
        deps.log(`  priming ${s.id} failed, sample dropped: ${(err as Error).message.slice(0, 160)}`);
      }
    });
    if (state.cause) throw state.cause;
    if (!primed.size) throw new Error("every priming request failed");
    deps.log(`priming done: ${primed.size} of ${samples.length} samples primed`);
    progress();

    // Check each sample exactly once, when it reaches its age. Priming every sample first can take long (slow or
    // retried requests): a sample whose check is already overdue is primed again with a fresh prompt and checked
    // at its age from then, so no check runs at an age it wasn't planned for.
    const due = samples
      .filter((s) => primed.has(s.id))
      .map((s) => ({ s, at: primed.get(s.id)!.startedAt + s.ageMs, reprimes: 0 }));
    const byAge = new Map<number, boolean[]>();
    while (due.length) {
      due.sort((a, b) => a.at - b.at);
      const item = due.shift() as (typeof due)[number];
      const { s, at } = item;
      if (shouldStop(o.ages, byAge, o.replicas)) {
        deps.log("two consecutive ages fully cold: stopping");
        return finish("stopped-early");
      }
      requirePermit(state);
      const wait = at - deps.now();
      if (wait > 0) await deps.sleep(wait);
      const overdue = deps.now() - at;
      if (overdue > lateAfterMs(s.ageMs) && item.reprimes < MAX_REPRIMES) {
        const id = `${s.id}~${item.reprimes + 2}`;
        deps.log(`  ${formatDuration(s.ageMs)} r${s.replica}: ${formatDuration(overdue)} overdue, priming again`);
        try {
          const startedAt = await primeSample(s, id);
          due.push({ s, at: startedAt + s.ageMs, reprimes: item.reprimes + 1 });
        } catch (err) {
          if (isTerminalStop(err)) throw err;
          deps.log(`  priming ${id} failed, sample dropped: ${(err as Error).message.slice(0, 160)}`);
        }
        continue;
      }
      const { id: pid, startedAt: primedAt, prime } = primed.get(s.id)!;
      let got: Awaited<ReturnType<typeof call>>;
      try {
        got = await call(o, deps, makePrefix(o.runSalt, pid, o.prefixTokens, o.filler), pid, state, true);
      } catch (err) {
        if (isTerminalStop(err)) throw err;
        const message = (err as Error).message.slice(0, 300);
        result.checks.push({ sampleId: s.id, error: message, targetAgeMs: s.ageMs, actualAgeMs: deps.now() - primedAt, promptTokens: 0, cachedTokens: 0, warm: false });
        deps.log(`  ${formatDuration(s.ageMs)} r${s.replica}: ERROR ${message.slice(0, 120)}`);
        // An errored check completes its age for the stop rule but never counts as cold.
        byAge.set(s.ageMs, [...(byAge.get(s.ageMs) ?? []), true]);
        progress();
        continue;
      }
      const { usage, startedAt } = got;
      const actualAgeMs = startedAt - primedAt;
      const late = actualAgeMs - s.ageMs > lateAfterMs(s.ageMs);
      const c: Check = {
        sampleId: pid,
        targetAgeMs: s.ageMs,
        actualAgeMs,
        ...(late ? { late: true } : {}),
        promptTokens: usage.promptTokens,
        cachedTokens: usage.cachedTokens,
        ...(usage.modelVersion ? { modelVersion: usage.modelVersion, prime } : {}),
        warm: warmOf(usage),
        replyHeaders: got.replyHeaders,
      };
      result.checks.push(c);
      const list = byAge.get(s.ageMs) ?? [];
      // A late check completes its age for the stop rule but never counts as cold.
      list.push(late ? true : c.warm);
      byAge.set(s.ageMs, list);
      deps.log(`  ${formatDuration(s.ageMs)} r${s.replica}: ${c.warm ? "warm" : "cold"} (${c.cachedTokens}/${c.promptTokens})` +
        (late ? `, LATE at ${formatDuration(actualAgeMs)}: left out` : ""));
      progress();
    }
    return finish("completed");
  } catch (err) {
    return finish("failed", (err as Error).message);
  }
}

export type { Sample };
