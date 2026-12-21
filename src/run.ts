// The measurement loop: control round, prime every sample, check each exactly once at its age.

import { isWarm, readStreamUsage, readUsage, type Usage } from "./formats.ts";
import { makePrefix } from "./prefix.ts";
import {
  buildProbeRequest,
  DEFAULT_REPLY_HEADERS,
  describeRequest,
  type Check,
  type Deps,
  type RunOptions,
  type RunResult,
  type Spent,
} from "./request.ts";
import { formatDuration, planSamples, type Sample, shouldStop } from "./schedule.ts";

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

export const PROBE_VERSION = "0.3.5";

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
  if (err instanceof HttpError) return err.status === 408 || err.status === 429 || err.status >= 500;
  return true; // network errors
}

/** A quota or rate refusal, with `stopOnRefusal`: never retried, it ends the run. */
export class RefusalStop extends HttpError {}
const QUOTA = /quota|rate.?limit|usage.?limit|resource.?exhausted|too many requests|model_cooldown|exceeded your|insufficient credits|more credits|key limit/i;

/** HTTP 429, or 402 (payment required: no credit left, or a key's spending limit, as OpenRouter answers), or a 4xx naming a quota. */
export function isRefusal(err: unknown): boolean {
  return err instanceof HttpError && (err.status === 429 || err.status === 402 || (err.status >= 400 && QUOTA.test(err.message)));
}

/**
 * Sends one request for a prefix and returns its usage. A priming is retried on a transient failure; a check
 * (`once`) never is: if the first try reached the model, a second one measures a re-send, not the age (0.3.5).
 */
