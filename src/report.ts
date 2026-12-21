// Survival summary and Markdown rendering.

import type { RunResult } from "./run.ts";
import { formatDuration } from "./schedule.ts";

export interface AgeRow {
  ageMs: number;
  warm: number;
  total: number;
}

export interface Summary {
  rows: AgeRow[];
  /** Longest age where every replica was warm, with no miss at any shorter age. */
  lastAllWarmMs?: number;
  /** Shortest age with at least one cold replica. */
  firstMissMs?: number;
  /** Shortest age where every replica was cold. */
  allColdMs?: number;
}

export function summarize(result: RunResult): Summary {
  const byAge = new Map<number, AgeRow>();
  for (const c of result.checks) {
    if (c.error || c.late) continue;
    const row = byAge.get(c.targetAgeMs) ?? { ageMs: c.targetAgeMs, warm: 0, total: 0 };
    row.total++;
    if (c.warm) row.warm++;
    byAge.set(c.targetAgeMs, row);
  }
  const rows = [...byAge.values()].sort((a, b) => a.ageMs - b.ageMs);
  const s: Summary = { rows };
  for (const r of rows) {
    if (s.firstMissMs === undefined && r.warm < r.total) s.firstMissMs = r.ageMs;
    if (s.firstMissMs === undefined && r.warm === r.total) s.lastAllWarmMs = r.ageMs;
    if (s.allColdMs === undefined && r.warm === 0) s.allColdMs = r.ageMs;
  }
  return s;
}

/** "5m–10m": last all-warm age to first fully cold age. */
export function bracket(s: Summary): string {
  if (!s.rows.length) return "no checks";
  const lo = s.lastAllWarmMs !== undefined ? formatDuration(s.lastAllWarmMs) : "<" + formatDuration(s.rows[0].ageMs);
  if (s.allColdMs === undefined) return `≥ ${formatDuration(s.rows[s.rows.length - 1].ageMs)} (never fully cold; warm through ${lo})`;
  return `${lo} – ${formatDuration(s.allColdMs)}`;
}

export function renderMarkdown(result: RunResult): string {
  const s = summarize(result);
  const lines = [
    `# ${result.label}`,
    "",
    `- Endpoint: \`${result.baseUrl}\` · format \`${result.format}\` · model \`${result.model}\`${result.ttl ? ` · ttl \`${result.ttl}\`` : ""}${result.reasoning ? ` · reasoning \`${result.reasoning}\`` : ""}${result.filler ? ` · filler \`${result.filler}\`` : ""}`,
    `- Started ${result.startedAt}${result.finishedAt ? `, finished ${result.finishedAt}` : ""} · status **${result.status}**${result.error ? ` (${result.error})` : ""}`,
    `- Probe ${result.probeVersion} · run salt \`${result.runSalt}\` · ${result.replicas} replicas per age · prompt_cache_key ${result.cacheKey === false ? "off" : "per sample"}`,
  ];
  if (result.requests) {
    const { cap, sent, refused } = result.requests;
    lines.push(`- POSTs sent ${sent} · cap ${cap ?? "none"} · refused before dispatch ${refused}`);
  }
  const tallies = Object.entries(result.spent?.replyHeaders ?? {});
  if (tallies.length) {
    lines.push(`- Reply headers (every answered request): ${tallies.map(([n, t]) => `${n} ${Object.entries(t).map(([v, c]) => `\`${v}\` ×${c}`).join(", ")}`).join("; ")}`);
  }
  const q = result.request;
  if (q) {
    lines.push(
      `- Request: \`${q.method} ${q.path}\` · body extra ${q.bodyExtra ? `\`${JSON.stringify(q.bodyExtra)}\`` : "none"} · ` +
        `prefix ~${q.prefixTokens} tokens · max output ${q.maxOutput} · stream ${q.stream ? "on" : "off"} · ` +
        `session_id ${q.sessionId} · warm at ${q.warmFraction} of the prompt cached`,
      `- Headers: ${Object.entries(q.headers).map(([k, v]) => (v === "(not recorded)" ? `${k} (value not recorded)` : `${k} \`${v}\``)).join(", ")}`,
    );
  }
  if (result.control) {
    const c = result.control;
    const out = (u: { outputTokens?: number; thoughtTokens?: number }) =>
      u.outputTokens === undefined ? "not reported" : `${u.outputTokens}${u.thoughtTokens !== undefined ? ` (thoughts ${u.thoughtTokens})` : ""}`;
    lines.push(
      `- Control: prime ${c.prime.cachedTokens}/${c.prime.promptTokens} cached, ` +
        `re-send ${c.check.cachedTokens}/${c.check.promptTokens} → ${c.warm ? "warm" : "cold"}` +
        (c.cachedShare !== undefined ? ` · cached share ${(c.cachedShare * 100).toFixed(1)}% · output tokens: priming ${out(c.prime)}, re-send ${out(c.check)}` : ""),
    );
  }
  if (result.controlOnly) lines.push("- The control alone (`--schedule control`): one priming and one re-send, no sample primed");
  const spent = result.spent;
  if (spent?.thoughtTokens !== undefined) {
    lines.push(`- Spent: ${spent.requests} answered requests, ${spent.promptTokens} prompt tokens (${spent.cachedTokens} cached), ${spent.outputTokens} output tokens (${spent.thoughtTokens} of them thoughts)`);
  }
  // the control alone measures no lifetime: no table
  if (!result.controlOnly) {
    lines.push("", `**Lifetime: ${bracket(s)}**`, "", "| Age | Warm | Checks |", "|---|---|---|");
    for (const r of s.rows) lines.push(`| ${formatDuration(r.ageMs)} | ${r.warm} | ${r.total} |`);
  }
  const late = result.checks.filter((c) => c.late && !c.error);
  if (late.length) {
    lines.push("", `Left out, ran late: ${late.map((c) => `${formatDuration(c.targetAgeMs)} at ${formatDuration(c.actualAgeMs)} ${c.warm ? "warm" : "cold"}`).join(", ")}.`);
  }
  if (q) lines.push("", "Request body (one sample):", "", "```json", JSON.stringify(q.body, null, 2), "```");
  return lines.join("\n") + "\n";
}
