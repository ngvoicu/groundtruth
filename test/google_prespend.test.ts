// The probe's pre-spend fixes on the Gemini API (0.3.7), each with the case that showed it:
// - the control alone (`--schedule control`): 2 requests, no sample primed, its output tokens reported;
// - a key an answer echoes is never written: result, report, log, usage log, terminal;
// - an error inside an HTTP 200 stream is a failed request, never a warm one, and a refusal under --stop-on-refusal;
//   so is a generateContent finish reason Pi reads as an error (SAFETY, ...), never sent again; under
//   --stop-on-refusal a stream cut off ends the run after its one call, on a ladder too;
// - the final request of a Google format cannot carry a forbidden header or body field, whatever the flags, and no
//   --header can carry a credential (x-goog-api-key in lower case included);
// - --usage-log reads a streamed reply as the run does, a stream cut off before any usage, model or id included;
// - a terminal refusal ends the priming of every worker at once, one that waits to retry a transient failure included.
// Answers are the synthetic fixtures of test/fixtures/google_wire or built here; nothing reaches a network (the CLI
// runs get an in-memory fetch).
import assert from "node:assert/strict";
import { fixtureBudget } from "./google_fixture.ts";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { setImmediate as settled } from "node:timers/promises";
import { failedFinish, type Format, GOOGLE_FINISHED, googleRequestProblems, inBandError, keyHeaders, readAnswer, readStreamUsage } from "../src/formats.ts";
import { renderMarkdown } from "../src/report.ts";
import { type Deps, redactSecrets, type RunOptions, runProbe, secretsOf } from "../src/run.ts";
import { agesFor } from "../src/schedule.ts";
import { BudgetCapError, FileBudgetGuard } from "../src/spendcap.ts";
import { isEventStream, usageLogLine } from "../src/usagelog.ts";

const WIRE = join(import.meta.dirname, "fixtures", "google_wire");
/** A fixture's body as Google sends it: its last frame closed by its blank line; `crlf`: CRLF line endings. */
const wire = (name: string, crlf = false) => {
  const text = `${readFileSync(join(WIRE, name), "utf8")}\n`;
  return crlf ? text.replace(/\n/g, "\r\n") : text;
};
const GOOGLE: ("generate-content" | "interactions")[] = ["generate-content", "interactions"];
// key-shaped, built so that no file holds one whole (harness/scan_secrets.py)
const KEY = `AIza${"SYNTHETIC".repeat(3)}_0123456789`;
const CLI = new URL("../src/cli.ts", import.meta.url).pathname;

function opts(format: Format, over: Partial<RunOptions> = {}): RunOptions {
  return {
    budget: fixtureBudget(), baseUrl: "https://generativelanguage.googleapis.com/v1beta", format, model: "gemini-4-neon", headers: keyHeaders(format, KEY),
    ages: [150_000], replicas: 1, maxOutput: 16, stream: true, prefixTokens: 15, runSalt: "pre", concurrency: 1,
    label: "pre", reasoning: "low", ...over,
  };
}

function deps(answers: (n: number) => { status: number; text: string }) {
  let clock = 1_000_000;
  const sent: string[] = [];
  const log: string[] = [];
  const d: Deps = {
    now: () => clock,
    sleep: async (ms) => { clock += ms; },
    log: (line) => log.push(line),
    send: async (url) => {
      sent.push(url);
      return answers(sent.length);
    },
  };
  return { d, sent, log };
}

// --- 1. the control alone ---------------------------------------------------------------------------------------------

test("--schedule control: one priming and one re-send, no sample, the output tokens and cached share (both formats)", async () => {
  for (const format of GOOGLE) {
    const { d, sent } = deps((n) => ({ status: 200, text: wire(n === 1 ? `${format}-cold.sse` : `${format}-warm.sse`) }));
    const r = await runProbe(opts(format, { controlOnly: true, ages: [] }), d);
    assert.equal(sent.length, 2, format);
    assert.equal(r.status, "completed", format);
    assert.equal(r.controlOnly, true);
    assert.deepEqual(r.checks, []);
    assert.equal(r.control?.warm, true);
    assert.equal(r.control?.cachedShare, Math.round((21959 / 24013) * 10_000) / 10_000);
    const [primeOut, primeThoughts, checkOut, checkThoughts] = format === "generate-content" ? [30, 29, 38, 37] : [34, 33, 42, 41];
    const version = format === "generate-content" ? { modelVersion: "gemini-4-neon" } : {};
    assert.deepEqual(r.control?.prime, { ...version, promptTokens: 24013, cachedTokens: 0, outputTokens: primeOut, thoughtTokens: primeThoughts });
    assert.deepEqual(r.control?.check, { ...version, promptTokens: 24013, cachedTokens: 21959, outputTokens: checkOut, thoughtTokens: checkThoughts });
    assert.deepEqual([r.spent?.requests, r.spent?.outputTokens, r.spent?.thoughtTokens], [2, primeOut + checkOut, primeThoughts + checkThoughts]);
    const md = renderMarkdown(r);
    assert.match(md, /cached share 91\.5%/);
    assert.doesNotMatch(md, /Lifetime:/, "the control alone measures no lifetime");
    assert.match(md, new RegExp(`output tokens: priming ${primeOut} \\(thoughts ${primeThoughts}\\), re-send ${checkOut} \\(thoughts ${checkThoughts}\\)`));
    assert.match(md, /The control alone/);
  }
});

test("--schedule control: a cold re-send ends it, a failed priming is not sent again", async () => {
  const cold = deps(() => ({ status: 200, text: wire("interactions-cold.sse") }));
  const r = await runProbe(opts("interactions", { controlOnly: true, ages: [] }), cold.d);
  assert.equal(cold.sent.length, 2);
  assert.equal(r.status, "no-observable-cache");
  const down = deps(() => ({ status: 503, text: "unavailable" }));
  const f = await runProbe(opts("generate-content", { controlOnly: true, ages: [] }), down.d);
  assert.equal(down.sent.length, 1, "the control alone retries nothing");
  assert.equal(f.status, "failed");
});

test("the CLI's dry run of --schedule control: 2 requests, no age", () => {
  const NO_NETWORK = "data:text/javascript,globalThis.fetch=()=>{throw new Error('a dry run sent a request')}";
  for (const format of GOOGLE) {
    const r = spawnSync(process.execPath, ["--import", NO_NETWORK, CLI, "--base-url", "https://generativelanguage.googleapis.com/v1beta", "--format", format, "--model", "gemini-4-neon", "--reasoning", "low", "--schedule", "control", "--prefix-tokens", "24000", "--dry-run"], { encoding: "utf8" });
    assert.equal(r.status, 0, r.stderr);
    assert.match(r.stdout, /: the control alone, 2 requests \(one priming and one immediate re-send, each sent once\), no sample$/m);
  }
  const both = spawnSync(process.execPath, ["--import", NO_NETWORK, CLI, "--base-url", "https://x.invalid/v1", "--model", "m", "--schedule", "control", "--ages", "30m", "--dry-run"], { encoding: "utf8" });
  assert.equal(both.status, 2);
  assert.match(both.stderr, /--schedule control checks no age/);
});

