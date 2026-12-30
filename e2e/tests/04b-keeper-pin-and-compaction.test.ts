import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import { createEventBus } from "@earendil-works/pi-coding-agent";
import { buildDefaultClaudePool, parseSseStream, startProvimuxProcess } from "../src/fixtures/provimux-proc.ts";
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
	writePiSettings,
	writeProvimuxConfig,
} from "../src/harness/pi-session.ts";
import { assertInsideContainer, createSandbox, getPdevSource } from "../src/harness/sandbox.ts";

const UPSTREAM_CLAUDE_MODEL = "claude-sonnet-5-5";
const POOLED_ALT_MODEL = "claude-opus-5-5";
const SINGLE_ALIAS = "claude-sonnet-4-6";
const POOLED_ALIAS = "claude-fable-5-2";
const OPENAI_API_ALIAS = "gpt-6-sol";

function flipMarker(marker: string): string {
	const last = marker[marker.length - 1];
	return `${marker.slice(0, -1)}${last === "a" ? "b" : "a"}`;
}

function makeFakeKeeperBridgeClient(extKeeperMod: any, bus: ReturnType<typeof createEventBus>, agentDir: string) {
	const canon = fs.realpathSync.native(agentDir);
	const client = new extKeeperMod.ProvimuxBridgeClient({
		pi: { events: bus },
		profile: {
			key: `${canon}\0`,
			agentDir: canon,
			start: { at: new Date().toISOString() },
			warmMisses: {
				counts: new Map(),
				kinds: new Map(),
				fallback: new Map(),
				fallbackKinds: new Map(),
				inFlight: new Map(),
			},
			lineWriters: new Map(),
			summaryAttempts: new Map(),
			nextRefreshId: 0,
		},
	});
	client.register();
	return client;
}

