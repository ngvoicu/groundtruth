"""Unit tests for WDB-07 cost, retry, process-group, claim-lock, SIGTERM, and same-day parity hardening."""
import argparse
import fcntl
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))

import parity as P  # noqa: E402
import workday as W  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_report as WR  # noqa: E402
import workday_schema as WS  # noqa: E402


def _anthropic_prices():
    return {
        "schema": "workday-prices-1",
        "entries": [{
            "ref": "anthropic/claude-sonnet-5-5",
            "billing": "per_use",
            "cache_short_s": 300,
            "cache_long_s": 3600,
            "rates": [
                {"meter": "input", "usd_per_million": 2.0, "lifetime_s": None},
                {"meter": "output", "usd_per_million": 10.0, "lifetime_s": None},
                {"meter": "cache_read", "usd_per_million": 0.1, "lifetime_s": None},
                {"meter": "cache_write", "usd_per_million": 2.5, "lifetime_s": 300},
                {"meter": "cache_write", "usd_per_million": 4.0, "lifetime_s": 3600},
            ],
            "tiers": [],
            "next_change": None,
            "introductory": None,
            "retention": None,
            "service_tiers": [{
                "value": "priority",
                "rates": [
                    {"meter": "input", "usd_per_million": 4.0, "lifetime_s": None},
                    {"meter": "output", "usd_per_million": 20.0, "lifetime_s": None},
                    {"meter": "cache_read", "usd_per_million": 0.2, "lifetime_s": None},
                    {"meter": "cache_write", "usd_per_million": 5.0, "lifetime_s": 300},
                    {"meter": "cache_write", "usd_per_million": 8.0, "lifetime_s": 3600},
                ],
                "tiers": [],
                "next_change": None,
            }],
        }],
    }


def _arm_manifest(model="claude-sonnet-5-5"):
    return {
        "id": "A",
        "sessions": [{"session": "main", "model": model, "entry": f"anthropic/{model}", "window_tokens": 200000}],
        "extension_log": None,
    }