// --- 4. a key an answer echoes ------------------------------------------------------------------------------------

test("an HTTP 400 echoing the key: never in the result, the report or the log, its status kept", async () => {
  // a key with characters that URL-encoding changes, to see its encoded form redacted too
  for (const key of [KEY, `${KEY}+/=x`]) {
    for (const format of GOOGLE) {
      const echo = `Rejected provided key ${key} (${encodeURIComponent(key)}); header x-goog-api-key: ${key}`;
      const { d, log } = deps(() => ({ status: 400, text: JSON.stringify({ error: { code: 400, message: echo } }) }));
      const r = await runProbe(opts(format, { controlOnly: true, ages: [], headers: keyHeaders(format, key) }), d);
      const all = [JSON.stringify(r), renderMarkdown(r), log.join("\n")].join("\n");
      for (const form of [key, encodeURIComponent(key), KEY]) assert.equal(all.split(form).length - 1, 0, `${format} ${form}`);
      assert.match(r.error ?? "", /HTTP 400/);
      assert.match(r.error ?? "", /\[REDACTED\]/);
    }
  }
  assert.deepEqual(secretsOf({ Authorization: "Bearer abcdef123", "x-goog-api-key": "k" }).sort(), ["Bearer abcdef123", "Bearer%20abcdef123", "abcdef123"].sort());
  assert.equal(redactSecrets("a Bearer abcdef123 b abcdef123", secretsOf({ authorization: "Bearer abcdef123" })), "a [REDACTED] b [REDACTED]");
});

/** Runs the CLI with an in-memory fetch (`mock`: the body of `async (url, init) => Response`) in a fresh folder. */
function cliRun(mock: string, args: string[]) {
  const dir = mkdtempSync(join(tmpdir(), "gt-prespend-"));
  const mod = join(dir, "mock.mjs");
  writeFileSync(mod, `import { appendFileSync, readFileSync } from "node:fs";\nconst CALLS = ${JSON.stringify(join(dir, "calls.jsonl"))};\nglobalThis.fetch = async (url, init) => { appendFileSync(CALLS, JSON.stringify({ url: String(url) }) + "\\n"); ${mock} };\n`);
  const env = { ...process.env, GROUNDTRUTH_CLIENT_HOME: dir, CACHE_PROBE_KEY: KEY };
  const r = spawnSync(process.execPath, ["--import", mod, CLI, "--base-url", "https://generativelanguage.googleapis.com/v1beta", "--model", "gemini-4-neon", "--out", join(dir, "out"), "--usage-log", join(dir, "usage.jsonl"), ...args], { encoding: "utf8", env });
  // a CLI refused before anything is sent writes no output folder
  const files = existsSync(join(dir, "out")) ? Object.fromEntries(readdirSync(join(dir, "out")).map((f) => [f, readFileSync(join(dir, "out", f), "utf8")])) : {};
  const read = (f: string) => { try { return readFileSync(join(dir, f), "utf8"); } catch { return ""; } };
  const out = { r, files, usage: read("usage.jsonl"), calls: read("calls.jsonl").trim().split("\n").filter(Boolean).length };
  rmSync(dir, { recursive: true, force: true });
  return out;
}

test("the CLI: a 400 echoing the key leaves it in no output, file or usage log", () => {
  for (const format of GOOGLE) {
    const mock = `const key = new Headers(init.headers).get("x-goog-api-key"); return new Response(JSON.stringify({ error: { code: 400, status: "INVALID_ARGUMENT", message: "Rejected provided key " + key + " / " + encodeURIComponent(key) } }), { status: 400 });`;
    const { r, files, usage, calls } = cliRun(mock, ["--format", format, "--schedule", "control"]);
    assert.equal(r.status, 1, r.stderr);
    assert.equal(calls, 1);
    assert.deepEqual(Object.keys(files).map((f) => f.replace(/^.*\./, "")).sort(), ["json", "md"]);
    for (const [where, text] of [["stdout", r.stdout], ["stderr", r.stderr], ["usage log", usage], ...Object.entries(files)]) {
      assert.equal(text.split(KEY).length - 1, 0, `${format}: the key in ${where}`);
      assert.ok(!text.includes(encodeURIComponent(KEY)) || encodeURIComponent(KEY) === KEY, `${format}: the encoded key in ${where}`);
    }
    const result = JSON.parse(files[Object.keys(files).find((f) => f.endsWith(".json")) as string]);
    assert.match(result.error, /HTTP 400/);
    assert.equal(JSON.parse(usage.trim()).status, 400);
  }
});

// --- 5. an error inside an HTTP 200 stream ---------------------------------------------------------------------------

const warmFirstChunk = () => wire("generate-content-warm.sse").split("\n\n")[0];

test("generate-content: a warm chunk then an in-band 429 is a refusal, never a warm control", async () => {
  const refused = `${warmFirstChunk()}\n\ndata: {"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"quota limit"}}\n\n`;
  const { d, sent } = deps(() => ({ status: 200, text: refused }));
  const r = await runProbe(opts("generate-content", { stopOnRefusal: true }), d);
  assert.equal(sent.length, 1, "nothing is sent after the refusal");
  assert.equal(r.status, "failed");
  assert.equal(r.control, undefined);
  assert.match(r.error ?? "", /not retried: HTTP 200 with an error inside the answer: 429 RESOURCE_EXHAUSTED/);
  // what the refused answer used is still spent
  assert.equal(r.spent?.requests, 1);
});

test("interactions: an in-band error event, a failed interaction: refusals, never warm", async () => {
  const events = wire("interactions-warm.sse").split("\n\n").filter(Boolean);
  const start = events.slice(0, 3).join("\n\n");
  const cases = [
    `${start}\n\ndata: {"event_type":"error","error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"quota"}}\n\n`,
    `${start}\n\ndata: {"event_type":"interaction.completed","interaction":{"id":"i","status":"failed","error":{"status":"RESOURCE_EXHAUSTED","message":"quota"},"usage":{"total_input_tokens":24013,"total_cached_tokens":21959}}}\n\n`,
    `${start}\n\ndata: {"event_type":"interaction.failed","interaction":{"id":"i","error":{"code":429,"message":"quota"}}}\n\n`,
  ];
  for (const text of cases) {
    const { d, sent } = deps(() => ({ status: 200, text }));
    const r = await runProbe(opts("interactions", { stopOnRefusal: true }), d);
    assert.equal(sent.length, 1, text);
    assert.equal(r.status, "failed");
    assert.equal(r.control, undefined);
    assert.match(r.error ?? "", /not retried: HTTP 200 with an error inside the answer: 429/);
  }
});

