import type { ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const CONTAINER_SENTINEL_ENV = "PI_STACK_E2E_CONTAINER";
export const CONTAINER_MARKER_FILES = ["/etc/pi-stack-e2e-container", "/.dockerenv", "/run/.containerenv"] as const;

export const FORBIDDEN_PORTS = new Set<number>([8317, 8787]);
export const PORT_RANGE_START = 18510;
export const PORT_RANGE_END = 18599;

export const VENDOR_HOSTS = [
	"api.anthropic.com",
	"platform.claude.com",
	"chatgpt.com",
	"auth.openai.com",
	"api.openai.com",
	"generativelanguage.googleapis.com",
	"openrouter.ai",
	"ai-gateway.vercel.sh",
	"pi.dev",
] as const;

export const PROVIDERS_DEV_HOST = "providers.dev";
export const ALL_FAKE_HOSTS = [...VENDOR_HOSTS, PROVIDERS_DEV_HOST] as const;

export type PdevSourceMode = "local" | "live";

export const ALLOWED_CHILD_ENV_KEYS = [
	"PATH",
	"LANG",
	"LC_ALL",
	"TZ",
	"TERM",
	"NO_COLOR",
	"SSL_CERT_FILE",
	"NODE_EXTRA_CA_CERTS",
	"PI_STACK_E2E_CONTAINER",
	"PDEV_SOURCE",
	"PI_OFFLINE",
	"PI_E2E_NET_LOG",
	"E2E_CERT_DIR",
	"E2E_PROVIMUX_BIN",
	"E2E_SITE_DIR",
	"E2E_GATEWAY_EXT",
	"E2E_KEEPER_EXT",
] as const;

const FORBIDDEN_HOME_SUBDIRS = [".pi", ".claude", ".codex"] as const;

const INITIAL_PROCESS_HOME = captureRealHome();
const allocatedPorts = new Set<number>();

function captureRealHome(): string | null {
	try {
		const info = os.userInfo();
		if (info.homedir) return path.resolve(info.homedir);
	} catch {
		// Fall through to env HOME
	}
	return process.env.HOME ? path.resolve(process.env.HOME) : null;
}

export class SandboxViolationError extends Error {
	readonly code: string;

	constructor(code: string, message: string) {
		super(message);
		this.name = "SandboxViolationError";
		this.code = code;
	}
}

export interface ContainerCheckOptions {
	env?: NodeJS.ProcessEnv;
	platform?: NodeJS.Platform;
	existsSync?: (filePath: string) => boolean;
}

export function assertInsideContainer(opts: ContainerCheckOptions = {}): void {
	const env = opts.env ?? process.env;
	const platform = opts.platform ?? process.platform;
	const exists = opts.existsSync ?? fs.existsSync;

	if (env[CONTAINER_SENTINEL_ENV] !== "1") {
		throw new SandboxViolationError(
			"OUTSIDE_CONTAINER_SENTINEL",
			`Refusing to run outside the E2E container: ${CONTAINER_SENTINEL_ENV} must be "1" (use scripts/run.sh).`,
		);
	}
	if (platform !== "linux") {
		throw new SandboxViolationError(
			"OUTSIDE_CONTAINER_PLATFORM",
			`Refusing to run on non-Linux platform "${platform}": E2E suite must run inside the Linux Docker container.`,
		);
	}
	const hasMarker = CONTAINER_MARKER_FILES.some((marker) => {
		try {
			return exists(marker);
		} catch {
			return false;
		}
	});
	if (!hasMarker) {
		throw new SandboxViolationError(
			"OUTSIDE_CONTAINER_MARKER",
			`Refusing to run without a container marker file (${CONTAINER_MARKER_FILES.join(", ")}).`,
		);
	}
}

export function getPdevSource(env: NodeJS.ProcessEnv = process.env): PdevSourceMode {
	const raw = env.PDEV_SOURCE ?? "local";
	if (raw === "local" || raw === "live") {
		return raw;
	}
	throw new SandboxViolationError("INVALID_PDEV_SOURCE", `Invalid PDEV_SOURCE "${raw}": expected "local" or "live".`);
}

export function assertAllowedPort(port: number): number {
	if (!Number.isInteger(port) || port < 1 || port > 65535) {
		throw new SandboxViolationError("INVALID_PORT", `Invalid TCP port: ${String(port)}`);
	}
	if (FORBIDDEN_PORTS.has(port)) {
		throw new SandboxViolationError(
			"FORBIDDEN_PORT",
			`Refusing forbidden host/gateway port ${port} (8317 and 8787 are never permitted).`,
		);
	}
	return port;
}

function tryBindPort(port: number, host: string): Promise<number | null> {
	return new Promise((resolve) => {
		const srv = net.createServer();
		srv.unref();
		srv.once("error", () => {
			resolve(null);
		});
		srv.listen({ port, host, exclusive: true }, () => {
			const addr = srv.address();
			const bound = typeof addr === "object" && addr !== null ? addr.port : null;
			srv.close(() => resolve(bound));
		});
	});
}

export interface AllocatePortOptions {
	preferred?: number;
	host?: string;
}

export async function allocatePort(opts: AllocatePortOptions = {}): Promise<number> {
	const host = opts.host ?? "127.0.0.1";
	if (opts.preferred !== undefined) {
		const checked = assertAllowedPort(opts.preferred);
		const bound = await tryBindPort(checked, host);
		if (bound === null) {
			throw new SandboxViolationError("PORT_UNAVAILABLE", `Preferred port ${checked} is already in use on ${host}.`);
		}
		allocatedPorts.add(bound);
		return bound;
	}

	for (let port = PORT_RANGE_START; port <= PORT_RANGE_END; port++) {
		if (FORBIDDEN_PORTS.has(port) || allocatedPorts.has(port)) continue;
		const bound = await tryBindPort(port, host);
		if (bound !== null) {
			allocatedPorts.add(bound);
			return bound;
		}
	}

	for (let attempt = 0; attempt < 20; attempt++) {
		const bound = await tryBindPort(0, host);
		if (bound !== null && !FORBIDDEN_PORTS.has(bound) && !allocatedPorts.has(bound)) {
			allocatedPorts.add(bound);
			return bound;
		}
	}

	throw new SandboxViolationError("NO_FREE_PORT", `Unable to allocate a free local port on ${host}.`);
}

export function releasePort(port: number): void {
	allocatedPorts.delete(port);
}

export interface ZeroEgressResult {
	ok: true;
	code: string;
	syscall: string | null;
	message: string;
	durationMs: number;
}

export function verifyZeroEgress(
	opts: { host?: string; port?: number; timeoutMs?: number; env?: NodeJS.ProcessEnv } = {},
): Promise<ZeroEgressResult> {
	const mode = getPdevSource(opts.env);
	if (mode !== "local") {
		throw new SandboxViolationError(
			"ZERO_EGRESS_REQUIRES_LOCAL",
			`verifyZeroEgress() can only assert unreachable network when PDEV_SOURCE=local (got "${mode}").`,
		);
	}
	const host = opts.host ?? "1.1.1.1";
	const port = opts.port ?? 443;
	const timeoutMs = opts.timeoutMs ?? 3000;

	return new Promise((resolve, reject) => {
		const start = Date.now();
		const socket = net.createConnection({ host, port });
		const timer = setTimeout(() => {
			socket.destroy();
			reject(
				new SandboxViolationError(
					"EGRESS_CHECK_TIMEOUT",
					`Expected immediate unreachable error connecting to ${host}:${port}, timed out after ${timeoutMs}ms.`,
				),
			);
		}, timeoutMs);

		socket.once("connect", () => {
			clearTimeout(timer);
			socket.destroy();
			reject(
				new SandboxViolationError(
					"EGRESS_ALLOWED",
					`Unexpected network egress succeeded to ${host}:${port} in local mode (container must use --network none).`,
				),
			);
		});

		socket.once("error", (err: NodeJS.ErrnoException) => {
			clearTimeout(timer);
			const durationMs = Date.now() - start;
			const code = err.code ?? "UNKNOWN";
			if (code === "ENETUNREACH" || code === "EHOSTUNREACH") {
				resolve({
					ok: true,
					code,
					syscall: err.syscall ?? null,
					message: err.message,
					durationMs,
				});
				return;
			}
			reject(
				new SandboxViolationError(
					"EGRESS_UNEXPECTED_ERROR",
					`Expected ENETUNREACH or EHOSTUNREACH for ${host}:${port}, got ${code}: ${err.message}`,
				),
			);
		});
	});
}

function canonicalizePath(target: string): string {
	const resolved = path.resolve(target);
	try {
		return fs.realpathSync.native(resolved);
	} catch {
		const parent = path.dirname(resolved);
		if (parent !== resolved) {
			try {
				return path.join(fs.realpathSync.native(parent), path.basename(resolved));
			} catch {
				return resolved;
			}
		}
		return resolved;
	}
}

function pathsOverlap(a: string, b: string): boolean {
	if (a === b) return true;
	const aPrefix = a.endsWith(path.sep) ? a : `${a}${path.sep}`;
	const bPrefix = b.endsWith(path.sep) ? b : `${b}${path.sep}`;
	return a.startsWith(bPrefix) || b.startsWith(aPrefix);
}

export function assertNoForbiddenStateOverlap(candidatePath: string, realHome?: string | null): void {
	if (!candidatePath?.trim()) {
		throw new SandboxViolationError("EMPTY_PATH", "Sandbox path must be a non-empty absolute path.");
	}
	const resolvedCandidate = canonicalizePath(candidatePath);
	const homes = new Set<string>();
	if (INITIAL_PROCESS_HOME) homes.add(canonicalizePath(INITIAL_PROCESS_HOME));
	if (realHome) homes.add(canonicalizePath(realHome));

	for (const home of homes) {
		if (resolvedCandidate === home) {
			throw new SandboxViolationError(
				"FORBIDDEN_STATE_OVERLAP",
				`Refusing sandbox path "${resolvedCandidate}": overlaps real home directory.`,
			);
		}
		for (const subdir of FORBIDDEN_HOME_SUBDIRS) {
			const forbidden = canonicalizePath(path.join(home, subdir));
			if (pathsOverlap(resolvedCandidate, forbidden)) {
				throw new SandboxViolationError(
					"FORBIDDEN_STATE_OVERLAP",
					`Refusing sandbox path "${resolvedCandidate}": overlaps protected state directory (~/${subdir}).`,
				);
			}
		}
	}
}

export interface BuildChildEnvOptions {
	homeDir: string;
	agentDir: string;
	tmpDir: string;
	xdgConfigHome?: string;
	xdgCacheHome?: string;
	sourceEnv?: NodeJS.ProcessEnv;
	extra?: Record<string, string | undefined>;
	realHome?: string | null;
}

export function buildChildEnv(opts: BuildChildEnvOptions): NodeJS.ProcessEnv {
	const source = opts.sourceEnv ?? process.env;
	const realHome = opts.realHome ?? source.HOME ?? INITIAL_PROCESS_HOME;

	const xdgConfigHome = opts.xdgConfigHome ?? path.join(opts.homeDir, ".config");
	const xdgCacheHome = opts.xdgCacheHome ?? path.join(opts.homeDir, ".cache");

	for (const p of [opts.homeDir, opts.agentDir, opts.tmpDir, xdgConfigHome, xdgCacheHome]) {
		assertNoForbiddenStateOverlap(p, realHome);
	}

	const env: NodeJS.ProcessEnv = {};
	for (const key of ALLOWED_CHILD_ENV_KEYS) {
		const value = source[key];
		if (value !== undefined) {
			env[key] = value;
		}
	}

	if (!env.PATH) {
		env.PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
	}

	env.HOME = path.resolve(opts.homeDir);
	env.PI_CODING_AGENT_DIR = path.resolve(opts.agentDir);
	env.TMPDIR = path.resolve(opts.tmpDir);
	env.XDG_CONFIG_HOME = path.resolve(xdgConfigHome);
	env.XDG_CACHE_HOME = path.resolve(xdgCacheHome);

	if (opts.extra) {
		for (const [key, value] of Object.entries(opts.extra)) {
			if (value === undefined) {
				delete env[key];
				continue;
			}
			if (key === "HOME" || key === "PI_CODING_AGENT_DIR" || key === "TMPDIR") {
				assertNoForbiddenStateOverlap(value, realHome);
			}
			env[key] = value;
		}
	}

	return env;
}

export function resolvePreloadPath(): string {
	const here = path.dirname(fileURLToPath(import.meta.url));
	const preload = path.resolve(here, "preload.mjs");
	if (!fs.existsSync(preload)) {
		throw new SandboxViolationError("MISSING_PRELOAD", `Preload script not found at ${preload}`);
	}
	return preload;
}

export async function terminateChild(child: ChildProcess, graceMs = 3000): Promise<void> {
	if (child.exitCode !== null || child.signalCode !== null) {
		return;
	}
	await new Promise<void>((resolve) => {
		let settled = false;
		const finish = () => {
			if (settled) return;
			settled = true;
			clearTimeout(killTimer);
			clearTimeout(hardTimer);
			resolve();
		};
		child.once("exit", finish);
		child.once("close", finish);

		try {
			child.kill("SIGTERM");
		} catch {
			finish();
			return;
		}

		const killTimer = setTimeout(() => {
			if (child.exitCode === null && child.signalCode === null) {
				try {
					child.kill("SIGKILL");
				} catch {
					finish();
				}
			}
		}, graceMs);
		killTimer.unref();

		const hardTimer = setTimeout(finish, graceMs + 2000);
		hardTimer.unref();
	});
}

export interface SandboxContext {
	readonly rootDir: string;
	readonly homeDir: string;
	readonly agentDir: string;
	readonly tmpDir: string;
	readonly xdgConfigHome: string;
	readonly xdgCacheHome: string;
	readonly workDir: string;
	childEnv(extra?: Record<string, string | undefined>, sourceEnv?: NodeJS.ProcessEnv): NodeJS.ProcessEnv;
	makeSubdir(name: string, mode?: number): string;
	trackChild(child: ChildProcess): ChildProcess;
	onCleanup(fn: () => void | Promise<void>): void;
	dispose(): Promise<void>;
}

export function createSandbox(prefix = "pi-e2e-"): SandboxContext {
	assertInsideContainer();

	const baseTmp = "/tmp";
	const rootDir = fs.mkdtempSync(path.join(baseTmp, prefix));
	fs.chmodSync(rootDir, 0o700);

	const makeDir = (rel: string): string => {
		const full = path.join(rootDir, rel);
		fs.mkdirSync(full, { recursive: true, mode: 0o700 });
		fs.chmodSync(full, 0o700);
		return full;
	};

	const homeDir = makeDir("home");
	const agentDir = makeDir("agent");
	const tmpDir = makeDir("tmp");
	const xdgConfigHome = makeDir("xdg-config");
	const xdgCacheHome = makeDir("xdg-cache");
	const workDir = makeDir("work");

	const children = new Set<ChildProcess>();
	const hooks: Array<() => void | Promise<void>> = [];
	let disposed = false;

	const disposeSyncFallback = () => {
		for (const child of children) {
			if (child.exitCode === null && child.signalCode === null) {
				try {
					child.kill("SIGKILL");
				} catch {
					// Ignore already exited child
				}
			}
		}
		try {
			fs.rmSync(rootDir, { recursive: true, force: true });
		} catch {
			// Best effort on abrupt signal
		}
	};

	const onSignal = (signal: NodeJS.Signals) => {
		disposeSyncFallback();
		process.off("SIGINT", onSignal);
		process.off("SIGTERM", onSignal);
		process.kill(process.pid, signal);
	};

	process.on("SIGINT", onSignal);
	process.on("SIGTERM", onSignal);

	return {
		rootDir,
		homeDir,
		agentDir,
		tmpDir,
		xdgConfigHome,
		xdgCacheHome,
		workDir,

		childEnv(extra?: Record<string, string | undefined>, sourceEnv?: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
			return buildChildEnv({
				homeDir,
				agentDir,
				tmpDir,
				xdgConfigHome,
				xdgCacheHome,
				sourceEnv,
				extra,
			});
		},

		makeSubdir(name: string, mode = 0o700): string {
			const safe = path.resolve(rootDir, name);
			if (safe !== rootDir && !safe.startsWith(`${rootDir}${path.sep}`)) {
				throw new SandboxViolationError("ESCAPE_SANDBOX", `Subdir "${name}" escapes sandbox root.`);
			}
			fs.mkdirSync(safe, { recursive: true, mode });
			fs.chmodSync(safe, mode);
			return safe;
		},

		trackChild(child: ChildProcess): ChildProcess {
			children.add(child);
			child.once("exit", () => {
				children.delete(child);
			});
			return child;
		},

		onCleanup(fn: () => void | Promise<void>): void {
			hooks.push(fn);
		},

		async dispose(): Promise<void> {
			if (disposed) return;
			disposed = true;
			process.off("SIGINT", onSignal);
			process.off("SIGTERM", onSignal);

			const errors: unknown[] = [];
			for (let i = hooks.length - 1; i >= 0; i--) {
				try {
					await hooks[i]();
				} catch (err) {
					errors.push(err);
				}
			}

			await Promise.all(Array.from(children).map((child) => terminateChild(child)));
			children.clear();

			fs.rmSync(rootDir, { recursive: true, force: true });

			if (errors.length > 0) {
				throw new AggregateError(errors, `Sandbox dispose encountered ${errors.length} cleanup error(s).`);
			}
		},
	};
}