class ServiceTierPricing(unittest.TestCase):
    def _run_requests(self, answer_extra):
        with tempfile.TemporaryDirectory() as d:
            rec = os.path.join(d, "main-recorder.jsonl")
            with open(rec, "w") as f:
                f.write(json.dumps({"t": "2026-12-13T08:30:00.000Z", "ev": "request",
                                    "model": "claude-sonnet-5-5"}) + "\n")
                ans = {
                    "t": "2026-12-13T08:30:02.000Z",
                    "ev": "answer",
                    "type": "message_stop",
                    "model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 1_000_000, "output_tokens": 0,
                              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                }
                ans.update(answer_extra)
                f.write(json.dumps(ans) + "\n")
            rows, _ = WR.requests_of(d, _anthropic_prices(), _arm_manifest())
            return rows

    def test_priority_tier_is_carried_and_priced(self):
        rows = self._run_requests({"service_tier": "priority"})
        self.assertEqual(rows[0]["service_tier"], "priority")
        self.assertAlmostEqual(rows[0]["usd"], 4.0, places=6)

    def test_nested_usage_service_tier_is_carried(self):
        rows = self._run_requests({
            "usage": {"input_tokens": 1_000_000, "output_tokens": 0,
                      "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                      "service_tier": "priority"},
        })
        self.assertEqual(rows[0]["service_tier"], "priority")
        self.assertAlmostEqual(rows[0]["usd"], 4.0, places=6)

    def test_openai_default_and_standard_price_at_standard_rate(self):
        for wire in ("default", "standard", None):
            rows = self._run_requests({"service_tier": wire})
            self.assertAlmostEqual(rows[0]["usd"], 2.0, places=6)

    def test_unknown_service_tier_refuses_loudly(self):
        with self.assertRaises(SystemExit) as ctx:
            self._run_requests({"service_tier": "ultrafast"})
        self.assertIn("ultrafast", str(ctx.exception))

    def test_public_row_round_trips_priority_tier_through_write_and_check_record(self):
        run1 = os.path.join(ROOT, "results", "workday", "2026-12-01-openai-api-gpt-6.2-astra")
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(root, "plan", "workday"))
            shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"),
                        os.path.join(root, "plan", "workday"))
            run_dir = os.path.join(root, "results", "workday", os.path.basename(run1))
            shutil.copytree(run1, run_dir)

            # Add a 2x "priority" service tier to each entry in prices.json.
            prices_path = os.path.join(run_dir, "prices.json")
            with open(prices_path) as f:
                prices = json.load(f)
            for ent in prices["entries"]:
                doubled_rates = [dict(rt, usd_per_million=rt["usd_per_million"] * 2) for rt in ent["rates"]]
                doubled_tiers = [
                    dict(t, rates=[dict(rt, usd_per_million=rt["usd_per_million"] * 2) for rt in t["rates"]])
                    for t in ent.get("tiers") or []
                ]
                ent["service_tiers"] = [{"value": "priority", "rates": doubled_rates,
                                         "tiers": doubled_tiers, "next_change": None}]
            with open(prices_path, "w") as f:
                json.dump(prices, f, indent=1)

            # Tag the first main answer of arm A as "priority" (all others remain wire "default").
            main_rec = os.path.join(run_dir, "A", "main-recorder.jsonl")
            with open(main_rec) as f:
                rec_rows = [json.loads(ln) for ln in f if ln.strip()]
            tagged_at = None
            for row in rec_rows:
                if row.get("ev") == "answer" and tagged_at is None:
                    row["service_tier"] = "priority"
                    tagged_at = row["t"]
            self.assertIsNotNone(tagged_at)
            with open(main_rec, "w") as f:
                f.writelines(json.dumps(r) + "\n" for r in rec_rows)

            # Append a native_compaction event with nested priority service_tier on arm A's side session.
            side_ev = os.path.join(run_dir, "A", "side-events.jsonl")
            comp_usage = {"input_tokens": 100_000, "output_tokens": 10_000,
                          "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                          "service_tier": "priority"}
            comp_ts = WR.ts_of(tagged_at) + 60.0
            with open(side_ev, "a") as f:
                f.write(json.dumps({"at": comp_ts, "type": "native_compaction", "client": "claude-code",
                                    "reason": "manual", "tokensBefore": 100_000, "usage": comp_usage}) + "\n")

            # Round-trip through workday_report.write() and workday_schema.check_record().
            record, stale = WR.write(run_dir, root=root)
            self.assertIn("A/requests.jsonl", stale)
            parsed = {arm["id"]: WS.read_jsonl(os.path.join(run_dir, arm["id"], "requests.jsonl"))
                      for arm in record["arms"]}
            self.assertEqual(WS.check_record(record, parsed, root=root), [])

            arm_a = parsed["A"]
            prio_work = [r for r in arm_a if r["kind"] == "work" and r.get("service_tier") == "priority"]
            prio_comp = [r for r in arm_a if r["kind"] == "compaction" and r.get("service_tier") == "priority"]
            default_work = [r for r in arm_a if r["kind"] == "work" and r["done"] != tagged_at]
            self.assertEqual(len(prio_work), 1)
            self.assertEqual(prio_work[0]["done"], tagged_at)
            self.assertEqual(len(prio_comp), 1)
            self.assertGreater(prio_comp[0]["usd"], 0)
            # Wire "default" rows omit service_tier so existing standard requests.jsonl files stay byte-identical.
            self.assertTrue(default_work)
            self.assertTrue(all("service_tier" not in r for r in default_work))

            # Removing service_tier from the serialized row must trigger check_record's re-pricing mismatch.
            broken = {k: [dict(r) for r in v] for k, v in parsed.items()}
            for r in broken["A"]:
                if r.get("service_tier") == "priority":
                    r.pop("service_tier")
            problems = WS.check_record(record, broken, root=root)
            self.assertTrue(any("the snapshot gives" in p for p in problems), problems)

            # Non-string or empty service_tier is rejected by check_record.
            bad_type = {k: [dict(r) for r in v] for k, v in parsed.items()}
            bad_type["A"][0]["service_tier"] = 123
            self.assertTrue(any("service_tier must be a non-empty string" in p
                                for p in WS.check_record(record, bad_type, root=root)))


class FakeProc:
    def __init__(self, lines, rc=0):
        self.stdout = io.BytesIO("".join(json.dumps(x) + "\n" for x in lines).encode())
        self.stdin = io.BytesIO()
        self.returncode = rc
        self.pid = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


class ClaudeCompactionUsage(unittest.TestCase):
    def _step(self, kind, events):
        with tempfile.TemporaryDirectory() as d:
            arm_dir = os.path.join(d, "C")
            os.makedirs(os.path.join(arm_dir, "work"), exist_ok=True)
            sess = WA.ClaudeCodeSession(
                "C", "main", "claude-sonnet-5-5",
                WA.own_env(arm_dir, "anthropic-api", {"GT_KEY": "sk-ant-test-not-real"}),
                arm_dir, d, "/usr/bin/true", "medium",
                say=lambda *a: None,
                popen=lambda argv, **kw: FakeProc(events),
                probe=lambda *a, **k: None,
            )
            try:
                sess.step(kind, None if kind == "compact" else "hello")
            finally:
                sess.close()
            ev_path = os.path.join(arm_dir, "records", "main-events.jsonl")
            with open(ev_path) as f:
                ev_rows = [json.loads(line) for line in f if line.strip()]
            comp = [r for r in ev_rows if r.get("type") == "native_compaction"]
            priced, _ = WR.requests_of(os.path.join(arm_dir, "records"), _anthropic_prices(), _arm_manifest())
            return comp, priced

    def test_compact_attaches_nonzero_result_usage_and_prices_it(self):
        usage = {"input_tokens": 500_000, "output_tokens": 100_000,
                 "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        comp, priced = self._step("compact", [
            {"type": "system", "subtype": "compact_boundary",
             "compact_metadata": {"trigger": "manual", "pre_tokens": 90000}},
            {"type": "result", "subtype": "success", "result": "Compacted", "usage": usage},
        ])
        self.assertEqual(len(comp), 1)
        self.assertEqual(comp[0]["usage"], usage)
        self.assertEqual(len(priced), 1)
        self.assertFalse(priced[0]["cost_unknown"])
        self.assertAlmostEqual(priced[0]["usd"], 2.0, places=6)  # 0.5M*2 + 0.1M*10

    def test_compact_without_boundary_records_manual_native_compaction(self):
        usage = {"input_tokens": 250_000, "output_tokens": 0,
                 "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        comp, priced = self._step("compact", [
            {"type": "result", "subtype": "success", "result": "Compacted", "usage": usage},
        ])
        self.assertEqual(len(comp), 1)
        self.assertEqual(comp[0]["reason"], "manual")
        self.assertAlmostEqual(priced[0]["usd"], 0.5, places=6)

    def test_zero_result_usage_stays_unknown(self):
        comp, priced = self._step("compact", [
            {"type": "system", "subtype": "compact_boundary",
             "compact_metadata": {"trigger": "manual", "pre_tokens": 90000}},
            {"type": "result", "subtype": "success", "result": "Compacted",
             "usage": {"input_tokens": 0, "output_tokens": 0}},
        ])
        self.assertEqual(len(comp), 1)
        self.assertIsNone(comp[0]["usage"])
        self.assertTrue(priced[0]["cost_unknown"])
        self.assertIsNone(priced[0]["usd"])

    def test_assistant_usage_is_not_double_counted_into_compaction(self):
        usage = {"input_tokens": 100_000, "output_tokens": 10_000,
                 "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        comp, priced = self._step("message", [
            {"type": "system", "subtype": "compact_boundary",
             "compact_metadata": {"trigger": "auto", "pre_tokens": 120000}},
            {"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet-5-5",
                                              "content": [{"type": "text", "text": "ok"}], "usage": usage}},
            {"type": "result", "subtype": "success", "result": "ok", "usage": usage},
        ])
        self.assertEqual(len(comp), 1)
        self.assertIsNone(comp[0]["usage"])
        self.assertEqual(len([r for r in priced if r["usd"]]), 1)


