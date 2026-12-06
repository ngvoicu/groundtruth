import { type ChildProcess, spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { allocatePort, buildChildEnv, releasePort, terminateChild } from "../harness/sandbox.ts";

export interface ModelAliasRow {
	name: string;
	alias: string;
	displayName?: string;
	fork?: boolean;
	forceMapping?: boolean;
}

export interface ClaudeOAuthAccountSpec {
	/** Short filename identifier, e.g. "a" or "b" (written to `claude-<id>.json`). */
	id: string;
	priority?: number;
	weight?: number;
	email?: string;
	accountUuid?: string;
	organizationUuid?: string;
	organizationType?: string;
	rateLimitTier?: string;
	accessToken?: string;
	refreshToken?: string;
	lastRefresh?: string;
	expired?: string;
	/** Always populated by default (64-hex) so provimux does not rewrite auth files on first POST. */
	deviceIds?: string[];
	modelAliases?: ModelAliasRow[];
}

export interface CodexOAuthAccountSpec {
	id: string;
	priority?: number;
	weight?: number;
	email?: string;
	accountId?: string;
	planType?: string;
	accessToken?: string;
	refreshToken?: string;
	idToken?: string;
	lastRefresh?: string;
	expired?: string;
	modelAliases?: ModelAliasRow[];
}

export interface ApiKeyEntrySpec {
	apiKey: string;
	weight?: number;
}

export interface ClaudeApiKeyGroupSpec {
	name: string;
	priority?: number;
	prefix?: string;
	baseUrl?: string;
	fixedModels?: boolean;
	models?: ModelAliasRow[];
	excludedModels?: string[];
	keys: ApiKeyEntrySpec[];
}

export interface GeminiApiKeyGroupSpec {
	name: string;
	priority?: number;
	prefix?: string;
	baseUrl?: string;
	models?: ModelAliasRow[];
	excludedModels?: string[];
	keys: ApiKeyEntrySpec[];
}

export interface OpenAICompatGroupSpec {
	name: string;
	priority?: number;
	prefix?: string;
	baseUrl: string;
	fixedModels?: boolean;
	models?: ModelAliasRow[];
	excludedModels?: string[];
	keys: ApiKeyEntrySpec[];
}

export interface ProvimuxProcessOptions {
	binPath?: string;
	workDir: string;
	port?: number;
	kvDbPath?: string;
	clientApiKeys?: string[];
	managementKey?: string;
	publishedLists?: boolean;
	liveLists?: boolean;
	answeredBy?: boolean;
	onlyVirtualModels?: boolean | { enabled: boolean; keep?: string[] };
	debug?: boolean;
	claudeOAuthAccounts?: ClaudeOAuthAccountSpec[];
	codexOAuthAccounts?: CodexOAuthAccountSpec[];
	claudeApiKeys?: ClaudeApiKeyGroupSpec[];
	codexApiKeys?: ClaudeApiKeyGroupSpec[];
	geminiApiKeys?: GeminiApiKeyGroupSpec[];
	openaiCompatibility?: OpenAICompatGroupSpec[];
	oauthModelAliases?: Record<string, ModelAliasRow[]>;
	/** Model IDs that must appear in `GET /v1/models` before readiness completes. */
	expectedModels?: string[];
	/** Wait for `GET /v8/management/provimux/model-lists` `readings.state === "held"` during start. */
	waitForReadingsHeld?: boolean;
	readyTimeoutMs?: number;
	extraEnv?: Record<string, string | undefined>;
}

export interface HttpResponseSnapshot {
	status: number;
	headers: http.IncomingHttpHeaders;
	body: string;
}

export interface JsonResponseSnapshot<T = any> extends HttpResponseSnapshot {
	json: T | null;
}

export interface SseEvent {
	event: string | null;
	data: string;
}

export function makeSyntheticHex64(seed: string): string {
	return crypto.createHash("sha256").update(`pi-stack-e2e:${seed}`, "utf8").digest("hex");
}

export function makeSyntheticUuid(index: number): string {
	const tail = String(index).padStart(12, "0").slice(-12);
	return `00000000-0000-4000-8000-${tail}`;
}

export function makeSyntheticEmail(label: string): string {
	return [label, "synth.invalid"].join("@");
}

export function makeSyntheticClaudeAccessToken(tag: string): string {
	return ["sk", "ant", "oat01", "e2e", tag, "0".repeat(20)].join("-");
}

export function makeSyntheticClaudeRefreshToken(tag: string): string {
	return ["sk", "ant", "ort01", "e2e", tag, "0".repeat(20)].join("-");
}

export function makeSyntheticClaudeApiKey(tag: string): string {
	return ["sk", "ant", "api03", "e2e", tag, "0".repeat(20)].join("-");
}

export function makeSyntheticCodexToken(kind: "at" | "rt", tag: string): string {
	return ["oa", "codex", kind, "e2e", tag, "0".repeat(20)].join("-");
}

export function parseSseStream(text: string): SseEvent[] {
	const events: SseEvent[] = [];
	for (const block of text.split(/\r?\n\r?\n/)) {
		if (!block.trim()) continue;
		let event: string | null = null;
		const dataLines: string[] = [];
		for (const line of block.split(/\r?\n/)) {
			if (line.startsWith(":")) continue;
			const colon = line.indexOf(":");
			if (colon === -1) continue;
			const field = line.slice(0, colon);
			let value = line.slice(colon + 1);
			if (value.startsWith(" ")) value = value.slice(1);
			if (field === "event") event = value;
			else if (field === "data") dataLines.push(value);
		}
		if (event !== null || dataLines.length > 0) {
			events.push({ event, data: dataLines.join("\n") });
		}
	}
	return events;
}

export interface DefaultClaudePoolOptions {
	upstreamModel?: string;
	singleAlias?: string;
	pooledAlias?: string;
	pooledModels?: string[];
	oauthPriority?: number;
	fallbackPriority?: number;
	expired?: string;
}

/**
 * Build two equal-priority synthetic Claude OAuth logins (A, B) plus a lower-priority
 * fallback Claude API key (K) sharing a single-model alias and optional pooled alias.
 */
export function buildDefaultClaudePool(opts: DefaultClaudePoolOptions = {}): {
	claudeOAuthAccounts: ClaudeOAuthAccountSpec[];
	claudeApiKeys: ClaudeApiKeyGroupSpec[];
	singleAlias: string;
	pooledAlias: string | null;
	expectedModels: string[];
} {
	const upstreamModel = opts.upstreamModel ?? "claude-sonnet-4-6";
	const singleAlias = opts.singleAlias ?? "e2e-sonnet";
	const oauthPriority = opts.oauthPriority ?? 10;
	const fallbackPriority = opts.fallbackPriority ?? 1;
	const pooledAlias = opts.pooledAlias ?? null;
	const pooledModels = opts.pooledModels ?? ["claude-sonnet-4-6", "claude-opus-4-6"];

	const aliases: ModelAliasRow[] = [{ name: upstreamModel, alias: singleAlias }];
	if (pooledAlias) {
		for (const modelName of pooledModels) {
			aliases.push({ name: modelName, alias: pooledAlias });
		}
	}

	const claudeOAuthAccounts: ClaudeOAuthAccountSpec[] = [
		{
			id: "oauth-a",
			priority: oauthPriority,
			accountUuid: makeSyntheticUuid(101),
			organizationUuid: makeSyntheticUuid(201),
			email: makeSyntheticEmail("claude-a"),
			accessToken: makeSyntheticClaudeAccessToken("oauth-a"),
			refreshToken: makeSyntheticClaudeRefreshToken("oauth-a"),
			deviceIds: [makeSyntheticHex64("claude-oauth-a")],
			expired: opts.expired,
			modelAliases: aliases,
		},
		{
			id: "oauth-b",
			priority: oauthPriority,
			accountUuid: makeSyntheticUuid(102),
			organizationUuid: makeSyntheticUuid(202),
			email: makeSyntheticEmail("claude-b"),
			accessToken: makeSyntheticClaudeAccessToken("oauth-b"),
			refreshToken: makeSyntheticClaudeRefreshToken("oauth-b"),
			deviceIds: [makeSyntheticHex64("claude-oauth-b")],
			expired: opts.expired,
			modelAliases: aliases,
		},
	];

	const claudeApiKeys: ClaudeApiKeyGroupSpec[] = [
		{
			name: "claude-fallback-k",
			priority: fallbackPriority,
			fixedModels: true,
			models: aliases,
			keys: [{ apiKey: makeSyntheticClaudeApiKey("fallback-k") }],
		},
	];

	const expectedModels = pooledAlias ? [singleAlias, pooledAlias] : [singleAlias];
	return { claudeOAuthAccounts, claudeApiKeys, singleAlias, pooledAlias, expectedModels };
}

function yamlStr(value: string): string {
	return JSON.stringify(value);
}

function renderModelRows(indent: string, rows: readonly ModelAliasRow[]): string[] {
	const lines: string[] = [];
	for (const row of rows) {
		lines.push(`${indent}- name: ${yamlStr(row.name)}`);
		lines.push(`${indent}  alias: ${yamlStr(row.alias)}`);
		if (row.displayName !== undefined) {
			lines.push(`${indent}  display-name: ${yamlStr(row.displayName)}`);
		}
		if (row.fork !== undefined) {
			lines.push(`${indent}  fork: ${row.fork ? "true" : "false"}`);
		}
		if (row.forceMapping !== undefined) {
			lines.push(`${indent}  force-mapping: ${row.forceMapping ? "true" : "false"}`);
		}
	}
	return lines;
}

function renderApiKeysList(indent: string, keys: readonly ApiKeyEntrySpec[]): string[] {
	const lines: string[] = [];
	for (const k of keys) {
		lines.push(`${indent}- api-key: ${yamlStr(k.apiKey)}`);
		if (k.weight !== undefined) {
			lines.push(`${indent}  weight: ${k.weight}`);
		}
	}
	return lines;
}

export function renderProvimuxV8Config(params: {
	port: number;
	authDir: string;
	kvDbPath: string;
	clientApiKeys: readonly string[];
	managementKey: string;
	publishedLists: boolean;
	liveLists: boolean;
	answeredBy: boolean;
	onlyVirtualModels: { enabled: boolean; keep: readonly string[] };
	debug: boolean;
	claudeApiKeys: readonly ClaudeApiKeyGroupSpec[];
	codexApiKeys: readonly ClaudeApiKeyGroupSpec[];
	geminiApiKeys: readonly GeminiApiKeyGroupSpec[];
	openaiCompatibility: readonly OpenAICompatGroupSpec[];
	oauthModelAliases: Record<string, readonly ModelAliasRow[]>;
}): string {
	const lines: string[] = [
		"config-version: 8",
		"models:",
		`  published-lists: ${params.publishedLists ? "true" : "false"}`,
		`  live-lists: ${params.liveLists ? "true" : "false"}`,
		`  answered-by: ${params.answeredBy ? "true" : "false"}`,
		"  only-virtual-models:",
		`    enabled: ${params.onlyVirtualModels.enabled ? "true" : "false"}`,
	];

	if (params.onlyVirtualModels.keep.length === 0) {
		lines.push("    keep: []");
	} else {
		lines.push("    keep:");
		for (const name of params.onlyVirtualModels.keep) {
			lines.push(`      - ${yamlStr(name)}`);
		}
	}

	lines.push(
		"server:",
		'  host: "127.0.0.1"',
		`  port: ${params.port}`,
		"  shutdown-timeout: 0",
		"  restart-drain-seconds: 0",
		"  kv-store:",
		"    disabled: false",
		`    path: ${yamlStr(params.kvDbPath)}`,
		"management:",
		"  allow-remote: false",
		`  secret-key: ${yamlStr(params.managementKey)}`,
		"  disable-control-panel: true",
		"  disable-auto-update-panel: true",
		"access:",
		"  api-keys:",
	);

	for (const key of params.clientApiKeys) {
		lines.push(`    - ${yamlStr(key)}`);
	}

	lines.push("oauth:", `  auth-dir: ${yamlStr(params.authDir)}`);
	const oauthAliasEntries = Object.entries(params.oauthModelAliases).filter(([, rows]) => rows.length > 0);
	if (oauthAliasEntries.length > 0) {
		lines.push("  model-alias:");
		for (const [provider, rows] of oauthAliasEntries) {
			lines.push(`    ${provider}:`);
			lines.push(...renderModelRows("      ", rows));
		}
	}

	const hasApiKeys =
		params.claudeApiKeys.length > 0 ||
		params.codexApiKeys.length > 0 ||
		params.geminiApiKeys.length > 0 ||
		params.openaiCompatibility.length > 0;
	if (hasApiKeys) {
		lines.push("api-keys:");
		if (params.claudeApiKeys.length > 0) {
			lines.push("  claude:");
			for (const group of params.claudeApiKeys) {
				lines.push(`    - name: ${yamlStr(group.name)}`);
				if (group.priority !== undefined) lines.push(`      priority: ${group.priority}`);
				if (group.prefix) lines.push(`      prefix: ${yamlStr(group.prefix)}`);
				if (group.baseUrl) lines.push(`      base-url: ${yamlStr(group.baseUrl)}`);
				if (group.fixedModels !== undefined) {
					lines.push(`      fixed-models: ${group.fixedModels ? "true" : "false"}`);
				}
				if (group.models && group.models.length > 0) {
					lines.push("      models:");
					lines.push(...renderModelRows("        ", group.models));
				}
				if (group.excludedModels && group.excludedModels.length > 0) {
					lines.push("      excluded-models:");
					for (const ex of group.excludedModels) lines.push(`        - ${yamlStr(ex)}`);
				}
				lines.push("      keys:");
				lines.push(...renderApiKeysList("        ", group.keys));
			}
		}

		if (params.codexApiKeys.length > 0) {
			lines.push("  codex:");
			for (const group of params.codexApiKeys) {
				lines.push(`    - name: ${yamlStr(group.name)}`);
				if (group.priority !== undefined) lines.push(`      priority: ${group.priority}`);
				if (group.prefix) lines.push(`      prefix: ${yamlStr(group.prefix)}`);
				if (group.baseUrl) lines.push(`      base-url: ${yamlStr(group.baseUrl)}`);
				if (group.fixedModels !== undefined) {
					lines.push(`      fixed-models: ${group.fixedModels ? "true" : "false"}`);
				}
				if (group.models && group.models.length > 0) {
					lines.push("      models:");
					lines.push(...renderModelRows("        ", group.models));
				}
				if (group.excludedModels && group.excludedModels.length > 0) {
					lines.push("      excluded-models:");
					for (const ex of group.excludedModels) lines.push(`        - ${yamlStr(ex)}`);
				}
				lines.push("      keys:");
				lines.push(...renderApiKeysList("        ", group.keys));
			}
		}

		if (params.geminiApiKeys.length > 0) {
			lines.push("  gemini:");
			for (const group of params.geminiApiKeys) {
				lines.push(`    - name: ${yamlStr(group.name)}`);
				if (group.priority !== undefined) lines.push(`      priority: ${group.priority}`);
				if (group.prefix) lines.push(`      prefix: ${yamlStr(group.prefix)}`);
				if (group.baseUrl) lines.push(`      base-url: ${yamlStr(group.baseUrl)}`);
				if (group.models && group.models.length > 0) {
					lines.push("      models:");
					lines.push(...renderModelRows("        ", group.models));
				}
				if (group.excludedModels && group.excludedModels.length > 0) {
					lines.push("      excluded-models:");
					for (const ex of group.excludedModels) lines.push(`        - ${yamlStr(ex)}`);
				}
				lines.push("      keys:");
				lines.push(...renderApiKeysList("        ", group.keys));
			}
		}

		if (params.openaiCompatibility.length > 0) {
			lines.push("  openai-compatibility:");
			for (const group of params.openaiCompatibility) {
				lines.push(`    - name: ${yamlStr(group.name)}`);
				if (group.priority !== undefined) lines.push(`      priority: ${group.priority}`);
				if (group.prefix) lines.push(`      prefix: ${yamlStr(group.prefix)}`);
				lines.push(`      base-url: ${yamlStr(group.baseUrl)}`);
				if (group.fixedModels !== undefined) {
					lines.push(`      fixed-models: ${group.fixedModels ? "true" : "false"}`);
				}
				if (group.models && group.models.length > 0) {
					lines.push("      models:");
					lines.push(...renderModelRows("        ", group.models));
				}
				if (group.excludedModels && group.excludedModels.length > 0) {
					lines.push("      excluded-models:");
					for (const ex of group.excludedModels) lines.push(`        - ${yamlStr(ex)}`);
				}
				lines.push("      keys:");
				lines.push(...renderApiKeysList("        ", group.keys));
			}
		}
	}

	lines.push("observability:", "  logs:", `    debug: ${params.debug ? "true" : "false"}`);
	return `${lines.join("\n")}\n`;
}

function writeAuthDirFiles(
	authDir: string,
	claudeAccounts: readonly ClaudeOAuthAccountSpec[],
	codexAccounts: readonly CodexOAuthAccountSpec[],
): void {
	fs.mkdirSync(authDir, { recursive: true, mode: 0o700 });

	claudeAccounts.forEach((acct, idx) => {
		const payload: Record<string, unknown> = {
			type: "claude",
			// Required so provimux does not rewrite auth JSON on first POST and fire fsnotify reloads.
			disabled: false,
			email: acct.email ?? makeSyntheticEmail(`claude-${acct.id}`),
			account_uuid: acct.accountUuid ?? makeSyntheticUuid(idx + 1),
			organization_uuid: acct.organizationUuid ?? makeSyntheticUuid(idx + 1001),
			organization_type: acct.organizationType ?? "claude_max",
			rate_limit_tier: acct.rateLimitTier ?? "default_claude_max_5x",
			access_token: acct.accessToken ?? makeSyntheticClaudeAccessToken(acct.id),
			refresh_token: acct.refreshToken ?? makeSyntheticClaudeRefreshToken(acct.id),
			id_token: "",
			last_refresh: acct.lastRefresh ?? "2026-12-06T00:00:00Z",
			expired: acct.expired ?? "2027-12-06T00:00:00Z",
			// Required 64-hex device ID so provimux does not mutate and persist the file on first POST.
			claude_device_ids:
				acct.deviceIds && acct.deviceIds.length > 0 ? acct.deviceIds : [makeSyntheticHex64(`claude-${acct.id}`)],
		};
		if (acct.priority !== undefined) payload.priority = acct.priority;
		if (acct.weight !== undefined) payload.weight = acct.weight;
		if (acct.modelAliases && acct.modelAliases.length > 0) {
			payload.model_aliases = acct.modelAliases.map((row) => ({
				name: row.name,
				alias: row.alias,
				...(row.displayName ? { display_name: row.displayName } : {}),
				...(row.fork !== undefined ? { fork: row.fork } : {}),
			}));
		}
		const filePath = path.join(authDir, `claude-${acct.id}.json`);
		fs.writeFileSync(filePath, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600 });
	});

	codexAccounts.forEach((acct, idx) => {
		const payload: Record<string, unknown> = {
			type: "codex",
			disabled: false,
			email: acct.email ?? makeSyntheticEmail(`codex-${acct.id}`),
			account_id: acct.accountId ?? makeSyntheticUuid(idx + 2001),
			plan_type: acct.planType ?? "plus",
			access_token: acct.accessToken ?? makeSyntheticCodexToken("at", acct.id),
			refresh_token: acct.refreshToken ?? makeSyntheticCodexToken("rt", acct.id),
			id_token: acct.idToken ?? "",
			last_refresh: acct.lastRefresh ?? "2026-12-06T00:00:00Z",
			expired: acct.expired ?? "2027-12-06T00:00:00Z",
		};
		if (acct.priority !== undefined) payload.priority = acct.priority;
		if (acct.weight !== undefined) payload.weight = acct.weight;
		if (acct.modelAliases && acct.modelAliases.length > 0) {
			payload.model_aliases = acct.modelAliases.map((row) => ({
				name: row.name,
				alias: row.alias,
			}));
		}
		const filePath = path.join(authDir, `codex-${acct.id}.json`);
		fs.writeFileSync(filePath, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600 });
	});
}

