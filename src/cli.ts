#!/usr/bin/env node
// groundtruth: measure how long a prompt cache lives on one endpoint/model.

import { appendFileSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { buildRequest, type Format, FORMATS, isGoogleFormat, keyHeaders, REASONING_LEVELS } from "./formats.ts";
import { FILLERS, type Filler, makePrefix, newRunSalt } from "./prefix.ts";
import { fetchGuarded, refusedPort } from "./ports.ts";
import { renderMarkdown } from "./report.ts";
import { DEFAULT_REPLY_HEADERS, type Deps, describeRequest, PROBE_VERSION, redactSecrets, type RunOptions, requestProblems, runProbe, secretsOf } from "./run.ts";
import { agesFor, documentedFor, formatDuration, planSamples, requireDense, withDocumented } from "./schedule.ts";
import { DEFAULT_MAX_SPEND_USD, campaignBudget, GOOGLE_LIMITS, parseMaxSpendUsd, worstCaseRequestUsd } from "./spendcap.ts";
import { usageLogLine } from "./usagelog.ts";

const HELP = `groundtruth ${PROBE_VERSION}

Measures prompt-cache lifetime: primes one fresh prefix per sample and checks each exactly once at a fixed age.

Usage:
  groundtruth --base-url <url> --model <id> [options]

Required:
  --base-url <url>        API base URL including /v1 (e.g. https://api.anthropic.com/v1, or a scratch gateway on
                          http://127.0.0.1:18500-18599/v1; the Gemini API: https://generativelanguage.googleapis.com/v1beta);
                          ports 8317 and 8787 are refused
  --model <id>            model id to probe

Options:
  --format <f>            responses | chat | messages | generate-content | interactions (default: responses).
                          generate-content: POST <base>/models/<model>:generateContent (:streamGenerateContent?alt=sse
                          with --stream); interactions: POST <base>/interactions, stateless (store: false)
  --key-env <NAME>        env var holding the API key (default: CACHE_PROBE_KEY); sent as Bearer and x-api-key, on
                          generate-content and interactions as x-goog-api-key only
  --reasoning <level>     thinking level, generate-content and interactions only: minimal | low | medium | high | xhigh
                          (generationConfig.thinkingConfig.thinkingLevel; generation_config.thinking_level). Default:
                          none sent, the model's own
  --ttl <5m|1h>           explicit Anthropic-style cache_control ttl (messages; responses part-level marker)
  --beta <value>          anthropic-beta header (e.g. extended-cache-ttl-2025-04-11)
  --header <k:v>          extra header, repeatable. Never a credential header (authorization, proxy-authorization,
                          x-api-key, x-goog-api-key, any case): the key comes from --key-env alone
  --body-extra <json>     extra top-level body fields (e.g. '{"prompt_cache_options":{"ttl":"12h"}}'); recorded in the run file
  --schedule <name>       std (2.5m..2h) | long (std + 4h, 8h, 12h) | quick (2.5m, 5m, 7.5m, 10m) (default: std) |
                          control: the control alone, one priming and one immediate re-send (2 requests, each sent
                          once), no sample primed; reports warm or cold, the cached share and the output tokens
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
  --no-cache-key          don't send a per-sample prompt_cache_key (sent by default on chat/responses; never on
                          generate-content and interactions, whose API refuses a field it does not document)
  --session-id            send a per-sample session_id (OpenRouter sticky routing; not on the Google formats)
  --concurrency <n>       parallel priming requests (default: 4)
  --prime-pause <ms>      wait this long after each priming request (default 0), for a request-rate limit
  --max-requests <N>      hard per-run POST cap including controls, retries and replacement priming
  --no-retry              send each priming once even on transient failures
  --stop-on-refusal       end the run at the first quota or rate refusal (HTTP 429, HTTP 402, or an answer naming a
                          quota, usage, credit or key limit) instead of retrying it: for a subscription's quota. A
                          Google answer that ends before its completion (a stream cut off) ends it too
  --record-header <name>  response header whose value is recorded for every reply, repeatable (default:
                          x-cpa-auth-kind, CLIProxyAPI's kind of credential that answered: oauth or apikey).
                          Never name a header that can carry a credential
  --label <text>          run label used in file names and the report (default: <model>-<format>)
  --salt <text>           run salt (default: random)
  --out <dir>             output directory (default: results)
  --usage-log <file>      append one JSON line per reply: model, status and the usage as reported (for a cost
                          ledger; a streamed reply's too, read from its events), the prompt, cached and output tokens,
                          the upstream an aggregator names, the reply id and the sample's cache key or session id;
                          never a header, the prompt, the answer or the key
  --max-spend-usd <usd>   tighten the $50 Google cap (the lower of this and GT_MAX_SPEND_USD applies)
  --budget-file <path>    must match $GROUNDTRUTH_CLIENT_HOME/parity/google-api-budget.jsonl (also GT_BUDGET_FILE).
                          Paid Google calls require this client home, POSIX python3 and the direct Gemini API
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
    reasoning: { type: "string" },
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
    "max-requests": { type: "string" },
    retry: { type: "boolean", default: true },
    "stop-on-refusal": { type: "boolean", default: false },
    "prime-pause": { type: "string" },
    "record-header": { type: "string", multiple: true },
    label: { type: "string" },
    salt: { type: "string" },
    out: { type: "string", default: "results" },
    "usage-log": { type: "string" },
    "max-spend-usd": { type: "string" },
    "budget-file": { type: "string" },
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
const google = isGoogleFormat(format);
if (values.reasoning !== undefined) {
  if (!google) fail("--reasoning is sent on generate-content and interactions only (other formats: --body-extra)");
  if (!REASONING_LEVELS.includes(values.reasoning)) fail(`--reasoning must be one of ${REASONING_LEVELS.join(", ")}`);
}
if (google && values["session-id"]) fail(`--session-id: the Gemini API takes no session_id (--format ${format})`);
if (google && values.ttl) fail(`--ttl: ${format} has no cache marker to carry it (Gemini caches implicitly)`);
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

// A credential header given with --header is refused before the headers are merged (0.3.7): merged, a name equal to the
// key's own (x-goog-api-key in lower case) would silently replace the key from --key-env, and no later check could see it.
const CREDENTIAL_HEADER_NAMES = ["authorization", "proxy-authorization", "x-api-key", "x-goog-api-key"];
const extraHeaders: Record<string, string> = {};
for (const h of values.header ?? []) {
  const i = h.indexOf(":");
  if (i <= 0) fail(`--header "${h}" must be name:value`);
  const name = h.slice(0, i).trim();
  if (CREDENTIAL_HEADER_NAMES.includes(name.toLowerCase())) {
    fail(`the ${format} request is refused before anything is sent: header ${name.toLowerCase()} given with --header (the key comes from --key-env alone, sent as ${Object.keys(keyHeaders(format, "")).join(" and ")})`);
  }
  extraHeaders[name] = h.slice(i + 1).trim();
}
if (values.beta) extraHeaders["anthropic-beta"] = values.beta;

// --schedule control (0.3.7): the control alone, no age.
const controlOnly = values.schedule === "control";
if (controlOnly && (values.ages || values.documented)) fail("--schedule control checks no age: no --ages, no --documented");
let ages: number[] = [];
try {
  if (!controlOnly) {
    ages = withDocumented(agesFor(values.schedule, values.ages), documentedFor(values.ttl, bodyExtra, values.documented));
    requireDense(ages);
  }
} catch (err) {
  fail((err as Error).message);
}

const label = (values.label ?? `${model}-${format}${values.ttl ? `-ttl${values.ttl}` : ""}${values.reasoning ? `-${values.reasoning}` : ""}`).replace(/[^\w.-]+/g, "_");
const maxRequests = values["max-requests"];
if (maxRequests !== undefined && (!/^[0-9]+$/.test(maxRequests) || !Number.isSafeInteger(Number(maxRequests)) || Number(maxRequests) < 1)) {
  fail("--max-requests must be a positive integer");
}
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
  // The Gemini API refuses a field it does not document: no prompt_cache_key on its formats, whatever the default.
  cacheKey: values["cache-key"] && !google,
  sessionId: values["session-id"],
  reasoning: values.reasoning,
  maxRequests: maxRequests === undefined ? undefined : Number(maxRequests),
  noRetry: !values.retry,
  stopOnRefusal: values["stop-on-refusal"],
  primePauseMs: values["prime-pause"] === undefined ? 0 : int(values["prime-pause"], "prime-pause", 0),
  controlOnly,
  replyHeaders: values["record-header"]?.length ? values["record-header"].map((h) => h.trim().toLowerCase()) : [...DEFAULT_REPLY_HEADERS],
  warmFraction: values["warm-fraction"] === undefined ? 0.5 : Number(values["warm-fraction"]),
};
if (!(opts.warmFraction! > 0 && opts.warmFraction! <= 1)) fail("--warm-fraction must be in (0, 1]");
for (const h of opts.replyHeaders ?? []) {
  if (/^(authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-goog-api-key)$|token|secret|session/.test(h)) fail(`--record-header ${h}: a header that can carry a credential is never recorded`);
}

// The final request of a Google format, as it will be sent (0.3.7): --header and --body-extra may not add what the
// format must not carry (googleRequestProblems). Checked before a dry run prints it and before a run sends it.
const keyNamed = Object.fromEntries(Object.keys(keyHeaders(format, "")).map((name) => [name, ""]));
const finalRequest = buildRequest(format, { model, prefix: makePrefix(opts.runSalt, "control", 40, opts.filler), ttl: opts.ttl, maxOutput: opts.maxOutput, stream: opts.stream, bodyExtra, cacheKey: opts.cacheKey ? `groundtruth-${opts.runSalt}-control` : undefined, reasoning: opts.reasoning });
const problems = requestProblems(opts);
if (problems.length) fail(`the ${format} request is refused before anything is sent: ${problems.join("; ")}`);

let budgetDryLine = "";
try {
  const cap = parseMaxSpendUsd(values["max-spend-usd"] ?? DEFAULT_MAX_SPEND_USD);
  if (google) {
    const { promptTokens, maxOutputTokens } = GOOGLE_LIMITS;
    const oneReq = worstCaseRequestUsd(model, promptTokens, maxOutputTokens);
    const hold = `pre-request reserve $${oneReq.toFixed(6)}/req at ${promptTokens}+${maxOutputTokens} tokens`;
    if (values["dry-run"] && !process.env.GROUNDTRUTH_CLIENT_HOME && !values["budget-file"] && !process.env.GT_BUDGET_FILE) {
      budgetDryLine = `spend cap: REFUSED without GROUNDTRUTH_CLIENT_HOME (${hold})\n`;
    } else {
      opts.budget = campaignBudget(values["budget-file"], cap);
      if (values["dry-run"]) {
        const stat = opts.budget.status();
        const ceiling = Number.isInteger(stat.max_spend_usd) ? stat.max_spend_usd.toFixed(2) : stat.max_spend_usd;
        budgetDryLine = `spend cap: $${ceiling} cumulative max (committed $${stat.committed_usd}, in-flight $${stat.in_flight_reserved_usd}, remaining $${stat.remaining_usd}; ${hold})\n`;
        try {
          opts.budget.preflight({ model, ...GOOGLE_LIMITS });
        } catch (err) {
          budgetDryLine += `spend cap: REFUSED (${(err as Error).message})\n`;
        }
      }
    }
  }
} catch (err) {
  fail((err as Error).message);
}

if (values["dry-run"]) {
  const samples = planSamples(opts.ages, opts.replicas);
  const req = finalRequest;
  process.stdout.write(
    (controlOnly
      ? `${label}: the control alone, 2 requests (one priming and one immediate re-send, each sent once), no sample\n`
      : `${label}: ${samples.length} samples + control, ages ${opts.ages.map(formatDuration).join(", ")}\n`) +
      (opts.maxRequests ? `POST cap: ${opts.maxRequests} including controls, retries and replacement primes\n` : "") +
      budgetDryLine +
      `POST ${baseUrl.replace(/\/+$/, "")}${req.path}\nkey header: ${Object.keys(keyNamed).join(", ")} (from $${values["key-env"]}, never printed)\n` +
      `headers: ${Object.keys({ ...req.headers, ...extraHeaders }).join(", ") || "(none extra)"}\n` +
      `${JSON.stringify(req.body, null, 2)}\n` +
      `recorded in the run file as "request":\n` +
      `${JSON.stringify(describeRequest({ ...opts, headers: { ...keyNamed, ...opts.headers } }), null, 2)}\n`,
  );
  process.exit(0);
}

const key = process.env[values["key-env"] as string];
if (!key) fail(`environment variable ${values["key-env"]} is not set`);
opts.headers = { ...keyHeaders(format, key), ...opts.headers };
// An answer may echo the key it was sent (an HTTP 400 naming it): never in the usage log or on the terminal (0.3.7).
const secrets = secretsOf(opts.headers);

mkdirSync(values.out as string, { recursive: true });
const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
const base = join(values.out as string, `${label}-${stamp}`);

const deps: Deps = {
  now: () => Date.now(),
  sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
  send: async (url, headers, body) => {
    const res = await fetchGuarded(url, { method: "POST", headers, body, signal: AbortSignal.timeout(300_000) }, fetch, opts.maxRequests ? 0 : undefined);
    const text = await res.text();
    const contentType = res.headers.get("content-type") ?? undefined;
    if (values["usage-log"]) appendFileSync(values["usage-log"], `${JSON.stringify(usageLogLine(label, body, res.status, text, new Date(), url, { format, secrets, contentType }))}\n`);
    const replyHeaders: Record<string, string> = {};
    for (const name of opts.replyHeaders ?? []) {
      const v = res.headers.get(name);
      if (v !== null) replyHeaders[name] = v;
    }
    return { status: res.status, text, headers: replyHeaders };
  },
  log: (line) => process.stderr.write(`[${new Date().toISOString().slice(11, 19)}] ${redactSecrets(line, secrets)}\n`),
  onProgress: (r) => writeFileSync(`${base}.partial.json`, redactSecrets(JSON.stringify(r, null, 2), secrets)),
};

const result = await runProbe(opts, deps);
// runProbe keeps the key out of its result; written once more through the redaction, whatever it holds
writeFileSync(`${base}.json`, redactSecrets(JSON.stringify(result, null, 2), secrets));
writeFileSync(`${base}.md`, redactSecrets(renderMarkdown(result), secrets));
try {
  (await import("node:fs")).rmSync(`${base}.partial.json`, { force: true });
} catch {
  /* ignore */
}
process.stderr.write(`\n${redactSecrets(renderMarkdown(result), secrets)}\nwrote ${base}.json and ${base}.md\n`);
process.exit(result.status === "failed" ? 1 : 0);
