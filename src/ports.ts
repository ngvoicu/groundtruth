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
