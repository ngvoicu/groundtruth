import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import fs from "node:fs";
import http2 from "node:http2";
import https from "node:https";
import net from "node:net";
import path from "node:path";
import { test } from "node:test";
import tls from "node:tls";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import zlib from "node:zlib";
import WebSocket from "ws";
import { buildDefaultClaudePool, parseSseStream, startProvimuxProcess } from "../src/fixtures/provimux-proc.ts";
import { startSiteProcess } from "../src/fixtures/site-proc.ts";
import { startTlsFake } from "../src/fixtures/tls-fake.ts";
import {
	loadExtensionFactory,
	resolvePiCliPath,
	unpackExtensionArtifact,
	writePiPackagesSettings,
} from "../src/harness/pack.ts";
import {
	allocatePort,
	assertAllowedPort,
	assertInsideContainer,
	assertNoForbiddenStateOverlap,
	buildChildEnv,
	CONTAINER_SENTINEL_ENV,
	createSandbox,
	releasePort,
	resolvePreloadPath,
	SandboxViolationError,
	verifyZeroEgress,
} from "../src/harness/sandbox.ts";

const execFileAsync = promisify(execFile);
const HERE = path.dirname(fileURLToPath(import.meta.url));
const SANDBOX_MODULE_PATH = path.resolve(HERE, "../src/harness/sandbox.ts");
const CA_PEM_PATH = path.join(process.env.E2E_CERT_DIR ?? "/certs", "ca.pem");

function flipBase32Marker(marker: string): string {
	const last = marker[marker.length - 1];
	return `${marker.slice(0, -1)}${last === "a" ? "b" : "a"}`;
}

function h2Get(
	authority: string,
	reqPath: string,
	ca: Buffer,
	extraHeaders: Record<string, string> = {},
): Promise<{ status: number; alpn: string | null; headers: http2.IncomingHttpHeaders; body: string }> {
	return new Promise((resolve, reject) => {
		const client = http2.connect(`https://${authority}`, { ca });
		client.once("error", (err) => {
			client.close();
			reject(err);
		});
		const req = client.request({ ":path": reqPath, ":method": "GET", ...extraHeaders });
		let status = 0;
		let respHeaders: http2.IncomingHttpHeaders = {};
		const chunks: Buffer[] = [];
		req.once("response", (headers) => {
			status = Number(headers[":status"] ?? 0);
			respHeaders = headers;
		});
		req.on("data", (chunk: Buffer) => chunks.push(chunk));
		req.once("end", () => {
			const sock = client.socket as tls.TLSSocket;
			const alpn = typeof sock?.alpnProtocol === "string" ? sock.alpnProtocol : null;
			client.close();
			resolve({ status, alpn, headers: respHeaders, body: Buffer.concat(chunks).toString("utf8") });
		});
		req.once("error", (err) => {
			client.close();
			reject(err);
		});
		req.end();
	});
}

function h1Request(opts: {
	host: string;
	path: string;
	method: string;
	ca: Buffer;
	headers?: Record<string, string>;
	body?: Buffer | string;
}): Promise<{ status: number; httpVersion: string; alpn: string | null; body: string }> {
	return new Promise((resolve, reject) => {
		const req = https.request(
			{
				hostname: opts.host,
				port: 443,
				servername: opts.host,
				path: opts.path,
				method: opts.method,
				ca: opts.ca,
				headers: opts.headers,
				createConnection: (connectOpts) =>
					tls.connect({
						host: String(connectOpts.hostname ?? opts.host),
						port: 443,
						servername: opts.host,
						ca: opts.ca,
						ALPNProtocols: ["http/1.1"],
					}),
			},
			(res) => {
				const sock = res.socket as tls.TLSSocket;
				const alpn = typeof sock?.alpnProtocol === "string" ? sock.alpnProtocol : null;
				const chunks: Buffer[] = [];
				res.on("data", (c: Buffer) => chunks.push(c));
				res.once("end", () => {
					resolve({
						status: res.statusCode ?? 0,
						httpVersion: res.httpVersion,
						alpn,
						body: Buffer.concat(chunks).toString("utf8"),
					});
				});
			},
		);
		req.once("error", reject);
		if (opts.body !== undefined) req.write(opts.body);
		req.end();
	});
}

