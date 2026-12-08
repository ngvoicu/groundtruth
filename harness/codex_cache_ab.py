#!/usr/bin/env python3
"""Codex subscription cache, side by side (2026-11-29): Codex CLI against Pi, straight and through Provimux.

One login (the Codex CLI login of the own-client nights, <client-home>/codex-cli), one model (gpt-6.2-sol by default,
or run's --model; reasoning low), one prompt block (harness/probe.py's prime prompt, 3,000 random words), interleaved in one window:

  a  Codex CLI (harness/clients.py's Codex driver, its state folder, throwaway HOME and sandbox)
  b  Pi straight to the Codex backend over SSE
  c  Pi straight to the Codex backend over WebSocket
  d  Pi through a scratch Provimux on its own loopback port (request log on), over SSE as in agent_gateway.py
  e  as b, plus the request header `thread-id: <Pi's session id>` (Codex CLI sends one)

Each arm: a baseline (its own prompt without a block), a control (primed, checked at 30 s; one more in a fresh session
if cold, as harness/probe.py), then N samples primed in turn and checked once at 10 minutes, each its own session.
Warm, as in probe.py and agent_gateway.py: the cache read covers the arm's baseline and at least half of the block.

Pi runs with PI_CODING_AGENT_DIR, HOME and TMPDIR in --scratch, cache warming off, no skills, prompt templates or
context files, only the recorder extension (harness/codex_cache_ab_recorder.ts; d adds pi-provimux), under
sandbox-exec with no file write under the home folder outside --scratch. Pi's arms b, c and e present the Codex CLI
login's access token as the openai-codex provider's key (models.json "$GT_CODEX_TOKEN"); the scratch Provimux gets the
same access token without its refresh token, so nothing but Codex CLI can ever refresh (rotate) that login.

The token is read from the login file into the child's environment only; it is never printed, logged or written
outside --scratch (the scratch gateway's credential file, removed by `gateway-down`).

    python3 harness/codex_cache_ab.py setup --scratch S
    python3 harness/codex_cache_ab.py gateway-up --scratch S --port 18517
    python3 harness/codex_cache_ab.py run --scratch S --port 18517 --reps 5 --outfile S/raw.jsonl
    python3 harness/codex_cache_ab.py keys --scratch S --raw S/raw.jsonl      # equal / not equal, from the gateway's log
    python3 harness/codex_cache_ab.py gateway-down --scratch S
    python3 harness/codex_cache_ab.py publish --out results/<folder> S/raw.jsonl

The scratch gateway's port is one of 18500 to 18599, never 8317 or 8787. `run` trusts nothing `setup` saved: before
anything (at any hour) and again before each Pi invocation it reads every Pi arm's agent folder (models.json's baseUrl,
settings.json; never a credential file) and refuses either port under any key or in any text (harness/ports.py,
check_saved_folder); a --port given is checked whatever the arms. `gateway-up` records Provimux's version in
<scratch>/pmx/version (for the results that pass through it). `run` keeps the day rule (harness/day.py): it starts
from 08:00 to 20:00 Bucharest time, sends nothing with less than 5 s left before 20:30, and caps each invocation's
timeout at the time left.
"""
import argparse
import base64
import datetime as dt
import glob
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients as C  # noqa: E402
import day as DAY  # noqa: E402
import ports  # noqa: E402
import probe as P  # noqa: E402
from agent_gateway import LIMIT_WORDS, answered_by_model, sandbox_profile  # noqa: E402

MODEL = "gpt-6.2-sol"
EFFORT = "low"
WORDS = 3000
CHECK_AGE = 600
CONTROL_AGE = 30
ARMS = "abcdef"
FORBIDDEN_PORTS = (8317, 8787)
PORT_RANGE = (18500, 18599)             # the scratch gateways' ports
THE_DAY = None                          # run(): its day (harness/day.py)
INVOKE_TIMEOUT_S = 600
RECORDER = os.path.join(HERE, "codex_cache_ab_recorder.ts")
ARM_DOC = {"a": "codex-cli (WebSocket)", "b": "pi direct, SSE", "c": "pi direct, WebSocket",
           "d": "pi + scratch provimux, SSE", "e": "pi direct, SSE, + thread-id",
           "f": "pi direct, SSE, + prompt_cache_options.ttl 12h"}


def now_iso(t=None):
    return dt.datetime.fromtimestamp(t if t is not None else time.time(), dt.timezone.utc).isoformat(timespec="seconds")


def client_home():
    g = os.environ.get("GROUNDTRUTH_CLIENT_HOME") or os.path.expanduser("~/groundtruth-clients")
    return os.path.abspath(g)


