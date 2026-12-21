// Atomic pre-request cumulative monetary spend cap for paid Gemini API runs.
// Shares the persistent fcntl.flock JSONL budget ledger with harness/spend_cap.py.

import { execFileSync } from "node:child_process";
import { statSync } from "node:fs";
import { isAbsolute, join, resolve } from "node:path";
import type { Usage } from "./formats.ts";

export const DEFAULT_MAX_SPEND_USD = 50.0;
// Google standard text models, including all prompt overhead and thinking.
// Reserve the provider limits regardless of a caller's prompt or output estimate.
// Gemini Helium may answer up to 1,048,576 output tokens when a request asks for them; every paid sender here asks
// for at most 65,536 (requestProblems in run.ts, the Pi recorder's wire check), so this hold stays its ceiling.
export const GOOGLE_LIMITS = Object.freeze({ promptTokens: 1_048_576, maxOutputTokens: 65_536 });

export interface GeminiPrice {
  input: number;
  cacheRead: number;
  output: number;
}

// Standard-tier, non-batch Gemini API rates in USD per 1M tokens (harness/spend_cap.py holds the same table). They are
// Google's tariff through 2027-01-11: from 2027-01-12 harness/spend_cap.py reserves nothing (its TARIFF_LAST_DAY).
export const GEMINI_API_PRICES_PER_MTOK: Record<string, GeminiPrice> = {
  "gemini-4-hydrogen": { input: 1.50, cacheRead: 0.075, output: 7.50 },
  "gemini-4-neon": { input: 3.00, cacheRead: 0.15, output: 15.00 },
  "gemini-4-carbon": { input: 4.00, cacheRead: 0.20, output: 20.00 },
  // Google's pricing page and models.dev, both read on 2026-12-18 (the model's release day).
  "gemini-helium": { input: 1.50, cacheRead: 0.075, output: 7.50 },
};

export class UnpricedModelError extends Error {}
export class BudgetCapError extends Error {}

export interface BudgetGuard {
  preflight?(info: { model: string; promptTokens: number; maxOutputTokens: number }): Promise<void> | void;
  reserve(info: { model: string; promptTokens: number; maxOutputTokens: number; sampleId: string }): Promise<string> | string;
  settle(
    reservationId: string,
    info: { model: string; usage?: Record<string, unknown>; complete: boolean; status?: number },
  ): Promise<void> | void;
}

export function parseMaxSpendUsd(raw: unknown): number {
  if (typeof raw === "boolean") throw new Error(`--max-spend-usd must be a positive finite number, got ${String(raw)}`);
  const n = typeof raw === "number" ? raw : Number(String(raw).trim());
  if (!Number.isFinite(n) || n <= 0) throw new Error(`--max-spend-usd must be a positive finite number, got ${String(raw)}`);
  if (n > DEFAULT_MAX_SPEND_USD) throw new BudgetCapError("the cumulative Google spend cap cannot exceed $50.00");
  return n;
}

export function normalizeGeminiModel(model: string): string {
  let m = model.trim();
  for (const prefix of ["provimux/", "google/", "models/"]) {
    if (m.startsWith(prefix)) {
      m = m.slice(prefix.length);
      break;
    }
  }
  return m;
}

export function geminiPrices(model: string): GeminiPrice {
  const norm = normalizeGeminiModel(model);
  const price = GEMINI_API_PRICES_PER_MTOK[norm];
  if (!Object.hasOwn(GEMINI_API_PRICES_PER_MTOK, norm)) {
    const known = Object.keys(GEMINI_API_PRICES_PER_MTOK).sort().join(", ");
    throw new UnpricedModelError(
      `paid model ${JSON.stringify(model)} has no pricing entry in GEMINI_API_PRICES_PER_MTOK (known: ${known}); refused fail-closed`,
    );
  }
  return price;
}

export function worstCaseRequestUsd(model: string, promptTokens: number, maxOutputTokens: number): number {
  if (!Number.isFinite(promptTokens) || promptTokens < 0) throw new Error(`invalid promptTokens: ${promptTokens}`);
  if (!Number.isFinite(maxOutputTokens) || maxOutputTokens < 0) throw new Error(`invalid maxOutputTokens: ${maxOutputTokens}`);
  const p = geminiPrices(model);
  return Math.round(((promptTokens * p.input + maxOutputTokens * p.output) / 1_000_000) * 1e10) / 1e10;
}

export function meteredRequestUsd(model: string, usage: Usage | undefined, fallbackMaxOutputTokens?: number): number | undefined {
  const p = geminiPrices(model);
  if (!usage || !Number.isFinite(usage.promptTokens) || usage.promptTokens < 0) return undefined;
  const cached = Math.min(usage.promptTokens, Math.max(0, Number.isFinite(usage.cachedTokens) ? usage.cachedTokens : 0));
  const uncached = Math.max(0, usage.promptTokens - cached);
  let outTokens: number | undefined;
  if (typeof usage.outputTokens === "number" && Number.isFinite(usage.outputTokens) && usage.outputTokens >= 0) {
    outTokens = usage.outputTokens;
  } else if (fallbackMaxOutputTokens !== undefined && Number.isFinite(fallbackMaxOutputTokens) && fallbackMaxOutputTokens >= 0) {
    outTokens = fallbackMaxOutputTokens;
  } else {
    return undefined;
  }
  return Math.round(((uncached * p.input + cached * p.cacheRead + outTokens * p.output) / 1_000_000) * 1e10) / 1e10;
}

