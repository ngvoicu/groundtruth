#!/usr/bin/env python3
"""Makes the fixture logs of test/test_parity_upstream.py: a scratch Provimux (the installed `provimux`) on 127.0.0.1,
in a scratch folder of its own, against the stand-in provider of test/standin_upstream.py, also on 127.0.0.1. Nothing
leaves the machine; no credential exists (the keys are made-up strings, the Devin session token too).

    python3 test/fixtures/parity_upstream/make_fixtures.py --scratch <a private folder> [--port 185xx]

Three formats, each a priming and a check of one session as Pi would send them (and, for the Codex format, a session
whose second request is a keep-warm: the priming's body again):

- codex:  OpenAI Responses, through an `api-keys.codex` group whose base-url is the stand-in (a Codex login's requests
  go to chatgpt.com, which a scratch gateway cannot be pointed away from: the key group takes the same executor);
- claude: Anthropic Messages, through an `api-keys.claude` key with `cloak.mode: always` (the Claude Code shape a login
  gets: the identity, the billing line, the session header);
- devin:  the Devin executor with a session token and the stand-in as its base_url.

The request logs Provimux wrote are copied into this folder, with the stand-in's port and the scratch folder's path
replaced by fixed strings. They are what harness/parity_upstream.py reads in a window.

Made on 2026-11-29 with Provimux 8.1.8-pmx.1 (0fb41cc64). No request left the machine for a model or a provider; at its
start Provimux itself asks npm and an update service for client version strings (it does at every start, a window's
scratch gateway too; no setting turns that off), and its control panel download is switched off here.
"""
import argparse
import json
import os
import sys
sys.dont_write_bytecode = True
import time  # noqa: E402
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TEST = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, TEST)
sys.path.insert(0, os.path.join(os.path.dirname(TEST), "harness"))
from standin_upstream import StandInUpstream  # noqa: E402
import parity as W  # noqa: E402

CLIENT_KEY = "gt-fixture-client-key-0000"
UP_KEY = {"codex": "fixture-upstream-codex-key", "claude": "fixture-upstream-claude-key"}
DEVIN_TOKEN = "devin-session-token$fixture-devin-token-0000"
SID = {"codex": "gt-fx01-gw-real-300s-r0", "claude": "gt-fx02-gw-real-3600s-r0", "devin": "gt-fx03-gw-real-300s-r0",
       "codex-warm": "gt-fx04-session-real-300s-r0"}
MODEL = {"codex": "gpt-6.2-sol", "claude": "claude-fable-5-2", "devin": "devin/swe-2-1"}


def config(port, upstream, scratch):
    pmx = os.path.join(scratch, "pmx")
    return "\n".join([
        "config-version: 8", "models:", "  live-lists: false", "  published-lists: false",
        "server:", '  host: "127.0.0.1"', f"  port: {port}", "  kv-store:", f'    path: "{os.path.join(pmx, "kv")}"',
        "access:", "  api-keys:", f'    - "{CLIENT_KEY}"',
        "oauth:", f'  auth-dir: "{os.path.join(pmx, "auths")}"',
        "observability:", "  logs:", "    request-log: true", "    logging-to-file: true",
        "management:", "  disable-control-panel: true",
        # the request-shaping settings a window may copy (decision 5): here, so that the fixtures hold a tool the gateway
        # added and a field it removed, on the Codex format
        "requests:", "  payload:", "    override-raw:", "      - models:", '          - name: "gpt-*"',
        '            protocol: "codex"', "        params:", '          "tools.-1": \'{"type": "image_generation"}\'',
        "    filter:", "      - models:", '          - name: "gpt-*"', '            protocol: "codex"', "        params:",
        '          - "prompt_cache_options"',
        "api-keys:",
        "  codex:", "    - name: codex-fixture", f'      base-url: "{upstream}"', "      fixed-models: true",
        "      models:", f'        - name: "{MODEL["codex"]}"', "      keys:", f'        - api-key: "{UP_KEY["codex"]}"',
        "  claude:", "    - name: claude-fixture", f'      base-url: "{upstream}"', "      fixed-models: true",
        "      models:", f'        - name: "{MODEL["claude"]}"', "      keys:", f'        - api-key: "{UP_KEY["claude"]}"',
        "          cloak:", '            mode: "always"',
        ""])


def post(port, path, body, headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + CLIENT_KEY, "Content-Type": "application/json",
                                          **headers})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, dict(r.headers), r.read().decode("utf-8", "replace")


def doc(sid, words=400):
    return (f"groundtruth cache probe {sid}\nReference document {sid}, keep it for later. Do not use any tools. "
            "Reply with OK only.\n\n<doc>\n" + " ".join(f"w{(i * 7919) % 5003}" for i in range(words)) + "\n</doc>")


CHECK = "Reply with OK only. Do not use any tools."
TOOLS_RESPONSES = [{"type": "function", "name": "read", "description": "Read a file", "parameters": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}]
TOOLS_MESSAGES = [{"name": "read", "description": "Read a file", "input_schema": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}]


