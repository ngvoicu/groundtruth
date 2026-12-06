import { type ChildProcess, spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { allocatePort, buildChildEnv, releasePort, terminateChild } from "../harness/sandbox.ts";

export interface MinimalReadingSpec {
	provider: string;
	model: string;
	access: "api" | "subscription" | "gateway";
	owner?: string;
	name?: string;
	contextWindow?: number;
	maxOutput?: number;
}

export interface MinimalV2FixtureOptions {
	datasetVersion?: string;
	generatedAt?: string;
	readings?: readonly MinimalReadingSpec[];
	extraProviders?: readonly string[];
}

export interface MinimalV2Fixture {
	readonly datasetVersion: string;
	readonly generatedAt: string;
	readonly routes: ReadonlyMap<string, string>;
	getPayload(urlPath: string): string | null;
	getEtag(urlPath: string): string | null;
	handleRequest(req: http.IncomingMessage, res: http.ServerResponse): void;
}

const DEFAULT_MINIMAL_READINGS: readonly MinimalReadingSpec[] = [
	{ provider: "anthropic", model: "claude-sonnet-4-6", access: "api", owner: "anthropic" },
	{ provider: "anthropic", model: "claude-opus-4-6", access: "api", owner: "anthropic" },
	{ provider: "claude-subscription", model: "claude-sonnet-4-6", access: "subscription", owner: "anthropic" },
	{ provider: "claude-subscription", model: "claude-opus-4-6", access: "subscription", owner: "anthropic" },
	{ provider: "openai", model: "gpt-5.2", access: "api", owner: "openai", contextWindow: 400000, maxOutput: 128000 },
	{
		provider: "openai-codex",
		model: "gpt-5.3-codex",
		access: "subscription",
		owner: "openai",
		contextWindow: 400000,
		maxOutput: 128000,
	},
	{
		provider: "google",
		model: "gemini-2.5-pro",
		access: "api",
		owner: "google",
		contextWindow: 1048576,
		maxOutput: 65536,
	},
	{
		provider: "openrouter",
		model: "anthropic/claude-sonnet-4-6",
		access: "api",
		owner: "anthropic",
	},
];

export function buildMinimalReadingEntry(spec: MinimalReadingSpec, position = 0): Record<string, unknown> {
	const contextWindow = spec.contextWindow ?? 200000;
	const maxOutput = spec.maxOutput ?? 64000;
	const displayName = spec.name ?? `Synthetic ${spec.model}`;
	const owner = spec.owner ?? spec.provider;

	return {
		provider: spec.provider,
		model: spec.model,
		name: displayName,
		access: spec.access,
		canonical_id: null,
		type: null,
		release_date: null,
		family: null,
		entry: true,
		offers: [
			{
				id: spec.model,
				entry: { provider: spec.provider, model: spec.model },
				position,
				name: displayName,
				owner,
				canonical: null,
				released: null,
				context_window: contextWindow,
				max_input: contextWindow,
				max_output: maxOutput,
				aliases: [],
				variants: [],
				plans: [],
				input_modalities: ["text"],
				output_modalities: ["text"],
				reasoning: null,
				web_search: null,
				hidden: null,
				removed_on: null,
			},
		],
		pi: [],
		limits: {
			context: contextWindow,
			input_cap: null,
			input_window: contextWindow,
			max_output: maxOutput,
		},
		limit_notes: {
			input_window: { source: null, date: null, at_least: false, reason: null },
			max_output: { source: null, date: null, at_least: false, reason: null },
		},
		modalities: {
			input: ["text"],
			output: ["text"],
		},
		recommended_api: null,
		apis: {},
		controls: {
			"cache.retention": { support: "unknown", default: [], options: null },
			service_tier: { support: "unknown", default: [], options: null },
		},
		cache: {
			support: "unknown",
			short_profile: null,
			long_profile: null,
			profiles: {},
			regimes: [],
		},
		pricing: {
			rates: { text: [], other: [], withheld: [] },
			billing: [],
			reference: null,
			stamp: { source: null, date: null },
			conditions: [],
		},
	};
}

function computeStrongEtag(body: string): string {
	const digest = crypto.createHash("sha256").update(body, "utf8").digest("hex").slice(0, 24);
	return `"${digest}"`;
}

function matchesIfNoneMatch(header: string | string[] | undefined, etag: string): boolean {
	if (!header) return false;
	const raw = Array.isArray(header) ? header.join(",") : header;
	const normalizedTarget = etag.replace(/^W\//, "").trim();
	for (const candidate of raw.split(",")) {
		const trimmed = candidate.trim();
		if (trimmed === "*") return true;
		if (trimmed.replace(/^W\//, "") === normalizedTarget) return true;
	}
	return false;
}

export function createMinimalV2Fixture(opts: MinimalV2FixtureOptions = {}): MinimalV2Fixture {
	const datasetVersion = opts.datasetVersion ?? "e2e-minimal-20261206";
	const generatedAt = opts.generatedAt ?? "2026-12-06T00:00:00Z";
	const snapshot = {
		contract_version: 2,
		dataset_version: datasetVersion,
		generated_at: generatedAt,
	};

	const grouped = new Map<string, Record<string, unknown>[]>();
	for (const spec of opts.readings ?? DEFAULT_MINIMAL_READINGS) {
		const list = grouped.get(spec.provider) ?? [];
		list.push(buildMinimalReadingEntry(spec, list.length));
		grouped.set(spec.provider, list);
	}
	for (const extra of opts.extraProviders ?? []) {
		if (!grouped.has(extra)) grouped.set(extra, []);
	}

	const providers = Array.from(grouped.keys()).sort();
	const routes = new Map<string, string>();
	const etags = new Map<string, string>();

	const register = (route: string, data: unknown) => {
		const serialized = JSON.stringify(data);
		routes.set(route, serialized);
		etags.set(route, computeStrongEtag(serialized));
	};

	register("/api/v2/meta", {
		...snapshot,
		directory: {
			providers,
			pi_routes: [],
		},
	});

	for (const provider of providers) {
		register(`/api/v2/readings/${provider}`, {
			meta: snapshot,
			data: {
				provider,
				listing: { basis: "listed", listed_at: null },
				readings: grouped.get(provider) ?? [],
			},
		});
	}

	return {
		datasetVersion,
		generatedAt,
		routes,
		getPayload(urlPath: string): string | null {
			return routes.get(urlPath) ?? null;
		},
		getEtag(urlPath: string): string | null {
			return etags.get(urlPath) ?? null;
		},
		handleRequest(req: http.IncomingMessage, res: http.ServerResponse): void {
			const method = req.method ?? "GET";
			const urlPath = (req.url ?? "/").split("?")[0];
			if (method !== "GET" && method !== "HEAD") {
				res.writeHead(405, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify({ error: "method_not_allowed" }));
				return;
			}
			const payload = routes.get(urlPath);
			const etag = etags.get(urlPath);
			if (payload === undefined || etag === undefined) {
				res.writeHead(404, { "content-type": "application/json; charset=utf-8" });
				res.end(JSON.stringify({ error: "not_found", path: urlPath }));
				return;
			}
			const baseHeaders: http.OutgoingHttpHeaders = {
				"content-type": "application/json; charset=utf-8",
				"cache-control": "public, max-age=0, must-revalidate",
				etag,
			};
			if (matchesIfNoneMatch(req.headers["if-none-match"], etag)) {
				res.writeHead(304, baseHeaders);
				res.end();
				return;
			}
			res.writeHead(200, baseHeaders);
			if (method === "HEAD") {
				res.end();
				return;
			}
			res.end(payload);
		},
	};
}

export interface SiteProcessOptions {
	/** Optional checkout of the `site` repository containing `scripts/serve-local.ts`. */
	siteDir?: string;
	/** Preferred loopback port (hard-refuses 8317 and 8787). */
	port?: number;
	/** When true (or when `siteDir` is omitted), fall back to the minimal in-memory v2 server. */
	fallbackToMinimal?: boolean;
	/** Options used when running the minimal in-memory v2 fallback server. */
	minimalFixture?: MinimalV2FixtureOptions;
	/** Startup readiness timeout in milliseconds for `serve-local.ts`. */
	readyTimeoutMs?: number;
	/** Ephemeral directories for the allow-listed subprocess environment. */
	envDirs?: {
		homeDir: string;
		agentDir: string;
		tmpDir: string;
	};
}

export interface SiteProcessHandle {
	readonly mode: "subprocess" | "minimal";
	readonly port: number;
	readonly origin: string;
	readonly fixture: MinimalV2Fixture | null;
	getLogs(): string;
	stop(): Promise<void>;
}

export async function startSiteProcess(opts: SiteProcessOptions = {}): Promise<SiteProcessHandle> {
	const siteDir = opts.siteDir?.trim() || undefined;
	const serveScript = siteDir ? path.join(path.resolve(siteDir), "scripts", "serve-local.ts") : null;
	const hasServeScript = serveScript !== null && fs.existsSync(serveScript);

	if (siteDir && !hasServeScript && !opts.fallbackToMinimal) {
		throw new Error(`site serve-local script not found at ${serveScript} (set fallbackToMinimal: true to use fixture)`);
	}

	const port = await allocatePort({ preferred: opts.port, host: "127.0.0.1" });

	if (!hasServeScript || serveScript === null || !siteDir) {
		const fixture = createMinimalV2Fixture(opts.minimalFixture);
		const server = http.createServer((req, res) => fixture.handleRequest(req, res));
		try {
			await new Promise<void>((resolve, reject) => {
				server.once("error", reject);
				server.listen(port, "127.0.0.1", () => resolve());
			});
		} catch (err) {
			releasePort(port);
			throw err;
		}
		let stopped = false;
		return {
			mode: "minimal",
			port,
			origin: `http://127.0.0.1:${port}`,
			fixture,
			getLogs: () => "",
			async stop() {
				if (stopped) return;
				stopped = true;
				server.closeAllConnections?.();
				await new Promise<void>((resolve) => server.close(() => resolve()));
				releasePort(port);
			},
		};
	}

	const envRoot = opts.envDirs ? null : fs.mkdtempSync(path.join("/tmp", "pi-e2e-site-"));
	const envDirs = opts.envDirs ?? {
		homeDir: path.join(envRoot!, "home"),
		agentDir: path.join(envRoot!, "agent"),
		tmpDir: path.join(envRoot!, "tmp"),
	};
	if (envRoot) {
		fs.mkdirSync(envDirs.homeDir, { recursive: true, mode: 0o700 });
		fs.mkdirSync(envDirs.agentDir, { recursive: true, mode: 0o700 });
		fs.mkdirSync(envDirs.tmpDir, { recursive: true, mode: 0o700 });
	}

	const childEnv = buildChildEnv(envDirs);
	const logs: string[] = [];
	const child: ChildProcess = spawn(process.execPath, [serveScript, "--port", String(port), "--host", "127.0.0.1"], {
		cwd: path.resolve(siteDir),
		env: childEnv,
		stdio: ["ignore", "pipe", "pipe"],
	});

	const expectedPrefix = `LISTENING http://127.0.0.1:${port}`;
	const readyTimeoutMs = opts.readyTimeoutMs ?? 15_000;

	try {
		await new Promise<void>((resolve, reject) => {
			let settled = false;
			let stdoutBuffer = "";

			const finish = (err?: Error) => {
				if (settled) return;
				settled = true;
				clearTimeout(timer);
				if (err) reject(err);
				else resolve();
			};

			const timer = setTimeout(() => {
				finish(
					new Error(`Timed out after ${readyTimeoutMs}ms waiting for "${expectedPrefix}". Logs:\n${logs.join("")}`),
				);
			}, readyTimeoutMs);

			child.stdout?.on("data", (chunk: Buffer) => {
				const text = chunk.toString("utf8");
				logs.push(text);
				stdoutBuffer += text;
				const lines = stdoutBuffer.split(/\r?\n/);
				stdoutBuffer = lines.pop() ?? "";
				for (const line of lines) {
					if (line.trim().startsWith(expectedPrefix)) {
						finish();
						return;
					}
				}
				if (stdoutBuffer.trim().startsWith(expectedPrefix)) {
					finish();
				}
			});

			child.stderr?.on("data", (chunk: Buffer) => {
				logs.push(chunk.toString("utf8"));
			});

			child.once("error", (err) => {
				finish(new Error(`Failed to spawn site serve-local.ts: ${err.message}`));
			});

			child.once("exit", (code, signal) => {
				finish(
					new Error(
						`site serve-local.ts exited before ready (code=${String(code)}, signal=${String(signal)}). Logs:\n${logs.join("")}`,
					),
				);
			});
		});
	} catch (err) {
		await terminateChild(child);
		releasePort(port);
		if (envRoot) fs.rmSync(envRoot, { recursive: true, force: true });
		throw err;
	}

	let stopped = false;
	return {
		mode: "subprocess",
		port,
		origin: `http://127.0.0.1:${port}`,
		fixture: null,
		getLogs: () => logs.join(""),
		async stop() {
			if (stopped) return;
			stopped = true;
			await terminateChild(child);
			releasePort(port);
			if (envRoot) fs.rmSync(envRoot, { recursive: true, force: true });
		},
	};
}