function sleep(ms: number): Promise<void> {
	return new Promise((resolve) => setTimeout(resolve, ms));
}

export class ProvimuxProcess {
	readonly binPath: string;
	readonly workDir: string;
	readonly authDir: string;
	readonly homeDir: string;
	readonly agentDir: string;
	readonly tmpDir: string;
	readonly configPath: string;
	readonly kvDbPath: string;
	readonly port: number;
	readonly baseUrl: string;
	readonly clientApiKeys: readonly string[];
	readonly managementKey: string;
	readonly expectedModels: readonly string[];
	readonly expectedLoginAliases: ReadonlyArray<{ name: string; aliases: readonly string[] }>;

	private readonly readyTimeoutMs: number;
	private readonly waitForReadingsHeld: boolean;
	private readonly extraEnv?: Record<string, string | undefined>;
	private child: ChildProcess | null = null;
	private readonly logs: string[] = [];
	private portReleased = false;

	private constructor(params: {
		binPath: string;
		workDir: string;
		authDir: string;
		homeDir: string;
		agentDir: string;
		tmpDir: string;
		configPath: string;
		kvDbPath: string;
		port: number;
		clientApiKeys: string[];
		managementKey: string;
		expectedModels: string[];
		expectedLoginAliases: Array<{ name: string; aliases: string[] }>;
		readyTimeoutMs: number;
		waitForReadingsHeld: boolean;
		extraEnv?: Record<string, string | undefined>;
	}) {
		this.binPath = params.binPath;
		this.workDir = params.workDir;
		this.authDir = params.authDir;
		this.homeDir = params.homeDir;
		this.agentDir = params.agentDir;
		this.tmpDir = params.tmpDir;
		this.configPath = params.configPath;
		this.kvDbPath = params.kvDbPath;
		this.port = params.port;
		this.baseUrl = `http://127.0.0.1:${params.port}`;
		this.clientApiKeys = params.clientApiKeys;
		this.managementKey = params.managementKey;
		this.expectedModels = params.expectedModels;
		this.expectedLoginAliases = params.expectedLoginAliases;
		this.readyTimeoutMs = params.readyTimeoutMs;
		this.waitForReadingsHeld = params.waitForReadingsHeld;
		this.extraEnv = params.extraEnv;
	}

