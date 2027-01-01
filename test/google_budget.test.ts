// Offline tests for the TypeScript probe's cumulative $50 pre-request spend cap on paid Google API runs.
import assert from "node:assert/strict";
import { fixtureBudget } from "./google_fixture.ts";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { keyHeaders } from "../src/formats.ts";
import { type Deps, type RunOptions, runProbe } from "../src/run.ts";
import { FileBudgetGuard, GOOGLE_LIMITS, geminiPrices, meteredRequestUsd, parseMaxSpendUsd, UnpricedModelError, worstCaseRequestUsd } from "../src/spendcap.ts";

const KEY = `AIza${"SYNTHETIC".repeat(3)}_0123456789`;
const CLI = new URL("../src/cli.ts", import.meta.url).pathname;
const GEMINI = "https://generativelanguage.googleapis.com/v1beta";

function googleOpts(over: Partial<RunOptions> = {}): RunOptions {
  return {
    baseUrl: "https://generativelanguage.googleapis.com/v1beta",
    format: "generate-content",
    model: "gemini-4-neon",
    headers: keyHeaders("generate-content", KEY),
    ages: [150_000],
    replicas: 1,
    maxOutput: 500,
    stream: false,
    prefixTokens: 24_000,
    runSalt: "bgt",
    concurrency: 1,
    label: "bgt",
    reasoning: "low",
    ...over,
  };
}

test("spendcap pricing & math: exact worst-case, metered discount, and fail-closed errors", () => {
  assert.equal(worstCaseRequestUsd("gemini-4-hydrogen", 24_000, 500), 0.03975);
  assert.equal(worstCaseRequestUsd("gemini-4-neon", 24_000, 500), 0.0795);
  assert.equal(worstCaseRequestUsd("gemini-4-carbon", 24_000, 500), 0.106);
  assert.deepEqual(geminiPrices("google/gemini-4-neon"), { input: 3.0, cacheRead: 0.15, output: 15.0 });

  const metered = meteredRequestUsd("gemini-4-neon", {
    promptTokens: 24_013,
    cachedTokens: 21_959,
    outputTokens: 38,
    thoughtTokens: 37,
  });
  const expected = Math.round(((2054 * 3.0 + 21959 * 0.15 + 38 * 15.0) / 1_000_000) * 1e10) / 1e10;
  assert.equal(metered, expected);

  assert.throws(() => geminiPrices("gemini-4-unknown"), UnpricedModelError);
  assert.throws(() => parseMaxSpendUsd(0), /positive finite number/);
  assert.throws(() => parseMaxSpendUsd(-10), /positive finite number/);
  assert.throws(() => parseMaxSpendUsd(Number.NaN), /positive finite number/);
});

test("gemini-helium: Google's tariff, its full hold, and no aggregator spelling priced", () => {
  const helium = "gemini-helium";
  assert.deepEqual(geminiPrices(helium), { input: 1.5, cacheRead: 0.075, output: 7.5 });
  for (const spelling of ["models/gemini-helium", "google/gemini-helium", "provimux/gemini-helium"]) {
    assert.deepEqual(geminiPrices(spelling), geminiPrices(helium), spelling);
  }
  for (const other of ["gemini-4-helium", "google/gemini-4-helium", "gemini-helium-latest", "~google/gemini-helium-latest"]) {
    assert.throws(() => geminiPrices(other), UnpricedModelError, other);
  }
  assert.equal(worstCaseRequestUsd(helium, 24_000, 500), 0.03975);
  const hold = worstCaseRequestUsd(helium, GOOGLE_LIMITS.promptTokens, GOOGLE_LIMITS.maxOutputTokens);
  assert.equal(hold, 2.064384);
  // Helium's 1,048,576 tokens are one window for input and output. With output asked at most 65,536, no split of
  // that window costs more than the hold.
  const window = GOOGLE_LIMITS.promptTokens;
  for (const out of [0, 1, 16, 500, 65_536]) assert.ok(worstCaseRequestUsd(helium, window - out, out) <= hold, String(out));
  const metered = meteredRequestUsd(helium, { promptTokens: 24_013, cachedTokens: 21_959, outputTokens: 38, thoughtTokens: 37 });
  assert.equal(metered, Math.round(((2054 * 1.5 + 21959 * 0.075 + 38 * 7.5) / 1_000_000) * 1e10) / 1e10);
});

