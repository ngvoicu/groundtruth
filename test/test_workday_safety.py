"""The working-day runner's safety rules (harness/workday.py, harness/workday_arms.py, harness/scan_secrets.py): the
dollar ceiling held during the day, nothing dispatched from 20:30, the secret scan from the run's own credentials only
and before anything is copied into results/, the public filter, a provider's failure as a failed step, and Pi loading
only the run's pinned packages. Each test is a case the review found. Nothing here sends a model request, touches the
network, or reads the owner's ~/.pi, ~/.claude or ~/.codex.

    python3 -m unittest discover -s test -p "test_workday_safety.py"
"""
import argparse
import contextlib
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "harness"))
sys.path.insert(0, HERE)
import day as D  # noqa: E402
import handoff as H  # noqa: E402
import scan_secrets as SS  # noqa: E402
import workday as W  # noqa: E402
import workday_arms as WA  # noqa: E402
from test_workday import ASTRA, DAY1, LUNA, RUN1, SMOKE, at, run1_prices, snap  # noqa: E402

SCAN = os.path.join(REPO, "harness", "scan_secrets.py")


def rows(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


class Steps:
    """A stand-in session: every step it is given is sent, and costs `usd` (what the priced spend then reads)."""
    sent = []
    spent = [0.0]
    usd = 0.30
    aborted = []

    def __init__(self, arm, name, model, env, arm_dir, run_dir, pi, thinking, say=print, day=None):
        self.arm, self.name, self.compactions = arm, name, []

    def step(self, kind, text):
        Steps.sent.append((self.arm, self.name, kind))
        Steps.spent[0] += Steps.usd
        return None, "ok", True

    def context(self):
        return {"context": 1000}

    def abort(self):
        Steps.aborted.append(self)

    def close(self):
        pass


def a_day(wd, clock, ceiling=None, spend=None, session_class=Steps, start="10:00", now0=None, private=None):
    sched = W.schedule(SMOKE, start, now=now0 or at(9, 59))
    os.makedirs(os.path.join(wd, "A", "records"), exist_ok=True)
    os.makedirs(os.path.join(wd, "A", "agent"), exist_ok=True)
    open(os.path.join(wd, "A", "agent", "settings.json"), "w").write("{}")
    records = {"A": {"settings_sha256": WA.sha256_file(os.path.join(wd, "A", "agent", "settings.json"))}}
    return W.Day(SMOKE, sched, wd, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "openai-api", {"pi": "/tmp/pi"},
                 {"GT_KEY": "k"}, None, records, day=D.Day(sched["t0"], now=clock), session_class=session_class,
                 clock=clock, sleep=lambda s: None, ceiling_usd=ceiling, spend=spend, private=private)


# --- 1. the dollar ceiling stops a running day ------------------------------------------------------------------------

class Ceiling(unittest.TestCase):
    def test_nan_inf_zero_and_a_negative_ceiling_are_refused(self):
        est = {"ceiling": 0.18, "expected": 0.18, "per_arm": {}}
        for bad in ("nan", "inf", "-inf", "0", "-5", "NaN"):
            with self.assertRaises(SystemExit, msg=bad):
                W.parser().parse_args(["--scenario", "x", "--route", "openai-api", "--model", "m", "--go",
                                       "--ceiling-usd", bad])
            self.assertFalse(W.guard_ceiling("openai-api", float(bad), est, go=True)[1], bad)
        self.assertEqual(W.parser().parse_args(["--scenario", "x", "--route", "openai-api", "--model", "m", "--go",
                                                "--ceiling-usd", "45"]).ceiling_usd, 45.0)
        with tempfile.TemporaryDirectory() as wd, self.assertRaises(SystemExit):
            a_day(wd, lambda: at(10, 0), ceiling=float("nan"))

    def test_the_day_stops_at_the_ceiling_recorded_as_a_stop_with_no_further_sends(self):
        Steps.sent, Steps.spent, Steps.aborted = [], [0.0], []
        clock = [at(9, 59)]
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, lambda: clock[0], ceiling=1.00, spend=lambda: Steps.spent[0])
            d.sleep = lambda s: clock.__setitem__(0, clock[0] + s)
            d.run_arm("A")
            got = rows(os.path.join(wd, "A", "records", "steps.jsonl"))
        # $0.30 a step: sent at 0.00, 0.30, 0.60 and 0.90, all below $1; at 1.20 nothing more is sent
        self.assertEqual(len(Steps.sent), 4)
        self.assertIn("ceiling", d.stop_reason)
        self.assertEqual([r["id"] for r in got if "skipped" not in r], ["b1-01", "s-01", "b1-02", "b1-04"])
        self.assertTrue(all(r["skipped"] == "the day stopped at its dollar ceiling" for r in got if "skipped" in r))
        self.assertEqual(len(got), len(SMOKE["steps"]))

    def test_spend_between_steps_stops_the_day_and_unpriced_spend_too(self):
        with tempfile.TemporaryDirectory() as wd:
            spent = [0.2]
            d = a_day(wd, lambda: at(10, 0), ceiling=1.00, spend=lambda: spent[0])
            d.sleep = lambda s: spent.__setitem__(0, spent[0] + 0.5)     # a keeper's refreshes while idle
            d.spend_poll()
            self.assertIn("reaches --ceiling-usd", d.stop_reason)
        with tempfile.TemporaryDirectory() as wd:
            def broken():
                raise SystemExit("no cache_write price")
            d = a_day(wd, lambda: at(10, 0), ceiling=1.00, spend=broken)
            self.assertIsNotNone(d.admit())
            self.assertIn("could not be priced", d.stop_reason)

    def test_the_spend_so_far_is_priced_as_the_report_prices_it(self):
        with tempfile.TemporaryDirectory() as wd:
            for sub in ("records", "agent"):
                os.makedirs(os.path.join(wd, "K", sub))
            for f in ("main-recorder.jsonl", "side-recorder.jsonl", "main-events.jsonl", "side-events.jsonl"):
                shutil.copy(os.path.join(RUN1, "K", f), os.path.join(wd, "K", "records", f))
            shutil.copy(os.path.join(RUN1, "K", "cache-keeper.jsonl"), os.path.join(wd, "K", "agent"))
            usd = W.priced_spend(wd, ["K"], DAY1, ASTRA, "openai-api", run1_prices())
        self.assertAlmostEqual(usd, 7.394934, places=4)          # run 1's K, as its run.json has it

    def test_a_client_s_own_compaction_of_unknown_cost_does_not_stop_the_count(self):
        with tempfile.TemporaryDirectory() as wd:
            rec = os.path.join(wd, "C", "records")
            os.makedirs(rec)
            t = at(10, 0)
            with open(os.path.join(rec, "main-recorder.jsonl"), "w") as f:
                f.write(json.dumps({"t": WA.iso_ms(t), "ev": "request", "model": "gpt-6-luna"}) + "\n")
                f.write(json.dumps({"t": WA.iso_ms(t + 5), "ev": "answer", "type": "response.completed",
                                    "usage": {"input_tokens": 100000, "output_tokens": 0,
                                              "input_tokens_details": {"cached_tokens": 0}}}) + "\n")
            with open(os.path.join(rec, "main-events.jsonl"), "w") as f:
                f.write(json.dumps({"at": t + 60, "type": "native_compaction", "client": "codex", "reason": "codex",
                                    "tokensBefore": None, "usage": None}) + "\n")
            usd = W.priced_spend(wd, ["C"], SMOKE, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "openai-api",
                                 snap([LUNA]))
        self.assertAlmostEqual(usd, 0.01, places=6)       # 100,000 uncached tokens at $0.10 a million


# --- 2. nothing is dispatched at or after 20:30 -----------------------------------------------------------------------

class FakePi:
    """Pi in RPC mode as a stand-in process: every command written is kept; a prompt is answered with `turn`."""

    def __init__(self, turn=None):
        self.written = []
        self.turn = turn or []
        r, w = os.pipe()
        self.stdout = os.fdopen(r, "rb")
        self._out = os.fdopen(w, "wb", buffering=0)
        me = self

        class In:
            def write(self, b):
                cmd = json.loads(b.decode())
                me.written.append(cmd)
                if "id" not in cmd:
                    return
                answer = [{"type": "response", "id": cmd["id"], "command": cmd["type"], "success": True,
                           "data": {}}]
                for ev in answer + (me.turn if cmd["type"] == "prompt" else []):
                    me._out.write((json.dumps(ev) + "\n").encode())

            def flush(self):
                pass

            def close(self):
                me._out.close()
        self.stdin = In()

    def __call__(self, argv, **k):
        return self

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass


