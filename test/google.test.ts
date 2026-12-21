// The Gemini API's two formats (0.3.6; thought tokens apart from 0.3.7): generate-content and interactions. Request shapes as Pi's adapters send them
// (pi-ai's google-generative-ai through Google's SDK, and google-interactions), usage as Pi reads it, the key in
// x-goog-api-key only. Recorded/synthetic answers only: nothing here reaches a network.
import assert from "node:assert/strict";
import { fixtureBudget } from "./google_fixture.ts";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { buildRequest, FORMATS, GOOGLE_FORMATS, isWarm, keyHeaders, readStreamUsage, readUsage } from "../src/formats.ts";
import { renderMarkdown } from "../src/report.ts";
import { type Deps, describeRequest, type RunOptions, runProbe } from "../src/run.ts";
import { usageLogLine } from "../src/usagelog.ts";

const base = { model: "gemini-4-neon", prefix: "P", maxOutput: 16, stream: false };
const GEMINI = "https://generativelanguage.googleapis.com/v1beta";

// --- generate-content: the request ------------------------------------------------------------------------------

test("generate-content: the model in the path, :generateContent, :streamGenerateContent?alt=sse with a stream", () => {
  assert.deepEqual(GOOGLE_FORMATS, ["generate-content", "interactions"]);
  assert.ok(FORMATS.includes("generate-content") && FORMATS.includes("interactions"));
  assert.equal(buildRequest("generate-content", base).path, "/models/gemini-4-neon:generateContent");
  assert.equal(buildRequest("generate-content", { ...base, stream: true }).path, "/models/gemini-4-neon:streamGenerateContent?alt=sse");
  // Google's own resource name is accepted and not doubled
  assert.equal(buildRequest("generate-content", { ...base, model: "models/gemini-4-carbon" }).path, "/models/gemini-4-carbon:generateContent");
});

test("generate-content: the prefix as systemInstruction, one user turn, maxOutputTokens; no thinkingConfig unless asked", () => {
  const r = buildRequest("generate-content", base);
  assert.deepEqual(r.headers, {});
  assert.deepEqual(r.body, {
    contents: [{ role: "user", parts: [{ text: "Reply with the single word OK." }] }],
    systemInstruction: { role: "user", parts: [{ text: "P" }] },
    generationConfig: { maxOutputTokens: 16 },
  });
  // No field the Gemini API does not document: no model, stream, cache key or session id in the body.
  for (const field of ["model", "stream", "prompt_cache_key", "session_id"]) assert.equal(field in r.body, false, field);
});

test("generate-content: reasoning low is thinkingConfig.thinkingLevel LOW, as Pi's SDK sends it", () => {
  const r = buildRequest("generate-content", { ...base, reasoning: "low" });
  assert.deepEqual(r.body.generationConfig, { maxOutputTokens: 16, thinkingConfig: { thinkingLevel: "LOW" } });
  assert.deepEqual(buildRequest("generate-content", { ...base, reasoning: "xhigh" }).body.generationConfig, { maxOutputTokens: 16, thinkingConfig: { thinkingLevel: "XHIGH" } });
});

test("Google formats never carry prompt_cache_key or session_id, even when given; body extra still merges", () => {
  for (const format of GOOGLE_FORMATS) {
    const r = buildRequest(format, { ...base, cacheKey: "k1", sessionId: "s1", bodyExtra: { labels: { a: "b" } } });
    assert.equal(r.body.prompt_cache_key, undefined, format);
    assert.equal(r.body.session_id, undefined, format);
    assert.deepEqual(r.body.labels, { a: "b" }, format);
  }
});

// --- the key ----------------------------------------------------------------------------------------------------