	static async create(opts: ProvimuxProcessOptions): Promise<ProvimuxProcess> {
		const binPath = path.resolve(opts.binPath ?? process.env.E2E_PROVIMUX_BIN ?? "/opt/bin/provimux");
		if (!fs.existsSync(binPath)) {
			throw new Error(`provimux binary not found at ${binPath} (run scripts/build-provimux.sh)`);
		}

		const workDir = path.resolve(opts.workDir);
		const authDir = path.join(workDir, "auth");
		const homeDir = path.join(workDir, "home");
		const agentDir = path.join(workDir, "agent");
		const tmpDir = path.join(workDir, "tmp");
		for (const dir of [workDir, authDir, homeDir, agentDir, tmpDir]) {
			fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
		}

		const port = await allocatePort({ preferred: opts.port, host: "127.0.0.1" });
		const kvDbPath = path.resolve(opts.kvDbPath ?? path.join(workDir, "kv.db"));
		const configPath = path.join(workDir, "config.yaml");
		const clientApiKeys =
			opts.clientApiKeys && opts.clientApiKeys.length > 0
				? [...opts.clientApiKeys]
				: [["pmx", "e2e", "client", "key01"].join("-")];
		const managementKey = opts.managementKey ?? ["pmx", "e2e", "mgmt", "key01"].join("-");

		const onlyVirtualModels =
			typeof opts.onlyVirtualModels === "boolean"
				? { enabled: opts.onlyVirtualModels, keep: [] as string[] }
				: {
						enabled: opts.onlyVirtualModels?.enabled ?? false,
						keep: opts.onlyVirtualModels?.keep ?? [],
					};

		writeAuthDirFiles(authDir, opts.claudeOAuthAccounts ?? [], opts.codexOAuthAccounts ?? []);

		const configYaml = renderProvimuxV8Config({
			port,
			authDir,
			kvDbPath,
			clientApiKeys,
			managementKey,
			publishedLists: opts.publishedLists ?? true,
			liveLists: opts.liveLists ?? false,
			answeredBy: opts.answeredBy ?? true,
			onlyVirtualModels,
			debug: opts.debug ?? true,
			claudeApiKeys: opts.claudeApiKeys ?? [],
			codexApiKeys: opts.codexApiKeys ?? [],
			geminiApiKeys: opts.geminiApiKeys ?? [],
			openaiCompatibility: opts.openaiCompatibility ?? [],
			oauthModelAliases: opts.oauthModelAliases ?? {},
		});
		fs.writeFileSync(configPath, configYaml, { mode: 0o600 });

		const globalClaudeAliases = (opts.oauthModelAliases?.claude ?? []).map((r) => r.alias);
		const globalCodexAliases = (opts.oauthModelAliases?.codex ?? []).map((r) => r.alias);
		const expectedLoginAliases = [
			...(opts.claudeOAuthAccounts ?? []).map((a) => ({
				name: `claude-${a.id}.json`,
				aliases: Array.from(new Set([...(a.modelAliases ?? []).map((r) => r.alias), ...globalClaudeAliases])),
			})),
			...(opts.codexOAuthAccounts ?? []).map((a) => ({
				name: `codex-${a.id}.json`,
				aliases: Array.from(new Set([...(a.modelAliases ?? []).map((r) => r.alias), ...globalCodexAliases])),
			})),
		];

		return new ProvimuxProcess({
			binPath,
			workDir,
			authDir,
			homeDir,
			agentDir,
			tmpDir,
			configPath,
			kvDbPath,
			port,
			clientApiKeys,
			managementKey,
			expectedModels: [...(opts.expectedModels ?? [])],
			expectedLoginAliases,
			readyTimeoutMs: opts.readyTimeoutMs ?? 15_000,
			waitForReadingsHeld: opts.waitForReadingsHeld ?? false,
			extraEnv: opts.extraEnv,
		});
	}

