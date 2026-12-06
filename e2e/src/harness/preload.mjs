import dns from "node:dns";
import fs from "node:fs";
import net from "node:net";

const INSTALLED_KEY = Symbol.for("pi-stack-e2e.preload-installed.v1");
const LOG_KEY = Symbol.for("pi-stack-e2e.net-log.v1");

const MAPPED_VENDOR_HOSTS = new Set([
	"api.anthropic.com",
	"platform.claude.com",
	"chatgpt.com",
	"auth.openai.com",
	"api.openai.com",
	"generativelanguage.googleapis.com",
	"openrouter.ai",
	"ai-gateway.vercel.sh",
	"pi.dev",
]);

const PROVIDERS_DEV_HOST = "providers.dev";
const allowedLiveIps = new Set();

function isLoopbackIp(ip) {
	if (typeof ip !== "string" || ip.length === 0) return false;
	const lower = ip.toLowerCase();
	if (lower === "::1" || lower === "0:0:0:0:0:0:0:1") return true;
	if (lower.startsWith("127.")) return true;
	if (lower.startsWith("::ffff:127.")) return true;
	return false;
}

function getLogArray() {
	if (!Array.isArray(globalThis[LOG_KEY])) {
		globalThis[LOG_KEY] = [];
	}
	return globalThis[LOG_KEY];
}

function recordEntry(entry) {
	const full = {
		ts: new Date().toISOString(),
		pid: process.pid,
		...entry,
	};
	getLogArray().push(full);
	const logFile = process.env.PI_E2E_NET_LOG;
	if (logFile) {
		try {
			fs.appendFileSync(logFile, `${JSON.stringify(full)}\n`, { encoding: "utf8", mode: 0o600 });
		} catch {
			// Best-effort log sink; never suppress enforcement.
		}
	}
}

function makeDeniedError(host, port, reason) {
	const err = new Error(`E2E preload denied non-loopback connect to ${host}:${port} (${reason})`);
	err.code = "EACCES";
	err.e2eDenied = true;
	err.e2eHost = host;
	err.e2ePort = port;
	err.e2eReason = reason;
	return err;
}

function parseConnectArgs(rawArgs) {
	// Node's internal net.createConnection normalizes args into a 2-element [options, cb] array.
	if (rawArgs.length >= 1 && Array.isArray(rawArgs[0])) {
		const inner = rawArgs[0];
		const options = inner[0] && typeof inner[0] === "object" ? inner[0] : {};
		const cb = typeof inner[1] === "function" ? inner[1] : undefined;
		return { normalizedArray: inner, options, cb };
	}

	if (rawArgs.length === 0) {
		return { normalizedArray: null, options: {}, cb: undefined };
	}

	const first = rawArgs[0];
	if (first !== null && typeof first === "object") {
		const cb = typeof rawArgs[1] === "function" ? rawArgs[1] : undefined;
		return { normalizedArray: null, options: first, cb };
	}

	if (typeof first === "string" && Number.isNaN(Number(first))) {
		const cb = typeof rawArgs[1] === "function" ? rawArgs[1] : undefined;
		return { normalizedArray: null, options: { path: first }, cb };
	}

	const options = { port: Number(first) };
	let cb;
	if (typeof rawArgs[1] === "string") {
		options.host = rawArgs[1];
		if (typeof rawArgs[2] === "function") cb = rawArgs[2];
	} else if (typeof rawArgs[1] === "function") {
		cb = rawArgs[1];
	}
	return { normalizedArray: null, options, cb };
}