def pi_session(root, fake, day=None):
    d = os.path.join(root, "A")
    for sub in ("records", "sessions", "work"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    return WA.PiSession("A", "main", "openai/gpt-6-luna", {}, d, root, "/tmp/pi", "medium", say=lambda *a: None,
                        day=day, popen=fake)


class TheDaysEnd(unittest.TestCase):
    def test_the_gate_reads_the_time_when_the_command_is_written_not_before(self):
        """20:29:54: the day's check passes (6 s left); by the time the prompt would be written it is 20:30:01."""
        reads = [at(20, 29, 54), at(20, 29, 54)]
        clock = lambda: reads.pop(0) if reads else at(20, 30, 1)  # noqa: E731
        fake = FakePi()
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, clock, session_class=lambda *a, **k: pi_session(wd, fake, k.get("day")),
                      start="20:00", now0=at(19, 0))
            d.sched = dict(d.sched, end=at(20, 30))
            sess = d.open_session("A", "main")
            d.send("A", sess, SMOKE["steps"][0], os.path.join(wd, "A", "records", "steps.jsonl"))
            sess.close()
            got = rows(os.path.join(wd, "A", "records", "steps.jsonl"))
        self.assertEqual([c for c in fake.written if c.get("type") == "prompt"], [])
        self.assertEqual(len(got), 1)
        self.assertIn("day's end", got[0]["skipped"])
        self.assertNotIn("t_sent", got[0])

    def test_pi_writes_no_prompt_past_the_end_whatever_was_checked_before(self):
        clock = [at(20, 29, 54)]
        day = D.Day(at(10, 0), now=lambda: clock[0])
        fake = FakePi()
        with tempfile.TemporaryDirectory() as wd:
            sess = pi_session(wd, fake, day)
            self.assertTrue(day.may_send())          # what a caller saw at 20:29:54
            clock[0] = at(20, 30, 0)
            with self.assertRaises(WA.NotSent):
                sess.step("message", "Read the README.")
            with self.assertRaises(WA.NotSent):
                sess.step("compact", None)
            sess.close()
        self.assertEqual(fake.written, [])

    def test_the_vendor_s_client_is_not_started_past_the_end(self):
        clock = [at(20, 30, 1)]
        started = []
        with tempfile.TemporaryDirectory() as wd:
            d = os.path.join(wd, "C")
            for sub in ("records", "work", "state"):
                os.makedirs(os.path.join(d, sub))
            s = WA.ClaudeCodeSession("C", "main", "claude-opus-5-5", {}, d, wd, "/tmp/claude", "medium",
                                     say=lambda *a: None, day=D.Day(at(10, 0), now=lambda: clock[0]),
                                     popen=lambda *a, **k: started.append(a), probe=lambda p: None,
                                     clock=lambda: clock[0])
            with self.assertRaises(WA.NotSent):
                s.step("message", "hello")
            s.close()
        self.assertEqual(started, [])

    def test_the_watchdog_aborts_a_session_that_opens_after_its_sweep(self):
        Steps.aborted = []
        clock = [at(20, 30, 0)]
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, lambda: clock[0], start="20:00", now0=at(19, 0))
            d.sched = dict(d.sched, end=at(20, 30))
            d.stop_at_end()                              # the sweep, with no session open yet
            late = d.open_session("A", "main")
        self.assertEqual(Steps.aborted, [late])

    def test_an_aborted_pi_session_never_writes_another_prompt(self):
        fake = FakePi()
        with tempfile.TemporaryDirectory() as wd:
            sess = pi_session(wd, fake, D.Day(at(10, 0), now=lambda: at(12, 0)))
            sess.abort()
            with self.assertRaises(WA.NotSent):
                sess.step("message", "one more")
            sess.close()
        self.assertEqual([c["type"] for c in fake.written], ["abort"])


# --- 3. the scan never touches ~/.pi -----------------------------------------------------------------------------------

