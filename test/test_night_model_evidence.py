"""Which model answered an own client's check: the evidence a check needs to count, the scan of a Codex run's session
files, and what the builder refuses. Nothing is sent and no real client is run: stand-in programs, workers and session
files, in temporary folders. The cases come from the reviews of the first own-client night; "the review" in a test is
the one that found it.

    python3 -m unittest discover -s test -p "test_night_model_evidence.py"
"""
import io
import json
import os
import sys
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
import build_observed as B  # noqa: E402
import clients as C  # noqa: E402
import mac_rule  # noqa: E402
import probe  # noqa: E402
from night_fakes import CodexNight, MODEL, Owner, SAVED, build, build_in_night, fx, write  # noqa: E402
from test_probe import FakeClient, FakeClock, go as loop  # noqa: E402


class TwoMuseRunsAreTwoCalls(unittest.TestCase):
    """Muse Code, two runs in one invocation are two calls, never the last run's figures as one."""

    def test_two_runs_are_two_calls(self):
        warm = fx("muse", "warm")["stdout"]
        u = C.Muse("m").parse(warm + warm, "", 0, {}, expect={"session": "s", "prompt": C.OK_PROMPT})
        self.assertEqual(u.calls, 2)
        self.assertEqual(u.cached, 2 * 36200)
        one = C.Muse("m").parse(warm, "", 0, {})
        self.assertEqual(one.calls, 1)

    def test_a_check_of_two_runs_is_not_counted(self):
        clock = FakeClock()
        fake = FakeClient(clock, ttl=3600)
        fake.calls["s1"] = C.Muse("m").parse(fx("muse", "warm")["stdout"] * 2, "", 0, {}).calls
        reason, events = loop(fake, clock, ages=(), replicas=0)
        self.assertEqual(reason, "control-failed")
        self.assertEqual([e["event"] for e in events][-2:], ["check-invalid", "stop"])


class CodexAnsweredModel(unittest.TestCase):
    """The model that answered, recorded for Codex too (from its session file: the turn's model, or the model
    the server rerouted it to)."""

    def test_the_answered_model_is_recorded(self):
        f = fx("codex", "warm")
        tid = f["expect"]["handle"]
        with tempfile.TemporaryDirectory() as t:
            rollout = os.path.join(t, "state", "sessions", "2026", "11", "23", f"rollout-2026-11-23T01-00-00-{tid}.jsonl")
            write(rollout, json.dumps({"type": "session" + "_meta", "payload": {"id": tid}}) + "\n")
            turn = []  # what the client's invocation appends to its session file

            def run(*a, **k):
                with open(rollout, "a") as out:
                    out.write("".join(json.dumps(x) + "\n" for x in turn))
                return 0, f["stdout"], ""
            s = C.Session(C.Codex("gpt-6-luna"), env={}, io=t + "/io", work=t + "/work", home=os.path.join(t, "state"),
                          run=run)
            turn[:] = [{"type": "turn_context", "payload": {"model": "gpt-6-luna", "cwd": "/w", "turn_id": "t1"}},
                       {"type": "event_msg", "payload": {"type": "token_count"}}]
            self.assertEqual(s.resume(tid, "p").model, "gpt-6-luna")
            # A reroute (Codex's ModelRerouteEvent carries no turn id) is a model record of no turn: the check's model
            # is not certain (since the fifth review; it was recorded as the rerouted model before).
            turn[:] = [{"type": "turn_context", "payload": {"model": "gpt-6-luna", "cwd": "/w", "turn_id": "t2"}},
                       {"type": "event_msg", "payload": {"type": "model_reroute", "from_model": "gpt-6-luna",
                                                         "to_model": "gpt-6-astra"}}]
            u = s.resume(tid, "p")
            self.assertEqual((u.model, u.model_issue), (None, "ambiguous-model"))


class WavesPrimedApart(unittest.TestCase):
    """An age's replicas are primed at least 300 s apart, whatever a slow priming did (the review saw 82 s)."""

    def test_the_review_s_case(self):
        clock = FakeClock()
        fake = FakeClient(clock, ttl=100000, took=1)
        fake.prime_took[3] = 220
        reason, events = loop(fake, clock, ages=("2.5m", "5m"), replicas=3)
        self.assertIsNone(reason)
        for age in ("2.5m", "5m"):
            t = [fake.primed[e["handle"]] for e in events if e["event"] == "prime" and e["age"] == age]
            self.assertEqual(len(t), 3)
            self.assertTrue(all(b - a >= probe.WAVE_GAP for a, b in zip(t, t[1:])), (age, t))


