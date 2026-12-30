"""The own-client night's launcher and `stop`: a dry run that does nothing, one lock per client, each pid recorded as
it starts, the stop mark as the authority, and signals to nothing but what the lock records. Nothing is sent and no
real client is run: stand-in programs, workers and session files, in temporary folders. The cases come from the reviews
of the first own-client night; "the review" in a test is the one that found it.

    python3 -m unittest discover -s test -p "test_night_launcher_and_stop.py"
"""
import io
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
import clients as C  # noqa: E402
import mac_rule  # noqa: E402
import night  # noqa: E402
import probe  # noqa: E402
from night_fakes import DATE, MODEL, Owner, mode, write  # noqa: E402
from test_probe import FakeClient, FakeClock, go as loop  # noqa: E402


def ps_table():
    """(pid, process group, command line) of every process: the tests' own view, to find and clean up their workers
    (harness/night.py looks up no process table)."""
    p = subprocess.run(["ps", "-ax", "-o", "pid=,pgid=,command="], capture_output=True, text=True)
    rows = []
    for line in p.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows.append((int(parts[0]), int(parts[1]), parts[2]))
    return rows


# A run of harness/probe.py as the launcher starts it, with a stand-in client: every invocation it reaches is appended
# to CALLS before it answers. The probe's own code decides whether an invocation is made.
WORKER = """import json, os, sys
sys.path.insert(0, os.environ["HARNESS"])
import clients as C, probe
sys.path.insert(0, os.path.join(os.path.dirname(os.environ["HARNESS"]), "test"))
import day_clock
probe.DAY = day_clock.Pinned()  # the day rule reads 10:00, whatever the hour the tests run
import mac_rule
mac_rule.allow()  # off macOS the rule passes, commands unwrapped: the client is a stand-in (test/mac_rule.py)
probe.shutil.which = lambda name: None  # no caffeinate here
probe.ROOT = os.environ["FIXTURE_REPO"]
C.CONFINED = False

def standin(argv, env, cwd, stdin, timeout):
    with open(os.environ["CALLS"], "a") as f:
        f.write(json.dumps(argv[-4:]) + "\\n")
    if "--version" in argv:
        return 0, "codex-cli 0.0.0", ""
    if "status" in argv:
        return 0, "Logged in using ChatGPT", ""
    return 1, "", "stand-in"
C._run = standin
probe.main(sys.argv[1:])
"""

# The review's held launcher (stop-replay.py, `interrupted-before-record`): it stops between starting CX1 and recording
# its pid, until told to go on.
LAUNCHER = """import os, sys, subprocess
sys.path.insert(0, os.environ["HARNESS"])
import night
night.ROOT = os.environ["FIXTURE_REPO"]
night.hook_problem = lambda *a, **k: None
night.PARTS["codex"] = night.PARTS["codex"][:1]
night.command = lambda step, date, launch_id=None, delay=None: [
    sys.executable, "-B", os.environ["WORKER"], "--harness", "codex", "--model", "gpt-6-luna", "--label", step["id"],
    "--ages", "2.5m", "--words", "20", "--replicas", "1", "--out", os.environ["OUT"], "--launch-id", launch_id]
def popen(args, **kw):
    p = subprocess.Popen(args, **kw)
    print("CHILD " + str(p.pid), flush=True)
    input()
    return p
night.go_clients(["codex"], os.environ["DAY"], popen=popen, out=lambda *_: None)
"""


class DryRunDoesNothing(Owner):
    """--dry-run of every command does nothing: no folder, no marker, no lock, no signal, no client run."""

    def tree(self):
        return sorted((os.path.relpath(os.path.join(d, n), self.tmp), os.lstat(os.path.join(d, n)).st_mtime_ns)
                      for d, dirs, files in os.walk(self.tmp) for n in dirs + files)

    def test_every_command(self):
        base = self.client_home()
        # A smoke that passes the checks, a launched client with a live run: what a dry run could wrongly act on.
        OneLockPerClient.smoke_files(self.repo)
        os.makedirs(os.path.join(night.night_dir(DATE), "launch"), mode=0o700)
        write(night.lock_path(DATE, "codex"), json.dumps({"launch_id": "L", "runs": {"CX1": {"pid": 4242, "started": "T"}}}))
        write(night.everyday_path(DATE), json.dumps({"files": {}, "keychain": []}))
        os.chmod(night.night_dir(DATE), 0o700)
        before = self.tree()
        forbidden = mock.Mock(side_effect=AssertionError("a dry run acted"))
        live = "python3 harness/probe.py --label CX1 --out x --launch-id L"
        commands = [["stop", "all"], ["stop", "codex"], ["smoke-reviewed"], ["untouched", "--save"],
                    ["untouched", "--report"], ["login", "devin"], ["login", "codex"], ["status"], ["codex"], ["all"],
                    ["smoke"]]
        with mock.patch.object(night.os, "killpg", forbidden), mock.patch.object(night.os, "kill", forbidden), \
                mock.patch.object(night.subprocess, "Popen", forbidden), \
                mock.patch.object(night, "process_command", lambda pid: live), \
                mock.patch.object(night, "process_started", lambda pid: "T"), \
                mock.patch.object(night, "dry_run", lambda *a, **k: None), \
                mock.patch.object(night, "keychain_items", forbidden), redirect_stdout(io.StringIO()) as said:
            for cmd in commands:
                with self.subTest(cmd=cmd):
                    night.main(["--date", DATE, "--dry-run", *cmd])
        self.assertEqual(self.tree(), before)
        forbidden.assert_not_called()
        self.assertFalse(os.path.exists(night.reviewed_path(DATE)))
        self.assertIn("would signal pid 4242", said.getvalue())
        self.assertTrue(base)


