// Dev-only cross-repo contract check across groundtruth and its sibling repositories.
// Gracefully reports skipped sibling checkouts unless --require-siblings is passed.
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { parseArgs } from "node:util";

const E2E_ROOT = path.resolve(import.meta.dirname, "..");
const GROUNDTRUTH_ROOT = path.resolve(E2E_ROOT, "..");
const DEFAULT_PARENT = path.resolve(GROUNDTRUTH_ROOT, "..");
const SYNC_SCRIPT = path.join(import.meta.dirname, "sync-readings-shared.mjs");
const TSC_BIN = path.join(E2E_ROOT, "node_modules", "typescript", "bin", "tsc");
const NODE_TYPES_ROOT = path.join(E2E_ROOT, "node_modules", "@types");

const SIBLING_ENV = {
	"pi-provimux": "PI_PROVIMUX_REPO",
	"pi-cache-keeper": "PI_CACHE_KEEPER_REPO",
};

const EXAMPLES_PATHS = {
	groundtruth: "test/fixtures/reading-examples.json",
	site: "data/examples/examples.json",
	provimux: "internal/provimux/readings/testdata/examples.json",
	"pi-provimux": "test/fixtures/examples.json",
	"pi-cache-keeper": "tests/fixtures/examples.json",
};

const { values } = parseArgs({
	options: {
		"require-siblings": { type: "boolean", default: false },
		workspace: { type: "string" },
		site: { type: "string" },
		provimux: { type: "string" },
		ppmx: { type: "string" },
		pck: { type: "string" },
		"readings-manifest": { type: "string" },
	},
});

const requireSiblings = values["require-siblings"];
const workspaceDir = values.workspace ? path.resolve(values.workspace) : null;
const explicitDirs = {
	site: values.site,
	provimux: values.provimux,
	"pi-provimux": values.ppmx,
	"pi-cache-keeper": values.pck,
};

function gitOutput(dir, args) {
	return execFileSync("git", ["-C", dir, ...args], {
		encoding: "utf8",
		stdio: ["ignore", "pipe", "pipe"],
		env: { ...process.env, GIT_TERMINAL_PROMPT: "0" },
	}).trim();
}

function inspectRepo(name, dir) {
	const resolved = path.resolve(dir);
	if (!fs.existsSync(resolved)) return { name, dir: null, sha: null, dirty: false, reason: `absent at ${resolved}` };
	try {
		const top = gitOutput(resolved, ["rev-parse", "--show-toplevel"]);
		if (fs.realpathSync(top) !== fs.realpathSync(resolved)) {
			return { name, dir: null, sha: null, dirty: false, reason: `${resolved} is not the root of a git checkout` };
		}
		const sha = gitOutput(resolved, ["rev-parse", "HEAD"]);
		const dirty = gitOutput(resolved, ["status", "--porcelain", "--untracked-files=no"]) !== "";
		return { name, dir: resolved, sha, dirty, reason: null };
	} catch {
		return { name, dir: null, sha: null, dirty: false, reason: `${resolved} is not a git checkout` };
	}
}

function resolveSiblingDir(name) {
	const explicit = explicitDirs[name];
	if (explicit) return path.resolve(explicit);
	if (workspaceDir) return path.join(workspaceDir, name);
	const envVar = SIBLING_ENV[name];
	if (envVar && process.env[envVar]) return path.resolve(process.env[envVar]);
	return path.join(DEFAULT_PARENT, name);
}

const sha256Hex = (buf) => createHash("sha256").update(buf).digest("hex");

const repos = {
	groundtruth: inspectRepo("groundtruth", GROUNDTRUTH_ROOT),
	site: inspectRepo("site", resolveSiblingDir("site")),
	provimux: inspectRepo("provimux", resolveSiblingDir("provimux")),
	"pi-provimux": inspectRepo("pi-provimux", resolveSiblingDir("pi-provimux")),
	"pi-cache-keeper": inspectRepo("pi-cache-keeper", resolveSiblingDir("pi-cache-keeper")),
};

const failures = [];
const skipped = [];
let passed = 0;

function pass(label, detail) {
	passed++;
	console.log(`PASS ${label}: ${detail}`);
}

function fail(label, detail) {
	failures.push(`${label}: ${detail}`);
	console.log(`FAIL ${label}: ${detail}`);
}

function skip(label, reason) {
	skipped.push(`${label}: ${reason}`);
	console.log(`SKIP ${label}: ${reason}`);
}

console.log("Checkouts:");
for (const [name, info] of Object.entries(repos)) {
	if (info.dir) {
		console.log(`  - ${name}: ${info.sha}${info.dirty ? " (dirty)" : ""}`);
	} else {
		console.log(`  - ${name}: ${requireSiblings ? "MISSING" : "skipped"} (${info.reason})`);
		if (requireSiblings && name !== "groundtruth") {
			fail(`sibling:${name}`, `required checkout missing (${info.reason})`);
		}
	}
}