class ZeroCallsIsNoCheck(unittest.TestCase):
    """An explicit zero-call Muse response is no call; an absent count is unknown; the builder never publishes a
    check with zero calls."""

    def shape(self, payload):
        lines = fx("muse", "warm")["stdout"].splitlines()
        usage = json.loads(lines[1])
        usage["payload"] = payload
        return "\n".join([lines[0], json.dumps(usage), lines[2]])

    def test_zero_and_absent_counts(self):
        self.assertEqual(C.Muse("m").parse(self.shape({"calls": 0, "models": []}), "", 0, {}).calls, 0)
        self.assertIsNone(C.Muse("m").parse(self.shape({"models": []}), "", 0, {}).calls)
        self.assertEqual(C.Muse("m").parse(fx("muse", "warm")["stdout"], "", 0, {}).calls, 1)

    def test_the_review_s_case_is_not_a_check_and_not_published(self):
        parsed = C.Muse("m").parse(self.shape({"calls": 0, "models": []}), "", 0, {})
        clock = FakeClock()
        fake = FakeClient(clock, ttl=3600)
        real = fake.resume
        fake.resume = lambda h, p: real(h, p) if h == "s1" else parsed.record()
        reason, events = loop(fake, clock, ages=("2.5m",), replicas=1)
        self.assertFalse([e for e in events if e["event"] == "check" and e["age"] == "2.5m"])
        self.assertTrue([e for e in events if e["event"] == "check-invalid" and e["age"] == "2.5m"])
        # The builder, given such a check anyway (an older probe's file), refuses it.
        with tempfile.TemporaryDirectory() as t:
            start = {"event": "start", "harness": "muse", "client_version": "f", "isolation": probe.ISOLATION,
                     "model": "muse-wonder-1.0", "at": "2026-11-23T20:00:00Z"}
            bad = {"event": "check", "age": "2.5m", "ageSec": 150, "late": False, "warm": False,
                   "usage": {"total": 0, "cached": 0, "calls": 0, "model_matches": True}}
            control = {"event": "check", "age": "control", "late": False, "warm": True,
                       "usage": {"total": 9, "cached": 9, "calls": 1, "model_matches": True}}
            path = os.path.join(t, "MC1.jsonl")
            write(path, "".join(json.dumps(x) + "\n" for x in (start, control, bad, {"event": "done"})))
            with self.assertRaisesRegex(SystemExit, "model requests, not 1"):
                B.build_cache({"runs": [{"id": "MC1", "file": path, "route": "meta-subscription",
                                         "model": "muse-wonder-1.0"}]})


