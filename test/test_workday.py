"""The working-day runner (harness/workday.py, harness/workday_arms.py): the guards of the design's section 3.3, one
test class each, the scenario loader, the schedule, the pins, the dry run's price (run 1 replayed) and the day's loop with a
stand-in client. Nothing here sends a model request or touches the network.

    python3 -m unittest test.test_workday
"""
import argparse
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "harness"))
import day as D  # noqa: E402
import ports as PT  # noqa: E402
import workday as W  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_price as WP  # noqa: E402
import workday_schema as WS  # noqa: E402


def at(h, m, s=0, day=2):
    """A moment of December 2026, Bucharest time."""
    return dt.datetime(2026, 12, day, h, m, s, tzinfo=D.TZ).timestamp()


SMOKE = W.load_scenario("working-day-smoke-1.0")
DAY1 = W.load_scenario("working-day-1.0")
LUNA = {    # an API v3 reading of openai, as /api/v3/readings/openai answers it
    "model": "gpt-6-luna", "name": "GPT-6 Luna", "access": "api", "apis": ["responses"],
    "modalities": {"input": ["text"], "output": ["text"]},
    "cache": {
        "support": "yes", "short_profile": "30m", "long_profile": "12h",
        "profiles": {
            "30m": {"retention_s": 1800, "rely_on_s": 1800},
            "12h": {"retention_s": 43200, "rely_on_s": 43200},
        },
        "regimes": [
            {"when": {"cache_hint": "30m"}, "value": "30m"},
            {"when": {"api": "responses", "cache_hint": "12h"}, "value": "12h"},
            {"when": {"cache_hint": "none"}, "value": "30m"},
        ],
        "retention": {"options": [
            {"profile": "30m", "when": {"api": "responses"}, "settings": []},
            {"profile": "12h", "when": {"api": "responses"}, "settings": []},
        ]},
    },
    "price": {
        "source": "provider-docs", "date": "2026-12-01",
        "billing": [{"when": {}, "value": "per_use"}],
        "text": [
            {"when": {"service_tier": "standard", "context_tokens_gt": 272000, "region": "global"},
             "value": {"input": 0.2, "output": 0.75, "cache_read": 0.02, "cache_write": {"30m": 0.25, "12h": 0.5}}},
            {"when": {"service_tier": "standard", "region": "global"},
             "value": {"input": 0.1, "output": 0.5, "cache_read": 0.01, "cache_write": {"30m": 0.125, "12h": 0.25}}},
        ],
        "other": [
            {"meter": "web_search", "currency": "USD", "unit": "search", "per": 1000,
             "rates": [{"when": {}, "value": 10}]},
        ],
    },
}


def entry(model, inp, read, write, out):
    """LUNA's reading renamed `model`, at these base prices."""
    e = json.loads(json.dumps(LUNA))
    e["model"] = model
    base = e["price"]["text"][1]["value"]
    base["input"], base["cache_read"], base["output"] = inp, read, out
    base["cache_write"] = {"30m": write, "12h": 2 * write}
    return e


def snap(readings, provider="openai"):
    """A run's `prices` block over v3 readings of one provider."""
    return {"source": "test", "dataset_version": "x", "generated_at": "2026-12-01T23:09:28Z",
            "read_at": "2026-12-02T06:00:00Z", "reader": None,
            "entries": [WP.price_entry(provider, r) for r in readings]}


# --- the scenario and the schedule ----------------------------------------------------------------------------------

class Scenario(unittest.TestCase):
    def test_both_scenarios_load_with_their_hash(self):
        self.assertEqual(len(DAY1["steps"]), 56)
        self.assertEqual(len(DAY1["_sha256"]), 64)
        self.assertEqual(SMOKE["clock"]["last_step_min"], 20)

    def test_a_file_not_named_by_its_id_and_version_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            s = json.load(open(W.scenario_path("working-day-smoke-1.0")))
            json.dump(s, open(os.path.join(d, "other-1.0.json"), "w"))
            with self.assertRaises(SystemExit):
                W.load_scenario("other-1.0", plan_dir=d)

    def test_the_runner_refuses_a_scenario_whose_steps_go_back_or_name_nothing(self):
        s = json.loads(json.dumps({k: v for k, v in SMOKE.items() if not k.startswith("_")}))
        s["steps"][3]["at_min"] = 1
        s["breaks"][0]["after_step"] = "nope"
        problems = W.scenario_problems(s)
        self.assertTrue(any("goes back" in p for p in problems))
        self.assertTrue(any("nope" in p for p in problems))

    def test_default_arms_on_a_key_and_on_a_subscription(self):
        arms, not_run = W.default_arms(DAY1, "openai-api")
        self.assertEqual(arms, ["A", "N", "K", "KP", "C"])         # C attempted on the OpenAI key
        self.assertEqual(not_run, [])
        arms, not_run = W.default_arms(DAY1, "claude-subscription")
        self.assertEqual(arms, ["A", "K", "KP"])
        self.assertEqual(not_run, [])
        arms, not_run = W.default_arms(DAY1, "codex-subscription")
        self.assertEqual(arms, ["A", "K", "KP"])
        self.assertEqual(not_run, [])
        arms, not_run = W.default_arms(DAY1, "openrouter")
        self.assertEqual(arms, ["A", "N", "K", "KP"])
        self.assertEqual([a for a, _ in not_run], ["C"])

    def test_a_calibration_is_four_instances_of_a(self):
        self.assertEqual(W.arm_instances(["A", "A", "A", "A"]), ["A", "A.2", "A.3", "A.4"])

    def test_side_model_defaults_for_claude_5_6(self):
        self.assertEqual(W.SIDE_MODEL["claude-opus-5-6"], "claude-sonnet-5-6")
        self.assertEqual(W.SIDE_MODEL["claude-sonnet-5-6"], "claude-haiku-5-5")
        for model, want in (("claude-opus-5-6", "claude-sonnet-5-6"), ("claude-sonnet-5-6", "claude-haiku-5-5")):
            args = argparse.Namespace(scenario="working-day-smoke-1.0", route="claude-subscription", model=model,
                                      side_model=None, arms="A,K,KP", start="10:00", go=False, dry_run=True,
                                      ceiling_usd=None, reserve=75.0, account_free="owner", pin=None, port=18598,
                                      workdir=tempfile.gettempdir(), client_home=None, site_data=None)
            plan = W.make_plan(args, SMOKE, now=at(9, 0), resolve=lambda *a, **k: [], snap=lambda r, m: None)
            self.assertEqual(plan["models"], {"main": model, "side": want})


class Schedule(unittest.TestCase):
    def test_steps_at_their_minutes_and_the_end_is_the_scenario_s(self):
        s = W.schedule(DAY1, "08:30", now=at(7, 0))
        self.assertEqual(s["t0"], at(8, 30))
        self.assertEqual(dict(s["steps"])["b4-01"], at(14, 30))
        self.assertEqual(s["end"], at(17, 45))

    def test_the_day_s_end_caps_the_scenario_s(self):
        s = W.schedule(SMOKE, "20:00", now=at(19, 0))
        self.assertEqual(s["end"], at(20, 25))

    def test_now_is_the_next_whole_minute(self):
        s = W.schedule(SMOKE, "now", now=at(10, 12, 31))
        self.assertEqual(s["t0"], at(10, 13))


# --- the guards, one class each -------------------------------------------------------------------------------------

class GuardDayRule(unittest.TestCase):
    def test_a_start_after_the_scenario_s_latest_start_is_refused(self):
        with self.assertRaises(SystemExit) as e:
            W.schedule(DAY1, "11:30", now=at(7, 0))
        self.assertIn("outside", str(e.exception))

    def test_a_start_before_eight_is_refused(self):
        with self.assertRaises(SystemExit):
            W.schedule(SMOKE, "07:50", now=at(7, 0))

    def test_a_day_that_would_send_after_half_past_eight_is_refused(self):
        s = json.loads(json.dumps(SMOKE))
        s["clock"]["latest_start"] = "20:20"
        with self.assertRaises(SystemExit) as e:
            W.schedule(s, "20:15", now=at(19, 0))
        self.assertIn("20:", str(e.exception))

    def test_go_refuses_a_start_that_has_passed_and_the_dry_run_says_it(self):
        sched = W.schedule(SMOKE, "10:00", now=at(9, 0))
        self.assertFalse(W.guard_day_rule(sched, at(10, 5), go=True)[1])
        self.assertTrue(W.guard_day_rule(sched, at(10, 5), go=False)[1])
        self.assertTrue(W.guard_day_rule(sched, at(9, 50), go=True)[1])

    def test_a_refused_schedule_is_a_refused_guard(self):
        self.assertFalse(W.guard_day_rule("the start 12:00 is outside", at(9, 0), go=False)[1])

    def test_the_day_stops_sending_at_its_end(self):
        clock = [at(20, 0)]
        sched = W.schedule(SMOKE, "20:00", now=at(19, 0))
        d = W.Day.__new__(W.Day)
        d.sched, d.clock, d.day = sched, lambda: clock[0], D.Day(sched["t0"], now=lambda: clock[0])
        self.assertFalse(d.ended())
        clock[0] = at(20, 25)
        self.assertTrue(d.ended())


class GuardAccountDay(unittest.TestCase):
    def test_a_second_run_of_the_account_that_day_is_refused(self):
        with tempfile.TemporaryDirectory() as g:
            self.assertTrue(W.guard_account_day("openai-api", "2026-12-02", g, results=())[1])
            W.claim(g, {"date": "2026-12-02", "route": "openai-api", "run": "r1", "workdir": "/tmp/x"})
            self.assertFalse(W.guard_account_day("openai-api", "2026-12-02", g, results=())[1])
            self.assertTrue(W.guard_account_day("openai-api", "2026-12-03", g, results=())[1])
            self.assertTrue(W.guard_account_day("anthropic-api", "2026-12-02", g, results=())[1])
            self.assertEqual(os.stat(W.ledger_path(g)).st_mode & 0o777, 0o600)

    def test_a_run_already_in_the_results_or_a_parity_window_that_day_is_refused(self):
        with tempfile.TemporaryDirectory() as g, tempfile.TemporaryDirectory() as res:
            os.makedirs(os.path.join(res, "2026-12-02-openai-api-gpt-6-luna"))
            self.assertFalse(W.guard_account_day("openai-api", "2026-12-02", g, results=(res,))[1])
            os.makedirs(os.path.join(g, "parity", "2026-12-03T0800-openai-api-gpt-6-luna"))
            self.assertFalse(W.guard_account_day("openai-api", "2026-12-03", g, results=())[1])

    def test_without_the_client_home_nothing_can_be_known_and_it_is_refused(self):
        self.assertFalse(W.guard_account_day("openai-api", "2026-12-02", None)[1])


