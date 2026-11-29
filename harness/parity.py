#!/usr/bin/env python3
"""Cache parity: one window of one pair, its arms side by side in rounds (docs/cache-parity.md, sections 2 to 5).

A pair is one route, one model and one lifetime setting (plan/parity.json). A window measures it at one size with
its arms interleaved:

    python3 harness/parity.py --route codex-subscription --model gpt-6.2-sol --dry-run     # sends nothing
    python3 harness/parity.py --route codex-subscription --model gpt-6.2-sol --go          # the window
    python3 harness/parity.py --route codex-subscription --model gpt-6.2-sol --go --smoke  # the baselines only
    python3 harness/parity.py gateway-down --scratch <G>/parity/<window>                    # after a crash

What one window does, in order:
1. **The guards, before anything is sent** (`Guards`): no port but 18500 to 18599, never 8317 or 8787 (refused in
   code: `check_port`); not while the Team vs Solo round's lock folder exists (`team-vs-solo/runs/real-run.lock`), and
   that folder is looked for again before every request; on the Codex and Devin logins, not across the weekly night
   (Mondays 23:00 to Tuesdays 11:30, Bucharest) and not while a night holds its lock, and the window takes the login's
   night.py lock (`<G>/night-<date>/launch/<client>.json`) for as long as it runs; the meter limits of the owner's
   decision 2 (`OWNER_LIMITS`, which the plan file can only tighten).
2. **The scratch gateway** (`Gateway`, for the `gw` arm): Provimux on 127.0.0.1 in its own folder under the window's
   scratch folder, request log on, one credential, the client key made for the window; the seven request-shaping
   settings copied from the live configuration (`copy_request_settings`: those keys only, never printed, recorded by
   name and one hash). Down at the end, always: the process, the credential and the client key.
3. **The baselines** (each arm's own prompt, no block), and from them the sizes (`sizes_of`): `F`, the vendor
   client's floor (the largest baseline plus a 700-word block, rounded up to 1,000), `real` (24,000 or `F`), whether a
   `floor` window of its own is owed (F at most three quarters of real), and the `small` sizes for Pi's arms.
4. **The controls**, which also size each arm (`size_arm`): primed at the target size, checked at 30 s; a priming
   outside 3% of the target is primed once more in a new session at the corrected length, and an arm still outside
   3% stops the window before any sample is primed; a cold control gets one more in a fresh session; an arm with
   both cold has no observable cache (the reference: the window ends).
5. **The meter** (`Meter`): from the answers' meter header, the window projects its cost and does not prime past the
   week's share or above the start ceiling; any limit, quota or wait sign stops it.
6. **The rounds**: each primes one sample per arm and per age back to back (arm order rotated), at least 120 s
   apart; each sample is checked once at its age. With --small (the pair's first window), Pi's arms add the two small
   sizes at the oldest age.
7. **The end**: every planned sample has one outcome (`counted`, `not counted` with its reasons, `not checked` or
   `not primed` with the reason sending stopped); the window's comparisons by harness/parity_rule.py.

The arms are drivers (`Driver`): `own` the vendor's client (harness/clients.py's drivers), `pi` and `gw` Pi straight
to the provider and through the scratch gateway (as harness/codex_cache_ab.py), `session` the long session (task P5).
On a login every arm uses the own client's login: its access token only, handed to Pi and to the scratch gateway by
harness/handoff.py (Codex, Claude, Devin), so that only the own client ever refreshes it.

`gateway-down --scratch <window>` after a crash: the gateway's process, its credential, client key and configuration,
and the window's own login lock when the process that took it is gone.

The window's raw file (`<G>/parity/<window>/raw.jsonl`) and its console say equal / not equal, counts and hashes,
never a token, a key, a session id or a line of any configuration.
"""
import argparse
import datetime as dt
import hashlib
import heapq
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import documented_ages as DA  # noqa: E402  (the owner's rule of 2026-11-29: each documented lifetime and the next age)
import parity_rule as R  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Bucharest")
except Exception:  # noqa: BLE001 - no tz database: the Mac's local time (the owner's Mac is in Bucharest)
    TZ = None

PLAN = os.path.join(ROOT, "plan", "parity.json")
FORBIDDEN_PORTS = (8317, 8787)          # the owner's live gateway, and a reserved one: never
PORT_RANGE = (18500, 18599)             # the scratch gateway's ports
REAL_TOKENS = 24000                     # the owner's decision 3
SMALL_TOKENS = (2900, 8400)             # Pi's own prompt plus 700 and 3,000 words (S2's and AB1's sizes)
MIN_BLOCK_TOKENS = 1700                 # a 700-word block: the smallest the harness has used
FLOOR_SHARE = 0.75                      # a floor row is measured apart only when F <= 3/4 of real
SIZE_TOLERANCE = 0.03                   # every arm's priming within 3% of its size's target
TOKENS_PER_WORD = 2.3                   # the first guess for the random block (AB2: 2.2 to 2.3); the control corrects it
ROUND_GAP_S = 120                       # rounds start at least this far apart
CONTROL_AGE_S = 30
ROUNDS = 12
CHECK = "Reply with OK only. Do not use any tools."
ARMS = ("own", "pi", "gw", "session", "session-keepwarm")   # the last: decision 6, Claude models only
NIGHT_START = (0, 23, 0)                # Monday 23:00 ...
NIGHT_END = (1, 11, 30)                 # ... to Tuesday 11:30, Bucharest: the weekly night
LOGIN_CLIENT = {"codex-subscription": "codex", "claude-subscription": "claude", "devin": "devin"}
NIGHT_ROUTES = ("codex-subscription", "devin")   # the weekly night's logins

# The owner's decision 2 (2026-11-29). The plan file may tighten these, never loosen them.
OWNER_LIMITS = {
    "codex-subscription": {"week_points": 10.0, "start_below": 60.0},
    "claude-subscription": {"week_points": 5.0, "night_hours": [0, 7]},
    "devin": {"windows": 1},
}


def now_iso(t=None):
    return dt.datetime.fromtimestamp(t if t is not None else time.time(), dt.timezone.utc).isoformat(timespec="seconds")


def h12(s):
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def local(t):
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return d.astimezone(TZ) if TZ else d.astimezone()


class Stop(Exception):
    """Sending stops: the reason is recorded, and every sample still owed is accounted for with it."""


class NotBuilt(SystemExit):
    """An arm or a route whose part is another task's (P3, P4, P5): refused before anything is sent."""


# --- the guards: ports ----------------------------------------------------------------------------------------------

def check_port(port):
    """The scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"port {port} is refused (the owner's live gateway, or reserved)")
    if not PORT_RANGE[0] <= port <= PORT_RANGE[1]:
        raise SystemExit(f"port {port} is refused: the scratch gateway uses {PORT_RANGE[0]} to {PORT_RANGE[1]}")
    return port


def free_port(bind=None):
    """A free loopback port of PORT_RANGE (never a forbidden one)."""
    for port in range(PORT_RANGE[0], PORT_RANGE[1] + 1):
        if port in FORBIDDEN_PORTS:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            continue
        finally:
            s.close()
        return check_port(port)
    raise SystemExit(f"no free port from {PORT_RANGE[0]} to {PORT_RANGE[1]}")


# --- the plan -------------------------------------------------------------------------------------------------------

def pair_ages(route, model, ages_s, lifetime=None, documented_s=()):
    """The owner's rule (harness/documented_ages.py): the pair's ages, each documented lifetime of its route (or of
    the lifetime it asks) exactly, and the next age after each; the plan file's documented_s count as documented too.
    A result that still misses one is refused (require_documented). Returns (ages, documented lifetimes)."""
    options = {"ttl": lifetime} if lifetime else None
    ages, lifetimes = DA.plan_ages(ages_s, route, model, options=options, site_documented_s=tuple(documented_s))
    DA.require_documented(ages, lifetimes, who=f"parity {route} {model}")
    return ages, lifetimes


def load_plan(path=PLAN):
    with open(path) as f:
        plan = json.load(f)
    for route, r in plan["routes"].items():
        for arm in r["arms"]:
            if arm not in ARMS:
                raise SystemExit(f"plan: {route}: unknown arm {arm}")
        if r["reference"] not in r["arms"]:
            raise SystemExit(f"plan: {route}: the reference {r['reference']} is not one of its arms")
    return plan


def limits_of(plan, route):
    """The owner's limits for a route, tightened (never loosened) by the plan file's."""
    own = dict(OWNER_LIMITS.get(route, {}))
    given = (plan["routes"][route].get("meter") or {})
    out = dict(own)
    for k, v in given.items():
        if k in ("week_points", "start_below", "windows") and k in own:
            out[k] = min(own[k], v)
        elif k == "night_hours" and k in own:
            lo, hi = own[k]
            out[k] = [max(lo, v[0]), min(hi, v[1])]
        elif k not in own:
            out[k] = v
    return out


def pair_plan(plan, route, model, lifetime=None, size="real", arms=None):
    """Everything a window of one pair needs, from the plan file and the owner's rule of ages."""
    if route not in plan["routes"]:
        raise SystemExit(f"plan: no route {route}")
    r = plan["routes"][route]
    if model not in r["models"]:
        raise SystemExit(f"plan: {route} has no model {model} ({', '.join(r['models'])})")
    lifetimes = r.get("lifetimes") or {"default": {}}
    key = lifetime or next(iter(lifetimes))
    if key not in lifetimes:
        raise SystemExit(f"plan: {route} has no lifetime setting {key} ({', '.join(lifetimes)})")
    lt = lifetimes[key]
    asked = None if key == "default" else key
    m = r["models"][model]
    documented = list(lt.get("documented_s", r.get("documented_s", ())))
    ages, documented = pair_ages(route, model, lt.get("ages_s", r.get("ages_s")), asked, documented)
    pair_arms = [a for a in (lt.get("arms") or r["arms"]) if not arms or a in arms]
    if r["reference"] not in pair_arms:
        raise SystemExit(f"{route}: the reference arm {r['reference']} must be in the window")
    if size not in ("real", "floor"):
        raise SystemExit("--size: real or floor (the small sizes ride in the first window: --small)")
    return {"route": route, "model": model, "lifetime": asked, "effort": m.get("effort", "low"),
            "arms": pair_arms, "reference": r["reference"], "ages_s": ages, "documented_s": documented,
            "expected": m.get("expected") or lt.get("expected") or r.get("expected"), "size": size,
            "small_arms": [a for a in r.get("small_arms", ["pi", "gw"]) if a in pair_arms],
            "small_models": r.get("small_models"), "small_once": bool(r.get("small_once")),
            "vendor_client": r.get("vendor_client"), "limits": limits_of(plan, route),
            "rate": r.get("rate"), "settings": plan.get("gateway_settings", "default")}


