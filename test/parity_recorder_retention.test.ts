// harness/parity_recorder.ts asks Meta's long lifetime for Pi's arms (the Muse subscription's `24h` pair):
// GT_CACHE_RETENTION puts `prompt_cache_retention` in the request and records it.
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

const dir = mkdtempSync(join(tmpdir(), "gt-recorder-retention-"));
const OUT = join(dir, "record.jsonl");
process.env.GT_RECORD = OUT;
process.env.GT_CACHE_RETENTION = "24h";
const recorder = (await import("../harness/parity_recorder.ts")).default;

type Handler = (event: unknown, ctx?: unknown) => unknown;

test("GT_CACHE_RETENTION adds prompt_cache_retention and records it", () => {
	const handlers = new Map<string, Handler>();
	recorder({ on: (name: string, fn: Handler) => handlers.set(name, fn) });
	const ctx = { sessionManager: { getSessionId: () => "s-1" } };
	const out = handlers.get("before_provider_request")?.({ payload: { model: "muse-spark-1.3", input: [] } }, ctx) as
		| Record<string, unknown>
		| undefined;
	assert.equal(out?.prompt_cache_retention, "24h");
	assert.equal(out?.model, "muse-spark-1.3");
	const r = JSON.parse(readFileSync(OUT, "utf8").trim());
	assert.equal(r.prompt_cache_retention, "24h");
	assert.equal(r.prompt_cache_options, null);
});

test.after(() => rmSync(dir, { recursive: true, force: true }));