class OneLockPerClient(Owner):
    """The launcher: one lock per client, a second start refused; liveness by process and launch; stop signals
    exactly those; the smoke checks take S3b's cold control as expected and refuse a late control."""

    @staticmethod
    def smoke_files(repo, s3b_cold=True, late=None):
        folder = os.path.join(repo, night.folders(DATE)["smoke"])
        for step in night.PARTS["smoke"]:
            sid = step["id"]
            cold = sid == "S3b" and s3b_cold
            check = {"event": "check", "age": "control", "late": sid == late, "warm": not cold,
                     "usage": {"calls": 1}, "realAgeSec": 600 if sid == late else 31}
            last = {"event": "stop", "reason": "no-observable-cache"} if cold else {"event": "done"}
            isolation = {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}
            rows = [{"event": "start", "isolation": isolation}, {"event": "baseline"},
                    {"event": "prime", "age": "control"}, check, last]
            write(os.path.join(folder, sid + ".jsonl"), "".join(json.dumps(r) + "\n" for r in rows))

    def ready(self):
        base = self.client_home()
        # Stand-in pids: every process "started" at the same recorded time (stop and status check it).
        p = mock.patch.object(night, "process_started", lambda pid: "T")
        p.start()
        self.addCleanup(p.stop)
        night.make_night_dir(DATE)
        write(night.everyday_path(DATE), json.dumps({"files": {}, "keychain": []}))
        self.smoke_files(self.repo)
        night.smoke_reviewed(DATE, out=lambda *_: None)
        return base

    def popen(self):
        pids = iter(range(5000, 6000))
        self.started = []

        def popen(argv, **kw):
            self.started.append((argv, kw))
            return SimpleNamespace(pid=next(pids))
        return popen

    def ps_of(self, lock):
        lines = {info["pid"]: f"python3 harness/probe.py --label {rid} --out x --launch-id {lock['launch_id']}"
                 for rid, info in lock["runs"].items()}
        return lambda pid: lines.get(pid, "")

    def test_a_client_s_runs_start_in_the_background_under_one_lock_and_a_second_start_is_refused(self):
        self.ready()
        popen = self.popen()
        lock = night.go_clients(["codex"], DATE, popen=popen, out=lambda *_: None)[0]
        self.assertEqual(sorted(lock["runs"]), sorted(s["id"] for s in night.PARTS["codex"]))
        argv, kw = self.started[0]
        self.assertTrue(argv[1].endswith("harness/probe.py"))  # the probe itself: its pid is the run's (caffeinate -w)
        self.assertTrue(kw["start_new_session"])
        self.assertIn(lock["launch_id"], argv)
        self.assertEqual(mode(night.lock_path(DATE, "codex")), 0o600)
        with self.assertRaisesRegex(SystemExit, "a second start is refused"):
            night.go_clients(["codex"], DATE, popen=popen, out=lambda *_: None)
        with self.assertRaisesRegex(SystemExit, "codex launched already"):
            night.go_clients(["all"], DATE, popen=popen, out=lambda *_: None)
        self.assertEqual(len(self.started), len(night.PARTS["codex"]))  # `all` started nothing: codex's lock held

    def test_two_overlapping_starts_launch_once(self):
        # The review's case: a second go while the first is still starting its runs.
        self.ready()
        inner = []
        base_popen = self.popen()

        def popen(argv, **kw):
            if not inner:
                try:
                    night.launch("codex", DATE, popen=base_popen, out=lambda *_: None)
                except SystemExit as e:
                    inner.append(str(e))
            return base_popen(argv, **kw)
        night.launch("codex", DATE, popen=popen, out=lambda *_: None)
        self.assertIn("a second start is refused", inner[0])
        self.assertEqual(len(self.started), len(night.PARTS["codex"]))

    def test_status_is_process_liveness_and_stop_signals_exactly_those(self):
        self.ready()
        lock = night.go_clients(["devin"], DATE, popen=self.popen(), out=lambda *_: None)[0]
        ps = self.ps_of(lock)
        dv1 = lock["runs"]["DV1"]["pid"]
        alive_only = lambda pid: ps(pid) if pid == dv1 else ""  # noqa: E731
        lines = []
        counts = night.status(DATE, ps=alive_only, out=lines.append)
        self.assertEqual(counts, {"alive": 1, "ended": len(night.PARTS["devin"]) - 1})
        sent = []
        night.stop("codex", DATE, ps=alive_only, kill=lambda p, s: sent.append(p), out=lambda *_: None)
        self.assertEqual(sent, [])
        night.stop("devin", DATE, ps=alive_only, kill=lambda p, s: sent.append(p), out=lambda *_: None)
        self.assertEqual(sent, [dv1])

    def test_a_reused_pid_or_another_night_s_run_is_never_signalled(self):
        # The review's case: the pid now belongs to the following night's run (same label, other launch).
        self.ready()
        lock = night.go_clients(["codex"], DATE, popen=self.popen(), out=lambda *_: None)[0]
        cc1 = lock["runs"]["CX1"]["pid"]
        other = lambda pid: ("python3 harness/probe.py --label CX1 --out results/own-clients-2099-06-20 "  # noqa: E731
                             "--launch-id 2099-06-20-codex-000000000000") if pid == cc1 else "/usr/bin/vim"
        sent = []
        night.stop("all", DATE, ps=other, kill=lambda p, s: sent.append(p), out=lambda *_: None)
        self.assertEqual(sent, [])
        self.assertEqual(night.status(DATE, ps=other, out=lambda *_: None),
                         {"ended": len(night.PARTS["codex"])})

    def test_the_go_waits_for_the_snapshot_and_the_smoke_review(self):
        self.client_home()
        with self.assertRaisesRegex(SystemExit, "snapshot"):
            night.go_clients(["devin"], DATE, popen=self.popen(), out=lambda *_: None)
        night.make_night_dir(DATE)
        write(night.everyday_path(DATE), "{}")
        with self.assertRaisesRegex(SystemExit, "smoke-reviewed"):
            night.go_clients(["devin"], DATE, popen=self.popen(), out=lambda *_: None)
        with self.assertRaisesRegex(SystemExit, "--go: smoke, or one of"):
            night.go_clients(["smoke", "codex"], DATE, popen=self.popen(), out=lambda *_: None)

    def test_the_smoke_checks_take_s3b_cold_as_expected_and_refuse_a_late_control(self):
        self.client_home()
        self.smoke_files(self.repo, s3b_cold=True)
        problems, notes = night.smoke_verdict(DATE)
        self.assertEqual(problems, [])
        self.assertTrue(any(n.startswith("S3b: the control was cold") for n in notes))
        self.smoke_files(self.repo, s3b_cold=False, late="S2")  # the review's warm control at 600 s
        problems, _ = night.smoke_verdict(DATE)
        self.assertTrue(any("S2: the control was checked late" in p for p in problems), problems)
        with self.assertRaisesRegex(SystemExit, "refused"):
            night.smoke_reviewed(DATE, out=lambda *_: None)
        self.assertFalse(os.path.exists(night.reviewed_path(DATE)))

    def test_a_late_control_ends_the_run_unchecked(self):
        # The review's case: a priming that took 600 s; the control is not checked late, the run stops.
        clock = FakeClock()
        fake = FakeClient(clock, ttl=3600)
        fake.prime_took[1] = 600
        reason, events = loop(fake, clock, ages=(), replicas=0)
        self.assertEqual(reason, "control-late")
        self.assertEqual([e["event"] for e in events], ["baseline", "prime", "stop"])
        self.assertEqual(fake.resumes, [])