test("1. outside-container guard rejects missing sentinel, non-Linux platform, and missing marker", async () => {
	assertInsideContainer();

	assert.throws(
		() => assertInsideContainer({ env: {}, platform: "linux", existsSync: () => true }),
		(err: unknown) => err instanceof SandboxViolationError && err.code === "OUTSIDE_CONTAINER_SENTINEL",
	);

	assert.throws(
		() =>
			assertInsideContainer({
				env: { [CONTAINER_SENTINEL_ENV]: "1" },
				platform: "darwin",
				existsSync: () => true,
			}),
		(err: unknown) => err instanceof SandboxViolationError && err.code === "OUTSIDE_CONTAINER_PLATFORM",
	);

	assert.throws(
		() =>
			assertInsideContainer({
				env: { [CONTAINER_SENTINEL_ENV]: "1" },
				platform: "linux",
				existsSync: () => false,
			}),
		(err: unknown) => err instanceof SandboxViolationError && err.code === "OUTSIDE_CONTAINER_MARKER",
	);

	// Subprocess proof without PI_STACK_E2E_CONTAINER set.
	const cleanEnv = { PATH: process.env.PATH ?? "/usr/bin:/bin", HOME: "/tmp" };
	await assert.rejects(
		() =>
			execFileAsync(
				process.execPath,
				[
					"--input-type=module",
					"-e",
					`import { assertInsideContainer } from ${JSON.stringify(SANDBOX_MODULE_PATH)}; assertInsideContainer();`,
				],
				{ env: cleanEnv },
			),
		(err: any) => {
			assert.notEqual(err.code, 0);
			assert.match(String(err.stderr), /OUTSIDE_CONTAINER_SENTINEL|Refusing to run outside/);
			return true;
		},
	);
});

test("2. port guard hard-refuses 8317 and 8787 and allocates safe loopback ports", async () => {
	const blocked = [8317, 8787] as const;
	for (const forbidden of blocked) {
		assert.throws(
			() => assertAllowedPort(forbidden),
			(err: unknown) => err instanceof SandboxViolationError && err.code === "FORBIDDEN_PORT",
		);
		await assert.rejects(
			() => allocatePort({ preferred: forbidden }),
			(err: unknown) => err instanceof SandboxViolationError && err.code === "FORBIDDEN_PORT",
		);
	}

	const port = await allocatePort();
	try {
		assert.ok(port >= 18510 && port <= 65535, `unexpected allocated port ${port}`);
		for (const forbidden of blocked) {
			assert.notEqual(port, forbidden);
		}
	} finally {
		releasePort(port);
	}
});

test("3. kernel zero-egress check fails 1.1.1.1:443 unreachable in local mode", async () => {
	assert.equal(process.env.PDEV_SOURCE ?? "local", "local");
	const result = await verifyZeroEgress({ host: "1.1.1.1", port: 443, timeoutMs: 3000 });
	assert.equal(result.ok, true);
	assert.ok(
		result.code === "ENETUNREACH" || result.code === "EHOSTUNREACH",
		`expected ENETUNREACH/EHOSTUNREACH, got ${result.code}`,
	);
});