export function defaultBudgetFile(): string {
  const home = process.env.GROUNDTRUTH_CLIENT_HOME;
  if (!home || !isAbsolute(home) || !statSync(home, { throwIfNoEntry: false })?.isDirectory()) {
    throw new BudgetCapError("paid Google requests require an existing absolute GROUNDTRUTH_CLIENT_HOME");
  }
  return join(resolve(home), "parity", "google-api-budget.jsonl");
}

export function campaignBudget(requested?: string, cap = DEFAULT_MAX_SPEND_USD): FileBudgetGuard {
  const path = defaultBudgetFile();
  for (const file of [requested, process.env.GT_BUDGET_FILE]) {
    if (file !== undefined && resolve(file) !== path) throw new BudgetCapError("cannot replace the shared Google budget file under GROUNDTRUTH_CLIENT_HOME");
  }
  return new FileBudgetGuard(path, Math.min(parseMaxSpendUsd(cap), parseMaxSpendUsd(process.env.GT_MAX_SPEND_USD ?? DEFAULT_MAX_SPEND_USD)));
}

function spendCapScript(): string {
  return resolve(import.meta.dirname, "../harness/spend_cap.py");
}

function runSpendCap(args: string[]): string {
  try {
    return execFileSync("python3", [spendCapScript(), ...args], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
    });
  } catch (err) {
    const e = err as { status?: number; stderr?: string; message?: string };
    const msg = (e.stderr || e.message || "spend_cap error").trim();
    if (msg.includes("no pricing entry")) throw new UnpricedModelError(msg);
    throw new BudgetCapError(msg);
  }
}

/** Persistent, fcntl.flock-backed budget guard backed by harness/spend_cap.py. */
export class FileBudgetGuard implements BudgetGuard {
  budgetFile: string;
  maxSpendUsd: number;
  route: string;

  constructor(budgetFile: string, maxSpendUsd = DEFAULT_MAX_SPEND_USD, route = "google-api") {
    this.budgetFile = resolve(budgetFile);
    this.maxSpendUsd = parseMaxSpendUsd(maxSpendUsd);
    this.route = route;
  }

  status(): {
    committed_usd: number;
    in_flight_reserved_usd: number;
    total_usd: number;
    remaining_usd: number;
    max_spend_usd: number;
    open_reservations: number;
    settled_count: number;
  } {
    const out = runSpendCap(["status", "--budget-file", this.budgetFile, "--max-spend-usd", String(this.maxSpendUsd)]);
    return JSON.parse(out);
  }

  preflight(info: { model: string; promptTokens: number; maxOutputTokens: number }): void {
    geminiPrices(info.model);
    runSpendCap([
      "check",
      "--budget-file",
      this.budgetFile,
      "--model",
      info.model,
      "--prompt-tokens",
      String(Math.ceil(info.promptTokens)),
      "--max-output-tokens",
      String(Math.ceil(info.maxOutputTokens)),
      "--max-spend-usd",
      String(this.maxSpendUsd),
      "--route",
      this.route,
    ]);
  }

  reserve(info: { model: string; promptTokens: number; maxOutputTokens: number; sampleId: string }): string {
    geminiPrices(info.model);
    const out = runSpendCap([
      "reserve",
      "--budget-file",
      this.budgetFile,
      "--model",
      info.model,
      "--prompt-tokens",
      String(Math.ceil(info.promptTokens)),
      "--max-output-tokens",
      String(Math.ceil(info.maxOutputTokens)),
      "--max-spend-usd",
      String(this.maxSpendUsd),
      "--route",
      this.route,
    ]);
    const parsed = JSON.parse(out) as { id: string };
    return parsed.id;
  }

  settle(
    reservationId: string,
    info: { model: string; usage?: Record<string, unknown>; complete: boolean; status?: number },
  ): void {
    const args = [
      "settle",
      "--budget-file",
      this.budgetFile,
      "--id",
      reservationId,
      "--model",
      info.model,
      "--complete",
      info.complete ? "1" : "0",
      "--route",
      this.route,
    ];
    if (info.complete && info.usage) {
      // Only numeric counters go on argv, never arbitrary response text.
      const fields = ["promptTokenCount", "cachedContentTokenCount", "candidatesTokenCount", "thoughtsTokenCount",
        "totalTokenCount", "toolUsePromptTokenCount", "total_input_tokens", "total_cached_tokens", "total_output_tokens",
        "total_thought_tokens", "total_tokens", "total_tool_use_tokens"];
      const counters = Object.entries(info.usage).filter(([k]) => fields.includes(k));
      if (counters.every(([, n]) => Number.isSafeInteger(n))) args.push("--usage-json", JSON.stringify(Object.fromEntries(counters)));
    }
    if (info.status !== undefined) args.push("--status", String(info.status));
    const row = JSON.parse(runSpendCap(args));
    if (row.settled_usd > row.reserve_usd) throw new BudgetCapError("Google usage exceeded its published limits, actual spend recorded");
  }
}