def requests_estimate(pair, rounds=ROUNDS, small=False):
    """Requests of one window: 3 per arm (baseline, control priming and check), then 2 per sample."""
    a = len(pair["arms"])
    n = 3 * a + a * len(pair["ages_s"]) * rounds * 2
    if small:
        n += len(pair["small_arms"]) * len(SMALL_TOKENS) * rounds * 2
    return n


def points_estimate(pair, rounds=ROUNDS, small=False, target=REAL_TOKENS):
    """The window's projected points of the plan's weekly meter, where the plan file gives a rate (Codex: about 0.018
    points a request at 24,000 tokens, 5.2): each request priced by its size against 24,000. None without a rate."""
    ppr = pair["limits"].get("points_per_request")
    if not ppr:
        return None
    a = len(pair["arms"])
    real = (3 * a + a * len(pair["ages_s"]) * rounds * 2) * ppr * target / REAL_TOKENS
    sm = sum(len(pair["small_arms"]) * rounds * 2 * ppr * t / REAL_TOKENS for t in SMALL_TOKENS) if small else 0.0
    return round(real + sm, 2)


def small_allowed(pair, meter=None):
    """Why the small rows may not ride in this window, or None. The chief's decision of 2026-11-29 on the Codex plan:
    the small rows in one window only, Sol's, once (the size effect is shown by AB1 to AB3)."""
    models = pair.get("small_models")
    if models is not None and pair["model"] not in models:
        return (f"no small rows for {pair['model']} on {pair['route']}: only {', '.join(models) or 'none'} "
                "(the chief's decision of 2026-11-29)")
    if pair.get("small_once") and meter is not None and meter.small_done(pair["model"]):
        return f"the small rows of {pair['model']} on {pair['route']} were measured once already"
    return None


# --- the sizes (3.2) ------------------------------------------------------------------------------------------------

def vendor_floor(baselines):
    """F: the largest baseline among the pair's arms plus a 700-word block, rounded up to the next 1,000."""
    return int(math.ceil((max(baselines.values()) + MIN_BLOCK_TOKENS) / 1000.0) * 1000)


def sizes_of(baselines, has_vendor_client, real=REAL_TOKENS):
    """The sizes of a pair from its arms' baselines: F, real, whether a floor window is owed, the small sizes."""
    if not has_vendor_client:
        return {"vendor_floor": None, "real": real, "floor": "the small row (no vendor client)",
                "floor_window": False, "small": list(SMALL_TOKENS)}
    F = vendor_floor(baselines)
    apart = F <= FLOOR_SHARE * real
    return {"vendor_floor": F, "real": max(real, F), "floor": F if apart else "real stands for it",
            "floor_window": apart, "small": list(SMALL_TOKENS)}


def off_by(tokens, target):
    return abs(tokens - target) / float(target)


def words_for(target, baseline, tpw):
    return max(1, int(round((target - baseline) / tpw)))


# --- the settings copier (3.5, decision 5) --------------------------------------------------------------------------

# (section, child): a child name ending in "*" takes every child that starts with it
COPIED = (("requests", "payload"), ("upstream", "codex"), ("upstream", "claude"), ("client", "codex"),
          ("client", "claude"), ("multimedia", "disable-image-generation"), ("routing", "session-affinity*"))
CREDENTIAL_KEY = re.compile(r"^\s*-?\s*[\"']?(api[-_]?keys?|secret(?:[-_]key)?|password|authorization|access[-_]token|"
                            r"refresh[-_]token|client[-_]secret|bearer)[\"']?\s*:", re.I)


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _key(line):
    m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*:(?:\s|$)", line)
    return m.group(1) if m else None


def _no_comment(line):
    """A YAML line without its trailing comment (a `#` after a space, outside quotes)."""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q and (q == "'" or line[i - 1] != "\\"):
                q = None
        elif ch in "'\"":
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def copy_request_settings(text, wanted=COPIED):
    """The request-shaping settings of a Provimux configuration, and nothing else: the seven keys of
    docs/cache-parity.md 3.5, each with its own block. Lines of any other section are skipped without being parsed or
    kept (api-keys, access, oauth, management, server, a proxy address). Comments are dropped. A copied block that
    names a credential key, or uses a YAML anchor or alias, is refused. Returns (yaml text, the names copied, sha12 of
    the text); prints nothing."""
    lines = text.splitlines()
    sections = {s for s, _ in wanted}
    out, names, i = {}, [], 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#") or _indent(line) > 0:
            i += 1
            continue
        sect = _key(line)
        i += 1
        if sect not in sections:
            continue  # not ours: its lines are skipped below without being read for anything but their indent
        children = [c for s, c in wanted if s == sect]
        child_indent = None
        while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#") or _indent(lines[i]) > 0):
            ln = lines[i]
            if not ln.strip() or ln.lstrip().startswith("#"):
                i += 1
                continue
            if child_indent is None:
                child_indent = _indent(ln)
            if _indent(ln) != child_indent:
                i += 1
                continue
            name = _key(ln)
            take = name and any(name == c or (c.endswith("*") and name.startswith(c[:-1])) for c in children)
            block = [ln]
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#")
                                      or _indent(lines[i]) > child_indent):
                if lines[i].strip() and not lines[i].lstrip().startswith("#"):
                    block.append(lines[i])
                i += 1
            if take:
                block = [_no_comment(b) for b in block]
                for b in block:
                    if CREDENTIAL_KEY.match(b) or re.search(r"(^|\s)[&*][A-Za-z0-9_]", b.split("#")[0]):
                        raise SystemExit(f"settings: {sect}.{name} holds a credential key or a YAML anchor: not copied")
                out.setdefault(sect, []).extend(" " * 2 + b[child_indent:] if child_indent != 2 else b for b in block)
                names.append(f"{sect}.{name}")
    text_out = "".join(f"{s}:\n" + "\n".join(v) + "\n" for s, v in out.items())
    return text_out, names, h12(text_out)


# --- the scratch gateway (3.5) --------------------------------------------------------------------------------------

def sandbox_profile(scratch):
    home = os.path.realpath(os.path.expanduser("~"))
    return ('(version 1)(allow default)(deny file-write* (subpath "%s"))'
            '(allow file-write* (subpath "%s"))' % (home, os.path.realpath(scratch)))