test("4. preload.mjs denies and records non-loopback connects while permitting loopback", async () => {
	const sandbox = createSandbox("pi-e2e-preload-");
	const netLogPath = path.join(sandbox.workDir, "net-connects.jsonl");
	const echoPort = await allocatePort();
	const echoServer = net.createServer((sock) => {
		sock.on("error", () => {
			// Ignore TCP RST when the test client immediately destroys the probe socket.
		});
		sock.end("ok");
	});
	await new Promise<void>((resolve, reject) => {
		echoServer.once("error", reject);
		echoServer.listen(echoPort, "127.0.0.1", () => resolve());
	});

	try {
		const preloadPath = resolvePreloadPath();
		const script = `
			import net from "node:net";
			function attempt(opts) {
				return new Promise((resolve) => {
					const s = net.connect(opts);
					s.once("connect", () => { s.destroy(); resolve({ connected: true }); });
					s.once("error", (err) => resolve({ connected: false, code: err.code, e2eDenied: Boolean(err.e2eDenied), msg: err.message }));
				});
			}
			const rIp = await attempt({ host: "1.1.1.1", port: 443 });
			const rHost = await attempt({ host: "unmapped.invalid", port: 443 });
			const rLocal = await attempt({ host: "127.0.0.1", port: ${echoPort} });
			console.log(JSON.stringify({ rIp, rHost, rLocal }));
		`;
		const { stdout } = await execFileAsync(
			process.execPath,
			["--import", preloadPath, "--input-type=module", "-e", script],
			{ env: sandbox.childEnv({ PI_E2E_NET_LOG: netLogPath, PDEV_SOURCE: "local" }) },
		);

		const parsed = JSON.parse(stdout.trim()) as {
			rIp: { connected: boolean; code: string; e2eDenied: boolean };
			rHost: { connected: boolean; code: string; e2eDenied: boolean };
			rLocal: { connected: boolean };
		};
		assert.equal(parsed.rIp.connected, false);
		assert.equal(parsed.rIp.code, "EACCES");
		assert.equal(parsed.rIp.e2eDenied, true);

		assert.equal(parsed.rHost.connected, false);
		assert.equal(parsed.rHost.code, "EACCES");
		assert.equal(parsed.rHost.e2eDenied, true);

		assert.equal(parsed.rLocal.connected, true);

		const lines = fs
			.readFileSync(netLogPath, "utf8")
			.trim()
			.split(/\r?\n/)
			.map((l) => JSON.parse(l));
		const deniedIp = lines.find((e) => e.host === "1.1.1.1" && e.port === 443);
		const deniedHost = lines.find((e) => e.host === "unmapped.invalid" && e.port === 443);
		const allowedLocal = lines.find((e) => e.host === "127.0.0.1" && e.port === echoPort);
		assert.equal(deniedIp?.allowed, false);
		assert.equal(deniedHost?.allowed, false);
		assert.equal(allowedLocal?.allowed, true);
	} finally {
		await new Promise<void>((resolve) => echoServer.close(() => resolve()));
		releasePort(echoPort);
		await sandbox.dispose();
		assert.equal(fs.existsSync(sandbox.rootDir), false);
	}
});

test("5. allow-listed child env strips dummy host secrets, sets fresh dirs, and blocks ~/.pi ~/.claude ~/.codex overlap", async () => {
	const sandbox = createSandbox("pi-e2e-env-");
	try {
		const fakeRealHome = path.join(sandbox.workDir, "fake-real-home");
		fs.mkdirSync(fakeRealHome, { recursive: true, mode: 0o700 });

		const injectedSource: NodeJS.ProcessEnv = {
			PATH: "/usr/local/bin:/usr/bin:/bin",
			SSL_CERT_FILE: CA_PEM_PATH,
			NODE_EXTRA_CA_CERTS: CA_PEM_PATH,
			PI_STACK_E2E_CONTAINER: "1",
			PDEV_SOURCE: "local",
			HOME: fakeRealHome,
			ANTHROPIC_API_KEY: "dummy-host-secret-anthropic",
			OPENAI_API_KEY: "dummy-host-secret-openai",
			AWS_SECRET_ACCESS_KEY: "dummy-host-secret-aws",
			GITHUB_TOKEN: "dummy-host-secret-gh",
			CUSTOM_SECRET_VAR: "dummy-host-secret-custom",
		};

		const childEnv = buildChildEnv({
			homeDir: sandbox.homeDir,
			agentDir: sandbox.agentDir,
			tmpDir: sandbox.tmpDir,
			xdgConfigHome: sandbox.xdgConfigHome,
			xdgCacheHome: sandbox.xdgCacheHome,
			sourceEnv: injectedSource,
			realHome: fakeRealHome,
		});

		for (const secretKey of [
			"ANTHROPIC_API_KEY",
			"OPENAI_API_KEY",
			"AWS_SECRET_ACCESS_KEY",
			"GITHUB_TOKEN",
			"CUSTOM_SECRET_VAR",
		]) {
			assert.equal(childEnv[secretKey], undefined, `${secretKey} must be stripped from child env`);
		}

		assert.equal(childEnv.HOME, sandbox.homeDir);
		assert.equal(childEnv.PI_CODING_AGENT_DIR, sandbox.agentDir);
		assert.equal(childEnv.TMPDIR, sandbox.tmpDir);
		assert.equal(childEnv.SSL_CERT_FILE, CA_PEM_PATH);
		assert.equal(childEnv.NODE_EXTRA_CA_CERTS, CA_PEM_PATH);
		assert.equal(fs.statSync(sandbox.homeDir).mode & 0o777, 0o700);
		assert.equal(fs.statSync(sandbox.agentDir).mode & 0o777, 0o700);

		for (const protectedDir of [".pi", ".claude", ".codex"]) {
			assert.throws(
				() => assertNoForbiddenStateOverlap(path.join(fakeRealHome, protectedDir), fakeRealHome),
				(err: unknown) => err instanceof SandboxViolationError && err.code === "FORBIDDEN_STATE_OVERLAP",
			);
			assert.throws(
				() => assertNoForbiddenStateOverlap(path.join(fakeRealHome, protectedDir, "agent"), fakeRealHome),
				(err: unknown) => err instanceof SandboxViolationError && err.code === "FORBIDDEN_STATE_OVERLAP",
			);
		}
		assert.throws(
			() => assertNoForbiddenStateOverlap(fakeRealHome, fakeRealHome),
			(err: unknown) => err instanceof SandboxViolationError && err.code === "FORBIDDEN_STATE_OVERLAP",
		);
	} finally {
		await sandbox.dispose();
	}
});

