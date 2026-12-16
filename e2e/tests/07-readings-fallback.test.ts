import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { test } from "node:test";
import { pathToFileURL } from "node:url";
import { buildDefaultClaudePool, type ProvimuxProcess, startProvimuxProcess } from "../src/fixtures/provimux-proc.ts";
import { startSiteProcess } from "../src/fixtures/site-proc.ts";
import { startTlsFake, type TlsVendorFake } from "../src/fixtures/tls-fake.ts";
import { loadExtensionModule, unpackPairedExtensions } from "../src/harness/pack.ts";
import {
	type BootedPiSession,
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
	assertReadingsMirror,
	loadReadingsManifest,
	PACKAGE_OWN,
	pairedSides,
	readingsFiles,
} from "../src/harness/readings-manifest.ts";
import {
	allocatePort,
	assertInsideContainer,
	createSandbox,
	getPdevSource,
	releasePort,
	resolvePreloadPath,
	type SandboxContext,
	VENDOR_HOSTS,
} from "../src/harness/sandbox.ts";

// Pi's direct and mirror legs run in this process: record every socket it opens, as preload.mjs does for a Pi CLI.
await import(pathToFileURL(resolvePreloadPath()).href);

const UPSTREAM_CLAUDE_MODEL = "claude-sonnet-5-5";
const SINGLE_ALIAS = "e2e-sonnet";
/** The shards the gateway's protocol-3 accounts name, which pi-provimux loads at start. */
const GATEWAY_SHARDS = ["anthropic", "claude-subscription"] as const;
const MIRROR_PREFIX = "/v1/provimux/readings/v3";
const CACHE_FILE = "providers-dev-readings.json";
const KEEPER_CACHE_FILE = "cache-keeper-readings.json";
const DIRECT_TTFB_MS = 1_500;
const FALLBACK_BUDGET_MS = 3_000;
const COOLDOWN_MS = 15 * 60_000;
const HOUR_MS = 60 * 60_000;

type Meta = { dataset_version: string; generated_at: string; directory: { providers: string[] } };
type DiskCache = {
	format: number;
	snapshot: { dataset_version: string; generated_at: string };
	meta: { etag: string | null; body: { dataset_version: string } };
	providers: Record<string, { etag: string | null; body: { meta: { dataset_version: string; generated_at: string } } }>;
};
type NetEntry = { kind: string; allowed: boolean; host: string | null; port: number | null; ip: string | null };
type RawResponse = { status: number; headers: http.IncomingHttpHeaders; body: Buffer };
type SeenRequest = { path: string; authorization: string | undefined; redirected: boolean };

interface FetchCall {
	readonly url: URL;
	readonly headers: Headers;
	readonly redirect: RequestRedirect | undefined;
	readonly startedAt: number;
	endedAt?: number;
	status?: number;
}

interface Stack {
	readonly fake: TlsVendorFake;
	readonly pmx: ProvimuxProcess;
	readonly clientKey: string;
	readonly siteOrigin: string;
	readonly meta: Meta;
	/** The User-Agent of the gateway's own providers.dev requests (`provimux/<version>`). */
	readonly gatewayUa: string;
	/** The shards the gateway fetched from providers.dev for its held snapshot. */
	readonly gatewayShards: readonly string[];
	readonly netMark: number;
}

const netLog = (): readonly NetEntry[] =>
	((globalThis as Record<symbol, unknown>)[Symbol.for("pi-stack-e2e.net-log.v1")] as NetEntry[] | undefined) ?? [];
const isLoopbackIp = (ip: string) => ip === "::1" || ip.startsWith("127.") || ip.startsWith("::ffff:127.");
const isDirect = (call: FetchCall) => call.url.hostname === "providers.dev";
const isMirror = (call: FetchCall) => call.url.pathname.includes(`${MIRROR_PREFIX}/`);
const describeCall = (call: FetchCall) =>
	`${isDirect(call) ? "direct" : "mirror"} ${call.url.pathname} ${call.status ?? "unanswered"}`;
const readingsCalls = (calls: readonly FetchCall[]) =>
	calls.filter((c) => isDirect(c) || isMirror(c)).map(describeCall);
const readJson = <T>(file: string): T => JSON.parse(fs.readFileSync(file, "utf8")) as T;
const readingsNotices = (booted: BootedPiSession) =>
	booted.notifications.filter((n) => n.message.includes("Provimux readings"));
const usingNotice = (baseUrl: string) => ({
	message: `providers.dev is unreachable; using Provimux readings from ${baseUrl}.`,
	type: "warning",
});
const keeperSettings = {
	cacheWarming: "off",
	cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
};

function bumpInstant(iso: string, addSeconds: number): string {
	return new Date(Date.parse(iso) + addSeconds * 1000).toISOString();
}