test("the key: x-goog-api-key alone on the Google formats, Bearer and x-api-key on the others", () => {
  for (const format of GOOGLE_FORMATS) assert.deepEqual(keyHeaders(format, "k"), { "x-goog-api-key": "k" }, format);
  for (const format of ["chat", "responses", "messages"] as const) {
    assert.deepEqual(keyHeaders(format, "k"), { authorization: "Bearer k", "x-api-key": "k" }, format);
  }
});

// --- generate-content: usage ------------------------------------------------------------------------------------

test("generate-content usage: cold, warm, thoughts billed as output, missing", () => {
  // cold: the whole prompt, nothing cached
  assert.deepEqual(readUsage("generate-content", { usageMetadata: { promptTokenCount: 24000, candidatesTokenCount: 1, totalTokenCount: 24001 } }), { promptTokens: 24000, cachedTokens: 0, outputTokens: 1 });
  // warm: promptTokenCount includes the cached part (2,054 tokens uncached, as on 2026-11-18)
  const warm = readUsage("generate-content", { usageMetadata: { promptTokenCount: 24000, cachedContentTokenCount: 21946, candidatesTokenCount: 1, thoughtsTokenCount: 12 } });
  assert.deepEqual(warm, { promptTokens: 24000, cachedTokens: 21946, outputTokens: 13, thoughtTokens: 12 });
  assert.equal(isWarm(warm!), true);
  // thoughts alone (an answer cut at maxOutputTokens while thinking)
  assert.deepEqual(readUsage("generate-content", { usageMetadata: { promptTokenCount: 24000, thoughtsTokenCount: 16 } }), { promptTokens: 24000, cachedTokens: 0, outputTokens: 16, thoughtTokens: 16 });
  // no output count at all: not recorded as 0
  assert.deepEqual(readUsage("generate-content", { usageMetadata: { promptTokenCount: 24000 } }), { promptTokens: 24000, cachedTokens: 0 });
  // no usageMetadata: no usage (the probe fails the request, never counts it cold)
  assert.equal(readUsage("generate-content", { candidates: [] }), undefined);
  assert.equal(readUsage("generate-content", { usage: { input_tokens: 5 } }), undefined, "an OpenAI-shaped usage is not Gemini's");
});

test("generate-content stream: every chunk carries usageMetadata, the last one complete", () => {
  const sse = [
    'data: {"candidates":[{"content":{"parts":[{"text":"O","thought":true}]}}],"usageMetadata":{"promptTokenCount":24000,"cachedContentTokenCount":21946}}',
    "",
    'data: {"candidates":[{"content":{"parts":[{"text":"K"}]},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":24000,"cachedContentTokenCount":21946,"candidatesTokenCount":1,"thoughtsTokenCount":9},"modelVersion":"gemini-4-neon"}',
    "",
  ].join("\n");
  assert.deepEqual(readStreamUsage("generate-content", sse), { promptTokens: 24000, cachedTokens: 21946, outputTokens: 10, thoughtTokens: 9 });
});

// --- interactions: the request and usage ------------------------------------------------------------------------

test("interactions: /interactions, stateless (store false, no previous_interaction_id), system_instruction and one user_input step", () => {
  const r = buildRequest("interactions", base);
  assert.equal(r.path, "/interactions");
  assert.deepEqual(r.headers, {});
  assert.deepEqual(r.body, {
    model: "gemini-4-neon",
    store: false,
    stream: false,
    system_instruction: "P",
    generation_config: { max_output_tokens: 16 },
    input: [{ type: "user_input", content: [{ type: "text", text: "Reply with the single word OK." }] }],
  });
  assert.equal("previous_interaction_id" in r.body, false);
  assert.equal(buildRequest("interactions", { ...base, stream: true }).body.stream, true);
});

test("interactions: reasoning low is generation_config.thinking_level low, as Pi sends it", () => {
  const r = buildRequest("interactions", { ...base, reasoning: "low" });
  assert.deepEqual(r.body.generation_config, { thinking_level: "low", max_output_tokens: 16 });
  assert.equal(r.body.store, false);
  assert.deepEqual(buildRequest("interactions", { ...base, reasoning: "HIGH" }).body.generation_config, { thinking_level: "high", max_output_tokens: 16 });
});

