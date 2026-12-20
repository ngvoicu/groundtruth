/**
 * PRF-08: the readings come from the Provimux gateway alone.
 *
 * pi-provimux reads every reading from its gateway's copy of providers.dev's v3 dataset
 * (`/v1/provimux/readings/v3/{meta,readings/:provider}`) into `<agentDir>/tmp/provimux-readings.json`, and never asks
 * providers.dev: not when providers.dev is healthy and newer, and not when the gateway's readings are down, disabled,
 * missing, older or refused. A paired pi-cache-keeper reads its gateway models' readings through `provimux:bridge:v5`
 * (no cache of its own), and only a direct Pi route's through its own providers.dev client
 * (`cache-keeper-readings.json`).
 */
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
	type LoadedUnpackedExtensions,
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

// Pi runs in this process: record every socket it opens, as preload.mjs does for a Pi CLI.
await import(pathToFileURL(resolvePreloadPath()).href);

const UPSTREAM_CLAUDE_MODEL = "claude-sonnet-5-5";
const SINGLE_ALIAS = "e2e-sonnet";
/** The shards the gateway's protocol-3 accounts name, which pi-provimux loads at start. */
const GATEWAY_SHARDS = ["anthropic", "claude-subscription"] as const;
const MIRROR_PREFIX = "/v1/provimux/readings/v3";
const CACHE_FILE = "provimux-readings.json";
/** The copy earlier pi-provimux versions read from providers.dev directly: left as it was. */
const DIRECT_CACHE_FILE = "providers-dev-readings.json";
const KEEPER_CACHE_FILE = "cache-keeper-readings.json";
const HOUR_MS = 60 * 60_000;
/** How long Keeper's session-start refresh is given before the readings requests are counted. */
const KEEPER_SETTLE_MS = 300;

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
/** How the proxy answers the gateway's readings: an error status with its `error.code`, or a dropped connection. */
type ReadingsFault = { status: number; code: string } | "refused";

