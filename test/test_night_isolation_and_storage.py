"""What an own-client night may touch: its state folders and their modes, the sandbox, the logins, the everyday folders
(by what they are, not how they are spelled) and the commit hook it refuses to start without. Nothing is sent and no
real client is run: stand-in programs, workers and session files, in temporary folders. The cases come from the reviews
of the first own-client night; "the review" in a test is the one that found it.

    python3 -m unittest discover -s test -p "test_night_isolation_and_storage.py"
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
import build_observed as B  # noqa: E402
import clients as C  # noqa: E402
import mac_rule  # noqa: E402
import night  # noqa: E402
import probe  # noqa: E402
from night_fakes import DATE, MODEL, Owner, TOKEN, fx, mode, no_sources, status_run, write  # noqa: E402

# The real check, before Owner replaces it for the fixture repositories (which are no Git checkouts).
REAL_HOOK_PROBLEM = night.hook_problem

GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
NOTHING = os.path.join(tempfile.gettempdir(), "gt-ninth-nothing")
GIT_ENV.update(SCAN_CLIENT_KEYS=NOTHING, SCAN_KEYS_FILE=NOTHING, SCAN_CONFIG=NOTHING, SCAN_LOGINS=NOTHING + "/*.json",
               SCAN_FINGERPRINTS=NOTHING, PYTHONDONTWRITEBYTECODE="1")


def git(cwd, *args, env=GIT_ENV, check=True):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t" + "@" + "example.invalid", *args],
                          cwd=cwd, env=env, capture_output=True, text=True, check=check)


class StateFoldersAndLogins(Owner):
    """No state folder or captured output in a synced folder; login files 600, state folders 700; Codex's own
    helper links allowed by their exact pattern; every client under sandbox-exec."""

    SYNCED = ("Library/CloudStorage/Example/groundtruth-clients", "Library/Mobile Documents/com~apple~CloudDocs/g",
              "Dropbox/g", "Google Drive/g", "OneDrive - Personal/g", "Library/CloudStorage/OneDrive-Personal/g")

    def test_a_state_folder_in_a_synced_folder_is_refused_by_the_snapshot_and_by_every_run(self):
        for where in self.SYNCED:
            with self.subTest(where=where):
                base = self.client_home(os.path.join(self.user, where))
                with self.assertRaisesRegex(SystemExit, "sync"):
                    night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)
                with self.assertRaisesRegex(SystemExit, "sync"):
                    self.state(C.Claude("m"), base)

    def test_captured_output_in_a_synced_folder_is_refused(self):
        base = self.client_home()
        synced = os.path.join(self.user, "Library", "CloudStorage", "Box", "raw")
        with self.assertRaisesRegex(SystemExit, "under <client-home>|sync"):
            probe.private_capture_folder(synced, base, self.repo, user_home=self.user)
        base2 = self.client_home(os.path.join(self.user, "Dropbox", "g"))
        with self.assertRaisesRegex(SystemExit, "sync"):
            probe.private_capture_folder(os.path.join(base2, "night-x", "raw", "S1"), base2, self.repo, user_home=self.user)
        self.assertFalse(os.path.exists(os.path.join(base2, "night-x")))

    def test_state_folders_must_be_700_and_login_files_600(self):
        # The review's case: 0755 folders, 0644 login files of Claude, Codex and Devin.
        base = self.client_home(folder_mode=0o755)
        with self.assertRaisesRegex(SystemExit, "mode 755"):
            night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)
        with self.assertRaisesRegex(SystemExit, "mode 755"):
            self.state(C.Claude("m"), base)
        base = self.client_home()
        logins = {"claude": "claude-code/oauth-token", "codex": "codex-cli/auth.json",
                  "devin": "devin-cli/config/devin/credentials.toml"}
        for h, rel in logins.items():
            write(os.path.join(base, rel), TOKEN if h == "claude" else "fixture only", 0o644)
            with self.subTest(client=h), self.assertRaisesRegex(SystemExit, "login file .* mode 644"):
                self.state(C.CLIENTS[h]("m"), base)
            os.chmod(os.path.join(base, rel), 0o600)
            self.assertTrue(self.state(C.CLIENTS[h]("m"), base))
        night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)
        self.assertEqual(mode(night.everyday_path(DATE)), 0o600)
        self.assertEqual(mode(night.night_dir(DATE)), 0o700)

    def test_codex_s_own_helper_links_are_allowed_by_exact_pattern_any_other_link_out_refused(self):
        base = self.client_home()
        exe_dir = os.path.join(self.tmp, "bin")
        os.makedirs(exe_dir)
        write(os.path.join(exe_dir, "codex"), "#!/bin/sh\n", 0o755)
        state = os.path.join(base, "codex-cli")
        helpers = os.path.join(state, "tmp", "arg0-macos", "codex-arg0gcUc1C")
        os.makedirs(helpers)
        for name in ("apply_patch", "applypatch"):
            os.symlink(os.path.join(exe_dir, "codex"), os.path.join(helpers, name))
        env = C.Codex("m").environment(state, base={"PATH": exe_dir + os.pathsep + "/usr/bin"})
        with mock.patch.dict(os.environ, {"PATH": exe_dir + os.pathsep + "/usr/bin"}):
            self.assertTrue(C.state_folder(C.Codex("m"), base, self.repo, user_home=self.user, run=status_run, env=env))
            night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)
            # the same names pointing elsewhere, another name, another folder: refused
            for rel, target in (("tmp/arg0-macos/codex-arg0gcUc1C/rg", os.path.join(exe_dir, "codex")),
                                ("tmp/arg0-macos/codex-arg0XXXXXX/apply_patch", self.user),
                                ("sessions/apply_patch", os.path.join(exe_dir, "codex"))):
                p = os.path.join(state, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                os.symlink(target, p)
                with self.subTest(rel=rel), self.assertRaisesRegex(SystemExit, "links that leave it"):
                    C.state_folder(C.Codex("m"), base, self.repo, user_home=self.user, run=status_run, env=env)
                os.remove(p)
        os.remove(os.path.join(helpers, "apply_patch"))
        os.symlink(self.user, os.path.join(helpers, "apply_patch"))
        with self.assertRaisesRegex(SystemExit, "links that leave it"):
            C.state_folder(C.Codex("m"), base, self.repo, user_home=self.user, run=status_run, env=env)

    def test_the_morning_report_survives_a_file_rotated_during_the_walk(self):
        # The review's case: an everyday file removed while the walk passes it.
        self.client_home()
        write(os.path.join(self.user, ".pi", "agent", "rolling"), "fixture")
        night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)
        real_walk = os.walk

        def rotating(top, *a, **kw):
            for root, dirs, names in real_walk(top, *a, **kw):
                if "rolling" in names:
                    os.unlink(os.path.join(root, "rolling"))
                yield root, dirs, names
        lines = []
        with mock.patch.object(night.os, "walk", side_effect=rotating):
            night.untouched(DATE, "report", user_home=self.user, lister=lambda: "", at="t", out=lines.append)
        with open(night.report_path(DATE, "t")) as f:
            text = f.read()
        self.assertIn("vanished during the walk: ~/.pi/agent/rolling", text)
        self.assertTrue(any("removed while the walk passed" in x for x in lines), lines)


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"), "sandbox-exec is macOS's")
class ClientsWriteOnlyInTheirFolders(unittest.TestCase):
    """The OS-level layer: a client process cannot write under the home folder outside its own folders."""

    def test_a_write_under_the_home_folder_is_denied_outside_the_allowed_folders(self):
        with tempfile.TemporaryDirectory() as t:
            t = os.path.realpath(t)
            home = os.path.join(t, "person")
            state, other = os.path.join(home, "g", "codex-cli"), os.path.join(home, ".codex")
            for d in (state, other):
                os.makedirs(d)
            argv = C.confine(["/usr/bin/touch", os.path.join(state, "ok")], {}, [state], user_home=home)
            self.assertEqual(argv[:2], [C.SANDBOX_EXEC, "-p"])
            self.assertEqual(subprocess.run(argv, capture_output=True).returncode, 0)
            denied = C.confine(["/usr/bin/touch", os.path.join(other, "no")], {}, [state], user_home=home)
            self.assertNotEqual(subprocess.run(denied, capture_output=True).returncode, 0)
            self.assertFalse(os.path.exists(os.path.join(other, "no")))
            # outside the home folder (the system's temporary folder) is left as it is
            self.assertEqual(subprocess.run(C.confine(["/usr/bin/touch", os.path.join(t, "x")], {}, [state],
                                                      user_home=home)).returncode, 0)

    def test_every_invocation_of_a_run_is_confined(self):
        seen = []

        def run(argv, env, cwd, stdin, timeout):
            seen.append(argv)
            f = fx("claude", "prime")
            return (0, "2.1.330 (Claude Code)", "") if argv[-1] == "--version" else (f["code"], f["stdout"], f["stderr"])
        with tempfile.TemporaryDirectory() as t:
            s = C.Session(C.Claude("m"), env={"HOME": t}, io=t + "/io", work=t + "/work", run=run, home=t,
                          writable=[t])
            s.start("p")
            C.Claude("m").version({}, run=run, writable=[t])
        self.assertTrue(all(a[0] == C.SANDBOX_EXEC for a in seen), seen)


class CodexRunsForceTheirProvider(Owner):
    """Codex runs force the ChatGPT provider; a state folder whose config selects another is refused."""

    def test_the_command_forces_the_provider(self):
        for argv in (C.Codex("m").command("p"), C.Codex("m").command("p", resume="T"), C.Codex("m").login_command(),
                     night.LOGINS["codex"]):
            self.assertIn('model_provider="openai"', argv)
            self.assertEqual(argv[argv.index('model_provider="openai"') - 1], "-c")

    def test_a_config_selecting_another_provider_is_refused(self):
        base = self.client_home()
        cfg = os.path.join(base, "codex-cli", "config.toml")
        # The review's case.
        write(cfg, 'model_provider = "fixture"\n[model_providers.fixture]\nname = "fixture"\n'
                   'base_url = "https://example.invalid/v1"\nrequires_openai_auth = true\nwire_api = "responses"\n')
        with self.assertRaisesRegex(SystemExit, "model_provider"):
            self.state(C.Codex("m"), base)
        with self.assertRaisesRegex(SystemExit, "model_provider"):
            night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)
        for text in ('profile = "work"\n', '[profiles.work]\nmodel_provider = "oss"\n', 'chatgpt_base_url = "http://x"\n',
                     "not toml [\n"):
            write(cfg, text)
            with self.subTest(text=text), self.assertRaises(SystemExit):
                self.state(C.Codex("m"), base)
        for text in ('model_provider = "openai"\nmodel = "gpt-6-luna"\n', ""):
            write(cfg, text)
            self.assertTrue(self.state(C.Codex("m"), base))


class CapturedOutputFolder(Owner):
    """The raw output's folder is never a link (at any level under <client-home>); it is 700, its files 600."""

    def run_s4(self, keep):
        def execution(argv, **kw):
            return (0, "v", "") if argv[-1] == "--version" else (0, fx("muse", "warm")["stdout"], "")

        def one(h, *, log, **kw):
            h.start("p")
            log({"event": "done"})
        with mock.patch.dict(os.environ, {"META_API_KEY": "k" * 20}), mock.patch.object(C, "_run", side_effect=execution), \
                mock.patch.object(probe, "run_probe", side_effect=one), redirect_stdout(io.StringIO()):
            probe.main(["--harness", "muse", "--model", "m", "--label", "S4", "--replicas", "0",
                        "--out", os.path.join(self.repo, "results"), "--keep-raw", keep])

    def test_a_linked_capture_folder_is_refused(self):
        # The review's case: <client-home>/night-.../raw/S4 a link into a checkout.
        base = self.client_home()
        public = os.path.join(self.repo, "published")
        os.makedirs(public)
        raw = os.path.join(base, f"night-{DATE}", "raw")
        os.makedirs(raw)
        os.symlink(public, os.path.join(raw, "S4"))
        with self.assertRaisesRegex(SystemExit, "is a link"):
            self.run_s4(os.path.join(raw, "S4"))
        self.assertEqual(os.listdir(public), [])
        os.remove(os.path.join(raw, "S4"))
        shutil.rmtree(raw)
        os.symlink(public, raw)  # a link higher up
        with self.assertRaisesRegex(SystemExit, "is a link"):
            self.run_s4(os.path.join(raw, "S4"))
        self.assertEqual(os.listdir(public), [])

    def test_captures_are_owner_only(self):
        base = self.client_home()
        keep = os.path.join(base, f"night-{DATE}", "raw", "S4")
        self.run_s4(keep)
        files = os.listdir(keep)
        self.assertTrue(files)
        self.assertEqual(mode(keep), 0o700)
        for name in files:
            self.assertEqual(mode(os.path.join(keep, name)), 0o600)