test("interactions usage: total_input_tokens includes total_cached_tokens; thought tokens beside the output", () => {
  // a non-streamed answer: usage at the top of the interaction
  assert.deepEqual(readUsage("interactions", { id: "i1", status: "completed", usage: { total_input_tokens: 24000, total_output_tokens: 1, total_tokens: 24001 } }), { promptTokens: 24000, cachedTokens: 0, outputTokens: 1 });
  const warm = readUsage("interactions", { id: "i2", status: "completed", usage: { total_input_tokens: 24000, total_cached_tokens: 21946, total_output_tokens: 1, total_thought_tokens: 30 } });
  assert.deepEqual(warm, { promptTokens: 24000, cachedTokens: 21946, outputTokens: 31, thoughtTokens: 30 });
  assert.equal(isWarm(warm!), true);
  assert.deepEqual(readUsage("interactions", { usage: { total_input_tokens: 24000, total_thought_tokens: 16 } }), { promptTokens: 24000, cachedTokens: 0, outputTokens: 16, thoughtTokens: 16 });
  assert.deepEqual(readUsage("interactions", { usage: { total_input_tokens: 24000 } }), { promptTokens: 24000, cachedTokens: 0 });
  assert.equal(readUsage("interactions", { id: "i3", status: "in_progress" }), undefined);
});

test("interactions stream: the usage of interaction.completed", () => {
  const sse = [
    'data: {"event_type":"interaction.start","interaction":{"id":"i1","status":"in_progress"}}',
    'data: {"event_type":"step.start","index":0,"step":{"type":"model_output"}}',
    'data: {"event_type":"step.delta","index":0,"delta":{"type":"text","text":"OK"}}',
    'data: {"event_type":"step.stop","index":0}',
    'data: {"event_type":"interaction.completed","interaction":{"id":"i1","status":"completed","usage":{"total_input_tokens":24000,"total_cached_tokens":21946,"total_output_tokens":1,"total_thought_tokens":8,"total_tokens":24009}}}',
    "data: [DONE]",
  ].join("\n");
  assert.deepEqual(readStreamUsage("interactions", sse), { promptTokens: 24000, cachedTokens: 21946, outputTokens: 9, thoughtTokens: 8 });
});

// --- a whole run against a fake Gemini API ---------------------------------------------------------------------

/** A fake Gemini API with an implicit prefix cache: a warm answer reads all but 2,054 tokens of the prompt. */
function fakeGemini(format: "generate-content" | "interactions", ttlMs: number) {
  let clock = 1_000_000;
  const entries = new Map<string, number>();
  const sent: { url: string; headers: Record<string, string>; body: Record<string, unknown> }[] = [];
  const deps: Deps = {
    now: () => clock,
    sleep: async (ms) => { clock += ms; },
    log: () => {},
    send: async (url, headers, text) => {
      const body = JSON.parse(text);
      sent.push({ url, headers, body });
      const prefix = format === "generate-content" ? body.systemInstruction.parts[0].text : body.system_instruction;
      const last = entries.get(prefix);
      const hit = last !== undefined && clock - last < ttlMs;
      entries.set(prefix, clock);
      clock += 1_000;
      const cached = hit ? 24000 - 2054 : 0;
      const answer = format === "generate-content"
        ? { candidates: [{ content: { parts: [{ text: "OK" }] }, finishReason: "STOP" }], usageMetadata: { promptTokenCount: 24000, ...(hit ? { cachedContentTokenCount: cached } : {}), candidatesTokenCount: 1, thoughtsTokenCount: 6 }, modelVersion: "gemini-4-neon" }
        : { id: "i", status: "completed", usage: { total_input_tokens: 24000, total_cached_tokens: cached, total_output_tokens: 1, total_thought_tokens: 6 } };
      return { status: 200, text: JSON.stringify(answer) };
    },
  };
  return { deps, sent };
}

