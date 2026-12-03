"""harness/scan_secrets.py, the review's two cases: a candidate whose full real path (a parent folder's link too) is
outside the scanned root is never opened, and a named source that exists but cannot be read stops the scan.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCAN = os.path.abspath(os.path.join(HERE, "..", "harness", "scan_secrets.py"))
VALUE = "fictitious_review_value_" + "12345"
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def load():
    spec = importlib.util.spec_from_file_location("scan_secrets_under_test", SCAN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True, env=GIT_ENV)


class LinkedParent(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.repo = os.path.join(self.tmp, "repo")
        git("init", "-q", self.repo)
        self.data = os.path.join(self.repo, "data")
        os.makedirs(self.data)
        with open(os.path.join(self.data, "sample.txt"), "w") as f:
            f.write("ordinary text")
        git("-C", self.repo, "add", "data/sample.txt")

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_file_behind_a_linked_parent_is_not_opened_simulated(self):
        # The review's containment.py: the fixture stays inside the repository; the boundary is simulated.
        os.rename(self.data, os.path.join(self.repo, "renamed"))
        os.symlink("renamed", self.data, target_is_directory=True)
        scan = load()
        names = [os.path.relpath(p, self.repo) for p in scan.git_files(self.repo)]
        self.assertIn(os.path.join("data", "sample.txt"), names)
        leaf = os.path.join(self.data, "sample.txt")
        renamed = os.path.join(self.repo, "renamed")
        realpath = os.path.realpath

        def resolve(path):
            actual = realpath(path)
            if actual == renamed or actual.startswith(renamed + os.sep):
                return actual.replace(renamed, "/simulated-outside", 1)
            return actual
        seen = []

        def record(path, *args, **kwargs):
            seen.append(path)
            return io.StringIO("")
        out = io.StringIO()
        with mock.patch.object(scan, "open", record, create=True), mock.patch.object(scan, "collect", return_value={}), \
                mock.patch.object(scan, "fingerprints", return_value=[]), \
                mock.patch.object(scan.os.path, "realpath", resolve), \
                mock.patch.object(sys, "argv", ["scan_secrets.py", "--git", self.repo]), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as e:
                scan.main()
        self.assertEqual(e.exception.code, 1)
        self.assertNotIn(leaf, seen, "a file behind a linked parent reached the reader")
        self.assertIn(leaf + ": a link to outside the scanned folder (not followed)", out.getvalue())

    def test_a_file_behind_a_linked_parent_is_not_opened(self):
        # The same, for real: the tracked folder becomes a link to a folder outside the repository.
        outside = os.path.join(self.tmp, "home", "secrets")
        os.makedirs(outside)
        with open(os.path.join(outside, "sample.txt"), "w") as f:
            f.write("x=" + VALUE)
        os.remove(os.path.join(self.data, "sample.txt"))
        os.rmdir(self.data)
        os.symlink(outside, self.data, target_is_directory=True)
        env = {**GIT_ENV, "HOME": os.path.join(self.tmp, "home"), "SCAN_KEYS_FILE": os.path.join(outside, "sample.txt")}
        for k in ("SCAN_CLIENT_KEYS", "SCAN_LOGINS", "SCAN_CONFIG", "SCAN_FINGERPRINTS"):
            env.pop(k, None)
        r = subprocess.run([sys.executable, "-B", SCAN, "--git", self.repo], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(os.path.join(self.data, "sample.txt") + ": a link to outside the scanned folder (not followed)",
                      r.stdout)
        self.assertNotIn("a value from", r.stdout)  # the file behind the link was not read as content
        self.assertNotIn(VALUE, r.stdout + r.stderr)


@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any file")
class UnreadableSource(unittest.TestCase):
    """The review's permissions.py: a named source that exists but cannot be read stops the scan."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.inputs = os.path.join(self.tmp, "sources")
        os.makedirs(self.inputs)
        self.result = os.path.join(self.tmp, "result.txt")
        with open(self.result, "w") as f:
            f.write(VALUE)

    def tearDown(self):
        os.chmod(self.inputs, 0o700)
        self._tmp.cleanup()

    def scan(self, var, path):
        env = {k: v for k, v in os.environ.items() if not k.startswith("SCAN_")}
        env.update(HOME=os.path.join(self.tmp, "home"), **{var: path})
        return subprocess.run([sys.executable, "-B", SCAN, self.result], capture_output=True, text=True, env=env)

    def test_each_unreadable_source_stops_the_scan(self):
        sources = {"SCAN_KEYS_FILE": ("keys.env", "MGMT_KEY=" + VALUE),
                   "SCAN_CLIENT_KEYS": ("client.json", json.dumps({"api-keys": [VALUE]})),
                   "SCAN_CONFIG": ("cliproxyapi.conf", 'secret-key: "%s"\n' % VALUE),
                   "SCAN_LOGINS": ("codex-x.json", json.dumps({"access_token": VALUE})),
                   "SCAN_FINGERPRINTS": ("fingerprints.json", "[]")}
        for var, (name, text) in sources.items():
            with self.subTest(var=var):
                source = os.path.join(self.inputs, name)
                with open(source, "w") as f:
                    f.write(text)
                if var != "SCAN_LOGINS":
                    r = self.scan(var, source)  # readable: used as before
                    self.assertEqual(r.returncode, 1 if var != "SCAN_FINGERPRINTS" else 0, r.stdout + r.stderr)
                os.chmod(source, 0o000)
                try:
                    r = self.scan(var, os.path.join(self.inputs, "*.json") if var == "SCAN_LOGINS" else source)
                finally:
                    os.chmod(source, 0o600)
                    os.remove(source)
                self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(var + " names a file that cannot be read", r.stderr)
                self.assertNotIn("CLEAN", r.stdout)
                self.assertNotIn(VALUE, r.stdout + r.stderr)

    def test_a_folder_it_cannot_enter_stops_the_scan(self):
        # permissions.py's own case: the source's folder loses its search permission.
        source = os.path.join(self.inputs, "keys.env")
        with open(source, "w") as f:
            f.write("MGMT_KEY=" + VALUE)
        os.chmod(self.inputs, 0o600)
        r = self.scan("SCAN_KEYS_FILE", source)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("SCAN_KEYS_FILE names a file that cannot be read", r.stderr)
        self.assertNotIn(VALUE, r.stdout + r.stderr)

    def test_a_path_that_does_not_exist_is_still_skipped(self):
        r = self.scan("SCAN_KEYS_FILE", os.path.join(self.inputs, "absent.env"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("CLEAN", r.stdout)


if __name__ == "__main__":
    unittest.main()
