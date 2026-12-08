"""Cache parity P5 (docs/cache-parity.md, section 8): the long-session arm, `pi --mode rpc` with the owner's three cache
settings, its keep-warm rows. Against the stand-in (test/standin_tools.py: a stand-in `pi` whose warmer re-sends the
priming's request, a stand-in `provimux`, a stand-in provider on 127.0.0.1), on a stand-in clock.

The design's test: a session whose stand-in warmer fires twice records two `keep-warm` rows and one counted check; a
check with two model requests is not counted.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, HERE)
import parity as W  # noqa: E402
import parity_session as S  # noqa: E402
import standin_tools as T  # noqa: E402
from standin_upstream import StandInUpstream  # noqa: E402
from test_parity import VirtualClock  # noqa: E402
import mac_rule  # noqa: E402

OWNER = {"cacheWarming": "idle", "transport": "websocket-cached",
         "cacheKeeper": {"cacheRetention": "short", "minContextTokens": 200000, "keepWarmMinutes": 0},
         "packages": ["npm:something-private"], "deviceId": "PLANTED-DEVICE-ID", "theme": "dark"}


class Stand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-p5-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = VirtualClock()
        self.up = StandInUpstream(clock=self.clock)
        self.addCleanup(self.up.close)
        self.owner_file = os.path.join(self.tmp, "owner-settings.json")
        with open(self.owner_file, "w") as f:
            json.dump(OWNER, f)
        self.scratch = os.path.join(self.tmp, "w")
        os.makedirs(self.scratch, mode=0o700)

    def gateway(self, **conf):
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), self.up.url, **conf)
        p = mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"]})
        p.start()
        self.addCleanup(p.stop)

        def cred(folder):
            W._private_write(os.path.join(folder, "codex-parity.json"),
                             json.dumps({"type": "codex", "access_token": "standin-access-0123456789", "refresh_token": ""}))
        g = W.Gateway(self.scratch, W.free_port(), credential=cred, wait_s=30)
        g.up()
        self.addCleanup(g.down)
        return g

    def session(self, gateway, arm="session", lifetime=None, ages=(300,), warming_override=None):
        settings, changes = S.session_settings(S.owner_settings(self.owner_file), "low", lifetime,
                                               keep_warm=arm == "session-keepwarm", longest_age_s=max(ages))
        if warming_override is not None:
            settings["cacheWarming"] = warming_override
        return S.SessionDriver(arm, "codex-subscription", "gpt-6.2-sol", "low", self.scratch, gateway, settings,
                               changes, [os.path.join(self.tmp, "pi-provimux"), os.path.join(self.tmp, "pi-cache-keeper")])


class TestKeepWarmRows(Stand):
    def test_two_keep_warm_rows_one_counted_check_and_a_double_check_not_counted(self):
        double = "gt-t1-session-real-300s-r1"
        g = self.gateway(warms=2, double_check=[double])
        plan = json.load(open(os.path.join(ROOT, "plan", "parity.json")))
        plan["routes"]["codex-subscription"].update(arms=["gw", "session"], reference="gw", small_arms=[])
        path = os.path.join(self.tmp, "plan.json")
        with open(path, "w") as f:
            json.dump(plan, f)
        pair = W.pair_plan(W.load_plan(path), "codex-subscription", "gpt-6.2-sol")
        drivers = {"gw": W.PiDriver("gw", "codex-subscription", "gpt-6.2-sol", "low", self.scratch, {}, g,
                                    os.path.join(self.tmp, "pi-provimux")),
                   "session": self.session(g, ages=pair["ages_s"], warming_override="idle")}
        rows = []
        w = W.Window(pair, drivers, rows.append, clock=self.clock, rounds=2, tag="t1", say=lambda *a: None, extend=False)
        try:
            end = w.run()
        finally:
            for d in drivers.values():
                d.close()
        self.assertEqual(end["reason"], "done")
        samples = {r["sample"]: r for r in rows if r["kind"] == "sample"}
        sess = {k: v for k, v in samples.items() if v["arm"] == "session"}
        self.assertEqual(len(sess), 2 * len(pair["ages_s"]))
        for sid, rec in sess.items():
            warm_rows = [r for r in rows if r["kind"] == "request" and r["sample"] == sid and r["role"] == "keep-warm"]
            checks = [r for r in rows if r["kind"] == "request" and r["sample"] == sid and r["role"] == "check"]
            self.assertEqual(len(warm_rows), 2, sid)          # the warmer fired twice: two rows of their own
            self.assertEqual(len(checks), 1, sid)
            self.assertEqual(rec["keep_warm"]["requests"], 2)
            # the stand-in warmer refreshes when the idle period ends: inside the stand-in's lifetime (1,900 s) both
            # refreshes read the cache; past it the first one writes it again and the second reads it, and the check
            # is warm all the same: what kept it warm is in these rows, not in the check's
            self.assertEqual(rec["keep_warm"]["hit"], 2 if rec["age_s"] < 1900 else 1, sid)
            if sid != double:
                self.assertTrue(rec["warm"], sid)
            self.assertEqual(rec["keep_warm"]["pi_decisions"], 2)
            # keep-warm rows come before the check's and never count as the check
            self.assertLess(rows.index(warm_rows[-1]), rows.index(checks[0]))
            if sid == double:
                self.assertEqual(rec["outcome"], "not counted")
                self.assertIn("check: 2 model requests", rec["not_counted_because"])
                self.assertEqual(checks[0]["calls"], 2)
            else:
                self.assertEqual(rec["outcome"], "counted", rec)
                self.assertEqual(checks[0]["calls"], 1)
        # the gw arm's samples were never warmed: no keep-warm rows there
        self.assertFalse([r for r in rows if r.get("role") == "keep-warm" and r["arm"] == "gw"])
        # the upstream record (P4) sees the same: per session sample, two keep-warm requests through the gateway
        self.assertTrue(W.write_upstream(self.scratch, g, w, say=lambda *a: None))
        up_rows = [json.loads(x) for x in open(os.path.join(self.scratch, "upstream.jsonl"))]
        for sid in sess:
            self.assertEqual([r["role"] for r in up_rows if r["sample"] == sid].count("keep-warm"), 2, sid)
        summary = [r for r in rows if r["kind"] == "upstream"][0]
        self.assertTrue(summary["every_prime_and_check_has_its_row"])
        # every keep-warm request the window recorded (its controls' too) has its upstream row, and no other
        window_warms = [r for r in rows if r.get("role") == "keep-warm" and r["arm"] == "session"]
        self.assertEqual(len(window_warms), 2 * (len(sess) + 1))      # the samples and the control checked
        self.assertEqual(summary["by_arm"]["session"]["keep_warm"], len(window_warms))

    def test_the_arm_has_the_owner_s_three_settings_and_nothing_else_of_his(self):
        g = self.gateway()
        d = self.session(g, lifetime="1h")
        written = json.load(open(os.path.join(self.scratch, "agent-session", "settings.json")))
        self.assertEqual(written["cacheWarming"], "off")
        self.assertEqual(written["transport"], "websocket-cached")
        self.assertEqual(written["cacheKeeper"]["minContextTokens"], 200000)
        self.assertEqual(written["cacheKeeper"]["compactBeforeExpiry"], False)
        self.assertEqual(written["cacheKeeper"]["keepWarmMinutes"], 0)
        self.assertEqual(written["cacheKeeper"]["cacheRetention"], "long")        # the pair's 1h overrides "short"
        for k in ("packages", "deviceId", "theme"):
            self.assertNotIn(k, written)
        self.assertNotIn("PLANTED-DEVICE-ID", json.dumps(d.shown()))
        self.assertEqual(d.shown()["changed"], [
            'cacheKeeper.compactBeforeExpiry: "<default>" -> false (no compaction inside a window)',
            'cacheKeeper.cacheRetention: "short" -> "long" (the pair\'s lifetime 1h)',
            'cacheWarming: "idle" -> "off" (no built-in cache warming inside a window)'])
        # plain session explicitly overrides a non-zero owner keepWarmMinutes back to 0 and cacheWarming to "off"
        plain_s, plain_ch = S.session_settings({"cacheWarming": "idle", "cacheKeeper": {"keepWarmMinutes": 60}}, "low")
        self.assertEqual(plain_s["cacheKeeper"]["keepWarmMinutes"], 0)
        self.assertEqual(plain_s["cacheWarming"], "off")
        self.assertTrue(any("keepWarmMinutes: 60 -> 0" in c for c in plain_ch), plain_ch)
        # the keep-warm row (decision 6): keepWarmMinutes covers the longest age, from pi-cache-keeper's own choices
        settings, changes = S.session_settings(OWNER, "low", "1h", keep_warm=True, longest_age_s=3900)
        self.assertEqual(settings["cacheKeeper"]["keepWarmMinutes"], 120)
        self.assertEqual(settings["cacheWarming"], "off")
        self.assertEqual(S.keep_warm_minutes(300), 30)

    def test_the_keep_warm_arm_records_pi_cache_keeper_s_refreshes(self):
        with open(self.owner_file, "w") as f:
            json.dump(dict(OWNER, cacheWarming="off"), f)
        g = self.gateway(warms=2)
        d = self.session(g, arm="session-keepwarm")
        try:
            import probe as P
            pr = d.prime("gt-t2-session-keepwarm-real-300s-r0", 200)
            self.assertTrue(pr["ok"])
            self.assertEqual(pr["calls"], 1)
            cr = d.check("gt-t2-session-keepwarm-real-300s-r0", pr)
        finally:
            d.close()
        self.assertTrue(cr["ok"])
        self.assertEqual(cr["calls"], 1)
        self.assertEqual(len(cr["keep_warm"]), 2)
        self.assertEqual([k["verdict"] for k in cr["warmer"]["cache_keeper"]], ["hit", "hit"])
        self.assertEqual(d.shown()["settings"]["cacheWarming"], "off")
        del P


class TestOwnerSettings(unittest.TestCase):
    @unittest.skipUnless(os.path.exists(S.OWNER_SETTINGS), "no Pi settings on this machine")
    def test_the_owner_s_file_is_read_for_three_keys_and_left_as_it_was(self):
        before = hashlib.sha256(open(S.OWNER_SETTINGS, "rb").read()).hexdigest()
        stat = os.stat(S.OWNER_SETTINGS)
        got = S.owner_settings()
        self.assertTrue(set(got) <= set(S.OWNER_KEYS))
        self.assertEqual(hashlib.sha256(open(S.OWNER_SETTINGS, "rb").read()).hexdigest(), before)
        self.assertEqual(os.stat(S.OWNER_SETTINGS).st_mtime, stat.st_mtime)

    def test_phases(self):
        recs = [{"ev": "agent_start"}, {"ev": "request"}, {"ev": "response"}, {"ev": "answer"}, {"ev": "settled"},
                {"ev": "warming"}, {"ev": "request"}, {"ev": "answer"}, {"ev": "agent_start"}, {"ev": "request"},
                {"ev": "answer"}, {"ev": "request"}, {"ev": "answer"}, {"ev": "settled"}]
        ph = S.phases(recs)
        self.assertEqual([len(ph[k]) for k in ("prime", "keep-warm", "check", "outside")], [1, 1, 2, 0])
        self.assertEqual(ph["decisions"], 1)


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
