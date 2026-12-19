import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import {
	buildDefaultClaudePool,
	makeSyntheticClaudeAccessToken,
	makeSyntheticClaudeApiKey,
	makeSyntheticClaudeRefreshToken,
	makeSyntheticCodexToken,
	startProvimuxProcess,
} from "../src/fixtures/provimux-proc.ts";
import { startSiteProcess } from "../src/fixtures/site-proc.ts";
import { type RecordedHttpRequest, startTlsFake } from "../src/fixtures/tls-fake.ts";
import { buildPiCliArgs, resolvePiCliPath } from "../src/harness/pack.ts";
import {
	bootPiSession,
	createBridgeObserver,
	DEFAULT_SYSTEM_PROMPT,
	makeSyntheticCodexJwt,
	makeSyntheticKey,
	resolveArtifacts,
	unpackAndLoadExtensions,
	waitUntil,
	writeCredentialsFile,
	writePiSettings,
	writeProvimuxConfig,
} from "../src/harness/pi-session.ts";
import { assertInsideContainer, createSandbox, getPdevSource, resolvePreloadPath } from "../src/harness/sandbox.ts";

const UPSTREAM_CLAUDE_MODEL = "claude-sonnet-5-5";
const SINGLE_ALIAS = "claude-sonnet-4-6";

const DIRECT_VENDOR_HOSTS = [
	"api.anthropic.com",
	"api.openai.com",
	"chatgpt.com",
	"generativelanguage.googleapis.com",
	"openrouter.ai",
	"ai-gateway.vercel.sh",
] as const;

function headerEntries(headers: Record<string, string | string[] | undefined>): Array<[string, string]> {
	const out: Array<[string, string]> = [];
	for (const [k, v] of Object.entries(headers)) {
		if (v === undefined) continue;
		out.push([k.toLowerCase(), Array.isArray(v) ? v.join(", ") : v]);
	}
	return out;
}

function assertNoProvimuxBleed(req: RecordedHttpRequest, provimuxClientKey: string): void {
	for (const [k, v] of headerEntries(req.headers)) {
		assert.equal(
			k.startsWith("x-provimux-"),
			false,
			`Unexpected Provimux header "${k}" leaked to direct host ${req.host}${req.path}`,
		);
		assert.equal(
			v.includes(provimuxClientKey),
			false,
			`Provimux client key leaked in header "${k}" to direct host ${req.host}${req.path}`,
		);
	}
	assert.equal(
		req.bodyText.includes(provimuxClientKey),
		false,
		`Provimux client key leaked in body to direct host ${req.host}${req.path}`,
	);
}

function assertNoDirectKeyBleed(textOrHeaders: string, directSecrets: readonly string[], label: string): void {
	for (const secret of directSecrets) {
		assert.equal(textOrHeaders.includes(secret), false, `Direct credential leaked into ${label}`);
	}
}

function buildDirectSecrets() {
	return {
		anthropicKey: makeSyntheticClaudeApiKey("direct-anth"),
		anthropicOAuthAccess: makeSyntheticClaudeAccessToken("direct-anth-oa"),
		anthropicOAuthRefresh: makeSyntheticClaudeRefreshToken("direct-anth-oa"),
		openaiKey: makeSyntheticKey("oa-direct", "openai"),
		codexJwt: makeSyntheticCodexJwt("acct_e2e_direct_codex"),
		codexRefresh: makeSyntheticCodexToken("rt", "direct-codex"),
		googleKey: makeSyntheticKey("gm-direct", "google"),
		openrouterKey: makeSyntheticKey("or-direct", "openrouter"),
		vercelKey: makeSyntheticKey("vc-direct", "vercel"),
		provimuxClientKey: ["pmx", "e2e", "mixed", "key01"].join("-"),
	};
}

function directCredentialEntries(secrets: ReturnType<typeof buildDirectSecrets>, anthropicMode: "api_key" | "oauth") {
	const farFuture = Date.now() + 86_400_000;
	return {
		anthropic:
			anthropicMode === "oauth"
				? {
						type: "oauth",
						access: secrets.anthropicOAuthAccess,
						refresh: secrets.anthropicOAuthRefresh,
						expires: farFuture,
					}
				: { type: "api_key", key: secrets.anthropicKey },
		openai: { type: "api_key", key: secrets.openaiKey },
		"openai-codex": {
			type: "oauth",
			access: secrets.codexJwt,
			refresh: secrets.codexRefresh,
			expires: farFuture,
		},
		google: { type: "api_key", key: secrets.googleKey },
		openrouter: { type: "api_key", key: secrets.openrouterKey },
		"vercel-ai-gateway": { type: "api_key", key: secrets.vercelKey },
	};
}

