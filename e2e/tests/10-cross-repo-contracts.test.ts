/**
 * Host, no Docker: cross-repo contract checks (`scripts/check-contracts.mjs`).
 *
 * Verifies standalone behavior (groundtruth pin checked, absent siblings skipped cleanly),
 * `--require-siblings` failure when siblings are missing, and a synthetic 4-sibling git workspace
 * covering `sync-readings-shared.mjs --check`, all 5 `examples.json` copies, and the directional
 * TypeScript assignability probe for `provimux:bridge:v5`.
 *
 *     node --test tests/10-cross-repo-contracts.test.ts
 */
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, describe, test } from "node:test";
import { fileURLToPath } from "node:url";
import { resolveKeeperModule } from "../src/harness/pack.ts";
import { formatReadingsManifest } from "../src/harness/readings-manifest.ts";

const scriptPath = fileURLToPath(new URL("../scripts/check-contracts.mjs", import.meta.url));
const groundtruthRoot = fileURLToPath(new URL("../..", import.meta.url));
const gtExamplesPath = path.join(groundtruthRoot, "test", "fixtures", "reading-examples.json");
const skip = fs.existsSync(scriptPath) ? undefined : "scripts/check-contracts.mjs is absent";

const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "gt-cross-repo-contracts-"));
after(() => fs.rmSync(scratch, { recursive: true, force: true }));
let built = 0;

function initGitRepo(dir: string): string {
	fs.mkdirSync(dir, { recursive: true });
	const run = (args: string[]) =>
		execFileSync("git", ["-C", dir, ...args], { stdio: ["ignore", "pipe", "pipe"], encoding: "utf8" }).trim();
	const authorEmail = ["test", "synth.invalid"].join("@");
	run(["init", "-q"]);
	run(["config", "user.name", "Contract Test"]);
	run(["config", "user.email", authorEmail]);
	run(["add", "."]);
	run(["commit", "-q", "-m", "init"]);
	return run(["rev-parse", "HEAD"]);
}

function writeFile(file: string, content: string | Buffer): void {
	fs.mkdirSync(path.dirname(file), { recursive: true });
	fs.writeFileSync(file, content);
}

const HOST_CONTRACT = `import type { Api } from "@earendil-works/pi-ai";
export type { Api };
export const PROVIMUX_BRIDGE_CHANNEL = "provimux:bridge:v5" as const;
export const PROVIMUX_BRIDGE_VERSION = 5 as const;
export interface ConfirmedTurnOutcomeEvent { readonly providerId: "provimux"; readonly kind: "attributed"; }
export interface KeeperTurnOutcome { readonly providerId: "provimux"; readonly kind: "unattributed"; }
export interface ProvimuxBridgeV5 {
	readonly version: typeof PROVIMUX_BRIDGE_VERSION;
	readonly providerId: "provimux";
	onConfirmedTurnOutcome(listener: (event: ConfirmedTurnOutcomeEvent) => void): () => void;
	registerKeeperFetch(fn: typeof fetch, onOutcome?: (outcome: KeeperTurnOutcome) => void): () => void;
}
export type ProvimuxBridgeMessage =
	| { readonly kind: "discover"; readonly version: 5; readonly reply: (bridge: ProvimuxBridgeV5) => void }
	| { readonly kind: "ready"; readonly version: 5; readonly bridge: ProvimuxBridgeV5 };
`;

const KEEPER_CONTRACT = `export const PROVIMUX_BRIDGE_CHANNEL = "provimux:bridge:v5" as const;
export const PROVIMUX_BRIDGE_VERSION = 5 as const;
export interface ConfirmedTurnOutcomeEvent { readonly providerId: string; readonly kind: "attributed"; }
export interface KeeperTurnOutcome { readonly providerId: string; readonly kind: "unattributed"; }
export interface ProvimuxBridgeV5 {
	readonly version: typeof PROVIMUX_BRIDGE_VERSION;
	readonly providerId: string;
	onConfirmedTurnOutcome(listener: (event: ConfirmedTurnOutcomeEvent) => void): () => void;
	registerKeeperFetch(fn: typeof fetch, onOutcome?: (outcome: KeeperTurnOutcome) => void): () => void;
}
export type ProvimuxBridgeMessage =
	| { readonly kind: "discover"; readonly version: 5; readonly reply: (bridge: ProvimuxBridgeV5) => void }
	| { readonly kind: "ready"; readonly version: 5; readonly bridge: ProvimuxBridgeV5 };
`;

