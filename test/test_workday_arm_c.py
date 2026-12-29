"""Arm C of the working-day runner and the plan's meter on a day (harness/workday.py, harness/workday_arms.py): the
vendors' own clients driven as stand-ins (test/standin_clients/claude and codex, which print what Claude Code and the
Codex CLI print and write what they write), their pins and environments, the refusal on the OpenAI key, the meter
guard and the pilot. Nothing here sends a model request or touches the network.

    python3 -m unittest discover -s test -p "test_workday_arm_c.py"
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "harness"))
sys.path.insert(0, HERE)
import clients as CL  # noqa: E402
import day as D  # noqa: E402
import handoff as H  # noqa: E402
import ports as PT  # noqa: E402
import workday as W  # noqa: E402
import workday_arms as WA  # noqa: E402
from test_scan_secrets import scan  # noqa: E402
from test_workday import DAY1, RUN1, SMOKE, at  # noqa: E402

STANDIN = os.path.join(HERE, "standin_clients")
NO_PROBE = lambda profile: None  # noqa: E731 - the Keychain barrier's probe (harness/test_keychain_barrier.py's)


def arm_dir(root, arm="C"):
    d = os.path.join(root, arm)
    for sub in ("home", "tmp", "records", "state", "work"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    return d


def rows(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def standin(cls, env=None):
    """The session class the day opens for arm C: the stand-in client, with no Keychain probe and `env` added."""
    def make(arm, name, model, e, *a, **k):
        return cls(arm, name, model, dict(e, **(env or {})), *a, probe=NO_PROBE, **k)
    return make


class Meter:
    def __init__(self):
        self.seen = []

    def __call__(self, reading, reset_at, source):
        self.seen.append((reading, reset_at, source))


# --- the drivers, on stand-in clients -------------------------------------------------------------------------------

class ClaudeCode(unittest.TestCase):
    def session(self, root, name="main", env=None, meter=None):
        d = arm_dir(root)
        e = WA.own_env(d, "claude-subscription", STANDIN)
        e.update(env or {})
        return WA.ClaudeCodeSession("C", name, "claude-opus-5-5", e, d, root, os.path.join(STANDIN, "claude"),
                                    "medium", say=lambda *a: None, meter=meter, probe=NO_PROBE), d

    def test_one_long_session_resumed_and_its_requests_from_its_own_stream(self):
        with tempfile.TemporaryDirectory() as root:
            m = Meter()
            s, d = self.session(root, meter=m)
            first, answer, ok = s.step("message", "Read the README.")
            self.assertTrue(ok)
            self.assertEqual(answer, "done: Read the README.")
            self.assertIsNotNone(first)
            self.assertEqual(s.context()["context"], 3 + 1500 + 200 + 5 - 3)   # the last request's prompt
            s.step("message", "Now the tests.")
            s.close()
            calls = rows(os.path.join(d, "state", "calls.jsonl"))
            sid = calls[0]["argv"][calls[0]["argv"].index("--session-id") + 1]
            self.assertEqual(calls[1]["argv"][calls[1]["argv"].index("--resume") + 1], sid)
            for flag in ("-p", "stream-json", "--verbose", "bypassPermissions"):
                self.assertIn(flag, calls[0]["argv"])
            self.assertEqual(calls[0]["argv"][calls[0]["argv"].index("--effort") + 1], "medium")
            self.assertEqual(calls[0]["cwd"], os.path.realpath(os.path.join(d, "work")))
            rec = rows(os.path.join(d, "records", "main-recorder.jsonl"))
        self.assertEqual([r["ev"] for r in rec], ["request", "answer"] * 4)       # two requests a step
        self.assertEqual(rec[1]["usage"]["output_tokens"], 40)                  # the message's last block
        self.assertEqual(rec[1]["usage"]["cache_creation"]["ephemeral_1h_input_tokens"], 500)
        self.assertEqual(rec[1]["type"], "message_stop")
        self.assertEqual(s.answered, 4)
        self.assertEqual(m.seen[0][:2], (42.0, 1797000000.0))                   # the 7-day utilization, as percent

    def test_the_report_prices_its_rows_as_anthropic_usage(self):
        import workday_report as WR
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root)
            s.step("message", "x")
            s.close()
            rec = rows(os.path.join(d, "records", "main-recorder.jsonl"))
        tokens, split, cached = WR.tokens_of_usage(rec[1]["usage"])
        self.assertEqual(tokens, {"uncached": 3, "cache_read": 1000, "cache_write": 500, "output": 40})
        self.assertEqual(split, {3600: 500, 300: 0})
        self.assertTrue(cached)

    def test_no_meter_reading_in_its_events_and_compact_is_its_own(self):
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root, name="side")
            s.step("message", "x")
            first, answer, ok = s.step("compact", None)
            s.close()
            calls = rows(os.path.join(d, "state", "calls.jsonl"))
            with open(os.path.join(d, "records", "side-events.jsonl")) as f:
                events = f.read()
        self.assertTrue(ok)
        self.assertEqual(calls[-1]["prompt"], "/compact")
        self.assertEqual(len(s.compactions), 1)
        self.assertEqual(s.compactions[0]["tokensBefore"], 5000)
        self.assertNotIn("rate_limit", events)
        self.assertNotIn("utilization", events)

    def test_its_environment_holds_its_own_folders_and_no_credential(self):
        with tempfile.TemporaryDirectory() as root:
            os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{PT.FORBIDDEN_PORTS[0]}"
            try:
                s, d = self.session(root)
            finally:
                del os.environ["ANTHROPIC_BASE_URL"]
            s.step("message", "x")
            s.close()
            call = rows(os.path.join(d, "state", "calls.jsonl"))[0]
        self.assertIn("CLAUDE_CONFIG_DIR", call["env"])
        self.assertIn("DISABLE_AUTOUPDATER", call["env"])
        for bad in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "PI_CODING_AGENT_DIR"):
            self.assertNotIn(bad, call["env"])
        self.assertEqual(call["home"], os.path.join(d, "home"))

    def test_a_refused_key_before_any_request_is_a_refusal_in_its_own_words(self):
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root, env={"STANDIN_REFUSE": "1"})
            first, answer, ok = s.step("message", "x")
            s.close()
        self.assertFalse(ok)
        self.assertEqual(s.answered, 0)
        self.assertIn("Invalid API key", s.refusal())


class Codex(unittest.TestCase):
    def session(self, root, route="codex-subscription", env=None, meter=None, name="main"):
        d = arm_dir(root)
        e = WA.own_env(d, route, STANDIN)
        e.update(env or {})
        return WA.CodexSession("C", name, "gpt-6.2-sol", e, d, root, os.path.join(STANDIN, "codex"), "medium",
                               say=lambda *a: None, meter=meter, probe=NO_PROBE), d

    def test_one_thread_resumed_and_its_requests_from_its_session_file(self):
        with tempfile.TemporaryDirectory() as root:
            m = Meter()
            s, d = self.session(root, meter=m)
            first, answer, ok = s.step("message", "Read the README.")
            self.assertTrue(ok)
            self.assertEqual(answer, "done: Read the README.")
            thread = s.handle
            s.step("message", "Now the tests.")
            s.close()
            calls = rows(os.path.join(d, "state", "calls.jsonl"))
            rec = rows(os.path.join(d, "records", "main-recorder.jsonl"))
            with open(os.path.join(d, "records", "main-events.jsonl")) as f:
                events = f.read()
        self.assertEqual(calls[0]["argv"][:2], ["exec", "--json"])
        self.assertEqual(calls[1]["argv"][:3], ["exec", "resume", thread])
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", calls[0]["argv"])
        self.assertEqual(calls[0]["argv"][-1], "-")
        self.assertEqual(calls[0]["prompt"], "Read the README.")
        # four requests: the empty token_count and the repeated one are not requests
        answers = [r for r in rec if r["ev"] == "answer"]
        self.assertEqual([a["usage"]["input_tokens"] for a in answers], [9000, 9500, 18000, 19000])
        self.assertEqual(answers[0]["usage"]["input_tokens_details"]["cached_tokens"], 8000)
        # the second step's first request is the second step's: not dated at the first one's task_complete (08:05:06)
        self.assertEqual([r["t"][11:19] for r in rec if r["ev"] == "request"],
                         ["08:05:00", "08:05:03", "08:10:00", "08:10:03"])
        self.assertEqual(len(s.compactions), 1)                         # the second step's compacted record
        self.assertEqual(s.context()["context"], 19000)
        self.assertNotIn("item.updated", events)
        self.assertNotIn("rate_limits", events)
        self.assertIn((13.5, 1797000000.0, "codex-cli"), m.seen)

    # a thread's session file as the Codex CLI 0.177 writes it, (seconds from 08:00, record, payload type): three turns,
    # a 30-minute and a 54-minute break between them, each turn's records after its last token_count included
    ROLLOUT = ((0, "session_meta", None), (0.1, "event_msg", "task_started"), (0.2, "turn_context", None),
               (0.3, "event_msg", "user_message"), (9, "response_item", "custom_tool_call"),
               (9.1, "token_usage_record", None), (12, "response_item", "custom_tool_call_output"),
               (12.1, "event_msg", "token_count"), (15, "response_item", "message"), (15.1, "event_msg", "token_count"),
               (15.109, "event_msg", "task_complete"),
               (1815, "event_msg", "thread_settings_applied"), (1815.2, "event_msg", "task_started"),
               (1815.3, "event_msg", "user_message"), (1822, "event_msg", "token_count"),
               (1822.004, "event_msg", "task_complete"),
               (5062, "event_msg", "task_started"), (5062.1, "event_msg", "user_message"),
               (5070, "event_msg", "token_count"), (5070.009, "event_msg", "task_complete"))
    SENT = [0.1, 15, 1815.2, 5062]
    DONE = [12.1, 15.1, 1822, 5070]

    def rollout(self, skip=()):
        out, prompt = [], 0
        for sec, kind, payload in self.ROLLOUT:
            if payload in skip:
                continue
            p = {"type": payload} if payload else {}
            if payload == "token_count":
                prompt += 1000
                p["info"] = {"total_token_usage": {"input_tokens": prompt}, "last_token_usage": {"input_tokens": prompt}}
            out.append(json.dumps({"timestamp": WA.iso_ms(at(8, 0) + sec), "type": kind, "payload": p}) + "\n")
        return "".join(out).encode()

    def requests_of(self, data, cuts):
        """The requests' times sent and done, in seconds from 08:00, the session file read at each length of `cuts`."""
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root)
            s.handle = "0123456789ab"
            path = os.path.join(d, "state", "sessions", "2026", "12", "02", f"rollout-x-{s.handle}.jsonl")
            os.makedirs(os.path.dirname(path))
            for cut in cuts:
                with open(path, "wb") as f:
                    f.write(data[:cut])
                s.read_rollout(0)
            s.close()
            rec = rows(os.path.join(d, "records", "main-recorder.jsonl"))
        secs = [round(WA.CodexSession.ts({"timestamp": r["t"]}, 0) - at(8, 0), 3) for r in rec]
        self.assertEqual([r["ev"] for r in rec], ["request", "answer"] * (len(rec) // 2))
        return secs[::2], secs[1::2]

    def test_a_request_is_dated_in_the_turn_that_sent_it_across_breaks(self):
        data = self.rollout()
        self.assertEqual(self.requests_of(data, [len(data)]), (self.SENT, self.DONE))

    def test_the_session_file_read_as_it_grows_gives_the_same_requests(self):
        data = self.rollout()
        records = [i + 1 for i, b in enumerate(data) if b == ord("\n")]
        for cuts in (records, [*range(1, len(data), 37), len(data)]):       # at each record's end, and inside records
            self.assertEqual(self.requests_of(data, cuts), (self.SENT, self.DONE))

    def test_a_session_file_without_turn_records_still_gives_its_requests(self):
        data = self.rollout(skip=("task_started", "task_complete", "thread_settings_applied"))
        sent, done = self.requests_of(data, [len(data)])
        self.assertEqual((sent, done), ([0, 15, 1815.3, 5062.1], self.DONE))

    def test_the_report_prices_its_rows_as_openai_usage(self):
        import workday_report as WR
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root)
            s.step("message", "x")
            s.close()
            rec = rows(os.path.join(d, "records", "main-recorder.jsonl"))
        tokens, _, cached = WR.tokens_of_usage(rec[1]["usage"])
        self.assertEqual(tokens, {"uncached": 1000, "cache_read": 8000, "cache_write": 0, "output": 50})
        self.assertTrue(cached)

    def test_codex_exec_has_no_compact_so_nothing_is_sent(self):
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root, name="side")
            with self.assertRaises(WA.NotSent) as e:       # recorded as skipped, with the runner's sentence
                s.step("compact", None)
            s.close()
            self.assertFalse(os.path.exists(os.path.join(d, "state", "calls.jsonl")))
        self.assertEqual(str(e.exception), "codex exec has no compact command")

    def test_its_environment_names_its_folder_and_no_key_on_the_key_and_on_the_plan(self):
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root, route="openai-api")
            s.step("message", "x")
            s.close()
            key_env = rows(os.path.join(d, "state", "calls.jsonl"))[0]["env"]
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root)
            s.step("message", "x")
            s.close()
            plan_env = rows(os.path.join(d, "state", "calls.jsonl"))[0]["env"]
        for env in (key_env, plan_env):
            self.assertIn("CODEX_HOME", env)
            self.assertNotIn("CODEX_API_KEY", env)
            self.assertNotIn("OPENAI_API_KEY", env)

    def test_openai_s_refusal_on_the_key_is_kept_in_its_own_words(self):
        with tempfile.TemporaryDirectory() as root:
            s, d = self.session(root, route="openai-api", env={"STANDIN_REFUSE": "1"})
            first, answer, ok = s.step("message", "x")
            s.close()
        self.assertFalse(ok)
        self.assertIn("codex_byok_restricted_by_api_credit_promo", s.refusal())
        self.assertNotIn("standin-key", s.refusal())