class GuardMachineDay(unittest.TestCase):
    def test_two_runs_a_day_at_most_on_this_machine(self):
        with tempfile.TemporaryDirectory() as g:
            W.claim(g, {"date": "2026-12-02", "route": "openai-api", "run": "r1"})
            self.assertTrue(W.guard_machine_day("anthropic-api", "2026-12-02", g)[1])
            W.claim(g, {"date": "2026-12-02", "route": "anthropic-api", "run": "r2"})
            self.assertFalse(W.guard_machine_day("openrouter", "2026-12-02", g)[1])


class GuardTeamVsSolo(unittest.TestCase):
    def test_a_held_lock_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            lock = os.path.join(d, "real-run.lock")
            self.assertTrue(W.guard_tvs(lock)[1])
            open(lock, "w").close()
            self.assertFalse(W.guard_tvs(lock)[1])
            self.assertFalse(W.guard_tvs(None)[1])


class GuardSubscription(unittest.TestCase):
    def test_a_key_has_no_meter_and_no_login_lock(self):
        self.assertTrue(W.guard_subscription("openai-api", None, None, None, at(9, 0))[1])

    def test_a_subscription_needs_reserve_and_account_free(self):
        self.assertFalse(W.guard_subscription("claude-subscription", None, "chief, today", "/g", at(9, 0),
                                              held=lambda: None)[1])
        self.assertFalse(W.guard_subscription("claude-subscription", 80, None, "/g", at(9, 0), held=lambda: None)[1])

    def test_a_login_held_by_a_night_or_a_window_refuses(self):
        ok, words = W.guard_subscription("codex-subscription", 80, "chief", "/g", at(9, 0),
                                         held=lambda: "a night holds the codex lock")[1:]
        self.assertFalse(ok)
        self.assertIn("night", words)

    def test_with_reserve_account_free_and_the_lock_free_a_subscription_may_start(self):
        ok, words = W.guard_subscription("claude-subscription", 80, "chief", "/g", at(9, 0), held=lambda: None)[1:]
        self.assertTrue(ok)
        self.assertIn("chief", words)
        for bad in (0, -5, 101):
            self.assertFalse(W.guard_subscription("claude-subscription", bad, "chief", "/g", at(9, 0),
                                                  held=lambda: None)[1])


class GuardPorts(unittest.TestCase):
    def test_8317_8787_and_ports_outside_the_range_are_refused(self):
        for port in (8317, 8787, 18499, 18600, 443):
            self.assertFalse(W.guard_ports(port)[1], port)
        self.assertTrue(W.guard_ports(18500)[1])
        self.assertTrue(W.guard_ports(None)[1])

    def test_a_child_whose_environment_names_a_forbidden_port_is_refused(self):
        for port in PT.FORBIDDEN_PORTS:
            self.assertFalse(W.guard_ports(18500, [{"PROVIMUX_BASE_URL": f"http://127.0.0.1:{port}"}])[1])
        self.assertTrue(W.guard_ports(18500, [{"PROVIMUX_BASE_URL": "http://127.0.0.1:18500"}])[1])

    def test_a_child_s_environment_is_built_from_nothing(self):
        os.environ["OPENAI_BASE_URL"] = f"http://127.0.0.1:{PT.FORBIDDEN_PORTS[0]}/v1"
        try:
            env = WA.base_env("/tmp/run/A")
        finally:
            del os.environ["OPENAI_BASE_URL"]
        self.assertNotIn("OPENAI_BASE_URL", env)
        self.assertEqual(env["HOME"], "/tmp/run/A/home")
        self.assertEqual(env["PI_CODING_AGENT_DIR"], "/tmp/run/A/agent")


class GuardPins(unittest.TestCase):
    def test_only_an_exact_released_version(self):
        for v in ("^0.12.0", "~0.12.0", ">=1", "0.12.x", "*", "latest", "next", "0.13.0-beta.1", "1.0.0+build",
                  "file:../pi-cache-keeper", "../x", "github:ngvoicu/x", "a1b2c3d", "", None):
            self.assertIsNotNone(WA.not_exact(v), v)
        self.assertIsNone(WA.not_exact("0.12.0"))
        self.assertIsNone(WA.not_exact("8.1.8-pmx.3", "binary"))
        self.assertIsNotNone(WA.not_exact("8.1.x", "binary"))

    def view(self, table):
        return lambda spec: table.get(spec)

    def test_the_registry_s_latest_with_its_integrity(self):
        v = self.view({"pi-cache-keeper": {"dist-tags": {"latest": "0.12.0"}},
                       "pi-cache-keeper@0.12.0": {"version": "0.12.0", "dist.integrity": "sha512-x"}})
        pin = WA.resolve_npm("pi-cache-keeper", None, v)
        self.assertEqual((pin.version, pin.integrity), ("0.12.0", "sha512-x"))

    def test_a_pre_release_as_latest_a_range_no_integrity_or_an_unknown_version_is_refused(self):
        cases = [({"p": {"dist-tags": {"latest": "1.0.0-rc.1"}}}, None),
                 ({}, "^1.0.0"),
                 ({"p@1.0.0": {"version": "1.0.0"}}, "1.0.0"),
                 ({}, "1.0.0")]
        for table, wanted in cases:
            with self.assertRaises(SystemExit):
                WA.resolve_npm("p", wanted, self.view(table))

    def test_provimux_only_as_a_released_tag_with_its_sha256(self):
        rel = [{"tag_name": "v8.1.9-pmx.1", "prerelease": True, "draft": False, "published_at": "2026-12-02",
                "assets": [{"name": "provimux_8.1.9-pmx.1_darwin_aarch64.tar.gz", "digest": "sha256:aa"}]},
               {"tag_name": "v8.1.8-pmx.3", "prerelease": False, "draft": False, "published_at": "2026-12-01",
                "assets": [{"name": "provimux_8.1.8-pmx.3_darwin_aarch64.tar.gz", "digest": "sha256:bb",
                            "browser_download_url": "https://x/p.tar.gz"}]}]
        pin = WA.resolve_provimux(None, lambda: rel, "darwin_aarch64.tar.gz")
        self.assertEqual((pin.version, pin.integrity), ("8.1.8-pmx.3", "sha256:bb"))
        with self.assertRaises(SystemExit):
            WA.resolve_provimux("8.1.9-pmx.1", lambda: rel, "darwin_aarch64.tar.gz")     # a pre-release
        with self.assertRaises(SystemExit):
            WA.resolve_provimux("8.1.8-pmx.3", lambda: rel, "linux_amd64.tar.gz")        # no asset for this machine

    def test_every_arm_s_packages_pi_itself_and_provimux_for_kp(self):
        table = {}
        for n, v in (("@earendil-works/pi-coding-agent", "1.7.0"), ("pi-cache-keeper", "0.12.0"),
                     ("pi-cached-compaction", "0.2.0"), ("pi-provimux", "105.0.12")):
            table[n] = {"dist-tags": {"latest": v}}
            table[f"{n}@{v}"] = {"version": v, "dist.integrity": "sha512-" + n}
        rel = [{"tag_name": "v8.1.8-pmx.3", "prerelease": False, "draft": False, "published_at": "2026-12-01",
                "assets": [{"name": "provimux_8.1.8-pmx.3_" + WA.platform_asset(), "digest": "sha256:bb"}]}]
        pins = WA.resolve_pins(DAY1, ["A", "N", "K", "KP"], "openai-api", None, self.view(table), lambda: rel)
        by = {p.name: p.used_by for p in pins}
        self.assertEqual(by["@earendil-works/pi-coding-agent"], ["A", "K", "KP", "N"])
        self.assertEqual(by["pi-provimux"], ["KP"])
        self.assertEqual(by["provimux"], ["KP"])
        with self.assertRaises(SystemExit):     # a pin no arm installs
            WA.resolve_pins(DAY1, ["A"], "openai-api", {"pi-provimux": "105.0.12"}, self.view(table), lambda: rel)
        self.assertTrue(W.guard_pins(pins)[1])
        self.assertFalse(W.guard_pins("pins: x: refused")[1])
        self.assertFalse(W.guard_pins([WA.Pin("x", "^1.0.0", "npm", "sha512-x")])[1])
        self.assertFalse(W.guard_pins([WA.Pin("x", "1.0.0", "npm", None)])[1])

    def test_a_variant_without_its_parent_in_the_run_or_with_other_packages_is_refused(self):
        s = json.loads(json.dumps({k: v for k, v in DAY1.items() if not k.startswith("_")}))
        s["arms"].append(dict(s["arms"][2], id="K3", variant_of="K"))
        with self.assertRaises(SystemExit):
            WA.resolve_pins(s, ["A", "K3"], "openai-api", None, lambda spec: None, lambda: [])
        s["arms"][-1]["packages"] = ["pi-cache-keeper", "pi-provimux"]
        with self.assertRaises(SystemExit):
            WA.resolve_pins(s, ["K", "K3"], "openai-api", None, lambda spec: None, lambda: [])


class GuardOneLevel(unittest.TestCase):
    def test_settings_that_name_two_levels_are_refused(self):
        arm = {"id": "K9", "settings": {"cacheKeeper": {"retention": {"day": "30m", "night": "12h"}}}}
        self.assertIsNotNone(WA.levels_problem(arm))
        s = json.loads(json.dumps({k: v for k, v in SMOKE.items() if not k.startswith("_")}))
        s["arms"].append(dict(s["arms"][2], id="K9", settings=arm["settings"]))
        self.assertTrue(any("K9" in p for p in W.scenario_problems(s)))

    def test_one_level_or_none_passes(self):
        self.assertIsNone(WA.levels_problem({"id": "K3", "settings": {"cacheKeeper": {"retention": "12h"}}}))
        self.assertTrue(W.guard_levels(SMOKE, ["A", "N", "K", "KP"])[1])

    def test_a_settings_file_changed_during_the_day_is_recorded(self):
        with tempfile.TemporaryDirectory() as wd:
            os.makedirs(os.path.join(wd, "K", "agent"))
            os.makedirs(os.path.join(wd, "K", "records"))
            path = os.path.join(wd, "K", "agent", "settings.json")
            open(path, "w").write("{}")
            d = W.Day.__new__(W.Day)
            d.workdir, d.clock, d.log = wd, lambda: at(10, 0), os.path.join(wd, "day.log")
            d.records = {"K": {"settings_sha256": WA.sha256_file(path)}}
            import threading
            d.lock = threading.Lock()
            d.settings_check("K", "after the break coffee")
            open(path, "w").write('{"cacheKeeper": {}}')
            d.settings_check("K", "the end")
            rows = [json.loads(x) for x in open(os.path.join(wd, "K", "records", "settings-checks.jsonl"))]
            self.assertEqual([r["same"] for r in rows], [True, False])