test("6. tls-fake serves h2 (providers.dev + 304/503/skew), http/1.1 (anthropic), ws 101 (chatgpt.com ALPN forced), zstd decode, and pack.ts unpacks + loads via jiti", async () => {
	const sandbox = createSandbox("pi-e2e-tls-");
	try {
		const caPem = fs.readFileSync(CA_PEM_PATH);
		const site = await startSiteProcess({
			fallbackToMinimal: true,
			minimalFixture: { datasetVersion: "e2e-self-20261206" },
		});
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());
		// 6a. HTTP/2 on providers.dev proxying through site-proc + ETag/304 + 503 + skew
		const metaResp = await h2Get("providers.dev", "/api/v2/meta", caPem, {
			"user-agent": "pi-e2e-harness-self/1.9.0",
		});
		assert.equal(metaResp.status, 200);
		assert.equal(metaResp.alpn, "h2");
		const metaJson = JSON.parse(metaResp.body) as { dataset_version: string };
		assert.equal(metaJson.dataset_version, "e2e-self-20261206");
		const etag = String(metaResp.headers.etag ?? "");
		assert.ok(etag.length > 0, "expected ETag header from site fixture");

		const notModified = await h2Get("providers.dev", "/api/v2/meta", caPem, { "if-none-match": etag });
		assert.equal(notModified.status, 304);

		fake.enqueueProvidersDevPathRule("/api/v2/meta", { mode: "status", status: 503 });
		const injected503 = await h2Get("providers.dev", "/api/v2/meta", caPem);
		assert.equal(injected503.status, 503);

		fake.enqueueProvidersDevPathRule("/api/v2/meta", {
			mode: "skew",
			datasetVersion: "e2e-skewed-99999999",
		});
		const skewed = await h2Get("providers.dev", "/api/v2/meta", caPem, { "if-none-match": etag });
		assert.equal(skewed.status, 200);
		assert.equal(JSON.parse(skewed.body).dataset_version, "e2e-skewed-99999999");
		assert.equal(fake.getProvidersDevHits()["/api/v2/meta"], 4);
		const metaReqs = fake.getRequests({ host: "providers.dev", path: "/api/v2/meta" });
		assert.equal(metaReqs[0]?.headers["user-agent"], "pi-e2e-harness-self/1.9.0");

		// 6b. HTTP/1.1 on api.anthropic.com
		const anth = await h1Request({
			host: "api.anthropic.com",
			path: "/v1/messages",
			method: "POST",
			ca: caPem,
			headers: { "content-type": "application/json" },
			body: JSON.stringify({
				model: "claude-sonnet-4-6",
				stream: true,
				messages: [{ role: "user", content: "ping" }],
			}),
		});
		assert.equal(anth.status, 200);
		assert.equal(anth.httpVersion, "1.1");
		assert.equal(anth.alpn, "http/1.1");
		assert.ok(anth.body.includes("event: message_stop"));

		// 6c. ALPNCallback forces http/1.1 for chatgpt.com even when client advertises ["h2", "http/1.1"]
		const negotiatedAlpn = await new Promise<string | false | null>((resolve, reject) => {
			const sock = tls.connect({
				host: "chatgpt.com",
				port: 443,
				servername: "chatgpt.com",
				ca: caPem,
				ALPNProtocols: ["h2", "http/1.1"],
			});
			sock.once("error", reject);
			sock.once("secureConnect", () => {
				const proto = sock.alpnProtocol;
				sock.end();
				resolve(proto);
			});
		});
		assert.equal(negotiatedAlpn, "http/1.1");

		// 6d. WebSocket 101 on chatgpt.com via `ws` with permessage-deflate enabled and ["h2","http/1.1"] ALPN offered
		fake.setCodexWsDefault({ mode: "echo", sendReadyFrame: true });
		const wsMessages = await new Promise<string[]>((resolve, reject) => {
			const ws = new WebSocket("wss://chatgpt.com/backend-api/codex/responses", {
				ca: caPem,
				perMessageDeflate: true,
				createConnection: () =>
					tls.connect({
						host: "chatgpt.com",
						port: 443,
						servername: "chatgpt.com",
						ca: caPem,
						ALPNProtocols: ["h2", "http/1.1"],
					}),
			} as WebSocket.ClientOptions);
			const received: string[] = [];
			const timer = setTimeout(() => {
				ws.terminate();
				reject(new Error("WebSocket round-trip timeout"));
			}, 3000);
			ws.once("error", (err) => {
				clearTimeout(timer);
				reject(err);
			});
			ws.once("open", () => {
				ws.send("hello-codex-ws");
			});
			ws.on("message", (data) => {
				received.push(data.toString("utf8"));
				if (received.length >= 2) {
					clearTimeout(timer);
					ws.close(1000, "done");
					resolve(received);
				}
			});
		});
		assert.equal(JSON.parse(wsMessages[0]).type, "e2e.ws.ready");
		assert.equal(wsMessages[1], "echo:hello-codex-ws");
		assert.equal(fake.getWsConnections().length, 1);
		assert.equal(fake.getWsConnections()[0].alpn, "http/1.1");

		// 6e. zstd request body auto-decoding on chatgpt.com Codex HTTP endpoint
		const codexPayload = JSON.stringify({
			model: "gpt-5.3-codex",
			stream: true,
			input: [{ role: "user", content: "verify-zstd-roundtrip" }],
		});
		const compressed = zlib.zstdCompressSync(Buffer.from(codexPayload, "utf8"));
		const codexRes = await h1Request({
			host: "chatgpt.com",
			path: "/backend-api/codex/responses",
			method: "POST",
			ca: caPem,
			headers: {
				"content-type": "application/json",
				"content-encoding": "zstd",
				"content-length": String(compressed.length),
			},
			body: compressed,
		});
		assert.equal(codexRes.status, 200);
		const codexRec = fake.getRequests({ host: "chatgpt.com", path: "/backend-api/codex/responses" })[0];
		assert.equal(codexRec?.decodeError, null);
		assert.equal(codexRec?.bodyEncoding, "zstd");
		assert.equal(codexRec?.decodedBody.toString("utf8"), codexPayload);

		// 6f. pi.dev blocked locally & recorded
		const piDevRes = await h2Get("pi.dev", "/check", caPem);
		assert.equal(piDevRes.status, 404);
		assert.equal(fake.getRequests({ host: "pi.dev" }).length, 1);

		// 6g. pack.ts unpacks a tarball outside node_modules and loads TS with parameter properties via jiti 2.7.0
		const piCliPath = resolvePiCliPath();
		assert.ok(piCliPath.endsWith(path.join("dist", "bundle", "cli.js")));
		assert.ok(fs.existsSync(piCliPath));

		const srcPkgDir = sandbox.makeSubdir("synthetic-pkg/package");
		fs.writeFileSync(
			path.join(srcPkgDir, "package.json"),
			JSON.stringify({
				name: "synthetic-ext-gateway",
				version: "1.0.0",
				type: "module",
				pi: { extensions: ["./index.ts"] },
			}),
		);
		// Include a TS parameter property (unsupported by Node native strip-types) to prove jiti 2.7.0 transforms it.
		fs.writeFileSync(
			path.join(srcPkgDir, "index.ts"),
			`class Box { constructor(public readonly label: string) {} }\nexport function createProvimuxExtension(opts: { agentDir: string }) {\n  return new Box(opts.agentDir).label;\n}\n`,
		);
		const tgzPath = path.join(sandbox.workDir, "synthetic-ext.tgz");
		await execFileAsync("tar", ["-czf", tgzPath, "-C", path.dirname(srcPkgDir), "package"]);

		const unpacked = await unpackExtensionArtifact(tgzPath, path.join(sandbox.workDir, "ext-gateway"));
		assert.equal(unpacked.dir.includes("node_modules"), false);
		const settingsPath = writePiPackagesSettings(sandbox.agentDir, [unpacked.dir]);
		assert.equal(fs.statSync(settingsPath).mode & 0o777, 0o600);

		const { factory } = await loadExtensionFactory(unpacked.dir, "createProvimuxExtension");
		assert.equal(factory({ agentDir: sandbox.agentDir }), sandbox.agentDir);
		assert.deepEqual(fake.getTlsErrors(), []);
	} finally {
		await sandbox.dispose();
		assert.equal(fs.existsSync(sandbox.rootDir), false);
	}
});

