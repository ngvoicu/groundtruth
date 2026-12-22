import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import dns from "node:dns/promises";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import tls from "node:tls";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { buildDefaultClaudePool, startProvimuxProcess } from "../src/fixtures/provimux-proc.ts";
import { resolveArtifacts } from "../src/harness/pi-session.ts";
import {
	assertInsideContainer,
	createSandbox,
	getPdevSource,
	PROVIDERS_DEV_HOST,
	resolvePreloadPath,
	VENDOR_HOSTS,
} from "../src/harness/sandbox.ts";

const execFileAsync = promisify(execFile);
const HERE = path.dirname(fileURLToPath(import.meta.url));
const PACK_MODULE_PATH = path.resolve(HERE, "../src/harness/pack.ts");
const PI_SESSION_MODULE_PATH = path.resolve(HERE, "../src/harness/pi-session.ts");
const isLive = (process.env.PDEV_SOURCE ?? "local") === "live";

const FLAGSHIP_SHARDS = [
	"anthropic",
	"claude-subscription",
	"openai",
	"openai-codex",
	"openrouter",
	"google",
	"vercel",
	"devin",
] as const;

const BLOCKED_EXTERNAL_HOSTS = ["registry.npmjs.org", "raw.githubusercontent.com", "models.router-for.me"] as const;

const UPDATER_HOST_PATTERNS = [
	"registry.npmjs.org",
	"antigravity-hub-auto-updater",
	"raw.githubusercontent.com",
	"models.router-for.me",
] as const;

const UPDATER_SUCCESS_PATTERNS = [
	/fetched latest antigravity version/i,
	/updated grok cli client version from npm/i,
	/completed from https?:\/\/raw\.githubusercontent\.com/i,
	/completed from https?:\/\/models\.router-for\.me/i,
] as const;

function isLoopbackIp(ip: string): boolean {
	const lower = ip.toLowerCase();
	return lower === "::1" || lower.startsWith("127.") || lower.startsWith("::ffff:127.");
}