class Gateway:
    """A Provimux of the window's own: 127.0.0.1, a port of PORT_RANGE, its folder under the scratch folder, request
    log on, one credential, a client key made for it. `settings`: the copied request settings (yaml text) or None for
    Provimux's defaults. `credential(folder)` writes the one credential file and returns its path."""

    def __init__(self, scratch, port, settings=None, credential=None, popen=None, binary="provimux", wait_s=60,
                 ready=None):
        self.scratch = os.path.abspath(scratch)
        self.port = check_port(port)
        self.dir = os.path.join(self.scratch, "pmx")
        self.settings, self.credential = settings, credential
        self.popen, self.binary, self.wait_s = popen or subprocess.Popen, binary, wait_s
        self.key = None
        self.proc = None
        self.ready = ready or self._answers

    def _answers(self):
        import urllib.request
        try:
            req = urllib.request.Request(self.base_url + "/v1/models", headers={"Authorization": "Bearer " + self.key})
            urllib.request.urlopen(req, timeout=5).read()
            return True
        except Exception:  # noqa: BLE001
            return False

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}"

    def config_text(self):
        parts = ["config-version: 8", "models:", "  live-lists: false", "  published-lists: false", "server:",
                 '  host: "127.0.0.1"', f"  port: {self.port}", "  kv-store:",
                 f'    path: "{os.path.join(self.dir, "kv")}"', "access:", "  api-keys:", f'    - "{self.key}"',
                 "oauth:", f'  auth-dir: "{os.path.join(self.dir, "auths")}"', "observability:", "  logs:",
                 "    request-log: true", "    logging-to-file: true",
                 "management:", "  disable-control-panel: true", ""]
        return "\n".join(parts) + (self.settings or "")

    def up(self):
        check_port(self.port)
        if os.path.exists(os.path.join(self.dir, "pid")):
            raise SystemExit("gateway: a pid file exists: `gateway-down` first")
        for d in ("", "auths", "writable", "home", "tmp"):
            os.makedirs(os.path.join(self.dir, d), mode=0o700, exist_ok=True)
        self.key = "gt-" + secrets.token_hex(16)
        _private_write(os.path.join(self.dir, "client.key"), self.key)
        conf = os.path.join(self.dir, "config.yaml")
        _private_write(conf, self.config_text())
        if self.credential:
            self.credential(os.path.join(self.dir, "auths"))
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.dir, "home"), TMPDIR=os.path.join(self.dir, "tmp"),
                   WRITABLE_PATH=os.path.join(self.dir, "writable"))
        argv = [self.binary, "-config", conf, "-local-model"]
        if sys.platform == "darwin":
            argv = ["sandbox-exec", "-p", sandbox_profile(self.scratch)] + argv
        log = open(os.path.join(self.dir, "console.log"), "ab")
        self.proc = self.popen(argv, cwd=self.dir, env=env, stdout=log, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, start_new_session=True)
        _private_write(os.path.join(self.dir, "pid"), str(self.proc.pid))
        for _ in range(self.wait_s):
            if self.proc.poll() is not None:
                raise SystemExit(f"gateway: exited with {self.proc.returncode} (<scratch>/pmx/console.log)")
            if self.ready():
                return self
            time.sleep(1)
        raise SystemExit(f"gateway: no answer in {self.wait_s} s")

    def down(self, keep_logs=True):
        return gateway_down(self.scratch, keep_logs=keep_logs)


def _private_write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def gateway_down(scratch, keep_logs=True, release_lock=False):
    """The process (its group, by the pid file), then the credential and the client key; the log folder too unless
    keep_logs (a window writes its upstream rows from it first, harness/parity_upstream.py). With release_lock (the
    `gateway-down` command, after a crash): the window's own login lock too, when the process that took it is gone."""
    pmx = os.path.join(os.path.abspath(scratch), "pmx")
    pidf = os.path.join(pmx, "pid")
    if os.path.exists(pidf):
        with open(pidf) as f:
            pid = int(f.read().strip())
        try:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(60):
                try:
                    if os.waitpid(pid, os.WNOHANG)[0] == pid:   # our own child: reaped, gone
                        raise ProcessLookupError
                except ChildProcessError:
                    pass
                os.kill(pid, 0)
                if _zombie(pid):                                 # ended, not yet reaped by its parent: gone
                    raise ProcessLookupError
                time.sleep(0.5)
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        os.remove(pidf)
    for d in (os.path.join(pmx, "auths"),):
        if os.path.isdir(d):
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
    for f in (os.path.join(pmx, "client.key"), os.path.join(pmx, "config.yaml")):
        if os.path.exists(f):
            os.remove(f)
    if not keep_logs:
        for d in ("writable", "logs"):
            shutil.rmtree(os.path.join(pmx, d), ignore_errors=True)
    said = "gateway: down; credential, client key and configuration removed"
    lock_said = release_window_lock(scratch) if release_lock else None
    return said + (f"; {lock_said}" if lock_said else "")


def _zombie(pid):
    p = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return p.stdout.strip().startswith("Z")


WINDOW_FILE = "window.json"


def record_window_lock(scratch, lock):
    """The window's scratch folder (<G>/parity/<window>) names the login lock it took, relative to <G>, and its launch
    id, for `gateway-down`."""
    g = os.path.dirname(os.path.dirname(os.path.abspath(scratch)))
    _private_write(os.path.join(scratch, WINDOW_FILE),
                   json.dumps({"lock": os.path.relpath(lock.path, g), "launch_id": lock.id}))


def release_window_lock(scratch, alive=None):
    """The login lock the window took, removed when it is still the window's own (same launch id, a parity lock) and
    the process that took it is gone. Returns what was done, or None when the window took no lock."""
    try:
        w = json.load(open(os.path.join(os.path.abspath(scratch), WINDOW_FILE)))
    except (OSError, ValueError):
        return None
    rel = w.get("lock")
    path = rel and os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(scratch))), rel)
    if rel and (os.path.isabs(rel) or ".." in rel.split(os.sep)):
        return "the login lock's name is not under <client-home>: left in place"
    if not path or not os.path.lexists(path):
        return "the login lock is gone already"
    try:
        lock = json.load(open(path))
    except (OSError, ValueError):
        return "the login lock cannot be read: left in place"
    if not lock.get("parity") or lock.get("launch_id") != w.get("launch_id"):
        return "the login lock is not this window's: left in place"
    if (alive or _launcher_alive)(lock):
        return "the process that took the login lock is alive: left in place"
    os.remove(path)
    return "the window's login lock removed (the process that took it is gone)"


def _launcher_alive(lock):
    import night as N
    return N.launcher_alive(lock)


def launcher_identity():
    """This process, as night.py records a launcher (pid, start time, command line): what `gateway-down` checks."""
    import night as N
    pid = os.getpid()
    return {"launcher_pid": pid, "launcher_started": N.process_started(pid), "launcher_command": N.process_command(pid)}


# --- the guards: the Team vs Solo lock, the night, the calendar -----------------------------------------------------

def workspace():
    """The folder that holds groundtruth's checkouts and team-vs-solo (a worktree sits one level deeper)."""
    d = ROOT
    for _ in range(4):
        d = os.path.dirname(d)
        if os.path.isdir(os.path.join(d, "team-vs-solo")):
            return d
    return None


def tvs_lock_path():
    w = workspace()
    return os.path.join(w, "team-vs-solo", "runs", "real-run.lock") if w else None


def in_weekly_night(t):
    """Whether moment t (epoch seconds) is inside the weekly night: Monday 23:00 to Tuesday 11:30, Bucharest."""
    d = local(t)
    minutes = d.weekday() * 1440 + d.hour * 60 + d.minute
    lo = NIGHT_START[0] * 1440 + NIGHT_START[1] * 60 + NIGHT_START[2]
    hi = NIGHT_END[0] * 1440 + NIGHT_END[1] * 60 + NIGHT_END[2]
    return lo <= minutes < hi


def crosses_weekly_night(t0, t1, step=300):
    t = t0
    while t <= t1:
        if in_weekly_night(t):
            return True
        t += step
    return in_weekly_night(t1)


def night_key(t):
    """The night a moment belongs to, as weekly.py names it (a Monday from noon, the Tuesday before noon), else the
    local date: where the window's login lock goes."""
    d = local(t)
    if d.weekday() == 0 and d.hour >= 12:
        return d.date().isoformat()
    if d.weekday() == 1 and d.hour < 12:
        return (d.date() - dt.timedelta(days=1)).isoformat()
    return d.date().isoformat()


class NightLock:
    """The login's night.py lock (<G>/night-<date>/launch/<client>.json), created exclusively for the window and
    removed at its end; refused while a night holds it, or holds the weekly night's own lock for the date, or any
    night's lock of this login names a launcher or a run that is alive."""

    def __init__(self, g, client, t, alive=None):
        self.g, self.client = g, client
        self.date = night_key(t)
        self.path = os.path.join(g, f"night-{self.date}", "launch", client + ".json")
        self.alive = alive or _night_alive
        self.id = None

    def held_by_a_night(self):
        if os.path.lexists(os.path.join(self.g, f"night-{self.date}", "weekly.json")):
            return f"the weekly night of {self.date} holds its lock"
        if os.path.lexists(self.path):
            return f"a night holds the {self.client} lock of {self.date}"
        try:
            names = sorted(os.listdir(self.g))
        except OSError:
            names = []
        for n in names:
            p = os.path.join(self.g, n, "launch", self.client + ".json")
            if n.startswith("night-") and os.path.exists(p):
                try:
                    lock = json.load(open(p))
                except (OSError, ValueError):
                    lock = {}
                if not lock.get("parity") and self.alive(lock):
                    return f"a {self.client} run of {n} is alive"
        return None

    def take(self, launcher=None):
        why = self.held_by_a_night()
        if why:
            raise SystemExit(f"--go: {why}: refused")
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        self.id = f"parity-{uuid.uuid4().hex[:12]}"
        lock = {"client": self.client, "date": self.date, "launch_id": self.id, "parity": True,
                "launcher_pid": os.getpid(), "started": now_iso(), "runs": {}, **(launcher or {})}
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            raise SystemExit(f"--go: the {self.client} lock of {self.date} is taken: refused") from None
        with os.fdopen(fd, "w") as f:
            json.dump(lock, f)
        return self

    def still_ours(self):
        try:
            return json.load(open(self.path)).get("launch_id") == self.id
        except (OSError, ValueError):
            return False

    def release(self):
        if self.id and self.still_ours():
            os.remove(self.path)