class WorkerPidsInTheLock(Owner):
    """Each worker's pid in the lock as soon as it starts; the review's interrupted launch (since the seventh review
    `stop` signals only the pids the lock records: a process it does not record is never signalled)."""

    def setUp(self):
        super().setUp()
        self.worker = os.path.join(self.tmp, "worker.py")
        write(self.worker, "import time\ntime.sleep(30)\n")
        self.client_home()
        night.make_night_dir(DATE)
        for p in (night.everyday_path(DATE), night.reviewed_path(DATE)):
            write(p, "fixture")
        self.pids = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for pid in self.pids:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def command(self, step, date, launch_id=None, delay=None):
        return [sys.executable, "-B", self.worker, "--label", step["id"], "--launch-id", launch_id]

    def wait_alive(self, pid, rid, lid):
        for _ in range(100):
            if night.alive(rid, {"pid": pid, "started": night.process_started(pid)}, lid):
                return True
            time.sleep(0.02)
        return False

    def test_each_pid_is_in_the_lock_as_soon_as_its_worker_starts(self):
        seen = []

        def popen(argv, **kw):
            lock = night.read_lock(DATE, "codex")
            seen.append(sorted(lock["runs"]))
            return mock.Mock(pid=7000 + len(seen))
        night.go_clients(["codex"], DATE, popen=popen, out=lambda *_: None)
        self.assertEqual(seen[1], ["CX1"])
        self.assertEqual(seen[2], ["CX1", "CX2"])

    def test_the_review_s_interrupted_launch(self):
        # The launcher dies right after its first worker started (os._exit, before anything else is written).
        script = os.path.join(self.tmp, "launcher.py")
        write(script, f"""import os, sys
sys.path.insert(0, {os.path.join(ROOT, 'harness')!r})
import night
night.ROOT = {self.repo!r}
night.hook_problem = lambda *a, **k: None
night.command = lambda step, date, launch_id=None, delay=None: [sys.executable, "-B", {self.worker!r}, "--label",
                                                               step["id"], "--launch-id", launch_id]
night.write_lock = lambda *a, **k: None  # as if it died before recording anything after the first worker
def out(line):
    if line.startswith("CX1 pid "):
        open({os.path.join(self.tmp, 'pid')!r}, "w").write(line.split()[2].rstrip(","))
        os._exit(73)
night.go_clients(["codex"], {DATE!r}, out=out)
""")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 73, r.stderr)
        with open(os.path.join(self.tmp, "pid")) as f:
            orphan = int(f.read())
        self.pids.append(orphan)
        lock = night.read_lock(DATE, "codex")
        self.assertEqual(lock["runs"], {})  # the review's state: nothing recorded
        self.assertTrue(self.wait_alive(orphan, "CX1", lock["launch_id"]))
        # A launcher that dies between a start and its record leaves this. `stop` acts on recorded pids only, so this
        # stand-in orphan is not signalled; a real run (harness/probe.py) is never left so: it waits for its pid in
        # the lock before its first client call and exits without one (StopMarkIsTheAuthority).
        self.assertEqual(night.status(DATE, out=lambda *_: None), {})
        self.assertEqual(night.stop("all", DATE, dry=True, out=lambda *_: None), [])
        self.assertEqual(night.stop("all", DATE, out=lambda *_: None), [])
        self.assertTrue(night.process_command(orphan))

    def test_a_recorded_run_that_ended_meanwhile(self):
        # Two recorded runs; the first ends between the lookup and the signal: passed over, the other still signalled.
        lid = f"{DATE}-devin-0123456789ab"
        ps = [subprocess.Popen([sys.executable, "-B", self.worker, "--label", rid, "--launch-id", lid],
                               start_new_session=True) for rid in ("DV1", "DV2")]
        self.pids += [p.pid for p in ps]
        for p, rid in zip(ps, ("DV1", "DV2")):
            self.assertTrue(self.wait_alive(p.pid, rid, lid))
        runs = {rid: {"pid": p.pid, "started": night.process_started(p.pid)} for p, rid in zip(ps, ("DV1", "DV2"))}
        os.makedirs(os.path.dirname(night.lock_path(DATE, "devin")), exist_ok=True)
        write(night.lock_path(DATE, "devin"), json.dumps({"launch_id": lid, "runs": runs}))
        sent = []

        def kill(pid, sig):
            if not sent:
                sent.append("gone")
                raise ProcessLookupError
            sent.append(pid)
        self.assertEqual(night.stop("devin", DATE, kill=kill, out=lambda *_: None), [ps[1].pid])
        self.assertEqual(sent, ["gone", ps[1].pid])
        self.assertEqual(night.stop("devin", DATE, out=lambda *_: None), [p.pid for p in ps])
        for p in ps:
            self.assertEqual(p.wait(timeout=10), -signal.SIGTERM)


