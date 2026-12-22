import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import type { Api, Model } from "@earendil-works/pi-ai";
import {
	type AgentSession,
	createAgentSession,
	createEventBus,
	DefaultResourceLoader,
	type EventBus,
	type ExtensionAPI,
	type ExtensionError,
	type ExtensionFactory,
	type ExtensionUIContext,
	ModelRuntime,
	SessionManager,
	SettingsManager,
	type ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import { loadExtensionFactory, loadExtensionModule, type UnpackedExtension, unpackExtensionArtifact } from "./pack.ts";
import { assertNoForbiddenStateOverlap } from "./sandbox.ts";

export const DEFAULT_SYSTEM_PROMPT = "You are a deterministic E2E test assistant. Reply briefly.";
export const BRIDGE_CHANNEL = "provimux:bridge:v5";
export const BRIDGE_VERSION = 5;

export interface ArtifactPaths {
	readonly provimuxBin: string;
	readonly siteDir: string;
	readonly gatewayExt: string;
	readonly keeperExt: string;
	readonly certDir: string;
}

export function resolveArtifacts(opts: { requireSite?: boolean } = {}): ArtifactPaths {
	const provimuxBin = process.env.E2E_PROVIMUX_BIN ?? "/opt/bin/provimux";
	const siteDir = process.env.E2E_SITE_DIR ?? "/opt/site";
	const gatewayExt = process.env.E2E_GATEWAY_EXT ?? "/opt/ext/gateway.tgz";
	const keeperExt = process.env.E2E_KEEPER_EXT ?? "/opt/ext/keeper.tgz";
	const certDir = process.env.E2E_CERT_DIR ?? "/certs";

	if (!fs.existsSync(provimuxBin)) {
		throw new Error(`Missing provimux binary at ${provimuxBin} (set PROVIMUX_BIN)`);
	}
	if (opts.requireSite !== false && !fs.existsSync(siteDir)) {
		throw new Error(`Missing site checkout at ${siteDir} (set SITE_DIR)`);
	}
	if (!fs.existsSync(gatewayExt)) {
		throw new Error(`Missing gateway extension artifact at ${gatewayExt} (set PI_PROVIMUX_TGZ)`);
	}
	if (!fs.existsSync(keeperExt)) {
		throw new Error(`Missing keeper extension artifact at ${keeperExt} (set PI_CACHE_KEEPER_TGZ)`);
	}
	return { provimuxBin, siteDir, gatewayExt, keeperExt, certDir };
}

export interface LoadedUnpackedExtensions {
	readonly gateway: UnpackedExtension;
	readonly keeper: UnpackedExtension;
	readonly createProvimuxExtension: (opts?: { agentDir?: string; instanceScope?: string }) => ExtensionFactory;
	readonly createCacheKeeperExtension: (opts?: { agentDir?: string; instanceScope?: string }) => ExtensionFactory;
	readonly gatewayMod: Record<string, any>;
	readonly keeperMod: Record<string, any>;
}

/**
 * Unpack both `npm pack` tarballs outside `node_modules` (`ext-gateway` / `ext-keeper`)
 * and load their real factory exports through `jiti` 2.7.0.
 */
export async function unpackAndLoadExtensions(
	scratchDir: string,
	opts: { gatewayArtifact?: string; keeperArtifact?: string; moduleCache?: boolean } = {},
): Promise<LoadedUnpackedExtensions> {
	const artifacts = resolveArtifacts({ requireSite: false });
	const [gateway, keeper] = await Promise.all([
		unpackExtensionArtifact(opts.gatewayArtifact ?? artifacts.gatewayExt, path.join(scratchDir, "ext-gateway")),
		unpackExtensionArtifact(opts.keeperArtifact ?? artifacts.keeperExt, path.join(scratchDir, "ext-keeper")),
	]);
	const [gw, pk] = await Promise.all([
		loadExtensionFactory<(o?: { agentDir?: string; instanceScope?: string }) => ExtensionFactory>(
			gateway.dir,
			"createProvimuxExtension",
			{ moduleCache: opts.moduleCache ?? false },
		),
		loadExtensionFactory<(o?: { agentDir?: string; instanceScope?: string }) => ExtensionFactory>(
			keeper.dir,
			"createCacheKeeperExtension",
			{ moduleCache: opts.moduleCache ?? false },
		),
	]);
	const [gwMod, pkMod] = await Promise.all([
		loadExtensionModule(gateway.dir, { moduleCache: opts.moduleCache ?? false }),
		loadExtensionModule(keeper.dir, { moduleCache: opts.moduleCache ?? false }),
	]);
	return {
		gateway,
		keeper,
		createProvimuxExtension: gw.factory,
		createCacheKeeperExtension: pk.factory,
		gatewayMod: gwMod.mod,
		keeperMod: pkMod.mod,
	};
}

/** Build a synthetic unsigned JWT carrying `chatgpt_account_id` (no hardcoded token literal). */
export function makeSyntheticCodexJwt(accountId = "acct_e2e_codex_001"): string {
	const header = Buffer.from(JSON.stringify({ alg: "none", typ: "JWT" })).toString("base64url");
	const payload = Buffer.from(
		JSON.stringify({
			sub: "user_e2e_001",
			"https://api.openai.com/auth": { chatgpt_account_id: accountId },
			exp: Math.floor(Date.now() / 1000) + 86_400,
		}),
	).toString("base64url");
	const sig = crypto.createHash("sha256").update(`sig:${accountId}`).digest("base64url").slice(0, 16);
	return `${header}.${payload}.${sig}`;
}

export function makeSyntheticKey(prefix: string, tag: string): string {
	return [prefix, "e2e", tag, "0".repeat(20)].join("-");
}

export function writeProvimuxConfig(
	agentDir: string,
	cfg: {
		baseUrl: string;
		apiKey: string;
		apiKeyFor?: string;
		claudeMessages?: boolean | "auto";
		fast?: boolean | "ultrafast";
		answered?: boolean;
		tps?: boolean;
		pause?: boolean;
	},
): string {
	assertNoForbiddenStateOverlap(agentDir);
	fs.mkdirSync(agentDir, { recursive: true, mode: 0o700 });
	const filePath = path.join(agentDir, "provimux.json");
	const body = {
		...cfg,
		apiKeyFor: cfg.apiKeyFor ?? cfg.baseUrl,
	};
	fs.writeFileSync(filePath, `${JSON.stringify(body, null, 2)}\n`, { mode: 0o600 });
	fs.chmodSync(filePath, 0o600);
	return filePath;
}

export function writePiSettings(agentDir: string, settings: Record<string, unknown> = {}): string {
	assertNoForbiddenStateOverlap(agentDir);
	fs.mkdirSync(agentDir, { recursive: true, mode: 0o700 });
	const filePath = path.join(agentDir, "settings.json");
	const payload: Record<string, unknown> = {
		cacheWarming: "off",
		...settings,
	};
	fs.writeFileSync(filePath, `${JSON.stringify(payload, null, 2)}\n`, { mode: 0o600 });
	fs.chmodSync(filePath, 0o600);
	return filePath;
}

export function credentialsFilePath(agentDir: string): string {
	return path.join(agentDir, ["auth", "json"].join("."));
}

export function writeCredentialsFile(
	agentDir: string,
	entries: Record<string, Record<string, unknown>>,
	mode = 0o600,
): string {
	assertNoForbiddenStateOverlap(agentDir);
	fs.mkdirSync(agentDir, { recursive: true, mode: 0o700 });
	const filePath = credentialsFilePath(agentDir);
	fs.writeFileSync(filePath, `${JSON.stringify(entries, null, 2)}\n`, { mode });
	fs.chmodSync(filePath, mode);
	return filePath;
}

export interface RecordedNotification {
	readonly message: string;
	readonly type: string | undefined;
}

export function createMockUIContext(): {
	uiContext: ExtensionUIContext;
	notifications: RecordedNotification[];
	statuses: Map<string, string | undefined>;
} {
	const notifications: RecordedNotification[] = [];
	const statuses = new Map<string, string | undefined>();
	const uiContext = {
		select: async () => undefined,
		confirm: async () => false,
		input: async () => undefined,
		notify(message: string, type?: string) {
			notifications.push({ message, type });
		},
		onTerminalInput: () => () => {},
		setStatus(key: string, text: string | undefined) {
			statuses.set(key, text);
		},
		setWorkingMessage() {},
		setHiddenThinkingLabel() {},
		setWidget() {},
		setFooter() {},
		setHeader() {},
		setTitle() {},
		custom: async () => undefined as any,
		pasteToEditor() {},
		setEditorText() {},
		getEditorText: () => "",
		editor: async () => undefined,
		setEditorComponent() {},
		theme: {
			fg: (_color: string, text: string) => text,
			bg: (_color: string, text: string) => text,
			bold: (text: string) => text,
			italic: (text: string) => text,
			underline: (text: string) => text,
			strikethrough: (text: string) => text,
			dim: (text: string) => text,
			inverse: (text: string) => text,
			getFgAnsi: () => "",
			getBgAnsi: () => "",
			reset: "",
		} as any,
		getAllThemes: () => [],
		getTheme: () => undefined,
		setTheme: () => ({ success: false }),
		getToolsExpanded: () => false,
		setToolsExpanded() {},
	} as unknown as ExtensionUIContext;
	return { uiContext, notifications, statuses };
}

export interface BridgeObserver {
	readonly factory: ExtensionFactory;
	getBridge(): any | undefined;
	readonly capSnapshots: Array<{ stage: string; rebindPending: boolean; caps: any }>;
	readonly outcomes: any[];
	readonly startupUpdates: number;
	readonly providerStreamEvents: Array<{ modelId: string; data: unknown }>;
	readonly beforeProviderRequests: Array<{ modelId: string; payload: unknown }>;
	readonly warmingDecisions: Array<{ event: unknown }>;
	resetCounts(): void;
}

/** Tiny test observer extension subscribing on `provimux:bridge:v5` and Pi stream events. */
export function createBridgeObserver(opts: { agentDir: string; instanceScope?: string }): BridgeObserver {
	const canonDir = fs.existsSync(opts.agentDir) ? fs.realpathSync.native(opts.agentDir) : path.resolve(opts.agentDir);
	let bridge: any | undefined;
	let startupUpdates = 0;
	const capSnapshots: Array<{ stage: string; rebindPending: boolean; caps: any }> = [];
	const outcomes: any[] = [];
	const providerStreamEvents: Array<{ modelId: string; data: unknown }> = [];
	const beforeProviderRequests: Array<{ modelId: string; payload: unknown }> = [];
	const warmingDecisions: Array<{ event: unknown }> = [];
	let unsubStartup: (() => void) | undefined;
	let unsubOutcome: (() => void) | undefined;

	const matchesScope = (rawDir: unknown, rawScope: unknown): boolean => {
		if (typeof rawDir !== "string") return false;
		const resolved = fs.existsSync(rawDir) ? fs.realpathSync.native(rawDir) : path.resolve(rawDir);
		if (resolved !== canonDir) return false;
		return (rawScope ?? undefined) === (opts.instanceScope ?? undefined);
	};

	const attach = (incoming: any, stage: string) => {
		if (incoming?.version !== BRIDGE_VERSION || incoming === bridge) return;
		unsubStartup?.();
		unsubOutcome?.();
		bridge = incoming;
		const caps = bridge.getCapabilities();
		capSnapshots.push({ stage, rebindPending: Boolean(caps?.rebindPending), caps });
		unsubStartup = bridge.onStartupUpdate(() => {
			startupUpdates += 1;
			const nextCaps = bridge?.getCapabilities();
			capSnapshots.push({ stage: "startup_update", rebindPending: Boolean(nextCaps?.rebindPending), caps: nextCaps });
		});
		unsubOutcome = bridge.onConfirmedTurnOutcome((ev: any) => {
			outcomes.push(ev);
		});
	};

	const factory: ExtensionFactory = (pi: ExtensionAPI) => {
		const unsubReady = pi.events.on(BRIDGE_CHANNEL, (raw: unknown) => {
			if (!raw || typeof raw !== "object") return;
			const msg = raw as Record<string, unknown>;
			if (msg.kind === "ready" && msg.version === BRIDGE_VERSION && matchesScope(msg.agentDir, msg.instanceScope)) {
				attach(msg.bridge, "ready");
			}
		});
		pi.events.emit(BRIDGE_CHANNEL, {
			kind: "discover",
			version: BRIDGE_VERSION,
			agentDir: canonDir,
			...(opts.instanceScope !== undefined ? { instanceScope: opts.instanceScope } : {}),
			reply: (found: any) => attach(found, "discover"),
		});
		pi.on("session_start", () => {
			if (bridge) {
				const caps = bridge.getCapabilities();
				capSnapshots.push({ stage: "session_start", rebindPending: Boolean(caps?.rebindPending), caps });
			}
		});
		pi.on("before_provider_request", (ev, ctx) => {
			beforeProviderRequests.push({ modelId: ctx.model?.id ?? "", payload: ev.payload });
		});
		pi.on("provider_stream_event" as any, (ev: any, ctx: any) => {
			providerStreamEvents.push({ modelId: ctx.model?.id ?? "", data: ev.data ?? ev });
		});
		pi.on("cache_warming_decision", (ev) => {
			warmingDecisions.push({ event: ev });
			return undefined;
		});
		pi.on("session_shutdown", () => {
			unsubReady?.();
			unsubStartup?.();
			unsubOutcome?.();
			unsubStartup = undefined;
			unsubOutcome = undefined;
			bridge = undefined;
		});
	};

	return {
		factory,
		getBridge: () => bridge,
		capSnapshots,
		outcomes,
		get startupUpdates() {
			return startupUpdates;
		},
		providerStreamEvents,
		beforeProviderRequests,
		warmingDecisions,
		resetCounts() {
			startupUpdates = 0;
			capSnapshots.length = 0;
			outcomes.length = 0;
			providerStreamEvents.length = 0;
			beforeProviderRequests.length = 0;
			warmingDecisions.length = 0;
		},
	};
}

export interface BootPiSessionOptions {
	readonly cwd: string;
	readonly agentDir: string;
	readonly extensionFactories?: ExtensionFactory[];
	readonly eventBus?: EventBus;
	readonly sessionId?: string;
	readonly sessionManager?: SessionManager;
	readonly systemPrompt?: string;
	readonly model?: Model<Api>;
	readonly runtimeApiKeys?: Record<string, string>;
	readonly hasUI?: boolean;
	readonly customTools?: ToolDefinition[];
	readonly noTools?: "all" | "builtin";
	readonly thinkingLevel?: "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";
	readonly settings?: Record<string, unknown>;
}

export interface BootedPiSession {
	readonly session: AgentSession;
	readonly modelRuntime: ModelRuntime;
	readonly resourceLoader: DefaultResourceLoader;
	readonly settingsManager: SettingsManager;
	readonly sessionManager: SessionManager;
	readonly eventBus: EventBus;
	readonly notifications: RecordedNotification[];
	readonly statuses: Map<string, string | undefined>;
	readonly extensionErrors: ExtensionError[];
	readonly loadErrors: Array<{ path: string; error: string }>;
	shutdown(reason?: "quit" | "reload"): Promise<void>;
}

/** Boot a real Pi 1.11.0 `AgentSession` fully isolated to `cwd` and `agentDir`. */
export async function bootPiSession(opts: BootPiSessionOptions): Promise<BootedPiSession> {
	assertNoForbiddenStateOverlap(opts.agentDir);
	fs.mkdirSync(opts.cwd, { recursive: true, mode: 0o700 });
	fs.mkdirSync(opts.agentDir, { recursive: true, mode: 0o700 });

	const settingsPath = path.join(opts.agentDir, "settings.json");
	if (opts.settings !== undefined || !fs.existsSync(settingsPath)) {
		const existing = fs.existsSync(settingsPath)
			? (JSON.parse(fs.readFileSync(settingsPath, "utf8")) as Record<string, unknown>)
			: {};
		writePiSettings(opts.agentDir, { ...existing, ...(opts.settings ?? {}) });
	}

	const settingsManager = SettingsManager.create(opts.cwd, opts.agentDir);
	const modelRuntime = await ModelRuntime.create({
		authPath: credentialsFilePath(opts.agentDir),
		modelsPath: path.join(opts.agentDir, "models.json"),
		allowModelNetwork: false,
		refreshOnCreate: false,
	});
	if (opts.runtimeApiKeys) {
		for (const [providerId, apiKey] of Object.entries(opts.runtimeApiKeys)) {
			await modelRuntime.setRuntimeApiKey(providerId, apiKey);
		}
	}
	// Populate synchronous availability snapshot from local credentials without touching the network.
	await modelRuntime.getAvailable();

	const eventBus = opts.eventBus ?? createEventBus();
	const resourceLoader = new DefaultResourceLoader({
		cwd: opts.cwd,
		agentDir: opts.agentDir,
		settingsManager,
		eventBus,
		noExtensions: true,
		noSkills: true,
		noPromptTemplates: true,
		noThemes: true,
		noContextFiles: true,
		systemPrompt: opts.systemPrompt ?? DEFAULT_SYSTEM_PROMPT,
		extensionFactories: opts.extensionFactories ?? [],
	});
	await resourceLoader.reload();

	const sessionManager =
		opts.sessionManager ?? SessionManager.inMemory(opts.cwd, opts.sessionId ? { id: opts.sessionId } : undefined);

	const created = await createAgentSession({
		cwd: opts.cwd,
		agentDir: opts.agentDir,
		modelRuntime,
		resourceLoader,
		settingsManager,
		sessionManager,
		model: opts.model,
		thinkingLevel: opts.thinkingLevel ?? "off",
		customTools: opts.customTools,
		noTools: opts.noTools ?? (opts.customTools?.length ? "builtin" : "all"),
	});

	const { session, extensionsResult } = created;
	const extensionErrors: ExtensionError[] = [];
	const mockUi = createMockUIContext();
	const hasUI = opts.hasUI ?? true;

	await session.bindExtensions({
		...(hasUI ? { uiContext: mockUi.uiContext, mode: "tui" as const } : { mode: "print" as const }),
		onError: (err) => extensionErrors.push(err),
	});

	let closed = false;
	return {
		session,
		modelRuntime,
		resourceLoader,
		settingsManager,
		sessionManager,
		eventBus,
		notifications: mockUi.notifications,
		statuses: mockUi.statuses,
		extensionErrors,
		loadErrors: extensionsResult.errors,
		async shutdown(reason: "quit" | "reload" = "quit") {
			if (closed) return;
			closed = true;
			try {
				await (session as any)._extensionRunner?.emit?.({ type: "session_shutdown", reason });
			} catch {
				// Ignore shutdown observer errors during cleanup
			}
			session.dispose();
		},
	};
}

export async function waitUntil(
	predicate: () => boolean | Promise<boolean>,
	opts: { timeoutMs?: number; intervalMs?: number; label?: string } = {},
): Promise<void> {
	const timeoutMs = opts.timeoutMs ?? 8000;
	const intervalMs = opts.intervalMs ?? 25;
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		if (await predicate()) return;
		await new Promise((r) => setTimeout(r, intervalMs));
	}
	throw new Error(`Timed out after ${timeoutMs}ms waiting for ${opts.label ?? "condition"}`);
}
