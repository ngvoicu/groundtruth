"""Scratch gateway lifecycle, sandbox profile, settings copier, process cleanup, and locks for cache-parity windows."""
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import handoff as H  # noqa: E402
import ports  # noqa: E402  (8317 and 8787: sandbox rules, redirects refused)
from parity_hours import night_key  # noqa: E402
from parity_plan import ROOT, WATCH_S, h12, now_iso  # noqa: E402

FORBIDDEN_PORTS = (8317, 8787)          # the owner's live gateway, and a reserved one: never
PORT_RANGE = (18500, 18599)             # the scratch gateway's ports


# --- the guards: ports ----------------------------------------------------------------------------------------------

def check_port(port, port_range=None):
    """The scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE."""
    lo, hi = PORT_RANGE if port_range is None else port_range
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"port {port} is refused (the owner's live gateway, or reserved)")
    if not lo <= port <= hi:
        raise SystemExit(f"port {port} is refused: the scratch gateway uses {lo} to {hi}")
    return port


def free_port(bind=None, port_range=None):
    """A free loopback port of PORT_RANGE (never a forbidden one)."""
    lo, hi = PORT_RANGE if port_range is None else port_range
    for port in range(lo, hi + 1):
        if port in FORBIDDEN_PORTS:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            continue
        finally:
            s.close()
        return check_port(port, port_range=(lo, hi))
    raise SystemExit(f"no free port from {lo} to {hi}")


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


def read_request_settings(path, wanted=COPIED, *, opener=None, parser=None):
    """The live configuration's request-shaping settings, read line by line so that every other line is dropped as it
    is read, before anything parses or keeps it: the whole of every other section (`api-keys`, `access`, `oauth`,
    `management`, `server`, ...), and inside a copied section every other key with its block (`upstream.xai` and its
    key). A line is looked at for its first character (whether it starts a top-level key); a top-level line for
    whether it starts with the name of a copied section and a colon; a first-level line of a copied section for its
    key's name. Nothing else of a line is looked at, stored or handed on. The lines kept go to copy_request_settings,
    which checks them again (a credential key or a YAML anchor in a copied block is refused)."""
    children = {}
    for s_, c in wanted:
        children.setdefault(s_, []).append(c)
    kept, sect, child_indent, keep_child = [], None, None, False
    with (opener or open)(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line[:1] not in (" ", "\t", "\r", "\n", "#", ""):
                sect = next((s_ for s_ in children if line.startswith(s_ + ":")), None)
                child_indent, keep_child = None, False
                if sect:
                    kept.append(line.rstrip("\r\n"))
                continue
            if sect is None:
                continue                       # a line of a section that is not copied: dropped unread
            body = line.lstrip(" ")
            if not body.strip() or body.startswith("#"):
                continue
            indent = len(line) - len(body)
            if child_indent is None:
                child_indent = indent
            if indent <= child_indent:         # a key of the copied section: kept, with its block, when it is named
                name = body.split(":", 1)[0].strip().strip("'\"")
                keep_child = any(name == c or (c.endswith("*") and name.startswith(c[:-1])) for c in children[sect])
            if keep_child:
                kept.append(line.rstrip("\r\n"))
    return (parser or copy_request_settings)("\n".join(kept) + "\n", wanted)


# --- what runs beside the window: the Team vs Solo watcher, the children --------------------------------------------


def _env_without_gt_key(*drop_prefixes):
    """Copy os.environ without GT_KEY (or matching prefixes) for helper subprocesses."""
    return {k: v for k, v in os.environ.items() if k != "GT_KEY" and not k.startswith(drop_prefixes)}


def descendants(pid=None):
    """Every process under `pid` (default: this one), children first, from one `ps` listing."""
    me = pid or os.getpid()
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], env=_env_without_gt_key(), capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], [me]
    while todo:
        for c in kids.get(todo.pop(0), []):
            if c not in found:
                found.append(c)
                todo.append(c)
    return found


def kill_children(pid=None, rounds=3):
    """SIGKILL to every process under this one (Pi's sessions and `pi -p` runs, the own clients, the scratch
    gateway: all are its children or theirs), and to the process group each leads (they start in groups of their
    own). Returns how many were signalled."""
    me = pid or os.getpid()
    hit = set()
    for _ in range(rounds):
        found = [d for d in descendants(me) if d != me]
        if not found:
            break
        for d in found:
            for kill in (lambda: os.killpg(d, signal.SIGKILL), lambda: os.kill(d, signal.SIGKILL)):
                try:
                    kill()
                    hit.add(d)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        time.sleep(0.1)
    return len(hit)


