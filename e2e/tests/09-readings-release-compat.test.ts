/**
 * RRC-06 (B): the candidate package pair, run together offline against providers.dev's API v3.
 *
 * `pi-provimux` and `pi-cache-keeper` at `CANDIDATE_GATEWAY_REF` / `CANDIDATE_KEEPER_REF` (both `main` by default)
 * are unpacked from git with `git archive` (keeping what `npm pack` keeps; no npm, no registry) and booted in a real
 * Pi 1.9.0 session (pi-provimux, pi-cache-keeper and a bridge observer on `provimux:bridge:v4`) against in-process
 * answers: a Provimux gateway listing one Protocol 3 model per lifetime source, with its readings mirror
 * (`/v1/provimux/readings/v3`), and providers.dev itself (`/api/v3`, unreachable, then reachable). `fetch` is answered
 * in this process and the preload denies every other connect, so no request leaves it. The readings are
 * `src/fixtures/readings-tiers.ts`: lifetimes resting on `models.dev`, `pi.dev` (Tier 3), `provider-docs`,
 * `providers.dev` (Tier 2), `measured` (Tier 1), one withheld, one with no cache, and a subscription that includes its
 * use on a models.dev lifetime. Both fixtures this suite family serves (the tiers and `site-proc.ts`'s minimal site)
 * are first held to the candidate's own v3 validators, so a reader that fails closed never hides a bad fixture.
 *
 * Released packages read `/api/v2` only and cannot run against v3, so no released pair is checked here.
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
import { createMinimalSiteFixture, SITE_API } from "../src/fixtures/site-proc.ts";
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
const GATEWAY_CACHE_FILE = "providers-dev-readings.json";
const KEEPER_CACHE_FILE = "cache-keeper-readings.json";
/** The copies the v2 contract was kept in: the v3 clients remove them on their first read. */
const STALE_GATEWAY_CACHE_FILE = "providers-dev-readings-v2.json";
const READINGS_CACHE_FORMAT = 2;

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
		if (url.hostname === "providers.dev" && url.pathname.startsWith(`${SITE_API}/`)) {
			seen.push({ leg: "direct", path: url.pathname, authorization });
			if (direct === "unreachable") throw new TypeError("fetch failed");
			return readings(url.pathname.slice(SITE_API.length));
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
/** A Pi session with both extensions of the pair and a bridge observer, providers.dev reachable or not. */
async function bootPair(data: TiersDataset, direct: "reachable" | "unreachable"): Promise<Booted> {
	const { gateway, keeper } = trees();
	const root = path.join(scratch, `${PAIR.label}-boot-${++boots}`);
	const agentDir = path.join(root, "agent");
	// A copy left by a v2 client, which the v3 client removes on its first read.
	fs.mkdirSync(path.join(agentDir, "tmp"), { recursive: true, mode: 0o700 });
	fs.writeFileSync(path.join(agentDir, "tmp", STALE_GATEWAY_CACHE_FILE), "{}\n", { mode: 0o600 });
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

	test("providers.dev unreachable: registration, the gateway's readings, and the keeper's keep-warm gate", {
		skip,
	}, async () => {
		const data = tiersDataset();
		const sockets = netLog().length;
		const session = await bootPair(data, "unreachable");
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
					`direct ${SITE_API}/meta`,
					`mirror ${MIRROR_PREFIX}/meta`,
					`mirror ${MIRROR_PREFIX}/readings/acme`,
					`mirror ${MIRROR_PREFIX}/readings/acme-plan`,
				],
			);
			for (const s of net.seen) {
				assert.equal(s.authorization, s.leg === "direct" ? null : `Bearer ${GATEWAY_KEY}`, `${s.leg} ${s.path}`);
			}
			assert.deepEqual(net.unanswered, []);
			const tmp = path.join(agentDir, "tmp");
			const heldCache = JSON.parse(fs.readFileSync(path.join(tmp, GATEWAY_CACHE_FILE), "utf8"));
			assert.equal(heldCache.format, READINGS_CACHE_FORMAT);
			assert.deepEqual(heldCache.snapshot, data.snapshot);
			assert.equal(fs.existsSync(path.join(tmp, KEEPER_CACHE_FILE)), false, "paired: one copy");
			assert.equal(fs.existsSync(path.join(tmp, STALE_GATEWAY_CACHE_FILE)), false, "the v2 copy is removed");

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
			const load = async (file: string) => (await loadExtensionModule<any>(path.join(keeperDir, file))).mod;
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
				if (expected.refresh === "imported lifetime") {
					assert.deepEqual(refresh, { ok: false, reason: dispatch.REFUSED.importedLifetime, halt: false }, c.slug);
				} else if (expected.refresh === "no lifetime") {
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

	test("providers.dev reachable: direct readings only, no fallback, the same names", { skip }, async () => {
		const data = tiersDataset();
		const sockets = netLog().length;
		const session = await bootPair(data, "reachable");
		try {
			const { booted, net, observer } = session;
			assert.deepEqual(booted.extensionErrors, []);
			assert.deepEqual(
				booted.notifications.filter((n) => n.message.includes("Provimux readings")),
				[],
			);
			assert.deepEqual(
				net.seen.filter((s) => s.leg !== "gateway").map((s) => `${s.leg} ${s.path}`),
				[`direct ${SITE_API}/meta`, `direct ${SITE_API}/readings/acme`, `direct ${SITE_API}/readings/acme-plan`],
			);
			assert.ok(
				net.seen.filter((s) => s.leg === "direct").every((s) => s.authorization === null),
				"the gateway key never goes to providers.dev",
			);
			assert.deepEqual(net.unanswered, []);
			assert.deepEqual(observer.getBridge().getReadingsCatalog().snapshot, data.snapshot);
			for (const c of TIER_CASES) {
				assert.equal(booted.modelRuntime.getModel("provimux", c.slug)?.name, registeredName(c), c.slug);
			}
		} finally {
			await shutdown(session);
		}
		assert.deepEqual(netLog().slice(sockets), [], "no socket opened");
	});
});
