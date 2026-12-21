// The ports groundtruth never sends to (harness/ports.py holds the same two): 8317, the owner's live gateway, and 8787,
// reserved. A gateway the probe measures through is a scratch one on 127.0.0.1, ports 18500 to 18599.

export const FORBIDDEN_PORTS: readonly number[] = [8317, 8787];

/** Why a base URL is refused (its port is 8317 or 8787, whatever the host), or null. */
export function refusedPort(url: string): string | null {
  let port: number;
  try {
    const u = new URL(url);
    port = u.port ? Number(u.port) : NaN;
  } catch {
    return null;
  }
  return FORBIDDEN_PORTS.includes(port) ? `--base-url: port ${port} is refused (the owner's live gateway, or reserved)` : null;
}

/** Covers the Gemini API, regional endpoints and its OpenAI-compatible paths. */
export function googleDestination(url: string): boolean {
  const host = new URL(url).hostname.toLowerCase().replace(/\.+$/, "");
  return host === "googleapis.com" || host.endsWith(".googleapis.com");
}

const LOOPBACK = /^(localhost|.+\.localhost|127(\.\d{1,3}){3}|::1|0\.0\.0\.0|::|::ffff:127(\.\d{1,3}){3}|::ffff:7f[0-9a-f]{2}:[0-9a-f]{1,4})$/i;

/** Whether a host is this machine (localhost, 127.0.0.0/8, ::1, 0.0.0.0, ::). */
export function isLoopback(host: string): boolean {
  return LOOPBACK.test(host.replace(/^\[|\]$/g, "").replace(/\.$/, ""));
}

/** Why a redirect from `from` to `to` is refused (to 8317 or 8787 whatever the host, or from a remote host to this
 * machine), or null. As harness/ports.py, check_redirect. */
export function refusedRedirect(from: string, to: string): string | null {
  let target: URL;
  try {
    target = new URL(to, from);
  } catch {
    return `a redirect from ${from} to ${JSON.stringify(to)} is refused: no URL`;
  }
  const port = target.port ? Number(target.port) : NaN;
  if (FORBIDDEN_PORTS.includes(port)) {
    return `a redirect from ${from} to ${target.href} is refused: port ${port} (the owner's live gateway, or reserved)`;
  }
  if (!isLoopback(new URL(from).hostname) && isLoopback(target.hostname)) {
    return `a redirect from ${from} to ${target.href} is refused: a remote answer never sends a request to this machine`;
  }
  return null;
}

/** fetch, but a redirect is never followed blindly: one to 8317 or 8787, or from a remote host to this machine, is
 * refused (refusedRedirect); one to another origin is refused too (the key would go with it); a same-origin 307 or 308
 * is refused on Google (one POST per reservation) and followed elsewhere at most `hops` times; any other redirect is refused. */
export async function fetchGuarded(
  url: string,
  init: RequestInit,
  fetcher: typeof fetch = fetch,
  hops = 5,
): Promise<Response> {
  let current = url;
  for (let hop = 0; ; hop++) {
    const res = await fetcher(current, { ...init, redirect: "manual" });
    const location = res.headers.get("location");
    if (res.status < 300 || res.status > 399 || location === null) return res;
    await res.body?.cancel();
    const why = refusedRedirect(current, location);
    if (why) throw new Error(why);
    const next = new URL(location, current);
    if (next.origin !== new URL(current).origin) {
      throw new Error(`a redirect from ${current} to ${next.href} is refused: another origin`);
    }
    if (res.status !== 307 && res.status !== 308) {
      throw new Error(`a redirect (${res.status}) from ${current} is refused: it would not send the request as asked`);
    }
    if (googleDestination(current)) throw new Error("Google redirect refused: one POST per reservation");
    if (hop >= hops) throw new Error(`more than ${hops} redirects from ${url}: refused`);
    current = next.href;
  }
}
