import fs from "node:fs";
import http from "node:http";
import http2 from "node:http2";
import path from "node:path";
import type { Duplex } from "node:stream";
import type tls from "node:tls";
import zlib from "node:zlib";
import { type RawData, type WebSocket, WebSocketServer } from "ws";
import { assertAllowedPort } from "../harness/sandbox.ts";
import { createMinimalSiteFixture, type MinimalSiteFixture, type MinimalSiteFixtureOptions } from "./site-proc.ts";

export type IncomingFakeReq = http2.Http2ServerRequest;
export type OutgoingFakeRes = http2.Http2ServerResponse;

export interface RecordedHttpRequest {
	readonly id: number;
	readonly timestamp: string;
	readonly kind: "http";
	readonly host: string;
	readonly sni: string | null;
	readonly alpn: string | null;
	readonly tlsProto: string | null;
	readonly httpVersion: string;
	readonly method: string;
	readonly url: string;
	readonly path: string;
	readonly query: string;
	readonly headers: Record<string, string | string[] | undefined>;
	readonly rawBody: Buffer;
	readonly bodyEncoding: string | null;
	readonly decodedBody: Buffer;
	readonly bodyText: string;
	readonly parsedJson: unknown;
	readonly decodeError: string | null;
}

export interface RecordedWsConnection {
	readonly connectionId: string;
	readonly timestamp: string;
	readonly host: string;
	readonly sni: string | null;
	readonly alpn: string | null;
	readonly tlsProto: string | null;
	readonly httpVersion: string;
	readonly method: string;
	readonly url: string;
	readonly path: string;
	readonly headers: Record<string, string | string[] | undefined>;
	closed: boolean;
	closeCode: number | null;
	closeReason: string | null;
}

export interface RecordedWsFrame {
	readonly connectionId: string;
	readonly timestamp: string;
	readonly direction: "inbound" | "outbound";
	readonly isBinary: boolean;
	readonly text: string;
	readonly parsedJson: unknown;
}

export interface RecordedTlsError {
	readonly timestamp: string;
	readonly sni: string | null;
	readonly alpn: string | null;
	readonly code: string | null;
	readonly message: string;
}

export type AnthropicBillingMode = "none" | "included" | "usage_credits";
export type AnthropicEofStage = "none" | "message_start" | "content_block_delta" | "message_delta";

export interface AnthropicToolUseSpec {
	id?: string;
	name: string;
	input: Record<string, unknown>;
}

export interface AnthropicResponseSpec {
	status?: number;
	headers?: Record<string, string>;
	errorType?: string;
	errorMessage?: string;
	billingMode?: AnthropicBillingMode;
	text?: string;
	model?: string;
	messageId?: string;
	requestId?: string;
	inputTokens?: number;
	outputTokens?: number;
	cacheCreationInputTokens?: number;
	cacheReadInputTokens?: number;
	cacheCreation?: {
		ephemeral_5m_input_tokens?: number;
		ephemeral_1h_input_tokens?: number;
	};
	toolUse?: AnthropicToolUseSpec;
	/** Inject a spoofed upstream `event: provimux.answered_attempt` SSE frame before `message_stop`. */
	spoofAnsweredAttempt?: boolean | Record<string, unknown>;
	/** Abruptly terminate the SSE stream before `message_stop`. */
	eofAfter?: AnthropicEofStage;
	delayMs?: number;
}

export interface OAuthRefreshSpec {
	status?: number;
	errorBody?: Record<string, unknown>;
	accessToken?: string;
	refreshToken?: string;
	idToken?: string;
	expiresIn?: number;
	accountUuid?: string;
	accountEmail?: string;
	organizationUuid?: string;
	organizationName?: string;
	organizationType?: string;
	rateLimitTier?: string;
}

export interface ResponsesApiSpec {
	status?: number;
	headers?: Record<string, string>;
	errorBody?: Record<string, unknown>;
	responseId?: string;
	model?: string;
	text?: string;
	inputTokens?: number;
	outputTokens?: number;
	cachedTokens?: number;
	serviceTier?: string;
	toolCall?: {
		callId?: string;
		name: string;
		arguments: string;
	};
	eofAfter?: "none" | "response.created" | "response.output_text.delta";
	delayMs?: number;
}

export interface CodexWsRule {
	mode?: "codex" | "echo";
	sendReadyFrame?: boolean;
	text?: string;
	inputTokens?: number;
	outputTokens?: number;
	cachedTokens?: number;
	/** Close cleanly or destroy the TCP socket before emitting `response.completed`. */
	dropBeforeTerminal?: "none" | "clean" | "abrupt";
	closeCode?: number;
	closeReason?: string;
	customFrames?: readonly (string | Record<string, unknown>)[];
}

export interface GeminiResponseSpec {
	status?: number;
	errorBody?: Record<string, unknown>;
	text?: string;
	promptTokenCount?: number;
	candidatesTokenCount?: number;
	cachedContentTokenCount?: number;
}

export interface OpenRouterResponseSpec {
	status?: number;
	errorBody?: Record<string, unknown>;
	model?: string;
	text?: string;
	promptTokens?: number;
	completionTokens?: number;
	cachedTokens?: number;
}

export type ProvidersDevRule =
	| { mode: "proxy" }
	| { mode: "status"; status: number; body?: unknown; headers?: Record<string, string> }
	| { mode: "304"; etag?: string }
	| { mode: "hang"; delayMs?: number }
	| { mode: "skew"; datasetVersion: string; generatedAt?: string };

export interface TlsFakeOptions {
	certDir?: string;
	keyPem?: string | Buffer;
	certPem?: string | Buffer;
	host?: string;
	port?: number;
	/** Origin of `site-proc.ts`, e.g. `http://127.0.0.1:18511`. If omitted, uses the built-in minimal fixture. */
	siteOrigin?: string;
	minimalSiteFixture?: MinimalSiteFixtureOptions;
	/** Hostnames forced to negotiate `http/1.1` via ALPNCallback (defaults to `["chatgpt.com"]` for Codex WS). */
	forceHttp1Hosts?: readonly string[];
	/** Status returned for `pi.dev` requests (default `404`). */
	piDevStatus?: 404 | 503;
}

const HOP_BY_HOP_HEADERS = new Set([
	"connection",
	"keep-alive",
	"proxy-connection",
	"transfer-encoding",
	"upgrade",
	"http2-settings",
]);

function stripPort(hostHeader: string): string {
	const trimmed = hostHeader.trim().toLowerCase();
	if (trimmed.startsWith("[")) {
		const end = trimmed.indexOf("]");
		return end === -1 ? trimmed : trimmed.slice(0, end + 1);
	}
	const idx = trimmed.indexOf(":");
	return idx === -1 ? trimmed : trimmed.slice(0, idx);
}

function makeSynthToken(prefixParts: readonly string[], seq: number): string {
	return [...prefixParts, "synth", String(seq).padStart(4, "0"), "0".repeat(20)].join("-");
}

function makeSynthEmail(label: string): string {
	return [label, "synth.invalid"].join("@");
}

