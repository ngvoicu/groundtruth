/**
 * RRC-06 (B): the 4 released and candidate package pairs, run together offline.
 *
 * - `v105.1.5+v0.13.3`: historical matched pair (pre-`resolvedModelName` slug registration, 12-file `readings/` mirror,
 *   pre-Tier-3-refusal keep-warm behavior, readings fallback & bridge catalog intact).
 * - `v105.1.6+v0.13.4`: historical matched pair (`resolvedModelName` display-name registration, 13-file `readings/`
 *   mirror, pre-Tier-3-refusal keep-warm behavior, readings fallback & bridge catalog intact).
 * - `v105.1.6+v0.13.5`: current live released pair (`resolvedModelName`, readings fallback, AND Tier 3 paid keep-warm
 *   refusal `REFUSED.importedLifetime` `halt: false` + `(imported)` footer; `pi-provimux 105.1.6` predates
 *   `rely_on_source` and differs from `pi-cache-keeper 0.13.5` in 4 `readings/` files, yet the keeper enforces the
 *   gate cleanly).
 * - `candidate`: both `main` branches (`CANDIDATE_GATEWAY_REF` / `CANDIDATE_KEEPER_REF` name other refs;
 *   `resolvedModelName`, readings fallback, `rely_on_source` on both sides, `main` manifest mirror, AND Tier 3 paid
 *   keep-warm refusal).
 *
 * Each pair is unpacked from its git ref with `git archive` (keeping what `npm pack` keeps; no npm, no registry) and
 * booted in a real Pi 1.9.0 session (pi-provimux, pi-cache-keeper and a bridge observer) against in-process answers:
 * a Provimux gateway listing one Protocol 3 model per lifetime source, with its readings mirror, and providers.dev
 * itself (unreachable, then reachable). `fetch` is answered in this process and the preload denies every other
 * connect, so no request leaves it. The readings are `src/fixtures/readings-tiers.ts`: lifetimes stamped `models.dev`,
 * `pi.dev` (Tier 3), `provider-docs`, `providers.dev` (Tier 2), `measured` (Tier 1), one withheld, one with no cache,
 * and a subscription that includes its use on a models.dev lifetime.
 *
 * Skipped where the sibling git repositories are not (inside the E2E container).
 *
 *     node --test tests/09-readings-release-compat.test.ts
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, describe, test } from "node:test";
import { pathToFileURL } from "node:url";
import {
	codexList,
	protocol3List,
	TIER_CASES,
	type TierCase,
	type TiersDataset,
	tiersDataset,
} from "../src/fixtures/readings-tiers.ts";
import { commitOf, extractPackage, findPackageRepo, type PackageTree } from "../src/harness/git-trees.ts";
import { loadExtensionFactory, loadExtensionModule } from "../src/harness/pack.ts";
import {
	type BootedPiSession,
	type BridgeObserver,
	bootPiSession,
	createBridgeObserver,
	waitUntil,
	writePiSettings,
	writeProvimuxConfig,
} from "../src/harness/pi-session.ts";
import {
	assertReadingsMirror,
	formatReadingsManifest,
	loadReadingsManifest,
	MANIFEST_FIXTURE,
	pairedSides,
	parseReadingsManifest,
	type ReadingsManifest,
	type ReadingsSide,
	readingsFiles,
	readingsMirrorProblems,
	sha256Of,
} from "../src/harness/readings-manifest.ts";
import { resolvePreloadPath } from "../src/harness/sandbox.ts";

// Every socket this process opens is recorded, and any to a host other than this machine refused.
await import(pathToFileURL(resolvePreloadPath()).href);

const GATEWAY_BASE = "http://gateway.invalid:18531";
const MIRROR_PREFIX = "/v1/provimux/readings/v2";
const GATEWAY_KEY = ["sk", "e2e", "compat", "0".repeat(20)].join("-");
const GATEWAY_CACHE_FILE = "providers-dev-readings-v2.json";
const KEEPER_CACHE_FILE = "cache-keeper-readings-v2.json";
/** The thirteen shared readings/ files shipped by pi-provimux 105.1.6 and pi-cache-keeper 0.13.5. */
const RELEASED_SHARED_FILES = [
	"cache.ts",
	"client.ts",
	"combine-route.ts",
	"evaluate.ts",
	"guards.ts",
	"index.ts",
	"observe.ts",
	"profile-evidence.ts",
	"reading-schema.ts",
	"select.ts",
	"source.ts",
	"types.ts",
	"validate.ts",
] as const;
/** The four shared files pi-provimux 105.1.6 and pi-cache-keeper 0.13.5 ship in different versions. */
const RELEASED_PAIR_DIFFERS = ["evaluate.ts", "index.ts", "profile-evidence.ts", "types.ts"];

