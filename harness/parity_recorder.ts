// Pi extension of harness/parity.py (the `pi`, `gw` and `session` arms of a cache-parity window): records, for every
// model request of one Pi process, what the request carried and what the answer said, to the file named by GT_RECORD
// (one JSON object per line). As harness/codex_cache_ab_recorder.ts, plus:
// - Anthropic Messages answers (message_start / message_delta / message_stop): the usage with cache read and write;
// - the run's boundaries (`agent_start`, `settled`) and Pi's warming decisions (`warming`), so that a long session's
//   requests between two runs (keep-warm) are told from a run's own, in the order Pi made them, in one file.
// It never records a header's value except as "equal to the session id" (true/false), a hash of the ChatGPT account
// id, and the values of limit headers; never the body, never a token.
import { createHash } from "node:crypto";
import { appendFileSync } from "node:fs";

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

// biome-ignore lint/suspicious/noExplicitAny: the extension API is loaded by Pi
export default function (pi: any): void {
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