function decodeRequestBody(raw: Buffer, contentEncoding: string | null): { decoded: Buffer; error: string | null } {
	if (!contentEncoding || raw.length === 0) {
		return { decoded: raw, error: null };
	}
	const layers = contentEncoding
		.split(",")
		.map((s) => s.trim().toLowerCase())
		.filter((s) => s.length > 0 && s !== "identity");

	let current = raw;
	try {
		for (let i = layers.length - 1; i >= 0; i--) {
			const enc = layers[i];
			if (enc === "zstd") {
				current = zlib.zstdDecompressSync(current);
			} else if (enc === "gzip" || enc === "x-gzip") {
				current = zlib.gunzipSync(current);
			} else if (enc === "deflate") {
				current = zlib.inflateSync(current);
			} else if (enc === "br") {
				current = zlib.brotliDecompressSync(current);
			}
		}
		return { decoded: current, error: null };
	} catch (err) {
		return {
			decoded: raw,
			error: err instanceof Error ? err.message : String(err),
		};
	}
}

function normalizeHeaders(
	headers: http.IncomingHttpHeaders | http2.IncomingHttpHeaders,
): Record<string, string | string[] | undefined> {
	const out: Record<string, string | string[] | undefined> = {};
	for (const [key, value] of Object.entries(headers)) {
		out[key.toLowerCase()] = value;
	}
	return out;
}

function getHeaderString(headers: Record<string, string | string[] | undefined>, name: string): string | null {
	const v = headers[name.toLowerCase()];
	if (typeof v === "string") return v;
	if (Array.isArray(v) && v.length > 0) return v.join(", ");
	return null;
}

function destroyResponseAbruptly(res: OutgoingFakeRes): void {
	if ("stream" in res && res.stream && !res.stream.destroyed) {
		try {
			res.stream.close(http2.constants.NGHTTP2_INTERNAL_ERROR);
		} catch {
			res.stream.destroy();
		}
		return;
	}
	if ("socket" in res && res.socket && !res.socket.destroyed) {
		res.socket.destroy();
		return;
	}
	res.destroy();
}

function writeAnthropicResponse(
	res: OutgoingFakeRes,
	parsedBody: Record<string, unknown>,
	spec: AnthropicResponseSpec,
	seq: number,
): void {
	const status = spec.status ?? 200;
	const headers: Record<string, string> = {
		"request-id": spec.requestId ?? `req_e2e_${seq}`,
		...(spec.headers ?? {}),
	};

	if (spec.billingMode === "included") {
		headers["anthropic-ratelimit-unified-status"] = "allowed";
	} else if (spec.billingMode === "usage_credits") {
		headers["anthropic-ratelimit-unified-status"] = "rejected";
		headers["anthropic-ratelimit-unified-overage-status"] = "allowed";
		headers["anthropic-ratelimit-unified-overage-utilization"] = "0.05";
	}

	if (status !== 200) {
		headers["content-type"] = "application/json; charset=utf-8";
		res.writeHead(status, headers);
		res.end(
			JSON.stringify({
				type: "error",
				error: {
					type: spec.errorType ?? "api_error",
					message: spec.errorMessage ?? `Synthetic upstream error ${status}`,
				},
			}),
		);
		return;
	}

	const model = spec.model ?? (typeof parsedBody.model === "string" ? parsedBody.model : "claude-sonnet-4-6");
	const msgId = spec.messageId ?? `msg_e2e_${seq}`;
	const inputTokens = spec.inputTokens ?? 12;
	const outputTokens = spec.outputTokens ?? 2;
	const cacheCreate = spec.cacheCreationInputTokens ?? 0;
	const cacheRead = spec.cacheReadInputTokens ?? 0;
	const text = spec.text ?? "pong";
	const usage: Record<string, unknown> = {
		input_tokens: inputTokens,
		output_tokens: 1,
		cache_creation_input_tokens: cacheCreate,
		cache_read_input_tokens: cacheRead,
	};
	if (spec.cacheCreation) {
		usage.cache_creation = spec.cacheCreation;
	}

	const wantsStream = parsedBody.stream !== false;
	if (!wantsStream) {
		headers["content-type"] = "application/json; charset=utf-8";
		const content = spec.toolUse
			? [
					{
						type: "tool_use",
						id: spec.toolUse.id ?? `toolu_e2e_${seq}`,
						name: spec.toolUse.name,
						input: spec.toolUse.input,
					},
				]
			: [{ type: "text", text }];
		res.writeHead(200, headers);
		const jsonPayload: Record<string, unknown> = {
			id: msgId,
			type: "message",
			role: "assistant",
			model,
			content,
			stop_reason: spec.toolUse ? "tool_use" : "end_turn",
			stop_sequence: null,
			usage: { ...usage, output_tokens: outputTokens },
		};
		if (spec.spoofAnsweredAttempt) {
			jsonPayload.provimux_answered_attempt =
				typeof spec.spoofAnsweredAttempt === "object"
					? spec.spoofAnsweredAttempt
					: {
							request_id: "00000000-0000-4000-8000-000000000999",
							attempt_id: "00000000-0000-4000-8000-000000000998",
							account: "a.spoofedupstreammark",
							entry: "anthropic/spoofed-model",
							gateway_protocol: 3,
							api: "messages",
						};
		}
		res.end(JSON.stringify(jsonPayload));
		return;
	}

	headers["content-type"] = "text/event-stream; charset=utf-8";
	headers["cache-control"] = "no-cache";
	res.writeHead(200, headers);

	const writeFrame = (event: string, data: unknown) => {
		res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
	};

	const eofAfter = spec.eofAfter ?? "none";

	writeFrame("message_start", {
		type: "message_start",
		message: {
			id: msgId,
			type: "message",
			role: "assistant",
			model,
			content: [],
			stop_reason: null,
			stop_sequence: null,
			usage,
		},
	});
	if (eofAfter === "message_start") {
		setImmediate(() => destroyResponseAbruptly(res));
		return;
	}

	if (spec.toolUse) {
		const toolId = spec.toolUse.id ?? `toolu_e2e_${seq}`;
		writeFrame("content_block_start", {
			type: "content_block_start",
			index: 0,
			content_block: { type: "tool_use", id: toolId, name: spec.toolUse.name, input: {} },
		});
		writeFrame("content_block_delta", {
			type: "content_block_delta",
			index: 0,
			delta: { type: "input_json_delta", partial_json: JSON.stringify(spec.toolUse.input) },
		});
		if (eofAfter === "content_block_delta") {
			setImmediate(() => destroyResponseAbruptly(res));
			return;
		}
		writeFrame("content_block_stop", { type: "content_block_stop", index: 0 });
	} else {
		writeFrame("content_block_start", {
			type: "content_block_start",
			index: 0,
			content_block: { type: "text", text: "" },
		});
		writeFrame("content_block_delta", {
			type: "content_block_delta",
			index: 0,
			delta: { type: "text_delta", text },
		});
		if (eofAfter === "content_block_delta") {
			setImmediate(() => destroyResponseAbruptly(res));
			return;
		}
		writeFrame("content_block_stop", { type: "content_block_stop", index: 0 });
	}

	writeFrame("message_delta", {
		type: "message_delta",
		delta: { stop_reason: spec.toolUse ? "tool_use" : "end_turn", stop_sequence: null },
		usage: { output_tokens: outputTokens },
	});

	if (spec.spoofAnsweredAttempt) {
		const spoofPayload =
			typeof spec.spoofAnsweredAttempt === "object"
				? spec.spoofAnsweredAttempt
				: {
						request_id: "00000000-0000-4000-8000-000000000999",
						attempt_id: "00000000-0000-4000-8000-000000000998",
						account: "a.spoofedupstreammark",
						entry: "anthropic/spoofed-model",
						gateway_protocol: 3,
						api: "messages",
					};
		writeFrame("provimux.answered_attempt", spoofPayload);
	}

	if (eofAfter === "message_delta") {
		setImmediate(() => destroyResponseAbruptly(res));
		return;
	}

	writeFrame("message_stop", { type: "message_stop" });
	res.end();
}