const MIN = 60_000;
const googleOpts = (format: "generate-content" | "interactions"): RunOptions => ({
  budget: fixtureBudget(), baseUrl: `${GEMINI}/`, format, model: "gemini-4-neon", headers: keyHeaders(format, "fake-gemini-key"), ages: [5 * MIN, 10 * MIN, 15 * MIN], replicas: 1,
  maxOutput: 16, stream: false, prefixTokens: 50, runSalt: "g", concurrency: 1, label: "fake-google", cacheKey: true, reasoning: "low",
});

test("a run on each Google format: the URL with a trailing slash cleaned, x-goog-api-key only, no cache key, a 7.5-minute cache measured", async () => {
  for (const format of GOOGLE_FORMATS as ("generate-content" | "interactions")[]) {
    const { deps, sent } = fakeGemini(format, 7.5 * MIN);
    const r = await runProbe(googleOpts(format), deps);
    assert.equal(r.control?.warm, true, format);
    assert.deepEqual(r.checks.map((c) => [c.targetAgeMs / MIN, c.warm]), [[5, true], [10, false], [15, false]], format);
    const url = format === "generate-content" ? `${GEMINI}/models/gemini-4-neon:generateContent` : `${GEMINI}/interactions`;
    for (const s of sent) {
      assert.equal(s.url, url, format);
      assert.equal(s.headers["x-goog-api-key"], "fake-gemini-key", format);
      assert.equal(s.headers.authorization, undefined, format);
      assert.equal(s.headers["x-api-key"], undefined, format);
      assert.equal(s.body.prompt_cache_key, undefined, format);
    }
    if (format === "interactions") assert.ok(sent.every((s) => s.body.store === false && (s.body.generation_config as any).thinking_level === "low"));
    else assert.ok(sent.every((s) => (s.body.generationConfig as any).thinkingConfig.thinkingLevel === "LOW"));
    // thoughts are counted as output: 7 a reply
    assert.equal(r.spent?.outputTokens, 7 * (r.spent?.requests ?? 0), format);
    assert.equal(r.spent?.requestsWithoutOutput, 0, format);
    // the run file: the reasoning asked, no cache key, the key header named and never written
    assert.equal(r.reasoning, "low");
    assert.equal(r.cacheKey, false);
    assert.equal(r.request?.cacheKey, "none");
    assert.equal(r.request?.sessionId, "none");
    assert.deepEqual(r.request?.headers, { "content-type": "application/json", "x-goog-api-key": "(not recorded)" });
    const file = JSON.stringify(r) + renderMarkdown(r);
    assert.ok(!file.includes("fake-gemini-key"), "the key is in neither the run file nor the summary");
    assert.match(renderMarkdown(r), /reasoning `low`/);
    assert.match(renderMarkdown(r), /prompt_cache_key off/);
  }
});

test("the request record of a Google run is the body sent, prefix as a placeholder", () => {
  const q = describeRequest({ ...googleOpts("interactions"), runSalt: "s" });
  assert.equal(q.path, "/interactions");
  assert.equal(q.body.system_instruction, "<prefix: about 50 tokens of words filler, one per sample>");
  assert.deepEqual(q.body.generation_config, { thinking_level: "low", max_output_tokens: 16 });
  const g = describeRequest({ ...googleOpts("generate-content"), runSalt: "s", stream: true });
  assert.equal(g.path, "/models/gemini-4-neon:streamGenerateContent?alt=sse");
  assert.deepEqual(g.body.generationConfig, { maxOutputTokens: 16, thinkingConfig: { thinkingLevel: "LOW" } });
});