def scan_env(home, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCAN_", "GIT_")) and k not in
           ("CACHE_PROBE_KEY", "META_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "GROUNDTRUTH_CLIENT_HOME")}
    gone = os.path.join(home, "gone")
    env.update(HOME=home, SCAN_KEYS_FILE=gone, SCAN_CONFIG=gone, SCAN_LOGINS=gone + "/*.json",
               SCAN_FINGERPRINTS=gone + "/f.json")
    env.update(extra)
    return env


class ScanNoPi(unittest.TestCase):
    VALUE = "proxyvalue" + "Z9" * 8

    def test_no_default_file_under_dot_pi_is_read(self):
        # HOME is a folder of the test's own: its .pi holds a value the scanned file carries
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, ".pi", "agent"))
            with open(os.path.join(home, ".pi", "agent", "cliproxyapi.json"), "w") as f:
                json.dump({"api-keys": [self.VALUE]}, f)
            run = os.path.join(home, "run")
            os.makedirs(run)
            with open(os.path.join(run, "a.json"), "w") as f:
                json.dump({"note": self.VALUE}, f)
            r = subprocess.run([sys.executable, SCAN, run], capture_output=True, text=True, env=scan_env(home))
        self.assertNotIn("client key file", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_run_s_scan_takes_its_secrets_from_its_own_credential_files_only(self):
        with tempfile.TemporaryDirectory() as home:
            g = os.path.join(home, "g")
            os.makedirs(g)
            with open(os.path.join(g, "keys.env"), "w") as f:
                f.write(f"OPENAI_API_KEY={self.VALUE}\n")
            run = os.path.join(home, "run")
            os.makedirs(run)
            other = "envvalue" + "Q7" * 8
            with open(os.path.join(run, "a.json"), "w") as f:
                json.dump({"note": other}, f)
            env = scan_env(home, CACHE_PROBE_KEY=other)
            r = subprocess.run([sys.executable, SCAN, "--credentials", os.path.join(g, "keys.env"), run],
                               capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stdout)      # the shell's variable is not the run's credential
            with open(os.path.join(run, "a.json"), "w") as f:
                json.dump({"note": self.VALUE}, f)
            r = subprocess.run([sys.executable, SCAN, "--credentials", os.path.join(g, "keys.env"), run],
                               capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("the run's credential file keys.env, OPENAI_API_KEY", r.stdout)
        self.assertNotIn(self.VALUE, r.stdout + r.stderr)

    def test_the_runner_hands_the_scan_the_run_s_credential_files_only(self):
        seen = {}

        def runner(argv, **k):
            seen["argv"], seen["env"] = argv, k["env"]
            return subprocess.CompletedProcess(argv, 0, "", "")
        with tempfile.TemporaryDirectory() as g:
            W.scan("/tmp/x", g, "openai-api", runner=runner)
            self.assertEqual(seen["argv"][2:], ["--credentials", os.path.join(g, "keys.env"), "/tmp/x"])
            W.scan("/tmp/x", g, "claude-subscription", runner=runner)
            self.assertEqual(seen["argv"][3], os.path.join(g, "claude-code", "oauth-token"))
        self.assertFalse(any(k.startswith("SCAN_") for k in seen["env"]))


# --- 4. scan before copying, and the public filter ---------------------------------------------------------------------

def a_run(root, text):
    wd, g = os.path.join(root, "work"), os.path.join(root, "g")
    os.makedirs(os.path.join(wd, "A", "records"))
    os.makedirs(g, mode=0o700)
    with open(os.path.join(wd, "manifest.json"), "w") as f:
        json.dump({"id": "r"}, f)
    with open(os.path.join(wd, "A", "records", "steps.jsonl"), "w") as f:
        f.write(json.dumps({"id": "b1-01", "answer": text}) + "\n")
    dest = os.path.join(root, "results", "r")
    return wd, g, {"results": dest, "run_id": "2026-12-02-openai-api-m"}


def tree(root):
    """Every file under `root`: its content's hash and its time."""
    return {p: (WA.sha256_file(p), os.stat(p).st_mtime_ns)
            for p in (os.path.join(d, n) for d, _, names in os.walk(root) for n in names)}


class ScanBeforeCopy(unittest.TestCase):
    def test_a_finding_stops_the_copy_and_is_named_privately(self):
        with tempfile.TemporaryDirectory() as root:
            wd, g, plan = a_run(root, "fine")
            os.makedirs(plan["results"])
            open(os.path.join(plan["results"], "manifest.json"), "w").write("{}")   # the early copy
            seen = []

            def scanner(folder, g_, route):
                seen.append((folder, sorted(os.listdir(plan["results"]))))
                return False, f"{folder}/A/steps.jsonl: something shaped like a token"
            self.assertFalse(W.publish(wd, plan, {"A": {}}, g, "openai-api", scanner=scanner))
            self.assertEqual(seen, [(os.path.join(wd, "public"), ["manifest.json"])])   # scanned before any copy
            self.assertFalse(os.path.exists(plan["results"]))           # nothing published, the early copy taken back
            private = os.path.join(g, "workday", plan["run_id"], "scan-findings.txt")
            self.assertEqual(os.stat(private).st_mode & 0o777, 0o600)
            with open(private) as f:
                self.assertIn("A/steps.jsonl", f.read())

    def test_the_real_scan_on_the_run_s_key_then_clean_copies(self):
        key = "sk-" + "k3Y" * 10
        with tempfile.TemporaryDirectory() as root:
            wd, g, plan = a_run(root, f"the key is {key}")
            with open(os.path.join(g, "keys.env"), "w") as f:
                f.write(f"OPENAI_API_KEY={key}\n")
            self.assertFalse(W.publish(wd, plan, {"A": {}}, g, "openai-api"))
            self.assertFalse(os.path.exists(plan["results"]))
            with open(os.path.join(wd, "A", "records", "steps.jsonl"), "w") as f:
                f.write(json.dumps({"id": "b1-01", "answer": "done"}) + "\n")
            self.assertTrue(W.publish(wd, plan, {"A": {}}, g, "openai-api"))
            self.assertEqual(sorted(os.listdir(plan["results"])), ["A", "manifest.json"])

    def test_an_e_mail_address_is_cut_as_the_scan_would_find_it(self):
        author, other = "alice.dev" + "@example.test", "git-author" + "@sample.invalid"   # in parts: this file is scanned
        for text, public in (
                (f"Author: Alice <{author}>", "Author: Alice <<email>>"),
                (f"by {author}, {other}.", "by <email>, <email>."),
                (f"log:\n{author}\tfix", "log:\n<email>\tfix"),
                ("jos\u00e9" + "@example.test wrote it", "<email> wrote it"),
                ("one\n" + "@example.test", "one\n<email>")):       # written as \\n@..., an address to the scan
            with self.subTest(text=text):
                line = WA.public_line(json.dumps({"answer": text}))
                self.assertEqual(json.loads(line), {"answer": public})
                self.assertFalse(bool(SS.EMAIL.search(line)))
        for text in ("npm:@earendil-works/pi-coding-agent@1.11.0", "add\n@earendil-works/pi-coding-agent",
                     "r-cmp-1@after-b1-04", "foo@1.2.3", "provimux@v8.1.20-pmx.1", "claude-opus-5-6",
                     "https://registry.npmjs.org/@earendil-works/pi-coding-agent"):
            with self.subTest(text=text):
                line = json.dumps({"id": text, "answer": text})
                self.assertEqual(WA.public_line(line), line)

    def test_a_held_day_is_published_again_from_its_raw_files(self):
        author = "alice.dev" + "@example.test"
        kept = "npm:@earendil-works/pi-coding-agent@1.11.0 after r-cmp-1@after-b1-04"
        run = "2026-12-02-claude-subscription-m"
        with tempfile.TemporaryDirectory() as root:
            wd, g, _ = a_run(root, f"Author: Alice <{author}>\n{kept}")
            with open(os.path.join(wd, "manifest.json"), "w") as f:
                json.dump({"id": run, "route": {"id": "claude-subscription"}, "scenario": {"id": "working-day"},
                           "arms": [{"id": "A"}, {"id": "C"}]}, f)      # C never built: no folder of its own
            with open(os.path.join(wd, "day.log"), "w") as f:
                f.write(f"[A] committed as {author}\n")
            W.private_write_row(W.ledger_path(g), {"run": run, "workdir": wd})

            before, results = tree(wd), os.path.join(root, "results")
            with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), mock.patch.object(W, "RESULTS", results), \
                    mock.patch.object(W, "report") as report:
                with self.assertRaisesRegex(SystemExit, "credential files"):
                    W.main(["publish", run])
                os.makedirs(os.path.join(g, "claude-code"))
                with open(os.path.join(g, "claude-code", "oauth-token"), "w") as f:
                    f.write("made-up-" + "t0ken" * 5)
                with mock.patch.object(WA, "EMAIL_IN_TEXT", re.compile("(?!)")):    # the filter as it was: held
                    with self.assertRaisesRegex(SystemExit, "held by the secret scan"):
                        W.main(["publish", run])
                self.assertFalse(os.path.exists(os.path.join(results, run)))
                report.assert_not_called()
                public = os.path.join(results, run)
                for which in (run, wd):
                    W.main(["publish", which])
                    report.assert_called_with(public)
                published = tree(public)
                with mock.patch.object(WA, "EMAIL_IN_TEXT", re.compile("(?!)")):
                    with self.assertRaisesRegex(SystemExit, "held by the secret scan"):
                        W.main(["publish", run])
                self.assertEqual(tree(public), published)       # held again: what was published stays
                with self.assertRaisesRegex(SystemExit, "the run id or its work folder"):
                    W.main(["publish", public])                 # the published folder is no work folder
                self.assertEqual(tree(public), published)
            self.assertEqual(sorted(os.listdir(public)), ["A", "day.log", "manifest.json"])
            with open(os.path.join(public, "A", "steps.jsonl")) as f:
                self.assertEqual(json.loads(f.read()), {"id": "b1-01", "answer": f"Author: Alice <<email>>\n{kept}"})
            self.assertEqual(W.scan(public, g, "claude-subscription")[0], True)
            shutil.rmtree(os.path.join(wd, "public"))
            self.assertEqual(tree(wd), before)

    def test_a_pilot_and_a_day_that_never_started_are_not_published(self):
        for run, steps, refusal in (("2026-12-02-codex-subscription-m-pilot", True, "a pilot is never published"),
                                    ("2026-12-02-codex-subscription-m", False, "the run id or its work folder")):
            with self.subTest(run=run), tempfile.TemporaryDirectory() as root:
                wd, g, _ = a_run(root, "fine")
                with open(os.path.join(wd, "manifest.json"), "w") as f:
                    json.dump({"id": run, "route": {"id": "codex-subscription"}, "scenario": {"id": "working-day"},
                               "arms": [{"id": "A"}]}, f)
                if not steps:
                    os.remove(os.path.join(wd, "A", "records", "steps.jsonl"))
                before = tree(root)
                with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), \
                        mock.patch.object(W, "RESULTS", os.path.join(root, "results")), \
                        self.assertRaisesRegex(SystemExit, refusal):
                    W.main(["publish", wd])
                self.assertEqual(tree(root), before)

    def test_home_paths_and_quota_figures_are_dropped_wherever_they_are(self):
        home = os.path.expanduser("~")
        other = "/" + "Users" + "/someone"          # built here, so that this file holds no home folder path
        tool = {"type": "tool_execution_end", "result": {"content": [
            {"type": "text", "text": f"cat: {home}/notes.txt and {other}/x: no such file"}]}}
        refusal = {"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage":
                   '429 {"error": "limit"} x-ratelimit-remaining-tokens: 0; anthropic-ratelimit-unified-7d-utilization'
                   '=0.93; you have used 93% of your weekly limit', "rate_limit_info": {"utilization": 0.93}}}
        header = {"ev": "response", "limit_headers": {"x-quota-remaining": "7", "x-ratelimit-limit-requests": "5000",
                                                      "retry-after": "3"}}
        settings = {"quietStartup": True, "cacheKeeper": {"utilization": 0.5, "x-quota-week": 3}}
        for d in (tool, refusal, header, settings):
            out = WA.public_line(json.dumps(d))
            self.assertNotIn(home, out)
            self.assertNotIn(other, out)
            # every figure goes; a field of the quota goes whole (in a text, its name may stay, its value is cut)
            for gone in ("0.93", "93%", "5000", '"x-quota-', '"x-ratelimit-', '"rate_limit_info"', '"utilization"',
                         "tokens: 0"):
                self.assertNotIn(gone, out, (gone, out))
        self.assertEqual(json.loads(WA.public_line(json.dumps(header)))["limit_headers"], {})
        self.assertIn("429", WA.public_line(json.dumps(refusal)))
        self.assertEqual(WA.public_text("plain /tmp/groundtruth-workday/r/A/work"),
                         "plain /tmp/groundtruth-workday/r/A/work")
        with tempfile.TemporaryDirectory() as wd:
            src = os.path.join(wd, "settings.json")
            with open(src, "w") as f:
                json.dump(settings, f)
            WA.copy_text_public(src, os.path.join(wd, "out.json"))
            with open(os.path.join(wd, "out.json")) as f:
                self.assertEqual(json.load(f), {"quietStartup": True, "cacheKeeper": {}})


# --- 5. a provider's failure is a failed step --------------------------------------------------------------------------

class ProviderFailure(unittest.TestCase):
    TURN = [{"type": "agent_start"},
            {"type": "message_end", "message": {"role": "assistant", "content": [], "stopReason": "error",
                                                "errorMessage": "429 Too Many Requests: rate limited, retry later"}},
            {"type": "agent_settled"}]

    def test_a_429_then_agent_settled_is_a_failed_step(self):
        fake = FakePi(self.TURN)
        with tempfile.TemporaryDirectory() as wd:
            sess = pi_session(wd, fake, D.Day(at(10, 0), now=lambda: at(12, 0)))
            first, answer, ok = sess.step("message", "Read the README.")
            sess.close()
        self.assertFalse(ok)
        self.assertIn("429 Too Many Requests", answer)
        self.assertIn("429 Too Many Requests", sess.last_error)

    def test_a_retry_that_succeeds_is_not_a_failure(self):
        turn = self.TURN[:2] + [{"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                                                    "content": [{"type": "text", "text": "done"}]}},
                                {"type": "agent_settled"}]
        fake = FakePi(turn)
        with tempfile.TemporaryDirectory() as wd:
            sess = pi_session(wd, fake, D.Day(at(10, 0), now=lambda: at(12, 0)))
            _, answer, ok = sess.step("message", "Read the README.")
            sess.close()
        self.assertTrue(ok)
        self.assertEqual(answer, "done")

    def test_the_runner_records_it_failed_and_the_report_makes_the_arm_partial(self):
        import workday_report as WR
        fakes = []

        def make(*a, **k):
            fakes.append(FakePi(self.TURN))
            s = pi_session(os.path.dirname(a[4]), fakes[-1], k.get("day"))
            s.context = lambda: {"context": None}
            return s
        clock = [at(9, 59)]
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, lambda: clock[0], session_class=make)
            d.sleep = lambda s: clock.__setitem__(0, clock[0] + s)
            d.run_arm("A")
            raw = rows(os.path.join(wd, "A", "records", "steps.jsonl"))
        sent = [r for r in raw if r.get("kind") == "msg"]
        self.assertTrue(len(sent) > 2 and all(r["ok"] is False for r in sent))
        # in public its category and status only (the provider's words are kept privately, see
        # test_workday_ceiling_and_scrub)
        self.assertTrue(all(r["error"] == "rate_limited (HTTP 429)" and r["answer"] == "" for r in sent))
        man = {"id": "A", "profile": "A", "label": "A", "variant_of": None, "status": "started", "reason": None,
               "evidence": None, "client": {"name": "pi", "version": "1"}, "packages": [], "through": "direct",
               "settings": {}, "settings_changed": [], "extension_log": None, "stopped": None,
               "sessions": [{"session": "main", "model": "gpt-6-luna", "entry": "openai/gpt-6-luna"},
                            {"session": "side", "model": "gpt-6-luna", "entry": "openai/gpt-6-luna"}]}
        with tempfile.TemporaryDirectory() as run:
            os.makedirs(os.path.join(run, "A"))
            with open(os.path.join(run, "A", "steps.jsonl"), "w") as f:
                for r in raw:
                    f.write(json.dumps(r) + "\n")
            t = raw[0]["t_sent"]
            with open(os.path.join(run, "A", "main-recorder.jsonl"), "w") as f:
                f.write(json.dumps({"t": WA.iso_ms(t + 1), "ev": "request", "model": "gpt-6-luna"}) + "\n")
                f.write(json.dumps({"t": WA.iso_ms(t + 2), "ev": "answer", "type": "response.completed",
                                    "usage": {"input_tokens": 100, "output_tokens": 5,
                                              "input_tokens_details": {"cached_tokens": 0}}}) + "\n")
            arm, _ = WR._arm_record(run, man, SMOKE, snap([LUNA]), {})
        failed = [s for s in arm["steps"] if s["status"] == "failed"]
        self.assertGreater(len(failed), 2)
        self.assertTrue(all(s["reason"] == "rate_limited (HTTP 429)" for s in failed if s["session"] == "main"))
        # the design's section 1.8: more than two failed steps make the arm partial
        self.assertEqual(arm["status"], "partial")