def _night_alive(lock):
    try:
        import night as N
    except Exception:  # noqa: BLE001
        return bool(lock)
    return bool(N.launcher_alive(lock) or N.runs_alive(lock))


# --- the meter (decision 2, 5.2) ------------------------------------------------------------------------------------

class Meter:
    """The plan's meter, read from the answers (`header`: the Codex plan's weekly meter, x-codex-primary-used-percent).
    Limits (OWNER_LIMITS, tightened by the plan): `week_points`, the points of the weekly meter parity may use in a
    week (the ledger <G>/parity/meter.jsonl adds up the windows of the week); `start_below`, no priming at or above
    this reading; `windows`, how many windows the route may have at all (Devin: one, then decide); `night_hours`, the
    local hours a window must lie in (Claude). A route with a week's share and no meter header it can read primes
    nothing (the Claude plan's header is open until its smoke run)."""

    def __init__(self, route, limits, ledger, window_id, header=None, prior_points=None, at_tokens=REAL_TOKENS,
                 model=None):
        self.route, self.limits, self.ledger, self.window = route, limits, ledger, window_id
        self.model = model
        self.header = header
        self.prior, self.at_tokens = prior_points, at_tokens
        self.first = self.last = None
        self.requests = 0

    def rows(self):
        out = []
        if self.ledger and os.path.exists(self.ledger):
            for line in open(self.ledger):
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        return [r for r in out if r.get("route") == self.route]

    @staticmethod
    def week(t):
        y, w, _ = local(t).isocalendar()
        return f"{y}-W{w:02d}"

    def spent_this_week(self, t):
        wk = self.week(t)
        return sum(max(0.0, (r.get("last") or 0) - (r.get("first") or 0)) for r in self.rows()
                   if r.get("week") == wk and r.get("window") != self.window)

    def before_start(self, t0, t1):
        """Refusals before a window starts (nothing sent): the route's window count, its night hours."""
        lim = self.limits
        if "windows" in lim:
            primed = {r["window"] for r in self.rows() if r.get("primed")}
            if len(primed) >= lim["windows"]:
                return f"{self.route}: {len(primed)} window(s) already, the owner's limit is {lim['windows']}: he decides"
        if "night_hours" in lim:
            lo, hi = lim["night_hours"]
            a, b = local(t0), local(t1)
            if not (lo <= a.hour < hi and (b - a) < dt.timedelta(hours=hi - lo) and lo <= b.hour < hi
                    and b.date() == a.date()):
                return f"{self.route}: a window lies between {lo:02d}:00 and {hi:02d}:00 (this one would not)"
        if "start_below" in lim:
            last = [r for r in self.rows() if r.get("last") is not None]
            if last and last[-1]["last"] >= lim["start_below"]:
                return f"{self.route}: the meter read {last[-1]['last']}% at the last window: none above {lim['start_below']}%"
        return None

    def see(self, headers, t):
        """One answer's headers: the reading, and a stop when it passes a limit."""
        self.requests += 1
        v = None
        for k, x in (headers or {}).items():
            if self.header and k.lower() == self.header.lower():
                try:
                    v = float(x)
                except (TypeError, ValueError):
                    v = None
        if v is None:
            return None
        if self.first is None:
            self.first = v
        self.last = v
        lim = self.limits
        if "start_below" in lim and v >= lim["start_below"]:
            return f"meter at {v:g}%: the owner's ceiling is {lim['start_below']:g}%"
        if "week_points" in lim and self.spent_this_week(t) + (v - self.first) >= lim["week_points"]:
            return f"meter: the week's share of {lim['week_points']:g} points is used"
        return None

    def project(self, remaining, tokens, t):
        """Before priming: the window's projected cost against the week's share. Returns a reason to stop or None."""
        lim = self.limits
        if "week_points" not in lim:
            return None
        if self.first is None:
            return f"{self.route}: no meter could be read, so the owner's weekly share cannot be kept: nothing primed"
        rate = (self.prior or 0.0) * tokens / float(self.at_tokens)
        if self.requests and self.last > self.first:
            rate = max(rate, (self.last - self.first) / self.requests)
        projected = self.spent_this_week(t) + (self.last - self.first) + remaining * rate
        self.projection = round(projected, 2)
        if projected > lim["week_points"]:
            return (f"meter: the window would bring the week to about {projected:.1f} points, past the owner's "
                    f"{lim['week_points']:g}: nothing primed")
        return None

    def small_done(self, model):
        """Whether a window of this route and model already primed its small rows (the Codex plan: once, Sol)."""
        return any(r.get("small") and r.get("primed") and r.get("model") == model for r in self.rows())

    def close(self, t, primed, small=False):
        if not self.ledger:
            return
        os.makedirs(os.path.dirname(self.ledger), mode=0o700, exist_ok=True)
        with open(self.ledger, "a") as f:
            f.write(json.dumps({"route": self.route, "model": self.model, "window": self.window, "week": self.week(t),
                                "first": self.first, "last": self.last, "requests": self.requests, "primed": primed,
                                "small": bool(small), "at": now_iso(t)}) + "\n")


# --- the clock and the rate ------------------------------------------------------------------------------------------

class Clock:
    def time(self):
        return time.time()

    def sleep(self, s):
        if s > 0:
            time.sleep(s)


class Rate:
    """At most n requests in any `per` seconds, for each (n, per) (Devin: 36 in 60 s, 270 in 15 minutes)."""

    def __init__(self, rules, clock):
        self.rules, self.clock, self.sent = [tuple(r) for r in (rules or [])], clock, []

    def wait(self):
        while self.rules:
            now = self.clock.time()
            need = 0.0
            for n, per in self.rules:
                recent = [t for t in self.sent if t > now - per]
                if len(recent) >= n:
                    need = max(need, recent[-n] + per - now)
            if need <= 0:
                break
            self.clock.sleep(need + 0.01)
        self.sent.append(self.clock.time())


# --- the arms -------------------------------------------------------------------------------------------------------

class Driver:
    """One arm. Each call is one invocation of the arm's client and returns a dict: ok, calls (model requests),
    usage {input, cache_read}, model_ok, account (a label or hash), transport_ok, limit_headers, limit_sign,
    error_kind; prime() also a `handle` the check resumes."""
    arm = None
    client = None

    def baseline(self, sid):
        raise NotImplementedError

    def prime(self, sid, words):
        raise NotImplementedError

    def check(self, sid, primed):
        raise NotImplementedError

    def close(self):
        pass

    def shown(self):
        return {"arm": self.arm, "client": self.client}


class OwnDriver(Driver):
    """The vendor's own client: harness/clients.py's driver in its state folder under <client-home>, a new session per
    sample, resumed once for the check, confined by sandbox-exec. Codex CLI's resume reports the thread's running total:
    the check's own usage is the difference."""
    arm = "own"

    def __init__(self, harness, model, effort, g, env_extra=None):
        import clients as C
        import probe as P
        self.C, self.P = C, P
        self.client = {"codex": "codex-cli", "claude": "claude-code", "devin": "devin-cli"}[harness]
        self.harness, self.model = harness, model
        self.c = C.CLIENTS[harness](model, effort)
        self.home = C.state_folder(self.c, g, ROOT)
        self.env = self.c.environment(self.home)
        self.env.update(env_extra or {})
        self.tmp = tempfile.mkdtemp(prefix="groundtruth-parity-")
        writable = [self.home, self.env.get("HOME"), self.env.get("TMPDIR"), self.tmp]
        self.sess = C.Session(self.c, env=self.env, io=os.path.join(self.tmp, "io"), work=os.path.join(self.tmp, "work"),
                              home=self.home, writable=writable)
        self.cumulative = harness == "codex"

    def _call(self, text, resume=None):
        try:
            if resume:
                u = self.sess.resume(resume, text)
                handle = resume
            else:
                handle, u = self.sess.start(text)
        except self.C.Refused as e:
            return {"ok": False, "error_kind": e.kind, "limit_sign": True}
        except self.C.ClientError as e:
            return {"ok": False, "error_kind": getattr(e, "kind", None) or "error"}
        r = u.record()
        ok_model = bool(u.model) and not u.model_issue and self.C.same_model(u.model, self.model, exact=True)
        return {"ok": True, "handle": handle, "calls": r.get("calls"),
                "usage": {"input": r.get("total") or 0, "cache_read": r.get("cached") or 0},
                "model_ok": ok_model, "account": "own-login", "transport_ok": True, "limit_headers": {}}

    def baseline(self, sid):
        return self._call(self.P.baseline_prompt(sid))

    def prime(self, sid, words):
        return self._call(self.P.prime_prompt(sid, words))

    def check(self, sid, primed):
        r = self._call(CHECK, resume=primed.get("handle"))
        if r.get("ok") and self.cumulative and primed.get("usage"):
            pu = primed["usage"]
            r["usage"] = {"input": r["usage"]["input"] - pu["input"], "cache_read": r["usage"]["cache_read"] - pu["cache_read"]}
        return r

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def norm_usage(u):
    """An answer's usage as {input, cache_read, cache_write}: OpenAI's Responses or Anthropic's Messages shape."""
    if not isinstance(u, dict):
        return None
    if "input_tokens_details" in u or "cached_tokens" in str(u.get("input_tokens_details", "")):
        det = u.get("input_tokens_details") or {}
        return {"input": u.get("input_tokens") or 0, "cache_read": det.get("cached_tokens") or 0, "cache_write": 0}
    if "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
        read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        return {"input": (u.get("input_tokens") or 0) + read + write, "cache_read": read, "cache_write": write}
    if "input" in u:  # pi-ai's own usage shape
        return {"input": (u.get("input") or 0) + (u.get("cacheRead") or 0) + (u.get("cacheWrite") or 0),
                "cache_read": u.get("cacheRead") or 0, "cache_write": u.get("cacheWrite") or 0}
    return None