class RetryAndProcessGroup(unittest.TestCase):
    def test_own_env_disables_claude_code_retries(self):
        with tempfile.TemporaryDirectory() as d:
            for route in ("anthropic-api", "claude-subscription"):
                env = WA.own_env(d, route, {"GT_KEY": "k"})
                self.assertEqual(env.get("CLAUDE_CODE_MAX_RETRIES"), "0")

    def test_own_session_uses_start_new_session_and_kills_process_group(self):
        with tempfile.TemporaryDirectory() as d:
            arm_dir = os.path.join(d, "C")
            os.makedirs(os.path.join(arm_dir, "work"), exist_ok=True)
            seen_kw = {}

            def cap_popen(argv, **kw):
                seen_kw.update(kw)
                return FakeProc([])

            sess = WA.ClaudeCodeSession(
                "C", "main", "claude-sonnet-5-5", {}, arm_dir, d, "/usr/bin/true", "medium",
                say=lambda *a: None, popen=cap_popen, probe=lambda *a, **k: None,
            )
            try:
                sess.step("message", "hi")
                self.assertTrue(seen_kw.get("start_new_session"))

                child_pid_file = os.path.join(d, "child.pid")
                code = (
                    "import os, signal, subprocess, sys, time; "
                    "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                    "c = subprocess.Popen([sys.executable, '-c', "
                    "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)']); "
                    f"open({child_pid_file!r}, 'w').write(str(c.pid)); "
                    "time.sleep(30)"
                )
                proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
                deadline = time.monotonic() + 5.0
                while not os.path.exists(child_pid_file) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(os.path.exists(child_pid_file))
                with open(child_pid_file) as f:
                    child_pid = int(f.read().strip())
                sess.proc = proc
                sess._terminate(wait_s=0.15)
                self.assertIsNotNone(proc.poll())
                # Give kernel a brief moment to reap the grandchild killed via SIGKILL to the pgrp.
                dead = False
                for _ in range(50):
                    try:
                        os.kill(child_pid, 0)
                    except ProcessLookupError:
                        dead = True
                        break
                    time.sleep(0.02)
                self.assertTrue(dead, f"grandchild {child_pid} survived process-group SIGKILL")
            finally:
                sess.close()


class WorkdayClaimAndParityExclusion(unittest.TestCase):
    def test_claim_checks_guards_under_flock_and_rejects_duplicate(self):
        with tempfile.TemporaryDirectory() as g:
            row1 = {"date": "2026-12-13", "route": "anthropic-api", "run": "r1"}
            row2 = {"date": "2026-12-13", "route": "anthropic-api", "run": "r2"}
            W.claim(g, row1, check_guards=True, results=())
            with self.assertRaises(SystemExit) as ctx:
                W.claim(g, row2, check_guards=True, results=())
            self.assertIn("already", str(ctx.exception))
            self.assertEqual(len(W.ledger(g)), 1)
            self.assertTrue(os.path.exists(W.ledger_path(g) + ".lock"))

    def test_claim_blocks_while_flock_held(self):
        with tempfile.TemporaryDirectory() as g:
            lp = W.ledger_path(g) + ".lock"
            os.makedirs(os.path.dirname(lp), mode=0o700, exist_ok=True)
            with open(lp, "a") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                done = threading.Event()
                t = threading.Thread(target=lambda: (W.claim(g, {"date": "2026-12-13", "route": "anthropic-api", "run": "r1"}), done.set()))
                t.start()
                self.assertFalse(done.wait(0.1))
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
                self.assertTrue(done.wait(2.0))
                t.join(timeout=2.0)

    def test_preflight_refusal_does_not_claim_or_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = os.path.join(tmp, "g")
            wd = os.path.join(tmp, "work")
            res = os.path.join(tmp, "results", "2026-12-13-anthropic-api-claude-haiku-5-5")
            args = argparse.Namespace(
                scenario="working-day-smoke-1.0", route="anthropic-api", model="claude-haiku-5-5",
                side_model="claude-haiku-5-5", arms="A", start="08:30", go=True, dry_run=False,
                pilot=False, ceiling_usd=1.0, reserve=None, account_free=None, pin=None,
                port=None, workdir=tmp, client_home=g, site_data=None,
            )
            fake_plan = {
                "client_home": g, "workdir": wd, "results": res, "port": None,
                "run_id": "2026-12-13-anthropic-api-claude-haiku-5-5",
                "arms": ["A"], "not_run": [],
                "models": {"main": "claude-haiku-5-5", "side": "claude-haiku-5-5"},
                "pins": [WA.Pin("@earendil-works/pi-coding-agent", "1.8.0", "npm", "sha512-x", ["A"])],
                "prices": _anthropic_prices(), "prices_error": None, "estimate": None, "now": 1000.0,
                "schedule": {"date": "2026-12-13", "start": "08:30", "t0": 1000.0, "last": 2200.0, "end": 2500.0},
            }
            with mock.patch.object(W, "make_plan", return_value=fake_plan), \
                 mock.patch.object(W, "guards", return_value=[("ok", True, "ok")]), \
                 mock.patch.object(W, "print_plan"), \
                 mock.patch.object(P, "keep_awake"), \
                 mock.patch.object(WA, "install_tools", return_value={"pi": "/bin/pi"}), \
                 mock.patch.object(WA, "prepare_source", return_value=tmp), \
                 mock.patch.object(WA, "build_arm", return_value={"settings_sha256": "abc", "pi": "1.8.0"}), \
                 mock.patch.object(P, "credential_env", return_value={"GT_KEY": "k"}), \
                 mock.patch.object(W, "guard_day_rule", return_value=("day rule", False, "too late")), \
                 mock.patch.object(W, "publish") as m_pub:
                with self.assertRaises(SystemExit) as ctx:
                    W.run_day(args)
            self.assertIn("too late", str(ctx.exception))
            self.assertEqual(W.ledger(g), [])
            self.assertFalse(os.path.exists(res))
            m_pub.assert_not_called()

    def test_sigterm_during_setup_exits_143_without_claiming_or_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = os.path.join(tmp, "g")
            wd = os.path.join(tmp, "work")
            res = os.path.join(tmp, "results", "2026-12-13-anthropic-api-claude-haiku-5-5")
            args = argparse.Namespace(
                scenario="working-day-smoke-1.0", route="anthropic-api", model="claude-haiku-5-5",
                side_model="claude-haiku-5-5", arms="A", start="08:30", go=True, dry_run=False,
                pilot=False, ceiling_usd=1.0, reserve=None, account_free=None, pin=None,
                port=None, workdir=tmp, client_home=g, site_data=None,
            )
            fake_plan = {
                "client_home": g, "workdir": wd, "results": res, "port": None,
                "run_id": "2026-12-13-anthropic-api-claude-haiku-5-5",
                "arms": ["A"], "not_run": [],
                "models": {"main": "claude-haiku-5-5", "side": "claude-haiku-5-5"},
                "pins": [WA.Pin("@earendil-works/pi-coding-agent", "1.8.0", "npm", "sha512-x", ["A"])],
                "prices": _anthropic_prices(), "prices_error": None, "estimate": None, "now": 1000.0,
                "schedule": {"date": "2026-12-13", "start": "08:30", "t0": 1000.0, "last": 2200.0, "end": 2500.0},
            }
            orig = signal.getsignal(signal.SIGTERM)

            def raise_term(*_a, **_k):
                os.kill(os.getpid(), signal.SIGTERM)

            with mock.patch.object(W, "make_plan", return_value=fake_plan), \
                 mock.patch.object(W, "guards", return_value=[("ok", True, "ok")]), \
                 mock.patch.object(W, "print_plan"), \
                 mock.patch.object(P, "keep_awake"), \
                 mock.patch.object(WA, "install_tools", side_effect=raise_term), \
                 mock.patch.object(W, "publish") as m_pub:
                with self.assertRaises(SystemExit) as ctx:
                    W.run_day(args)
            self.assertEqual(ctx.exception.code, 143)
            self.assertEqual(signal.getsignal(signal.SIGTERM), orig)
            self.assertEqual(W.ledger(g), [])
            m_pub.assert_not_called()

    def test_parity_workday_day_refusal_checks_ledger_and_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = os.path.join(tmp, "g")
            rr = os.path.join(tmp, "results", "workday")
            os.makedirs(rr)
            self.assertIsNone(P.workday_day_refusal("anthropic-api", "2026-12-13", g, results_root=rr))
            W.claim(g, {"date": "2026-12-13", "route": "anthropic-api", "run": "2026-12-13-anthropic-api-claude-opus-5-5"})
            why = P.workday_day_refusal("anthropic-api", "2026-12-13", g, results_root=rr)
            self.assertIn("working-day run", why)
            self.assertIsNone(P.workday_day_refusal("anthropic-api", "2026-12-14", g, results_root=rr))
            self.assertIsNone(P.workday_day_refusal("openai-api", "2026-12-13", g, results_root=rr))
            os.makedirs(os.path.join(rr, "2026-12-15-anthropic-api-claude-sonnet-5-5"))
            self.assertIn("2026-12-15", P.workday_day_refusal("anthropic-api", "2026-12-15", None, results_root=rr))

    def test_parity_plan_anthropic_api_models_and_default_arms(self):
        plan = P.load_plan()
        route = plan["routes"]["anthropic-api"]
        self.assertEqual(route["default_arms"], ["pi", "gw"])
        for model in ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
            self.assertEqual(route["models"][model]["effort"], "low")
            for lt in ("5m", "1h"):
                pair = P.pair_plan(plan, "anthropic-api", model, lt)
                self.assertEqual(pair["arms"], ["pi", "gw"])
                self.assertEqual(pair["reference"], "pi")


if __name__ == "__main__":
    unittest.main()
