"""harness/scan_secrets.py reads the gateway's client keys only from a file SCAN_CLIENT_KEYS names: no default, and
nothing under the home folder unless named. Every run here points HOME at a scratch folder holding a decoy key file
at the old default path, and records every file the scan opens (an audit hook), so a read of it would show.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCAN = os.path.abspath(os.path.join(HERE, "..", "harness", "scan_secrets.py"))
# Built here, so that this file holds neither shape itself. The canary has no token shape: only the key file finds it.
CANARY = "gwclient_" + "Q7x" * 8
TOKEN = "sk-" + "A1b2" * 6
# Runs the scan with an audit hook that writes every path opened to the file named by OPENED_LOG.
RUNNER = """
import os, runpy, sys
log = open(os.environ["OPENED_LOG"], "a")
def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        log.write(os.fsdecode(args[0]) + "\\n"); log.flush()
sys.addaudithook(hook)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class ClientKeys(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.home = os.path.join(self.tmp, "home")
        # The decoy: a key file at the old default path, holding the canary.
        self.decoy = os.path.join(self.home, ".pi", "agent", "cliproxyapi.json")
        write(self.decoy, json.dumps({"api-keys": [CANARY]}))
        self.tree = os.path.join(self.tmp, "tree")
        write(os.path.join(self.tree, "results", "run", "a.json"), json.dumps({"note": "x=" + CANARY}))
        self.opened = os.path.join(self.tmp, "opened.log")

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self, *args, **extra):
        missing = os.path.join(self.tmp, "missing")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("GIT_", "SCAN_")) and k not in ("CACHE_PROBE_KEY", "META_API_KEY",
                                                                    "CLAUDE_CODE_OAUTH_TOKEN", "GROUNDTRUTH_CLIENT_HOME")}
        # The other sources stay at their defaults (now under the scratch HOME), except the config, outside HOME.
        env.update(HOME=self.home, OPENED_LOG=self.opened, SCAN_CONFIG=missing)
        env.update(extra)
        r = subprocess.run([sys.executable, "-B", "-c", RUNNER, SCAN, *(args or (self.tree,))],
                           capture_output=True, text=True, env=env, cwd=self.tmp)
        with open(self.opened) as f:
            opened = [os.path.realpath(p) for p in f.read().splitlines() if p]
        return r, opened

    def assertNotOpened(self, opened, folder):
        folder = os.path.realpath(folder)
        self.assertEqual([p for p in opened if p == folder or p.startswith(folder + os.sep)], [])

    def test_without_the_variable_no_key_file_is_read(self):
        r, opened = self.scan()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CLEAN", r.stdout)
        self.assertNotIn("client key file", r.stdout)
        self.assertNotOpened(opened, os.path.join(self.home, ".pi"))
        self.assertTrue(any(p.startswith(self.tree + os.sep) for p in opened))  # the hook does see the scan's reads

    def test_an_empty_variable_reads_nothing_either(self):
        r, opened = self.scan(SCAN_CLIENT_KEYS="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotOpened(opened, os.path.join(self.home, ".pi"))

    def test_git_mode_without_the_variable_reads_no_key_file(self):
        subprocess.run(["git", "init", "-q", self.tree], check=True, capture_output=True)
        r, opened = self.scan("--git", self.tree)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotOpened(opened, os.path.join(self.home, ".pi"))

    def test_the_named_file_is_used(self):
        named = os.path.join(self.tmp, "keys", "client.json")
        write(named, json.dumps({"api-keys": [CANARY]}))
        r, opened = self.scan(SCAN_CLIENT_KEYS=named)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("a value from client key file", r.stdout)
        self.assertNotIn(CANARY, r.stdout + r.stderr)  # the value is never printed
        self.assertIn(os.path.realpath(named), opened)
        self.assertNotOpened(opened, os.path.join(self.home, ".pi"))

    def test_a_named_file_under_home_with_a_tilde_is_used(self):
        # Under the home folder only because it is named; the tilde is expanded.
        r, opened = self.scan(SCAN_CLIENT_KEYS="~/.pi/agent/cliproxyapi.json")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("a value from client key file", r.stdout)
        self.assertIn(self.decoy, opened)

    def test_a_named_file_that_is_absent_is_skipped(self):
        r, _ = self.scan(SCAN_CLIENT_KEYS=os.path.join(self.tmp, "nonexistent"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_other_checks_still_catch_their_cases(self):
        import hashlib
        child = "childonly_" + "Z9y" * 8
        fp = os.path.join(self.tmp, "fp.json")
        write(fp, json.dumps([{"sha256": hashlib.sha256(child.encode()).hexdigest(), "len": len(child),
                               "prefix": child[:6], "what": "META_API_KEY"}]))
        envkey = "envkey_" + "P4q" * 8
        cases = {
            "token.json": ('{"k": "%s"}' % TOKEN, "something shaped like a token", {}),
            "mail.txt": ("write to " + "someone" + "@" + "example.com", "an e-mail address", {}),
            "path.txt": ("/" + "Users" + "/someone/x", "a home folder path", {}),
            "state.txt": ("/Volumes/m/" + "muse-code" + "/x", "a state folder's path", {}),
            "fp.txt": ("v=" + child, "the value of META_API_KEY", {"SCAN_FINGERPRINTS": fp}),
            "env.txt": ("v=" + envkey, "environment variable CACHE_PROBE_KEY", {"CACHE_PROBE_KEY": envkey}),
            "pi-sessions/s.jsonl": ("{}", "a pi session file", {}),
            "codex-cli/auth.json": ('{"x": 1}', "a client's login file", {}),
        }
        for rel, (text, finding, extra) in cases.items():
            with self.subTest(rel=rel):
                tree = os.path.join(self.tmp, "cases", rel.replace("/", "_"))
                write(os.path.join(tree, rel), text)
                r, opened = self.scan(tree, **extra)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(finding, r.stdout)
                self.assertNotOpened(opened, os.path.join(self.home, ".pi"))


if __name__ == "__main__":
    unittest.main()
