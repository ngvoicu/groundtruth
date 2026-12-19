import { type ChildProcess, spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { allocatePort, buildChildEnv, releasePort, terminateChild } from "../harness/sandbox.ts";

export interface MinimalReadingSpec {
	provider: string;
	model: string;
	access: "api" | "subscription";
	name?: string;
	contextWindow?: number;
	maxOutput?: number;
}

export interface MinimalSiteFixtureOptions {
	datasetVersion?: string;
	generatedAt?: string;
	readings?: readonly MinimalReadingSpec[];
	extraProviders?: readonly string[];
}

export interface MinimalSiteFixture {
	readonly datasetVersion: string;
	readonly generatedAt: string;
	readonly routes: ReadonlyMap<string, string>;
	getPayload(urlPath: string): string | null;
	getEtag(urlPath: string): string | null;
	handleRequest(req: http.IncomingMessage, res: http.ServerResponse): void;
}

/** providers.dev's public API, the only contract the fake site answers. */
export const SITE_API = "/api/v3";

export interface Snapshot {
	readonly contract_version: 3;
	readonly dataset_version: string;
	readonly generated_at: string;
}

const DEFAULT_MINIMAL_READINGS: readonly MinimalReadingSpec[] = [
	{ provider: "anthropic", model: "claude-sonnet-4-6", access: "api" },
	{ provider: "anthropic", model: "claude-opus-4-6", access: "api" },
	{ provider: "claude-subscription", model: "claude-sonnet-4-6", access: "subscription" },
	{ provider: "claude-subscription", model: "claude-opus-4-6", access: "subscription" },
	{ provider: "openai", model: "gpt-5.2", access: "api", contextWindow: 400000, maxOutput: 128000 },
	{
		provider: "openai-codex",
		model: "gpt-5.3-codex",
		access: "subscription",
		contextWindow: 400000,
		maxOutput: 128000,
	},
	{
		provider: "google",
		model: "gemini-2.5-pro",
		access: "api",
		contextWindow: 1048576,
		maxOutput: 65536,
	},
	{ provider: "openrouter", model: "anthropic/claude-sonnet-4-6", access: "api" },
];

/** One catalog entry as `/api/v3/readings/{provider}` publishes it: no price and no cache stated (both unknown). */
export function buildMinimalReading(spec: MinimalReadingSpec): Record<string, unknown> {
	return {
		model: spec.model,
		name: spec.name ?? `Synthetic ${spec.model}`,
		access: spec.access,
		limits: {
			input_window: { value: spec.contextWindow ?? 200000, source: "models.dev" },
			max_output: { value: spec.maxOutput ?? 64000, source: "models.dev" },
		},
		modalities: { input: ["text"], output: ["text"] },
	};
}

/** One `directory.pi_routes` row: the shards a Pi provider reaches with an API key and with a login. */
export interface PiRoute {
	readonly pi_provider: string;
	readonly api_key: readonly string[] | null;
	readonly login: readonly string[] | null;
}

/**
 * A complete `/api/v3/meta` for `providers` (each with its readings), every source healthy at `generated_at`, and the
 * Pi routes `piRoutes` (none by default).
 */
export function buildMeta(
	snapshot: Snapshot,
	providers: ReadonlyMap<string, readonly Record<string, unknown>[]>,
	piRoutes: readonly PiRoute[] = [],
): Record<string, unknown> {
	const ids = [...providers.keys()].sort();
	const entries = [...providers.values()].flat().filter((reading) => reading.listing_only !== true);
	const healthy = { ok: true, fetched_at: snapshot.generated_at, checked_at: snapshot.generated_at };
	return {
		...snapshot,
		counts: {
			entries: entries.length,
			providers: ids.length,
			models: new Set(entries.map((reading) => reading.model)).size,
			evaluated_entries: 0,
			corrected_entries: 0,
			added_providers: 0,
			cache_evaluations: 0,
			limit_evaluations: 0,
		},
		sources: {
			models: healthy,
			pi: healthy,
			listed: healthy,
			measurements: healthy,
			workday: { ok: true },
			provider_docs: { ok: true },
		},
		directory: { providers: ids, pi_routes: piRoutes },
		providers: ids.map((id) => {
			const own = (providers.get(id) ?? []).filter((reading) => reading.listing_only !== true);
			const access = new Set(own.map((reading) => reading.access));
			return {
				id,
				name: id,
				access: access.size === 1 ? [...access][0] : "unknown",
				entry_count: own.length,
			};
		}),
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

export function createMinimalSiteFixture(opts: MinimalSiteFixtureOptions = {}): MinimalSiteFixture {
	const datasetVersion = opts.datasetVersion ?? "e2e-minimal-20261206";
	const generatedAt = opts.generatedAt ?? "2026-12-06T00:00:00Z";
	const snapshot: Snapshot = { contract_version: 3, dataset_version: datasetVersion, generated_at: generatedAt };

	const grouped = new Map<string, Record<string, unknown>[]>();
	for (const spec of opts.readings ?? DEFAULT_MINIMAL_READINGS) {
		const list = grouped.get(spec.provider) ?? [];
		list.push(buildMinimalReading(spec));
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

	register(`${SITE_API}/meta`, buildMeta(snapshot, grouped));
	for (const provider of providers) {
		register(`${SITE_API}/readings/${provider}`, {
			meta: snapshot,
			data: { provider, readings: grouped.get(provider) ?? [] },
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
	/** When true (or when `siteDir` is omitted), fall back to the minimal in-memory server. */
	fallbackToMinimal?: boolean;
	/** Options used when running the minimal in-memory fallback server. */
	minimalFixture?: MinimalSiteFixtureOptions;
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
	readonly fixture: MinimalSiteFixture | null;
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
		const fixture = createMinimalSiteFixture(opts.minimalFixture);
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