type MirrorExpectation =
	| { readonly kind: "historical-mirror"; readonly hasProfileEvidence: boolean }
	| { readonly kind: "released-divergent" }
	| { readonly kind: "main-manifest" };

interface PairSpec {
	readonly label: string;
	readonly gatewayRef: string;
	readonly keeperRef: string;
	/** The package versions the refs must hold (released only: `main` keeps the last release's number). */
	readonly versions?: { readonly gateway: string; readonly keeper: string };
	/** `slug` (`v105.1.5`) vs `reading` (`v105.1.6`+ `resolvedModelName` display-name registration). */
	readonly modelNaming: "slug" | "reading";
	/** Whether `pi-provimux`'s own `readings/combineRoute` includes `rely_on_source` (`main`+). */
	readonly gatewayRelyOnSource: boolean;
	/** Whether `pi-cache-keeper` enforces `rely_on_source` and refuses paid Tier 3 refreshes (`v0.13.5`+). */
	readonly keeperTier3Gate: boolean;
	/** Footer cache label (`short 5m` in `v0.13.3`, single-tier `cache 5m` in `v0.13.4`+). */
	readonly footerForm: "short" | "cache";
	/** Which `readings/` mirror rule applies to this pair. */
	readonly mirror: MirrorExpectation;
}

const PAIRS: readonly PairSpec[] = [
	{
		label: "v105.1.5+v0.13.3",
		gatewayRef: "v105.1.5",
		keeperRef: "v0.13.3",
		versions: { gateway: "105.1.5", keeper: "0.13.3" },
		modelNaming: "slug",
		gatewayRelyOnSource: false,
		keeperTier3Gate: false,
		footerForm: "short",
		mirror: { kind: "historical-mirror", hasProfileEvidence: false },
	},
	{
		label: "v105.1.6+v0.13.4",
		gatewayRef: "v105.1.6",
		keeperRef: "v0.13.4",
		versions: { gateway: "105.1.6", keeper: "0.13.4" },
		modelNaming: "reading",
		gatewayRelyOnSource: false,
		keeperTier3Gate: false,
		footerForm: "cache",
		mirror: { kind: "historical-mirror", hasProfileEvidence: true },
	},
	{
		label: "v105.1.6+v0.13.5",
		gatewayRef: "v105.1.6",
		keeperRef: "v0.13.5",
		versions: { gateway: "105.1.6", keeper: "0.13.5" },
		modelNaming: "reading",
		gatewayRelyOnSource: false,
		keeperTier3Gate: true,
		footerForm: "cache",
		mirror: { kind: "released-divergent" },
	},
	{
		label: "candidate",
		gatewayRef: process.env.CANDIDATE_GATEWAY_REF ?? "main",
		keeperRef: process.env.CANDIDATE_KEEPER_REF ?? "main",
		modelNaming: "reading",
		gatewayRelyOnSource: true,
		keeperTier3Gate: true,
		footerForm: "cache",
		mirror: { kind: "main-manifest" },
	},
];