class PiDriver(Driver):
    """Pi, `pi -p`, warming off, SSE, its own agent folder, home and temporary folder under the scratch folder,
    confined by sandbox-exec, the recorder extension (harness/codex_cache_ab_recorder.ts). `pi`: Pi's own provider for
    the route; `gw`: pi-provimux to the scratch gateway. As harness/codex_cache_ab.py's arms b and d."""

    PROVIDER = {"codex-subscription": "openai-codex", "claude-subscription": "anthropic", "anthropic-api": "anthropic",
                "openai-api": "openai", "openrouter": "openrouter"}

    def __init__(self, arm, route, model, effort, scratch, credential_env, gateway=None, extension=None, env_extra=None):
        self.arm, self.route, self.model, self.effort = arm, route, model, effort
        self.client = "pi" if arm == "pi" else "pi+cliproxyapi"
        self.s = scratch
        self.cred = credential_env   # {VAR: value}: the access token or key, in the child's environment only
        self.gateway = gateway
        self.extension = extension
        self.env_extra = dict(env_extra or {})
        self.n = 0
        self.agent = os.path.join(scratch, f"agent-{arm}")
        for d in ("home", "tmp", "sessions", "work", "records"):
            os.makedirs(os.path.join(scratch, d), mode=0o700, exist_ok=True)
        os.makedirs(self.agent, mode=0o700, exist_ok=True)
        with open(os.path.join(self.agent, "settings.json"), "w") as f:
            json.dump({"cacheWarming": "off", "transport": "sse", "defaultThinkingLevel": effort,
                       "quietStartup": True}, f)
        if arm == "pi":
            var = next(iter(credential_env))
            with open(os.path.join(self.agent, "models.json"), "w") as f:
                json.dump({"providers": {self.PROVIDER[route]: {"apiKey": "$" + var}}}, f)

    def _run(self, sid, role, text):
        import clients as C
        from agent_gateway import LIMIT_WORDS, answered_by_model
        self.n += 1
        recf = os.path.join(self.s, "records", f"{sid}-{self.n:03d}-{role}.jsonl")
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.s, "home"), TMPDIR=os.path.join(self.s, "tmp"), PI_CODING_AGENT_DIR=self.agent,
                   PI_SKIP_VERSION_CHECK="1", PI_OFFLINE="1", GT_RECORD=recf, **self.env_extra)
        exts = []
        if self.arm == "gw":
            env.update(PROVIMUX_BASE_URL=self.gateway.base_url, PROVIMUX_API_KEY=self.gateway.key, PROVIMUX_FAST="false")
            exts += ["-e", self.extension]
            model = f"provimux/{self.model}"
        else:
            env.update(self.cred)
            model = f"{self.PROVIDER[self.route]}/{self.model}"
        exts += ["-e", os.path.join(HERE, "parity_recorder.ts")]
        argv = ["pi", "-p", "--no-extensions", *exts, "--no-skills", "--no-prompt-templates", "--no-context-files",
                "--session-dir", os.path.join(self.s, "sessions"), "--session-id", sid, "--model", model,
                "--thinking", self.effort, text]
        if sys.platform == "darwin":
            argv = ["sandbox-exec", "-p", sandbox_profile(self.s)] + argv
        try:
            p = subprocess.run(argv, env=env, cwd=os.path.join(self.s, "work"), capture_output=True, text=True,
                               timeout=600, stdin=subprocess.DEVNULL)
            code, err = p.returncode, p.stderr
        except subprocess.TimeoutExpired:
            code, err = "timeout", ""
        recs = []
        if os.path.exists(recf):
            for line in open(recf):
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
        reqs = [r for r in recs if r.get("ev") == "request"]
        resps = [r for r in recs if r.get("ev") == "response"]
        answers = [r for r in recs if r.get("ev") == "answer"]
        last = answers[-1] if answers else {}
        usage = norm_usage(last.get("usage"))
        lim = {}
        for r in resps:
            lim.update({k: v for k, v in (r.get("limit_headers") or {}).items()
                        if "turn-state" not in k and len(str(v)) <= 40})
        acc = {r.get("account") for r in resps} | {r.get("provimux_account") for r in answers}
        acc.discard(None)
        out = {"ok": code == 0 and usage is not None, "calls": len(reqs), "usage": usage, "handle": sid,
               "model_ok": bool(last.get("model")) and answered_by_model(last.get("model"), self.model),
               "transport_ok": bool(resps), "limit_headers": lim,
               "account": ("gw:" + ",".join(h12(a) for a in sorted(acc))) if self.arm == "gw" and acc
               else ("login" if answers else None),
               "auth_kinds": sorted({r.get("auth_kind") for r in resps if r.get("auth_kind")})}
        stderr = C.Redactor(env, [self.s, os.path.expanduser("~")])(err or "")
        out["limit_sign"] = (any(r.get("status") == 429 for r in resps)
                             or (code != 0 and bool(LIMIT_WORDS.search(stderr))))
        if self.arm == "gw" and "apikey" in out["auth_kinds"] and self.route in LOGIN_CLIENT:
            out["stop"] = "an API key answered through the scratch gateway on a login's arm"
        return out

    def baseline(self, sid):
        import probe as P
        return self._run(sid, "baseline", P.baseline_prompt(sid))

    def prime(self, sid, words):
        import probe as P
        return self._run(sid, "prime", P.prime_prompt(sid, words))

    def check(self, sid, primed):
        # `pi -p` with the same --session-id continues the session file: the check is the second turn
        return self._run(sid, "check", CHECK)


# --- the window -----------------------------------------------------------------------------------------------------