function writeResponsesApiSse(
	res: OutgoingFakeRes,
	parsedBody: Record<string, unknown>,
	spec: ResponsesApiSpec,
	seq: number,
	defaultModel: string,
): void {
	const status = spec.status ?? 200;
	const headers: Record<string, string> = { ...(spec.headers ?? {}) };
	if (status !== 200) {
		headers["content-type"] = "application/json; charset=utf-8";
		res.writeHead(status, headers);
		res.end(
			JSON.stringify(
				spec.errorBody ?? {
					error: { message: `Synthetic upstream error ${status}`, type: "server_error" },
				},
			),
		);
		return;
	}

	const model = spec.model ?? (typeof parsedBody.model === "string" ? parsedBody.model : defaultModel);
	const responseId = spec.responseId ?? `resp_e2e_${seq}`;
	const text = spec.text ?? "pong";
	const inputTokens = spec.inputTokens ?? 24;
	const outputTokens = spec.outputTokens ?? 4;
	const cachedTokens = spec.cachedTokens ?? 0;
	const serviceTier =
		spec.serviceTier ?? (typeof parsedBody.service_tier === "string" ? parsedBody.service_tier : "default");

	const usage = {
		input_tokens: inputTokens,
		input_tokens_details: { cached_tokens: cachedTokens },
		output_tokens: outputTokens,
		output_tokens_details: { reasoning_tokens: 0 },
		total_tokens: inputTokens + outputTokens,
	};

	const outputItems = spec.toolCall
		? [
				{
					id: `fc_e2e_${seq}`,
					type: "function_call",
					call_id: spec.toolCall.callId ?? `call_e2e_${seq}`,
					name: spec.toolCall.name,
					arguments: spec.toolCall.arguments,
					status: "completed",
				},
			]
		: [
				{
					id: `item_e2e_${seq}`,
					type: "message",
					role: "assistant",
					status: "completed",
					content: [{ type: "output_text", text, annotations: [] }],
				},
			];

	if (parsedBody.stream === false) {
		headers["content-type"] = "application/json; charset=utf-8";
		res.writeHead(200, headers);
		res.end(
			JSON.stringify({
				id: responseId,
				object: "response",
				status: "completed",
				model,
				service_tier: serviceTier,
				output: outputItems,
				usage,
			}),
		);
		return;
	}

	headers["content-type"] = "text/event-stream; charset=utf-8";
	headers["cache-control"] = "no-cache";
	res.writeHead(200, headers);

	const writeEv = (type: string, payload: Record<string, unknown>) => {
		res.write(`event: ${type}\ndata: ${JSON.stringify({ type, ...payload })}\n\n`);
	};

	const eofAfter = spec.eofAfter ?? "none";

	writeEv("response.created", {
		response: {
			id: responseId,
			object: "response",
			status: "in_progress",
			model,
			service_tier: serviceTier,
			output: [],
		},
	});
	if (eofAfter === "response.created") {
		setImmediate(() => destroyResponseAbruptly(res));
		return;
	}

	if (spec.toolCall) {
		const item = outputItems[0];
		writeEv("response.output_item.added", { output_index: 0, item: { ...item, status: "in_progress", arguments: "" } });
		writeEv("response.function_call_arguments.delta", {
			output_index: 0,
			item_id: item.id,
			delta: spec.toolCall.arguments,
		});
		writeEv("response.output_item.done", { output_index: 0, item });
	} else {
		const itemId = `item_e2e_${seq}`;
		writeEv("response.output_item.added", {
			output_index: 0,
			item: { id: itemId, type: "message", role: "assistant", status: "in_progress", content: [] },
		});
		writeEv("response.content_part.added", {
			output_index: 0,
			content_index: 0,
			item_id: itemId,
			part: { type: "output_text", text: "", annotations: [] },
		});
		writeEv("response.output_text.delta", {
			output_index: 0,
			content_index: 0,
			item_id: itemId,
			delta: text,
		});
		if (eofAfter === "response.output_text.delta") {
			setImmediate(() => destroyResponseAbruptly(res));
			return;
		}
		writeEv("response.output_text.done", {
			output_index: 0,
			content_index: 0,
			item_id: itemId,
			text,
		});
		writeEv("response.output_item.done", {
			output_index: 0,
			item: outputItems[0],
		});
	}

	writeEv("response.completed", {
		response: {
			id: responseId,
			object: "response",
			status: "completed",
			model,
			service_tier: serviceTier,
			output: outputItems,
			usage,
		},
	});
	res.end();
}

function rewriteDatasetVersion(rawBody: Buffer, datasetVersion: string, generatedAt?: string): Buffer {
	try {
		const parsed = JSON.parse(rawBody.toString("utf8")) as Record<string, unknown>;
		if (typeof parsed.dataset_version === "string") {
			parsed.dataset_version = datasetVersion;
			if (generatedAt) parsed.generated_at = generatedAt;
		}
		if (parsed.meta && typeof parsed.meta === "object" && parsed.meta !== null) {
			const meta = parsed.meta as Record<string, unknown>;
			if (typeof meta.dataset_version === "string") {
				meta.dataset_version = datasetVersion;
				if (generatedAt) meta.generated_at = generatedAt;
			}
		}
		return Buffer.from(JSON.stringify(parsed), "utf8");
	} catch {
		return rawBody;
	}
}

function proxyHttpRequest(
	origin: string,
	method: string,
	reqUrl: string,
	incomingHeaders: Record<string, string | string[] | undefined>,
): Promise<{ status: number; headers: http.IncomingHttpHeaders; body: Buffer }> {
	return new Promise((resolve, reject) => {
		const target = new URL(reqUrl, origin);
		const outHeaders: http.OutgoingHttpHeaders = {};
		const forwardList = ["accept", "if-none-match", "if-modified-since", "user-agent", "cache-control"];
		for (const key of forwardList) {
			const val = incomingHeaders[key];
			if (val !== undefined) outHeaders[key] = val;
		}
		const proxyReq = http.request(
			{
				hostname: target.hostname,
				port: target.port,
				method,
				path: `${target.pathname}${target.search}`,
				headers: outHeaders,
			},
			(proxyRes) => {
				const chunks: Buffer[] = [];
				proxyRes.on("data", (c: Buffer) => chunks.push(c));
				proxyRes.on("end", () => {
					resolve({
						status: proxyRes.statusCode ?? 502,
						headers: proxyRes.headers,
						body: Buffer.concat(chunks),
					});
				});
			},
		);
		proxyReq.once("error", reject);
		proxyReq.end();
	});
}

