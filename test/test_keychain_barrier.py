"""The Keychain barrier (2026-11-29): Claude Code on macOS stores a login into the Keychain first, and under the
harness's throwaway HOME macOS then shows "Keychain Not Found" with "Reset To Defaults". So on macOS no Claude Code
process starts unless its sandbox profile forbids executing `security` and a probe has shown that it does, and none
starts unconfined. Its login is the owner's setup-token token (test_parity_handoff.TestLoginClaude): `night.py login
claude` runs no login, only Claude Code's status, under the barrier.

No network, no client, no login, and the real `security` is never run: the probe executes a stand-in script named
`security` in a temporary folder.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
import clients as C  # noqa: E402
import night  # noqa: E402
import mac_rule  # noqa: E402

ON_MACOS = sys.platform == "darwin" and os.path.exists(C.SANDBOX_EXEC)


class Done:
    def __init__(self, code, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


class Profile(unittest.TestCase):
    def test_only_a_client_that_needs_it_gets_the_barrier(self):
        self.assertTrue(C.Claude("m").no_keychain)
        for name in ("codex", "devin", "muse"):
            self.assertFalse(C.CLIENTS[name]("m").no_keychain, name)
        with tempfile.TemporaryDirectory() as t:
            home = os.path.join(t, "person")
            state = os.path.join(home, "g", "claude-code")
            self.assertIn(C.KEYCHAIN_BARRIER, C.sandbox_profile([state], home, no_keychain=True))
            self.assertNotIn(C.KEYCHAIN_BARRIER, C.sandbox_profile([state], home))
            # the write boundary stays as it was
            self.assertTrue(C.sandbox_profile([state], home, no_keychain=True).startswith(C.sandbox_profile([state], home)))


class Probe(unittest.TestCase):
    """keychain_barrier_holds with a stand-in runner: what it accepts and refuses."""

    def setUp(self):
        C._BARRIER_SHOWN.clear()
        self.addCleanup(C._BARRIER_SHOWN.clear)
        self.profile = C.sandbox_profile([os.path.join("/nowhere", "g", "claude-code")], "/nowhere", no_keychain=True)

    def runner(self, true_code, stand_in_code, stand_in_out=""):
        seen = []

        def run(argv):
            seen.append(argv)
            self.assertEqual(argv[:3], [C.SANDBOX_EXEC, "-p", self.profile])
            if argv[3] == "/usr/bin/true":
                return Done(true_code)
            self.assertEqual(os.path.basename(argv[3]), "security")
            self.assertNotEqual(os.path.dirname(argv[3]), "/usr/bin")  # never the real tool
            return Done(stand_in_code, stand_in_out)
        return run, seen

    def test_a_barrier_that_holds(self):
        run, seen = self.runner(0, 71)
        self.assertIsNone(C.keychain_barrier_holds(self.profile, run))
        self.assertEqual(len(seen), 2)
        self.assertFalse(os.path.exists(seen[1][3]))  # the stand-in's folder is gone
        # remembered per profile: not probed again
        self.assertIsNone(C.keychain_barrier_holds(self.profile, lambda argv: self.fail("probed twice")))

    def test_a_barrier_that_does_not_hold(self):
        for code, out in ((0, ""), (1, "stand-in-ran\n")):
            run, _ = self.runner(0, code, out)
            self.assertIn("does not hold", C.keychain_barrier_holds(self.profile, run))
        self.assertEqual(C._BARRIER_SHOWN, set())

    def test_a_sandbox_that_does_not_run_at_all_is_not_taken_for_a_barrier(self):
        run, _ = self.runner(65, 65)
        self.assertIn("could not be checked", C.keychain_barrier_holds(self.profile, run))

    def test_a_profile_without_the_barrier(self):
        self.assertIn("no Keychain barrier",
                      C.keychain_barrier_holds(C.sandbox_profile([os.path.join("/nowhere", "g")], "/nowhere"), lambda a: Done(0)))


class Refusals(unittest.TestCase):
    """macOS (CONFINED): every way the harness starts Claude Code goes through the barrier, or is refused."""

    def setUp(self):
        p = mock.patch.object(C, "CONFINED", True)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = os.path.realpath(self.tmp.name)
        self.state = os.path.join(self.t, "g", "claude-code")
        os.makedirs(self.state)

    def sandbox_exec_present(self):
        real = os.path.exists
        return mock.patch.object(C.os.path, "exists", side_effect=lambda p: True if p == C.SANDBOX_EXEC else real(p))

    def test_confine_refuses_when_the_probe_says_the_barrier_does_not_hold(self):
        with self.sandbox_exec_present():
            with self.assertRaisesRegex(SystemExit, "refused to start claude: .*could reach the Keychain"):
                C.confine(["claude", "auth", "status"], {}, [self.state], user_home=self.t, no_keychain=True,
                          probe=lambda profile: "the barrier does not hold")
            argv = C.confine(["claude", "auth", "status"], {}, [self.state], user_home=self.t, no_keychain=True,
                             probe=lambda profile: None)
        self.assertIn(C.KEYCHAIN_BARRIER, argv[2])
        self.assertEqual(argv[3:], ["claude", "auth", "status"])

    def test_the_status_command_runs_under_the_barrier(self):
        seen = []

        def run(argv, env, cwd, stdin, timeout):
            seen.append(argv)
            return 0, '{"loggedIn": true, "authMethod": "oauth_token", "apiProvider": "firstParty"}', ""
        with self.sandbox_exec_present(), mock.patch.object(C, "keychain_barrier_holds", return_value=None) as probe:
            C.login_status(C.Claude("m"), self.state, env={"HOME": self.t, "TMPDIR": self.t}, run=run)
        self.assertEqual(seen[0][0], C.SANDBOX_EXEC)
        self.assertIn(C.KEYCHAIN_BARRIER, seen[0][2])
        probe.assert_called_once()
        # Codex keeps its login in a file by its own setting: no barrier, no probe
        seen.clear()
        with self.sandbox_exec_present(), mock.patch.object(C, "keychain_barrier_holds") as probe:
            C.login_status(C.Codex("m"), self.state, env={"HOME": self.t, "TMPDIR": self.t},
                           run=lambda *a, **k: (0, "Logged in using ChatGPT", ""))
        probe.assert_not_called()

    def test_a_run_and_a_version_are_never_started_unconfined(self):
        io_dir, work = os.path.join(self.t, "io"), os.path.join(self.t, "work")
        s = C.Session(C.Claude("m"), env={}, io=io_dir, work=work, run=lambda *a, **k: self.fail("ran"))
        with self.assertRaisesRegex(SystemExit, "outside its sandbox"):
            s.start("hello")
        self.assertEqual(os.listdir(io_dir), [])  # no prompt file left behind
        with self.assertRaisesRegex(SystemExit, "outside its sandbox"):
            C.Claude("m").version({}, run=lambda *a, **k: self.fail("ran"))

    def test_a_run_refused_by_the_probe_leaves_nothing_behind(self):
        io_dir, work = os.path.join(self.t, "io"), os.path.join(self.t, "work")
        s = C.Session(C.Claude("m"), env={"HOME": self.t}, io=io_dir, work=work, writable=[self.state],
                      run=lambda *a, **k: self.fail("ran"))
        with self.sandbox_exec_present(), \
                mock.patch.object(C, "keychain_barrier_holds", return_value="the barrier does not hold"):
            with self.assertRaisesRegex(SystemExit, "could reach the Keychain"):
                s.start("hello")
        self.assertEqual(os.listdir(io_dir), [])

    def test_login_claude_runs_no_login_and_its_status_under_the_barrier(self):
        self.assertIsNone(night.LOGINS["claude"])
        g = os.path.join(self.t, "client-home")
        for d in ("claude-code", "codex-cli", "devin-cli"):
            os.makedirs(os.path.join(g, d), mode=0o700)
        os.chmod(g, 0o700)
        fd = os.open(os.path.join(g, "claude-code", "oauth-token"), os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, ("sk-" + "ant-oat01-" + "FIXTURE-TOKEN-0123456789abcdefghij").encode())
        os.close(fd)
        seen, lines = [], []

        def status(argv, env, cwd, stdin, timeout):
            seen.append(argv)
            return 0, '{"loggedIn": true, "authMethod": "oauth_token", "apiProvider": "firstParty"}', ""
        user = os.path.join(self.t, "person")
        os.makedirs(user)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), self.sandbox_exec_present(), \
                mock.patch.object(night, "ROOT", os.path.join(self.t, "repo")), \
                mock.patch.object(C, "keychain_barrier_holds", return_value=None):
            night.login("claude", "2099-03-03", run=lambda *a, **k: self.fail("a login was run"), out=lines.append,
                        user_home=user, status_run=status, lister=lambda: "")
        self.assertIn("done", lines[-1])
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], C.SANDBOX_EXEC)
        self.assertIn(C.KEYCHAIN_BARRIER, seen[0][2])
        self.assertEqual(seen[0][-4:], ["claude", "auth", "status", "--json"])


@unittest.skipUnless(ON_MACOS, "sandbox-exec is macOS's")
class RealSandbox(unittest.TestCase):
    """The barrier under the real sandbox-exec: a program named `security` cannot be executed, by path, through PATH or
    by a shell; other programs run. Only stand-ins are executed."""

    def setUp(self):
        C._BARRIER_SHOWN.clear()
        self.addCleanup(C._BARRIER_SHOWN.clear)

    def test_the_probe_finds_the_barrier_and_the_plain_profile_without_it(self):
        with tempfile.TemporaryDirectory() as t:
            t = os.path.realpath(t)
            home, state = os.path.join(t, "person"), os.path.join(t, "person", "g", "claude-code")
            self.assertIsNone(C.keychain_barrier_holds(C.sandbox_profile([state], home, no_keychain=True)))
            plain = C.sandbox_profile([state], home) + "(allow default)"
            self.assertIn("no Keychain barrier", C.keychain_barrier_holds(plain))

    def test_a_security_stand_in_is_refused_every_way(self):
        with tempfile.TemporaryDirectory() as t:
            t = os.path.realpath(t)
            home, state = os.path.join(t, "person"), os.path.join(t, "person", "g", "claude-code")
            bin_dir = os.path.join(t, "bin")
            os.makedirs(bin_dir)
            stand_in = os.path.join(bin_dir, "security")
            with open(stand_in, "w") as f:
                f.write("#!/bin/sh\necho stand-in-ran\n")
            os.chmod(stand_in, 0o700)
            env = {"PATH": bin_dir + os.pathsep + "/usr/bin:/bin", "HOME": home}
            prefix = C.confine([], env, [state], user_home=home, no_keychain=True)
            for argv in ([stand_in], ["/bin/sh", "-c", "security find-generic-password -s x"],
                         ["/usr/bin/env", "security", "-i"]):
                with self.subTest(argv=argv):
                    p = subprocess.run(prefix + argv, env=env, capture_output=True, text=True, timeout=30)
                    self.assertNotEqual(p.returncode, 0)
                    self.assertNotIn("stand-in-ran", p.stdout)
            p = subprocess.run(prefix + ["/bin/echo", "other"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, "other"))


def setUpModule():
    mac_rule.allow()  # off macOS, ports.require_mac passes: these tests are not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