class Window:
    """One window of one pair: baselines, sizes, controls, rounds, every sample accounted for. Everything it sends goes
    through a driver, after the guards (`guards`: callables returning a reason to stop, or None) and the rate."""

    def __init__(self, pair, drivers, write, clock=None, guards=(), meter=None, rounds=ROUNDS, small=False,
                 round_gap=ROUND_GAP_S, control_age=CONTROL_AGE_S, tag=None, say=print, extend=True):
        self.p, self.d, self.write = pair, drivers, write
        self.clock = clock or Clock()
        self.guards, self.meter = list(guards), meter
        self.rounds, self.small, self.gap, self.control_age = rounds, small, round_gap, control_age
        self.planned = rounds       # grows to the next stage when a comparison is short of counted rounds
        self.extend = extend
        self.tag = tag or uuid.uuid4().hex[:8]
        self.say = say
        self.arms = [a for a in pair["arms"] if a in drivers]
        self.rate = Rate(pair.get("rate"), self.clock)
        self.baseline, self.tpw, self.observable = {}, {}, {}
        self.samples = {}           # sample id -> its record (the outcome filled in at the end at the latest)
        self.requests_by_arm = {}   # model requests each arm's driver reported, keep-warm included
        self.sent = {}              # every session id a request was sent for -> {"arm", "role_hint"} (the upstream record)
        self.sizes = None
        self.primed_any = False
        self.stopped = None

    # every request passes here
    def guard(self):
        for g in self.guards:
            why = g()
            if why:
                raise Stop(why)

    def call(self, arm, role, sid, fn):
        self.guard()
        self.rate.wait()
        t0 = self.clock.time()
        self.sent.setdefault(sid, {"arm": arm, "role_hint": "baseline" if role == "baseline" else
                                   "control" if re.search(r"-c\d+$", sid) else None})
        r = fn()
        r["t0"] = t0
        self.requests_by_arm[arm] = self.requests_by_arm.get(arm, 0) + (r.get("calls") or 0) + len(r.get("keep_warm") or [])
        # a long session's requests between its priming and its check (Pi's warmer, pi-cache-keeper's keep-warm):
        # each its own row, before the check's; they count against the meter, never as the check
        for k in r.get("keep_warm") or []:
            self.write({"kind": "request", "arm": arm, "client": self.d[arm].client, "role": "keep-warm", "sample": sid,
                        **{x: v for x, v in k.items()}})
            if self.meter:
                why = self.meter.see(k.get("limit_headers"), self.clock.time())
                if why:
                    raise Stop(why)
        self.write({"kind": "request", "arm": arm, "client": self.d[arm].client, "role": role, "sample": sid,
                    "t": now_iso(t0), **{k: v for k, v in r.items() if k not in ("handle", "t0", "keep_warm")}})
        if self.meter:
            why = self.meter.see(r.get("limit_headers"), self.clock.time())
            if why:
                raise Stop(why)
        if r.get("stop"):
            raise Stop(r["stop"])
        if r.get("limit_sign"):
            raise Stop(f"{arm}: a limit, quota or wait sign in an answer")
        return r

    def sid(self, *parts):
        return "gt-" + "-".join([self.tag, *[str(p) for p in parts]])

    # 1. baselines and sizes
    def baselines(self):
        for arm in self.arms:
            sid = self.sid(arm, "base")
            r = self.call(arm, "baseline", sid, lambda: self.d[arm].baseline(sid))
            b = (r.get("usage") or {}).get("input") if r.get("ok") else None
            if not b:
                raise Stop(f"{arm}: no baseline")
            self.baseline[arm] = b
        own = [a for a in self.arms if a == "own"]
        self.sizes = sizes_of({a: self.baseline[a] for a in self.arms}, bool(own))
        if self.p["size"] == "floor":
            if not self.sizes["floor_window"]:
                raise Stop(f"no floor window: F is {self.sizes['vendor_floor']}, more than three quarters of real "
                           "(real stands for it)")
            self.sizes["target"] = self.sizes["vendor_floor"]
        else:
            self.sizes["target"] = self.sizes["real"]
        self.write({"kind": "sizes", "baselines": dict(self.baseline), **self.sizes})

    # 2. controls, which size each arm
    def size_arm(self, arm):
        target = self.sizes["target"]
        b = self.baseline[arm]
        tpw = TOKENS_PER_WORD
        checked, primes, cold = 0, 0, 0
        while True:
            primes += 1
            if primes > 3:
                raise Stop(f"{arm}: no control could be primed")
            words = words_for(target, b, tpw)
            sid = self.sid(arm, "c", primes)
            pr = self.call(arm, "prime", sid, lambda: self.d[arm].prime(sid, words))
            if not pr.get("ok") or not pr.get("usage"):
                continue
            got = pr["usage"]["input"]
            tpw = max((got - b) / float(words), 0.01)
            self.tpw[arm] = tpw
            off = off_by(got, target)
            self.write({"kind": "sizing", "arm": arm, "control": primes, "words": words, "priming_tokens": got,
                        "target": target, "off": round(off, 4), "tokens_per_word": round(tpw, 4)})
            if off > SIZE_TOLERANCE:
                if hasattr(self.d[arm], "abandon"):   # a long session's priming that is never checked: ended now
                    self.d[arm].abandon(sid)
                if primes >= 2:
                    raise Stop(f"{arm}: its priming is {got} tokens, {off * 100:.1f}% off the target {target} after "
                               "the corrected length: stopped before any sample is primed")
                continue
            self.clock.sleep(max(0, pr["t0"] + self.control_age - self.clock.time()))
            tc = self.clock.time()
            cr = self.call(arm, "control", sid, lambda: self.d[arm].check(sid, pr))
            warm = self.warm(arm, pr, cr)
            checked += 1
            self.write({"kind": "control", "arm": arm, "control": checked, "warm": warm, "age_s": round(tc - pr["t0"], 1)})
            if warm:
                self.observable[arm] = True
                return
            cold += 1
            if checked >= 2:
                self.observable[arm] = False
                return

    def warm(self, arm, pr, cr):
        """Warm: the cache read covers the arm's baseline and at least half of the block (probe.py, codex_cache_ab.py)."""
        if not (pr.get("usage") and cr.get("usage")):
            return None
        b = self.baseline[arm]
        blk = max(pr["usage"]["input"] - b, 1)
        return cr["usage"]["cache_read"] >= b + blk / 2.0

    # 3. the rounds
    def plan_rounds(self, start=0, count=None):
        ages = sorted(self.p["ages_s"], reverse=True)   # the longer age first: its wait covers the others' priming
        arms = [a for a in self.arms if self.observable.get(a)]
        out = []
        for r in range(start, start + (self.rounds if count is None else count)):
            k = r % len(arms)
            order = arms[k:] + arms[:k]
            items = [(a, self.p["size"], self.sizes["target"], age) for age in ages for a in order]
            if self.small and self.p["size"] == "real":
                items += [(a, f"small-{t}", t, ages[0]) for t in self.sizes["small"] for a in order
                          if a in self.p["small_arms"]]
            out.append(items)
        return out

    def new_sample(self, rnd, arm, size, target, age):
        sid = self.sid(arm, size, f"{age}s", f"r{rnd}")
        rec = {"kind": "sample", "sample": sid, "arm": arm, "round": rnd, "size": size, "target_tokens": target,
               "age_s": age, "outcome": None}
        self.samples[sid] = rec
        return rec

    def judge(self, rec, pr, cr, t_check):
        why = []
        for name, x in (("prime", pr), ("check", cr)):
            if x.get("calls") != 1:
                why.append(f"{name}: {x.get('calls')} model requests")
            if not x.get("usage"):
                why.append(f"{name}: no answer")
            if not x.get("model_ok"):
                why.append(f"{name}: the answer is not shown to be {self.p['model']}")
            if not x.get("transport_ok", True):
                why.append(f"{name}: not over the arm's transport")
        if pr.get("account") != cr.get("account"):
            why.append("prime and check answered by different accounts")
        age = round(t_check - pr["t0"], 1)
        late = age > rec["age_s"] * 1.1 + 90
        if late:
            why.append("late")
        tokens = (pr.get("usage") or {}).get("input")
        if tokens and off_by(tokens, rec["target_tokens"]) > SIZE_TOLERANCE:
            why.append(f"priming {tokens} tokens, outside 3% of {rec['target_tokens']}")
        rec.update(real_age_s=age, priming_tokens=tokens, warm=self.warm(rec["arm"], pr, cr),
                   check_cache_read=(cr.get("usage") or {}).get("cache_read"))
        if "keep_warm" in cr:   # the long session: what kept it warm between priming and check, apart from the check
            rec["keep_warm"] = {"requests": len(cr["keep_warm"]),
                                "hit": sum(1 for k in cr["keep_warm"] if (k.get("usage") or {}).get("cache_read")),
                                **(cr.get("warmer") or {})}
        rec["outcome"] = "counted" if not why else "not counted"
        rec["not_counted_because"] = why

    def run_rounds(self):
        """The window's rounds; then, when a comparison is short of counted rounds (fewer than 11 of 12: the chief's
        rule of 2026-11-29), the rounds up to the next stage in the same window, when the meter allows them."""
        self.run_plan(self.plan_rounds(), 0)
        short = self.short_comparisons()
        if not short or not self.extend:
            return
        nxt = next((x for x in R.STAGES if x > self.planned), None)
        if nxt is None:
            return
        plan = self.plan_rounds(start=self.planned, count=nxt - self.planned)
        if self.meter:
            why = self.meter.project(sum(len(x) for x in plan) * 2, self.sizes["target"], self.clock.time())
            if why:
                self.write({"kind": "extend", "refused": why, "short": short})
                self.say(f"rounds: {', '.join(short)} short of counted rounds; not extended: {why}")
                return
        self.write({"kind": "extend", "from": self.planned, "to": nxt, "short": short})
        self.say(f"rounds: {', '.join(short)} short of counted rounds: {nxt - self.planned} more rounds")
        first = self.planned
        self.planned = nxt
        self.run_plan(plan, first)

    def short_comparisons(self):
        """The comparisons undecided for want of counted rounds (fewer than parity_rule.min_counted of the planned)."""
        return sorted(k for k, c in self.comparisons().items()
                      if c.get("short_of_counted") and c["result"] == R.UNDECIDED)

    def run_plan(self, plan, first):
        remaining = sum(len(x) for x in plan) * 2
        if self.meter:
            why = self.meter.project(remaining, self.sizes["target"], self.clock.time())
            self.write({"kind": "meter", "reading_first": self.meter.first, "reading_last": self.meter.last,
                        "projected_week_points": getattr(self.meter, "projection", None),
                        "limits": self.meter.limits, "rounds_from": first})
            if why:
                raise Stop(why)
        for i, items in enumerate(plan):
            for arm, size, target, age in items:
                self.new_sample(first + i, arm, size, target, age)
        due = []          # (due time, sample id, prime result)
        start = self.clock.time()
        for i, items in enumerate(plan):
            rnd = first + i
            begin = start + i * self.gap
            while due and due[0][0] <= begin:
                self.check_due(due)
            self.clock.sleep(max(0, begin - self.clock.time()))
            for arm, size, target, age in items:
                while due and due[0][0] <= self.clock.time():
                    self.check_due(due)
                rec = self.samples[self.sid(arm, size, f"{age}s", f"r{rnd}")]
                words = words_for(target, self.baseline[arm], self.tpw[arm])
                rec["words"] = words
                rec["prime_sent"] = True   # from here on, the sample was primed or its priming was tried
                pr = self.call(arm, "prime", rec["sample"], lambda: self.d[arm].prime(rec["sample"], words))
                self.primed_any = True
                if not pr.get("ok"):
                    rec.update(outcome="not counted", not_counted_because=[f"prime failed ({pr.get('error_kind')})"])
                    continue
                rec["primed"] = now_iso(pr["t0"])
                heapq.heappush(due, (pr["t0"] + age, rec["sample"], id(pr), pr))
        while due:
            self.check_due(due)

    def check_due(self, due):
        t, sid, _, pr = heapq.heappop(due)
        self.clock.sleep(max(0, t - self.clock.time()))
        rec = self.samples[sid]
        tc = self.clock.time()
        try:
            cr = self.call(rec["arm"], "check", sid, lambda: self.d[rec["arm"]].check(sid, pr))
        except Stop:
            heapq.heappush(due, (t, sid, id(pr), pr))
            raise
        self.judge(rec, pr, cr, tc)

    # the whole window
    def run(self, smoke=False):
        self.write({"kind": "start", "t": now_iso(self.clock.time()), "tool": "parity", "tag": self.tag,
                    **{k: self.p[k] for k in ("route", "model", "lifetime", "effort", "arms", "reference", "ages_s",
                                              "documented_s", "expected", "size")},
                    "rounds": self.rounds, "small": self.small, "round_gap_s": self.gap, "extend": self.extend,
                    "drivers": {a: self.d[a].shown() for a in self.arms}})
        reason = "done"
        try:
            self.baselines()
            if smoke:
                reason = "smoke: baselines and sizes only"
                return self.end(reason)
            for arm in self.arms:
                self.size_arm(arm)
            ref = self.p["reference"]
            if not self.observable.get(ref):
                raise Stop(f"the reference arm {ref} has no observable cache (both controls cold)")
            if sum(1 for a in self.arms if self.observable.get(a)) < 2:
                raise Stop("fewer than two arms with an observable cache")
            self.run_rounds()
        except Stop as e:
            reason = str(e)
            self.stopped = reason
        return self.end(reason)

    def end(self, reason):
        for rec in self.samples.values():
            if rec["outcome"] is None:
                rec["outcome"] = "not checked" if rec.get("prime_sent") else "not primed"
                rec["not_counted_because"] = [reason]
            self.write(rec)
        counts = {}
        for rec in self.samples.values():
            counts[rec["outcome"]] = counts.get(rec["outcome"], 0) + 1
        comparisons = self.comparisons()
        summary = {"kind": "end", "t": now_iso(self.clock.time()), "reason": reason, "samples": len(self.samples),
                   "rounds_planned": self.planned, "outcomes": counts, "observable": dict(self.observable), "sizes": self.sizes,
                   "comparisons": comparisons}
        self.write(summary)
        self.say(f"end: {reason}; {len(self.samples)} samples: {counts}")
        return summary

    def comparisons(self):
        """Each arm against the reference, per size and age, by harness/parity_rule.py (one window: one day)."""
        day = local(self.clock.time()).date().isoformat()
        out = {}
        by = {}
        for rec in self.samples.values():
            w = rec.get("warm") if rec["outcome"] == "counted" else None
            by.setdefault((rec["size"], rec["age_s"], rec["round"]), {})[rec["arm"]] = w
        for (size, age, rnd), warm in sorted(by.items()):
            # a small size has no vendor client: Pi direct is its reference
            ref = "pi" if size.startswith("small") else self.p["reference"]
            if ref not in warm:
                continue
            for arm in warm:
                if arm == ref:
                    continue
                key = f"{arm}|{size}|{age}"
                out.setdefault(key, []).append({"ref": warm.get(ref), "arm": warm.get(arm), "day": day})
        return {k: {x: v for x, v in R.compare(rs, planned=self.planned).items() if x != "by_day"}
                for k, rs in out.items()}