function getRaw(url: string, headers: http.OutgoingHttpHeaders = {}): Promise<RawResponse> {
	return new Promise((resolve, reject) => {
		const req = http.get(url, { headers }, (res) => {
			const chunks: Buffer[] = [];
			res.on("data", (chunk: Buffer) => chunks.push(chunk));
			res.once("error", reject);
			res.once("end", () =>
				resolve({ status: res.statusCode ?? 0, headers: res.headers, body: Buffer.concat(chunks) }),
			);
		});
		req.once("error", reject);
	});
}

/** Every fetch made in this process: Pi's readings transports resolve `globalThis.fetch` on each request. */
function recordFetches(sandbox: SandboxContext): FetchCall[] {
	const realFetch = globalThis.fetch;
	const calls: FetchCall[] = [];
	globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
		const call: FetchCall = {
			url: new URL(input instanceof Request ? input.url : String(input)),
			headers: new Headers(init?.headers),
			redirect: init?.redirect,
			startedAt: Date.now(),
		};
		calls.push(call);
		try {
			const response = await realFetch(input, init);
			call.status = response.status;
			return response;
		} finally {
			call.endedAt = Date.now();
		}
	};
	sandbox.onCleanup(() => {
		globalThis.fetch = realFetch;
	});
	return calls;
}

/** The real site behind the TLS fake, and the real gateway holding its snapshot. */
async function startStack(sandbox: SandboxContext, tag: string): Promise<Stack> {
	const netMark = netLog().length;
	const artifacts = resolveArtifacts();
	const site = await startSiteProcess({ siteDir: artifacts.siteDir });
	sandbox.onCleanup(() => site.stop());
	assert.equal(site.mode, "subprocess", "expected real site scripts/serve-local.ts subprocess");
	const fake = await startTlsFake({ siteOrigin: site.origin });
	sandbox.onCleanup(() => fake.stop());

	const clientKey = ["pmx", "e2e", "prf", tag].join("-");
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

	const meta = JSON.parse((await getRaw(`${site.origin}/api/v3/meta`)).body.toString("utf8")) as Meta;
	assert.equal((await pmx.getModelLists()).json?.readings?.dataset_version, meta.dataset_version);
	const gatewayReqs = fake
		.getRequests({ host: "providers.dev" })
		.filter((r) => String(r.headers["user-agent"] ?? "").startsWith("provimux/"));
	assert.ok(
		gatewayReqs.some((r) => r.path === "/api/v3/meta"),
		"expected the gateway's own /api/v3/meta fetch with User-Agent provimux/<version>",
	);
	const gatewayUa = String(gatewayReqs[0].headers["user-agent"]);
	const gatewayShards = gatewayReqs
		.map((r) => r.path)
		.filter((p) => p.startsWith("/api/v3/readings/"))
		.map((p) => p.slice("/api/v3/readings/".length))
		.sort();
	for (const shard of GATEWAY_SHARDS) assert.ok(gatewayShards.includes(shard), `gateway must hold ${shard}`);
	assert.ok(
		netLog()
			.slice(netMark)
			.some((e) => e.allowed && e.port === pmx.port),
		"the socket log records this process's connects",
	);
	return { fake, pmx, clientKey, siteOrigin: site.origin, meta, gatewayUa, gatewayShards, netMark };
}

/** providers.dev stops answering: connections open, headers never come. */
function leaveDirectUnanswered(fake: TlsVendorFake): void {
	fake.clearRecordings();
	fake.setProvidersDevDefault({ mode: "hang" });
}

/** Zero paid vendor calls, zero non-loopback sockets, no gateway egress after the block, no key on providers.dev. */
function assertIsolated(stack: Stack): void {
	const vendorHosts: readonly string[] = VENDOR_HOSTS;
	const vendor = stack.fake.getRequests().filter((r) => vendorHosts.includes(r.host));
	assert.deepEqual(
		vendor.map((r) => `${r.host}${r.path}`),
		[],
		"zero vendor (paid) API calls",
	);
	assert.deepEqual(stack.fake.getWsConnections(), []);
	assert.deepEqual(stack.fake.getTlsErrors(), []);
	const outside = netLog()
		.slice(stack.netMark)
		.filter((e) => !e.allowed || (e.kind === "tcp" && !(e.ip ?? "").split(",").every(isLoopbackIp)));
	assert.deepEqual(outside, [], "zero denied or non-loopback socket connects");
	const direct = stack.fake.getRequests({ host: "providers.dev" });
	assert.deepEqual(
		direct.filter((r) => String(r.headers["user-agent"] ?? "").startsWith("provimux/")).map((r) => r.path),
		[],
		`zero providers.dev requests carrying ${stack.gatewayUa} after the block`,
	);
	assert.deepEqual(
		direct.filter((r) => r.headers.authorization !== undefined).map((r) => r.path),
		[],
		"the gateway key never reaches providers.dev",
	);
}