test("a Google stream that ends before its completion is a failed check, never counted", async () => {
  for (const format of GOOGLE) {
    const truncated = format === "generate-content"
      ? `${warmFirstChunk()}\n\n`
      : wire("interactions-warm.sse").split("\n\n").filter((e) => e && !e.includes("interaction.completed") && !e.includes("[DONE]")).join("\n\n") + "\n\n";
    const read = readAnswer(format, truncated);
    assert.equal(read.completed, false, format);
    // the control's re-send answers truncated: the run fails, the control is not warm
    const { d, sent } = deps((n) => ({ status: 200, text: n === 1 ? wire(`${format}-cold.sse`) : truncated }));
    const r = await runProbe(opts(format), d);
    assert.equal(sent.length, 2, format);
    assert.equal(r.status, "failed");
    assert.match(r.error ?? "", /re-send failed.*ended before its completion/);
  }
  // the whole fixtures complete, CRLF or LF
  for (const format of GOOGLE) for (const crlf of [false, true]) assert.equal(readAnswer(format, wire(`${format}-warm.sse`, crlf)).completed, true);
  // the other formats need no completion event
  assert.equal(readAnswer("responses", 'data: {"type":"response.created"}\n\n').completed, true);
});

test("in-band errors: their status, and the formats' own error events", () => {
  assert.deepEqual(inBandError("generate-content", { error: { code: 429, status: "RESOURCE_EXHAUSTED", message: "m" } }), { status: 429, kind: "RESOURCE_EXHAUSTED", message: "m" });
  assert.equal(inBandError("generate-content", { error: { status: "PERMISSION_DENIED", message: "m" } })?.status, 403);
  assert.equal(inBandError("interactions", { status: "cancelled", id: "i" })?.status, 502);
  assert.equal(inBandError("responses", { type: "response.failed", response: { error: { code: "rate_limit_exceeded", message: "m" } } })?.status, 429);
  assert.equal(inBandError("messages", { type: "error", error: { type: "overloaded_error", message: "m" } })?.status, 502);
  assert.equal(inBandError("responses", { id: "r", error: null, status: "completed" }), undefined);
  assert.equal(inBandError("interactions", { event_type: "interaction.start", interaction: { status: "in_progress" } }), undefined);
  // usage read as before, whatever follows
  assert.deepEqual(readStreamUsage("generate-content", wire("generate-content-warm.sse")), { promptTokens: 24013, cachedTokens: 21959, outputTokens: 38, thoughtTokens: 37 });
});

/** The warm generateContent fixture with its finish reason replaced: streamed (SSE) or whole (JSON). */
const gcFinished = (reason: string, stream: boolean, crlf = false) =>
  stream
    ? wire("generate-content-warm.sse", crlf).replace('"finishReason":"STOP"', `"finishReason":"${reason}"`)
    : readFileSync(join(WIRE, "generate-content-warm.json"), "utf8").replace('"finishReason": "STOP"', `"finishReason": "${reason}"`);
/** A cold generateContent answer, streamed or whole. */
const gcCold = (stream: boolean) => {
  if (stream) return wire("generate-content-cold.sse");
  const whole = JSON.parse(readFileSync(join(WIRE, "generate-content-warm.json"), "utf8"));
  delete whole.usageMetadata.cachedContentTokenCount;
  delete whole.usageMetadata.cacheTokensDetails;
  return JSON.stringify(whole);
};
// Pi's mapStopReason (pi-ai google-shared.js) maps each of these to an error; the last one is a reason it does not know
const FAILED_FINISH = ["SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY", "MALFORMED_FUNCTION_CALL", "OTHER", "LANGUAGE", "FINISH_REASON_UNSPECIFIED", "A_REASON_NOT_YET_KNOWN"];

test("generateContent: a finish reason Pi reads as an error (SAFETY, ...) is a failed answer; STOP and MAX_TOKENS end well", () => {
  for (const stream of [true, false]) {
    for (const reason of FAILED_FINISH) {
      const read = readAnswer("generate-content", gcFinished(reason, stream));
      assert.equal(read.error?.finishReason, reason, `${reason} stream ${stream}`);
      assert.equal(read.error?.status, 502);
      // what it used is still read, so that it is counted as spent
      assert.equal(read.usage?.cachedTokens, 21959);
    }
    for (const reason of GOOGLE_FINISHED) {
      const read = readAnswer("generate-content", gcFinished(reason, stream));
      assert.equal(read.error, undefined, reason);
      assert.equal(read.completed, true, reason);
    }
  }
  assert.deepEqual([...GOOGLE_FINISHED], ["STOP", "MAX_TOKENS", "CONTINUATION"]);
  assert.equal(readAnswer("generate-content", gcFinished("SAFETY", true, true)).error?.finishReason, "SAFETY", "CRLF");
  // a blocked prompt: no candidate, its block reason
  assert.equal(failedFinish("generate-content", { promptFeedback: { blockReason: "PROHIBITED_CONTENT" } })?.finishReason, "PROHIBITED_CONTENT");
  assert.equal(failedFinish("generate-content", { candidates: [{ finishReason: "STOP" }], promptFeedback: {} }), undefined);
  assert.equal(failedFinish("interactions", { candidates: [{ finishReason: "SAFETY" }] }), undefined);
});