class ResumedTurnNeedsItsOwnModel(unittest.TestCase):
    """A resumed turn without its own model evidence is unknown; the builder refuses a check answered by
    another model than the manifest's."""

    def rollout(self, t, tid, records):
        path = os.path.join(t, "state", "sessions", "2099", "01", "01", f"rollout-2099-01-01T00-00-00-{tid}.jsonl")
        write(path, "".join(json.dumps(r) + "\n" for r in records))

    def test_the_review_s_two_cases(self):
        f = fx("codex", "warm")
        tid = f["expect"]["handle"]
        with tempfile.TemporaryDirectory() as t:
            ctx = {"type": "turn_context", "payload": {"model": "gpt-6-luna", "turn_id": "fixture-prime"}}
            reroute = {"type": "event_msg", "payload": {"type": "model_reroute", "from_model": "gpt-6-luna",
                                                        "to_model": "gpt-6-astra"}}
            done = {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "fixture-prime"}}
            started = {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "fixture-resume"}}
            records, turn = [], []

            def run(*a, **k):  # each invocation appends its own turn to the session file
                records.extend(turn)
                self.rollout(t, tid, records)
                return 0, f["stdout"], ""
            s = C.Session(C.Codex("gpt-6-luna"), env={}, io=t + "/io", work=t + "/work", home=os.path.join(t, "state"),
                          run=run)
            turn[:] = [ctx]
            luna = s.resume(tid, "p").record()
            self.assertEqual((luna["model"], luna["model_evidence"]), ("gpt-6-luna", "own-turn"))
            # (At 7cc500c a turn that also carried a record of the earlier turn, or a reroute, gave a model; now the
            # earlier turn's id, or two models for one turn, make it ambiguous: OneNewTurnNamesTheModel.)
            turn[:] = [done, dict(ctx, payload=dict(ctx["payload"], turn_id="t2")), dict(reroute, payload=dict(
                reroute["payload"], turn_id="t2"))]
            u = s.resume(tid, "p")
            self.assertEqual((u.model, u.model_issue), (None, "ambiguous-model"))
            turn[:] = [started]
            u = s.resume(tid, "p")
            self.assertEqual((u.model, u.model_issue), (None, "no-model"))
            # The builder: warm checks answered by Astra under the scheduled Luna entry (since the ninth review a public
            # line says only whether the reported model is the requested one: model_matches).
            luna = {**{k: v for k, v in luna.items() if k != "model"}, "model_matches": True}
            astra = dict(luna, model_matches=False)
            start = {"event": "start", "harness": "codex", "client_version": "f", "isolation": probe.ISOLATION,
                     "model": "gpt-6-luna", "at": "2026-11-23T20:00:00Z"}
            rows = [start, {"event": "baseline", "usage": luna},
                    {"event": "check", "age": "control", "warm": True, "late": False, "usage": astra},
                    {"event": "check", "age": "2.5m", "warm": True, "late": False, "usage": astra}, {"event": "done"}]
            path = os.path.join(t, "CX6.jsonl")
            write(path, "".join(json.dumps(x) + "\n" for x in rows))
            run = {"id": "CX6", "file": path, "route": "codex-subscription", "model": "gpt-6-luna"}
            with self.assertRaisesRegex(SystemExit, "model_matches"):
                B.build_cache({"runs": [run]})
            for r in rows[2:4]:
                r["usage"] = luna
            write(path, "".join(json.dumps(x) + "\n" for x in rows))
            # Since the sixth review nothing of an own-client night is built before its audit (AUDIT.md beside the
            # night's results; test_night_redaction_and_audit, AuditBeforeTheBuild).
            with self.assertRaisesRegex(SystemExit, "own-clients-<date>"):
                B.build_cache({"runs": [run]})

    def test_a_client_s_own_suffixes_are_the_same_model(self):
        self.assertTrue(B.same_model("nemotron-3-5-super-none", "nemotron-3-5-super"))
        self.assertTrue(B.same_model("claude-haiku-5-5-20261001", "claude-haiku-5-5"))
        self.assertFalse(B.same_model("gpt-6-astra", "gpt-6-luna"))


