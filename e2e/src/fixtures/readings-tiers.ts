/**
 * providers.dev readings whose cache lifetimes rest on each source a profile's `source` may name, and a Provimux
 * Protocol 3 model list routing one gateway model to each, for `09-readings-release-compat`. The shapes follow the
 * published contract (`/api/v3/meta`, `/api/v3/readings/{provider}`); the provider and models are made up.
 *
 * Tier 3, imported (nobody checked them): `models.dev`, `pi.dev`. Tier 2, verified: `provider-docs`, `providers.dev`.
 * Tier 1, empirical: `measured`. Beside them: a lifetime withheld (a retention is stated, no safe lifetime published),
 * an entry with no cache, and a subscription that includes its use, its lifetime imported from models.dev. One more
 * shard is for a model of Pi's own, not the gateway's (`DIRECT_ROUTE`), which the directory's Pi routes lead to.
 */

import { buildMeta, type Snapshot } from "./site-proc.ts";

export const TIERS_DAY = "2026-12-08";
export const TIERS_PROVIDERS = ["acme", "acme-plan"] as const;

export type StampSource = "measured" | "providers.dev" | "provider-docs" | "models.dev" | "pi.dev";

/** One gateway model and the entry its single account reaches. */
export interface TierCase {
	/** The gateway model id (Pi's model id under the `provimux` provider). */
	readonly slug: string;
	readonly entry: `${string}/${string}`;
	/** The reading's `name`, which pi-provimux registers the model under. */
	readonly name: string;
	readonly access: "api" | "subscription";
	readonly billing: "per_use" | "included";
	/** The source the short profile names; `null` with no profile. */
	readonly source: StampSource | null;
	/** `rely_on_s` of the short profile: a lifetime, `null` (withheld), or no cache at all. */
	readonly lifetime: number | null | "no cache";
}

export const TIER_CASES: readonly TierCase[] = [
	{
		slug: "atlas-md",
		entry: "acme/atlas-md",
		name: "Atlas MD",
		access: "api",
		billing: "per_use",
		source: "models.dev",
		lifetime: 300,
	},
	{
		slug: "atlas-pi",
		entry: "acme/atlas-pi",
		name: "Atlas PI",
		access: "api",
		billing: "per_use",
		source: "pi.dev",
		lifetime: 300,
	},
	{
		slug: "atlas-measured",
		entry: "acme/atlas-measured",
		name: "Atlas Measured",
		access: "api",
		billing: "per_use",
		source: "measured",
		lifetime: 300,
	},
	{
		slug: "atlas-docs",
		entry: "acme/atlas-docs",
		name: "Atlas Docs",
		access: "api",
		billing: "per_use",
		source: "provider-docs",
		lifetime: 300,
	},
	{
		slug: "atlas-pdev",
		entry: "acme/atlas-pdev",
		name: "Atlas PDev",
		access: "api",
		billing: "per_use",
		source: "providers.dev",
		lifetime: 300,
	},
	{
		slug: "atlas-withheld",
		entry: "acme/atlas-withheld",
		name: "Atlas Withheld",
		access: "api",
		billing: "per_use",
		source: "models.dev",
		lifetime: null,
	},
	{
		slug: "atlas-nocache",
		entry: "acme/atlas-nocache",
		name: "Atlas No Cache",
		access: "api",
		billing: "per_use",
		source: null,
		lifetime: "no cache",
	},
	{
		slug: "atlas-plan",
		entry: "acme-plan/atlas-md",
		name: "Atlas MD",
		access: "subscription",
		billing: "included",
		source: "models.dev",
		lifetime: 300,
	},
];

const LIMIT = { source: "providers.dev", date: TIERS_DAY } as const;
const TEXT = [{ when: {}, value: { input: 3, output: 15, cache_read: 0.3, cache_write: { "*": 3.75 } } }];

function cacheOf(c: TierCase): Record<string, unknown> {
	if (c.lifetime === "no cache") return { support: "no" };
	// A withheld lifetime states its retention and source and publishes no `rely_on_s`.
	const profile = {
		...(c.lifetime === null ? {} : { rely_on_s: c.lifetime }),
		retention_s: 300,
		...(c.source === null ? {} : { source: c.source, date: TIERS_DAY }),
	};
	return { support: "yes", short_profile: "short", profiles: { short: profile } };
}