def codex_login():
    """The Codex CLI login's access token, account id and id token (never printed)."""
    with open(os.path.join(client_home(), "codex-cli", "auth.json")) as f:
        t = json.load(f)["tokens"]
    return t["access_token"], t.get("account_id"), t.get("id_token")


def jwt_claims(tok):
    p = tok.split(".")[1]
    p += "=" * (-len(p) % 4)
    return json.loads(base64.urlsafe_b64decode(p))


def h12(s):
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def check_port(port):
    """The scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE. Returns it (arm d builds its base URL
    from what this returns)."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"port {port} is refused (the owner's live gateway, or reserved)")
    if not PORT_RANGE[0] <= port <= PORT_RANGE[1]:
        raise SystemExit(f"port {port} is refused: the scratch gateway uses {PORT_RANGE[0]} to {PORT_RANGE[1]}")
    return port


def invoke_timeout():
    return THE_DAY.timeout(INVOKE_TIMEOUT_S) if THE_DAY is not None else INVOKE_TIMEOUT_S


# --- setup ----------------------------------------------------------------------------------------------------------

def pi_agent_dir(scratch, arm):
    return os.path.join(scratch, f"agent-{arm}")


def check_base_url(url):
    """A base URL an arm sends to: never on port 8317 or 8787, whatever the host (localhost, 127.0.0.1, [::1],
    0.0.0.0 or a name, with or without a scheme). Returns it."""
    return ports.check_url(url, "--dry-base-url")


def check_saved_arms(scratch, arms):
    """`run` trusts nothing `setup` saved: each Pi arm's agent folder (models.json's baseUrl, settings.json) is read
    and refused when anything in it points at 8317 or 8787, before the run starts and again before each Pi
    invocation (harness/ports.py, check_saved_folder)."""
    for arm in arms:
        if arm in "bcdef":
            ports.check_saved_folder(pi_agent_dir(os.path.abspath(scratch), arm), f"arm {arm}'s saved settings")


def setup(a):
    if a.dry_base_url:
        check_base_url(a.dry_base_url)   # before anything is written: no arm is ever pointed at 8317 or 8787
    s = os.path.abspath(a.scratch)
    if not C.inside(s, client_home()):
        raise SystemExit("--scratch must lie under <client-home>")
    for d in ("", "home", "tmp", "sessions", "work", "records", "pmx", "pmx/auths", "pmx/writable"):
        os.makedirs(os.path.join(s, d), mode=0o700, exist_ok=True)
    for arm in "bcdef":
        ad = pi_agent_dir(s, arm)
        os.makedirs(ad, mode=0o700, exist_ok=True)
        settings = {"cacheWarming": "off", "transport": "websocket" if arm == "c" else "sse",
                    "defaultThinkingLevel": EFFORT, "quietStartup": True}
        with open(os.path.join(ad, "settings.json"), "w") as f:
            json.dump(settings, f)
        if arm in "bcef":
            prov = {"apiKey": "$GT_CODEX_TOKEN"}
            if a.dry_base_url:
                prov["baseUrl"] = a.dry_base_url
            with open(os.path.join(ad, "models.json"), "w") as f:
                json.dump({"providers": {"openai-codex": prov}}, f)
    print("setup: done")


# --- the scratch gateway --------------------------------------------------------------------------------------------

def gateway_up(a):
    check_port(a.port)
    ports.require_mac("codex_cache_ab gateway-up")
    s = os.path.abspath(a.scratch)
    pmx = os.path.join(s, "pmx")
    if os.path.exists(os.path.join(pmx, "pid")):
        raise SystemExit("gateway: a pid file exists: gateway-down first")
    key = "gt-" + secrets.token_hex(16)
    with open(os.path.join(pmx, "client.key"), "w") as f:
        f.write(key)
    os.chmod(os.path.join(pmx, "client.key"), 0o600)
    cfg = "\n".join([
        "config-version: 8",
        "models:",
        "  live-lists: false",
        "  published-lists: false",
        "server:",
        '  host: "127.0.0.1"',
        f"  port: {a.port}",
        "access:",
        "  api-keys:",
        f'    - "{key}"',
        "oauth:",
        f'  auth-dir: "{os.path.join(pmx, "auths")}"',
        "observability:",
        "  logs:",
        "    request-log: true",
        "    logging-to-file: true",
        "",
    ])
    conf = os.path.join(pmx, "config.yaml")
    with open(conf, "w") as f:
        f.write(cfg)
    os.chmod(conf, 0o600)
    tok, acct, idt = codex_login()
    claims = jwt_claims(tok)
    auth = claims.get("https://api.openai.com/auth") or {}
    email = ""
    if idt:
        try:
            email = jwt_claims(idt).get("email") or ""
        except Exception:  # noqa: BLE001
            email = ""
    cred = {"type": "codex", "access_token": tok, "refresh_token": "", "id_token": "",
            "account_id": acct or auth.get("chatgpt_account_id") or "", "email": email,
            "expired": dt.datetime.fromtimestamp(claims["exp"], dt.timezone.utc).isoformat(),
            "last_refresh": dt.datetime.now(dt.timezone.utc).isoformat()}
    if auth.get("chatgpt_plan_type"):
        cred["plan_type"] = auth["chatgpt_plan_type"]
    cp = os.path.join(pmx, "auths", "codex-gt.json")
    fd = os.open(cp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cred, f)
    env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
    env.update(HOME=os.path.join(s, "home"), TMPDIR=os.path.join(s, "tmp"), WRITABLE_PATH=os.path.join(pmx, "writable"))
    version = subprocess.run(["provimux", "-v"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    vline = next((x for x in (version.stdout + version.stderr).splitlines() if "Version" in x), "")[:120]
    with open(os.path.join(pmx, "version"), "w") as f:
        f.write(vline + "\n")
    print(f"gateway: {vline or 'provimux -v named no version'}")
    argv = ["provimux", "-config", conf, "-local-model"]
    argv = ports.sandboxed(argv, sandbox_profile(s), "codex_cache_ab gateway-up: Provimux")
    log = open(os.path.join(pmx, "console.log"), "ab")
    p = subprocess.Popen(argv, cwd=pmx, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    with open(os.path.join(pmx, "pid"), "w") as f:
        f.write(str(p.pid))
    for _ in range(60):
        time.sleep(1)
        if p.poll() is not None:
            raise SystemExit(f"gateway: exited with {p.returncode} (see <scratch>/pmx/console.log)")
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{a.port}/v1/models?include=accounts",
                                         headers={"Authorization": "Bearer " + key})
            data = json.load(ports.open_url(req, timeout=5))["data"]
        except Exception:  # noqa: BLE001
            continue
        m = next((x for x in data if x["id"] == MODEL), None)
        accts = (m or {}).get("accounts") or []
        print(f"gateway: up on 127.0.0.1:{a.port}, pid {p.pid}; {MODEL} listed: {bool(m)}; accounts: "
              f"{[(x.get('provider'), x.get('kind')) for x in accts]}")
        return
    raise SystemExit("gateway: no answer in 60 s")


def gateway_down(a):
    s = os.path.abspath(a.scratch)
    pmx = os.path.join(s, "pmx")
    pidf = os.path.join(pmx, "pid")
    if os.path.exists(pidf):
        pid = int(open(pidf).read().strip())
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(30):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(1)
        else:
            os.killpg(pid, signal.SIGKILL)
        os.remove(pidf)
    # the credential (an access token) and the client key go with the gateway
    for f in [os.path.join(pmx, "auths", "codex-gt.json"), os.path.join(pmx, "client.key")]:
        if os.path.exists(f):
            os.remove(f)
    print("gateway: down; credential and client key removed")


# --- one invocation -------------------------------------------------------------------------------------------------

class Stop(Exception):
    pass


def read_records(path):
    out = []
    if os.path.exists(path):
        for line in open(path):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def norm_usage(u):
    if not isinstance(u, dict):
        return None
    det = u.get("input_tokens_details") or {}
    return {"input": u.get("input_tokens") or 0, "cache_read": det.get("cached_tokens") or 0,
            "output": u.get("output_tokens") or 0}


class Arms:
    def __init__(self, a):
        self.a = a
        self.s = os.path.abspath(a.scratch)
        self.n = 0
        self.codex = None
        self.codex_tmp = None
        self.codex_sessions = {}
        tok, acct, _ = codex_login()
        self.login_hash = h12(acct or jwt_claims(tok)["https://api.openai.com/auth"]["chatgpt_account_id"])

    # Codex CLI ------------------------------------------------------------------------------------------------------
    def codex_session(self):
        if self.codex is None:
            client = C.CLIENTS["codex"](MODEL, EFFORT)
            root = os.path.dirname(HERE)
            home = C.state_folder(client, client_home(), root)
            env = client.environment(home)
            tmp = tempfile.mkdtemp(prefix="groundtruth-cxab-")
            self.codex_tmp = tmp
            writable = [home, env.get("HOME"), env.get("TMPDIR"), tmp]
            self.codex = C.Session(client, env=env, io=os.path.join(tmp, "io"), work=os.path.join(tmp, "work"),
                                   home=home, writable=writable)
            self.codex_version = client.version(env, writable=writable)
        return self.codex

    def run_codex(self, role, sample, text, resume=None):
        sess = self.codex_session()
        if THE_DAY is not None:
            sess.timeout = THE_DAY.timeout(900)  # clients.Session's own 900 s, capped at the day's end
        t0 = time.time()
        try:
            if resume:
                u = sess.resume(resume, text)
                handle = resume
            else:
                handle, u = sess.start(text)
        except C.Refused as e:
            raise Stop(f"codex-cli refused ({e.kind})") from None
        except C.ClientError as e:
            return {"t0": t0, "ok": False, "error_kind": getattr(e, "kind", None) or "error", "handle": resume}
        r = u.record()
        self.codex_sessions.setdefault(handle, len(self.codex_sessions) + 1)
        # the model of this invocation's own turn, from the thread's session file (clients.codex_answer)
        ok = bool(u.model) and not u.model_issue and C.same_model(u.model, MODEL, exact=True)
        return {"t0": t0, "ok": True, "handle": handle, "codex_raw": {k: r.get(k) for k in ("total", "cached")},
                "calls": r.get("calls"), "answer_model": MODEL if ok else None, "model_ok": ok,
                "model_issue": u.model_issue, "model_evidence": r.get("model_evidence"),
                "account": "codex:" + self.login_hash, "transport": "codex-cli default"}

    # Pi -------------------------------------------------------------------------------------------------------------
    def run_pi(self, arm, role, sample, text):
        self.n += 1
        recf = os.path.join(self.s, "records", f"{sample}-{self.n:03d}-{role}.jsonl")  # one file per invocation
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.s, "home"), TMPDIR=os.path.join(self.s, "tmp"),
                   PI_CODING_AGENT_DIR=pi_agent_dir(self.s, arm), PI_SKIP_VERSION_CHECK="1", PI_OFFLINE="1",
                   GT_RECORD=recf)
        exts = []
        check_saved_arms(self.s, arm)   # the saved folder as it is now, at each invocation
        if arm == "d":
            env.update(PROVIMUX_BASE_URL=ports.check_url(f"http://127.0.0.1:{check_port(self.a.port)}", "arm d"),
                       PROVIMUX_API_KEY=open(os.path.join(self.s, "pmx", "client.key")).read().strip(),
                       PROVIMUX_FAST="false")
            exts += ["-e", self.a.extension]
            model = f"provimux/{MODEL}"
        else:
            env["GT_CODEX_TOKEN"] = codex_login()[0]
            model = f"openai-codex/{MODEL}"
        if arm == "e":
            env["GT_ADD_THREAD_ID"] = "1"
        if arm == "f":
            env["GT_CACHE_TTL"] = "12h"
        exts += ["-e", RECORDER]
        argv = ["pi", "-p", "--no-extensions", *exts, "--no-skills", "--no-prompt-templates", "--no-context-files",
                "--session-dir", os.path.join(self.s, "sessions"), "--session-id", sample, "--model", model,
                "--thinking", EFFORT, text]
        argv = ports.sandboxed(argv, sandbox_profile(self.s), f"codex_cache_ab arm {arm}: Pi")
        t0 = time.time()
        try:
            p = subprocess.run(argv, env=env, cwd=os.path.join(self.s, "work"), capture_output=True, text=True,
                               timeout=invoke_timeout(), stdin=subprocess.DEVNULL)
            code, err = p.returncode, p.stderr
        except subprocess.TimeoutExpired:
            code, err = "timeout", ""
        recs = read_records(recf)
        reqs = [r for r in recs if r["ev"] == "request"]
        hdrs = [r for r in recs if r["ev"] == "headers"]
        resps = [r for r in recs if r["ev"] == "response"]
        answers = [r for r in recs if r["ev"] == "answer"]
        created = [r for r in recs if r["ev"] == "created"]
        receipts = [r for r in recs if r.get("ev") == "receipt"]
        errors = [r for r in recs if r["ev"] == "error"]
        last = answers[-1] if answers else {}
        usage = norm_usage(last.get("usage"))
        out = {"t0": t0, "ok": code == 0 and usage is not None, "exit": code, "calls": len(reqs), "usage": usage,
               "answer_model": last.get("model"),
               "model_ok": bool(last) and bool(last.get("model")) and answered_by_model(last.get("model"), MODEL),
               "status": [r.get("status") for r in resps]}
        if code != 0:
            out["stderr"] = C.Redactor(env, [self.s, os.path.expanduser("~")])(err or "")[-400:]
        # what the request carried: equal to the session id or not, never a value
        out["keys"] = {"prompt_cache_key_eq": [r.get("prompt_cache_key_eq") for r in reqs],
                       "session_id_eq": [h.get("session_id_eq") for h in hdrs],
                       "x_client_request_id_eq": [h.get("x_client_request_id_eq") for h in hdrs],
                       "thread_id_eq": [h.get("thread_id_eq") for h in hdrs],
                       "header_hook_calls": len(hdrs),
                       "effort": [r.get("effort") for r in reqs], "model": [r.get("model") for r in reqs],
                       "previous_response_id": [r.get("previous_response_id") for r in reqs]}
        out["cache_options_sent"] = [r.get("prompt_cache_options") for r in reqs]
        out["cache_options_echoed"] = last.get("prompt_cache_options") if last else None
        out["usage_raw"] = last.get("usage") if last else None
        out["response_id"] = last.get("response_id") if last else None
        out["service_tier"] = last.get("service_tier") if last else None
        out["x_request_id"] = [r.get("x_request_id") for r in resps]
        # transport: an SSE answer fires after_provider_response, a WebSocket answer does not
        out["transport"] = "sse" if resps else ("websocket" if answers else None)
        if arm == "d":
            legacy = {r.get("account") for r in resps} | {r.get("provimux_account") for r in answers + created}
            legacy = {a for a in legacy if isinstance(a, str) and a}
            if legacy:
                acc = legacy
            else:
                acc = {r.get("provimux_account") for r in receipts
                       if isinstance(r.get("provimux_account"), str) and r.get("provimux_account")}
            if len(reqs) <= 1:
                out["account"] = ("provimux:" + next(iter(acc))) if len(acc) == 1 else None
            else:
                out["account"] = ("provimux:" + ",".join(sorted(acc))) if acc else None
            out["auth_kind"] = sorted({r.get("auth_kind") for r in resps if r.get("auth_kind")})
        else:
            # Pi's hook does not see the headers Pi builds itself (chatgpt-account-id, session-id): the account is the
            # login whose access token Pi was given, the one Codex CLI uses
            out["account"] = "codex:" + self.login_hash if answers else None
        lim = {}
        for r in resps:
            # numbers and short words only: never an opaque state (x-codex-turn-state)
            lim.update({k: v for k, v in (r.get("limit_headers") or {}).items()
                        if "turn-state" not in k and len(str(v)) <= 40})
        out["limit_headers"] = lim
        if errors:
            out["errors"] = [e.get("text") for e in errors]
        sign = any(LIMIT_WORDS.search(e.get("text") or "") for e in errors) or any(s == 429 for s in out["status"])
        if code != 0 and LIMIT_WORDS.search(out.get("stderr") or ""):
            sign = True
        if "apikey" in (out.get("auth_kind") or []):
            raise Stop("an API key answered through the scratch gateway")
        out["limit_sign"] = sign
        return out

    def invoke(self, arm, role, sample, text, resume=None):
        if arm == "a":
            r = self.run_codex(role, sample, text, resume=resume)
        else:
            r = self.run_pi(arm, role, sample, text)
        if r.get("limit_sign"):
            r["stop"] = "limit or wait sign in an answer"
        for k, v in (r.get("limit_headers") or {}).items():
            if "used-percent" in k:
                try:
                    if float(v) >= 90:
                        r["stop"] = f"{k} reached stop threshold"
                except ValueError:
                    pass
        return r


# --- the run --------------------------------------------------------------------------------------------------------

def run(a):
    global THE_DAY
    arms = [x for x in a.arms if x in ARMS]
    if a.port:
        check_port(a.port)   # a port given is checked whatever the arms
    check_saved_arms(a.scratch, arms)   # before anything, any hour: a saved direct-arm URL is never trusted
    ports.require_mac("codex_cache_ab run")   # every arm runs under sandbox-exec
    why = DAY.refusal(time.time(), None, "codex_cache_ab run")
    if why:
        raise SystemExit(why)
    THE_DAY = DAY.Day()
    if "d" in arms:
        check_port(a.port)
        if not os.path.exists(os.path.join(a.scratch, "pmx", "pid")):
            raise SystemExit("arm d: the scratch gateway is not up (gateway-up)")
    A = Arms(a)
    out = open(a.outfile, "a", buffering=1)
    tag = uuid.uuid4().hex[:8]
    baseline = {}

    def log(rec):
        rec.setdefault("model", MODEL)
        out.write(json.dumps(rec) + "\n")

    def end(why):
        log({"kind": "end", "t": now_iso(), "reason": why})
        print(f"end: {why}", flush=True)

    def words(arm):
        return a.words_a if arm == "a" else a.words_pi

    def call(arm, role, sample, text, prime=None, resume=None):
        if not THE_DAY.may_send():
            raise Stop("day-end: nothing is sent at 20:30 or later")
        r = A.invoke(arm, role, sample, text, resume=resume)
        u = cum = None
        if r.get("ok"):
            if arm == "a":
                raw = r.get("codex_raw") or {}
                cum = {"input": raw.get("total") or 0, "cache_read": raw.get("cached") or 0}
                u = dict(cum)
                if prime is not None:  # `codex exec resume` reports the thread's running total
                    pu = prime.get("usage_cumulative") or {}
                    u = {"input": cum["input"] - pu.get("input", 0), "cache_read": cum["cache_read"] - pu.get("cache_read", 0)}
            else:
                u = r.get("usage")
        rec = {"kind": "request", "arm": arm, "arm_is": ARM_DOC[arm], "role": role, "sample": sample,
               "t_start": now_iso(r["t0"]),
               **{k: v for k, v in r.items() if k not in ("t0", "codex_raw", "handle", "usage")}, "usage": u}
        if arm == "a":
            rec["session"] = A.codex_sessions.get(r.get("handle"))
            rec["usage_cumulative"] = cum
        print(f"{now_iso()} {arm} {role:8s} {sample}: calls={rec.get('calls')} usage={u} "
              f"transport={rec.get('transport')} model_ok={rec.get('model_ok')}", flush=True)
        return rec, r

    def judge(arm, rec, prime, age, t0, t_check):
        rec["target_age_s"] = age
        rec["age_s"] = round(t_check - t0, 1)
        why = []
        for name, x in (("prime", prime), ("check", rec)):
            if x.get("calls") != 1:
                why.append(f"{name}: {x.get('calls')} model requests")
            if not x.get("usage"):
                why.append(f"{name}: no answer")
            if not x.get("model_ok"):
                why.append(f"{name}: the answer is not shown to be {MODEL}")
            if arm in "bcdef" and x.get("transport") != ("websocket" if arm == "c" else "sse"):
                why.append(f"{name}: transport {x.get('transport')}")
        if prime.get("account") != rec.get("account"):
            why.append("prime and check answered by different accounts")
        b = baseline.get(arm)
        warm = None
        if rec.get("usage") and prime.get("usage") and b:
            blk = max(prime["usage"]["input"] - b, 1)
            warm = rec["usage"]["cache_read"] >= b + blk / 2
            rec["block_tokens"] = blk
        rec["baseline_input"] = b
        rec["prime_usage"] = prime.get("usage")
        rec["warm"] = warm
        rec["late"] = rec["age_s"] > P.late_after(age)
        if rec["late"]:
            why.append("late")
        rec["counted"], rec["not_counted_because"] = (not why), why
        print(f"    -> age {rec['age_s']} s warm={warm} counted={not why} {why}", flush=True)
        return rec

    import parity as PAR
    log({"kind": "start", "t": now_iso(), "tool": "codex_cache_ab", "arms": {x: ARM_DOC[x] for x in arms},
         "model": MODEL, "effort": EFFORT, "words": {"codex-cli": a.words_a, "pi": a.words_pi}, "filler": "random (harness/probe.py prime_prompt)",
         "reps": a.reps, "check_ages_s": a.ages, "control_age_s": CONTROL_AGE,
         "pi": PAR.pi_version(A.s) or "",
         "provimux": (subprocess.run(["provimux", "-h"], capture_output=True, text=True).stdout.splitlines() or [""])[0][:120]
         if "d" in arms else None,
         "pi_provimux": json.load(open(os.path.join(a.extension, "package.json")))["version"] if "d" in arms else None,
         "cache_warming": "off", "tag": tag})
    try:
        for arm in arms:
            sid = f"gt-{tag}-{arm}-base"
            rec, r = call(arm, "baseline", sid, P.baseline_prompt(sid))
            log(rec)
            if rec.get("stop"):
                return end(rec["stop"])
            baseline[arm] = (rec.get("usage") or {}).get("input")
            if not baseline[arm]:
                return end(f"arm {arm}: no baseline")
        if a.smoke:
            return end("smoke: baselines only")
        for arm in arms:
            for k in range(2):
                sid = f"gt-{tag}-{arm}-c{k}"
                prec, pr = call(arm, "prime", sid, P.prime_prompt(sid, words(arm)))
                prec["for"] = "control"
                log(prec)
                if prec.get("stop"):
                    return end(prec["stop"])
                if not pr.get("ok"):
                    continue
                time.sleep(max(0, pr["t0"] + CONTROL_AGE - time.time()))
                tc = time.time()
                crec, cr = call(arm, "control", sid, C.OK_PROMPT, prime=prec, resume=pr.get("handle"))
                judge(arm, crec, prec, CONTROL_AGE, pr["t0"], tc)
                log(crec)
                if crec.get("stop"):
                    return end(crec["stop"])
                if crec.get("warm"):
                    break
        primed = []
        k = 0
        for rep in range(a.reps):
            for age in sorted(a.ages, reverse=True):  # the longer age first: its wait covers the others' priming
                order = arms[k % len(arms):] + arms[:k % len(arms)]
                k += 1
                for arm in order:
                    sid = f"gt-{tag}-{arm}-{age // 60}m-{rep}" if len(a.ages) > 1 else f"gt-{tag}-{arm}-{rep}"
                    prec, pr = call(arm, "prime", sid, P.prime_prompt(sid, words(arm)))
                    log(prec)
                    if prec.get("stop"):
                        return end(prec["stop"])
                    if pr.get("ok"):
                        primed.append((pr["t0"] + age, pr["t0"], age, arm, sid, prec, pr))
        primed.sort(key=lambda x: x[0])
        for due, t0, age, arm, sid, prec, pr in primed:
            time.sleep(max(0, due - time.time()))
            tc = time.time()
            crec, cr = call(arm, "check", sid, C.OK_PROMPT, prime=prec, resume=pr.get("handle"))
            judge(arm, crec, prec, age, t0, tc)
            log(crec)
            if crec.get("stop"):
                return end(crec["stop"])
        return end("done")
    except Stop as e:
        return end(str(e))
    finally:
        if A.codex_tmp:
            shutil.rmtree(A.codex_tmp, ignore_errors=True)


# --- the gateway's log: the keys sent upstream -----------------------------------------------------------------------

def keys(a):
    """From the scratch gateway's request log: for every model request of arm d, whether the upstream request's
    prompt_cache_key and Session-Id equal Pi's session id. Prints counts only, never a line of the log."""
    s = os.path.abspath(a.scratch)
    rows = [json.loads(x) for x in open(a.raw) if x.strip()]
    d_sids = {r["sample"] for r in rows if r.get("kind") == "request" and r.get("arm") == "d"}
    files = sorted(set(glob.glob(os.path.join(s, "pmx", "**", "*.log"), recursive=True)))
    res = {"log_files": 0, "model_request_logs": 0, "pi_session_known": 0, "upstream_requests": 0,
           "prompt_cache_key": {"equal": 0, "not_equal": 0, "absent": 0},
           "session_id_header": {"equal": 0, "not_equal": 0, "absent": 0}}
    per_request = []
    sid_re = re.compile(r"(?im)^session[-_]id:\s*(\S+)\s*$")
    for f in files:
        res["log_files"] += 1
        text = open(f, errors="replace").read()
        if "/responses" not in text or "=== API REQUEST" not in text:
            continue
        res["model_request_logs"] += 1
        head, _, rest = text.partition("=== API REQUEST")
        m = sid_re.search(head)
        pi_sid = m.group(1) if m else None
        if pi_sid in d_sids:
            res["pi_session_known"] += 1
        for sect in ("=== API REQUEST" + rest).split("=== API REQUEST")[1:]:
            sect = sect.split("=== API RESPONSE")[0]
            res["upstream_requests"] += 1
            hm = sid_re.search(sect)
            k = "absent" if not hm else ("equal" if pi_sid and hm.group(1) == pi_sid else "not_equal")
            res["session_id_header"][k] += 1
            pm = re.search(r'"prompt_cache_key"\s*:\s*"([^"]*)"', sect)
            k2 = "absent" if not pm else ("equal" if pi_sid and pm.group(1) == pi_sid else "not_equal")
            res["prompt_cache_key"][k2] += 1
            # the upstream answer of this request: its headers and the response it names
            ans = (rest.split("=== API RESPONSE", 1) + [""])[1].split("=== API REQUEST")[0]
            req_head = sect.split("\n\n")[0] if "\n\n" in sect else sect
            rid = re.search(r'"id"\s*:\s*"(resp_[^"]+)"', ans)
            tier_req = re.search(r'"service_tier"\s*:\s*"([^"]*)"', sect)
            tiers = re.findall(r'"service_tier"\s*:\s*"([^"]*)"', ans)
            per_request.append({
                "pi_session": pi_sid if pi_sid in d_sids else ("(not this run)" if pi_sid else None),
                "upstream_session_id": k, "upstream_prompt_cache_key": k2,
                "x_request_id_in_upstream_request": bool(re.search(r"(?im)^x-request-id:", sect)),
                "x_request_id_in_upstream_answer": bool(re.search(r"(?im)^x-request-id:", ans)),
                "x_oai_request_id_in_upstream_answer": bool(re.search(r"(?im)^x-oai-request-id:", ans)),
                "x_codex_turn_state_in_upstream_request": bool(re.search(r"(?im)^x-codex-turn-state:", sect)),
                "response_id": rid.group(1) if rid else None,
                "service_tier_requested": tier_req.group(1) if tier_req else None,
                "service_tier_answered": tiers[-1] if tiers else None,  # the last event's (response.completed)
                "log_time": os.path.basename(f).split("-2026-")[-1][:17] if "-2026-" in os.path.basename(f) else None})
    print(json.dumps(res))
    if a.rows:
        with open(a.rows, "w") as f:
            for r in per_request:
                f.write(json.dumps(r) + "\n")