function sanitizeHeadersForResponse(
	headers: http.IncomingHttpHeaders,
	isHttp2: boolean,
): Record<string, string | string[]> {
	const out: Record<string, string | string[]> = {};
	for (const [key, value] of Object.entries(headers)) {
		if (value === undefined) continue;
		const lower = key.toLowerCase();
		if (lower.startsWith(":")) continue;
		if (isHttp2 && HOP_BY_HOP_HEADERS.has(lower)) continue;
		out[lower] = value;
	}
	return out;
}

export type CustomRouteHandler = (
	rec: RecordedHttpRequest,
	res: OutgoingFakeRes,
) => boolean | undefined | Promise<boolean | undefined>;

export class TlsVendorFake {
	private readonly server: http2.Http2SecureServer;
	private readonly wss: WebSocketServer;
	private readonly host: string;
	private readonly port: number;
	private readonly forceHttp1Hosts: Set<string>;
	private readonly activeSessions = new Set<http2.ServerHttp2Session>();
	private readonly activeSockets = new Set<Duplex>();
	private readonly activeWs = new Set<WebSocket>();
	private readonly activeTimers = new Set<NodeJS.Timeout>();
	private readonly requests: RecordedHttpRequest[] = [];
	private readonly wsConnections: RecordedWsConnection[] = [];
	private readonly wsFrames: RecordedWsFrame[] = [];
	private readonly tlsErrors: RecordedTlsError[] = [];
	private readonly providersDevHits = new Map<string, number>();

	private siteOrigin: string | null;
	private readonly inlineFixture: MinimalSiteFixture;
	private piDevStatus: 404 | 503;

	private reqSeq = 0;
	private wsSeq = 0;
	private anthropicSeq = 0;
	private vercelSeq = 0;
	private oauthSeq = 0;
	private openaiSeq = 0;
	private codexSeq = 0;
	private openrouterSeq = 0;

	private anthropicDefault: AnthropicResponseSpec = {};
	private readonly anthropicQueue: AnthropicResponseSpec[] = [];

	private vercelDefault: AnthropicResponseSpec = {};
	private readonly vercelQueue: AnthropicResponseSpec[] = [];

	private claudeRefreshDefault: OAuthRefreshSpec = {};
	private readonly claudeRefreshQueue: OAuthRefreshSpec[] = [];

	private openaiRefreshDefault: OAuthRefreshSpec = {};
	private readonly openaiRefreshQueue: OAuthRefreshSpec[] = [];

	private openaiDefault: ResponsesApiSpec = {};
	private readonly openaiQueue: ResponsesApiSpec[] = [];

	private codexHttpDefault: ResponsesApiSpec = {};
	private readonly codexHttpQueue: ResponsesApiSpec[] = [];

	private codexWsDefault: CodexWsRule = { mode: "codex", sendReadyFrame: false };
	private readonly codexWsQueue: CodexWsRule[] = [];

	private geminiDefault: GeminiResponseSpec = {};
	private readonly geminiQueue: GeminiResponseSpec[] = [];

	private openrouterDefault: OpenRouterResponseSpec = {};
	private readonly openrouterQueue: OpenRouterResponseSpec[] = [];
	private openrouterModels: string[] = ["anthropic/claude-sonnet-4-6", "openai/gpt-5.2"];

	private providersDevDefault: ProvidersDevRule = { mode: "proxy" };
	private readonly providersDevPathRules = new Map<string, ProvidersDevRule>();
	private readonly providersDevPathQueues = new Map<string, ProvidersDevRule[]>();

	private customHandler: CustomRouteHandler | null = null;
	private closed = false;

	constructor(opts: TlsFakeOptions = {}) {
		const certDir = opts.certDir ?? process.env.E2E_CERT_DIR ?? "/certs";
		const keyPem = opts.keyPem ?? fs.readFileSync(path.join(certDir, "leaf.key"));
		const certPem = opts.certPem ?? fs.readFileSync(path.join(certDir, "leaf.pem"));

		this.host = opts.host ?? "127.0.0.1";
		this.port = assertAllowedPort(opts.port ?? 443);
		this.siteOrigin = opts.siteOrigin ?? null;
		this.inlineFixture = createMinimalSiteFixture(opts.minimalSiteFixture);
		this.piDevStatus = opts.piDevStatus ?? 404;
		this.forceHttp1Hosts = new Set((opts.forceHttp1Hosts ?? ["chatgpt.com"]).map((h) => h.toLowerCase()));

		this.wss = new WebSocketServer({
			noServer: true,
			perMessageDeflate: true,
		});

		this.server = http2.createSecureServer(
			{
				key: keyPem,
				cert: certPem,
				allowHTTP1: true,
				ALPNCallback: ({ servername, protocols }) => {
					const sni = (servername ?? "").toLowerCase();
					if (this.forceHttp1Hosts.has(sni) && protocols.includes("http/1.1")) {
						return "http/1.1";
					}
					if (protocols.includes("h2")) return "h2";
					if (protocols.includes("http/1.1")) return "http/1.1";
					return undefined;
				},
			},
			(req, res) => {
				void this.handleHttpRequest(req, res);
			},
		);

		this.server.on("session", (session) => {
			this.activeSessions.add(session);
			session.on("error", () => {
				// Ignore abrupt client resets (e.g. ECONNRESET during child teardown or mid-stream EOF tests).
			});
			session.once("close", () => this.activeSessions.delete(session));
		});

		this.server.on("sessionError", () => {
			// Ignore abrupt H2 session resets during child teardown or mid-stream EOF tests.
		});

		this.server.on("clientError", (_err, socket) => {
			if (!socket.destroyed) socket.destroy();
		});

		this.server.on("connection", (socket) => {
			socket.on("error", () => {
				// Ignore abrupt TCP resets (e.g. ECONNRESET when a child process shuts down mid-teardown).
			});
		});

		this.server.on("secureConnection", (socket) => {
			this.activeSockets.add(socket);
			socket.on("error", () => {
				// Ignore abrupt client resets during teardown or mid-stream EOF tests.
			});
			socket.once("close", () => this.activeSockets.delete(socket));
		});

		this.server.on("upgrade", (req, socket, head) => {
			this.handleWsUpgrade(req, socket, head);
		});

		this.server.on("tlsClientError", (err: NodeJS.ErrnoException, sock: tls.TLSSocket) => {
			this.tlsErrors.push({
				timestamp: new Date().toISOString(),
				sni: typeof sock?.servername === "string" ? sock.servername : null,
				alpn: typeof sock?.alpnProtocol === "string" ? sock.alpnProtocol : null,
				code: err.code ?? null,
				message: err.message,
			});
		});
	}

	async start(): Promise<void> {
		await new Promise<void>((resolve, reject) => {
			this.server.once("error", reject);
			this.server.listen(this.port, this.host, () => resolve());
		});
	}

	async stop(): Promise<void> {
		if (this.closed) return;
		this.closed = true;

		for (const timer of this.activeTimers) {
			clearTimeout(timer);
		}
		this.activeTimers.clear();

		for (const ws of this.activeWs) {
			try {
				ws.terminate();
			} catch {
				// Ignore already terminated socket
			}
		}
		this.activeWs.clear();

		for (const session of this.activeSessions) {
			try {
				session.destroy();
			} catch {
				// Ignore destroyed session
			}
		}
		this.activeSessions.clear();

		for (const socket of this.activeSockets) {
			try {
				socket.destroy();
			} catch {
				// Ignore destroyed socket
			}
		}
		this.activeSockets.clear();

		await new Promise<void>((resolve) => this.wss.close(() => resolve()));
		await new Promise<void>((resolve) => this.server.close(() => resolve()));
	}