// 1. readings/ shared mirror and manifests
const ppmx = repos["pi-provimux"];
const pck = repos["pi-cache-keeper"];
if (ppmx.dir && pck.dir) {
	const args = [SYNC_SCRIPT, "--check", "--ppmx", ppmx.dir, "--pck", pck.dir];
	if (values["readings-manifest"]) args.push("--manifest", path.resolve(values["readings-manifest"]));
	const res = spawnSync(process.execPath, args, { encoding: "utf8" });
	const output = [res.stdout.trim(), res.stderr.trim()].filter(Boolean).join("\n");
	if (res.status === 0) pass("readings-shared", output || "sync check passed");
	else fail("readings-shared", output || `sync-readings-shared.mjs exited ${res.status ?? res.signal}`);
} else {
	const missing = [ppmx.dir ? null : "pi-provimux", pck.dir ? null : "pi-cache-keeper"].filter(Boolean);
	skip("readings-shared", `requires ${missing.join(" and ")}`);
}

// 2. Five examples.json copies + groundtruth pin metadata
const pinPath = path.join(GROUNDTRUTH_ROOT, "harness", "reading-examples.pin.json");
const gtExamplesPath = path.join(GROUNDTRUTH_ROOT, EXAMPLES_PATHS.groundtruth);
let gtRaw = null;
try {
	const pin = JSON.parse(fs.readFileSync(pinPath, "utf8"));
	gtRaw = fs.readFileSync(gtExamplesPath);
	const actualSha = sha256Hex(gtRaw);
	const doc = JSON.parse(gtRaw.toString("utf8"));
	const pinProblems = [];
	if (actualSha !== pin.sha256) pinProblems.push(`sha256 ${actualSha} != pin ${pin.sha256}`);
	if (gtRaw.length !== pin.bytes) pinProblems.push(`bytes ${gtRaw.length} != pin ${pin.bytes}`);
	if (doc.contract_version !== pin.contract_version) {
		pinProblems.push(`contract_version ${doc.contract_version} != pin ${pin.contract_version}`);
	}
	if (doc.dataset_version !== pin.dataset_version) {
		pinProblems.push(`dataset_version ${doc.dataset_version} != pin ${pin.dataset_version}`);
	}
	if (doc.generated_at !== pin.generated_at) {
		pinProblems.push(`generated_at ${doc.generated_at} != pin ${pin.generated_at}`);
	}
	const actualCases = Array.isArray(doc.cases) ? doc.cases.length : -1;
	if (actualCases !== pin.cases) pinProblems.push(`cases ${actualCases} != pin ${pin.cases}`);
	if (pinProblems.length > 0) {
		fail("examples:groundtruth", pinProblems.join("; "));
	} else {
		pass(
			"examples:groundtruth",
			`${EXAMPLES_PATHS.groundtruth} matches pin (${actualCases} cases, ${gtRaw.length} bytes, sha256 ${actualSha})`,
		);
	}
} catch (error) {
	fail("examples:groundtruth", error instanceof Error ? error.message : String(error));
}

for (const name of ["site", "provimux", "pi-provimux", "pi-cache-keeper"]) {
	const repo = repos[name];
	const rel = EXAMPLES_PATHS[name];
	if (!repo.dir) {
		skip(`examples:${name}`, repo.reason);
		continue;
	}
	const full = path.join(repo.dir, rel);
	if (!fs.existsSync(full)) {
		fail(`examples:${name}`, `missing ${rel}`);
		continue;
	}
	if (!gtRaw) {
		fail(`examples:${name}`, "cannot compare without readable groundtruth reading-examples.json");
		continue;
	}
	const raw = fs.readFileSync(full);
	const actualSha = sha256Hex(raw);
	const gtSha = sha256Hex(gtRaw);
	if (!raw.equals(gtRaw)) {
		fail(`examples:${name}`, `${rel} differs from groundtruth copy (sha256 ${actualSha} != ${gtSha})`);
	} else {
		pass(`examples:${name}`, `${rel} byte-identical (sha256 ${actualSha})`);
	}
}