# --- arm C in the day -----------------------------------------------------------------------------------------------

class TheDayWithC(unittest.TestCase):
    def day(self, wd, route, cls, meter=None, start="10:00", now0=None, env=None):
        now0 = now0 or at(9, 59)
        sched = W.schedule(SMOKE, start, now=now0)
        clock = [now0]
        d = arm_dir(wd)
        path = os.path.join(d, "state", "settings.json")
        open(path, "w").write("{}\n")
        records = {"C": {"settings_sha256": WA.sha256_file(path), "settings_path": path,
                         "client": {"name": "claude-code", "version": "2.1.334"}}}
        tools = {"claude": os.path.join(STANDIN, "claude"), "codex": os.path.join(STANDIN, "codex")}
        day = W.Day(SMOKE, sched, wd, {"main": "m-main", "side": "m-side"}, route, tools, {"GT_KEY": "k" * 20}, None,
                    records, day=D.Day(sched["t0"], now=lambda: clock[0]),
                    own_session_class=standin(cls, env), clock=lambda: clock[0],
                    sleep=lambda s: clock.__setitem__(0, clock[0] + s), meter=meter)
        return day, records, clock

    def test_every_step_goes_to_the_vendor_s_client_with_the_session_s_model(self):
        with tempfile.TemporaryDirectory() as wd:
            day, records, _ = self.day(wd, "claude-subscription", WA.ClaudeCodeSession)
            day.run_arm("C")
            steps = rows(os.path.join(wd, "C", "records", "steps.jsonl"))
            calls = rows(os.path.join(wd, "C", "state", "calls.jsonl"))
            checks = rows(os.path.join(wd, "C", "records", "settings-checks.jsonl"))
        self.assertEqual([r["id"] for r in steps], ["b1-01", "s-01", "b1-02", "b1-04", "s-04", "s-05", "c-01",
                                                    "r-cmp-1@after-c-01", "r-1", "w-03"])
        self.assertTrue(all(r["ok"] for r in steps))
        models = [c["argv"][c["argv"].index("--model") + 1] for c in calls]
        self.assertEqual(models[:2], ["m-main", "m-side"])
        self.assertTrue(all(c["same"] for c in checks))
        self.assertNotIn("not_run", records["C"])

    def test_refused_on_its_first_request_the_arm_never_started_and_the_rest_is_skipped(self):
        with tempfile.TemporaryDirectory() as wd:
            day, records, _ = self.day(wd, "openai-api", WA.CodexSession, env={"STANDIN_REFUSE": "1"})
            day.run_arm("C")
            steps = rows(os.path.join(wd, "C", "records", "steps.jsonl"))
            calls = rows(os.path.join(wd, "C", "state", "calls.jsonl"))
        self.assertEqual(len(calls), 1)                                 # one request attempted, no more
        self.assertFalse(steps[0]["ok"])
        self.assertTrue(all(r["skipped"].startswith("the arm never started") for r in steps[1:]))
        # in public its category only; the client's words are kept in the private failures.jsonl
        self.assertEqual(records["C"]["not_run"], {"reason": "auth", "evidence": "auth"})
        args = argparse.Namespace(route="openai-api")
        plan = {"arms": ["C"], "not_run": [], "pins": [], "run_id": "2026-12-02-openai-api-gpt-6-luna",
                "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"}}
        with tempfile.TemporaryDirectory() as wd:
            doc = W.manifest(SMOKE, plan, args, W.schedule(SMOKE, "10:00", now=at(9, 0)), records, wd, "test")
        c = doc["arms"][0]
        self.assertEqual((c["status"], c["client"]["name"]), ("not_run", "claude-code"))
        self.assertEqual((c["reason"], c["evidence"]), ("auth", "auth"))
        try:
            import workday_schema as WS
            self.assertEqual(WS.check_shape(doc, "workday-manifest-1"), [])
        except (ImportError, NotImplementedError):
            pass

    def test_the_meter_at_the_reserve_stops_the_day_and_the_rest_is_skipped_with_why(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as private:
            said = []
            readings = iter([(10.0, None), (79.0, None), (85.0, None)] + [(85.0, None)] * 10)
            m = W.DayMeter("codex-subscription", 80, private, fresh=lambda: next(readings), say=said.append)
            day, records, clock = self.day(wd, "codex-subscription", WA.CodexSession, meter=m)
            m.clock = lambda: clock[0]
            self.assertIsNone(m.start())
            day.run_arm("C")
            steps = rows(os.path.join(wd, "C", "records", "steps.jsonl"))
            private_rows = rows(os.path.join(private, "meter.jsonl"))
            mode = os.stat(os.path.join(private, "meter.jsonl")).st_mode & 0o777
        sent = [r["id"] for r in steps if "skipped" not in r]
        skipped = [r for r in steps if "skipped" in r]
        # the coffee break: read at its start (79) and at its end (85, at the reserve): nothing after it
        self.assertEqual(sent, ["b1-01", "s-01", "b1-02"])
        self.assertTrue(skipped and all(r["skipped"] == "the day stopped at the plan's meter" for r in skipped))
        self.assertEqual(day.stop_reason, "the plan's meter reached the reserve")
        self.assertEqual(mode, 0o600)
        self.assertIn(85.0, [r.get("reading") for r in private_rows])
        self.assertFalse(any(any(ch.isdigit() for ch in line) for line in said))     # no reading is ever said


# --- arm C's own compactions in the report ------------------------------------------------------------------------

def entry(ref, short_s, long_s):
    return {"ref": ref, "billing": "per_use", "price_from": None,
            "rates": [{"meter": "input", "lifetime_s": None, "usd_per_million": 5},
                      {"meter": "cache_read", "lifetime_s": None, "usd_per_million": 0.5},
                      {"meter": "cache_write", "lifetime_s": short_s, "usd_per_million": 6.25},
                      {"meter": "cache_write", "lifetime_s": long_s, "usd_per_million": 10},
                      {"meter": "output", "lifetime_s": None, "usd_per_million": 25}],
            "tiers": [], "cache_short_s": short_s, "cache_long_s": long_s}


def arm_c(provider, short_s, long_s):
    """The manifest's arm C on a stand-in day, and a price snapshot of its two models."""
    arm = {"id": "C", "extension_log": None,
           "sessions": [{"session": s, "model": f"m-{s}", "entry": f"{provider}/m-{s}", "window_tokens": None}
                        for s in ("main", "side")]}
    return arm, {"entries": [entry(f"{provider}/m-{s}", short_s, long_s) for s in ("main", "side")]}


class NativeCompaction(unittest.TestCase):
    """Arm C's client compacts by itself (Claude Code's compact_boundary, the Codex CLI's compacted record): the
    report counts it as a compaction of its session, its cost unknown where the client gives none, so that the
    after-compaction questions the day asked after it follow a compaction, as the validator requires."""

    def test_claude_code_s_compaction_is_its_session_s_and_the_extra_questions_follow_it(self):
        import workday_report as WR
        import workday_schema as WS
        with tempfile.TemporaryDirectory() as wd:
            day, _, _ = TheDayWithC.day(self, wd, "claude-subscription", WA.ClaudeCodeSession)
            day.run_arm("C")
            arm, prices = arm_c("anthropic", 300, 3600)
            rec = os.path.join(wd, "C", "records")
            got, _ = WR.requests_of(rec, prices, arm)
            steps = WR.steps_of(rec, SMOKE, got)
            events = WR.events_of(got)
            caveats = WR.unknown_compaction_caveat({"C": got})
        cp = [r for r in got if r["kind"] == "compaction"]
        self.assertEqual([(r["session"], r["by"], r["trigger"], r["tokens"], r["usd"]) for r in cp],
                         [("side", "client", "manual", None, None), ("main", "client", "manual", None, None)])
        self.assertEqual([(e["kind"], e["usd"], e["context_before"]) for e in events], [("compaction", None, 5000)] * 2)
        self.assertTrue(any(s["step"] == "r-cmp-1@after-c-01" for s in steps))
        self.assertEqual(WS.extra_steps_problems("arm C", steps, cp, SMOKE), [])
        self.assertEqual([c["id"] for c in caveats], ["compaction-cost-unknown"])
        self.assertIn("C: 2 (main, side)", caveats[0]["text"])
        # its cost is in no total and not taken for nothing: the rows' sum skips it, and says so
        self.assertAlmostEqual(sum(WR.usd_of(r) for r in got), sum(r["usd"] for r in got if r["usd"] is not None))

    def test_the_codex_cli_s_compacted_record_is_its_session_s(self):
        import workday_report as WR
        with tempfile.TemporaryDirectory() as root:
            s, d = Codex.session(self, root)
            s.step("message", "Read the README.")
            s.step("message", "Now the tests.")
            s.close()
            arm, prices = arm_c("openai", 1800, 43200)
            arm["sessions"] = arm["sessions"][:1]
            got, _ = WR.requests_of(os.path.join(d, "records"), prices, arm)
        cp = [r for r in got if r["kind"] == "compaction"]
        self.assertEqual([(r["session"], r["by"], r["trigger"], r["usd"]) for r in cp], [("main", "client", "codex", None)])
        self.assertEqual(sum(1 for r in got if r["kind"] == "work"), 4)


# --- the meter on a day ---------------------------------------------------------------------------------------------

class DayMeter(unittest.TestCase):
    def meter(self, private, fresh=None, projected=None, clock=None):
        said = []
        m = W.DayMeter("codex-subscription", 80, private, fresh=fresh, say=said.append, projected=projected,
                       clock=clock or (lambda: at(10, 0)))
        return m, said

    def test_codex_needs_a_fresh_reading_before_the_first_request(self):
        with tempfile.TemporaryDirectory() as p:
            m, _ = self.meter(p, fresh=lambda: (None, None))
            self.assertIn("could not be read", m.start())
            m, _ = self.meter(p, fresh=lambda: (81.0, None))
            self.assertIn("reserve", m.start())
            m, _ = self.meter(p, fresh=lambda: (60.0, None), projected=25.0)
            self.assertIn("pilot projects", m.start())
            m, _ = self.meter(p, fresh=lambda: (50.0, None), projected=25.0)
            self.assertIsNone(m.start())

    def test_claude_starts_on_a_saved_reading_under_the_reserve_or_none(self):
        with tempfile.TemporaryDirectory() as p:
            m, _ = self.meter(p)
            self.assertIsNone(m.start())
            self.assertIsNone(m.start(saved=(40.0, at(8, 0))))
            self.assertIn("reserve", m.start(saved=(90.0, at(8, 0))))
            self.assertEqual(m.see(81.0, None, "claude-code"), "the plan's meter reached the reserve")

    def test_unread_for_45_minutes_it_stops_and_other_use_is_a_caveat_in_words(self):
        with tempfile.TemporaryDirectory() as p:
            t = [at(10, 0)]
            seq = iter([(20.0, None), (None, None), (None, None)])
            m, said = self.meter(p, fresh=lambda: next(seq), clock=lambda: t[0])
            self.assertIsNone(m.start())
            t[0] = at(10, 30)
            self.assertIsNone(m.read("at the break coffee"))
            t[0] = at(10, 50)
            self.assertIn("could not be read", m.read("poll 2"))
        with tempfile.TemporaryDirectory() as p:
            seq = iter([(20.0, None), (24.0, None), (25.0, None)])
            m, said = self.meter(p, fresh=lambda: next(seq))
            m.start()
            m.read("at the break lunch")            # +4 with nothing sent: other use of the account
            m.sent()
            m.read("after the break lunch")         # +1 with a step sent: the run's own
            self.assertEqual(len(m.caveats), 1)
            self.assertFalse(any(any(ch.isdigit() for ch in line) for line in said))

    def test_more_than_twice_the_pilot_s_projection_is_a_caveat(self):
        with tempfile.TemporaryDirectory() as p:
            seq = iter([(20.0, None), (31.0, None)])
            m, _ = self.meter(p, fresh=lambda: next(seq), projected=4.0)
            m.start()
            m.sent()
            self.assertEqual(len(m.end()), 1)

    def test_the_saved_readings_of_the_period_only(self):
        with tempfile.TemporaryDirectory() as g:
            W.private_write_row(os.path.join(g, "workday", "r1", "meter.jsonl"),
                                {"route": "codex-subscription", "at": at(9, 0), "reading": 30.0,
                                 "reset_at": at(12, 0, day=5)})
            W.private_write_row(os.path.join(g, "workday", "r0", "meter.jsonl"),
                                {"route": "codex-subscription", "at": at(9, 30), "reading": 99.0,
                                 "reset_at": at(9, 45)})                       # the previous period's
            self.assertEqual(W.saved_reading(g, "codex-subscription", at(10, 0)), (30.0, at(9, 0)))
            self.assertIsNone(W.saved_reading(g, "claude-subscription", at(10, 0)))


class GuardMeter(unittest.TestCase):
    def test_a_key_has_none_and_a_saved_reading_at_the_reserve_refuses(self):
        self.assertTrue(W.guard_meter("openai-api", None, None, DAY1, ["C"], "m", at(9, 0))[1])
        with tempfile.TemporaryDirectory() as g:
            ok, words = W.guard_meter("claude-subscription", 80, g, DAY1, ["C", "K", "KP"], "m", at(9, 0))[1:]
            self.assertTrue(ok)
            self.assertIn("no saved reading", words)
            W.private_write_row(os.path.join(g, "workday", "r", "meter.jsonl"),
                                {"route": "claude-subscription", "at": at(8, 0), "reading": 85.0, "reset_at": None})
            ok, words = W.guard_meter("claude-subscription", 80, g, DAY1, ["C", "K", "KP"], "m", at(9, 0))[1:]
            self.assertFalse(ok)
            self.assertNotIn("85", words)

    def test_the_codex_day_needs_a_pilot_whose_projection_ends_under_the_reserve(self):
        arms = ["C", "K", "KP"]
        with tempfile.TemporaryDirectory() as g:
            ok, words = W.guard_meter("codex-subscription", 80, g, DAY1, arms, "gpt-6.2-sol", at(9, 0))[1:]
            self.assertFalse(ok)
            self.assertIn("pilot", words)
            self.assertTrue(W.guard_meter("codex-subscription", 80, g, DAY1, ["C"], "gpt-6.2-sol", at(9, 0),
                                          pilot_mode=True)[1])
            block = W.ref_tokens(W.reference_of(DAY1), "A", {s["id"] for s in W.first_block(DAY1)})
            W.private_write_row(W.pilots_path(g), {"route": "codex-subscription", "model": "gpt-6.2-sol",
                                                   "date": "2026-12-03", "points": 1.0, "tokens": block})
            W.private_write_row(os.path.join(g, "workday", "r", "meter.jsonl"),
                                {"route": "codex-subscription", "at": at(8, 0), "reading": 10.0, "reset_at": None})
            projected = W.project_points(W.latest_pilot(g, "codex-subscription", "gpt-6.2-sol"), DAY1, arms)
            ref = W.reference_of(DAY1)
            self.assertAlmostEqual(projected, (2 * W.ref_tokens(ref, "A") + W.ref_tokens(ref, "K")
                                               + W.ref_tokens(ref, "KP")) / block - W.ref_tokens(ref, "A") / block)
            ok, words = W.guard_meter("codex-subscription", 80, g, DAY1, arms, "gpt-6.2-sol", at(9, 0))[1:]
            self.assertEqual(ok, 10.0 + projected < 80, words)
            ok = W.guard_meter("codex-subscription", 10.0 + projected - 0.01, g, DAY1, arms, "gpt-6.2-sol",
                               at(9, 0))[1]
            self.assertFalse(ok)


class Pilot(unittest.TestCase):
    def test_the_pilot_is_the_first_work_block(self):
        p = W.pilot_scenario(DAY1)
        self.assertEqual([s["id"] for s in p["steps"]], [f"b1-{i:02d}" for i in range(1, 13)])
        self.assertEqual((p["clock"]["last_step_min"], p["clock"]["end_min"]), (69, 90))
        self.assertEqual(p["breaks"], [])
        self.assertEqual(p["_sha256"], DAY1["_sha256"])
        self.assertEqual(W.scenario_problems({k: v for k, v in p.items() if not k.startswith("_")}), [])

    def test_its_price_is_its_block_s(self):
        import test_workday as TW
        p = TW.snap([TW.entry("gpt-6.2-sol", 2, 0.1, 2.5, 10), TW.entry("gpt-6-luna", 0.1, 0.01, 0.125, 0.5)])
        m = {"main": "gpt-6.2-sol", "side": "gpt-6-luna"}
        day = W.estimate(DAY1, p, m, ["C"], "openai-api", at(8, 30), reference=RUN1)
        block = W.estimate(W.pilot_scenario(DAY1), p, m, ["C"], "openai-api", at(8, 30), reference=RUN1)
        self.assertLess(block["per_arm"]["C"]["expected"], day["per_arm"]["C"]["expected"] / 3)
        self.assertGreater(block["per_arm"]["C"]["expected"], 0)

    def test_its_rate_is_kept_privately(self):
        with tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as wd:
            d = arm_dir(wd)
            with open(os.path.join(d, "records", "main-recorder.jsonl"), "w") as f:
                f.write(json.dumps({"ev": "answer", "usage": {"input_tokens": 9000}}) + "\n")
                f.write(json.dumps({"ev": "answer", "usage": {"input_tokens": 5, "cache_read_input_tokens": 100,
                                                              "cache_creation_input_tokens": 10}}) + "\n")

            class M:
                first, last, stopped, caveats = 10.0, 10.5, None, []
            args = argparse.Namespace(route="codex-subscription", model="gpt-6.2-sol")
            plan = {"run_id": "x-pilot", "schedule": {"date": "2026-12-03"}}
            W.write_pilot(g, plan, args, W.pilot_scenario(DAY1), M, wd)
            row = W.latest_pilot(g, "codex-subscription", "gpt-6.2-sol")
            self.assertEqual((row["points"], row["tokens"]), (0.5, 9115))
            self.assertEqual(os.stat(W.pilots_path(g)).st_mode & 0o777, 0o600)

    def test_a_key_has_no_pilot(self):
        args = W.parser().parse_args(["--scenario", "working-day-1.0", "--route", "openai-api", "--model", "m",
                                      "--pilot", "--dry-run"])
        with self.assertRaises(SystemExit):
            W.pilot(args)


class SkipPilot(unittest.TestCase):
    """--skip-pilot: the Codex plan's day without a pilot's projection, the owner's choice. It waives the pilot and
    nothing else: --reserve is still needed, a saved reading at the reserve still refuses, and during the day the
    meter still stops the run at the reserve. A stale pilot that would refuse the day shows the projection is gone."""

    ARMS = ["C", "K", "KP"]

    def stale_pilot(self, g, points=5.0):
        """A pilot of the model whose projection (about 60 points) would take a day from 30 past a reserve of 80."""
        block = W.ref_tokens(W.reference_of(DAY1), "A", {s["id"] for s in W.first_block(DAY1)})
        W.private_write_row(W.pilots_path(g), {"route": "codex-subscription", "model": "gpt-6.2-sol",
                                               "date": "2026-12-01", "points": points, "tokens": block})

    def saved(self, g, reading):
        W.private_write_row(os.path.join(g, "workday", "r", "meter.jsonl"),
                            {"route": "codex-subscription", "at": at(8, 0), "reading": reading, "reset_at": None})

    def guard(self, g, reserve=80, **kw):
        return W.guard_meter("codex-subscription", reserve, g, DAY1, self.ARMS, "gpt-6.2-sol", at(9, 0), **kw)[1:]

    def args(self, *more):
        return argparse.Namespace(**{"route": "codex-subscription", "model": "gpt-6.2-sol", "pilot": False,
                                     "skip_pilot": False, **dict(more)})

    def test_without_it_the_codex_day_still_needs_a_pilot(self):
        with tempfile.TemporaryDirectory() as g:
            ok, words = self.guard(g)
            self.assertFalse(ok)
            self.assertIn("no pilot of this model yet", words)
            self.stale_pilot(g)
            self.saved(g, 30.0)
            ok, words = self.guard(g)
            self.assertFalse(ok)
            self.assertIn("projects the day past the reserve", words)

    def test_it_waives_the_pilot_and_says_so(self):
        with tempfile.TemporaryDirectory() as g:
            ok, words = self.guard(g, skip_pilot=True)
            self.assertTrue(ok, words)
            self.assertIn("no saved reading", words)
            self.assertIn("the pilot was skipped by --skip-pilot", words)
            self.stale_pilot(g)
            self.saved(g, 30.0)
            ok, words = self.guard(g, skip_pilot=True)
            self.assertTrue(ok, words)
            self.assertIn("the pilot was skipped by --skip-pilot", words)
            self.assertNotIn("30", words)

    def test_it_still_needs_the_reserve_and_refuses_a_saved_reading_at_it(self):
        with tempfile.TemporaryDirectory() as g:
            self.assertEqual(self.guard(g, reserve=None, skip_pilot=True), (False, "no --reserve"))
            self.saved(g, 85.0)
            ok, words = self.guard(g, skip_pilot=True)
            self.assertFalse(ok)
            self.assertIn("at or above the reserve", words)
            self.assertNotIn("85", words)
            self.saved(g, 80.0)
            self.assertFalse(self.guard(g, skip_pilot=True)[0])

    def test_it_cannot_go_with_the_pilot(self):
        base = ["--scenario", "working-day-1.0", "--route", "codex-subscription", "--model", "gpt-6.2-sol",
                "--dry-run"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            W.parser().parse_args(base + ["--pilot", "--skip-pilot"])
        self.assertIn("--skip-pilot: not allowed with argument --pilot", err.getvalue())
        args = W.parser().parse_args(base + ["--skip-pilot"])
        self.assertEqual((args.skip_pilot, args.pilot), (True, False))
        self.assertFalse(W.parser().parse_args(base).skip_pilot)

    def test_the_day_s_meter_gets_no_projection_and_still_stops_at_the_reserve(self):
        with tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as private:
            self.stale_pilot(g)
            projected = W.day_projection(self.args(), g, DAY1, self.ARMS)
            self.assertGreater(30.0 + projected, 80)
            self.assertIsNone(W.day_projection(self.args(("skip_pilot", True)), g, DAY1, self.ARMS))
            self.assertIsNone(W.day_projection(self.args(("pilot", True)), g, DAY1, ["C"]))
            self.assertIsNone(W.day_projection(self.args(("route", "claude-subscription")), g, DAY1, self.ARMS))
            said = []
            m = W.make_meter("codex-subscription", 80, private, g, clock=lambda: at(10, 0), say=said.append,
                             fresh=lambda: (30.0, None), projected=projected)
            self.assertIn("pilot projects", m.start())
            readings = iter([(30.0, None), (80.0, None)])
            m = W.make_meter("codex-subscription", 80, private, g, clock=lambda: at(10, 0), say=said.append,
                             fresh=lambda: next(readings),
                             projected=W.day_projection(self.args(("skip_pilot", True)), g, DAY1, self.ARMS))
            self.assertIsNone(m.start())
            m.sent()
            self.assertEqual(m.see(80.0, None, "codex-cli"), "the plan's meter reached the reserve")
            self.assertEqual(m.end(), [])
            self.assertEqual(m.stopped, "the plan's meter reached the reserve")
        self.assertFalse(any(any(ch.isdigit() for ch in line) for line in said))     # no reading is ever said

    def test_the_full_day_s_dry_run(self):
        with tempfile.TemporaryDirectory() as g:
            os.makedirs(os.path.join(g, "codex-cli"), mode=0o700)
            open(os.path.join(g, "codex-cli", "auth.json"), "w").close()
            os.chmod(os.path.join(g, "codex-cli", "auth.json"), 0o600)
            self.stale_pilot(g)
            self.saved(g, 30.0)
            more = ("--reserve", "80", "--account-free", "the owner, test")
            text, checks = DryRuns.run_dry(self, DryRuns.args(self, "codex-subscription", "gpt-6.2-sol", *more), g)
            self.assertFalse(checks["meter"][0])
            self.assertIn("meter", text.splitlines()[-1])
            text, checks = DryRuns.run_dry(
                self, DryRuns.args(self, "codex-subscription", "gpt-6.2-sol", "--skip-pilot", *more), g)
        self.assertTrue(checks["meter"][0])
        self.assertIn("the pilot was skipped by --skip-pilot", text)
        self.assertNotIn("meter", text.splitlines()[-1].partition("--go would refuse:")[2])
        self.assertIn("Run 2026-12-02-codex-subscription-gpt-6.2-sol", text)


# --- pins, environments, logins, what is published ------------------------------------------------------------------

class Pins(unittest.TestCase):
    def view(self, names):
        table = {}
        for n, v in names:
            table[n] = {"dist-tags": {"latest": v}}
            table[f"{n}@{v}"] = {"version": v, "dist.integrity": "sha512-" + n}
        return lambda spec: table.get(spec)

    def test_the_route_s_own_client_at_an_exact_released_version(self):
        v = self.view([("@earendil-works/pi-coding-agent", "1.7.0"), ("pi-cache-keeper", "0.12.0"),
                       ("@anthropic-ai/claude-code", "2.1.334"), ("@openai/codex", "0.172.0")])
        pins = WA.resolve_pins(DAY1, ["C", "K"], "claude-subscription", None, v, lambda: [])
        self.assertEqual({p.name: p.used_by for p in pins}["@anthropic-ai/claude-code"], ["C"])
        pins = WA.resolve_pins(DAY1, ["C"], "openai-api", {"@openai/codex": "0.172.0"}, v, lambda: [])
        self.assertEqual([(p.name, p.version, p.integrity) for p in pins],
                         [("@openai/codex", "0.172.0", "sha512-@openai/codex")])
        with self.assertRaises(SystemExit):
            WA.resolve_pins(DAY1, ["C"], "openrouter", None, v, lambda: [])
        with self.assertRaises(SystemExit):
            WA.resolve_pins(DAY1, ["C"], "openai-api", {"@openai/codex": "latest"}, v, lambda: [])

    def test_an_installed_client_must_report_its_pin(self):
        class R:
            def __init__(self, out, code=0):
                self.stdout, self.stderr, self.returncode = out, "", code
        pin = WA.Pin("@anthropic-ai/claude-code", "2.1.334", "npm", "sha512-x")
        self.assertIsNone(WA.client_version_problem("claude", pin, {}, lambda a: R("2.1.334 (Claude Code)")))
        self.assertIsNotNone(WA.client_version_problem("claude", pin, {}, lambda a: R("2.1.3345 (Claude Code)")))
        self.assertIsNotNone(WA.client_version_problem("claude", pin, {}, lambda a: R("2.1.335 (Claude Code)")))
        pin = WA.Pin("@openai/codex", "0.172.0", "npm", "sha512-x")
        self.assertIsNone(WA.client_version_problem("codex", pin, {}, lambda a: R("codex-cli 0.172.0")))


class Arms(unittest.TestCase):
    def test_c_where_the_route_has_its_vendor_s_client_and_kp_where_the_gateway_holds_its_credential(self):
        self.assertTrue(W.guard_arms(["C", "K", "KP"], [], "claude-subscription")[1])
        self.assertTrue(W.guard_arms(["C", "K", "KP"], [], "codex-subscription")[1])
        self.assertTrue(W.guard_arms(["A", "KP", "C"], [], "openai-api")[1])
        self.assertTrue(W.guard_arms(["A", "N", "K", "KP", "C"], [], "anthropic-api")[1])
        self.assertFalse(W.guard_arms(["A", "KP"], [], "openrouter")[1])
        self.assertTrue(W.guard_arms(["A", "K", "C"], [], "anthropic-api")[1])
        self.assertEqual(WA.pi_model({"through": "direct"}, "codex-subscription", "gpt-6.2-sol"),
                         "openai-codex/gpt-6.2-sol")
        self.assertEqual(WA.pi_model({"through": "direct"}, "claude-subscription", "claude-opus-5-5"),
                         "anthropic/claude-opus-5-5")
        self.assertEqual(WA.pi_model({"through": "provimux"}, "anthropic-api", "claude-opus-5-5"),
                         "provimux/claude-opus-5-5")

    def test_anthropic_api_kp_gateway_config_and_offline_dry_run(self):
        from unittest import mock
        import workday_price as WP
        from test_workday_price import load_examples_fixture

        _, _, lookup, _ = load_examples_fixture()
        opus = lookup[("anthropic", "claude-opus-5-5")]
        haiku = lookup[("anthropic", "claude-haiku-5-5")]
        snap_meta = {"contract_version": 3, "dataset_version": "snap-ant", "generated_at": "2026-12-07T11:32:03Z"}

        def fake_view(spec):
            versions = {
                "@earendil-works/pi-coding-agent": "1.7.0",
                "pi-cached-compaction": "0.4.0",
                "pi-cache-keeper": "0.12.0",
                "pi-provimux": "0.5.0",
                "@anthropic-ai/claude-code": "2.1.334",
            }
            if "@" in spec[1:]:
                name, ver = spec.rsplit("@", 1)
                return {"version": ver, "dist.integrity": f"sha512-{name}-{ver}"}
            return {"dist-tags": {"latest": versions[spec]}}

        fake_releases = [{
            "tag_name": "v8.1.17-pmx.1", "draft": False, "prerelease": False,
            "published_at": "2026-12-06T12:00:00Z",
            "assets": [{
                "name": f"provimux_{WA.platform_asset()}",
                "digest": "sha256:" + "a" * 64,
                "browser_download_url": "https://github.com/ngvoicu/provimux/releases/download/v8.1.17-pmx.1/"
                                        f"provimux_{WA.platform_asset()}",
            }],
        }]

        with tempfile.TemporaryDirectory() as root:
            g = os.path.join(root, "client-home")
            os.makedirs(g, mode=0o700)
            keys = os.path.join(g, "keys.env")
            with open(keys, "w") as f:
                f.write('ANTHROPIC_API_KEY="sk-test-ant-key"\n')
            os.chmod(keys, 0o600)
            cred = W.P.credential_env("anthropic-api", g)
            self.assertEqual(cred, {"GT_KEY": "sk-test-ant-key"})

            gw_run = os.path.join(root, "gw-run")
            gw = WA.scratch_gateway(gw_run, "anthropic-api", cred, "/tmp/provimux", port=18555)
            gw.key = "gt-client-key"
            cfg = gw.config_text()
            self.assertIn('api-keys:\n  claude:\n    - name: "parity-claude"\n'
                          '      base-url: "https://api.anthropic.com"\n'
                          '      keys:\n        - api-key: "sk-test-ant-key"\n', cfg)
            self.assertNotIn("https://api.anthropic.com/v1", cfg)
            self.assertNotIn("live-lists: false", cfg)
            self.assertNotIn("published-lists: false", cfg)
            self.assertIn("  port: 18555\n", cfg)

            site_dir = os.path.join(root, "site", "v3")
            os.makedirs(os.path.join(site_dir, "readings"))
            with open(os.path.join(site_dir, "meta.json"), "w") as f:
                json.dump({**snap_meta, "directory": {"providers": ["anthropic"], "pi_routes": []}}, f)
            with open(os.path.join(site_dir, "readings", "anthropic.json"), "w") as f:
                json.dump({"meta": snap_meta, "data": {"provider": "anthropic", "readings": [opus, haiku]}}, f)

            work_parent = os.path.join(root, "work")
            os.makedirs(work_parent)
            args = W.parser().parse_args([
                "--scenario", "working-day-1.0",
                "--route", "anthropic-api",
                "--model", "claude-opus-5-5",
                "--side-model", "claude-haiku-5-5",
                "--arms", "A,N,K,KP,C",
                "--start", "08:30",
                "--dry-run",
                "--ceiling-usd", "500",
                "--port", "18555",
                "--workdir", work_parent,
                "--client-home", g,
                "--site-data", os.path.join(root, "site"),
            ])
            plan = W.make_plan(
                args, DAY1, now=at(7, 30, day=13),
                resolve=lambda sc, arms, route, wanted: WA.resolve_pins(
                    sc, arms, route, wanted, view=fake_view, releases=lambda: fake_releases),
                snap=lambda route, models: WP.snapshot(route, models, site_data=args.site_data),
            )
            self.assertEqual(plan["arms"], ["A", "N", "K", "KP", "C"])
            self.assertEqual(plan["port"], 18555)
            lines = []
            with mock.patch.object(W.P, "tvs_lock_path", return_value=os.path.join(root, "no-tvs.lock")):
                checks = W.dry_run(args, DAY1, plan=plan, out=lines.append)
            by_name = {n: (ok, w) for n, ok, w in checks}
            self.assertTrue(by_name["arms"][0], by_name["arms"])
            self.assertEqual(by_name["arms"][1], "A, N, K, KP, C")
            self.assertTrue(all(ok for _, ok, _ in checks), [c for c in checks if not c[1]])
            out = "\n".join(lines)
            self.assertIn("provimux@8.1.17-pmx.1", out)
            self.assertNotIn("--go would refuse", out)


class Environments(unittest.TestCase):
    def test_no_route_s_environment_holds_a_credential(self):
        ambient = dict.fromkeys(("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "CODEX_API_KEY", "OPENAI_API_KEY",
                                 "GT_KEY"), "ambient-secret")
        for route in WA.OWN_CLIENT:
            with mock.patch.dict(os.environ, ambient):
                env = WA.own_env("/tmp/run/C", route, "/tmp/run/tools/node_modules/.bin")
            self.assertEqual([k for k in env if CL.SECRET_NAME.search(k)], [], route)
            self.assertNotIn("ambient-secret", env.values(), route)
            self.assertEqual(env["HOME"], "/tmp/run/C/home")
            self.assertEqual(env["TMPDIR"], "/tmp/run/C/tmp")
            state = env.get("CLAUDE_CONFIG_DIR") or env.get("CODEX_HOME")
            self.assertEqual(state, "/tmp/run/C/state", route)
            self.assertTrue(env["PATH"].startswith("/tmp/run/tools/node_modules/.bin"))

    def test_claude_code_runs_behind_the_keychain_barrier(self):
        if sys.platform != "darwin":
            self.skipTest("macOS only")
        argv = WA.own_sandboxed(["claude", "-p"], "/tmp/run", "claude", probe=NO_PROBE)
        self.assertEqual(argv[0], "/usr/bin/sandbox-exec")
        self.assertIn('(deny process-exec* (regex #"/security$"))', argv[2])
        argv = WA.own_sandboxed(["codex", "exec"], "/tmp/run", "codex", probe=NO_PROBE)
        self.assertNotIn("security", argv[2])

    def test_the_settings_file_says_nothing_but_the_thinking_level(self):
        self.assertEqual(WA.own_settings("claude", DAY1), ({}, "{}\n"))
        s, text = WA.own_settings("codex", DAY1)
        self.assertEqual(s["model_reasoning_effort"], "medium")
        import tomllib
        self.assertEqual(tomllib.loads(text), s)


class OwnCredential(unittest.TestCase):
    """The run's credential is in one private file of arm C's state folder, where its client reads it, and is gone when
    the day ends."""

    KEY = "made-up-credential"
    STORED = {"openai-api": ("auth.json", {"OPENAI_API_KEY": KEY}),
              "anthropic-api": (".claude.json", {"primaryApiKey": KEY}),
              "claude-subscription": (".credentials.json", {"claudeAiOauth": {
                  "accessToken": KEY, "refreshToken": None, "expiresAt": None, "scopes": ["user:inference"],
                  "subscriptionType": None}})}

    def build(self, wd, route, credential, g=None):
        tools = {"claude": "/tmp/claude", "codex": "/tmp/codex"}
        with mock.patch.object(WA, "clone_work"), mock.patch.object(WA, "run", return_value="1.2.3") as run:
            rec = WA.build_arm(wd, "C", W.profile_of(DAY1, "C"), DAY1, route, [], tools, "/tmp/src", g,
                               credential=credential)
        for call in run.call_args_list:
            self.assertNotIn(self.KEY, json.dumps(call.args[1]))
        return rec

    def held(self, wd):
        return [os.path.relpath(os.path.join(d, f), wd) for d, _, fs in os.walk(wd) for f in fs
                if self.KEY in open(os.path.join(d, f)).read()]

    def test_it_is_in_the_one_file_its_client_reads_mode_600(self):
        for route, (name, stored) in self.STORED.items():
            with self.subTest(route=route), tempfile.TemporaryDirectory() as wd, \
                    tempfile.TemporaryDirectory() as dest:
                rec = self.build(wd, route, {"GT_KEY": self.KEY})
                path = os.path.join(wd, "C", "state", name)
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                with open(path) as f:
                    self.assertEqual(json.load(f), stored)
                self.assertEqual(self.held(wd), [f"C/state/{name}"])
                self.assertNotIn(self.KEY, json.dumps(rec))
                WA.copy_public(os.path.join(wd, "C"), dest)
                self.assertEqual(self.held(dest), [])
                self.assertNotIn(name, os.listdir(dest))

    def test_a_route_without_its_credential_is_refused(self):
        for route in self.STORED:
            for credential in (None, {}):
                with self.subTest(route=route), tempfile.TemporaryDirectory() as wd, \
                        self.assertRaisesRegex(SystemExit, "no credential"):
                    self.build(wd, route, credential)

    def test_it_is_deleted_with_the_copies_claude_code_keeps(self):
        for route in self.STORED:
            with self.subTest(route=route), tempfile.TemporaryDirectory() as wd:
                self.build(wd, route, {"GT_KEY": self.KEY})
                state = os.path.join(wd, "C", "state")
                if route == "anthropic-api":       # as Claude Code 2.1.358 leaves them
                    os.makedirs(os.path.join(state, "backups"))
                    for copy in (".claude.json.tmp.1", "backups/.claude.json.backup.1798569016696"):
                        shutil.copy(os.path.join(state, ".claude.json"), os.path.join(state, copy))
                    self.assertEqual(len(self.held(wd)), 3)
                    os.makedirs(os.path.join(state, ".claude.json.lock"))       # its lock is a folder
                self.assertEqual(WA.remove_credential(os.path.join(wd, "C")), [])
                self.assertEqual(self.held(wd), [])
                self.assertFalse([f for f in os.listdir(state) if f.startswith(".claude.json")])
                self.assertTrue(os.path.exists(os.path.join(state, WA.OWN_SETTINGS_FILE[WA.OWN_CLIENT[route]])))
                self.assertEqual(WA.remove_credential(os.path.join(wd, "C")), [])      # again: nothing to delete

    def test_a_link_among_them_is_deleted_never_what_it_names(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as elsewhere:
            self.build(wd, "anthropic-api", {"GT_KEY": self.KEY})
            open(os.path.join(elsewhere, "kept"), "w").close()
            link = os.path.join(wd, "C", "state", ".claude.json.lock")
            os.symlink(elsewhere, link)
            self.assertEqual(WA.remove_credential(os.path.join(wd, "C")), [])
            self.assertFalse(os.path.lexists(link))
            self.assertEqual(os.listdir(elsewhere), ["kept"])

    def test_what_cannot_be_deleted_is_named_and_the_rest_still_goes(self):
        with tempfile.TemporaryDirectory() as wd:
            self.build(wd, "anthropic-api", {"GT_KEY": self.KEY})
            state, backups = os.path.join(wd, "C", "state"), os.path.join(wd, "C", "state", "backups")
            os.makedirs(backups)
            shutil.copy(os.path.join(state, ".claude.json"), os.path.join(backups, ".claude.json.backup.1"))
            os.chmod(state, 0o500)              # nothing can be deleted from it, but from its backups it can
            try:
                left = WA.remove_credential(os.path.join(wd, "C"))
            finally:
                os.chmod(state, 0o700)
            self.assertEqual(left, ["C/state/.claude.json (Permission denied)"])
            self.assertEqual(self.held(wd), ["C/state/.claude.json"])

    def test_the_codex_plan_s_login_stays_to_be_copied_back(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as g:
            os.makedirs(os.path.join(g, "codex-cli"))
            H.write_private(os.path.join(g, "codex-cli", "auth.json"),
                            json.dumps({"OPENAI_API_KEY": None, "tokens": {"access_token": self.KEY}}).encode())
            self.build(wd, "codex-subscription", {"GT_KEY": self.KEY}, g)
            WA.remove_credential(os.path.join(wd, "C"))
            self.assertEqual(self.held(wd), ["C/state/auth.json"])

    def test_its_words_never_show_the_credential_its_environment_no_longer_names(self):
        with tempfile.TemporaryDirectory() as root:
            d = arm_dir(root)
            s = WA.CodexSession("C", "main", "m", WA.own_env(d, "openai-api"), d, root, "/tmp/codex", "medium",
                                say=lambda *a: None, probe=NO_PROBE, credential={"GT_KEY": self.KEY})
            s.close()
            self.assertEqual(s.redact(f"401 for {self.KEY}"), "401 for <secret>")


class CodexLogin(unittest.TestCase):
    def test_copied_in_private_and_copied_back_only_when_refreshed(self):
        with tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as wd:
            os.makedirs(os.path.join(g, "codex-cli"))
            src = os.path.join(g, "codex-cli", "auth.json")
            open(src, "w").write('{"tokens": {"refresh_token": "old"}}')
            os.chmod(src, 0o644)
            d = arm_dir(wd)
            with self.assertRaises(SystemExit):
                WA.codex_login_in(os.path.join(d, "state"), g)
            os.chmod(src, 0o600)
            sha = WA.codex_login_in(os.path.join(d, "state"), g)
            mine = os.path.join(d, "state", "auth.json")
            self.assertEqual(os.stat(mine).st_mode & 0o777, 0o600)
            self.assertIn("not refreshed", WA.login_back(d, g, sha))
            open(mine, "w").write('{"tokens": {"refresh_token": "new"}}')
            words = WA.login_back(d, g, sha)
            self.assertNotIn("new", words)
            with open(src) as f:
                self.assertIn('"new"', f.read())
            self.assertEqual(os.stat(src).st_mode & 0o777, 0o600)


class Published(unittest.TestCase):
    def test_no_meter_reading_reaches_a_published_file(self):
        rec = {"t": "2026-12-02T08:00:00.000Z", "ev": "response", "status": 200,
               "limit_headers": {"anthropic-ratelimit-unified-7d-utilization": "0.42",
                                 "anthropic-ratelimit-unified-status": "allowed", "x-codex-primary-used-percent": "12",
                                 "x-ratelimit-remaining-requests": "9999", "retry-after": "3"}}
        out = json.loads(WA.public_line(json.dumps(rec)))
        # every meter, ratelimit, quota, limit, and retry header goes on publish (matching parity_recorder.ts)
        self.assertEqual(out["limit_headers"], {})
        self.assertIsNone(WA.public_line(json.dumps({"type": "rate_limit_event", "rate_limit_info": {}})))
        self.assertEqual(WA.public_line('{"ev": "answer"}\n'), '{"ev": "answer"}')
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as dest:
            d = arm_dir(wd)
            with open(os.path.join(d, "records", "main-recorder.jsonl"), "w") as f:
                f.write(json.dumps(rec) + "\n")
            open(os.path.join(d, "state", "config.toml"), "w").write('model_reasoning_effort = "medium"\n')
            open(os.path.join(d, "state", "auth.json"), "w").write("{}")
            os.makedirs(os.path.join(d, "state", "sessions"))
            WA.copy_public(d, dest)
            self.assertEqual(sorted(os.listdir(dest)), ["config.toml", "main-recorder.jsonl"])
            with open(os.path.join(dest, "main-recorder.jsonl")) as f:
                text = f.read()
        self.assertNotIn("unified-7d", text)

    def test_no_raw_provider_id_reaches_a_published_file(self):
        """The items an answer's usage attributes its tokens to are named by OpenAI's ids: each one is published as its
        sha12 tag, the same id as the same tag, and the scan refuses the raw file and passes the published one."""
        ids = [kind + "_" + "0123456789abcdef" * 3 + "ab" for kind in ("fc", "rs", "at", "ctc", "call", "msg")]
        answers = [{"ev": "answer", "response_id": "resp_" + "0123456789abcdef" * 3 + n,
                    "usage": {"input_tokens": 60, "attribution": {"items": {i: {"input_tokens": 10} for i in ids}}}}
                   for n in ("01", "02")]
        with tempfile.TemporaryDirectory() as root:
            d, dest = arm_dir(root, "K"), os.path.join(root, "public")
            with open(os.path.join(d, "records", "main-recorder.jsonl"), "w") as f:
                f.write("".join(json.dumps(a) + "\n" for a in answers))
            with open(os.path.join(d, "records", "day.log"), "w") as f:
                f.write(f"the tool call {ids[0]} failed\n")
            WA.copy_public(d, dest)
            WA.copy_text_public(os.path.join(d, "records", "day.log"), os.path.join(dest, "day.log"))
            published = rows(os.path.join(dest, "main-recorder.jsonl"))
            with open(os.path.join(dest, "day.log")) as f:
                log = f.read()
            scans = [scan(folder, root) for folder in (os.path.join(d, "records"), dest)]
        tags = [WA.sha12(i) for i in ids]
        self.assertEqual([list(a["usage"]["attribution"]["items"]) for a in published], [tags, tags])
        self.assertEqual([a["response_id"] for a in published], [WA.sha12(a["response_id"]) for a in answers])
        self.assertEqual(log, f"the tool call {tags[0]} failed\n")
        self.assertEqual([s.returncode for s in scans], [1, 0], scans[1].stdout + scans[1].stderr)
        self.assertEqual(scans[0].stdout.count("a raw provider identifier"), 2)
        self.assertEqual(WA.public_text("at_least_one_request, call_the_tool"), "at_least_one_request, call_the_tool")

    def test_a_session_is_published_under_one_tag(self):
        """Pi's session ids (the extension's log names them) are published as their sha12 tags: one tag for a session
        in every line, file and export, another for another session; a session's name in the run stays."""
        main, side = ("01a2b3c4-d5e6-" + "7f80-9a1b-2c3d4e5f607" + n for n in "12")
        with tempfile.TemporaryDirectory() as root:
            d = arm_dir(root, "K")
            os.makedirs(os.path.join(d, "agent"))
            with open(os.path.join(d, "agent", "cache-keeper.jsonl"), "w") as f:
                f.write("".join(json.dumps({"event": "warm", "session": s}) + "\n" for s in (main, side, main)))
            with open(os.path.join(d, "records", "steps.jsonl"), "w") as f:
                f.write(json.dumps({"id": "s-01", "to": "side", "answer": f"see sessions/side/x_{side}.jsonl"}) + "\n")
            exports = []
            for name in ("public", "public-again"):
                WA.copy_public(d, os.path.join(root, name))
                exports.append({f: rows(os.path.join(root, name, f)) for f in ("cache-keeper.jsonl", "steps.jsonl")})
            scans = [scan(folder, root).returncode for folder in (os.path.join(d, "agent"), os.path.join(root, "public"))]
        tags = [WA.sha12(s) for s in (main, side)]
        self.assertEqual(len(set(tags)), 2)
        self.assertEqual([r["session"] for r in exports[0]["cache-keeper.jsonl"]], [tags[0], tags[1], tags[0]])
        self.assertEqual(exports[0]["steps.jsonl"],
                         [{"id": "s-01", "to": "side", "answer": f"see sessions/side/x_{tags[1]}.jsonl"}])
        self.assertEqual(exports[0], exports[1])
        line = json.dumps(exports[0]["cache-keeper.jsonl"][0])
        self.assertEqual(WA.public_line(line), line)                # already a tag: as it is
        self.assertEqual(scans, [1, 0])

    def test_the_meter_s_header_is_read_from_a_recorder_privately(self):
        with tempfile.TemporaryDirectory() as wd:
            path = os.path.join(wd, "r.jsonl")
            with open(path, "w") as f:
                f.write(json.dumps({"t": "2026-12-02T08:00:00.000Z", "ev": "response", "limit_headers": {
                    "anthropic-ratelimit-unified-7d-utilization": "0.42",
                    "anthropic-ratelimit-unified-7d-reset": "1797000000"}}) + "\n")
                f.write(json.dumps({"t": "2026-12-02T08:01:00.000Z", "ev": "answer"}) + "\n")
            got = WA.meter_readings(path, "anthropic-ratelimit-unified-7d-utilization")
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0][1], 42.0)
        self.assertEqual(got[0][2], 1797000000.0)


# --- the dry runs ---------------------------------------------------------------------------------------------------

class DryRuns(unittest.TestCase):
    def args(self, route, model, *more):
        return W.parser().parse_args(["--scenario", "working-day-1.0", "--route", route, "--model", model,
                                      "--start", "10:00", "--workdir", tempfile.gettempdir(), "--port", "18598",
                                      "--dry-run", *more])

    def run_dry(self, args, g):
        args.client_home = g
        pins = [WA.Pin("@anthropic-ai/claude-code", "2.1.334", "npm", "sha512-x", ["C"]),
                WA.Pin("@openai/codex", "0.172.0", "npm", "sha512-y", ["C"])]
        scenario = W.pilot_scenario(DAY1) if args.pilot else DAY1
        plan = W.make_plan(args, scenario, now=at(9, 0), resolve=lambda *a, **k: pins,
                           snap=lambda route, models: None)
        lines = []
        checks = W.dry_run(args, scenario, plan, out=lines.append)
        return "\n".join(lines), dict((n, (ok, w)) for n, ok, w in checks)

    def test_the_codex_pilot_s_dry_run(self):
        with tempfile.TemporaryDirectory() as g:
            os.makedirs(os.path.join(g, "codex-cli"), mode=0o700)
            open(os.path.join(g, "codex-cli", "auth.json"), "w").close()
            os.chmod(os.path.join(g, "codex-cli", "auth.json"), 0o600)
            text, checks = self.run_dry(self.args("codex-subscription", "gpt-6.2-sol", "--pilot", "--reserve", "80",
                                                  "--account-free", "the chief, test"), g)
        self.assertIn("Pilot 2026-12-02-codex-subscription-gpt-6.2-sol-pilot", text)
        self.assertIn("C    The vendor's own client", text)
        self.assertIn("codex exec --json --dangerously-bypass-approvals-and-sandbox", text)
        self.assertEqual(sum(1 for line in text.splitlines() if " main  message" in line), 12)
        self.assertTrue(checks["meter"][0])
        self.assertTrue(checks["credential"][0])
        self.assertTrue(checks["account"][0])

    def test_the_claude_day_s_dry_run(self):
        with tempfile.TemporaryDirectory() as g:
            # Explicit --arms C,K,KP: subscription defaults are A,K,KP, and this test covers arm C's dry-run output.
            text, checks = self.run_dry(self.args("claude-subscription", "claude-opus-5-5", "--arms", "C,K,KP",
                                                  "--reserve", "80", "--account-free", "the chief, test"), g)
        self.assertIn("C    The vendor's own client", text)
        self.assertIn("claude -p --output-format stream-json", text)
        self.assertIn("the plan's setup token in <work>/C/state/.credentials.json only (mode 600", text)
        self.assertEqual(checks["arms"], (True, "C, K, KP"))
        self.assertFalse(checks["credential"][0])          # no token file in this client home
        self.assertTrue(checks["meter"][0])


if __name__ == "__main__":
    unittest.main()