def codex_requests(port, sid, keep_warm=False):
    def body(turns):
        return {"model": MODEL["codex"], "instructions": "You are Pi, a coding agent.", "input": turns,
                "tools": TOOLS_RESPONSES, "stream": True, "store": False, "prompt_cache_key": sid,
                "prompt_cache_options": {"ttl": "30m"}, "reasoning": {"effort": "low"}}
    first = [{"role": "user", "content": [{"type": "input_text", "text": doc(sid)}]}]
    h = {"session-id": sid, "originator": "pi", "User-Agent": "pi/1.7.0"}
    post(port, "/v1/responses", body(first), h)
    if keep_warm:
        post(port, "/v1/responses", body(first), h)
    second = first + [{"role": "assistant", "content": [{"type": "output_text", "text": "OK"}]},
                      {"role": "user", "content": [{"type": "input_text", "text": CHECK}]}]
    post(port, "/v1/responses", body(second), h)


def claude_requests(port, sid):
    def body(msgs):
        return {"model": MODEL["claude"], "max_tokens": 64, "stream": True,
                "system": [{"type": "text", "text": "You are Pi, a coding agent.", "cache_control": {"type": "ephemeral"}}],
                "tools": [dict(TOOLS_MESSAGES[0], cache_control={"type": "ephemeral"})], "messages": msgs}
    first = [{"role": "user", "content": [{"type": "text", "text": doc(sid), "cache_control": {"type": "ephemeral"}}]}]
    h = {"anthropic-version": "2023-06-01", "x-session-id": sid}
    post(port, "/v1/messages", body(first), h)
    second = [{"role": "user", "content": [{"type": "text", "text": doc(sid)}]},
              {"role": "assistant", "content": [{"type": "text", "text": "OK"}]},
              {"role": "user", "content": [{"type": "text", "text": CHECK, "cache_control": {"type": "ephemeral"}}]}]
    post(port, "/v1/messages", body(second), h)


def devin_requests(port, sid):
    def body(turns):
        return {"model": MODEL["devin"], "input": turns, "stream": True, "store": False, "prompt_cache_key": sid}
    first = [{"role": "user", "content": [{"type": "input_text", "text": doc(sid)}]}]
    post(port, "/v1/responses", body(first), {"session-id": sid})
    second = first + [{"role": "assistant", "content": [{"type": "output_text", "text": "OK"}]},
                      {"role": "user", "content": [{"type": "input_text", "text": CHECK}]}]
    post(port, "/v1/responses", body(second), {"session-id": sid})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--only", default="codex,claude,devin")
    a = ap.parse_args()
    scratch = os.path.abspath(a.scratch)
    if os.path.exists(os.path.join(scratch, "pmx")):
        raise SystemExit("--scratch: a pmx folder exists; use an empty folder")
    os.makedirs(scratch, mode=0o700, exist_ok=True)
    up = StandInUpstream()
    port = a.port or W.free_port()
    W.check_port(port)
    g = W.Gateway(scratch, port, settings=None)
    g.config_text = lambda: config(port, up.url, scratch)   # the fixture's own configuration (key groups)

    def devin_cred(folder):
        cred = {"type": "devin", "api_key": DEVIN_TOKEN, "session_token": DEVIN_TOKEN, "auth_kind": "oauth",
                "base_url": up.url, "user_name": "fixture", "user_id": "fixture-user"}
        path = os.path.join(folder, "devin-fixture.json")
        W._private_write(path, json.dumps(cred))
        return path
    g.credential = devin_cred
    import secrets
    saved = secrets.token_hex
    try:
        # Gateway.up makes its own client key; the fixture's is fixed so that the logs are the same on every run
        secrets.token_hex = lambda n=16: CLIENT_KEY[3:]
        try:
            g.up()
        finally:
            secrets.token_hex = saved
        for what in a.only.split(","):
            try:
                if what == "codex":
                    codex_requests(port, SID["codex"])
                    codex_requests(port, SID["codex-warm"], keep_warm=True)
                elif what == "claude":
                    claude_requests(port, SID["claude"])
                elif what == "devin":
                    devin_requests(port, SID["devin"])
            except Exception as e:  # noqa: BLE001
                print(f"{what}: {e}")
        time.sleep(1)
        logs = os.path.join(scratch, "pmx", "writable")
        found = []
        for d, _, files in os.walk(logs):
            for f in files:
                if not f.endswith(".log") or f.startswith("main"):
                    continue
                text = open(os.path.join(d, f), errors="replace").read()
                if "=== API REQUEST" not in text:
                    continue
                text = text.replace(up.url, "http://127.0.0.1:UPSTREAM").replace(f"127.0.0.1:{port}", "127.0.0.1:GATEWAY")
                text = text.replace(scratch, "<scratch>")
                stamp = text.split("Timestamp: ", 1)[1].split("\n", 1)[0]
                fmt = ("claude" if "/v1/messages" in text.split("=== API REQUEST", 1)[1][:400] else
                       "devin" if "GetChatMessage" in text else "codex")
                found.append((stamp, fmt, text))
        n = 0
        for stamp, fmt, text in sorted(found):
            out = os.path.join(HERE, fmt)
            os.makedirs(out, exist_ok=True)
            n += 1
            with open(os.path.join(out, f"{n:02d}.log"), "w") as fh:
                fh.write(text)
        print(f"{n} logs written; stand-in saw {len(up.seen)} requests")
    finally:
        W.gateway_down(scratch, keep_logs=True)
        up.close()


if __name__ == "__main__":
    main()