function createWorkspace(opts: { keeperContractLayout?: "src" | "root" | "none" } = {}): {
	dir: string;
	manifest: string;
	shas: Record<string, string>;
	dirs: { site: string; provimux: string; ppmx: string; pck: string };
} {
	const dir = path.join(scratch, `ws-${++built}`);
	const site = path.join(dir, "site");
	const provimux = path.join(dir, "provimux");
	const ppmx = path.join(dir, "pi-provimux");
	const pck = path.join(dir, "pi-cache-keeper");
	const examplesBytes = fs.readFileSync(gtExamplesPath);

	writeFile(path.join(site, "data/examples/examples.json"), examplesBytes);
	writeFile(path.join(provimux, "internal/provimux/readings/testdata/examples.json"), examplesBytes);
	writeFile(path.join(ppmx, "test/fixtures/examples.json"), examplesBytes);
	writeFile(path.join(pck, "tests/fixtures/examples.json"), examplesBytes);

	const sharedBody = "export const shared = 1;\n";
	writeFile(path.join(ppmx, "extensions/readings/types.ts"), sharedBody);
	writeFile(path.join(ppmx, "extensions/readings/identity.ts"), 'export const id = "gateway";\n');
	writeFile(path.join(ppmx, "extensions/readings/fallback.ts"), "export const mirror = true;\n");
	writeFile(path.join(pck, "readings/types.ts"), sharedBody);
	writeFile(path.join(pck, "readings/identity.ts"), 'export const id = "keeper";\n');

	const manifest = path.join(dir, "readings-shared.sha256");
	const manifestText = formatReadingsManifest(path.join(ppmx, "extensions/readings"), ["types.ts"]);
	writeFile(manifest, manifestText);
	writeFile(path.join(ppmx, "test/readings-shared.sha256"), manifestText);
	writeFile(path.join(pck, "tests/readings-shared.sha256"), manifestText);

	writeFile(path.join(ppmx, "package.json"), `${JSON.stringify({ type: "module" })}\n`);
	writeFile(path.join(ppmx, "extensions/bridge-contract.ts"), HOST_CONTRACT);
	writeFile(path.join(pck, "package.json"), `${JSON.stringify({ type: "module" })}\n`);
	const layout = opts.keeperContractLayout ?? "src";
	if (layout === "src") writeFile(path.join(pck, "src/bridge-contract.ts"), KEEPER_CONTRACT);
	else if (layout === "root") writeFile(path.join(pck, "bridge-contract.ts"), KEEPER_CONTRACT);

	const shas = {
		site: initGitRepo(site),
		provimux: initGitRepo(provimux),
		"pi-provimux": initGitRepo(ppmx),
		"pi-cache-keeper": initGitRepo(pck),
	};
	return { dir, manifest, shas, dirs: { site, provimux, ppmx, pck } };
}

function runContracts(args: string[]) {
	return spawnSync(process.execPath, [scriptPath, ...args], { encoding: "utf8" });
}

