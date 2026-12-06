import { execFile } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { createJiti } from "jiti";

const execFileAsync = promisify(execFile);

export const DEFAULT_GATEWAY_DIR_NAME = "ext-gateway";
export const DEFAULT_KEEPER_DIR_NAME = "ext-keeper";

export interface UnpackedExtension {
	readonly dir: string;
	readonly packageName: string;
	readonly version: string;
	readonly entries: readonly string[];
	readonly primaryEntry: string;
}

function assertOutsideNodeModules(targetDir: string): void {
	const parts = path.resolve(targetDir).split(path.sep);
	if (parts.includes("node_modules")) {
		throw new Error(`Extension extraction target must live outside node_modules: ${targetDir}`);
	}
}

export async function packRepo(repoDir: string, outDir: string): Promise<string> {
	fs.mkdirSync(outDir, { recursive: true, mode: 0o700 });
	const { stdout } = await execFileAsync("npm", ["pack", "--pack-destination", outDir, "--silent"], {
		cwd: repoDir,
	});
	const lines = stdout
		.split(/\r?\n/)
		.map((l) => l.trim())
		.filter(Boolean);
	const filename = lines[lines.length - 1];
	if (!filename?.endsWith(".tgz")) {
		throw new Error(`Unexpected npm pack output from ${repoDir}: ${stdout}`);
	}
	const full = path.join(outDir, filename);
	if (!fs.existsSync(full)) {
		throw new Error(`Packed tarball missing at ${full}`);
	}
	return full;
}

function readAndVerifyExtensionManifest(destDir: string): UnpackedExtension {
	const pkgPath = path.join(destDir, "package.json");
	if (!fs.existsSync(pkgPath)) {
		throw new Error(`Unpacked extension missing package.json at ${destDir}`);
	}
	const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf8")) as {
		name?: string;
		version?: string;
		pi?: { extensions?: string[] };
	};

	const declared = Array.isArray(pkg.pi?.extensions) ? pkg.pi.extensions : [];
	const candidates = declared.length > 0 ? declared : [];
	if (candidates.length === 0) {
		for (const fallback of ["./extensions/index.ts", "./index.ts", "./index.js"]) {
			if (fs.existsSync(path.resolve(destDir, fallback))) {
				candidates.push(fallback);
				break;
			}
		}
	}

	if (candidates.length === 0) {
		throw new Error(`No extension entry found in ${destDir} (check package.json pi.extensions).`);
	}

	const entries: string[] = [];
	for (const rel of candidates) {
		const abs = path.resolve(destDir, rel);
		if (!abs.startsWith(`${path.resolve(destDir)}${path.sep}`)) {
			throw new Error(`Extension entry "${rel}" escapes ${destDir}`);
		}
		if (!fs.existsSync(abs)) {
			throw new Error(`Declared extension entry missing after unpack: ${abs}`);
		}
		entries.push(abs);
	}

	return {
		dir: path.resolve(destDir),
		packageName: pkg.name ?? path.basename(destDir),
		version: pkg.version ?? "0.0.0",
		entries,
		primaryEntry: entries[0],
	};
}

/**
 * Extract an `npm pack` `.tgz` tarball (or isolate an already-unpacked extension directory)
 * strictly outside `node_modules` into `<destDir>`.
 */
export async function unpackExtensionArtifact(artifactPath: string, destDir: string): Promise<UnpackedExtension> {
	const resolvedDest = path.resolve(destDir);
	assertOutsideNodeModules(resolvedDest);

	if (!fs.existsSync(artifactPath)) {
		throw new Error(`Extension artifact not found: ${artifactPath}`);
	}

	fs.rmSync(resolvedDest, { recursive: true, force: true });
	fs.mkdirSync(resolvedDest, { recursive: true, mode: 0o700 });

	const stat = fs.statSync(artifactPath);
	if (stat.isFile()) {
		await execFileAsync("tar", ["-xzf", artifactPath, "-C", resolvedDest, "--strip-components=1"]);
	} else if (stat.isDirectory()) {
		fs.cpSync(artifactPath, resolvedDest, {
			recursive: true,
			filter: (src) => {
				const base = path.basename(src);
				return base !== "node_modules" && base !== ".git";
			},
		});
	} else {
		throw new Error(`Unsupported artifact path type: ${artifactPath}`);
	}

	return readAndVerifyExtensionManifest(resolvedDest);
}