test("generateContent: a SAFETY answer with warm usage is never a warm control or check, and is not sent again", async () => {
  for (const stream of [true, false]) {
    // the control's re-send stopped by SAFETY, its usage warm
    const resend = deps((n) => ({ status: 200, text: n === 1 ? gcCold(stream) : gcFinished("SAFETY", stream) }));
    const r = await runProbe(opts("generate-content", { stream }), resend.d);
    assert.equal(resend.sent.length, 2, `stream ${stream}`);
    assert.equal(r.status, "failed");
    assert.equal(r.control, undefined, "no warm control");
    assert.match(r.error ?? "", /re-send failed.*finishReason SAFETY/);
    assert.equal(r.spent?.requests, 2, "what it used is still spent");
    // the first priming stopped by SAFETY on an ordinary ladder, no --stop-on-refusal: sent once, never retried
    const prime = deps(() => ({ status: 200, text: gcFinished("SAFETY", stream) }));
    const p = await runProbe(opts("generate-content", { stream, ages: agesFor("quick", undefined), replicas: 3, concurrency: 4 }), prime.d);
    assert.equal(prime.sent.length, 1, "a failed answer is never sent again");
    assert.equal(p.status, "failed");
    assert.equal(p.control, undefined);
    assert.match(p.error ?? "", /not sent again: the answer stopped with finishReason SAFETY/);
    // a sample's check stopped by SAFETY: an error, neither warm nor cold
    const check = deps((n) => ({ status: 200, text: n === 2 ? gcFinished("STOP", stream) : n === 4 ? gcFinished("SAFETY", stream) : gcCold(stream) }));
    const c = await runProbe(opts("generate-content", { stream }), check.d);
    assert.equal(check.sent.length, 4);
    assert.equal(c.control?.warm, true);
    assert.equal(c.checks.length, 1);
    assert.equal(c.checks[0].warm, false);
    assert.match(c.checks[0].error ?? "", /finishReason SAFETY/);
    // MAX_TOKENS ended well: a warm control
    const long = deps((n) => ({ status: 200, text: n === 1 ? gcCold(stream) : gcFinished("MAX_TOKENS", stream) }));
    const l = await runProbe(opts("generate-content", { stream, controlOnly: true, ages: [] }), long.d);
    assert.equal(l.status, "completed");
    assert.equal(l.control?.warm, true);
  }
  // a blocked prompt is not sent again either
  const blocked = `data: {"promptFeedback":{"blockReason":"PROHIBITED_CONTENT"},"usageMetadata":{"promptTokenCount":24013,"totalTokenCount":24013},"modelVersion":"gemini-4-neon","responseId":"fx-gc-blocked"}\n\n`;
  const b = deps(() => ({ status: 200, text: blocked }));
  const br = await runProbe(opts("generate-content"), b.d);
  assert.equal(b.sent.length, 1);
  assert.match(br.error ?? "", /the prompt was blocked: PROHIBITED_CONTENT/);
});

/** A Google stream cut off before its completion: generateContent's first chunk alone, Interactions without its end. */
const cutOff = (format: Format, crlf = false) => {
  const text = format === "generate-content"
    ? `${warmFirstChunk()}\n\n`
    : `${wire("interactions-warm.sse").split("\n\n").filter((e) => e && !e.includes("interaction.completed") && !e.includes("[DONE]")).join("\n\n")}\n\n`;
  return crlf ? text.replace(/\n/g, "\r\n") : text;
};

test("an ordinary ladder under --stop-on-refusal: a stream cut off on the first priming ends the run after 1 call, not 8", async () => {
  const quick = agesFor("quick", undefined);
  for (const format of GOOGLE) {
    for (const crlf of [false, true]) {
      const { d, sent } = deps(() => ({ status: 200, text: cutOff(format, crlf) }));
      const r = await runProbe(opts(format, { ages: quick, replicas: 3, concurrency: 4, stopOnRefusal: true }), d);
      assert.equal(sent.length, 1, `${format} crlf ${crlf}`);
      assert.equal(r.status, "failed");
      assert.equal(r.control, undefined);
      assert.match(r.error ?? "", /ended before its completion .*not retried \(--stop-on-refusal\)/);
    }
    // without the flag a priming cut off is retried, as a transient failure
    const retried = deps(() => ({ status: 200, text: cutOff(format) }));
    await runProbe(opts(format, { ages: quick, replicas: 3, concurrency: 4 }), retried.d);
    assert.equal(retried.sent.length, 8, "1 + 7 retries without --stop-on-refusal");
    // a sample's priming cut off after a warm control: the run ends there, no other sample primed
    const later = deps((n) => ({ status: 200, text: n === 1 ? wire(`${format}-cold.sse`) : n === 2 ? wire(`${format}-warm.sse`) : cutOff(format) }));
    const l = await runProbe(opts(format, { ages: quick, replicas: 3, concurrency: 1, stopOnRefusal: true }), later.d);
    assert.equal(later.sent.length, 3, format);
    assert.equal(l.status, "failed");
    assert.equal(l.control?.warm, true);
    assert.match(l.error ?? "", /not retried \(--stop-on-refusal\)/);
  }
});

test("the CLI: --schedule quick --stop-on-refusal, a stream cut off on the first priming: 1 call (both formats, LF and CRLF)", () => {
  for (const format of GOOGLE) {
    for (const crlf of [false, true]) {
      const mock = `return new Response(${JSON.stringify(cutOff(format, crlf))}, { status: 200, headers: { "content-type": "text/event-stream" } });`;
      const { r, files, usage, calls } = cliRun(mock, ["--format", format, "--schedule", "quick", "--stop-on-refusal", "--stream", "--reasoning", "low"]);
      assert.equal(r.status, 1, r.stderr);
      assert.equal(calls, 1, `${format} crlf ${crlf}`);
      const result = JSON.parse(files[Object.keys(files).find((f) => f.endsWith(".json")) as string]);
      assert.equal(result.status, "failed");
      assert.match(result.error, /not retried \(--stop-on-refusal\)/);
      const lines = usage.trim().split("\n").map((l) => JSON.parse(l));
      assert.equal(lines.length, 1);
      assert.equal(lines[0].incomplete, true);
    }
  }
});

// --- 6. the final request of a Google format ---------------------------------------------------------------------------

test("googleRequestProblems: every forbidden header (any case) and body field, on the final request", () => {
  const ok = { "content-type": "application/json", "x-goog-api-key": "k" };
  assert.deepEqual(googleRequestProblems("interactions", ok, { store: false, model: "m" }), []);
  assert.deepEqual(googleRequestProblems("generate-content", ok, { contents: [] }), []);
  const headerCases: Record<string, string>[] = [{ Authorization: "x" }, { AUTHORIZATION: "Bearer x" }, { "x-api-key": "x" }, { "X-Api-Key": "x" }, { "Proxy-Authorization": "x" }, { "X-Goog-Api-Key": "second" }];
  for (const format of GOOGLE) {
    for (const h of headerCases) {
      const body = format === "interactions" ? { store: false } : {};
      assert.equal(googleRequestProblems(format, { ...ok, ...h }, body).length, 1, `${format} ${JSON.stringify(h)}`);
    }
    for (const field of ["prompt_cache_key", "session_id"]) {
      const body = { ...(format === "interactions" ? { store: false } : {}), [field]: "x" };
      assert.match(googleRequestProblems(format, ok, body).join(), new RegExp(field), format);
    }
  }
  for (const body of [{ store: true }, {}, { store: null }, { store: "false" }, { store: false, previous_interaction_id: "x" }]) {
    assert.equal(googleRequestProblems("interactions", ok, body).length, 1, JSON.stringify(body));
  }
  // the other formats: Bearer and x-api-key are theirs
  assert.deepEqual(googleRequestProblems("responses", { authorization: "Bearer x", "x-api-key": "x" }, { prompt_cache_key: "k" }), []);
});

