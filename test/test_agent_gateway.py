"""harness/agent_gateway.py (its readings of an answer, the labels it publishes) and its reader in
scripts/build_observed.py (counted checks only, the labels carried, the ladder rule and first_ages).

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
import agent_gateway as ag  # noqa: E402

spec = importlib.util.spec_from_file_location("build_observed", os.path.join(HERE, "..", "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)

M1 = "a." + "k3v7qz2m5xw4hn6tb2rc"   # the README's example marker, built so that no file holds it whole
M2 = "a." + "p9q8r7s6t5u4v3w2x1y0"
KEY = "s." + "zz11yy22xx33ww44vv55"


class Answer(unittest.TestCase):
    def test_anthropic_stream(self):
        raw = "\n".join([
            'event: message_start',
            'data: {"type":"message_start","message":{"model":"claude-fable-5-2","usage":{"input_tokens":2,'
            '"cache_creation_input_tokens":915,"cache_read_input_tokens":6125,"output_tokens":1,'
            '"cache_creation":{"ephemeral_5m_input_tokens":0,"ephemeral_1h_input_tokens":915}}}}',
            'data: {"type":"message_delta","usage":{"output_tokens":4}}',
        ])
        model, usages, merged, types = ag.read_answer(raw)
        self.assertEqual(model, "claude-fable-5-2")
        self.assertEqual(merged, {"input": 7042, "cache_read": 6125, "cache_write": 915, "output": 4})
        self.assertEqual(len(usages), 2)
        self.assertIn("message_start", types)

    def test_responses_stream(self):
        raw = 'data: {"type":"response.completed","response":{"model":"gpt-6.2-sol","usage":{"input_tokens":2939,' \
              '"input_tokens_details":{"cached_tokens":2816},"output_tokens":5}}}'
        model, _, merged, _ = ag.read_answer(raw)
        self.assertEqual(model, "gpt-6.2-sol")
        self.assertEqual(merged, {"input": 2939, "cache_read": 2816, "cache_write": None, "output": 5})

    def test_chat_completions(self):
        raw = 'data: {"model":"m","usage":{"prompt_tokens":100,"prompt_tokens_details":{"cached_tokens":64},' \
              '"completion_tokens":3}}'
        self.assertEqual(ag.read_answer(raw)[2], {"input": 100, "cache_read": 64, "cache_write": None, "output": 3})

    def test_answering_model(self):
        self.assertTrue(ag.answered_by_model("claude-fable-5-2", "claude-fable-5-2"))
        self.assertTrue(ag.answered_by_model("gemini-4-hydrogen", "gemini-4-hydrogen-low"))
        self.assertTrue(ag.answered_by_model(None, "gpt-6.2-sol"))
        self.assertFalse(ag.answered_by_model("claude-opus-5", "claude-fable-5-2"))


# What the harness writes into every start line (harness/agent_gateway.py, main).
VERSIONS = {"pi": "1.6.0", "pi_provimux": "105.0.7", "transport": "sse", "cache_warming": "off",
            "provimux": "Provimux Version: 8.1.7-pmx.3 (based on CLIProxyAPI 8.1.7) by providers.dev, Commit: c80afa86"}


def run_rows(checks, control=(True,), marker=M1, model="m", start_extra=None):
    """A run of agent_gateway as it writes it, with raw markers: checks are (target_s, age_s, warm, counted)."""
    acct = [{"provider": "codex", "kind": "oauth", "priority": -14, "account": marker},
            {"provider": "codex", "kind": "apikey", "priority": -25, "account": KEY}]
    rows = [{"kind": "start", "tool": "agent_gateway", "client": "pi+cliproxyapi", "t": "2026-11-27T14:45:00.000+00:00",
             "accounts": acct, "intended": [marker], "model": model, "thinking": "low", **VERSIONS, **(start_extra or {})}]

    def req(role, warm=None, counted=True, target=None, age=None):
        q = {"method": "POST", "path": "/v1/messages", "status": 200, "account": marker, "answer_model": model,
             "usage_raw": [{"event": "response.completed", "usage": {"input_tokens": 9, "attribution": {"items": {"msg_1": {}}}}}]}
        r = {"kind": "request", "role": role, "sample": "gt-x", "calls": 1, "account": marker, "answer_model": model,
             "requests": [q], "usage": {"input": 9, "cache_read": 9, "cache_write": None, "output": 1}}
        if role in ("check", "control"):
            r.update(target_age_s=target, age_s=age, warm=warm, counted=counted,
                     not_counted_because=[] if counted else ["check: answered by another account"])
        return r
    for w in control:
        rows.append(req("control", w, True, 30, 30.0))
    for target, age, warm, counted in checks:
        rows.append(req("check", warm, counted, target, age))
    rows.append({"kind": "end", "reason": "done"})
    return rows


class OnTime(unittest.TestCase):
    """The runner counts what the builder will count: one lateness rule before every tally (late)."""

    def test_a_late_check_is_no_sample(self):
        rows = [{"target_age_s": 150, "age_s": 150.0, "counted": True, "warm": True},
                {"target_age_s": 150, "age_s": 181.0, "counted": True, "warm": True}]  # late: 31 s after
        self.assertTrue(ag.late(181.0, 150))
        self.assertEqual(ag.on_time(rows), {150: (1, 1)})
        self.assertEqual(ag.still_needs(rows, []), {150: 1})
        self.assertIs(bo.gateway_late, ag.late)  # the builder's rule is the runner's
        self.assertIs(ag.late, ag.CR.late)  # one definition, harness/counting_rules.py's

    def test_the_controls_that_count(self):
        late_cold = {"target_age_s": 30, "age_s": 61.0, "counted": True, "warm": False}
        cold = {**late_cold, "age_s": 30.0}
        warm = {"target_age_s": 30, "age_s": 31.0, "counted": True, "warm": True}
        self.assertEqual(ag.control_tally([late_cold, warm]), (1, 1))
        self.assertEqual(ag.control_tally([cold, warm]), (1, 2))
        self.assertEqual(ag.control_tally([]), (0, 0))

    def test_a_run_its_control_ended_needs_nothing(self):
        rows = [{"target_age_s": a, "age_s": a, "counted": True, "warm": w}
                for a, w in ((3300, True), (3300, True), (3900, False), (3900, False))]
        self.assertEqual(ag.unfinished(rows, [3600]), [3600])
        self.assertEqual(ag.unfinished(rows, [3600], control=(1, 2)), [])
        self.assertEqual(ag.still_needs(rows, [3600], control=(1, 2)), {})


class ControlGate(unittest.TestCase):
    """The runner goes on to its timed samples only after a control the builder will count (the second review's
    replay: the runner's own control flow and the builder, offline, with in-memory replies and clock)."""

    def run_with_controls(self, control_ages):
        import io
        from types import SimpleNamespace
        from unittest.mock import patch
        runner = ag.Run.__new__(ag.Run)
        runner.a = SimpleNamespace(model="m", login="codex", ages=[2.5], documented_s=[], extend=None,
                                   lazy_extend=False, replicas=2, words=20, thinking="low", delay=0, gap=0, extension="")
        runner.cost, runner.tokens, runner.stop_reason, runner.out = 0, {}, None, io.StringIO()
        account = "a." + "1" * 20
        runner.accounts = lambda: ([{"provider": "codex", "account": account, "kind": "oauth"}], [account])
        ages = iter(control_ages)

        def reply(role, sid, prompt):
            size = 100 if role == "baseline" else 140
            tokens = {"input": size, "cache_read": size, "cache_write": 0, "output": 1}
            req = {"account": account, "answer_model": "m", "status": 200, "usage": tokens}
            at = next(ages) if role == "control" else 150 if role == "check" else 0
            return {"kind": "request", "role": role, "sample": sid, "calls": 1, "requests": [req], **req}, at
        runner.invoke = reply
        versions = [SimpleNamespace(returncode=0, stdout="1.2.3", stderr=""),
                    SimpleNamespace(returncode=0, stdout="Provimux Version: 8.1.7-pmx.3", stderr="")]
        with tempfile.TemporaryDirectory() as scratch, patch.object(ag.time, "sleep"), \
                patch.object(ag, "package_version", return_value="1.2.3"), \
                patch.object(ag.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                patch.object(ag.subprocess, "run", side_effect=versions), patch("sys.stdout", io.StringIO()):
            runner.a.scratch = scratch
            runner.main()
        raw = [json.loads(line) for line in runner.out.getvalue().splitlines()]
        labels = ag.account_labels(raw)
        return [ag.public_row(r, labels) for r in raw]

    def published(self, rows):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "R.jsonl"), "w") as f:
                f.write("".join(json.dumps(r) + "\n" for r in rows))
            bo.ROOT = root
            return bo.build_cache({"runs": [{"id": "x/R", "file": "results/R.jsonl", "route": "codex-subscription",
                                             "client": ag.CLIENT_ID, "model": "m"}]})[0]

    def checks(self, rows):
        return sum(r.get("role") == "check" for r in rows)

    def test_an_on_time_control_goes_on(self):  # 60 s: 30 s late, the limit
        rows = self.run_with_controls([60])
        self.assertEqual((self.checks(rows), rows[-1]["reason"]), (2, "done"))
        self.assertEqual(self.published(rows)["all_warm_through_s"], 150)

    def test_late_controls_stop_the_run_before_any_sample(self):  # 61 s, twice
        rows = self.run_with_controls([61, 61])
        self.assertEqual(self.checks(rows), 0)
        self.assertFalse([r for r in rows if r.get("role") == "prime" and "-c" not in r.get("sample", "-c")])
        self.assertTrue(rows[-1]["reason"].startswith("no valid control"))
        self.assertEqual([r["then"] for r in rows if r["kind"] == "not-counted-control"], ["primed again", "the run stops"])

    def test_a_late_control_is_retried(self):  # 61 s, then 30 s
        rows = self.run_with_controls([61, 30])
        self.assertEqual((self.checks(rows), rows[-1]["reason"]), (2, "done"))
        e = self.published(rows)
        self.assertEqual((e["control"], e["late_excluded"], e["all_warm_through_s"]), ({"warm": 1, "total": 1}, 1, 150))


