// Check ages and sample planning.

const UNIT_MS: Record<string, number> = { ms: 1, s: 1_000, m: 60_000, h: 3_600_000 };

/** Parses "90s", "2.5m", "1h", "1500ms" into milliseconds. */
export function parseDuration(text: string): number {
  const m = /^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)\s*$/.exec(text);
  if (!m) throw new Error(`invalid duration "${text}" (use e.g. 90s, 2.5m, 1h)`);
  return Math.round(Number(m[1]) * UNIT_MS[m[2]]);
}

export function formatDuration(ms: number): string {
  if (ms % 3_600_000 === 0) return `${ms / 3_600_000}h`;
  if (ms % 60_000 === 0) return `${ms / 60_000}m`;
  if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)}m`;
  return `${Math.round(ms / 1000)}s`;
}

/**
 * Where every evaluation starts. The control (the prompt sent again at once) is always made; then come these ages,
 * whatever else is asked for. A cache that is gone inside five minutes is only visible here, and results can only be
 * compared when they share their first ages. harness/probe.py has the same lists (test/schedule.test.ts checks it).
 */
export const LADDER_START = ["2.5m", "5m", "7.5m"];
const STD = [...LADDER_START, "10m", "15m", "20m", "25m", "30m", "40m", "50m", "60m", "75m", "90m", "120m"];
export const SCHEDULES: Record<string, string[]> = {
  std: STD,
  long: [...STD, "4h", "8h", "12h"],
  quick: [...LADDER_START, "10m"],
};

export function agesFor(schedule: string | undefined, custom: string | undefined): number[] {
  // Custom ages are added to the start of the ladder, never put in its place.
  const list = custom ? [...LADDER_START, ...custom.split(",")] : SCHEDULES[schedule ?? "std"];
  if (!list) throw new Error(`unknown schedule "${schedule}" (std, long, quick)`);
  const ages = [...new Set(list.map(parseDuration))].sort((a, b) => a - b);
  if (!ages.length || ages[0] <= 0) throw new Error("ages must be positive");
  return ages;
}

/**
 * The ages around a documented lifetime (the rule of harness/documented_ages.py, the one every kind of run keeps; the
 * cases in test/fixtures/documented-ages.json are tested on both sides). A run checks each documented lifetime of its
 * route, or of the lifetime it asks, exactly, and an age after it no later than `nextAgeMs`: L + max(2.5 min, L / 12),
 * rounded up to 2.5 minutes (5m -> 7.5m, 30m -> 32.5m, 1h -> 65m, 12h -> 13h, 24h -> 26h).
 */
export const STEP_MS = 150_000;

export function nextAgeMs(lifetimeMs: number): number {
  return lifetimeMs + Math.max(STEP_MS, Math.ceil(lifetimeMs / 12 / STEP_MS) * STEP_MS);
}

/** The run's ages with each documented lifetime and an age after it (added where the run has none); sorted, each once. */
export function withDocumented(ages: readonly number[], documentedMs: readonly number[]): number[] {
  const out = new Set(ages);
  for (const lifetime of documentedMs) {
    out.add(lifetime);
    if (![...out].some((age) => age > lifetime && age <= nextAgeMs(lifetime))) out.add(nextAgeMs(lifetime));
  }
  return [...out].sort((a, b) => a - b);
}

/**
 * A jump (the rule of harness/counting_rules.py, docs/counting-rules.md U4; the `dense` cases of
 * test/fixtures/counting-rules.json are tested on both sides): two neighbouring ages where the older is more than
 * SPARSE_RATIO times the younger. A value there says nothing about the ages between, so a plan with one is refused.
 * The first age is free: it is where the run is tested from.
 */
export const SPARSE_RATIO = 3;

export function jumps(ages: readonly number[], sparseRatio = SPARSE_RATIO): [number, number][] {
  const order = [...new Set(ages)].sort((a, b) => a - b);
  const out: [number, number][] = [];
  for (let i = 1; i < order.length; i++) if (order[i] > sparseRatio * order[i - 1]) out.push([order[i - 1], order[i]]);
  return out;
}

/** Throws on a plan with a jump, naming each pair. */
export function requireDense(ages: readonly number[], sparseRatio = SPARSE_RATIO): void {
  const found = jumps(ages, sparseRatio);
  if (found.length) {
    const pairs = found.map(([a, b]) => `${formatDuration(a)} to ${formatDuration(b)}`).join(", ");
    throw new Error(`the ages jump from ${pairs}: no age may be more than ${sparseRatio} times the one before it (harness/counting_rules.py)`);
  }
}

const LIFETIME_UNIT_MS: Record<string, number> = { s: 1_000, m: 60_000, h: 3_600_000, d: 86_400_000 };

/** A lifetime such as "1h", "24h" or "1d" in milliseconds; undefined for anything else ("in_memory"). */
export function lifetimeMs(text: unknown): number | undefined {
  const m = typeof text === "string" ? /^\s*(\d+(?:\.\d+)?)\s*([smhd])\s*$/.exec(text) : null;
  return m ? Math.round(Number(m[1]) * LIFETIME_UNIT_MS[m[2]]) : undefined;
}

/**
 * The documented lifetimes a run checks: the one it asks for (--ttl, or prompt_cache_retention or
 * prompt_cache_options.ttl in --body-extra), else the route's (--documented, which harness/weekly.py fills from
 * harness/documented_ages.py and providers.dev).
 */
export function documentedFor(ttl: string | undefined, bodyExtra: Record<string, unknown> | undefined, documented: string | undefined): number[] {
  const options = bodyExtra?.prompt_cache_options;
  const asked = [ttl, bodyExtra?.prompt_cache_retention, options && typeof options === "object" ? (options as Record<string, unknown>).ttl : undefined]
    .find((value) => typeof value === "string" && value);
  const askedMs = lifetimeMs(asked);
  if (askedMs) return [askedMs];
  const list = (documented ?? "").split(",").filter((item) => item.trim());
  const out = list.map((item) => {
    const ms = lifetimeMs(item);
    if (!ms) throw new Error(`invalid documented lifetime "${item}" (use e.g. 30m, 1h, 24h)`);
    return ms;
  });
  return [...new Set(out)].sort((a, b) => a - b);
}

export interface Sample {
  id: string;
  /** Planned age at check time. */
  ageMs: number;
  replica: number;
}

/** One sample per (age, replica). All are primed up front, each is checked once at its age. */
export function planSamples(ages: number[], replicas: number): Sample[] {
  const out: Sample[] = [];
  for (const ageMs of ages) {
    for (let r = 1; r <= replicas; r++) out.push({ id: `${formatDuration(ageMs)}-r${r}`, ageMs, replica: r });
  }
  return out;
}

/**
 * Stop rule: once two consecutive ages are fully cold, longer ages are not worth checking.
 * `results` maps age → warm flags of the checks done so far at that age.
 */
export function shouldStop(ages: number[], results: Map<number, boolean[]>, replicas: number): boolean {
  let coldRun = 0;
  for (const age of ages) {
    const r = results.get(age);
    if (!r || r.length < replicas) return false; // an earlier age is still incomplete (errors count as done)
    coldRun = r.every((w) => !w) ? coldRun + 1 : 0;
    if (coldRun >= 2) return true;
  }
  return false;
}