interface FetchCall {
	readonly url: URL;
	readonly headers: Headers;
	readonly redirect: RequestRedirect | undefined;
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
const keeperSettings = {
	cacheWarming: "off",
	cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
};
const settle = () => new Promise((resolve) => setTimeout(resolve, KEEPER_SETTLE_MS));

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

/** Every fetch made in this process: both extensions' readings transports resolve `globalThis.fetch` on each request. */
function recordFetches(sandbox: SandboxContext): FetchCall[] {
	const realFetch = globalThis.fetch;
	const calls: FetchCall[] = [];
	globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
		const call: FetchCall = {
			url: new URL(input instanceof Request ? input.url : String(input)),
			headers: new Headers(init?.headers),
			redirect: init?.redirect,
		};
		calls.push(call);
		const response = await realFetch(input, init);
		call.status = response.status;
		return response;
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
	fake.clearRecordings();
	return { fake, pmx, clientKey, siteOrigin: site.origin, meta, gatewayUa, gatewayShards, netMark };
}

/**
 * providers.dev, healthy, now serves a newer generation than the gateway holds: a client that asked it would take it.
 * Returns that generation's dataset version.
 */
function offerNewerDirect(stack: Stack): string {
	const datasetVersion = "e2e-prf-direct-newer";
	stack.fake.setProvidersDevDefault({
		mode: "skew",
		datasetVersion,
		generatedAt: bumpInstant(stack.meta.generated_at, 3600),
	});
	return datasetVersion;
}

/** What this process asked providers.dev (not the gateway's own requests). */
const piDirectPaths = (stack: Stack) =>
	stack.fake
		.getRequests({ host: "providers.dev" })
		.filter((r) => !String(r.headers["user-agent"] ?? "").startsWith("provimux/"))
		.map((r) => r.path);

/** Zero paid vendor calls, zero non-loopback sockets, no gateway egress after its start, no key on providers.dev. */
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
		`zero providers.dev requests carrying ${stack.gatewayUa} after the gateway's start`,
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

/** A day-old copy of `generation` in pi-provimux's cache file, written by its packed shared client from providers.dev. */
async function seedDayOldCache(
	stack: Stack,
	gatewayDir: string,
	agentDir: string,
	generation?: { datasetVersion: string; generatedAt: string },
): Promise<Buffer> {
	const index = path.join(gatewayDir, "extensions", "readings", "index.ts");
	const readings = (await loadExtensionModule<any>(index, { moduleCache: true })).mod;
	if (generation) stack.fake.setProvidersDevDefault({ mode: "skew", ...generation });
	const seed = new readings.ReadingsClient({
		agentDir,
		now: () => Date.now() - 25 * HOUR_MS,
		futureToleranceMs: 48 * HOUR_MS,
	});
	const catalog = await seed.ensureProviders(GATEWAY_SHARDS);
	assert.equal(catalog.snapshot?.dataset_version, generation?.datasetVersion ?? stack.meta.dataset_version);
	stack.fake.setProvidersDevDefault({ mode: "proxy" });
	stack.fake.clearRecordings();
	return fs.readFileSync(path.join(agentDir, "tmp", CACHE_FILE));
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

/**
 * A reverse proxy serving the gateway under `basePath`. Its readings GETs can be failed (an error status, or the
 * connection dropped) or redirected to another origin; everything else reaches the gateway as sent.
 */
async function startGatewayProxy(sandbox: SandboxContext, gatewayPort: number, basePath = "") {
	const seen: SeenRequest[] = [];
	let redirectTo: string | null = null;
	let fault: ReadingsFault | null = null;
	const server = http.createServer((req, res) => {
		const reqPath = req.url ?? "/";
		const upstreamPath = reqPath.startsWith(`${basePath}/`) ? reqPath.slice(basePath.length) : null;
		const readings = upstreamPath?.startsWith(`${MIRROR_PREFIX}/`) === true;
		const failure = readings ? fault : null;
		const redirected = readings && redirectTo !== null;
		seen.push({ path: reqPath, authorization: req.headers.authorization, redirected });
		if (upstreamPath === null) {
			res.writeHead(404).end();
			return;
		}
		if (failure === "refused") {
			req.socket.destroy();
			return;
		}
		if (failure) {
			res.writeHead(failure.status, { "content-type": "application/json" });
			res.end(JSON.stringify({ error: { code: failure.code } }));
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
		baseUrl: `${origin}${basePath}`,
		seen,
		redirectReadingsTo(target: string) {
			redirectTo = target;
		},
		failReadings(next: ReadingsFault | null) {
			fault = next;
		},
	};
}

/** A Pi session with both extensions of the pair, and a bridge observer, at `baseUrl`. */
async function bootPaired(
	sandbox: SandboxContext,
	ext: LoadedUnpackedExtensions,
	agentDir: string,
	connection: { baseUrl: string; apiKey: string },
) {
	writeProvimuxConfig(agentDir, connection);
	writePiSettings(agentDir, keeperSettings);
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
	return { booted, observer };
}

/** Runs a slash command and returns what it notified. */
async function command(booted: BootedPiSession, text: string): Promise<string[]> {
	const before = booted.notifications.length;
	await booted.session.prompt(text);
	return booted.notifications.slice(before).map((n) => n.message);
}

test("[PRF-08] 1. paired Pi reads the gateway's readings alone: a healthy, newer providers.dev is never asked; 0600 atomic provimux-readings.json of the gateway's generation; the old providers-dev-readings.json left as it was; Keeper's gateway models over provimux:bridge:v5 with no cache of its own; 304 revalidation", async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "local");
	const sandbox = createSandbox("pi-e2e-prf-gateway-");
	try {
		const stack = await startStack(sandbox, "gateway");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-paired");
		// The copy an earlier pi-provimux read from providers.dev: neither read, nor changed, nor removed.
		fs.mkdirSync(path.join(agentDir, "tmp"), { recursive: true, mode: 0o700 });
		const oldCopyPath = path.join(agentDir, "tmp", DIRECT_CACHE_FILE);
		fs.writeFileSync(oldCopyPath, '{"format":2,"left":"as it was"}\n', { mode: 0o600 });
		const oldCopy = fs.readFileSync(oldCopyPath);
		const newer = offerNewerDirect(stack);
		const fetches = recordFetches(sandbox);

		const { booted, observer } = await bootPaired(sandbox, ext, agentDir, {
			baseUrl: stack.pmx.baseUrl,
			apiKey: stack.clientKey,
		});
		await settle();

		// One round, on the gateway: pi-provimux's start, which Keeper's gateway models share over the bridge.
		const startRound = [
			`mirror ${MIRROR_PREFIX}/meta 200`,
			...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 200`),
		];
		assert.deepEqual(readingsCalls(fetches), startRound);
		for (const call of fetches.filter(isMirror)) {
			assert.equal(call.url.origin, stack.pmx.baseUrl);
			assert.equal(call.headers.get("authorization"), `Bearer ${stack.clientKey}`);
			assert.equal(call.redirect, "error");
		}
		assert.deepEqual(readingsNotices(booted), []);

		const cachePath = path.join(agentDir, "tmp", CACHE_FILE);
		assert.equal(fs.statSync(cachePath).mode & 0o777, 0o600);
		assert.deepEqual(
			fs.readdirSync(path.dirname(cachePath)).filter((file) => file.endsWith(".tmp")),
			[],
			"atomic write leaves no temp file",
		);
		const disk = readJson<DiskCache>(cachePath);
		assert.deepEqual(Object.keys(disk.providers).sort(), [...GATEWAY_SHARDS]);
		await assertOneGeneration(stack, disk, stack.meta.dataset_version);
		assert.notEqual(disk.snapshot.dataset_version, newer);
		assert.ok(fs.readFileSync(oldCopyPath).equals(oldCopy), `${DIRECT_CACHE_FILE} is left as it was`);

		// Keeper: the gateway's catalog through the bridge, nothing of its own.
		const bridgeCatalog = observer.getBridge().getReadingsCatalog();
		assert.equal(bridgeCatalog.snapshot?.dataset_version, stack.meta.dataset_version);
		for (const shard of GATEWAY_SHARDS) assert.equal(bridgeCatalog.hasProvider(shard), true, shard);
		assert.equal(fs.existsSync(path.join(agentDir, "tmp", KEEPER_CACHE_FILE)), false, "paired keeper writes no cache");

		// A forced round through the bridge revalidates every held validator on the gateway with 304s.
		const beforeForced = fetches.length;
		const forced = await observer.getBridge().ensureReadingsProviders([...GATEWAY_SHARDS], { force: true });
		assert.equal(forced.snapshot?.dataset_version, stack.meta.dataset_version);
		const revalidation = fetches.slice(beforeForced).filter(isMirror);
		assert.deepEqual(revalidation.map(describeCall), [
			`mirror ${MIRROR_PREFIX}/meta 304`,
			...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 304`),
		]);
		const held = readJson<DiskCache>(cachePath);
		assert.equal(revalidation[0].headers.get("if-none-match"), held.meta.etag);
		for (const [index, shard] of GATEWAY_SHARDS.entries()) {
			assert.equal(revalidation[index + 1].headers.get("if-none-match"), held.providers[shard].etag, shard);
		}
		await assertOneGeneration(stack, held, stack.meta.dataset_version);

		// Keeper's own forced refresh reads its gateway models' data through the bridge, from the gateway alone.
		const beforeRefresh = fetches.length;
		const refreshed = await command(booted, "/cache-keeper-refresh");
		assert.deepEqual(
			refreshed.filter((message) => message.includes("could not fetch")),
			[],
		);
		assert.deepEqual(readingsCalls(fetches.slice(beforeRefresh)), [
			`mirror ${MIRROR_PREFIX}/meta 304`,
			...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 304`),
		]);
		assert.equal(fs.existsSync(path.join(agentDir, "tmp", KEEPER_CACHE_FILE)), false);

		assert.deepEqual(fetches.filter(isDirect).map(describeCall), [], "this process never asks providers.dev");
		assert.deepEqual(piDirectPaths(stack), []);
		assert.ok(fs.readFileSync(oldCopyPath).equals(oldCopy));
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

test("[PRF-08] 3. gateway older than the local copy: local snapshot kept, one stale warning, non-forced rounds send nothing, force cannot downgrade or warn again, providers.dev never asked", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-stale-");
	try {
		const stack = await startStack(sandbox, "stale");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-stale");

		// A day-old local copy of a newer generation than the gateway holds; providers.dev then serves a newer one still.
		const local = { datasetVersion: "e2e-prf-local-newer", generatedAt: bumpInstant(stack.meta.generated_at, 60) };
		const seeded = await seedDayOldCache(stack, ext.gateway.dir, agentDir, local);
		const cachePath = path.join(agentDir, "tmp", CACHE_FILE);
		offerNewerDirect(stack);

		writeProvimuxConfig(agentDir, { baseUrl: stack.pmx.baseUrl, apiKey: stack.clientKey });
		const fetches = recordFetches(sandbox);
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
		assert.deepEqual(readingsCalls(fetches), [`mirror ${MIRROR_PREFIX}/meta 200`]);
		assert.deepEqual(readingsNotices(booted), [staleNotice]);
		assert.ok(fs.readFileSync(cachePath).equals(seeded), "the local snapshot stays as it was");
		const bridge = observer.getBridge();
		assert.equal(bridge.getReadingsCatalog().snapshot?.dataset_version, local.datasetVersion);

		// The gateway left alone for 15 min: a non-forced round, though due, sends nothing.
		const quiet = fetches.length;
		const kept = await bridge.ensureReadingsProviders([...GATEWAY_SHARDS, "openai"]);
		assert.equal(kept.snapshot?.dataset_version, local.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(quiet)), [], "no request inside the 15-minute suppression");

		// force: true asks the gateway again, still cannot take the cache back, and does not warn a second time.
		const forced = await bridge.ensureReadingsProviders(GATEWAY_SHARDS, { force: true });
		assert.equal(forced.snapshot?.dataset_version, local.datasetVersion);
		assert.deepEqual(readingsCalls(fetches.slice(quiet)), [`mirror ${MIRROR_PREFIX}/meta 200`]);
		assert.ok(fs.readFileSync(cachePath).equals(seeded), "force cannot downgrade the local snapshot");
		assert.deepEqual(readingsNotices(booted), [staleNotice], "one stale warning per suppression");
		assert.deepEqual(piDirectPaths(stack), [], "providers.dev, newer still, is never asked");
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 4. gateway readings failing (503 unavailable/disabled, /meta 404, 500, refused, a missing shard): neither extension asks providers.dev; a cold start stays without readings and Keeper names the gateway; a held copy is kept", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-failing-");
	try {
		const stack = await startStack(sandbox, "failing");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const proxy = await startGatewayProxy(sandbox, stack.pmx.port);
		const agentDir = sandbox.makeSubdir("agent-failing");
		const tmp = path.join(agentDir, "tmp");
		const cachePath = path.join(tmp, CACHE_FILE);
		const unheld = stack.meta.directory.providers.find((provider) => !stack.gatewayShards.includes(provider))!;
		offerNewerDirect(stack);
		const fetches = recordFetches(sandbox);

		// Cold start while the gateway's readings are unavailable: one gateway request, no copy anywhere.
		proxy.failReadings({ status: 503, code: "readings_unavailable" });
		const { booted, observer } = await bootPaired(sandbox, ext, agentDir, {
			baseUrl: proxy.baseUrl,
			apiKey: stack.clientKey,
		});
		await settle();
		assert.deepEqual(readingsCalls(fetches), [`mirror ${MIRROR_PREFIX}/meta 503`]);
		assert.ok(booted.modelRuntime.getModel("provimux", SINGLE_ALIAS), "the gateway's models register without readings");
		const bridge = observer.getBridge();
		assert.equal(bridge.getReadingsCatalog().snapshot, null);
		for (const file of [CACHE_FILE, KEEPER_CACHE_FILE, DIRECT_CACHE_FILE]) {
			assert.equal(fs.existsSync(path.join(tmp, file)), false, file);
		}
		assert.deepEqual(readingsNotices(booted), []);

		// Keeper's forced refresh asks the gateway again through the bridge, and says the gateway served nothing.
		const beforeRefresh = fetches.length;
		const refreshed = await command(booted, "/cache-keeper-refresh");
		assert.deepEqual(readingsCalls(fetches.slice(beforeRefresh)), [`mirror ${MIRROR_PREFIX}/meta 503`]);
		assert.ok(
			refreshed.some((message) =>
				message.startsWith("pi-cache-keeper could not fetch the model data from the Provimux gateway: "),
			),
			refreshed.join("\n"),
		);
		assert.equal(fs.existsSync(path.join(tmp, KEEPER_CACHE_FILE)), false);

		// The gateway serves again: a forced round takes its generation, not providers.dev's newer one.
		proxy.failReadings(null);
		const recovered = fetches.length;
		const loaded = await bridge.ensureReadingsProviders([...GATEWAY_SHARDS], { force: true });
		assert.equal(loaded.snapshot?.dataset_version, stack.meta.dataset_version);
		assert.deepEqual(readingsCalls(fetches.slice(recovered)), [
			`mirror ${MIRROR_PREFIX}/meta 200`,
			...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 200`),
		]);
		await assertOneGeneration(stack, readJson<DiskCache>(cachePath), stack.meta.dataset_version);
		const held = fs.readFileSync(cachePath);

		// Each failure keeps the held copy; force bypasses each backoff, and only the gateway is asked.
		const faults: ReadonlyArray<[ReadingsFault, string]> = [
			[{ status: 503, code: "readings_disabled" }, "503"],
			[{ status: 404, code: "not_found" }, "404"],
			[{ status: 500, code: "internal" }, "500"],
			["refused", "unanswered"],
		];
		for (const [fault, answered] of faults) {
			proxy.failReadings(fault);
			const before = fetches.length;
			const kept = await bridge.ensureReadingsProviders([...GATEWAY_SHARDS], { force: true });
			const label = JSON.stringify(fault);
			assert.equal(kept.snapshot?.dataset_version, stack.meta.dataset_version, label);
			assert.deepEqual(readingsCalls(fetches.slice(before)), [`mirror ${MIRROR_PREFIX}/meta ${answered}`], label);
			assert.ok(fs.readFileSync(cachePath).equals(held), `${label}: the held copy stays`);
			if (fault !== "refused" && fault.code === "readings_disabled") {
				// Left alone for 15 min: a round that would load a missing shard sends nothing.
				const quiet = fetches.length;
				await bridge.ensureReadingsProviders([unheld]);
				assert.deepEqual(readingsCalls(fetches.slice(quiet)), [], "suppressed after readings_disabled");
			}
		}

		// A shard the gateway holds none of stays missing: 404 reading_not_cached, never asked of providers.dev.
		proxy.failReadings(null);
		const beforeMissing = fetches.length;
		const partial = await bridge.ensureReadingsProviders([...GATEWAY_SHARDS, unheld], { force: true });
		assert.equal(partial.hasProvider(unheld), false, unheld);
		for (const shard of GATEWAY_SHARDS) assert.equal(partial.hasProvider(shard), true, shard);
		assert.deepEqual(readingsCalls(fetches.slice(beforeMissing)), [
			`mirror ${MIRROR_PREFIX}/meta 304`,
			...[...GATEWAY_SHARDS, unheld]
				.sort()
				.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} ${shard === unheld ? 404 : 304}`),
		]);
		const remembered = fetches.length;
		await bridge.ensureReadingsProviders([unheld]);
		assert.deepEqual(readingsCalls(fetches.slice(remembered)), [], "the missing shard is not asked again");

		assert.deepEqual(fetches.filter(isDirect).map(describeCall), [], "this process never asks providers.dev");
		assert.deepEqual(piDirectPaths(stack), []);
		assert.equal(fs.existsSync(path.join(tmp, KEEPER_CACHE_FILE)), false);
		assert.equal(fs.existsSync(path.join(tmp, DIRECT_CACHE_FILE)), false);
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 5. Keeper's route split: a direct Pi route (OpenAI key) reads providers.dev through Keeper's own client into cache-keeper-readings.json and models.json; the gateway's shards come from the gateway alone", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-split-");
	try {
		const stack = await startStack(sandbox, "split");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-split");
		writeCredentialsFile(agentDir, { openai: { type: "api_key", key: makeSyntheticKey("oa", "prf") } });
		const fetches = recordFetches(sandbox);

		const { observer } = await bootPaired(sandbox, ext, agentDir, {
			baseUrl: stack.pmx.baseUrl,
			apiKey: stack.clientKey,
		});
		const modelsPath = path.join(agentDir, "models.json");
		await waitUntil(
			() => {
				if (!fs.existsSync(modelsPath)) return false;
				const overrides = readJson<any>(modelsPath).providers?.openai?.modelOverrides;
				return overrides !== undefined && Object.keys(overrides).length > 0;
			},
			{ timeoutMs: 10_000, label: "Keeper's openai modelOverrides from its own providers.dev readings" },
		);
		await settle();

		// The gateway: pi-provimux's round for the gateway's models. It holds openai too, but a direct route is never
		// read there.
		assert.ok(stack.gatewayShards.includes("openai"), "the gateway holds openai");
		assert.deepEqual(readingsCalls(fetches.filter(isMirror)), [
			`mirror ${MIRROR_PREFIX}/meta 200`,
			...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard} 200`),
		]);
		// providers.dev: Keeper's own round for the direct model, with no key, and none of the gateway's shards.
		assert.deepEqual(readingsCalls(fetches.filter(isDirect)), [
			"direct /api/v3/meta 200",
			"direct /api/v3/readings/openai 200",
		]);
		for (const call of fetches.filter(isDirect)) assert.equal(call.headers.get("authorization"), null);
		assert.deepEqual(piDirectPaths(stack), ["/api/v3/meta", "/api/v3/readings/openai"]);

		const tmp = path.join(agentDir, "tmp");
		const gatewayDisk = readJson<DiskCache>(path.join(tmp, CACHE_FILE));
		assert.deepEqual(Object.keys(gatewayDisk.providers).sort(), [...GATEWAY_SHARDS]);
		await assertOneGeneration(stack, gatewayDisk, stack.meta.dataset_version);
		const keeperCachePath = path.join(tmp, KEEPER_CACHE_FILE);
		assert.equal(fs.statSync(keeperCachePath).mode & 0o777, 0o600);
		const keeperDisk = readJson<DiskCache>(keeperCachePath);
		assert.deepEqual(Object.keys(keeperDisk.providers), ["openai"]);
		await assertOneGeneration(stack, keeperDisk, stack.meta.dataset_version);
		assert.equal(fs.existsSync(path.join(tmp, DIRECT_CACHE_FILE)), false);

		const bridgeCatalog = observer.getBridge().getReadingsCatalog();
		assert.equal(bridgeCatalog.hasProvider("openai"), false, "the direct route's shard is never read from the gateway");
		for (const shard of GATEWAY_SHARDS) assert.equal(bridgeCatalog.hasProvider(shard), true, shard);
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 6. a /gw sub-path gateway is read at /gw/v1/provimux/readings/v3/meta; an off-origin 302 is never followed and never gets the key", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-subpath-");
	try {
		const stack = await startStack(sandbox, "subpath");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const proxy = await startGatewayProxy(sandbox, stack.pmx.port, "/gw");
		const trapSeen: SeenRequest[] = [];
		const trap = http.createServer((req, res) => {
			trapSeen.push({ path: req.url ?? "/", authorization: req.headers.authorization, redirected: false });
			res.writeHead(200, { "content-type": "application/json" }).end("{}");
		});
		const trapOrigin = await listenLoopback(sandbox, trap);
		offerNewerDirect(stack);
		const fetches = recordFetches(sandbox);
		const boot = async (dir: string) => {
			writeProvimuxConfig(dir, { baseUrl: proxy.baseUrl, apiKey: stack.clientKey });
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

		// The readings keep the gateway's base path.
		const gwDir = sandbox.makeSubdir("agent-gw");
		const gwBoot = await boot(gwDir);
		assert.deepEqual(readingsNotices(gwBoot), []);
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

		// An off-origin 302 on the readings fails the round: never followed, so the key never leaves the gateway.
		proxy.redirectReadingsTo(trapOrigin);
		const redirectDir = sandbox.makeSubdir("agent-redirect");
		const before = fetches.length;
		const redirectBoot = await boot(redirectDir);
		const redirectCalls = fetches.slice(before).filter((c) => isDirect(c) || isMirror(c));
		assert.deepEqual(redirectCalls.map(describeCall), [`mirror /gw${MIRROR_PREFIX}/meta unanswered`]);
		assert.equal(redirectCalls[0].redirect, "error");
		assert.equal(redirectCalls[0].url.origin, proxy.origin);
		assert.deepEqual(
			proxy.seen.filter((r) => r.redirected),
			[{ path: `/gw${MIRROR_PREFIX}/meta`, authorization: bearer, redirected: true }],
		);
		assert.deepEqual(trapSeen, [], "the redirect target is never contacted");
		assert.deepEqual(readingsNotices(redirectBoot), []);
		assert.equal(fs.existsSync(path.join(redirectDir, "tmp", CACHE_FILE)), false);
		assert.deepEqual(piDirectPaths(stack), [], "providers.dev is never asked");
		assertIsolated(stack);
	} finally {
		await sandbox.dispose();
	}
});