class Watcher:
    """The Team vs Solo lock, looked for every `every` seconds by a thread of its own, whatever the window is doing (a
    long session's process can send keep-warm requests while the window sleeps). When the lock appears: each
    `on_trip(reason)` (the clock wakes the window), then every child of this process is killed, and the window ends
    as stopped with `reason`. A backstop: the daytime rule keeps windows and rounds apart, and a few bytes a child
    had in flight at that moment are accepted."""

    def __init__(self, lock, every=WATCH_S, on_trip=(), kill=None, skip_when=None):
        self.lock, self.every = lock, every
        self.on_trip = list(on_trip)
        self.kill = kill or kill_children
        self.skip_when = skip_when
        self.reason = None
        self.killed = None
        self._stop = threading.Event()
        self._thread = None

    def check(self):
        if self.reason is None and self.lock and os.path.lexists(self.lock):
            if self.skip_when and self.skip_when():
                return None
            self.trip()
        return self.reason

    def trip(self):
        self.reason = "a Team vs Solo round took its lock: every child killed by the window's watcher"
        for f in self.on_trip:
            try:
                f(self.reason)
            except Exception:  # noqa: BLE001 - the children go down whatever a hook did
                pass
        self.killed = self.kill()

    def _run(self):
        while not self._stop.is_set():
            if self.check():
                return
            self._stop.wait(self.every)

    def start(self):
        self._thread = threading.Thread(target=self._run, name="tvs-watcher", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.every + 30)


# --- the scratch gateway (3.5) --------------------------------------------------------------------------------------

def sandbox_profile(scratch):
    home = os.path.realpath(os.path.expanduser("~"))
    return ('(version 1)(allow default)(deny file-write* (subpath "%s"))'
            '(allow file-write* (subpath "%s"))' % (home, os.path.realpath(scratch))) + ports.sandbox_rules()


class Gateway:
    """A Provimux of the window's own: 127.0.0.1, a port of PORT_RANGE, its folder under the scratch folder, request
    log on, one credential, a client key made for it. `settings`: the copied request settings (yaml text) or None for
    Provimux's defaults. `credential(folder)` writes the one credential file and returns its path."""

    def __init__(self, scratch, port, settings=None, credential=None, popen=None, binary="provimux", wait_s=60,
                 ready=None, upstream_key=None):
        self.scratch = os.path.abspath(scratch)
        self.port = check_port(port)
        self.dir = os.path.join(self.scratch, "pmx")
        self.settings, self.credential = settings, credential
        # a key route's one credential (P9): (provider group, base url, key), written into the configuration only
        self.upstream_key = upstream_key
        self.popen, self.binary, self.wait_s = popen or subprocess.Popen, binary, wait_s
        self.key = None
        self.proc = None
        self.ready = ready or self._answers

    def _answers(self):
        import urllib.request
        try:
            req = urllib.request.Request(self.base_url + "/v1/models", headers={"Authorization": "Bearer " + self.key})
            ports.open_url(req, timeout=5).read()
            return True
        except Exception:  # noqa: BLE001
            return False

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}"

    def model_settings(self):
        return []

    def config_text(self):
        parts = ["config-version: 8", "models:", "  live-lists: false", "  published-lists: false",
                 "  answered-by: true", "server:",
                 '  host: "127.0.0.1"', f"  port: {self.port}", "  kv-store:",
                 f'    path: "{os.path.join(self.dir, "kv")}"', "access:", "  api-keys:", f'    - "{self.key}"',
                 "oauth:", f'  auth-dir: "{os.path.join(self.dir, "auths")}"', "observability:", "  logs:",
                 "    request-log: true", "    logging-to-file: true",
                 "management:", "  disable-control-panel: true", ""]
        if self.upstream_key:
            group, base, key = self.upstream_key
            parts[-1:] = ["api-keys:", f"  {group}:", f"    - name: {json.dumps('parity-' + group)}",
                          f"      base-url: {json.dumps(base)}", *self.model_settings(), "      keys:", f"        - api-key: {json.dumps(key)}",
                          ""]
        return "\n".join(parts) + (self.settings or "")

    def up(self):
        return self._start()

    sandbox_rules = ""

    def _start(self):
        check_port(self.port)
        ports.require_mac("parity: the scratch gateway")   # before anything is written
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
        argv = ports.sandboxed(argv, sandbox_profile(self.scratch) + self.sandbox_rules, "parity: the scratch gateway")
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

    def down(self):
        return gateway_down(self.scratch)


def _private_write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def gateway_down(scratch, release_lock=False):
    """The direct Pi arm's credential, when a crash left it, then the process (its group, by the pid file), its
    credential, the client key and the configuration. The request log is never deleted: it stays, private, in the window's scratch
    folder under <G> (only the public projection of harness/parity_upstream.py is ever published). With release_lock
    (the `gateway-down` command, after a crash): the window's own login lock too, when the process that took it is
    gone."""
    H.remove_pi_auth(os.path.join(scratch, "agent-pi"))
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
    said = "gateway: down; credential, client key and configuration removed; its log kept, private"
    lock_said = release_window_lock(scratch) if release_lock else None
    return said + (f"; {lock_said}" if lock_said else "")


def _zombie(pid):
    p = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], env=_env_without_gt_key(), capture_output=True, text=True)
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
