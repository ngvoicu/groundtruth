import { realpathSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

export const PROVIMUX_BRIDGE_CHANNEL = "provimux:bridge:v5" as const;
export const PROVIMUX_BRIDGE_VERSION = 5 as const;
export const PROVIMUX_RUNTIME_KEY = Symbol.for("pi-provimux.runtime.v5");

const MAX_SEEN_RECEIPTS = 256;

function canonicalDir(raw: string): string {
	const abs = resolve(raw);
	try {
		return realpathSync(abs);
	} catch {
		return abs;
	}
}

export interface BridgeRecorderHandle {
	/** Inspect an assistant `message_end` object for a runtime `confirmedAttemptKey` receipt (deduplicated). */
	onMessageEnd(message: unknown): void;
	/** Unsubscribe bridge & outcome listeners on `session_shutdown`. */
	dispose(): void;
}

// biome-ignore lint/suspicious/noExplicitAny: loaded inside Pi's extension host and Node strip-types tests
export function attachProvimuxBridgeRecorder(
	pi: any,
	onAccountReceipt: (account: string) => void,
): BridgeRecorderHandle {
	const seenReceipts = new Set<string>();
	const recordReceipt = (receipt: unknown): void => {
		if (!receipt || typeof receipt !== "object") return;
		const r = receipt as {
			account?: unknown;
			attempt_id?: unknown;
			request_id?: unknown;
		};
		const acct =
			typeof r.account === "string" && r.account.trim()
				? r.account.trim()
				: null;
		if (!acct) return;
		const key =
			typeof r.attempt_id === "string" && r.attempt_id.trim()
				? r.attempt_id.trim()
				: typeof r.request_id === "string" && r.request_id.trim()
					? r.request_id.trim()
					: "";
		if (key) {
			if (seenReceipts.has(key)) return;
			if (seenReceipts.size >= MAX_SEEN_RECEIPTS) {
				const oldest = seenReceipts.values().next().value;
				if (oldest !== undefined) seenReceipts.delete(oldest);
			}
			seenReceipts.add(key);
		}
		onAccountReceipt(acct);
	};

	const rawAgentDir =
		typeof pi?.agentDir === "string" && pi.agentDir.trim()
			? pi.agentDir.trim()
			: typeof process.env.PI_CODING_AGENT_DIR === "string" &&
					process.env.PI_CODING_AGENT_DIR.trim()
				? process.env.PI_CODING_AGENT_DIR.trim()
				: join(homedir(), ".pi", "agent");
	const targetCanonical = canonicalDir(rawAgentDir);

	let disposed = false;
	let bridgeAttached = false;
	let unsubOutcome: (() => void) | undefined;
	let unsubBridge: (() => void) | undefined;

	const attachBridge = (bridge: any): void => {
		if (disposed || bridgeAttached || !bridge || typeof bridge !== "object")
			return;
		if (
			bridge.version !== PROVIMUX_BRIDGE_VERSION ||
			typeof bridge.onConfirmedTurnOutcome !== "function"
		)
			return;
		if (
			bridge.instanceScope !== undefined ||
			typeof bridge.agentDir !== "string" ||
			canonicalDir(bridge.agentDir) !== targetCanonical
		)
			return;
		bridgeAttached = true;
		unsubOutcome = bridge.onConfirmedTurnOutcome((outcome: any) => {
			if (!disposed && outcome?.kind === "attributed")
				recordReceipt(outcome.receipt);
		});
	};

	const discoverBridge = (): void => {
		if (disposed || bridgeAttached || typeof pi?.events?.emit !== "function")
			return;
		try {
			pi.events.emit(PROVIMUX_BRIDGE_CHANNEL, {
				kind: "discover",
				version: PROVIMUX_BRIDGE_VERSION,
				agentDir: resolve(rawAgentDir),
				reply: (bridge: unknown) => attachBridge(bridge),
			});
		} catch {
			// Incompatible event bus; message_end runtime fallback still applies.
		}
	};

	if (typeof pi?.events?.on === "function") {
		try {
			unsubBridge = pi.events.on(PROVIMUX_BRIDGE_CHANNEL, (msg: any) => {
				if (bridgeAttached || !msg || typeof msg !== "object") return;
				if (
					msg.kind !== "ready" ||
					msg.version !== PROVIMUX_BRIDGE_VERSION ||
					msg.instanceScope !== undefined
				)
					return;
				if (
					typeof msg.agentDir !== "string" ||
					canonicalDir(msg.agentDir) !== targetCanonical
				)
					return;
				attachBridge(msg.bridge);
			});
		} catch {
			// Pi can still expose the confirmed attempt on the assistant message.
		}
	}

	discoverBridge();
	pi.on("session_start", () => discoverBridge());

	return {
		onMessageEnd(msg: unknown): void {
			if (
				disposed ||
				!msg ||
				typeof msg !== "object" ||
				(msg as { role?: unknown }).role !== "assistant"
			)
				return;
			const runtime = (
				globalThis as Record<
					symbol,
					{ confirmedAttemptKey?: unknown } | undefined
				>
			)[PROVIMUX_RUNTIME_KEY];
			const key = runtime?.confirmedAttemptKey;
			if (typeof key !== "symbol") return;
			const attempt = (
				msg as Record<symbol, { receipt?: unknown } | undefined>
			)[key];
			if (attempt && typeof attempt === "object")
				recordReceipt(attempt.receipt);
		},
		dispose(): void {
			disposed = true;
			unsubOutcome?.();
			unsubBridge?.();
			unsubOutcome = undefined;
			unsubBridge = undefined;
			bridgeAttached = false;
		},
	};
}
