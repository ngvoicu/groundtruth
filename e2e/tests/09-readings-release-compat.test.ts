/**
 * RRC-06 (B): the candidate package pair, run together offline against providers.dev's API v3.
 *
 * `pi-provimux` and `pi-cache-keeper` at `CANDIDATE_GATEWAY_REF` / `CANDIDATE_KEEPER_REF` (both `main` by default)
 * are unpacked from git with `git archive` (keeping what `npm pack` keeps; no npm, no registry) and booted in a real
 * Pi 1.11.0 session (pi-provimux, pi-cache-keeper and a bridge observer on `provimux:bridge:v5`) against in-process
 * answers: a Provimux gateway listing one Protocol 3 model per lifetime source, with its readings
 * (`/v1/provimux/readings/v3`) serving or failing, and providers.dev itself (`/api/v3`, always answering). `fetch` is
 * answered in this process and the preload denies every other connect, so no request leaves it. The readings are
 * `src/fixtures/readings-tiers.ts`: lifetimes resting on `models.dev`, `pi.dev` (Tier 3), `provider-docs`,
 * `providers.dev` (Tier 2), `measured` (Tier 1), one withheld, one with no cache, a subscription that includes its use
 * on a models.dev lifetime, and a shard for a model of Pi's own. Both fixtures this suite family serves (the tiers and
 * `site-proc.ts`'s minimal site) are first held to the candidate's own v3 validators, so a reader that fails closed
 * never hides a bad fixture.
 *
 * The contract checked: pi-provimux reads every reading from the gateway alone (`provimux-readings.json`) and never
 * asks providers.dev, whether the gateway serves its readings or fails; a paired pi-cache-keeper reads its gateway
 * models' readings through the bridge, and asks providers.dev (`cache-keeper-readings.json`) only for a direct Pi
 * route's.
 *
 * Each package's newest release, and an older one, is paired with the other candidate to check the partial upgrade
 * boundary, in both load orders. Keeper's own tests that need a pi-provimux checkout beside it are run on the two
 * candidates' trees side by side, where none may be skipped.
 * Skipped where the sibling git repositories are not (inside the E2E container).
 *
 *     node --test tests/09-readings-release-compat.test.ts
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, describe, test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
	codexList,
	DIRECT_ROUTE,
	protocol3List,
	TIER_CASES,
	type TierCase,
	type TiersDataset,
	tiersDataset,
} from "../src/fixtures/readings-tiers.ts";
import { createMinimalSiteFixture, SITE_API } from "../src/fixtures/site-proc.ts";
import {
	commitOf,
	extractAt,
	extractPackage,
	findPackageRepo,
	newestRelease,
	type PackageTree,
} from "../src/harness/git-trees.ts";
import { loadExtensionFactory, loadExtensionModule, resolveKeeperModule } from "../src/harness/pack.ts";
import {
	type BootedPiSession,
	type BridgeObserver,
	bootPiSession,
	createBridgeObserver,
	waitUntil,
	writeCredentialsFile,
	writePiSettings,
	writeProvimuxConfig,
} from "../src/harness/pi-session.ts";
import {
	assertReadingsMirror,
	loadReadingsManifest,
	MANIFEST_FIXTURE,
	PACKAGE_OWN,
	pairedSides,
	parseReadingsManifest,
	readingsFiles,
} from "../src/harness/readings-manifest.ts";
import { resolvePreloadPath } from "../src/harness/sandbox.ts";

// Every socket this process opens is recorded, and any to a host other than this machine refused.
await import(pathToFileURL(resolvePreloadPath()).href);

const GATEWAY_BASE = "http://gateway.invalid:18531";
const MIRROR_PREFIX = "/v1/provimux/readings/v3";
const GATEWAY_KEY = ["sk", "e2e", "compat", "0".repeat(20)].join("-");
const GATEWAY_CACHE_FILE = "provimux-readings.json";
const KEEPER_CACHE_FILE = "cache-keeper-readings.json";
/** The copies earlier pi-provimux versions read from providers.dev (v3, then v2): both left as they were. */
const OLD_GATEWAY_CACHE_FILES = ["providers-dev-readings.json", "providers-dev-readings-v2.json"] as const;
const READINGS_CACHE_FORMAT = 2;
/** The shards the gateway's models name, which pi-provimux loads at start. */
const GATEWAY_SHARDS = ["acme", "acme-plan"] as const;
/** How long Keeper's session-start refresh is given before the readings requests are counted. */
const KEEPER_SETTLE_MS = 300;

