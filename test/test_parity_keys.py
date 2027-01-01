"""Cache parity on a key route (P9, for the OpenAI key): the scratch gateway holds the route's key as one group
of Provimux's `api-keys`, `gw` and `session` are no longer refused there, and a lifetime asked with
`prompt_cache_options.ttl` (`12h`) goes to Pi's arms as GT_CACHE_TTL (the recorder adds the field).

No network, no model, no provider.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "harness"))
import parity as W  # noqa: E402


class TestKeyGateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-keys-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_key_is_one_codex_group_on_the_api(self):
        g = W.Gateway(self.tmp, 18555, settings="requests:\n  payload: {}\n",
                      upstream_key=W.KEY_UPSTREAM["openai-api"] + ("sk-test-123",))
        g.key = "client"
        text = g.config_text()
        self.assertIn('api-keys:\n  codex:\n    - name: "parity-codex"\n      base-url: "https://api.openai.com/v1"\n'
                      '      keys:\n        - api-key: "sk-test-123"\n', text)
        self.assertTrue(text.endswith("requests:\n  payload: {}\n"))   # the copied settings stay last
        self.assertEqual(text.count("api-keys:"), 2)                    # access.api-keys and the provider root

    def test_a_login_gateway_has_no_key_group(self):
        g = W.Gateway(self.tmp, 18555)
        g.key = "client"
        self.assertNotIn("\napi-keys:", g.config_text())

    def test_the_config_and_its_key_are_removed_by_gateway_down(self):
        g = W.Gateway(self.tmp, 18555, upstream_key=W.KEY_UPSTREAM["openai-api"] + ("sk-test-123",))
        g.key = "client"
        os.makedirs(os.path.join(self.tmp, "pmx"), mode=0o700)
        W._private_write(os.path.join(self.tmp, "pmx", "config.yaml"), g.config_text())
        W.gateway_down(self.tmp)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "pmx", "config.yaml")))

    def test_the_anthropic_key_is_one_claude_group_on_the_api(self):
        g = W.Gateway(self.tmp, 18555, settings="requests:\n  payload: {}\n",
                      upstream_key=W.KEY_UPSTREAM["anthropic-api"] + ("sk-test-ant-123",))
        g.key = "client"
        text = g.config_text()
        self.assertIn('api-keys:\n  claude:\n    - name: "parity-claude"\n      base-url: "https://api.anthropic.com"\n'
                      '      keys:\n        - api-key: "sk-test-ant-123"\n', text)
        self.assertNotIn("https://api.anthropic.com/v1", text)
        self.assertTrue(text.endswith("requests:\n  payload: {}\n"))
        self.assertEqual(text.count("api-keys:"), 2)                    # access.api-keys and the provider root

    def test_the_openai_and_anthropic_key_arms_are_built_and_openrouter_still_waits(self):
        for route in ("openai-api", "anthropic-api"):
            for arm in ("pi", "gw", "session"):
                self.assertIsNone(W.not_built(route, arm), (route, arm))
        self.assertIsNone(W.not_built("anthropic-api", "session-keepwarm"))
        self.assertIn("P9", W.not_built("openrouter", "gw"))
        self.assertIn("P9", W.not_built("openrouter", "session"))

    def test_the_12h_pair_of_the_plan(self):
        plan = W.load_plan()
        pair = W.pair_plan(plan, "openai-api", "gpt-6.2-sol", "12h")
        self.assertEqual(pair["lifetime"], "12h")
        self.assertEqual(pair["arms"], ["pi", "gw"])
        self.assertIn(43200, pair["documented_s"])
        self.assertEqual(pair["ages_s"], [42300, 43200, 43500])          # 11h45, 12h, 12h05

    def test_gpt_6_3_astra_on_openai_api(self):
        plan = W.load_plan()
        short = W.pair_plan(plan, "openai-api", "gpt-6.3-astra", arms=["pi", "gw"])
        self.assertIsNone(short["lifetime"])
        self.assertEqual(short["effort"], "low")
        self.assertEqual(short["arms"], ["pi", "gw"])
        self.assertEqual(short["reference"], "pi")
        self.assertEqual(short["ages_s"], [300, 1800, 1950])
        self.assertEqual(short["documented_s"], [1800])
        long_ = W.pair_plan(plan, "openai-api", "gpt-6.3-astra", "12h", arms=["pi", "gw"])
        self.assertEqual(long_["lifetime"], "12h")
        self.assertEqual(long_["effort"], "low")
        self.assertEqual(long_["arms"], ["pi", "gw"])
        self.assertEqual(long_["reference"], "pi")
        self.assertEqual(long_["ages_s"], [42300, 43200, 43500])
        self.assertEqual(long_["documented_s"], [43200])

    def test_11_rounds_fit_from_0800_and_12_do_not(self):
        t0 = W.local(1796162400).replace(year=2026, month=12, day=1, hour=8, minute=0, second=0,
                                          microsecond=0).timestamp()
        for m in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra", "gpt-6.1-terra"):
            pair = W.pair_plan(W.load_plan(), "openai-api", m, "12h")
            self.assertEqual(W.rounds_that_fit(pair["ages_s"], t0, W.day_end(t0)), 11)
            self.assertEqual(W.local(t0 + W.planned_span_s(pair["ages_s"], 11)).strftime("%H:%M:%S"), "20:29:30")
            self.assertIsNone(W.daytime_refusal(t0, t0 + W.planned_span_s(pair["ages_s"], 11)))
            self.assertIn("20:31", W.daytime_refusal(t0, t0 + W.planned_span_s(pair["ages_s"], 12)))


class TestRouteSettings(unittest.TestCase):
    def test_the_openai_key_runs_provimux_as_shipped(self):
        # Provimux v8.1.8-pmx.2 cloaks no API key; the plan adds no setting of its own any more
        self.assertIsNone(W.pair_plan(W.load_plan(), "openai-api", "gpt-6.2-sol")["gateway_add"])

    def test_a_route_setting_is_rendered_as_yaml(self):
        text, names = W.gateway_add_yaml({"upstream": {"codex": {"disable-codex-cloaking": True}}, "note": "x"},
                                         ["routing.session-affinity", "requests.payload"])
        self.assertEqual(text, "upstream:\n  codex:\n    disable-codex-cloaking: true\n")
        self.assertEqual(names, ["upstream.codex.disable-codex-cloaking"])

    def test_a_copied_section_of_the_same_root_is_refused(self):
        with self.assertRaises(SystemExit):
            W.gateway_add_yaml({"upstream": {"codex": {"disable-codex-cloaking": True}}}, ["upstream.claude"])

    def test_the_login_routes_add_nothing(self):
        self.assertIsNone(W.pair_plan(W.load_plan(), "codex-subscription", "gpt-6.2-sol")["gateway_add"])


class TestPlannedEnd(unittest.TestCase):
    """A window is planned to end at its last check (plus its rounds), not at the oldest age x 1.1, which
    made --go refuse every 12-hour plan of the day."""
    AGES_12H = [42300, 43200, 44100]

    def at(self, hh, mm):
        return W.local(1764633600).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()   # 2025-12-02

    def test_the_span_is_the_last_check(self):
        self.assertEqual(W.planned_span_s([300, 1800, 1950], 12),
                         W.SETUP_S + 11 * W.ROUND_GAP_S + W.ROUND_SPREAD_S + 1950 + W.END_SLACK_S)
        import inspect
        for fn in (W.go, W.dry_run, W.Window.run_rounds):
            self.assertNotIn("* 1.1", inspect.getsource(fn), fn.__name__)

    def test_the_measured_windows_end_inside_their_plan(self):
        # 2026-11-30: the last check was 3,379 to 3,405 s after the start of 12 rounds at 5, 30 and 32.5 min
        self.assertGreaterEqual(W.planned_span_s([300, 1800, 1950], 12), 3405)

    def test_a_12h_window_from_0800_is_accepted_with_the_rounds_that_fit(self):
        t0 = self.at(8, 0)
        end_by = W.day_end(t0)
        n = W.rounds_that_fit(self.AGES_12H, t0, end_by)
        self.assertEqual(n, 6)
        self.assertIsNone(W.daytime_refusal(t0, t0 + W.planned_span_s(self.AGES_12H, n)))
        self.assertLessEqual(t0 + W.planned_span_s(self.AGES_12H, n), end_by)
        self.assertGreater(t0 + W.planned_span_s(self.AGES_12H, n + 1), end_by)
        self.assertIsNotNone(W.daytime_refusal(t0, t0 + W.planned_span_s(self.AGES_12H, 12)))

    def test_the_old_plan_refused_it(self):
        t0 = self.at(8, 0)
        old = t0 + 300 + 6 * W.ROUND_GAP_S + max(self.AGES_12H) * 1.1 + 600
        self.assertIsNotNone(W.daytime_refusal(t0, old))

    def test_no_round_fits_a_late_start(self):
        self.assertEqual(W.rounds_that_fit(self.AGES_12H, self.at(8, 30), W.day_end(self.at(8, 30))), 0)


class TestNothingInFlightAfterTheDay(unittest.TestCase):
    """Each request's timeout is the time left before 20:30, and nothing is sent with less than 5 s left."""

    def test_the_timeout_is_capped(self):
        d = W.Driver()
        self.assertEqual(d.timeout_s(), W.REQUEST_TIMEOUT_S)
        d.time_left = 60.0
        self.assertEqual(d.timeout_s(), 60.0)
        d.time_left = -3
        self.assertEqual(d.timeout_s(), 0.0)

    def window(self, t, delay):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from test_parity import VirtualClock
        start = W.local(1796162400).replace(year=2026, month=12, day=1, hour=8, minute=0, second=0,
                                             microsecond=0).timestamp()
        c = VirtualClock(start)
        end = W.day_end(start)
        pair = W.pair_plan(W.load_plan(), "openai-api", "gpt-6.2-sol", "12h")

        class D(W.Driver):
            def __init__(self, arm):
                self.arm = self.client = arm
                self.seen = []

            def res(self, n, read=0, span=1.0, timeout=None):
                # a client that honours its per-call timeout: a slow answer is cut at timeout_s() and fails
                lim = self.timeout_s(time_left=timeout)
                cut = span > lim
                c.sleep(min(span, lim))
                if cut:
                    return {"ok": False, "calls": 1, "usage": None, "model_ok": False, "transport_ok": True,
                            "account": None, "error_kind": "timeout"}
                return {"ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
                        "account": "gw:x" if self.arm == "gw" else "login", "usage": {"input": n, "cache_read": read}}

            def baseline(self, sid, timeout=None):
                return self.res(1000, span=59, timeout=timeout)

            def prime(self, sid, words, timeout=None):
                return self.res(1000 + round(2.3 * words), timeout=timeout)

            def check(self, sid, pr, timeout=None):
                assert self.time_left is None, "Window.call must not mutate shared Driver.time_left"
                self.seen.append((sid, timeout))
                slow = delay if sid.endswith("43500s-r10") and self.arm == "gw" else 1
                return self.res(pr["usage"]["input"], pr["usage"]["input"], slow, timeout=timeout)
        rows = []
        drivers = {a: D(a) for a in pair["arms"]}
        w = W.Window(pair, drivers, rows.append, clock=c, rounds=11, end_by=end, say=lambda *a: None,
                     guards=[lambda: "day ended" if c.time() >= end else None])
        w.run()
        return c, end, drivers, rows

    def test_a_slow_last_answer_ends_by_2030(self):
        c, end, drivers, rows = self.window(None, 121)
        self.assertLessEqual(c.time(), end)                        # it returned at 20:30:02 before
        last = [s for s in rows if s["kind"] == "sample" and s["sample"].endswith("gw-real-43500s-r10")]
        self.assertEqual(len(last), 1)
        self.assertNotEqual(last[0]["outcome"], "counted")
        sid, left = drivers["gw"].seen[-1]
        self.assertLess(left, 121)                                 # the driver was told the time left

    def test_a_normal_day_counts_every_sample(self):
        c, end, drivers, rows = self.window(None, 1)
        out = [s["outcome"] for s in rows if s["kind"] == "sample"]
        self.assertEqual(len(out), 66)                             # 11 rounds x 3 ages x 2 arms
        self.assertEqual(set(out), {"counted"})
        self.assertLessEqual(c.time(), end)

    def test_nothing_is_sent_in_the_last_seconds(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from test_parity import VirtualClock
        start = W.local(1796162400).replace(year=2026, month=12, day=1, hour=20, minute=29, second=57,
                                             microsecond=0).timestamp()
        c = VirtualClock(start)
        pair = W.pair_plan(W.load_plan(), "openai-api", "gpt-6.2-sol", "12h")
        d = W.Driver()
        d.arm = d.client = "pi"
        w = W.Window(pair, {"pi": d, "gw": d}, lambda r: None, clock=c, end_by=W.day_end(start),
                     say=lambda *a: None)
        with self.assertRaises(W.Stop):
            w.call("pi", "check", "gt-x-pi-real-43500s-r10", lambda: self.fail("sent with 3 s left"))


class TestOpenAIUsage(unittest.TestCase):
    def test_a_key_reports_its_writes_by_lifetime(self):
        u = {"input_tokens": 1245, "output_tokens": 5, "input_tokens_details": {
            "cached_tokens": 0, "cache_write_tokens": 1242,
            "cache_write_tokens_details": {"ttl_30m_tokens": 0, "ttl_12h_tokens": 1242}}}
        self.assertEqual(W.norm_usage(u), {"input": 1245, "cache_read": 0, "cache_write": 1242, "cache_write_30m": 0,
                                           "cache_write_12h": 1242, "output": 5})

    def test_the_upstream_row_carries_the_writes(self):
        # parity_upstream.usage_of wrote 0 for every Responses answer (Sol's 12h smoke: 1,161 written)
        import parity_upstream as U
        ev = {"type": "response.completed", "response": {"usage": {
            "input_tokens": 1164, "output_tokens": 5, "input_tokens_details": {
                "cached_tokens": 0, "cache_write_tokens": 1161,
                "cache_write_tokens_details": {"ttl_30m_tokens": 0, "ttl_12h_tokens": 1161}}}}}
        body = "event: response.completed\ndata: " + __import__("json").dumps(ev) + "\n\n"
        u = U.usage_of("responses", {"response_body": body})
        self.assertEqual(u["cache_write"], 1161)
        self.assertEqual(u["cache_write_12h"], 1161)
        self.assertEqual(u["cache_write_30m"], 0)
        self.assertEqual(u["output"], 5)
        plan = {"type": "response.completed", "response": {"usage": {"input_tokens": 100,
                                                                    "input_tokens_details": {"cached_tokens": 64}}}}
        u = U.usage_of("responses", {"response_body": "data: " + __import__("json").dumps(plan) + "\n\n"})
        self.assertEqual((u["cache_read"], u["cache_write"]), (64, 0))
        self.assertNotIn("cache_write_12h", u)

    def test_the_plan_reports_none(self):
        u = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 64}}
        self.assertEqual(W.norm_usage(u), {"input": 100, "cache_read": 64, "cache_write": 0})