class Publish(unittest.TestCase):
    def test_markers_become_labels_and_answer_ids_go(self):
        rows = run_rows([(150, 150.0, True, True)])
        labels = ag.account_labels(rows)
        self.assertEqual(labels, {M1: "codex-login-1", KEY: "codex-apikey-1"})
        out = [ag.public_row(r, labels) for r in rows]
        text = json.dumps(out)
        self.assertNotIn(M1, text)
        self.assertNotIn(KEY, text)
        self.assertNotIn("attribution", text)
        self.assertEqual(out[0]["intended"], ["codex-login-1"])

    def test_a_marker_left_is_refused(self):
        rows = run_rows([(150, 150.0, True, True)])
        with self.assertRaisesRegex(SystemExit, "still holds"):
            ag.public_row({**rows[1], "note": "answered by " + M2}, ag.account_labels(rows))

    def test_one_label_per_account_across_files(self):
        a, b = run_rows([], marker=M1), run_rows([], marker=M2)
        labels = ag.account_labels(a + b)
        self.assertEqual(labels[M1], "codex-login-1")
        self.assertEqual(labels[M2], "codex-login-2")


class Reader(unittest.TestCase):
    def build(self, rows, publish=True, **run):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            if publish:
                labels = ag.account_labels(rows)
                rows = [ag.public_row(r, labels) for r in rows]
            with open(os.path.join(root, "results", "R.jsonl"), "w") as f:
                f.write("".join(json.dumps(r) + "\n" for r in rows))
            bo.ROOT = root
            entry = {"id": "x/R", "file": "results/R.jsonl", "route": "codex-subscription", "client": "pi+cliproxyapi",
                     "model": "m", **run}
            return bo.build_cache({"runs": [entry]})[0]

    def test_counted_checks_only_and_the_label(self):
        e = self.build(run_rows([(150, 150.0, True, True), (150, 150.0, False, False), (300, 300.0, False, True)]))
        self.assertEqual(e["checks"], [{"age": "2.5m", "age_s": 150, "warm": 1, "total": 1},
                                       {"age": "5m", "age_s": 300, "warm": 0, "total": 1}])
        self.assertEqual(e["control"], {"warm": 1, "total": 1})
        self.assertEqual(e["answered_by"], ["codex-login-1"])
        self.assertEqual(e["not_counted"], 1)
        self.assertEqual(e["options"], {"reasoning": "low"})

    def test_the_tools_and_their_versions(self):
        e = self.build(run_rows([(150, 150.0, True, True)]))
        self.assertEqual(e["tools"], {**bo.NO_TOOLS, "pi": "1.6.0", "pi_extension": "pi-provimux", "pi_provimux": "105.0.7",
                                      "provimux": "8.1.7-pmx.3", "transport": "sse", "cache_warming": "off"})

    def test_a_start_line_without_versions_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "versions of Pi, pi-provimux and Provimux"):
            self.build(run_rows([(150, 150.0, True, True)], start_extra={"provimux": ""}))

    def test_a_late_check_is_left_out(self):
        e = self.build(run_rows([(150, 150.0, True, True), (150, 190.0, True, True)]))
        self.assertEqual(e["late_excluded"], 1)

    def test_a_raw_marker_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "neutral label"):
            self.build(run_rows([(150, 150.0, True, True)]), publish=False)

    def test_the_ladder_holds_without_first_ages(self):
        with self.assertRaisesRegex(SystemExit, "2.5 minutes"):
            self.build(run_rows([(1500, 1500.0, True, True)]))

    def test_first_ages_publishes_the_ages_as_planned(self):
        e = self.build(run_rows([(1500, 1500.0, True, True), (1500, 1500.0, True, True)]),
                       first_ages="around the documented 30 minutes")
        self.assertEqual(e["first_ages"], "around the documented 30 minutes")
        self.assertEqual((e["all_warm_through_s"], e["tested_from_s"]), (1500, 1500))
        # One on-time check is thin: the run is held back (harness/counting_rules.py, S4)
        e = self.build(run_rows([(1500, 1500.0, True, True)]), first_ages="around the documented 30 minutes")
        self.assertEqual((e["counts"], e["why_not"], e["all_warm_through_s"]), (False, "thin", None))

    # The review's reproduction (late controls, and a mark on a run its control ended): Claude's documented hour,
    # warm at 55 minutes, cold at 65, 60 not checked.
    HOUR = [(3300, 3300.0, True, True), (3300, 3301.0, True, True), (3900, 3900.0, False, True),
            (3900, 3901.0, False, True)]

    def build_hour(self, rows):
        return self.build(rows, route="claude-subscription", options={"ttl": "1h"}, first_ages="around the hour")

    def test_a_late_control_is_no_control(self):
        alone = self.build_hour(run_rows(self.HOUR, control=(True,)))
        rows = run_rows(self.HOUR, control=(False, True))
        rows[1]["age_s"] = 61.0  # the cold 30-second control, taken at 61 seconds: late
        self.assertTrue(bo.gateway_late(61.0, 30))
        e = self.build_hour(rows)
        self.assertEqual((e["control"], e["late_excluded"]), ({"warm": 1, "total": 1}, 1))
        self.assertEqual((e["all_warm_through_s"], e["first_miss_s"], e["unchecked_documented_age_s"]),
                         (3300, 3900, 3600))
        self.assertEqual({k: e[k] for k in ("counts", "all_warm_through_s", "first_miss_s", "stands")},
                         {k: alone[k] for k in ("counts", "all_warm_through_s", "first_miss_s", "stands")})

    def test_a_run_its_control_ended_has_no_documented_mark(self):
        e = self.build_hour(run_rows(self.HOUR, control=(False, True)))  # the cold control on time
        self.assertEqual((e["control"], e["late_excluded"]), ({"warm": 1, "total": 2}, 0))
        self.assertEqual((e["all_warm_through_s"], e["first_miss_s"]), (0, 0))
        self.assertIsNone(e["unchecked_documented_age_s"])  # checking 60 minutes cannot change it
        g = importlib.util.spec_from_file_location("gaps", os.path.join(HERE, "..", "scripts", "documented_age_gaps.py"))
        gaps = importlib.util.module_from_spec(g)
        g.loader.exec_module(gaps)
        self.assertEqual(gaps.gaps({"cache": [e]}), [])

    def test_first_ages_still_needs_a_control(self):
        with self.assertRaisesRegex(SystemExit, "needs a control"):
            self.build(run_rows([(1500, 1500.0, True, True)], control=()), first_ages="x")

    def test_the_logins_provider_part_of_a_gateway_id(self):
        rows = run_rows([(150, 150.0, True, True)], model="devin/swe-2-1", start_extra={"login": "devin"})
        self.assertEqual(self.build(rows, model="swe-2-1")["model"], "swe-2-1")
        with self.assertRaisesRegex(SystemExit, "a reroute"):
            self.build(rows, model="swe-2")
        other = run_rows([(150, 150.0, True, True)], model="other/swe-2-1", start_extra={"login": "devin"})
        with self.assertRaisesRegex(SystemExit, "a reroute"):
            self.build(other, model="swe-2-1")

    def test_first_ages_is_only_for_this_tool(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "T.json"), "w") as f:
                json.dump({"probeVersion": "0.3.5", "startedAt": "2026-11-27T10:00:00.000Z", "control": {"warm": True},
                           "checks": [{"targetAgeMs": 1500000, "actualAgeMs": 1500000, "warm": True}]}, f)
            bo.ROOT = root
            with open(os.path.join(root, "results", "P.json"), "w") as f:
                json.dump({"probeVersion": "0.3.5", "startedAt": "2026-11-27T10:00:00.000Z", "control": {"warm": True},
                           "checks": [{"targetAgeMs": 150000, "actualAgeMs": 150000, "warm": True}]}, f)
            plain = bo.build_cache({"runs": [{"id": "x/P", "file": "results/P.json", "route": "codex-subscription",
                                              "client": "cliproxyapi", "model": "m"}]})[0]
            self.assertEqual(plain["tools"], {**bo.NO_TOOLS, "probe": "0.3.5"})
            with self.assertRaisesRegex(SystemExit, "only for runs of harness/agent_gateway.py"):
                bo.build_cache({"runs": [{"id": "x/T", "file": "results/T.json", "route": "codex-subscription",
                                          "client": "cliproxyapi", "model": "m", "first_ages": "x"}]})