# --- 6. the pin guard covers everything Pi loads ----------------------------------------------------------------------

def with_arm_settings(settings, packages=("pi-cache-keeper",)):
    s = json.loads(json.dumps({k: v for k, v in SMOKE.items() if not k.startswith("_")}))
    s["_name"] = SMOKE["_name"]
    k = next(a for a in s["arms"] if a["id"] == "K")
    k["settings"] = dict(k["settings"], **settings)
    k["packages"] = list(packages)
    return s, k


class WhatPiLoads(unittest.TestCase):
    BAD = [{"extensions": ["./my-extension.ts"]}, {"extensions": ["/abs/ext"]}, {"skills": ["~/skills"]},
           {"prompts": ["p.md"]}, {"themes": ["t.json"]}, {"packages": ["npm:pi-cache-keeper"]},
           {"packages": ["npm:pi-cache-keeper@^0.12.0"]}, {"packages": ["npm:other-package@1.0.0"]},
           {"packages": ["git:github.com/x/y"]}, {"packages": ["../local-package"]},
           {"packages": [{"source": "./local", "extensions": []}]}]

    def test_the_scenario_is_refused_when_an_arm_would_load_anything_but_its_packages(self):
        for bad in self.BAD:
            s, _ = with_arm_settings(bad)
            self.assertTrue(W.scenario_problems(s), bad)
        s, _ = with_arm_settings({"extensions": ["-builtin:mcp"], "packages": ["npm:pi-cache-keeper@0.12.0"]})
        self.assertEqual(W.scenario_problems(s), [])
        self.assertEqual(W.scenario_problems(DAY1), [])

    def test_the_settings_guard_refuses_a_package_that_is_not_the_run_s_pin(self):
        pins = [WA.Pin("@earendil-works/pi-coding-agent", "1.7.0", "npm", "sha512-x", ["K"]),
                WA.Pin("pi-cache-keeper", "0.12.0", "npm", "sha512-y", ["K"])]
        s, _ = with_arm_settings({"packages": ["npm:pi-cache-keeper@0.11.0"]})
        ok, words = W.guard_levels(s, ["K"], pins)[1:]
        self.assertFalse(ok)
        self.assertIn("not the run's pin 0.12.0", words)
        s, _ = with_arm_settings({"extensions": ["./x.ts"]})
        self.assertFalse(W.guard_levels(s, ["K"], pins)[1])
        self.assertTrue(W.guard_levels(SMOKE, ["A", "K"], pins)[1])

    def test_the_generated_settings_are_checked_after_pi_install(self):
        pins = [WA.Pin("@earendil-works/pi-coding-agent", "1.7.0", "npm", "sha512-x", ["K"]),
                WA.Pin("pi-cache-keeper", "0.12.0", "npm", "sha512-y", ["K"])]
        _, k = with_arm_settings({"extensions": ["./x.ts"]})
        saved = (WA.clone_work, WA.run, WA.npm_lock_integrity, WA.sandboxed)
        with tempfile.TemporaryDirectory() as wd:
            def fake_run(argv, env, cwd=None, **kw):
                if "install" in argv:      # what `pi install` writes into the arm's settings
                    path = os.path.join(wd, "K", "agent", "settings.json")
                    with open(path) as f:
                        s = json.load(f)
                    s["packages"] = ["npm:pi-cache-keeper@0.12.0"]
                    with open(path, "w") as f:
                        json.dump(s, f)
                return "1.7.0"
            try:
                WA.clone_work = lambda *a: os.path.join(wd, "K", "work")
                WA.run = fake_run
                WA.npm_lock_integrity = lambda prefix, name: ("0.12.0", "sha512-y")
                WA.sandboxed = lambda argv, run_dir: argv
                with self.assertRaises(SystemExit) as e:
                    WA.build_arm(wd, "K", k, SMOKE, "openai-api", pins, {"pi": "/tmp/pi"}, "/tmp/src",
                                 credential={"GT_KEY": "k"})
                self.assertIn("./x.ts", str(e.exception))
                _, k2 = with_arm_settings({})
                rec = WA.build_arm(wd, "K", k2, SMOKE, "openai-api", pins, {"pi": "/tmp/pi"}, "/tmp/src",
                                   credential={"GT_KEY": "k"})
                self.assertEqual(rec["settings"]["packages"], ["npm:pi-cache-keeper@0.12.0"])
                os.makedirs(os.path.join(wd, "K", "agent", "extensions"))
                open(os.path.join(wd, "K", "agent", "extensions", "x.ts"), "w").close()
                with self.assertRaises(SystemExit):
                    WA.build_arm(wd, "K", k2, SMOKE, "openai-api", pins, {"pi": "/tmp/pi"}, "/tmp/src",
                                   credential={"GT_KEY": "k"})
            finally:
                WA.clone_work, WA.run, WA.npm_lock_integrity, WA.sandboxed = saved