test("[PRF-08] 7. PI_OFFLINE=1 sends no request and opens no socket, with a day-old copy and a healthy gateway", async () => {
	assertInsideContainer();
	const sandbox = createSandbox("pi-e2e-prf-offline-");
	const prevOffline = process.env.PI_OFFLINE;
	try {
		const stack = await startStack(sandbox, "offline");
		const ext = await unpackAndLoadExtensions(sandbox.makeSubdir("ext"));
		const agentDir = sandbox.makeSubdir("agent-offline");
		const seeded = await seedDayOldCache(stack, ext.gateway.dir, agentDir);
		const cachePath = path.join(agentDir, "tmp", CACHE_FILE);

		const fetches = recordFetches(sandbox);
		const sockets = netLog().length;
		process.env.PI_OFFLINE = "1";
		const { booted, observer } = await bootPaired(sandbox, ext, agentDir, {
			baseUrl: stack.pmx.baseUrl,
			apiKey: stack.clientKey,
		});
		const catalog = await observer.getBridge().ensureReadingsProviders(GATEWAY_SHARDS, { force: true });

		assert.equal(catalog.snapshot?.dataset_version, stack.meta.dataset_version, "the held copy serves offline");
		assert.deepEqual(
			fetches.map((c) => c.url.href),
			[],
			"zero requests to the gateway and to providers.dev",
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
// sides, and nothing else but each package's own (identity.ts; fallback.ts, the gateway readings client, in pi-provimux
// only). It holds for tarballs packed from main; 09-readings-release-compat checks the candidate pair by behaviour.
test("[PRF-08] 8. installed pi-provimux and pi-cache-keeper hold the verified readings/ manifest byte for byte; identity.ts is each one's own, fallback.ts pi-provimux's alone", async () => {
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
		const gatewayClient = fs.readFileSync(path.join(gatewayDir, "fallback.ts"), "utf8");
		assert.match(gatewayClient, /export function createGatewayReadingsClient\(/);
		assert.doesNotMatch(gatewayClient, /createReadingsFallback|PROVIDERS_DEV_V3_API/);
	} finally {
		await sandbox.dispose();
	}
});