class LauncherPidBeforeAnyWorker(Owner):
    """The launcher's pid is in the lock before any worker; it looks for the stop mark before
    each start; `stop all` writes the mark, signals the launcher, then the workers."""

    def setUp(self):
        super().setUp()
        self.worker = os.path.join(self.tmp, "worker.py")
        write(self.worker, "import time\ntime.sleep(60)\n")
        self.client_home()
        night.make_night_dir(DATE)
        for p in (night.everyday_path(DATE), night.reviewed_path(DATE)):
            write(p, "fixture")
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for d, dirs, files in os.walk(os.path.join(night.night_dir(DATE), "launch")):
            for name in files:
                if name.endswith(".json"):
                    try:
                        lock = json.load(open(os.path.join(d, name)))
                    except ValueError:
                        continue
                    for info in lock.get("runs", {}).values():
                        try:
                            os.killpg(info["pid"], signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            pass

    def command(self, step, date, launch_id=None, delay=None):
        return [sys.executable, "-B", self.worker, "--label", step["id"], "--launch-id", launch_id]

    def gone(self, pid):
        for _ in range(200):
            if not night.process_command(pid):
                return True
            time.sleep(0.02)
        return False

    def test_the_launcher_s_pid_is_in_the_lock_before_any_worker(self):
        seen = []

        def popen(argv, **kw):
            seen.append(night.read_lock(DATE, "codex").get("launcher_pid"))
            return mock.Mock(pid=7000 + len(seen))
        night.go_clients(["codex"], DATE, popen=popen, out=lambda *_: None)
        self.assertEqual(seen[0], os.getpid())

    def test_the_review_s_active_launch_case(self):
        # `stop all` while the launcher is still starting (right after CX1): no further worker starts.
        started = []

        def popen(argv, **kw):
            p = subprocess.Popen(argv[2:] if argv[0] == "caffeinate" else argv, **kw)
            started.append(p)
            return p

        def out(line):
            if line.startswith("CX1 pid "):
                self.signalled = night.stop("all", DATE, out=lambda *_: None)
        with mock.patch.object(night, "command", self.command), \
                self.assertRaisesRegex(SystemExit, "stopped .* after 1 of 6 runs"):
            night.go_clients(["codex"], DATE, popen=popen, out=out)
        self.assertEqual(len(started), 1)
        self.assertEqual(self.signalled, [started[0].pid])
        started[0].wait(timeout=10)
        self.assertEqual(sorted(night.read_lock(DATE, "codex")["runs"]), ["CX1"])
        with self.assertRaisesRegex(SystemExit, "stopped"):
            night.go_clients(["devin"], DATE, popen=popen, out=lambda *_: None)  # stop all: devin too
        self.assertEqual(len(started), 1)

    def test_stop_from_another_process_ends_the_launcher_first(self):
        # A launcher in its own process, slow between starts; `stop all` from here: it ends, and no worker is left.
        script = os.path.join(self.tmp, "launcher.py")
        write(script, f"""import sys, time
sys.path.insert(0, {os.path.join(ROOT, 'harness')!r})
import night
night.ROOT = {self.repo!r}
night.hook_problem = lambda *a, **k: None
night.command = lambda step, date, launch_id=None, delay=None: [sys.executable, "-B", {self.worker!r}, "--label",
                                                               step["id"], "--launch-id", launch_id]
def out(line):
    print(line, flush=True)
    time.sleep(1.0)
night.go_clients(["codex"], {DATE!r}, out=out)
""")
        # Its command line must look like the night's launcher: harness/night.py ... --date <date> ... --go
        shim = os.path.join(self.tmp, "night.py")
        write(shim, open(script).read())
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.Popen([sys.executable, shim, "--date", DATE, "--go", "codex"], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            self.assertTrue(p.stdout.readline().startswith("CX1 pid "))
            lock = night.read_lock(DATE, "codex")
            self.assertEqual(lock["launcher_pid"], p.pid)
            signalled = night.stop("all", DATE, out=lambda *_: None)
            # The launcher ends by itself on the stop mark (exit 1), or on `stop`'s signal to its recorded pid.
            self.assertIn(p.wait(timeout=10), (1, -signal.SIGTERM))
            lock = night.read_lock(DATE, "codex")
            self.assertEqual(sorted(signalled), sorted(info["pid"] for info in lock["runs"].values()))
            for info in lock["runs"].values():
                self.assertTrue(self.gone(info["pid"]))
            self.assertEqual(night.status(DATE, out=lambda *_: None), {"ended": len(lock["runs"])})
            self.assertLess(len(lock["runs"]), 6)
        finally:
            if p.poll() is None:
                p.kill()


class StopMarksBeforeItLooks(Owner):
    """`stop` writes the mark before any lookup, then signals the pids the lock records (since the eighth review it
    no longer waits for the launcher: the mark is the authority, and each run looks for it before every client call)."""

    def setUp(self):
        super().setUp()
        self.worker = os.path.join(self.tmp, "worker.py")
        write(self.worker, "import time\ntime.sleep(60)\n")
        self.client_home()
        night.make_night_dir(DATE)
        for p in (night.everyday_path(DATE), night.reviewed_path(DATE)):
            write(p, "fixture")
        self.procs = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in self.procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    p.kill()
            p.wait(timeout=10)
        for pid, _, cmd in ps_table():
            if self.worker in cmd:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass

    def ours(self):
        """The pids of the stand-in workers of this night still alive."""
        return [pid for pid, _, cmd in ps_table() if self.worker in cmd and f"--launch-id {DATE}-" in cmd]

    def settle(self):
        for _ in range(200):
            if not self.ours():
                return []
            time.sleep(0.02)
        return self.ours()

    def test_the_review_s_race_replay(self):
        # stop-race.log: the launcher creates the lock and starts CX1 right after `stop`'s first lock lookup.
        launcher = os.path.join(self.tmp, "night.py")
        write(launcher, f"""import sys
sys.path.insert(0, {os.path.join(ROOT, 'harness')!r})
import night
night.ROOT = {self.repo!r}
night.hook_problem = lambda *a, **k: None
night.command = lambda step, date, launch_id=None, delay=None: [sys.executable, "-B", {self.worker!r}, "--label",
                                                               step["id"], "--launch-id", launch_id]
print("at-start", flush=True)
input()
def progress(line):
    if line.startswith("CX1 pid "):
        print(line, flush=True)
        input()
night.go_clients(["codex"], {DATE!r}, out=progress)
""")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.Popen([sys.executable, "-B", launcher, "--date", DATE, "--go", "codex"], env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             start_new_session=True)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), "at-start")
        real, released = night.read_lock_any, []

        def observe(day, client):
            value = real(day, client)
            if client == "codex" and not released:
                released.append(True)
                try:
                    p.stdin.write("continue\n")
                    p.stdin.flush()
                except (BrokenPipeError, OSError):
                    return value
                p.stdout.readline()  # `CX1 pid …` (the launcher started it), or nothing (it ended)
            return value
        with mock.patch.object(night, "read_lock_any", side_effect=observe):
            signalled = night.stop("all", DATE, out=lambda *_: None)
        self.assertEqual(self.settle(), [], "a worker of the night survived a stop that returned")
        try:
            p.stdin.write("continue\n")
            p.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        p.wait(timeout=10)
        self.assertEqual(self.settle(), [])
        lock = night.read_lock(DATE, "codex") or {"runs": {}}
        self.assertEqual(sorted(signalled), sorted(info["pid"] for info in lock["runs"].values()))

    def test_stop_writes_the_mark_before_it_looks_anything_up(self):
        seen = []

        def looked(*a, **k):
            seen.append(all(os.path.lexists(night.stop_path(DATE, c)) for c in night.CLIENT_PARTS))
            return None if a else []
        with mock.patch.object(night, "read_lock_any", side_effect=looked), \
                mock.patch.object(night, "read_lock", side_effect=looked):
            night.stop("all", DATE, out=lambda *_: None)
        self.assertTrue(seen)
        self.assertTrue(all(seen), seen)

    def test_the_launcher_starts_nothing_after_the_run_it_was_starting(self):
        # The mark appears while CX1 is being started (between the look before the start and the start itself). Since
        # the eighth review the launcher sends no signal: CX1 is recorded and ends by itself on the mark, before any
        # client call (harness/probe.py, NightStop; StopMarkIsTheAuthority).
        sent, started = [], []

        def popen(argv, **kw):
            started.append(argv)
            C.write_private(night.stop_path(DATE, "codex"), "now\n")
            return mock.Mock(pid=987654)
        with mock.patch.object(night.os, "kill", side_effect=lambda pid, sig: sent.append((pid, sig))), \
                self.assertRaisesRegex(SystemExit, "stopped"):
            night.go_clients(["codex"], DATE, popen=popen, out=lambda *_: None)
        self.assertEqual(len(started), 1)
        self.assertEqual(sent, [])
        self.assertEqual(sorted(night.read_lock(DATE, "codex")["runs"]), ["CX1"])