# --- the command ----------------------------------------------------------------------------------------------------

def client_home():
    g = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
    return os.path.abspath(g) if g else None


def dry_run(pair, args, say=print):
    """What the window would do. Nothing is sent, started, read from a login or a configuration, or written."""
    est = requests_estimate(pair, args.rounds, args.small)
    say(f"parity, dry run: {pair['route']} {pair['model']} lifetime {pair['lifetime'] or 'default'} at the {pair['size']} "
        f"size; nothing is sent")
    say(f"  arms: {', '.join(pair['arms'])} (reference {pair['reference']}); small sizes for "
        f"{', '.join(pair['small_arms']) or 'none'}{'' if args.small else ' (not in this window: --small)'}")
    say(f"  ages: {', '.join(f'{a}s' for a in pair['ages_s'])} (documented lifetimes "
        f"{', '.join(f'{a}s' for a in pair['documented_s']) or 'none'}: each checked exactly, and the next age)")
    say(f"  sizes: real {REAL_TOKENS} tokens or the vendor client's floor F (its largest baseline + {MIN_BLOCK_TOKENS}, "
        f"to 1,000), whichever is larger; a floor window of its own when F <= {int(FLOOR_SHARE * 100)}% of real; "
        f"small {', '.join(map(str, SMALL_TOKENS))}; every priming within {int(SIZE_TOLERANCE * 100)}%")
    say(f"  rounds: {args.rounds}, at least {ROUND_GAP_S} s apart; about {est} requests in the window; a comparison "
        f"with fewer than {R.min_counted(args.rounds)} of {args.rounds} counted rounds adds rounds up to the next stage, "
        "within the meter's limits")
    if args.small:
        why = small_allowed(pair)
        if why:
            say(f"  small rows: refused: {why}")
    pts = points_estimate(pair, args.rounds, args.small and not small_allowed(pair))
    if pts is not None:
        say(f"  meter: about {pts:g} points of the weekly meter projected for this window (at "
            f"{pair['limits']['points_per_request']:g} a request of {REAL_TOKENS} tokens); the owner's limits "
            f"{json.dumps({k: v for k, v in pair['limits'].items() if k in ('week_points', 'start_below')})}")
    say(f"  meter limits: {json.dumps(pair['limits'])}")
    say(f"  scratch gateway: {'yes, on a port from 18500 to 18599 (never 8317 or 8787)' if 'gw' in pair['arms'] else 'none'};"
        f" settings: {'the seven request-shaping keys of the live configuration' if pair['settings'] == 'copy' else 'defaults'}")
    lock = tvs_lock_path()
    say(f"  Team vs Solo lock: {'held now: --go would be refused' if lock and os.path.lexists(lock) else ('free' if lock else 'not found: --go would be refused')}")
    if pair["route"] in NIGHT_ROUTES:
        say("  the weekly night: not across Monday 23:00 to Tuesday 11:30 (Bucharest); the login's night lock is taken")
    blocked = [a for a in pair["arms"] if not_built(pair["route"], a)]
    for a in blocked:
        say(f"  arm {a}: {not_built(pair['route'], a)}")
    return 0


def not_built(route, arm):
    if arm.startswith("session") and route not in LOGIN_CLIENT:
        return "the long session goes through the scratch gateway, whose key configuration comes with P9: refused by --go"
    if arm == "pi" and route == "devin":
        return "Pi has no Devin provider"
    if arm == "gw" and route not in LOGIN_CLIENT:
        return "the scratch gateway's key configuration is not built (with the key routes' windows, P9): refused by --go"
    return None


def credential_env(route, g, login=None):
    """Pi direct's credential, for the child's environment only: the login's access token (harness/handoff.py), or
    the route's key from <G>/keys.env (mode 600). Never printed."""
    if route in LOGIN_CLIENT:
        import handoff as H
        return H.pi_env(login or H.read_login(route, g))
    var = {"openrouter": "OPENROUTER_API_KEY", "openai-api": "OPENAI_API_KEY", "anthropic-api": "ANTHROPIC_API_KEY"}[route]
    path = os.path.join(g, "keys.env")
    if os.stat(path).st_mode & 0o077:
        raise SystemExit("--go: <client-home>/keys.env is readable by others: refused")
    for line in open(path):
        k, _, v = line.strip().partition("=")
        if k == var and v.strip().strip('"'):
            return {"GT_KEY": v.strip().strip('"')}
    raise SystemExit(f"--go: no {var} in <client-home>/keys.env")