/** The cache holds one generation; every validator is the one providers.dev served for that path. */
async function assertOneGeneration(stack: Stack, disk: DiskCache, datasetVersion: string): Promise<void> {
	assert.equal(disk.format, 2, "readings cache format 2 holds /api/v3 assets");
	assert.equal(disk.snapshot.dataset_version, datasetVersion);
	assert.equal(disk.meta.body.dataset_version, datasetVersion);
	assert.equal(disk.meta.etag, (await getRaw(`${stack.siteOrigin}/api/v3/meta`)).headers.etag);
	for (const [provider, shard] of Object.entries(disk.providers)) {
		assert.equal(shard.body.meta.dataset_version, datasetVersion, `${provider} is of another generation`);
		assert.equal(shard.body.meta.generated_at, disk.snapshot.generated_at, `${provider} is of another generation`);
		const served = await getRaw(`${stack.siteOrigin}/api/v3/readings/${provider}`);
		assert.equal(shard.etag, served.headers.etag, `${provider} ETag is not providers.dev's verbatim`);
	}
}

/** The packed client and fallback router, loaded into one module graph so they share their error classes. */
async function loadReadings(gatewayDir: string): Promise<Record<string, any>> {
	const dir = path.join(gatewayDir, "extensions", "readings");
	const readings = await loadExtensionModule<any>(path.join(dir, "index.ts"), { moduleCache: true });
	const fallback = await loadExtensionModule<any>(path.join(dir, "fallback.ts"), { moduleCache: true });
	return { ...readings.mod, ...fallback.mod };
}

async function listenLoopback(sandbox: SandboxContext, server: http.Server): Promise<string> {
	const port = await allocatePort();
	await new Promise<void>((resolve, reject) => {
		server.once("error", reject);
		server.listen(port, "127.0.0.1", () => resolve());
	});
	sandbox.onCleanup(async () => {
		server.closeAllConnections();
		await new Promise<void>((resolve) => server.close(() => resolve()));
		releasePort(port);
	});
	return `http://127.0.0.1:${port}`;
}

/** A reverse proxy serving the gateway under `/gw`; its readings GETs can be redirected to another origin. */
async function startSubpathProxy(sandbox: SandboxContext, gatewayPort: number) {
	const seen: SeenRequest[] = [];
	let redirectTo: string | null = null;
	const server = http.createServer((req, res) => {
		const reqPath = req.url ?? "/";
		const upstreamPath = reqPath.startsWith("/gw/") ? reqPath.slice("/gw".length) : null;
		const redirected = redirectTo !== null && upstreamPath?.startsWith(`${MIRROR_PREFIX}/`) === true;
		seen.push({ path: reqPath, authorization: req.headers.authorization, redirected });
		if (upstreamPath === null) {
			res.writeHead(404).end();
			return;
		}
		if (redirected) {
			res.writeHead(302, { location: `${redirectTo}${upstreamPath}` }).end();
			return;
		}
		const upstream = http.request(
			{ host: "127.0.0.1", port: gatewayPort, method: req.method, path: upstreamPath, headers: req.headers },
			(answer) => {
				res.writeHead(answer.statusCode ?? 502, answer.headers);
				answer.pipe(res);
			},
		);
		upstream.once("error", () => res.destroy());
		req.pipe(upstream);
	});
	const origin = await listenLoopback(sandbox, server);
	return {
		origin,
		seen,
		redirectReadingsTo(target: string) {
			redirectTo = target;
		},
	};
}

