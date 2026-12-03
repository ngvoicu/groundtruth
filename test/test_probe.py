"""harness/probe.py: the loop against a fake client and a fake clock (no client is run, nothing is sent).

    python3 -m unittest discover -s test -p "test_*.py"
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
sys.path.insert(0, HERE)
import clients as C  # noqa: E402
import day_clock  # noqa: E402
import probe  # noqa: E402

SHARED, BLOCK = 18000, 7000  # the client's own prompt, and a sample's block


class FakeClock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        if seconds > 0:
            self.t += seconds


class FakeClient:
    """A client whose cache of a sample's block lives `ttl` seconds from the start of its priming. Every request
    takes `took` seconds. Hooks: fail(handle) for a check that fails, refuse_prime(n), calls(handle), ttls(n)."""

    def __init__(self, clock, ttl, took=5.0, cumulative=False):
        self.clock, self.ttl, self.took, self.cumulative = clock, ttl, took, cumulative
        self.primed, self.requests, self.resumes = {}, 0, []
        self.fail, self.refuse_prime, self.calls, self.write_ttl, self.prime_took = set(), {}, {}, {}, {}
        self.models = {}  # handle -> the model a check's reply names (None: no model evidence)

    def start(self, prompt):
        n = self.requests
        self.requests += 1
        if n in self.refuse_prime:
            raise C.Refused(self.refuse_prime[n], "You've hit your usage limit")
        handle = f"s{n}"
        self.primed[handle] = self.clock.now()
        self.clock.t += self.prime_took.get(n, self.took)
        total = SHARED + (0 if "<doc>" not in prompt else BLOCK)
        u = {"total": total, "cached": SHARED if n else 0, "write": total - SHARED, "calls": 1, "model": "m"}
        if n in self.write_ttl:
            u["write_" + self.write_ttl[n]] = BLOCK
        return handle, u

    def resume(self, handle, prompt):
        self.requests += 1
        self.resumes.append(handle)
        if handle in self.fail:
            raise C.ClientError("connection reset")
        warm = self.clock.now() - self.primed[handle] < self.ttl
        self.clock.t += self.took
        u = {"total": SHARED + BLOCK + 20, "cached": SHARED + (BLOCK if warm else 0), "write": 20 if warm else BLOCK + 20,
             "calls": self.calls.get(handle, 1), "model": self.models.get(handle, "m")}
        return u


def go(client, clock, ages=("2.5m", "5m", "7.5m"), replicas=1):
    events, names = [], {}

    def detail(text):  # the console log: where the client's own id of each numbered session goes
        if text.startswith("session "):
            n, handle = text[len("session "):].split(": ", 1)
            names[int(n)] = handle
    secs = [probe.parse_age(a) for a in ages]
    reason = probe.run_probe(client, ages=secs, labels=list(ages), replicas=replicas, words=10, salt="t",
                             log=events.append, clock=clock, detail=detail)
    for e in events:  # a public line names a session by its number; the tests look its id up in the console log
        if "session" in e:
            e["handle"] = names[e["session"]]
    return reason, events


def checks(events):
    return [(e["age"], e["warm"]) for e in events if e["event"] == "check"]


class Loop(unittest.TestCase):
    def test_a_cache_of_6_minutes_gives_warm_warm_cold(self):
        clock = FakeClock()
        reason, ev = go(FakeClient(clock, ttl=360), clock)
        self.assertIsNone(reason)
        self.assertEqual(checks(ev), [("control", True), ("2.5m", True), ("5m", True), ("7.5m", False)])
        self.assertEqual(ev[-1]["event"], "done")

    def test_the_control_comes_first_and_two_misses_end_after_five_requests(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=10)
        reason, ev = go(c, clock)
        self.assertEqual(reason, "no-observable-cache")
        # Baseline, the control's priming, its check; then the second control (a fresh session), primed and checked.
        self.assertEqual(c.requests, 5)
        self.assertEqual([e["event"] for e in ev], ["baseline", "prime", "check", "prime", "check", "stop"])
        self.assertEqual(ev[-1]["reason"], "no-observable-cache")

    def test_the_control_is_checked_before_any_other_priming(self):
        clock = FakeClock()
        reason, ev = go(FakeClient(clock, ttl=3600), clock)
        kinds = [(e["event"], e.get("age")) for e in ev]
        self.assertEqual(kinds[:3], [("baseline", None), ("prime", "control"), ("check", "control")])
        self.assertEqual(ev[2]["ageSec"], 30.0)

    def test_a_failed_check_is_not_sent_again(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600)
        c.fail.add("s5")  # request numbers: baseline 0, control 1, its check 2, then 7.5m 3, 5m 4, 2.5m 5
        reason, ev = go(c, clock)
        self.assertIsNone(reason)
        self.assertEqual(c.resumes.count("s5"), 1)
        failed = [e for e in ev if e["event"] == "check-failed"]
        self.assertEqual([(e["age"], e["handle"]) for e in failed], [("2.5m", "s5")])
        self.assertEqual([a for a, _ in checks(ev)], ["control", "5m", "7.5m"])

    def test_a_quota_refusal_while_priming_ends_the_run_unchecked(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600)
        c.refuse_prime[4] = "quota"  # after the control's check (request 3), the second sample's priming
        reason, ev = go(c, clock)
        self.assertEqual(reason, "quota")
        self.assertEqual(checks(ev), [("control", True)])  # the sample primed before the refusal is not checked
        self.assertEqual(ev[-1]["event"], "stop")
        self.assertEqual(c.requests, 5)
        self.assertEqual(len([e for e in ev if e["event"] == "retry"]), 0)

    def test_a_quota_refusal_on_a_check_ends_the_run(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600)
        orig = c.resume

        def resume(handle, prompt):
            if handle == "s3":
                c.requests += 1
                raise C.Refused("quota", "usage limit")
            return orig(handle, prompt)
        c.resume = resume
        reason, ev = go(c, clock)
        self.assertEqual(reason, "quota")
        self.assertNotIn("7.5m", [a for a, _ in checks(ev)])

    def test_a_two_request_check_is_not_counted(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600)
        c.calls["s4"] = 2
        reason, ev = go(c, clock)
        invalid = [e for e in ev if e["event"] == "check-invalid"]
        self.assertEqual([e["age"] for e in invalid], ["5m"])
        self.assertNotIn("5m", [a for a, _ in checks(ev)])

    def test_a_check_with_no_count_of_requests_is_not_counted(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600)
        c.calls["s4"] = None
        reason, ev = go(c, clock)
        self.assertEqual([e["age"] for e in ev if e["event"] == "check-invalid"], ["5m"])

    def test_a_late_check_is_flagged(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=36000)
        c.prime_took[4] = 600  # the 2.5m sample's priming blocks the loop for 10 minutes; the 5m check waits behind it
        reason, ev = go(c, clock, ages=("2.5m", "5m"))
        late = {e["age"]: e["late"] for e in ev if e["event"] == "check"}
        self.assertTrue(late["5m"])
        self.assertTrue(late["2.5m"])
        self.assertFalse(late["control"])

    def test_ages_count_from_the_start_of_the_priming(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600, took=20.0)
        reason, ev = go(c, clock, ages=("2.5m",))
        two = next(e for e in ev if e["event"] == "check" and e["age"] == "2.5m")
        self.assertEqual(two["realAgeSec"], 150)

    def test_a_change_of_written_lifetime_ends_the_run(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600)
        c.write_ttl.update({1: "1h", 3: "1h", 4: "5m"})
        reason, ev = go(c, clock)
        self.assertEqual(reason, "tier-changed")

    def test_a_cumulative_client_is_read_as_the_difference(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=3600, cumulative=True)
        orig = c.resume

        def resume(handle, prompt):  # Codex: the thread's running total, the priming included
            u = orig(handle, prompt)
            return {**u, "total": u["total"] + SHARED + BLOCK, "cached": u["cached"] + SHARED, "write": u["write"] + BLOCK}
        c.resume = resume
        reason, ev = go(c, clock, ages=("2.5m",))
        control = next(e for e in ev if e["event"] == "check" and e["age"] == "control")
        self.assertTrue(control["warm"])
        self.assertEqual(control["usage"]["cached"], SHARED + BLOCK)
        self.assertEqual(control["usage"]["raw"]["cached"], 2 * SHARED + BLOCK)


class Main(unittest.TestCase):
    def setUp(self):
        day_clock.pin(self, probe)  # the day rule reads 10:00, whatever the hour the tests run

    def test_an_own_client_needs_its_state_folder(self):
        for harness in ("claude", "codex", "devin", "muse"):
            with self.subTest(harness=harness), self.assertRaisesRegex(SystemExit, "client-home"):
                probe.main(["--harness", harness, "--model", "m", "--label", "X", "--out", "/nonexistent/out", "--client-home", ""])

    def test_the_dry_run_records_the_isolation_and_sends_nothing(self):
        import io
        import json
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            probe.main(["--harness", "claude", "--model", "m", "--label", "X", "--out", "/nonexistent/out", "--dry-run",
                        "--client-env", "CLAUDE_CODE_PROMPT_CACHE_TTL=5m"])
        start = json.loads(buf.getvalue().splitlines()[0])
        self.assertEqual(start["isolation"], {"home": "dedicated", "HOME": "throwaway", "work": "temporary"})
        self.assertEqual(start["client_env"], {"CLAUDE_CODE_PROMPT_CACHE_TTL": "5m"})
        self.assertNotIn("/", "".join(start["command"]["prime"]).replace("<", "").replace(">", ""))
        self.assertIn("nothing sent", buf.getvalue())
        self.assertFalse(os.path.exists("/nonexistent/out"))


class WorkFolder(unittest.TestCase):
    def setUp(self):
        day_clock.pin(self, probe)  # the day rule reads 10:00, whatever the hour the tests run

    def test_a_working_folder_inside_a_checkout_is_refused(self):
        # Review finding 1: a repository-local TMPDIR put the client's working folder inside the checkout.
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            repo_tmp = os.path.join(probe.ROOT, ".probe-test-tmp-" + os.path.basename(t))
            os.makedirs(repo_tmp)
            try:
                with mock.patch.object(tempfile, "tempdir", repo_tmp), \
                        mock.patch.object(C, "state_folder", return_value=t), \
                        mock.patch.object(C.Codex, "version", return_value="x"), \
                        mock.patch.object(probe, "run_probe") as rp:
                    with self.assertRaisesRegex(SystemExit, "inside the repository"):
                        probe.main(["--harness", "codex", "--model", "m", "--replicas", "0", "--label", "w",
                                    "--out", os.path.join(t, "out")])
                    rp.assert_not_called()
            finally:
                import shutil
                shutil.rmtree(repo_tmp, ignore_errors=True)


class Effort(unittest.TestCase):
    def start(self, *args):
        import io
        import json
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            probe.main(["--model", "m", "--label", "X", "--out", "/nonexistent/out", "--dry-run", *args])
        return json.loads(buf.getvalue().splitlines()[0])

    def test_devin_records_the_level_its_model_id_asks(self):
        # Review finding 12: DV11 and DV17 recorded "low" while their ids ask none and medium.
        for model, effort in (("nemotron-3-5-super-none", "none"), ("swe-2-medium", "medium"), ("claude-opus-5-5-low", "low")):
            self.assertEqual(self.start("--harness", "devin", "--model", model)["effort"], effort)

    def test_other_clients_record_the_level_they_pass(self):
        self.assertEqual(self.start("--harness", "codex", "--effort", "low")["effort"], "low")


class Waves(unittest.TestCase):
    """M-3: an age's samples are primed in three waves at least five minutes apart."""

    def test_the_samples_of_an_age_are_primed_five_minutes_apart(self):
        clock = FakeClock()
        c = FakeClient(clock, ttl=36000)
        primed = []
        orig = c.start

        def start(prompt):
            primed.append(clock.now())
            return orig(prompt)
        c.start = start
        events = []
        probe.run_probe(c, ages=[150, 300], labels=["2.5m", "5m"], replicas=3, words=10, salt="t", log=events.append,
                        clock=clock)
        by_age = {}
        for e in events:
            if e["event"] == "prime" and e["age"] != "control":
                by_age.setdefault(e["age"], []).append(e["wave"])
        self.assertEqual(by_age, {"5m": [0, 1, 2], "2.5m": [0, 1, 2]})
        starts = primed[2:]  # after the baseline and the control
        waves = [starts[0], starts[2], starts[4]]
        self.assertGreaterEqual(waves[1] - waves[0], 300)
        self.assertGreaterEqual(waves[2] - waves[1], 300)
        checks = [e for e in events if e["event"] == "check" and e["age"] != "control"]
        self.assertEqual(len(checks), 6)
        self.assertFalse(any(e["late"] for e in checks))

    def test_one_wave_when_asked(self):
        clock = FakeClock()
        reason, ev = go(FakeClient(clock, ttl=36000), clock, ages=("2.5m",), replicas=3)
        self.assertIsNone(reason)


class Fillers(unittest.TestCase):
    def test_each_sample_has_its_own_block(self):
        for filler in probe.FILLERS:
            a, b = probe.prime_prompt("x-1", 600, filler), probe.prime_prompt("x-2", 600, filler)
            self.assertNotEqual(a, b)
            self.assertNotIn("x-2", a)
        self.assertIn("1. Entry 1 of list x-1", probe.prime_prompt("x-1", 600, "list"))

    def test_every_new_session_names_groundtruth_first(self):
        # A vendor that lists sessions in the account (Devin) shows them as groundtruth's.
        for prompt in (probe.prime_prompt("x-1", 60), probe.baseline_prompt("x")):
            self.assertTrue(prompt.startswith("groundtruth cache measurement"))

    def test_custom_ages_join_the_start_of_the_ladder(self):
        ages, labels = probe.ages_of("std", "10m,15m")
        self.assertEqual(labels, ["2.5m", "5m", "7.5m", "10m", "15m"])


if __name__ == "__main__":
    unittest.main()
