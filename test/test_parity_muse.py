"""The Muse subscription in cache parity (plan/parity.json `meta-subscription`, harness/handoff.py): the measuring
setup's own Muse login file (the owner's step, plan/muse-login.md) handed to Muse Code and to the scratch gateway.
No network, no model, no real login: a made-up login file in a made-up <client-home>.
"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import handoff as H  # noqa: E402
import parity as W  # noqa: E402
import mac_rule  # noqa: E402

# built at run time, so that no key-shaped text is written out in the repository
PLANTED_KEY = "LLM_" + "0000000000000000_" + "PLANTED-MUSE-KEY-0123456789abcdef"
PLANTED_DCA = "dca:" + "PLANTED-DEVICE-TOKEN-0123456789abcdef"


def make_login(g, **over):
    folder = os.path.join(g, "muse-code", "meta-login")
    os.makedirs(folder, mode=0o700)
    os.chmod(os.path.join(g, "muse-code"), 0o700)
    rec = {"type": "meta", "auth_kind": "oauth", "access_token": PLANTED_KEY, "api_key": PLANTED_KEY,
           "dca_token": PLANTED_DCA, "base_url": "https://api.meta.ai/v1", "email": "owner" + chr(64) + "example.invalid",
           "is_subs_active": True}
    rec.update(over)
    path = os.path.join(folder, "meta-owner_example.invalid-0123456789abcdef.json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f)
    return path


class MuseLogin(unittest.TestCase):
    def setUp(self):
        self.g = tempfile.mkdtemp()
        os.chmod(self.g, 0o700)

    def test_reads_the_minted_key_and_hides_it(self):
        make_login(self.g)
        login = H.read_login("meta-subscription", self.g)
        self.assertEqual(login.client, "muse")
        self.assertEqual(login.access, PLANTED_KEY)
        self.assertIsNone(login.expires)
        self.assertNotIn(PLANTED_KEY, repr(login))
        self.assertEqual(H.own_env(login), {"META_API_KEY": PLANTED_KEY})

    def test_refuses_what_is_not_one_private_subscription_key(self):
        cases = [({"is_subs_active": False}, "is_subs_active"), ({"is_subs_active": None}, "is_subs_active"),
                 ({"api_key": ""}, "no minted"), ({"api_key": PLANTED_DCA}, "no minted")]
        for over, why in cases:
            with self.subTest(over=over):
                g = tempfile.mkdtemp()
                os.chmod(g, 0o700)
                make_login(g, **over)
                with self.assertRaises(SystemExit) as e:
                    H.read_login("meta-subscription", g)
                self.assertIn(why, str(e.exception))
                self.assertNotIn(PLANTED_KEY, str(e.exception))

    def test_refuses_no_file_two_files_and_a_readable_file(self):
        with self.assertRaises(SystemExit):
            H.read_login("meta-subscription", self.g)       # no folder: the owner's step first
        path = make_login(self.g)
        os.chmod(path, 0o644)
        with self.assertRaises(SystemExit) as e:
            H.read_login("meta-subscription", self.g)
        self.assertIn("readable by others", str(e.exception))
        os.chmod(path, 0o600)
        other = path.replace("0123456789abcdef", "fedcba9876543210")
        fd = os.open(other, os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        with self.assertRaises(SystemExit) as e:
            H.read_login("meta-subscription", self.g)
        self.assertIn("2 Meta login files", str(e.exception))

    def test_the_gateway_gets_no_device_token(self):
        make_login(self.g)
        login = H.read_login("meta-subscription", self.g)
        folder = tempfile.mkdtemp()
        path = H.gateway_credential(login, folder)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with open(path) as f:
            rec = json.load(f)
        self.assertEqual(rec["type"], "meta")
        self.assertEqual(rec["api_key"], PLANTED_KEY)
        self.assertNotIn("dca_token", rec)
        self.assertNotIn(PLANTED_DCA, json.dumps(rec))

    def test_the_secret_scan_knows_the_login(self):
        import scan_secrets as S
        make_login(self.g)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": self.g}):
            found = S.collect_own()
        self.assertIn(PLANTED_KEY, found)
        self.assertIn(PLANTED_DCA, found)
        self.assertNotIn(PLANTED_KEY, json.dumps(list(found.values())))

    def test_no_pi_arm(self):
        make_login(self.g)
        with self.assertRaises(SystemExit):
            H.pi_env(H.read_login("meta-subscription", self.g))
        self.assertTrue(W.not_built("meta-subscription", "pi"))
        for arm in ("own", "gw", "session"):
            self.assertIsNone(W.not_built("meta-subscription", arm))


class MusePairs(unittest.TestCase):
    def setUp(self):
        self.plan = W.load_plan()

    def test_default_pair_runs_provimux_defaults(self):
        self.assertEqual(self.plan["gateway_settings"], "copy")
        for model in ("muse-spark-1.3", "muse-ember-1.0", "muse-wonder-1.0"):
            p = W.pair_plan(self.plan, "meta-subscription", model)
            self.assertEqual(p["arms"], ["own", "gw", "session"])
            self.assertEqual(p["reference"], "own")
            self.assertEqual(p["settings"], "default")   # the live configuration's 24h rule is never copied
            self.assertEqual(p["ages_s"], [300, 1800])
            self.assertEqual(p["documented_s"], [])
            self.assertIsNone(p["ask"])
            self.assertFalse(p["overnight"])

    def test_the_24h_pair_checks_24_and_26_hours_overnight_inside_the_day(self):
        p = W.pair_plan(self.plan, "meta-subscription", "muse-spark-1.3", "24h")
        self.assertEqual(p["documented_s"], [86400])
        self.assertIn(86400, p["ages_s"])
        self.assertIn(93600, p["ages_s"])
        self.assertEqual(p["arms"], ["gw"])
        self.assertEqual(p["reference"], "gw")
        self.assertEqual(p["ask"], "24h")
        self.assertTrue(p["overnight"])
        both = W.pair_plan(self.plan, "meta-subscription", "muse-spark-1.3", "24h", arms=["own", "gw"])
        self.assertEqual(both["arms"], ["own", "gw"])
        # the overnight window (built 2026-12-03): from Friday 08:00, every age's checks inside a day's hours
        import datetime as dt
        fri8 = dt.datetime(2026, 12, 4, 8, 0).timestamp()
        self.assertIsNone(W.overnight_refusal(p, fri8))
        times = {a: (lo, hi) for a, lo, hi, _ in W.overnight_times(p, fri8)}
        self.assertEqual(times[86400][0].strftime("%a %H:%M"), "Sat 08:03")
        self.assertEqual(times[93600][1].strftime("%a %H:%M"), "Sat 10:26")
        # from 13:00 the 8-hour checks would fall at 21:00: refused
        self.assertIn("8h", W.overnight_refusal(p, dt.datetime(2026, 12, 4, 13, 0).timestamp()))
        # an arm that keeps a process open overnight: refused
        held = dict(p, arms=["gw", "session"])
        self.assertIn("session", W.overnight_refusal(held, fri8))
        self.assertTrue(W.in_day_hours(dt.datetime(2026, 12, 5, 8, 0).timestamp()))
        self.assertFalse(W.in_day_hours(dt.datetime(2026, 12, 4, 20, 30).timestamp()))
        self.assertFalse(W.in_day_hours(dt.datetime(2026, 12, 5, 7, 59).timestamp()))
        # --go at a time whose checks fall in the night: refused before anything is made
        g = tempfile.mkdtemp()
        lock = os.path.join(tempfile.mkdtemp(), "real-run.lock")

        class At21:
            def time(self):
                return dt.datetime(2026, 12, 4, 13, 0).timestamp()
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}):
            with self.assertRaises(SystemExit) as e:
                W.go(p, argparse.Namespace(tvs_lock=lock, smoke=False, rounds=W.ROUNDS, small=False), clock=At21())
        self.assertIn("checks outside 08:00 to 20:30", str(e.exception))
        self.assertEqual(os.listdir(g), [])   # refused before anything was made

    def test_dry_run_looks_at_the_login_without_opening_it(self):
        g = tempfile.mkdtemp()
        os.chmod(g, 0o700)
        make_login(g)
        p = W.pair_plan(self.plan, "meta-subscription", "muse-ember-1.0")
        out = io.StringIO()
        real_open = open

        def no_login_open(path, *a, **k):
            if "meta-login" in str(path):
                raise AssertionError("the dry run opened the login file")
            return real_open(path, *a, **k)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), \
                mock.patch("builtins.open", no_login_open), contextlib.redirect_stdout(out):
            W.dry_run(p, argparse.Namespace(rounds=W.ROUNDS, small=False, at="08:20"))
        text = out.getvalue()
        self.assertIn("present (one file", text)
        self.assertIn("Provimux's defaults", text)
        self.assertNotIn(PLANTED_KEY, text)


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


class PiNoThinkingLevel(unittest.TestCase):
    """--pi-thinking none (2026-12-03): through a Meta login pi-provimux registers the Muse models with no
    thinking levels and refuses `pi -p --thinking low` on them before sending anything. Pi's arms ask no level (no
    --thinking, no defaultThinkingLevel); the own arm keeps the plan's (Muse Code --reasoning-effort low)."""

    def pair(self):
        return W.pair_plan(W.load_plan(), "meta-subscription", "muse-spark-1.3")

    def test_pi_arms_ask_none_the_own_arm_keeps_low(self):
        pair = W.apply_pi_thinking(self.pair(), "none")
        self.assertEqual(pair["effort"], "low")
        self.assertIsNone(W.pi_effort(pair))
        self.assertEqual(W.thinking_note(pair), "own arm --reasoning-effort low; " + W.PI_NO_LEVEL)
        self.assertIn("Pi's default, effort medium, once pi-provimux has learned the model's levels", W.PI_NO_LEVEL)
        plain = W.apply_pi_thinking(self.pair(), None)
        self.assertEqual(W.pi_effort(plain), "low")
        self.assertIsNone(W.thinking_note(plain))
        with self.assertRaises(SystemExit):
            W.apply_pi_thinking({"route": "codex-subscription", "effort": "low"}, "none")

    def test_pi_gw_arm_passes_no_thinking(self):
        gw = mock.Mock(base_url="http://127.0.0.1:18599", key="k")
        seen = {}

        def run(argv, **kw):
            seen["argv"] = argv
            return mock.Mock(returncode=1, stderr="")
        for effort, expect in ((None, False), ("low", True)):
            with self.subTest(effort=effort):
                d = W.PiDriver("gw", "meta-subscription", "muse-spark-1.3", effort, tempfile.mkdtemp(), {}, gw, "/ext")
                with open(os.path.join(d.agent, "settings.json")) as f:
                    settings = json.load(f)
                self.assertEqual("defaultThinkingLevel" in settings, expect)
                with mock.patch.object(W.subprocess, "run", run):
                    d.baseline("sid")
                self.assertEqual("--thinking" in seen["argv"], expect)

    def test_session_arm_asks_no_level_and_muse_code_asks_low(self):
        import parity_session as S
        import clients as C
        settings, _ = S.session_settings({}, None)
        self.assertNotIn("defaultThinkingLevel", settings)
        self.assertEqual(S.session_settings({}, "low")[0]["defaultThinkingLevel"], "low")
        gw = mock.Mock(base_url="http://127.0.0.1:18599", key="k")
        d = S.SessionDriver("session", "meta-subscription", "muse-spark-1.3", None, tempfile.mkdtemp(), gw, settings,
                            [], [], sandbox=False)
        with mock.patch.object(S.subprocess, "Popen", side_effect=RuntimeError("argv")) as p:
            with self.assertRaises(RuntimeError):
                d._start("sid")
        self.assertNotIn("--thinking", p.call_args[0][0])
        cmd = C.Muse("muse-spark-1.3", self.pair()["effort"]).command("f", session="s")
        self.assertEqual(cmd[cmd.index("--reasoning-effort") + 1], "low")

    def test_dry_run_says_what_each_side_asks(self):
        pair = W.apply_pi_thinking(self.pair(), "none")
        out = []
        args = argparse.Namespace(rounds=W.ROUNDS, small=False, at="13:00", port=0)
        try:
            W.dry_run(pair, args, say=out.append)
        except Exception:  # noqa: BLE001 - only the first lines matter here
            pass
        self.assertTrue(any("own arm --reasoning-effort low; Pi arms: no level asked" in line for line in out))