class StopReadsItsOwnLock(Owner):
    """`stop` writes the mark, reads its own night's lock and signals only what that lock records (the launcher by
    pid and start time, the runs by pid and command line with the lock's exact launch id). The review's case: an
    unrelated `midnight.py --date <same> --go` and a second campaign under another GROUNDTRUTH_CLIENT_HOME survive."""

    def setUp(self):
        super().setUp()
        self.worker = os.path.join(self.tmp, "worker.py")
        write(self.worker, "import time\ntime.sleep(60)\n")
        self.procs = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in self.procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    p.kill()
            p.wait(timeout=10)

    def spawn(self, argv):
        p = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(200):
            if night.process_command(p.pid).endswith(argv[-1]):
                break
            time.sleep(0.02)
        return p

    def campaign(self, name):
        """A campaign: its own <client-home>, night folder, lock (complete, its own launch id) and live CX1 worker."""
        base = os.path.join(self.tmp, name, "groundtruth-clients")
        os.makedirs(base, mode=0o700)
        lid = f"{DATE}-codex-{os.urandom(6).hex()}"
        w = self.spawn([sys.executable, "-B", self.worker, "--label", "CX1", "--launch-id", lid])
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base}):
            os.makedirs(os.path.join(night.night_dir(DATE), "launch"), mode=0o700)
            write(night.lock_path(DATE, "codex"), json.dumps({
                "client": "codex", "date": DATE, "launch_id": lid, "launcher_pid": 1234567, "launcher_started": "never",
                "launcher_command": "never",
                "runs": {"CX1": {"pid": w.pid, "started": night.process_started(w.pid), "delay_s": 0}}}))
        return base, w

    def test_the_review_s_case(self):
        base_a, a = self.campaign("campaign-a")
        base_b, b = self.campaign("campaign-b")
        midnight = os.path.join(self.tmp, "midnight.py")
        write(midnight, "import time\ntime.sleep(60)\n")
        job = self.spawn([sys.executable, "-B", midnight, "--date", DATE, "--go", "codex"])
        other_date = self.spawn([sys.executable, "-B", midnight, "--date", "2099-06-20", "--go", "codex"])
        sent = []

        def only_a(pid, sig):
            sent.append(pid)
            self.assertEqual(pid, a.pid, "a signal to something campaign A did not start")
            os.kill(pid, sig)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base_a}), \
                mock.patch.object(night.os, "killpg", side_effect=AssertionError("a process group signalled")):
            signalled = night.stop("all", DATE, kill=only_a, out=lambda *_: None)
        self.assertEqual((signalled, sent), ([a.pid], [a.pid]))
        self.assertEqual(a.wait(timeout=10), -signal.SIGTERM)
        time.sleep(0.2)
        for p in (b, job, other_date):
            self.assertIsNone(p.poll(), "a process campaign A did not start was ended")
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base_b}):
            self.assertFalse(os.path.lexists(night.stop_path(DATE, "codex")))  # B's night is not stopped either

    def test_the_launcher_is_signalled_only_when_its_pid_has_its_recorded_start_time(self):
        base = os.path.join(self.tmp, "c", "groundtruth-clients")
        os.makedirs(base, mode=0o700)
        launcher = self.spawn([sys.executable, "-B", self.worker, "night.py", "--date", DATE, "--go", "codex"])
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base}):
            os.makedirs(os.path.join(night.night_dir(DATE), "launch"), mode=0o700)
            lock = {"launch_id": f"{DATE}-codex-000000000001", "launcher_pid": launcher.pid, "runs": {},
                    "launcher_command": night.process_command(launcher.pid)}
            for recorded, expected in (("Mon Jan  1 00:00:00 2001", []), (None, []),
                                       (night.process_started(launcher.pid), [launcher.pid])):
                with self.subTest(recorded=recorded):
                    write(night.lock_path(DATE, "codex"), json.dumps(dict(lock, launcher_started=recorded)))
                    killed = []
                    night.stop("codex", DATE, kill=lambda pid, sig: killed.append(pid),
                               out=lambda *_: None)
                    self.assertEqual(killed, expected)
        self.assertIsNone(launcher.poll())  # only recorded, never really signalled here

    def test_nothing_without_the_lock_s_launch_id(self):
        # An empty or unreadable lock (or none): no process is searched for by date, client or pattern.
        self.client_home()
        lid = f"{DATE}-codex-0123456789ab"
        w = self.spawn([sys.executable, "-B", self.worker, "--label", "CX1", "--launch-id", lid])
        os.makedirs(os.path.join(night.night_dir(DATE), "launch"), mode=0o700)
        for lock in (None, "", json.dumps({"runs": {"CX1": {"pid": w.pid}}})):
            with self.subTest(lock=lock):
                if lock is not None:
                    write(night.lock_path(DATE, "codex"), lock)
                self.assertEqual(night.stop("codex", DATE, kill=lambda *a: self.fail("signalled"),
                                            out=lambda *_: None), [])
        self.assertIsNone(w.poll())

    def test_no_search_by_program_name_or_date_is_left(self):
        for gone in ("launchers", "parent_table", "launch_mark", "workers", "process_table", "groups_of"):
            self.assertFalse(hasattr(night, gone), gone)


