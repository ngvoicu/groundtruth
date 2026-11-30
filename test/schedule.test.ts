import assert from "node:assert/strict";
import { test } from "node:test";
import { agesFor, documentedFor, formatDuration, jumps, nextAgeMs, parseDuration, planSamples, requireDense, shouldStop, withDocumented } from "../src/schedule.ts";

test("durations", () => {
  assert.equal(parseDuration("90s"), 90_000);
  assert.equal(parseDuration("2.5m"), 150_000);
  assert.equal(parseDuration("1h"), 3_600_000);
  assert.throws(() => parseDuration("5 minutes"));
  assert.equal(formatDuration(150_000), "2.5m");
  assert.equal(formatDuration(3_600_000), "1h");
});

test("schedules", () => {
  assert.equal(agesFor(undefined, undefined).length, 14);
  assert.equal(agesFor("long", undefined).at(-1), 12 * 3_600_000);
  // Custom ages are added to the start of the ladder: every evaluation checks at 2.5, 5 and 7.5 minutes.
  assert.deepEqual(agesFor("std", "30m,10m,10m"), [150_000, 300_000, 450_000, 600_000, 1_800_000]);
  assert.deepEqual(agesFor("std", "5m,1h"), [150_000, 300_000, 450_000, 3_600_000]);
  for (const name of ["std", "long", "quick"]) assert.deepEqual(agesFor(name, undefined).slice(0, 3), [150_000, 300_000, 450_000], name);
  assert.throws(() => agesFor("nope", undefined));
});

test("documented lifetimes: the same cases as harness/documented_ages.py", async () => {
  const { readFileSync } = await import("node:fs");
  const fixture = JSON.parse(readFileSync(new URL("./fixtures/documented-ages.json", import.meta.url), "utf8"));
  const ms = (list: number[]) => list.map((s) => s * 1000);
  for (const [lifetime, next] of fixture.next) assert.equal(nextAgeMs(lifetime * 1000), next * 1000, String(lifetime));
  for (const c of fixture.cases) assert.deepEqual(withDocumented(ms(c.ages), ms(c.documented)), ms(c.want), c.name);
});

test("documented lifetimes: a 1-hour run checks 60 minutes and the next age", () => {
  // --ttl 1h asks for the hour: 60 and 65 minutes are checked whatever --ages says
  const ages = withDocumented(agesFor("std", "30m,55m"), documentedFor("1h", undefined, undefined));
  assert.ok(ages.includes(3_600_000) && ages.includes(3_900_000));
  assert.deepEqual(documentedFor(undefined, { prompt_cache_retention: "24h" }, "30m"), [86_400_000]);
  assert.deepEqual(documentedFor(undefined, { prompt_cache_options: { ttl: "12h" } }, undefined), [43_200_000]);
  assert.deepEqual(documentedFor(undefined, { prompt_cache_retention: "in_memory" }, "30m,5m"), [300_000, 1_800_000]);
  assert.deepEqual(documentedFor(undefined, undefined, undefined), []);
  assert.throws(() => documentedFor(undefined, undefined, "an hour"));
  // std on a 1-hour route: 65 minutes added between 60 and 75
  assert.deepEqual(withDocumented(agesFor("std", undefined), [3_600_000]).filter((a) => a >= 3_600_000 && a <= 4_500_000), [3_600_000, 3_900_000, 4_500_000]);
});

test("jumps: the same dense cases as harness/counting_rules.py", async () => {
  const { readFileSync } = await import("node:fs");
  const fixture = JSON.parse(readFileSync(new URL("./fixtures/counting-rules.json", import.meta.url), "utf8"));
  const ms = (list: number[]) => list.map((s) => s * 1000);
  for (const c of fixture.dense) {
    assert.deepEqual(jumps(ms(c.ages)), c.jumps.map(ms), c.name);
    if (c.jumps.length) assert.throws(() => requireDense(ms(c.ages)), /jump/, c.name);
    else requireDense(ms(c.ages));
  }
  for (const name of ["std", "long", "quick"]) assert.deepEqual(jumps(agesFor(name, undefined)), [], name);
  assert.throws(() => requireDense(agesFor("std", "5m,1h")), /7\.5m to 1h/);
});

test("the probe refuses a plan with a jump (dry run)", async () => {
  const { spawnSync } = await import("node:child_process");
  const cli = new URL("../src/cli.ts", import.meta.url).pathname;
  const run = (ages: string) =>
    spawnSync(process.execPath, [cli, "--base-url", "http://localhost/v1", "--model", "m", "--dry-run", "--ages", ages], { encoding: "utf8" });
  const refused = run("5m,1h,4h,24h");
  assert.notEqual(refused.status, 0);
  assert.match(refused.stderr, /jump from 7\.5m to 1h, 1h to 4h, 4h to 24h/);
  assert.equal(run("10m,20m").status, 0);
});

test("plan: one sample per age and replica, unique ids", () => {
  const s = planSamples([300_000, 600_000], 3);
  assert.equal(s.length, 6);
  assert.equal(new Set(s.map((x) => x.id)).size, 6);
});

test("stop after two consecutive fully cold ages", () => {
  const ages = [1, 2, 3, 4];
  const r = new Map<number, boolean[]>([[1, [true, true]], [2, [false, false]]]);
  assert.equal(shouldStop(ages, r, 2), false);
  r.set(3, [false, false]);
  assert.equal(shouldStop(ages, r, 2), true);
  const fuzzy = new Map<number, boolean[]>([[1, [false, false]], [2, [true, false]], [3, [false, false]]]);
  assert.equal(shouldStop(ages, fuzzy, 2), false, "a warm replica resets the run");
});

test("the harness probe has the same ladders", async () => {
  const { readFileSync } = await import("node:fs");
  const { SCHEDULES, LADDER_START } = await import("../src/schedule.ts");
  const source = readFileSync(new URL("../harness/probe.py", import.meta.url), "utf8");
  const list = (name: string): string[] => {
    const found = new RegExp(`^${name} = \\[(.*)\\]$`, "m").exec(source);
    assert.ok(found, `${name} is not in harness/probe.py`);
    return [...found[1].matchAll(/"([^"]+)"/g)].map((item) => item[1]);
  };
  assert.deepEqual(list("LADDER_START"), LADDER_START);
  assert.deepEqual([...list("LADDER_START"), ...list("STD_REST")], SCHEDULES.std);
  assert.deepEqual([...list("LADDER_START"), ...list("STD_REST"), ...list("LONG_REST")], SCHEDULES.long);
});