	get address(): { host: string; port: number } {
		return { host: this.host, port: this.port };
	}

	setSiteOrigin(origin: string | null): void {
		this.siteOrigin = origin;
	}

	setForceHttp1Hosts(hosts: readonly string[]): void {
		this.forceHttp1Hosts.clear();
		for (const h of hosts) this.forceHttp1Hosts.add(h.toLowerCase());
	}

	setPiDevStatus(status: 404 | 503): void {
		this.piDevStatus = status;
	}

	setCustomHandler(handler: CustomRouteHandler | null): void {
		this.customHandler = handler;
	}

	setAnthropicDefault(spec: AnthropicResponseSpec): void {
		this.anthropicDefault = { ...spec };
	}

	enqueueAnthropicResponse(...specs: AnthropicResponseSpec[]): void {
		this.anthropicQueue.push(...specs);
	}

	setVercelDefault(spec: AnthropicResponseSpec): void {
		this.vercelDefault = { ...spec };
	}

	enqueueVercelResponse(...specs: AnthropicResponseSpec[]): void {
		this.vercelQueue.push(...specs);
	}

	setClaudeRefreshDefault(spec: OAuthRefreshSpec): void {
		this.claudeRefreshDefault = { ...spec };
	}

	enqueueClaudeRefreshResponse(...specs: OAuthRefreshSpec[]): void {
		this.claudeRefreshQueue.push(...specs);
	}

	setOpenAIRefreshDefault(spec: OAuthRefreshSpec): void {
		this.openaiRefreshDefault = { ...spec };
	}

	enqueueOpenAIRefreshResponse(...specs: OAuthRefreshSpec[]): void {
		this.openaiRefreshQueue.push(...specs);
	}

	setOpenAIDefault(spec: ResponsesApiSpec): void {
		this.openaiDefault = { ...spec };
	}

	enqueueOpenAIResponse(...specs: ResponsesApiSpec[]): void {
		this.openaiQueue.push(...specs);
	}

	setCodexHttpDefault(spec: ResponsesApiSpec): void {
		this.codexHttpDefault = { ...spec };
	}

	enqueueCodexHttpResponse(...specs: ResponsesApiSpec[]): void {
		this.codexHttpQueue.push(...specs);
	}

	setCodexWsDefault(rule: CodexWsRule): void {
		this.codexWsDefault = { ...rule };
	}

	enqueueCodexWsRule(...rules: CodexWsRule[]): void {
		this.codexWsQueue.push(...rules);
	}

	setGeminiDefault(spec: GeminiResponseSpec): void {
		this.geminiDefault = { ...spec };
	}

	enqueueGeminiResponse(...specs: GeminiResponseSpec[]): void {
		this.geminiQueue.push(...specs);
	}

	setOpenRouterDefault(spec: OpenRouterResponseSpec): void {
		this.openrouterDefault = { ...spec };
	}

	enqueueOpenRouterResponse(...specs: OpenRouterResponseSpec[]): void {
		this.openrouterQueue.push(...specs);
	}

	setOpenRouterModels(models: readonly string[]): void {
		this.openrouterModels = [...models];
	}

	setProvidersDevDefault(rule: ProvidersDevRule): void {
		this.providersDevDefault = rule;
	}

	setProvidersDevPathRule(urlPath: string, rule: ProvidersDevRule | null): void {
		if (rule === null) {
			this.providersDevPathRules.delete(urlPath);
		} else {
			this.providersDevPathRules.set(urlPath, rule);
		}
	}

	enqueueProvidersDevPathRule(urlPath: string, ...rules: ProvidersDevRule[]): void {
		const queue = this.providersDevPathQueues.get(urlPath) ?? [];
		queue.push(...rules);
		this.providersDevPathQueues.set(urlPath, queue);
	}

	getRequests(filter?: { host?: string; path?: string; method?: string }): RecordedHttpRequest[] {
		return this.requests.filter((r) => {
			if (filter?.host && r.host !== filter.host.toLowerCase()) return false;
			if (filter?.path && r.path !== filter.path) return false;
			if (filter?.method && r.method !== filter.method.toUpperCase()) return false;
			return true;
		});
	}

	getWsConnections(): RecordedWsConnection[] {
		return [...this.wsConnections];
	}

	getWsFrames(connectionId?: string): RecordedWsFrame[] {
		if (!connectionId) return [...this.wsFrames];
		return this.wsFrames.filter((f) => f.connectionId === connectionId);
	}

	getTlsErrors(): RecordedTlsError[] {
		return [...this.tlsErrors];
	}

	getProvidersDevHits(): Record<string, number> {
		return Object.fromEntries(this.providersDevHits.entries());
	}

	clearRecordings(): void {
		this.requests.length = 0;
		this.wsConnections.length = 0;
		this.wsFrames.length = 0;
		this.tlsErrors.length = 0;
		this.providersDevHits.clear();
	}

	reset(): void {
		this.clearRecordings();
		this.anthropicDefault = {};
		this.anthropicQueue.length = 0;
		this.vercelDefault = {};
		this.vercelQueue.length = 0;
		this.claudeRefreshDefault = {};
		this.claudeRefreshQueue.length = 0;
		this.openaiRefreshDefault = {};
		this.openaiRefreshQueue.length = 0;
		this.openaiDefault = {};
		this.openaiQueue.length = 0;
		this.codexHttpDefault = {};
		this.codexHttpQueue.length = 0;
		this.codexWsDefault = { mode: "codex", sendReadyFrame: false };
		this.codexWsQueue.length = 0;
		this.geminiDefault = {};
		this.geminiQueue.length = 0;
		this.openrouterDefault = {};
		this.openrouterQueue.length = 0;
		this.providersDevDefault = { mode: "proxy" };
		this.providersDevPathRules.clear();
		this.providersDevPathQueues.clear();
		this.customHandler = null;
	}

	private scheduleTimer(ms: number, fn: () => void): NodeJS.Timeout {
		const timer = setTimeout(() => {
			this.activeTimers.delete(timer);
			fn();
		}, ms);
		this.activeTimers.add(timer);
		return timer;
	}

	private waitMs(ms: number | undefined): Promise<void> {
		if (!ms || ms <= 0) return Promise.resolve();
		return new Promise((resolve) => {
			this.scheduleTimer(ms, resolve);
		});
	}