def go(pair, args, say=print, clock=None, status_run=None):
    """One window. `clock` and `status_run` (the own client's status command) are the tests' stand-ins."""
    import handoff as H
    g = client_home()
    if not g:
        raise SystemExit("--go: GROUNDTRUTH_CLIENT_HOME is not set")
    for arm in pair["arms"]:
        why = not_built(pair["route"], arm)
        if why:
            raise NotBuilt(f"--go: arm {arm}: {why}")
    lock = args.tvs_lock or tvs_lock_path()
    if not lock:
        raise SystemExit("--go: the Team vs Solo lock's folder cannot be found (--tvs-lock): refused")
    if os.path.lexists(lock):
        raise SystemExit("--go: a Team vs Solo round holds its lock: refused")
    clock = clock or Clock()
    t0 = clock.time()
    t1 = t0 + 300 + args.rounds * ROUND_GAP_S + max(pair["ages_s"]) * 1.1 + 600
    if pair["route"] in NIGHT_ROUTES and crosses_weekly_night(t0, t1):
        raise SystemExit("--go: the window would meet the weekly night (Monday 23:00 to Tuesday 11:30): refused")
    wid = f"{local(t0).strftime('%Y-%m-%dT%H%M')}-{pair['route']}-{pair['model']}"
    scratch = os.path.join(g, "parity", wid)
    meter = Meter(pair["route"], pair["limits"], os.path.join(g, "parity", "meter.jsonl"), wid,
                  header=(pair["limits"].get("header")), prior_points=pair["limits"].get("points_per_request"),
                  model=pair["model"])
    why = meter.before_start(t0, t1) or (small_allowed(pair, meter) if args.small else None)
    if why:
        raise SystemExit(f"--go: {why}: refused")
    night = None
    if pair["route"] in LOGIN_CLIENT:
        night = NightLock(g, LOGIN_CLIENT[pair["route"]], t0).take(launcher_identity())
    gateway = None
    drivers = {}
    w = None
    login = None
    try:
        if pair["route"] in LOGIN_CLIENT and any(a != "own" for a in pair["arms"]):
            # with the login's lock held: the own client's status in its folder (it shows the subscription login, and
            # refreshes where it does), then the access token, which must outlive the window
            H.refresh(pair["route"], g, ROOT, status_run=status_run)
            login = H.read_login(pair["route"], g)
            H.check_fresh(login, time.time() + (t1 - t0))
        os.makedirs(scratch, mode=0o700, exist_ok=False)
        if night:
            record_window_lock(scratch, night)
        settings, settings_rec = None, "default settings"
        if "gw" in pair["arms"]:
            if pair["settings"] == "copy":
                with open(args.live_config) as f:
                    settings, names, digest = copy_request_settings(f.read())
                settings_rec = {"copied": names, "sha12": digest}
            # assigned before it starts: whatever happens in up(), the finally below takes it down
            gateway = Gateway(scratch, args.port or free_port(), settings,
                              credential=lambda folder: H.gateway_credential(login, folder))
            gateway.up()
        token = credential_env(pair["route"], g, login) if "pi" in pair["arms"] else {}
        lt = pair["lifetime"]
        owner = None
        for arm in pair["arms"]:
            if arm.startswith("session"):
                import parity_session as S
                if owner is None:
                    owner = S.owner_settings(args.owner_settings)   # three keys, by name; the file is only read
                settings, changes = S.session_settings(owner, pair["effort"], lt, keep_warm=arm == "session-keepwarm",
                                                       longest_age_s=max(pair["ages_s"]))
                drivers[arm] = S.SessionDriver(arm, pair["route"], pair["model"], pair["effort"], scratch, gateway,
                                               settings, changes, [args.extension, args.cache_keeper])
            elif arm == "own":
                extra = {"CLAUDE_CODE_PROMPT_CACHE_TTL": lt} if pair["route"] == "claude-subscription" and lt else None
                drivers[arm] = OwnDriver(LOGIN_CLIENT[pair["route"]], pair["model"], pair["effort"], g, extra)
            else:
                # Pi asks for 1 hour on Anthropic's formats with PI_CACHE_RETENTION=long; 5 minutes is its default
                extra = {"PI_CACHE_RETENTION": "long"} if lt == "1h" else {}
                drivers[arm] = PiDriver(arm, pair["route"], pair["model"], pair["effort"], scratch, token, gateway,
                                        args.extension, extra)
        raw = open(os.path.join(scratch, "raw.jsonl"), "a", buffering=1)
        os.chmod(raw.name, 0o600)
        guards = [lambda: "a Team vs Solo round took its lock" if os.path.lexists(lock) else None,
                  lambda: None if night is None or night.still_ours() else "the login's night lock is no longer ours",
                  lambda: "the window's stop mark" if os.path.lexists(os.path.join(scratch, "stop")) else None]
        w = Window(pair, drivers, lambda rec: raw.write(json.dumps(rec) + "\n"), clock=clock, guards=guards,
                   meter=meter, rounds=args.rounds, small=args.small, say=say)
        raw.write(json.dumps({"kind": "gateway", "settings": settings_rec}) + "\n")
        summary = w.run(smoke=args.smoke)
        return 0 if summary["reason"] in ("done",) or summary["reason"].startswith("smoke") else 1
    finally:
        if w is not None:   # the week's ledger, also after a crash: what was spent is never left out
            meter.close(clock.time(), w.primed_any, small=bool(args.small))
        for d in drivers.values():
            d.close()
        if gateway:
            # the upstream record (3.6) from the gateway's log, before the gateway goes down; the log folder goes only
            # once its rows are written
            written = False
            if w is not None:
                try:
                    written = write_upstream(scratch, gateway, w, say)
                except Exception as e:  # noqa: BLE001 - the gateway still goes down; the log stays, private
                    say(f"upstream record: not written ({type(e).__name__}); the gateway's log stays in the scratch "
                        "folder")
            say(gateway.down(keep_logs=not written))
        if night:
            night.release()


def write_upstream(scratch, gateway, w, say=print):
    """The window's upstream rows (harness/parity_upstream.py): private rows (<scratch>/upstream.jsonl, hashes and
    flags only), their public projection (<scratch>/upstream-public.jsonl) and a summary line in raw.jsonl, with the
    count of gateway requests the window made against the rows found. True when written."""
    import parity_upstream as U
    logs = os.path.join(gateway.dir, "writable")
    rows, unmatched = U.window_rows(logs, w.sent)
    public = [U.project(r) for r in rows]
    for name, items in (("upstream.jsonl", rows), ("upstream-public.jsonl", public)):
        _private_write(os.path.join(scratch, name), "".join(json.dumps(x) + "\n" for x in items))
    through = [a for a in w.arms if a == "gw" or a.startswith("session")]
    made = {a: w.requests_by_arm.get(a, 0) for a in through}
    summ = U.summary(rows)
    line = {"kind": "upstream", "rows": len(rows), "logs_without_a_sample": unmatched,
            "requests_made": made, "by_arm": summ,
            "every_request_has_its_row": all(summ.get(a, {}).get("requests", 0) >= n for a, n in made.items())}
    w.write(line)
    say(f"upstream record: {len(rows)} rows for {sum(made.values())} gateway requests"
        + ("" if line["every_request_has_its_row"] else " (FEWER ROWS THAN REQUESTS)"))
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["gateway-down"]:
        ap = argparse.ArgumentParser(prog="parity.py gateway-down")
        ap.add_argument("--scratch", required=True)
        a = ap.parse_args(argv[1:])
        print(gateway_down(a.scratch, release_lock=True))
        return 0
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plan", default=PLAN)
    ap.add_argument("--route", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--lifetime", help="the pair's lifetime setting (1h, 5m, ...); default: the route's first")
    ap.add_argument("--size", default="real", choices=("real", "floor"))
    ap.add_argument("--arms", help="a subset of the route's arms, comma-separated (the reference always in)")
    ap.add_argument("--rounds", type=int, default=ROUNDS)
    ap.add_argument("--small", action="store_true", help="the pair's first window: Pi's arms add the small sizes")
    ap.add_argument("--smoke", action="store_true", help="the baselines and the sizes only")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--tvs-lock", help="the Team vs Solo round's lock folder (found next to groundtruth by default)")
    ap.add_argument("--live-config", default="/opt/homebrew/etc/provimux.conf")
    ap.add_argument("--extension", default=os.path.join(workspace() or os.path.dirname(ROOT), "pi-provimux"))
    ap.add_argument("--cache-keeper", default=os.path.join(workspace() or os.path.dirname(ROOT), "pi-cache-keeper"))
    ap.add_argument("--owner-settings", default=os.path.join(os.path.expanduser("~"), ".pi", "agent", "settings.json"),
                    help="Pi's settings, read for three keys only (cacheWarming, transport, cacheKeeper); never written")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--go", action="store_true")
    a = ap.parse_args(argv)
    if a.port:
        check_port(a.port)
    pair = pair_plan(load_plan(a.plan), a.route, a.model, a.lifetime, a.size,
                     a.arms.split(",") if a.arms else None)
    if a.dry_run:
        return dry_run(pair, a)
    return go(pair, a)


if __name__ == "__main__":
    sys.exit(main())