class GuardIsolation(unittest.TestCase):
    def test_a_work_folder_under_home_or_the_clients_folders_or_one_that_exists_is_refused(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(W.guard_isolation(os.path.join(home, ".pi", "x"), home, sandbox=True)[1])
            self.assertFalse(W.guard_isolation(os.path.join(home, ".codex"), home, sandbox=True)[1])
            self.assertFalse(W.guard_isolation(os.path.join(home, "runs", "x"), home, sandbox=True)[1])
            self.assertFalse(W.guard_isolation(tmp, home, sandbox=True)[1])
            self.assertTrue(W.guard_isolation(os.path.join(tmp, "fresh"), home, sandbox=True)[1])

    def test_every_child_is_sandboxed_to_the_run_s_folder(self):
        argv = WA.sandboxed(["pi", "--version"], "/tmp/run")
        if sys.platform == "darwin":
            self.assertEqual(argv[:2], ["sandbox-exec", "-p"])
            self.assertIn('(allow file-write* (subpath "', argv[2])
        self.assertEqual(argv[-2:], ["pi", "--version"])

    def test_an_arm_s_environment_is_its_folders_and_the_scratch_gateway_s_where_it_goes_through_it(self):
        class Gw:
            base_url, key = "http://127.0.0.1:18500", "gt-x"
        direct = WA.arm_env("/tmp/run/A", W.profile_of(DAY1, "A"), "/tmp/b", Gw)
        self.assertEqual(direct, WA.base_env("/tmp/run/A", "/tmp/b"))
        through = WA.arm_env("/tmp/run/KP", W.profile_of(DAY1, "KP"), "/tmp/b", Gw)
        self.assertEqual(through, dict(WA.base_env("/tmp/run/KP", "/tmp/b"), PROVIMUX_BASE_URL="http://127.0.0.1:18500",
                                       PROVIMUX_API_KEY="gt-x", PROVIMUX_FAST="false"))


class GuardArms(unittest.TestCase):
    def test_an_arm_without_a_driver_is_refused(self):
        self.assertFalse(W.guard_arms(["A", "D"], [])[1])
        self.assertFalse(W.guard_arms(["A", "C"], [], "openrouter")[1])
        self.assertTrue(W.guard_arms(["A", "C"], [], "openai-api")[1])
        self.assertTrue(W.guard_arms(["A", "A.2"], [("C", "no driver")])[1])


class GuardCredential(unittest.TestCase):
    def test_the_key_file_must_exist_and_be_private(self):
        with tempfile.TemporaryDirectory() as g:
            self.assertFalse(W.guard_credential("openai-api", g)[1])
            p = os.path.join(g, "keys.env")
            open(p, "w").write("OPENAI_API_KEY=x\n")
            os.chmod(p, 0o644)
            self.assertFalse(W.guard_credential("openai-api", g)[1])
            os.chmod(p, 0o600)
            ok, words = W.guard_credential("openai-api", g)[1:]
            self.assertTrue(ok)
            self.assertNotIn("x", words.replace("private", "").replace("<client-home>", "").replace("written", ""))


class GuardCeiling(unittest.TestCase):
    EST = {"ceiling": 0.18, "expected": 0.18, "per_arm": {}}

    def test_go_on_a_key_needs_a_ceiling_and_refuses_one_below_the_price(self):
        self.assertFalse(W.guard_ceiling("openai-api", None, self.EST, go=True)[1])
        self.assertTrue(W.guard_ceiling("openai-api", None, self.EST, go=False)[1])
        self.assertFalse(W.guard_ceiling("openai-api", 0.10, self.EST, go=True)[1])
        self.assertTrue(W.guard_ceiling("openai-api", 1.0, self.EST, go=True)[1])
        self.assertFalse(W.guard_ceiling("openai-api", 1.0, None, go=True)[1])


def claude_reading(model, short_rely=300, long_rely=3600, include_rely=True):
    """Minimal Anthropic/Claude v3 reading for testing rely_on_s enforcement."""
    p5, p1 = {"retention_s": 300}, {"retention_s": 3600}
    if include_rely:
        if short_rely is not None:
            p5["rely_on_s"] = short_rely
        if long_rely is not None:
            p1["rely_on_s"] = long_rely
    return {
        "model": model, "name": model, "access": "subscription", "apis": ["anthropic-messages"],
        "modalities": {"input": ["text"], "output": ["text"]},
        "cache": {
            "support": "yes", "short_profile": "5m", "long_profile": "1h",
            "profiles": {"5m": p5, "1h": p1},
            "regimes": [
                {"when": {"cache_hint": "5m"}, "value": "5m"},
                {"when": {"cache_hint": "1h"}, "value": "1h"},
                {"when": {"cache_hint": "none"}, "value": "5m"},
            ],
            "retention": {"options": [
                {"profile": "5m", "when": {"api": "anthropic-messages"}, "settings": []},
                {"profile": "1h", "when": {"api": "anthropic-messages"}, "settings": []},
            ]},
        },
        "price": {
            "source": "provider-docs", "date": "2026-12-22",
            "billing": [{"when": {}, "value": "subscription"}],
            "reference": {"status": "known", "ref": f"anthropic/{model}"},
            "text": [{"when": {"service_tier": "standard", "region": "global"},
                      "value": {"input": 4.0, "output": 20.0, "cache_read": 0.2,
                                "cache_write": {"5m": 5.0, "1h": 8.0}}}],
            "other": [],
        },
    }


class GuardLifetimes(unittest.TestCase):
    def test_positive_lifetimes_pass_and_invalid_values_fail_closed(self):
        good = {"arms": ["A", "K", "KP"], "prices": {"dataset_version": "ds-ok"},
                "estimate": {"refused": None, "per_arm": {
                    "A": {"lifetime_s": {"main": 300, "side": 300}},
                    "K": {"lifetime_s": {"main": 3600, "side": 3600}},
                    "KP": {"lifetime_s": {"main": 3600, "side": 3600}},
                }}}
        self.assertTrue(W.guard_lifetimes(good)[1])
        for bad in (None, 0, -300, False, True, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                plan = {"arms": ["A", "K", "KP"], "prices": {"dataset_version": "ds-bad"},
                        "estimate": {"refused": None, "per_arm": {
                            "A": {"lifetime_s": {"main": 300, "side": 300}},
                            "K": {"lifetime_s": {"main": bad, "side": 3600}},
                            "KP": {"lifetime_s": {"main": 3600, "side": 3600}},
                        }}}
                name, ok, words = W.guard_lifetimes(plan)
                self.assertEqual(name, "lifetimes")
                self.assertFalse(ok)
                self.assertIn("K", words)
                self.assertIn("main", words)
                self.assertIn("ds-bad", words)
        missing_side = {"arms": ["K"], "prices": {"dataset_version": "ds-miss"},
                        "estimate": {"refused": None, "per_arm": {"K": {"lifetime_s": {"main": 3600}}}}}
        self.assertFalse(W.guard_lifetimes(missing_side)[1])
        pilot_ok = dict(missing_side, pilot=True)
        self.assertTrue(W.guard_lifetimes(pilot_ok)[1])

    def test_claude_opus_5_6_without_rely_on_s_is_strictly_refused(self):
        opus_no_rely = claude_reading("claude-opus-5-6", include_rely=False)
        sonnet_ok = claude_reading("claude-sonnet-5-6", short_rely=300, long_rely=3600)
        prices = dict(snap([opus_no_rely, sonnet_ok], provider="claude-subscription"), dataset_version="ds-56-norely")
        models = {"main": "claude-opus-5-6", "side": "claude-sonnet-5-6"}
        est = W.estimate(DAY1, prices, models, ["A", "K", "KP"], "claude-subscription", RUN1_START)
        self.assertIsNone(est["refused"])
        _, ok, words = W.guard_lifetimes({"arms": ["A", "K", "KP"], "models": models, "prices": prices,
                                          "estimate": est})
        self.assertFalse(ok)
        self.assertIn("main", words)
        self.assertIn("ds-56-norely", words)
        # Also fail closed when no replay estimate is available (e.g. missing reference run)
        _, ok_no_est, words_no_est = W.guard_lifetimes({"arms": ["A", "K", "KP"], "models": models, "prices": prices,
                                                        "estimate": None})
        self.assertFalse(ok_no_est)
        self.assertIn("claude-opus-5-6", words_no_est)
        self.assertIn("ds-56-norely", words_no_est)
        # Missing only long rely_on_s refuses KP (long on claude-subscription) while K (short default) stays short
        opus_short_only = claude_reading("claude-opus-5-6", short_rely=300, long_rely=None)
        prices_short = dict(snap([opus_short_only, sonnet_ok], provider="claude-subscription"),
                            dataset_version="ds-56-short")
        _, ok_short, words_short = W.guard_lifetimes({"arms": ["A", "K", "KP"], "models": models,
                                                      "prices": prices_short, "estimate": None})
        self.assertFalse(ok_short)
        self.assertIn("KP", words_short)
        self.assertIn("claude-opus-5-6", words_short)
        self.assertIn("level long", words_short)
        self.assertIn("ds-56-short", words_short)
        self.assertTrue(W.guard_lifetimes({"arms": ["A", "K"], "models": models,
                                           "prices": prices_short, "estimate": None})[1])
        # Both positive passes
        opus_ok = claude_reading("claude-opus-5-6", short_rely=300, long_rely=3600)
        prices_ok = dict(snap([opus_ok, sonnet_ok], provider="claude-subscription"), dataset_version="ds-56-ok")
        est_ok = W.estimate(DAY1, prices_ok, models, ["A", "K", "KP"], "claude-subscription", RUN1_START)
        self.assertTrue(W.guard_lifetimes({"arms": ["A", "K", "KP"], "models": models, "prices": prices_ok,
                                           "estimate": est_ok})[1])
        self.assertTrue(W.guard_lifetimes({"arms": ["A", "K", "KP"], "models": models, "prices": prices_ok,
                                           "estimate": None})[1])

    def test_no_estimate_fallback_handles_single_profile_and_empty_entries(self):
        codex_entry = {
            "ref": "openai-codex/gpt-6.2-sol", "billing": "reference", "price_from": "openai/gpt-6.2-sol",
            "rates": [
                {"meter": "input", "lifetime_s": None, "usd_per_million": 2.0},
                {"meter": "cache_read", "lifetime_s": None, "usd_per_million": 0.1},
                {"meter": "cache_write", "lifetime_s": 1800, "usd_per_million": 2.5},
                {"meter": "output", "lifetime_s": None, "usd_per_million": 10.0},
            ],
            "tiers": [], "next_change": None, "introductory": None, "service_tiers": [],
            "retention": {"default": "30m", "options": [{"value": "30m", "retention_s": 1800, "profile": "short"}]},
            "cache_short_s": 1800, "cache_long_s": None,
        }
        codex_plan = {"arms": ["C", "K", "KP"], "models": {"main": "gpt-6.2-sol", "side": "gpt-6.2-sol"},
                      "prices": {"dataset_version": "ds-codex", "entries": [codex_entry]}, "estimate": None}
        self.assertTrue(W.guard_lifetimes(codex_plan, DAY1, "codex-subscription")[1])
        self.assertTrue(W.guard_lifetimes(codex_plan)[1])

        empty_plan = {"arms": ["K"], "models": {"main": "claude-opus-5-6", "side": "claude-sonnet-5-6"},
                      "prices": {"dataset_version": "ds-empty", "entries": []}, "estimate": None}
        _, ok_empty, words_empty = W.guard_lifetimes(empty_plan)
        self.assertFalse(ok_empty)
        self.assertIn("ds-empty", words_empty)

    def test_delegates_when_prices_missing_or_estimate_refused(self):
        self.assertTrue(W.guard_lifetimes({"arms": ["K"], "prices": None, "estimate": None})[1])
        self.assertTrue(W.guard_lifetimes({"arms": ["K"], "prices": {"dataset_version": "d"},
                                           "estimate": {"refused": "promo"}})[1])


# --- the price snapshot and the dry run's price ----------------------------------------------------------------------

class Prices(unittest.TestCase):
    def test_an_entry_as_the_run_s_schema_has_it(self):
        e = WP.price_entry("openai", LUNA)
        self.assertEqual(e["ref"], "openai/gpt-6-luna")
        self.assertEqual(e["billing"], "per_use")
        self.assertEqual((e["cache_short_s"], e["cache_long_s"]), (1800, 43200))
        self.assertIn({"meter": "cache_write", "lifetime_s": 1800, "usd_per_million": 0.125}, e["rates"])
        self.assertFalse(any(r["meter"] == "web_search" for r in e["rates"]))
        self.assertEqual(e["tiers"][0]["input_tokens_above"], 272000)
        self.assertEqual(e["retention"], {"default": "30m", "options": [
            {"value": "30m", "retention_s": 1800, "profile": "short"},
            {"value": "12h", "retention_s": 43200, "profile": "long"}]})

    def test_an_entry_without_a_price_is_refused(self):
        e = json.loads(json.dumps(LUNA))
        e["price"]["text"] = []
        with self.assertRaises(SystemExit):
            WP.price_entry("openai", e)

    def test_a_snapshot_of_the_route_s_entries(self):
        s = WP.snapshot("openai-api", ["gpt-6-luna", "gpt-6-luna"],
                        fetch=lambda p: ({"contract_version": 3, "dataset_version": "d",
                                          "generated_at": "2026-12-01T23:09:28.535Z"}, [LUNA]))
        self.assertEqual((s["dataset_version"], s["generated_at"], len(s["entries"])),
                         ("d", "2026-12-01T23:09:28Z", 1))
        self.assertEqual(s["source"], "https://providers.dev/api/v3/readings/openai")
        with self.assertRaises(SystemExit):
            WP.snapshot("openai-api", ["gpt-7"], fetch=lambda p: ({"contract_version": 3}, [LUNA]))
        with self.assertRaises(SystemExit):     # a listing-only row is no entry
            WP.snapshot("openai-api", ["gpt-6-luna"], fetch=lambda p: ({"contract_version": 3},
                                                                       [dict(LUNA, listing_only=True)]))


RUN1 = os.path.join(REPO, "results", "workday", "2026-12-01-openai-api-gpt-6.2-astra")
RUN1_START = at(11, 0, day=1)
ASTRA = {"main": "gpt-6.2-astra", "side": "gpt-6.2-sol"}


def run1_prices():
    with open(os.path.join(RUN1, "prices.json")) as f:
        return json.load(f)


class Reference(unittest.TestCase):
    """The run the dry run's price replays (section 3.4)."""

    def test_it_is_the_newest_run_of_the_major_that_counts(self):
        run1, codex, claude = (os.path.basename(RUN1), "2026-12-15-codex-subscription-gpt-6.2-sol",
                               "2026-12-23-claude-subscription-claude-opus-5-6")
        two = dict(DAY1, version="2.0")
        with tempfile.TemporaryDirectory() as root:
            def publish(run):
                os.mkdir(os.path.join(root, run))
                shutil.copy(os.path.join(os.path.dirname(RUN1), run, "run.json"), os.path.join(root, run))

            self.assertIsNone(W.find_reference(DAY1, root))
            for run, reference in ((run1, run1), (codex, run1), (claude, claude)):     # the Codex day does not count
                publish(run)
                self.assertEqual(W.find_reference(DAY1, root), os.path.join(root, reference))
                self.assertEqual(W.find_reference(SMOKE, root), os.path.join(root, reference))
                self.assertIsNone(W.find_reference(two, root))

    def test_skips_calibration_runs(self):
        run1 = os.path.basename(RUN1)
        with tempfile.TemporaryDirectory() as root:
            cal_id = "2027-01-02-openai-api-gpt-6.2-sol"
            os.mkdir(os.path.join(root, cal_id))
            with open(os.path.join(RUN1, "run.json")) as f:
                cal = json.load(f)
            cal["id"] = cal_id
            cal["date"] = "2027-01-02"
            cal["kind"] = "calibration"
            cal["counts"] = True
            with open(os.path.join(root, cal_id, "run.json"), "w") as f:
                json.dump(cal, f)
            self.assertIsNone(W.find_reference(DAY1, root))
            self.assertIsNone(W.find_reference(SMOKE, root))
            os.mkdir(os.path.join(root, run1))
            shutil.copy(os.path.join(RUN1, "run.json"), os.path.join(root, run1))
            self.assertEqual(W.find_reference(DAY1, root), os.path.join(root, run1))
            self.assertEqual(W.find_reference(SMOKE, root), os.path.join(root, run1))


class Estimate(unittest.TestCase):
    """The dry run's price: run 1 replayed per request (section 3.4), whatever run is the newest."""

    def setUp(self):
        pinned = mock.patch.object(W, "find_reference", return_value=RUN1)
        pinned.start()
        self.addCleanup(pinned.stop)

    def test_run_1_s_four_totals_to_the_cent(self):
        """The test of section 3.2: on run 1's own cell, at run 1's prices, the replay gives its totals."""
        e = W.estimate(DAY1, run1_prices(), ASTRA, ["A", "N", "K", "KP"], "openai-api", RUN1_START)
        self.assertEqual([e["per_arm"][a]["expected"] for a in ("A", "N", "K", "KP")], [12.74, 8.59, 7.39, 8.91])
        self.assertEqual(e["expected"], 37.63)
        for a, v in e["per_arm"].items():
            self.assertGreaterEqual(v["ceiling"], v["expected"], a)
            self.assertEqual(v["lifetime_s"], {"main": 1800, "side": 1800})
        self.assertEqual(e["per_arm"]["K"]["refreshes"], {"expected": 11, "ceiling": 11})
        self.assertIn("replayed per request", e["method"])

    def test_c_is_priced_as_the_baseline_with_its_client_s_level_and_marked(self):
        p = snap([entry("claude-opus-5-5", 4, 0.2, 5, 20), entry("claude-sonnet-5-5", 2, 0.1, 2.5, 10)],
                 provider="claude-subscription")
        for x in p["entries"]:      # Anthropic's two levels: 5 minutes and the hour
            x["rates"] = [r for r in x["rates"] if r["meter"] != "cache_write"] + [
                {"meter": "cache_write", "lifetime_s": 300, "usd_per_million": 5 if "opus" in x["ref"] else 2.5},
                {"meter": "cache_write", "lifetime_s": 3600, "usd_per_million": 8 if "opus" in x["ref"] else 4}]
            x["tiers"], x["cache_short_s"], x["cache_long_s"] = [], 300, 3600
        m = {"main": "claude-opus-5-5", "side": "claude-sonnet-5-5"}
        e = W.estimate(DAY1, p, m, ["C", "K", "KP"], "claude-subscription", RUN1_START)
        c, k, kp = e["per_arm"]["C"], e["per_arm"]["K"], e["per_arm"]["KP"]
        self.assertEqual((c["as"], c["level"], c["lifetime_s"]["main"]), ("A", "long", 3600))
        self.assertIn("priced as arm A", c["marked"])
        self.assertEqual((k["level"], k["write_lifetime_s"]["main"], k["marked"]), ("short", 300, None))
        self.assertEqual((kp["level"], kp["write_lifetime_s"]["main"], kp["marked"]), ("long", 3600, None))

    def test_arm_level_keeper_defaults_short_and_promotes_kp_on_claude_subscription(self):
        k_prof = W.profile_of(DAY1, "K")
        kp_prof = W.profile_of(DAY1, "KP")
        k_long = dict(k_prof, settings={"cacheKeeper": {"cacheRetention": "long"}})
        self.assertEqual(W.arm_level(k_prof, "claude-subscription"), "short")
        self.assertEqual(W.arm_level(k_prof, "openai-api"), "short")
        self.assertEqual(W.arm_level(k_prof), "short")
        self.assertEqual(W.arm_level(k_long, "claude-subscription"), "long")
        self.assertEqual(W.arm_level(kp_prof, "claude-subscription"), "long")
        self.assertEqual(W.arm_level(kp_prof, "codex-subscription"), "short")
        self.assertEqual(W.arm_level(kp_prof, "openai-api"), "short")

    def test_claude_opus_5_6_estimate_uses_short_for_k_and_long_for_kp(self):
        models = {"main": "claude-opus-5-6", "side": "claude-sonnet-5-6"}
        prices = snap([claude_reading(models["main"], 300, 3600), claude_reading(models["side"], 300, 3600)],
                      provider="claude-subscription")
        est = W.estimate(DAY1, prices, models, ["A", "K", "KP"], "claude-subscription", RUN1_START)
        self.assertIsNone(est["refused"])
        self.assertEqual((est["per_arm"]["A"]["level"], est["per_arm"]["A"]["lifetime_s"]),
                         ("short", {"main": 300, "side": 300}))
        self.assertEqual((est["per_arm"]["K"]["level"], est["per_arm"]["K"]["lifetime_s"]),
                         ("short", {"main": 300, "side": 300}))
        self.assertEqual((est["per_arm"]["KP"]["level"], est["per_arm"]["KP"]["lifetime_s"]),
                         ("long", {"main": 3600, "side": 3600}))

    def test_pi_builtin_idle_warmer_applies_to_claude_models_only(self):
        models = {"main": "claude-opus-5-6", "side": "claude-sonnet-5-6"}
        for route, provider in (("claude-subscription", "claude-subscription"), ("anthropic-api", "anthropic")):
            prices = snap([claude_reading(models["main"], 300, 3600), claude_reading(models["side"], 300, 3600)],
                          provider=provider)
            est = W.estimate(DAY1, prices, models, ["A", "K", "KP", "C"], route, RUN1_START)["per_arm"]
            # Plain Pi A warms gaps above the $0.05 savings threshold (~96k tokens on Opus) up to 30m idle cap.
            self.assertGreater(est["A"]["refreshes"]["expected"], 40, route)
            self.assertLess(est["A"]["cold"]["expected"], 15, route)
            self.assertLess(est["A"]["expected"], 12.0, route)
            self.assertGreater(est["A"]["ceiling"], 25.0, route)
            self.assertGreaterEqual(est["A"]["ceiling"], est["A"]["expected"], route)
            self.assertLess(est["K"]["expected"], est["A"]["expected"], route)
            # Arm C is not Pi: zero Pi-warmer refreshes.
            self.assertEqual(est["C"]["refreshes"]["expected"], 0, route)
            # Smoke stays below the ~96k savings threshold -> 0 Pi refreshes.
            smoke_est = W.estimate(SMOKE, prices, models, ["A"], route, RUN1_START)["per_arm"]["A"]
            self.assertEqual(smoke_est["refreshes"]["expected"], 0, route)
        # Explicit cacheWarming: "off" disables Pi's warmer even on Claude.
        s_off = json.loads(json.dumps({k: v for k, v in DAY1.items()}))
        s_off["arms"][0]["settings"] = {"cacheWarming": "off"}
        c_prices = snap([claude_reading(models["main"], 300, 3600), claude_reading(models["side"], 300, 3600)],
                        provider="claude-subscription")
        est_off = W.estimate(s_off, c_prices, models, ["A"], "claude-subscription", RUN1_START)["per_arm"]["A"]
        self.assertEqual(est_off["refreshes"], {"expected": 0, "ceiling": 0})
        self.assertGreater(est_off["cold"]["expected"], 30)
        self.assertGreater(est_off["expected"], 25.0)
        # GPT / Codex / OpenRouter entries have no Pi catalog promptCache TTL -> zero Pi refreshes even at 300s / 150s.
        a_prof = W.profile_of(DAY1, "A")
        for route, provider, mod, short_s in (
            ("openai-api", "openai", "gpt-6.2-astra", 300),
            ("codex-subscription", "openai-codex", "gpt-6.2-sol", 150),
            ("openrouter", "openrouter", "claude-opus-5-6", 300),
        ):
            r = entry(mod, 4, 0.2, 5, 20)
            r["cache"]["profiles"]["30m"]["rely_on_s"] = short_s
            p = snap([r], provider=provider)
            self.assertIsNone(W.pi_warmer_ttl_s(a_prof, p["entries"][0], "short"), route)
            got = W.estimate(DAY1, p, {"main": mod, "side": mod}, ["A", "K"], route, RUN1_START)["per_arm"]
            self.assertEqual(got["A"]["refreshes"], {"expected": 0, "ceiling": 0}, route)
            self.assertGreater(got["A"]["cold"]["expected"], 30, route)
            self.assertLess(got["K"]["expected"], got["A"]["expected"], route)

    def test_claude_reference_client_refreshes_do_not_leak_to_gpt_or_codex(self):
        # A future Claude reference run will carry `by: "client"` keep-warm rows in arm A; replaying it on GPT/Codex
        # must never copy those Pi refreshes onto non-Claude models.
        ref = WP.read_reference(RUN1)
        first_main = next(r for r in ref["arms"]["A"] if r["session"] == "main")
        second_main = [r for r in ref["arms"]["A"] if r["session"] == "main"][1]
        fake_pi_kw = dict(first_main, at=first_main["done"], done=first_main["done"], step=None,
                          kind="keep-warm", by="client", trigger="cache_warm",
                          tokens={"uncached": 2, "cache_read": 100000, "cache_write": 0, "output": 1})
        ref["arms"]["A"] = [first_main, fake_pi_kw, second_main] + ref["arms"]["A"][2:]
        for route, provider, mod, short_s in (
            ("openai-api", "openai", "gpt-6.2-astra", 1800),
            ("codex-subscription", "openai-codex", "gpt-6.2-sol", 150),
        ):
            r = entry(mod, 4, 0.2, 5, 20)
            r["cache"]["profiles"]["30m"]["rely_on_s"] = short_s
            p = snap([r], provider=provider)
            got = W.estimate(DAY1, p, {"main": mod, "side": mod}, ["A"], route, RUN1_START, reference=ref)["per_arm"]["A"]
            self.assertEqual(got["refreshes"], {"expected": 0, "ceiling": 0}, route)

    def test_a_smoke_day_replays_its_own_steps(self):
        p = snap([LUNA])
        m = {"main": "gpt-6-luna", "side": "gpt-6-luna"}
        e = W.estimate(SMOKE, p, m, ["A", "N", "K", "KP"], "openai-api", at(9, 0))
        self.assertIn("its rows of this scenario's steps", e["method"])
        self.assertLess(e["ceiling"], 1.0)
        self.assertGreater(e["expected"], 0)

    def test_a_shorter_lifetime_cools_the_gaps_except_where_the_keeper_warms_them(self):
        p30 = run1_prices()
        p5 = json.loads(json.dumps(p30))
        for x in p5["entries"]:
            x["cache_short_s"] = 300
        e30 = W.estimate(DAY1, p30, ASTRA, ["A", "K"], "openai-api", RUN1_START)["per_arm"]
        e5 = W.estimate(DAY1, p5, ASTRA, ["A", "K"], "openai-api", RUN1_START)["per_arm"]
        self.assertGreater(e5["A"]["expected"], 2 * e30["A"]["expected"])
        self.assertGreater(e5["A"]["cold"]["expected"], 30)
        # K's refreshes are made by its own rule on 5 minutes: many more than run 1's 11, and its gaps stay warm
        self.assertGreater(e5["K"]["refreshes"]["ceiling"], 50)
        self.assertLess(e5["K"]["ceiling"], e5["A"]["ceiling"] / 2)
        self.assertLess(e5["K"]["ceiling"], 2 * e30["K"]["ceiling"])

    def test_a_price_the_rules_leave_unknown_refuses_the_run(self):
        p = run1_prices()
        for x in p["entries"]:
            x["rates"] = [r for r in x["rates"] if r["meter"] != "cache_write"]
            x["tiers"] = []
        e = W.estimate(DAY1, p, ASTRA, ["A"], "openai-api", RUN1_START)
        self.assertIsNone(e["ceiling"])
        self.assertIn("no cache_write price", e["refused"])
        self.assertFalse(W.guard_ceiling("openai-api", 50, e, go=True)[1])


# --- the day, with a stand-in client --------------------------------------------------------------------------------

class FakeSession:
    sent = []

    def __init__(self, arm, name, model, env, arm_dir, run_dir, pi, thinking, say=print, day=None):
        self.arm, self.name, self.compactions = arm, name, []

    def step(self, kind, text):
        FakeSession.sent.append((self.arm, self.name, kind, text))
        if kind == "compact" and self.name == "main":
            self.compactions.append({"at": 0})
        return None, "ok", True

    def context(self):
        return {"context": 1000}

    def close(self):
        pass


class TheDay(unittest.TestCase):
    def day(self, wd, start, now0):
        sched = W.schedule(SMOKE, start, now=now0)
        clock = [now0]
        for a in ("A",):
            for sub in ("records", "agent"):
                os.makedirs(os.path.join(wd, a, sub), exist_ok=True)
            open(os.path.join(wd, a, "agent", "settings.json"), "w").write("{}")
        records = {"A": {"settings_sha256": WA.sha256_file(os.path.join(wd, "A", "agent", "settings.json"))}}
        d = W.Day(SMOKE, sched, wd, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "openai-api",
                  {"pi": "/tmp/pi"}, {"GT_KEY": "k"}, None, records,
                  day=D.Day(sched["t0"], now=lambda: clock[0]), session_class=FakeSession,
                  clock=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        return d, clock

    def test_every_step_in_order_and_the_after_compaction_question_at_once_in_run_1_s_shape(self):
        FakeSession.sent = []
        with tempfile.TemporaryDirectory() as wd:
            d, clock = self.day(wd, "10:00", at(9, 59))
            d.run_arm("A")
            with open(os.path.join(wd, "A", "records", "steps.jsonl")) as f:
                rows = [json.loads(x) for x in f]
        ids = [r["id"] for r in rows]
        self.assertEqual(ids, ["b1-01", "s-01", "b1-02", "b1-04", "s-04", "s-05", "c-01", "r-cmp-1@after-c-01",
                               "r-1", "w-03"])
        for r in rows:
            self.assertTrue({"id", "to", "kind", "recall", "scheduled", "t_sent", "t_first", "t_done", "ok",
                             "context", "answer"} <= set(r), r["id"])
        extra = rows[7]
        self.assertEqual((extra["kind"], extra["recall"], extra["question"], extra["scheduled"]),
                         ("msg", True, "q-page-size", None))
        self.assertEqual(extra["t_sent"], rows[6]["t_done"])          # at once, after the compacting step
        self.assertEqual((rows[4]["kind"], rows[4]["to"]), ("compact", "side"))
        self.assertEqual((rows[8]["kind"], rows[8]["recall"]), ("msg", True))
        self.assertEqual(rows[0]["scheduled"], at(10, 0))
        self.assertEqual(rows[-1]["t_sent"], at(10, 20))
        self.assertEqual(FakeSession.sent[4][1:3], ("side", "compact"))

    def test_the_report_reads_the_runner_s_lines(self):
        try:
            import workday_report as WR
            WR.step_row
        except (ImportError, AttributeError):
            self.skipTest("the report is not in this tree")
        row = WR.step_row({"id": "b1-01", "to": "main", "kind": "msg", "recall": False, "scheduled": at(10, 0),
                           "t_sent": at(10, 0), "t_first": at(10, 0, 3), "t_done": at(10, 0, 30), "ok": True})
        self.assertEqual((row["to"], row["t_sent"]), ("main", at(10, 0)))

    def test_steps_past_the_end_are_skipped_never_sent(self):
        FakeSession.sent = []
        with tempfile.TemporaryDirectory() as wd:
            d, clock = self.day(wd, "20:00", at(19, 59))
            d.sched = dict(d.sched, end=at(20, 10))
            d.run_arm("A")
            with open(os.path.join(wd, "A", "records", "steps.jsonl")) as f:
                rows = [json.loads(x) for x in f]
        sent = [r["id"] for r in rows if "skipped" not in r]
        skipped = [r["id"] for r in rows if "skipped" in r]
        self.assertEqual(sent, ["b1-01", "s-01", "b1-02"])
        self.assertEqual(skipped, ["b1-04", "s-04", "s-05", "c-01", "r-1", "w-03"])
        self.assertEqual(len(FakeSession.sent), 3)


class MeterRecorderScan(unittest.TestCase):
    HEADER = "anthropic-ratelimit-unified-7d-utilization"

    def _write_reading(self, wd, arm, session, t_iso, utilization, reset="1797000000"):
        path = os.path.join(wd, arm, "records", f"{session}-recorder.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps({"t": t_iso, "ev": "response", "limit_headers": {
                self.HEADER: str(utilization),
                "anthropic-ratelimit-unified-7d-reset": reset,
            }}) + "\n")

    def _day(self, wd, private, arms=("A", "K", "KP"), reserve=75.0):
        sched = W.schedule(SMOKE, "10:00", now=at(9, 59))
        records = {}
        for a in arms:
            os.makedirs(os.path.join(wd, a, "records"), exist_ok=True)
            os.makedirs(os.path.join(wd, a, "agent"), exist_ok=True)
            open(os.path.join(wd, a, "agent", "settings.json"), "w").write("{}")
            records[a] = {"settings_sha256": WA.sha256_file(os.path.join(wd, a, "agent", "settings.json"))}
        meter = W.DayMeter("claude-subscription", reserve, private, fresh=None,
                           clock=lambda: at(10, 0), say=lambda *a: None)
        d = W.Day(SMOKE, sched, wd, {"main": "claude-opus-5-6", "side": "claude-sonnet-5-6"},
                  "claude-subscription", {"pi": "/tmp/pi"}, {"GT_KEY": "k"}, None, records,
                  day=D.Day(sched["t0"], now=lambda: at(10, 0)), session_class=FakeSession,
                  clock=lambda: at(10, 0), meter=meter, meter_header=self.HEADER, meter_arms=arms)
        return d, meter

    def test_watch_spend_and_spend_poll_trigger_reserve_stop_without_arm_c(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as private:
            d, meter = self._day(wd, private, arms=("A", "K", "KP"), reserve=75.0)
            slept = []
            aborted = []

            class Abortable:
                def abort(self):
                    aborted.append(True)

            d.enlist(Abortable())

            def fake_sleep(s):
                slept.append(s)
                if len(slept) == 1:
                    self._write_reading(wd, "A", "main", "2026-12-02T08:00:10.000Z", 0.60)
                elif len(slept) == 2:
                    self._write_reading(wd, "K", "main", "2026-12-02T08:00:20.000Z", 0.76)

            d.sleep = fake_sleep
            d.spend_poll()
            self.assertEqual(slept, [W.SPEND_EVERY_S, W.SPEND_EVERY_S])
            self.assertEqual(d.stop_reason, "the plan's meter reached the reserve")
            self.assertEqual(d.stop_public, "the day stopped at the plan's meter")
            self.assertEqual(aborted, [True])
            self.assertEqual(meter.stopped, "the plan's meter reached the reserve")
            rows = W.read_rows(meter.path)
            self.assertEqual([r["reading"] for r in rows if "reading" in r], [60.0, 76.0])

    def test_per_file_watermark_catches_earlier_timestamp_on_other_arm_and_skips_c(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as private:
            d, meter = self._day(wd, private, arms=("C", "A", "K"), reserve=75.0)
            self._write_reading(wd, "C", "main", "2026-12-02T08:00:05.000Z", 0.99)
            self._write_reading(wd, "K", "main", "2026-12-02T08:00:10.500Z", 0.60)
            self.assertIsNone(d.scan_recorder_meters())
            # Repeated scan and break meter_point must not duplicate K's reading.
            self.assertIsNone(d.scan_recorder_meters())
            d.meter_point("at the break coffee")
            self.assertEqual([r["reading"] for r in W.read_rows(meter.path)], [60.0])
            # Earlier timestamp flushed later by A must still be processed and stop the run.
            self._write_reading(wd, "A", "main", "2026-12-02T08:00:10.200Z", 0.75)
            why = d.scan_recorder_meters()
            self.assertEqual(why, "the plan's meter reached the reserve")
            self.assertEqual(d.stop_reason, "the plan's meter reached the reserve")
            self.assertEqual([r["reading"] for r in W.read_rows(meter.path) if "reading" in r], [60.0, 75.0])

    def test_day_run_starts_spend_poll_for_subscription_meter_without_ceiling(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as private:
            d, _ = self._day(wd, private, arms=("A", "K", "KP"), reserve=75.0)
            import threading
            spend_started = threading.Event()
            meter_started = threading.Event()
            seen_meter = []
            d.run_arm = lambda a: None
            d.spend_poll = spend_started.set
            d.meter_poll = lambda h, arms: (seen_meter.append((h, tuple(arms))), meter_started.set())
            d.stop_at_end = lambda: None
            # Omitting meter_header in run() must preserve the header configured on Day.__init__.
            d.run(["A", "K", "KP"])
            self.assertTrue(spend_started.wait(2.0))
            self.assertTrue(meter_started.wait(2.0))
            self.assertEqual(seen_meter, [(self.HEADER, ("A", "K", "KP"))])

    def test_day_run_joins_all_background_threads_cleanly_on_normal_exit(self):
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as private:
            d, _ = self._day(wd, private, arms=("A", "K", "KP"), reserve=75.0)
            import threading
            from unittest import mock
            d.sched = dict(d.sched, end=at(11, 0))
            d.run_arm = lambda a: None
            created = []
            real_thread = threading.Thread

            def track_thread(*a, **k):
                t = real_thread(*a, **k)
                created.append(t)
                return t

            with mock.patch.object(W.threading, "Thread", side_effect=track_thread):
                d.run(["A", "K", "KP"])
            self.assertTrue(d.done)
            self.assertIsNone(d.stop_reason)
            self.assertFalse(d.swept)
            self.assertEqual(len(created), 6)  # stop_at_end, spend_poll, meter_poll + 3 arms
            self.assertTrue(all(not t.is_alive() for t in created))


class DryRun(unittest.TestCase):
    def test_the_dry_run_prints_every_part_and_sends_nothing(self):
        args = argparse.Namespace(scenario="working-day-smoke-1.0", route="openai-api", model="gpt-6-luna",
                                  side_model=None, arms=None, start="10:00", go=False, dry_run=True,
                                  ceiling_usd=None, reserve=None, account_free=None, pin=None, port=18598,
                                  workdir=tempfile.gettempdir(), client_home=None)
        pins = [WA.Pin("@earendil-works/pi-coding-agent", "1.7.0", "npm", "sha512-x", ["A"])]
        plan = W.make_plan(args, SMOKE, now=at(9, 0), resolve=lambda *a, **k: pins,
                           snap=lambda route, models: snap([LUNA]))
        lines = []
        checks = W.dry_run(args, SMOKE, plan, out=lines.append)
        text = "\n".join(lines)
        for part in ("1. The schedule", "2. The arms", "3. The entries", "4. The price", "5. The guards",
                     "Nothing was sent to a model."):
            self.assertIn(part, text)
        self.assertEqual(len(checks), 14)
        self.assertIn(("lifetimes", True), [(n, ok) for n, ok, _ in checks])
        self.assertIn(("account's day", False), [(n, ok) for n, ok, _ in checks])     # no client home here


class Manifest(unittest.TestCase):
    """The runner's manifest.json, as the report reads it: valid by its schema once that schema is in the tree, with
    every arm as built and the arms that did not run, and no meter reading anywhere."""

    def test_the_manifest_of_a_run_and_no_meter(self):
        args = argparse.Namespace(route="openai-api")
        pins = [WA.Pin("@earendil-works/pi-coding-agent", "1.7.0", "npm", "sha512-x", ["A", "K"]),
                WA.Pin("pi-cache-keeper", "0.12.0", "npm", "sha512-y", ["K"])]
        sched = W.schedule(SMOKE, "10:00", now=at(9, 0))
        plan = {"arms": ["A", "K"], "not_run": [("C", "the runner has no driver for this arm")], "pins": pins, "run_id": "2026-12-02-openai-api-gpt-6-luna",
                "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"}}
        with tempfile.TemporaryDirectory() as wd:
            os.makedirs(os.path.join(wd, "K", "records"))
            os.makedirs(os.path.join(wd, "K", "agent"))
            open(os.path.join(wd, "K", "agent", "cache-keeper.jsonl"), "w").close()
            with open(os.path.join(wd, "K", "records", "settings-checks.jsonl"), "w") as f:
                f.write(json.dumps({"at": "2026-12-02T08:20:00.00Z", "where": "the end", "sha256": "b" * 64,
                                    "same": False}) + "\n")
            records = {a: {"settings": {"quietStartup": True}, "settings_sha256": "a" * 64, "pi": "1.7.0"}
                       for a in ("A", "K")}
            doc = W.manifest(SMOKE, plan, args, sched, records, wd, written_by="test")
        self.assertEqual([a["id"] for a in doc["arms"]], ["A", "K", "C"])
        k = doc["arms"][1]
        self.assertEqual(k["packages"], [{"name": "pi-cache-keeper", "version": "0.12.0"}])
        self.assertEqual(k["extension_log"], "cache-keeper.jsonl")
        self.assertEqual(len(k["settings_changed"]), 1)
        self.assertEqual(doc["arms"][2]["status"], "not_run")
        self.assertNotIn("meter", doc)
        try:
            import workday_schema as WS
            problems = WS.check_shape(doc, "workday-manifest-1")
        except (NotImplementedError, KeyError):
            problems = []
        self.assertEqual(problems, [])

    def test_the_private_records_are_outside_the_repository(self):
        self.assertFalse(W.private_dir("/g", "r").startswith(REPO))


class Events(unittest.TestCase):
    def test_compactions_and_failed_answers_whole_and_a_long_event_cut_to_what_the_report_reads(self):
        end = {"type": "compaction_end", "reason": "threshold", "aborted": False,
               "result": {"usage": {"input": 5}, "tokensBefore": 140000, "summary": "s" * 400000}}
        line = json.loads(WA.event_line(end, at(10, 0)))
        self.assertTrue(line["cut"])
        self.assertEqual((line["type"], line["reason"], line["result"]), ("compaction_end", "threshold",
                                                                          {"usage": {"input": 5}, "tokensBefore": 140000}))
        fail = {"type": "response", "id": "c3", "command": "compact", "success": False, "error": "Nothing to compact"}
        self.assertEqual(json.loads(WA.event_line(fail, at(10, 0))), dict(fail, at=round(at(10, 0), 3)))


class PiUnexpectedExit(unittest.TestCase):
    @staticmethod
    def _dummy_popen(code):
        def _spawn(_argv, **k):
            return subprocess.Popen(
                [sys.executable, "-c", code],
                stdin=k["stdin"], stdout=k["stdout"], stderr=k["stderr"],
            )
        return _spawn

    @staticmethod
    def _arm_dirs(root, arm="A"):
        d = os.path.join(root, arm)
        for sub in ("records", "sessions", "work", "agent"):
            os.makedirs(os.path.join(d, sub), exist_ok=True)
        return d

    def test_format_exit_status(self):
        self.assertEqual(WA.format_exit_status(-signal.SIGKILL), f"signal {int(signal.SIGKILL)} (SIGKILL)")
        self.assertEqual(WA.format_exit_status(-signal.SIGTERM), f"signal {int(signal.SIGTERM)} (SIGTERM)")
        self.assertEqual(WA.format_exit_status(-999), "signal 999")
        self.assertEqual(WA.format_exit_status(0), "exit 0")
        self.assertEqual(WA.format_exit_status(1), "exit 1")
        self.assertEqual(WA.format_exit_status(None), "unknown exit status")
        self.assertEqual(WA.format_exit_status(True), "unknown exit status")

    def test_unexpected_sigkill_while_idle_logs_and_alerts_immediately_without_restart(self):
        said, alerts = [], []
        said_ev, alert_ev = threading.Event(), threading.Event()

        def on_say(*a):
            said.append(" ".join(str(x) for x in a))
            said_ev.set()

        def on_exit(arm, name, detail):
            alerts.append((arm, name, detail))
            alert_ev.set()

        with tempfile.TemporaryDirectory() as wd:
            arm_dir = self._arm_dirs(wd, "A")
            sess = WA.PiSession(
                "A", "main", "openai/gpt-6-luna", {}, arm_dir, wd, "/tmp/pi", "medium",
                say=on_say, day=D.Day(at(10, 0), now=lambda: at(12, 0)),
                popen=self._dummy_popen("import sys; sys.stdin.read()"),
                on_unexpected_exit=on_exit,
            )
            try:
                os.kill(sess.p.pid, signal.SIGKILL)
                self.assertTrue(said_ev.wait(3.0), "expected immediate say() on SIGKILL")
                self.assertTrue(alert_ev.wait(3.0), "expected immediate on_unexpected_exit callback")
                sess._reader.join(3.0)
                self.assertFalse(sess._reader.is_alive())
                self.assertEqual(alerts, [("A", "main", f"signal {int(signal.SIGKILL)} (SIGKILL)")])
                self.assertEqual(len(said), 1)
                self.assertIn("[A/main]", said[0])
                self.assertIn("Pi exited unexpectedly", said[0])
                self.assertIn("SIGKILL", said[0])
                self.assertIn("while idle", said[0])
                self.assertIn("no restart", said[0])
                # No auto-restart: a later step fails on the dead process with a client-exited marker.
                with self.assertRaises(RuntimeError) as ctx:
                    sess.step("message", "Are you still there?")
                self.assertIn("client exited", str(ctx.exception))
                self.assertEqual(sess.last_error, f"client exited (signal {int(signal.SIGKILL)} (SIGKILL))")
                self.assertEqual(sess.failure, sess.last_error)
            finally:
                sess.close()

    def test_unexpected_nonzero_exit_while_idle_logs_and_alerts_immediately(self):
        said, alerts = [], []
        alert_ev = threading.Event()
        with tempfile.TemporaryDirectory() as wd:
            arm_dir = self._arm_dirs(wd, "K")
            sess = WA.PiSession(
                "K", "side", "openai/gpt-6-luna", {}, arm_dir, wd, "/tmp/pi", "medium",
                say=lambda *a: said.append(" ".join(str(x) for x in a)),
                day=D.Day(at(10, 0), now=lambda: at(12, 0)),
                popen=self._dummy_popen("import sys; sys.exit(1)"),
                on_unexpected_exit=lambda arm, name, detail: (alerts.append((arm, name, detail)), alert_ev.set()),
            )
            try:
                self.assertTrue(alert_ev.wait(3.0), "expected immediate alert on non-zero exit")
                sess._reader.join(3.0)
                self.assertEqual(alerts, [("K", "side", "exit 1")])
                self.assertEqual(len(said), 1)
                self.assertIn("[K/side]", said[0])
                self.assertIn("exit 1", said[0])
                self.assertIn("while idle", said[0])
            finally:
                sess.close()

    def test_normal_close_does_not_log_or_alert(self):
        said, alerts = [], []
        with tempfile.TemporaryDirectory() as wd:
            arm_dir = self._arm_dirs(wd, "A")
            sess = WA.PiSession(
                "A", "main", "openai/gpt-6-luna", {}, arm_dir, wd, "/tmp/pi", "medium",
                say=lambda *a: said.append(" ".join(str(x) for x in a)),
                day=D.Day(at(10, 0), now=lambda: at(12, 0)),
                popen=self._dummy_popen("import sys; sys.stdin.read()"),
                on_unexpected_exit=lambda *a: alerts.append(a),
            )
            sess.close()
            sess._reader.join(3.0)
            self.assertFalse(sess._reader.is_alive())
        self.assertEqual(alerts, [])
        self.assertEqual(said, [])

    def test_day_ended_and_abort_do_not_log_or_alert(self):
        class EndedDay:
            def ended(self):
                return True

        for label, day_obj in (
            ("past_day_end", D.Day(at(10, 0), now=lambda: at(20, 31))),
            ("ended_method", EndedDay()),
        ):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as wd:
                said, alerts = [], []
                arm_dir = self._arm_dirs(wd, "A")
                sess = WA.PiSession(
                    "A", "main", "openai/gpt-6-luna", {}, arm_dir, wd, "/tmp/pi", "medium",
                    say=lambda *a: said.append(" ".join(str(x) for x in a)),
                    day=day_obj,
                    popen=self._dummy_popen("import sys; sys.exit(1)"),
                    on_unexpected_exit=lambda *a: alerts.append(a),
                )
                try:
                    sess._reader.join(3.0)
                    self.assertFalse(sess._reader.is_alive())
                    self.assertEqual(alerts, [])
                    self.assertEqual(said, [])
                finally:
                    sess.close()

        with self.subTest(case="aborted"), tempfile.TemporaryDirectory() as wd:
            said, alerts = [], []
            arm_dir = self._arm_dirs(wd, "A")
            sess = WA.PiSession(
                "A", "main", "openai/gpt-6-luna", {}, arm_dir, wd, "/tmp/pi", "medium",
                say=lambda *a: said.append(" ".join(str(x) for x in a)),
                day=D.Day(at(10, 0), now=lambda: at(12, 0)),
                popen=self._dummy_popen("import sys; sys.stdin.read()"),
                on_unexpected_exit=lambda *a: alerts.append(a),
            )
            try:
                sess.abort()
                os.kill(sess.p.pid, signal.SIGKILL)
                sess._reader.join(3.0)
                self.assertFalse(sess._reader.is_alive())
                self.assertEqual(alerts, [])
                self.assertEqual(said, [])
            finally:
                sess.close()

    def test_day_integration_logs_to_day_log_and_suppresses_after_day_ended(self):
        alerts = []
        alert_ev = threading.Event()
        with tempfile.TemporaryDirectory() as wd:
            arm_dir = self._arm_dirs(wd, "A")
            settings_path = os.path.join(arm_dir, "agent", "settings.json")
            open(settings_path, "w").write("{}")
            records = {"A": {"settings_sha256": WA.sha256_file(settings_path)}}
            sched = W.schedule(SMOKE, "10:00", now=at(9, 59))
            clock = [at(10, 5)]
            spawn = self._dummy_popen("import sys; sys.stdin.read()")
            d = W.Day(
                SMOKE, sched, wd, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "openai-api",
                {"pi": "/tmp/pi"}, {"GT_KEY": "k"}, None, records,
                day=D.Day(sched["t0"], now=lambda: clock[0]),
                session_class=lambda *a, **k: WA.PiSession(*a, popen=spawn, **k),
                clock=lambda: clock[0],
                on_unexpected_exit=lambda arm, name, detail: (alerts.append((arm, name, detail)), alert_ev.set()),
            )
            sess_main = d.open_session("A", "main")
            try:
                os.kill(sess_main.p.pid, signal.SIGKILL)
                self.assertTrue(alert_ev.wait(3.0))
                sess_main._reader.join(3.0)
                self.assertEqual(alerts, [("A", "main", f"signal {int(signal.SIGKILL)} (SIGKILL)")])
                day_log = open(d.log).read()
                self.assertIn("[A/main] Pi exited unexpectedly (signal 9 (SIGKILL)) while idle", day_log)
            finally:
                sess_main.close()

            # Past the scenario's end (still before 20:30): Day.ended() suppresses unexpected-exit alerts.
            clock[0] = sched["end"] + 60
            self.assertTrue(d.ended())
            sess_side = d.open_session("A", "side")
            try:
                os.kill(sess_side.p.pid, signal.SIGKILL)
                sess_side._reader.join(3.0)
                self.assertEqual(len(alerts), 1)
                day_log = open(d.log).read()
                self.assertNotIn("[A/side] Pi exited unexpectedly", day_log)
            finally:
                sess_side.close()

    def test_alert_unexpected_exit_is_nonblocking_safe_and_darwin_only(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        class BlockingProc:
            def wait(self):
                started.set()
                release.wait(5.0)
                return 0

        def fake_popen(argv, **kw):
            calls.append((argv, kw))
            return BlockingProc()

        t = W.alert_unexpected_exit(
            "A", "main", "signal 9 (SIGKILL)",
            run_id="2026-12-23-codex-subscription-gpt-6-luna",
            popen=fake_popen,
        )
        self.assertIsNotNone(t)
        self.assertTrue(started.wait(3.0), "alert worker should start immediately")
        self.assertTrue(t.is_alive(), "caller returned while osascript is still open")
        release.set()
        t.join(3.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(calls), 1)
        argv, kw = calls[0]
        self.assertEqual(argv[0], "/usr/bin/osascript")
        script = "\n".join(argv)
        self.assertIn("display alert", script)
        self.assertIn("as critical", script)
        self.assertIn("giving up after 10800", script)
        self.assertIn("A/main", argv[-2])
        self.assertIn("2026-12-23-codex-subscription-gpt-6-luna", argv[-1])
        self.assertIn("signal 9 (SIGKILL)", argv[-1])
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["stdout"], subprocess.DEVNULL)
        self.assertEqual(kw["stderr"], subprocess.DEVNULL)

        # Missing/failing osascript must never raise.
        t_err = W.alert_unexpected_exit(
            "A", "main", "exit 1",
            popen=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("no osascript")),
        )
        t_err.join(3.0)
        self.assertFalse(t_err.is_alive())

        # Non-darwin must not spawn osascript.
        with mock.patch.object(W.sys, "platform", "linux"), \
                mock.patch.object(W.subprocess, "Popen") as m_popen:
            self.assertIsNone(W.alert_unexpected_exit("A", "main", "signal 9 (SIGKILL)"))
            m_popen.assert_not_called()

    def test_run_day_wires_mac_alert_only_on_darwin(self):
        class StopBeforeRun(Exception):
            pass

        for plat, expect_cb in (("darwin", True), ("linux", False)):
            with self.subTest(platform=plat), tempfile.TemporaryDirectory() as g, \
                    tempfile.TemporaryDirectory() as parent:
                sched = W.schedule(SMOKE, "10:00", now=at(9, 0))
                run_id = f"{sched['date']}-openai-api-gpt-6-luna"
                wd = os.path.join(parent, run_id)
                plan = {
                    "now": at(9, 0), "arms": ["A"], "not_run": [], "schedule": sched,
                    "models": {"main": "gpt-6-luna", "side": "gpt-6-luna"},
                    "pins": [WA.Pin("@earendil-works/pi-coding-agent", "1.7.0", "npm", "sha512-x", ["A"])],
                    "prices": snap([LUNA]), "prices_error": None,
                    "estimate": {"expected": 0.1, "ceiling": 0.2, "refused": None},
                    "run_id": run_id, "results": os.path.join(parent, "results", run_id),
                    "workdir": wd, "port": None, "client_home": g, "pilot": False,
                }
                args = argparse.Namespace(
                    scenario="working-day-smoke-1.0", route="openai-api", model="gpt-6-luna",
                    side_model=None, arms="A", start="10:00", go=True, dry_run=False,
                    pilot=False, ceiling_usd=5.0, reserve=None, account_free=None,
                    pin=None, port=None, workdir=parent, client_home=g, site_data=None,
                )
                seen = {}

                def fake_day(*a, **k):
                    seen.update(k)
                    raise StopBeforeRun()

                with mock.patch.object(W.sys, "platform", plat), \
                        mock.patch.object(W, "make_plan", return_value=plan), \
                        mock.patch.object(W, "guards", return_value=[("ok", True, "ok")]), \
                        mock.patch.object(W, "print_plan"), \
                        mock.patch.object(W.P, "keep_awake"), \
                        mock.patch.object(WA, "install_tools", return_value={"pi": "/tmp/pi"}), \
                        mock.patch.object(WA, "install_recorder"), \
                        mock.patch.object(WA, "prepare_source", return_value="/tmp/src"), \
                        mock.patch.object(WA, "build_arm", return_value={"arm": "A", "settings": {},
                                                                         "settings_sha256": "0" * 64, "pi": "1.7.0"}), \
                        mock.patch.object(W.P, "credential_env", return_value={"GT_KEY": "k"}), \
                        mock.patch.object(W, "guard_day_rule", return_value=("day rule", True, "ok")), \
                        mock.patch.object(W, "scan_or_hold", return_value=(True, None)), \
                        mock.patch.object(W, "Day", side_effect=fake_day):
                    with self.assertRaises(StopBeforeRun):
                        W.run_day(args)
                for alert in ("on_unexpected_exit", "on_keep_warm_refused"):
                    self.assertEqual(callable(seen.get(alert)), expect_cb, alert)

    def test_step_sent_to_killed_pi_session_records_client_exited_and_validates(self):
        # Category classification and no HTTP status attachment for local client exits.
        for raw in (
            "client exited (signal 9 (SIGKILL))",
            "client exited (exit 1)",
            "client exited (exit 500)",
            "pi exited",
            "ERROR [Errno 32] Broken pipe",
        ):
            self.assertEqual(WS.public_failure(raw), "client_exited", raw)
            self.assertRegex(WS.public_failure(raw), WS.FAILURE_RE)
        self.assertEqual(WS.public_failure("client exited (signal 9 (SIGKILL))", status=502), "client_exited")
        # Upstream HTTP 502 with broken pipe still classifies as provider_error with its HTTP status.
        self.assertEqual(WS.public_failure("502 Bad Gateway: write tcp: broken pipe"), "provider_error (HTTP 502)")

        # End-to-end Day.send() on a SIGKILLed PiSession records error == "client_exited" (never provider_error)
        # both after an idle kill and on a mid-step kill, and passes workday_schema validation.
        with tempfile.TemporaryDirectory() as wd, tempfile.TemporaryDirectory() as priv:
            arm_dir = self._arm_dirs(wd, "A")
            settings_path = os.path.join(arm_dir, "agent", "settings.json")
            open(settings_path, "w").write("{}")
            records = {"A": {"settings_sha256": WA.sha256_file(settings_path)}}
            sched = W.schedule(SMOKE, "10:00", now=at(9, 59))
            clock = [at(10, 5)]
            spawn = self._dummy_popen("import sys; sys.stdin.read()")
            d = W.Day(
                SMOKE, sched, wd, {"main": "gpt-6-luna", "side": "gpt-6-luna"}, "openai-api",
                {"pi": "/tmp/pi"}, {"GT_KEY": "k"}, None, records,
                day=D.Day(sched["t0"], now=lambda: clock[0]),
                session_class=lambda *a, **k: WA.PiSession(*a, popen=spawn, **k),
                clock=lambda: clock[0],
                private=priv,
            )
            steps_path = os.path.join(arm_dir, "records", "steps.jsonl")

            # 1) Killed while idle before step is sent.
            sess_idle = d.open_session("A", "main")
            try:
                os.kill(sess_idle.p.pid, signal.SIGKILL)
                sess_idle._reader.join(3.0)
                ok = d.send("A", sess_idle, SMOKE["steps"][0], steps_path)
                self.assertFalse(ok)
            finally:
                sess_idle.close()

            # 2) Killed mid-step while waiting for a response.
            sess_mid = d.open_session("A", "side")
            try:
                def kill_soon():
                    for _ in range(300):
                        if sess_mid._busy:
                            break
                        threading.Event().wait(0.01)
                    os.kill(sess_mid.p.pid, signal.SIGKILL)

                killer = threading.Thread(target=kill_soon, daemon=True)
                killer.start()
                ok_mid = d.send("A", sess_mid, SMOKE["steps"][1], steps_path)
                killer.join(3.0)
                sess_mid._reader.join(3.0)
                self.assertFalse(ok_mid)
            finally:
                sess_mid.close()

            step_rows = [json.loads(line) for line in open(steps_path) if line.strip()]
            self.assertEqual(len(step_rows), 2)
            for row in step_rows:
                self.assertFalse(row["ok"])
                self.assertEqual(row["error"], "client_exited")
                self.assertEqual(row["answer"], "")
                self.assertRegex(row["error"], WS.FAILURE_RE)
                self.assertEqual(WS.public_refusal(row["error"]), "client_exited")

            fail_rows = [json.loads(line) for line in open(os.path.join(priv, "failures.jsonl")) if line.strip()]
            self.assertEqual(len(fail_rows), 2)
            for frow in fail_rows:
                self.assertEqual(frow["category"], "client_exited")
                self.assertIn("client exited", frow["words"])
                self.assertIn("SIGKILL", frow["words"])

        # Schema validation across all failure/reason definitions in workday-run & workday-manifest schemas.
        WS._loaded.clear()
        for ptr in ("#/$defs/failure", "#/$defs/arm_reason", "#/$defs/step_reason"):
            self.assertEqual(WS.check_shape("client_exited", "workday-run-1", ptr), [], ptr)
        self.assertEqual(
            WS.check_shape(
                {"what": "A", "reason": "client_exited", "evidence": "client_exited"},
                "workday-run-1", "#/properties/not_run/items",
            ),
            [],
        )
        self.assertEqual(
            WS.check_shape("client_exited", "workday-manifest-1", "#/properties/arms/items/properties/reason"),
            [],
        )


if __name__ == "__main__":
    unittest.main()