test("[PSE-11] live https://providers.dev/api/v3 $0 canary: ETag/304, /api/v2 gone, strict parse in provimux + both Pi extensions, 0 non-loopback vendor connects", {
	skip: !isLive ? "skipped unless PDEV_SOURCE=live (use npm run test:live-site)" : false,
}, async () => {
	assertInsideContainer();
	assert.equal(getPdevSource(), "live");

	// 1. All 9 vendor LLM hosts MUST still resolve strictly to 127.0.0.1!
	assert.equal(VENDOR_HOSTS.length, 9);
	for (const host of VENDOR_HOSTS) {
		const resolved = await dns.lookup(host, { all: true });
		assert.ok(resolved.length > 0, `expected DNS entry for vendor host ${host}`);
		for (const entry of resolved) {
			assert.equal(entry.address, "127.0.0.1", `vendor host ${host} must resolve to 127.0.0.1, got ${entry.address}`);
		}
	}

	// Confirm providers.dev resolves to live (non-loopback) IP in live canary mode
	const liveResolved = await dns.lookup(PROVIDERS_DEV_HOST, { all: true });
	assert.ok(
		liveResolved.some((e) => !isLoopbackIp(e.address)),
		`expected ${PROVIDERS_DEV_HOST} to resolve to a live IP, got ${JSON.stringify(liveResolved)}`,
	);

	// 1b. Confirm external DNS is disabled (--dns 127.0.0.1) so neither Go provimux nor Node
	//     can resolve non-providers.dev external hosts (e.g. background updaters).
	const resolvLines = fs
		.readFileSync("/etc/resolv.conf", "utf8")
		.split(/\r?\n/)
		.map((line) => line.trim())
		.filter((line) => line.startsWith("nameserver"));
	assert.ok(resolvLines.length >= 1, "expected at least one nameserver entry in /etc/resolv.conf");
	for (const line of resolvLines) {
		const parts = line.split(/\s+/);
		assert.equal(parts[1], "127.0.0.1", `expected --dns 127.0.0.1 confinement in /etc/resolv.conf, got: ${line}`);
	}
	for (const host of BLOCKED_EXTERNAL_HOSTS) {
		await assert.rejects(
			() => dns.lookup(host, { all: true }),
			(err: NodeJS.ErrnoException) =>
				err instanceof Error &&
				typeof err.code === "string" &&
				["EAI_AGAIN", "ENOTFOUND", "ECONNREFUSED", "EAI_FAIL", "EAI_NONAME"].includes(err.code),
			`expected non-providers.dev DNS lookup for ${host} to fail under --dns 127.0.0.1`,
		);
	}

	const sandbox = createSandbox("pi-e2e-live-canary-");
	try {
		const artifacts = resolveArtifacts({ requireSite: false });
		const localCaPem = fs.readFileSync(path.join(artifacts.certDir, "ca.pem"), "utf8");
		// Combine Node's bundled Mozilla root CAs with our ephemeral local CA so unmodified Go provimux
		// trusts live https://providers.dev in node:26-slim (which has no /etc/ssl/certs bundle).
		const combinedCaPath = path.join(sandbox.workDir, "combined-ca.pem");
		fs.writeFileSync(combinedCaPath, `${tls.rootCertificates.join("\n")}\n${localCaPem}\n`, { mode: 0o644 });

		// 2. Boot unmodified real provimux against live https://providers.dev/api/v3
		const clientKey = ["pmx", "e2e", "live", "canary01"].join("-");
		const pool = buildDefaultClaudePool({
			upstreamModel: "claude-sonnet-5-5",
			singleAlias: "e2e-sonnet",
		});
		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			clientApiKeys: [clientKey],
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
			readyTimeoutMs: 30_000,
			extraEnv: { SSL_CERT_FILE: combinedCaPath },
		});
		sandbox.onCleanup(() => pmx.stop());

		const lists = await pmx.getModelLists();
		assert.equal(lists.status, 200);
		assert.equal(lists.json?.readings?.state, "held", `expected readings.state=held: ${lists.body}`);
		assert.equal(
			lists.json?.readings?.last_failure ?? null,
			null,
			`expected readings.last_failure=null: ${JSON.stringify(lists.json?.readings?.last_failure)}`,
		);
		const pmxDatasetVersion = String(lists.json?.readings?.dataset_version ?? "");
		assert.ok(pmxDatasetVersion.length > 0, "expected non-empty provimux readings dataset_version");

		// 3. Run all Node fetches + unpacked pi-provimux & pi-cache-keeper strict parses + paired Pi session
		//    under `--import preload.mjs` so every single TCP socket connect is enforced & recorded!
		const netLogPath = path.join(sandbox.workDir, "live-net-connects.jsonl");
		const workerScript = `
				import assert from "node:assert/strict";
				import fs from "node:fs";
				import path from "node:path";
				import { loadExtensionModule } from ${JSON.stringify(PACK_MODULE_PATH)};
				import {
					bootPiSession,
					createBridgeObserver,
					unpackAndLoadExtensions,
					writePiSettings,
					writeProvimuxConfig,
				} from ${JSON.stringify(PI_SESSION_MODULE_PATH)};

				const shards = ${JSON.stringify(FLAGSHIP_SHARDS)};
				const workRoot = ${JSON.stringify(sandbox.makeSubdir("worker"))};
				const pmxBaseUrl = ${JSON.stringify(pmx.baseUrl)};
				const clientKey = ${JSON.stringify(clientKey)};

				// 3a. Live /api/v3/meta + ETag/304 revalidation
				const metaRes = await fetch("https://providers.dev/api/v3/meta", {
					headers: { Accept: "application/json" },
				});
				assert.equal(metaRes.status, 200, "expected HTTP 200 from live /api/v3/meta");
				const etag = metaRes.headers.get("etag");
				assert.ok(etag && etag.length > 0, "expected ETag header from live /api/v3/meta");
				const metaJson = await metaRes.json();
				assert.equal(metaJson.contract_version, 3);
				assert.ok(typeof metaJson.dataset_version === "string" && metaJson.dataset_version.length > 0);

				const revalRes = await fetch("https://providers.dev/api/v3/meta", {
					headers: { Accept: "application/json", "If-None-Match": etag },
				});
				assert.equal(revalRes.status, 304, "expected HTTP 304 on live /api/v3/meta revalidation");
				await revalRes.body?.cancel();

				// The v2 API is gone: every /api/v2 path answers 404
				for (const gone of ["/api/v2/meta", "/api/v2/readings/anthropic"]) {
					const res = await fetch("https://providers.dev" + gone, { headers: { Accept: "application/json" } });
					assert.equal(res.status, 404, "expected HTTP 404 from live " + gone);
					await res.body?.cancel();
				}

				// 3b. Strict parse of live flagship shards in unpacked pi-provimux & pi-cache-keeper
				const ext = await unpackAndLoadExtensions(path.join(workRoot, "ext"));
				const gwReadings = await loadExtensionModule(path.join(ext.gateway.dir, "extensions", "readings", "index.ts"));
				const pkReadings = await loadExtensionModule(path.join(ext.keeper.dir, "readings", "index.ts"));

				const gwDir = path.join(workRoot, "rc-gw");
				const pkDir = path.join(workRoot, "rc-pk");
				fs.mkdirSync(gwDir, { recursive: true, mode: 0o700 });
				fs.mkdirSync(pkDir, { recursive: true, mode: 0o700 });

				const gwWarnings = [];
				const pkWarnings = [];
				const gwCat = await new gwReadings.mod.ReadingsClient({
					agentDir: gwDir,
					onWarning: (m) => gwWarnings.push(m),
				}).ensureProviders(shards);
				const pkCat = await new pkReadings.mod.ReadingsClient({
					agentDir: pkDir,
					onWarning: (m) => pkWarnings.push(m),
				}).ensureProviders(shards);

				assert.deepEqual(gwWarnings, [], "pi-provimux warnings: " + gwWarnings.join("; "));
				assert.deepEqual(pkWarnings, [], "pi-cache-keeper warnings: " + pkWarnings.join("; "));
				for (const s of shards) {
					assert.equal(gwCat.hasProvider(s), true, "pi-provimux missing live shard " + s);
					assert.equal(pkCat.hasProvider(s), true, "pi-cache-keeper missing live shard " + s);
				}

				// 3c. Paired Pi 1.11.0 session against real provimux + live providers.dev (0 paid LLM calls!)
				const pairedDir = path.join(workRoot, "agent-paired");
				const pairedCwd = path.join(workRoot, "cwd");
				writeProvimuxConfig(pairedDir, { baseUrl: pmxBaseUrl, apiKey: clientKey });
				writePiSettings(pairedDir, {
					cacheWarming: "off",
					cacheKeeper: { cacheRetention: "long", modelData: true, keepWarmMinutes: 0 },
				});
				const observer = createBridgeObserver({ agentDir: pairedDir });
				const booted = await bootPiSession({
					cwd: pairedCwd,
					agentDir: pairedDir,
					hasUI: true,
					extensionFactories: [
						ext.createProvimuxExtension({ agentDir: pairedDir }),
						ext.createCacheKeeperExtension({ agentDir: pairedDir }),
						observer.factory,
					],
				});
				const pairedVersion = observer.getBridge()?.getReadingsCatalog()?.snapshot?.dataset_version ?? null;
				await booted.shutdown();

				console.log(JSON.stringify({
					metaVersion: metaJson.dataset_version,
					etag,
					gwVersion: gwCat.snapshot?.dataset_version ?? null,
					pkVersion: pkCat.snapshot?.dataset_version ?? null,
					pairedVersion,
					shardCount: shards.length,
				}));
			`;

		const { stdout } = await execFileAsync(
			process.execPath,
			["--import", resolvePreloadPath(), "--input-type=module", "-e", workerScript],
			{
				env: sandbox.childEnv({
					PDEV_SOURCE: "live",
					PI_E2E_NET_LOG: netLogPath,
					SSL_CERT_FILE: combinedCaPath,
				}),
				timeout: 45_000,
			},
		);

		const lines = stdout.trim().split(/\r?\n/).filter(Boolean);
		const summary = JSON.parse(lines[lines.length - 1]!) as {
			metaVersion: string;
			etag: string;
			gwVersion: string | null;
			pkVersion: string | null;
			pairedVersion: string | null;
			shardCount: number;
		};

		assert.equal(summary.gwVersion, summary.metaVersion, "pi-provimux dataset_version must match live meta");
		assert.equal(summary.pkVersion, summary.metaVersion, "pi-cache-keeper dataset_version must match live meta");
		assert.equal(summary.pairedVersion, summary.metaVersion, "paired Pi dataset_version must match live meta");
		assert.equal(pmxDatasetVersion, summary.metaVersion, "provimux dataset_version must match live meta");

		// 4. Inspect preload.mjs net connect log: 0 denied, 0 non-loopback vendor connects!
		const netEvents = fs
			.readFileSync(netLogPath, "utf8")
			.trim()
			.split(/\r?\n/)
			.filter(Boolean)
			.map(
				(l) =>
					JSON.parse(l) as {
						kind: string;
						allowed: boolean;
						host: string | null;
						ip: string | null;
						servername?: string | null;
						reason: string;
					},
			);

		const denied = netEvents.filter((e) => !e.allowed);
		assert.deepEqual(denied, [], `preload.mjs recorded denied connects: ${JSON.stringify(denied)}`);

		const livePdev = netEvents.filter((e) => e.reason === "live-providers-dev");
		assert.ok(livePdev.length >= 1, "expected at least one recorded live connect to providers.dev");

		const vendorNonLoopback = netEvents.filter((e) => {
			if (e.kind !== "tcp") return false;
			if (e.reason === "live-providers-dev") return false;
			if (e.reason === "loopback-ip" || e.reason === "mapped-loopback-host") return false;
			return true;
		});
		assert.deepEqual(
			vendorNonLoopback,
			[],
			`expected 0 non-loopback vendor connects, found: ${JSON.stringify(vendorNonLoopback)}`,
		);

		const anyVendorHostHit = netEvents.filter(
			(e) =>
				(typeof e.host === "string" && (VENDOR_HOSTS as readonly string[]).includes(e.host.toLowerCase())) ||
				(typeof e.servername === "string" && (VENDOR_HOSTS as readonly string[]).includes(e.servername.toLowerCase())),
		);
		assert.deepEqual(
			anyVendorHostHit,
			[],
			`live canary must make 0 vendor LLM calls: ${JSON.stringify(anyVendorHostHit)}`,
		);

		// 5. Inspect real provimux Go child logs: confirm background updaters never reached external hosts.
		const pmxLogLines = pmx.getLogs().split(/\r?\n/).filter(Boolean);
		for (const pattern of UPDATER_SUCCESS_PATTERNS) {
			const hit = pmxLogLines.find((line) => pattern.test(line));
			assert.equal(hit, undefined, `provimux background updater succeeded unexpectedly: ${hit}`);
		}
		const updaterHostLines = pmxLogLines.filter((line) => {
			const lower = line.toLowerCase();
			return UPDATER_HOST_PATTERNS.some((host) => lower.includes(host));
		});
		for (const line of updaterHostLines) {
			assert.match(
				line,
				/connection refused|no such host|server misbehaving|127\.0\.0\.1:53|dial udp|failed to (?:fetch|refresh)|fetch failed/i,
				`expected provimux updater log line to reflect blocked DNS lookup, got: ${line}`,
			);
		}
	} finally {
		await sandbox.dispose();
	}
});
