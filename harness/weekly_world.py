"""What the weekly night touches (docs/weekly-night.md): its clock, the checkout it runs from, the providers and the
clients (`WorldBase`; the tests use a fake), and the Tuesday commands (audit, manifest, status, check). harness/weekly.py
is the command and the night itself."""
import datetime as dt
import glob
import json
import os
import re
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import asks as A  # noqa: E402
import clients as C  # noqa: E402
import ledger as L  # noqa: E402
import night as N  # noqa: E402
import plan as P  # noqa: E402
import ports  # noqa: E402  (open_url: the one way the harness sends HTTP)

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Bucharest")
except Exception:  # noqa: BLE001 - no tz database: the Mac's local time (the owner's Mac is in Bucharest)
    TZ = None
NO_LONG_AFTER = dt.time(1, 0)      # Tuesday: no `long` run starts after
NO_START_AFTER = dt.time(3, 0)     # Tuesday: the night does not start after
DEADLINE = dt.time(11, 30)         # Tuesday: a run still alive gets its stop mark
SMOKE_MODEL = {"codex": "gpt-6-luna", "devin": "claude-haiku-5-5-low"}
KEY_VARS = {"openrouter": "OPENROUTER_API_KEY", "openai-api": "OPENAI_API_KEY", "anthropic-api": "ANTHROPIC_API_KEY"}
API = {"openrouter": {"base": "https://openrouter.ai/api/v1", "format": "responses", "short": "or"},
       "openai-api": {"base": "https://api.openai.com/v1", "format": "responses", "short": "oa"},
       "anthropic-api": {"base": "https://api.anthropic.com/v1", "format": "messages", "short": "an",
                         "extra": ["--concurrency", "2"]}}
# Anthropic's models on OpenRouter cache only marked content: as the 18 November night (results/openrouter-2026-11-18).
OPENROUTER_ANTHROPIC = ["--body-extra", '{"cache_control":{"type":"ephemeral"}}', "--session-id"]
KEY_CHECK = {"openrouter": "https://openrouter.ai/api/v1/key", "openai-api": "https://api.openai.com/v1/models",
             "anthropic-api": "https://api.anthropic.com/v1/models"}
GITHUB_URL = A.GITHUB_URL
GITHUB_REF = "refs/night/github-main"   # GitHub's `main` as the night last fetched it
UPDATED_ENV = "GROUNDTRUTH_NIGHT_UPDATED"  # set when the night restarts itself after a fast-forward: no second one


def results_dir(date):
    return os.path.join("results", f"night-{date}")


def now_local(clock=None):
    t = clock() if clock else dt.datetime.now(dt.timezone.utc)
    return t.astimezone(TZ) if TZ else t.astimezone()


def night_date(now):
    """The Monday whose night `now` belongs to: a Monday from noon, or the Tuesday before noon. None otherwise."""
    if now.weekday() == 0 and now.time() >= dt.time(12, 0):
        return now.date().isoformat()
    if now.weekday() == 1 and now.time() < dt.time(12, 0):
        return (now.date() - dt.timedelta(days=1)).isoformat()
    return None


def last_monday(now):
    """The last Monday whose night has ended by `now` (Tuesday noon): a Monday morning gives the Monday before."""
    day = now.date() - dt.timedelta(days=now.weekday())
    if now.weekday() == 0 and now.time() < dt.time(12, 0):
        day -= dt.timedelta(days=7)
    return day.isoformat()


def at(date, days, t):
    day = dt.date.fromisoformat(date) + dt.timedelta(days=days)
    naive = dt.datetime.combine(day, t)
    return naive.replace(tzinfo=TZ) if TZ else naive.astimezone()


def timing(date, now):
    """'too late' (after 03:00 on the Tuesday), 'no long' (after 01:00), else 'ok'."""
    if now >= at(date, 1, NO_START_AFTER):
        return "too late"
    if now >= at(date, 1, NO_LONG_AFTER):
        return "no long"
    return "ok"


def documented_args(run):
    """The --documented a cache run gets: for an API-key run (the TypeScript probe, which knows no route) the route's
    documented lifetimes (harness/documented_ages.py) and providers.dev's; for a login run (harness/probe.py, which
    adds its route's own) providers.dev's, where it states one. Each is checked exactly, with the age after it."""
    import documented_ages as DA
    site = run.get("documented_s")
    if run.get("part") == "keys":
        lifetimes = DA.documented_lifetimes(run["route"], run["model"], site_documented_s=[site] if site else ())
    else:
        lifetimes = [site] if site else []
    return ["--documented", ",".join(DA.label(x) for x in lifetimes)] if lifetimes else []


