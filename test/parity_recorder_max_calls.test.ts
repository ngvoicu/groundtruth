// harness/parity_recorder.ts under GT_MAX_CALLS (harness/parity.py --max-requests): one `pi -p` makes at most that
// many provider requests. The next is never sent: the recorder writes `blocked` and ends Pi in
// before_provider_request, which Pi awaits before the request leaves. process.exit is a stand-in here; nothing
// reaches a network.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

const dir = mkdtempSync(join(tmpdir(), "gt-recorder-max-calls-"));
const OUT = join(dir, "record.jsonl");
process.env.GT_RECORD = OUT;
const mod = await import("../harness/parity_recorder.ts");

type Handler = (event: unknown, ctx?: unknown) => unknown;
const ctx = { sessionManager: { getSessionId: () => "gt-fx-pi-real-300s-r0" } };

/** The recorder's handlers, with GT_MAX_CALLS set to `maxCalls` (left out when undefined) while it loads. */
function load(maxCalls?: string): Map<string, Handler> {
	if (maxCalls === undefined) delete process.env.GT_MAX_CALLS;
	else process.env.GT_MAX_CALLS = maxCalls;
	const handlers = new Map<string, Handler>();
	try {
		mod.default({ on: (name: string, fn: Handler) => handlers.set(name, fn) });
	} finally {
		delete process.env.GT_MAX_CALLS;
	}
	return handlers;
}

function rows(): Record<string, unknown>[] {
	return readFileSync(OUT, "utf8")
		.trim()
		.split("\n")
		.map((l) => JSON.parse(l));
}

test("GT_MAX_CALLS=1: the second provider request is never sent, Pi ends with BLOCKED_EXIT", () => {
	rmSync(OUT, { force: true });
	const exits: number[] = [];
	const realExit = process.exit;
	process.exit = ((code?: number) => {
		exits.push(code ?? 0);
		throw new Error("exit");
	}) as typeof process.exit;
	try {
		const on = load("1");
		const send = () => on.get("before_provider_request")?.({ payload: { model: "gpt-6.2-sol", input: [] } }, ctx);
		send(); // the one allowed
		assert.throws(send, /exit/); // the second: Pi ends before it leaves
		assert.deepEqual(exits, [mod.BLOCKED_EXIT]);
		const r = rows();
		assert.deepEqual(
			r.map((x) => x.ev),
			["request", "blocked"],
		);
		assert.deepEqual([r[1].call, r[1].max_calls], [2, 1]);
		// without GT_MAX_CALLS, or with no number in it, nothing is blocked
		for (const value of [undefined, "", "one"]) {
			const free = load(value);
			for (let i = 0; i < 3; i++) free.get("before_provider_request")?.({ payload: { model: "m", input: [] } }, ctx);
		}
		assert.deepEqual(exits, [mod.BLOCKED_EXIT]);
		assert.equal(rows().filter((x) => x.ev === "request").length, 1 + 3 * 3);
	} finally {
		process.exit = realExit;
	}
});

test.after(() => rmSync(dir, { recursive: true, force: true }));