test("[PSE-06] 1. mixed Provimux + direct vendor accounts at default URLs: zero key/header bleed & clean mid-session switching", async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");

	const sandbox = createSandbox("pi-e2e-mixed-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const secrets = buildDirectSecrets();
		const allDirectSecrets = [
			secrets.anthropicKey,
			secrets.anthropicOAuthAccess,
			secrets.anthropicOAuthRefresh,
			secrets.openaiKey,
			secrets.codexJwt,
			secrets.codexRefresh,
			secrets.googleKey,
			secrets.openrouterKey,
			secrets.vercelKey,
		];

		const pool = buildDefaultClaudePool({
			upstreamModel: UPSTREAM_CLAUDE_MODEL,
			singleAlias: SINGLE_ALIAS,
		});
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [secrets.provimuxClientKey],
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
		const fixedCwd = sandbox.makeSubdir("fixed-cwd");

		// Spy on outgoing requests to Provimux to ensure zero direct-vendor credentials leak to the gateway.
		const pmxCapturedAuth: string[] = [];
		const origFetch = globalThis.fetch;
		globalThis.fetch = (async (input: Parameters<typeof fetch>[0], init?: RequestInit) => {
			const url = input instanceof Request ? input.url : input instanceof URL ? input.href : String(input);
			if (url.startsWith(pmx.baseUrl)) {
				const h = new Headers(input instanceof Request ? input.headers : undefined);
				if (init?.headers) {
					for (const [k, v] of new Headers(init.headers)) h.set(k, v);
				}
				const serialized = JSON.stringify(Object.fromEntries(h.entries()));
				pmxCapturedAuth.push(serialized);
				assertNoDirectKeyBleed(serialized, allDirectSecrets, `Provimux request headers (${url})`);
				if (typeof init?.body === "string") {
					assertNoDirectKeyBleed(init.body, allDirectSecrets, `Provimux request body (${url})`);
				}
			}
			return origFetch(input, init);
		}) as typeof fetch;
		sandbox.onCleanup(() => {
			globalThis.fetch = origFetch;
		});

		fake.setAnthropicDefault({
			billingMode: "included",
			text: "ok-anth",
			inputTokens: 40,
			outputTokens: 6,
			cacheCreationInputTokens: 200,
		});
		fake.setOpenAIDefault({ text: "ok-openai", inputTokens: 30, outputTokens: 5 });
		fake.setCodexHttpDefault({ text: "ok-codex-http", inputTokens: 30, outputTokens: 5 });
		fake.setCodexWsDefault({ mode: "codex", text: "ok-codex-ws", inputTokens: 30, outputTokens: 5 });
		fake.setGeminiDefault({ text: "ok-google", promptTokenCount: 25, candidatesTokenCount: 5 });
		fake.setOpenRouterDefault({ text: "ok-openrouter", promptTokens: 25, completionTokens: 5 });
		fake.setVercelDefault({ text: "ok-vercel", inputTokens: 25, outputTokens: 5 });

		// Paired extensions with Anthropic API key mode + all 5 other direct providers + mid-session switching
		const agentDir = sandbox.makeSubdir("agent-paired");
		writeProvimuxConfig(agentDir, { baseUrl: pmx.baseUrl, apiKey: secrets.provimuxClientKey });
		writeCredentialsFile(agentDir, directCredentialEntries(secrets, "api_key"));
		writePiSettings(agentDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "short", modelData: false, keepWarmMinutes: 0 },
		});

		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: fixedCwd,
			agentDir,
			sessionId: "e2e-mixed-sess-01",
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir }),
				ext.createCacheKeeperExtension({ agentDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => booted.shutdown());
		assert.deepEqual(booted.loadErrors, []);
		assert.deepEqual(booted.extensionErrors, []);

		const pmxModel = booted.modelRuntime.getModel("provimux", SINGLE_ALIAS);
		const anthModel = booted.modelRuntime.getModel("anthropic", UPSTREAM_CLAUDE_MODEL);
		const openaiModel = booted.modelRuntime.getModel("openai", "gpt-6-astra");
		const codexModel = booted.modelRuntime.getModel("openai-codex", "gpt-6-astra");
		const googleModel = booted.modelRuntime.getModel("google", "gemini-3.1-flash-lite");
		const openrouterModel =
			booted.modelRuntime.getModel("openrouter", "anthropic/claude-fable-5.2") ??
			booted.modelRuntime.getModels("openrouter")[0];
		const vercelModel = booted.modelRuntime.getModel("vercel-ai-gateway", "anthropic/claude-sonnet-5.5");

		assert.ok(pmxModel, "expected provimux virtual alias registered");
		assert.ok(anthModel && anthModel.baseUrl === "https://api.anthropic.com");
		assert.ok(openaiModel && openaiModel.baseUrl === "https://api.openai.com/v1");
		assert.ok(codexModel && codexModel.baseUrl === "https://chatgpt.com/backend-api");
		assert.ok(googleModel);
		assert.ok(googleModel.baseUrl.startsWith("https://generativelanguage.googleapis.com"));
		assert.ok(openrouterModel);
		assert.ok(openrouterModel.baseUrl.startsWith("https://openrouter.ai/api"));
		assert.ok(vercelModel && vercelModel.baseUrl === "https://ai-gateway.vercel.sh");
		assert.equal(vercelModel.api, "anthropic-messages");

		fake.clearRecordings();

		// Switch cleanly across Provimux -> all 6 direct vendor accounts -> back to Provimux
		const sequence: Array<{ label: string; model: NonNullable<typeof anthModel>; expectedHost: string }> = [
			{ label: "provimux-1", model: pmxModel, expectedHost: "api.anthropic.com" },
			{ label: "direct-anthropic-apikey", model: anthModel, expectedHost: "api.anthropic.com" },
			{ label: "direct-openai", model: openaiModel, expectedHost: "api.openai.com" },
			{ label: "direct-codex", model: codexModel, expectedHost: "chatgpt.com" },
			{ label: "direct-google", model: googleModel, expectedHost: "generativelanguage.googleapis.com" },
			{ label: "direct-openrouter", model: openrouterModel, expectedHost: "openrouter.ai" },
			{ label: "direct-vercel", model: vercelModel, expectedHost: "ai-gateway.vercel.sh" },
			{ label: "provimux-2", model: pmxModel, expectedHost: "api.anthropic.com" },
		];

		for (const step of sequence) {
			const beforeHttp = fake.getRequests({ host: step.expectedHost }).length;
			const beforeWs = step.expectedHost === "chatgpt.com" ? fake.getWsFrames().length : 0;
			await booted.session.setModel(step.model);
			await booted.session.prompt(`hello from ${step.label}`);
			const afterHttp = fake.getRequests({ host: step.expectedHost }).length;
			const afterWs = step.expectedHost === "chatgpt.com" ? fake.getWsFrames().length : 0;
			assert.ok(
				afterHttp > beforeHttp || afterWs > beforeWs,
				`expected traffic on ${step.expectedHost} for ${step.label}`,
			);
		}

		// Verify direct Anthropic request used direct API key (not Provimux synthetic OAuth)
		const anthReqs = fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" });
		assert.equal(anthReqs.length, 3, "expected 2 provimux + 1 direct anthropic requests");
		assert.equal(anthReqs[1]?.headers["x-api-key"], secrets.anthropicKey);
		// Every request reaching vendor hosts must have zero Provimux header / client-key bleed.
		for (const host of DIRECT_VENDOR_HOSTS) {
			for (const req of fake.getRequests({ host })) {
				assertNoProvimuxBleed(req, secrets.provimuxClientKey);
				assert.equal(req.decodeError, null, `request decode error on ${host}: ${req.decodeError}`);
			}
		}
		for (const conn of fake.getWsConnections()) {
			for (const [k, v] of headerEntries(conn.headers)) {
				assert.equal(k.startsWith("x-provimux-"), false, `X-Provimux header leaked on WS to ${conn.host}`);
				assert.equal(v.includes(secrets.provimuxClientKey), false, `Provimux key leaked on WS to ${conn.host}`);
			}
		}
		assert.ok(pmxCapturedAuth.length >= 2, "expected direct requests to local Provimux gateway");
		// Verify attributed outcomes arrived only for the 2 Provimux turns (never direct turns)
		await waitUntil(() => observer.outcomes.length >= 2, { label: "2 provimux outcomes" });
		assert.equal(observer.outcomes.length, 2);
		for (const ev of observer.outcomes) {
			assert.equal(ev.providerId, "provimux");
			assert.equal(ev.kind, "attributed");
		}

		// Also verify direct Anthropic with synthetic OAuth credential at default URL
		const oauthDir = sandbox.makeSubdir("agent-anth-oauth");
		writeProvimuxConfig(oauthDir, { baseUrl: pmx.baseUrl, apiKey: secrets.provimuxClientKey });
		writeCredentialsFile(oauthDir, directCredentialEntries(secrets, "oauth"));
		writePiSettings(oauthDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "short", modelData: false, keepWarmMinutes: 0 },
		});
		const oauthBoot = await bootPiSession({
			cwd: fixedCwd,
			agentDir: oauthDir,
			sessionId: "e2e-mixed-oauth-01",
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir: oauthDir }),
				ext.createCacheKeeperExtension({ agentDir: oauthDir }),
			],
		});
		sandbox.onCleanup(() => oauthBoot.shutdown());
		fake.clearRecordings();
		const oauthAnth = oauthBoot.modelRuntime.getModel("anthropic", UPSTREAM_CLAUDE_MODEL)!;
		await oauthBoot.session.setModel(oauthAnth);
		await oauthBoot.session.prompt("oauth direct check");
		const oauthReqs = fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" });
		assert.equal(oauthReqs.length, 1);
		assert.equal(oauthReqs[0]?.headers.authorization, `Bearer ${secrets.anthropicOAuthAccess}`);
		assertNoProvimuxBleed(oauthReqs[0]!, secrets.provimuxClientKey);
		assert.deepEqual(fake.getTlsErrors(), []);
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-06] 2. byte-identical decoded request bodies across bare Pi, standalone pi-provimux, standalone Keeper, and paired", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-bytes-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const secrets = buildDirectSecrets();
		const pool = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [secrets.provimuxClientKey],
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const fixedCwd = sandbox.makeSubdir("fixed-cwd");
		const fixedSessionId = "00000000-0000-4000-8000-00000000b7e5";
		const fixedPrompt = "Return pong identically.";

		const modes = ["bare", "standalone-provimux", "standalone-keeper", "paired"] as const;
		const captured = new Map<string, Record<string, Buffer>>();

		for (const mode of modes) {
			const agentDir = sandbox.makeSubdir(`agent-${mode}`);
			writeCredentialsFile(agentDir, directCredentialEntries(secrets, "api_key"));
			if (mode === "standalone-provimux" || mode === "paired") {
				writeProvimuxConfig(agentDir, { baseUrl: pmx.baseUrl, apiKey: secrets.provimuxClientKey });
			}
			// Keep retention "short" and modelData false so nothing is intentionally changed in direct bodies.
			writePiSettings(agentDir, {
				cacheWarming: "off",
				cacheKeeper: { cacheRetention: "short", modelData: false, keepWarmMinutes: 0 },
			});
			const factories =
				mode === "bare"
					? []
					: mode === "standalone-provimux"
						? [ext.createProvimuxExtension({ agentDir })]
						: mode === "standalone-keeper"
							? [ext.createCacheKeeperExtension({ agentDir })]
							: [ext.createProvimuxExtension({ agentDir }), ext.createCacheKeeperExtension({ agentDir })];

			const perProvider: Record<string, Buffer> = {};
			const targets = [
				{ key: "anthropic", provider: "anthropic", modelId: UPSTREAM_CLAUDE_MODEL, host: "api.anthropic.com" },
				{ key: "openai", provider: "openai", modelId: "gpt-6-astra", host: "api.openai.com" },
				{ key: "codex", provider: "openai-codex", modelId: "gpt-6-astra", host: "chatgpt.com" },
				{
					key: "vercel",
					provider: "vercel-ai-gateway",
					modelId: "anthropic/claude-sonnet-5.5",
					host: "ai-gateway.vercel.sh",
				},
			] as const;

			for (const t of targets) {
				fake.clearRecordings();
				const boot = await bootPiSession({
					cwd: fixedCwd,
					agentDir,
					sessionId: fixedSessionId,
					systemPrompt: DEFAULT_SYSTEM_PROMPT,
					extensionFactories: factories,
					settings: {
						cacheWarming: "off",
						transport: "sse",
						cacheKeeper: { cacheRetention: "short", modelData: false, keepWarmMinutes: 0 },
					},
				});
				try {
					const m = boot.modelRuntime.getModel(t.provider, t.modelId)!;
					assert.ok(m, `missing ${t.provider}/${t.modelId}`);
					await boot.session.setModel(m);
					await boot.session.prompt(fixedPrompt);
					const reqs = fake.getRequests({ host: t.host, method: "POST" });
					if (reqs.length > 0) {
						assert.equal(reqs[0]!.decodeError, null, `decodeError for ${mode}/${t.key}`);
						perProvider[t.key] = Buffer.from(reqs[0]!.decodedBody);
					} else {
						const inbound = fake.getWsFrames().filter((f) => f.direction === "inbound");
						assert.ok(inbound.length >= 1, `expected HTTP or WS frame for ${mode}/${t.key}`);
						perProvider[t.key] = Buffer.from(inbound[0]!.text, "utf8");
					}
				} finally {
					await boot.shutdown();
				}
			}
			captured.set(mode, perProvider);
		}

		const baseline = captured.get("bare")!;
		for (const mode of ["standalone-provimux", "standalone-keeper", "paired"] as const) {
			const current = captured.get(mode)!;
			for (const key of Object.keys(baseline)) {
				assert.equal(
					Buffer.compare(current[key]!, baseline[key]!),
					0,
					`Decoded request body for ${key} drifted in mode "${mode}":\nbare:    ${baseline[key]!.toString("utf8")}\ncurrent: ${current[key]!.toString("utf8")}`,
				);
			}
		}
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-06] 3. pi-cache-keeper models.json modelOverrides sync preserves unrelated custom providers and file mode", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-overrides-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const secrets = buildDirectSecrets();
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-sync");
		writeCredentialsFile(agentDir, {
			anthropic: { type: "api_key", key: secrets.anthropicKey },
			openai: { type: "api_key", key: secrets.openaiKey },
		});

		// Seed models.json with an unrelated custom provider and a distinct file mode (0640)
		const modelsJsonPath = path.join(agentDir, "models.json");
		const customProvider = {
			baseUrl: "http://127.0.0.1:19999/v1",
			api: "openai-completions",
			apiKey: ["custom", "provider", "key", "01"].join("-"),
			models: [{ id: "my-local-model", name: "My Local Model" }],
		};
		fs.writeFileSync(
			modelsJsonPath,
			`${JSON.stringify({ providers: { "my-custom-provider": customProvider } }, null, 2)}\n`,
			{ mode: 0o640 },
		);
		fs.chmodSync(modelsJsonPath, 0o640);

		writePiSettings(agentDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});

		const boot = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			extensionFactories: [ext.createCacheKeeperExtension({ agentDir })],
			hasUI: true,
		});
		sandbox.onCleanup(() => boot.shutdown());

		const keeperCachePath = path.join(agentDir, "tmp", "cache-keeper-readings.json");
		await waitUntil(() => fs.existsSync(keeperCachePath), {
			timeoutMs: 10_000,
			label: "standalone keeper cache write",
		});

		// Wait briefly for refreshData to finish writing models.json if any override changed.
		await new Promise((r) => setTimeout(r, 150));

		const updated = JSON.parse(fs.readFileSync(modelsJsonPath, "utf8")) as {
			providers: Record<string, any>;
		};
		assert.deepEqual(
			updated.providers["my-custom-provider"],
			customProvider,
			"unrelated custom provider must not be clobbered",
		);
		assert.equal(fs.statSync(modelsJsonPath).mode & 0o777, 0o640, "models.json file mode must be preserved");
		// Verify standalone sync wrote no baseUrl overrides onto direct providers
		for (const directProv of ["anthropic", "openai"]) {
			const entry = updated.providers[directProv];
			if (entry) {
				assert.equal(entry.baseUrl, undefined, `must not inject baseUrl override for direct provider ${directProv}`);
				assert.ok(
					entry.modelOverrides && typeof entry.modelOverrides === "object",
					`expected modelOverrides object when ${directProv} is updated`,
				);
			}
		}
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-06] 4. dedicated cacheWarming='idle' test verifies cache_warming_decision ownership", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-warm-own-");
	const prevRetention = process.env.PI_CACHE_RETENTION;
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const secrets = buildDirectSecrets();
		const pool = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [secrets.provimuxClientKey],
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
		fake.setAnthropicDefault({
			billingMode: "included",
			text: "cached-reply",
			inputTokens: 100,
			outputTokens: 12,
			cacheCreationInputTokens: 4000,
			cacheReadInputTokens: 0,
			cacheCreation: { ephemeral_1h_input_tokens: 4000 },
		});

		// Case A: keepWarmMinutes = 60 -> Keeper owns the idle period and answers { action: "stop" } to Pi's warmer
		const dirOwned = sandbox.makeSubdir("agent-warm-owned");
		writeProvimuxConfig(dirOwned, { baseUrl: pmx.baseUrl, apiKey: secrets.provimuxClientKey });
		writeCredentialsFile(dirOwned, { anthropic: { type: "api_key", key: secrets.anthropicKey } });
		writePiSettings(dirOwned, {
			cacheWarming: "idle",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 60 },
		});
		const bootOwned = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir: dirOwned,
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir: dirOwned }),
				ext.createCacheKeeperExtension({ agentDir: dirOwned }),
			],
		});
		sandbox.onCleanup(() => bootOwned.shutdown());

		const anthOwned = bootOwned.modelRuntime.getModel("anthropic", UPSTREAM_CLAUDE_MODEL)!;
		// Pi's own anthropic model reads providers.dev through Keeper's own client, paired or not.
		await waitUntil(() => fs.existsSync(path.join(dirOwned, "tmp", "cache-keeper-readings.json")), {
			label: "Keeper's own readings for the direct anthropic model",
		});
		await bootOwned.session.setModel(anthOwned);
		await bootOwned.session.prompt("prime cache for keeper ownership");
		// Ensure agent_settled fired
		await new Promise((r) => setTimeout(r, 50));

		const runnerOwned = (bootOwned.session as any)._extensionRunner;
		const decisionOwned = await runnerOwned.emitCacheWarmingDecision({
			type: "cache_warming_decision",
			action: "warm",
			warmCost: 0.001,
			missCost: 0.01,
			continuationProbability: 0.8,
		});
		assert.equal(
			decisionOwned,
			"stop",
			`expected Keeper to take ownership and stop Pi's idle warmer (got ${JSON.stringify(decisionOwned)})`,
		);

		// Case B: keepWarmMinutes = 0 -> Keeper declines the idle period. It leaves idle warming to Pi only where Pi's
		// warmer times its refreshes by the tier of the cache in use (the 1h write here): PI_CACHE_RETENTION="long".
		// With it unset, Pi times by the 5m tier and Keeper tells it to stop.
		const dirPi = sandbox.makeSubdir("agent-warm-pi");
		writeProvimuxConfig(dirPi, { baseUrl: pmx.baseUrl, apiKey: secrets.provimuxClientKey });
		writeCredentialsFile(dirPi, { anthropic: { type: "api_key", key: secrets.anthropicKey } });
		writePiSettings(dirPi, {
			cacheWarming: "idle",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});
		const bootPi = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir: dirPi,
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir: dirPi }),
				ext.createCacheKeeperExtension({ agentDir: dirPi }),
			],
		});
		sandbox.onCleanup(() => bootPi.shutdown());

		const anthPi = bootPi.modelRuntime.getModel("anthropic", UPSTREAM_CLAUDE_MODEL)!;
		await bootPi.session.setModel(anthPi);
		await bootPi.session.prompt("prime cache with keeper off");
		await new Promise((r) => setTimeout(r, 50));

		const runnerPi = (bootPi.session as any)._extensionRunner;
		const askPi = () =>
			runnerPi.emitCacheWarmingDecision({
				type: "cache_warming_decision",
				action: "warm",
				warmCost: 0.001,
				missCost: 0.01,
				continuationProbability: 0.8,
			});
		// Asked first: a stop latches nothing, while a warm answer records Pi's refresh.
		delete process.env.PI_CACHE_RETENTION;
		const decisionMismatched = await askPi();
		assert.equal(
			decisionMismatched,
			"stop",
			`expected Keeper with keepWarmMinutes=0 to stop Pi's warmer timing the 5m tier on a 1h cache (got ${JSON.stringify(decisionMismatched)})`,
		);
		process.env.PI_CACHE_RETENTION = "long";
		const decisionMatching = await askPi();
		assert.equal(
			decisionMatching,
			"warm",
			`expected Keeper with keepWarmMinutes=0 to leave idle warming to Pi timing the 1h tier (got ${JSON.stringify(decisionMatching)})`,
		);
	} finally {
		if (prevRetention === undefined) delete process.env.PI_CACHE_RETENTION;
		else process.env.PI_CACHE_RETENTION = prevRetention;
		await sandbox.dispose();
	}
});