class BoundedStreamBufferTest(unittest.TestCase):
    def test_decode_recovers_receipt_split_across_carry_and_tail_and_is_idempotent(self):
        import agent_gateway as ag
        receipt = (
            b'event: provimux.answered_attempt\n'
            b'data: {"gateway_protocol":3,"request_id":"req-split-1","account":"a.abcdefg234567abcdefg"}\n\n'
        )
        # Split strictly inside the literal "provimux.answered_attempt" marker at the exact carry/tail edge.
        split_at = receipt.index(b"answered_attempt") + 4  # "event: provimux.answ" | "ered_attempt\n..."
        left, right = receipt[:split_at], receipt[split_at:]
        tail_bytes = 256
        suffix = b"data: " + b"z" * (tail_bytes - len(right) - 6)
        self.assertEqual(len(right) + len(suffix), tail_bytes)
        buf = ag._BoundedStreamBuffer(head_bytes=64, tail_bytes=tail_bytes)
        buf.append(b"h" * 64 + b"\n\n" + b"m" * 128 + b"\n\n" + left)
        buf.append(right + suffix)
        self.assertTrue(buf.truncated)
        self.assertNotIn(b"provimux.answered_attempt", bytes(buf._sse_carry))
        self.assertEqual(bytes(buf.mid_receipts), b"")
        first = buf.decode()
        second = buf.decode()
        self.assertEqual(first, second)
        self.assertEqual(bytes(buf.mid_receipts), b"")
        self.assertEqual(first.count("event: provimux.answered_attempt"), 1)
        self.assertIn('"request_id":"req-split-1"', first)
        self.assertIn('"account":"a.abcdefg234567abcdefg"', first)


if __name__ == "__main__":
    unittest.main()
