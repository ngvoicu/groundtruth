// harness/parity_recorder.ts against the WebSocket frames of the first real window (2026-11-29), from its real-shape
// fixture (test/fixtures/parity_window: every identifying value replaced). Provimux names the answering account at
// the top level of a turn's `response.created` frame; the recorder read it only inside `response`, so none of the
// session arm's answers was named and none of its samples counted.
import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

const LOGS = join(import.meta.dirname, "fixtures", "parity_window", "2026-11-29-terra", "pmx", "writable", "logs");
const dir = mkdtempSync(join(tmpdir(), "gt-recorder-"));
const OUT = join(dir, "record.jsonl");
process.env.GT_RECORD = OUT;
const recorder = (await import("../harness/parity_recorder.ts")).default;

type Handler = (event: unknown, ctx?: unknown) => unknown;

function load(): Map<string, Handler> {
	const handlers = new Map<string, Handler>();
	recorder({ on: (name: string, fn: Handler) => handlers.set(name, fn) });
	return handlers;
}

// the frames the client got on one turn of a long session (the downstream timeline's websocket.response events)
function frames(sample: string): Record<string, unknown>[][] {
	for (const f of readdirSync(LOGS).sort()) {
		const text = readFileSync(join(LOGS, f), "utf8");
		if (!text.includes("=== WEBSOCKET TIMELINE ===") || !text.includes(`-${sample}"`)) continue;
		const turns: Record<string, unknown>[][] = [];
		const lines = text.split("=== WEBSOCKET TIMELINE ===")[1].split("\n=== ")[0].split("\n");
		for (let i = 0; i < lines.length; i++) {
			if (lines[i] === "Event: websocket.request") turns.push([]);
			if (lines[i] === "Event: websocket.response") turns[turns.length - 1].push(JSON.parse(lines[i + 1]));
		}
		return turns;
	}
	throw new Error(`no log of ${sample}`);
}

test("the account on a real response.created frame is recorded, on every turn", () => {
	rmSync(OUT, { force: true });
	const on = load();
	const turns = frames("session-real-300s-r0");
	assert.equal(turns.length, 2); // the priming and the check, on one connection
	const created = turns.map((t) => t.find((x) => x.type === "response.created"));
	// the real shape: the marker beside `response`, not inside it
	for (const c of created) {
		assert.equal(c?.provimux_account, "codex-login-1");
		assert.equal((c?.response as Record<string, unknown>).provimux_account, undefined);
	}
	for (const t of turns) for (const data of t) on.get("provider_stream_event")?.({ data });
	const rows = readFileSync(OUT, "utf8").trim().split("\n").map((l) => JSON.parse(l));
	const made = rows.filter((r) => r.ev === "created");
	assert.equal(made.length, 2);
	for (const r of made) {
		assert.equal(r.provimux_account, "codex-login-1");
		assert.equal(r.auth_kind, "oauth");
		assert.equal(r.model, "gpt-6.1-terra");
	}
	const answers = rows.filter((r) => r.ev === "answer");
	assert.equal(answers.length, 2);
	assert.ok(answers.every((r) => r.usage?.input_tokens > 23000));
});

test("a marker inside `response` (the stand-in's shape) is still read", () => {
	rmSync(OUT, { force: true });
	const on = load();
	on.get("provider_stream_event")?.({
		data: { type: "response.created", response: { model: "m", provimux_account: "codex-login-2" } },
	});
	const r = JSON.parse(readFileSync(OUT, "utf8").trim());
	assert.equal(r.provimux_account, "codex-login-2");
});

// An Anthropic Messages request asks its cache's lifetime per breakpoint (cache_control.ttl). The recorder left it
// out, so a 1-hour write whose answer gave no split by lifetime was priced at 5 minutes (R5 takes the request's
// lifetime before the entry's default).
test("an Anthropic request's cache_control.ttl is recorded", () => {
	rmSync(OUT, { force: true });
	const on = load();
	const ctx = { sessionManager: { getSessionId: () => "s-1" } };
	const oneHour = { type: "ephemeral", ttl: "1h" };
	const send = (payload: unknown) => on.get("before_provider_request")?.({ payload }, ctx);
	send({
		model: "claude-opus-5-5",
		system: [{ type: "text", text: "x", cache_control: oneHour }],
		messages: [{ role: "user", content: [{ type: "text", text: "y", cache_control: oneHour }] }],
	});
	send({ model: "claude-opus-5-5", messages: [{ role: "user", content: [{ type: "text", text: "y", cache_control: { type: "ephemeral" } }] }] });
	send({ model: "claude-opus-5-5", system: [{ type: "text", text: "x", cache_control: oneHour }], messages: [{ role: "user", content: [{ type: "text", text: "y", cache_control: { type: "ephemeral" } }] }] });
	send({ model: "gpt-6.2-astra", input: [], prompt_cache_options: { ttl: "30m" } });
	const rows = readFileSync(OUT, "utf8").trim().split("\n").map((l) => JSON.parse(l));
	assert.deepEqual(
		rows.map((r) => r.cache_ttl),
		["1h", null, ["1h", null], null],
	);
	assert.ok(rows.every((r) => !JSON.stringify(r).includes('"text"'))); // never the body
});

// A breakpoint is read only where Anthropic's API places one: system[] blocks, messages[].content[] blocks, tools[]
// items. A tool's input_schema with a property named cache_control (and a tool call's input) made the recorder say
// ["1h", null] for a request with one real 1-hour breakpoint, and its write was priced at 5 minutes.
test("a property named cache_control inside a tool's schema or input is no breakpoint", () => {
	rmSync(OUT, { force: true });
	const on = load();
	const ctx = { sessionManager: { getSessionId: () => "s-1" } };
	const send = (payload: unknown) => on.get("before_provider_request")?.({ payload }, ctx);
	send({
		model: "claude-opus-5-5",
		system: [{ type: "text", text: "x", cache_control: { type: "ephemeral", ttl: "1h" } }],
		tools: [{ name: "configure", input_schema: { type: "object", properties: { cache_control: { type: "object" } } } }],
		messages: [
			{ role: "user", content: [{ type: "text", text: "y" }] },
			{ role: "assistant", content: [{ type: "tool_use", id: "t", name: "configure", input: { cache_control: { type: "ephemeral" } } }] },
		],
	});
	send({ model: "claude-opus-5-5", tools: [{ name: "t", input_schema: {}, cache_control: { type: "ephemeral", ttl: "1h" } }] });
	const rows = readFileSync(OUT, "utf8").trim().split("\n").map((l) => JSON.parse(l));
	assert.deepEqual(
		rows.map((r) => r.cache_ttl),
		["1h", "1h"],
	);
});

test.after(() => rmSync(dir, { recursive: true, force: true }));