test("[PSE-06] 5. real Pi cli.js subprocess smoke run loads unpacked tarball directories outside node_modules", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-cli-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const secrets = buildDirectSecrets();
		const pool = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [secrets.provimuxClientKey],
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
		assert.equal(ext.gateway.dir.includes("node_modules"), false);
		assert.equal(ext.keeper.dir.includes("node_modules"), false);

		writeProvimuxConfig(sandbox.agentDir, { baseUrl: pmx.baseUrl, apiKey: secrets.provimuxClientKey });
		writePiSettings(sandbox.agentDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "short", modelData: false, keepWarmMinutes: 0 },
		});

		fake.setAnthropicDefault({ billingMode: "included", text: "cli-smoke-pong" });
		const netLogPath = path.join(sandbox.workDir, "cli-net.jsonl");
		const cliPath = resolvePiCliPath();
		const args = buildPiCliArgs({
			cliPath,
			preloadPath: resolvePreloadPath(),
			extensionDirs: [ext.gateway.dir, ext.keeper.dir],
			extraArgs: [
				"--no-extensions",
				"--no-skills",
				"--no-prompt-templates",
				"--no-themes",
				"--no-tools",
				"--no-session",
				"--provider",
				"provimux",
				"--model",
				SINGLE_ALIAS,
				"-p",
				"Say cli-smoke-pong",
			],
		});

		const { code, stdout, stderr } = await new Promise<{ code: number | null; stdout: string; stderr: string }>(
			(resolve, reject) => {
				const child = spawn(process.execPath, args, {
					cwd: sandbox.workDir,
					env: sandbox.childEnv({ PI_E2E_NET_LOG: netLogPath }),
					stdio: ["ignore", "pipe", "pipe"],
				});
				sandbox.trackChild(child);
				let out = "";
				let err = "";
				child.stdout.on("data", (d: Buffer) => {
					out += d.toString("utf8");
				});
				child.stderr.on("data", (d: Buffer) => {
					err += d.toString("utf8");
				});
				const timer = setTimeout(() => {
					child.kill("SIGKILL");
					reject(new Error(`cli.js timed out after 20s (stdout=${out}, stderr=${err})`));
				}, 20_000);
				child.once("error", (e) => {
					clearTimeout(timer);
					reject(e);
				});
				child.once("exit", (exitCode) => {
					clearTimeout(timer);
					resolve({ code: exitCode, stdout: out, stderr: err });
				});
			},
		);
		assert.equal(code, 0, `cli.js exited with ${String(code)}; stderr=${stderr}`);
		assert.match(stdout, /cli-smoke-pong/);
		const netEntries = fs
			.readFileSync(netLogPath, "utf8")
			.trim()
			.split(/\r?\n/)
			.filter(Boolean)
			.map((l) => JSON.parse(l) as { allowed: boolean; host: string | null });
		const denied = netEntries.filter((e) => !e.allowed);
		assert.deepEqual(denied, [], `unexpected denied connects in CLI subprocess: ${JSON.stringify(denied)}`);
		assert.equal(
			fs.existsSync(path.join(sandbox.agentDir, "tmp", "cache-keeper-readings.json")),
			false,
			"a paired CLI run of the gateway's models alone writes no cache-keeper-readings.json",
		);
	} finally {
		await sandbox.dispose();
	}
});