	async start(): Promise<void> {
		if (this.child && this.child.exitCode === null && this.child.signalCode === null) {
			return;
		}
		if (this.portReleased) {
			await allocatePort({ preferred: this.port, host: "127.0.0.1" });
			this.portReleased = false;
		}

		const env = buildChildEnv({
			homeDir: this.homeDir,
			agentDir: this.agentDir,
			tmpDir: this.tmpDir,
			extra: this.extraEnv,
		});

		const child = spawn(this.binPath, ["-config", this.configPath], {
			cwd: this.workDir,
			env,
			stdio: ["ignore", "pipe", "pipe"],
		});
		this.child = child;
		child.stdout?.on("data", (d: Buffer) => this.logs.push(d.toString("utf8")));
		child.stderr?.on("data", (d: Buffer) => this.logs.push(d.toString("utf8")));

		try {
			await this.waitForReady(this.expectedModels, this.readyTimeoutMs);
			if (this.waitForReadingsHeld) {
				await this.waitForReadingsState("held", this.readyTimeoutMs);
			}
		} catch (err) {
			await this.stop({ release: false });
			throw err;
		}
	}

	async stop(opts: { release?: boolean; graceMs?: number } = {}): Promise<void> {
		const child = this.child;
		this.child = null;
		if (child) {
			await terminateChild(child, opts.graceMs ?? 3000);
		}
		if (opts.release !== false && !this.portReleased) {
			releasePort(this.port);
			this.portReleased = true;
		}
	}

