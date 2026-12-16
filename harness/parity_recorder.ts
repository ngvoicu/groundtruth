// Pi extension of harness/parity.py (the `pi`, `gw` and `session` arms of a cache-parity window): records, for every
// model request of one Pi process, what the request carried and what the answer said, to the file named by GT_RECORD
// (one JSON object per line). As harness/codex_cache_ab_recorder.ts, plus:
// - Anthropic Messages answers (message_start / message_delta / message_stop): the usage with cache read and write;
// - the cache lifetime an Anthropic Messages request asks (`cache_ttl`, its cache_control breakpoints' ttl), by which
//   a write is priced when the answer does not split its writes by lifetime;
// - the run's boundaries (`agent_start`, `settled`) and Pi's warming decisions (`warming`), so that a long session's
//   requests between two runs (keep-warm) are told from a run's own, in the order Pi made them, in one file;
// - GT_MAX_CALLS=<n> (harness/parity.py --max-requests): the provider requests one Pi process may make. A request past
//   them is never sent: the recorder writes `blocked` and ends Pi at before_provider_request, which Pi runs before the
//   request leaves. (Throwing there would not stop it: Pi logs a handler's error and sends the request.)
// It never records a header's value except as "equal to the session id" (true/false), a hash of the ChatGPT account
// id, and the values of limit headers; never the body, never a token.
import { createHash } from "node:crypto";
import { appendFileSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

const PROVIMUX_BRIDGE_CHANNEL = "provimux:bridge:v4";
const PROVIMUX_RUNTIME_KEY = Symbol.for("pi-provimux.runtime.v4");

const OUT = process.env.GT_RECORD;
// An explaining arm (docs/cache-parity.md, 4.3) may add one field: GT_ADD_THREAD_ID=1 a `thread-id` header,
// GT_CACHE_TTL a `prompt_cache_options.ttl`, GT_CACHE_RETENTION a `prompt_cache_retention` (Meta's `24h`, on Responses).
const ADD_THREAD_ID = process.env.GT_ADD_THREAD_ID === "1";
const CACHE_TTL = process.env.GT_CACHE_TTL;
const CACHE_RETENTION = process.env.GT_CACHE_RETENTION;
const LIMIT = /ratelimit|overage|quota|limit|retry|usage|x-codex-/i;
const SECRETISH = /(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\S*|[A-Za-z0-9_-]{32,})/g;

function rec(obj: Record<string, unknown>): void {
	if (!OUT) return;
	appendFileSync(OUT, `${JSON.stringify({ t: new Date().toISOString(), ...obj })}\n`);
}

function get(headers: Record<string, unknown>, name: string): string | undefined {
	for (const [k, v] of Object.entries(headers || {})) {
		if (k.toLowerCase() === name && typeof v === "string") return v;
	}
	return undefined;
}

const hash = (s: string) => createHash("sha256").update(s).digest("hex").slice(0, 12);

function canonicalDir(raw: string): string {
	const abs = resolve(raw);
	try {
		return realpathSync(abs);
	} catch {
		return abs;
	}
}

/** The lifetime an Anthropic Messages request asks of its cache: the `ttl` of each `cache_control` breakpoint, read
 * only where the API places one: a `system[]` block, a `messages[].content[]` block, a `tools[]` item itself. Never
 * inside a tool's `input_schema` or a tool call's input, where `cache_control` is a property's name and no breakpoint.
 * The lifetime the request carried, as R5 prices a write when the answer gives no split: a string when every
 * breakpoint that carries one says the same and none lacks it, null when none carries one (the API's default), the
 * distinct values (null for a breakpoint without one) when they differ. */
export function cacheTtl(payload: unknown): string | (string | null)[] | null {
	const seen = new Set<string | null>();
	const p = (payload ?? {}) as { system?: unknown; messages?: unknown; tools?: unknown };
	const list = (x: unknown): unknown[] => (Array.isArray(x) ? x : []);
	const breakpoint = (block: unknown): void => {
		const cc = block && typeof block === "object" ? (block as { cache_control?: unknown }).cache_control : undefined;
		if (cc && typeof cc === "object") {
			const ttl = (cc as { ttl?: unknown }).ttl;
			seen.add(typeof ttl === "string" ? ttl : null);
		}
	};
	for (const b of list(p.system)) breakpoint(b);
	for (const m of list(p.messages)) {
		const content = m && typeof m === "object" ? (m as { content?: unknown }).content : undefined;
		for (const b of list(content)) breakpoint(b);
	}
	for (const t of list(p.tools)) breakpoint(t);
	if (seen.size === 0) return null;
	if (seen.size === 1) return [...seen][0] ?? null;
	return [...seen].sort((a, b) => String(a).localeCompare(String(b)));
}

/** The exit code of a Pi process ended by a blocked request (GT_MAX_CALLS). */
export const BLOCKED_EXIT = 75;

function block(call: number, maxCalls: number): never {
	// Pi catches an extension error and proceeds. Even a failed append must end the process.
	try {
		rec({ ev: "blocked", call, max_calls: maxCalls });
	} finally {
		process.exit(BLOCKED_EXIT);
	}
}

// biome-ignore lint/suspicious/noExplicitAny: the extension API is loaded by Pi
export default function (pi: any): void {
	const maxCalls = /^\d+$/.test(process.env.GT_MAX_CALLS ?? "") ? Number(process.env.GT_MAX_CALLS) : undefined;
	let calls = 0;
	pi.on("before_provider_headers", (event: any, ctx: any) => {
		const sid: string = ctx.sessionManager.getSessionId();
		if (ADD_THREAD_ID) event.headers["thread-id"] = sid;
		const h = event.headers as Record<string, unknown>;
		const names = Object.entries(h)
			.filter(([, v]) => v !== null && v !== undefined)
			.map(([k]) => k.toLowerCase())
			.sort();
		const eq = (n: string) => (get(h, n) === undefined ? null : get(h, n) === sid);
		const acct = get(h, "chatgpt-account-id");
		rec({
			ev: "headers",
			names,
			session_id_eq: eq("session-id"),
			x_client_request_id_eq: eq("x-client-request-id"),
			thread_id_eq: eq("thread-id"),
			openai_beta: get(h, "openai-beta") ?? null,
			account_hash: acct ? hash(acct) : null,
		});
	});
	pi.on("before_provider_request", (event: any, ctx: any) => {
		calls++;
		if (maxCalls !== undefined && calls > maxCalls) {
			// past the requests harness/parity.py allows this Pi process: never sent (Pi awaits this hook before the request)
			block(calls, maxCalls);
		}
		const sid: string = ctx.sessionManager.getSessionId();
		let p = event.payload ?? {};
		let replaced = false;
		if (CACHE_TTL) {
			p = { ...p, prompt_cache_options: { ...(p.prompt_cache_options ?? {}), ttl: CACHE_TTL } };
			replaced = true;
		}
		if (CACHE_RETENTION) {
			p = { ...p, prompt_cache_retention: CACHE_RETENTION };
			replaced = true;
		}
		const s = JSON.stringify(p);
		rec({
			ev: "request",
			model: p.model ?? null,
			effort: p.reasoning?.effort ?? null,
			prompt_cache_key_eq: p.prompt_cache_key === undefined ? null : p.prompt_cache_key === sid,
			prompt_cache_retention: p.prompt_cache_retention ?? null,
			previous_response_id: p.previous_response_id ? "<set>" : null,
			input_items: Array.isArray(p.input) ? p.input.length : null,
			prompt_cache_options: p.prompt_cache_options ?? null,
			cache_ttl: cacheTtl(p),
			bytes: s.length,
		});
		return replaced ? p : undefined;
	});
	pi.on("after_provider_response", (event: any) => {
		const h = (event.headers ?? {}) as Record<string, string>;
		const limits: Record<string, string> = {};
		for (const [k, v] of Object.entries(h)) {
			// never an opaque state value (x-codex-turn-state)
			if (LIMIT.test(k) && !/turn-state/i.test(k) && String(v).length <= 40) limits[k.toLowerCase()] = String(v);
		}
		rec({
			ev: "response",
			status: event.status,
			account: get(h, "x-provimux-account") ?? null,
			x_request_id: get(h, "x-request-id") !== undefined,
			header_names: Object.keys(h).map((k) => k.toLowerCase()).sort(),
			auth_kind: get(h, "x-cpa-auth-kind") ?? null,
			auth_provider: get(h, "x-cpa-auth-provider") ?? null,
			limit_headers: limits,
		});
	});
	pi.on("agent_start", () => rec({ ev: "agent_start" }));
	pi.on("agent_settled", () => rec({ ev: "settled" }));
	pi.on("cache_warming_decision", (event: any) => rec({ ev: "warming", action: event?.action ?? null }));

	// Gateway protocol 3: X-Provimux-Account is omitted and pi-provimux strips the terminal
	// `provimux.answered_attempt` frame before Pi's stream hooks run, exposing the verified receipt on
	// `provimux:bridge:v4` (`onConfirmedTurnOutcome`, covering ordinary turns and `builtin_warm`) and on the
	// assistant message via `globalThis[Symbol.for("pi-provimux.runtime.v4")].confirmedAttemptKey`.
	const seenReceipts = new Set<string>();
	const recordReceipt = (receipt: unknown): void => {
		if (!receipt || typeof receipt !== "object") return;
		const r = receipt as { account?: unknown; attempt_id?: unknown; request_id?: unknown };
		const acct = typeof r.account === "string" && r.account.trim() ? r.account.trim() : null;
		if (!acct) return;
		const key =
			typeof r.attempt_id === "string" && r.attempt_id.trim()
				? r.attempt_id.trim()
				: typeof r.request_id === "string" && r.request_id.trim()
					? r.request_id.trim()
					: "";
		if (key) {
			if (seenReceipts.has(key)) return;
			if (seenReceipts.size >= 256) {
				const oldest = seenReceipts.values().next().value;
				if (oldest !== undefined) seenReceipts.delete(oldest);
			}
			seenReceipts.add(key);
		}
		rec({ ev: "receipt", provimux_account: acct });
	};
	const rawAgentDir =
		typeof pi?.agentDir === "string" && pi.agentDir.trim()
			? pi.agentDir.trim()
			: typeof process.env.PI_CODING_AGENT_DIR === "string" && process.env.PI_CODING_AGENT_DIR.trim()
				? process.env.PI_CODING_AGENT_DIR.trim()
				: join(homedir(), ".pi", "agent");
	let bridgeAttached = false;
	let unsubOutcome: (() => void) | undefined;
	const attachBridge = (bridge: any): void => {
		if (bridgeAttached || !bridge || typeof bridge !== "object") return;
		if (bridge.version !== 4 || typeof bridge.onConfirmedTurnOutcome !== "function") return;
		bridgeAttached = true;
		unsubOutcome = bridge.onConfirmedTurnOutcome((outcome: any) => {
			if (outcome?.kind === "attributed") recordReceipt(outcome.receipt);
		});
	};
	const discoverBridge = (): void => {
		if (bridgeAttached || typeof pi?.events?.emit !== "function") return;
		try {
			pi.events.emit(PROVIMUX_BRIDGE_CHANNEL, {
				kind: "discover",
				version: 4,
				agentDir: resolve(rawAgentDir),
				reply: (bridge: unknown) => attachBridge(bridge),
			});
		} catch {
			// Incompatible event bus; message_end fallback still applies.
		}
	};
	let unsubBridge: (() => void) | undefined;
	if (typeof pi?.events?.on === "function") {
		try {
			unsubBridge = pi.events.on(PROVIMUX_BRIDGE_CHANNEL, (msg: any) => {
				if (bridgeAttached || !msg || typeof msg !== "object") return;
				if (msg.kind !== "ready" || msg.version !== 4 || msg.instanceScope !== undefined) return;
				if (typeof msg.agentDir !== "string" || canonicalDir(msg.agentDir) !== canonicalDir(rawAgentDir)) return;
				attachBridge(msg.bridge);
			});
		} catch {
			// Ignore when event bus fails.
		}
	}
	discoverBridge();
	pi.on("session_start", () => discoverBridge());
	pi.on("message_end", (event: any) => {
		const msg = event?.message;
		if (!msg || typeof msg !== "object" || msg.role !== "assistant") return;
		const runtime = (globalThis as Record<symbol, { confirmedAttemptKey?: unknown } | undefined>)[
			PROVIMUX_RUNTIME_KEY
		];
		const key = runtime?.confirmedAttemptKey;
		if (typeof key !== "symbol") return;
		const attempt = (msg as Record<symbol, { receipt?: unknown } | undefined>)[key];
		if (attempt && typeof attempt === "object") recordReceipt(attempt.receipt);
	});
	pi.on("session_shutdown", () => {
		unsubOutcome?.();
		unsubBridge?.();
		unsubOutcome = undefined;
		unsubBridge = undefined;
		bridgeAttached = false;
	});
	let pending: Record<string, any> = {};
	// Provimux names the answering account on a WebSocket turn's `response.created` frame, at the frame's top level
	// (`{"type": "response.created", "provimux_account": ..., "response": {...}}`: seen in the first real window,
	// 2026-11-29), not inside `response`; both places are read.
	const accountOf = (d: any, r: any) => d.provimux_account ?? r.provimux_account ?? null;
	const authOf = (d: any, r: any) => d.cpa_auth_kind ?? r.cpa_auth_kind ?? null;
	pi.on("provider_stream_event", (event: any) => {
		const d = event.data ?? {};
		const type: string | undefined = d.type;
		if (type === "message_start") {
			const m = d.message ?? {};
			pending = { model: m.model ?? null, id: m.id ?? null, usage: { ...(m.usage ?? {}) } };
			return;
		}
		if (type === "message_delta") {
			pending.usage = { ...(pending.usage ?? {}), ...Object.fromEntries(Object.entries(d.usage ?? {}).filter(([, v]) => v !== null)) };
			return;
		}
		if (type === "message_stop") {
			rec({ ev: "answer", type, model: pending.model ?? null, usage: pending.usage ?? null, response_id: pending.id ?? null,
				service_tier: pending.usage?.service_tier ?? null, provimux_account: null });
			pending = {};
			return;
		}
		if (type === "response.completed" || type === "response.done" || type === "response.incomplete") {
			const r = d.response ?? {};
			rec({
				ev: "answer",
				type,
				model: r.model ?? null,
				usage: r.usage ?? null,
				prompt_cache_options: r.prompt_cache_options ?? null,
				response_id: r.id ?? null,
				service_tier: r.service_tier ?? null,
				provimux_account: accountOf(d, r),
			});
		} else if (type === "response.created") {
			const r = d.response ?? {};
			rec({ ev: "created", model: r.model ?? null, provimux_account: accountOf(d, r), auth_kind: authOf(d, r) });
		} else if (type === "error" || type === "response.failed") {
			rec({ ev: "error", type, text: JSON.stringify(d).slice(0, 600).replace(SECRETISH, "<redacted>") });
		}
	});
}
