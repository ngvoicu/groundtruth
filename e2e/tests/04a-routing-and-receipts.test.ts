import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { test } from "node:test";
import type { ToolDefinition } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { WebSocketServer } from "ws";
import {
	buildDefaultClaudePool,
	makeSyntheticClaudeAccessToken,
	makeSyntheticClaudeRefreshToken,
	makeSyntheticHex64,
	makeSyntheticUuid,
	parseSseStream,
	startProvimuxProcess,
} from "../src/fixtures/provimux-proc.ts";
import { startSiteProcess } from "../src/fixtures/site-proc.ts";
import { startTlsFake } from "../src/fixtures/tls-fake.ts";
import { loadExtensionModule, resolveKeeperModule } from "../src/harness/pack.ts";
import {
	bootPiSession,
	createBridgeObserver,
	resolveArtifacts,
	unpackAndLoadExtensions,
	waitUntil,
	writePiSettings,
	writeProvimuxConfig,
} from "../src/harness/pi-session.ts";
import {
	allocatePort,
	assertInsideContainer,
	createSandbox,
	getPdevSource,
	releasePort,
} from "../src/harness/sandbox.ts";

const UPSTREAM_CLAUDE_MODEL = "claude-sonnet-5-5";
const SINGLE_ALIAS = "claude-sonnet-4-6";
const MARKER_RE = /^[as]\.[a-z2-7]{20}$/;

async function startFaultProxy(
	targetPort: number,
	modeRef: { mode: "pass" | "strip-req-id" | "eof-after-answered" },
): Promise<{ port: number; baseUrl: string; stop(): Promise<void> }> {
	const port = await allocatePort();
	const server = http.createServer((req, res) => {
		const reqChunks: Buffer[] = [];
		req.on("data", (c: Buffer) => reqChunks.push(c));
		req.on("end", () => {
			const body = Buffer.concat(reqChunks);
			const upstreamReq = http.request(
				{
					host: "127.0.0.1",
					port: targetPort,
					method: req.method,
					path: req.url,
					headers: { ...req.headers, host: `127.0.0.1:${targetPort}` },
				},
				(upRes) => {
					const outHeaders: http.OutgoingHttpHeaders = { ...upRes.headers };
					const isMessagesPost = req.method === "POST" && (req.url ?? "").startsWith("/v1/messages");
					if (isMessagesPost && modeRef.mode === "strip-req-id") {
						for (const key of Object.keys(outHeaders)) {
							if (key.toLowerCase() === "x-provimux-request-id") delete outHeaders[key];
						}
					}
					if (isMessagesPost && modeRef.mode === "eof-after-answered") {
						delete outHeaders["content-length"];
						res.writeHead(upRes.statusCode ?? 200, outHeaders);
						let acc = "";
						upRes.on("data", (chunk: Buffer) => {
							const text = chunk.toString("utf8");
							acc += text;
							const stopIdx = acc.indexOf("event: message_stop");
							if (stopIdx !== -1) {
								const beforeStop = acc.slice(0, stopIdx);
								if (beforeStop.length > 0) res.write(beforeStop);
								// Destroy right after provimux.answered_attempt and BEFORE message_stop!
								setImmediate(() => {
									res.socket?.destroy();
									upRes.destroy();
								});
								return;
							}
						});
						upRes.on("end", () => {
							if (!res.destroyed) {
								res.write(acc);
								res.socket?.destroy();
							}
						});
						return;
					}
					res.writeHead(upRes.statusCode ?? 200, outHeaders);
					upRes.pipe(res);
				},
			);
			upstreamReq.on("error", () => {
				if (!res.headersSent) res.writeHead(502);
				res.end();
			});
			if (body.length > 0) upstreamReq.write(body);
			upstreamReq.end();
		});
	});
	await new Promise<void>((resolve, reject) => {
		server.once("error", reject);
		server.listen(port, "127.0.0.1", () => resolve());
	});
	return {
		port,
		baseUrl: `http://127.0.0.1:${port}`,
		async stop() {
			server.closeAllConnections?.();
			await new Promise<void>((resolve) => server.close(() => resolve()));
			releasePort(port);
		},
	};
}

