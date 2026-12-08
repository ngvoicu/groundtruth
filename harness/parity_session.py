#!/usr/bin/env python3
"""The long-session arm of a cache-parity window (docs/cache-parity.md, 2.1 and 3.7): Pi as its owner runs it.

One `pi --mode rpc` process per sample, open from the priming to the check: the priming prompt, then idle until the
sample's age, then the check prompt, then the process ends (stdin closed). RPC counts as a session with an interface,
so pi-cache-keeper behaves as in the terminal. Loaded: pi-provimux and pi-cache-keeper from the workspace's checkouts
(versions recorded) and harness/parity_recorder.ts; the model through the window's scratch gateway.

**Settings.** The owner's three cache keys, read (never written) from Pi's settings, `~/.pi/agent/settings.json`:
`cacheWarming`, `transport`, `cacheKeeper` (`owner_settings`), written into the arm's own agent folder under the
window's scratch folder with what the window changes, each change recorded (`session_settings`):
- `cacheKeeper.compactBeforeExpiry: false` (a window's prompts are far below pi-cache-keeper's 140,000 tokens, and a
  compaction would be a request of its own);
- a pair's lifetime overrides `cacheKeeper.cacheRetention` (`1h`: long, `5m`: short), and says so;
- the `session-keepwarm` arm (decision 6, Claude only) sets `cacheKeeper.keepWarmMinutes` to the smallest value
  pi-cache-keeper offers that covers the pair's longest age.
Nothing else of the owner's settings file is read into the arm (no package, no device id, no theme).

**What a sample records.** The recorder writes the run's boundaries (`agent_start`, `settled`) in the order Pi made its
requests, so: the priming's requests (between the first `agent_start` and its `settled`), the **keep-warm** requests
(between that `settled` and the check's `agent_start`: Pi's own warmer or pi-cache-keeper's), the check's requests.
The check counts only when it is one model request (harness/parity.py's `judge`); each keep-warm request comes back
as a row of role `keep-warm` with its cache read. pi-cache-keeper's own `warm` and `data` records of the session
(<agent>/cache-keeper.jsonl: event, action, verdict; no content) and Pi's warming decisions are counted beside them.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

OWNER_SETTINGS = os.path.join(os.path.expanduser("~"), ".pi", "agent", "settings.json")
OWNER_KEYS = ("cacheWarming", "transport", "cacheKeeper")
KEEP_WARM_CHOICES = (0, 30, 60, 120, 180, 240, 360, 480, 720, 1440)   # pi-cache-keeper's own (config.ts)
KEEPER_FIELDS = ("event", "action", "verdict", "refresh", "stop", "reason", "idleMinutes", "secondsLeft")
WAIT_S = 600


def owner_settings(path=OWNER_SETTINGS):
    """The owner's three cache keys, by name, from Pi's settings file (opened read-only; nothing else is kept).
    A key he has not set is left out: the arm then has Pi's or pi-cache-keeper's default, and the record says so."""
    with open(path) as f:
        data = json.load(f)
    return {k: json.loads(json.dumps(data[k])) for k in OWNER_KEYS if k in data}


def keep_warm_minutes(longest_age_s):
    need = -(-int(longest_age_s) // 60)
    return next((m for m in KEEP_WARM_CHOICES if m >= need), KEEP_WARM_CHOICES[-1])


def session_settings(owner, effort, lifetime=None, keep_warm=False, longest_age_s=0):
    """(the arm's settings.json, the changes made to the owner's three keys, as `key: from -> to` lines)."""
    s = {k: json.loads(json.dumps(owner[k])) for k in OWNER_KEYS if k in owner}
    ck = dict(s.get("cacheKeeper") or {})
    changes = []

    def put(k, v, why):
        if ck.get(k, "<default>") != v:
            changes.append(f"cacheKeeper.{k}: {json.dumps(ck.get(k, '<default>'))} -> {json.dumps(v)} ({why})")
        ck[k] = v
    put("compactBeforeExpiry", False, "no compaction inside a window")
    if lifetime:
        put("cacheRetention", "long" if lifetime == "1h" else "short", f"the pair's lifetime {lifetime}")
    if keep_warm:
        put("keepWarmMinutes", keep_warm_minutes(longest_age_s), "the keep-warm row (decision 6)")
    else:
        put("keepWarmMinutes", 0, "no keep-warm on the plain session arm")
    s["cacheKeeper"] = ck
    if s.get("cacheWarming", "<default>") != "off":
        changes.append(f"cacheWarming: {json.dumps(s.get('cacheWarming', '<default>'))} -> \"off\" "
                       "(no built-in cache warming inside a window)")
    s["cacheWarming"] = "off"
    if effort is not None:   # None: no thinking level asked (parity.py --pi-thinking none)
        s["defaultThinkingLevel"] = effort
    s["quietStartup"] = True
    return s, changes


def _version(folder):
    try:
        return json.load(open(os.path.join(folder, "package.json"))).get("version")
    except (OSError, ValueError):
        return None


def phases(records):
    """The records of one process, split by the run boundaries: (prime, keep-warm, check), each a list of requests;
    a request is {"request": ..., "responses": [...], "created": [...], "answers": [...]}: over SSE the account
    marker is on the response's headers, over the WebSocket on the turn's `response.created` (Provimux's
    `provimux_account`), which the recorder writes as a `created` record. Requests before the first `agent_start` or
    after the check's `settled` go nowhere (none is expected); `warming` decisions are counted apart."""
    out = {"prime": [], "keep-warm": [], "check": [], "outside": []}
    runs = 0
    idle = False
    cur = None
    decisions = 0
    for r in records:
        ev = r.get("ev")
        if ev == "agent_start":
            runs += 1
            idle = False
            cur = None
        elif ev == "settled":
            idle = True
            cur = None
        elif ev == "warming":
            decisions += 1
        elif ev == "request":
            where = ("keep-warm" if runs == 1 else "outside") if idle else \
                ("prime" if runs == 1 else "check" if runs == 2 else "outside")
            cur = {"request": r, "responses": [], "created": [], "answers": [], "receipts": [], "t": r.get("t")}
            out[where].append(cur)
        elif ev == "response" and cur is not None:
            cur["responses"].append(r)
        elif ev == "created" and cur is not None:
            cur["created"].append(r)
        elif ev == "answer" and cur is not None:
            cur["answers"].append(r)
        elif ev == "receipt" and cur is not None:
            cur["receipts"].append(r)
    out["decisions"] = decisions
    return out