/** What the keeper must make of each case, by the source its lifetime rests on. */
type Refresh = "quoted" | "imported lifetime" | "no lifetime";
const EXPECTED: Readonly<Record<string, { source: string | null; billing: string; refresh: Refresh }>> = {
	"atlas-md": { source: "models.dev", billing: "per_use", refresh: "imported lifetime" },
	"atlas-pi": { source: "pi.dev", billing: "per_use", refresh: "imported lifetime" },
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

/** Answers `fetch` in this process: the gateway, its readings mirror, and providers.dev (or its absence). */
function answerFetch(data: TiersDataset, direct: "reachable" | "unreachable") {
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
		if (url.hostname === "providers.dev" && url.pathname.startsWith("/api/v2/")) {
			seen.push({ leg: "direct", path: url.pathname, authorization });
			if (direct === "unreachable") throw new TypeError("fetch failed");
			return readings(url.pathname.slice("/api/v2".length));
		}
		if (url.origin === GATEWAY_BASE && url.pathname.startsWith(`${MIRROR_PREFIX}/`)) {
			seen.push({ leg: "mirror", path: url.pathname, authorization });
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
	return { seen, unanswered, restore: () => (globalThis.fetch = previous) };
}

interface Trees {
	readonly gateway: PackageTree;
	readonly keeper: PackageTree;
}
const treesOf = new Map<string, Trees>();

/** Both packages at the pair's refs, unpacked once per run. */
function trees(pair: PairSpec): Trees {
	const held = treesOf.get(pair.label);
	if (held) return held;
	const root = path.join(scratch, pair.label);
	const made = {
		gateway: extractPackage(gatewayRepo.dir!, pair.gatewayRef, path.join(root, "ext-gateway")),
		keeper: extractPackage(keeperRepo.dir!, pair.keeperRef, path.join(root, "ext-keeper")),
	};
	treesOf.set(pair.label, made);
	return made;
}

interface Booted {
	readonly booted: BootedPiSession;
	readonly observer: BridgeObserver;
	readonly agentDir: string;
	readonly net: ReturnType<typeof answerFetch>;
}

let boots = 0;
/** A Pi session with both extensions of the pair and a bridge observer, providers.dev reachable or not. */
async function bootPair(pair: PairSpec, data: TiersDataset, direct: "reachable" | "unreachable"): Promise<Booted> {
	const { gateway, keeper } = trees(pair);
	const root = path.join(scratch, `${pair.label}-boot-${++boots}`);
	const agentDir = path.join(root, "agent");
	writeProvimuxConfig(agentDir, { baseUrl: GATEWAY_BASE, apiKey: GATEWAY_KEY });
	// Keep-warm on (2 hours), so the keeper's status says what it does with each lifetime.
	writePiSettings(agentDir, {
		cacheWarming: "off",
		cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 120 },
	});
	const [gatewayFactory, keeperFactory] = await Promise.all([
		loadExtensionFactory(gateway.dir, "createProvimuxExtension"),
		loadExtensionFactory(keeper.dir, "createCacheKeeperExtension"),
	]);
	const net = answerFetch(data, direct);
	try {
		const observer = createBridgeObserver({ agentDir });
		const booted = await bootPiSession({
			cwd: path.join(root, "work"),
			agentDir,
			hasUI: true,
			extensionFactories: [gatewayFactory.factory({ agentDir }), keeperFactory.factory({ agentDir }), observer.factory],
		});
		await waitUntil(() => TIER_CASES.every((c) => booted.modelRuntime.getModel("provimux", c.slug) !== undefined), {
			label: "every gateway model registered",
		});
		await waitUntil(() => observer.getBridge()?.getReadingsCatalog()?.snapshot != null, {
			label: "the bridge holding the readings",
		});
		return { booted, observer, agentDir, net };
	} catch (error) {
		net.restore();
		throw error;
	}
}

async function shutdown(session: Booted): Promise<void> {
	try {
		await session.booted.shutdown();
	} finally {
		session.net.restore();
	}
}

const registeredName = (pair: PairSpec, c: TierCase) =>
	`${pair.modelNaming === "slug" ? c.slug : c.name} · acme ${c.access === "subscription" ? "sub" : "api"}`;

/** The keeper's verdicts on each case, from its own modules fed with what the bridge holds. */
type Verdicts = Record<string, { source: unknown; billing: unknown; refresh: unknown; summary: boolean }>;
const verdictsOf = new Map<string, Verdicts>();

function assertPairMirror(
	mirror: MirrorExpectation,
	sides: readonly ReadingsSide[],
	loadMainManifest: () => ReadingsManifest = loadReadingsManifest,
): { readonly sharedCount: number; readonly differing?: readonly string[] } {
	if (mirror.kind === "main-manifest") {
		const manifest = loadMainManifest();
		assert.deepEqual(readingsMirrorProblems(manifest, sides), []);
		return { sharedCount: manifest.size };
	}
	const [gatewaySide, keeperSide] = sides as [ReadingsSide, ReadingsSide];
	const gatewayFiles = readingsFiles(gatewaySide.dir);
	const keeperFiles = readingsFiles(keeperSide.dir);
	assert.deepEqual(
		gatewayFiles.filter((file) => gatewaySide.own.includes(file)),
		[...gatewaySide.own].sort(),
	);
	assert.deepEqual(
		keeperFiles.filter((file) => keeperSide.own.includes(file)),
		[...keeperSide.own].sort(),
	);
	const gatewayShared = gatewayFiles.filter((file) => !gatewaySide.own.includes(file));
	const keeperShared = keeperFiles.filter((file) => !keeperSide.own.includes(file));
	assert.deepEqual(gatewayShared, keeperShared);
	if (mirror.kind === "released-divergent") {
		// Current released: compare the two released git trees' shared file sets and SHA-256 hashes directly against
		// each other without consulting main's manifest. pi-provimux 105.1.6 predates rely_on_source and differs from
		// pi-cache-keeper 0.13.5 in the 4 named files; the other 9 shared files are byte-identical.
		assert.deepEqual(gatewayShared, [...RELEASED_SHARED_FILES]);
		assert.deepEqual(keeperShared, [...RELEASED_SHARED_FILES]);
		const differing: string[] = [];
		const identical: string[] = [];
		for (const file of gatewayShared) {
			const gatewayFile = path.join(gatewaySide.dir, file);
			const keeperFile = path.join(keeperSide.dir, file);
			if (sha256Of(gatewayFile) === sha256Of(keeperFile)) {
				assert.ok(fs.readFileSync(gatewayFile).equals(fs.readFileSync(keeperFile)), `${file}: byte-identical`);
				identical.push(file);
			} else {
				differing.push(file);
			}
		}
		assert.deepEqual(differing, RELEASED_PAIR_DIFFERS);
		assert.equal(identical.length, 9);
		assert.deepEqual(
			identical,
			RELEASED_SHARED_FILES.filter((file) => !RELEASED_PAIR_DIFFERS.includes(file)),
		);
		return { sharedCount: gatewayShared.length, differing };
	}
	// Historical matched pair: both sides match each other byte-for-byte in their own shared readings/ set,
	// independent of main's manifest (pre-rely_on_source, and for 105.1.5/0.13.3 pre-profile-evidence.ts).
	assert.equal(gatewayShared.includes("profile-evidence.ts"), mirror.hasProfileEvidence);
	assert.equal(gatewayShared.length, mirror.hasProfileEvidence ? 13 : 12);
	const pairManifest = parseReadingsManifest(formatReadingsManifest(gatewaySide.dir, gatewayShared));
	assertReadingsMirror(pairManifest, sides);
	return { sharedCount: gatewayShared.length };
}

for (const pair of PAIRS) {
	describe(`RRC-06 (B) ${pair.label}: pi-provimux ${pair.gatewayRef} + pi-cache-keeper ${pair.keeperRef}`, () => {
		test("both packages come from their git refs as npm packs them, with no network", { skip }, () => {
			const { gateway, keeper } = trees(pair);
			assert.equal(gateway.name, "pi-provimux");
			assert.equal(keeper.name, "pi-cache-keeper");
			assert.equal(gateway.commit, commitOf(gatewayRepo.dir!, pair.gatewayRef));
			assert.equal(keeper.commit, commitOf(keeperRepo.dir!, pair.keeperRef));
			if (pair.versions) {
				assert.equal(gateway.version, pair.versions.gateway);
				assert.equal(keeper.version, pair.versions.keeper);
			}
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
				`# ${pair.label}: pi-provimux@${gateway.version} ${pair.gatewayRef} ${gateway.commit.slice(0, 7)} (${gateway.files.length} files), ` +
					`pi-cache-keeper@${keeper.version} ${pair.keeperRef} ${keeper.commit.slice(0, 7)} (${keeper.files.length} files)`,
			);
		});

		test("readings/ mirror and manifest contract for this pair", {
			skip,
		}, () => {
			const { gateway, keeper } = trees(pair);
			const sides = pairedSides(gateway.dir, keeper.dir);
			const result = assertPairMirror(pair.mirror, sides);
			if (result.differing) {
				console.log(`# ${pair.label} differs in readings/${result.differing.join(", readings/")}`);
			} else if (pair.mirror.kind === "historical-mirror") {
				console.log(`# ${pair.label}: ${result.sharedCount} shared readings/ files mirror byte-for-byte`);
			}
		});

		test("providers.dev unreachable: registration, the gateway's readings, and the keeper's keep-warm gate", {
			skip,
		}, async () => {
			const data = tiersDataset();
			const sockets = netLog().length;
			const session = await bootPair(pair, data, "unreachable");
			const { booted, observer, agentDir, net } = session;
			try {
				assert.deepEqual(booted.loadErrors, []);
				assert.deepEqual(booted.extensionErrors, []);

				// pi-provimux: the round moved whole to the gateway's readings, the key went only there.
				assert.deepEqual(
					booted.notifications.filter((n) => n.message.includes("Provimux readings")),
					[
						{
							message: `providers.dev is unreachable; using Provimux readings from ${GATEWAY_BASE}/.`,
							type: "warning",
						},
					],
				);
				assert.deepEqual(
					net.seen.filter((s) => s.leg !== "gateway").map((s) => `${s.leg} ${s.path}`),
					[
						"direct /api/v2/meta",
						`mirror ${MIRROR_PREFIX}/meta`,
						`mirror ${MIRROR_PREFIX}/readings/acme`,
						`mirror ${MIRROR_PREFIX}/readings/acme-plan`,
					],
				);
				for (const s of net.seen) {
					assert.equal(s.authorization, s.leg === "direct" ? null : `Bearer ${GATEWAY_KEY}`, `${s.leg} ${s.path}`);
				}
				assert.deepEqual(net.unanswered, []);
				const held = JSON.parse(fs.readFileSync(path.join(agentDir, "tmp", GATEWAY_CACHE_FILE), "utf8"));
				assert.equal(held.snapshot.dataset_version, data.snapshot.dataset_version);
				assert.equal(fs.existsSync(path.join(agentDir, "tmp", KEEPER_CACHE_FILE)), false, "paired: one copy");

				// pi-provimux: each model under its expected name (slug on v105.1.5, reading name on v105.1.6+), with the
				// readings' window, output and prices.
				for (const c of TIER_CASES) {
					const model = booted.modelRuntime.getModel("provimux", c.slug)!;
					assert.equal(model.name, registeredName(pair, c), c.slug);
					assert.deepEqual([model.contextWindow, model.maxTokens], [400_000, 64_000], c.slug);
					const priced = c.billing === "included" ? [0, 0, 0, 0] : [3, 15, 0.3, 3.75];
					const { input, output, cacheRead, cacheWrite } = model.cost;
					assert.deepEqual([input, output, cacheRead, cacheWrite], priced, c.slug);
				}

				// pi-cache-keeper: the catalog the bridge shares is the gateway's generation.
				const bridge = observer.getBridge();
				const catalog = bridge.getReadingsCatalog();
				assert.deepEqual(catalog.snapshot, data.snapshot);

				// The keeper's gate: its own modules, fed with the bridge's catalog and route rows, as it reads them.
				const keeperDir = trees(pair).keeper.dir;
				const load = async (file: string) => (await loadExtensionModule<any>(path.join(keeperDir, file))).mod;
				const [dispatch, bridgeClient, shown] = await Promise.all([
					load("dispatch.ts"),
					load("bridge-client.ts"),
					load("shown.ts"),
				]);
				if (!pair.keeperTier3Gate) {
					assert.equal(Object.hasOwn(dispatch.REFUSED, "importedLifetime"), false, `${pair.label}: pre-Tier-3 gate`);
				}
				const at = new Date().toISOString();
				const verdicts: Verdicts = {};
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
					if (pair.keeperTier3Gate) {
						assert.equal(values.rely_on_source, expected.source, `${c.slug}: rely_on_source`);
						if (expected.refresh === "imported lifetime") {
							assert.deepEqual(refresh, { ok: false, reason: dispatch.REFUSED.importedLifetime, halt: false }, c.slug);
						} else if (expected.refresh === "no lifetime") {
							assert.deepEqual(refresh, { ok: false, reason: dispatch.REFUSED.lifetime, halt: true }, c.slug);
						} else {
							assert.equal(refresh.ok, true, `${c.slug}: ${refresh.reason}`);
							assert.deepEqual([refresh.quote.entry, refresh.quote.lifetime.seconds], [c.entry, 300], c.slug);
						}
					} else {
						assert.equal(Object.hasOwn(values, "rely_on_source"), false, `${c.slug}: pre-rely_on_source`);
						if (expected.refresh === "no lifetime") {
							assert.deepEqual(refresh, { ok: false, reason: dispatch.REFUSED.lifetime, halt: true }, c.slug);
						} else {
							// Pre-Tier-3-refusal keepers (v0.13.3, v0.13.4) quote Tier 3 lifetimes as well as Tier 1/2.
							assert.equal(refresh.ok, true, `${c.slug}: ${refresh.reason}`);
							assert.deepEqual([refresh.quote.entry, refresh.quote.lifetime.seconds], [c.entry, 300], c.slug);
						}
					}
					assert.equal(summary.ok, true, `${c.slug}: a summary stays allowed (${summary.reason})`);
					verdicts[c.slug] = {
						source: values.rely_on_source,
						billing: values.raw_billing,
						refresh: refresh.ok ? { ok: true, lifetime: refresh.quote.lifetime } : refresh,
						summary: summary.ok,
					};
				}
				verdictsOf.set(pair.label, verdicts);

				// The running keeper says so: v0.13.5+ marks a Tier 3 lifetime `(imported)` in the footer and names its
				// source in /cache-keeper; v0.13.3/v0.13.4 predate Tier 3 source tracking.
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
					if (pair.keeperTier3Gate && source) {
						assert.ok(status.includes(`cache 5 min (imported from ${source}, not checked)`), `${slug}: ${status}`);
						assert.match(footer, new RegExp(`${pair.footerForm} 5m \\(imported\\)`), slug);
					} else {
						assert.doesNotMatch(status, /imported/, slug);
						assert.ok(status.includes("cache 5 min"), `${slug}: ${status}`);
						assert.match(footer, new RegExp(`${pair.footerForm} 5m(?! \\(imported\\))`), slug);
					}
				}

				// pi-provimux's own route estimate: main carries rely_on_source; v105.1.5 and v105.1.6 predate it.
				const gatewayReadings = (
					await loadExtensionModule<any>(path.join(trees(pair).gateway.dir, "extensions", "readings", "index.ts"))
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
					if (pair.gatewayRelyOnSource) {
						assert.equal(estimate.rely_on_source, EXPECTED[c.slug]!.source, `${c.slug}: pi-provimux's rely_on_source`);
					} else {
						assert.equal(
							Object.hasOwn(estimate, "rely_on_source"),
							false,
							`${c.slug}: ${pair.gatewayRef} has no rely_on_source`,
						);
					}
				}
			} finally {
				await shutdown(session);
			}
			assert.deepEqual(netLog().slice(sockets), [], "no socket opened");
		});

		test("providers.dev reachable: direct readings only, no fallback, the same names", { skip }, async () => {
			const data = tiersDataset();
			const sockets = netLog().length;
			const session = await bootPair(pair, data, "reachable");
			try {
				const { booted, net, observer } = session;
				assert.deepEqual(booted.extensionErrors, []);
				assert.deepEqual(
					booted.notifications.filter((n) => n.message.includes("Provimux readings")),
					[],
				);
				assert.deepEqual(
					net.seen.filter((s) => s.leg !== "gateway").map((s) => `${s.leg} ${s.path}`),
					["direct /api/v2/meta", "direct /api/v2/readings/acme", "direct /api/v2/readings/acme-plan"],
				);
				assert.ok(
					net.seen.filter((s) => s.leg === "direct").every((s) => s.authorization === null),
					"the gateway key never goes to providers.dev",
				);
				assert.deepEqual(net.unanswered, []);
				assert.deepEqual(observer.getBridge().getReadingsCatalog().snapshot, data.snapshot);
				for (const c of TIER_CASES) {
					assert.equal(booted.modelRuntime.getModel("provimux", c.slug)?.name, registeredName(pair, c), c.slug);
				}
			} finally {
				await shutdown(session);
			}
			assert.deepEqual(netLog().slice(sockets), [], "no socket opened");
		});
	});
}