class ReleaseAssetDownload(unittest.TestCase):
    """GitHub release asset downloads follow bounded https-only redirects through ports.open_url to allowlisted
    GitHub hosts, and a failed tool download never writes an account-day ledger claim."""

    @staticmethod
    def _make_provimux_tarball(payload=b"#!/bin/sh\necho ok\n"):
        import hashlib
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("nested/provimux")
            info.size = len(payload)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(payload))
        data = buf.getvalue()
        return data, "sha256:" + hashlib.sha256(data).hexdigest()

    @staticmethod
    def _start_server(routes):
        import http.server
        import threading
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                action = routes.get(self.path)
                if action is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                code, headers, body = action
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, srv.server_address[1], hits

    def test_production_allowlist_is_strict_github_https(self):
        self.assertEqual(WA.RELEASE_HOSTS, frozenset({
            "github.com",
            "api.github.com",
            "objects.githubusercontent.com",
            "release-assets.githubusercontent.com",
            "codeload.github.com",
        }))
        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "p.tar.gz")
            with self.assertRaises(SystemExit) as e:
                WA.download_release_asset("http://github.com/ngvoicu/provimux/releases/download/v1/p.tar.gz", dest)
            self.assertIn("scheme", str(e.exception))
            with self.assertRaises(SystemExit) as e:
                WA.download_release_asset("https://127.0.0.1/p.tar.gz", dest)
            self.assertIn("allowlist", str(e.exception))

    def test_302_redirect_to_allowed_host_downloads_and_verifies_sha256(self):
        data, digest = self._make_provimux_tarball()
        routes = {}
        srv, port, hits = self._start_server(routes)
        try:
            routes["/release/provimux.tar.gz"] = (302, {"Location": f"http://127.0.0.1:{port}/cdn/provimux.tar.gz"}, b"")
            routes["/cdn/provimux.tar.gz"] = (200, {"Content-Type": "application/gzip"}, data)
            dl = lambda u, d, timeout=120: WA.download_release_asset(  # noqa: E731
                u, d, timeout=timeout, allowed_hosts=frozenset({"127.0.0.1"}), allowed_schemes=("http",))
            pin = WA.Pin("provimux", "v8.1.17-pmx.1", "binary", digest, ["KP"],
                         url=f"http://127.0.0.1:{port}/release/provimux.tar.gz")
            with tempfile.TemporaryDirectory() as wd:
                out = WA.install_tools(wd, [pin], downloader=dl)
                self.assertTrue(os.path.isfile(out["provimux"]))
                self.assertTrue(os.access(out["provimux"], os.X_OK))
                self.assertEqual(hits, ["/release/provimux.tar.gz", "/cdn/provimux.tar.gz"])
                bad = WA.Pin("provimux", "v8.1.17-pmx.1", "binary", "sha256:" + "0" * 64, ["KP"],
                             url=f"http://127.0.0.1:{port}/release/provimux.tar.gz")
                with self.assertRaises(SystemExit) as e:
                    WA.install_tools(wd, [bad], downloader=dl)
                self.assertIn("sha256", str(e.exception))
                self.assertFalse(os.path.exists(os.path.join(wd, "tools", "provimux.tar.gz")))
            with tempfile.TemporaryDirectory() as fresh:
                bad = WA.Pin("provimux", "v8.1.17-pmx.1", "binary", "sha256:" + "0" * 64, ["KP"],
                             url=f"http://127.0.0.1:{port}/release/provimux.tar.gz")
                with self.assertRaises(SystemExit) as e:
                    WA.install_tools(fresh, [bad], downloader=dl)
                self.assertIn("sha256", str(e.exception))
                self.assertFalse(os.path.exists(os.path.join(fresh, "tools", "provimux.tar.gz")))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_release_url_rejects_backslash_userinfo_nonstandard_port_and_wraps_errors(self):
        import http.client
        import io
        import urllib.error
        import ports as PT

        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "p.tar.gz")
            # Initial URL rejections (no network touched; build userinfo with concatenation for the secret scanner)
            at_ = "@"
            for bad, needle in (
                (r"https://github.com/ngvoicu/provimux\p.tar.gz", "backslash"),
                ("https://evil.example\\" + at_ + "github.com/p.tar.gz", "backslash"),
                ("https://user" + at_ + "github.com/ngvoicu/provimux/p.tar.gz", "userinfo"),
                ("https://user:pass" + at_ + "github.com/ngvoicu/provimux/p.tar.gz", "userinfo"),
                ("https://" + at_ + "github.com/ngvoicu/provimux/p.tar.gz", "userinfo"),
                ("https://github.com:8443/ngvoicu/provimux/p.tar.gz", "port"),
                ("https://github.com:0/ngvoicu/provimux/p.tar.gz", "port"),
                ("https://objects.githubusercontent.com:9443/p.tar.gz", "port"),
                ("", "empty"),
            ):
                with self.subTest(bad=bad), self.assertRaises(SystemExit) as e:
                    WA.download_release_asset(bad, dest)
                msg = str(e.exception)
                self.assertIn(needle, msg)
                self.assertNotIn("\n", msg)

            # Standard :443, '@' in path (not userinfo), and ephemeral loopback port when overridden pass _check_release_url
            pkg_url = "https://github.com:443/ngvoicu/provimux/pkg" + at_ + "1.0.tar.gz"
            self.assertEqual(
                WA._check_release_url(pkg_url, WA.RELEASE_HOSTS, ("https",)),
                pkg_url,
            )
            self.assertEqual(
                WA._check_release_url("https://127.0.0.1:54321/p.tar.gz",
                                      frozenset({"127.0.0.1"}), ("https",)),
                "https://127.0.0.1:54321/p.tar.gz",
            )

            # Redirect Location rejections
            base = "https://github.com/ngvoicu/provimux/releases/download/v1/p.tar.gz"
            for loc, needle in (
                ("https://evil.example\\" + at_ + "objects.githubusercontent.com/p.tar.gz", "backslash"),
                (r"\\evil.example/p.tar.gz", "backslash"),
                ("https://user:pw" + at_ + "objects.githubusercontent.com/p.tar.gz", "userinfo"),
                ("https://objects.githubusercontent.com:8443/p.tar.gz", "port"),
            ):
                redir = urllib.error.HTTPError(base, 302, "Found", {"Location": loc}, io.BytesIO(b""))
                with self.subTest(loc=loc), mock.patch.object(PT, "open_url", side_effect=redir):
                    with self.assertRaises(SystemExit) as e:
                        WA.download_release_asset(base, dest)
                    msg = str(e.exception)
                    self.assertIn(needle, msg)
                    self.assertNotIn("\n", msg)

            # InvalidURL and URLError convert to clean one-line SystemExit messages
            for exc in (
                http.client.InvalidURL("URL can't contain control characters.\nsecond line"),
                urllib.error.URLError("connection refused\ndetail line"),
            ):
                with self.subTest(exc=type(exc).__name__), mock.patch.object(PT, "open_url", side_effect=exc):
                    with self.assertRaises(SystemExit) as e:
                        WA.download_release_asset(base, dest)
                    msg = str(e.exception)
                    self.assertTrue(msg.startswith("install: "), msg)
                    self.assertNotIn("\n", msg)
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(dest + ".part"))

    def test_302_to_disallowed_host_http_downgrade_forbidden_port_or_loop_refused(self):
        import io
        import urllib.error
        import ports as PT
        routes = {}
        srv, port, hits = self._start_server(routes)
        try:
            routes["/bad-host"] = (302, {"Location": f"http://localhost:{port}/secret"}, b"")
            routes["/secret"] = (200, {}, b"should-not-be-fetched")
            routes["/no-loc"] = (302, {}, b"")
            routes["/loop"] = (302, {"Location": f"http://127.0.0.1:{port}/loop"}, b"")
            for fp in PT.FORBIDDEN_PORTS:
                routes[f"/forbid-{fp}"] = (302, {"Location": f"http://127.0.0.1:{fp}/x.tar.gz"}, b"")
            with tempfile.TemporaryDirectory() as td:
                dest = os.path.join(td, "a.tar.gz")
                kw = dict(allowed_hosts=frozenset({"127.0.0.1"}), allowed_schemes=("http",))
                with self.assertRaises(SystemExit) as e:
                    WA.download_release_asset(f"http://127.0.0.1:{port}/bad-host", dest, **kw)
                self.assertIn("allowlist", str(e.exception))
                self.assertNotIn("/secret", hits)
                with self.assertRaises(SystemExit) as e:
                    WA.download_release_asset(f"http://127.0.0.1:{port}/no-loc", dest, **kw)
                self.assertIn("Location", str(e.exception))
                with self.assertRaises(SystemExit) as e:
                    WA.download_release_asset(f"http://127.0.0.1:{port}/loop", dest, max_redirects=2, **kw)
                self.assertIn("too many redirects", str(e.exception))
                for fp in PT.FORBIDDEN_PORTS:
                    with self.assertRaises(SystemExit) as e:
                        WA.download_release_asset(f"http://127.0.0.1:{port}/forbid-{fp}", dest, **kw)
                    self.assertIn("refused", str(e.exception))
                # https -> http downgrade redirect is refused under default production policy
                downgrade = urllib.error.HTTPError(
                    "https://github.com/ngvoicu/provimux/releases/download/v1/p.tar.gz", 302, "Found",
                    {"Location": "http://objects.githubusercontent.com/p.tar.gz"}, io.BytesIO(b""))
                with mock.patch.object(PT, "open_url", side_effect=downgrade):
                    with self.assertRaises(SystemExit) as e:
                        WA.download_release_asset(
                            "https://github.com/ngvoicu/provimux/releases/download/v1/p.tar.gz", dest)
                self.assertIn("scheme", str(e.exception))
                self.assertFalse(os.path.exists(dest))
                self.assertFalse(os.path.exists(dest + ".part"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_failed_install_tools_does_not_claim_account_day(self):
        with tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as parent:
            wd = os.path.join(parent, "run-1")
            sched = W.schedule(SMOKE, "10:00", now=at(9, 0))
            plan = {"now": at(9, 0), "arms": ["A"], "not_run": [], "schedule": sched,
                    "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "pins": [],
                    "prices": snap([LUNA]), "prices_error": None,
                    "estimate": {"expected": 0.1, "ceiling": 0.2, "refused": None},
                    "run_id": "2026-12-02-openai-api-gpt-6-luna",
                    "results": os.path.join(parent, "results", "run-1"),
                    "workdir": wd, "port": None, "client_home": g, "pilot": False}
            args = argparse.Namespace(scenario="working-day-smoke-1.0", route="openai-api", model="gpt-6-luna",
                                      side_model=None, arms="A", start="10:00", go=True, dry_run=False,
                                      pilot=False, ceiling_usd=5.0, reserve=None, account_free=None,
                                      pin=None, port=None, workdir=parent, client_home=g, site_data=None)
            with mock.patch.object(W, "make_plan", return_value=plan), \
                    mock.patch.object(W, "guards", return_value=[("ok", True, "ok")]), \
                    mock.patch.object(W, "print_plan"), \
                    mock.patch.object(W.P, "keep_awake"), \
                    mock.patch.object(WA, "install_tools", side_effect=SystemExit("install: simulated failure")):
                with self.assertRaises(SystemExit) as e:
                    W.run_day(args)
            self.assertIn("simulated failure", str(e.exception))
            self.assertEqual(W.ledger(g), [])
            self.assertTrue(W.guard_account_day("openai-api", sched["date"], g, results=())[1])

    def test_pre_claim_failure_with_partial_records_does_not_publish(self):
        """A failure after one or more build_arm() calls succeed, but before claim(), must not publish to
        results/workday/ or trip guard_account_day() on retry."""
        for mode in ("second_build_arm", "credential_env"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as parent:
                sched = W.schedule(SMOKE, "10:00", now=at(9, 0))
                run_id = f"{sched['date']}-openai-api-gpt-6-luna"
                wd = os.path.join(parent, run_id)
                results_root = os.path.join(parent, "results")
                results_dir = os.path.join(results_root, run_id)
                arms = ["A", "K"] if mode == "second_build_arm" else ["A"]
                pins = [WA.Pin("@earendil-works/pi-coding-agent", "1.7.0", "npm", "sha512-x", arms)]
                if "K" in arms:
                    pins.append(WA.Pin("pi-cache-keeper", "0.12.0", "npm", "sha512-y", ["K"]))
                plan = {"now": at(9, 0), "arms": arms, "not_run": [], "schedule": sched,
                        "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "pins": pins,
                        "prices": snap([LUNA]), "prices_error": None,
                        "estimate": {"expected": 0.1, "ceiling": 0.2, "refused": None},
                        "run_id": run_id, "results": results_dir,
                        "workdir": wd, "port": None, "client_home": g, "pilot": False}
                args = argparse.Namespace(scenario="working-day-smoke-1.0", route="openai-api", model="gpt-6-luna",
                                          side_model=None, arms=",".join(arms), start="10:00", go=True, dry_run=False,
                                          pilot=False, ceiling_usd=5.0, reserve=None, account_free=None,
                                          pin=None, port=None, workdir=parent, client_home=g, site_data=None)

                def fake_build_arm(run_dir, arm_id, *a, **kw):
                    if mode == "second_build_arm" and arm_id == "K":
                        raise SystemExit("build_arm: simulated second arm failure")
                    rec_dir = os.path.join(run_dir, arm_id, "records")
                    os.makedirs(rec_dir, exist_ok=True)
                    with open(os.path.join(rec_dir, "steps.jsonl"), "w") as f:
                        f.write(json.dumps({"id": "b1-01", "ok": True}) + "\n")
                    return {"arm": arm_id, "settings": {}, "settings_sha256": "0" * 64,
                            "settings_path": os.path.join(run_dir, arm_id, "agent", "settings.json"),
                            "versions": {}, "pi": "1.7.0", "client": {"name": "pi", "version": "1.7.0"}}

                cred_patch = mock.patch.object(
                    W.P, "credential_env",
                    side_effect=SystemExit("--go: no OPENAI_API_KEY in <client-home>/keys.env"),
                ) if mode == "credential_env" else mock.patch.object(
                    W.P, "credential_env", return_value={"GT_KEY": "k"},
                )
                with mock.patch.object(W, "make_plan", return_value=plan), \
                        mock.patch.object(W, "guards", return_value=[("ok", True, "ok")]), \
                        mock.patch.object(W, "print_plan"), \
                        mock.patch.object(W.P, "keep_awake"), \
                        mock.patch.object(WA, "install_tools", return_value={"pi": "/tmp/pi"}), \
                        mock.patch.object(WA, "prepare_source", return_value="/tmp/src"), \
                        mock.patch.object(WA, "build_arm", side_effect=fake_build_arm), \
                        mock.patch.object(W, "publish", wraps=W.publish) as pub, \
                        cred_patch:
                    with self.assertRaises(SystemExit):
                        W.run_day(args)
                pub.assert_not_called()
                self.assertEqual(W.ledger(g), [])
                self.assertFalse(os.path.exists(results_dir))
                self.assertTrue(W.guard_account_day("openai-api", sched["date"], g, results=(results_root,))[1])


# --- a direct arm's credential: in its Pi's auth.json only, gone when the day ends ------------------------------------

CODEX_LOGIN = H.Login("codex-subscription", "codex", "made-up-access", expires=1798135140, account="made-up-account")
K_PINS = [WA.Pin("@earendil-works/pi-coding-agent", "1.11.0", "npm", "sha512-x", ["A", "K", "KP"]),
          WA.Pin("pi-cache-keeper", "0.16.0", "npm", "sha512-y", ["K", "KP"]),
          WA.Pin("pi-provimux", "0.16.0", "npm", "sha512-y", ["KP"])]


@contextlib.contextmanager
def offline_builds():
    """WA.build_arm with no clone, no npm and no Pi: `pi install` only records the package in the arm's settings."""
    def fake_run(argv, env, cwd=None, **kw):
        if "install" in argv:
            path = os.path.join(env["PI_CODING_AGENT_DIR"], "settings.json")
            with open(path) as f:
                s = json.load(f)
            s.setdefault("packages", []).append(argv[-1])
            with open(path, "w") as f:
                json.dump(s, f)
        return "1.11.0"

    with mock.patch.object(WA, "clone_work", side_effect=lambda run_dir, d, *a: os.path.join(d, "work")), \
            mock.patch.object(WA, "run", side_effect=fake_run), \
            mock.patch.object(WA, "sandboxed", side_effect=lambda argv, run_dir: argv), \
            mock.patch.object(WA, "npm_lock_integrity", return_value=("0.16.0", "sha512-y")):
        yield


def build(wd, arm, route, login=CODEX_LOGIN, credential={"GT_KEY": "made-up-access"}):  # noqa: B006 - only read
    with offline_builds():
        return WA.build_arm(wd, arm, W.profile_of(DAY1, arm), DAY1, route, K_PINS,
                            {"pi": "/tmp/pi", "claude": "/tmp/claude"}, "/tmp/src", login=login, credential=credential)


def files_with(text, folder):
    """The files under `folder` that hold `text`, by their path in it."""
    paths = [os.path.join(d, f) for d, _, fs in os.walk(folder) for f in fs]
    return [os.path.relpath(p, folder) for p in paths if text in open(p).read()]


class PiLogin(unittest.TestCase):
    CODEX = {"openai-codex": {"type": "oauth", "access": "made-up-access", "refresh": "", "expires": 1798135140000,
                              "accountId": "made-up-account"}}

    def test_a_direct_arm_has_the_credential_in_its_private_auth_json_and_nowhere_else(self):
        def key(provider):
            return {provider: {"type": "api_key", "key": "made-up-access"}}

        for route, stored in (("codex-subscription", self.CODEX), ("claude-subscription", key("anthropic")),
                              ("openai-api", key("openai")), ("anthropic-api", key("anthropic")),
                              ("openrouter", key("openrouter"))):
            for arm in ("A", "K"):
                with self.subTest(arm=arm, route=route), tempfile.TemporaryDirectory() as wd:
                    path = os.path.join(wd, arm, "agent", "auth.json")
                    os.makedirs(os.path.dirname(path))
                    open(path, "w").write("{}")
                    os.chmod(path, 0o644)
                    rec = build(wd, arm, route)
                    self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                    with open(path) as f:
                        self.assertEqual(json.load(f), stored)
                    self.assertEqual(files_with("made-up-access", wd), [f"{arm}/agent/auth.json"])
                    self.assertFalse(os.path.exists(os.path.join(wd, arm, "agent", "models.json")))
                    self.assertNotIn("made-up", json.dumps(rec))
                    with mock.patch.dict(os.environ, {"GT_KEY": "made-up-access"}):
                        env = WA.arm_env(os.path.join(wd, arm), W.profile_of(DAY1, arm), "/tmp/b")
                    self.assertNotIn("GT_KEY", env)
                    self.assertNotIn("made-up", json.dumps(env))

    def test_an_arm_through_provimux_holds_no_credential(self):
        for route in ("codex-subscription", "claude-subscription", "openai-api"):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as wd:
                build(wd, "KP", route)
                self.assertEqual(files_with("made-up", wd), [])

    def test_only_arm_k_on_the_codex_plan_asks_sse(self):
        self.assertTrue(W.guard_levels(DAY1, ["A", "K", "KP"], K_PINS)[1])
        for arm in ("A", "K", "KP"):
            for route in ("codex-subscription", "claude-subscription", "openai-api"):
                with self.subTest(arm=arm, route=route), tempfile.TemporaryDirectory() as wd:
                    rec = build(wd, arm, route)
                    with open(rec["settings_path"]) as f:
                        self.assertEqual(json.load(f), rec["settings"])
                    self.assertEqual(rec["settings_sha256"], WA.sha256_file(rec["settings_path"]))
                    self.assertEqual(rec["settings"].get("transport"),
                                     "sse" if (arm, route) == ("K", "codex-subscription") else None)
                    self.assertEqual(rec["settings"].get("cacheKeeper"),
                                     W.profile_of(DAY1, arm)["settings"].get("cacheKeeper"))

    def test_a_login_without_an_account_or_an_expiry_or_a_route_without_its_key_is_refused(self):
        key = {"GT_KEY": "made-up-access"}
        for route, login, credential in (
                ("codex-subscription", None, key),
                ("codex-subscription", H.Login("codex-subscription", "codex", "x", expires=1798135140), key),
                ("codex-subscription", H.Login("codex-subscription", "codex", "x", account="made-up-account"), key),
                ("openai-api", None, None), ("claude-subscription", None, {})):
            for arm in ("A", "K"):
                with self.subTest(arm=arm, route=route, login=login), tempfile.TemporaryDirectory() as wd:
                    with self.assertRaises(SystemExit) as e:
                        build(wd, arm, route, login, credential)
                    self.assertNotIn("made-up", str(e.exception))
                    self.assertFalse(os.path.exists(os.path.join(wd, arm, "agent", "auth.json")))

    def test_the_login_is_never_published_and_the_scan_refuses_its_file(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as dest:
            build(wd, "K", "codex-subscription")
            WA.copy_public(os.path.join(wd, "K"), dest)
            self.assertEqual(os.listdir(dest), ["settings.json"])
            self.assertTrue(SS.client_findings(os.path.join("K", "auth.json"), "{}"))

    def test_gateway_down_after_a_crash_deletes_the_login(self):
        with tempfile.TemporaryDirectory() as wd:
            for arm in ("A", "K"):
                build(wd, arm, "codex-subscription")
            open(os.path.join(wd, "day.log"), "w").close()
            with mock.patch.object(W.P, "gateway_down", return_value="down") as down:
                self.assertEqual(W.gateway_down(wd), "down")
            down.assert_called_once()
            self.assertEqual(files_with("made-up", wd), [])

    def test_gateway_down_goes_past_claude_code_s_lock_folder_and_what_it_cannot_delete(self):
        for stuck in (False, True):
            with self.subTest(stuck=stuck), tempfile.TemporaryDirectory() as wd:
                for arm in ("C", "K", "A"):
                    build(wd, arm, "anthropic-api")
                state = os.path.join(wd, "C", "state")
                os.makedirs(os.path.join(state, ".claude.json.lock"))
                self.assertEqual(len(files_with("made-up", wd)), 3)
                if stuck:
                    os.chmod(state, 0o500)
                try:
                    with mock.patch.object(W.P, "gateway_down", return_value="down") as down, \
                            self.assertRaisesRegex(SystemExit, r"^down; CREDENTIALS NOT DELETED.*C/state/\.claude\.json \(") \
                            if stuck else contextlib.nullcontext():
                        W.gateway_down(wd)
                finally:
                    os.chmod(state, 0o700)
                down.assert_called_once()
                self.assertEqual(files_with("made-up", wd), ["C/state/.claude.json"] if stuck else [])

    def test_run_day_deletes_every_arm_s_credential_however_the_day_ends(self):
        for route, (how, raised) in itertools.product(
                ("codex-subscription", "openai-api", "anthropic-api"),
                (("over", None), ("error", RuntimeError), ("SIGTERM", SystemExit), ("build", SystemExit),
                 ("stuck", SystemExit))):
            if how == "stuck" and route != "anthropic-api":
                continue
            with self.subTest(route=route, how=how), tempfile.TemporaryDirectory() as g, \
                    tempfile.TemporaryDirectory() as parent:
                H.write_private(os.path.join(g, "keys.env"), b"OPENAI_API_KEY=made-up-access\nANTHROPIC_API_KEY=made-up-access\n")
                sched = W.schedule(DAY1, "10:00", now=at(9, 0))
                run_id = f"{sched['date']}-{route}-gpt-6-luna"
                wd, results = os.path.join(parent, run_id), os.path.join(parent, "results", run_id)
                arms = ["K", "A"] if route == "codex-subscription" else ["C", "K", "A"]
                state = os.path.join(wd, "C", "state")
                plan = {"now": at(9, 0), "arms": arms, "not_run": [], "schedule": sched,
                        "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "pins": K_PINS,
                        "prices": snap([LUNA]), "prices_error": None, "estimate": None, "run_id": run_id,
                        "results": results, "workdir": wd, "port": None, "client_home": g, "pilot": False}
                args = argparse.Namespace(scenario="working-day-1.0", route=route, model="gpt-6-luna",
                                          side_model=None, arms=",".join(arms), start="10:00", go=True, dry_run=False,
                                          pilot=False, skip_pilot=True, ceiling_usd=None, reserve=90.0,
                                          account_free="a test", pin=None, port=None, workdir=parent, client_home=g,
                                          site_data=None)
                held = []

                class StandInDay:
                    stop_reason = None

                    def __init__(self, *a, **k):
                        pass

                    def run(self, *a):
                        held.extend(files_with("made-up-access", wd))
                        if route == "anthropic-api":
                            os.makedirs(os.path.join(state, ".claude.json.lock"))       # as Claude Code leaves it
                        if how == "stuck":
                            os.chmod(state, 0o500)
                        if how == "error":
                            raise RuntimeError("a made-up failure")
                        if how == "SIGTERM":
                            signal.raise_signal(signal.SIGTERM)

                real_build = WA.build_arm

                def build_arm(run_dir, arm_id, *a):
                    if how == "build" and arm_id == "A":
                        held.extend(files_with("made-up-access", wd))
                        raise SystemExit("arm A: a made-up failure")
                    return real_build(run_dir, arm_id, *a)

                stand_ins = (
                    (W, "make_plan", lambda *a: plan), (W, "guards", lambda *a: [("ok", True, "ok")]),
                    (W, "print_plan", mock.Mock()), (W.P, "keep_awake", mock.Mock()), (W.P, "NightLock", mock.Mock()),
                    (H, "refresh", mock.Mock()), (H, "read_login", lambda *a: CODEX_LOGIN),
                    (H, "check_fresh", mock.Mock()),
                    (W, "make_meter", lambda *a, **k: mock.Mock(**{"start.return_value": None})),
                    (WA, "install_tools", lambda *a: {"pi": "/tmp/pi", "codex": "/tmp/codex",
                                                                   "claude": "/tmp/claude"}), (WA, "install_recorder", mock.Mock()),
                    (WA, "prepare_source", lambda *a: "/tmp/src"), (WA, "build_arm", build_arm),
                    (W, "guard_day_rule", lambda *a: ("day rule", True, "ok")), (W, "claim", mock.Mock()),
                    (W, "scan_or_hold", lambda *a: (True, None)), (W, "noise_of", lambda *a: []),
                    (W, "report", mock.Mock()), (W, "Day", StandInDay))
                with offline_builds(), contextlib.ExitStack() as patched:
                    for where, name, stand_in in stand_ins:
                        patched.enter_context(mock.patch.object(where, name, stand_in))
                    with self.assertRaises(raised) if raised else contextlib.nullcontext() as stopped:
                        W.run_day(args)
                    reported = W.report.call_count
                own = "C/state/" + (".claude.json" if route == "anthropic-api" else "auth.json")
                built = [a for a in arms if how != "build" or a != "A"]
                self.assertEqual(sorted(held), sorted(own if a == "C" else f"{a}/agent/auth.json" for a in built),
                                 "the credential must be there while the arms run")
                if how == "stuck":      # the one that cannot go stops nothing after it: named, and the day an error
                    os.chmod(state, 0o700)
                    self.assertEqual(files_with("made-up-access", wd), [own])
                    self.assertRegex(str(stopped.exception), "^CREDENTIALS NOT DELETED")
                    self.assertIn(f"{own} (Permission denied)", str(stopped.exception))
                    with open(os.path.join(wd, "day.log")) as f:
                        self.assertIn("CREDENTIALS NOT DELETED", f.read())
                    self.assertTrue(reported)
                else:
                    self.assertEqual(files_with("made-up-access", parent), [])


# --- pi-cache-keeper's refusal, seen after the first step -------------------------------------------------------------

# Rows of pi-cache-keeper 0.16.0's own log on 2026-12-23, without their session ids.
KEEPER_DATA = {"event": "data", "source": "direct", "action": "updated", "models": 18, "downloaded": True,
               "at": "2026-12-23T06:30:01.154Z"}
KEEPER_REFUSED = {"event": "warm", "action": "left",
                  "reason": "Keeper could not verify that the built-in Codex provider is free of custom or native "
                            "overrides", "secondsLeft": 0, "model": "openai-codex/gpt-6.2-sol",
                  "at": "2026-12-23T07:30:43.195Z"}
KEEPER_WEBSOCKET = {**KEEPER_REFUSED, "reason": 'Observed transport "auto": Keeper needs an explicit Codex SSE turn. '
                                                "Pi can send WebSocket requests without Keeper's final check, and HTTP "
                                                "reuse of that cache is unverified"}
KEEPER_NO_CACHE_YET = {**KEEPER_REFUSED, "reason": "the last answer did not use the prompt cache"}
KEEPER_GATEWAY_STARTING = {"event": "warm", "action": "declined",
                           "reason": "the Provimux gateway is rebinding or has not confirmed protocol 3, so nothing "
                                     "paid is sent through it until it has", "secondsLeft": 0,
                           "model": "provimux/gpt-6.2-sol", "at": "2026-12-23T07:30:01.574Z"}
KEEPER_WARMED = [{"event": "warm", "secondsLeft": 30, "action": "pi-stopped",
                  "reason": "this extension keeps this idle period's cache warm (Pi would have stopped)",
                  "at": "2026-12-23T06:34:48.020Z"},
                 {"event": "warm", "secondsLeft": 25, "action": "warm", "refresh": 1, "verdict": "hit",
                  "at": "2026-12-23T06:34:55.582Z"},
                 {"event": "warm", "secondsLeft": 0, "action": "skip", "stop": "unable",
                  "reason": "you switched the model or the branch, or the conversation was compacted, so the extension "
                            "no longer has the request to re-send", "at": "2026-12-23T06:48:30.857Z"}]


class KeepWarmRefused(unittest.TestCase):
    def day_of(self, arm, rows_after_first_step, failed=()):
        """The smoke day of one arm whose pi-cache-keeper logs these rows in its first answered step: the day.log's
        warnings, and what the alert was called with, with the steps sent by then."""
        alerts, sent = [], []

        class Session(Steps):
            def step(self, kind, text):
                sent.append(kind)
                if len(sent) in failed:
                    return None, "", False
                with open(log, "a") as f:
                    f.writelines(json.dumps(r) + "\n" for r in rows_after_first_step)
                rows_after_first_step.clear()
                return None, "ok", True

        with tempfile.TemporaryDirectory() as wd, \
                mock.patch.object(W.subprocess, "Popen", side_effect=AssertionError("nothing may be spawned")):
            for sub in ("records", "agent"):
                os.makedirs(os.path.join(wd, arm, sub))
            log = os.path.join(wd, arm, "agent", "cache-keeper.jsonl")
            sched = W.schedule(SMOKE, "10:00", now=at(9, 59))
            clock = [at(10, 0)]
            gateway = mock.Mock(base_url="http://127.0.0.1:18500", key="made-up")
            W.Day(SMOKE, sched, wd, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "codex-subscription",
                  {"pi": "/tmp/pi"}, {"GT_KEY": "k"}, gateway, {arm: {"settings_sha256": None}},
                  day=D.Day(sched["t0"], now=lambda: clock[0]), session_class=Session, clock=lambda: clock[0],
                  sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                  on_keep_warm_refused=lambda *a: alerts.append((*a, len(sent)))).run_arm(arm)
            with open(os.path.join(wd, "day.log")) as f:
                return [x.split(" ", 1)[1].strip() for x in f if "WARNING" in x], alerts

    def test_a_refusal_is_logged_and_alerted_right_after_the_first_step(self):
        for arm, row in (("K", KEEPER_REFUSED), ("K", KEEPER_WEBSOCKET), ("KP", KEEPER_REFUSED)):
            with self.subTest(arm=arm, reason=row["reason"]):
                warned, alerts = self.day_of(arm, [KEEPER_DATA, row])
                self.assertEqual(warned, [f"[{arm}] WARNING: pi-cache-keeper refused keep-warm after b1-01: "
                                          f"{row['reason']}"])
                self.assertEqual(alerts, [(arm, "b1-01", row["reason"], 1)])

    def test_a_refusal_after_the_gateway_s_start_is_still_seen(self):
        self.assertEqual(len(self.day_of("KP", [KEEPER_GATEWAY_STARTING, KEEPER_REFUSED])[1]), 1)
        self.assertEqual(len(self.day_of("K", [KEEPER_REFUSED, KEEPER_NO_CACHE_YET])[1]), 1)

    def test_the_first_step_that_fails_leaves_the_check_to_the_next_answered_one(self):
        # the smoke day's second main message is b1-02, after the side session's first
        warned, alerts = self.day_of("K", [KEEPER_REFUSED], failed=(1,))
        self.assertEqual([a[:2] for a in alerts], [("K", "b1-02")])
        self.assertEqual(len(warned), 1)

    def test_an_arm_that_keeps_warm_and_an_arm_without_the_extension_stay_silent(self):
        for arm, logged in (("K", []), ("K", [KEEPER_DATA]), ("K", [KEEPER_DATA, KEEPER_NO_CACHE_YET]),
                            ("K", [KEEPER_DATA, *KEEPER_WARMED]), ("KP", [KEEPER_GATEWAY_STARTING]),
                            ("KP", [KEEPER_GATEWAY_STARTING, *KEEPER_WARMED]), ("A", [KEEPER_REFUSED])):
            with self.subTest(arm=arm, logged=len(logged)):
                self.assertEqual(self.day_of(arm, logged), ([], []))

    def test_the_alert_names_the_arm_the_step_and_the_reason(self):
        popen = mock.Mock()
        W.alert_keep_warm_refused("K", "b1-01", KEEPER_REFUSED["reason"], run_id="a-run", popen=popen).join(3.0)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[0], "/usr/bin/osascript")
        self.assertEqual(argv[-2], "Workday keep-warm refused (K)")
        for words in ("Run a-run: [K]", "after b1-01", KEEPER_REFUSED["reason"]):
            self.assertIn(words, argv[-1])


class MissingPricesRefusedOnAllRoutes(unittest.TestCase):
    """When providers.dev pricing fails or refuses an entry (`prices=None`), --go is refused on EVERY route
    (API key and subscription alike)."""

    def test_subscription_routes_refuse_missing_prices(self):
        for route, model in (("claude-subscription", "claude-opus-5-5"), ("codex-subscription", "gpt-6.2-sol"),
                             ("openai-api", "gpt-6-luna")):
            with self.subTest(route=route):
                self.assertFalse(W.guard_ceiling(route, None, None, go=True)[1])
                _, ok, words = W.guard_ceiling(route, None, None, go=True, prices=None,
                                               prices_error="prices: promotional price refused")
                self.assertFalse(ok)
                self.assertIn("promotional price refused", words)

                def failing_snap(r, m):
                    raise SystemExit(f"prices: {r} listing-only refused")

                args = argparse.Namespace(scenario="working-day-smoke-1.0", route=route, model=model,
                                          side_model=None, arms="A", start="10:00", go=True, dry_run=False,
                                          pilot=False, ceiling_usd=100.0 if route == "openai-api" else None,
                                          reserve=100.0 if route != "openai-api" else None,
                                          account_free="owner" if route != "openai-api" else None,
                                          pin=None, port=None, workdir=tempfile.gettempdir(),
                                          client_home=None, site_data=None)
                plan = W.make_plan(args, SMOKE, now=at(9, 0), resolve=lambda *a, **k: [], snap=failing_snap)
                self.assertIsNone(plan["prices"])
                self.assertIn("listing-only refused", plan["prices_error"])
                checks = dict((n, (o, w)) for n, o, w in W.guards(args, SMOKE, plan))
                self.assertFalse(checks["ceiling"][0])
                self.assertIn("listing-only refused", checks["ceiling"][1])

        # A subscription route with a valid snapshot (`prices` dict) and no reference estimate yet still passes
        _, ok, _ = W.guard_ceiling("claude-subscription", None, None, go=True, prices={"entries": []})
        self.assertTrue(ok)


class PublicLineIdentityScrub(unittest.TestCase):
    """Raw gateway account ids and provider response ids are hashed deterministically on publish."""

    def test_public_line_scrubs_raw_account_and_response_ids_idempotently(self):
        raw_acct = "a." + "x9k2m4p6q8r0t2v4w6y8"
        raw_rid = "resp" + "_" + "0123456789abcdef0123456789abcdef"
        raw_nonhex_rid = "resp" + "_" + "AbCdEfGhIjKlMnOp-123"
        row = {"ev": "answer", "provimux_account": raw_acct, "account": raw_acct, "response_id": raw_rid,
               "note": f"seen {raw_nonhex_rid} x-org-quota: 12 retry-after: 5 x-custom-limit: 99",
               "header_names": ["x-ratelimit-limit-requests"],
               "limit_headers": {"x-ratelimit-limit-requests": "10000", "x-org-quota": "4",
                                 "x-custom-limit": "50", "retry-after": "2"}}
        once = json.loads(WA.public_line(json.dumps(row)))
        self.assertRegex(once["provimux_account"], r"^sha12:[0-9a-f]{12}$")
        self.assertEqual(once["account"], once["provimux_account"])
        self.assertRegex(once["response_id"], r"^sha12:[0-9a-f]{12}$")
        self.assertNotIn(raw_nonhex_rid, once["note"])
        self.assertIn("sha12:", once["note"])
        self.assertNotIn(": 12", once["note"])
        self.assertNotIn(": 5", once["note"])
        self.assertNotIn(": 99", once["note"])
        self.assertEqual(once["limit_headers"], {})
        self.assertEqual(once["header_names"], ["x-ratelimit-limit-requests"])
        # Idempotent and preserves neutral account-N labels
        self.assertEqual(json.loads(WA.public_line(json.dumps(once))), once)
        neutral = json.loads(WA.public_line(json.dumps({"ev": "answer", "provimux_account": "account-1"})))
        self.assertEqual(neutral["provimux_account"], "account-1")

    def test_run_1_has_no_raw_account_response_ids_or_ratelimit_values(self):
        import glob
        import re
        raw_acct = re.compile(r"\b[as]\.[a-z0-9]{8,}\b")
        raw_resp = re.compile(r"\b" + "resp" + r"_[A-Za-z0-9_-]{8,}\b")
        raw_rl = re.compile(r'"x-ratelimit-[^"]+"\s*:')
        for path in sorted(glob.glob(os.path.join(RUN1, "**", "*"), recursive=True)):
            if not os.path.isfile(path):
                continue
            with open(path, errors="replace") as f:
                text = f.read()
            self.assertIsNone(raw_acct.search(text), path)
            self.assertIsNone(raw_resp.search(text), path)
            self.assertIsNone(raw_rl.search(text), path)

    def test_no_run_after_run_1_has_a_raw_session_or_provider_id(self):
        import glob
        for path in sorted(glob.glob(os.path.join(os.path.dirname(RUN1), "*", "**", "*"), recursive=True)):
            if not os.path.isfile(path) or path.startswith(RUN1 + os.sep):     # run 1 came before the rule
                continue
            with open(path, errors="replace") as f:
                text = f.read()
            for identifier in (SS.SESSION_ID, SS.PROVIDER_ID):
                self.assertFalse(bool(identifier.search(text)), path)       # names the file, never the value


if __name__ == "__main__":
    unittest.main()
