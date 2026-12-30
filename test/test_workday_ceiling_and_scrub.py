"""The working-day runner's last fixes, made simpler (docs/benchmark/working-day.md, sections 1.8, 3.2 and 3.3): each
test is a case the two reviews found, and each failed on the runner before these fixes.

1. The dollar ceiling is a plain monitor: a step is sent only while the priced spend is below the ceiling, every
   request is priced as it is recorded, and at the ceiling every session is aborted; the dry run recommends its
   ceiling x 1.3, under which the calibration's own reference day runs to its end.
2. Arm C's prompt is not written past 20:30, whatever the clock said when its process was started.
3. No provider's or client's words in a public file: a failure is its category and HTTP status.
4. The replay carries a request of unknown cost (a native compaction, `tokens` null) as unknown.
5. The recorder reads `cache_control` only where Anthropic's API places a breakpoint.

Nothing here sends a model request, touches the network, or reads the owner's ~/.pi, ~/.claude or ~/.codex.

    python3 -m unittest discover -s test -p "test_workday_ceiling_and_scrub.py"
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "harness"))
sys.path.insert(0, HERE)
import day as D  # noqa: E402
import workday as W  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_price as WP  # noqa: E402
import workday_report as WR  # noqa: E402
import workday_schema as WS  # noqa: E402
from test_workday import ASTRA, DAY1, LUNA, RUN1, RUN1_START, SMOKE, at, run1_prices, snap  # noqa: E402

QUOTA_WORDS = "5-hour limit: 73% used"


def rows(path):
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


def a_day(wd, scenario, arms, clock, session_class, ceiling, spend, start="10:00", now0=None, **k):
    """A Day as the runner makes one, with stand-in sessions: only arguments the runner had before these fixes."""
    sched = W.schedule(scenario, start, now=now0 or at(9, 59))
    records = {}
    for a in arms:
        for sub in ("records", "agent"):
            os.makedirs(os.path.join(wd, a, sub), exist_ok=True)
        path = os.path.join(wd, a, "agent", "settings.json")
        with open(path, "w") as f:
            f.write("{}")
        records[a] = {"settings_sha256": WA.sha256_file(path)}
    return W.Day(scenario, sched, wd, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "openai-api",
                 {"pi": "/tmp/pi", "codex": "/tmp/codex"}, {"GT_KEY": "k"}, None, records, day=D.Day(sched["t0"], now=clock), session_class=session_class,
                 clock=clock, sleep=lambda s: None, ceiling_usd=ceiling, spend=spend, **k)


# --- 1. the dollar ceiling: a plain monitor ---------------------------------------------------------------------------

class Requests:
    """A stand-in Pi session whose every step makes `n` requests of `usd` each, one at a time, as Pi's agent loop does;
    each request recorded is reported to the day (`on_request`), and an aborted session makes no further request."""
    n, usd = 3, 0.03
    made = []
    spent = [0.0]
    lock = threading.Lock()

    def __init__(self, arm, name, *a, **k):
        self.arm, self.name, self.compactions, self.aborted = arm, name, [], False

    def step(self, kind, text):
        for _ in range(self.n):
            if self.aborted:
                break
            with Requests.lock:
                Requests.spent[0] += self.usd
                Requests.made.append(self.arm)
            cb = getattr(self, "on_request", None)
            if cb:
                cb()
        return None, "ok", True

    def context(self):
        return {"context": 1000}

    def abort(self):
        self.aborted = True

    def close(self):
        pass


class TheMonitor(unittest.TestCase):
    def test_0_95_then_three_requests_of_0_03_stops_after_the_one_that_crosses_1_00(self):
        """The review's case: $0.95 spent, a $1.00 ceiling, a step making three $0.03 requests. The runner returned
        success at $1.04; the monitor stops the day after the second request ($1.01) and the third is never made."""
        Requests.made, Requests.spent = [], [0.95]
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, SMOKE, ["A"], lambda: at(10, 0), Requests, 1.00, lambda: Requests.spent[0])
            d.run_arm("A")
            got = rows(os.path.join(wd, "A", "records", "steps.jsonl"))
        self.assertEqual(len(Requests.made), 2)
        self.assertAlmostEqual(Requests.spent[0], 1.01)
        self.assertIn("ceiling", d.stop_reason)
        self.assertEqual([r["id"] for r in got if "skipped" not in r], ["b1-01"])
        self.assertTrue(all(r["skipped"] == "the day stopped at its dollar ceiling" for r in got if "skipped" in r))

    def test_a_step_is_sent_only_below_the_ceiling(self):
        Requests.made, Requests.spent = [], [1.00]
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, SMOKE, ["A"], lambda: at(10, 0), Requests, 1.00, lambda: Requests.spent[0])
            d.run_arm("A")
        self.assertEqual(Requests.made, [])
        self.assertIn("ceiling", d.stop_reason)

    def test_the_spend_of_an_arm_is_priced_again_only_when_its_files_moved(self):
        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, SMOKE, ["A"], lambda: at(10, 0), Requests, 1.00, None, prices=snap([LUNA]))
            rec = os.path.join(wd, "A", "records", "main-recorder.jsonl")
            calls = []
            real = W.priced_spend
            W.priced_spend = lambda *a: calls.append(a) or real(*a)
            try:
                for _ in range(3):
                    d.spent()
                with open(rec, "a") as f:
                    f.write(json.dumps({"t": WA.iso_ms(at(10, 0)), "ev": "request", "model": "gpt-6-luna"}) + "\n")
                    f.write(json.dumps({"t": WA.iso_ms(at(10, 0, 5)), "ev": "answer", "type": "response.completed",
                                        "usage": {"input_tokens": 100000, "output_tokens": 0,
                                                  "input_tokens_details": {"cached_tokens": 0}}}) + "\n")
                usd = d.spent()
            finally:
                W.priced_spend = real
        self.assertEqual(len(calls), 2)
        self.assertAlmostEqual(usd, 0.01)          # 100,000 uncached tokens of Luna at $0.10 a million

    def test_the_calibration_s_four_identical_a_traces_run_to_the_end_under_the_recommended_ceiling(self):
        """Run 1's A trace, four times at once, at Sol's and Luna's prices: under the dry run's recommended
        --ceiling-usd (its ceiling x 1.3) every arm sends every step and the day is not stopped. The step projections
        stopped this day at $8.37 of $13 when four arms dispatched b5-02 together."""
        sol = next(e for e in run1_prices()["entries"] if e["ref"] == "openai/gpt-6.2-sol")
        prices = dict(snap([LUNA]), entries=[sol, WP.price_entry("openai", LUNA)])
        models = {"main": "gpt-6.2-sol", "side": "gpt-6-luna"}
        arms = ["A", "A.2", "A.3", "A.4"]
        start = at(8, 30, day=3)
        est = W.estimate(DAY1, prices, models, arms, "openai-api", start)
        self.assertEqual(est["recommended"], round(est["ceiling"] * 1.3, 2))
        ref = WP.read_reference(RUN1)
        by_model = {e["ref"].split("/", 1)[1]: e for e in prices["entries"]}
        entries = {r: by_model[models[r]] for r in ("main", "side")}
        write = W.replay_arms(DAY1, ["A"], "openai-api", entries, ref["arms"])[0]["write_lifetime_s"]
        role = {s["id"]: s["role"] for s in DAY1["sessions"]}
        trace = {}
        for r in ref["arms"]["A"]:
            rl = role[r["session"]]
            trace.setdefault((r["step"], r["session"]), []).append(
                WP.price_request(entries[rl], r["tokens"], write[rl], start))
        one_arm = sum(sum(v) for v in trace.values())
        spent = [0.0]
        lock = threading.Lock()

        class Replay:
            """Run 1's A requests of each step, priced at the target, reported one by one as recorded."""
            def __init__(self, arm, name, *a, **k):
                self.arm, self.name, self.compactions, self.aborted = arm, name, [], False
                self.todo = [s["id"] for s in DAY1["steps"] if s["session"] == name]

            def step(self, kind, text):
                for usd in trace.get((self.todo.pop(0), self.name), []):
                    if self.aborted:
                        break
                    with lock:
                        spent[0] += usd
                    self.on_request()
                return None, "ok", True

            def context(self):
                return {"context": 1000}

            def abort(self):
                self.aborted = True

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as wd:
            d = a_day(wd, DAY1, arms, lambda: at(8, 0, day=3), Replay, est["recommended"], lambda: spent[0],
                      start="08:30", now0=at(7, 0, day=3))
            threads = [threading.Thread(target=d.run_arm, args=(a,)) for a in arms]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            steps = {a: rows(os.path.join(wd, a, "records", "steps.jsonl")) for a in arms}
        self.assertIsNone(d.stop_reason)
        for a in arms:
            self.assertEqual(len(steps[a]), len(DAY1["steps"]), a)
            self.assertFalse([r for r in steps[a] if "skipped" in r], a)
        self.assertAlmostEqual(spent[0], 4 * one_arm, places=6)
        self.assertLess(spent[0], est["recommended"])

    def test_the_dry_run_prints_the_recommended_ceiling_and_the_bound(self):
        est = W.estimate(SMOKE, snap([LUNA]), {"main": "gpt-6-luna", "side": "gpt-6-luna"}, ["A", "N", "K", "KP"],
                         "openai-api", at(9, 0))
        out = []
        W.print_plan(argparse.Namespace(route="openai-api", side_model=None), SMOKE, bare_plan(est), [], out.append)
        line = next(x for x in out if "recommended --ceiling-usd" in x)
        self.assertIn(f"{round(est['ceiling'] * 1.3, 2):.2f}", line)
        self.assertIn("at most one per arm session", line)