class NoModelCarriedBetweenTurns(Owner):
    """A check without its own model evidence is invalid in the probe and never emitted by the
    builder; no model is carried from one turn to the next. The review's two end-to-end cases."""

    def run_case(self, variant):
        base = self.client_home()
        state = os.path.join(base, "codex-cli")
        model = "gpt-6-luna"
        clock = FakeClock()
        sessions = {}

        def append(sid, events):
            path = os.path.join(state, "sessions", "2099", "01", "01", f"rollout-2099-01-01T00-00-00-{sid}.jsonl")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a") as f:
                f.write("".join(json.dumps(e) + "\n" for e in events))

        def ev(kind, turn, **kv):
            return {"type": "event_msg", "payload": dict(type=kind, turn_id=turn, **kv)}

        def standin(argv, env, cwd, stdin, timeout):
            if "--version" in argv:
                return 0, "fixture version 1", ""
            if "status" in argv:
                return 0, "Logged in using ChatGPT", ""
            new = "resume" not in argv
            sid = str(uuid.uuid4()) if new else argv[argv.index("resume") + 1]
            stdin.read()
            now = clock.now()
            if new:
                sessions[sid] = {"at": now, "n": len(sessions)}
            s = sessions[sid]
            age = round(now - s["at"])
            clock.t += 1
            timed = s["n"] >= 2 and not new
            changed = timed and age == 150  # at 150 s Astra answers
            turn = str(uuid.uuid4())
            if changed and variant == "complete-only":
                roll = [ev("task_complete", turn)]
            elif changed and variant == "no-model":
                roll = [ev("task_started", turn), ev("task_complete", turn)]
            else:
                roll = [ev("task_started", turn), {"type": "turn_context", "payload": {"turn_id": turn, "model": model}},
                        ev("task_complete", turn)]
            append(sid, roll)
            total = (18000 if s["n"] == 0 else 25000) if new else 50020
            cached = 0 if new and s["n"] == 0 else (18000 if new else 43000)
            events = [{"type": "thread.started", "thread_id": sid}, {"type": "turn.started"},
                      {"type": "item.completed", "item": {"type": "agent_message", "id": "m", "text": "OK"}},
                      {"type": "turn.completed", "usage": {"input_tokens": total, "cached_input_tokens": cached,
                                                           "cache_write_input_tokens": total - cached, "output_tokens": 5}}]
            return 0, "".join(json.dumps(x) + "\n" for x in events), ""
        out = os.path.join(self.repo, "results", variant)
        with mock.patch.object(C, "_run", side_effect=standin), mock.patch.object(probe, "Clock", return_value=clock), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            probe.main(["--harness", "codex", "--model", model, "--label", "CX6", "--ages", "2.5m", "--words", "20",
                        "--replicas", "1", "--out", out])
        path = os.path.join(out, "CX6.jsonl")
        events = [json.loads(x) for x in open(path)]
        return path, events

    def test_the_review_s_two_cases(self):
        for variant in ("no-model", "complete-only"):
            with self.subTest(variant=variant):
                path, events = self.run_case(variant)
                row = next(e for e in events if e["event"] in ("check", "check-invalid") and e["age"] == "2.5m")
                self.assertEqual((row["event"], row.get("reason")), ("check-invalid", "no-model"))
                self.assertIsNone(row["usage"].get("model"))
                with self.assertRaises(SystemExit):
                    B.build_cache({"runs": [{"id": "CX6", "route": "codex-subscription", "file": path,
                                             "model": "gpt-6-luna"}]})

    def test_a_check_without_model_evidence_is_never_published(self):
        start = {"event": "start", "harness": "codex", "client_version": "f", "isolation": probe.ISOLATION,
                 "model": "gpt-6-luna", "at": "2026-11-23T20:00:00Z"}
        u = {"total": 50020, "cached": 43000, "calls": 1}
        rows = [start, {"event": "check", "age": "control", "warm": True, "late": False,
                        "usage": dict(u, model_matches=True)},
                {"event": "check", "age": "2.5m", "warm": True, "late": False, "usage": u}, {"event": "done"}]
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, "CX6.jsonl")
            write(path, "".join(json.dumps(x) + "\n" for x in rows))
            with self.assertRaisesRegex(SystemExit, "no model evidence"):
                B.build_cache({"runs": [{"id": "CX6", "route": "codex-subscription", "file": path, "model": "gpt-6-luna"}]})