# --- publishing -----------------------------------------------------------------------------------------------------

MARKER = re.compile(r"\b[as]\.[a-z0-9]{12,}\b")


def publish(a):
    rows = [json.loads(x) for x in open(a.raw) if x.strip()]
    labels = {}

    def label(v):
        if not v:
            return v
        if v not in labels:
            kind = v.split(":", 1)[0]
            name = "codex-login" if kind == "codex" else "scratch-provimux-account"
            n = sum(1 for x in labels.values() if x.startswith(name)) + 1
            labels[v] = f"{name}-{n}"
        return labels[v]

    with io.StringIO() as f:
        for r in rows:
            r = dict(r)
            if "account" in r:
                r["account"] = label(r["account"])
            if "provimux_account" in r:
                v = r["provimux_account"]
                r["provimux_account"] = label(v if v.startswith("provimux:") else "provimux:" + v) if isinstance(v, str) and v else v
            if "stderr" in r:
                # the answer's own error line (already redacted), without Pi's warnings; the rest stays private
                lines = [x for x in (r["stderr"] or "").splitlines() if x.strip() and not x.startswith("Warning:")]
                r["error_text"] = lines[-1][:200] if lines and not re.search(r"/|@|<redacted>", lines[-1]) else None
                r["stderr"] = "<kept private>"
            if isinstance(r.get("usage_raw"), dict):  # the per-message attribution is keyed by the provider's ids
                r["usage_raw"] = {k: v for k, v in r["usage_raw"].items() if k != "attribution"}
            if r.get("response_id"):  # an id the provider gives its answer: only a hash of it
                r["response_id"] = "sha12:" + hashlib.sha256(r["response_id"].encode()).hexdigest()[:12]
            if "limit_headers" in r:  # header names only; never publish quota header values
                lim = r.pop("limit_headers")
                r["limit_header_names"] = sorted(lim.keys()) if isinstance(lim, dict) else []
            line = json.dumps(r)
            left = MARKER.findall(line)
            if left:
                raise SystemExit(f"a row still holds {len(left)} account marker(s) after labelling: not written")
            f.write(line + "\n")
        payload = f.getvalue()
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, os.path.basename(a.raw)), "w") as f:
        f.write(payload)
    for v in labels.values():
        print(v)