export async function unpackPairedExtensions(
	scratchDir: string,
	opts: { gatewayArtifact: string; keeperArtifact: string },
): Promise<{ gateway: UnpackedExtension; keeper: UnpackedExtension }> {
	const [gateway, keeper] = await Promise.all([
		unpackExtensionArtifact(opts.gatewayArtifact, path.join(scratchDir, DEFAULT_GATEWAY_DIR_NAME)),
		unpackExtensionArtifact(opts.keeperArtifact, path.join(scratchDir, DEFAULT_KEEPER_DIR_NAME)),
	]);
	return { gateway, keeper };
}

function resolvePiCodingAgentDir(): string {
	const entryPath = fileURLToPath(import.meta.resolve("@earendil-works/pi-coding-agent"));
	let cursor = path.dirname(entryPath);
	while (true) {
		const pkgPath = path.join(cursor, "package.json");
		if (fs.existsSync(pkgPath)) {
			try {
				const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf8")) as { name?: string };
				if (pkg.name === "@earendil-works/pi-coding-agent") {
					return cursor;
				}
			} catch {
				// Keep walking up
			}
		}
		const parent = path.dirname(cursor);
		if (parent === cursor) {
			throw new Error(`Could not locate @earendil-works/pi-coding-agent package root from ${entryPath}`);
		}
		cursor = parent;
	}
}

/**
 * Locate Pi's bundled CLI entrypoint (`dist/bundle/cli.js`) inside node_modules.
 * Never invokes `pi` from PATH.
 */
export function resolvePiCliPath(prefixDir?: string): string {
	if (prefixDir) {
		const explicit = path.resolve(prefixDir, "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js");
		if (!fs.existsSync(explicit)) {
			throw new Error(`Pi CLI bundle not found at ${explicit}`);
		}
		return explicit;
	}

	const pkgDir = resolvePiCodingAgentDir();
	const cliPath = path.resolve(pkgDir, "dist/bundle/cli.js");
	if (!fs.existsSync(cliPath)) {
		throw new Error(`Pi CLI bundle not found at ${cliPath}`);
	}
	return cliPath;
}

export function writePiPackagesSettings(
	agentDir: string,
	packageDirs: readonly string[],
	extra: Record<string, unknown> = {},
): string {
	fs.mkdirSync(agentDir, { recursive: true, mode: 0o700 });
	const settingsPath = path.join(agentDir, "settings.json");
	const payload = {
		...extra,
		packages: packageDirs.map((dir) => path.resolve(dir)),
	};
	fs.writeFileSync(settingsPath, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600 });
	return settingsPath;
}

export function buildPiCliArgs(opts: {
	extensionDirs?: readonly string[];
	extraArgs?: readonly string[];
	cliPath?: string;
	preloadPath?: string;
	prefixDir?: string;
}): string[] {
	const cliPath = opts.cliPath ?? resolvePiCliPath(opts.prefixDir);
	const args: string[] = [];
	if (opts.preloadPath) {
		args.push("--import", path.resolve(opts.preloadPath));
	}
	args.push(cliPath);
	for (const dir of opts.extensionDirs ?? []) {
		args.push("-e", path.resolve(dir));
	}
	if (opts.extraArgs) {
		args.push(...opts.extraArgs);
	}
	return args;
}

let cachedAliases: Record<string, string> | null = null;

/**
 * Module aliases matching `@earendil-works/pi-coding-agent`'s own `jiti` loader so unpacked
 * TypeScript extensions outside `node_modules` resolve Pi SDK imports consistently.
 */