class OneNewTurnNamesTheModel(CodexNight):
    """A Codex check counts only on exactly one new turn whose own model record (its id) names the requested model,
    with no other model record since the invocation began; anything else is check-invalid, and the builder refuses
    it."""

    def test_the_review_s_two_cases_and_their_kin(self):
        expected = {"old-context-after-complete": "ambiguous-model", "context-after-reroute": "ambiguous-model",
                    "explicit-reroute": "ambiguous-model", "reroute-without-id": "ambiguous-model",
                    "two-turns": "ambiguous-model", "other-model": "other-model", "no-model": "no-model",
                    "complete-only": "no-model", "unchanged-rollout": "no-model"}
        for variant, reason in expected.items():
            with self.subTest(variant=variant):
                path, text, events, row = self.run_case(variant)
                self.assertEqual((row["event"], row.get("reason")), ("check-invalid", reason))
                self.assertNotEqual(row["usage"].get("model_evidence"), "own-turn")
                if reason != "other-model":
                    self.assertIsNone(row["usage"].get("model"))
                with self.assertRaises(SystemExit):
                    build(path)

    def test_a_bound_answer_of_the_requested_model_still_counts(self):
        path, text, events, row = self.run_case("matching-evidence")
        self.assertEqual((row["event"], row["usage"]["model_matches"], row["usage"]["model_evidence"]),
                         ("check", True, "own-turn"))
        self.assertNotIn("model", row["usage"])  # since the ninth review: no model text in a public line
        entry = build_in_night(events)
        self.assertEqual(entry["model"], MODEL)
        self.assertNotIn("client_version", entry)
        self.assertEqual(next(c for c in entry["checks"] if c["age_s"] == 150)["total"], 1)

    def test_the_review_s_published_artifacts_are_refused(self):
        # publication.log:2: the 7cc500c probe's output for the two cases, which its builder published as Luna.
        for variant in ("old-context-after-complete", "context-after-reroute"):
            # Since the ninth review they are refused first for the model text they carry.
            with self.subTest(variant=variant), \
                    self.assertRaisesRegex(SystemExit, "bound to its own turn|client-reported model text"):
                build(os.path.join(SAVED, f"CX6-{variant}.jsonl"))

    def test_the_builder_refuses_an_uncertain_or_other_model(self):
        with open(os.path.join(SAVED, "CX6-old-context-after-complete.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        for r in rows:
            if r["event"] == "check":
                r["usage"]["model_evidence"] = "own-turn"
            if isinstance(r.get("usage"), dict) and "model" in r["usage"]:  # the ninth review's public form
                r["usage"]["model_matches"] = r["usage"].pop("model") == MODEL
        last = max(i for i, r in enumerate(rows) if r["event"] == "check")
        rows.insert(-1, {"event": "model-scan", "final": True, "other_models": 0, "unreadable": False})
        self.assertEqual(build_in_night(rows)["model"], MODEL)  # bound evidence of the requested model: published
        for change, message in (({"model_issue": "ambiguous-model"}, "not certain"),
                                ({"model_matches": False}, "model_matches"),
                                ({"model": "gpt-6-astra"}, "client-reported model text"),
                                ({"model_evidence": None}, "bound to its own turn")):
            with self.subTest(change=change):
                changed = [dict(r, usage=dict(r["usage"], **change)) if i == last else r for i, r in enumerate(rows)]
                with self.assertRaisesRegex(SystemExit, message):
                    build_in_night(changed)
        rows[0]["model"] = "gpt-6-astra"  # a run of another model listed under this one
        with self.assertRaises(SystemExit):
            build_in_night(rows)

    def test_the_reader_s_rules(self):
        def lines(*records):
            return "".join(r + "\n" if isinstance(r, str) else json.dumps(r) + "\n" for r in records)

        def ctx(tid, m=MODEL):
            return {"type": "turn_context", "payload": {"turn_id": tid, "model": m}}
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, "rollout.jsonl")
            write(path, lines(ctx("p")))
            mark = C.codex_mark(path)
            self.assertEqual(mark["ids"], ["p"])
            for added, answer in (([ctx("m")], (MODEL, None, "own-turn")),
                                  ([ctx("p")], (None, "ambiguous-model", None)),
                                  ([{"type": "turn_context", "payload": {"model": MODEL}}], (None, "ambiguous-model", None)),
                                  (["not json"], (None, "ambiguous-model", None)),
                                  ([], (None, "no-model", None))):
                with self.subTest(added=added):
                    write(path, lines(ctx("p"), *added))
                    self.assertEqual(C.codex_answer(path, mark, MODEL), answer)
            write(path, "")  # the file shrank under the mark
            self.assertEqual(C.codex_answer(path, mark, MODEL)[1], "ambiguous-model")
            self.assertEqual(C.codex_answer(os.path.join(t, "other.jsonl"), mark, MODEL)[1], "ambiguous-model")


class AnotherModelAnywhereExcludesTheRun(CodexNight):
    """Every session file of a Codex run read whole, after each check and at the end: a model other than the
    requested one anywhere excludes the whole run, whatever the per-turn rule said of the measured turn."""

    def test_another_model_anywhere_excludes_the_run(self):
        for variant in ("astra-record-elsewhere", "rewrite-before-offset", "astra-in-the-baseline"):
            with self.subTest(variant=variant):
                path, text, events, row = self.run_case(variant)
                scans = [e for e in events if e["event"] == "model-scan"]
                self.assertTrue(scans[-1]["final"])
                self.assertGreaterEqual(scans[-1]["other_models"], 1)  # a count since the eighth review
                if variant != "astra-in-the-baseline":  # found at the check: the run stops there
                    self.assertEqual(events[-1], dict(events[-1], event="stop", reason="other-model"))
                with self.assertRaisesRegex(SystemExit, "gpt-6-astra|another model|other-model"):
                    build_in_night(events)

    def test_a_clean_run_is_scanned_and_published(self):
        path, text, events, row = self.run_case("matching-evidence")
        scans = [e for e in events if e["event"] == "model-scan"]
        # control, 2.5m, 5m, 7.5m, the end: the Codex plan documents no lifetime (the chief, 2026-11-29), so no 30 and
        # 32.5 minutes are added to this schedule (harness/documented_ages.py)
        self.assertEqual([s["final"] for s in scans], [False] * 4 + [True])
        self.assertTrue(all(s["other_models"] == 0 for s in scans))
        self.assertEqual(set(scans[-1]), {"event", "final", "other_models", "unreadable", "at"})
        self.assertEqual(build_in_night(events)["model"], MODEL)

    def test_the_builder_wants_the_end_scan(self):
        path, text, events, row = self.run_case("matching-evidence")
        rows = [e for e in events if not (e["event"] == "model-scan" and e["final"])]
        with self.assertRaisesRegex(SystemExit, "end-of-run scan"):
            build_in_night(rows)

    def test_the_whole_file_reader(self):
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, "rollout.jsonl")
            write(path, json.dumps({"type": "turn_context", "payload": {"model": MODEL}}) + "\n"
                  + json.dumps({"type": "x", "payload": {"deep": [{"to_model": "a"}, {"from_model": "b"}]}}) + "\n"
                  + "not json\n")
            self.assertEqual(C.codex_models(path), ({MODEL, "a", "b"}, True))
            self.assertEqual(C.codex_models(os.path.join(t, "none.jsonl")), (set(), True))