	/**
	 * Stop and restart the real `provimux` binary keeping the exact same Bolt `kv.db`,
	 * `auth-dir`, `config.yaml`, and loopback port.
	 */
	async restart(): Promise<void> {
		await this.stop({ release: false });
		await this.start();
	}

	getLogs(): string {
		return this.logs.join("");
	}

	getAuthFileChangedLines(): string[] {
		return this.getLogs()
			.split(/\r?\n/)
			.filter((line) => line.includes("auth file changed"));
	}

	request(
		method: string,
		reqPath: string,
		headers: http.OutgoingHttpHeaders = {},
		body: string | Buffer | null = null,
	): Promise<HttpResponseSnapshot> {
		return new Promise((resolve, reject) => {
			const req = http.request(
				{
					host: "127.0.0.1",
					port: this.port,
					method,
					path: reqPath,
					headers,
				},
				(res) => {
					const chunks: Buffer[] = [];
					res.on("data", (c: Buffer) => chunks.push(c));
					res.on("end", () => {
						resolve({
							status: res.statusCode ?? 0,
							headers: res.headers,
							body: Buffer.concat(chunks).toString("utf8"),
						});
					});
				},
			);
			req.once("error", reject);
			if (body !== null) req.write(body);
			req.end();
		});
	}

	async getModels(
		opts: { protocol?: number; apiKey?: string } = {},
	): Promise<JsonResponseSnapshot<{ data?: Array<{ id: string }> }>> {
		const headers: http.OutgoingHttpHeaders = {
			Authorization: `Bearer ${opts.apiKey ?? this.clientApiKeys[0]}`,
		};
		if (opts.protocol !== undefined) {
			headers["X-Provimux-Protocol"] = String(opts.protocol);
		}
		const res = await this.request("GET", "/v1/models", headers);
		let json: { data?: Array<{ id: string }> } | null = null;
		try {
			json = JSON.parse(res.body) as { data?: Array<{ id: string }> };
		} catch {
			// Leave null for caller inspection
		}
		return { ...res, json };
	}