test("[PRF-08] 1. unanswered providers.dev: paired Pi replays the round on the Provimux mirror in under 3 s, one notice, 0600 atomic cache, keeper overrides over provimux:bridge:v4, 304 revalidation", async (t) => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");
	const sandbox = createSandbox("pi-e2e-prf-fallback-");
	try {
		const stack = await startStack(sandbox, "fallback");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-paired");
		writeProvimuxConfig(agentDir, { baseUrl: stack.pmx.baseUrl, apiKey: stack.clientKey });
		// A direct OpenAI key gives the keeper a shard of its own to load (openai) and model overrides to write.
		writeCredentialsFile(agentDir, { openai: { type: "api_key", key: makeSyntheticKey("oa", "prf") } });
		writePiSettings(agentDir, keeperSettings);
		const fetches = recordFetches(sandbox);
		leaveDirectUnanswered(stack.fake);

		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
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

		// Scenario 1: one quick-direct /meta left unanswered, then the same round, whole, against the mirror.
		const mirrorBase = `${stack.pmx.baseUrl}/`;
		const startRound = [
			"direct /api/v3/meta unanswered",
			`mirror ${MIRROR_PREFIX}/meta 200`,
			...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 200`),
		];
		assert.deepEqual(readingsCalls(fetches).slice(0, startRound.length), startRound);
		const probe = fetches.find(isDirect)!;
		const waited = probe.endedAt! - probe.startedAt;
		assert.ok(waited >= DIRECT_TTFB_MS - 25 && waited < FALLBACK_BUDGET_MS, `quick direct gave up after ${waited} ms`);
		assert.equal(probe.redirect, "error");
		const replay = fetches.filter(isMirror).slice(0, startRound.length - 1);
		assert.ok(replay[0].startedAt >= probe.endedAt!, "the mirror round starts once the direct round has failed");
		const fallbackMs = Math.max(...replay.map((c) => c.endedAt!)) - probe.startedAt;
		assert.ok(fallbackMs < FALLBACK_BUDGET_MS, `fallback took ${fallbackMs} ms`);
		t.diagnostic(`direct /meta unanswered for ${waited} ms; mirror round answered ${fallbackMs} ms after the probe`);
		t.diagnostic(`gateway egress attributed by User-Agent: ${stack.gatewayUa}`);
		for (const call of fetches.filter(isMirror)) {
			assert.equal(call.url.origin, stack.pmx.baseUrl);
			assert.equal(call.headers.get("authorization"), `Bearer ${stack.clientKey}`);
			assert.equal(call.redirect, "error");
		}
		assert.deepEqual(readingsNotices(booted), [usingNotice(mirrorBase)]);

		// Scenario 3: the paired keeper's own shard comes over provimux:bridge:v4, from the mirror (direct is cooling).
		const modelsPath = path.join(agentDir, "models.json");
		await waitUntil(
			() => {
				if (!fs.existsSync(modelsPath)) return false;
				const overrides = readJson<any>(modelsPath).providers?.openai?.modelOverrides;
				return overrides !== undefined && Object.keys(overrides).length > 0;
			},
			{ timeoutMs: 10_000, label: "keeper openai modelOverrides from the mirror catalog" },
		);
		const bridgeCatalog = observer.getBridge()?.getReadingsCatalog();
		assert.equal(bridgeCatalog?.snapshot?.dataset_version, stack.meta.dataset_version);
		for (const shard of [...GATEWAY_SHARDS, "openai"]) assert.equal(bridgeCatalog?.hasProvider(shard), true, shard);
		assert.ok(readingsCalls(fetches).includes(`mirror ${MIRROR_PREFIX}/readings/openai 200`));
		assert.deepEqual(
			fetches.filter(isDirect).map(describeCall),
			["direct /api/v3/meta unanswered"],
			"no second direct probe while direct cools down",
		);
		assert.equal(fs.existsSync(path.join(agentDir, "tmp", KEEPER_CACHE_FILE)), false, "paired keeper writes no cache");

		const cachePath = path.join(agentDir, "tmp", CACHE_FILE);
		assert.equal(fs.statSync(cachePath).mode & 0o777, 0o600);
		assert.deepEqual(
			fs.readdirSync(path.dirname(cachePath)).filter((file) => file.endsWith(".tmp")),
			[],
			"atomic write leaves no temp file",
		);
		const disk = readJson<DiskCache>(cachePath);
		for (const shard of Object.keys(disk.providers)) assert.ok(stack.gatewayShards.includes(shard), shard);
		await assertOneGeneration(stack, disk, stack.meta.dataset_version);

		// Pi's own direct probes reached the shared fake as /api/v3/meta and were never answered.
		const direct = stack.fake.getRequests({ host: "providers.dev" });
		assert.deepEqual(
			direct.map((r) => r.path),
			["/api/v3/meta"],
		);
		assert.ok(
			netLog()
				.slice(stack.netMark)
				.some((e) => e.allowed && e.host === "providers.dev" && e.ip === "127.0.0.1"),
			"the socket log records Pi's direct leg on the loopback fake",
		);

		// Scenario 2 (in Pi): a forced round revalidates every held validator against the mirror with 304s.
		const beforeForced = fetches.length;
		const shards = [...GATEWAY_SHARDS, "openai"].sort();
		const forced = await observer.getBridge().ensureReadingsProviders(shards, { force: true });
		assert.equal(forced.snapshot?.dataset_version, stack.meta.dataset_version);
		const revalidation = fetches.slice(beforeForced).filter((c) => isDirect(c) || isMirror(c));
		assert.deepEqual(revalidation.map(describeCall), [
			"direct /api/v3/meta unanswered",
			`mirror ${MIRROR_PREFIX}/meta 304`,
			...shards.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 304`),
		]);
		const held = readJson<DiskCache>(cachePath);
		assert.equal(revalidation[1].headers.get("if-none-match"), held.meta.etag);
		for (const [index, shard] of shards.entries()) {
			assert.equal(revalidation[index + 2].headers.get("if-none-match"), held.providers[shard].etag, shard);
		}
		await assertOneGeneration(stack, held, stack.meta.dataset_version);
		assert.equal(fs.statSync(cachePath).mode & 0o777, 0o600);
		assert.deepEqual(readingsNotices(booted), [usingNotice(mirrorBase)], "exactly one notice per session");
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 2. mirror /meta and every held shard are providers.dev's bytes verbatim with ETag/dataset headers, 304 revalidation, and zero gateway egress", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-parity-");
	try {
		const stack = await startStack(sandbox, "parity");
		leaveDirectUnanswered(stack.fake);
		const auth = { Authorization: `Bearer ${stack.clientKey}` };
		const datasetHeaders = {
			"cache-control": "private, no-cache",
			"x-content-type-options": "nosniff",
			"x-dataset-version": stack.meta.dataset_version,
			"x-dataset-generated-at": stack.meta.generated_at,
		};
		const pick = (res: RawResponse) => ({
			"cache-control": res.headers["cache-control"],
			"x-content-type-options": res.headers["x-content-type-options"],
			"x-dataset-version": res.headers["x-dataset-version"],
			"x-dataset-generated-at": res.headers["x-dataset-generated-at"],
			"content-type": res.headers["content-type"],
			etag: res.headers.etag,
		});

		for (const rel of ["/meta", ...stack.gatewayShards.map((shard) => `/readings/${shard}`)]) {
			const served = await getRaw(`${stack.siteOrigin}/api/v3${rel}`);
			assert.equal(served.status, 200, `providers.dev ${rel}`);
			const etag = String(served.headers.etag);
			const url = `${stack.pmx.baseUrl}${MIRROR_PREFIX}${rel}`;

			const mirrored = await getRaw(url, auth);
			assert.equal(mirrored.status, 200, rel);
			assert.ok(mirrored.body.equals(served.body), `${rel}: mirror bytes differ from providers.dev`);
			assert.deepEqual(pick(mirrored), {
				...datasetHeaders,
				"content-type": "application/json; charset=utf-8",
				etag,
			});

			const opaque = etag.replace(/^W\//, "");
			for (const validator of [etag, `W/${opaque}`, `"e2e-older", ${etag}`]) {
				const revalidated = await getRaw(url, { ...auth, "If-None-Match": validator });
				assert.equal(revalidated.status, 304, `${rel} If-None-Match: ${validator}`);
				assert.equal(revalidated.body.length, 0);
				// Go net/http drops Content-Type from an HTTP/1.1 304; every other representation header stays.
				assert.deepEqual(pick(revalidated), { ...datasetHeaders, "content-type": undefined, etag });
			}
			const changed = await getRaw(url, { ...auth, "If-None-Match": '"e2e-older"' });
			assert.equal(changed.status, 200, `${rel} with a stale validator`);
			assert.ok(changed.body.equals(served.body));
		}

		const unheld = stack.meta.directory.providers.find((provider) => !stack.gatewayShards.includes(provider))!;
		const miss = await getRaw(`${stack.pmx.baseUrl}${MIRROR_PREFIX}/readings/${unheld}`, auth);
		assert.equal(miss.status, 404, unheld);
		assert.equal(miss.headers["cache-control"], "no-store");
		assert.equal(JSON.parse(miss.body.toString("utf8")).error.code, "reading_not_cached");
		assert.equal(
			(await getRaw(`${stack.pmx.baseUrl}${MIRROR_PREFIX}/meta`)).status,
			401,
			"the mirror needs a client key",
		);
		assert.deepEqual(stack.fake.getRequests({ host: "providers.dev" }), [], "the mirror fetches nothing on demand");
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 3. mirror older than the local cache: local snapshot kept, one stale warning, non-forced rounds send nothing, force cannot downgrade or warn again", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-stale-");
	try {
		const stack = await startStack(sandbox, "stale");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const readings = await loadReadings(ext.gateway.dir);
		const agentDir = sandbox.makeSubdir("agent-stale");

		// A day-old local cache of a newer generation than the gateway holds, written by the packed client.
		const newer = { datasetVersion: "e2e-prf-local-newer", generatedAt: bumpInstant(stack.meta.generated_at, 60) };
		stack.fake.setProvidersDevDefault({ mode: "skew", ...newer });
		const seed = new readings.ReadingsClient({
			agentDir,
			now: () => Date.now() - 25 * HOUR_MS,
			futureToleranceMs: 48 * HOUR_MS,
		});
		assert.equal((await seed.ensureProviders(GATEWAY_SHARDS)).snapshot?.dataset_version, newer.datasetVersion);
		const cachePath = path.join(agentDir, "tmp", CACHE_FILE);
		const seeded = fs.readFileSync(cachePath);

		writeProvimuxConfig(agentDir, { baseUrl: stack.pmx.baseUrl, apiKey: stack.clientKey });
		const fetches = recordFetches(sandbox);
		leaveDirectUnanswered(stack.fake);
		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			hasUI: true,
			extensionFactories: [ext.createProvimuxExtension({ agentDir }), observer.factory],
		});
		sandbox.onCleanup(() => booted.shutdown());
		assert.deepEqual(booted.extensionErrors, []);

		const staleNotice = {
			message: `Provimux readings at ${stack.pmx.baseUrl}/ are older than the local cache; keeping local readings for 15 min.`,
			type: "warning",
		};
		assert.deepEqual(readingsCalls(fetches), ["direct /api/v3/meta unanswered", `mirror ${MIRROR_PREFIX}/meta 200`]);
		assert.deepEqual(readingsNotices(booted), [staleNotice]);
		assert.ok(fs.readFileSync(cachePath).equals(seeded), "the local snapshot stays as it was");
		const bridge = observer.getBridge();
		assert.equal(bridge.getReadingsCatalog().snapshot?.dataset_version, newer.datasetVersion);

		// Direct cooling down and the mirror suppressed: a non-forced round, though due, sends nothing.
		const quiet = fetches.length;
		const directHits = stack.fake.getRequests({ host: "providers.dev" }).length;
		const kept = await bridge.ensureReadingsProviders([...GATEWAY_SHARDS, "openai"]);
		assert.equal(kept.snapshot?.dataset_version, newer.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(quiet)), [], "no request inside the 15-minute suppression");
		assert.equal(stack.fake.getRequests({ host: "providers.dev" }).length, directHits);

		// force: true bypasses both, still cannot take the cache back, and does not warn a second time.
		const forced = await bridge.ensureReadingsProviders(GATEWAY_SHARDS, { force: true });
		assert.equal(forced.snapshot?.dataset_version, newer.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(quiet)), [
			"direct /api/v3/meta unanswered",
			`mirror ${MIRROR_PREFIX}/meta 200`,
		]);
		assert.ok(fs.readFileSync(cachePath).equals(seeded), "force cannot downgrade the local snapshot");
		assert.deepEqual(readingsNotices(booted), [staleNotice], "one stale warning per cooldown");
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 4. after the 15-minute cooldown, quick direct returns and commits a newer direct generation with no mixed-source map (injected clock)", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-recover-");
	try {
		const stack = await startStack(sandbox, "recover");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const readings = await loadReadings(ext.gateway.dir);
		const agentDir = sandbox.makeSubdir("agent-recover");
		const fetches = recordFetches(sandbox);

		// Wired as start.ts wires the process client, with a clock this test can move in place of Date.now.
		let offsetMs = 0;
		const now = () => Date.now() + offsetMs;
		const lateFetch: typeof fetch = (input, init) => globalThis.fetch(input, init);
		const events: unknown[] = [];
		const warnings: string[] = [];
		const client = new readings.ReadingsClient({
			agentDir,
			fetch: lateFetch,
			now,
			onWarning: (message: string) => warnings.push(message),
			route: readings.createReadingsFallback({
				mirror: () => readings.mirrorOf(stack.pmx.baseUrl, stack.clientKey),
				fetch: lateFetch,
				now,
				onEvent: (event: unknown) => events.push(event),
			}),
		});
		const generation = async (rel: string, wanted: string) => {
			const catalog = await client.ensureProviders(GATEWAY_SHARDS);
			assert.equal(catalog.snapshot?.dataset_version, wanted, rel);
		};

		// Healthy direct: a newer generation than the gateway's, through quick direct alone.
		const local = { datasetVersion: "e2e-prf-local-g1", generatedAt: bumpInstant(stack.meta.generated_at, 60) };
		stack.fake.setProvidersDevDefault({ mode: "skew", ...local });
		await generation("first direct round", local.datasetVersion);
		assert.deepEqual(fetches.filter(isMirror), []);

		// A day later providers.dev stops answering and the mirror is older: direct cools down, the mirror is suppressed.
		leaveDirectUnanswered(stack.fake);
		offsetMs = 25 * HOUR_MS;
		const failed = fetches.length;
		await generation("stale mirror round", local.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(failed)), [
			"direct /api/v3/meta unanswered",
			`mirror ${MIRROR_PREFIX}/meta 200`,
		]);
		assert.deepEqual(events, [{ kind: "stale_suppressed", baseUrl: `${stack.pmx.baseUrl}/` }]);

		// providers.dev answers again with a newer generation, but 14:59 into the cooldown nothing is asked.
		const recovered = { datasetVersion: "e2e-prf-direct-g2", generatedAt: bumpInstant(stack.meta.generated_at, 120) };
		stack.fake.setProvidersDevDefault({ mode: "skew", ...recovered });
		offsetMs += COOLDOWN_MS - 1_000;
		const quiet = fetches.length;
		await generation("inside the cooldown", local.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(quiet)), []);

		// Past the cooldown: quick direct alone commits the newer direct generation.
		offsetMs += 2_000;
		const back = fetches.length;
		await generation("after the cooldown", recovered.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(back)), [
			"direct /api/v3/meta 200",
			...GATEWAY_SHARDS.map((shard) => `direct /api/v3/readings/${shard} 200`),
		]);
		const disk = readJson<DiskCache>(client.cachePath);
		assert.equal(disk.snapshot.dataset_version, recovered.datasetVersion);
		assert.deepEqual(Object.keys(disk.providers).sort(), [...GATEWAY_SHARDS]);
		for (const [provider, shard] of Object.entries(disk.providers)) {
			assert.equal(shard.body.meta.dataset_version, recovered.datasetVersion, `${provider} mixed into the new map`);
			assert.ok(shard.etag?.startsWith(`"skew-${recovered.datasetVersion}-`), `${provider} not from direct`);
		}
		assert.equal(events.length, 1, "no notice for a direct round");
		assert.equal(warnings.length, 1);
		assert.match(warnings[0], /^providers\.dev refresh failed: /);
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 5. a /gw sub-path gateway is read at /gw/v1/provimux/readings/v3/meta; an off-origin 302 is never followed and never gets the key", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-subpath-");
	try {
		const stack = await startStack(sandbox, "subpath");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const proxy = await startSubpathProxy(sandbox, stack.pmx.port);
		const trapSeen: SeenRequest[] = [];
		const trap = http.createServer((req, res) => {
			trapSeen.push({ path: req.url ?? "/", authorization: req.headers.authorization, redirected: false });
			res.writeHead(200, { "content-type": "application/json" }).end("{}");
		});
		const trapOrigin = await listenLoopback(sandbox, trap);
		const fetches = recordFetches(sandbox);
		leaveDirectUnanswered(stack.fake);
		const boot = async (dir: string) => {
			writeProvimuxConfig(dir, { baseUrl: `${proxy.origin}/gw`, apiKey: stack.clientKey });
			const booted = await bootPiSession({
				cwd: sandbox.workDir,
				agentDir: dir,
				hasUI: true,
				extensionFactories: [ext.createProvimuxExtension({ agentDir: dir })],
			});
			sandbox.onCleanup(() => booted.shutdown());
			assert.deepEqual(booted.extensionErrors, []);
			return booted;
		};
		const bearer = `Bearer ${stack.clientKey}`;

		// The mirror keeps the gateway's base path.
		const gwDir = sandbox.makeSubdir("agent-gw");
		const gwBoot = await boot(gwDir);
		assert.deepEqual(readingsNotices(gwBoot), [usingNotice(`${proxy.origin}/gw/`)]);
		const gwReadings = proxy.seen.filter((r) => r.path.includes("/provimux/readings/"));
		assert.deepEqual(
			gwReadings.map((r) => r.path).sort(),
			[`/gw${MIRROR_PREFIX}/meta`, ...GATEWAY_SHARDS.map((shard) => `/gw${MIRROR_PREFIX}/readings/${shard}`)].sort(),
		);
		for (const seen of gwReadings)
			assert.deepEqual(seen, { path: seen.path, authorization: bearer, redirected: false });
		assert.deepEqual(
			proxy.seen.filter((r) => !r.path.startsWith("/gw/")),
			[],
			"nothing is asked outside /gw",
		);
		const gwDisk = readJson<DiskCache>(path.join(gwDir, "tmp", CACHE_FILE));
		await assertOneGeneration(stack, gwDisk, stack.meta.dataset_version);

		// An off-origin 302 on the mirror fails the mirror leg: never followed, so the key never leaves the gateway.
		proxy.redirectReadingsTo(trapOrigin);
		const redirectDir = sandbox.makeSubdir("agent-redirect");
		const before = fetches.length;
		const redirectBoot = await boot(redirectDir);
		const redirectCalls = fetches.slice(before).filter((c) => isDirect(c) || isMirror(c));
		assert.deepEqual(redirectCalls.map(describeCall), [
			"direct /api/v3/meta unanswered",
			`mirror /gw${MIRROR_PREFIX}/meta unanswered`,
		]);
		assert.equal(redirectCalls[1].redirect, "error");
		assert.equal(redirectCalls[1].url.origin, proxy.origin);
		assert.deepEqual(
			proxy.seen.filter((r) => r.redirected),
			[{ path: `/gw${MIRROR_PREFIX}/meta`, authorization: bearer, redirected: true }],
		);
		assert.deepEqual(trapSeen, [], "the redirect target is never contacted");
		assert.deepEqual(readingsNotices(redirectBoot), []);
		assert.equal(fs.existsSync(path.join(redirectDir, "tmp", CACHE_FILE)), false);
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 6. PI_OFFLINE=1 sends no request and opens no socket on either leg, with a day-old cache and a healthy gateway", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-offline-");
	const prevOffline = process.env.PI_OFFLINE;
	try {
		const stack = await startStack(sandbox, "offline");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const readings = await loadReadings(ext.gateway.dir);
		const agentDir = sandbox.makeSubdir("agent-offline");
		const seed = new readings.ReadingsClient({
			agentDir,
			now: () => Date.now() - 25 * HOUR_MS,
			futureToleranceMs: 48 * HOUR_MS,
		});
		await seed.ensureProviders(GATEWAY_SHARDS);
		const cachePath = path.join(agentDir, "tmp", CACHE_FILE);
		const seeded = fs.readFileSync(cachePath);
		writeProvimuxConfig(agentDir, { baseUrl: stack.pmx.baseUrl, apiKey: stack.clientKey });
		writePiSettings(agentDir, keeperSettings);

		const fetches = recordFetches(sandbox);
		leaveDirectUnanswered(stack.fake);
		const sockets = netLog().length;
		process.env.PI_OFFLINE = "1";
		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: sandbox.workDir,
			agentDir,
			hasUI: true,
			extensionFactories: [
				ext.createProvimuxExtension({ agentDir }),
				ext.createCacheKeeperExtension({ agentDir }),
				observer.factory,
			],
		});
		sandbox.onCleanup(() => booted.shutdown());
		const catalog = await observer.getBridge().ensureReadingsProviders(GATEWAY_SHARDS, { force: true });

		assert.equal(catalog.snapshot?.dataset_version, stack.meta.dataset_version, "the held cache serves offline");
		assert.deepEqual(
			fetches.map((c) => c.url.href),
			[],
			"zero requests on the direct and mirror legs",
		);
		assert.deepEqual(netLog().slice(sockets), [], "zero sockets opened");
		assert.deepEqual(stack.fake.getRequests(), []);
		assert.ok(fs.readFileSync(cachePath).equals(seeded));
		assert.deepEqual(readingsNotices(booted), []);
		assertIsolated(stack);
	} finally {
		if (prevOffline === undefined) delete process.env.PI_OFFLINE;
		else process.env.PI_OFFLINE = prevOffline;
		await sandbox.dispose();
	}
});