	private handleWsUpgrade(req: http.IncomingMessage, socket: Duplex, head: Buffer): void {
		const tlsSock = socket as tls.TLSSocket;
		const sni = typeof tlsSock.servername === "string" ? tlsSock.servername : null;
		const alpn = typeof tlsSock.alpnProtocol === "string" ? tlsSock.alpnProtocol : null;
		const tlsProto = typeof tlsSock.getProtocol === "function" ? tlsSock.getProtocol() : null;
		const headers = normalizeHeaders(req.headers);
		const rawHost = getHeaderString(headers, "host") ?? sni ?? "";
		const host = stripPort(rawHost);
		const rawUrl = req.url ?? "/";
		const urlPath = rawUrl.split("?")[0];

		this.wsSeq += 1;
		const connectionId = `ws-${this.wsSeq}`;
		const connRecord: RecordedWsConnection = {
			connectionId,
			timestamp: new Date().toISOString(),
			host,
			sni,
			alpn,
			tlsProto,
			httpVersion: req.httpVersion,
			method: req.method ?? "GET",
			url: rawUrl,
			path: urlPath,
			headers,
			closed: false,
			closeCode: null,
			closeReason: null,
		};
		this.wsConnections.push(connRecord);

		if (host !== "chatgpt.com" && host !== "api.openai.com" && host !== "localhost") {
			socket.write("HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n");
			socket.destroy();
			return;
		}

		this.wss.handleUpgrade(req, socket, head, (ws) => {
			this.activeWs.add(ws);
			const rule = this.codexWsQueue.shift() ?? { ...this.codexWsDefault };

			const sendFrame = (payload: string | Record<string, unknown>) => {
				if (ws.readyState !== ws.OPEN) return;
				const text = typeof payload === "string" ? payload : JSON.stringify(payload);
				let parsedJson: unknown = null;
				if (typeof payload === "object") {
					parsedJson = payload;
				} else {
					try {
						parsedJson = JSON.parse(text);
					} catch {
						// Plain text frame
					}
				}
				this.wsFrames.push({
					connectionId,
					timestamp: new Date().toISOString(),
					direction: "outbound",
					isBinary: false,
					text,
					parsedJson,
				});
				ws.send(text);
			};

			if (rule.sendReadyFrame) {
				sendFrame({ type: "e2e.ws.ready", connectionId, path: urlPath });
			}

			ws.on("message", (data: RawData, isBinary: boolean) => {
				const text = Buffer.isBuffer(data)
					? data.toString("utf8")
					: Array.isArray(data)
						? Buffer.concat(data).toString("utf8")
						: Buffer.from(data).toString("utf8");
				let parsedJson: unknown = null;
				if (!isBinary) {
					try {
						parsedJson = JSON.parse(text);
					} catch {
						// Non-JSON text frame
					}
				}
				this.wsFrames.push({
					connectionId,
					timestamp: new Date().toISOString(),
					direction: "inbound",
					isBinary,
					text,
					parsedJson,
				});

				if (rule.customFrames && rule.customFrames.length > 0) {
					for (const frame of rule.customFrames) sendFrame(frame);
					if (rule.dropBeforeTerminal === "clean") {
						ws.close(rule.closeCode ?? 1000, rule.closeReason ?? "closed-before-terminal");
					} else if (rule.dropBeforeTerminal === "abrupt") {
						ws.terminate();
					}
					return;
				}

				if (rule.mode === "echo") {
					sendFrame(`echo:${text}`);
					return;
				}

				const turnRule = this.codexWsQueue.length > 0 ? this.codexWsQueue.shift()! : rule;
				this.codexSeq += 1;
				const responseId = `resp_ws_${this.codexSeq}`;
				const bodyObj = parsedJson && typeof parsedJson === "object" ? (parsedJson as Record<string, unknown>) : {};
				const model = typeof bodyObj.model === "string" ? bodyObj.model : "gpt-5.3-codex";
				const replyText = turnRule.text ?? "pong";
				const inputTokens = turnRule.inputTokens ?? 20;
				const outputTokens = turnRule.outputTokens ?? 4;
				const cachedTokens = turnRule.cachedTokens ?? 0;

				sendFrame({
					type: "response.created",
					response: { id: responseId, object: "response", status: "in_progress", model, output: [] },
				});
				sendFrame({
					type: "response.output_text.delta",
					output_index: 0,
					content_index: 0,
					delta: replyText,
				});

				if (turnRule.dropBeforeTerminal === "clean") {
					ws.close(turnRule.closeCode ?? 1001, turnRule.closeReason ?? "drop-before-terminal");
					return;
				}
				if (turnRule.dropBeforeTerminal === "abrupt") {
					ws.terminate();
					return;
				}

				sendFrame({
					type: "response.completed",
					response: {
						id: responseId,
						object: "response",
						status: "completed",
						model,
						output: [
							{
								id: `item_ws_${this.codexSeq}`,
								type: "message",
								role: "assistant",
								status: "completed",
								content: [{ type: "output_text", text: replyText, annotations: [] }],
							},
						],
						usage: {
							input_tokens: inputTokens,
							input_tokens_details: { cached_tokens: cachedTokens },
							output_tokens: outputTokens,
							total_tokens: inputTokens + outputTokens,
						},
					},
				});
			});

			ws.on("close", (code, reasonBuf) => {
				this.activeWs.delete(ws);
				connRecord.closed = true;
				connRecord.closeCode = code;
				connRecord.closeReason = reasonBuf.toString("utf8");
			});

			ws.on("error", () => {
				this.activeWs.delete(ws);
			});
		});
	}