	async getModelLists(): Promise<JsonResponseSnapshot> {
		const res = await this.request("GET", "/v8/management/provimux/model-lists", {
			Authorization: `Bearer ${this.managementKey}`,
		});
		let json: any = null;
		try {
			json = JSON.parse(res.body);
		} catch {
			// Leave null
		}
		return { ...res, json };
	}

	async getCredentialModels(name: string): Promise<JsonResponseSnapshot> {
		const res = await this.request("GET", `/v8/management/credentials/models?name=${encodeURIComponent(name)}`, {
			Authorization: `Bearer ${this.managementKey}`,
		});
		let json: any = null;
		try {
			json = JSON.parse(res.body);
		} catch {
			// Leave null
		}
		return { ...res, json };
	}

	async getSavings(query: Record<string, string> = { period: "today" }): Promise<JsonResponseSnapshot> {
		const params = new URLSearchParams(query);
		const qs = params.toString();
		const res = await this.request("GET", `/v8/management/provimux/savings${qs ? `?${qs}` : ""}`, {
			Authorization: `Bearer ${this.managementKey}`,
		});
		let json: any = null;
		try {
			json = JSON.parse(res.body);
		} catch {
			// Leave null
		}
		return { ...res, json };
	}

	async waitForReady(expectedModels: readonly string[] = this.expectedModels, timeoutMs = 15_000): Promise<string[]> {
		const deadline = Date.now() + timeoutMs;
		let lastDetail = "no response yet";

		while (Date.now() < deadline) {
			if (this.child && (this.child.exitCode !== null || this.child.signalCode !== null)) {
				throw new Error(
					`provimux exited before ready (code=${String(this.child.exitCode)}, signal=${String(this.child.signalCode)}).\nLog tail:\n${this.logTail()}`,
				);
			}
			try {
				const res = await this.getModels();
				if (res.status === 200 && Array.isArray(res.json?.data)) {
					const ids = res.json.data.map((m) => m.id);
					const idSet = new Set(ids);
					const missing = expectedModels.filter((m) => !idSet.has(m));
					if (missing.length === 0) {
						if (this.expectedLoginAliases.length === 0) {
							return ids;
						}
						// Confirm every auth-dir OAuth file finished BOTH initial load AND watcher
						// alias reconciliation (initial pass registers default models before model_aliases).
						let pending: string | null = null;
						for (const login of this.expectedLoginAliases) {
							const cm = await this.getCredentialModels(login.name);
							const rawList = Array.isArray(cm.json?.models)
								? cm.json.models
								: Array.isArray(cm.json?.data)
									? cm.json.data
									: null;
							if (cm.status !== 200 || !rawList || rawList.length === 0) {
								pending = `${login.name} has no registered models yet (HTTP ${cm.status})`;
								break;
							}
							const loginIds = new Set<string>(rawList.map((m: any) => String(m?.id ?? "")));
							const missingAliases = login.aliases.filter((alias) => !loginIds.has(alias));
							if (missingAliases.length > 0) {
								pending = `${login.name} waiting for alias reconciliation: [${missingAliases.join(", ")}]`;
								break;
							}
						}
						if (pending === null) {
							return ids;
						}
						lastDetail = pending;
					} else {
						lastDetail = `200 /v1/models missing expected model(s): [${missing.join(", ")}]; have [${ids.join(", ")}]`;
					}
				} else {
					lastDetail = `HTTP ${res.status}: ${res.body.slice(0, 200)}`;
				}
			} catch (err) {
				lastDetail = err instanceof Error ? err.message : String(err);
			}
			await sleep(100);
		}

		throw new Error(
			`Timed out after ${timeoutMs}ms waiting for provimux /v1/models (${lastDetail}).\nLog tail:\n${this.logTail()}`,
		);
	}