test("a Google quota refusal (429 RESOURCE_EXHAUSTED) ends a run with stopOnRefusal", async () => {
  const { deps } = fakeGemini("generate-content", 60 * MIN);
  let n = 0;
  deps.send = async () => {
    n++;
    return { status: 429, text: JSON.stringify({ error: { code: 429, message: "Resource has been exhausted (e.g. check quota).", status: "RESOURCE_EXHAUSTED" } }) };
  };
  const r = await runProbe({ ...googleOpts("generate-content"), stopOnRefusal: true }, deps);
  assert.match(r.error ?? "", /not retried: HTTP 429/);
  assert.equal(n, 1);
});

// --- the usage log ----------------------------------------------------------------------------------------------

test("usage log: Gemini's usageMetadata, the model from the path, modelVersion and responseId; a Google error's status", () => {
  const at = new Date("2026-12-11T10:00:00Z");
  const body = JSON.stringify(buildRequest("generate-content", { ...base, reasoning: "low" }).body);
  const usageMetadata = { promptTokenCount: 24000, cachedContentTokenCount: 21946, candidatesTokenCount: 1, thoughtsTokenCount: 6 };
  const line = usageLogLine("L", body, 200, JSON.stringify({ candidates: [{ content: { parts: [{ text: "OK" }] } }], usageMetadata, modelVersion: "gemini-4-neon-001", responseId: "r1" }), at, `${GEMINI}/models/gemini-4-neon:generateContent`);
  assert.deepEqual(line, { at: at.toISOString(), label: "L", model: "gemini-4-neon", status: 200, usage: usageMetadata, reply_model: "gemini-4-neon-001", reply_id: "r1" });
  const key = "AIza" + "FAKE".repeat(9); // key-shaped, built so that no file holds one whole (harness/scan_secrets.py)
  const refused = usageLogLine("L", body, 400, JSON.stringify({ error: { code: 400, message: `API key not valid: ${key}`, status: "INVALID_ARGUMENT" } }), at, `${GEMINI}/models/gemini-4-neon:generateContent`);
  // as written to the log (JSON: Google's error has no type)
  assert.deepEqual(JSON.parse(JSON.stringify(refused.error)), { code: 400, status: "INVALID_ARGUMENT", message: "API key not valid: (masked)" });
  // interactions name the model in the body, its usage at the top
  const usage = { total_input_tokens: 24000, total_cached_tokens: 0, total_output_tokens: 1 };
  const i = usageLogLine("L", JSON.stringify(buildRequest("interactions", base).body), 200, JSON.stringify({ id: "i1", model: "gemini-4-neon", status: "completed", usage }), at, `${GEMINI}/interactions`);
  assert.deepEqual(i, { at: at.toISOString(), label: "L", model: "gemini-4-neon", status: 200, usage, reply_model: "gemini-4-neon", reply_id: "i1", reply_status: "completed" });
});

// --- the CLI's dry run: the request printed, nothing sent -------------------------------------------------------

const CLI = new URL("../src/cli.ts", import.meta.url).pathname;
// Any fetch in the child fails the test: the dry run must send nothing.
const NO_NETWORK = "data:text/javascript,globalThis.fetch=()=>{throw new Error('a dry run sent a request')}";

function dryRun(...args: string[]) {
  const env = { ...process.env };
  delete env.CACHE_PROBE_KEY; // a run (not a dry run) would stop at the missing key
  return spawnSync(process.execPath, ["--import", NO_NETWORK, CLI, "--base-url", `${GEMINI}/`, "--dry-run", ...args], { encoding: "utf8", env });
}

/** The request body the dry run prints (between the headers line and the run file's record). */
function printedBody(stdout: string): Record<string, unknown> {
  const start = stdout.indexOf("\n{");
  const end = stdout.indexOf('\nrecorded in the run file as "request":');
  return JSON.parse(stdout.slice(start + 1, end));
}

