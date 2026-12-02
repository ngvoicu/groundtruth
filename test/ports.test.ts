import assert from "node:assert/strict";
import { test } from "node:test";
import { FORBIDDEN_PORTS, refusedPort } from "../src/ports.ts";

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