def main():
    global MODEL
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup")
    p.add_argument("--scratch", required=True)
    p.add_argument("--dry-base-url", help="a dry look only: Pi's direct arms send here")
    p = sub.add_parser("gateway-up")
    p.add_argument("--scratch", required=True)
    p.add_argument("--port", type=int, required=True)
    p = sub.add_parser("gateway-down")
    p.add_argument("--scratch", required=True)
    p = sub.add_parser("run")
    p.add_argument("--scratch", required=True)
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--arms", default=ARMS)
    p.add_argument("--reps", type=int, default=5)
    p.add_argument("--smoke", action="store_true", help="the baselines only")
    p.add_argument("--words-a", type=int, default=WORDS, help="block words for Codex CLI (arm a)")
    p.add_argument("--words-pi", type=int, default=WORDS, help="block words for Pi's arms (to match a's prompt size)")
    p.add_argument("--ages", default=str(CHECK_AGE), help="check ages in seconds, comma-separated (default 600)")
    p.add_argument("--outfile", required=True)
    p.add_argument("--model", default=MODEL, help=f"the Codex plan's model (default {MODEL})")
    p.add_argument("--extension", default=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))),
                                                       "pi-provimux"))
    p = sub.add_parser("keys")
    p.add_argument("--scratch", required=True)
    p.add_argument("--raw", required=True)
    p.add_argument("--rows", help="write one row per upstream request here (private: response ids)")
    p = sub.add_parser("publish")
    p.add_argument("--out", required=True)
    p.add_argument("raw")
    a = ap.parse_args()
    if getattr(a, "ages", None):
        a.ages = [int(x) for x in a.ages.split(",")]
    if getattr(a, "model", None):
        MODEL = a.model
    {"setup": setup, "gateway-up": gateway_up, "gateway-down": gateway_down, "run": run, "keys": keys,
     "publish": publish}[a.cmd](a)


if __name__ == "__main__":
    main()