class Slots:
    """The long-session processes open at once in a window, over all its session arms: never more than `cap` (the
    chief's 24). Windows plan their rounds to fit (parity.fit_sessions); this is the guard when timing drifts."""

    def __init__(self, cap):
        self.cap, self.open = cap, 0
        self.most = 0
        self._mu = threading.Lock()

    def take(self):
        with self._mu:
            if self.open >= self.cap:
                return False
            self.open += 1
            self.most = max(self.most, self.open)
            return True

    def give(self):
        with self._mu:
            self.open = max(0, self.open - 1)


class SessionDriver:
    """The `session` arm (or `session-keepwarm`): see the module's text. `pi` is the command (a stand-in in tests).
    `slots`: the window's Slots, shared by its session arms (default: one of MAX_OPEN_SESSIONS for this arm)."""
    time_left = None        # set by the window before each call (parity.Window.call)

    def __init__(self, arm, route, model, effort, scratch, gateway, settings, changes, extensions, pi="pi",
                 sandbox=None, slots=None):
        import parity as W
        self.W = W
        self.arm, self.route, self.model, self.effort = arm, route, model, effort
        self.client = "pi+cliproxyapi+session"
        self.s, self.gateway, self.pi = scratch, gateway, pi
        self.extensions = list(extensions)
        # under sandbox-exec, refused anywhere but macOS (ports.require_mac); sandbox=False: the tests' stand-ins only
        self.sandbox = True if sandbox is None else sandbox
        self.agent = os.path.join(scratch, f"agent-{arm}")
        for d in ("home", "tmp", "sessions", "work", "records"):
            os.makedirs(os.path.join(scratch, d), mode=0o700, exist_ok=True)
        os.makedirs(self.agent, mode=0o700, exist_ok=True)
        with open(os.path.join(self.agent, "settings.json"), "w") as f:
            json.dump(settings, f)
        self.settings, self.changes = settings, changes
        self.open = {}      # sample id -> its process
        self.n = 0
        self.slots = slots or Slots(W.MAX_OPEN_SESSIONS)

    def shown(self):
        return {"arm": self.arm, "client": self.client,
                "settings": {k: self.settings.get(k) for k in OWNER_KEYS},
                "changed": list(self.changes),
                "extensions": {os.path.basename(e.rstrip("/")): _version(e) for e in self.extensions}}

    # one process -----------------------------------------------------------------------------------------------------
    def _start(self, sid):
        """The sample's process, or None when the window already has MAX_OPEN_SESSIONS of them open."""
        W = self.W
        if not self.slots.take():
            return None
        self.n += 1
        recf = os.path.join(self.s, "records", f"{sid}-session-{self.n:03d}.jsonl")
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.s, "home"), TMPDIR=os.path.join(self.s, "tmp"),
                   PI_CODING_AGENT_DIR=self.agent, PI_SKIP_VERSION_CHECK="1", GT_RECORD=recf,
                   PROVIMUX_BASE_URL=self.gateway.base_url, PROVIMUX_API_KEY=self.gateway.key, PROVIMUX_FAST="false")
        exts = []
        for e in self.extensions + [os.path.join(HERE, "parity_recorder.ts")]:
            exts += ["-e", e]
        argv = [self.pi, "--mode", "rpc", "--no-extensions", *exts, "--no-skills", "--no-prompt-templates",
                "--no-context-files", "--session-dir", os.path.join(self.s, "sessions"), "--session-id", sid,
                "--model", f"provimux/{W.gateway_model(self.route, self.model)}",
                *(["--thinking", self.effort] if self.effort is not None else [])]
        if self.sandbox:
            argv = W.ports.sandboxed(argv, W.sandbox_profile(self.s), f"parity arm {self.arm}: Pi")
        try:
            p = subprocess.Popen(argv, env=env, cwd=os.path.join(self.s, "work"), stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        except BaseException:
            self.slots.give()
            raise
        q = queue.Queue()

        def read():
            for line in iter(p.stdout.readline, b""):
                try:
                    q.put(json.loads(line))
                except ValueError:
                    pass
            q.put(None)
        threading.Thread(target=read, daemon=True).start()
        proc = {"p": p, "q": q, "rec": recf, "settled": 0, "ended": False}
        self.open[sid] = proc
        return proc

    def _prompt(self, proc, text, timeout=None):
        """Sends one prompt and waits for its run to settle. False when the process ended or did not settle."""
        want = proc["settled"] + 1
        try:
            proc["p"].stdin.write((json.dumps({"id": f"p{want}", "type": "prompt", "message": text}) + "\n").encode())
            proc["p"].stdin.flush()
        except (BrokenPipeError, OSError):
            return False
        # the wait is capped at the time the window has left in its day: past it the process is ended, so
        # that no request is in flight after 20:30
        left = self.time_left if timeout is None else timeout
        until = time.time() + (WAIT_S if left is None else max(0.0, min(WAIT_S, left)))
        while proc["settled"] < want:
            try:
                ev = proc["q"].get(timeout=max(0.0, until - time.time()))
            except queue.Empty:
                try:
                    proc["p"].kill()
                except OSError:
                    pass
                proc["ended"] = True
                return False
            if ev is None:
                proc["ended"] = True
                return False
            if ev.get("type") == "agent_settled":
                proc["settled"] += 1
            elif ev.get("type") == "response" and ev.get("command") == "prompt" and not ev.get("success"):
                return False
        return True

    def _end(self, sid):
        proc = self.open.pop(sid, None)
        if not proc:
            return
        self.slots.give()
        try:
            proc["p"].stdin.close()
        except OSError:
            pass
        try:
            proc["p"].wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc["p"].kill()
            proc["p"].wait()

    def _records(self, proc):
        out = []
        if os.path.exists(proc["rec"]):
            for line in open(proc["rec"]):
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        return out

    def _result(self, reqs, sid, ok=True):
        W = self.W
        answers = [a for r in reqs for a in r["answers"]]
        resps = [x for r in reqs for x in r["responses"]]
        last = answers[-1] if answers else {}
        usage = W.norm_usage(last.get("usage"))
        lim = {}
        for r in resps:
            lim.update({k: v for k, v in (r.get("limit_headers") or {}).items()
                        if "turn-state" not in k and len(str(v)) <= 40})
        # the account marker of every answer: the SSE response's header, or on the WebSocket the turn's
        # response.created (and its response.completed, where Provimux puts it there too). Provimux puts it at the
        # frame's top level, which the recorder reads since the first real window (2026-11-29: it read only the
        # frame's `response`, so no WebSocket answer was named). Each request is named by its own; a request that
        # answered with none, or two requests named differently, show in the account.
        acc = set()
        unnamed = 0
        for r in reqs:
            mine = ({x.get("account") for x in r["responses"]}
                    | {x.get("provimux_account") for x in r["created"]}
                    | {x.get("provimux_account") for x in r["answers"]}
                    | {x.get("provimux_account") for x in r.get("receipts") or ()})
            mine = {m for m in mine if m}
            if r["answers"] and not mine:
                unnamed += 1
            acc |= mine
        kinds = sorted({r.get("auth_kind") for r in resps if r.get("auth_kind")}
                       | {c.get("auth_kind") for q in reqs for c in q["created"] if c.get("auth_kind")})
        if len(reqs) <= 1:
            account = ("gw:" + W.h12(next(iter(acc)))) if (len(acc) == 1 and not unnamed) else None
        else:
            account = ("gw:" + ",".join(W.h12(a) for a in sorted(acc)) + (",unnamed" if unnamed else "")) if acc else None
        out = {"ok": ok and usage is not None, "calls": len(reqs), "usage": usage, "handle": sid,
               # the first request's input: a priming's own size when the turn took more requests (Window.size_arm)
               "first_input": (W.norm_usage(answers[0].get("usage")) or {}).get("input") if answers else None,
               # the reasoning effort each request carried, as Pi built it (the recorder's `effort`; null: no field)
               "efforts": [r["request"].get("effort") for r in reqs],
               "model_ok": W.model_answered(last.get("model"), self.route, self.model),
               "transport_ok": bool(answers), "transport": "sse" if resps else ("websocket" if answers else None),
               "limit_headers": lim, "auth_kinds": kinds,
               "account": account,
               "limit_sign": any(r.get("status") == 429 for r in resps)}
        if "apikey" in kinds and self.route in W.LOGIN_CLIENT:
            out["stop"] = "an API key answered through the scratch gateway on a login's arm"
        return out

    def _keeper(self, sid):
        path = os.path.join(self.agent, "cache-keeper.jsonl")
        out = []
        if os.path.exists(path):
            for line in open(path):
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("session") == sid and r.get("event") in ("warm", "data"):
                    out.append({k: r[k] for k in KEEPER_FIELDS if k in r})
        return out

    # the driver's three calls ----------------------------------------------------------------------------------------
    def full(self):
        return {"ok": False, "calls": 0, "error_kind": f"{self.W.MAX_OPEN_SESSIONS} session processes open already"}

    def baseline(self, sid, timeout=None):
        import probe as P
        proc = self._start(sid)
        if proc is None:
            return self.full()
        ok = self._prompt(proc, P.baseline_prompt(sid), timeout=timeout)
        self._end(sid)
        ph = phases(self._records(proc))
        return self._result(ph["prime"], sid, ok)

    def prime(self, sid, words, timeout=None):
        import probe as P
        proc = self._start(sid)
        if proc is None:
            return self.full()
        ok = self._prompt(proc, P.prime_prompt(sid, words), timeout=timeout)
        ph = phases(self._records(proc))
        r = self._result(ph["prime"], sid, ok)
        if not ok:
            self._end(sid)
        return r

    def check(self, sid, primed, timeout=None):
        W = self.W
        proc = self.open.get(sid)
        if proc is None:
            return {"ok": False, "error_kind": "the session's process is not open", "calls": 0}
        ok = self._prompt(proc, W.CHECK, timeout=timeout)
        self._end(sid)
        ph = phases(self._records(proc))
        r = self._result(ph["check"], sid, ok)
        warm = []
        for k in ph["keep-warm"]:
            kr = self._result([k], sid)
            warm.append({"t": k.get("t"), "usage": kr["usage"], "account": kr["account"], "efforts": kr["efforts"],
                         "limit_headers": kr["limit_headers"], "model_ok": kr["model_ok"],
                         "same_account": kr["account"] == r.get("account")})
        r["keep_warm"] = warm
        r["warmer"] = {"pi_decisions": ph["decisions"], "cache_keeper": self._keeper(sid),
                       "outside_runs": len(ph["outside"])}
        return r

    def abandon(self, sid):
        """A priming that will never be checked (a control outside its size): its process ends now, before any warmer
        of it sends anything."""
        self._end(sid)

    def close(self):
        for sid in list(self.open):
            proc = self.open.pop(sid)
            self.slots.give()
            try:
                proc["p"].kill()
                proc["p"].wait(timeout=10)
            except Exception:  # noqa: BLE001
                pass