test("the CLI refuses every forbidden override before anything is sent, a dry run too", () => {
  const NO_NETWORK = "data:text/javascript,globalThis.fetch=()=>{throw new Error('sent')}";
  const run = (...args: string[]) => spawnSync(process.execPath, ["--import", NO_NETWORK, CLI, "--base-url", "https://generativelanguage.googleapis.com/v1beta", "--model", "gemini-4-neon", "--dry-run", ...args], { encoding: "utf8" });
  const cases: [string[], RegExp][] = [];
  for (const format of GOOGLE) {
    cases.push(
      [["--format", format, "--header", "Authorization: example"], /header authorization/],
      [["--format", format, "--header", "AUTHORIZATION: Bearer example"], /header authorization/],
      [["--format", format, "--header", "x-api-key: example"], /header x-api-key/],
      [["--format", format, "--header", "X-API-KEY: example"], /header x-api-key/],
      [["--format", format, "--header", "X-Goog-Api-Key: second"], /header x-goog-api-key given with --header/],
      [["--format", format, "--body-extra", '{"prompt_cache_key":"fixture"}'], /body prompt_cache_key/],
      [["--format", format, "--body-extra", '{"session_id":"fixture"}'], /body session_id/],
    );
  }
  cases.push(
    [["--format", "interactions", "--body-extra", '{"store":true}'], /body store: must be false/],
    [["--format", "interactions", "--body-extra", '{"previous_interaction_id":"fixture"}'], /previous_interaction_id/],
    // the review's own command: every override at once
    [["--format", "interactions", "--reasoning", "low", "--header", "Authorization: example", "--header", "x-api-key: example", "--body-extra", '{"store":true,"previous_interaction_id":"fixture","session_id":"fixture","prompt_cache_key":"fixture"}'], /refused before anything is sent/],
  );
  for (const [args, message] of cases) {
    const r = run(...args);
    assert.equal(r.status, 2, args.join(" "));
    assert.match(r.stderr, message, args.join(" "));
    assert.doesNotMatch(r.stdout, /POST /, "nothing printed as a plan");
  }
  // runProbe refuses it as well, sending nothing, whoever builds the options
  return (async () => {
    const { d, sent } = deps(() => ({ status: 200, text: wire("interactions-warm.sse") }));
    const r = await runProbe(opts("interactions", { headers: { ...keyHeaders("interactions", KEY), Authorization: "Bearer x" }, bodyExtra: { store: true } }), d);
    assert.equal(sent.length, 0);
    assert.equal(r.status, "failed");
    assert.match(r.error ?? "", /refused before sending: header authorization.*body store/);
  })();
});

test("the CLI: a credential --header in any case, lower-case x-goog-api-key included, is refused before anything is sent", () => {
  const NO_NETWORK = "data:text/javascript,globalThis.fetch=()=>{throw new Error('sent')}";
  const dryRun = (...args: string[]) => spawnSync(process.execPath, ["--import", NO_NETWORK, CLI, "--base-url", "https://generativelanguage.googleapis.com/v1beta", "--model", "gemini-4-neon", "--dry-run", ...args], { encoding: "utf8" });
  const headers = ["x-goog-api-key:synthetic-override", "x-goog-api-key: synthetic-override", "X-GOOG-API-KEY: synthetic-override", "authorization: Bearer synthetic-override", "Proxy-Authorization: synthetic-override", "x-api-key: synthetic-override"];
  for (const format of GOOGLE) {
    for (const header of headers) {
      const name = header.slice(0, header.indexOf(":")).toLowerCase();
      const message = new RegExp(`refused before anything is sent: header ${name} given with --header`);
      const dry = dryRun("--format", format, "--header", header);
      assert.equal(dry.status, 2, `${format} ${header}: ${dry.stdout}`);
      assert.match(dry.stderr, message);
      assert.doesNotMatch(dry.stdout, /POST /, "nothing printed as a plan");
      // a run: refused before its first request, so the key from --key-env is never replaced
      const mock = `return new Response(${JSON.stringify(wire(`${format}-warm.sse`))}, { status: 200, headers: { "content-type": "text/event-stream" } });`;
      const { r, files, usage, calls } = cliRun(mock, ["--format", format, "--schedule", "control", "--stream", "--header", header]);
      assert.equal(r.status, 2, `${format} ${header}: ${r.stderr.slice(0, 200)}`);
      assert.equal(calls, 0, "nothing sent");
      assert.deepEqual(files, {});
      assert.equal(usage, "");
      assert.match(r.stderr, message);
      for (const text of [dry.stdout, dry.stderr, r.stdout, r.stderr]) assert.ok(!text.includes("synthetic-override"), "the value is never printed");
    }
  }
  // on every format the key comes from --key-env alone
  const other = dryRun("--format", "responses", "--header", "authorization: Bearer synthetic-override");
  assert.equal(other.status, 2);
  assert.match(other.stderr, /the responses request is refused before anything is sent: header authorization given with --header/);
  // a header that carries no credential still goes
  const ok = dryRun("--format", "interactions", "--header", "Api-Revision: 2026-05-20");
  assert.equal(ok.status, 0, ok.stderr);
  assert.match(ok.stdout, /^headers: Api-Revision$/m);
});

// --- 7. --usage-log on a streamed reply ------------------------------------------------------------------------------

test("usage log: a streamed reply's usage, tokens, model and id, as the run reads them (both formats)", () => {
  const at = new Date("2026-12-12T10:00:00Z");
  for (const format of GOOGLE) {
    for (const crlf of [false, true]) {
      const line = usageLogLine("L", JSON.stringify({ model: "gemini-4-neon" }), 200, wire(`${format}-warm.sse`, crlf), at, "https://fixture.invalid/v1beta/x", { format });
      assert.notEqual(line.note, "reply is not JSON");
      assert.equal(line.stream, true);
      const [output, thoughts, id] = format === "generate-content" ? [38, 37, "fx-gc-warm-1"] : [42, 41, "fx-int-warm-1"];
      assert.deepEqual(line.tokens, { prompt: 24013, cached: 21959, output, thoughts });
      assert.equal(line.reply_model, "gemini-4-neon");
      assert.equal(line.reply_id, id);
      assert.equal(line.incomplete, undefined);
      const usage = line.usage as Record<string, number>;
      assert.equal(format === "generate-content" ? usage.cachedContentTokenCount : usage.total_cached_tokens, 21959);
    }
  }
  // an error inside the stream, the key echoed: its status, no key
  const refused = `${warmFirstChunk()}\n\ndata: {"error":{"code":429,"status":"RESOURCE_EXHAUSTED","message":"refused ${KEY}"}}\n\n`;
  const line = usageLogLine("L", "{}", 200, refused, at, undefined, { format: "generate-content", secrets: [KEY] });
  assert.deepEqual(line.error, { status: 429, kind: "RESOURCE_EXHAUSTED", message: "refused [REDACTED]" });
  assert.equal(line.incomplete, true);
  // a whole reply records its tokens too
  const whole = usageLogLine("L", "{}", 200, readFileSync(join(WIRE, "interactions-warm.json"), "utf8"), at, undefined, { format: "interactions" });
  assert.deepEqual(whole.tokens, { prompt: 24013, cached: 21959, output: 42, thoughts: 41 });
  // without the format (older callers), as before
  assert.equal(usageLogLine("L", "{}", 200, wire("interactions-warm.sse"), at).note, "reply is not JSON");
});