class LoginCompletion(Owner):
    """A login is done only with its file in the night's folder and the client's own status; Claude's preflight
    refuses an empty folder; the night's own TMPDIR, never the shell's."""

    def login(self, name, creates=None, content="{}", status=None):
        def run(argv, env, cwd):
            if creates:
                write(os.path.join(cwd, creates), content, 0o644)
            return mock.Mock(returncode=0)
        statuses = []

        def status_fn(argv, env, cwd, stdin, timeout):
            statuses.append(argv)
            return status if status is not None else status_run(argv, env, cwd, stdin, timeout)
        lines = []
        night.login(name, DATE, run=run, out=lines.append, user_home=self.user, status_run=status_fn)
        return lines, statuses

    def snapshot(self):
        night.untouched(DATE, "save", user_home=self.user, lister=lambda: "", out=lambda *_: None)

    def test_a_login_that_wrote_nothing_or_an_empty_file_is_not_done(self):
        self.client_home()
        self.snapshot()
        files = {"codex": "auth.json", "devin": "config/devin/credentials.toml"}
        # Claude Code: no login is run; the owner's token file is checked, and Claude Code's status with it
        with self.assertRaisesRegex(SystemExit, "no token file"):
            self.login("claude")
        token = os.path.join(night.client_home(), "claude-code", "oauth-token")
        write(token, TOKEN, 0o600)
        lines, statuses = self.login("claude")
        self.assertIn("done", lines[-1])
        self.assertNotIn(TOKEN, "".join(lines))
        self.assertEqual(statuses[0][-4:], ["claude", "auth", "status", "--json"])
        for name in files:
            with self.subTest(client=name, case="nothing"), self.assertRaisesRegex(SystemExit, "no login file"):
                self.login(name)
            with self.subTest(client=name, case="empty"), self.assertRaisesRegex(SystemExit, "no login file"):
                self.login(name, creates=files[name], content="")
            os.remove(os.path.join(night.client_home(), C.CLIENTS[name].client_id, files[name]))
        for name, rel in files.items():
            with self.subTest(client=name, case="written"):
                lines, statuses = self.login(name, creates=rel)
                self.assertIn("done", lines[-1])
                self.assertEqual(mode(os.path.join(night.client_home(), C.CLIENTS[name].client_id, rel)), 0o600)
                self.assertEqual(statuses[0][-len(C.CLIENTS[name]("m").login_command()):],
                                 C.CLIENTS[name]("m").login_command())

    def test_a_login_whose_status_refuses_is_not_done(self):
        self.client_home()
        self.snapshot()
        with self.assertRaisesRegex(SystemExit, "status refuses"):
            self.login("devin", creates="config/devin/credentials.toml", status=(0, "Logged in with an API key", ""))
        with self.assertRaisesRegex(SystemExit, "status refuses"):
            self.login("codex", creates="auth.json", status=(0, "Logged in using an API key", ""))

    def test_a_login_waits_for_the_snapshot(self):
        self.client_home()
        with self.assertRaisesRegex(SystemExit, "no snapshot"):
            self.login("codex", creates="auth.json")

    def test_claude_s_preflight_refuses_an_empty_state_folder(self):
        # The review's case: an affirmative subscription status, the dedicated folder empty.
        base = self.client_home()
        with self.assertRaisesRegex(SystemExit, "no login file"):
            self.state(C.Claude("m"), base)
        write(os.path.join(base, "claude-code", "oauth-token"), TOKEN, 0o600)
        self.assertTrue(self.state(C.Claude("m"), base))

    def test_the_shell_s_tmpdir_never_reaches_a_client_nor_its_sandbox(self):
        # The review's case: the shell's TMPDIR is the home folder itself.
        base = self.client_home()
        write(os.path.join(base, "claude-code", "oauth-token"), TOKEN, 0o600)
        seen = []

        def run(argv, env, cwd, stdin, timeout):
            seen.append((argv, env))
            return status_run(argv, env, cwd, stdin, timeout)
        with mock.patch.dict(os.environ, {"TMPDIR": self.user}), mock.patch.object(C, "CONFINED", True), \
                mock.patch.object(C.os.path, "exists", lambda p: True if p == C.SANDBOX_EXEC else os.path.lexists(p)), \
                mock.patch.object(C, "keychain_barrier_holds", return_value=None):  # test_keychain_barrier.py
            env = C.Claude("m").environment(os.path.join(base, "claude-code"))
            C.state_folder(C.Claude("m"), base, self.repo, user_home=self.user, run=run)
        self.assertEqual(env["TMPDIR"], C.throwaway_tmp(os.path.join(base, "claude-code")))
        argv, child_env = seen[0]
        self.assertNotEqual(child_env["TMPDIR"], self.user)
        profile = argv[argv.index("-p") + 1]
        allowed = profile.split("(allow file-write*", 1)[1]
        self.assertNotIn(f'(subpath "{os.path.realpath(self.user)}")', allowed)
        self.assertEqual(mode(child_env["TMPDIR"]), 0o700)
        with self.assertRaisesRegex(SystemExit, "holds it"):
            C.sandbox_profile([self.user], user_home=self.user)

    def test_modes_are_exact(self):
        # The review's case: 0500 folders and 0400 files passed a check that said 700 and 600.
        base = self.client_home()
        os.chmod(os.path.join(base, "codex-cli"), 0o500)
        with self.assertRaisesRegex(SystemExit, "mode 500"):
            self.state(C.Codex("m"), base)
        os.chmod(os.path.join(base, "codex-cli"), 0o700)
        write(os.path.join(base, "codex-cli", "auth.json"), "{}", 0o400)
        with self.assertRaisesRegex(SystemExit, "mode 400"):
            self.state(C.Codex("m"), base)