test("gemini-helium on both Google formats: preflight, one hold per POST, settled to the metered cost", async () => {
  for (const format of ["generate-content", "interactions"] as const) {
    const budget = fixtureBudget();
    budget.preflight({ model: "gemini-helium", ...GOOGLE_LIMITS });
    const bodies: Record<string, any>[] = [];
    const r = await runProbe(
      googleOpts({ format, model: "gemini-helium", headers: keyHeaders(format, KEY), controlOnly: true, ages: [], budget }),
      fake(async (url, _headers, text) => {
        assert.equal(budget.status().in_flight_reserved_usd, 2.064384, format);
        bodies.push(JSON.parse(text));
        assert.equal(url, format === "generate-content"
          ? `${GEMINI}/models/gemini-helium:generateContent` : `${GEMINI}/interactions`);
        const cached = bodies.length === 2 ? 21_959 : 0;
        return {
          status: 200,
          text: JSON.stringify(format === "generate-content"
            ? { candidates: [{ content: { parts: [{ text: "OK" }] }, finishReason: "STOP" }], modelVersion: "gemini-helium",
                usageMetadata: { promptTokenCount: 24_013, ...(cached ? { cachedContentTokenCount: cached } : {}),
                                 candidatesTokenCount: 1, thoughtsTokenCount: 37, totalTokenCount: 24_051 } }
            : { id: `i${bodies.length}`, model: "gemini-helium", status: "completed",
                usage: { total_input_tokens: 24_013, total_cached_tokens: cached, total_output_tokens: 1,
                         total_thought_tokens: 37, total_tokens: 24_051 } }),
        };
      }),
    );
    assert.equal(r.control?.warm, true, format);
    assert.equal(bodies.length, 2, format);
    for (const body of bodies) {
      const max = format === "generate-content" ? body.generationConfig.maxOutputTokens : body.generation_config.max_output_tokens;
      assert.equal(max, 500, format); // asked, and at most GOOGLE_LIMITS.maxOutputTokens (requestProblems)
    }
    const st = budget.status();
    assert.deepEqual([st.settled_count, st.open_reservations, st.in_flight_reserved_usd], [2, 0, 0], format);
    const cold = meteredRequestUsd("gemini-helium", { promptTokens: 24_013, cachedTokens: 0, outputTokens: 38 })!;
    const warm = meteredRequestUsd("gemini-helium", { promptTokens: 24_013, cachedTokens: 21_959, outputTokens: 38 })!;
    assert.equal(st.committed_usd, Math.round((cold + warm) * 1e10) / 1e10, format);
  }
});

