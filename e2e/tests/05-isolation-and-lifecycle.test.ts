import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { test } from "node:test";
import { createEventBus } from "@earendil-works/pi-coding-agent";
import { WebSocketServer } from "ws";
import { buildDefaultClaudePool, startProvimuxProcess } from "../src/fixtures/provimux-proc.ts";
import { startSiteProcess } from "../src/fixtures/site-proc.ts";
import { startTlsFake } from "../src/fixtures/tls-fake.ts";
import { loadExtensionModule, resolveKeeperModule } from "../src/harness/pack.ts";
import {
	bootPiSession,
	createBridgeObserver,
	makeSyntheticKey,
	resolveArtifacts,
	unpackAndLoadExtensions,
	waitUntil,
	writeCredentialsFile,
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
const SECOND_ALIAS = "claude-sonnet-5";
const SHARED_SESSION_ID = "00000000-0000-4000-8000-000000c0f1ed";

test("[PSE-10] 1a. same-process concurrent isolated folders (distinct keys & distinct gateways, shared EventBus & copied sessionId), Symbol.for hygiene, warm-miss/lineWriter isolation, and zero PI_CACHE_RETENTION mutation", async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");

	const sandbox = createSandbox("pi-e2e-iso-");
	const prevAgentDir = process.env.PI_CODING_AGENT_DIR;
	const prevRetention = process.env.PI_CACHE_RETENTION;
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		// Ambient env points to a third directory that neither dirA nor dirB should read or write!
		const ambientDir = sandbox.makeSubdir("ambient-env-dir");
		process.env.PI_CODING_AGENT_DIR = ambientDir;

		const keyA = ["pmx", "e2e", "iso", "keyA01"].join("-");
		const keyB = ["pmx", "e2e", "iso", "keyB02"].join("-");
		const keyG2 = ["pmx", "e2e", "iso", "keyG20"].join("-");

		const poolA = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const poolG2 = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SECOND_ALIAS });

		// Two distinct real provimux servers (pmx1 serves BOTH keyA and keyB; pmx2 serves distinct URL + alias)
		const pmx1 = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux-1"),
			clientApiKeys: [keyA, keyB],
			claudeOAuthAccounts: poolA.claudeOAuthAccounts,
			claudeApiKeys: poolA.claudeApiKeys,
			expectedModels: poolA.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx1.stop());

		const pmx2 = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux-2"),
			clientApiKeys: [keyG2],
			claudeOAuthAccounts: poolG2.claudeOAuthAccounts,
			claudeApiKeys: poolG2.claudeApiKeys,
			expectedModels: poolG2.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx2.stop());

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const { mod: pkRuntimeMod } = await loadExtensionModule<any>(resolveKeeperModule(ext.keeper.dir, "runtime.ts"));

		const dirA = sandbox.makeSubdir("folder-a");
		const dirB = sandbox.makeSubdir("folder-b");
		const cwdA = sandbox.makeSubdir("cwd-a");
		const cwdB = sandbox.makeSubdir("cwd-b");

		writeProvimuxConfig(dirA, { baseUrl: pmx1.baseUrl, apiKey: keyA });
		writeProvimuxConfig(dirB, { baseUrl: pmx1.baseUrl, apiKey: keyB });
		// Divergent cache retentions: dirA = "long" (1h), dirB = "short" (5m)
		writePiSettings(dirA, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});
		writePiSettings(dirB, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "short", modelData: true, keepWarmMinutes: 0 },
		});

		const sharedBus = createEventBus();
		const obsA = createBridgeObserver({ agentDir: dirA, instanceScope: "scope-a" });
		const obsB = createBridgeObserver({ agentDir: dirB, instanceScope: "scope-b" });

		delete process.env.PI_CACHE_RETENTION;
		const [bootA, bootB] = await Promise.all([
			bootPiSession({
				cwd: cwdA,
				agentDir: dirA,
				eventBus: sharedBus,
				sessionId: SHARED_SESSION_ID,
				hasUI: true,
				extensionFactories: [
					ext.createProvimuxExtension({ agentDir: dirA, instanceScope: "scope-a" }),
					ext.createCacheKeeperExtension({ agentDir: dirA, instanceScope: "scope-a" }),
					obsA.factory,
				],
			}),
			bootPiSession({
				cwd: cwdB,
				agentDir: dirB,
				eventBus: sharedBus,
				sessionId: SHARED_SESSION_ID,
				hasUI: true,
				extensionFactories: [
					ext.createProvimuxExtension({ agentDir: dirB, instanceScope: "scope-b" }),
					ext.createCacheKeeperExtension({ agentDir: dirB, instanceScope: "scope-b" }),
					obsB.factory,
				],
			}),
		]);
		sandbox.onCleanup(() => bootA.shutdown());
		sandbox.onCleanup(() => bootB.shutdown());

		assert.equal(process.env.PI_CACHE_RETENTION, undefined, "PI_CACHE_RETENTION must stay undefined");
		assert.deepEqual(fs.readdirSync(ambientDir), [], "ambient PI_CODING_AGENT_DIR must never be touched");
		assert.equal(obsA.getBridge().getCapabilities().getAuthHeaders()?.Authorization, `Bearer ${keyA}`);
		assert.equal(obsB.getBridge().getCapabilities().getAuthHeaders()?.Authorization, `Bearer ${keyB}`);

		// Global Symbol.for hygiene: ONLY the single scoped runtime container exists
		const globalSyms = Object.getOwnPropertySymbols(globalThis);
		const keeperSyms = globalSyms.filter((s) => /cache.?keeper/i.test(String(s.description ?? "")));
		assert.deepEqual(
			keeperSyms,
			[Symbol.for("pi-cache-keeper.runtime.v3")],
			`expected ONLY Symbol.for("pi-cache-keeper.runtime.v3"), found: ${keeperSyms.map((s) => String(s)).join(", ")}`,
		);
		const pmxSyms = globalSyms.filter((s) => /provimux|cliproxy/i.test(String(s.description ?? "")));
		assert.deepEqual(
			pmxSyms,
			[Symbol.for("pi-provimux.runtime.v5")],
			`expected ONLY Symbol.for("pi-provimux.runtime.v5"), found: ${pmxSyms.map((s) => String(s)).join(", ")}`,
		);

		// Warm-miss and lineWriter isolation despite identical copied sessionId
		const profA = pkRuntimeMod.getProfileRuntime(dirA, "scope-a");
		const profB = pkRuntimeMod.getProfileRuntime(dirB, "scope-b");
		assert.notEqual(profA, profB);
		profA.warmMisses.counts.set(`provimux/${SINGLE_ALIAS}`, 2);
		assert.equal(profB.warmMisses.counts.get(`provimux/${SINGLE_ALIAS}`), undefined);
		const writerA = profA.lineWriters.get(SHARED_SESSION_ID);
		const writerB = profB.lineWriters.get(SHARED_SESSION_ID);
		assert.ok(writerA && writerB && writerA !== writerB);

		// Divergent cache retentions + distinct client API keys + zero outcome cross-talk with shared sessionId
		const seenGatewayKeys: Array<{ key: string | null; body: string }> = [];
		const origFetch = globalThis.fetch;
		globalThis.fetch = (async (input: Parameters<typeof fetch>[0], init?: RequestInit) => {
			const url = input instanceof Request ? input.url : input instanceof URL ? input.href : String(input);
			if (url.startsWith(`${pmx1.baseUrl}/v1/messages`)) {
				const h = new Headers(input instanceof Request ? input.headers : undefined);
				if (init?.headers) {
					for (const [k, v] of new Headers(init.headers)) h.set(k, v);
				}
				seenGatewayKeys.push({
					key: h.get("authorization") ?? h.get("x-api-key"),
					body: typeof init?.body === "string" ? init.body : "",
				});
			}
			return origFetch(input, init);
		}) as typeof fetch;
		sandbox.onCleanup(() => {
			globalThis.fetch = origFetch;
		});

		fake.setAnthropicDefault({
			billingMode: "included",
			text: "iso-ok",
			inputTokens: 50,
			outputTokens: 6,
			cacheCreationInputTokens: 1000,
		});

		process.env.PI_CACHE_RETENTION = "long";
		const modelA = bootA.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
		const modelB = bootB.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
		await bootA.session.setModel(modelA);
		await bootB.session.setModel(modelB);

		obsA.resetCounts();
		obsB.resetCounts();
		await bootA.session.prompt("prompt from dirA only");
		await waitUntil(() => obsA.outcomes.length === 1, { label: "dirA outcome" });
		assert.equal(obsB.outcomes.length, 0, "dirA turn must NOT emit outcome to dirB despite shared sessionId");
		assert.equal(process.env.PI_CACHE_RETENTION, "long");

		await bootB.session.prompt("prompt from dirB only");
		await waitUntil(() => obsB.outcomes.length === 1, { label: "dirB outcome" });
		assert.equal(obsA.outcomes.length, 1, "dirB turn must NOT emit outcome to dirA despite shared sessionId");
		assert.equal(process.env.PI_CACHE_RETENTION, "long");

		assert.equal(seenGatewayKeys.length, 2);
		assert.ok(seenGatewayKeys[0]!.key?.includes(keyA), `dirA used wrong key: ${seenGatewayKeys[0]!.key}`);
		assert.ok(seenGatewayKeys[1]!.key?.includes(keyB), `dirB used wrong key: ${seenGatewayKeys[1]!.key}`);
		assert.ok(seenGatewayKeys[0]!.body.includes('"ttl":"1h"'), "dirA (long) should request 1h cache TTL");
		assert.equal(seenGatewayKeys[1]!.body.includes('"ttl":"1h"'), false, "dirB (short) must NOT request 1h cache TTL");

		// Cross-check two distinct gateway URLs concurrently in the same process (pmx1 vs pmx2)
		const dirG2 = sandbox.makeSubdir("folder-g2");
		writeProvimuxConfig(dirG2, { baseUrl: pmx2.baseUrl, apiKey: keyG2 });
		writePiSettings(dirG2, { cacheWarming: "off", cacheKeeper: { cacheRetention: "short", modelData: false } });
		const obsG2 = createBridgeObserver({ agentDir: dirG2, instanceScope: "scope-g2" });
		const bootG2 = await bootPiSession({
			cwd: sandbox.makeSubdir("cwd-g2"),
			agentDir: dirG2,
			eventBus: sharedBus,
			sessionId: SHARED_SESSION_ID,
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir: dirG2, instanceScope: "scope-g2" }),
				ext.createCacheKeeperExtension({ agentDir: dirG2, instanceScope: "scope-g2" }),
				obsG2.factory,
			],
		});
		sandbox.onCleanup(() => bootG2.shutdown());

		assert.ok(bootG2.modelRuntime.getModel("provimux", SECOND_ALIAS));
		assert.equal(bootG2.modelRuntime.getModel("provimux", SINGLE_ALIAS), undefined);
		assert.equal(bootA.modelRuntime.getModel("provimux", SECOND_ALIAS), undefined);
		assert.equal(obsG2.getBridge().getCapabilities().endpoints?.rootOrigin, pmx2.baseUrl);
		assert.equal(obsA.getBridge().getCapabilities().endpoints?.rootOrigin, pmx1.baseUrl);
	} finally {
		if (prevAgentDir === undefined) delete process.env.PI_CODING_AGENT_DIR;
		else process.env.PI_CODING_AGENT_DIR = prevAgentDir;
		if (prevRetention === undefined) delete process.env.PI_CACHE_RETENTION;
		else process.env.PI_CACHE_RETENTION = prevRetention;
		await sandbox.dispose();
	}
});