async function call(o: RunOptions, deps: Deps, prefix: string, sampleId: string, spent?: Spent, once = false): Promise<{ usage: Usage; startedAt: number; replyHeaders: Record<string, string> }> {
  const req = buildProbeRequest(o, prefix, sampleId);
  const url = o.baseUrl.replace(/\/+$/, "") + req.path;
  const body = JSON.stringify(req.body);
  for (let attempt = 0; ; attempt++) {
    const startedAt = deps.now();
    try {
      const res = await deps.send(url, req.headers, body);
      if (res.status < 200 || res.status >= 300) throw new HttpError(res.status, `HTTP ${res.status}: ${res.text.slice(0, 300)}`);
      let usage: Usage | undefined;
      if (o.stream) usage = readStreamUsage(o.format, res.text);
      else {
        try {
          usage = readUsage(o.format, JSON.parse(res.text));
        } catch {
          usage = readStreamUsage(o.format, res.text); // some proxies answer with SSE anyway
        }
      }
      if (!usage) throw new HttpError(502, `no usage in response: ${res.text.slice(0, 200)}`);
      const replyHeaders: Record<string, string> = {};
      for (const name of o.replyHeaders ?? DEFAULT_REPLY_HEADERS) {
        const n = name.toLowerCase();
        replyHeaders[n] = res.headers?.[n] ?? ABSENT;
      }
      if (spent) {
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
      }
      return { usage, startedAt, replyHeaders };
    } catch (err) {
      if (o.stopOnRefusal && isRefusal(err)) {
        const e = err as HttpError;
        throw new RefusalStop(e.status, `quota or rate refusal, not retried: ${e.message}`);
      }
      if (once || attempt >= RETRY_DELAYS_MS.length || !retryable(err)) throw err;
      deps.log(`  retry in ${RETRY_DELAYS_MS[attempt] / 1000}s: ${(err as Error).message}`);
      await deps.sleep(RETRY_DELAYS_MS[attempt]);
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

export async function runProbe(o: RunOptions, deps: Deps): Promise<RunResult> {
  const warmOf = (u: Usage) => isWarm(u, o.warmFraction ?? 0.5);
  const result: RunResult = {
    probeVersion: PROBE_VERSION,
    label: o.label,
    baseUrl: o.baseUrl,
    format: o.format,
    model: o.model,
    ttl: o.ttl,
    ...(o.filler && o.filler !== "words" ? { filler: o.filler } : {}),
    request: describeRequest(o),
    runSalt: o.runSalt,
    replicas: o.replicas,
    cacheKey: o.cacheKey !== false,
    plannedAges: o.ages,
    startedAt: new Date(deps.now()).toISOString(),
    status: "running",
    spent: { requests: 0, promptTokens: 0, cachedTokens: 0, outputTokens: 0, requestsWithoutOutput: 0, replyHeaders: {} },
    checks: [],
  };
  const spent = result.spent as Spent;
  const finish = (status: RunResult["status"], error?: string) => {
    result.status = status;
    if (error) result.error = error;
    result.finishedAt = new Date(deps.now()).toISOString();
    deps.onProgress?.(result);
    return result;
  };

  try {
    // Control: an immediate re-send must hit the cache, otherwise nothing below can be measured.
    deps.log(`control: ${o.label}`);
    const controlPrefix = makePrefix(o.runSalt, "control", o.prefixTokens, o.filler);
    const prime = await call(o, deps, controlPrefix, "control", spent);
    // One re-send, sent once (0.3.5): a second one after a cold or lost answer would read what the first wrote.
    await deps.sleep(3_000);
    let check: Usage | undefined;
    let checkHeaders: Record<string, string> = {};
    try {
      const got = await call(o, deps, controlPrefix, "control", spent, true);
      check = got.usage;
      checkHeaders = got.replyHeaders;
    } catch (err) {
      if (err instanceof RefusalStop) throw err;
      return finish("failed", `the control's re-send failed and is not sent again: ${(err as Error).message.slice(0, 300)}`);
    }
    const warm = check !== undefined && warmOf(check);
    result.control = { prime: prime.usage, check: check as Usage, warm, replyHeaders: { prime: prime.replyHeaders, check: checkHeaders } };
    deps.log(`  control ${warm ? "warm" : "COLD"} (cached ${check?.cachedTokens}/${check?.promptTokens})`);
    if (!warm) return finish("no-observable-cache", "an immediate re-send was not served from cache");

    // Prime every sample once.
    const samples = planSamples(o.ages, o.replicas);
    const primedAt = new Map<string, number>();
    // The prompt (and cache key) a sample is checked with: its own id, or id~n after being primed again.
    const prefixId = new Map<string, string>(samples.map((s) => [s.id, s.id]));
    deps.log(`priming ${samples.length} samples`);
    // A refusal (stopOnRefusal) ends the priming of every worker: no further request is sent.
    let refused: RefusalStop | undefined;
    await pool(samples, o.concurrency, async (s) => {
      if (refused) return;
      try {
        const { startedAt } = await call(o, deps, makePrefix(o.runSalt, s.id, o.prefixTokens, o.filler), s.id, spent);
        // Lifetimes count from the start of the request that wrote the entry.
        primedAt.set(s.id, startedAt);
        if (o.primePauseMs) await deps.sleep(o.primePauseMs);
      } catch (err) {
        if (err instanceof RefusalStop) {
          refused = err;
          return;
        }
        deps.log(`  priming ${s.id} failed, sample dropped: ${(err as Error).message.slice(0, 160)}`);
      }
    });
    if (refused) throw refused;
    if (!primedAt.size) throw new Error("every priming request failed");
    deps.log(`priming done: ${primedAt.size} of ${samples.length} samples primed`);
    deps.onProgress?.(result);

    // Check each sample exactly once, when it reaches its age. Priming every sample first can take long (slow or
    // retried requests): a sample whose check is already overdue is primed again with a fresh prompt and checked
    // at its age from then, so no check runs at an age it wasn't planned for.
    const due = samples
      .filter((s) => primedAt.has(s.id))
      .map((s) => ({ s, at: (primedAt.get(s.id) as number) + s.ageMs, reprimes: 0 }));
    const byAge = new Map<number, boolean[]>();
    while (due.length) {
      due.sort((a, b) => a.at - b.at);
      const item = due.shift() as (typeof due)[number];
      const { s, at } = item;
      if (shouldStop(o.ages, byAge, o.replicas)) {
        deps.log("two consecutive ages fully cold: stopping");
        return finish("stopped-early");
      }
      const wait = at - deps.now();
      if (wait > 0) await deps.sleep(wait);
      const overdue = deps.now() - at;
      if (overdue > lateAfterMs(s.ageMs) && item.reprimes < MAX_REPRIMES) {
        const id = `${s.id}~${item.reprimes + 2}`;
        deps.log(`  ${formatDuration(s.ageMs)} r${s.replica}: ${formatDuration(overdue)} overdue, priming again`);
        try {
          const { startedAt } = await call(o, deps, makePrefix(o.runSalt, id, o.prefixTokens, o.filler), id, spent);
          primedAt.set(s.id, startedAt);
          prefixId.set(s.id, id);
          due.push({ s, at: startedAt + s.ageMs, reprimes: item.reprimes + 1 });
        } catch (err) {
          if (err instanceof RefusalStop) throw err;
          deps.log(`  priming ${id} failed, sample dropped: ${(err as Error).message.slice(0, 160)}`);
        }
        continue;
      }
      const pid = prefixId.get(s.id) as string;
      let got: { usage: Usage; startedAt: number; replyHeaders: Record<string, string> };
      try {
        got = await call(o, deps, makePrefix(o.runSalt, pid, o.prefixTokens, o.filler), pid, spent, true);
      } catch (err) {
        if (err instanceof RefusalStop) throw err;
        const message = (err as Error).message.slice(0, 300);
        result.checks.push({ sampleId: s.id, error: message, targetAgeMs: s.ageMs, actualAgeMs: deps.now() - (primedAt.get(s.id) as number), promptTokens: 0, cachedTokens: 0, warm: false });
        deps.log(`  ${formatDuration(s.ageMs)} r${s.replica}: ERROR ${message.slice(0, 120)}`);
        // An errored check completes its age for the stop rule but never counts as cold.
        byAge.set(s.ageMs, [...(byAge.get(s.ageMs) ?? []), true]);
        deps.onProgress?.(result);
        continue;
      }
      const { usage, startedAt } = got;
      const actualAgeMs = startedAt - (primedAt.get(s.id) as number);
      const late = actualAgeMs - s.ageMs > lateAfterMs(s.ageMs);
      const c: Check = {
        sampleId: pid,
        targetAgeMs: s.ageMs,
        actualAgeMs,
        ...(late ? { late: true } : {}),
        promptTokens: usage.promptTokens,
        cachedTokens: usage.cachedTokens,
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
      deps.onProgress?.(result);
    }
    return finish("completed");
  } catch (err) {
    return finish("failed", (err as Error).message);
  }
}

export type { Sample };