	private async handleHttpRequest(req: IncomingFakeReq, res: OutgoingFakeRes): Promise<void> {
		req.on("error", () => {
			// Ignore abrupt request stream resets.
		});
		res.on("error", () => {
			// Ignore abrupt response stream resets.
		});
		const chunks: Buffer[] = [];
		req.on("data", (chunk: Buffer | string) => {
			chunks.push(typeof chunk === "string" ? Buffer.from(chunk, "utf8") : chunk);
		});

		await new Promise<void>((resolve) => {
			req.once("end", resolve);
			req.once("close", resolve);
		});

		if (res.writableEnded || res.destroyed) return;

		const tlsSock = req.socket as tls.TLSSocket | undefined;
		const sni = typeof tlsSock?.servername === "string" ? tlsSock.servername : null;
		const alpn = typeof tlsSock?.alpnProtocol === "string" ? tlsSock.alpnProtocol : null;
		const tlsProto = typeof tlsSock?.getProtocol === "function" ? tlsSock.getProtocol() : null;
		const headers = normalizeHeaders(req.headers);
		const authority = getHeaderString(headers, ":authority") ?? getHeaderString(headers, "host") ?? sni ?? "";
		const host = stripPort(authority);
		const rawUrl = req.url ?? "/";
		const qIdx = rawUrl.indexOf("?");
		const urlPath = qIdx === -1 ? rawUrl : rawUrl.slice(0, qIdx);
		const query = qIdx === -1 ? "" : rawUrl.slice(qIdx + 1);
		const rawBody = Buffer.concat(chunks);
		const bodyEncoding = getHeaderString(headers, "content-encoding");
		const { decoded: decodedBody, error: decodeError } = decodeRequestBody(rawBody, bodyEncoding);
		const bodyText = decodedBody.toString("utf8");

		let parsedJson: unknown = null;
		if (bodyText.length > 0) {
			try {
				parsedJson = JSON.parse(bodyText);
			} catch {
				// Non-JSON payload (e.g. form-urlencoded OAuth)
			}
		}

		this.reqSeq += 1;
		const rec: RecordedHttpRequest = {
			id: this.reqSeq,
			timestamp: new Date().toISOString(),
			kind: "http",
			host,
			sni,
			alpn,
			tlsProto,
			httpVersion: req.httpVersion,
			method: (req.method ?? "GET").toUpperCase(),
			url: rawUrl,
			path: urlPath,
			query,
			headers,
			rawBody,
			bodyEncoding,
			decodedBody,
			bodyText,
			parsedJson,
			decodeError,
		};
		this.requests.push(rec);

		if (this.customHandler) {
			const handled = await this.customHandler(rec, res);
			if (handled === true || res.writableEnded || res.headersSent) return;
		}

		const bodyObj =
			parsedJson && typeof parsedJson === "object" && !Array.isArray(parsedJson)
				? (parsedJson as Record<string, unknown>)
				: {};

		if (host === "providers.dev") {
			await this.handleProvidersDev(rec, res);
			return;
		}

		if (host === "pi.dev") {
			res.writeHead(this.piDevStatus, { "content-type": "application/json; charset=utf-8" });
			res.end(JSON.stringify({ error: "blocked_in_e2e", host, path: urlPath }));
			return;
		}

		if (host === "api.anthropic.com") {
			if (rec.method === "POST" && urlPath === "/v1/messages") {
				this.anthropicSeq += 1;
				const spec = this.anthropicQueue.shift() ?? this.anthropicDefault;
				await this.waitMs(spec.delayMs);
				if (res.destroyed || this.closed) return;
				writeAnthropicResponse(res, bodyObj, spec, this.anthropicSeq);
				return;
			}
			if (rec.method === "POST" && urlPath === "/v1/messages/count_tokens") {
				res.writeHead(200, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify({ input_tokens: 100 }));
				return;
			}
		}

		if (host === "platform.claude.com" && rec.method === "POST" && urlPath === "/v1/oauth/token") {
			this.oauthSeq += 1;
			const spec = this.claudeRefreshQueue.shift() ?? this.claudeRefreshDefault;
			const status = spec.status ?? 200;
			res.writeHead(status, { "content-type": "application/json; charset=utf-8" });
			if (status !== 200) {
				res.end(
					JSON.stringify(spec.errorBody ?? { error: "invalid_grant", error_description: "synthetic refresh error" }),
				);
				return;
			}
			res.end(
				JSON.stringify({
					access_token: spec.accessToken ?? makeSynthToken(["sk", "ant", "oat01"], this.oauthSeq),
					refresh_token:
						spec.refreshToken ??
						(typeof bodyObj.refresh_token === "string" && bodyObj.refresh_token
							? bodyObj.refresh_token
							: makeSynthToken(["sk", "ant", "ort01"], this.oauthSeq)),
					token_type: "Bearer",
					expires_in: spec.expiresIn ?? 3600,
					organization: {
						uuid: spec.organizationUuid ?? "00000000-0000-4000-8000-000000000002",
						name: spec.organizationName ?? "Synthetic Org",
						organization_type: spec.organizationType ?? "claude_max",
						rate_limit_tier: spec.rateLimitTier ?? "default_claude_max_5x",
					},
					account: {
						uuid: spec.accountUuid ?? "00000000-0000-4000-8000-000000000001",
						email_address: spec.accountEmail ?? makeSynthEmail(`claude-refreshed-${this.oauthSeq}`),
					},
				}),
			);
			return;
		}

		if (
			host === "chatgpt.com" &&
			rec.method === "POST" &&
			(urlPath === "/backend-api/codex/responses" || urlPath === "/responses")
		) {
			this.codexSeq += 1;
			const spec = this.codexHttpQueue.shift() ?? this.codexHttpDefault;
			await this.waitMs(spec.delayMs);
			if (res.destroyed || this.closed) return;
			writeResponsesApiSse(res, bodyObj, spec, this.codexSeq, "gpt-5.3-codex");
			return;
		}

		if (
			host === "auth.openai.com" &&
			rec.method === "POST" &&
			(urlPath === "/oauth/token" || urlPath === "/api/accounts/oauth/token")
		) {
			this.oauthSeq += 1;
			const spec = this.openaiRefreshQueue.shift() ?? this.openaiRefreshDefault;
			const status = spec.status ?? 200;
			res.writeHead(status, { "content-type": "application/json; charset=utf-8" });
			if (status !== 200) {
				res.end(JSON.stringify(spec.errorBody ?? { error: "invalid_grant" }));
				return;
			}
			res.end(
				JSON.stringify({
					access_token: spec.accessToken ?? makeSynthToken(["oa", "codex", "at"], this.oauthSeq),
					refresh_token: spec.refreshToken ?? makeSynthToken(["oa", "codex", "rt"], this.oauthSeq),
					id_token: spec.idToken ?? "",
					token_type: "Bearer",
					expires_in: spec.expiresIn ?? 3600,
				}),
			);
			return;
		}

		if (host === "api.openai.com") {
			if (rec.method === "POST" && urlPath === "/v1/responses") {
				this.openaiSeq += 1;
				const spec = this.openaiQueue.shift() ?? this.openaiDefault;
				await this.waitMs(spec.delayMs);
				if (res.destroyed || this.closed) return;
				writeResponsesApiSse(res, bodyObj, spec, this.openaiSeq, "gpt-5.2");
				return;
			}
			if (rec.method === "POST" && urlPath === "/v1/chat/completions") {
				this.openaiSeq += 1;
				const spec = this.openaiQueue.shift() ?? this.openaiDefault;
				this.writeChatCompletions(
					res,
					bodyObj,
					{
						status: spec.status,
						errorBody: spec.errorBody,
						model: spec.model ?? "gpt-5.2",
						text: spec.text,
						promptTokens: spec.inputTokens,
						completionTokens: spec.outputTokens,
						cachedTokens: spec.cachedTokens,
					},
					`chatcmpl_oa_${this.openaiSeq}`,
				);
				return;
			}
		}

		if (host === "generativelanguage.googleapis.com" && rec.method === "POST") {
			const spec = this.geminiQueue.shift() ?? this.geminiDefault;
			const status = spec.status ?? 200;
			if (status !== 200) {
				res.writeHead(status, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify(spec.errorBody ?? { error: { code: status, message: "synthetic gemini error" } }));
				return;
			}
			const payload = {
				candidates: [
					{
						content: { role: "model", parts: [{ text: spec.text ?? "pong" }] },
						finishReason: "STOP",
						index: 0,
					},
				],
				usageMetadata: {
					promptTokenCount: spec.promptTokenCount ?? 16,
					candidatesTokenCount: spec.candidatesTokenCount ?? 4,
					cachedContentTokenCount: spec.cachedContentTokenCount ?? 0,
					totalTokenCount: (spec.promptTokenCount ?? 16) + (spec.candidatesTokenCount ?? 4),
				},
			};
			if (urlPath.includes("streamGenerateContent")) {
				res.writeHead(200, {
					"content-type": "text/event-stream; charset=utf-8",
					"cache-control": "no-cache",
				});
				res.end(`data: ${JSON.stringify(payload)}\n\n`);
				return;
			}
			res.writeHead(200, { "content-type": "application/json; charset=utf-8" });
			res.end(JSON.stringify(payload));
			return;
		}

		if (host === "openrouter.ai") {
			if (rec.method === "GET" && urlPath === "/api/v1/models") {
				res.writeHead(200, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify({ data: this.openrouterModels.map((id) => ({ id, name: id })) }));
				return;
			}
			if (rec.method === "POST" && urlPath === "/api/v1/chat/completions") {
				this.openrouterSeq += 1;
				const spec = this.openrouterQueue.shift() ?? this.openrouterDefault;
				this.writeChatCompletions(res, bodyObj, spec, `chatcmpl_or_${this.openrouterSeq}`);
				return;
			}
			if (rec.method === "POST" && urlPath === "/api/v1/messages") {
				this.openrouterSeq += 1;
				const spec = this.openrouterQueue.shift() ?? this.openrouterDefault;
				writeAnthropicResponse(
					res,
					bodyObj,
					{
						status: spec.status,
						model: spec.model,
						text: spec.text,
						inputTokens: spec.promptTokens,
						outputTokens: spec.completionTokens,
						cacheReadInputTokens: spec.cachedTokens,
					},
					this.openrouterSeq,
				);
				return;
			}
		}

		if (host === "ai-gateway.vercel.sh" && rec.method === "POST" && urlPath === "/v1/messages") {
			this.vercelSeq += 1;
			const spec = this.vercelQueue.shift() ?? this.vercelDefault;
			await this.waitMs(spec.delayMs);
			if (res.destroyed || this.closed) return;
			writeAnthropicResponse(res, bodyObj, spec, this.vercelSeq);
			return;
		}

		res.writeHead(404, { "content-type": "application/json; charset=utf-8" });
		res.end(JSON.stringify({ error: "not_found", host, method: rec.method, url: rec.url }));
	}