class GatewayReference(unittest.TestCase):
    """--reference gw --reference-why ... (2026-12-03): Muse Code caches its own system prompt but never the
    conversation (run H5 of 2026-11-07), so the Muse windows compare against the gateway's arm; Muse Code's cold
    controls are recorded (`no observable cache`), not a reason to stop the window."""

    WHY = "Muse Code caches its own system prompt but never the conversation"

    def test_the_override_needs_a_reason_and_an_arm_of_the_window(self):
        pair = W.pair_plan(W.load_plan(), "meta-subscription", "muse-spark-1.3")
        self.assertEqual(pair["reference"], "own")
        with self.assertRaises(SystemExit):
            W.apply_reference(dict(pair), "gw", None)
        with self.assertRaises(SystemExit):
            W.apply_reference(dict(pair), "pi", self.WHY)
        with self.assertRaises(SystemExit):
            W.apply_reference(dict(pair), None, self.WHY)
        self.assertEqual(W.apply_reference(dict(pair), None, None)["reference"], "own")
        out = W.apply_reference(dict(pair), "gw", self.WHY)
        self.assertEqual((out["reference"], out["reference_why"]), ("gw", self.WHY))

    def test_a_cold_own_arm_is_recorded_and_the_window_goes_on_against_gw(self):
        import test_parity as TP

        class Cold(TP.StandInClient):   # the own client: its checks never read the conversation back
            def check(self, sid, primed):
                out = super().check(sid, primed)
                out["usage"] = dict(out["usage"], cache_read=0)
                return out

        base = TP.Base("run")
        base.setUp()
        try:
            arms = ["own", "pi", "gw"]   # as the Muse window: the cold own arm and two Pi arms that cache
            pair = W.pair_plan(TP.PLAN, "codex-subscription", "gpt-6.2-sol", arms=arms)
            W.apply_reference(pair, "gw", self.WHY)
            b = {"own": 17200, "pi": 1200, "gw": 1300}

            def drivers_():
                d = {a: TP.StandInClient(a, base.provider, base.clock, b[a]) for a in ("pi", "gw")}
                d["own"] = Cold("own", base.provider, base.clock, b["own"])
                return d
            drivers = drivers_()
            w = W.Window(pair, drivers, base.rows.append, clock=base.clock, rounds=2, say=lambda *a: None)
            end = w.run()
            start = [r for r in base.rows if r["kind"] == "start"][0]
            self.assertEqual((start["reference"], start["reference_why"]), ("gw", self.WHY))
            self.assertEqual(end["observable"], {"own": False, "pi": True, "gw": True})
            self.assertNotIn("observable cache", end["reason"])
            samples = base.samples()
            self.assertTrue(samples)
            self.assertEqual({s["arm"] for s in samples}, {"pi", "gw"})   # own's cold controls: recorded, not sampled
            self.assertTrue(all(k.startswith("pi|") for k in end["comparisons"]))   # compared against gw
            # the plan's own reference stops the window, as before
            base.rows.clear()
            pair2 = W.pair_plan(TP.PLAN, "codex-subscription", "gpt-6.2-sol", arms=arms)
            end2 = W.Window(pair2, drivers_(), base.rows.append, clock=base.clock, rounds=2, say=lambda *a: None).run()
            self.assertIn("the reference arm own has no observable cache", end2["reason"])
        finally:
            base.tearDown()


