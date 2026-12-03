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

    def test_the_24h_pair_checks_24_and_26_hours_and_is_refused_by_go(self):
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
        g = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}):
            with self.assertRaises(W.NotBuilt) as e:
                W.go(p, argparse.Namespace(tvs_lock=None, smoke=False, rounds=W.ROUNDS, small=False))
        self.assertIn("overnight", str(e.exception))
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


if __name__ == "__main__":
    unittest.main()