# --- the checkout: the night runs from it, so it looks at it first ----------------------------------------------------

def _git(root, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    try:
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, env=env, timeout=300,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", type(e).__name__
    return r.returncode, r.stdout.rstrip(), r.stderr.strip()  # a status line may begin with a space


def _first(text):
    return (text.strip().splitlines() or ["no message"])[0][:160]


def check_checkout(root, update=False, dry=False, url=GITHUB_URL, run_git=_git):
    """The night's look at the checkout it runs from, before anything else (docs/weekly-night.md, "The checkout").

    Conditions: HEAD on the branch `main`; no change to a tracked file (staged or not; untracked and ignored files never
    count); `main` on GitHub's `main` history (behind is fine; a commit GitHub lacks is not). GitHub's `main` is
    fetched (`--go`: into GITHUB_REF) or read with ls-remote (`dry`: nothing written); when GitHub cannot be reached,
    the GitHub `main` fetched last stands in, said so. With `update`, all conditions met and the checkout behind, it
    fast-forwards (`git merge --ff-only`, which checks the whole update before it writes a file) and then checks the
    result: HEAD at GitHub's commit and no tracked change. A refused update that left the checkout as it was is a
    note (`not_updated`): the night runs on the old commit. One that left anything else is a problem.

    Returns {branch, head, main, github, github_from, behind, changed, problems, fixes, updated, not_updated, note}."""
    def git(*a):
        return run_git(root, *a)

    def sha(ref):
        rc, out, _ = git("rev-parse", "--verify", "-q", ref + "^{commit}")
        return out if rc == 0 and out else None
    c = {"branch": None, "head": sha("HEAD"), "main": sha("refs/heads/main"), "github": None, "github_from": None,
         "behind": None, "changed": [], "problems": [], "fixes": [], "updated": None, "not_updated": None,
         "note": None}
    rc, branch, _ = git("symbolic-ref", "-q", "--short", "HEAD")
    c["branch"] = branch if rc == 0 and branch else None
    rc, st, err = git("status", "--porcelain=v1", "--untracked-files=no", "--ignored=no")
    if rc != 0:
        c["problems"].append(f"`git status` failed ({_first(err)})")
        c["fixes"].append("git status")
        return c
    c["changed"] = [line[3:] for line in st.splitlines() if line.strip()]
    # GitHub's main: read now, else the one fetched last.
    live = None
    if dry:
        rc, out, _ = git("ls-remote", url, "refs/heads/main")
        live = out.split()[0] if rc == 0 and out else None
        c["github_from"] = "read from GitHub now" if live else None
    else:
        rc, _, err = git("fetch", "--quiet", "--no-tags", url, f"+refs/heads/main:{GITHUB_REF}")
        live = sha(GITHUB_REF) if rc == 0 else None
        c["github_from"] = "fetched from GitHub now" if live else None
        if not live:
            c["note"] = f"GitHub not reached ({_first(err)})"
    base = live if live and sha(live) else None
    if base is None:
        last = sha(GITHUB_REF)
        if last is None:  # a remote with GitHub's URL, as last fetched
            rc, out, _ = git("config", "--get-regexp", r"^remote\..*\.url$")
            for line in out.splitlines() if rc == 0 else []:
                name, _, u = line.partition(" ")
                if u.rstrip("/").removesuffix(".git") == url.removesuffix(".git"):
                    last = sha(f"refs/remotes/{name.split('.', 1)[1].rsplit('.', 1)[0]}/main")
                    if last:
                        break
        if live and not last:
            c["note"] = f"GitHub's main is at {live[:7]}, never fetched here: the night fetches it"
        elif live:
            c["note"] = (f"GitHub's main is at {live[:7]}, not fetched here yet: checked against the one fetched last "
                         f"({last[:7]}); the night fetches it and fast-forwards")
        elif last:
            c["note"] = (c["note"] or "GitHub not read") + f": checked against GitHub's main as fetched last " \
                f"({last[:7]})"
        base, c["github_from"] = last, ("fetched last" if last else None)
    c["github"] = live or base
    if c["changed"]:
        shown = ", ".join(c["changed"][:5]) + (f" and {len(c['changed']) - 5} more" if len(c["changed"]) > 5 else "")
        c["problems"].append(f"{len(c['changed'])} tracked files changed ({shown})")
        c["fixes"].append('git stash push -m "kept before the weekly night"')
    if c["branch"] != "main":
        where = f"on the branch {c['branch']}" if c["branch"] else \
            f"on no branch (HEAD detached at {(c['head'] or '?')[:7]})"
        c["problems"].append(f"{where}, not main")
        c["fixes"].append("git switch main")
    if base is None:
        c["problems"].append("GitHub's main could not be read, and was never fetched here: whether `main` holds "
                             "commits GitHub lacks is unknown")
        c["fixes"].append(f"git fetch {url} main")
    elif c["main"] is None:
        c["problems"].append("no branch main here")
        c["fixes"].append(f"git switch -c main {base[:12]}")
    else:
        rc, ahead, _ = git("rev-list", "--count", f"{base}..{c['main']}")
        ahead = int(ahead) if rc == 0 and ahead.isdigit() else None
        if ahead:
            c["problems"].append(f"`main` holds {ahead} commits GitHub's main lacks (main at {c['main'][:7]}, "
                                 f"GitHub at {base[:7]})")
            c["fixes"] += [] if c["branch"] == "main" or "git switch main" in c["fixes"] else ["git switch main"]
            c["fixes"].append(f"git branch kept-{c['main'][:7]} main && git reset --keep {base[:12]}")
        elif ahead is None:
            c["problems"].append("`git rev-list` could not compare `main` with GitHub's main")
            c["fixes"].append("git status")
        rc, behind, _ = git("rev-list", "--count", f"{c['main']}..{base}")
        c["behind"] = int(behind) if rc == 0 and behind.isdigit() else None
    if c["problems"] or not update or not c["behind"] or base != live:
        return c
    old = c["head"]
    rc, _, err = git("merge", "--ff-only", "--quiet", base)
    head = sha("HEAD")
    rc2, st2, _ = git("status", "--porcelain=v1", "--untracked-files=no", "--ignored=no")
    clean = rc2 == 0 and not st2.strip()
    if rc == 0 and head == base and clean:
        c.update(updated=[old, base], head=base, main=base, behind=0)
    elif head == old and clean:  # refused before it wrote anything (a file in the way): the old commit stands
        c["not_updated"] = _first(err)
    else:
        c["problems"].append(f"the fast-forward to GitHub's {base[:7]} stopped half-way ({_first(err)})")
        c["fixes"].append(f"git reset --hard {base[:12]}   # the checkout was clean before: this completes the update")
    return c


def checkout_lines(c):
    """The check, in a few lines (the dry run, the report): public, commits and file names of the repository only."""
    if c is None:
        return []
    lines = [f"- branch: {c['branch'] or 'none (detached)'}; HEAD {(c['head'] or '?')[:7]}; tracked files changed: "
             f"{len(c['changed'])}",
             f"- GitHub's main: {(c['github'] or '?')[:7]} ({c['github_from'] or 'not read'})" +
             (f"; `main` is {c['behind']} commits behind it" if c.get("behind") else
              "; `main` is at it" if c.get("behind") == 0 else "")]
    if c.get("updated"):
        lines.append(f"- updated itself: {c['updated'][0][:7]} -> {c['updated'][1][:7]} (fast-forward), then started "
                     "again on the new code")
    if c.get("restarted_after"):
        a = c["restarted_after"]
        lines.append(f"- updated itself before the start: {a[0][:7]} -> {a[1][:7]} (fast-forward); this run is on the "
                     "new code")
    if c.get("not_updated"):
        lines.append(f"- not updated ({c['not_updated']}): the checkout was left as it was")
    if c.get("note"):
        lines.append(f"- {c['note']}")
    lines += [f"- NOT READY: {p}" for p in c["problems"]]
    if c["problems"]:
        lines.append("- fixed by: `" + " && ".join(c["fixes"]) + "`")
    return lines


def _load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


# --- the world: what the night touches (real here; a fake in the tests) ----------------------------------------------

class WorldBase:
    """The real contact with the world (harness/weekly.py's World adds the clock, the checkout and the audit). Every
    method that sends a request or starts a process is called only by a night with --go."""

    def __init__(self, home, root=ROOT, site_data=None):
        self.home, self.root, self.site_data = home, root, site_data
        self._prices = None

    def sleep(self, s):
        time.sleep(s)

    def notify(self, text):
        A.notify_mac(text)

    def keep_awake(self):
        if sys.platform == "darwin":
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def restart(self, c):
        """The same night again, on the code the fast-forward brought (this process holds the old one)."""
        sys.stdout.flush()
        sys.stderr.flush()
        env = dict(os.environ, **{UPDATED_ENV: f"{c['updated'][0]}..{c['updated'][1]}"})
        os.execve(sys.executable, [sys.executable, "-B", os.path.join(self.root, "harness", "weekly.py"),
                                   *sys.argv[1:]], env)

    def site(self):
        if self.site_data:
            return P.load_site(self.site_data)
        # /api/v3/planning as gzip: one atomic document; a header/body skew or a 503 retries once past caches.
        return P.fetch_site()

    def discover(self):
        """harness/discover.py as installed in $G/bin (else this checkout's), without --publish; None, or why not."""
        installed = os.path.join(self.home, "bin", "discover.py")
        script = installed if os.path.isfile(installed) else os.path.join(self.root, "harness", "discover.py")
        try:
            r = subprocess.run([sys.executable, "-B", script], cwd=self.home, capture_output=True, text=True,
                               env=dict(os.environ, GROUNDTRUTH_CLIENT_HOME=self.home), timeout=600)
        except (OSError, subprocess.TimeoutExpired) as e:
            return type(e).__name__
        return None if r.returncode == 0 else (r.stdout.strip().splitlines() or [f"exit {r.returncode}"])[0][:200]

    def untouched(self, date, mode):
        try:
            N.untouched(date, mode, out=lambda text: None)
            return None
        except SystemExit as e:
            return str(e)

    def login_status(self, part):
        client = C.CLIENTS[part]("m")
        state = os.path.join(self.home, client.client_id)
        if not os.path.isdir(state):
            return "no state folder"
        return C.login_status(client, state, client.environment(state))

    def read_keys(self):
        """The night's keys, from `$G/keys.env` (mode 600 exactly, `NAME=value` lines): never printed or written."""
        path = os.path.join(self.home, "keys.env")
        try:
            C.check_private("the keys file", path, 0o600)
        except (SystemExit, OSError):
            return {}
        values = {}
        with open(path) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                values[k] = v.strip().strip('"')
        return {route: values.get(var) or None for route, var in KEY_VARS.items()}

    def key_check(self, route, key):
        import urllib.error
        import urllib.request
        headers = {"Authorization": "Bearer " + key, "x-api-key": key, "anthropic-version": "2023-06-01",
                   "User-Agent": "groundtruth"}
        try:
            with ports.open_url(urllib.request.Request(KEY_CHECK[route], headers=headers), timeout=60) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except OSError:
            return 0

    def smoke(self, part, date):
        sid = f"smoke-{part}"
        step = N.smoke(sid, part, SMOKE_MODEL[part])
        out = os.path.join(results_dir(date), "smoke")
        argv = [sys.executable, "harness/probe.py", *step["args"], "--out", out,
                "--keep-raw", os.path.join(N.night_dir(date), "raw", sid)]
        os.makedirs(os.path.join(self.root, out, "logs"), exist_ok=True)
        with N.private_log(os.path.join(self.root, out, "logs", sid + ".log")) as log:
            subprocess.run(["caffeinate", "-i", *argv], cwd=self.root, env=N.clean_env(), stdout=log,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        problems, _ = N.smoke_problems(sid, N.read_events(os.path.join(self.root, out, sid + ".jsonl")))
        return problems

    def lock_part(self, date, part, launch_id):
        """The part's launch lock, as the first night's (night.py status and stop read it)."""
        d = N.make_night_dir(date)
        os.makedirs(os.path.join(d, "launch"), mode=0o700, exist_ok=True)
        lock = {"client": part, "date": date, "launch_id": launch_id, "launcher_pid": os.getpid(),
                "launcher_started": N.process_started(os.getpid()), "launcher_command": N.process_command(os.getpid()),
                "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "runs": {}}
        try:
            fd = os.open(N.lock_path(date, part), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                         0o600)
        except FileExistsError:
            return None
        with os.fdopen(fd, "w") as f:
            json.dump(lock, f)
        return lock

    def start(self, run, date, launch_id, lock, key=None):
        logs = os.path.join(self.root, results_dir(date), "logs")
        os.makedirs(logs, exist_ok=True)
        if run["part"] == "keys":
            cfg = API[run["route"]]
            usage = os.path.join(self.home, f"night-{date}", "usage")
            os.makedirs(usage, mode=0o700, exist_ok=True)
            argv = ["caffeinate", "-i", "node", "src/cli.ts", "--base-url", cfg["base"], "--format", cfg["format"],
                    "--model", run["model"], "--schedule", run["schedule"], "--stop-on-refusal", "--label",
                    run["label"], "--out", results_dir(date), "--usage-log",
                    os.path.join(usage, run["label"] + ".usage.jsonl"), *cfg.get("extra", []), *documented_args(run)]
            if run["route"] == "openrouter" and run["model"].startswith("anthropic/"):
                argv += OPENROUTER_ANTHROPIC
                run["options"] = {"cache_control": {"type": "ephemeral"}, "session_id": True}
            env = N.clean_env({"CACHE_PROBE_KEY": key})
            with N.private_log(os.path.join(logs, run["label"] + ".log")) as log:
                p = subprocess.Popen(argv, cwd=self.root, env=env, stdout=log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
            return p
        step = N.probe(run["label"], run["part"], run["ask_model"], schedule=run["schedule"], extra=documented_args(run))
        argv = [sys.executable, "harness/probe.py", *step["args"], "--out", results_dir(date),
                "--delay", str(run.get("delay", 0)), "--launch-id", launch_id]
        with N.private_log(os.path.join(logs, run["label"] + ".log")) as log:
            p = subprocess.Popen(argv, cwd=self.root, env=N.clean_env(), stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True)
        lock["runs"][run["label"]] = {"pid": p.pid, "started": N.process_started(p.pid), "delay_s": run.get("delay", 0)}
        N.write_lock(date, run["part"], lock)
        return p

    def poll(self, run):
        p = run["handle"]
        if p.poll() is None:
            return None
        if run["part"] == "keys":
            return self.key_outcome(run)
        return login_outcome(N.read_events(os.path.join(self.root, run["file"])))

    def key_outcome(self, run):
        usage = os.path.join(self.home, f"night-{run['date']}", "usage", run["label"] + ".usage.jsonl")
        statuses = []
        try:
            with open(usage) as f:
                statuses = [json.loads(x).get("status") for x in f if x.strip()]
        except (OSError, ValueError):
            pass
        usd, rep, _ = L.usage_cost(usage, run.get("prices") or {})
        run["file"] = self.result_file(run, run["date"])
        result = _load(os.path.join(self.root, run["file"] or "-"), {}) or {}
        out = {"usd": usd, "reported": rep}
        if any(s in (401, 403) for s in statuses):
            return dict(out, outcome="key", status=next(s for s in statuses if s in (401, 403)))
        if 402 in statuses:
            return dict(out, outcome="money", status=402)
        if result.get("status") in ("completed", "no-observable-cache"):
            return dict(out, outcome="done")
        bad = [s for s in statuses if isinstance(s, int) and s >= 400]
        return dict(out, outcome="refused" if bad else "failed", kind=f"HTTP {bad[-1]}" if bad else "no result")

    def price(self, v):
        """USD per million tokens of a model, read just before its run: OpenRouter's own model list (read once a
        night); None elsewhere (the plan's, providers.dev's, stand)."""
        if v["route"] != "openrouter":
            return None
        if self._prices is None:
            import urllib.request
            try:
                req = urllib.request.Request("https://openrouter.ai/api/v1/models", headers={"User-Agent": "groundtruth"})
                with ports.open_url(req, timeout=60) as r:
                    self._prices = {m["id"]: m.get("pricing") or {} for m in json.load(r).get("data") or []}
            except (OSError, ValueError):
                self._prices = {}
        p = self._prices.get(v["model"])
        if not p:
            return None

        def per_m(k):
            return float(p[k]) * 1e6 if p.get(k) not in (None, "") else None
        return {"in": per_m("prompt"), "out": per_m("completion"), "write": per_m("input_cache_write"),
                "read": per_m("input_cache_read")}

    def result_file(self, run, date):
        if run["part"] != "keys":
            return f"{results_dir(date)}/{run['label']}.jsonl"
        found = sorted(f for f in glob.glob(os.path.join(self.root, results_dir(date), run["label"] + "-*.json"))
                       if not f.endswith(".partial.json"))
        return os.path.relpath(found[-1], self.root) if found else None

    def stop(self, run, date):
        if run["part"] == "keys":
            try:
                os.killpg(run["handle"].pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        else:
            self.stop_part(date, run["part"])

    def stop_part(self, date, part):
        N.stop(part, date, out=lambda text: None)

    def window(self, v, key, date):
        import limits as LM
        cfg = API[v["route"]]
        LM.BASE, LM.KEY = cfg["base"], key
        fmt = "chat" if v["route"] == "openrouter" else cfg["format"]
        path, body = LM.build(fmt, v["model"], v["words"])
        if v["route"] == "openrouter":
            body["transforms"] = []
        code, data, secs = LM.post(path, body, timeout=600)
        named = LM.named_limit(LM.message(data)) if code != 200 else None
        row = {"route": v["route"], "model": v["model"], "n": v["words"], "status": code, "named_limit": named,
               "prompt_tokens": LM.prompt_tokens(fmt, data) if code == 200 else None,
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        os.makedirs(os.path.join(self.root, results_dir(date)), exist_ok=True)
        with open(os.path.join(self.root, results_dir(date), "windows.jsonl"), "a") as f:
            f.write(json.dumps(row) + "\n")
        if code == 200:
            usd = L.cost(v.get("prices") or {}, L.tokens(data.get("usage") or {}))
            return {"outcome": "answered", "status": code, "usd": usd, "reported": (data.get("usage") or {}).get("cost")}
        if code in (401, 403):
            return {"outcome": "key", "status": code}
        if named or C.INPUT_TOO_LONG.search(LM.message(data) or ""):
            return {"outcome": "refused as expected", "status": code}
        return {"outcome": "error", "status": code}

    def requests(self, run):
        ev = N.read_events(os.path.join(self.root, run.get("file") or "-")) or []
        return sum((e.get("usage") or {}).get("calls", 0) + (e.get("prime") or {}).get("calls", 0) for e in ev)


def login_outcome(ev):
    """A probe run's outcome from its public lines: done, quota, login, refused (neither: the vendor) or failed."""
    if not ev:
        return {"outcome": "failed", "kind": "no result"}
    last = ev[-1]
    kinds = {e.get("kind") or e.get("error_kind") for e in ev} - {None}
    if last.get("event") == "stop" and last.get("reason") == "quota" or "quota" in kinds:
        return {"outcome": "quota"}
    if "login" in kinds:
        return {"outcome": "login"}
    if last.get("event") == "done" or (last.get("event") == "stop" and last.get("reason") == "no-observable-cache"):
        return {"outcome": "done"}
    if last.get("event") == "stop" and last.get("reason") in ("baseline-failed", "control-failed"):
        return {"outcome": "refused", "kind": ", ".join(sorted(kinds)) or last.get("reason")}
    return {"outcome": "failed", "kind": last.get("reason") or last.get("event")}


def new_value(run, root=ROOT):
    """The cache lifetime a run measured (all warm through, in seconds), as the builder will read it by the counting
    rules (harness/counting_rules.py, the run's own control and checks); or why not."""
    if run.get("quantity") == "window":
        return {"refused as expected": "refused (see windows.jsonl)", "answered": "answered"}.get(run.get("outcome"),
                                                                                              "-")
    path = run.get("file")
    if not path or not os.path.exists(os.path.join(root, path)):
        return "no result"
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_observed", os.path.join(ROOT, "scripts", "build_observed.py"))
    bo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bo)
    bo.ROOT = root
    try:
        data = bo.read_harness(path) if path.endswith(".jsonl") else bo.read_plain(path)
    except (SystemExit, Exception):  # noqa: BLE001 - the audit says why
        return "not readable as a measurement (the audit says why)"
    s = bo.counting_rules.read_run((sum(data["control"]), len(data["control"])),
                                   {age: (sum(v), len(v)) for age, v in data["checks"].items()})
    if not s["counts"]:
        return f"held back ({s['why_not']})"
    return f"warm through {s['all_warm_through_s']} s"


# --- Tuesday: the mechanical audit, the manifest, the status ---------------------------------------------------------

SESSION_LINE = re.compile(r"detail: session (\d+): ([0-9a-f-]{8,})")
MODEL_NAMES = re.compile(r'"(?:model|to_model|from_model)": ?"([^"]*)"')


def public_line_problems(rec, start):
    """What is wrong with one public line of a probe run against its schema (harness/probe.py, FIELDS): a key not
    listed, a value of another type or outside its fixed set. The start line is the run's plan: no client version."""
    import probe as PR
    if rec.get("event") == "start":
        return ["a start line with a client version"] if "client_version" in rec else []
    pub = PR.Public(os.devnull, start)
    problems = []

    def walk(d, schema, where):
        for k, v in d.items():
            if k == "at" and schema is PR.FIELDS:
                continue
            spec = schema.get(k)
            if isinstance(spec, dict) and isinstance(v, dict):
                walk(v, spec, f"{where}.{k}")
            elif spec is None or not pub.keep(spec, v):
                problems.append(f"{where}.{k} outside the schema")
    walk(rec, PR.FIELDS, rec.get("event", "?"))
    return problems


def audit(date, home, root=ROOT, run=None, out=print):
    """The mechanical items of the audit checklist over results/night-<date>/, written to
    $G/night-<date>/audit-draft.md: per item passed or failed, with counts, never a private text. A person reads every
    public line and writes AUDIT.md (docs/weekly-night.md, "Tuesday")."""
    run = run or subprocess.run
    folder = os.path.join(root, results_dir(date))
    if not os.path.isdir(folder):
        raise SystemExit(f"audit: no results/night-{date}/ folder")
    items = []

    def item(name, ok, detail):
        items.append((name, ok, detail))
    files = sorted(glob.glob(os.path.join(folder, "*.jsonl")) + glob.glob(os.path.join(folder, "smoke", "*.jsonl")))
    files = [f for f in files if os.path.basename(f) != "windows.jsonl"]
    schema_bad, checks_bad, own_turn_bad, scan_bad, codex_runs = 0, 0, 0, 0, []
    for f in files:
        ev = N.read_events(f) or []
        if not ev:
            schema_bad += 1
            continue
        start = ev[0]
        for rec in ev:
            schema_bad += bool(public_line_problems(rec, start))
        for c in (e for e in ev if e.get("event") == "check"):
            u = c.get("usage") or {}
            checks_bad += u.get("model_matches") is not True
            if start.get("harness") == "codex":
                own_turn_bad += u.get("model_evidence") != "own-turn"
        if start.get("harness") == "codex" and os.path.dirname(f) == folder:
            codex_runs.append(os.path.basename(f)[:-len(".jsonl")])
            scans = [e for e in ev if e.get("event") == "model-scan"]
            last = scans[-1] if scans else {}
            if not (last.get("final") is True and last.get("other_models") == 0 and last.get("unreadable") is False):
                scan_bad += 1
    item("A. every public line against its schema", schema_bad == 0,
         f"{len(files)} files; {schema_bad} lines outside the schema")
    item("A. every check names the run's model (model_matches)", checks_bad == 0, f"{checks_bad} checks without it")
    item("A. every Codex check is bound to its own turn (own-turn)", own_turn_bad == 0,
         f"{own_turn_bad} Codex checks without it")
    item("A. every Codex run's last model-scan is final, 0 other models, readable", scan_bad == 0,
         f"{len(codex_runs)} Codex runs; {scan_bad} without such a last line")
    # B. Codex's session files: every model named, and any reroute (two greps by hand on the first night).
    other, reroutes, missing = 0, 0, 0
    sessions = os.path.join(home, "codex-cli", "sessions")
    for label in codex_runs:
        model = (N.read_events(os.path.join(folder, label + ".jsonl")) or [{}])[0].get("model")
        try:
            with open(os.path.join(folder, "logs", label + ".log"), errors="replace") as f:
                ids = [m.group(2) for m in SESSION_LINE.finditer(f.read())]
        except OSError:
            ids = []
        if not ids:
            missing += 1
        for sid in ids:
            found = glob.glob(os.path.join(sessions, "*", "*", "*", f"rollout-*-{sid}.jsonl"))
            if not found:
                missing += 1
                continue
            for path in found:
                with open(path, errors="replace") as f:
                    text = f.read()
                other += sum(1 for name in MODEL_NAMES.findall(text) if name != model)
                reroutes += text.count("model_reroute")
    item("B. Codex session files name only the run's model", other == 0 and missing == 0,
         f"{other} other model names; {missing} session files not found")
    item("B. no reroute in Codex session files", reroutes == 0, f"{reroutes} reroutes")
    # C. git status: nothing outside the night's folder.
    st = run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=root, capture_output=True, text=True)
    outside = [line for line in st.stdout.splitlines() if f"results/night-{date}/" not in line]
    item("C. git status lists nothing outside the night's folder", not outside, f"{len(outside)} paths outside it")
    # D. both scans.
    for label, args in (("D. the scan of what a commit could take", ["--own-clients", "--git", "."]),
                        ("D. the scan of the night's folder and its logs", ["--own-clients", results_dir(date)])):
        r = run([sys.executable, "-B", "harness/scan_secrets.py", *args], cwd=root, capture_output=True, text=True)
        lines = r.stdout.strip().splitlines()
        item(label, r.returncode == 0, f"{max(0, len(lines) - 1)} files with findings" if r.returncode else "CLEAN")
    text = [f"# Audit draft of the night of {date}", "", "The mechanical items only; counts, never a private text. "
            "The reviewer reads every public line, judges the `check-invalid`, `retry` and `stop` lines, reads the "
            "console logs and the everyday report, looks at each failed item, and writes "
            f"results/night-{date}/AUDIT.md (docs/weekly-night.md, \"Tuesday\").", ""]
    text += [f"- [{'x' if ok else ' '}] {'passed' if ok else 'FAILED'}: {name}: {detail}" for name, ok, detail in items]
    path = os.path.join(home, f"night-{date}", "audit-draft.md")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    A._write(path, "\n".join(text) + "\n")
    out(f"audit draft: {sum(ok for _, ok, _ in items)} of {len(items)} items passed; <client-home>/night-{date}/"
        "audit-draft.md")
    return items


EXCLUDED_LINE = re.compile(r"^- `?([A-Za-z0-9._-]+)`?: (.+)$")


def manifest(date, root=ROOT, out=print, dry=False):
    """observed/manifest.json's entries of the night, generated from results/night-<date>/runs.json and AUDIT.md's
    `## Excluded` list (`- <label>: <reason>`), never typed by hand. Refused before the audit is passed."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_observed", os.path.join(ROOT, "scripts", "build_observed.py"))
    bo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bo)
    why = bo.audit_problem(root, f"night-{date}")
    if why:
        raise SystemExit(f"manifest: {why}")
    folder = os.path.join(root, results_dir(date))
    runs = (_load(os.path.join(folder, "runs.json"), {}) or {}).get("runs") or []
    excluded, section = {}, False
    with open(os.path.join(folder, "AUDIT.md")) as f:
        for line in f:
            if line.startswith("## "):
                section = line.strip().lower() == "## excluded"
                continue
            m = EXCLUDED_LINE.match(line.strip()) if section else None
            if m:
                excluded[m.group(1)] = m.group(2)
    path = os.path.join(root, "observed", "manifest.json")
    with open(path) as f:
        man = json.load(f)
    have = {r["id"] for r in man["runs"]} | {e.get("id") for e in man["excluded"]}
    added_runs, added_excluded, windows = [], [], []
    for r in runs:
        rid = f"night-{date}/{r['label']}"
        if r.get("quantity") == "window":
            windows.append(r)
            continue
        if rid in have or not r.get("file"):
            continue
        if r["label"] in excluded or r.get("outcome") != "done":
            reason = excluded.get(r["label"]) or f"the run ended {r.get('outcome')}"
            added_excluded.append({"id": rid, "file": r["file"], "reason": reason})
            continue
        entry = {"id": rid, "file": r["file"], "route": r["route"], "model": r["model"], "client": r["client"]}
        if r.get("options"):
            entry["options"] = r["options"]
        added_runs.append(entry)
    out(f"manifest: {len(added_runs)} runs and {len(added_excluded)} excluded entries of night-{date}"
        + (f"; {len(windows)} window requests are in windows.jsonl for the limits file, by the maintainer"
           if windows else ""))
    if dry:
        return added_runs, added_excluded
    man["runs"] += added_runs
    man["excluded"] += added_excluded
    with open(path, "w") as f:
        f.write(json.dumps(man, indent=1, ensure_ascii=False) + "\n")
    return added_runs, added_excluded


def status(date, home, out=print):
    """Tuesday's first question: did the night run? Its state, its draft, its open asks."""
    state = _load(os.path.join(home, f"night-{date}", "state.json"))
    if state is None:
        out(f"no state file for the night of {date}: the night did not start. Report it with the launchd agent's log "
            "($G/weekly-night.log) and the Mac's wake log (`pmset -g log | grep -E 'Wake|Sleep' | tail -40`).")
        return None
    out(f"the night of {date}: " + ("started " + state.get("at", "?") if state.get("started") else
                                    f"did not start ({state.get('reason')})"))
    for part, p in (state.get("parts") or {}).items():
        out(f"  {part}: {p.get('status')}, {p.get('started')} of {p.get('planned')} started")
    draft = os.path.exists(os.path.join(home, f"night-{date}", "audit-draft.md"))
    out(f"  audit draft: {'there' if draft else 'missing'}; open asks: "
        f"{len(A.Asks(os.path.join(home, 'asks')).open_of())}")
    return state


def check(what, home, w, out=print, only=None):
    """A check again, outside a night: it closes the asks it answers. `only`: the logins checked (`--only devin`: the
    Codex login is not touched)."""
    asks = A.Asks(os.path.join(home, "asks"), notify=w.notify, today=time.strftime("%Y-%m-%d"))
    if what == "keys":
        keys = w.read_keys()
        for route in P.KEY_ROUTES:
            if not keys.get(route):
                out(f"{route}: no key in $G/keys.env")
                continue
            code = w.key_check(route, keys[route])
            out(f"{route}: HTTP {code}")
            if code == 200:
                asks.passed("key-refused", route)
    elif what == "logins":
        for part in [p for p in ("codex", "devin") if not only or p in only]:
            why = w.login_status(part)
            out(f"{part}: {'logged in' if not why else 'refused'}")
            if not why:
                asks.passed("login-expired", part)
    elif what == "windows":
        out("windows: the next night's window requests close the window ask (one answered request is a look first)")
    else:
        raise SystemExit("check keys|logins|windows")
