"""harness/scan_secrets.py opens no file under the home folder, and no gateway file, unless a variable names it:
SCAN_CLIENT_KEYS, SCAN_KEYS_FILE, SCAN_LOGINS, SCAN_CONFIG and SCAN_FINGERPRINTS have no default. Every run here points
HOME at a scratch folder holding decoys at the old default paths (the config's decoy, in the scratch folder, is given
only through SCAN_CONFIG: the real one is never touched), and records every file the scan opens (an audit hook).

    python3 -m unittest discover -s test -p "test_*.py"
"""
import glob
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
MGMT = "mgmtkey_" + "R5w" * 8
LOGIN = "logintok_" + "T3v" * 8
CHILD = "childonly_" + "Z9y" * 8
CONF = "confkey_" + "M8n" * 8
# The config's old default, outside HOME: never opened without SCAN_CONFIG (checked, never read here).
OLD_CONFIG = "/opt/homebrew/etc/cliproxyapi.conf"
OPT_IN = ("SCAN_CLIENT_KEYS", "SCAN_KEYS_FILE", "SCAN_LOGINS", "SCAN_CONFIG", "SCAN_FINGERPRINTS")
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


def fingerprint(value, what):
    import hashlib
    return {"sha256": hashlib.sha256(value.encode()).hexdigest(), "len": len(value), "prefix": value[:6], "what": what}


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class HomeSources(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.home = os.path.join(self.tmp, "home")
        # The decoy: a key file at the old default path, holding the canary.
        self.decoy = os.path.join(self.home, ".pi", "agent", "cliproxyapi.json")
        write(self.decoy, json.dumps({"api-keys": [CANARY]}))
        # The other old defaults: the management key file, a login file and the fingerprints.
        self.keys = os.path.join(self.home, ".cli-proxy-api", "keys.txt")
        write(self.keys, "MGMT_KEY=" + MGMT + "\n")
        self.login = os.path.join(self.home, ".cli-proxy-api", "codex-someone.json")
        write(self.login, json.dumps({"access_token": LOGIN}))
        self.fp = os.path.join(self.home, ".groundtruth", "fingerprints.json")
        write(self.fp, json.dumps([fingerprint(CHILD, "META_API_KEY")]))
        self.config = os.path.join(self.tmp, "etc", "cliproxyapi.conf")
        write(self.config, "remote-management:\n  secret-key: \"%s\"\n" % CONF)
        self.tree = os.path.join(self.tmp, "tree")
        write(os.path.join(self.tree, "results", "run", "a.json"),
              json.dumps({"note": " ".join("x=" + v for v in (CANARY, MGMT, LOGIN, CHILD, CONF))}))
        self.opened = os.path.join(self.tmp, "opened.log")
        self.pycache = os.path.join(self.tmp, "pycache")

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self, *args, stdin=None, pass_fds=(), **extra):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("GIT_", "SCAN_")) and k not in ("CACHE_PROBE_KEY", "META_API_KEY",
                                                                    "CLAUDE_CODE_OAUTH_TOKEN", "GROUNDTRUTH_CLIENT_HOME")}
        # The five opt-in sources are unset unless a test names them.
        # Python's bytecode cache outside the scratch HOME (Apple's python3 keeps it under ~/Library/Caches).
        env.update(HOME=self.home, OPENED_LOG=self.opened, PYTHONPYCACHEPREFIX=self.pycache)
        env.update(extra)
        open(self.opened, "w").close()  # this run's opens only
        r = subprocess.run([sys.executable, "-B", "-c", RUNNER, SCAN, *(args or (self.tree,))],
                           capture_output=True, text=True, env=env, cwd=self.tmp, input=stdin, pass_fds=pass_fds)
        with open(self.opened) as f:
            opened = [os.path.realpath(p) for p in f.read().splitlines() if p]
        return r, opened

    def assertNotOpened(self, opened, folder):
        folder = os.path.realpath(folder)
        self.assertEqual([p for p in opened if p == folder or p.startswith(folder + os.sep)], [])

    def test_without_the_variables_nothing_under_home_is_opened(self):
        r, opened = self.scan()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("against 0 credentials: CLEAN", r.stdout)
        self.assertNotOpened(opened, self.home)
        self.assertNotOpened(opened, self.config)
        self.assertNotIn(OLD_CONFIG, opened)
        self.assertTrue(any(p.startswith(self.tree + os.sep) for p in opened))  # the hook does see the scan's reads
        self.assertIn("not read (no variable names them): " + ", ".join(OPT_IN), r.stderr)

    def test_own_clients_mode_opens_nothing_under_home_either(self):
        r, opened = self.scan("--own-clients", self.tree)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotOpened(opened, self.home)

    def test_each_named_file_is_used(self):
        cases = {"SCAN_CLIENT_KEYS": (self.decoy, "client key file.api-keys[]"),
                 "SCAN_KEYS_FILE": (self.keys, "management key file MGMT_KEY"),
                 "SCAN_LOGINS": (os.path.join(self.home, ".cli-proxy-api", "*.json"), "login file (codex).access_token"),
                 "SCAN_CONFIG": (self.config, "config secret-key"),
                 "SCAN_FINGERPRINTS": (self.fp, "the value of META_API_KEY")}
        for var, (path, finding) in cases.items():
            with self.subTest(var=var):
                r, opened = self.scan(**{var: path})
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(finding, r.stdout)
                for value in (CANARY, MGMT, LOGIN, CHILD, CONF):
                    self.assertNotIn(value, r.stdout + r.stderr)  # a value is never printed
                # only the named source is opened, of the five
                sources = (self.home + os.sep, self.config)
                self.assertEqual(sorted({p for p in opened if p.startswith(sources)}),
                                 sorted(glob.glob(os.path.realpath(path))))
                self.assertNotIn(OLD_CONFIG, opened)
                self.assertNotIn(var, r.stderr)
        # all four named, with a tilde: everything is found again
        r, opened = self.scan(SCAN_CLIENT_KEYS="~/.pi/agent/cliproxyapi.json", SCAN_KEYS_FILE="~/.cli-proxy-api/keys.txt",
                              SCAN_LOGINS="~/.cli-proxy-api/*.json", SCAN_FINGERPRINTS="~/.groundtruth/fingerprints.json",
                              SCAN_CONFIG=self.config)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for finding in [f for _, f in cases.values()]:
            self.assertIn(finding, r.stdout)
        self.assertNotIn("not read", r.stderr)

    def test_a_named_pipe_is_read(self):
        # Records piped in: /dev/stdin, for each reader (only an absent path is skipped, not a stream).
        cases = {"SCAN_CLIENT_KEYS": (json.dumps({"api-keys": [CANARY]}), "client key file.api-keys[]"),
                 "SCAN_KEYS_FILE": ("MGMT_KEY=" + MGMT + "\n", "management key file MGMT_KEY"),
                 "SCAN_LOGINS": (json.dumps({"access_token": LOGIN}), "login file (stdin).access_token"),
                 "SCAN_CONFIG": ('remote-management:\n  secret-key: "%s"\n' % CONF, "config secret-key"),
                 "SCAN_FINGERPRINTS": (json.dumps([fingerprint(CHILD, "META_API_KEY")]), "the value of META_API_KEY")}
        for var, (records, finding) in cases.items():
            with self.subTest(var=var):
                r, opened = self.scan(stdin=records, **{var: "/dev/stdin"})
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(finding, r.stdout)
                self.assertNotOpened(opened, self.home)

    def test_a_process_substitution_is_read(self):
        # <(…) names /dev/fd/N, a pipe's end: the same here, for each reader.
        cases = {"SCAN_CLIENT_KEYS": (json.dumps({"api-keys": [CANARY]}), "client key file.api-keys[]"),
                 "SCAN_KEYS_FILE": ("MGMT_KEY=" + MGMT + "\n", "management key file MGMT_KEY"),
                 "SCAN_CONFIG": ('remote-management:\n  secret-key: "%s"\n' % CONF, "config secret-key"),
                 "SCAN_FINGERPRINTS": (json.dumps([fingerprint(CHILD, "META_API_KEY")]), "the value of META_API_KEY")}
        for var, (records, finding) in cases.items():
            with self.subTest(var=var):
                read, write_end = os.pipe()
                try:
                    os.write(write_end, records.encode())
                    os.close(write_end)
                    r, _ = self.scan(pass_fds=(read,), **{var: "/dev/fd/%d" % read})
                finally:
                    os.close(read)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(finding, r.stdout)

    def test_a_link_to_outside_the_folder_is_not_followed(self):
        run = os.path.join(self.tree, "results", "run")
        os.remove(os.path.join(run, "a.json"))
        write(os.path.join(run, "b.json"), "{}")
        os.symlink(self.decoy, os.path.join(run, "creds.json"))                       # a file link to the decoy
        os.symlink(os.path.join(self.home, ".cli-proxy-api"), os.path.join(run, "logs"))  # a linked logs folder
        os.symlink(os.path.join(run, "b.json"), os.path.join(run, "inside.json"))     # a link inside: scanned
        for args in ((self.tree,), ("--own-clients", self.tree)):
            with self.subTest(args=args):
                r, opened = self.scan(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(os.path.join(run, "creds.json") + ": a link to outside the scanned folder (not followed)",
                              r.stdout)
                self.assertIn(os.path.join(run, "logs") + ": a link to outside the scanned folder (not followed)",
                              r.stdout)
                self.assertNotIn("inside.json", r.stdout)
                self.assertNotIn("client key file", r.stdout)
                self.assertNotOpened(opened, self.home)
                self.assertIn("4 files scanned", r.stdout)

    def test_git_mode_follows_no_link_out_of_the_repository(self):
        repo = os.path.join(self.tmp, "repo")
        subprocess.run(["git", "init", "-q", repo], check=True, capture_output=True)
        write(os.path.join(repo, "ok.txt"), "fine\n")
        os.symlink(self.decoy, os.path.join(repo, "tracked.json"))                           # tracked: to the decoy
        os.symlink(os.path.join(self.home, ".cli-proxy-api"), os.path.join(repo, "untracked"))  # untracked: a home folder
        os.symlink(os.path.join(repo, "ok.txt"), os.path.join(repo, "inside.txt"))           # inside: scanned
        os.symlink(os.path.join(repo, "gone.txt"), os.path.join(repo, "dangling.txt"))       # inside, dangling: skipped
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "-C", repo, "add", "ok.txt", "tracked.json", "inside.txt"], check=True,
                       capture_output=True, env=env)
        r, opened = self.scan("--git", repo)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for name in ("tracked.json", "untracked"):
            self.assertIn(os.path.join(repo, name) + ": a link to outside the scanned folder (not followed)", r.stdout)
        self.assertNotIn("inside.txt", r.stdout)
        self.assertNotIn("dangling.txt", r.stdout)
        self.assertNotIn("client key file", r.stdout)
        self.assertNotOpened(opened, self.home)
        self.assertIn(os.path.realpath(os.path.join(repo, "ok.txt")), opened)
        self.assertIn("4 files scanned", r.stdout)  # ok.txt, inside.txt and the two links out

    def test_named_files_that_are_absent_are_skipped(self):
        gone = os.path.join(self.tmp, "nonexistent")
        r, _ = self.scan(SCAN_CLIENT_KEYS=gone, SCAN_KEYS_FILE=gone, SCAN_LOGINS=gone + "/*.json",
                         SCAN_FINGERPRINTS=gone, SCAN_CONFIG=gone)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_probe_still_leaves_fingerprints_without_the_variable(self):
        # harness/probe.py's side: remember() writes ~/.groundtruth/fingerprints.json when SCAN_FINGERPRINTS is unset,
        # the file the owner's SCAN_FINGERPRINTS names; the scan itself never reads it unnamed (above).
        code = "import sys; sys.path.insert(0, sys.argv[1]); import scan_secrets as S; S.remember(sys.argv[2], 'META_API_KEY')"
        os.remove(self.fp)
        env = {k: v for k, v in os.environ.items() if not k.startswith("SCAN_")}
        subprocess.run([sys.executable, "-B", "-c", code, os.path.dirname(SCAN), CHILD], check=True,
                       env={**env, "HOME": self.home, "PYTHONPYCACHEPREFIX": self.pycache})
        with open(self.fp) as f:
            text = f.read()
        self.assertNotIn(CHILD, text)
        self.assertEqual(json.loads(text)[0]["sha256"], fingerprint(CHILD, "")["sha256"])

    def test_empty_variables_open_nothing_either(self):
        r, opened = self.scan(**{v: "" for v in OPT_IN})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotOpened(opened, self.home)
        self.assertNotIn(OLD_CONFIG, opened)

    def test_the_key_variables_still_count_as_credentials(self):
        # With every SCAN_* unset, a key variable of the shell is still a credential the scan looks for (not a file).
        for var in ("CACHE_PROBE_KEY", "META_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
            with self.subTest(var=var):
                value = "envonly_" + var.lower().replace("_", "") + "_" + "K2j" * 6
                tree = os.path.join(self.tmp, "envcase", var)
                write(os.path.join(tree, "a.txt"), "v=" + value)
                r, opened = self.scan(tree, **{var: value})
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("against 1 credentials", r.stdout)
                self.assertIn("environment variable " + var, r.stdout)
                self.assertNotIn(value, r.stdout + r.stderr)
                self.assertNotOpened(opened, self.home)

    def test_git_mode_without_the_variables_opens_nothing_under_home(self):
        subprocess.run(["git", "init", "-q", self.tree], check=True, capture_output=True)
        r, opened = self.scan("--git", self.tree)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotOpened(opened, self.home)

    def test_the_other_checks_still_catch_their_cases(self):
        child = CHILD
        fp = os.path.join(self.tmp, "fp.json")
        write(fp, json.dumps([fingerprint(child, "META_API_KEY")]))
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
                self.assertNotOpened(opened, self.home)


if __name__ == "__main__":
    unittest.main()