/** The fields of a published `Reading` (a closed object on the site); the clients read past any other field. */
const READING_FIELDS = new Set([
	"model",
	"name",
	"listing_only",
	"access",
	"release_date",
	"variants",
	"limits",
	"modalities",
	"effort_levels",
	"effort_default",
	"apis",
	"effort_updates",
	"service_tiers",
	"price",
	"cache",
]);

const PAIR = {
	label: "candidate",
	gatewayRef: process.env.CANDIDATE_GATEWAY_REF ?? "main",
	keeperRef: process.env.CANDIDATE_KEEPER_REF ?? "main",
} as const;

/** A gateway release from before the bridge's version 5: it stays detached, and reads nothing from its gateway. */
const GATEWAY_BEFORE_V5 = "v105.1.7";
/** A keeper release from before it: it stays detached, and knows nothing of the gateway's models. */
const KEEPER_BEFORE_V5 = "v0.14.0";
/** The newest releases, which people install beside a candidate: after a release, name its tag here. */
const NEWEST_GATEWAY = "v105.3.2";
const NEWEST_KEEPER = "v0.18.0";

/**
 * What the keeper must make of each case, by the source its lifetime rests on: a published lifetime is kept warm
 * whatever its source (an imported one is shown as such, never a reason to refuse); none at all halts keep-warm.
 */
type Refresh = "quoted" | "no lifetime";
const EXPECTED: Readonly<Record<string, { source: string | null; billing: string; refresh: Refresh }>> = {
	"atlas-md": { source: "models.dev", billing: "per_use", refresh: "quoted" },
	"atlas-pi": { source: "pi.dev", billing: "per_use", refresh: "quoted" },
	"atlas-measured": { source: "measured", billing: "per_use", refresh: "quoted" },
	"atlas-docs": { source: "provider-docs", billing: "per_use", refresh: "quoted" },
	"atlas-pdev": { source: "providers.dev", billing: "per_use", refresh: "quoted" },
	"atlas-withheld": { source: null, billing: "per_use", refresh: "no lifetime" },
	"atlas-nocache": { source: null, billing: "per_use", refresh: "no lifetime" },
	"atlas-plan": { source: "models.dev", billing: "included", refresh: "quoted" },
};

const gatewayRepo = findPackageRepo("pi-provimux");
const keeperRepo = findPackageRepo("pi-cache-keeper");
const skip = gatewayRepo.dir === null ? gatewayRepo.reason : keeperRepo.dir === null ? keeperRepo.reason : undefined;

const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "pi-e2e-release-compat-"));
after(() => fs.rmSync(scratch, { recursive: true, force: true }));

type NetEntry = { kind: string; allowed: boolean; host: string | null; port: number | null };
const netLog = (): readonly NetEntry[] =>
	((globalThis as Record<symbol, unknown>)[Symbol.for("pi-stack-e2e.net-log.v1")] as NetEntry[] | undefined) ?? [];

interface Seen {
	readonly leg: "direct" | "mirror" | "gateway";
	readonly path: string;
	readonly authorization: string | null;
}

const json = (body: unknown, status = 200) =>
	new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** How the gateway answers its readings: serving them, an error status with its `error.code`, or no connection. */
type GatewayReadings = "serving" | { readonly status: number; readonly code: string } | "refused";
const FAILING_READINGS: ReadonlyArray<readonly [string, GatewayReadings]> = [
	["503 readings_unavailable", { status: 503, code: "readings_unavailable" }],
	["503 readings_disabled", { status: 503, code: "readings_disabled" }],
	["/meta 404 (no readings mirror)", { status: 404, code: "not_found" }],
	["connection refused", "refused"],
];