def bare_plan(est):
    return {"schedule": "not made here", "arms": [], "not_run": [], "pins": [], "prices": None, "estimate": est,
            "models": {"main": "m", "side": "m"}, "run_id": "x", "results": os.path.join(REPO, "results", "x"),
            "workdir": "/tmp/x", "pilot": False}


# --- 2. arm C: no prompt written past 20:30 --------------------------------------------------------------------------

class FakeClient:
    """A vendor's client as a stand-in process: what is written to its stdin is kept; it prints nothing."""

    def __init__(self, started):
        self.started, self.written, self.killed = started, [], False
        self.stdout = io.BytesIO(b"")
        me = self

        class In:
            def write(self, b):
                me.written.append(b)

            def close(self):
                pass
        self.stdin = In()

    def __call__(self, argv, **k):
        self.started.append(True)
        return self

    def poll(self):
        return 0 if self.killed else None

    def kill(self):
        self.killed = True

    def terminate(self):
        self.killed = True

    def wait(self, timeout=None):
        return -9 if self.killed else 0


class ArmCAtTheEnd(unittest.TestCase):
    def test_admitted_at_20_29_54_and_written_at_20_30_01_it_gets_nothing(self):
        """The review's case: the gate passed at 20:29:54 (six seconds left) when the process was started, and the
        prompt would be written at 20:30:01. Nothing is written, the process is killed, and the step is not sent."""
        started = []
        fake = FakeClient(started)
        clock = lambda: at(20, 30, 1) if started else at(20, 29, 54)  # noqa: E731
        with tempfile.TemporaryDirectory() as wd:
            d = os.path.join(wd, "C")
            for sub in ("records", "work", "state", "home", "tmp"):
                os.makedirs(os.path.join(d, sub))
            s = WA.ClaudeCodeSession("C", "main", "claude-opus-5-5", {}, d, wd, "/tmp/claude", "medium",
                                     say=lambda *a: None, day=D.Day(at(10, 0), now=clock), popen=fake,
                                     probe=lambda p: None, clock=clock)
            with self.assertRaises(WA.NotSent) as e:
                s.step("message", "Read the README.")
            s.close()
        self.assertEqual(started, [True])          # admitted: the process was started before 20:30
        self.assertEqual(fake.written, [])         # and got nothing
        self.assertTrue(fake.killed)
        self.assertIn("day's end", str(e.exception))