test("runProbe with FileBudgetGuard: stops BEFORE HTTP once cap would be exceeded, and settles cached discount", async () => {
  const dir = mkdtempSync(join(tmpdir(), "gt-ts-budget-"));
  try {
    process.env.GROUNDTRUTH_CLIENT_HOME = dir;
    const budgetFile = join(dir, "parity", "google-api-budget.jsonl");
    // The full Carbon hold is $5.505024. Even a 400-token answer leaves too little for the next hold.
    const guard = new FileBudgetGuard(budgetFile, 5.55);
    let sentCalls = 0;
    let clock = 1_000_000;
    const deps: Deps = {
      now: () => clock,
      sleep: async (ms) => { clock += ms; },
      log: () => {},
      send: async () => {
        sentCalls++;
        // Warm cached usage on control prime? Say cold prime with 400 output tokens (~$0.104)
        return {
          status: 200,
          text: JSON.stringify({
            modelVersion: "gemini-4-carbon",
            candidates: [{ content: { parts: [{ text: "OK" }] }, finishReason: "STOP" }],
            usageMetadata: { promptTokenCount: 24013, candidatesTokenCount: 1, thoughtsTokenCount: 399, totalTokenCount: 24413 },
          }),
        };
      },
    };
    const r = await runProbe(googleOpts({ model: "gemini-4-carbon", controlOnly: true, ages: [], budget: guard }), deps);
    assert.equal(r.status, "failed");
    assert.match(r.error ?? "", /spend cap exceeded/);
    // A second reservation no longer fits after the first settles.
    assert.equal(sentCalls, 1);
    const st = guard.status();
    assert.equal(st.settled_count, 1);
    assert.equal(st.open_reservations, 0);
    assert.equal(st.committed_usd, 0.104052);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("runProbe with FileBudgetGuard: retains conservative worst-case reserve on HTTP error or cut-off stream", async () => {
  const dir = mkdtempSync(join(tmpdir(), "gt-ts-failsafe-"));
  try {
    process.env.GROUNDTRUTH_CLIENT_HOME = dir;
    const budgetFile = join(dir, "parity", "google-api-budget.jsonl");
    const guard = new FileBudgetGuard(budgetFile, 50.0);
    let clock = 1_000_000;
    const deps: Deps = {
      now: () => clock,
      sleep: async (ms) => { clock += ms; },
      log: () => {},
      send: async () => ({ status: 500, text: "internal error" }),
    };
    const r = await runProbe(googleOpts({ controlOnly: true, ages: [], budget: guard }), deps);
    assert.equal(r.status, "failed");
    const st = guard.status();
    assert.equal(st.settled_count, 1);
    assert.equal(st.open_reservations, 0);
    assert.equal(st.committed_usd, 4.128768);

    // Also unpriced paid model fails closed BEFORE any send
    let sentBad = 0;
    const badRes = await runProbe(
      googleOpts({ model: "gemini-4-unpriced", controlOnly: true, ages: [], budget: guard }),
      { ...deps, send: async () => { sentBad++; return { status: 200, text: "{}" }; } },
    );
    assert.equal(sentBad, 0);
    assert.equal(badRes.status, "failed");
    assert.match(badRes.error ?? "", /no pricing entry/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("FileBudgetGuard reserves on the tariff's last day, and nothing from the day after", (t) => {
  const pinned = process.env.GT_TEST_UTC_DAY;
  t.after(() => { process.env.GT_TEST_UTC_DAY = pinned; });
  const budget = fixtureBudget();
  const call = { model: "gemini-4-neon", promptTokens: 1, maxOutputTokens: 1 };
  process.env.GT_TEST_UTC_DAY = "2027-01-11";
  budget.reserve({ ...call, sampleId: "last day" });
  const before = readFileSync(budget.budgetFile, "utf8");
  process.env.GT_TEST_UTC_DAY = "2027-01-12";
  assert.throws(() => budget.preflight(call), /hold through 2027-01-11/);
  assert.throws(() => budget.reserve({ ...call, sampleId: "day after" }), /hold through 2027-01-11/);
  assert.equal(readFileSync(budget.budgetFile, "utf8"), before);
});

test("CLI enforces cumulative --max-spend-usd across invocations via shared --budget-file", () => {
  const dir = mkdtempSync(join(tmpdir(), "gt-ts-cli-budget-"));
  try {
    const mod = join(dir, "mock.mjs");
    const callsFile = join(dir, "calls.jsonl");
    const budgetFile = join(dir, "parity", "google-api-budget.jsonl");
    const cold = JSON.stringify({
      modelVersion: "gemini-4-neon",
      candidates: [{ content: { parts: [{ text: "OK" }] }, finishReason: "STOP" }],
      usageMetadata: { promptTokenCount: 24013, candidatesTokenCount: 1, thoughtsTokenCount: 9, totalTokenCount: 24023 },
    });
    const warm = JSON.stringify({
      modelVersion: "gemini-4-neon",
      candidates: [{ content: { parts: [{ text: "OK" }] }, finishReason: "STOP" }],
      usageMetadata: { promptTokenCount: 24013, cachedContentTokenCount: 21959, candidatesTokenCount: 1, thoughtsTokenCount: 9, totalTokenCount: 24023 },
    });
    writeFileSync(
      mod,
      `import { appendFileSync } from "node:fs";\nlet n = 0;\nglobalThis.fetch = async (url) => { n++; appendFileSync(${JSON.stringify(callsFile)}, String(url) + "\\n"); return new Response(n === 1 ? ${JSON.stringify(cold)} : ${JSON.stringify(warm)}, { status: 200 }); };\n`,
    );
    const env = { ...process.env, GROUNDTRUTH_CLIENT_HOME: dir, CACHE_PROBE_KEY: KEY };
    // A control with enough headroom for the second hold.
    const r1 = spawnSync(
      process.execPath,
      [
        "--import", mod, CLI,
        "--base-url", "https://generativelanguage.googleapis.com/v1beta",
        "--format", "generate-content",
        "--model", "gemini-4-neon",
        "--schedule", "control",
        "--prefix-tokens", "24000",
        "--max-output", "500",
        "--max-spend-usd", "4.21",
        "--budget-file", budgetFile,
        "--out", join(dir, "out1"),
      ],
      { encoding: "utf8", env },
    );
    assert.equal(r1.status, 0, r1.stderr);
    const calls1 = readFileSync(callsFile, "utf8").trim().split("\n").length;
    assert.equal(calls1, 2);

    // Changing --out and omitting --budget-file must still count the prior run.
    const r2 = spawnSync(
      process.execPath,
      [
        "--import", mod, CLI,
        "--base-url", "https://generativelanguage.googleapis.com/v1beta",
        "--format", "generate-content",
        "--model", "gemini-4-neon",
        "--schedule", "control",
        "--prefix-tokens", "24000",
        "--max-output", "500",
        "--max-spend-usd", "4.20",
        "--out", join(dir, "out2"),
      ],
      { encoding: "utf8", env },
    );
    assert.equal(r2.status, 1);
    const callsTotal = readFileSync(callsFile, "utf8").trim().split("\n").length;
    assert.equal(callsTotal, 2, "Run 2 must send 0 HTTP requests");

    // --dry-run prints spend cap without creating a new budget file
    const dryBudget = join(dir, "out1", "parity", "google-api-budget.jsonl");
    const dry = spawnSync(
      process.execPath,
      [
        CLI,
        "--base-url", "https://generativelanguage.googleapis.com/v1beta",
        "--format", "generate-content",
        "--model", "gemini-4-neon",
        "--prefix-tokens", "24000",
        "--max-output", "500",
        "--budget-file", dryBudget,
        "--dry-run",
      ],
      { encoding: "utf8", env: { ...env, GROUNDTRUTH_CLIENT_HOME: join(dir, "out1") } },
    );
    assert.equal(dry.status, 0, dry.stderr);
    assert.match(dry.stdout, /^spend cap: \$50\.00 cumulative max .*\$4.128768\/req at 1048576\+65536/m);
    assert.equal(existsSync(dryBudget), false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

const model = "gemini-4-neon";
const base = "https://generativelanguage.googleapis.com/v1beta";
function fake(send: Deps["send"]): Deps {
  return { now: () => 1_000_000, sleep: async () => {}, log: () => {}, send };
}

test("no paid send without a shared guard, through compatibility endpoints, a gateway or billing overrides", async () => {
  const budget = fixtureBudget();
  let calls = 0;
  const deps = fake(async () => { calls++; return { status: 500, text: "" }; });
  for (const over of [
    { budget: undefined }, { budget: new FileBudgetGuard(join(tmpdir(), "wrong.jsonl")) },
    { format: "chat", baseUrl: base + "/openai" }, { format: "responses", baseUrl: "https://generativelanguage.googleapis.com./v1" },
    { baseUrl: "http://127.0.0.1:18500/v1beta" }, { maxOutput: 65537 }, { maxOutput: 0 },
    { bodyExtra: { generationConfig: { maxOutputTokens: 65536 } } },
    { maxOutput: 1048576 }, { bodyExtra: { generationConfig: { maxOutputTokens: 1048576 } } },
    { bodyExtra: { serviceTier: "priority" } }, { bodyExtra: { tools: [{ googleSearch: {} }] } },
    { headers: { "x-goog-request-params": "service_tier=priority" } },
    { format: "interactions", headers: { "Api-Revision": "unpriced" } },
    { bodyExtra: { generation_config: { candidate_count: 7 }, service_tier: "priority" } },
    { model: "gemini-4-hydrogen", format: "interactions", bodyExtra: { model: "gemini-4-carbon" } },
    { model: "gemini-4-hydrogen", format: "interactions", bodyExtra: { model: "gemini-4-argon" } },
  ] as Partial<RunOptions>[]) {
    const result = await runProbe(googleOpts({ budget, controlOnly: true, ...over }), deps);
    assert.equal(result.status, "failed");
    assert.match(result.error ?? "", /refused before sending|shared/);
    assert.equal(calls, 0);
  }
  assert.equal(existsSync(budget.budgetFile), false);
});

test("one full hold per POST, including retries, no estimate can lower the hold", async () => {
  for (const [cap, allowed] of [[0.08, 0], [0.105, 0], [8.257536, 2]]) {
    const budget = fixtureBudget(cap);
    let count = 0;
    const r = await runProbe(googleOpts({ budget, prefixTokens: 1, maxOutput: 1 }), fake(async (_url, _headers, body) => {
      count++;
      assert.equal(JSON.parse(body).generationConfig.maxOutputTokens, 1);
      const st = budget.status();
      assert.equal(st.open_reservations, 1);
      assert.equal(st.in_flight_reserved_usd, 4.128768);
      return { status: 500, text: "error" };
    }));
    assert.match(r.error ?? "", /spend cap exceeded/);
    assert.equal(count, allowed);
    assert.equal(budget.status().committed_usd, 4.128768 * allowed);
  }
});

test("raw final usage only, no stale stream counters, defaults, inconsistent or cut-off answers", async () => {
  const good = { promptTokenCount: 24000, candidatesTokenCount: 1, totalTokenCount: 24001 };
  const stop = (usageMetadata: object, finishReason = "STOP") => ({ candidates: [{ finishReason }], usageMetadata });
  const partial = { candidatesTokenCount: 1 };
  const stream = (last: object) => [ { usageMetadata: good }, last ].map(x => "data: " + JSON.stringify(x) + "\n\n").join("");
  const interactions = (status: string, usage: object) => JSON.stringify({ model, status, usage });
  for (const [format, text] of [
    ["generate-content", stream(stop(partial))], ["generate-content", stream({ candidates: [{ finishReason: "STOP" }] })],
    ["generate-content", stream({ candidates: [{}], usageMetadata: good })], // cut off before its finishReason
    ["generate-content", JSON.stringify(stop(partial))],
    ["generate-content", JSON.stringify(stop(good, "CONTINUATION"))], ["generate-content", JSON.stringify(stop(good, "SAFETY"))],
    ["generate-content", JSON.stringify(stop({ ...good, cachedContentTokenCount: 24001 }))],
    ["generate-content", JSON.stringify(stop({ ...good, thoughtsTokenCount: 1 }))],
    ["generate-content", JSON.stringify(stop({ promptTokenCount: 24000, candidatesTokenCount: 1 }, "MAX_TOKENS"))],
    ["generate-content", JSON.stringify(stop({ ...good, totalTokenCount: 24002 }, "MAX_TOKENS"))],
    ["generate-content", JSON.stringify(stop({ candidatesTokenCount: 1, totalTokenCount: 1 }, "MAX_TOKENS"))],
    ["generate-content", JSON.stringify(stop({ promptTokenCount: 24000, totalTokenCount: 24000 }, "MAX_TOKENS"))],
    ["generate-content", JSON.stringify(stop({ promptTokenCount: 24000, thoughtsTokenCount: 0, totalTokenCount: 24000 }, "MAX_TOKENS"))],
    ["generate-content", JSON.stringify(stop({ ...good, toolUsePromptTokenCount: 3 }, "MAX_TOKENS"))],
    ["generate-content", JSON.stringify({ candidates: [{ finishReason: "MAX_TOKENS" }, { finishReason: "MAX_TOKENS" }], usageMetadata: good })],
    ["interactions", interactions("completed", { total_output_tokens: 1 })],
    ["interactions", interactions("incomplete", { total_input_tokens: 10, total_output_tokens: 1 })],
    ["interactions", interactions("incomplete", { total_input_tokens: 10, total_output_tokens: 1, total_tokens: 12 })],
    ["interactions", interactions("requires_action", { total_input_tokens: 10, total_output_tokens: 1, total_tokens: 11 })],
    ["interactions", interactions("failed", { total_input_tokens: 10, total_output_tokens: 1, total_tokens: 11 })],
  ] as const) {
    const budget = fixtureBudget(4.21);
    let calls = 0;
    await runProbe(googleOpts({ format, budget, controlOnly: true }), fake(async () => { calls++; return { status: 200, text }; }));
    assert.equal(calls, 1, text);
    assert.equal(budget.status().committed_usd, 4.128768, text);
  }
  for (const status of [429, 500]) {
    const budget = fixtureBudget(50);
    let calls = 0;
    await runProbe(googleOpts({ budget, controlOnly: true }), fake(async () => { calls++; return { status, text: "refused" }; }));
    assert.ok(calls >= 1);
    assert.equal(budget.status().committed_usd, Math.round(4.128768 * calls * 1e7) / 1e7, `HTTP ${status}`);
  }
});

test("an answer cut at its own output cap settles to its metered cost, thinking-only included", async () => {
  // The first Neon prime used all 16 output tokens for thinking and returned no answer text.
  const thinking = { promptTokenCount: 22700, thoughtsTokenCount: 16, totalTokenCount: 22716 };
  const capped = (usageMetadata: object) => ({ candidates: [{ finishReason: "MAX_TOKENS" }], usageMetadata, modelVersion: model });
  const sse = (...events: object[]) => events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  const interaction = { model, status: "incomplete", usage: { total_input_tokens: 22700, total_thought_tokens: 16, total_tokens: 22716 } };
  for (const [format, text] of [
    ["generate-content", JSON.stringify(capped(thinking))], // the answer count left out
    ["generate-content", JSON.stringify(capped({ ...thinking, candidatesTokenCount: 0 }))],
    ["generate-content", sse({ usageMetadata: { promptTokenCount: 22700 }, modelVersion: model }, capped(thinking))],
    ["interactions", JSON.stringify(interaction)],
    ["interactions", JSON.stringify({ ...interaction, usage: { ...interaction.usage, total_output_tokens: 0 } })],
    ["interactions", sse({ event_type: "interaction.completed", interaction: { id: "i1", ...interaction } })],
  ] as const) {
    const budget = fixtureBudget(4.21); // room for one full hold at a time: each must settle before the next
    let calls = 0;
    await runProbe(googleOpts({ format, budget, controlOnly: true, maxOutput: 16 }), fake(async () => { calls++; return { status: 200, text }; }));
    assert.equal(calls, 2, text);
    const st = budget.status();
    assert.equal(st.open_reservations, 0, text);
    assert.equal(st.committed_usd, 0.13668, text); // 2 x (22,700 x $3 + 16 x $15) / 1M
    const settled = readFileSync(budget.budgetFile, "utf8").trim().split("\n").map((l) => JSON.parse(l)).filter((r) => r.kind === "settle");
    assert.deepEqual(settled.map((r) => [r.reason, r.actual_usd]), [["metered", 0.06834], ["metered", 0.06834]], text);
  }
});

test("paid CLI rejects absent home, alternate ledger, larger caps, alternate format and Google extras before fetch", () => {
  const guard = fixtureBudget();
  const calls = join(process.env.GROUNDTRUTH_CLIENT_HOME!, "calls");
  const mock = "data:text/javascript," + encodeURIComponent(`import {appendFileSync} from "node:fs";
    globalThis.fetch = async () => { appendFileSync(${JSON.stringify(calls)}, "called"); return new Response("", {status: 500}); };`);
  for (const [args, env] of [
    [[], { GROUNDTRUTH_CLIENT_HOME: "" }], [[], { GT_BUDGET_FILE: calls }], [["--budget-file", calls], {}],
    [[], { GT_MAX_SPEND_USD: "51" }], [["--max-spend-usd", "51"], {}],
    [["--body-extra", '{"model":"gemini-4-argon"}'], {}],
    [["--body-extra", '{"generationConfig":{"maxOutputTokens":65536}}'], {}],
    [["--format", "chat", "--base-url", base + "/openai"], {}],
  ] as [string[], Record<string, string>][]) {
    const r = spawnSync(process.execPath, ["--import", mock, CLI, "--base-url", base, "--format", "interactions",
      "--model", model, "--schedule", "control", "--out", join(process.env.GROUNDTRUTH_CLIENT_HOME!, "out"), ...args],
    { encoding: "utf8", env: { ...process.env, CACHE_PROBE_KEY: KEY, ...env } });
    assert.equal(r.status, 2, r.stderr);
    assert.equal(existsSync(calls), false);
    assert.equal(existsSync(guard.budgetFile), false);
  }
});

test("Google redirects cannot replay a paid POST", async () => {
  const { fetchGuarded } = await import("../src/ports.ts");
  for (const status of [307, 308]) {
    let count = 0;
    await assert.rejects(fetchGuarded(base + "/interactions", { method: "POST" }, async (_url, init) => {
      count++;
      assert.equal(init?.redirect, "manual");
      return new Response("", { status, headers: { location: "/v1beta/interactions" } });
    }), /Google redirect refused/);
    assert.equal(count, 1);
  }
});

test("Interactions uses the same full hold and releases a verified cached discount including thoughts", async () => {
  const budget = fixtureBudget(4.14);
  let count = 0;
  const r = await runProbe(googleOpts({ format: "interactions", budget, controlOnly: true }), fake(async (url, _, body) => {
    count++;
    assert.equal(url, base + "/interactions");
    assert.equal(JSON.parse(body).model, model);
    assert.equal(JSON.parse(body).generation_config.max_output_tokens, 500);
    assert.equal(budget.status().in_flight_reserved_usd, 4.128768);
    return { status: 200, text: JSON.stringify({ model, status: "completed", usage: {
      total_input_tokens: 24013, total_cached_tokens: 21959, total_output_tokens: 1, total_thought_tokens: 37, total_tokens: 24051,
    } }) };
  }));
  assert.equal(count, 2);
  assert.equal(r.status, "completed");
  assert.equal(budget.status().committed_usd, 0.0200517);
});

test("a failed spend reservation releases the unused POST permit", async (t) => {
  const budget = fixtureBudget();
  t.mock.method(FileBudgetGuard.prototype, "reserve", () => { throw new Error("reservation failed"); });
  let calls = 0;
  const r = await runProbe(googleOpts({ budget, maxRequests: 1 }), fake(async () => {
    calls++;
    throw new Error("unexpected send");
  }));
  assert.equal(calls, 0);
  assert.match(r.error!, /reservation failed/);
  assert.deepEqual(r.requests, { cap: 1, sent: 0, refused: 1 });
  assert.equal(budget.status().open_reservations, 0);
});

test("CLI accepts only positive safe integer POST caps", () => {
  for (const cap of ["0", "-1", "2.5", "1e2", "9007199254740993", "7"]) {
    const r = spawnSync(process.execPath, [CLI, "--base-url", "https://example.invalid", "--model", "m",
      "--dry-run", "--no-retry", `--max-requests=${cap}`], { encoding: "utf8" });
    assert.equal(r.status, cap === "7" ? 0 : 2);
    if (cap === "7") assert.match(r.stdout, /POST cap: 7/);
    else assert.match(r.stderr, /max-requests must be a positive integer/);
  }
});