if (!globalThis[INSTALLED_KEY]) {
	globalThis[INSTALLED_KEY] = true;
	const originalConnect = net.Socket.prototype.connect;

	net.Socket.prototype.connect = function patchedConnect(...rawArgs) {
		const parsed = parseConnectArgs(rawArgs);
		const opts = parsed.options;

		if (typeof opts.path === "string" && opts.path.length > 0) {
			recordEntry({
				kind: "unix",
				allowed: true,
				path: opts.path,
				host: null,
				port: null,
				family: null,
				ip: null,
				reason: "unix-socket",
			});
			return originalConnect.apply(this, rawArgs);
		}

		const mode = process.env.PDEV_SOURCE === "live" ? "live" : "local";
		const host = String(opts.host ?? opts.hostname ?? "127.0.0.1");
		const hostLower = host.toLowerCase();
		const port = opts.port !== undefined ? Number(opts.port) : null;
		const family = opts.family !== undefined ? Number(opts.family) : null;
		const servername = typeof opts.servername === "string" ? opts.servername.toLowerCase() : null;
		const ipVersion = net.isIP(host);

		if (ipVersion !== 0) {
			if (isLoopbackIp(host)) {
				recordEntry({
					kind: "tcp",
					allowed: true,
					host,
					port,
					family: family ?? ipVersion,
					ip: host,
					servername,
					reason: "loopback-ip",
				});
				return originalConnect.apply(this, rawArgs);
			}

			if (mode === "live" && (servername === PROVIDERS_DEV_HOST || allowedLiveIps.has(hostLower))) {
				recordEntry({
					kind: "tcp",
					allowed: true,
					host,
					port,
					family: family ?? ipVersion,
					ip: host,
					servername,
					reason: "live-providers-dev",
				});
				return originalConnect.apply(this, rawArgs);
			}

			recordEntry({
				kind: "tcp",
				allowed: false,
				host,
				port,
				family: family ?? ipVersion,
				ip: host,
				servername,
				reason: "non-loopback-ip-denied",
				code: "EACCES",
			});
			const err = makeDeniedError(host, port, "non-loopback-ip-denied");
			process.nextTick(() => this.destroy(err));
			return this;
		}

		const isLiveProvidersDev = mode === "live" && hostLower === PROVIDERS_DEV_HOST;
		const isAllowedLocalHost =
			hostLower === "localhost" ||
			MAPPED_VENDOR_HOSTS.has(hostLower) ||
			(mode === "local" && hostLower === PROVIDERS_DEV_HOST);

		if (!isLiveProvidersDev && !isAllowedLocalHost) {
			recordEntry({
				kind: "tcp",
				allowed: false,
				host,
				port,
				family,
				ip: null,
				servername,
				reason: "non-loopback-host-denied",
				code: "EACCES",
			});
			const err = makeDeniedError(host, port, "non-loopback-host-denied");
			process.nextTick(() => this.destroy(err));
			return this;
		}

		const baseLookup = typeof opts.lookup === "function" ? opts.lookup : dns.lookup;
		const wrappedOptions = {
			...opts,
			lookup(hostname, lookupOpts, callback) {
				const cb = typeof lookupOpts === "function" ? lookupOpts : callback;
				const lOpts = typeof lookupOpts === "function" ? {} : lookupOpts;
				baseLookup(hostname, lOpts, (err, address, resolvedFamily) => {
					if (err) {
						recordEntry({
							kind: "tcp",
							allowed: false,
							host: hostname,
							port,
							family,
							ip: null,
							servername,
							reason: "dns-lookup-error",
							code: err.code ?? "LOOKUP_ERROR",
						});
						cb(err);
						return;
					}

					const entries = Array.isArray(address)
						? address.map((item) => ({ address: item.address, family: item.family }))
						: [{ address, family: resolvedFamily }];

					if (isLiveProvidersDev) {
						for (const item of entries) {
							if (typeof item.address === "string") {
								allowedLiveIps.add(item.address.toLowerCase());
							}
						}
						recordEntry({
							kind: "tcp",
							allowed: true,
							host: hostname,
							port,
							family: entries[0]?.family ?? family,
							ip: entries.map((e) => e.address).join(","),
							servername,
							reason: "live-providers-dev",
						});
						if (Array.isArray(address)) {
							cb(null, address);
						} else {
							cb(null, address, resolvedFamily);
						}
						return;
					}

					const bad = entries.find((item) => !isLoopbackIp(item.address));
					if (bad) {
						recordEntry({
							kind: "tcp",
							allowed: false,
							host: hostname,
							port,
							family: bad.family ?? family,
							ip: bad.address,
							servername,
							reason: "resolved-non-loopback-denied",
							code: "EACCES",
						});
						cb(makeDeniedError(hostname, port, `resolved to non-loopback ${bad.address}`));
						return;
					}

					recordEntry({
						kind: "tcp",
						allowed: true,
						host: hostname,
						port,
						family: entries[0]?.family ?? family,
						ip: entries.map((e) => e.address).join(","),
						servername,
						reason: "mapped-loopback-host",
					});
					if (Array.isArray(address)) {
						cb(null, address);
					} else {
						cb(null, address, resolvedFamily);
					}
				});
			},
		};

		if (parsed.normalizedArray) {
			const nextArgs = parsed.cb ? [wrappedOptions, parsed.cb] : [wrappedOptions];
			for (const sym of Object.getOwnPropertySymbols(parsed.normalizedArray)) {
				nextArgs[sym] = parsed.normalizedArray[sym];
			}
			return originalConnect.call(this, nextArgs);
		}
		return parsed.cb
			? originalConnect.call(this, wrappedOptions, parsed.cb)
			: originalConnect.call(this, wrappedOptions);
	};
}
