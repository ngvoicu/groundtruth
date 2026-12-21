/**
 * RRC-04 / RRC-05: the `readings/` mirror between pi-provimux and pi-cache-keeper, held to a verified manifest
 * (`src/fixtures/readings-shared.sha256`) instead of a count. No container, no network: the negative cases build
 * their own `readings/` folders, and the `main` check reads the sibling git repositories (skipped where they are not,
 * as inside the E2E container, where `07-gateway-readings` #8 checks the installed tarballs against the same manifest).
 *
 *     node --test tests/08-readings-manifest.test.ts
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, describe, test } from "node:test";
import { fileURLToPath } from "node:url";
import { extractAt, findPackageRepo, showAt } from "../src/harness/git-trees.ts";
import {
	assertReadingsMirror,
	formatReadingsManifest,
	loadReadingsManifest,
	MANIFEST_FIXTURE,
	PACKAGE_OWN,
	pairedSides,
	parseReadingsManifest,
	type ReadingsManifest,
	ReadingsManifestError,
	readingsFiles,
	readingsMirrorProblems,
} from "../src/harness/readings-manifest.ts";

const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "pi-e2e-readings-manifest-"));
after(() => fs.rmSync(scratch, { recursive: true, force: true }));
let made = 0;

const SHARED = ["cache.ts", "client.ts", "evaluate.ts", "profile-evidence.ts", "types.ts"];

/** Two packages' trees holding the same shared files and each its own, and the manifest they agree on. */
function pair(): { gatewayRoot: string; keeperRoot: string; gateway: string; keeper: string; manifest: string } {
	const root = path.join(scratch, `pair-${++made}`);
	const gatewayRoot = path.join(root, "ext-gateway");
	const keeperRoot = path.join(root, "ext-keeper");
	const [gateway, keeper] = pairedSides(gatewayRoot, keeperRoot).map((side) => side.dir) as [string, string];
	for (const dir of [gateway, keeper]) fs.mkdirSync(dir, { recursive: true });
	for (const file of SHARED) {
		const body = `// readings/${file}\nexport const name = ${JSON.stringify(file)};\n`;
		fs.writeFileSync(path.join(gateway, file), body);
		fs.writeFileSync(path.join(keeper, file), body);
	}
	fs.writeFileSync(path.join(gateway, "identity.ts"), 'export const READINGS_CACHE_FILE = "gateway.json";\n');
	fs.writeFileSync(path.join(keeper, "identity.ts"), 'export const READINGS_CACHE_FILE = "keeper.json";\n');
	fs.writeFileSync(path.join(gateway, "fallback.ts"), "export const mirror = true;\n");
	const manifest = path.join(root, "readings-shared.sha256");
	fs.writeFileSync(manifest, formatReadingsManifest(gateway, SHARED));
	return { gatewayRoot, keeperRoot, gateway, keeper, manifest };
}

const problemsOf = (p: ReturnType<typeof pair>, manifest: ReadingsManifest = loadReadingsManifest(p.manifest)) =>
	readingsMirrorProblems(manifest, pairedSides(p.gatewayRoot, p.keeperRoot));

/** The check throws, and every message it gives matches one of `expected`, each of them at least once. */
function assertRefused(p: ReturnType<typeof pair>, expected: readonly RegExp[]): void {
	const sides = pairedSides(p.gatewayRoot, p.keeperRoot);
	assert.throws(
		() => assertReadingsMirror(loadReadingsManifest(p.manifest), sides),
		(error: unknown) => error instanceof ReadingsManifestError,
	);
	const problems = problemsOf(p);
	for (const pattern of expected) {
		assert.ok(
			problems.some((problem) => pattern.test(problem)),
			`${pattern} among:\n${problems.join("\n")}`,
		);
	}
	for (const problem of problems) {
		assert.ok(
			expected.some((pattern) => pattern.test(problem)),
			`unexpected problem: ${problem}`,
		);
	}
}

/** Flip one byte of `file`, keeping its length. */
function flipByte(file: string): void {
	const bytes = fs.readFileSync(file);
	bytes[bytes.length - 2] ^= 0x01;
	fs.writeFileSync(file, bytes);
}