class TestGtKeyBoundary(unittest.TestCase):
    """The run's credential is in no child's environment: Pi straight to the provider has it in its agent folder's
    auth.json, mode 600, until its driver closes."""

    def _allow_mac(self):
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import mac_rule
        mac_rule.allow_in(self)

    SECRET = "made-up-route-secret"

    def turn(self, driver, **result):
        """The environment and the auth.json Pi would have for one turn of `driver`, and the turn's result."""
        import json
        from types import SimpleNamespace
        from unittest import mock
        seen = {}

        def pi(argv, env=None, **kw):
            path = os.path.join(env["PI_CODING_AGENT_DIR"], "auth.json")
            if os.path.exists(path):
                with open(path) as f:
                    seen.update(auth=json.load(f), mode=os.stat(path).st_mode & 0o777)
            seen["env"] = env
            return SimpleNamespace(**{"returncode": 0, "stderr": "", **result})
        with mock.patch.object(W.subprocess, "run", side_effect=pi):
            return seen, driver._run("s1", "baseline", "hi")

    def test_pi_direct_has_the_credential_in_its_private_auth_json_only(self):
        from unittest import mock
        import handoff as H
        login = H.Login("codex-subscription", "codex", self.SECRET, expires=1798135140, account="made-up-account")
        key = {"type": "api_key", "key": self.SECRET}
        plan = {"type": "oauth", "access": self.SECRET, "refresh": "", "expires": 1798135140000,
                "accountId": "made-up-account"}
        self._allow_mac()
        for route, stored in (("openai-api", {"openai": key}), ("anthropic-api", {"anthropic": key}),
                              ("openrouter", {"openrouter": key}), ("claude-subscription", {"anthropic": key}),
                              ("codex-subscription", {"openai-codex": plan})):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as s, \
                    mock.patch.dict(os.environ, {"GT_KEY": "ambient-secret"}):
                driver = W.PiDriver("pi", route, "m", "low", s, {"GT_KEY": self.SECRET}, login=login,
                                    env_extra={"GT_KEY": "extra-secret"})
                seen, out = self.turn(driver, returncode=1, stderr=f"refused: {self.SECRET}")
                self.assertEqual((seen["auth"], seen["mode"]), (stored, 0o600))
                self.assertNotIn("GT_KEY", seen["env"])
                self.assertFalse([v for v in seen["env"].values() if "secret" in v])
                self.assertFalse(os.path.exists(os.path.join(s, "agent-pi", "models.json")))
                self.assertIn("refused", out["stderr_excerpt"])
                self.assertNotIn(self.SECRET, out["stderr_excerpt"])
                driver.close()
                self.assertEqual(os.listdir(os.path.join(s, "agent-pi")), ["settings.json"])
                driver.close()                                                  # again: no error

    def test_the_gateway_arm_holds_no_credential_of_the_route(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as s:
            self._allow_mac()
            gw = SimpleNamespace(base_url="http://127.0.0.1:18555", key="gt-client")
            driver = W.PiDriver("gw", "openai-api", "gpt-6.2-sol", "low", s, {"GT_KEY": self.SECRET}, gateway=gw,
                                extension="/nowhere/ext", env_extra={"GT_KEY": "extra-secret"})
            seen, _ = self.turn(driver)
            self.assertNotIn("auth", seen)
            self.assertNotIn("GT_KEY", seen["env"])
            self.assertEqual(seen["env"]["PROVIMUX_API_KEY"], "gt-client")

    def test_gateway_down_after_a_crash_deletes_pi_direct_s_credential(self):
        with tempfile.TemporaryDirectory() as s:
            W.PiDriver("pi", "openai-api", "m", "low", s, {"GT_KEY": self.SECRET})
            W.gateway_down(s)
            self.assertEqual(os.listdir(os.path.join(s, "agent-pi")), ["settings.json"])

    def test_gateway_and_helper_envs_drop_ambient_gt_key(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as s, mock.patch.dict(os.environ, {"GT_KEY": "ambient-secret"}):
            self._allow_mac()
            captured = {}

            class FakeProc:
                pid = 99999

                def poll(self):
                    return None

            def fake_popen(argv, env=None, **kw):
                captured["gw_env"] = env
                return FakeProc()

            gw = W.Gateway(s, 18555, upstream_key=W.KEY_UPSTREAM["openai-api"] + ("route-secret",),
                           popen=fake_popen, ready=lambda: True)
            gw.up()
            self.assertNotIn("GT_KEY", captured["gw_env"])
            self.assertNotIn("route-secret", captured["gw_env"].values())
            scrubbed = W._env_without_gt_key("CONSENSFLOW_", "CF_")
            self.assertNotIn("GT_KEY", scrubbed)

    def test_limits_mode_and_workday_scrub_gt_key(self):
        from types import SimpleNamespace
        from unittest import mock
        import handoff
        import workday as WD
        import workday_arms as WA
        with tempfile.TemporaryDirectory() as g, mock.patch.dict(os.environ, {
            "GROUNDTRUTH_CLIENT_HOME": g,
            "GT_KEY": "ambient-secret",
        }):
            self._allow_mac()
            seen = {}

            def invoke(cmd, env):
                seen["limits_env"] = env
                return SimpleNamespace(returncode=0)

            gateway = SimpleNamespace(base_url="http://127.0.0.1:18555", key="gt-scratch", up=lambda: None,
                                      down=lambda: "down")
            with mock.patch.object(W, "daytime_refusal", return_value=None), \
                    mock.patch.object(W, "NightLock"), mock.patch.object(W, "launcher_identity"), \
                    mock.patch.object(W, "record_window_lock"), \
                    mock.patch.object(W, "provimux_version", return_value={"version": "fixture"}), \
                    mock.patch.object(W, "Gateway", return_value=gateway), \
                    mock.patch.object(handoff, "refresh"), mock.patch.object(handoff, "read_login"), \
                    mock.patch.object(handoff, "check_fresh"):
                rc = W.limits_mode(["--route", "devin", "--model", "m", "--format", "chat", "--lo", "1", "--hi", "2",
                                    "--port", "18555", "--out", os.path.join(g, "out"), "--tvs-lock",
                                    os.path.join(g, "absent"), "--go"], run=invoke, say=lambda *a: None)
            self.assertEqual(rc, 0)
            self.assertNotIn("GT_KEY", seen["limits_env"])
            self.assertNotIn("GT_KEY", os.environ)

        with mock.patch.dict(os.environ, {"GT_KEY": "ambient-secret"}):
            gw_obj = SimpleNamespace(base_url="http://127.0.0.1:18555", key="gt-client")
            for through in ("direct", "provimux"):
                env = WA.arm_env("/tmp/run/X", {"client": "pi", "through": through}, "/tmp/bin", gw_obj)
                self.assertNotIn("GT_KEY", env)
            self.assertNotIn("GT_KEY", WA.own_env("/tmp/run/C", "openai-api", "/tmp/bin"))
            with tempfile.TemporaryDirectory() as g:
                scan_env = {}

                def fake_runner(argv, env=None, **kw):
                    scan_env.update(env or {})
                    return SimpleNamespace(returncode=0, stdout="", stderr="")

                ok, _ = WD.scan("/tmp/x", g, "openai-api", runner=fake_runner)
                self.assertTrue(ok)
                self.assertNotIn("GT_KEY", scan_env)


if __name__ == "__main__":
    unittest.main()