describe("check-contracts.mjs", () => {
	test("standalone mode checks groundtruth pin and gracefully skips missing siblings", { skip }, () => {
		const empty = path.join(scratch, `empty-${++built}`);
		fs.mkdirSync(empty, { recursive: true });
		const res = runContracts(["--workspace", empty]);
		assert.equal(res.status, 0, res.stdout + res.stderr);
		assert.match(res.stdout, /PASS examples:groundtruth:/);
		assert.match(res.stdout, /SKIP readings-shared:/);
		assert.match(res.stdout, /SKIP bridge:v5:/);
		for (const name of ["site", "provimux", "pi-provimux", "pi-cache-keeper"]) {
			assert.match(res.stdout, new RegExp(`- ${name}: skipped \\(`));
		}
		assert.match(res.stdout, /Summary: 1 passed, 0 failed, 6 skipped/);
	});

	test("--require-siblings exits nonzero naming every missing checkout", { skip }, () => {
		const empty = path.join(scratch, `empty-req-${++built}`);
		fs.mkdirSync(empty, { recursive: true });
		const res = runContracts(["--workspace", empty, "--require-siblings"]);
		assert.notEqual(res.status, 0);
		for (const name of ["site", "provimux", "pi-provimux", "pi-cache-keeper"]) {
			assert.match(res.stdout, new RegExp(`FAIL sibling:${name}: required checkout missing`));
		}
		assert.match(res.stdout, /Summary: 1 passed, 4 failed, 6 skipped/);
	});

	test("passes on a complete synthetic workspace and prints exact checkout SHAs", { skip }, () => {
		const ws = createWorkspace();
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.equal(res.status, 0, res.stdout + res.stderr);
		for (const [name, sha] of Object.entries(ws.shas)) {
			assert.ok(res.stdout.includes(`- ${name}: ${sha}`), `expected ${name}: ${sha} in:\n${res.stdout}`);
		}
		assert.match(res.stdout, /PASS readings-shared:/);
		assert.match(res.stdout, /PASS bridge:v5:/);
		assert.match(res.stdout, /Summary: 7 passed, 0 failed, 0 skipped/);
	});

	test("fails on mismatched examples.json copy in a sibling repo", { skip }, () => {
		const ws = createWorkspace();
		writeFile(path.join(ws.dirs.provimux, "internal/provimux/readings/testdata/examples.json"), "{}\n");
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.notEqual(res.status, 0);
		assert.match(res.stdout, /FAIL examples:provimux: internal\/provimux\/readings\/testdata\/examples\.json differs/);
	});

	test("fails on an incompatible bridge:v5 direction via tsc --noEmit", { skip }, () => {
		const ws = createWorkspace();
		writeFile(
			path.join(ws.dirs.ppmx, "extensions/bridge-contract.ts"),
			HOST_CONTRACT.replace('readonly kind: "attributed";', 'readonly kind: "renamed";'),
		);
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.notEqual(res.status, 0);
		assert.match(res.stdout, /FAIL bridge:v5:/);
		assert.match(res.stdout, /TS2322/);
		assert.match(res.stdout, /renamed/);
		assert.match(res.stdout, /Summary: 6 passed, 1 failed, 0 skipped/);
	});

	test("passes with legacy root bridge-contract.ts fallback when src/bridge-contract.ts is absent", { skip }, () => {
		const ws = createWorkspace({ keeperContractLayout: "root" });
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.equal(res.status, 0, res.stdout + res.stderr);
		assert.match(res.stdout, /PASS bridge:v5:/);
		assert.match(res.stdout, /Summary: 7 passed, 0 failed, 0 skipped/);
	});

	test("prefers src/bridge-contract.ts over legacy root bridge-contract.ts when both exist", { skip }, () => {
		const ws = createWorkspace({ keeperContractLayout: "src" });
		writeFile(
			path.join(ws.dirs.pck, "bridge-contract.ts"),
			KEEPER_CONTRACT.replace('readonly kind: "attributed";', 'readonly kind: "legacy-broken";'),
		);
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.equal(res.status, 0, res.stdout + res.stderr);
		assert.match(res.stdout, /PASS bridge:v5:/);
		assert.match(res.stdout, /Summary: 7 passed, 0 failed, 0 skipped/);
	});

	test("fails closed when both src/bridge-contract.ts and root bridge-contract.ts are missing", { skip }, () => {
		const ws = createWorkspace({ keeperContractLayout: "none" });
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.notEqual(res.status, 0);
		assert.match(res.stdout, /FAIL bridge:v5: missing contract file\(s\):/);
		const expectedDetail = `${path.join(ws.dirs.pck, "src", "bridge-contract.ts")} (or ${path.join(ws.dirs.pck, "bridge-contract.ts")})`;
		assert.ok(res.stdout.includes(expectedDetail), `expected ${expectedDetail} in:\n${res.stdout}`);
		assert.match(res.stdout, /Summary: 6 passed, 1 failed, 0 skipped/);
	});

	test("fails on a stray .ts file inside readings/ naming its exact path", { skip }, () => {
		const ws = createWorkspace();
		const stray = path.join(ws.dirs.ppmx, "extensions/readings/stray.ts");
		writeFile(stray, "export const stray = true;\n");
		const res = runContracts(["--workspace", ws.dir, "--require-siblings", "--readings-manifest", ws.manifest]);
		assert.notEqual(res.status, 0);
		assert.match(res.stdout, /FAIL readings-shared:/);
		assert.ok(res.stdout.includes(stray), `expected ${stray} in:\n${res.stdout}`);
		assert.match(res.stdout, /Summary: 6 passed, 1 failed, 0 skipped/);
	});
});

describe("resolveKeeperModule", () => {
	test("prefers src/<file>, falls back to root <file>, and fails closed when absent", () => {
		const keeperDir = path.join(scratch, `keeper-layout-${++built}`);
		writeFile(path.join(keeperDir, "src/dispatch.ts"), "export const layout = 'src';\n");
		writeFile(path.join(keeperDir, "dispatch.ts"), "export const layout = 'root';\n");
		writeFile(path.join(keeperDir, "legacy-only.ts"), "export const layout = 'legacy';\n");

		assert.equal(resolveKeeperModule(keeperDir, "dispatch.ts"), path.join(keeperDir, "src", "dispatch.ts"));
		assert.equal(resolveKeeperModule(keeperDir, "legacy-only.ts"), path.join(keeperDir, "legacy-only.ts"));

		assert.throws(
			() => resolveKeeperModule(keeperDir, "missing.ts"),
			(err: unknown) =>
				err instanceof Error &&
				err.message.includes(path.join(keeperDir, "src", "missing.ts")) &&
				err.message.includes(path.join(keeperDir, "missing.ts")),
		);
	});
});