// The main-branch mirror rule (RRC-04): the installed pair holds every file of the verified manifest at its sum on both
// sides, and nothing else but each package's own (identity.ts; fallback.ts in pi-provimux only). It holds for tarballs
// packed from main. A released pair need not hold it: pi-provimux 105.1.6 with pi-cache-keeper 0.13.5 differs in
// evaluate.ts, index.ts, profile-evidence.ts and types.ts, and 09-readings-release-compat checks that pair by behaviour.
test("[PRF-08] 7. installed pi-provimux and pi-cache-keeper hold the verified readings/ manifest byte for byte; identity.ts is each one's own, fallback.ts pi-provimux's alone", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-shared-");
	try {
		const artifacts = resolveArtifacts({ requireSite: false });
		const { gateway, keeper } = await unpackPairedExtensions(sandbox.makeSubdir("ext"), {
			gatewayArtifact: artifacts.gatewayExt,
			keeperArtifact: artifacts.keeperExt,
		});
		const sides = pairedSides(gateway.dir, keeper.dir);
		const [gatewayDir, keeperDir] = sides.map((side) => side.dir) as [string, string];
		const manifest = loadReadingsManifest();

		assertReadingsMirror(manifest, sides);
		assert.equal(readingsFiles(keeperDir).includes("fallback.ts"), false, "fallback.ts never ships in pi-cache-keeper");
		assert.deepEqual(readingsFiles(gatewayDir), [...manifest.keys(), ...PACKAGE_OWN["pi-provimux"]].sort());
		assert.deepEqual(readingsFiles(keeperDir), [...manifest.keys(), ...PACKAGE_OWN["pi-cache-keeper"]].sort());
		const identity = (dir: string) => fs.readFileSync(path.join(dir, "identity.ts"), "utf8");
		assert.ok(identity(gatewayDir).includes(`"${CACHE_FILE}"`));
		assert.ok(identity(keeperDir).includes(`"${KEEPER_CACHE_FILE}"`));
	} finally {
		await sandbox.dispose();
	}
});
