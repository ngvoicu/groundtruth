"""harness/codex_cache_ab.py: the Codex login of Pi's direct arms is in their auth.json, mode 600, only while Pi runs, and
never in Pi's environment. Pi is a stand-in; nothing is sent.

    python3 -m unittest discover -s test -p "test_codex_cache_ab_login.py"
"""
import argparse
import base64
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "harness"))
import codex_cache_ab as AB  # noqa: E402
import mac_rule  # noqa: E402

CLAIMS = {"exp": 1798135140, "https://api.openai.com/auth": {"chatgpt_account_id": "made-up-account"}}
TOKEN = ".".join(["made-up", base64.urlsafe_b64encode(json.dumps(CLAIMS).encode()).decode().rstrip("="), "signature"])
LOGIN = AB.H.Login("codex-subscription", "codex", TOKEN, expires=CLAIMS["exp"], account="made-up-account")


class PiLogin(unittest.TestCase):
    def setUp(self):
        mac_rule.allow_in(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.scratch = os.path.join(folder.name, "s")
        self.login = os.path.join(folder.name, "codex-cli", "auth.json")
        os.makedirs(os.path.dirname(self.login))
        AB.H.write_private(self.login, json.dumps({"tokens": {"access_token": TOKEN, "refresh_token": "made-up-refresh",
                                                              "id_token": TOKEN}}).encode())
        env = mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": folder.name})
        env.start()
        self.addCleanup(env.stop)
        with contextlib.redirect_stdout(io.StringIO()):
            AB.setup(argparse.Namespace(scratch=self.scratch, dry_base_url=None))
        os.makedirs(os.path.join(self.scratch, "pmx"), exist_ok=True)
        with open(os.path.join(self.scratch, "pmx", "client.key"), "w") as f:
            f.write("gt-client")
        self.arms = AB.Arms.__new__(AB.Arms)
        self.arms.a = argparse.Namespace(port=18530, extension="/nowhere/extension")
        self.arms.s, self.arms.n, self.arms.login_hash = self.scratch, 0, "0" * 12

    def auth(self, arm):
        return os.path.join(self.scratch, f"agent-{arm}", "auth.json")

    def turn(self, arm, code=0, stderr="", fails=None):
        """What Pi would have for one turn of `arm`: its environment and its auth.json; and the turn's result."""
        seen = {}

        def pi(argv, env=None, **kw):
            seen["env"] = env
            if os.path.exists(self.auth(arm)):
                with open(self.auth(arm)) as f:
                    seen.update(auth=json.load(f), mode=os.stat(self.auth(arm)).st_mode & 0o777)
            if fails:
                raise fails
            return subprocess.CompletedProcess(argv, code, "", stderr)
        with mock.patch.object(AB.subprocess, "run", side_effect=pi):
            return seen, self.arms.run_pi(arm, "baseline", "s", "x")

    def test_a_direct_arm_has_it_in_its_private_auth_json_while_pi_runs_and_nowhere_else(self):
        for arm in "bcef":
            with self.subTest(arm=arm):
                seen, out = self.turn(arm, code=1, stderr=f"refused: {TOKEN}")
                self.assertEqual(seen["auth"], {"openai-codex": {
                    "type": "oauth", "access": TOKEN, "refresh": "", "expires": 1798135140000,
                    "accountId": "made-up-account"}})
                self.assertEqual(seen["mode"], 0o600)
                self.assertNotIn(TOKEN, seen["env"].values())
                self.assertFalse([k for k in seen["env"] if AB.C.SECRET_NAME.search(k)])
                self.assertIn("refused", out["stderr"])
                self.assertNotIn("made-up", out["stderr"])
                with open(os.path.join(self.scratch, f"agent-{arm}", "models.json")) as f:
                    self.assertEqual(json.load(f), {"providers": {}})
                self.assertFalse(os.path.exists(self.auth(arm)))

    def test_it_is_gone_when_pi_hangs_or_the_run_breaks(self):
        self.turn("b", fails=subprocess.TimeoutExpired("pi", 1))
        self.assertFalse(os.path.exists(self.auth("b")))
        with self.assertRaises(KeyboardInterrupt):
            self.turn("b", fails=KeyboardInterrupt())
        self.assertFalse(os.path.exists(self.auth("b")))

    def test_a_login_file_others_can_read_is_refused_before_pi_runs(self):
        os.chmod(self.login, 0o644)
        with self.assertRaisesRegex(SystemExit, "readable by others"):
            self.turn("b")
        self.assertFalse(os.path.exists(self.auth("b")))

    def test_the_scratch_gateway_s_copy_is_private_and_has_no_refresh_token(self):
        class Written(Exception):
            pass
        with mock.patch.object(AB.subprocess, "run", side_effect=Written), self.assertRaises(Written):
            AB.gateway_up(argparse.Namespace(scratch=self.scratch, port=18530))     # up to `provimux -v`
        path = os.path.join(self.scratch, "pmx", "auths", "codex-gt.json")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with open(path) as f:
            text = f.read()
        self.assertNotIn("made-up-refresh", text)
        cred = json.loads(text)
        self.assertEqual({k: cred[k] for k in ("type", "access_token", "refresh_token", "account_id", "expired")},
                         {"type": "codex", "access_token": TOKEN, "refresh_token": "", "account_id": "made-up-account",
                          "expired": "2026-12-24T17:59:00+00:00"})

    def test_the_gateway_s_arm_holds_none(self):
        seen, _ = self.turn("d")
        self.assertNotIn("auth", seen)
        self.assertNotIn(TOKEN, seen["env"].values())

    def test_gateway_down_deletes_what_a_killed_run_left(self):
        AB.H.write_private(self.auth("e"), b"{}")
        with contextlib.redirect_stdout(io.StringIO()):
            AB.gateway_down(argparse.Namespace(scratch=self.scratch))
        self.assertFalse(os.path.exists(self.auth("e")))


if __name__ == "__main__":
    unittest.main()
