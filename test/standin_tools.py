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

Its warmer can also run **on its own timer**, as Pi's and pi-cache-keeper's do: with `warm_every` (seconds, real
time), a thread re-sends the last request every `warm_every` seconds once the first prompt has settled (up to `warms`
times, or without end when `warms` is 0), whatever the parent does: a session that idles while the window sleeps
sends all the same. With `transport: "websocket"`, it records what Pi's recorder records over the WebSocket: no
`response` record, the account marker on a `created` record (`provimux_account`). With `pids`, each process writes
its pid there (a test then checks that none is left alive).

`provimux` reads the configuration it is given (port, client key, auth folder), refuses to start without its one
credential, notes (never the value) whether that credential holds a refresh token, and forwards every request to the
stand-in provider with the credential's token, appending an `image_generation` tool and taking `prompt_cache_options`
out, as the real one may; it writes a request log in Provimux's own format (masked credentials) under
$WRITABLE_PATH/logs. Each answer names its account by `X-Provimux-Account`: `marker` (default `a.standin1`), or
`check_marker` for a check. A request whose body names a session of `retry` is logged with a first attempt that failed
(502) and was retried, in Provimux's own order (every attempt's request, then the error, then every attempt's answer:
request_logger_format.go); one that names a session of `unlogged` is answered and not logged (a log that lost a
request).
"""
import json
import os
from pathlib import Path
import stat
import tempfile
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def write_pi_extension(folder, name="pi-provimux"):
    """A stand-in manifest, V3 reader and bridge for plans that never launch real Pi."""
    root = Path(folder) / "extensions" if name == "pi-provimux" else Path(folder)
    readings = root / "readings"
    readings.mkdir(parents=True, exist_ok=True)
    (Path(folder) / "package.json").write_text(json.dumps({"name": name, "version": STANDIN_EXTENSIONS[name]}))
    (root / "bridge-contract.ts").write_text('export const PROVIMUX_BRIDGE_CHANNEL = "provimux:bridge:v5";\n'
                                             'export const PROVIMUX_BRIDGE_VERSION = 5;\n')
    if name == "pi-provimux":
        (root / "runtime.ts").write_text('const RUNTIME_KEY = Symbol.for("pi-provimux.runtime.v5");\n')
    (readings / "cache.ts").write_text('export const PROVIDERS_DEV_V3_API = "https://providers.dev/api/v3";\n')
    (readings / "client.ts").write_text('baseUrl: (options.baseUrl ?? PROVIDERS_DEV_V3_API),\n')


def pi_extension(case, name="pi-provimux"):
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    write_pi_extension(folder.name, name)
    return folder.name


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
    # the extensions a window loads, beside the stand-ins, as the tests name them (<tmp>/pi-provimux,
    # <tmp>/pi-cache-keeper): a package.json with its version, which the window's `versions` line records
    for name in STANDIN_EXTENSIONS:
        ext = os.path.join(os.path.dirname(os.path.abspath(folder)), name)
        os.makedirs(ext, exist_ok=True)
        if not os.path.exists(os.path.join(ext, "package.json")):
            write_pi_extension(ext, name)
    return folder


# The versions the stand-ins give (`pi --version`, `provimux -version`, the extensions' package.json).
STANDIN_PI = "1.7.0"
STANDIN_PROVIMUX = ("Provimux Version: 8.1.8-pmx.4 (based on CLIProxyAPI 8.1.8) by providers.dev, Commit: 0bff7cce1, "
                    "BuiltAt: 2026-12-02T10:00:00Z")
STANDIN_EXTENSIONS = {"pi-provimux": "105.1.8", "pi-cache-keeper": "0.15.0"}


# --- shared ---------------------------------------------------------------------------------------------------------

def _post(url, body, headers):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
                                                                               **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode()


CHECK_TEXT = "Reply with OK only. Do not use any tools."   # the check's whole prompt (harness/parity.py CHECK)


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
    if "--version" in argv:
        print(STANDIN_PI)
        return 0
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
    if conf.get("pids"):
        os.makedirs(conf["pids"], exist_ok=True)
        with open(os.path.join(conf["pids"], f"pi-{os.getpid()}"), "w") as f:
            f.write(str(os.getpid()))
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
        if conf.get("transport") == "websocket":
            # Pi's recorder over the WebSocket: no response record; the account on the turn's response.created
            rec({"ev": "created", "model": mid, "provimux_account": headers.get("x-provimux-account")})
        else:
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
    import threading
    every = float(conf.get("warm_every") or 0)
    lock = threading.Lock()

    def timer():
        # the warmer's own timer: refreshes while the session idles, whatever its parent is doing
        import time as _t
        n = 0
        while not conf.get("warms") or n < int(conf["warms"]):
            _t.sleep(every)
            with lock:
                last = list(turns[:-1]) if turns else []
                rec({"ev": "warming", "action": "warm"})
                try:
                    send(last)
                except Exception:  # noqa: BLE001 - refused upstream: the warmer tries again at its next tick
                    pass
            n += 1
    started = False
    for line in sys.stdin:
        cmd = json.loads(line)
        if prompts == 1 and warming and not every:
            warm_now()
        if cmd.get("type") != "prompt":
            print(json.dumps({"id": cmd.get("id"), "type": "response", "command": cmd.get("type"), "success": False}),
                  flush=True)
            continue
        print(json.dumps({"id": cmd.get("id"), "type": "response", "command": "prompt", "success": True,
                          "data": {"disposition": "started"}}), flush=True)
        with lock:
            rec({"ev": "agent_start"})
            turn(cmd["message"], check=prompts > 0)
            prompts += 1
            print(json.dumps({"type": "agent_end"}), flush=True)
            rec({"ev": "settled"})
            print(json.dumps({"type": "agent_settled"}), flush=True)
        if every and warming and not started:
            started = True
            threading.Thread(target=timer, daemon=True).start()
    return 0


# --- provimux -------------------------------------------------------------------------------------------------------

def provimux(conf, argv):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import datetime as dt
    import secrets
    if "-version" in argv:   # as Provimux: the version line, then the flag refused
        print(STANDIN_PROVIMUX)
        return 2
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
    if conf.get("pids"):
        os.makedirs(conf["pids"], exist_ok=True)
        with open(os.path.join(conf["pids"], f"provimux-{os.getpid()}"), "w") as f:
            f.write(str(os.getpid()))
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
            try:
                status, headers, answer = _post(conf["provider"] + "/responses", up, up_headers)
            except OSError:
                status, headers, answer = 502, {}, '{"error": "upstream unreachable"}'
            text = json.dumps(body)
            last = ((body.get("input") or [{}])[-1].get("content") or [{}])[0].get("text")
            marker = conf.get("check_marker") if conf.get("check_marker") and last == CHECK_TEXT \
                else conf.get("marker", "a.standin1")
            retried = False
            for sid_ in conf.get("retry") or ():
                if sid_ in text and sid_ not in retried_once:
                    retried_once.add(sid_)
                    retried = True
            client_h = "\n".join(f"{k}: {_mask(v) if k.lower() == 'authorization' else v}"
                                 for k, v in self.headers.items())
            up_h = "\n".join(f"{k}: {_mask(v) if k.lower() == 'authorization' else v}" for k, v in up_headers.items())
            ans_h = "\n".join(f"{k}: {v}" for k, v in headers.items())
            n = 2 if retried else 1
            # Provimux's order: every attempt's request, then the errors, then every attempt's answer
            reqs = "".join(f"=== API REQUEST {i} ===\nTimestamp: {t0}\n"
                           f"Upstream URL: http://127.0.0.1:UPSTREAM/responses\nHTTP Method: POST\nAuth: provider=codex, "
                           f"type=oauth value={_mask(token)}\n\nHeaders:\n{up_h}\n\nBody:\n{json.dumps(up)}\n\n\n"
                           for i in range(1, n + 1))
            errs = f"=== API ERROR RESPONSE ===\nHTTP Status: 502\nupstream reset\n\n" if retried else ""
            answers = (f"=== API RESPONSE 1 ===\nTimestamp: {t0}\n\nStatus: 502\nHeaders:\n\nBody:\n"
                       '{"error": "upstream reset"}\n\n' if retried else "")
            answers += (f"=== API RESPONSE {n} ===\nTimestamp: {t0}\n\nStatus: {status}\nHeaders:\n{ans_h}\n\nBody:\n"
                        f"{answer}\n\n\n")
            log = (f"=== REQUEST INFO ===\nVersion: stand-in\nURL: /v1/responses\nMethod: POST\nDownstream Transport: "
                   f"http\nUpstream Transport: http\nTimestamp: {t0}\n\n\n=== HEADERS ===\n{client_h}\n\n\n"
                   f"=== REQUEST BODY ===\n{json.dumps(body)}\n\n\n" + reqs + errs + answers
                   + f"=== RESPONSE ===\nStatus: {status}\n\nHeaders:\nX-Provimux-Account: {marker}\n"
                   f"X-Cpa-Auth-Kind: oauth\n\nBody:\n{answer}\n")
            name = f"v1-responses-{dt.datetime.now().strftime('%Y-%m-%dT%H%M%S')}-{secrets.token_hex(4)}.log"
            if not any(x in text for x in conf.get("unlogged") or ()):   # a request the log lost
                with open(os.path.join(logs, name), "w") as f:
                    f.write(log)
            data = answer.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            if marker:
                self.send_header("X-Provimux-Account", marker)
            self.send_header("X-Cpa-Auth-Kind", "oauth")
            for k, v in headers.items():
                if k.startswith("x-codex-"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    retried_once = set()
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    name, cfg = sys.argv[1], sys.argv[2]
    conf = json.load(open(cfg))
    sys.exit({"pi": pi, "provimux": provimux}[name](conf, sys.argv[3:]))