/** Answers `fetch` in this process: the gateway, its readings as `gatewayReadings` says, and providers.dev. */
function answerFetch(data: TiersDataset, gatewayReadings: GatewayReadings) {
	const seen: Seen[] = [];
	const unanswered: string[] = [];
	const previous = globalThis.fetch;
	const readings = (route: string) => {
		if (route === "/meta") return json(data.meta);
		const shard = route.startsWith("/readings/") ? data.shards.get(route.slice("/readings/".length)) : undefined;
		return shard ? json(shard) : json({ error: { code: "reading_not_cached" } }, 404);
	};
	globalThis.fetch = (async (input: string | URL | Request, init: RequestInit = {}) => {
		const url = new URL(input instanceof Request ? input.url : String(input));
		const headers = new Headers(init.headers ?? (input instanceof Request ? input.headers : undefined));
		const authorization = headers.get("authorization");
		if (url.hostname === "providers.dev" && url.pathname.startsWith(`${SITE_API}/`)) {
			seen.push({ leg: "direct", path: url.pathname, authorization });
			return readings(url.pathname.slice(SITE_API.length));
		}
		if (url.origin === GATEWAY_BASE && url.pathname.startsWith(`${MIRROR_PREFIX}/`)) {
			seen.push({ leg: "mirror", path: url.pathname, authorization });
			if (gatewayReadings === "refused") throw new TypeError("fetch failed");
			if (gatewayReadings !== "serving") return json({ error: { code: gatewayReadings.code } }, gatewayReadings.status);
			if (authorization !== `Bearer ${GATEWAY_KEY}`) return json({ error: { code: "unauthorized" } }, 401);
			return readings(url.pathname.slice(MIRROR_PREFIX.length));
		}
		if (url.origin === GATEWAY_BASE && url.pathname === "/v1/models") {
			const protocol3 = headers.get("x-provimux-protocol") === "3";
			seen.push({ leg: "gateway", path: `${url.pathname}${protocol3 ? " (protocol 3)" : url.search}`, authorization });
			if (authorization !== `Bearer ${GATEWAY_KEY}`) return json({ error: { code: "unauthorized" } }, 401);
			return json(url.searchParams.has("client_version") ? codexList() : protocol3List());
		}
		unanswered.push(url.href);
		throw new TypeError(`not answered in this test: ${url.href}`);
	}) as typeof fetch;
	const readingsAsked = () => seen.filter((s) => s.leg !== "gateway").map((s) => `${s.leg} ${s.path}`);
	return { seen, unanswered, readingsAsked, restore: () => (globalThis.fetch = previous) };
}

interface Trees {
	readonly gateway: PackageTree;
	readonly keeper: PackageTree;
}
let held: Trees | undefined;

/** Both packages at the candidate refs, unpacked once per run. */
function trees(): Trees {
	if (held) return held;
	const root = path.join(scratch, PAIR.label);
	held = {
		gateway: extractPackage(gatewayRepo.dir!, PAIR.gatewayRef, path.join(root, "ext-gateway")),
		keeper: extractPackage(keeperRepo.dir!, PAIR.keeperRef, path.join(root, "ext-keeper")),
	};
	return held;
}

interface Booted {
	readonly booted: BootedPiSession;
	readonly observer: BridgeObserver;
	readonly agentDir: string;
	readonly net: ReturnType<typeof answerFetch>;
}

let boots = 0;
/**
 * A Pi session with both extensions of the pair and a bridge observer, the gateway's readings answering as
 * `gatewayReadings` says, and `credentials` for Pi's own providers. The copies earlier pi-provimux versions kept are
 * there before it starts.
 */
async function bootPair(
	data: TiersDataset,
	gatewayReadings: GatewayReadings,
	credentials: Record<string, Record<string, unknown>> = {},
	{ gateway, keeper }: Trees = trees(),
	keeperFirst = false,
): Promise<Booted> {
	const root = path.join(scratch, `${PAIR.label}-boot-${++boots}`);
	const agentDir = path.join(root, "agent");
	fs.mkdirSync(path.join(agentDir, "tmp"), { recursive: true, mode: 0o700 });
	for (const file of OLD_GATEWAY_CACHE_FILES) {
		fs.writeFileSync(path.join(agentDir, "tmp", file), `{"left":"${file}"}\n`, { mode: 0o600 });
	}
	writeProvimuxConfig(agentDir, { baseUrl: GATEWAY_BASE, apiKey: GATEWAY_KEY });
	if (Object.keys(credentials).length > 0) writeCredentialsFile(agentDir, credentials);
	// Keep-warm on (2 hours), so the keeper's status says what it does with each lifetime.
	writePiSettings(agentDir, {
		cacheWarming: "off",
		cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 120 },
	});
	const [gatewayFactory, keeperFactory] = await Promise.all([
		loadExtensionFactory(gateway.dir, "createProvimuxExtension"),
		loadExtensionFactory(keeper.dir, "createCacheKeeperExtension"),
	]);
	const net = answerFetch(data, gatewayReadings);
	try {
		const observer = createBridgeObserver({ agentDir });
		const factories = [gatewayFactory.factory({ agentDir }), keeperFactory.factory({ agentDir })];
		if (keeperFirst) factories.reverse();
		const booted = await bootPiSession({
			cwd: path.join(root, "work"),
			agentDir,
			hasUI: true,
			extensionFactories: [...factories, observer.factory],
		});
		await waitUntil(() => TIER_CASES.every((c) => booted.modelRuntime.getModel("provimux", c.slug) !== undefined), {
			label: "every gateway model registered",
		});
		const readsItsGateway = gateway.ref !== GATEWAY_BEFORE_V5;
		if (readsItsGateway)
			await waitUntil(() => net.seen.some((s) => s.leg === "mirror"), { label: "the gateway's readings asked" });
		if (readsItsGateway && gatewayReadings === "serving") {
			await waitUntil(() => observer.getBridge()?.getReadingsCatalog()?.snapshot != null, {
				label: "the bridge holding the readings",
			});
		}
		await new Promise((resolve) => setTimeout(resolve, KEEPER_SETTLE_MS));
		return { booted, observer, agentDir, net };
	} catch (error) {
		net.restore();
		throw error;
	}
}