test("[PSE-09] 1. keeper-pin 200/412/400, post-restart 412 (0 fallback calls), pooled alias refusal, unregistered permit block (0 network hits), and unpinned_responses preservation", async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");

	const sandbox = createSandbox("pi-e2e-kpin-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const clientKey = ["pmx", "e2e", "kpin", "key01"].join("-");
		const openaiKey = makeSyntheticKey("oa-pmx", "resp");
		const pool = buildDefaultClaudePool({
			upstreamModel: UPSTREAM_CLAUDE_MODEL,
			singleAlias: SINGLE_ALIAS,
		});
		// Genuine multi-model pooled alias across equal-priority accounts: oauth-a serves sonnet-5-5, oauth-b serves opus-5-5.
		pool.claudeOAuthAccounts[0]!.modelAliases = [
			{ name: UPSTREAM_CLAUDE_MODEL, alias: SINGLE_ALIAS },
			{ name: UPSTREAM_CLAUDE_MODEL, alias: POOLED_ALIAS },
		];
		pool.claudeOAuthAccounts[1]!.modelAliases = [
			{ name: UPSTREAM_CLAUDE_MODEL, alias: SINGLE_ALIAS },
			{ name: POOLED_ALT_MODEL, alias: POOLED_ALIAS },
		];
		pool.claudeApiKeys[0]!.models = [
			{ name: UPSTREAM_CLAUDE_MODEL, alias: SINGLE_ALIAS },
			{ name: UPSTREAM_CLAUDE_MODEL, alias: POOLED_ALIAS },
		];
		const fallbackKey = pool.claudeApiKeys[0]!.keys[0]!.apiKey;

		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [clientKey],
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			codexApiKeys: [
				{
					name: "openai-resp-group",
					priority: 10,
					baseUrl: "https://api.openai.com/v1",
					fixedModels: true,
					models: [{ name: "gpt-6-astra", alias: OPENAI_API_ALIAS }],
					keys: [{ apiKey: openaiKey }],
				},
			],
			expectedModels: [SINGLE_ALIAS, POOLED_ALIAS, OPENAI_API_ALIAS],
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const { mod: wireMod } = await loadExtensionModule<any>(resolveKeeperModule(ext.keeper.dir, "keeper-pin-wire.ts"));
		const { mod: eligMod } = await loadExtensionModule<any>(
			resolveKeeperModule(ext.keeper.dir, "keeper-pin-eligibility.ts"),
		);
		const agentDir = sandbox.makeSubdir("agent");
		writeProvimuxConfig(agentDir, { baseUrl: pmx.baseUrl, apiKey: clientKey });
		writePiSettings(agentDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});

		const bus = createEventBus();
		const observer = createBridgeObserver({ agentDir });
		const sessionId = "e2e-kpin-session-01";
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			eventBus: bus,
			sessionId,
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir }),
				ext.createCacheKeeperExtension({ agentDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => booted.shutdown());
		assert.deepEqual(booted.loadErrors, []);
		assert.deepEqual(booted.extensionErrors, []);

		const singleModel = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
		const pooledModel = booted.modelRuntime.getModel("provimux", POOLED_ALIAS)!;
		const respModel = booted.modelRuntime.getModel("provimux", OPENAI_API_ALIAS)!;
		assert.ok(singleModel && singleModel.api === "anthropic-messages");
		assert.ok(pooledModel, "expected pooled alias registered");
		assert.equal(pooledModel.api, "provimux-codex-responses");
		assert.ok(respModel, "expected openai-responses alias registered");
		assert.equal(respModel.api, "openai-responses");

		// 1a. Run an ordinary turn on the single-model alias to establish proven answer & server-side keeper answer row
		fake.setAnthropicDefault({
			billingMode: "included",
			text: "ordinary-ok",
			inputTokens: 100,
			outputTokens: 10,
			cacheCreationInputTokens: 4000,
			cacheCreation: { ephemeral_1h_input_tokens: 4000 },
		});
		await booted.session.setModel(singleModel);
		await booted.session.prompt("establish keeper pin");
		await waitUntil(() => observer.outcomes.length === 1, { label: "ordinary outcome for keeper pin" });

		const ord = observer.outcomes[0];
		assert.equal(ord.kind, "attributed");
		const marker = ord.receipt.account as string;
		const entry = ord.receipt.entry as string;
		const blockTtls = (ord.receipt.block_ttls ?? []) as string[];
		assert.equal(entry, `claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);
		assert.ok(blockTtls.length >= 1, `expected non-empty block_ttls on receipt, got ${JSON.stringify(blockTtls)}`);
		const uniqueTtls = [...new Set(blockTtls)];
		assert.equal(uniqueTtls.length, 1, `expected uniform block_ttls, got ${JSON.stringify(blockTtls)}`);
		const expectedTtl = uniqueTtls[0]!;

		// Hook KeeperPinController against the real provimux:bridge:v5 host
		const bridgeClient = makeFakeKeeperBridgeClient(ext.keeperMod, bus, agentDir);
		sandbox.onCleanup(() => bridgeClient.dispose());
		const provenMap = new Map<string, any>();
		provenMap.set(`provimux/${SINGLE_ALIAS}`, {
			account: marker,
			entry,
			billingMode: ord.receipt.billing_mode,
			receipt: ord.receipt,
			completedAt: ord.completedAt,
		});
		const kpc = new ext.keeperMod.KeeperPinController(bridgeClient, (m: { provider: string; id: string }) =>
			provenMap.get(`${m.provider}/${m.id}`),
		);
		sandbox.onCleanup(() => kpc.disposeAll());

		// 1b. Guarded send WITHOUT Keeper's one-shot permit never leaves the process (0 network hits!)
		const countAnthHits = () => fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" }).length;
		let localBaseFetchCalls = 0;
		const countingFetch: typeof fetch = (input, init) => {
			localBaseFetchCalls += 1;
			return globalThis.fetch(input, init);
		};
		const makeQuote = (ttl: string) => ({
			marker,
			entry,
			lifetime: { value: ttl, seconds: ttl === "1h" ? 3600 : 300 },
		});
		const pinBody = JSON.stringify({
			model: SINGLE_ALIAS,
			max_tokens: 1,
			stream: true,
			system: [{ type: "text", text: "sys", cache_control: { type: "ephemeral", ttl: expectedTtl } }],
			messages: [{ role: "user", content: "warm" }],
		});

		const unregHandle = kpc.createUnregisteredGuardedFetch({
			model: singleModel,
			sessionId,
			baseFetch: countingFetch,
			beforeSend: () => ({ ok: true, quote: makeQuote(expectedTtl) }),
		});
		await assert.rejects(
			() =>
				unregHandle.fetch(`${pmx.baseUrl}/v1/messages`, {
					method: "POST",
					headers: { "content-type": "application/json", "anthropic-version": "2023-06-01" },
					body: pinBody,
				}),
			(err: any) => err?.code === "unregistered",
		);
		assert.equal(localBaseFetchCalls, 0, "unregistered guarded send must make 0 fetch calls");

		const guardedRaw = kpc.guardUnregistered(countingFetch);
		await assert.rejects(
			() =>
				guardedRaw(`${pmx.baseUrl}/v1/provimux/keeper/messages`, {
					method: "POST",
					headers: { "content-type": "application/json" },
					body: pinBody,
				}),
			(err: any) => err?.code === "unregistered",
		);
		assert.equal(localBaseFetchCalls, 0, "guardUnregistered must block raw keeper URL with 0 network hits");

		// 1c. Matching marker/entry/cache -> HTTP 200 via bridge.registerKeeperFetch + terminal provimux_account receipt + 0 ordinary outcomes
		const before200Hits = countAnthHits();
		const before200Outcomes = observer.outcomes.length;
		const handle200 = kpc.prepareGuarded({
			model: singleModel,
			sessionId,
			baseFetch: globalThis.fetch,
			beforeSend: () => ({ ok: true, quote: makeQuote(expectedTtl) }),
		});
		const expectedPinHeader = `${marker}; entry="${entry}"; cache="${expectedTtl}"`;
		const res200 = await handle200.fetch(`${pmx.baseUrl}/v1/messages`, {
			method: "POST",
			headers: { "content-type": "application/json", "anthropic-version": "2023-06-01" },
			body: pinBody,
		});
		assert.equal(
			res200.status,
			200,
			`expected 200 from keeper/messages, got ${res200.status}: ${await res200.clone().text()}`,
		);
		assert.equal(handle200.outcome().pinHeader, expectedPinHeader);
		assert.equal(countAnthHits() - before200Hits, 1);

		const sse200 = parseSseStream(await res200.text());
		for (const ev of sse200) {
			try {
				await handle200.onProviderStreamEvent(JSON.parse(ev.data), singleModel);
			} catch {
				// Ignore non-JSON
			}
		}
		const verified = handle200.verifyReceipt({ stopReason: "stop" }, false);
		assert.deepEqual(verified, { ok: true, marker });
		assert.equal(observer.outcomes.length, before200Outcomes, "guarded keeper send must not emit ordinary outcomes");

		// Second call on consumed one-shot permit fails closed locally (0 network hits)
		const hitsBeforeReplay = countAnthHits();
		await assert.rejects(
			() =>
				handle200.fetch(`${pmx.baseUrl}/v1/messages`, {
					method: "POST",
					headers: { "content-type": "application/json", "anthropic-version": "2023-06-01" },
					body: pinBody,
				}),
			(err: any) => err?.code === "permit_reused",
		);
		assert.equal(countAnthHits(), hitsBeforeReplay, "replayed permit must send 0 network hits");
		handle200.release();

		// 1d. 412 on marker mismatch, entry mismatch, and cache terms mismatch (0 upstream hits, 0 fallback calls to key K!)
		const wrongCache = expectedTtl === "1h" ? "5m" : "1h";
		const mismatchCases = [
			{ label: "wrong marker", pin: `${flipMarker(marker)}; entry="${entry}"; cache="${expectedTtl}"` },
			{ label: "wrong entry", pin: `${marker}; entry="anthropic/${UPSTREAM_CLAUDE_MODEL}"; cache="${expectedTtl}"` },
			{ label: "wrong cache", pin: `${marker}; entry="${entry}"; cache="${wrongCache}"` },
			{ label: "missing cache param", pin: `${marker}; entry="${entry}"` },
		];
		for (const c of mismatchCases) {
			const before = countAnthHits();
			const r = await pmx.request(
				"POST",
				"/v1/provimux/keeper/messages",
				{
					Authorization: `Bearer ${clientKey}`,
					"Content-Type": "application/json",
					"anthropic-version": "2023-06-01",
					"x-session-affinity": sessionId,
					"X-Provimux-Keeper-Pin": c.pin,
				},
				pinBody,
			);
			assert.equal(r.status, 412, `${c.label}: expected 412, got ${r.status}: ${r.body}`);
			assert.equal(countAnthHits() - before, 0, `${c.label}: expected 0 upstream hits on 412`);
			const classified = wireMod.classifyKeeperHttpError(r.status, r.body);
			assert.equal(classified.kind, "pin_refused_412");
			assert.equal(classified.zeroCost, true);
		}

		// 1e. 400 on missing and malformed X-Provimux-Keeper-Pin (0 upstream hits)
		for (const badPin of [undefined, "malformed-pin", `${marker}; bogus="1"`] as const) {
			const before = countAnthHits();
			const hdrs: Record<string, string> = {
				Authorization: `Bearer ${clientKey}`,
				"Content-Type": "application/json",
				"anthropic-version": "2023-06-01",
				"x-session-affinity": sessionId,
			};
			if (badPin !== undefined) hdrs["X-Provimux-Keeper-Pin"] = badPin;
			const r = await pmx.request("POST", "/v1/provimux/keeper/messages", hdrs, pinBody);
			assert.equal(r.status, 400, `pin=${String(badPin)}: expected 400, got ${r.status}: ${r.body}`);
			assert.equal(countAnthHits() - before, 0, `pin=${String(badPin)}: expected 0 upstream hits on 400`);
			const classified = wireMod.classifyKeeperHttpError(r.status, r.body);
			assert.equal(classified.kind, "pin_rejected_400");
		}

		// 1f. Pooled / multi-model alias always refused (never pinned, 0 requests sent)
		const pooledRoute = bridgeClient.getModelRoute(POOLED_ALIAS);
		assert.ok(pooledRoute, "expected route view for pooled alias");
		provenMap.set(`provimux/${POOLED_ALIAS}`, {
			account: marker,
			entry,
			billingMode: "included",
			receipt: ord.receipt,
			completedAt: ord.completedAt,
		});
		const pooledElig = kpc.eligibility(pooledModel);
		assert.equal(pooledElig.mode, "guarded_responses");
		assert.equal(
			pooledElig.ok,
			false,
			`pooled alias must NEVER be eligible for keeper-pin: ${JSON.stringify(pooledElig)}`,
		);
		assert.match(pooledElig.reason, /multi-model alias/);

		const anthBeforePooled = countAnthHits();
		const oaiBeforePooled = fake.getRequests({ host: "api.openai.com" }).length;
		const fetchBeforePooled = localBaseFetchCalls;
		const pooledHandle = kpc.prepareGuarded({
			model: pooledModel,
			sessionId,
			baseFetch: countingFetch,
			beforeSend: () => ({ ok: true, quote: makeQuote(expectedTtl) }),
		});
		await assert.rejects(
			() =>
				pooledHandle.fetch(`${pmx.baseUrl}/backend-api/codex/responses`, {
					method: "POST",
					headers: { "content-type": "application/json" },
					body: JSON.stringify({ model: POOLED_ALIAS, input: "warm", stream: true }),
				}),
			(err: any) => err?.code === "ineligible",
		);
		pooledHandle.release();
		assert.equal(pooledHandle.outcome().sent, false, "ineligible pooled alias must never mark sent=true");
		assert.equal(pooledHandle.outcome().blockedCode, "ineligible");
		assert.equal(localBaseFetchCalls - fetchBeforePooled, 0, "ineligible pooled alias must send 0 HTTP requests");
		assert.equal(countAnthHits() - anthBeforePooled, 0, "ineligible pooled alias must send 0 Anthropic hits");
		assert.equal(
			fake.getRequests({ host: "api.openai.com" }).length - oaiBeforePooled,
			0,
			"ineligible pooled alias must send 0 OpenAI hits",
		);

		// 1g. Eligible HTTP Responses warming ("unpinned_responses") preserved without publishing ordinary turn outcomes
		fake.setOpenAIDefault({ text: "resp-warm-ok", inputTokens: 20, outputTokens: 2, cachedTokens: 10 });
		const capsNow = bridgeClient.getCapabilities();
		const respElig = kpc.eligibility(respModel);
		if (capsNow?.keeperPinFormats?.includes("responses")) {
			assert.equal(respElig.mode, "guarded_responses");
			assert.equal(respElig.ok, false);
			assert.match(respElig.reason, /no confirmed ordinary Provimux answer/);
			assert.deepEqual(
				eligMod.checkGuardedEligibility(
					respModel,
					{
						providerId: () => bridgeClient.providerId(),
						getCapabilities: () => ({ ...capsNow, keeperPinFormats: ["messages"] }),
						getModelRoute: (id: string) => bridgeClient.getModelRoute(id),
					},
					undefined,
				),
				{ mode: "unpinned_responses" },
			);
		} else {
			assert.deepEqual(respElig, { mode: "unpinned_responses" });
		}

		const beforeRespOutcomes = observer.outcomes.length;
		const respGuard = kpc.prepareResponses(globalThis.fetch);
		try {
			const warmMsg = await booted.modelRuntime
				.streamSimple(
					respModel,
					{
						systemPrompt: "sys",
						messages: [{ role: "user", content: [{ type: "text", text: "warm" }], timestamp: Date.now() }],
					},
					{ maxTokens: 1, sessionId: "e2e-resp-warm", fetch: respGuard.fetch },
				)
				.result();
			assert.notEqual(warmMsg.stopReason, "error", `unpinned_responses failed: ${warmMsg.errorMessage}`);
		} finally {
			respGuard.release();
		}
		await new Promise((r) => setTimeout(r, 100));
		assert.equal(
			observer.outcomes.length,
			beforeRespOutcomes,
			"unpinned_responses warming must NOT publish ordinary turn outcomes",
		);
		assert.ok(
			fake.getRequests({ host: "api.openai.com", path: "/v1/responses", method: "POST" }).length >= 1,
			"expected unpinned_responses to hit api.openai.com/v1/responses via provimux",
		);

		// 1h. After provimux restart with the same kv.db, prior keeper-pin MUST return 412 with 0 upstream/fallback hits!
		await pmx.restart();
		await pmx.waitForReadingsState("held");
		const beforeRestartPin = countAnthHits();
		const afterRestartHandle = kpc.prepareGuarded({
			model: singleModel,
			sessionId,
			baseFetch: globalThis.fetch,
			beforeSend: () => ({ ok: true, quote: makeQuote(expectedTtl) }),
		});
		const afterRestartRes = await afterRestartHandle.fetch(`${pmx.baseUrl}/v1/messages`, {
			method: "POST",
			headers: { "content-type": "application/json", "anthropic-version": "2023-06-01" },
			body: pinBody,
		});
		afterRestartHandle.release();
		assert.equal(
			afterRestartRes.status,
			412,
			`expected 412 after provimux restart with same kv.db, got ${afterRestartRes.status}`,
		);
		assert.equal(afterRestartHandle.outcome().httpRefusal?.kind, "pin_refused_412");
		assert.equal(afterRestartHandle.outcome().httpRefusal?.zeroCost, true);
		assert.equal(countAnthHits() - beforeRestartPin, 0, "0 upstream calls allowed on post-restart 412");

		// Confirm fallback API key K was NEVER touched across the entire test!
		const fallbackHits = fake
			.getRequests({ host: "api.anthropic.com" })
			.filter((r) => r.headers["x-api-key"] === fallbackKey);
		assert.equal(fallbackHits.length, 0, "fallback API key K must never receive keeper-pin calls");
	} finally {
		await sandbox.dispose();
	}
});

for (const order of ["gateway-first", "keeper-first"] as const) {
	test(`[PSE-09] 2. full guarded cached compaction with both extensions hooked (${order})`, async () => {
		assertInsideContainer();
		const sandbox = createSandbox(`pi-e2e-compact-${order}-`);
		try {
			const artifacts = resolveArtifacts();
			const site = await startSiteProcess({ siteDir: artifacts.siteDir });
			sandbox.onCleanup(() => site.stop());
			const fake = await startTlsFake({ siteOrigin: site.origin });
			sandbox.onCleanup(() => fake.stop());

			const clientKey = ["pmx", "e2e", "cmp", "key01"].join("-");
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

			// Spy on requests to provimux to confirm compaction hits /v1/provimux/keeper/messages with X-Provimux-Keeper-Pin
			const keeperUrls: Array<{ url: string; pin: string | null }> = [];
			const origFetch = globalThis.fetch;
			globalThis.fetch = (async (input: Parameters<typeof fetch>[0], init?: RequestInit) => {
				const url = input instanceof Request ? input.url : input instanceof URL ? input.href : String(input);
				if (url.includes("/v1/provimux/keeper/messages")) {
					const h = new Headers(input instanceof Request ? input.headers : undefined);
					if (init?.headers) {
						for (const [k, v] of new Headers(init.headers)) h.set(k, v);
					}
					keeperUrls.push({ url, pin: h.get("x-provimux-keeper-pin") });
				}
				return origFetch(input, init);
			}) as typeof fetch;
			sandbox.onCleanup(() => {
				globalThis.fetch = origFetch;
			});

			const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
			const agentDir = sandbox.makeSubdir("agent");
			writeProvimuxConfig(agentDir, { baseUrl: pmx.baseUrl, apiKey: clientKey });
			writePiSettings(agentDir, {
				cacheWarming: "off",
				compaction: { enabled: true, keepRecentTokens: 1, reserveTokens: 16_384 },
				cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
			});

			const compactEvents: Array<{ fromExtension: boolean; summary: string }> = [];
			const compactObserver = (pi: any) => {
				pi.on("session_compact", (ev: any) => {
					compactEvents.push({
						fromExtension: Boolean(ev.fromExtension),
						summary: String(ev.compactionEntry?.summary ?? ""),
					});
				});
			};
			const observer = createBridgeObserver({ agentDir });
			const factories =
				order === "gateway-first"
					? [
							ext.createProvimuxExtension({ agentDir }),
							ext.createCacheKeeperExtension({ agentDir }),
							observer.factory,
							compactObserver,
						]
					: [
							ext.createCacheKeeperExtension({ agentDir }),
							ext.createProvimuxExtension({ agentDir }),
							observer.factory,
							compactObserver,
						];

			const booted = await bootPiSession({
				cwd: sandbox.workDir,
				agentDir,
				sessionId: `e2e-compact-${order}`,
				hasUI: true,
				extensionFactories: factories,
			});
			sandbox.onCleanup(() => booted.shutdown());
			assert.deepEqual(booted.loadErrors, []);
			assert.deepEqual(booted.extensionErrors, []);

			const model = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS)!;
			await booted.session.setModel(model);

			// Two ordinary turns with substantial text so Pi selects a clean cut point with kept text
			const filler = "alpha beta gamma delta ".repeat(40);
			fake.enqueueAnthropicResponse(
				{
					billingMode: "included",
					text: `first answer ${filler}`,
					inputTokens: 120,
					outputTokens: 60,
					cacheCreationInputTokens: 5000,
					cacheCreation: { ephemeral_1h_input_tokens: 5000 },
				},
				{
					billingMode: "included",
					text: `second answer ${filler}`,
					inputTokens: 140,
					outputTokens: 60,
					cacheReadInputTokens: 5000,
					cacheCreationInputTokens: 400,
					cacheCreation: { ephemeral_1h_input_tokens: 400 },
				},
				{
					billingMode: "included",
					text: `CACHED_COMPACTION_SUMMARY_${order}`,
					inputTokens: 80,
					outputTokens: 40,
					cacheReadInputTokens: 5400,
				},
			);

			await booted.session.prompt(`First user turn discussing architecture: ${filler}`);
			await booted.session.prompt(`Second user turn to keep in context: ${filler}`);
			await waitUntil(() => observer.outcomes.length === 2, { label: "2 attributed outcomes before compact" });
			const lastMarker = observer.outcomes[1].receipt.account as string;

			const beforeCompactOutcomes = observer.outcomes.length;
			const result = await booted.session.compact();
			assert.match(result.summary, new RegExp(`CACHED_COMPACTION_SUMMARY_${order}`));
			assert.equal(compactEvents.length, 1, "expected 1 session_compact event");
			assert.equal(
				compactEvents[0]!.fromExtension,
				true,
				`expected cached compaction handled by pi-cache-keeper in ${order}`,
			);
			assert.equal(
				keeperUrls.length,
				1,
				`expected exactly 1 guarded POST /v1/provimux/keeper/messages during cached compaction (${order})`,
			);
			assert.ok(
				keeperUrls[0]!.pin?.startsWith(`${lastMarker}; entry="claude-subscription/${UPSTREAM_CLAUDE_MODEL}"; cache="`),
				`unexpected X-Provimux-Keeper-Pin header: ${String(keeperUrls[0]!.pin)}`,
			);
			assert.equal(
				observer.outcomes.length,
				beforeCompactOutcomes,
				"guarded cached compaction must not publish an ordinary turn outcome",
			);
			assert.deepEqual(booted.extensionErrors, []);
		} finally {
			await sandbox.dispose();
		}
	});
}