test("RRC-06 (B): current released (v105.1.6+v0.13.5) and candidate decide the same", { skip }, () => {
	const released = verdictsOf.get("v105.1.6+v0.13.5");
	const candidate = verdictsOf.get("candidate");
	assert.ok(released && candidate, "both pairs ran");
	assert.deepEqual(released, candidate);
});

test("RRC-06 (B): historical matched pairs agree and predate Tier 3 refusal enforced by v0.13.5+", { skip }, () => {
	const v133 = verdictsOf.get("v105.1.5+v0.13.3");
	const v134 = verdictsOf.get("v105.1.6+v0.13.4");
	const v135 = verdictsOf.get("v105.1.6+v0.13.5");
	const candidate = verdictsOf.get("candidate");
	assert.ok(v133 && v134 && v135 && candidate, "all 4 pairs ran");
	assert.deepEqual(v133, v134);
	for (const slug of ["atlas-md", "atlas-pi"] as const) {
		assert.equal(v133[slug]?.source, undefined);
		assert.equal((v133[slug]?.refresh as { ok?: boolean })?.ok, true);
		assert.equal(v135[slug]?.source, EXPECTED[slug]!.source);
		assert.equal((v135[slug]?.refresh as { ok?: boolean })?.ok, false);
		assert.equal(candidate[slug]?.source, EXPECTED[slug]!.source);
		assert.equal((candidate[slug]?.refresh as { ok?: boolean })?.ok, false);
	}
});