class StopSignalsOnlyRecordedPids(Owner):
    """Only the pids the night's lock records, each checked by its recorded start time and its command line (label
    and the lock's exact launch id; the launcher: its recorded command line); never a process group; no search for
    the launch id elsewhere (stop.log: a passive `grep` for the id qualified)."""

    def setUp(self):
        super().setUp()
        self.worker = os.path.join(self.tmp, "worker.py")
        write(self.worker, "import time\ntime.sleep(60)\n")
        self.client_home()
        night.make_night_dir(DATE)
        os.mkdir(os.path.join(night.night_dir(DATE), "launch"), 0o700)
        self.procs = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)

    def spawn(self, argv, **kw):
        p = subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        self.procs.append(p)
        for _ in range(200):
            if night.process_command(p.pid).endswith(argv[-1]):
                break
            time.sleep(0.02)
        return p

    def lock(self, runs, **extra):
        lid = f"{DATE}-codex-0123456789ab"
        write(night.lock_path(DATE, "codex"), json.dumps({"launch_id": lid, "launcher_pid": 1234567,
                                                          "launcher_started": "never", "launcher_command": "never",
                                                          "runs": runs, **extra}))
        return lid

    def test_the_review_s_passive_observer_survives(self):
        lid = f"{DATE}-codex-0123456789ab"
        w = self.spawn([sys.executable, "-B", self.worker, "--label", "CX1", "--launch-id", lid])
        observer = self.spawn(["grep", "-F", "--", lid], stdin=subprocess.PIPE)  # reads its stdin: never ends alone
        self.lock({"CX1": {"pid": w.pid, "started": night.process_started(w.pid)}})
        sent, real_kill = [], os.kill

        def deliver(pid, sig):
            sent.append(("pid", pid))
            if pid == w.pid:
                real_kill(pid, sig)

        def group(pgid, sig):
            sent.append(("group", pgid))  # never delivered
        with mock.patch.object(night.os, "kill", side_effect=deliver), \
                mock.patch.object(night.os, "killpg", side_effect=group):
            signalled = night.stop("codex", DATE, out=lambda *_: None)
        self.assertEqual(sent, [("pid", w.pid)])
        self.assertEqual(signalled, [w.pid])
        self.assertEqual(w.wait(timeout=10), -signal.SIGTERM)
        self.assertIsNone(observer.poll())

    def test_a_recorded_pid_is_signalled_only_with_its_recorded_start_time(self):
        w = self.spawn([sys.executable, "-B", self.worker, "--label", "CX1", "--launch-id", f"{DATE}-codex-0123456789ab"])
        for started, expected in (("Mon Jan  1 00:00:00 2001", []), (None, []), (night.process_started(w.pid), [w.pid])):
            with self.subTest(started=started):
                self.lock({"CX1": {"pid": w.pid, "started": started}})
                sent = []
                night.stop("codex", DATE, kill=lambda pid, sig: sent.append(pid), out=lambda *_: None)
                self.assertEqual(sent, expected)
        self.assertIsNone(w.poll())

    def test_the_launcher_is_signalled_only_with_its_recorded_command_line(self):
        launcher = self.spawn([sys.executable, "-B", self.worker, "night.py", "--date", DATE, "--go", "codex"])
        when = night.process_started(launcher.pid)
        for command, expected in (("python3 harness/night.py --date 2099-06-19 --go devin", []),
                                  (night.process_command(launcher.pid), [launcher.pid])):
            with self.subTest(command=command):
                self.lock({}, launcher_pid=launcher.pid, launcher_started=when, launcher_command=command)
                sent = []
                night.stop("codex", DATE, kill=lambda pid, sig: sent.append(pid), out=lambda *_: None)
                self.assertEqual(sent, expected)

    def test_the_launcher_holds_no_signal_back(self):
        # Since the eighth review the stop mark is the authority: no signal is held back around a start any more.
        self.assertFalse(hasattr(night, "HELD"))
        with open(os.path.join(ROOT, "harness", "night.py")) as f:
            self.assertNotIn("pthread_sigmask", f.read())

    def test_a_launched_probe_ends_its_client_with_it(self):
        # `stop` signals the probe's pid alone: the probe ends the client invocation under way with itself.
        script = os.path.join(self.tmp, "launched.py")
        pidfile = os.path.join(self.tmp, "child")
        write(script, f"""import subprocess, sys, shutil
sys.path.insert(0, {os.path.join(ROOT, 'harness')!r})
import probe
probe.shutil.which = lambda name: None  # no caffeinate here
probe.stay_awake_and_stoppable(True)
p = subprocess.Popen([sys.executable, "-B", {self.worker!r}, "client"])
open({pidfile!r}, "w").write(str(p.pid))
try:
    p.wait()
finally:
    p.kill()
""")
        p = self.spawn([sys.executable, "-B", script])
        for _ in range(200):
            if os.path.exists(pidfile) and open(pidfile).read():
                break
            time.sleep(0.02)
        child = int(open(pidfile).read())
        os.kill(p.pid, signal.SIGTERM)
        self.assertEqual(p.wait(timeout=10), 128 + signal.SIGTERM)
        for _ in range(200):
            if not night.process_command(child):
                break
            time.sleep(0.02)
        self.assertEqual(night.process_command(child), "")

    def test_no_search_is_left(self):
        for gone in ("workers", "process_table", "groups_of", "launchers", "launch_mark"):
            self.assertFalse(hasattr(night, gone), gone)
        with open(os.path.join(ROOT, "harness", "night.py")) as f:
            self.assertNotIn("killpg", f.read())


