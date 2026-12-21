// Stock generateContent probe, virtual time and synthetic responses. Each run has its own real file guard.
import assert from "node:assert/strict";
import { test } from "node:test";
import { summarize } from "../src/report.ts";
import { runProbe, type RunOptions } from "../src/run.ts";
import { fixtureBudget } from "./google_fixture.ts";

const model = "gemini-4-neon";
const cold = { promptTokenCount: 24000, candidatesTokenCount: 1, totalTokenCount: 24001 };
const warm = { ...cold, cachedContentTokenCount: 22000 };
const reply = (usageMetadata: unknown, modelVersion: unknown = model) => ({
  candidates: [{ finishReason: "STOP" }], usageMetadata, modelVersion,
});

async function probe(answer: (n: number) => object | string, options: Partial<RunOptions> = {}) {
  const budget = fixtureBudget();
  const logs: string[] = [];
  let time = 0, calls = 0;
  const result = await runProbe({
    baseUrl: "https://generativelanguage.googleapis.com/v1beta", model, format: "generate-content",
    headers: { "x-goog-api-key": "synthetic-only" }, reasoning: "low", prefixTokens: 24000,
    maxOutput: 16, stream: false, ages: [300000], replicas: 1, concurrency: 1,
    runSalt: "measurement", label: "measurement", stopOnRefusal: true, budget, ...options,
  }, {
    now: () => time, sleep: async ms => { time += ms; }, log: line => logs.push(line),
    send: async () => {
      const body = answer(++calls);
      return { status: 200, text: typeof body === "string" ? body : JSON.stringify(body) };
    },
  });
  const ledger = budget.status();
  assert.equal(ledger.open_reservations, 0);
  assert.equal(ledger.settled_count, calls);
  return { result, calls, ledger, logs };
}

test("missing prompt and a foreign model leave two valid hits at their ages, an omitted cold count still misses", async () => {
  const { result, calls, ledger } = await probe(n => {
    if (n === 2) return reply(warm);
    if (n <= 11) return reply(cold);
    if (n === 12) return reply({ candidatesTokenCount: 1 });
    if (n === 15) return reply(warm, "gemini-4-carbon");
    return reply(n === 18 ? cold : warm);
  }, { ages: [300000, 450000, 600000], replicas: 3 });
  assert.equal(calls, 20);
  assert.equal(result.spent?.requests, 20);
  assert.equal(result.spent?.outputTokens, 20);
  assert.equal(result.status, "completed");
  assert.deepEqual(result.checks.filter(c => c.error).map(c => c.sampleId), ["5m-r1", "7.5m-r1"]);
  assert.deepEqual(summarize(result).rows, [
    { ageMs: 300000, warm: 2, total: 2 }, { ageMs: 450000, warm: 2, total: 2 }, { ageMs: 600000, warm: 2, total: 3 },
  ]);
  assert.equal(summarize(result).firstMissMs, 600000);
  // Two full holds, eleven cold charges, seven warm charges, in millionths of a dollar.
  assert.equal(ledger.committed_usd, (2 * 4128768 + 11 * 72015 + 7 * 9315) / 1000000);
});

test("the control and each check record the observed versions and the sample's actual prime counters", async () => {
  const { result, calls } = await probe(n => {
    if (n === 1) return reply(cold);
    if (n === 2) return reply(warm, "models/" + model);
    if (n === 3) return reply({ ...cold, cachedContentTokenCount: 1 }, model + "-20261212");
    return reply(cold, "models/" + model + "-20261212");
  }, { model: "models/" + model });
  assert.equal(calls, 4);
  assert.equal(result.control?.prime.modelVersion, model);
  assert.equal(result.control?.check.modelVersion, "models/" + model);
  const [check] = result.checks;
  assert.deepEqual(check.prime, { modelVersion: model + "-20261212", promptTokens: 24000, cachedTokens: 1 });
  assert.equal(check.modelVersion, "models/" + model + "-20261212");
  assert.equal(check.error, undefined);
  assert.equal(check.cachedTokens, 0);
  assert.equal(check.warm, false);
});

test("a numbered revision in the usage log does not establish a model alias for measurement", async () => {
  const versions = [model + "-001", model + "-123", "models/" + model + "-999"];
  const { result, calls } = await probe(n => {
    if (n <= 5) return reply(n === 2 ? warm : cold);
    return reply(n === 6 ? cold : warm, versions[n - 6]);
  }, { replicas: 3 });
  assert.equal(calls, 8);
  assert.equal(result.checks.length, 3);
  for (const check of result.checks) assert.match(check.error ?? "", /modelVersion/);
  assert.deepEqual(summarize(result).rows, []);
});