// 3. TypeScript directional assignability probe for provimux:bridge:v5
if (ppmx.dir && pck.dir) {
	const hostContract = path.join(ppmx.dir, "extensions", "bridge-contract.ts");
	const keeperSrcContract = path.join(pck.dir, "src", "bridge-contract.ts");
	const keeperRootContract = path.join(pck.dir, "bridge-contract.ts");
	const keeperContractRel = fs.existsSync(keeperSrcContract)
		? "src/bridge-contract.ts"
		: fs.existsSync(keeperRootContract)
			? "bridge-contract.ts"
			: null;
	const missingFiles = [
		...(fs.existsSync(hostContract) ? [] : [hostContract]),
		...(keeperContractRel ? [] : [`${keeperSrcContract} (or ${keeperRootContract})`]),
	];
	if (missingFiles.length > 0) {
		fail("bridge:v5", `missing contract file(s): ${missingFiles.join(", ")}`);
	} else if (!fs.existsSync(TSC_BIN)) {
		fail("bridge:v5", `TypeScript compiler not found at ${TSC_BIN} (run npm ci in e2e/)`);
	} else {
		const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "gt-bridge-probe-"));
		try {
			fs.symlinkSync(path.join(E2E_ROOT, "node_modules"), path.join(tmpDir, "node_modules"), "dir");
			fs.symlinkSync(ppmx.dir, path.join(tmpDir, "ppmx"), "dir");
			fs.symlinkSync(pck.dir, path.join(tmpDir, "pck"), "dir");
			const probeSource = `import type * as Host from "./ppmx/extensions/bridge-contract.ts";
import type * as Keeper from "./pck/${keeperContractRel}";

type Assert<T extends true> = T;
type Exact<A, B> = [A] extends [B] ? ([B] extends [A] ? true : false) : false;

// Channel and version literals match identically in both contracts.
type _Channel = Assert<Exact<typeof Host.PROVIMUX_BRIDGE_CHANNEL, typeof Keeper.PROVIMUX_BRIDGE_CHANNEL>>;
type _Version = Assert<Exact<typeof Host.PROVIMUX_BRIDGE_VERSION, typeof Keeper.PROVIMUX_BRIDGE_VERSION>>;

// 1. Host bridge object -> Keeper consumer.
declare const hostBridge: Host.ProvimuxBridgeV5;
const _hostBridge: Keeper.ProvimuxBridgeV5 = hostBridge;

// 2. Host confirmed turn outcomes -> Keeper listener.
declare const confirmedOutcome: Host.ConfirmedTurnOutcomeEvent;
const _confirmedOutcome: Keeper.ConfirmedTurnOutcomeEvent = confirmedOutcome;

// 3. Host Keeper turn outcomes -> Keeper listener.
declare const keeperOutcome: Host.KeeperTurnOutcome;
const _keeperOutcome: Keeper.KeeperTurnOutcome = keeperOutcome;

// 4. Keeper discovery message -> Host events handler.
declare const discoverMessage: Extract<Keeper.ProvimuxBridgeMessage, { kind: "discover" }>;
const _discoverMessage: Extract<Host.ProvimuxBridgeMessage, { kind: "discover" }> = discoverMessage;

// 5. Host ready message -> Keeper events handler.
declare const readyMessage: Extract<Host.ProvimuxBridgeMessage, { kind: "ready" }>;
const _readyMessage: Extract<Keeper.ProvimuxBridgeMessage, { kind: "ready" }> = readyMessage;

export { _discoverMessage, _hostBridge, _confirmedOutcome, _keeperOutcome, _readyMessage };
export type { _Channel, _Version };
`;
			const tsconfig = {
				compilerOptions: {
					target: "ES2024",
					module: "NodeNext",
					moduleResolution: "NodeNext",
					allowImportingTsExtensions: true,
					erasableSyntaxOnly: true,
					verbatimModuleSyntax: true,
					strict: true,
					skipLibCheck: true,
					noEmit: true,
					preserveSymlinks: true,
					types: ["node"],
					typeRoots: [NODE_TYPES_ROOT],
				},
				files: ["probe.mts"],
			};
			fs.writeFileSync(path.join(tmpDir, "probe.mts"), probeSource);
			fs.writeFileSync(path.join(tmpDir, "tsconfig.json"), `${JSON.stringify(tsconfig, null, 2)}\n`);
			const res = spawnSync(process.execPath, [TSC_BIN, "-p", path.join(tmpDir, "tsconfig.json"), "--noEmit"], {
				encoding: "utf8",
			});
			const output = [res.stdout.trim(), res.stderr.trim()].filter(Boolean).join("\n");
			if (res.status === 0) {
				pass("bridge:v5", "all 5 directional assignability checks and channel/version literals passed");
			} else {
				fail("bridge:v5", output || `tsc exited ${res.status ?? res.signal}`);
			}
		} finally {
			fs.rmSync(tmpDir, { recursive: true, force: true });
		}
	}
} else {
	const missing = [ppmx.dir ? null : "pi-provimux", pck.dir ? null : "pi-cache-keeper"].filter(Boolean);
	skip("bridge:v5", `requires ${missing.join(" and ")}`);
}

console.log(`Summary: ${passed} passed, ${failures.length} failed, ${skipped.length} skipped`);
if (failures.length > 0) {
	process.exitCode = 1;
}