class StopMarkIsTheAuthority(Owner):
    """The stop mark is the authority, signals the fast path. A launched run looks for the mark immediately before
    every client invocation and exits without calling the client once it exists; before its first one it waits for its
    own pid in the lock. `stop` sets the mark, then signals the recorded pids, and never says "no run alive" while a
    lock exists (stop.log, stop-default.log)."""

    def setUp(self):
        super().setUp()
        self.base = self.client_home()
        write(os.path.join(self.base, "codex-cli", "auth.json"), "{}", 0o600)
        night.make_night_dir(DATE)
        for p in (night.everyday_path(DATE), night.reviewed_path(DATE)):
            write(p, "fixture")
        self.calls = os.path.join(self.tmp, "calls")
        self.worker = os.path.join(self.tmp, "worker.py")
        write(self.worker, WORKER)
        self.procs, self.children = [], []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for pid in self.children:
            if self.running(pid):
                os.kill(pid, signal.SIGKILL)
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)
            for f in (p.stdin, p.stdout, p.stderr):
                f.close()

    def running(self, pid):
        return self.worker in night.process_command(pid)

    def client_calls(self):
        try:
            with open(self.calls) as f:
                return [json.loads(x) for x in f if x.strip()]
        except FileNotFoundError:
            return []

    def held_launcher(self):
        script = os.path.join(self.tmp, "launcher.py")
        write(script, LAUNCHER)
        env = dict(os.environ, HARNESS=os.path.join(ROOT, "harness"), FIXTURE_REPO=self.repo, DAY=DATE,
                   WORKER=self.worker, CALLS=self.calls, OUT=os.path.join(self.repo, "results", f"own-clients-{DATE}"),
                   PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.Popen([sys.executable, "-B", script], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(p)
        line = p.stdout.readline().strip()
        self.assertTrue(line.startswith("CHILD "), line + p.stderr.read() if p.poll() is not None else line)
        child = int(line.split()[1])
        self.children.append(child)
        return p, child

    def release(self, p):
        try:
            p.stdin.write("go on\n")
            p.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def console(self):
        with open(os.path.join(self.repo, "results", f"own-clients-{DATE}", "logs", "CX1.log")) as f:
            return f.read()

    def ended(self, pid, within=15.0):
        end = time.monotonic() + within
        while time.monotonic() < end:
            if not self.running(pid):
                return True
            time.sleep(0.05)
        return False

    def test_the_review_s_held_launcher_replay(self):
        # stop-default.log: the launcher is held after starting CX1 and before recording its pid; `stop` returns.
        # Signals are delivered only to the launcher (the lock records no run yet). The run makes no client call.
        launcher, child = self.held_launcher()
        lines, sent = [], []

        def kill(pid, sig):
            self.assertIn(pid, (launcher.pid, child))
            sent.append(pid)
            os.kill(pid, sig)
        night.stop("all", DATE, kill=kill, out=lines.append)
        self.assertTrue(self.ended(child), "the run outlived the stop")
        self.assertEqual(self.client_calls(), [], "a client call after `stop`")
        self.assertIn("CX1: the night's stop mark is set: no client call", self.console())  # ended by the mark
        self.assertEqual(sent, [launcher.pid])
        self.assertEqual(launcher.wait(timeout=10), -signal.SIGTERM)
        self.assertIn("codex: stop mark set; 1 recorded process signalled; a run not yet recorded stops before its "
                      "next client call", lines)
        self.assertFalse(any("no run alive" in x for x in lines), lines)

    def test_the_launcher_records_the_run_after_stop_returned(self):
        # The same replay, but the launcher survives the stop (its signal not delivered) and records CX1 afterwards:
        # the run, now recorded, finds the mark before its first client call.
        launcher, child = self.held_launcher()
        lines = []
        night.stop("all", DATE, kill=lambda pid, sig: None, out=lines.append)
        self.release(launcher)
        self.assertTrue(self.ended(child), "the run outlived the stop")
        self.assertEqual(self.client_calls(), [], "a client call after `stop`")
        self.assertIn("CX1: the night's stop mark is set: no client call", self.console())  # ended by the mark
        launcher.wait(timeout=10)
        self.assertEqual(sorted(night.read_lock(DATE, "codex")["runs"]), ["CX1"])
        self.assertFalse(any("no run alive" in x for x in lines), lines)

    def test_control_without_stop_the_same_run_calls_its_client(self):
        # The fixture can see a call: released with no stop, the recorded run reaches its client.
        launcher, child = self.held_launcher()
        self.release(launcher)
        self.assertEqual(launcher.wait(timeout=10), 0)
        end = time.monotonic() + 15
        while not self.client_calls() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(self.client_calls())

    def launched_probe(self, mark_at):
        """The probe in this process, as a launched run whose pid the lock records; the stand-in client sets the stop
        mark during invocation number `mark_at` (and answers it as usual). Returns the invocations and the probe's
        exit."""
        lid = f"{DATE}-codex-0123456789ab"
        os.makedirs(os.path.join(night.night_dir(DATE), "launch"), mode=0o700, exist_ok=True)
        write(night.lock_path(DATE, "codex"), json.dumps({"launch_id": lid, "runs": {"CX1": {"pid": os.getpid()}}}))
        calls = []

        def standin(argv, env, cwd, stdin, timeout):
            calls.append(argv)
            if len(calls) == mark_at:
                C.write_private(night.stop_path(DATE, "codex"), "now\n")
            if "--version" in argv:
                return 0, "codex-cli 0.0.0", ""
            if "status" in argv:
                return 0, "Logged in using ChatGPT", ""
            return 1, "", "stand-in"
        with mock.patch.object(C, "_run", side_effect=standin), mock.patch.object(probe, "RETRY_WAIT", 0), \
                mock.patch.object(probe, "stay_awake_and_stoppable"), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            probe.main(["--harness", "codex", "--model", MODEL, "--label", "CX1", "--ages", "2.5m", "--words", "20",
                        "--replicas", "1", "--out", os.path.join(self.repo, "results", "x"), "--launch-id", lid])
        return calls, str(e.exception.code)

    def test_the_mark_is_looked_for_before_every_client_invocation(self):
        # The mark set during the status call, the version call, then the first priming (which fails and would be
        # tried again): no invocation after it.
        for mark_at in (1, 2, 3):
            with self.subTest(mark_at=mark_at):
                if os.path.lexists(night.stop_path(DATE, "codex")):
                    os.remove(night.stop_path(DATE, "codex"))
                calls, why = self.launched_probe(mark_at)
                self.assertEqual(len(calls), mark_at)
                self.assertIn("stop mark is set: no client call", why)

    def test_a_run_waits_for_its_record_and_exits_without_it(self):
        lid = f"{DATE}-codex-0123456789ab"
        os.makedirs(os.path.join(night.night_dir(DATE), "launch"), mode=0o700, exist_ok=True)
        gate = probe.NightStop(self.base, lid, "CX1", "codex")
        with self.assertRaisesRegex(SystemExit, "not in the launch's lock"):
            gate.wait_recorded(0.2)  # no lock
        for runs in ({}, {"CX1": {"pid": os.getpid() + 1}}, {"CX2": {"pid": os.getpid()}}):
            write(night.lock_path(DATE, "codex"), json.dumps({"launch_id": lid, "runs": runs}))
            with self.assertRaisesRegex(SystemExit, "not in the launch's lock"):
                gate.wait_recorded(0.2)
        other = {"launch_id": lid[:-1] + "c", "runs": {"CX1": {"pid": os.getpid()}}}  # another launch's lock
        write(night.lock_path(DATE, "codex"), json.dumps(other))
        with self.assertRaisesRegex(SystemExit, "not in the launch's lock"):
            gate.wait_recorded(0.2)
        write(night.lock_path(DATE, "codex"), json.dumps({"launch_id": lid, "runs": {"CX1": {"pid": os.getpid()}}}))
        gate.wait_recorded(0.2)  # recorded: goes on
        C.write_private(night.stop_path(DATE, "codex"), "now\n")
        with self.assertRaisesRegex(SystemExit, "stop mark is set"):
            gate.wait_recorded(5)
        with self.assertRaisesRegex(SystemExit, "is not a launch of codex"):
            probe.NightStop(self.base, f"{DATE}-devin-0123456789ab", "CX1", "codex")

    def test_stop_s_words(self):
        lines = []
        night.stop("all", DATE, out=lines.append)
        self.assertEqual(lines, ["codex: stop mark set; not launched: nothing to signal",
                                 "devin: stop mark set; not launched: nothing to signal"])
        write(night.lock_path(DATE, "codex"), json.dumps({"launch_id": f"{DATE}-codex-0123456789ab", "runs": {}}))
        lines = []
        night.stop("codex", DATE, out=lines.append)
        self.assertEqual(lines, ["codex: stop mark set; 0 recorded processes signalled; a run not yet recorded stops "
                                 "before its next client call"])

    def test_the_held_signals_are_gone(self):
        self.assertFalse(hasattr(night, "HELD"))
        with open(os.path.join(ROOT, "harness", "night.py")) as f:
            self.assertNotIn("sigmask", f.read())


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
