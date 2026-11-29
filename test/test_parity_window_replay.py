"""The first real window (2026-11-29, the Codex plan, gpt-6.1-terra) replayed from its real-shape fixture: the
scratch gateway's request logs, the long session's recorder files and the window's raw rows of its baselines, controls
and rounds 0 and 1, every identifying value replaced (test/fixtures/parity_window/make_fixture.py). No network, no
model, no Provimux.

What the window showed, and what each test holds:
- the session arm counted none of its samples, "no account named on the answer": the account marker of a WebSocket
  answer is at the top level of the turn's `response.created` frame, where neither the recorder nor the runner read it;
- its WebSocket connections were "not split": Provimux sent their turns upstream over HTTP, one numbered `API REQUEST
  n` per turn, which the runner did not pair with the client's turns;
- the gw baseline was recorded with role `check` (its prompt ends in the check's words, after a developer message).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import parity as W  # noqa: E402
import parity_session as S  # noqa: E402
import parity_upstream as U  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "parity_window", "2026-11-29-terra")
LOGS = os.path.join(FIX, "pmx", "writable")
RAW = os.path.join(FIX, "raw.jsonl")


def sent_of(raw=RAW):
    w, _ = W.replay_window(raw, rounds=12)
    return w.sent


class TestRealLogs(unittest.TestCase):
    def setUp(self):
        self.rows, self.unmatched = U.window_rows(LOGS, sent_of())

    def test_every_websocket_connection_is_split_into_its_turns(self):
        self.assertEqual(self.unmatched, 0)
        self.assertEqual([r for r in self.rows if r.get("websocket_unsplit")], [])
        session = [r for r in self.rows if r["arm"] == "session"]
        # the baseline, two controls (c-1 primed only: off its size), four samples primed and checked
        self.assertEqual(sorted((U.sample_label(r["sample"]), r["role"]) for r in session), sorted(
            [("session-base", "baseline"), ("session-c-1", "control-prime"), ("session-c-2", "control-prime"),
             ("session-c-2", "control")]
            + [(f"session-real-{a}s-r{n}", role) for a in (300, 1800) for n in (0, 1) for role in ("prime", "check")]))
        for r in session:
            # Pi spoke WebSocket to the gateway; the gateway went on over HTTP (SSE)
            self.assertEqual(r["upstream"]["transport"], "sse", r["sample"])
            self.assertEqual(r["upstream"]["status"], 200)
            self.assertEqual(r["upstream"]["attempts"], 1)
            self.assertIsNotNone(r["usage"])

    def test_the_account_is_read_from_the_turn_s_response_created(self):
        for r in self.rows:
            self.assertEqual(r["account"], U.h12("codex-login-1"), (r["sample"], r["role"]))
            self.assertEqual(r["auth_kind"], "oauth")

    def test_a_check_turn_is_told_from_its_priming_and_keeps_its_prefix(self):
        checks = [r for r in self.rows if r["arm"] == "session" and r["role"] == "check"]
        self.assertEqual(len(checks), 4)
        for r in checks:
            self.assertTrue(r["fingerprints"]["prefix_same_as_priming"], r["sample"])
            self.assertTrue(r["cache_key"]["equals_client_session"])
            self.assertGreater(r["usage"]["cache_read"], 23000)

    def test_the_baselines_are_recorded_as_baselines(self):
        base = {U.sample_label(r["sample"]): r["role"] for r in self.rows if r["sample"].endswith("-base")}
        self.assertEqual(base, {"gw-base": "baseline", "session-base": "baseline"})

    def test_the_record_is_complete(self):
        w, _ = W.replay_window(RAW, rounds=12)
        tmp = tempfile.mkdtemp(prefix="gt-parity-replay-")
        self.addCleanup(shutil.rmtree, tmp, True)

        class Gw:
            dir = os.path.join(FIX, "pmx")
        out = W.write_upstream(tmp, Gw, w, say=lambda *a: None)
        self.assertEqual((out["complete"], out["not_split"]), (True, None))
        rows = [json.loads(x) for x in open(os.path.join(tmp, "upstream-public.jsonl"))]
        self.assertEqual(len(rows), 23)
        for r in rows:
            # the public projection names an account by a hash, never by its label
            self.assertTrue(r["account"].startswith("sha12:"))


class TestReplay(unittest.TestCase):
    def test_the_session_samples_count_once_the_answers_are_named(self):
        out = W.replay(RAW, LOGS)
        self.assertEqual(out["before"]["session"], {"not counted": 4})
        self.assertEqual(out["named"], 4)
        self.assertEqual(out["outcomes"], {a: {"counted": 4} for a in ("own", "pi", "gw", "session")})
        self.assertIsNone(out["broken"])
        for age in (300, 1800):
            c = out["comparisons"][f"session~gw|real|{age}"]
            self.assertEqual((c["n"], c["b"], c["c"]), (2, 0, 0))

    def test_without_the_gateway_s_log_the_arm_counts_nothing_and_is_broken(self):
        empty = tempfile.mkdtemp(prefix="gt-parity-nolog-")
        self.addCleanup(shutil.rmtree, empty, True)
        out = W.replay(RAW, empty)
        self.assertEqual(out["named"], 0)
        self.assertEqual(out["outcomes"]["session"], {"not counted": 4})
        self.assertEqual(out["broken"]["session"]["samples"], 4)
        self.assertIn("no account named on the answer", out["broken"]["session"]["why"])

    def test_the_replay_from_the_command_line_prints_counts_only(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, "harness", "parity.py"), "replay", "--scratch", FIX],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["outcomes"]["session"], {"counted": 4})
        self.assertNotIn("gt-fx0129aa", p.stdout)
        self.assertNotIn("codex-login", p.stdout)


class TestSessionRecords(unittest.TestCase):
    """The session driver reads the account where the fixed recorder writes it (parity_recorder.ts: the frame's top
    level, recorded on the `created` record), with the auth kind."""

    def records(self):
        name = "gt-fx0129aa-session-real-300s-r0-session-005.jsonl"
        return [json.loads(x) for x in open(os.path.join(FIX, "records", name))]

    def driver(self):
        d = S.SessionDriver.__new__(S.SessionDriver)
        d.W, d.route, d.model = W, "codex-subscription", "gpt-6.1-terra"
        return d

    def test_the_window_s_own_records_name_no_account(self):
        ph = S.phases(self.records())
        r = self.driver()._result(ph["prime"], "s")
        self.assertIsNone(r["account"])     # as the window saw it: the old recorder wrote null

    def test_a_created_record_with_the_marker_names_the_answer(self):
        recs = self.records()
        for x in recs:
            if x["ev"] == "created":
                x.update(provimux_account="codex-login-1", auth_kind="oauth")
        ph = S.phases(recs)
        d = self.driver()
        p, c = d._result(ph["prime"], "s"), d._result(ph["check"], "s")
        self.assertEqual(p["account"], "gw:" + W.h12("codex-login-1"))
        self.assertEqual(p["account"], c["account"])
        self.assertEqual(p["auth_kinds"], ["oauth"])
        self.assertEqual((p["calls"], c["calls"], p["transport"]), (1, 1, "websocket"))


if __name__ == "__main__":
    unittest.main()
