"""Stand-in executables for a whole cache-parity window without a model, a provider or the network (docs/cache-parity.md,
P3 to P5): `pi` and `provimux` as small Python programs on a temporary PATH, talking to the stand-in provider of
test/standin_upstream.py on 127.0.0.1.

    bin = make_bin(folder, provider_url, warms=0, double_check=(), leak=True)   # writes pi, provimux, standin.json
    os.environ["PATH"] = bin + os.pathsep + os.environ["PATH"]

`pi` reads its arguments as Pi does (-p TEXT, or --mode rpc with JSONL prompts on stdin; --session-dir, --session-id,
--model), sends each turn as an OpenAI Responses request (straight to the stand-in provider with $GT_KEY, or to
$PROVIMUX_BASE_URL with $PROVIMUX_API_KEY for a `provimux/` model) and records what harness/codex_cache_ab_recorder.ts
records to $GT_RECORD. In RPC mode, after the first prompt has settled, its warmer re-sends the last request `warms`
times when the agent folder's settings ask for warming (`cacheWarming` "idle", or pi-cache-keeper's keepWarmMinutes
above 0, which also writes pi-cache-keeper's `warm` records to <agent>/cache-keeper.jsonl); a sample named in
`double_check` sends its check twice. With `leak`, it prints the token it was given on stderr, as a careless client
could: nothing of the harness may keep it.

`provimux` reads the configuration it is given (port, client key, auth folder), refuses to start without its one
credential, notes (never the value) whether that credential holds a refresh token, and forwards every request to the
stand-in provider with the credential's token, appending an `image_generation` tool and taking `prompt_cache_options`
out, as the real one may; it writes a request log in Provimux's own format (masked credentials) under
$WRITABLE_PATH/logs.
"""
import json
import os
import stat
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def make_bin(folder, provider_url, **conf):
    os.makedirs(folder, exist_ok=True)
    cfg = os.path.join(folder, "standin.json")
    with open(cfg, "w") as f:
        json.dump({"provider": provider_url, **conf}, f)
    for name in ("pi", "provimux"):
        path = os.path.join(folder, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\nexec {sys.executable} -B {os.path.abspath(__file__)} {name} {cfg} \"$@\"\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return folder


# --- shared ---------------------------------------------------------------------------------------------------------

def _post(url, body, headers):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
                                                                               **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode()


def _completed(sse):
    for line in sse.splitlines():
        if line.startswith("data:"):
            e = json.loads(line[5:])
            if e.get("type") == "response.completed":
                return e["response"]
    return None


def _mask(v):
    return v[:4] + "..." + v[-4:] if v and len(v) > 8 else "***"


# --- pi -------------------------------------------------------------------------------------------------------------

def pi(conf, argv):
    a = {"mode": "print", "text": None}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "-p":
            a["mode"] = "print"
        elif x == "--mode":
            a["mode"] = argv[i + 1]
            i += 1
        elif x in ("--session-dir", "--session-id", "--model", "--thinking", "-e"):
            a[x.lstrip("-")] = argv[i + 1]
            i += 1
        elif x.startswith("--"):
            pass
        else:
            a["text"] = x
        i += 1
    sid, model = a["session-id"], a["model"]
    agent = os.environ.get("PI_CODING_AGENT_DIR")
    settings = json.load(open(os.path.join(agent, "settings.json"))) if agent else {}
    record = os.environ.get("GT_RECORD")
    store = os.path.join(a["session-dir"], sid + ".json")
    turns = json.load(open(store)) if os.path.exists(store) else []
    if conf.get("leak"):
        sys.stderr.write(f"debug: token {os.environ.get('GT_KEY') or os.environ.get('PROVIMUX_API_KEY')}\n")

    def rec(o):
        if record:
            with open(record, "a") as f:
                f.write(json.dumps(o) + "\n")

    def send(body_turns):
        provider, mid = model.split("/", 1)
        body = {"model": mid, "instructions": "You are Pi (stand-in).", "input": body_turns, "stream": True,
                "store": False, "prompt_cache_key": sid, "prompt_cache_options": {"ttl": "30m"}}
        if provider == "provimux":
            url = os.environ["PROVIMUX_BASE_URL"] + "/v1/responses"
            h = {"Authorization": "Bearer " + os.environ["PROVIMUX_API_KEY"]}
        else:
            url = conf["provider"] + "/responses"
            h = {"Authorization": "Bearer " + os.environ.get("GT_KEY", "")}
        h["session-id"] = sid
        rec({"ev": "request", "model": mid, "prompt_cache_key_eq": True, "input_items": len(body_turns)})
        status, headers, text = _post(url, body, h)
        rec({"ev": "response", "status": status, "account": headers.get("x-provimux-account"),
             "auth_kind": headers.get("x-cpa-auth-kind"),
             "limit_headers": {k: v for k, v in headers.items() if k.startswith("x-codex-")}})
        r = _completed(text) or {}
        rec({"ev": "answer", "model": r.get("model"), "usage": r.get("usage"), "response_id": r.get("id"),
             "provimux_account": None})
        return r

    def turn(text, check=False):
        turns.append({"role": "user", "content": [{"type": "input_text", "text": text}]})
        send(turns)
        if check and sid in conf.get("double_check", ()):
            send(turns)     # a retry the client made by itself: two model requests for one check
        turns.append({"role": "assistant", "content": [{"type": "output_text", "text": "OK"}]})
        with open(store, "w") as f:
            json.dump(turns, f)

    if a["mode"] == "print":
        turn(a["text"], check=bool(turns))
        print("OK")
        return 0
    # RPC: one JSON command per line on stdin
    keeper = (settings.get("cacheKeeper") or {}).get("keepWarmMinutes", 0)
    warming = settings.get("cacheWarming") == "idle" or keeper > 0
    prompts = 0

    def warm_now():
        # the idle period between the first run and the next prompt: the warmer's refreshes (a process whose stdin
        # closes right after its first run, a baseline, has no idle period and is never warmed)
        last = list(turns[:-1])
        for n in range(int(conf.get("warms", 0))):
            rec({"ev": "warming", "action": "warm"})
            r = send(last)
            print(json.dumps({"type": "entry_appended", "entry": {"type": "cache_warming"}}), flush=True)
            if keeper > 0 and agent:
                with open(os.path.join(agent, "cache-keeper.jsonl"), "a") as f:
                    u = r.get("usage") or {}
                    hit = (u.get("input_tokens_details") or {}).get("cached_tokens", 0) > 0
                    f.write(json.dumps({"event": "warm", "action": "warm", "refresh": n + 1,
                                        "verdict": "hit" if hit else "miss", "session": sid,
                                        "at": "2026-11-29T00:00:00Z"}) + "\n")
    for line in sys.stdin:
        cmd = json.loads(line)
        if prompts == 1 and warming:
            warm_now()
        if cmd.get("type") != "prompt":
            print(json.dumps({"id": cmd.get("id"), "type": "response", "command": cmd.get("type"), "success": False}),
                  flush=True)
            continue
        print(json.dumps({"id": cmd.get("id"), "type": "response", "command": "prompt", "success": True,
                          "data": {"disposition": "started"}}), flush=True)
        rec({"ev": "agent_start"})
        turn(cmd["message"], check=prompts > 0)
        prompts += 1
        print(json.dumps({"type": "agent_end"}), flush=True)
        rec({"ev": "settled"})
        print(json.dumps({"type": "agent_settled"}), flush=True)
    return 0


# --- provimux -------------------------------------------------------------------------------------------------------

def provimux(conf, argv):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import datetime as dt
    import secrets
    cfg_path = argv[argv.index("-config") + 1]
    text = open(cfg_path).read()
    lines = text.splitlines()
    port = int(next(x.split(":", 1)[1] for x in lines if x.strip().startswith("port:")))
    key = next(lines[i + 1].strip().lstrip("- ").strip('"') for i, x in enumerate(lines) if x.strip() == "api-keys:"
               and lines[i - 1].strip() == "access:")
    auths = next(x.split(":", 1)[1].strip().strip('"') for x in lines if x.strip().startswith("auth-dir:"))
    files = [f for f in os.listdir(auths) if f.endswith(".json")]
    if len(files) != 1:
        print(f"stand-in provimux: {len(files)} credentials, one expected", flush=True)
        return 2
    cred = json.load(open(os.path.join(auths, files[0])))
    has_refresh = any(cred.get(k) for k in ("refresh_token", "refreshToken"))
    print(f"stand-in provimux: credential type {cred.get('type')}; refresh token present: {has_refresh}", flush=True)
    token = cred.get("access_token") or cred.get("api_key")
    logs = os.path.join(os.environ["WRITABLE_PATH"], "logs")
    os.makedirs(logs, exist_ok=True)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _auth(self):
            if self.headers.get("Authorization") != "Bearer " + key:
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if not self._auth():
                return
            data = b'{"object":"list","data":[]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if not self._auth():
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.loads(raw)
            up = {k: v for k, v in body.items() if k != "prompt_cache_options"}
            up["tools"] = list(body.get("tools") or []) + [{"type": "image_generation"}]
            up_headers = {"Authorization": "Bearer " + token, "session-id": self.headers.get("session-id") or "",
                          "Originator": "codex-tui"}
            t0 = dt.datetime.now().astimezone().isoformat()
            status, headers, answer = _post(conf["provider"] + "/responses", up, up_headers)
            client_h = "\n".join(f"{k}: {_mask(v) if k.lower() == 'authorization' else v}"
                                 for k, v in self.headers.items())
            up_h = "\n".join(f"{k}: {_mask(v) if k.lower() == 'authorization' else v}" for k, v in up_headers.items())
            ans_h = "\n".join(f"{k}: {v}" for k, v in headers.items())
            log = (f"=== REQUEST INFO ===\nVersion: stand-in\nURL: /v1/responses\nMethod: POST\nDownstream Transport: "
                   f"http\nUpstream Transport: http\nTimestamp: {t0}\n\n\n=== HEADERS ===\n{client_h}\n\n\n"
                   f"=== REQUEST BODY ===\n{json.dumps(body)}\n\n\n=== API REQUEST 1 ===\nTimestamp: {t0}\n"
                   f"Upstream URL: http://127.0.0.1:UPSTREAM/responses\nHTTP Method: POST\nAuth: provider=codex, "
                   f"type=oauth value={_mask(token)}\n\nHeaders:\n{up_h}\n\nBody:\n{json.dumps(up)}\n\n\n"
                   f"=== API RESPONSE 1 ===\nTimestamp: {t0}\n\nStatus: {status}\nHeaders:\n{ans_h}\n\nBody:\n"
                   f"{answer}\n\n\n=== RESPONSE ===\nStatus: {status}\n\nHeaders:\nX-Provimux-Account: a.standin1\n"
                   f"X-Cpa-Auth-Kind: oauth\n\nBody:\n{answer}\n")
            name = f"v1-responses-{dt.datetime.now().strftime('%Y-%m-%dT%H%M%S')}-{secrets.token_hex(4)}.log"
            with open(os.path.join(logs, name), "w") as f:
                f.write(log)
            data = answer.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("X-Provimux-Account", "a.standin1")
            self.send_header("X-Cpa-Auth-Kind", "oauth")
            for k, v in headers.items():
                if k.startswith("x-codex-"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    name, cfg = sys.argv[1], sys.argv[2]
    conf = json.load(open(cfg))
    sys.exit({"pi": pi, "provimux": provimux}[name](conf, sys.argv[3:]))