class ModelScanEventFields(CodexNight):
    """The public model-scan event carries `final`, `other_models` (since the eighth review a count: no name at all)
    and `unreadable`, nothing else; the session files' own strings go to the console log only (calendar-fixtures.log:2,
    path-test.log)."""

    def test_the_review_s_strings_never_reach_the_public_file(self):
        path, text, events, row = self.run_case("private-strings")
        scans = [e for e in events if e["event"] == "model-scan"]
        for e in scans:
            self.assertEqual(set(e), {"event", "final", "other_models", "unreadable", "at"})
            self.assertIsInstance(e["unreadable"], bool)
            self.assertIs(type(e["other_models"]), int)
        self.assertEqual(scans[-1]["other_models"], len(self.PRIVATE))
        for private in self.PRIVATE[1:]:
            self.assertNotIn(private, text)
        for word in ("Volumes", "auth.json", "t345synthetic", "unavailable", "Gpt-Upper"):
            self.assertNotIn(word, text)
        self.assertIn("model-scan: other models named in the session files", self.console)
        with self.assertRaises(SystemExit):
            build_in_night(events)

    def test_an_unreadable_file_is_a_boolean(self):
        path, text, events, row = self.run_case("matching-evidence")
        self.assertTrue(all(e["unreadable"] is False for e in events if e["event"] == "model-scan"))
        rows = [dict(e, unreadable=True) if e["event"] == "model-scan" and e["final"] else e for e in events]
        with self.assertRaisesRegex(SystemExit, "could not all be read"):
            build_in_night(rows)


class ModelScanCarriesNoText(CodexNight):
    """The public model-scan event carries no text from any session file: `final`, the count `other_models` and
    `unreadable` (close-variants.log:9: a lowercased synthetic key had passed the name pattern)."""

    VARIANTS = ("sk-" + "t345syntheticCanary1234567890", "sk-" + "t345syntheticcanary1234567890",
                "internal-project-label", "19.28.3746", "nested/model/diagnostic", "gpt-6-astra")

    def test_every_variant_of_the_review(self):
        self.PRIVATE = tuple(dict.fromkeys(self.VARIANTS + CodexNight.PRIVATE))
        path, text, events, row = self.run_case("private-strings")
        for value in self.PRIVATE:
            self.assertNotIn(value, text)
            self.assertNotIn(value.lower(), text.lower())
        scans = [e for e in events if e["event"] == "model-scan"]
        self.assertTrue(scans)
        for e in scans:
            self.assertEqual(set(e), {"event", "final", "other_models", "unreadable", "at"})
            self.assertIs(type(e["other_models"]), int)
            self.assertIsInstance(e["unreadable"], bool)
        self.assertEqual(scans[-1]["other_models"], len(self.PRIVATE))
        self.assertIn("internal-project-label", self.console)  # the names: the private console log, for the audit
        with self.assertRaisesRegex(SystemExit, "another model"):
            build_in_night(events)

    def test_the_pattern_and_its_substitute_are_gone(self):
        self.assertFalse(hasattr(probe, "PUBLIC_MODEL"))
        with open(os.path.join(ROOT, "harness", "probe.py")) as f:
            self.assertNotIn('else "?"', f.read())

    def test_the_builder_reads_the_count(self):
        path, text, events, row = self.run_case("matching-evidence")
        self.assertEqual(build_in_night(events)["model"], MODEL)
        for value in (1, [], ["gpt-6-astra"], True, False, None, "0"):
            with self.subTest(other_models=value):
                rows = [dict(e, other_models=value) if e["event"] == "model-scan" and e["final"] else e for e in events]
                with self.assertRaisesRegex(SystemExit, "another model"):
                    build_in_night(rows)


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