function reading(c: TierCase): Record<string, unknown> {
	const model = c.entry.split("/")[1]!;
	return {
		model,
		name: c.name,
		access: c.access,
		release_date: TIERS_DAY,
		limits: { input_window: { value: 400_000, ...LIMIT }, max_output: { value: 64_000, ...LIMIT } },
		modalities: { input: ["text"], output: ["text"] },
		apis: ["responses", "chat-completions"],
		price: {
			text: TEXT,
			source: "providers.dev",
			date: TIERS_DAY,
			billing: [{ when: {}, value: c.billing }],
			// An included text plan is published with a card of its own, compiled from its API reference's rates; the
			// reference then names that entry and repeats no rates, the two cards being the same.
			...(c.billing === "included"
				? { reference: { status: "known", ref: c.entry.replace(/^acme-plan\//, "acme/") } }
				: {}),
		},
		cache: cacheOf(c),
	};
}

/**
 * A model of Pi's own beside the gateway's: Pi's `zai` provider, with an API key, reaches the `acme-direct` shard
 * through the directory's Pi routes. Its window is the readings' own, unlike Pi's catalog.
 */
export const DIRECT_ROUTE = {
	piProvider: "zai",
	model: "glm-5-turbo",
	shard: "acme-direct",
	contextWindow: 300_000,
} as const;

function directReading(): Record<string, unknown> {
	return {
		model: DIRECT_ROUTE.model,
		name: "GLM 5 Turbo",
		access: "api",
		release_date: TIERS_DAY,
		limits: {
			input_window: { value: DIRECT_ROUTE.contextWindow, ...LIMIT },
			max_output: { value: 64_000, ...LIMIT },
		},
		modalities: { input: ["text"], output: ["text"] },
		apis: ["chat-completions"],
		price: { text: TEXT, source: "providers.dev", date: TIERS_DAY, billing: [{ when: {}, value: "per_use" }] },
		cache: { support: "no" },
	};
}

export interface TiersDataset {
	readonly meta: Record<string, unknown>;
	readonly snapshot: Snapshot;
	/** The `/api/v3/readings/{provider}` envelope of each provider. */
	readonly shards: ReadonlyMap<string, unknown>;
}

/** The dataset, generated `ageMs` before `now` (a fresh generation by default). */
export function tiersDataset(now = Date.now(), ageMs = 60 * 60_000): TiersDataset {
	const generated_at = new Date(now - ageMs).toISOString();
	const snapshot: Snapshot = { contract_version: 3, dataset_version: `tiers-${TIERS_DAY}`, generated_at };
	const readings = new Map<string, Record<string, unknown>[]>(
		TIERS_PROVIDERS.map((provider) => [
			provider,
			TIER_CASES.filter((c) => c.entry.startsWith(`${provider}/`)).map(reading),
		]),
	);
	readings.set(DIRECT_ROUTE.shard, [directReading()]);
	const shards = new Map<string, unknown>();
	for (const [provider, rows] of readings) shards.set(provider, { meta: snapshot, data: { provider, readings: rows } });
	const piRoutes = [{ pi_provider: DIRECT_ROUTE.piProvider, api_key: [DIRECT_ROUTE.shard], login: null }];
	return { meta: buildMeta(snapshot, readings, piRoutes), snapshot, shards };
}

/** A marker of the form Provimux emits (`a.` and 20 base-32 characters), fixed for each seed. */
export function accountMarker(seed: string): string {
	const letters = "abcdefghijklmnopqrstuvwxyz234567";
	let hash = 2166136261;
	let out = "";
	for (let i = 0; out.length < 20; i++) {
		hash = Math.imul(hash ^ (seed.charCodeAt(i % seed.length) || i), 16777619) >>> 0;
		out += letters[(hash >>> (i % 27)) & 31];
	}
	return `a.${out}`;
}

/** `GET /v1/models` with `X-Provimux-Protocol: 3`: one account per model, its forecast naming the case's entry. */
export function protocol3List(): Record<string, unknown> {
	return {
		object: "list",
		gateway_protocol: 3,
		data: TIER_CASES.map((c) => ({
			id: c.slug,
			object: "model",
			created: 0,
			owned_by: "acme",
			accounts: [
				{
					provider: "acme",
					kind: c.access === "subscription" ? "oauth" : "apikey",
					priority: 0,
					host: null,
					forecast: {
						gateway_protocol: 3,
						account: accountMarker(c.slug),
						model: c.slug,
						answered: [c.entry],
						expected: c.entry,
						adds: {},
						billing_mode: c.billing === "included" ? "included" : null,
					},
				},
			],
		})),
	};
}

/** The Codex-client list (`GET /v1/models?client_version=…`): what the gateway serves, by slug. */
export function codexList(): Record<string, unknown> {
	return { models: TIER_CASES.map((c) => ({ slug: c.slug, display_name: c.slug })) };
}