export function getPiJitiAliases(): Record<string, string> {
	if (cachedAliases) return { ...cachedAliases };

	const piPkgDir = resolvePiCodingAgentDir();
	const piPkgJsonPath = path.join(piPkgDir, "package.json");
	const piRequire = createRequire(piPkgJsonPath);

	const tryResolve = (specifier: string): string | null => {
		try {
			return fileURLToPath(import.meta.resolve(specifier));
		} catch {
			try {
				return piRequire.resolve(specifier);
			} catch {
				return null;
			}
		}
	};

	const aliases: Record<string, string> = {};
	const setAlias = (key: string, target: string | null) => {
		if (target) aliases[key] = target;
	};

	const piCodingAgentEntry = path.resolve(piPkgDir, "dist/index.js");
	const piAiExtView = path.resolve(piPkgDir, "dist/core/extensions/pi-ai-extension-view.js");
	const piAiRoot = fs.existsSync(piAiExtView) ? piAiExtView : tryResolve("@earendil-works/pi-ai");
	const piAgentCore = tryResolve("@earendil-works/pi-agent-core");
	const piTui = tryResolve("@earendil-works/pi-tui");
	const piAiModels = tryResolve("@earendil-works/pi-ai/models");
	const piAiOauth = tryResolve("@earendil-works/pi-ai/oauth");
	const piAiProviders = tryResolve("@earendil-works/pi-ai/providers/all");
	const typebox = tryResolve("typebox");
	const typeboxCompile = tryResolve("typebox/compile");
	const typeboxValue = tryResolve("typebox/value");

	setAlias("@earendil-works/pi-coding-agent", piCodingAgentEntry);
	setAlias("@earendil-works/pi-agent-core", piAgentCore);
	setAlias("@earendil-works/pi-tui", piTui);
	setAlias("@earendil-works/pi-ai/providers/all", piAiProviders);
	setAlias("@earendil-works/pi-ai/compat", piAiRoot);
	setAlias("@earendil-works/pi-ai/models", piAiModels);
	setAlias("@earendil-works/pi-ai/oauth", piAiOauth);
	setAlias("@earendil-works/pi-ai", piAiRoot);

	// Legacy namespace compatibility mirroring Pi's extension loader
	setAlias("@mariozechner/pi-coding-agent", piCodingAgentEntry);
	setAlias("@mariozechner/pi-agent-core", piAgentCore);
	setAlias("@mariozechner/pi-tui", piTui);
	setAlias("@mariozechner/pi-ai/providers/all", piAiProviders);
	setAlias("@mariozechner/pi-ai/compat", piAiRoot);
	setAlias("@mariozechner/pi-ai/models", piAiModels);
	setAlias("@mariozechner/pi-ai/oauth", piAiOauth);
	setAlias("@mariozechner/pi-ai", piAiRoot);

	setAlias("typebox", typebox);
	setAlias("typebox/compile", typeboxCompile);
	setAlias("typebox/value", typeboxValue);
	setAlias("@sinclair/typebox", typebox);
	setAlias("@sinclair/typebox/compile", typeboxCompile);
	setAlias("@sinclair/typebox/value", typeboxValue);

	cachedAliases = aliases;
	return { ...aliases };
}

export function resolveExtensionEntry(extDirOrEntry: string): string {
	const resolved = path.resolve(extDirOrEntry);
	if (!fs.existsSync(resolved)) {
		throw new Error(`Extension path does not exist: ${resolved}`);
	}
	if (fs.statSync(resolved).isFile()) {
		return resolved;
	}
	return readAndVerifyExtensionManifest(resolved).primaryEntry;
}

export async function loadExtensionModule<T extends Record<string, unknown> = Record<string, unknown>>(
	extDirOrEntry: string,
	opts: { moduleCache?: boolean; alias?: Record<string, string> } = {},
): Promise<{ entryPath: string; mod: T }> {
	const entryPath = resolveExtensionEntry(extDirOrEntry);
	const jiti = createJiti(import.meta.url, {
		alias: {
			...getPiJitiAliases(),
			...opts.alias,
		},
		moduleCache: opts.moduleCache ?? false,
		interopDefault: false,
	});
	const mod = (await jiti.import(entryPath)) as T;
	return { entryPath, mod };
}

export type KnownExtensionFactoryName = "createProvimuxExtension" | "createCacheKeeperExtension";

export async function loadExtensionFactory<TFactory extends (...args: any[]) => any = (...args: any[]) => any>(
	extDirOrEntry: string,
	factoryName: KnownExtensionFactoryName,
	opts: { moduleCache?: boolean; alias?: Record<string, string> } = {},
): Promise<{ entryPath: string; factory: TFactory; defaultExport: unknown }> {
	const { entryPath, mod } = await loadExtensionModule(extDirOrEntry, opts);
	const candidate = mod[factoryName];
	if (typeof candidate !== "function") {
		throw new Error(
			`Extension module at ${entryPath} does not export function "${factoryName}" (exports: ${Object.keys(mod).join(", ") || "none"}).`,
		);
	}
	return {
		entryPath,
		factory: candidate as TFactory,
		defaultExport: mod.default,
	};
}