	async waitForReadingsState(targetState: string, timeoutMs = 15_000): Promise<any> {
		const deadline = Date.now() + timeoutMs;
		let lastDetail = "no response yet";

		while (Date.now() < deadline) {
			if (this.child && (this.child.exitCode !== null || this.child.signalCode !== null)) {
				throw new Error(
					`provimux exited while waiting for readings.state="${targetState}".\nLog tail:\n${this.logTail()}`,
				);
			}
			try {
				const res = await this.getModelLists();
				if (res.status === 200 && res.json?.readings?.state === targetState) {
					return res.json;
				}
				lastDetail = `HTTP ${res.status}: ${res.body.slice(0, 2000)}`;
			} catch (err) {
				lastDetail = err instanceof Error ? err.message : String(err);
			}
			await sleep(100);
		}

		throw new Error(
			`Timed out after ${timeoutMs}ms waiting for readings.state="${targetState}" (${lastDetail}).\nLog tail:\n${this.logTail()}`,
		);
	}

	private logTail(lines = 40): string {
		const all = this.getLogs().split(/\r?\n/);
		return all.slice(-lines).join("\n");
	}
}

export async function startProvimuxProcess(opts: ProvimuxProcessOptions): Promise<ProvimuxProcess> {
	const proc = await ProvimuxProcess.create(opts);
	await proc.start();
	return proc;
}