test("[PSE-08] 1. real provimux routing: non-null entry, SSE & JSON receipt stripping, billing transition, Bolt Savings v2, tool call (2 reqs/2 receipts), spoof stripping, restart marker stability", async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");

	const sandbox = createSandbox("pi-e2e-route-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const clientKey = ["pmx", "e2e", "route", "key01"].join("-");
		const pool = buildDefaultClaudePool({
			upstreamModel: UPSTREAM_CLAUDE_MODEL,
			singleAlias: SINGLE_ALIAS,
		});
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [clientKey],
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const { mod: p3Mod } = await loadExtensionModule<any>(
			path.join(ext.gateway.dir, "extensions", "protocol3-transport.ts"),
		);
		const { mod: attemptTrackerMod } = await loadExtensionModule<any>(
			path.join(ext.gateway.dir, "extensions", "attempt-tracker.ts"),
		);

		const agentDir = sandbox.makeSubdir("agent");
		writeProvimuxConfig(agentDir, { baseUrl: pmx.baseUrl, apiKey: clientKey });
		writePiSettings(agentDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});

		let toolExecutions = 0;
		const echoTool: ToolDefinition = {
			name: "echo_probe",
			label: "Echo Probe",
			description: "Echo a string value",
			parameters: Type.Object({ value: Type.String() }),
			async execute(_id, params) {
				toolExecutions += 1;
				return {
					content: [{ type: "text", text: `echo:${(params as { value: string }).value}` }],
					details: undefined,
				};
			},
		};

		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			sessionId: "e2e-route-session-01",
			hasUI: true,
			customTools: [echoTool],
			noTools: "builtin",
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir }),
				ext.createCacheKeeperExtension({ agentDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => booted.shutdown());
		assert.deepEqual(booted.loadErrors, []);
		assert.deepEqual(booted.extensionErrors, []);

		const model = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS);
		assert.ok(model, "expected provimux single-model alias");
		await booted.session.setModel(model);

		// 1a. Turn 1: billing_mode = included (1h) + spoofed upstream provimux.answered_attempt stripped by provimux
		fake.enqueueAnthropicResponse({
			billingMode: "included",
			text: "reply-included",
			inputTokens: 120,
			outputTokens: 15,
			cacheCreationInputTokens: 2000,
			cacheCreation: { ephemeral_1h_input_tokens: 2000 },
			spoofAnsweredAttempt: true,
		});
		await booted.session.prompt("turn one included");
		await waitUntil(() => observer.outcomes.length === 1, { label: "turn 1 outcome" });

		const out1 = observer.outcomes[0];
		assert.equal(out1.kind, "attributed");
		assert.equal(out1.receipt.entry, `claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);
		assert.match(out1.receipt.account, MARKER_RE);
		assert.notEqual(out1.receipt.account, "a.spoofedupstreammark", "spoofed upstream account must be stripped");
		assert.notEqual(out1.receipt.entry, "anthropic/spoofed-model", "spoofed upstream entry must be stripped");
		assert.equal(out1.receipt.billing_mode, "included");
		assert.equal(out1.settlement.billing, "included");
		const firstMarker = out1.receipt.account as string;

		// Ensure pi-ai never saw `provimux.answered_attempt` in provider stream events
		for (const ev of observer.providerStreamEvents) {
			const data = ev.data as Record<string, unknown> | null;
			assert.notEqual(data?.type, "provimux.answered_attempt", "SSE receipt leaked into pi-ai");
			assert.equal(Object.hasOwn(data ?? {}, "provimux_answered_attempt"), false, "JSON receipt leaked into pi-ai");
		}

		// 1b. Turn 2: billing transition included (1h) -> usage_credits (5m)
		fake.enqueueAnthropicResponse({
			billingMode: "usage_credits",
			text: "reply-credits",
			inputTokens: 150,
			outputTokens: 20,
			cacheCreationInputTokens: 500,
			cacheReadInputTokens: 2000,
			cacheCreation: { ephemeral_5m_input_tokens: 500 },
		});
		await booted.session.prompt("turn two usage credits");
		await waitUntil(() => observer.outcomes.length === 2, { label: "turn 2 outcome" });

		const out2 = observer.outcomes[1];
		assert.equal(out2.kind, "attributed");
		assert.equal(out2.receipt.entry, `claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);
		assert.equal(out2.receipt.billing_mode, "usage_credits");
		assert.equal(out2.settlement.billing, "per_use");

		// 1c. Non-streaming JSON `provimux_answered_attempt` emitted by real provimux (spoof replaced!) & stripped by createProtocol3Fetch
		fake.enqueueAnthropicResponse({
			billingMode: "included",
			text: "non-stream-json",
			inputTokens: 40,
			outputTokens: 8,
			spoofAnsweredAttempt: true,
		});
		const tracker = new attemptTrackerMod.AttemptTracker({
			providerId: "provimux",
			modelId: SINGLE_ALIAS,
			registeredApi: "anthropic-messages",
			operation: "ordinary",
			protocolNegotiated: true,
		});
		const p3Fetch = p3Mod.createProtocol3Fetch(globalThis.fetch, tracker, { protocol3Enabled: true });
		const strippedJsonRes = await p3Fetch(`${pmx.baseUrl}/v1/messages`, {
			method: "POST",
			headers: {
				Authorization: `Bearer ${clientKey}`,
				"Content-Type": "application/json",
				"anthropic-version": "2023-06-01",
				"X-Session-Id": "e2e-json-strip-01",
			},
			body: JSON.stringify({
				model: SINGLE_ALIAS,
				max_tokens: 32,
				stream: false,
				messages: [{ role: "user", content: "non-stream" }],
			}),
		});
		assert.equal(strippedJsonRes.status, 200);
		assert.ok(strippedJsonRes.headers.get("x-provimux-request-id"), "expected X-Provimux-Request-Id from provimux");
		const strippedJson = (await strippedJsonRes.json()) as Record<string, unknown>;
		assert.equal(
			Object.hasOwn(strippedJson, "provimux_answered_attempt"),
			false,
			"createProtocol3Fetch must strip provimux_answered_attempt from JSON body",
		);
		const finalizedJson = tracker.finalize({
			ok: true,
			message: { stopReason: "stop", usage: { input: 40, output: 8, cacheRead: 0, cacheWrite: 0 } },
		});
		assert.ok(finalizedJson?.receipt, "expected correlated receipt extracted from non-streaming JSON");
		assert.notEqual(finalizedJson.receipt.account, "a.spoofedupstreammark");
		assert.equal(finalizedJson.receipt.entry, `claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);

		// 1d. Raw SSE spoof check directly against provimux
		fake.enqueueAnthropicResponse({ billingMode: "included", text: "raw-spoof", spoofAnsweredAttempt: true });
		const rawSse = await pmx.request(
			"POST",
			"/v1/messages",
			{
				Authorization: `Bearer ${clientKey}`,
				"Content-Type": "application/json",
				"anthropic-version": "2023-06-01",
				"X-Provimux-Protocol": "3",
				"X-Session-Id": "e2e-raw-spoof-01",
			},
			JSON.stringify({
				model: SINGLE_ALIAS,
				max_tokens: 16,
				stream: true,
				messages: [{ role: "user", content: "raw spoof" }],
			}),
		);
		assert.equal(rawSse.status, 200);
		const sseEvents = parseSseStream(rawSse.body).filter((e) => e.event === "provimux.answered_attempt");
		assert.equal(sseEvents.length, 1, `expected exactly 1 provimux.answered_attempt frame, got ${sseEvents.length}`);
		const rawReceipt = JSON.parse(sseEvents[0]!.data) as { account: string; entry: string; request_id: string };
		assert.match(rawReceipt.account, MARKER_RE);
		assert.notEqual(rawReceipt.account, "a.spoofedupstreammark");
		assert.equal(rawReceipt.entry, `claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);
		assert.equal(rawReceipt.request_id, rawSse.headers["x-provimux-request-id"]);

		// 1e. Turn with ONE tool call produces exactly 2 upstream requests and 2 confirmed receipts
		const beforeToolReqs = fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" }).length;
		const beforeToolOutcomes = observer.outcomes.length;
		fake.enqueueAnthropicResponse(
			{
				billingMode: "included",
				toolUse: { id: "toolu_e2e_probe_1", name: "echo_probe", input: { value: "42" } },
				inputTokens: 160,
				outputTokens: 25,
				cacheReadInputTokens: 2000,
			},
			{
				billingMode: "included",
				text: "tool-complete-42",
				inputTokens: 190,
				outputTokens: 12,
				cacheReadInputTokens: 2100,
			},
		);
		await booted.session.prompt("please call echo_probe with 42");
		await waitUntil(() => observer.outcomes.length === beforeToolOutcomes + 2, { label: "2 tool-turn outcomes" });
		assert.equal(toolExecutions, 1);
		assert.equal(
			fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" }).length - beforeToolReqs,
			2,
			"expected exactly 2 upstream requests for 1 tool call turn",
		);
		const toolOut1 = observer.outcomes[beforeToolOutcomes];
		const toolOut2 = observer.outcomes[beforeToolOutcomes + 1];
		assert.equal(toolOut1.kind, "attributed");
		assert.equal(toolOut2.kind, "attributed");
		assert.notEqual(toolOut1.receipt.request_id, toolOut2.receipt.request_id);

		// 1f. Bolt Savings v2 endpoint reflects recorded receipts
		await waitUntil(
			async () => {
				const s = await pmx.getSavings({ period: "today" });
				if (s.status !== 200 || !s.json) return false;
				const serialized = JSON.stringify(s.json);
				return serialized.includes(UPSTREAM_CLAUDE_MODEL) || (s.json?.totals?.requests ?? s.json?.requests ?? 0) >= 1;
			},
			{ timeoutMs: 6000, label: "Bolt savings v2 receipts persisted" },
		);
		const savings = await pmx.getSavings({ period: "today" });
		assert.equal(savings.status, 200);
		assert.ok(savings.json && typeof savings.json === "object");

		// 1g. Provimux restart with the exact same Bolt kv.db preserves account markers
		await pmx.restart();
		await pmx.waitForReadingsState("held");
		fake.setAnthropicDefault({ billingMode: "included", text: "after-restart" });
		const markersAfter = new Set<string>();
		for (let i = 0; i < 6; i++) {
			const r = await pmx.request(
				"POST",
				"/v1/messages",
				{
					Authorization: `Bearer ${clientKey}`,
					"Content-Type": "application/json",
					"anthropic-version": "2023-06-01",
					"X-Provimux-Protocol": "3",
					"X-Session-Id": `e2e-marker-check-${i}`,
				},
				JSON.stringify({
					model: SINGLE_ALIAS,
					max_tokens: 16,
					stream: true,
					messages: [{ role: "user", content: "ping" }],
				}),
			);
			assert.equal(r.status, 200);
			const ev = parseSseStream(r.body).find((e) => e.event === "provimux.answered_attempt");
			assert.ok(ev);
			markersAfter.add((JSON.parse(ev.data) as { account: string }).account);
			if (markersAfter.has(firstMarker)) break;
		}
		assert.ok(
			markersAfter.has(firstMarker),
			`expected marker ${firstMarker} stable across restart; saw [${[...markersAfter].join(", ")}]`,
		);
		assert.deepEqual(fake.getTlsErrors(), []);
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-08] 2. expired Claude OAuth login refreshes via fake platform.claude.com /v1/oauth/token", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-oauth-refresh-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const oldAccess = makeSyntheticClaudeAccessToken("stale-a");
		const refreshToken = makeSyntheticClaudeRefreshToken("stale-a");
		const newAccess = makeSyntheticClaudeAccessToken("fresh-a");
		const acctUuid = makeSyntheticUuid(501);
		const orgUuid = makeSyntheticUuid(601);

		fake.setClaudeRefreshDefault({
			accessToken: newAccess,
			refreshToken,
			expiresIn: 7200,
			accountUuid: acctUuid,
			organizationUuid: orgUuid,
			accountEmail: ["claude-refresh", "synth.invalid"].join("@"),
		});
		fake.setAnthropicDefault({ billingMode: "included", text: "refreshed-ok" });

		const pastExpired = new Date(Date.now() - 15 * 60_000).toISOString();
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			claudeOAuthAccounts: [
				{
					id: "stale-a",
					priority: 10,
					accountUuid: acctUuid,
					organizationUuid: orgUuid,
					email: ["claude-refresh", "synth.invalid"].join("@"),
					accessToken: oldAccess,
					refreshToken,
					expired: pastExpired,
					deviceIds: [makeSyntheticHex64("claude-stale-a")],
					modelAliases: [{ name: UPSTREAM_CLAUDE_MODEL, alias: SINGLE_ALIAS }],
				},
			],
			oauthModelAliases: {
				claude: [{ name: UPSTREAM_CLAUDE_MODEL, alias: SINGLE_ALIAS }],
			},
			expectedModels: [SINGLE_ALIAS],
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());

		// Trigger a request; provimux refreshes expired token via platform.claude.com before (or on) upstream call
		const res = await pmx.request(
			"POST",
			"/v1/messages",
			{
				Authorization: `Bearer ${pmx.clientApiKeys[0]}`,
				"Content-Type": "application/json",
				"anthropic-version": "2023-06-01",
				"X-Provimux-Protocol": "3",
				"X-Session-Id": "e2e-refresh-01",
			},
			JSON.stringify({
				model: SINGLE_ALIAS,
				max_tokens: 16,
				stream: true,
				messages: [{ role: "user", content: "trigger oauth refresh" }],
			}),
		);
		assert.equal(res.status, 200, `expected 200 after OAuth refresh, got ${res.status}: ${res.body}`);

		await waitUntil(
			() => fake.getRequests({ host: "platform.claude.com", path: "/v1/oauth/token", method: "POST" }).length >= 1,
			{ timeoutMs: 8000, label: "platform.claude.com OAuth refresh POST" },
		);
		const refreshReqs = fake.getRequests({ host: "platform.claude.com", path: "/v1/oauth/token", method: "POST" });
		assert.ok(refreshReqs[0]!.bodyText.includes(refreshToken), "refresh request must carry account refresh_token");

		const anthReqs = fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" });
		assert.ok(
			anthReqs.some((r) => r.headers.authorization === `Bearer ${newAccess}`),
			"expected upstream Anthropic POST to use refreshed access token",
		);
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-08] 3. missing correlation (HTTP & WS), SSE EOF after provimux.answered_attempt before message_stop, Codex WS drop before terminal frame, and unattributed_ordinary clears prior attribution without advancing cache clock", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-failclosed-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const clientKey = ["pmx", "e2e", "fc", "key01"].join("-");
		const pool = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [clientKey],
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());

		const modeRef: { mode: "pass" | "strip-req-id" | "eof-after-answered" } = { mode: "pass" };
		const proxy = await startFaultProxy(pmx.port, modeRef);
		sandbox.onCleanup(() => proxy.stop());

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent");
		writeProvimuxConfig(agentDir, { baseUrl: proxy.baseUrl, apiKey: clientKey });
		writePiSettings(agentDir, {
			cacheWarming: "off",
			retry: { enabled: false },
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 60 },
		});

		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			sessionId: "e2e-fc-session-01",
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir }),
				ext.createCacheKeeperExtension({ agentDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => booted.shutdown());

		const model = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
		await booted.session.setModel(model);

		// Also inspect Keeper's RouteReader + PeriodClock directly to prove unattributed_ordinary clears prior attribution without advancing clock
		const { mod: routeReaderMod } = await loadExtensionModule<any>(
			resolveKeeperModule(ext.keeper.dir, "route-reader.ts"),
		);
		const { mod: cacheClockMod } = await loadExtensionModule<any>(
			resolveKeeperModule(ext.keeper.dir, "cache-clock.ts"),
		);

		// 3a. Normal attributed turn establishes proven answer + attribution
		fake.enqueueAnthropicResponse({
			billingMode: "included",
			text: "attributed-turn",
			inputTokens: 100,
			outputTokens: 10,
			cacheCreationInputTokens: 3000,
			cacheCreation: { ephemeral_1h_input_tokens: 3000 },
		});
		await booted.session.prompt("turn 1 attributed");
		await waitUntil(() => observer.outcomes.length === 1, { label: "attributed outcome" });
		assert.equal(observer.outcomes[0].kind, "attributed");
		const branchAfterTurn1 = [...booted.session.sessionManager.getBranch()];
		const keeperStatusAfterAttr = booted.statuses.get("cache-keeper") ?? "";
		assert.doesNotMatch(
			keeperStatusAfterAttr,
			/the route is unknown/,
			`expected attributed turn 1 status to have known route, got: "${keeperStatusAfterAttr}"`,
		);
		await new Promise((r) => setTimeout(r, 15));

		// 3b. Missing X-Provimux-Request-Id fails closed -> unattributed_ordinary (reason: "uncorrelated")
		modeRef.mode = "strip-req-id";
		fake.enqueueAnthropicResponse({
			billingMode: "included",
			text: "missing-corr-turn",
			inputTokens: 100,
			outputTokens: 10,
			cacheReadInputTokens: 3000,
		});
		await booted.session.prompt("turn 2 missing correlation");
		await waitUntil(() => observer.outcomes.length === 2, { label: "unattributed_ordinary outcome" });
		const unattr = observer.outcomes[1];
		assert.equal(unattr.kind, "unattributed_ordinary");
		assert.equal(unattr.operation, "ordinary");
		assert.equal(unattr.reason, "uncorrelated");

		// Confirm Keeper cleared prior attribution and declined idle ownership on unattributed_ordinary
		// (while pi-provimux's own warm-guard still blocks Pi's built-in warmer on the unattributed route).
		const keeperStatusAfterUnattr = booted.statuses.get("cache-keeper") ?? "";
		assert.match(
			keeperStatusAfterUnattr,
			/the route is unknown/,
			`expected Keeper status to show unknown route after unattributed_ordinary, got: "${keeperStatusAfterUnattr}"`,
		);
		assert.match(
			keeperStatusAfterUnattr,
			/billing not established/,
			`expected Keeper status to clear billing attribution after unattributed_ordinary, got: "${keeperStatusAfterUnattr}"`,
		);

		// Confirm via RouteReader + PeriodClock state transition using the two real bridge outcomes
		const modelKey = `provimux/${SINGLE_ALIAS}`;
		const rrState: {
			config: { modelData: boolean };
			modelDataOn: () => boolean;
			profile: { start: { at: string } };
			effectiveRetention: () => string;
			answerRequest?: {
				transcript: unknown[];
				payload: Record<string, unknown>;
				model: typeof model;
				at: number;
				answeredAt: number;
				tier: "long";
				sentSeq: number;
				answeredSeq: number;
			};
			period?: { taken: boolean; fixed: { model: string }; clock: any };
		} = {
			config: { modelData: true },
			modelDataOn: () => true,
			profile: { start: { at: new Date().toISOString() } },
			effectiveRetention: () => "long",
			answerRequest: undefined,
		};
		const rrBridge = {
			providerId: () => "provimux",
			isConnected: () => true,
			isRebindPending: () => false,
			getModelRoute: (id: string) => observer.getBridge().getModelRoute(id),
			getAllModelRoutes: () => observer.getBridge().getAllModelRoutes(),
			gatewayReadings: () => observer.getBridge().getReadingsCatalog(),
		};
		const rr = new routeReaderMod.RouteReader(rrState, rrBridge);
		rr.answers.applyConfirmedOutcome(observer.outcomes[0]);
		const provenAfter1 = rr.answers.provenAnswerOf(model);
		assert.ok(provenAfter1?.account, "expected proven answer set after attributed turn");
		const reportAfter1 = rr.answers.reports.get(modelKey);
		assert.ok(reportAfter1, "expected RouteReader report after attributed turn");

		const servedAfter1 = rr.servedModel(model);
		const factsAfter1 = cacheClockMod.startFacts(servedAfter1, branchAfterTurn1, "long");
		assert.equal(typeof factsAfter1.answeredAt, "number", "expected numeric turn 1 answeredAt from session branch");
		assert.ok(
			typeof factsAfter1.lifetime?.ms === "number" && factsAfter1.lifetime.ms > 0,
			`expected positive turn 1 cache lifetime from readings/branch, got ${JSON.stringify(factsAfter1.lifetime)}`,
		);
		const originalAnswerAt: number = factsAfter1.answeredAt;
		const lifetimeMs: number = factsAfter1.lifetime.ms;
		const unattrCompletedMs = Date.parse(unattr.completedAt);
		assert.ok(
			Number.isFinite(unattrCompletedMs) && unattrCompletedMs > originalAnswerAt,
			`expected unattributed outcome completedAt (${unattr.completedAt}) to be strictly later than turn 1 answeredAt (${originalAnswerAt})`,
		);

		const clockStart = cacheClockMod.PeriodClock.start({
			facts: factsAfter1,
			api: model.api,
			cache: { tier: "long", markers: [{ at: "system[0].cache_control", tier: "long", implied: true }], mixed: false },
			dataMs: lifetimeMs,
			defaultMs: 5 * 60 * 1000,
			longMs: lifetimeMs,
			routeKey: reportAfter1.identity,
		});
		assert.ok(
			"clock" in clockStart,
			`expected PeriodClock to start on attributed turn 1: ${"declined" in clockStart ? clockStart.declined.reason : ""}`,
		);
		const periodClock = clockStart.clock;
		let clockHitCalls = 0;
		const origClockHit = periodClock.hit.bind(periodClock);
		periodClock.hit = (sentAt: number) => {
			clockHitCalls++;
			origClockHit(sentAt);
		};

		rrState.answerRequest = {
			transcript: [],
			payload: {},
			model,
			at: originalAnswerAt,
			answeredAt: originalAnswerAt,
			tier: "long",
			sentSeq: 1,
			answeredSeq: 2,
		};
		rrState.period = { taken: true, fixed: { model: modelKey }, clock: periodClock };

		const periodViewArg = {
			clock: periodClock,
			on: true,
			routeKey: reportAfter1.identity,
			dataMs: lifetimeMs,
			requested: "long" as const,
		};
		const viewBeforeUnattr = cacheClockMod.cacheView(servedAfter1, branchAfterTurn1, periodViewArg);
		assert.equal(viewBeforeUnattr.regime, "period");
		assert.equal(viewBeforeUnattr.answeredAt, originalAnswerAt);
		assert.equal(viewBeforeUnattr.sendBy, originalAnswerAt + lifetimeMs);
		assert.equal(viewBeforeUnattr.goneBy, originalAnswerAt + lifetimeMs);
		assert.equal(viewBeforeUnattr.unknown, undefined);

		rr.answers.applyConfirmedOutcome(unattr);
		assert.equal(rr.answers.provenAnswerOf(model), undefined, "unattributed_ordinary must clear proven answer");
		assert.equal(
			rr.answers.answeredBy.get(modelKey),
			undefined,
			"unattributed_ordinary must clear answeredBy attribution",
		);
		assert.equal(rr.answers.liveNamed, undefined, "unattributed_ordinary must clear liveNamed attribution");
		assert.equal(rr.answers.unattributedKeys.has(modelKey), true);
		const reportAfter2 = rr.answers.reports.get(modelKey);
		assert.equal(reportAfter2?.seq, reportAfter1.seq + 1, "unattributed_ordinary must record a new route report");
		assert.match(reportAfter2?.identity ?? "", /^unattributed ordinary turn \(uncorrelated\)/);
		assert.equal(
			rrState.answerRequest.answeredAt,
			originalAnswerAt,
			"unattributed_ordinary must not advance state.answerRequest.answeredAt",
		);
		assert.equal(rrState.answerRequest.at, originalAnswerAt, "unattributed_ordinary must not advance answerRequest.at");
		assert.equal(clockHitCalls, 0, "unattributed_ordinary must not invoke PeriodClock.hit()");

		const viewAfterUnattr = cacheClockMod.cacheView(servedAfter1, branchAfterTurn1, periodViewArg);
		assert.equal(viewAfterUnattr.regime, "period");
		assert.equal(viewAfterUnattr.answeredAt, originalAnswerAt, "PeriodClock answeredAt must stay at turn 1 timestamp");
		assert.equal(
			viewAfterUnattr.goneBy,
			viewBeforeUnattr.goneBy,
			"unattributed_ordinary must not advance PeriodClock goneBy expiry",
		);
		assert.equal(viewAfterUnattr.sendBy, undefined, "unattributed_ordinary must withhold sendBy after route change");
		assert.equal(viewAfterUnattr.unknown, "the route changed");

		// 3c. SSE EOF right AFTER `event: provimux.answered_attempt` and BEFORE `message_stop` -> 0 confirmed outcomes!
		modeRef.mode = "eof-after-answered";
		const countBeforeEof = observer.outcomes.length;
		fake.enqueueAnthropicResponse({
			billingMode: "included",
			text: "truncated-before-stop",
			inputTokens: 100,
			outputTokens: 10,
		});
		try {
			await booted.session.prompt("turn 3 eof after answered_attempt");
		} catch {
			// Stream abort/EOF error expected
		}
		await new Promise((r) => setTimeout(r, 150));
		assert.equal(
			observer.outcomes.length,
			countBeforeEof,
			`SSE EOF after provimux.answered_attempt before message_stop must emit 0 confirmed outcomes (got ${observer.outcomes.length - countBeforeEof})`,
		);

		// 3d. Real upstream EOF after message_delta through provimux -> 0 confirmed outcomes.
		// Use setAnthropicDefault (not one-shot enqueue) so any SDK/gateway retry sees the same EOF instead of a happy default.
		modeRef.mode = "pass";
		const anthCountBefore3d = fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" }).length;
		fake.setAnthropicDefault({
			billingMode: "included",
			text: "upstream-eof",
			eofAfter: "message_delta",
		});
		try {
			await booted.session.prompt("turn 4 upstream eof");
		} catch {
			// Error expected
		} finally {
			fake.setAnthropicDefault({});
		}
		await new Promise((r) => setTimeout(r, 150));
		const anthCountAfter3d = fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" }).length;
		assert.ok(
			anthCountAfter3d > anthCountBefore3d,
			`expected upstream /v1/messages hit during 3d (before=${anthCountBefore3d}, after=${anthCountAfter3d})`,
		);
		assert.equal(
			observer.outcomes.length,
			countBeforeEof,
			`upstream SSE EOF before message_stop must emit 0 confirmed outcomes (upstreamHits=${anthCountAfter3d - anthCountBefore3d}, extra=${JSON.stringify(observer.outcomes.slice(countBeforeEof))})`,
		);

		// 3e. Codex WS missing `provimux_request_id` (fail-closed uncorrelated) AND WS drop before terminal frame (0 outcomes)
		const { mod: codexMod } = await loadExtensionModule<any>(
			path.join(ext.gateway.dir, "extensions", "codex-stream.ts"),
		);
		const { mod: p3Mod } = await loadExtensionModule<any>(
			path.join(ext.gateway.dir, "extensions", "protocol3-transport.ts"),
		);

		const wsPort = await allocatePort();
		let wsScenario: "missing-req-id" | "drop-abrupt" | "drop-clean" = "missing-req-id";
		const wsHttpServer = http.createServer();
		const wss = new WebSocketServer({ server: wsHttpServer });
		wss.on("connection", (ws) => {
			ws.on("message", () => {
				if (wsScenario === "missing-req-id") {
					// Emit response.created WITHOUT provimux_request_id, plus a receipt frame + terminal response.completed
					ws.send(
						JSON.stringify({
							type: "response.created",
							response: {
								id: "resp_ws_nocorr",
								object: "response",
								status: "in_progress",
								model: "gpt-6-astra",
								output: [],
							},
						}),
					);
					ws.send(
						JSON.stringify({
							type: "provimux.answered_attempt",
							data: {
								gateway_protocol: 3,
								request_id: "00000000-0000-4000-8000-000000001111",
								attempt_id: "00000000-0000-4000-8000-000000002222",
								account: "a.aaaaaaaaaaaaaaaaaaaa",
								entry: "openai-codex/gpt-6-astra",
								api: "responses",
								billing_mode: "included",
								block_ttls: null,
								write_tokens: null,
							},
						}),
					);
					ws.send(
						JSON.stringify({
							type: "response.output_text.delta",
							output_index: 0,
							content_index: 0,
							delta: "nocorr-ok",
						}),
					);
					ws.send(
						JSON.stringify({
							type: "response.completed",
							response: {
								id: "resp_ws_nocorr",
								object: "response",
								status: "completed",
								model: "gpt-6-astra",
								output: [
									{
										id: "item_1",
										type: "message",
										role: "assistant",
										status: "completed",
										content: [{ type: "output_text", text: "nocorr-ok", annotations: [] }],
									},
								],
								usage: { input_tokens: 10, output_tokens: 2, total_tokens: 12 },
							},
						}),
					);
					return;
				}
				// Send response.created + provimux.answered_attempt + delta, then drop BEFORE response.completed!
				ws.send(
					JSON.stringify({
						type: "response.created",
						provimux_request_id: "00000000-0000-4000-8000-000000003333",
						response: {
							id: "resp_ws_drop",
							object: "response",
							status: "in_progress",
							model: "gpt-6-astra",
							output: [],
						},
					}),
				);
				ws.send(
					JSON.stringify({
						type: "provimux.answered_attempt",
						data: {
							gateway_protocol: 3,
							request_id: "00000000-0000-4000-8000-000000003333",
							attempt_id: "00000000-0000-4000-8000-000000004444",
							account: "a.aaaaaaaaaaaaaaaaaaaa",
							entry: "openai-codex/gpt-6-astra",
							api: "responses",
							billing_mode: "included",
							block_ttls: null,
							write_tokens: null,
						},
					}),
				);
				ws.send(
					JSON.stringify({
						type: "response.output_text.delta",
						output_index: 0,
						content_index: 0,
						delta: "partial",
					}),
				);
				if (wsScenario === "drop-abrupt") ws.terminate();
				else ws.close(1001, "drop-before-terminal");
			});
		});
		await new Promise<void>((resolve, reject) => {
			wsHttpServer.once("error", reject);
			wsHttpServer.listen(wsPort, "127.0.0.1", () => resolve());
		});
		sandbox.onCleanup(async () => {
			for (const c of wss.clients) c.terminate();
			await new Promise<void>((r) => wss.close(() => r()));
			await new Promise<void>((r) => wsHttpServer.close(() => r()));
			releasePort(wsPort);
		});

		const wsOutcomes: any[] = [];
		const streams = await codexMod.loadProvimuxCodexStreams(["provimux"], {
			instanceId: "e2e-ws-test-1",
			agentDir,
		});
		sandbox.onCleanup(() => streams.closeOpenAICodexWebSocketSessions());
		const wrappedWs = p3Mod.wrapStreamWithProtocol3(streams.rawStreamSimple, {
			providerId: "provimux",
			isProtocol3: () => true,
			isCodex: true,
			getApiKey: () => clientKey,
			onOutcome: (ev: any) => wsOutcomes.push(ev),
		});
		const wsModel = {
			id: "gpt-6-astra",
			name: "gpt-6-astra",
			api: codexMod.PROVIMUX_CODEX_API,
			provider: "provimux",
			baseUrl: `http://127.0.0.1:${wsPort}/backend-api/`,
			reasoning: false,
			input: ["text"],
			cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
			contextWindow: 400_000,
			maxTokens: 16_000,
		};
		const wsCtx = {
			systemPrompt: "hi",
			messages: [{ role: "user", content: [{ type: "text", text: "ping" }], timestamp: Date.now() }],
		};

		// WS scenario 1: missing provimux_request_id -> fail-closed unattributed_ordinary (uncorrelated)
		wsScenario = "missing-req-id";
		await wrappedWs(wsModel, wsCtx, { sessionId: "ws-sess-nocorr", transport: "websocket" }).result();
		await waitUntil(() => wsOutcomes.length === 1, { label: "WS uncorrelated outcome" });
		assert.equal(wsOutcomes[0].kind, "unattributed_ordinary");
		assert.equal(wsOutcomes[0].reason, "uncorrelated");

		// WS scenario 2 & 3: abrupt and clean WS drop before terminal frame -> 0 confirmed outcomes
		for (const scen of ["drop-abrupt", "drop-clean"] as const) {
			wsScenario = scen;
			const before = wsOutcomes.length;
			try {
				await wrappedWs(wsModel, wsCtx, { sessionId: `ws-sess-${scen}`, transport: "websocket" }).result();
			} catch {
				// Expected error on dropped WS
			}
			await new Promise((r) => setTimeout(r, 100));
			assert.equal(
				wsOutcomes.length,
				before,
				`Codex WS ${scen} before response.completed must emit 0 confirmed outcomes`,
			);
		}
	} finally {
		await sandbox.dispose();
	}
});