class PiThinkingOff(unittest.TestCase):
    """--pi-thinking off (found after 2026-12-03): with no level asked, pi-provimux registers a Muse model with no
    levels only until its first answer, then Pi sends its default level (medium) on every later request. `off` is the
    one level allowed before and maps to no field after; a request that still carries an effort stops the window."""

    def pair(self):
        return W.apply_pi_thinking(W.pair_plan(W.load_plan(), "meta-subscription", "muse-spark-1.3"), "off")

    def test_pi_arms_ask_off(self):
        pair = self.pair()
        self.assertEqual(W.pi_effort(pair), "off")
        self.assertEqual(pair["effort"], "low")
        self.assertIn("Pi arms thinking off", W.thinking_note(pair))
        gw = mock.Mock(base_url="http://127.0.0.1:18599", key="k")
        d = W.PiDriver("gw", "meta-subscription", "muse-spark-1.3", "off", tempfile.mkdtemp(), {}, gw, "/ext")
        with open(os.path.join(d.agent, "settings.json")) as f:
            self.assertEqual(json.load(f)["defaultThinkingLevel"], "off")
        seen = {}

        def run(argv, **kw):
            seen["argv"] = argv
            return mock.Mock(returncode=1, stderr="")
        with mock.patch.object(W.subprocess, "run", run):
            d.baseline("sid")
        self.assertEqual(seen["argv"][seen["argv"].index("--thinking") + 1], "off")
        with self.assertRaises(SystemExit):
            W.apply_pi_thinking({"route": "codex-subscription", "effort": "low"}, "off")

    def test_a_request_with_an_effort_stops_the_window(self):
        import test_parity as TP

        class Medium(TP.StandInClient):   # Pi after pi-provimux learned the model: its default level on the wire
            def _post(self, *a, **k):
                return dict(super()._post(*a, **k), efforts=["medium"])

        base = TP.Base("run")
        base.setUp()
        try:
            pair = W.pair_plan(TP.PLAN, "codex-subscription", "gpt-6.2-sol", arms=["own", "gw"])
            pair["pi_effort"] = "off"
            b = {"own": 17200, "gw": 1300}
            drivers = {"own": TP.StandInClient("own", base.provider, base.clock, b["own"]),
                       "gw": Medium("gw", base.provider, base.clock, b["gw"])}
            end = W.Window(pair, drivers, base.rows.append, clock=base.clock, rounds=2, say=lambda *a: None).run()
            self.assertIn("gw: a request carried reasoning effort ['medium'] with --pi-thinking off", end["reason"])
            self.assertEqual(end["efforts_sent"], {"gw": {"medium": 1}})
        finally:
            base.tearDown()


if __name__ == "__main__":
    unittest.main()