test("7. provimux-proc boots real offline-built binary, holds readings, answers synthetic OAuth with entry+account, enforces keeper-pin 200/412/400, and preserves marker across restart", async () => {
	const sandbox = createSandbox("pi-e2e-pmx-");
	try {
		const site = await startSiteProcess({
			fallbackToMinimal: true,
			minimalFixture: { datasetVersion: "e2e-pmx-20261206" },
		});
		sandbox.onCleanup(() => site.stop());
		const fake = await startTlsFake({ siteOrigin: site.origin });
		sandbox.onCleanup(() => fake.stop());

		const pool = buildDefaultClaudePool({
			upstreamModel: "claude-sonnet-4-6",
			singleAlias: "e2e-sonnet",
		});

		const pmx = await startProvimuxProcess({
			workDir: sandbox.makeSubdir("provimux"),
			claudeOAuthAccounts: pool.claudeOAuthAccounts,
			claudeApiKeys: pool.claudeApiKeys,
			expectedModels: pool.expectedModels,
			onlyVirtualModels: { enabled: true },
			publishedLists: true,
			liveLists: false,
			answeredBy: true,
			waitForReadingsHeld: true,
		});
		sandbox.onCleanup(() => pmx.stop());
		// Verify readings.state === "held" with matching dataset_version
		const lists = await pmx.getModelLists();
		assert.equal(lists.status, 200);
		assert.equal(lists.json?.readings?.state, "held");
		assert.equal(lists.json?.readings?.dataset_version, "e2e-pmx-20261206");
		assert.equal(lists.json?.options?.published_lists, true);
		assert.equal(lists.json?.options?.live_lists, false);

		// Verify only-virtual-models serves e2e-sonnet
		const modelsRes = await pmx.getModels({ protocol: 3 });
		assert.equal(modelsRes.status, 200);
		const modelIds = (modelsRes.json?.data ?? []).map((m) => m.id);
		assert.ok(modelIds.includes("e2e-sonnet"), `expected e2e-sonnet in ${JSON.stringify(modelIds)}`);

		// Ordinary POST /v1/messages over protocol 3 with included billing header
		fake.setAnthropicDefault({ billingMode: "included", text: "pong-oauth" });
		const sessionId = "e2e-self-session-001";
		const msgBody = JSON.stringify({
			model: "e2e-sonnet",
			max_tokens: 32,
			stream: true,
			messages: [{ role: "user", content: "ping" }],
		});

		const baseHeaders = {
			Authorization: `Bearer ${pmx.clientApiKeys[0]}`,
			"Content-Type": "application/json",
			"anthropic-version": "2023-06-01",
			"X-Provimux-Protocol": "3",
			"X-Session-Id": sessionId,
		};

		const firstRes = await pmx.request("POST", "/v1/messages", baseHeaders, msgBody);
		assert.equal(firstRes.status, 200, `unexpected /v1/messages response: ${firstRes.body}`);
		const firstEvents = parseSseStream(firstRes.body);
		const answeredEv = firstEvents.find((ev) => ev.event === "provimux.answered_attempt");
		assert.ok(answeredEv, `missing provimux.answered_attempt in events: ${firstEvents.map((e) => e.event).join(",")}`);
		const answered = JSON.parse(answeredEv.data) as {
			account: string | null;
			entry: string | null;
			block_ttls?: string[];
			billing_mode?: string | null;
		};
		assert.equal(typeof answered.account, "string", `unexpected account marker: ${String(answered.account)}`);
		const marker = answered.account as string;
		assert.ok(marker.startsWith("a."), `unexpected account marker: ${marker}`);
		assert.equal(answered.entry, "claude-subscription/claude-sonnet-4-6");
		assert.equal(answered.billing_mode, "included");

		const entry = answered.entry;
		const uniqueTtls = Array.from(new Set(answered.block_ttls ?? []));
		const derivedCache = uniqueTtls.length === 1 ? uniqueTtls[0] : "5m";

		// Verify synthetic OAuth auth JSON was not rewritten on first POST (zero fsnotify reload races)
		assert.deepEqual(pmx.getAuthFileChangedLines(), []);

		const countAnthropicHits = () => fake.getRequests({ host: "api.anthropic.com", path: "/v1/messages" }).length;

		// Keeper-pin 200 on exact match
		const beforeMatch = countAnthropicHits();
		const keeperMatch = await pmx.request(
			"POST",
			"/v1/provimux/keeper/messages",
			{
				...baseHeaders,
				"X-Provimux-Keeper-Pin": `${marker}; entry="${entry}"; cache="${derivedCache}"`,
			},
			msgBody,
		);
		assert.equal(keeperMatch.status, 200, `keeper match failed: ${keeperMatch.body}`);
		assert.equal(countAnthropicHits() - beforeMatch, 1);

		// Keeper-pin 412 cases (0 upstream hits)
		const wrongCache = derivedCache === "1h" ? "5m" : "1h";
		const mismatchPins = [
			`${marker}; entry="${entry}"`,
			`${marker}; entry="${entry}"; cache="${wrongCache}"`,
			`${flipBase32Marker(marker)}; entry="${entry}"; cache="${derivedCache}"`,
		];
		for (const pin of mismatchPins) {
			const before = countAnthropicHits();
			const res = await pmx.request(
				"POST",
				"/v1/provimux/keeper/messages",
				{ ...baseHeaders, "X-Provimux-Keeper-Pin": pin },
				msgBody,
			);
			assert.equal(res.status, 412, `expected 412 for pin "${pin}", got ${res.status}: ${res.body}`);
			assert.equal(countAnthropicHits() - before, 0, `expected 0 upstream hits on 412 for pin "${pin}"`);
		}

		// Keeper-pin 400 cases (malformed & missing pin, 0 upstream hits)
		for (const pin of ["not-a-valid-pin", undefined] as const) {
			const before = countAnthropicHits();
			const headers: Record<string, string> = { ...baseHeaders };
			if (pin !== undefined) headers["X-Provimux-Keeper-Pin"] = pin;
			const res = await pmx.request("POST", "/v1/provimux/keeper/messages", headers, msgBody);
			assert.equal(res.status, 400, `expected 400 for pin=${String(pin)}, got ${res.status}: ${res.body}`);
			assert.equal(countAnthropicHits() - before, 0, `expected 0 upstream hits on 400 for pin=${String(pin)}`);
		}

		// Savings v2 endpoint reachable
		const savingsRes = await pmx.getSavings({ period: "today" });
		assert.equal(savingsRes.status, 200, `savings query failed: ${savingsRes.body}`);

		// Verify stop() + restart() preserves kv.db & stable account marker
		assert.ok(fs.existsSync(pmx.kvDbPath), "expected persistent Bolt kv.db to exist");
		await pmx.restart();
		const afterRestartLists = await pmx.waitForReadingsState("held");
		assert.equal(afterRestartLists?.readings?.state, "held");

		const seenAfterRestart = new Set<string>();
		for (let i = 0; i < 4; i++) {
			const r = await pmx.request(
				"POST",
				"/v1/messages",
				{ ...baseHeaders, "X-Session-Id": `e2e-restart-sess-${i}` },
				msgBody,
			);
			assert.equal(r.status, 200);
			const ev = parseSseStream(r.body).find((e) => e.event === "provimux.answered_attempt");
			assert.ok(ev);
			const parsed = JSON.parse(ev.data) as { account: string };
			seenAfterRestart.add(parsed.account);
			if (seenAfterRestart.has(marker)) break;
		}
		assert.ok(
			seenAfterRestart.has(marker),
			`expected account marker ${marker} to stay stable across kv.db restart (saw ${Array.from(seenAfterRestart).join(", ")})`,
		);
		assert.deepEqual(fake.getTlsErrors(), []);
	} finally {
		await sandbox.dispose();
		assert.equal(fs.existsSync(sandbox.rootDir), false);
	}
});