describe("RRC-05: the manifest check passes the mirror and refuses every break", () => {
	test("baseline: the shared files match the manifest on both sides; identity.ts may differ, fallback.ts is pi-provimux's", () => {
		const p = pair();
		assert.deepEqual(problemsOf(p), []);
		assert.notEqual(
			fs.readFileSync(path.join(p.gateway, "identity.ts"), "utf8"),
			fs.readFileSync(path.join(p.keeper, "identity.ts"), "utf8"),
		);
		assert.deepEqual(PACKAGE_OWN, {
			"pi-provimux": ["fallback.ts", "identity.ts"],
			"pi-cache-keeper": ["identity.ts"],
		});
	});

	for (const side of ["gateway", "keeper"] as const) {
		const label = side === "gateway" ? "pi-provimux" : "pi-cache-keeper";
		test(`1. a listed file missing on ${label}'s side fails`, () => {
			const p = pair();
			fs.rmSync(path.join(p[side], "profile-evidence.ts"));
			assertRefused(p, [new RegExp(`^${label}: missing readings/profile-evidence\\.ts, which the manifest lists$`)]);
		});
	}

	test("1b. a package's own identity.ts missing fails", () => {
		const p = pair();
		fs.rmSync(path.join(p.keeper, "identity.ts"));
		assertRefused(p, [/^pi-cache-keeper: missing its own readings\/identity\.ts$/]);
	});

	test("2. an extra unlisted file fails on either side, and fallback.ts in pi-cache-keeper is one", () => {
		const p = pair();
		fs.writeFileSync(path.join(p.gateway, "new-helper.ts"), "export {};\n");
		fs.writeFileSync(path.join(p.keeper, "fallback.ts"), "export const mirror = true;\n");
		assertRefused(p, [
			/^pi-provimux: extra file readings\/new-helper\.ts is neither listed in the manifest nor its own$/,
			/^pi-cache-keeper: extra file readings\/fallback\.ts is neither listed in the manifest nor its own$/,
		]);
	});

	test("3. a one-byte change to a shared file on one side is a content divergence", () => {
		const p = pair();
		flipByte(path.join(p.keeper, "evaluate.ts"));
		assertRefused(p, [
			/^content divergence: readings\/evaluate\.ts differs between packages \(pi-provimux [0-9a-f]{12}, pi-cache-keeper [0-9a-f]{12}\)$/,
			/^pi-cache-keeper: readings\/evaluate\.ts is [0-9a-f]{12}, the manifest lists [0-9a-f]{12} \(changed file or stale manifest\)$/,
		]);
	});

	test("4. a manifest sum stale against both sides fails, whether the files moved on or the sum did", () => {
		const moved = pair();
		for (const dir of [moved.gateway, moved.keeper]) fs.appendFileSync(path.join(dir, "types.ts"), "// next\n");
		assertRefused(moved, [
			/^stale manifest: readings\/types\.ts is listed at [0-9a-f]{12}, and every package holds [0-9a-f]{12}$/,
		]);
		const edited = pair();
		const text = fs.readFileSync(edited.manifest, "utf8");
		const line = text.split("\n").find((l) => l.endsWith("  cache.ts"))!;
		fs.writeFileSync(edited.manifest, text.replace(line, `${"0".repeat(64)}  cache.ts`));
		assertRefused(edited, [/^stale manifest: readings\/cache\.ts is listed at 000000000000, and every package holds/]);
	});

	test("4b. a manifest that does not list a shared file sees it as extra on both sides", () => {
		const p = pair();
		const text = fs.readFileSync(p.manifest, "utf8");
		fs.writeFileSync(p.manifest, text.replace(/^.* {2}client\.ts\n/m, ""));
		assertRefused(p, [
			/^pi-provimux: extra file readings\/client\.ts is neither listed in the manifest nor its own$/,
			/^pi-cache-keeper: extra file readings\/client\.ts is neither listed in the manifest nor its own$/,
		]);
	});

	test("a malformed manifest is refused before any file is compared", () => {
		const sum = "a".repeat(64);
		const cases: Array<[string, RegExp]> = [
			[`${sum}  b.ts\n${sum}  a.ts\n`, /line 2 \(a\.ts\) is out of order/],
			[`${sum}  a.ts\n${sum}  a.ts\n`, /line 2 lists a\.ts again/],
			[`${sum}  fallback.ts\n`, /lists fallback\.ts, which is a package's own/],
			[`${sum}  identity.ts\n`, /lists identity\.ts, which is a package's own/],
			[`${sum} a.ts\n`, /line 1 is not/],
			[`${sum.toUpperCase()}  a.ts\n`, /line 1 is not/],
			[`${sum}  a.ts`, /does not end with a newline/],
			["\n", /line 1 is not/],
		];
		for (const [text, pattern] of cases) {
			assert.throws(
				() => parseReadingsManifest(text),
				(error: unknown) => error instanceof ReadingsManifestError && pattern.test(error.message),
				JSON.stringify(text),
			);
		}
	});
});

describe("sync-readings-shared.mjs --check", () => {
	const syncScript = fileURLToPath(new URL("../scripts/sync-readings-shared.mjs", import.meta.url));
	const skip = fs.existsSync(syncScript) ? undefined : "scripts/sync-readings-shared.mjs is absent";

	function syncedPair() {
		const p = pair();
		const text = fs.readFileSync(p.manifest, "utf8");
		fs.mkdirSync(path.join(p.gatewayRoot, "test"), { recursive: true });
		fs.mkdirSync(path.join(p.keeperRoot, "tests"), { recursive: true });
		fs.writeFileSync(path.join(p.gatewayRoot, "test", "readings-shared.sha256"), text);
		fs.writeFileSync(path.join(p.keeperRoot, "tests", "readings-shared.sha256"), text);
		return p;
	}

	function runCheck(p: ReturnType<typeof pair>) {
		return spawnSync(
			process.execPath,
			[syncScript, "--check", "--ppmx", p.gatewayRoot, "--pck", p.keeperRoot, "--manifest", p.manifest],
			{ encoding: "utf8" },
		);
	}

	test("passes when both temp readings/ directories and all three manifests match", { skip }, () => {
		const p = syncedPair();
		const res = runCheck(p);
		assert.equal(res.status, 0, res.stderr || res.stdout);
		assert.match(res.stdout, /^5 shared readings files and 3 manifests agree$/m);
	});

	test("fails nonzero naming a stray .ts file injected into the gateway readings/ directory", { skip }, () => {
		const p = syncedPair();
		const stray = path.join(p.gateway, "stray.ts");
		fs.writeFileSync(stray, "export const stray = true;\n");
		const res = runCheck(p);
		assert.notEqual(res.status, 0);
		assert.ok(res.stderr.includes(stray), `expected ${stray} in:\n${res.stderr}`);
	});

	test("fails nonzero naming stray .ts files injected into both readings/ directories", { skip }, () => {
		const p = syncedPair();
		const gatewayStray = path.join(p.gateway, "extra.ts");
		const keeperStray = path.join(p.keeper, "fallback.ts");
		fs.writeFileSync(gatewayStray, "export const extra = 1;\n");
		fs.writeFileSync(keeperStray, "export const mirror = true;\n");
		const res = runCheck(p);
		assert.notEqual(res.status, 0);
		assert.ok(res.stderr.includes(gatewayStray), `expected ${gatewayStray} in:\n${res.stderr}`);
		assert.ok(res.stderr.includes(keeperStray), `expected ${keeperStray} in:\n${res.stderr}`);
	});
});

describe("RRC-04 (A): the main branches mirror each other, as the manifest lists", () => {
	const gatewayRepo = findPackageRepo("pi-provimux");
	const keeperRepo = findPackageRepo("pi-cache-keeper");
	const ref = process.env.READINGS_MAIN_REF ?? "main";
	const gatewayRef = process.env.CANDIDATE_GATEWAY_REF ?? ref;
	const keeperRef = process.env.CANDIDATE_KEEPER_REF ?? ref;
	const skip = gatewayRepo.dir === null ? gatewayRepo.reason : keeperRepo.dir === null ? keeperRepo.reason : undefined;

	test("this suite's manifest is the one both packages keep on main, byte for byte", { skip }, () => {
		const ours = fs.readFileSync(MANIFEST_FIXTURE);
		assert.ok(showAt(gatewayRepo.dir!, gatewayRef, "test/readings-shared.sha256").equals(ours), "pi-provimux's copy");
		assert.ok(
			showAt(keeperRepo.dir!, keeperRef, "tests/readings-shared.sha256").equals(ours),
			"pi-cache-keeper's copy",
		);
	});

	test("pi-provimux main and pi-cache-keeper main hold every listed file at its sum, and nothing else", {
		skip,
	}, () => {
		const root = path.join(scratch, "main");
		extractAt(gatewayRepo.dir!, gatewayRef, path.join(root, "ext-gateway"), ["extensions/readings"]);
		extractAt(keeperRepo.dir!, keeperRef, path.join(root, "ext-keeper"), ["readings"]);
		const sides = pairedSides(path.join(root, "ext-gateway"), path.join(root, "ext-keeper"));
		const manifest = loadReadingsManifest();
		assertReadingsMirror(manifest, sides);
		const [gateway, keeper] = sides.map((side) => readingsFiles(side.dir)) as [string[], string[]];
		assert.deepEqual(gateway, [...manifest.keys(), ...PACKAGE_OWN["pi-provimux"]].sort());
		assert.deepEqual(keeper, [...manifest.keys(), ...PACKAGE_OWN["pi-cache-keeper"]].sort());
		assert.ok(manifest.has("profile-evidence.ts"), "profile-evidence.ts is shared");
		console.log(`# main mirror: ${manifest.size} shared readings/ files match the manifest on both sides`);
	});
});