test("an invalid control prime or re-send fails once, without recording a cold control or the response", async () => {
  for (const [at, invalid] of [
    [1, reply({ candidatesTokenCount: 1 })], [1, reply(undefined)], [1, reply(cold, "gemini-4-carbon")],
    [2, reply({ ...warm, cachedContentTokenCount: null })], [2, reply(warm, "synthetic-only/response-text")],
  ] as const) {
    const { result, calls, logs } = await probe(n => n === at ? invalid : reply(n === 1 ? cold : warm));
    assert.equal(calls, at);
    assert.equal(result.status, "failed");
    assert.equal(result.control, undefined);
    assert.doesNotMatch(JSON.stringify({ result, logs }), /synthetic-only|response-text/);
  }
});

test("an unusable sample prime is dropped without retry, replacement or check", async () => {
  const { result, calls } = await probe(n => {
    if (n === 3) return reply(cold, "gemini-4-carbon");
    if (n === 4) return reply({ ...cold, promptTokenCount: 0 });
    return reply(n === 2 || n === 6 ? warm : cold);
  }, { replicas: 3 });
  assert.equal(calls, 6);
  assert.equal(result.spent?.requests, 6);
  assert.deepEqual(result.checks.map(c => [c.sampleId, c.warm]), [["5m-r3", true]]);
});

test("a missing output count retains the hold without discarding valid cache evidence", async () => {
  const { result, calls, ledger } = await probe(n =>
    reply(n === 4 ? { promptTokenCount: 24000, cachedContentTokenCount: 22000 } : n === 2 ? warm : cold));
  assert.equal(calls, 4);
  assert.equal(result.spent?.requestsWithoutOutput, 1);
  assert.equal(result.checks[0].warm, true);
  assert.equal(ledger.committed_usd, (4128768 + 2 * 72015 + 9315) / 1000000);
});

for (const [field, values] of [
  ["promptTokenCount", [null, 0, -1, 24000.5, "24000", true, 2 ** 53, 1048577]],
  ["cachedContentTokenCount", [null, -1, 1.5, "22000", false, 24001, 2 ** 53]],
  ["modelVersion", [undefined, null, "", 42, false, model + "-other", "other/" + model]],
] as const) {
  test(`malformed ${field} never counts as a hit or miss`, async () => {
    const { result, calls } = await probe(n => {
      if (n <= values.length + 2) return reply(n === 2 ? warm : cold);
      const value = values[n - values.length - 3];
      return field === "modelVersion" ? { ...reply(warm), modelVersion: value, model } : reply({ ...warm, [field]: value });
    }, { replicas: values.length });
    assert.equal(calls, 2 + 2 * values.length);
    assert.equal(result.checks.length, values.length);
    assert.ok(result.checks.every(c => c.error));
    assert.deepEqual(summarize(result).rows, []);
  });
}

test("a stream cannot borrow earlier usage or hide a different answering model", async () => {
  const chunk = { usageMetadata: warm, modelVersion: model };
  const finals = [
    [chunk, reply({ candidatesTokenCount: 1 })],
    [chunk, reply(undefined)],
    [chunk, { candidates: [{ finishReason: "STOP" }], usageMetadata: warm, model }],
    [{ ...chunk, modelVersion: "gemini-4-carbon" }, reply(warm)],
  ];
  const { result, calls } = await probe(n => {
    const events = n <= finals.length + 2 ? [reply(n === 2 ? warm : cold)] : finals[n - finals.length - 3];
    return events.map(event => "data: " + JSON.stringify(event) + "\n\n").join("");
  }, { replicas: finals.length, stream: true });
  assert.equal(calls, 10);
  assert.equal(result.checks.length, 4);
  assert.ok(result.checks.every(c => c.error));
  assert.deepEqual(summarize(result).rows, []);
});

test("every paid POST gets a reservation, the denied retry gets none", async () => {
  const { result, calls } = await probe(n => {
    if (n === 3) throw new Error("timeout");
    return reply(n === 2 ? warm : cold);
  }, { maxRequests: 3 });
  assert.equal(calls, 3);
  assert.deepEqual(result.requests, { cap: 3, sent: 3, refused: 1 });
  assert.equal(result.spent?.requests, 2);
  assert.equal(result.status, "failed");
});