test("RRC-06 (B): v105.1.6+v0.13.5 mirror check is independent of main's manifest while candidate enforces it", {
	skip,
}, () => {
	const releasedSpec = PAIRS.find((p) => p.label === "v105.1.6+v0.13.5")!;
	const candidateSpec = PAIRS.find((p) => p.label === "candidate")!;
	const releasedTrees = trees(releasedSpec);
	const candidateTrees = trees(candidateSpec);
	const releasedSides = pairedSides(releasedTrees.gateway.dir, releasedTrees.keeper.dir);
	const candidateSides = pairedSides(candidateTrees.gateway.dir, candidateTrees.keeper.dir);

	const currentManifestText = fs.readFileSync(MANIFEST_FIXTURE, "utf8");
	const cacheLine = currentManifestText.split("\n").find((line) => line.endsWith("  cache.ts"))!;
	const differentManifest = parseReadingsManifest(
		currentManifestText.replace(cacheLine, `${"0".repeat(64)}  cache.ts`),
	);

	// Passing a different main manifest (or throwing if consulted) does not affect v105.1.6+v0.13.5.
	assertPairMirror(releasedSpec.mirror, releasedSides, () => differentManifest);
	assertPairMirror(releasedSpec.mirror, releasedSides, () => {
		throw new Error("loadReadingsManifest must not be called for v105.1.6+v0.13.5");
	});

	// Candidate (main + main) still strictly enforces the supplied main manifest.
	assert.throws(() => assertPairMirror(candidateSpec.mirror, candidateSides, () => differentManifest));
});
