import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { buildDefaultClaudePool, startProvimuxProcess } from "../src/fixtures/provimux-proc.ts";
import { startSiteProcess } from "../src/fixtures/site-proc.ts";
import { startTlsFake } from "../src/fixtures/tls-fake.ts";
import { loadExtensionModule } from "../src/harness/pack.ts";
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
import { assertInsideContainer, createSandbox, getPdevSource } from "../src/harness/sandbox.ts";

const FLAGSHIP_SHARDS = [
	"anthropic",
	"claude-subscription",
	"openai",
	"openai-codex",
	"openrouter",
	"google",
	"vercel",
	"devin",
] as const;

const UPSTREAM_CLAUDE_MODEL = "claude-sonnet-5-5";
const SINGLE_ALIAS = "e2e-sonnet";

function bumpInstant(iso: string, addSeconds: number): string {
	return new Date(Date.parse(iso) + addSeconds * 1000).toISOString();
}

test("[PSE-05] 1. real siteWorker /api/v3 flagship shards align across provimux, pi-provimux, standalone Keeper, and paired Pi 1.11.0", async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");

	const sandbox = createSandbox("pi-e2e-cat-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		assert.equal(site.mode, "subprocess", "expected real site scripts/serve-local.ts subprocess");

		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		// Query real served /api/v3/meta through https://providers.dev
		const metaRes = await fetch("https://providers.dev/api/v3/meta", { headers: { Accept: "application/json" } });
		assert.equal(metaRes.status, 200);
		const servedMeta = (await metaRes.json()) as {
			contract_version: number;
			dataset_version: string;
			generated_at: string;
			directory: { providers: string[]; pi_routes: unknown[] };
		};
		assert.equal(servedMeta.contract_version, 3);
		assert.ok(servedMeta.dataset_version.length > 0);
		for (const shard of FLAGSHIP_SHARDS) {
			assert.ok(servedMeta.directory.providers.includes(shard), `missing flagship shard ${shard} in /api/v3/meta`);
		}
		assert.equal(
			servedMeta.directory.providers.includes("provimux"),
			false,
			"provimux must not appear as a listed provider shard in /api/v3/meta",
		);

		// 1a. Real provimux
		const clientKey = ["pmx", "e2e", "cat", "key01"].join("-");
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

		const lists = await pmx.getModelLists();
		assert.equal(lists.status, 200);
		assert.equal(lists.json?.readings?.state, "held");
		assert.equal(lists.json?.readings?.dataset_version, servedMeta.dataset_version);
		assert.equal(lists.json?.readings?.last_failure ?? null, null);
		// provimux reads only the providers its own entries name: never vercel's shard
		assert.equal(fake.getProvidersDevHits()["/api/v3/readings/vercel"], undefined);

		// 1b. The shared readings/ module of both unpacked packages (ReadingsClient + real evaluateReading selectors)
		// parses the real shards. pi-provimux's extension reads them through its gateway alone (07-gateway-readings).
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const [gwReadings, pkReadings] = await Promise.all([
			loadExtensionModule<any>(path.join(ext.gateway.dir, "extensions", "readings", "index.ts")),
			loadExtensionModule<any>(path.join(ext.keeper.dir, "readings", "index.ts")),
		]);

		for (const [label, rMod] of [
			["pi-provimux", gwReadings.mod],
			["pi-cache-keeper", pkReadings.mod],
		] as const) {
			const dir = sandbox.makeSubdir(`rc-${label}`);
			const client = new rMod.ReadingsClient({ agentDir: dir });
			const catalog = await client.ensureProviders(FLAGSHIP_SHARDS);
			assert.equal(catalog.snapshot?.dataset_version, servedMeta.dataset_version, `${label} dataset_version`);
			for (const shard of FLAGSHIP_SHARDS) {
				assert.equal(catalog.hasProvider(shard), true, `${label} missing loaded shard ${shard}`);
			}

			// The vercel shard parses strictly, and Pi's vercel-ai-gateway key reaches its reading through the Pi routes
			// the directory publishes (each reading's Pi ids are derived from them, not published per reading)
			const vercelClaude = catalog.lookup("vercel/anthropic/claude-sonnet-5.5");
			assert.ok(vercelClaude, `${label}: expected vercel/anthropic/claude-sonnet-5.5`);
			assert.ok(vercelClaude.limits.input_window.value > 0 && vercelClaude.limits.max_output.value > 0);
			assert.ok(
				catalog
					.piLookup("vercel-ai-gateway", "api_key", "anthropic/claude-sonnet-5.5")
					.some((r: any) => r.provider === "vercel" && r.model === "anthropic/claude-sonnet-5.5"),
				`${label}: vercel-ai-gateway reaches vercel/anthropic/claude-sonnet-5.5`,
			);

			// Valid limits, prices, and reasoning/effort lists across flagship entries
			const anthSonnet = catalog.lookup(`anthropic/${UPSTREAM_CLAUDE_MODEL}`);
			assert.ok(anthSonnet, `${label}: expected anthropic/${UPSTREAM_CLAUDE_MODEL}`);
			assert.ok(anthSonnet.limits.input_window.value > 0 && anthSonnet.limits.max_output.value > 0);
			const anthEval = rMod.evaluateReading(
				anthSonnet,
				{
					api: "messages",
					service_tier: "standard",
					region: "global",
					batch: false,
					cache_hint: "5m",
					at: servedMeta.generated_at,
				},
				servedMeta.generated_at,
			);
			assert.equal(anthEval.billing, "per_use");
			assert.ok(anthEval.price[0] > 0 && anthEval.price[1] > 0 && anthEval.price[2] > 0 && anthEval.price[3] > 0);
			// Effort levels: null when unknown, [] when unsupported, else the levels by name
			const efforts = anthSonnet.effort_levels;
			assert.ok(
				efforts === null ||
					(Array.isArray(efforts) && efforts.every((e: unknown) => typeof e === "string" && e !== "")),
				`${label}: effort levels must be null or a list of names`,
			);

			// Conditional regime 1: Claude subscription included (1h) vs usage_credits (5m) + inherited reference pricing
			const subSonnet = catalog.lookup(`claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);
			assert.ok(subSonnet, `${label}: expected claude-subscription/${UPSTREAM_CLAUDE_MODEL}`);
			const subIncluded = rMod.evaluateReading(
				subSonnet,
				{
					api: "messages",
					billing_mode: "included",
					cache_hint: "claude:plan-default",
					service_tier: "standard",
					batch: false,
					at: servedMeta.generated_at,
				},
				servedMeta.generated_at,
			);
			const subCredits = rMod.evaluateReading(
				subSonnet,
				{
					api: "messages",
					billing_mode: "usage_credits",
					cache_hint: "claude:plan-default",
					service_tier: "standard",
					batch: false,
					at: servedMeta.generated_at,
				},
				servedMeta.generated_at,
			);
			assert.equal(subIncluded.billing, "included", `${label}: claude-subscription included billing`);
			assert.equal(
				subIncluded.retention_s,
				3600,
				`${label}: claude-subscription included cache TTL should be 1h (3600s)`,
			);
			assert.equal(subCredits.billing, "per_use", `${label}: claude-subscription usage_credits billing`);
			assert.equal(
				subCredits.retention_s,
				300,
				`${label}: claude-subscription usage_credits cache TTL should be 5m (300s)`,
			);
			assert.equal(subIncluded.reference?.status, "known", `${label}: inherited reference pricing`);
			assert.equal(subIncluded.reference_ref, `anthropic/${UPSTREAM_CLAUDE_MODEL}`);

			// Conditional regime 2: OpenAI <=272K vs >272K pricing tier
			const oaAstra = catalog.lookup("openai/gpt-6-astra");
			assert.ok(oaAstra, `${label}: expected openai/gpt-6-astra`);
			assert.ok(oaAstra.limits.input_window.value > 272_000);
			const oaSmall = rMod.evaluateReading(
				oaAstra,
				{
					input_tokens: 100_000,
					service_tier: "standard",
					region: "global",
					batch: false,
					at: servedMeta.generated_at,
				},
				servedMeta.generated_at,
			);
			const oaLarge = rMod.evaluateReading(
				oaAstra,
				{
					input_tokens: 300_000,
					service_tier: "standard",
					region: "global",
					batch: false,
					at: servedMeta.generated_at,
				},
				servedMeta.generated_at,
			);
			assert.ok(
				oaSmall.price[0] !== null && oaLarge.price[0] !== null && oaLarge.price[0] > oaSmall.price[0],
				`${label}: expected openai/gpt-6-astra >272K input rate (${oaLarge.price[0]}) > <=272K (${oaSmall.price[0]})`,
			);
			assert.ok(
				oaSmall.price[1] !== null && oaLarge.price[1] !== null && oaLarge.price[1] > oaSmall.price[1],
				`${label}: expected openai/gpt-6-astra >272K output rate (${oaLarge.price[1]}) > <=272K (${oaSmall.price[1]})`,
			);

			// Conditional regime 3: Devin per_use + inherited reference pricing
			const devinSonnet = catalog.lookup(`devin/${UPSTREAM_CLAUDE_MODEL}`);
			assert.ok(devinSonnet, `${label}: expected devin/${UPSTREAM_CLAUDE_MODEL}`);
			const devinEval = rMod.evaluateReading(
				devinSonnet,
				{ service_tier: "standard", batch: false, at: servedMeta.generated_at },
				servedMeta.generated_at,
			);
			assert.equal(devinEval.billing, "per_use", `${label}: devin billing must be per_use`);
			assert.equal(devinEval.reference?.status, "known");
			assert.equal(devinEval.reference_ref, `anthropic/${UPSTREAM_CLAUDE_MODEL}`);

			// Conditional regime 4: OpenAI Codex inherited subscription reference pricing
			const codexAstra = catalog.lookup("openai-codex/gpt-6-astra");
			assert.ok(codexAstra, `${label}: expected openai-codex/gpt-6-astra`);
			const codexEval = rMod.evaluateReading(codexAstra, {}, servedMeta.generated_at);
			assert.equal(codexEval.billing, "included");
			assert.equal(codexEval.reference?.status, "known");
			assert.equal(codexEval.reference_ref, "openai/gpt-6-astra");

			// Google & OpenRouter flagship entries valid
			const orEntry = catalog.lookup("openrouter/anthropic/claude-fable-5.2");
			assert.ok(orEntry && orEntry.limits.input_window.value > 0 && orEntry.limits.max_output.value > 0);
			const ggEntry = catalog.lookup("google/gemini-3.1-flash-lite");
			assert.ok(ggEntry && ggEntry.limits.input_window.value > 0 && ggEntry.limits.max_output.value > 0);
		}

		// 1c. Standalone pi-cache-keeper in real Pi 1.11.0 session
		const soloKeeperDir = sandbox.makeSubdir("agent-solo-keeper");
		writeCredentialsFile(soloKeeperDir, {
			anthropic: { type: "api_key", key: makeSyntheticKey("anth", "cat") },
			openai: { type: "api_key", key: makeSyntheticKey("oa", "cat") },
			"vercel-ai-gateway": { type: "api_key", key: makeSyntheticKey("vc", "cat") },
		});
		writePiSettings(soloKeeperDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});
		const soloBoot = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir: soloKeeperDir,
			hasUI: true,
			extensionFactories: [ext.createCacheKeeperExtension({ agentDir: soloKeeperDir })],
		});
		sandbox.onCleanup(() => soloBoot.shutdown());
		const soloCache = path.join(soloKeeperDir, "tmp", "cache-keeper-readings.json");
		await waitUntil(
			() => {
				if (!fs.existsSync(soloCache)) return false;
				try {
					const parsed = JSON.parse(fs.readFileSync(soloCache, "utf8")) as {
						providers?: Record<string, unknown>;
					};
					return Boolean(parsed.providers?.anthropic && parsed.providers?.openai && parsed.providers?.vercel);
				} catch {
					return false;
				}
			},
			{ label: "solo keeper disk cache with round-2 pi_routes vercel shard" },
		);
		const soloDisk = JSON.parse(fs.readFileSync(soloCache, "utf8")) as {
			format: number;
			snapshot: { dataset_version: string };
			providers: Record<string, unknown>;
		};
		assert.equal(soloDisk.format, 2);
		assert.equal(soloDisk.snapshot.dataset_version, servedMeta.dataset_version);
		assert.ok(soloDisk.providers.anthropic && soloDisk.providers.openai && soloDisk.providers.vercel);

		// 1d. Paired Pi 1.11.0 session (pi-provimux + pi-cache-keeper): the bridge's catalog is the gateway's readings
		const pairedDir = sandbox.makeSubdir("agent-paired");
		writeProvimuxConfig(pairedDir, { baseUrl: pmx.baseUrl, apiKey: clientKey });
		writeCredentialsFile(pairedDir, {
			anthropic: { type: "api_key", key: makeSyntheticKey("anth", "paired") },
		});
		writePiSettings(pairedDir, {
			cacheWarming: "off",
			cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
		});
		const observer = createBridgeObserver({ agentDir: pairedDir });
		const pairedBoot = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir: pairedDir,
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir: pairedDir }),
				ext.createCacheKeeperExtension({ agentDir: pairedDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => pairedBoot.shutdown());
		const pairedCatalog = observer.getBridge()?.getReadingsCatalog();
		assert.equal(pairedCatalog?.snapshot?.dataset_version, servedMeta.dataset_version);
		assert.deepEqual(fake.getTlsErrors(), []);
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-05] 2. provimux performs 304 ETag revalidation across restart and fails open on down-at-start 503", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-pmx-cat-");
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const pool = buildDefaultClaudePool({ upstreamModel: UPSTREAM_CLAUDE_MODEL, singleAlias: SINGLE_ALIAS });

		// 2a. Cold start fetches 200 and writes readings/current.json with ETags; restart revalidates with If-None-Match -> 304
		const pmxDir = sandbox.makeSubdir("pmx-reval");
		const pmx = await startProvimuxProcess({
			workDir: pmxDir,
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());

		const firstLists = await pmx.getModelLists();
		const datasetVersion = firstLists.json?.readings?.dataset_version;
		assert.ok(typeof datasetVersion === "string" && datasetVersion.length > 0);
		const cacheFile = path.join(pmxDir, "readings", "current.json");
		assert.ok(fs.existsSync(cacheFile), `expected provimux readings cache at ${cacheFile}`);

		// Track whether the restart triggers conditional revalidation (If-None-Match -> 304).
		let saw304Meta = false;
		const origSiteOrigin = site.origin;
		fake.clearRecordings();
		fake.setCustomHandler((rec, res) => {
			if (rec.host === "providers.dev" && rec.path === "/api/v3/meta" && rec.headers["if-none-match"]) {
				saw304Meta = true;
				res.writeHead(304, {
					etag: String(rec.headers["if-none-match"]),
					"cache-control": "public, max-age=0, must-revalidate",
				});
				res.end();
				return true;
			}
			return false;
		});

		await pmx.stop({ release: false });
		// provimux revalidates at every start, whatever the cache's age; the file is read, never rewritten here.
		const cached = JSON.parse(fs.readFileSync(cacheFile, "utf8")) as Record<string, unknown>;
		assert.equal(cached.format, 2, "provimux keeps /api/v3 assets in current.json format 2");
		assert.equal(typeof cached.checked_at, "string");
		await pmx.start();
		await waitUntil(() => saw304Meta, {
			timeoutMs: 8000,
			label: "provimux 304 If-None-Match revalidation on /api/v3/meta",
		});
		const afterReval = await pmx.getModelLists();
		assert.equal(afterReval.json?.readings?.state, "held");
		assert.equal(afterReval.json?.readings?.dataset_version, datasetVersion);
		assert.equal(afterReval.json?.readings?.last_failure ?? null, null);
		await pmx.stop();

		// 2b. Down-at-start 503 fail-open: fresh workDir serves /v1/models and POST /v1/messages even when providers.dev is 503
		fake.setCustomHandler(null);
		fake.setSiteOrigin(origSiteOrigin);
		fake.setProvidersDevDefault({ mode: "status", status: 503 });
		fake.setAnthropicDefault({ billingMode: "included", text: "fail-open-ok" });

		const pmxDown = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("pmx-down"),
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			waitForReadingsHeld: false,
		});
		sandbox.onCleanup(() => pmxDown.stop());

		const modelsRes = await pmxDown.getModels({ protocol: 3 });
		assert.equal(modelsRes.status, 200);
		assert.ok((modelsRes.json?.data ?? []).some((m) => m.id === SINGLE_ALIAS));

		const msgRes = await pmxDown.request(
			"POST",
			"/v1/messages",
			{
				Authorization: `Bearer ${pmxDown.clientApiKeys[0]}`,
				"Content-Type": "application/json",
				"anthropic-version": "2023-06-01",
				"X-Provimux-Protocol": "3",
				"X-Session-Id": "e2e-fail-open-01",
			},
			JSON.stringify({
				model: SINGLE_ALIAS,
				max_tokens: 16,
				stream: true,
				messages: [{ role: "user", content: "hi" }],
			}),
		);
		assert.equal(msgRes.status, 200, `expected fail-open 200 during 503, got ${msgRes.status}: ${msgRes.body}`);
		await waitUntil(
			async () => {
				const st = await pmxDown.getModelLists();
				return st.json?.readings?.last_failure !== null && st.json?.readings?.last_failure !== undefined;
			},
			{ timeoutMs: 8000, label: "provimux readings failure reported on 503" },
		);
		const downLists = await pmxDown.getModelLists();
		assert.notEqual(downLists.json?.readings?.state, "held");
		assert.equal(downLists.json?.readings?.last_failure?.category, "http_status");
		assert.equal(downLists.json?.readings?.last_failure?.http_status, 503);
	} finally {
		await sandbox.dispose();
	}
});

test("[PSE-05] 3. both Pi extensions recover from mid-round snapshot skew in a single retry (never blending) and fall back to disk on PI_OFFLINE=1 + HTTP 503", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-ext-skew-");
	const prevOffline = process.env.PI_OFFLINE;
	try {
		const artifacts = resolveArtifacts();
		const site = await startSiteProcess({ siteDir: artifacts.siteDir });
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const baseMeta = (await (await fetch("https://providers.dev/api/v3/meta")).json()) as {
			dataset_version: string;
			generated_at: string;
		};
		const skewVersion = "e2e-skew-a-20261206";
		const skewGeneratedAt = bumpInstant(baseMeta.generated_at, 60);
		const laterVersion = "e2e-skew-b-20261206";
		const laterGeneratedAt = bumpInstant(baseMeta.generated_at, 120);

		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const [gwReadings, pkReadings] = await Promise.all([
			loadExtensionModule<any>(path.join(ext.gateway.dir, "extensions", "readings", "index.ts")),
			loadExtensionModule<any>(path.join(ext.keeper.dir, "readings", "index.ts")),
		]);

		for (const [label, rMod] of [
			["pi-provimux", gwReadings.mod],
			["pi-cache-keeper", pkReadings.mod],
		] as const) {
			// 3a. Snapshot-skew single-retry recovery:
			// Attempt 0: /meta returns the served version, /readings/anthropic the skew version -> triggers single retry.
			// Attempt 1: /meta, /readings/anthropic and /readings/openai all return the skew version -> clean commit.
			fake.reset();
			fake.enqueueProvidersDevPathRule("/api/v3/meta", { mode: "proxy" });
			fake.setProvidersDevDefault({ mode: "skew", datasetVersion: skewVersion, generatedAt: skewGeneratedAt });

			const dir = sandbox.makeSubdir(`skew-${label}`);
			const warnings: string[] = [];
			const client = new rMod.ReadingsClient({
				agentDir: dir,
				onWarning: (m: string) => warnings.push(m),
			});
			const recovered = await client.ensureProviders(["anthropic", "openai"]);
			assert.equal(
				recovered.snapshot?.dataset_version,
				skewVersion,
				`${label}: expected single-retry recovery to the skew version`,
			);
			assert.equal(recovered.hasProvider("anthropic"), true);
			assert.equal(recovered.hasProvider("openai"), true);
			assert.equal(fake.getProvidersDevHits()["/api/v3/meta"], 2, `${label}: expected exactly 1 retry (2 /meta hits)`);

			const disk = JSON.parse(fs.readFileSync(client.cachePath, "utf8")) as {
				snapshot: { dataset_version: string; generated_at: string };
				providers: Record<string, { body: { meta: { dataset_version: string; generated_at: string } } }>;
			};
			assert.equal(disk.snapshot.dataset_version, skewVersion);
			for (const [p, entry] of Object.entries(disk.providers)) {
				assert.equal(entry.body.meta.dataset_version, skewVersion, `${label}: blended shard ${p} detected!`);
			}

			// 3b. Persistent skew across both attempts MUST NOT blend two dataset versions
			fake.reset();
			fake.setProvidersDevPathRule("/api/v3/meta", {
				mode: "skew",
				datasetVersion: laterVersion,
				generatedAt: laterGeneratedAt,
			});
			fake.setProvidersDevPathRule("/api/v3/readings/anthropic", {
				mode: "skew",
				datasetVersion: skewVersion,
				generatedAt: skewGeneratedAt,
			});
			fake.setProvidersDevPathRule("/api/v3/readings/openai", {
				mode: "skew",
				datasetVersion: laterVersion,
				generatedAt: laterGeneratedAt,
			});
			const afterPersistentSkew = await client.ensureProviders(["anthropic", "openai"], { force: true });
			assert.equal(
				afterPersistentSkew.snapshot?.dataset_version,
				skewVersion,
				`${label}: persistent skew must keep the coherent prior snapshot`,
			);
			const diskAfterSkew = JSON.parse(fs.readFileSync(client.cachePath, "utf8")) as {
				snapshot: { dataset_version: string };
			};
			assert.equal(diskAfterSkew.snapshot.dataset_version, skewVersion);

			// 3c. PI_OFFLINE=1 disk-cache fallback (0 HTTP requests)
			fake.reset();
			process.env.PI_OFFLINE = "1";
			const offlineClient = new rMod.ReadingsClient({ agentDir: dir });
			const offlineCatalog = await offlineClient.ensureProviders(["anthropic", "openai"], { force: true });
			assert.equal(offlineCatalog.snapshot?.dataset_version, skewVersion, `${label}: offline disk fallback`);
			assert.equal(offlineCatalog.hasProvider("anthropic"), true);
			assert.deepEqual(fake.getProvidersDevHits(), {}, `${label}: PI_OFFLINE=1 must send 0 HTTP requests`);
			delete process.env.PI_OFFLINE;

			// 3d. HTTP 503 disk-cache fallback preserves held snapshot cleanly
			fake.reset();
			fake.setProvidersDevDefault({ mode: "status", status: 503 });
			const fallbackWarnings: string[] = [];
			const fallbackClient = new rMod.ReadingsClient({
				agentDir: dir,
				onWarning: (m: string) => fallbackWarnings.push(m),
			});
			const fallbackCatalog = await fallbackClient.ensureProviders(["anthropic", "openai"], { force: true });
			assert.equal(
				fallbackCatalog.snapshot?.dataset_version,
				skewVersion,
				`${label}: 503 must preserve cached snapshot`,
			);
			assert.equal(fallbackCatalog.hasProvider("anthropic"), true);
			assert.ok(
				fallbackWarnings.some((w) => w.includes("503")),
				`${label}: expected 503 warning`,
			);
		}
	} finally {
		if (prevOffline === undefined) delete process.env.PI_OFFLINE;
		else process.env.PI_OFFLINE = prevOffline;
		await sandbox.dispose();
	}
});
