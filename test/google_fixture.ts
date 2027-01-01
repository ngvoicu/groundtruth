// Isolate every synthetic run from the real campaign and from the next fixture.
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after } from "node:test";
import { campaignBudget } from "../src/spendcap.ts";

// harness/spend_cap.py reserves nothing once its clock passes TARIFF_LAST_DAY. The processes these tests start read this
// UTC day instead: one the price table covers, unless a test names another.
process.env.PYTHONPATH = join(import.meta.dirname, "fixtures", "utc-day");
process.env.GT_TEST_UTC_DAY = "2026-12-20";

const root = mkdtempSync(join(tmpdir(), "gt-google-fixtures-"));
after(() => rmSync(root, { recursive: true, force: true }));

export function fixtureBudget(cap = 50) {
  process.env.GROUNDTRUTH_CLIENT_HOME = mkdtempSync(join(root, "client-"));
  delete process.env.GT_BUDGET_FILE;
  delete process.env.GT_MAX_SPEND_USD;
  return campaignBudget(undefined, cap);
}
