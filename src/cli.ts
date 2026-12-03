#!/usr/bin/env node
// groundtruth: measure how long a prompt cache lives on one endpoint/model.

import { appendFileSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { buildRequest, type Format, FORMATS } from "./formats.ts";
import { FILLERS, type Filler, makePrefix, newRunSalt } from "./prefix.ts";
import { fetchGuarded, refusedPort } from "./ports.ts";
import { renderMarkdown } from "./report.ts";
import { DEFAULT_REPLY_HEADERS, type Deps, describeRequest, PROBE_VERSION, type RunOptions, runProbe } from "./run.ts";
import { agesFor, documentedFor, formatDuration, planSamples, requireDense, withDocumented } from "./schedule.ts";
import { usageLogLine } from "./usagelog.ts";

const HELP = `groundtruth ${PROBE_VERSION}

Measures prompt-cache lifetime: primes one fresh prefix per sample and checks each exactly once at a fixed age.

Usage:
  groundtruth --base-url <url> --model <id> [options]

Required:
  --base-url <url>        API base URL including /v1 (e.g. https://api.anthropic.com/v1, or a scratch gateway on
                          http://127.0.0.1:18500-18599/v1); ports 8317 and 8787 are refused
  --model <id>            model id to probe

Options:
  --format <f>            responses | chat | messages (default: responses)
  --key-env <NAME>        env var holding the API key (default: CACHE_PROBE_KEY); sent as Bearer and x-api-key
  --ttl <5m|1h>           explicit Anthropic-style cache_control ttl (messages; responses part-level marker)
  --beta <value>          anthropic-beta header (e.g. extended-cache-ttl-2025-04-11)
  --header <k:v>          extra header, repeatable
  --body-extra <json>     extra top-level body fields (e.g. '{"prompt_cache_options":{"ttl":"12h"}}'); recorded in the run file
  --schedule <name>       std (2.5m..2h) | long (std + 4h, 8h, 12h) | quick (2.5m, 5m, 7.5m, 10m) (default: std)
  --ages <list>           more ages, comma-separated (e.g. 30m,65m), instead of --schedule. Every run checks at once,
                          then at 2.5m, 5m and 7.5m: those are always added
  --documented <list>     the route's documented cache lifetimes, comma-separated (e.g. 30m). Each documented
                          lifetime is checked exactly, and an age just after it: the lifetime the run asks (--ttl,
                          or prompt_cache_retention / prompt_cache_options.ttl in --body-extra) in place of these
  --replicas <n>          samples per age (default: 3)
  --prefix-tokens <n>     approximate prefix size (default: 2500; must exceed the provider's minimum)
  --filler <words|list>   filler text of the prefix (default: words, random words; list: plain numbered sentences,
                          for a model that refuses the random words). Does not change caching
  --max-output <n>        max output tokens per call (default: 16)
  --warm-fraction <f>     share of the prompt that must be cached for a warm check (default: 0.5)
  --stream                use streaming responses
  --no-cache-key          don't send a per-sample prompt_cache_key (sent by default on chat/responses)
  --session-id            send a per-sample session_id (OpenRouter sticky routing)
  --concurrency <n>       parallel priming requests (default: 4)
  --prime-pause <ms>      wait this long after each priming request (default 0), for a request-rate limit
  --stop-on-refusal       end the run at the first quota or rate refusal (HTTP 429, HTTP 402, or an answer naming a
                          quota, usage, credit or key limit) instead of retrying it: for a subscription's quota
  --record-header <name>  response header whose value is recorded for every reply, repeatable (default:
                          x-cpa-auth-kind, CLIProxyAPI's kind of credential that answered: oauth or apikey).
                          Never name a header that can carry a credential
  --label <text>          run label used in file names and the report (default: <model>-<format>)
  --salt <text>           run salt (default: random)
  --out <dir>             output directory (default: results)
  --usage-log <file>      append one JSON line per reply: model, status and the usage as reported (for a cost
                          ledger), the upstream an aggregator names, the reply id and the sample's cache key or
                          session id; never a header, the prompt or the answer
  --dry-run               print the plan and one request body, send nothing
  -h, --help              show this help
`;

function fail(msg: string): never {
  process.stderr.write(`error: ${msg}\n\n${HELP}`);
  process.exit(2);
}

function int(value: string | undefined, name: string, def: number): number {
  if (value === undefined) return def;
  const n = Number(value);
  if (!Number.isInteger(n) || n < 1) fail(`--${name} must be a positive integer`);
  return n;
}

const { values } = parseArgs({
  options: {
    "base-url": { type: "string" },
    model: { type: "string" },
    format: { type: "string", default: "responses" },
    "key-env": { type: "string", default: "CACHE_PROBE_KEY" },
    ttl: { type: "string" },
    beta: { type: "string" },
    header: { type: "string", multiple: true },
    "body-extra": { type: "string" },
    schedule: { type: "string" },
    ages: { type: "string" },
    documented: { type: "string" },
    replicas: { type: "string" },
    "prefix-tokens": { type: "string" },
    filler: { type: "string", default: "words" },
    "max-output": { type: "string" },
    "warm-fraction": { type: "string" },
    stream: { type: "boolean", default: false },
    "cache-key": { type: "boolean", default: true },
    "session-id": { type: "boolean", default: false },
    concurrency: { type: "string" },
    "stop-on-refusal": { type: "boolean", default: false },
    "prime-pause": { type: "string" },
    "record-header": { type: "string", multiple: true },
    label: { type: "string" },
    salt: { type: "string" },
    out: { type: "string", default: "results" },
    "usage-log": { type: "string" },
    "dry-run": { type: "boolean", default: false },
    help: { type: "boolean", short: "h", default: false },
  },
  strict: true,
  allowNegative: true,
});

if (values.help) {
  process.stdout.write(HELP);
  process.exit(0);
}
const baseUrl = values["base-url"] ?? fail("--base-url is required");
const portRefusal = refusedPort(baseUrl);
if (portRefusal) fail(portRefusal);
const model = values.model ?? fail("--model is required");
const format = values.format as Format;
if (!FORMATS.includes(format)) fail(`--format must be one of ${FORMATS.join(", ")}`);
if (values.ttl && !/^\d+(m|h)$/.test(values.ttl)) fail("--ttl must look like 5m or 1h");
if (!FILLERS.includes(values.filler as Filler)) fail(`--filler must be one of ${FILLERS.join(", ")}`);

let bodyExtra: Record<string, unknown> | undefined;
if (values["body-extra"]) {
  try {
    bodyExtra = JSON.parse(values["body-extra"]);
  } catch {
    fail("--body-extra must be valid JSON");
  }
}

const extraHeaders: Record<string, string> = {};
for (const h of values.header ?? []) {
  const i = h.indexOf(":");
  if (i <= 0) fail(`--header "${h}" must be name:value`);
  extraHeaders[h.slice(0, i).trim()] = h.slice(i + 1).trim();
}
if (values.beta) extraHeaders["anthropic-beta"] = values.beta;

let ages: number[];
try {
  ages = withDocumented(agesFor(values.schedule, values.ages), documentedFor(values.ttl, bodyExtra, values.documented));
  requireDense(ages);
} catch (err) {
  fail((err as Error).message);
}

const label = (values.label ?? `${model}-${format}${values.ttl ? `-ttl${values.ttl}` : ""}`).replace(/[^\w.-]+/g, "_");
const opts: RunOptions = {
  baseUrl,
  format,
  model,
  ttl: values.ttl,
  headers: extraHeaders,
  bodyExtra,
  ages,
  replicas: int(values.replicas, "replicas", 3),
  maxOutput: int(values["max-output"], "max-output", 16),
  stream: values.stream,
  prefixTokens: int(values["prefix-tokens"], "prefix-tokens", 2500),
  filler: values.filler as Filler,
  runSalt: values.salt ?? newRunSalt(),
  concurrency: int(values.concurrency, "concurrency", 4),
  label,
  cacheKey: values["cache-key"],
  sessionId: values["session-id"],
  stopOnRefusal: values["stop-on-refusal"],
  primePauseMs: values["prime-pause"] === undefined ? 0 : int(values["prime-pause"], "prime-pause", 0),
  replyHeaders: values["record-header"]?.length ? values["record-header"].map((h) => h.trim().toLowerCase()) : [...DEFAULT_REPLY_HEADERS],
  warmFraction: values["warm-fraction"] === undefined ? 0.5 : Number(values["warm-fraction"]),
};
if (!(opts.warmFraction! > 0 && opts.warmFraction! <= 1)) fail("--warm-fraction must be in (0, 1]");
for (const h of opts.replyHeaders ?? []) {
  if (/^(authorization|proxy-authorization|cookie|set-cookie|x-api-key)$|token|secret|session/.test(h)) fail(`--record-header ${h}: a header that can carry a credential is never recorded`);
}

if (values["dry-run"]) {
  const samples = planSamples(opts.ages, opts.replicas);
  const req = buildRequest(format, { model, prefix: makePrefix(opts.runSalt, "control", 40, opts.filler), ttl: opts.ttl, maxOutput: opts.maxOutput, stream: opts.stream, bodyExtra, cacheKey: opts.cacheKey ? `groundtruth-${opts.runSalt}-control` : undefined });
  process.stdout.write(
    `${label}: ${samples.length} samples + control, ages ${opts.ages.map(formatDuration).join(", ")}\n` +
      `POST ${baseUrl.replace(/\/+$/, "")}${req.path}\nheaders: ${Object.keys({ ...req.headers, ...extraHeaders }).join(", ") || "(none extra)"}\n` +
      `${JSON.stringify(req.body, null, 2)}\n` +
      `recorded in the run file as "request":\n` +
      // The key headers are added only when a run starts: named here as they will be, never with a value.
      `${JSON.stringify(describeRequest({ ...opts, headers: { authorization: "", "x-api-key": "", ...opts.headers } }), null, 2)}\n`,
  );
  process.exit(0);
}

const key = process.env[values["key-env"] as string];
if (!key) fail(`environment variable ${values["key-env"]} is not set`);
opts.headers = { authorization: `Bearer ${key}`, "x-api-key": key, ...opts.headers };

mkdirSync(values.out as string, { recursive: true });
const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
const base = join(values.out as string, `${label}-${stamp}`);

const deps: Deps = {
  now: () => Date.now(),
  sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
  send: async (url, headers, body) => {
    const res = await fetchGuarded(url, { method: "POST", headers, body, signal: AbortSignal.timeout(300_000) });
    const text = await res.text();
    if (values["usage-log"]) appendFileSync(values["usage-log"], `${JSON.stringify(usageLogLine(label, body, res.status, text, new Date()))}\n`);
    const replyHeaders: Record<string, string> = {};
    for (const name of opts.replyHeaders ?? []) {
      const v = res.headers.get(name);
      if (v !== null) replyHeaders[name] = v;
    }
    return { status: res.status, text, headers: replyHeaders };
  },
  log: (line) => process.stderr.write(`[${new Date().toISOString().slice(11, 19)}] ${line}\n`),
  onProgress: (r) => writeFileSync(`${base}.partial.json`, JSON.stringify(r, null, 2)),
};

const result = await runProbe(opts, deps);
writeFileSync(`${base}.json`, JSON.stringify(result, null, 2));
writeFileSync(`${base}.md`, renderMarkdown(result));
try {
  (await import("node:fs")).rmSync(`${base}.partial.json`, { force: true });
} catch {
  /* ignore */
}
process.stderr.write(`\n${renderMarkdown(result)}\nwrote ${base}.json and ${base}.md\n`);
process.exit(result.status === "failed" ? 1 : 0);