test("the CLI's --usage-log on a streamed control: one line per reply with its tokens", () => {
  for (const format of GOOGLE) {
    const cold = JSON.stringify(wire(`${format}-cold.sse`));
    const warm = JSON.stringify(wire(`${format}-warm.sse`));
    const mock = `const n = readFileSync(CALLS, "utf8").trim().split("\\n").length; return new Response(n === 1 ? ${cold} : ${warm}, { status: 200, headers: { "content-type": "text/event-stream" } });`;
    const { r, files, usage, calls } = cliRun(mock, ["--format", format, "--schedule", "control", "--stream", "--reasoning", "low"]);
    assert.equal(r.status, 0, r.stderr);
    assert.equal(calls, 2);
    const lines = usage.trim().split("\n").map((l) => JSON.parse(l));
    assert.equal(lines.length, 2);
    assert.deepEqual(lines.map((l) => l.tokens.cached), [0, 21959]);
    assert.ok(lines.every((l) => l.stream === true && l.note === undefined && l.tokens.prompt === 24013));
    const result = JSON.parse(files[Object.keys(files).find((f) => f.endsWith(".json")) as string]);
    assert.equal(result.status, "completed");
    assert.equal(result.controlOnly, true);
    assert.equal(result.control.warm, true);
    assert.match(r.stderr, /control warm \(cached 21959\/24013, 91\.5%/);
    for (const text of [r.stdout, r.stderr, usage, ...Object.values(files)]) assert.equal(text.split(KEY).length - 1, 0);
  }
});

/** A stream cut off after one valid event that names no usage, model or id; `eventLine`: an `event:` line first. */
const bareCutOff = (format: Format, crlf = false, eventLine = false) => {
  const event = format === "generate-content"
    ? '{"candidates":[{"content":{"parts":[{"text":"Checking the request.","thought":true}],"role":"model"},"index":0}]}'
    : '{"event_type":"step.start","index":0,"step":{"type":"thought"}}';
  const text = `${eventLine ? "event: message\n" : ""}data: ${event}\n\n`;
  return crlf ? text.replace(/\n/g, "\r\n") : text;
};

test("usage log: a stream cut off after an event with no usage, model or id is incomplete, never 'reply is not JSON'", () => {
  const at = new Date("2026-12-12T10:00:00Z");
  for (const format of GOOGLE) {
    for (const crlf of [false, true]) {
      for (const eventLine of [false, true]) {
        for (const contentType of [undefined, "text/event-stream; charset=utf-8"]) {
          const text = bareCutOff(format, crlf, eventLine);
          const read = readAnswer(format, text);
          assert.deepEqual([read.usage, read.model, read.id, read.error], [undefined, undefined, undefined, undefined], "the event names nothing");
          const line = usageLogLine("L", JSON.stringify({ model: "gemini-4-neon" }), 200, text, at, "https://fixture.invalid/v1beta/x", { format, contentType });
          const where = `${format} crlf ${crlf} event line ${eventLine} ${contentType}`;
          assert.equal(line.incomplete, true, where);
          assert.equal(line.stream, true, where);
          assert.equal(line.note, undefined, where);
          assert.equal(line.tokens, undefined, where);
          assert.doesNotMatch(JSON.stringify(line), /reply is not JSON/);
        }
      }
    }
  }
  // by its content-type alone: a stream closed before its first event
  const empty = usageLogLine("L", "{}", 200, "", at, undefined, { format: "interactions", contentType: "text/event-stream" });
  assert.deepEqual([empty.stream, empty.incomplete, empty.note], [true, true, undefined]);
  // neither JSON nor a stream: still not JSON
  assert.equal(usageLogLine("L", "{}", 200, "<html>gateway</html>", at, undefined, { format: "generate-content" }).note, "reply is not JSON");
  assert.deepEqual(["data: {}", "event: x\ndata: {}", "\r\n: comment\r\n", "<html>", ""].map((t) => isEventStream(t)), [true, true, true, false, false]);
  assert.equal(isEventStream("", "Text/Event-Stream"), true);
  // a SAFETY answer: its error, and it ended (not incomplete); streamed and whole
  const safety = usageLogLine("L", "{}", 200, gcFinished("SAFETY", true), at, undefined, { format: "generate-content" });
  const expected = { status: 502, kind: "SAFETY", message: "the answer stopped with finishReason SAFETY, an error as Pi reads it" };
  assert.deepEqual(safety.error, expected);
  assert.equal(safety.incomplete, undefined);
  assert.deepEqual(safety.tokens, { prompt: 24013, cached: 21959, output: 38, thoughts: 37 });
  const safetyWhole = usageLogLine("L", "{}", 200, gcFinished("SAFETY", false), at, undefined, { format: "generate-content" });
  assert.deepEqual(safetyWhole.error, expected);
  assert.equal(safetyWhole.incomplete, undefined);
});

test("the CLI's --usage-log: a stream cut off after an event with no usage, model or id (both formats, LF and CRLF)", () => {
  for (const format of GOOGLE) {
    for (const text of [bareCutOff(format), bareCutOff(format, true), ""]) {
      const mock = `return new Response(${JSON.stringify(text)}, { status: 200, headers: { "content-type": "text/event-stream" } });`;
      const { r, usage, calls } = cliRun(mock, ["--format", format, "--schedule", "control", "--stream", "--reasoning", "low"]);
      assert.equal(r.status, 1, r.stderr);
      assert.equal(calls, 1, "the control alone sends its priming once");
      const lines = usage.trim().split("\n").map((l) => JSON.parse(l));
      assert.equal(lines.length, 1);
      assert.deepEqual([lines[0].status, lines[0].stream, lines[0].incomplete, lines[0].note], [200, true, true, undefined], `${format} ${JSON.stringify(text)}`);
      assert.doesNotMatch(usage, /reply is not JSON/);
    }
  }
});

// --- 8. a terminal refusal ends every worker's priming -----------------------------------------------------------------

/** One reservation asked of the ledger, and what became of it. `n` counts those of its run (its model), from 1. */
interface Attempt { n: number; model: string; sampleId: string; reservedAt: number; sentAt?: number; body?: string; settledAt: number[]; usage?: boolean }
interface Answer { status?: number; text?: string; afterMs?: number }

/**
 * Runs on one virtual clock: sleeps, delayed answers and slow settlements wake in time order, each only once every
 * continuation of the one before has run. The spend guard is counted in memory, no file and no cap; a test's
 * `reserve` may refuse an attempt, its `settle` may take time or throw.
 */
function virtual(t: TestContext, ledger: { reserve?: (a: Attempt) => void; settle?: (a: Attempt) => Promise<void> | void } = {}) {
  let clock = 0;
  const timers: { at: number; wake: () => void }[] = [];
  const wait = (ms: number) => new Promise<void>((wake) => { timers.push({ at: clock + ms, wake }); });
  const attempts: Attempt[] = [];
  t.mock.method(FileBudgetGuard.prototype, "preflight", () => {});
  t.mock.method(FileBudgetGuard.prototype, "reserve", ({ model, sampleId }: { model: string; sampleId: string }) => {
    const a: Attempt = { n: attempts.filter((x) => x.model === model).length + 1, model, sampleId, reservedAt: clock, settledAt: [] };
    attempts.push(a);
    ledger.reserve?.(a);
    return String(attempts.length - 1);
  });
  t.mock.method(FileBudgetGuard.prototype, "settle", async (id: string, { usage, complete }: { usage?: unknown; complete: boolean }) => {
    const a = attempts[Number(id)];
    a.usage = usage !== undefined && complete;
    try {
      await ledger.settle?.(a);
    } finally {
      a.settledAt.push(clock);
    }
  });
  /** Starts a run: a prompt sent before answers warm; `answer` changes or delays the answer of one attempt. */
  const start = (o: RunOptions, answer: (a: Attempt) => Answer | undefined) => {
    const log: string[] = [];
    const seen = new Set<string>();
    const send = async (_url: string, _headers: Record<string, string>, body: string) => {
      // reserved and sent in one step: the attempt just reserved is this one
      const a = attempts.at(-1) as Attempt;
      assert.deepEqual([a.model, a.sentAt], [o.model, undefined], "every request has a reservation of its own");
      Object.assign(a, { sentAt: clock, body });
      const { status = 200, text, afterMs = 0 } = answer(a) ?? {};
      const warm = seen.has(body);
      if (afterMs) await wait(afterMs);
      if (status === 200 && text === undefined) seen.add(body);
      return { status, text: text ?? wire(`${o.format}-${warm ? "warm" : "cold"}.sse`).replaceAll("gemini-4-neon", o.model) };
    };
    return runProbe(o, { now: () => clock, sleep: wait, log: (line) => log.push(line), send }).then((r) => ({ r, log }));
  };
  const finish = async <T>(...runs: Promise<T>[]): Promise<T[]> => {
    let over = false;
    const all = Promise.all(runs).finally(() => { over = true; });
    for (let wakes = 0; ; wakes++) {
      await settled();
      if (over) return all;
      assert.ok(timers.length > 0 && wakes < 2_000, "the run waits for something that never comes");
      const next = timers.sort((a, b) => a.at - b.at).shift() as (typeof timers)[number];
      clock = next.at;
      next.wake();
    }
  };
  return { attempts, wait, start, finish, now: () => clock };
}

/** A whole C2 ladder: 42 samples primed four at a time. Attempts 1 and 2 are the control's; 3 to 6 start at 3,000 ms. */
const ladder = (format: Format = "generate-content", over: Partial<RunOptions> = {}) =>
  opts(format, { ages: agesFor("std", undefined), replicas: 3, concurrency: 4, stopOnRefusal: true, ...over });
const REFUSED: Answer = { status: 429, text: "rate limit" };
const BUSY: Answer = { status: 503, text: "busy" };
/** Attempt 3 fails for a moment and waits until 5,000 ms to retry; 4, 5 and 6 answer at 3,100, 3,200 and 3,300 ms. */
const overlapping = (answers: Record<number, Answer>) => (a: Attempt): Answer | undefined =>
  a.n === 3 ? BUSY : a.n >= 4 && a.n <= 6 ? { ...answers[a.n], afterMs: (a.n - 3) * 100 } : answers[a.n];
const count = <T>(items: T[], keep: (item: T) => boolean) => items.filter(keep).length;

test("a refusal while another priming waits to retry: nothing more is reserved or sent, what started is settled once", async (t) => {
  for (const format of GOOGLE) {
    for (const down of ["once", "always"]) {
      await t.test(`${format}, the other priming down ${down}`, async (t) => {
        const v = virtual(t);
        const answer = overlapping({ 4: REFUSED });
        const [{ r, log }] = await v.finish(v.start(ladder(format), (a) => (down === "always" && a.sampleId === v.attempts[2]?.sampleId ? BUSY : answer(a))));
        assert.equal(count(v.attempts, (a) => a.sentAt !== undefined), 6, "requests started");
        assert.equal(v.attempts.length, 6, "reservations");
        assert.equal(count(v.attempts, (a) => a.reservedAt > 3_100), 0, "nothing after the refusal");
        // the answers already on their way are waited for and counted; the third settles once its wait is over, as before
        assert.deepEqual(v.attempts.map((a) => a.settledAt), [[0], [3_000], [5_000], [3_100], [3_200], [3_300]]);
        assert.deepEqual(v.attempts.map((a) => a.usage), [true, true, false, false, true, true]);
        assert.equal(r.spent?.requests, 4);
        assert.deepEqual(r.checks, []);
        assert.equal(r.status, "failed");
        assert.equal(r.error, "quota or rate refusal, not retried: HTTP 429: rate limit");
        assert.equal(count(log, (l) => /retry in/.test(l)), 1);
        assert.equal(count(log, (l) => /sample dropped/.test(l)), 0, "the waiting sample is not a failure of its own");
      });
    }
  }
});

test("the first terminal answer ends the priming when it is read, not when it is settled, and stays the run's error", async (t) => {
  const refusal = /^quota or rate refusal, not retried: HTTP 429: rate limit$/;
  const cut = /ended before its completion .*not retried \(--stop-on-refusal\)$/;
  const CUT: Answer = { text: cutOff("generate-content") };
  // `settledAt`: attempts 3 to 6. A slow settlement takes five seconds: past the other answers and the third's wait.
  const cases: { name: string; answers: Record<number, Answer>; slow?: boolean; error: RegExp; usages: number; settledAt: number[] }[] = [
    { name: "a refusal, settled slowly", answers: { 4: REFUSED }, slow: true, error: refusal, usages: 4, settledAt: [5_000, 8_100, 3_200, 3_300] },
    { name: "a cut-off answer, settled slowly, then a refusal", answers: { 4: CUT, 5: REFUSED }, slow: true, error: cut, usages: 3, settledAt: [5_000, 8_100, 3_200, 3_300] },
    { name: "a refusal, then a cut-off answer", answers: { 4: REFUSED, 5: CUT }, error: refusal, usages: 3, settledAt: [5_000, 3_100, 3_200, 3_300] },
    { name: "a refusal, then a transient failure", answers: { 4: REFUSED, 5: BUSY }, error: refusal, usages: 3, settledAt: [5_000, 3_100, 5_200, 3_300] },
  ];
  for (const { name, answers, slow, error, usages, settledAt } of cases) {
    await t.test(name, async (t) => {
      const v = virtual(t, { settle: (a) => (slow && a.n === 4 ? v.wait(5_000) : undefined) });
      const [{ r }] = await v.finish(v.start(ladder(), overlapping(answers)));
      assert.match(r.error ?? "", error);
      assert.equal(count(v.attempts, (a) => a.sentAt !== undefined), 6, "requests started");
      assert.equal(v.attempts.length, 6, "reservations");
      assert.deepEqual(v.attempts.map((a) => a.settledAt), [0, 3_000, ...settledAt].map((at) => [at]));
      assert.equal(count(v.attempts, (a) => a.usage === true), usages);
      assert.deepEqual([r.status, r.checks.length], ["failed", 0]);
      assert.equal(v.now(), Math.max(...settledAt), "the run ends once everything it started is settled");
    });
  }
});

test("a spend guard's refusal ends every worker's priming too, with or without --stop-on-refusal", async (t) => {
  for (const stopOnRefusal of [true, false]) {
    for (const at of ["reserve", "settle"] as const) {
      await t.test(`${at}, stopOnRefusal ${stopOnRefusal}`, async (t) => {
        // the fourth answer, at 3,100 ms, is fine: its settlement is refused, or the next sample's reservation, the seventh
        const refuse = (a: Attempt) => { if (a.n === (at === "reserve" ? 7 : 4)) throw new BudgetCapError("synthetic cap reached"); };
        const v = virtual(t, { [at]: refuse });
        const [{ r }] = await v.finish(v.start(ladder("generate-content", { stopOnRefusal }), overlapping({})));
        assert.equal(count(v.attempts, (a) => a.sentAt !== undefined), 6, "requests started");
        assert.equal(v.attempts.length, at === "reserve" ? 7 : 6, "reservations asked");
        assert.deepEqual(v.attempts.map((a) => a.settledAt), [[0], [3_000], [5_000], [3_100], [3_200], [3_300], ...(at === "reserve" ? [[]] : [])]);
        assert.equal(r.spent?.requests, 5);
        assert.deepEqual([r.status, r.error, r.checks.length], ["failed", "synthetic cap reached", 0]);
      });
    }
  }
});

test("a failure that is not terminal ends no other priming: a transient one is retried, the ladder completes", async (t) => {
  const cases: { name: string; over?: Partial<RunOptions>; answers: Record<number, Answer>; started: number; checks: number }[] = [
    // the control's 2, 42 primings, 42 checks, and one more per retry
    { name: "a 503", answers: {}, started: 87, checks: 42 },
    { name: "a 503, and a 429 without --stop-on-refusal", over: { stopOnRefusal: false }, answers: { 4: REFUSED }, started: 88, checks: 42 },
    { name: "a 503, and an answer stopped by SAFETY", answers: { 4: { text: gcFinished("SAFETY", true) } }, started: 86, checks: 41 },
    { name: "a 503, and a 401", answers: { 4: { status: 401, text: "bad key" } }, started: 86, checks: 41 },
  ];
  for (const { name, over, answers, started, checks } of cases) {
    await t.test(name, async (t) => {
      const v = virtual(t);
      const [{ r }] = await v.finish(v.start(ladder("generate-content", over), overlapping(answers)));
      assert.equal(count(v.attempts, (a) => a.sentAt !== undefined), started);
      assert.ok(v.attempts.every((a) => a.settledAt.length === 1));
      assert.deepEqual([r.status, r.error, r.checks.length, count(r.checks, (c) => c.warm)], ["completed", undefined, checks, checks]);
      const third = v.attempts.filter((a) => a.sampleId === v.attempts[2].sampleId);
      assert.deepEqual(third.slice(0, 2).map((a) => a.sentAt), [3_000, 5_000], "retried two seconds later");
      assert.equal(third[0].body, third[1].body, "the same request");
    });
  }
});

test("a run's stop is its own: another run on the same clock goes on, and so does a later one", async (t) => {
  const v = virtual(t);
  const refused = ladder();
  const other: RunOptions = { ...refused, model: "gemini-4-carbon" };
  const of = (o: RunOptions) => v.attempts.filter((a) => a.model === o.model);
  const [a, b] = await v.finish(v.start(refused, overlapping({ 4: REFUSED })), v.start(other, overlapping({})));
  assert.deepEqual([of(refused).length, a.r.status, a.r.checks.length], [6, "failed", 0]);
  assert.deepEqual([of(other).length, b.r.status, b.r.checks.length], [87, "completed", 42]);
  // the refused run's own options again, every answer fine
  const [again] = await v.finish(v.start(refused, () => undefined));
  assert.deepEqual([of(refused).length - 6, again.r.status, again.r.checks.length], [86, "completed", 42]);
  assert.ok(v.attempts.every((x) => x.settledAt.length === 1));
});

test("--schedule control under --stop-on-refusal: each request is still sent, reserved and settled once", async (t) => {
  const cases: [string, Record<number, Answer>, number, string][] = [
    ["both answered", {}, 2, "completed"],
    ["the priming down", { 1: BUSY }, 1, "failed"],
    ["the re-send down", { 2: BUSY }, 2, "failed"],
    ["the priming refused", { 1: REFUSED }, 1, "failed"],
    ["the re-send refused", { 2: REFUSED }, 2, "failed"],
  ];
  for (const [name, answers, started, status] of cases) {
    await t.test(name, async (t) => {
      const v = virtual(t);
      const [{ r, log }] = await v.finish(v.start(ladder("generate-content", { controlOnly: true, ages: [] }), (a) => answers[a.n]));
      assert.deepEqual(v.attempts.map((a) => a.sentAt), [0, 3_000].slice(0, started));
      assert.ok(v.attempts.every((a) => a.settledAt.length === 1));
      assert.deepEqual([r.status, r.checks.length, count(log, (l) => /retry in/.test(l))], [status, 0, 0]);
    });
  }
});

test("the last paid POST and a waiting retry share the cap across workers", async (t) => {
  const v = virtual(t);
  const [{ r }] = await v.finish(v.start(ladder("generate-content", { maxRequests: 7 }), overlapping({})));
  assert.equal(v.attempts.length, 7);
  assert.ok(v.attempts.every(a => a.sentAt !== undefined && a.settledAt.length === 1));
  assert.deepEqual(r.requests, { cap: 7, sent: 7, refused: 1 });
  assert.equal(r.status, "failed");
  assert.match(r.error!, /max-requests/);
});
