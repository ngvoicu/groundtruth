import assert from "node:assert/strict";
import { test } from "node:test";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { FORBIDDEN_PORTS, fetchGuarded, isLoopback, refusedPort, refusedRedirect } from "../src/ports.ts";

test("8317 and 8787 are refused, whatever the host", () => {
  for (const url of ["http://127.0.0.1:8317/v1", "http://localhost:8787", "https://gw.example:8317/v1", "http://[::1]:8317/v1"]) {
    assert.match(refusedPort(url) ?? "", /is refused/, url);
  }
  assert.deepEqual([...FORBIDDEN_PORTS], [8317, 8787]);
});

test("a scratch gateway and a provider's API are not refused", () => {
  for (const url of ["http://127.0.0.1:18530/v1", "https://api.anthropic.com/v1", "https://api.openai.com/v1"]) {
    assert.equal(refusedPort(url), null, url);
  }
});

// --- redirects (the review of T-1384: Node's fetch follows a redirect with no port check) ---------------------------


test("a redirect to 8317 or 8787, whatever the host, or from a provider to this machine, is refused", () => {
  for (const port of FORBIDDEN_PORTS) {
    for (const to of [`http://127.0.0.1:${port}/v1`, `http://localhost:${port}`, `http://[::1]:${port}/v1`, `https://gw.example:${port}/v1`]) {
      assert.match(refusedRedirect("https://api.openai.com/v1/responses", to) ?? "", /refused: port/, to);
      assert.match(refusedRedirect("http://127.0.0.1:18530/v1", to) ?? "", /refused: port/, to);
    }
  }
  for (const to of ["http://127.0.0.1:18530/v1", "http://localhost/x", "http://[::1]:18531/", "/relative-on-the-provider-is-fine"]) {
    const why = refusedRedirect("https://api.anthropic.com/v1/messages", to);
    if (to.startsWith("/")) assert.equal(why, null);
    else assert.match(why ?? "", /remote answer/, to);
  }
  assert.equal(refusedRedirect("http://127.0.0.1:18530/a", "http://127.0.0.1:18531/b"), null);
  for (const h of ["localhost", "127.0.0.1", "127.8.0.1", "[::1]", "::1", "0.0.0.0", "a.localhost"]) assert.ok(isLoopback(h), h);
  for (const h of ["api.openai.com", "10.0.0.1", "localhost.example"]) assert.ok(!isLoopback(h), h);
});

type Answer = { status: number; location?: string };
function fakeFetch(answers: Record<string, Answer>, calls: string[]): typeof fetch {
  return (async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    calls.push(url);
    assert.equal(init?.redirect, "manual");
    const a = answers[url] ?? { status: 200 };
    return new Response(a.status === 200 ? "fixture" : null, { status: a.status, headers: a.location ? { location: a.location } : {} });
  }) as typeof fetch;
}

test("fetchGuarded never asks for a refused target (nothing is sent there)", async () => {
  for (const port of FORBIDDEN_PORTS) {
    for (const status of [301, 302, 303, 307, 308]) {
      const calls: string[] = [];
      const start = "https://api.openai.com/v1/responses";
      const f = fakeFetch({ [start]: { status, location: `http://localhost:${port}/v1/responses` } }, calls);
      await assert.rejects(fetchGuarded(start, { method: "POST", body: "x" }, f), /refused: port/);
      assert.deepEqual(calls, [start]);
    }
  }
  const calls: string[] = [];
  const f = fakeFetch({ "https://api.openai.com/v1/r": { status: 307, location: "http://127.0.0.1:18530/v1/r" } }, calls);
  await assert.rejects(fetchGuarded("https://api.openai.com/v1/r", { method: "POST" }, f), /remote answer/);
  assert.equal(calls.length, 1);
});

test("fetchGuarded follows a same-origin 307 or 308 only, and passes any other answer as it is", async () => {
  const calls: string[] = [];
  const f = fakeFetch(
    {
      "https://p.example/v1/a": { status: 307, location: "/v1/b" },
      "https://p.example/v1/b": { status: 308, location: "https://p.example/v1/c" },
      "https://p.example/v1/x": { status: 302, location: "/v1/c" },
      "https://p.example/v1/y": { status: 307, location: "https://q.example/v1/c" },
      "https://p.example/v1/z": { status: 304 },
    },
    calls,
  );
  const res = await fetchGuarded("https://p.example/v1/a", { method: "POST", body: "x" }, f);
  assert.equal(res.status, 200);
  assert.deepEqual(calls, ["https://p.example/v1/a", "https://p.example/v1/b", "https://p.example/v1/c"]);
  await assert.rejects(fetchGuarded("https://p.example/v1/x", { method: "POST" }, f), /would not send the request as asked/);
  await assert.rejects(fetchGuarded("https://p.example/v1/y", { method: "POST" }, f), /another origin/);
  assert.equal((await fetchGuarded("https://p.example/v1/z", {}, f)).status, 304);
});

function listen(handler: Parameters<typeof createServer>[1], port: number): Promise<Server> {
  const s = createServer(handler);
  return new Promise((ok, fail) => {
    s.once("error", fail);
    s.listen(port, "127.0.0.1", () => ok(s));
  });
}

async function scratchServer(handler: Parameters<typeof createServer>[1]): Promise<Server> {
  for (let port = 18560; port < 18600; port++) {
    try {
      return await listen(handler, port);
    } catch {}
  }
  throw new Error("no free scratch port");
}

test("with Node's own fetch: a redirect to another scratch port is not followed blindly (a stub's 302 is refused)", async () => {
  let reached = 0;
  const target = await scratchServer((_q, r) => {
    reached++;
    r.end("fixture");
  });
  const tport = (target.address() as AddressInfo).port;
  const start = await scratchServer((_q, r) => {
    r.writeHead(302, { location: `http://127.0.0.1:${tport}/health` }).end();
  });
  const sport = (start.address() as AddressInfo).port;
  try {
    // plain fetch follows (as the review showed); fetchGuarded does not: another origin
    assert.equal(await (await fetch(`http://127.0.0.1:${sport}/health`)).text(), "fixture");
    assert.equal(reached, 1);
    await assert.rejects(fetchGuarded(`http://127.0.0.1:${sport}/health`, {}), /another origin/);
    assert.equal(reached, 1);
  } finally {
    start.close();
    target.close();
  }
});