test("dry run, generate-content: the URL, x-goog-api-key and the body, nothing sent", () => {
  const r = dryRun("--format", "generate-content", "--model", "gemini-4-neon", "--reasoning", "low", "--schedule", "quick", "--prefix-tokens", "24000");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^gemini-4-neon-generate-content-low: 12 samples \+ control, ages 2\.5m, 5m, 7\.5m, 10m$/m);
  assert.match(r.stdout, /^POST https:\/\/generativelanguage\.googleapis\.com\/v1beta\/models\/gemini-4-neon:generateContent$/m);
  assert.match(r.stdout, /^key header: x-goog-api-key \(from \$CACHE_PROBE_KEY, never printed\)$/m);
  assert.doesNotMatch(r.stdout, /authorization|x-api-key"|prompt_cache_key|session_id/i);
  const body = printedBody(r.stdout);
  assert.deepEqual(Object.keys(body), ["contents", "systemInstruction", "generationConfig"]);
  assert.deepEqual(body.generationConfig, { maxOutputTokens: 16, thinkingConfig: { thinkingLevel: "LOW" } });
  const record = JSON.parse(r.stdout.slice(r.stdout.indexOf('"request":\n') + 11));
  assert.equal(record.path, "/models/gemini-4-neon:generateContent");
  assert.equal(record.cacheKey, "none");
  assert.deepEqual(record.headers, { "content-type": "application/json", "x-goog-api-key": "(not recorded)" });
  assert.equal(record.prefixTokens, 24000);
});

test("dry run, interactions: the URL, x-goog-api-key and the stateless body, nothing sent", () => {
  const r = dryRun("--format", "interactions", "--model", "gemini-4-carbon", "--reasoning", "low", "--schedule", "quick");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^POST https:\/\/generativelanguage\.googleapis\.com\/v1beta\/interactions$/m);
  assert.match(r.stdout, /^key header: x-goog-api-key /m);
  assert.doesNotMatch(r.stdout, /authorization|prompt_cache_key|session_id|previous_interaction_id/i);
  const body = printedBody(r.stdout);
  assert.equal(body.model, "gemini-4-carbon");
  assert.equal(body.store, false);
  assert.equal(body.stream, false);
  assert.equal(typeof body.system_instruction, "string");
  assert.deepEqual(body.generation_config, { thinking_level: "low", max_output_tokens: 16 });
  assert.deepEqual(body.input, [{ type: "user_input", content: [{ type: "text", text: "Reply with the single word OK." }] }]);
  // without --reasoning nothing is asked: the model's own level
  const plain = dryRun("--format", "interactions", "--model", "gemini-4-carbon", "--schedule", "quick");
  assert.equal(plain.status, 0, plain.stderr);
  assert.deepEqual(printedBody(plain.stdout).generation_config, { max_output_tokens: 16 });
});

test("dry run: the other formats keep Bearer and x-api-key", () => {
  const r = spawnSync(process.execPath, ["--import", NO_NETWORK, CLI, "--base-url", "http://localhost/v1", "--model", "m", "--dry-run", "--schedule", "quick"], { encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stdout, /^key header: authorization, x-api-key /m);
});

test("the CLI refuses what a Google format cannot carry, and --reasoning elsewhere", () => {
  const cases: [string[], RegExp][] = [
    [["--format", "chat", "--model", "m", "--reasoning", "low"], /--reasoning is sent on generate-content and interactions only/],
    [["--format", "interactions", "--model", "m", "--reasoning", "max"], /--reasoning must be one of minimal, low, medium, high, xhigh/],
    [["--format", "interactions", "--model", "m", "--session-id"], /the Gemini API takes no session_id/],
    [["--format", "generate-content", "--model", "m", "--ttl", "1h"], /no cache marker/],
    [["--format", "generate-content", "--model", "m", "--record-header", "x-goog-api-key"], /can carry a credential/],
  ];
  for (const [args, message] of cases) {
    const r = dryRun(...args);
    assert.equal(r.status, 2, args.join(" "));
    assert.match(r.stderr, message, args.join(" "));
  }
});