test("[PSE-10] 1b. dirA session.reload() during in-flight fetch preserves sibling dirB catalog, warm-miss, notices, AND live protocol-3 native API wrap", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-iso-reload-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const keyA = ["pmx", "e2e", "rel", "keyA01"].join("-");
		const keyB = ["pmx", "e2e", "rel", "keyB02"].join("-");
		const pool = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [keyA, keyB],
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
		const { mod: pkRuntimeMod } = await loadExtensionModule<any>(resolveKeeperModule(ext.keeper.dir, "runtime.ts"));

		const dirA = sandbox.makeSubdir("folder-a");
		const dirB = sandbox.makeSubdir("folder-b");
		writeProvimuxConfig(dirA, { baseUrl: pmx.baseUrl, apiKey: keyA });
		writeProvimuxConfig(dirB, { baseUrl: pmx.baseUrl, apiKey: keyB });
		writePiSettings(dirA, { cacheWarming: "off", cacheKeeper: { cacheRetention: "long", modelData: true } });
		writePiSettings(dirB, { cacheWarming: "off", cacheKeeper: { cacheRetention: "short", modelData: true } });

		const sharedBus = createEventBus();
		const obsA = createBridgeObserver({ agentDir: dirA, instanceScope: "rel-a" });
		const obsB = createBridgeObserver({ agentDir: dirB, instanceScope: "rel-b" });
		const [bootA, bootB] = await Promise.all([
			bootPiSession({
				cwd: sandbox.makeSubdir("cwd-a"),
				agentDir: dirA,
				eventBus: sharedBus,
				sessionId: SHARED_SESSION_ID,
				hasUI: true,
				extensionFactories: [
					ext.createProvimuxExtension({ agentDir: dirA, instanceScope: "rel-a" }),
					ext.createCacheKeeperExtension({ agentDir: dirA, instanceScope: "rel-a" }),
					obsA.factory,
				],
			}),
			bootPiSession({
				cwd: sandbox.makeSubdir("cwd-b"),
				agentDir: dirB,
				eventBus: sharedBus,
				sessionId: SHARED_SESSION_ID,
				hasUI: true,
				extensionFactories: [
					ext.createProvimuxExtension({ agentDir: dirB, instanceScope: "rel-b" }),
					ext.createCacheKeeperExtension({ agentDir: dirB, instanceScope: "rel-b" }),
					obsB.factory,
				],
			}),
		]);
		sandbox.onCleanup(() => bootA.shutdown());
		sandbox.onCleanup(() => bootB.shutdown());

		const profA = pkRuntimeMod.getProfileRuntime(dirA, "rel-a");
		const profB = pkRuntimeMod.getProfileRuntime(dirB, "rel-b");
		profA.warmMisses.counts.set(`provimux/${SINGLE_ALIAS}`, 2);
		const writerB = profB.lineWriters.get(SHARED_SESSION_ID);

		const cachePathB = path.join(dirB, "tmp", "provimux-readings.json");
		await waitUntil(() => fs.existsSync(cachePathB), { label: "dirB cache file" });
		const diskBBefore = fs.readFileSync(cachePathB, "utf8");
		const notifBBefore = bootB.notifications.length;

		// dirA's forced readings round is held at the gateway's /meta (asked with keyA) until dirA has reloaded.
		let releaseSlowMeta!: () => void;
		const slowMetaGate = new Promise<void>((r) => {
			releaseSlowMeta = r;
		});
		let inFlightHit = false;
		const fetchBeforeGate = globalThis.fetch;
		globalThis.fetch = (async (input: Parameters<typeof fetch>[0], init?: RequestInit) => {
			const url = input instanceof Request ? input.url : String(input);
			const authorization = new Headers(init?.headers).get("authorization");
			if (url === `${pmx.baseUrl}/v1/provimux/readings/v3/meta` && authorization === `Bearer ${keyA}`) {
				inFlightHit = true;
				await slowMetaGate;
				return new Response(JSON.stringify({ error: { code: "readings_unavailable" } }), {
					status: 503,
					headers: { "content-type": "application/json" },
				});
			}
			return fetchBeforeGate(input, init);
		}) as typeof fetch;

		const inFlightA = obsA.getBridge().ensureReadingsProviders(["anthropic"], { force: true });
		await waitUntil(() => inFlightHit, { label: "in-flight gateway /meta started for dirA" });
		await bootA.session.reload();
		releaseSlowMeta();
		await inFlightA;
		globalThis.fetch = fetchBeforeGate;

		assert.equal(fs.readFileSync(cachePathB, "utf8"), diskBBefore, "dirB cache must not be altered by dirA reload");
		assert.equal(profB.warmMisses.counts.get(`provimux/${SINGLE_ALIAS}`), undefined);
		assert.equal(profB.lineWriters.get(SHARED_SESSION_ID), writerB);
		assert.equal(bootB.notifications.length, notifBBefore, "dirA reload must emit 0 refresh notices in dirB");
		assert.equal(profA.warmMisses.counts.get(`provimux/${SINGLE_ALIAS}`), 2);

		// Critical: after dirA's session.reload() invokes resetApiProviders(), living sibling dirB MUST retain
		// its protocol-3 anthropic-messages wrap (sending X-Provimux-Protocol: 3 and emitting onConfirmedTurnOutcome)!
		const seenProtoHeaders: Array<string | null> = [];
		const origFetch = globalThis.fetch;
		globalThis.fetch = (async (input: Parameters<typeof fetch>[0], init?: RequestInit) => {
			const url = input instanceof Request ? input.url : input instanceof URL ? input.href : String(input);
			if (url.startsWith(`${pmx.baseUrl}/v1/messages`)) {
				const h = new Headers(input instanceof Request ? input.headers : undefined);
				if (init?.headers) {
					for (const [k, v] of new Headers(init.headers)) h.set(k, v);
				}
				seenProtoHeaders.push(h.get("x-provimux-protocol"));
			}
			return origFetch(input, init);
		}) as typeof fetch;
		sandbox.onCleanup(() => {
			globalThis.fetch = origFetch;
		});

		fake.setAnthropicDefault({ billingMode: "included", text: "dirB-after-dirA-reload" });
		obsB.resetCounts();
		await bootB.session.setModel(bootB.modelRuntime.getModel("provimux", SINGLE_ALIAS)!);
		await bootB.session.prompt("prompt from dirB after dirA reloaded");

		assert.equal(
			seenProtoHeaders[0],
			"3",
			`sibling dirB must keep sending X-Provimux-Protocol: 3 after dirA.session.reload() (got ${String(seenProtoHeaders[0])})`,
		);
		await waitUntil(() => obsB.outcomes.length === 1, {
			timeoutMs: 8000,
			label: "sibling dirB attributed outcome after dirA.session.reload()",
		});
		assert.equal(obsB.outcomes[0].kind, "attributed");
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-10] 2. Codex WS sockets are strictly partitioned (pmx:<instanceId>:<sha256>) and closing dirA leaves dirB socket open", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-ws-iso-");
	try {
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const { mod: codexMod } = await loadExtensionModule<any>(
			path.join(ext.gateway.dir, "extensions", "codex-stream.ts"),
		);

		const dirA = sandbox.makeSubdir("ws-a");
		const dirB = sandbox.makeSubdir("ws-b");
		const keyA = ["pmx", "e2e", "ws", "keyA"].join("-");
		const keyB = ["pmx", "e2e", "ws", "keyB"].join("-");

		const wsPort = await allocatePort();
		const wsUrl = `ws://127.0.0.1:${wsPort}/backend-api/codex/responses`;
		const partA = codexMod.computeCodexPartitionKey({
			instanceId: "inst-a",
			canonicalAgentDir: fs.realpathSync.native(dirA),
			wsUrl,
			effectiveApiKey: keyA,
			jwtAccountId: "",
		});
		const partB = codexMod.computeCodexPartitionKey({
			instanceId: "inst-b",
			canonicalAgentDir: fs.realpathSync.native(dirB),
			wsUrl,
			effectiveApiKey: keyB,
			jwtAccountId: "",
		});
		assert.match(partA, /^pmx:inst-a:[0-9a-f]{32}$/);
		assert.match(partB, /^pmx:inst-b:[0-9a-f]{32}$/);
		assert.notEqual(partA, partB);

		const conns: Array<{ id: number; auth: string; closed: boolean; msgCount: number }> = [];
		const srv = http.createServer();
		const wss = new WebSocketServer({ server: srv });
		let seq = 0;
		wss.on("connection", (ws, req) => {
			const rec = { id: ++seq, auth: String(req.headers.authorization ?? ""), closed: false, msgCount: 0 };
			conns.push(rec);
			ws.on("message", () => {
				rec.msgCount += 1;
				const respId = `resp_iso_${rec.id}_${rec.msgCount}`;
				ws.send(
					JSON.stringify({
						type: "response.created",
						response: { id: respId, object: "response", status: "in_progress", model: "gpt-6-astra", output: [] },
					}),
				);
				ws.send(
					JSON.stringify({
						type: "response.completed",
						response: {
							id: respId,
							object: "response",
							status: "completed",
							model: "gpt-6-astra",
							output: [
								{
									id: `item_${respId}`,
									type: "message",
									role: "assistant",
									status: "completed",
									content: [{ type: "output_text", text: `ok-${rec.id}`, annotations: [] }],
								},
							],
							usage: { input_tokens: 10, output_tokens: 2, total_tokens: 12 },
						},
					}),
				);
			});
			ws.on("close", () => {
				rec.closed = true;
			});
		});
		await new Promise<void>((resolve, reject) => {
			srv.once("error", reject);
			srv.listen(wsPort, "127.0.0.1", () => resolve());
		});
		sandbox.onCleanup(async () => {
			for (const c of wss.clients) c.terminate();
			await new Promise<void>((r) => wss.close(() => r()));
			await new Promise<void>((r) => srv.close(() => r()));
			releasePort(wsPort);
		});

		const [streamsA, streamsB] = await Promise.all([
			codexMod.loadProvimuxCodexStreams(["provimux"], { instanceId: "inst-a", agentDir: dirA }),
			codexMod.loadProvimuxCodexStreams(["provimux"], { instanceId: "inst-b", agentDir: dirB }),
		]);
		sandbox.onCleanup(() => {
			streamsA.closeOpenAICodexWebSocketSessions();
			streamsB.closeOpenAICodexWebSocketSessions();
		});

		const baseModel = {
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
		const ctx = {
			systemPrompt: "sys",
			messages: [{ role: "user", content: [{ type: "text", text: "ping" }], timestamp: Date.now() }],
		};

		// Same copied sessionId on BOTH instances -> must open 2 separate authenticated sockets!
		await Promise.all([
			streamsA
				.rawStreamSimple(baseModel, ctx, { apiKey: keyA, sessionId: SHARED_SESSION_ID, transport: "websocket" })
				.result(),
			streamsB
				.rawStreamSimple(baseModel, ctx, { apiKey: keyB, sessionId: SHARED_SESSION_ID, transport: "websocket" })
				.result(),
		]);
		assert.equal(conns.length, 2, `expected 2 partitioned WS connections, got ${conns.length}`);
		const connA = conns.find((c) => c.auth === `Bearer ${keyA}`);
		const connB = conns.find((c) => c.auth === `Bearer ${keyB}`);
		assert.ok(connA && connB, "expected distinct auth headers on partitioned sockets");
		assert.equal(connA.closed, false);
		assert.equal(connB.closed, false);

		// Closing dirA's sessions closes ONLY connA and leaves connB open & reusable!
		streamsA.closeOpenAICodexWebSocketSessions(SHARED_SESSION_ID);
		await waitUntil(() => connA.closed, { label: "dirA WS closed" });
		assert.equal(connB.closed, false, "closing dirA WS must leave dirB WS open");

		await streamsB
			.rawStreamSimple(baseModel, ctx, { apiKey: keyB, sessionId: SHARED_SESSION_ID, transport: "websocket" })
			.result();
		assert.equal(conns.length, 2, "dirB follow-up turn must reuse its still-open WS socket");
		assert.equal(connB.msgCount, 2);
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-10] 3. second modelRuntime.login() pins live model URLs (no oauth.modifyModels rewrite) and extensions never write credentials store while login preserves non-provimux entries & file mode", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-login-");
	const origArgv = process.argv;
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const key1 = ["pmx", "e2e", "login", "key1"].join("-");
		const key1Alt = ["pmx", "e2e", "login", "key1alt"].join("-");
		const key2 = ["pmx", "e2e", "login", "key2"].join("-");
		const pool1 = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const pool2 = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SECOND_ALIAS });

		const pmx1 = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("pmx-1"),
			clientApiKeys: [key1, key1Alt],
			claudeOAuthAccounts: pool1.claudeOAuthAccounts,
			claudeApiKeys: pool1.claudeApiKeys,
			expectedModels: pool1.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx1.stop());

		const pmx2 = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("pmx-2"),
			clientApiKeys: [key2],
			claudeOAuthAccounts: pool2.claudeOAuthAccounts,
			claudeApiKeys: pool2.claudeApiKeys,
			expectedModels: pool2.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx2.stop());

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-login");
		writeProvimuxConfig(agentDir, { baseUrl: pmx1.baseUrl, apiKey: key1 });

		const initialCreds = {
			anthropic: { type: "api_key", key: makeSyntheticKey("anth", "keep") },
			openai: { type: "api_key", key: makeSyntheticKey("oa", "keep") },
			google: { type: "api_key", key: makeSyntheticKey("gm", "keep") },
		};
		const credsPath = writeCredentialsFile(agentDir, initialCreds, 0o600);
		const credsBytesBefore = fs.readFileSync(credsPath, "utf8");
		const credsStatBefore = fs.statSync(credsPath);

		// Pass --api-key during startup too, to verify startup + --api-key + reload + refresh all leave credentials untouched
		process.argv = [...origArgv.slice(0, 2), "--api-key", key1Alt];
		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			hasUI: true,
			runtimeApiKeys: { provimux: key1Alt },
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir }),
				ext.createCacheKeeperExtension({ agentDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => booted.shutdown());
		process.argv = origArgv;

		// Reload & refresh readings -> zero extension writes to credentials file!
		await booted.session.reload();
		await observer.getBridge().ensureReadingsProviders(["anthropic"], { force: true });

		const credsStatMid = fs.statSync(credsPath);
		assert.equal(fs.readFileSync(credsPath, "utf8"), credsBytesBefore, "extensions must never mutate credentials file");
		assert.equal(credsStatMid.ino, credsStatBefore.ino, "credentials file inode must not change without login()");
		assert.equal(
			credsStatMid.mtimeMs,
			credsStatBefore.mtimeMs,
			"credentials file mtime must not change without login()",
		);
		assert.equal(credsStatMid.mode & 0o777, 0o600);

		// Record live model baseUrl BEFORE second login
		const liveBefore = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
		assert.ok(liveBefore);
		assert.equal(liveBefore.baseUrl, pmx1.baseUrl);
		const regCfg = booted.modelRuntime.getRegisteredProviderConfig("provimux");
		assert.equal(regCfg?.oauth?.modifyModels, undefined, "oauth.modifyModels must stay omitted");

		// Programmatic second modelRuntime.login("provimux", "oauth", ...) targeting pmx2 + key2
		const answers = [pmx2.baseUrl, key2];
		let promptIdx = 0;
		const cred = await booted.modelRuntime.login("provimux", "oauth", {
			async prompt() {
				const next = answers[promptIdx++];
				if (next === undefined) throw new Error("unexpected extra login prompt");
				return next;
			},
			notify() {},
		});
		assert.equal(cred.type, "oauth");
		assert.equal(promptIdx, 2);

		// Live model URLs MUST remain pinned to pmx1 (NOT rewritten to pmx2)!
		const liveAfter = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
		assert.ok(liveAfter);
		assert.equal(liveAfter.baseUrl, pmx1.baseUrl, "second login() must NOT rewrite live model baseUrl");
		assert.equal(liveBefore.baseUrl, pmx1.baseUrl);

		// Verify a live prompt still routes to pmx1 with key1Alt (not pmx2 / key2)
		const seenUrls: string[] = [];
		const origFetch = globalThis.fetch;
		globalThis.fetch = (async (input: Parameters<typeof fetch>[0], init?: RequestInit) => {
			const url = input instanceof Request ? input.url : input instanceof URL ? input.href : String(input);
			if (url.includes("/v1/messages")) seenUrls.push(url);
			return origFetch(input, init);
		}) as typeof fetch;
		sandbox.onCleanup(() => {
			globalThis.fetch = origFetch;
		});
		fake.setAnthropicDefault({ billingMode: "included", text: "still-pmx1" });
		await booted.session.setModel(liveAfter);
		await booted.session.prompt("verify live url stays pinned to pmx1");
		assert.ok(
			seenUrls.some((u) => u.startsWith(pmx1.baseUrl)),
			`expected request to pmx1, saw ${JSON.stringify(seenUrls)}`,
		);
		assert.equal(
			seenUrls.some((u) => u.startsWith(pmx2.baseUrl)),
			false,
			"must NOT route live turn to pmx2",
		);

		// Saved provimux.json now holds pmx2 for the NEXT start
		const savedCfg = JSON.parse(fs.readFileSync(path.join(agentDir, "provimux.json"), "utf8")) as {
			baseUrl: string;
			apiKey: string;
		};
		assert.equal(savedCfg.baseUrl, pmx2.baseUrl);
		assert.equal(savedCfg.apiKey, key2);

		// Credentials store preserves per-entry deep equality & file mode (0600) for all non-provimux entries
		const credsAfter = JSON.parse(fs.readFileSync(credsPath, "utf8")) as Record<string, unknown>;
		assert.equal(fs.statSync(credsPath).mode & 0o777, 0o600, "credentials store file mode must be preserved");
		for (const [k, v] of Object.entries(initialCreds)) {
			assert.deepEqual(credsAfter[k], v, `non-provimux credential entry "${k}" changed after login()`);
		}
		assert.ok(credsAfter.provimux, "expected provimux entry stored by modelRuntime.login()");
	} finally {
		process.argv = origArgv;
		await sandbox.dispose();
	}
});