# --- 3. no provider's words in a public file ---------------------------------------------------------------------------

class Refuses:
    """A stand-in arm-C session refused on its first request in the client's words, which carry a plan's quota."""

    def __init__(self, arm, name, *a, **k):
        self.arm, self.name, self.compactions, self.answered = arm, name, [], 0
        self.last_error = f"API Error: 429 {QUOTA_WORDS} · resets 3pm"

    def step(self, kind, text):
        return None, f"ERROR {self.last_error}", False

    def refusal(self):
        return self.last_error

    def context(self):
        return {"context": None}

    def abort(self):
        pass

    def close(self):
        pass


class NoProviderWords(unittest.TestCase):
    def test_the_categories(self):
        self.assertEqual(WS.public_failure(QUOTA_WORDS), "plan_limit")
        self.assertEqual(WS.public_failure("429 Too Many Requests: rate limited"), "rate_limited (HTTP 429)")
        self.assertEqual(WS.public_failure("Your credit balance is too low"), "billing")
        self.assertEqual(WS.public_failure("401 invalid x-api-key"), "auth (HTTP 401)")
        self.assertEqual(WS.public_failure("timeout on prompt"), "timeout")
        self.assertEqual(WS.public_failure("529 Overloaded"), "provider_error (HTTP 529)")
        self.assertEqual(WS.public_failure("context of 500,000 tokens"), "provider_error")
        for w in (QUOTA_WORDS, "anything at all"):
            self.assertRegex(WS.public_failure(w), WS.FAILURE_RE)

    def test_a_refusal_with_a_quota_reaches_no_public_file_and_is_kept_privately(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as private:
            d = a_day(wd, SMOKE, ["C"], lambda: at(10, 0), None, None, None, private=private)
            d.own_session_class = Refuses
            d.run_arm("C")
            steps = rows(os.path.join(wd, "C", "records", "steps.jsonl"))
            log = open(os.path.join(wd, "day.log")).read()
            kept = rows(os.path.join(private, "failures.jsonl"))
            mode = os.stat(os.path.join(private, "failures.jsonl")).st_mode & 0o777
            plan = {"arms": ["C"], "not_run": [], "pins": [], "run_id": "2026-12-03-openai-api-gpt-6-luna",
                    "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"}}
            d.records["C"]["client"] = {"name": "codex-cli", "version": "1.0.0"}
            doc = W.manifest(SMOKE, plan, argparse.Namespace(route="openai-api"),
                             W.schedule(SMOKE, "10:00", now=at(9, 0)), d.records, wd, "test")
        public = json.dumps(steps) + log + json.dumps(doc)
        self.assertNotIn("73%", public)
        self.assertNotIn("5-hour", public)
        self.assertEqual(steps[0]["error"], "plan_limit (HTTP 429)")
        self.assertEqual(steps[0]["answer"], "")
        c = doc["arms"][0]
        self.assertEqual((c["status"], c["reason"], c["evidence"]), ("not_run", "plan_limit", "plan_limit (HTTP 429)"))
        self.assertEqual(WS.check_shape(doc, "workday-manifest-1"), [])
        self.assertTrue(all(QUOTA_WORDS in r["words"] for r in kept))       # the words: private only
        self.assertEqual(mode, 0o600)

    def test_the_validator_and_the_schema_refuse_the_words_in_every_public_field(self):
        with open(os.path.join(RUN1, "run.json")) as f:
            run = json.load(f)
        self.assertEqual(WS.check_shape(run, "workday-run-1"), [])
        cases = []
        for field in ("reason", "evidence"):
            r = json.loads(json.dumps(run))
            r["arms"][4][field] = QUOTA_WORDS
            cases.append((f"arm {field}", r))
        r = json.loads(json.dumps(run))
        r["arms"][0]["steps"][0].update(status="failed", reason=QUOTA_WORDS)
        cases.append(("step reason", r))
        r = json.loads(json.dumps(run))
        r["arms"][0]["steps"][0]["reason"] = f"refused by the client: {QUOTA_WORDS}"
        cases.append(("a refusal's words", r))
        for field in ("reason", "evidence"):
            r = json.loads(json.dumps(run))
            r["not_run"][0][field] = QUOTA_WORDS
            cases.append((f"not_run {field}", r))
        for name, doc in cases:
            self.assertTrue(WS.check_shape(doc, "workday-run-1"), name)
        with open(os.path.join(RUN1, "notes.json")) as f:
            notes = json.load(f)
        notes["not_run"][0]["evidence"] = QUOTA_WORDS
        self.assertTrue(WS.check_shape(notes, "workday-notes-1"))

    def test_the_validator_refuses_the_words_in_the_raw_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = os.path.join(tmp, os.path.basename(RUN1))
            shutil.copytree(RUN1, run)
            with open(os.path.join(run, "run.json")) as f:
                rec = json.load(f)
            self.assertEqual(WS.check_public_words(run, rec), [])
            with open(os.path.join(run, "A", "steps.jsonl"), "a") as f:
                f.write(json.dumps({"id": "x", "ok": False, "answer": f"ERROR {QUOTA_WORDS}", "error": QUOTA_WORDS})
                        + "\n")
            with open(os.path.join(run, "A", "main-events.jsonl"), "a") as f:
                f.write(json.dumps({"at": 1, "type": "message_end", "message": {"errorMessage": QUOTA_WORDS}}) + "\n")
                f.write(json.dumps({"at": 1, "type": "response", "success": False, "error": QUOTA_WORDS}) + "\n")
            with open(os.path.join(run, "A", "main-recorder.jsonl"), "a") as f:
                f.write(json.dumps({"t": "x", "ev": "error", "type": "error", "text": QUOTA_WORDS}) + "\n")
            problems = WS.check_public_words(run, rec)
        self.assertEqual(len(problems), 5, problems)

    def test_the_public_copy_keeps_no_words_of_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            arm = os.path.join(tmp, "A")
            os.makedirs(os.path.join(arm, "records"))
            with open(os.path.join(arm, "records", "main-events.jsonl"), "w") as f:
                for e in ({"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                              "errorMessage": QUOTA_WORDS}},
                          {"type": "auto_retry_start", "errorMessage": QUOTA_WORDS},
                          {"type": "extension_ui_request", "method": "notify", "message": QUOTA_WORDS},
                          {"type": "response", "command": "prompt", "success": False, "error": QUOTA_WORDS},
                          {"type": "response", "command": "compact", "success": False,
                           "error": "Nothing to compact (session too small)"},
                          {"type": "compaction_end", "reason": "threshold", "errorMessage": f"Compaction failed: "
                                                                                            f"{QUOTA_WORDS}"},
                          {"type": "compaction_start", "reason": "threshold"}):
                    f.write(json.dumps(dict(e, at=1.0)) + "\n")
            with open(os.path.join(arm, "records", "main-recorder.jsonl"), "w") as f:
                f.write(json.dumps({"t": "x", "ev": "error", "type": "error",
                                    "text": json.dumps({"error": {"message": QUOTA_WORDS}})}) + "\n")
            WA.copy_public(arm, os.path.join(tmp, "out"))
            events = rows(os.path.join(tmp, "out", "main-events.jsonl"))
            recorder = rows(os.path.join(tmp, "out", "main-recorder.jsonl"))
        text = json.dumps(events) + json.dumps(recorder)
        self.assertNotIn("73%", text)
        self.assertEqual([e["type"] for e in events], ["response", "response", "compaction_end", "compaction_start"])
        self.assertEqual([e.get("error") or e.get("errorMessage") for e in events[:3]],
                         ["plan_limit", "Nothing to compact (session too small)", "plan_limit"])
        self.assertEqual(recorder[0]["text"], "plan_limit")

    def test_run_1_carries_the_codex_refusal_as_a_category_and_a_code(self):
        want = "auth: codex_byok_restricted_by_api_credit_promo"
        with open(os.path.join(RUN1, "run.json")) as f:
            run = json.load(f)
        c = next(a for a in run["arms"] if a["id"] == "C")
        self.assertEqual((c["reason"], c["evidence"]), ("auth", want))
        self.assertEqual([(x["reason"], x["evidence"]) for x in run["not_run"]], [("auth", want)])
        for rel in ("run.json", "manifest.json", "notes.json", "README.md", os.path.join("..", "..", "..",
                                                                                     "workday.json")):
            with open(os.path.join(RUN1, rel)) as f:
                text = f.read()
            self.assertNotIn("This organization cannot be used", text, rel)
            self.assertNotIn("monthly API Credits benefit", text, rel)


# --- 4. the replay and a request of unknown cost ------------------------------------------------------------------------

class UnknownCostInTheReplay(unittest.TestCase):
    def test_an_arm_c_reference_with_a_native_compaction_is_replayed_and_the_dry_run_says_so(self):
        ref = WP.read_reference(RUN1)
        c = [dict(r) for r in ref["arms"]["A"]]
        mid = c[len(c) // 2]
        c.append({"at": mid["done"], "done": mid["done"], "session": "main", "step": None, "kind": "compaction",
                  "by": "client", "trigger": "codex", "model": mid["model"], "entry": mid["entry"], "status": None,
                  "tokens": None, "write_by_lifetime": None, "write_lifetime_s": None, "write_lifetime_from": None,
                  "asked": None, "asked_recorded": False, "idle_s": None, "prior_prompt_tokens": None,
                  "outcome": None, "usd": None, "cost_unknown": True})
        c.sort(key=lambda r: WP._at(r["at"]))
        ref["arms"]["C"] = c
        est = W.estimate(DAY1, run1_prices(), ASTRA, ["A", "C"], "openai-api", RUN1_START, reference=ref)
        self.assertIsNone(est["refused"])
        self.assertEqual(est["per_arm"]["C"]["unknown"], 1)
        self.assertEqual(est["unknown"], 1)
        self.assertEqual(est["per_arm"]["C"]["expected"], est["per_arm"]["A"]["expected"])   # 12.74: run 1's A
        out = []
        W.print_plan(argparse.Namespace(route="openai-api", side_model=None), DAY1, bare_plan(est), [], out.append)
        self.assertTrue(any("1 request(s) of the reference have no known cost" in x for x in out))


# --- 5. the recorder's cache breakpoints ------------------------------------------------------------------------------

SCHEMA_CASE = {
    "model": "claude-opus-5-5",
    "system": [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
    "tools": [{"name": "configure", "description": "d",
               "input_schema": {"type": "object", "properties": {"cache_control": {"type": "object"}}}}],
    "messages": [{"role": "user", "content": [{"type": "text", "text": "y"}]},
                 {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "configure",
                                                    "input": {"cache_control": {"type": "ephemeral"}}}]}],
}


def recorded_ttl(payload):
    """The recorder's `cache_ttl` for a request, by running harness/parity_recorder.ts under node."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "rec.jsonl")
        script = ("const m = await import(process.argv[1]); const h = new Map();"
                  "m.default({on: (n, f) => h.set(n, f)});"
                  "h.get('before_provider_request')({payload: JSON.parse(process.argv[2])},"
                  "{sessionManager: {getSessionId: () => 's'}});")
        subprocess.run(["node", "--input-type=module", "-e", script, os.path.join(REPO, "harness", "parity_recorder.ts"),
                        json.dumps(payload)], check=True, env=dict(os.environ, GT_RECORD=out), capture_output=True)
        return rows(out)[0]["cache_ttl"]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class CacheBreakpoints(unittest.TestCase):
    def test_a_schema_property_named_cache_control_is_no_breakpoint_and_the_write_prices_at_the_hour(self):
        """The review's case: one real 1-hour breakpoint, and a tool whose input_schema has a property named
        cache_control. The recorder said ["1h", null] and the 10,000 Opus tokens written were priced at 5 minutes
        ($0.05); they cost $0.08."""
        ttl = recorded_ttl(SCHEMA_CASE)
        self.assertEqual(ttl, "1h")
        from test_workday_report import OPUS, AnthropicWritesAtTheAskedLifetime as Case
        with tempfile.TemporaryDirectory() as tmp:
            r = Case.arm(Case(), tmp, ttl, Case.NO_SPLIT)[0]
        self.assertEqual(r["write_lifetime_s"], 3600)
        self.assertAlmostEqual(r["usd"], 0.08)
        self.assertEqual(OPUS["ref"], "anthropic/claude-opus-5-5")

    def test_the_three_places_of_a_breakpoint(self):
        one_hour = {"type": "ephemeral", "ttl": "1h"}
        self.assertEqual(recorded_ttl({"tools": [{"name": "t", "input_schema": {}, "cache_control": one_hour}]}), "1h")
        self.assertEqual(recorded_ttl({"messages": [{"role": "user", "content": [
            {"type": "text", "text": "y", "cache_control": {"type": "ephemeral"}}]}]}), None)
        self.assertEqual(recorded_ttl({"system": [{"type": "text", "text": "x", "cache_control": one_hour}],
                                       "messages": [{"role": "user", "content": [
                                           {"type": "text", "text": "y", "cache_control": {"type": "ephemeral"}}]}]}),
                         ["1h", None])

    def test_installed_recorder_loads_outside_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = WA.install_recorder(tmp)
            self.assertEqual(recorder, os.path.join(tmp, "recorder.ts"))
            self.assertTrue(os.path.isfile(recorder))
            for helper in WA.RECORDER_HELPERS:
                self.assertTrue(os.path.isfile(os.path.join(tmp, os.path.basename(helper))))
            script = 'const m = await import(process.argv[1]); if (typeof m.default !== "function") process.exit(1);'
            res = subprocess.run(["node", "--input-type=module", "-e", script, recorder],
                                 capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main()