class DryRunWritesNoBytecode(unittest.TestCase):
    """A dry run writes no bytecode, with ordinary Python defaults."""

    def test_the_dry_run_on_a_fresh_copy(self):
        with tempfile.TemporaryDirectory() as t:
            shutil.copytree(os.path.join(ROOT, "harness"), os.path.join(t, "harness"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            env = no_sources(t, GROUNDTRUTH_CLIENT_HOME=os.path.join(t, "absent-home"))
            r = subprocess.run([sys.executable, "harness/night.py", "--date", DATE, "--dry-run", "devin"], cwd=t, env=env,
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            made = [os.path.join(d, n) for d, dirs, files in os.walk(t) for n in dirs + files
                    if n == "__pycache__" or n.endswith(".pyc")]
            self.assertEqual(made, [])
            self.assertFalse(os.path.exists(os.path.join(t, "absent-home")))


class UnlistedKeychain(Owner):
    """A Keychain that cannot be listed is said so, never "nothing changed". (The overage part left with Claude: the
    first night runs no Claude Code.)"""

    def test_an_unlisted_keychain_is_reported_as_not_compared(self):
        self.client_home()
        said = []
        night.untouched(DATE, "save", user_home=self.user, lister=lambda: None, out=said.append)
        self.assertIn("NOT the Keychain", said[-1])
        lines = []
        changed = night.untouched(DATE, "report", user_home=self.user, lister=lambda: None, out=lines.append, at="t")
        self.assertTrue(any(x.startswith("Keychain not compared") for x in changed))
        self.assertFalse(any("nothing changed" in x for x in lines), lines)
        with open(night.report_path(DATE, "t")) as f:
            self.assertIn("Keychain not compared", f.read())


class OnlyCodexAndDevinRun(unittest.TestCase):
    """Claude Code and Muse Code are out of every night command; their drivers stay, tested, in clients.py."""

    def test_no_night_command_reaches_them(self):
        self.assertEqual(sorted(s["id"] for s in night.PARTS["smoke"]), ["S2", "S3", "S3b"])
        self.assertEqual(night.CLIENT_PARTS, ("codex", "devin"))
        self.assertFalse(any(s.get("harness") in ("claude", "muse") for s in night.ALL_STEPS.values()))
        # `login claude` is back for cache parity (docs/cache-parity.md, P3): no night command runs Claude Code
        for argv in (["--go", "claude"], ["--go", "muse"], ["login", "muse"], ["stop", "muse"], ["--dry-run", "claude"]):
            with self.subTest(argv=argv), self.assertRaisesRegex(SystemExit, "not in the first night"):
                night.main(["--date", DATE, *argv])
        for gone in ("KEYCHAIN", "key_reader", "claude_overage", "overage_args"):
            self.assertFalse(hasattr(night, gone), gone)
        self.assertNotIn("--allow-overage", probe.parser().format_help())
        self.assertIn("claude", C.CLIENTS)  # the driver stays
        self.assertIn("muse", C.CLIENTS)


class CommitHookInAWorktree(unittest.TestCase):
    """The commit hook in a linked worktree (staged.log, hook-control.log): installed by `git config core.hooksPath
    scripts`, a relative path, each worktree runs its own scripts/pre-commit; the night refuses to start without it."""

    def test_the_review_s_scratch_setup(self):
        # A main checkout whose older hook passes anything, linked under .git/hooks as the old installer did; a linked
        # worktree with this tree's hook and gate. Raw-only index: refused; with a correct AUDIT.md: accepted.
        with tempfile.TemporaryDirectory() as t:
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            nothing = os.path.join(t, "nothing")
            env.update(SCAN_CLIENT_KEYS=nothing, SCAN_KEYS_FILE=nothing, SCAN_CONFIG=nothing,
                       SCAN_LOGINS=nothing + "/*.json", SCAN_FINGERPRINTS=nothing)
            main, wt = os.path.join(t, "main"), os.path.join(t, "wt")
            subprocess.run(["git", "clone", "-q", ROOT, main], check=True, env=env)
            for rel in ("scripts/pre-commit", "scripts/build_observed.py", "harness/scan_secrets.py",
                        "harness/night.py", "harness/night_state.py", "harness/probe.py", "harness/clients.py",
                        "harness/clients_answers.py", "harness/clients_isolation.py", "harness/observed_proof.py",
                        "harness/observed_readers.py", "harness/documented_ages.py",
                        "harness/google_c2.py", "harness/parity_c3.py", "harness/spend_cap.py"):
                shutil.copyfile(os.path.join(ROOT, rel), os.path.join(main, rel))
            git(main, "add", "-A", env=env)
            git(main, "commit", "-q", "--no-verify", "--allow-empty", "-m", "candidate", env=env)
            git(main, "branch", "candidate", env=env)
            write(os.path.join(main, "scripts", "pre-commit"), "#!/bin/bash\nexit 0  # the older hook\n")
            git(main, "commit", "-q", "--no-verify", "-am", "older main", env=env)
            os.symlink("../../scripts/pre-commit", os.path.join(main, ".git", "hooks", "pre-commit"))
            git(main, "worktree", "add", "-q", wt, "candidate", env=env)
            # A night no real one can have: the clone carries the published, audited nights of the repository.
            raw = os.path.join("results", "own-clients-2099-01-01")
            write(os.path.join(wt, raw, "CX6.jsonl"), '{"event": "done"}\n')
            git(wt, "add", "--", os.path.join(raw, "CX6.jsonl"), env=env)
            # Before: Git runs the main checkout's older hook, and the night would start.
            self.assertEqual(git(wt, "hook", "run", "pre-commit", env=env, check=False).returncode, 0)
            self.assertIn("core.hooksPath", REAL_HOOK_PROBLEM(wt))
            # The installer, as the documents give it.
            git(wt, "config", "core.hooksPath", "scripts", env=env)
            self.assertIsNone(REAL_HOOK_PROBLEM(wt))
            r = git(wt, "commit", "-q", "-m", "raw only", env=env, check=False)
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("audit gate: refused", r.stderr)
            write(os.path.join(wt, raw, "AUDIT.md"), B.AUDIT_FIRST_LINE + "\nScratch fixture.\n")
            git(wt, "add", "--", os.path.join(raw, "AUDIT.md"), env=env)
            r = git(wt, "commit", "-q", "-m", "audited", env=env, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # The main checkout runs its own (older) hook, as it did: the setting is relative to each worktree.
            self.assertEqual(git(main, "hook", "run", "pre-commit", env=env, check=False).returncode, 0)

    def test_the_night_refuses_to_start_without_it(self):
        with tempfile.TemporaryDirectory() as t:
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "init", "-q", t], check=True, env=env)
            write(os.path.join(t, "scripts", "pre-commit"), "#!/bin/bash\nexit 0\n", 0o755)  # the checkout's own hook
            for value, ok in ((None, False), (".git/hooks", False), ("/elsewhere/scripts", False), ("scripts", True)):
                with self.subTest(value=value):
                    if value:
                        git(t, "config", "core.hooksPath", value, env=env)
                    why = REAL_HOOK_PROBLEM(t)
                    self.assertEqual(why is None, ok, why)
                    with mock.patch.object(night, "ROOT", t), mock.patch.object(night, "hook_problem",
                                                                                REAL_HOOK_PROBLEM):
                        if ok:
                            night.need_hook("--go")
                        else:
                            with self.assertRaisesRegex(SystemExit, "commit hook is not this checkout's own"):
                                night.need_hook("--go")

    def test_guard_and_smoke_check_it_first(self):
        with mock.patch.object(night, "hook_problem", return_value="not set"), \
                mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": "/nonexistent"}):
            with self.assertRaisesRegex(SystemExit, "commit hook"):
                night.guard(["codex"], DATE)
            with self.assertRaisesRegex(SystemExit, "commit hook"):
                night.go_smoke(DATE, run=lambda *a, **k: self.fail("a smoke run started"))

    def test_the_symlink_installer_is_gone(self):
        for rel in ("README.md", "CONTRIBUTING.md", "scripts/pre-commit", "docs/own-clients-RUN.md"):
            with open(os.path.join(ROOT, rel)) as f:
                text = f.read()
            self.assertNotIn("ln -sf ../../scripts/pre-commit", text, rel)
            self.assertIn("git config core.hooksPath scripts", text, rel)


class StopMarksFolder(Owner):
    """`stop` resolves the marks' folder and applies the everyday-folder check before it creates anything
    (owner-policy.log:5: with the setting pointed at a fixture ~/.codex, both marks were created there)."""

    def files(self, folder):
        return sorted(os.path.relpath(os.path.join(d, n), folder) for d, ds, fs in os.walk(folder) for n in ds + fs)

    def test_the_review_s_case(self):
        everyday = os.path.join(self.user, ".codex")
        os.makedirs(everyday, mode=0o700)
        write(os.path.join(everyday, "config.toml"), "fixture\n")
        before = self.files(everyday)
        for setting in (everyday, os.path.join(everyday, "sub")):
            with self.subTest(setting=setting), \
                    mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": setting, "HOME": self.user}):
                with self.assertRaisesRegex(SystemExit, "everyday folder"):
                    night.stop("all", DATE, kill=lambda *a: self.fail("signalled"), out=lambda *_: None)
                self.assertEqual(self.files(everyday), before)

    def test_a_link_to_an_everyday_folder(self):
        base = self.client_home()
        everyday = os.path.join(self.user, ".codex")
        os.makedirs(everyday, mode=0o700)
        os.symlink(everyday, os.path.join(base, f"night-{DATE}"))
        with self.assertRaisesRegex(SystemExit, "everyday folder"):
            night.stop("all", DATE, out=lambda *_: None)
        self.assertEqual(self.files(everyday), [])

    def test_the_campaign_folder_gets_its_marks(self):
        base = self.client_home()
        night.stop("all", DATE, out=lambda *_: None)
        for name in night.CLIENT_PARTS:
            self.assertTrue(os.path.isfile(night.stop_path(DATE, name)))
        self.assertTrue(os.path.isdir(os.path.join(base, f"night-{DATE}", "launch")))


class HookGitReallyRuns(unittest.TestCase):
    """The hook check reads the hook Git will really run (hook-spelling.log: `core.hooksPath` = `scripts ` passed
    the check while Git ran a missing hook and committed a raw file alone)."""

    @classmethod
    def setUpClass(cls):
        # The review's topology: a main checkout whose older hook passes anything, linked under .git/hooks, and a
        # linked worktree holding this tree's code (hook, gate, launcher).
        cls.tmp = tempfile.mkdtemp(prefix="gt-ninth-hook-")
        cls.main, cls.wt = os.path.join(cls.tmp, "main"), os.path.join(cls.tmp, "wt")
        subprocess.run(["git", "clone", "-q", ROOT, cls.main], check=True, env=GIT_ENV)
        for rel in ("scripts/pre-commit", "scripts/build_observed.py", "harness/scan_secrets.py", "harness/night.py",
                    "harness/night_state.py", "harness/probe.py", "harness/clients.py", "harness/clients_answers.py",
                    "harness/clients_isolation.py", "harness/observed_proof.py", "harness/observed_readers.py",
                    "harness/documented_ages.py",
                    "harness/google_c2.py", "harness/parity_c3.py", "harness/spend_cap.py"):
            shutil.copy2(os.path.join(ROOT, rel), os.path.join(cls.main, rel))
        git(cls.main, "add", "-A")
        git(cls.main, "commit", "-q", "--no-verify", "--allow-empty", "-m", "candidate")
        git(cls.main, "branch", "candidate")
        write(os.path.join(cls.main, "scripts", "pre-commit"), "#!/bin/bash\nexit 0  # the older hook\n", 0o755)
        git(cls.main, "commit", "-q", "--no-verify", "-am", "older main")
        os.symlink("../../scripts/pre-commit", os.path.join(cls.main, ".git", "hooks", "pre-commit"))
        git(cls.main, "worktree", "add", "-q", cls.wt, "candidate")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        git(self.wt, "config", "--unset-all", "core.hooksPath", check=False)
        hook = os.path.join(self.wt, "scripts", "pre-commit")
        if os.path.isdir(hook):
            os.rmdir(hook)
        git(self.wt, "checkout", "--", "scripts/pre-commit")
        os.chmod(hook, 0o755)

    def problem(self):
        return REAL_HOOK_PROBLEM(self.wt)

    def go(self, what):
        """`night.py --go <what>` in the worktree, with an empty campaign folder: (exit, output, files made)."""
        # A night no real one can have: the worktree carries the published nights, whose results --go refuses first.
        with tempfile.TemporaryDirectory() as campaign:
            os.chmod(campaign, 0o700)
            r = subprocess.run([sys.executable, "-B", "harness/night.py", "--date", "2099-01-01", "--go", what],
                               cwd=self.wt, env=dict(GIT_ENV, GROUNDTRUTH_CLIENT_HOME=campaign), capture_output=True,
                               text=True, timeout=60)
            return r.returncode, r.stdout + r.stderr, os.listdir(campaign)

    def test_the_review_s_trailing_blank(self):
        git(self.wt, "config", "core.hooksPath", "scripts ")
        selected = git(self.wt, "rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-commit").stdout
        self.assertTrue(selected.endswith("scripts /pre-commit\n"), selected)  # Git's own reading: a missing hook
        why = self.problem()
        self.assertIsNotNone(why)
        for what in ("smoke", "all"):
            code, out, made = self.go(what)
            self.assertEqual(code, 1, out)
            self.assertIn("commit hook", out)
            self.assertEqual(made, [])
        # The refusal names the exact command that fixes it; run as given, the check passes and the hook refuses a
        # raw file staged alone.
        command = re.search(r"`(git -C [^`]+ config core\.hooksPath scripts)`", why).group(1)
        subprocess.run(command, shell=True, check=True, env=GIT_ENV)
        self.assertIsNone(self.problem())
        raw = os.path.join("results", "own-clients-2099-01-01", "CX6.jsonl")
        write(os.path.join(self.wt, raw), '{"event": "done"}\n')
        git(self.wt, "add", "--", raw)
        r = git(self.wt, "commit", "-q", "-m", "raw only", check=False)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("audit gate: refused", r.stderr)
        git(self.wt, "reset", "-q", "--", raw)
        os.remove(os.path.join(self.wt, raw))

    def test_near_spellings_of_the_setting(self):
        for value in ("scripts ", " scripts", "scripts/", "./scripts", "Scripts", "scripts\t", ".git/hooks",
                      os.path.join(self.main, "scripts")):
            with self.subTest(value=value):
                git(self.wt, "config", "core.hooksPath", value)
                self.assertIsNotNone(self.problem())

    def test_unset_is_still_refused(self):
        why = self.problem()
        self.assertIn("not set", why)
        self.assertIn(f"git -C {self.wt} config core.hooksPath scripts", why)

    def test_the_selected_hook_must_be_this_checkout_s_executable_file(self):
        git(self.wt, "config", "core.hooksPath", "scripts")
        self.assertIsNone(self.problem())
        hook = os.path.join(self.wt, "scripts", "pre-commit")
        os.chmod(hook, 0o644)
        self.assertIn("not executable", self.problem())
        os.chmod(hook, 0o755)
        os.remove(hook)
        self.assertIn("does not exist", self.problem())
        os.mkdir(hook)
        self.assertIn("does not exist", self.problem())


class EverydayFoldersAreRealFolders(Owner):
    """The everyday-folder guard compares real folders, not spellings (stop-folders.log:11: on a case-insensitive
    disk `.CODEX` and `.DEVIN` named the everyday folders and `stop all` wrote its marks there)."""

    def setUp(self):
        super().setUp()
        for rel in (".codex", ".devin", ".claude", ".pi", ".config/devin", "Library/Keychains", "dedicated"):
            os.makedirs(os.path.join(self.user, rel), mode=0o700)
            write(os.path.join(self.user, rel, "fixture"), "x\n")
        os.chmod(os.path.join(self.user, "dedicated"), 0o700)
        os.remove(os.path.join(self.user, "dedicated", "fixture"))
        self.insensitive = os.path.exists(os.path.join(self.user, ".CODEX"))

    def inventory(self):
        return sorted(os.path.relpath(os.path.join(d, n), self.user)
                      for d, ds, fs in os.walk(self.user) for n in ds + fs if "dedicated" not in d + n)

    def stop_with(self, setting):
        before = self.inventory()
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": setting, "HOME": self.user}):
            with self.assertRaisesRegex(SystemExit, "everyday folder"):
                night.stop("all", DATE, kill=lambda *a: self.fail("signalled"), out=lambda *_: None)
        self.assertEqual(self.inventory(), before)

    def test_the_review_s_cases_and_their_spellings(self):
        if not self.insensitive:
            self.skipTest("a case-sensitive disk: `.CODEX` is another folder here")
        os.symlink(os.path.join(self.user, ".CODEX"), os.path.join(self.user, "campaign-link"))
        for rel in (".codex", ".codex/new-child", ".devin", ".config/devin", "Library/Keychains", "campaign-link",
                    ".CODEX", ".DEVIN", ".Codex/new-child", ".CLAUDE", ".PI", ".CONFIG/Devin", "LIBRARY/keychains",
                    ".MUSE", ".Local/Share/x", "dedicated/../.CODEX"):
            with self.subTest(setting=rel):
                self.stop_with(os.path.join(self.user, rel))

    def test_links_below_the_campaign_spelled_otherwise(self):
        base = os.path.join(self.user, "dedicated")
        for link, target in ((f"night-{DATE}", ".CODEX"), (f"night-{DATE}/launch", ".DEVIN")):
            with self.subTest(link=link):
                if link.endswith("launch"):
                    os.mkdir(os.path.join(base, f"night-{DATE}"), 0o700)
                os.symlink(os.path.join(self.user, target), os.path.join(base, link))
                self.stop_with(base)
                os.remove(os.path.join(base, link))

    def test_the_dedicated_folder_gets_its_marks(self):
        base = os.path.join(self.user, "dedicated")
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base, "HOME": self.user}):
            night.stop("all", DATE, out=lambda *_: None)
            self.assertTrue(all(os.path.isfile(night.stop_path(DATE, n)) for n in night.CLIENT_PARTS))

    def test_every_place_the_night_writes(self):
        if not self.insensitive:
            self.skipTest("a case-sensitive disk")
        os.mkdir(os.path.join(self.user, ".codex", "codex-cli"), 0o700)  # a fixture state folder spelled `.CODEX`
        before = self.inventory()
        upper = os.path.join(self.user, ".CODEX")
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": upper, "HOME": self.user}):
            for what, call in (
                    ("night folder", lambda: night.make_night_dir(DATE)),
                    ("snapshot", lambda: night.untouched(DATE, "save", user_home=self.user, out=lambda *_: None)),
                    ("state folder", lambda: C.state_folder(C.Codex("m"), upper, self.repo, user_home=self.user)),
                    ("throwaway home", lambda: C.prepare_home("x", os.path.join(upper, "codex-cli"), upper, self.repo,
                                                              os.path.realpath(self.user))),
                    ("raw output", lambda: probe.private_capture_folder(os.path.join(upper, "raw"), upper, self.repo,
                                                                        self.user))):
                with self.subTest(what=what), self.assertRaisesRegex(SystemExit, "everyday folder"):
                    call()
        self.assertEqual(self.inventory(), before)

    def test_the_working_folder_is_checked_before_it_is_made(self):
        if not self.insensitive:
            self.skipTest("a case-sensitive disk")
        base = os.path.join(self.user, "dedicated")
        write(os.path.join(base, "codex-cli", "auth.json"), "{}", 0o600)
        os.chmod(os.path.join(base, "codex-cli"), 0o700)
        before = self.inventory()
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base, "HOME": self.user}), \
                mock.patch.object(tempfile, "tempdir", os.path.join(self.user, ".CODEX")), \
                mock.patch.object(C, "_run", side_effect=lambda *a, **k: (0, "Logged in using ChatGPT", "")), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                self.assertRaisesRegex(SystemExit, "working folder"):
            probe.main(["--harness", "codex", "--model", MODEL, "--label", "CX1", "--ages", "2.5m", "--words", "20",
                        "--replicas", "1", "--out", os.path.join(self.repo, "results", "x")])
        self.assertEqual(self.inventory(), before)

    def test_identity_not_spelling(self):
        home = os.path.realpath(self.user)
        self.assertEqual(C.everyday_folder(os.path.join(home, ".codex", "a", "b"), home), "~/.codex")
        self.assertEqual(C.everyday_folder(home, home), "~")
        self.assertIsNone(C.everyday_folder(os.path.join(home, "dedicated", "night"), home))
        os.symlink(os.path.join(home, ".devin"), os.path.join(home, "dedicated", "elsewhere"))
        self.assertEqual(C.everyday_folder(os.path.join(home, "dedicated", "elsewhere", "x"), home), "~/.devin")


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
