/**
 * providers.dev v2 readings whose cache lifetimes rest on each source a profile's `stamp` may name, and a Provimux
 * Protocol 3 model list routing one gateway model to each, for `09-readings-release-compat`. The shapes follow the
 * published v2 contract (`/api/v2/meta`, `/api/v2/readings/{provider}`); the provider and models are made up.
 *
 * Tier 3, imported (nobody checked them): `models.dev`, `pi.dev`. Tier 2, verified: `provider-docs`, `providers.dev`.
 * Tier 1, empirical: `measured`. Beside them: a lifetime withheld (a retention is stated, no safe lifetime published),
 * an entry with no cache, and a subscription that includes its use, its lifetime imported from models.dev.
 */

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
	/** The source the short profile's `stamp` names; `null` with no profile. */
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

const EMPTY_CACHE_MODE = { supported: null, min_tokens: null, max_breakpoints: null, targets: null };
const API_SPEC = {
	effort_default: null,
	effort_updates: null,
	effort_levels: null,
	cache: { implicit: EMPTY_CACHE_MODE, explicit: EMPTY_CACHE_MODE },
};
const NOTE = { source: "providers.dev", date: TIERS_DAY, at_least: false, reason: null };
const RATES = {
	text: [{ when: {}, value: { input: 3, output: 15, cache_read: 0.3, cache_write: { "*": 3.75 } } }],
	other: [],
	// A condition priced elsewhere and not served here: withheld, as the API publishes such rows.
	withheld: [{ meter: "text", when: { batch: true }, reason: "unsupported_condition", fields: ["batch"] }],
};

function reading(c: TierCase, position: number): Record<string, unknown> {
	const [provider, model] = c.entry.split("/") as [string, string];
	const cached = c.lifetime !== "no cache";
	const profile = {
		retention_s: 300,
		rely_on_s: c.lifetime === "no cache" ? null : c.lifetime,
		through: {},
		...(c.source !== null ? { stamp: { source: c.source, date: TIERS_DAY } } : {}),
	};
	return {
		provider,
		model,
		name: c.name,
		access: c.access,
		canonical_id: null,
		entry: true,
		offers: [
			{
				id: model,
				entry: { provider, model },
				position,
				name: c.name,
				aliases: [],
				variants: [],
				input_modalities: ["text"],
				output_modalities: ["text"],
				reasoning: null,
			},
		],
		pi: [],
		limits: { context: 400_000, input_cap: null, input_window: 400_000, max_output: 64_000 },
		limit_notes: { input_window: NOTE, max_output: NOTE },
		modalities: { input: ["text"], output: ["text"] },
		recommended_api: "responses",
		apis: { responses: API_SPEC, "chat-completions": API_SPEC },
		controls: {
			"cache.retention": { support: "unknown", default: [], options: null },
			service_tier: { support: "unsupported", default: [], options: [] },
		},
		cache: cached
			? {
					support: "yes",
					short_profile: "short",
					long_profile: null,
					profiles: { short: profile },
					regimes: [{ when: {}, value: "short" }],
				}
			: { support: "no", short_profile: null, long_profile: null, profiles: {}, regimes: [] },
		pricing: {
			stamp: { source: "providers.dev", date: TIERS_DAY },
			billing: [{ when: {}, value: c.billing }],
			reference:
				c.billing === "included"
					? { status: "known", ref: c.entry.replace(/^acme-plan\//, "acme/"), rates: RATES }
					: null,
			rates: c.billing === "included" ? { text: [], other: [], withheld: [] } : RATES,
			conditions: [],
		},
	};
}

export interface TiersDataset {
	readonly meta: Record<string, unknown>;
	readonly snapshot: { contract_version: 2; dataset_version: string; generated_at: string };
	/** The `/api/v2/readings/{provider}` envelope of each provider. */
	readonly shards: ReadonlyMap<string, unknown>;
}

/** The dataset, generated `ageMs` before `now` (a fresh generation by default). */
export function tiersDataset(now = Date.now(), ageMs = 60 * 60_000): TiersDataset {
	const generated_at = new Date(now - ageMs).toISOString();
	const snapshot = { contract_version: 2 as const, dataset_version: `tiers-${TIERS_DAY}`, generated_at };
	const shards = new Map<string, unknown>();
	for (const provider of TIERS_PROVIDERS) {
		const cases = TIER_CASES.filter((c) => c.entry.startsWith(`${provider}/`));
		shards.set(provider, {
			meta: snapshot,
			data: {
				provider,
				listing: { basis: "live_api", listed_at: TIERS_DAY },
				readings: cases.map((c, index) => reading(c, index)),
			},
		});
	}
	return {
		meta: { ...snapshot, directory: { providers: [...TIERS_PROVIDERS], pi_routes: [] } },
		snapshot,
		shards,
	};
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