	private writeChatCompletions(
		res: OutgoingFakeRes,
		bodyObj: Record<string, unknown>,
		spec: OpenRouterResponseSpec,
		id: string,
	): void {
		const status = spec.status ?? 200;
		if (status !== 200) {
			res.writeHead(status, { "content-type": "application/json; charset=utf-8" });
			res.end(JSON.stringify(spec.errorBody ?? { error: { message: `Synthetic error ${status}` } }));
			return;
		}
		const model = spec.model ?? (typeof bodyObj.model === "string" ? bodyObj.model : "anthropic/claude-sonnet-4-6");
		const text = spec.text ?? "pong";
		const promptTokens = spec.promptTokens ?? 16;
		const completionTokens = spec.completionTokens ?? 4;
		const usage = {
			prompt_tokens: promptTokens,
			completion_tokens: completionTokens,
			total_tokens: promptTokens + completionTokens,
			prompt_tokens_details: { cached_tokens: spec.cachedTokens ?? 0 },
		};
		if (bodyObj.stream === false) {
			res.writeHead(200, { "content-type": "application/json; charset=utf-8" });
			res.end(
				JSON.stringify({
					id,
					object: "chat.completion",
					model,
					choices: [{ index: 0, message: { role: "assistant", content: text }, finish_reason: "stop" }],
					usage,
				}),
			);
			return;
		}
		res.writeHead(200, {
			"content-type": "text/event-stream; charset=utf-8",
			"cache-control": "no-cache",
		});
		res.write(
			`data: ${JSON.stringify({
				id,
				object: "chat.completion.chunk",
				model,
				choices: [{ index: 0, delta: { role: "assistant", content: text }, finish_reason: null }],
			})}\n\n`,
		);
		res.write(
			`data: ${JSON.stringify({
				id,
				object: "chat.completion.chunk",
				model,
				choices: [{ index: 0, delta: {}, finish_reason: "stop" }],
				usage,
			})}\n\n`,
		);
		res.end("data: [DONE]\n\n");
	}

	private nextProvidersDevRule(urlPath: string): ProvidersDevRule {
		const queue = this.providersDevPathQueues.get(urlPath);
		if (queue && queue.length > 0) {
			const next = queue.shift()!;
			if (queue.length === 0) this.providersDevPathQueues.delete(urlPath);
			return next;
		}
		return this.providersDevPathRules.get(urlPath) ?? this.providersDevDefault;
	}

	private async handleProvidersDev(rec: RecordedHttpRequest, res: OutgoingFakeRes): Promise<void> {
		this.providersDevHits.set(rec.path, (this.providersDevHits.get(rec.path) ?? 0) + 1);
		const rule = this.nextProvidersDevRule(rec.path);
		const isHttp2 = rec.httpVersion.startsWith("2");

		if (rule.mode === "hang") {
			if (rule.delayMs !== undefined) {
				await this.waitMs(rule.delayMs);
				if (res.destroyed || this.closed) return;
				res.writeHead(504, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify({ error: "gateway_timeout" }));
			}
			// Without delayMs, intentionally leave open until client aborts or fake stops.
			return;
		}

		if (rule.mode === "status") {
			res.writeHead(rule.status, {
				"content-type": "application/json; charset=utf-8",
				...(rule.headers ?? {}),
			});
			const payload =
				rule.body === undefined
					? JSON.stringify({ error: "injected_status", status: rule.status, path: rec.path })
					: typeof rule.body === "string"
						? rule.body
						: JSON.stringify(rule.body);
			res.end(payload);
			return;
		}

		if (rule.mode === "304") {
			const headers: Record<string, string> = {
				"cache-control": "public, max-age=0, must-revalidate",
			};
			const etag = rule.etag ?? getHeaderString(rec.headers, "if-none-match");
			if (etag) headers.etag = etag;
			res.writeHead(304, headers);
			res.end();
			return;
		}

		let status: number;
		let outHeaders: Record<string, string | string[]>;
		let body: Buffer;

		if (this.siteOrigin) {
			try {
				const forwardHeaders =
					rule.mode === "skew"
						? { ...rec.headers, "if-none-match": undefined, "if-modified-since": undefined }
						: rec.headers;
				const upstream = await proxyHttpRequest(this.siteOrigin, rec.method, rec.url, forwardHeaders);
				status = upstream.status;
				outHeaders = sanitizeHeadersForResponse(upstream.headers, isHttp2);
				body = upstream.body;
			} catch (err) {
				res.writeHead(502, { "content-type": "application/json; charset=utf-8" });
				res.end(
					JSON.stringify({
						error: "site_proxy_error",
						message: err instanceof Error ? err.message : String(err),
					}),
				);
				return;
			}
		} else {
			const payload = this.inlineFixture.getPayload(rec.path);
			const etag = this.inlineFixture.getEtag(rec.path);
			if (payload === null || etag === null) {
				res.writeHead(404, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify({ error: "not_found", path: rec.path }));
				return;
			}
			const inm = getHeaderString(rec.headers, "if-none-match");
			outHeaders = {
				"content-type": "application/json; charset=utf-8",
				"cache-control": "public, max-age=0, must-revalidate",
				etag,
			};
			if (rule.mode === "proxy" && inm && inm.replace(/^W\//, "").trim() === etag) {
				res.writeHead(304, outHeaders);
				res.end();
				return;
			}
			status = 200;
			body = Buffer.from(payload, "utf8");
		}

		if (rule.mode === "skew" && status === 200) {
			body = rewriteDatasetVersion(body, rule.datasetVersion, rule.generatedAt);
			outHeaders["content-length"] = String(body.length);
			outHeaders.etag = `"skew-${rule.datasetVersion}-${rec.id}"`;
		}

		if (status === 304 || status === 204) {
			delete outHeaders["content-length"];
			res.writeHead(status, outHeaders);
			res.end();
			return;
		}

		if (rec.method === "HEAD") {
			res.writeHead(status, outHeaders);
			res.end();
			return;
		}

		res.writeHead(status, outHeaders);
		res.end(body);
	}
}

export async function startTlsFake(opts: TlsFakeOptions = {}): Promise<TlsVendorFake> {
	const fake = new TlsVendorFake(opts);
	await fake.start();
	return fake;
}