/** The copies earlier pi-provimux versions kept are as they were. */
function assertOldCopiesLeft(agentDir: string): void {
	for (const file of OLD_GATEWAY_CACHE_FILES) {
		assert.equal(fs.readFileSync(path.join(agentDir, "tmp", file), "utf8"), `{"left":"${file}"}\n`, file);
	}
}

async function shutdown(session: Booted): Promise<void> {
	try {
		await session.booted.shutdown();
	} finally {
		session.net.restore();
	}
}

const registeredName = (c: TierCase) => `${c.name} · acme ${c.access === "subscription" ? "sub" : "api"}`;

describe(`RRC-06 (B) ${PAIR.label}: pi-provimux ${PAIR.gatewayRef} + pi-cache-keeper ${PAIR.keeperRef}`, () => {
	test("both packages come from their git refs as npm packs them, with no network", { skip }, () => {
		const { gateway, keeper } = trees();
		assert.equal(gateway.name, "pi-provimux");
		assert.equal(keeper.name, "pi-cache-keeper");
		assert.equal(gateway.commit, commitOf(gatewayRepo.dir!, PAIR.gatewayRef));
		assert.equal(keeper.commit, commitOf(keeperRepo.dir!, PAIR.keeperRef));
		for (const tree of [gateway, keeper]) {
			assert.ok(tree.files.includes("package.json"));
			assert.ok(
				tree.files.every((file) => !/^(tests?|docs|media)\//.test(file)),
				`${tree.name}: npm files only`,
			);
		}
		assert.ok(gateway.files.includes("extensions/readings/fallback.ts"));
		assert.ok(!keeper.files.some((file) => file.endsWith("fallback.ts")));
		console.log(
			`# candidate: pi-provimux@${gateway.version} ${PAIR.gatewayRef} ${gateway.commit.slice(0, 7)} (${gateway.files.length} files), ` +
				`pi-cache-keeper@${keeper.version} ${PAIR.keeperRef} ${keeper.commit.slice(0, 7)} (${keeper.files.length} files)`,
		);
	});

	test("readings/ holds the manifest on both sides, and a different manifest is refused", { skip }, () => {
		const { gateway, keeper } = trees();
		const sides = pairedSides(gateway.dir, keeper.dir);
		const manifest = loadReadingsManifest();
		assertReadingsMirror(manifest, sides);
		const [gatewayFiles, keeperFiles] = sides.map((side) => readingsFiles(side.dir)) as [string[], string[]];
		assert.deepEqual(gatewayFiles, [...manifest.keys(), ...PACKAGE_OWN["pi-provimux"]].sort());
		assert.deepEqual(keeperFiles, [...manifest.keys(), ...PACKAGE_OWN["pi-cache-keeper"]].sort());
		const text = fs.readFileSync(MANIFEST_FIXTURE, "utf8");
		const cacheLine = text.split("\n").find((line) => line.endsWith("  cache.ts"))!;
		const different = parseReadingsManifest(text.replace(cacheLine, `${"0".repeat(64)}  cache.ts`));
		assert.throws(() => assertReadingsMirror(different, sides));
		console.log(`# candidate: ${manifest.size} shared readings/ files match the manifest on both sides`);
	});

	test("every fixture shard and meta passes both packages' own v3 validators, each reading kept", {
		skip,
	}, async () => {
		const { gateway, keeper } = trees();
		const tiers = tiersDataset();
		const minimal = createMinimalSiteFixture();
		const payload = (route: string) => JSON.parse(minimal.getPayload(`${SITE_API}${route}`) ?? "null");
		const minimalMeta = payload("/meta");
		const datasets = [
			{ label: "readings-tiers", meta: tiers.meta, shards: tiers.shards },
			{
				label: "site-proc minimal",
				meta: minimalMeta,
				shards: new Map<string, unknown>(
					(minimalMeta.directory.providers as string[]).map((provider) => [provider, payload(`/readings/${provider}`)]),
				),
			},
		];
		for (const dir of [path.join(gateway.dir, "extensions", "readings"), path.join(keeper.dir, "readings")]) {
			const validate = (await loadExtensionModule<any>(path.join(dir, "validate.ts"))).mod;
			for (const { label, meta, shards } of datasets) {
				const parsed = validate.parseMeta(meta);
				const { contract_version, dataset_version, generated_at } = parsed;
				assert.equal(contract_version, 3, label);
				assert.deepEqual(parsed.directory.providers, [...shards.keys()].sort(), label);
				for (const [provider, shard] of shards) {
					const envelope = validate.parseProviderReadingEnvelope(shard, provider);
					assert.deepEqual(
						envelope.meta,
						{ contract_version, dataset_version, generated_at },
						`${label} ${provider}: one generation`,
					);
					const readings = (shard as { data: { readings: Array<{ model: string }> } }).data.readings;
					assert.ok(readings.length > 0, `${label} ${provider}`);
					for (const reading of readings) {
						const extra = Object.keys(reading).filter((field) => !READING_FIELDS.has(field));
						assert.deepEqual(extra, [], `${label} ${provider}/${reading.model}: fields outside the contract`);
					}
					assert.deepEqual(
						envelope.data.readings.map((reading: { model: string }) => validate.decodeReading(provider, reading).model),
						readings.map((reading) => reading.model),
						`${label} ${provider}: every reading kept`,
					);
				}
			}
		}
	});

	test("the gateway's readings alone: registration, the gateway's copy, providers.dev never asked, and the keeper's keep-warm gate", {
		skip,
	}, async () => {
		const data = tiersDataset();
		const sockets = netLog().length;
		const session = await bootPair(data, "serving");
		const { booted, observer, agentDir, net } = session;
		try {
			assert.deepEqual(booted.loadErrors, []);
			assert.deepEqual(booted.extensionErrors, []);

			// One round, on the gateway, the key going only there: pi-provimux's start, which the keeper shares over the
			// bridge. providers.dev, though it answers, is never asked.
			assert.deepEqual(
				booted.notifications.filter((n) => n.message.includes("Provimux readings")),
				[],
			);
			assert.deepEqual(net.readingsAsked(), [
				`mirror ${MIRROR_PREFIX}/meta`,
				...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard}`),
			]);
			for (const s of net.seen) assert.equal(s.authorization, `Bearer ${GATEWAY_KEY}`, `${s.leg} ${s.path}`);
			assert.deepEqual(net.unanswered, []);
			const tmp = path.join(agentDir, "tmp");
			const heldCache = JSON.parse(fs.readFileSync(path.join(tmp, GATEWAY_CACHE_FILE), "utf8"));
			assert.equal(heldCache.format, READINGS_CACHE_FORMAT);
			assert.deepEqual(heldCache.snapshot, data.snapshot);
			assert.deepEqual(Object.keys(heldCache.providers).sort(), [...GATEWAY_SHARDS]);
			assert.equal(fs.existsSync(path.join(tmp, KEEPER_CACHE_FILE)), false, "paired, gateway models alone: one copy");
			assertOldCopiesLeft(agentDir);

			// pi-provimux: each model under its reading's name, with the readings' window, output and prices. The
			// included plan registers its own card, as every entry does.
			for (const c of TIER_CASES) {
				const model = booted.modelRuntime.getModel("provimux", c.slug)!;
				assert.equal(model.name, registeredName(c), c.slug);
				assert.deepEqual([model.contextWindow, model.maxTokens], [400_000, 64_000], c.slug);
				const { input, output, cacheRead, cacheWrite } = model.cost;
				assert.deepEqual([input, output, cacheRead, cacheWrite], [3, 15, 0.3, 3.75], c.slug);
			}

			// pi-cache-keeper: the catalog the bridge shares is the gateway's generation.
			const bridge = observer.getBridge();
			const catalog = bridge.getReadingsCatalog();
			assert.deepEqual(catalog.snapshot, data.snapshot);

			// The keeper's gate: its own modules, fed with the bridge's catalog and route rows, as it reads them.
			const keeperDir = trees().keeper.dir;
			const load = async (file: string) => (await loadExtensionModule<any>(resolveKeeperModule(keeperDir, file))).mod;
			const [dispatch, bridgeClient, shown] = await Promise.all([
				load("dispatch.ts"),
				load("bridge-client.ts"),
				load("shown.ts"),
			]);
			const at = new Date().toISOString();
			for (const c of TIER_CASES) {
				const rows = bridgeClient.toGatewayRouteSnapshot(bridge.getModelRoute(c.slug)).accounts;
				assert.equal(rows.length, 1, c.slug);
				const route = shown.accountsRoute({ id: c.slug }, rows);
				const input = {
					kind: "refresh",
					modelDataOn: true,
					data: catalog,
					route,
					marker: rows[0].account,
					gateway: { model: c.slug, rows, answer: { marker: rows[0].account, entry: c.entry } },
					size: 200_000,
					carried: null,
					evidence: undefined,
					serviceTier: null,
					at,
				};
				const values = shown.shownValues(catalog, route, {
					input_tokens: 0,
					lifetime: null,
					service_tier: null,
					at,
				});
				const refresh = dispatch.mayDispatch(input);
				const summary = dispatch.mayDispatch({ ...input, kind: "summary" });
				const expected = EXPECTED[c.slug]!;
				assert.equal(values.raw_billing, expected.billing, `${c.slug}: billing`);
				assert.equal(values.rely_on_source, expected.source, `${c.slug}: rely_on_source`);
				if (expected.refresh === "no lifetime") {
					assert.deepEqual(refresh, { ok: false, reason: dispatch.REFUSED.lifetime, halt: true }, c.slug);
				} else {
					assert.equal(refresh.ok, true, `${c.slug}: ${refresh.reason}`);
					assert.deepEqual([refresh.quote.entry, refresh.quote.lifetime.seconds], [c.entry, 300], c.slug);
				}
				assert.equal(summary.ok, true, `${c.slug}: a summary stays allowed (${summary.reason})`);
			}

			// The running keeper says so: a Tier 3 lifetime is marked `(imported)` in the footer, and /cache-keeper
			// names its source.
			for (const [slug, source] of [
				["atlas-md", "models.dev"],
				["atlas-pi", "pi.dev"],
				["atlas-measured", null],
			] as const) {
				await booted.session.setModel(booted.modelRuntime.getModel("provimux", slug)!);
				const before = booted.notifications.length;
				await booted.session.prompt("/cache-keeper");
				const status = booted.notifications
					.slice(before)
					.map((n) => n.message)
					.join("\n");
				const footer = booted.statuses.get("cache-keeper") ?? "";
				assert.match(status, new RegExp(`^pi-cache-keeper · provimux/${slug}\\n`), slug);
				if (source) {
					assert.ok(status.includes(`cache 5 min (imported from ${source}, not checked)`), `${slug}: ${status}`);
					assert.match(footer, /cache 5m \(imported\)/, slug);
				} else {
					assert.doesNotMatch(status, /imported/, slug);
					assert.ok(status.includes("cache 5 min"), `${slug}: ${status}`);
					assert.match(footer, /cache 5m(?! \(imported\))/, slug);
				}
			}

			// pi-provimux's own route estimate names the same source.
			const gatewayReadings = (
				await loadExtensionModule<any>(path.join(trees().gateway.dir, "extensions", "readings", "index.ts"))
			).mod;
			for (const c of TIER_CASES) {
				const estimate = gatewayReadings.combineRoute(catalog, bridge.getModelRoute(c.slug).accounts, {
					facts: {
						api: "responses",
						batch: false,
						input_tokens: 0,
						service_tier: "standard",
						cache_hint: "none",
						at,
					},
					client: "agent+cliproxyapi",
				});
				assert.equal(estimate.rely_on_source, EXPECTED[c.slug]!.source, `${c.slug}: pi-provimux's rely_on_source`);
			}
		} finally {
			await shutdown(session);
		}
		assert.deepEqual(netLog().slice(sockets), [], "no socket opened");
	});

	test("the gateway's readings failing (503 unavailable, 503 disabled, /meta 404, refused): providers.dev never asked, no copy written, every model still listed", {
		skip,
	}, async () => {
		for (const [label, gatewayReadings] of FAILING_READINGS) {
			const sockets = netLog().length;
			const session = await bootPair(tiersDataset(), gatewayReadings);
			try {
				const { booted, net, observer, agentDir } = session;
				assert.deepEqual(booted.extensionErrors, [], label);
				// The keeper's gateway models share pi-provimux's failed round, which leaves the gateway alone after it.
				assert.deepEqual(net.readingsAsked(), [`mirror ${MIRROR_PREFIX}/meta`], label);
				assert.deepEqual(net.unanswered, [], label);
				assert.equal(observer.getBridge().getReadingsCatalog().snapshot, null, label);
				for (const c of TIER_CASES) {
					assert.ok(booted.modelRuntime.getModel("provimux", c.slug), `${label}: ${c.slug} is listed`);
				}
				const tmp = path.join(agentDir, "tmp");
				for (const file of [GATEWAY_CACHE_FILE, KEEPER_CACHE_FILE]) {
					assert.equal(fs.existsSync(path.join(tmp, file)), false, `${label}: ${file}`);
				}
				assertOldCopiesLeft(agentDir);
				assert.deepEqual(
					booted.notifications.filter((n) => n.message.includes("Provimux readings")),
					[],
					label,
				);
			} finally {
				await shutdown(session);
			}
			assert.deepEqual(netLog().slice(sockets), [], `${label}: no socket opened`);
		}
	});

	test("a direct Pi route beside the gateway's models: the keeper reads providers.dev for it alone, into cache-keeper-readings.json and models.json; the gateway's shards from the gateway", {
		skip,
	}, async () => {
		const data = tiersDataset();
		const sockets = netLog().length;
		const credentials = {
			[DIRECT_ROUTE.piProvider]: { type: "api_key", key: ["zai", "e2e", "0".repeat(20)].join("-") },
		};
		const session = await bootPair(data, "serving", credentials);
		try {
			const { booted, net, observer, agentDir } = session;
			assert.deepEqual(booted.extensionErrors, []);
			const modelsPath = path.join(agentDir, "models.json");
			await waitUntil(() => fs.existsSync(path.join(agentDir, "tmp", KEEPER_CACHE_FILE)) && fs.existsSync(modelsPath), {
				label: "the keeper's own readings and models.json",
			});
			assert.deepEqual(
				net.readingsAsked().filter((asked) => asked.startsWith("mirror ")),
				[`mirror ${MIRROR_PREFIX}/meta`, ...GATEWAY_SHARDS.map((shard) => `mirror ${MIRROR_PREFIX}/readings/${shard}`)],
			);
			assert.deepEqual(
				net.readingsAsked().filter((asked) => asked.startsWith("direct ")),
				[`direct ${SITE_API}/meta`, `direct ${SITE_API}/readings/${DIRECT_ROUTE.shard}`],
			);
			for (const s of net.seen) {
				assert.equal(s.authorization, s.leg === "direct" ? null : `Bearer ${GATEWAY_KEY}`, `${s.leg} ${s.path}`);
			}
			assert.deepEqual(net.unanswered, []);

			const tmp = path.join(agentDir, "tmp");
			const read = (file: string) => JSON.parse(fs.readFileSync(path.join(tmp, file), "utf8"));
			assert.deepEqual(Object.keys(read(GATEWAY_CACHE_FILE).providers).sort(), [...GATEWAY_SHARDS]);
			const keeperCache = read(KEEPER_CACHE_FILE);
			assert.equal(keeperCache.format, READINGS_CACHE_FORMAT);
			assert.deepEqual(keeperCache.snapshot, data.snapshot);
			assert.deepEqual(Object.keys(keeperCache.providers), [DIRECT_ROUTE.shard]);
			assert.equal(fs.statSync(path.join(tmp, KEEPER_CACHE_FILE)).mode & 0o777, 0o600);
			assertOldCopiesLeft(agentDir);

			const models = JSON.parse(fs.readFileSync(modelsPath, "utf8"));
			const override = models.providers?.[DIRECT_ROUTE.piProvider]?.modelOverrides?.[DIRECT_ROUTE.model];
			assert.equal(override?.contextWindow, DIRECT_ROUTE.contextWindow, JSON.stringify(models));
			assert.deepEqual(Object.keys(models.providers), [DIRECT_ROUTE.piProvider], "no override for a gateway model");
			assert.equal(observer.getBridge().getReadingsCatalog().hasProvider(DIRECT_ROUTE.shard), false);
			for (const c of TIER_CASES) {
				assert.equal(booted.modelRuntime.getModel("provimux", c.slug)?.name, registeredName(c), c.slug);
			}
		} finally {
			await shutdown(session);
		}
		assert.deepEqual(netLog().slice(sockets), [], "no socket opened");
	});
});

for (const [name, repo, named] of [
	["pi-provimux", gatewayRepo, NEWEST_GATEWAY],
	["pi-cache-keeper", keeperRepo, NEWEST_KEEPER],
] as const) {
	test(`the ${name} release paired below is the newest one`, { skip }, () => {
		const newest = newestRelease(repo.dir!);
		assert.equal(named, newest, `the highest vX.Y.Z tag of ${repo.dir} is ${newest ?? "missing: fetch its tags"}`);
	});
}

for (const [released, tag] of [
	["gateway", GATEWAY_BEFORE_V5],
	["keeper", KEEPER_BEFORE_V5],
	["gateway", NEWEST_GATEWAY],
	["keeper", NEWEST_KEEPER],
] as const) {
	for (const keeperFirst of [true, false]) {
		test(`partial upgrade with released ${released} ${tag}, keeper first ${keeperFirst}`, { skip }, async () => {
			const pair = { ...trees() };
			const repo = released === "gateway" ? gatewayRepo : keeperRepo;
			pair[released] = extractPackage(repo.dir!, tag, path.join(scratch, tag, String(keeperFirst)));
			assert.equal(`v${pair[released].version}`, tag);
			const session = await bootPair(tiersDataset(), "serving", {}, pair, keeperFirst);
			try {
				const { booted, observer, net } = session;
				assert.deepEqual(booted.loadErrors, []);
				assert.deepEqual(booted.extensionErrors, []);
				const mismatch = booted.notifications.filter((n) => /bridge mismatch/i.test(n.message));
				if (tag === GATEWAY_BEFORE_V5) {
					assert.equal(observer.getBridge(), undefined);
					assert.equal(mismatch.length, 1, JSON.stringify(booted.notifications));
				} else {
					assert.equal(observer.getBridge().version, 5);
					assert.equal(mismatch.length, 0, JSON.stringify(booted.notifications));
				}
				// The running keeper's own word: attached, it knows a gateway model's published lifetime and window.
				await booted.session.setModel(booted.modelRuntime.getModel("provimux", "atlas-measured")!);
				const before = booted.notifications.length;
				await booted.session.prompt("/cache-keeper");
				const status = booted.notifications
					.slice(before)
					.map((n) => n.message)
					.join("\n");
				if (tag === GATEWAY_BEFORE_V5 || tag === KEEPER_BEFORE_V5) {
					assert.match(status, /^cache: lifetime unknown/m);
				} else {
					assert.match(status, /lifetime 5 min, published by providers\.dev: measured by providers\.dev/);
					assert.match(status, /of 400k tokens on provimux\/atlas-measured/);
				}
				assert.deepEqual(net.unanswered, []);
			} finally {
				await shutdown(session);
			}
		});
	}
}

describe("pi-cache-keeper's own tests that need a pi-provimux checkout beside it", () => {
	/**
	 * Runs them from the candidate keeper's whole tree, unpacked into `workspace`, on this suite's Pi, with every connect
	 * but to this machine refused. Returns the files run and the runner's counts.
	 */
	function runSiblingTests(workspace: string) {
		const keeper = unpackTree(workspace, "pi-cache-keeper", keeperRepo.dir!, PAIR.keeperRef);
		const files = fs
			.readdirSync(path.join(keeper, "tests"))
			.filter((file) => file.endsWith(".test.ts"))
			.map((file) => path.join("tests", file))
			.filter((file) => /["`]\.\.\/\.\.\/pi-provimux\//.test(fs.readFileSync(path.join(keeper, file), "utf8")));
		const { NODE_TEST_CONTEXT: _, ...env } = process.env;
		const preload = pathToFileURL(resolvePreloadPath()).href;
		const run = spawnSync(process.execPath, ["--import", preload, "--test", "--test-reporter=tap", ...files], {
			cwd: keeper,
			env,
			encoding: "utf8",
		});
		const count = (name: string) => Number(run.stdout.match(new RegExp(`^# ${name} (\\d+)$`, "m"))?.[1]);
		const failed = run.stdout.match(/^ *not ok .*$/gm) ?? [];
		return { files, failed, passed: count("pass"), skipped: count("skipped"), tests: count("tests") };
	}

	/** A package's whole tree at `ref`, tests included, in `workspace`, with this suite's node_modules as its own. */
	function unpackTree(workspace: string, name: string, repo: string, ref: string): string {
		const dir = path.join(workspace, name);
		extractAt(repo, commitOf(repo, ref), dir);
		fs.symlinkSync(fileURLToPath(new URL("../node_modules", import.meta.url)), path.join(dir, "node_modules"));
		return dir;
	}

	test("side by side, none is skipped and all pass", { skip }, () => {
		const workspace = path.join(scratch, "side-by-side");
		unpackTree(workspace, "pi-provimux", gatewayRepo.dir!, PAIR.gatewayRef);
		const run = runSiblingTests(workspace);
		assert.ok(run.files.includes("tests/readings-by-source.test.ts"), run.files.join(", "));
		assert.deepEqual(run.failed, []);
		assert.equal(run.skipped, 0);
		assert.ok(run.passed > 0 && run.passed === run.tests, JSON.stringify(run));
	});

	test("alone, they are skipped: the count above would show it", { skip }, () => {
		const run = runSiblingTests(path.join(scratch, "alone"));
		assert.deepEqual(run.failed, []);
		assert.ok(run.skipped > 0, JSON.stringify(run));
	});
});
