"""What an own-client night publishes: errors by kind, no version, path, key or client text, every public line by one
allowlist, Devin's status by its accepted lines, and nothing before the night's audit. Nothing is sent and no real
client is run: stand-in programs, workers and session files, in temporary folders. The cases come from the reviews of
the first own-client night; "the review" in a test is the one that found it.

    python3 -m unittest discover -s test -p "test_night_redaction_and_audit.py"
"""
import io
import json
import os
import re
import shutil
import signal
import stat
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
from night_fakes import (CodexNight, DATE, MODEL, NIGHT, Owner, SAVED, build, build_in_night, fx, mode,  # noqa: E402
                         no_sources, write)

SCAN = os.path.join(ROOT, "harness", "scan_secrets.py")


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args], check=True, capture_output=True, text=True)


def scan(args, cwd):
    missing = os.path.join(cwd, "missing")
    env = {k: v for k, v in os.environ.items() if k not in ("CACHE_PROBE_KEY", "GROUNDTRUTH_CLIENT_HOME", "META_API_KEY")
           and not k.startswith("GIT_")}
    env.update(SCAN_CLIENT_KEYS=missing, SCAN_KEYS_FILE=missing, SCAN_CONFIG=missing, SCAN_LOGINS=missing + "/*.json",
               SCAN_FINGERPRINTS=missing + "/fingerprints.json")
    return subprocess.run([sys.executable, SCAN, *args], capture_output=True, text=True, env=env, cwd=cwd)


def allowed_strings(ages):
    return (set(getattr(probe, "EVENTS", ())) | set(getattr(probe, "REASONS", ())) | set(C.ERROR_KINDS)
            | {"own-turn", "baseline", "control", *ages})


TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00")


class LoginAndSessionFilesRefused(Owner):
    """Every client's login and session file names refused by both scans; a child-only value never reaches a
    public result."""

    NAMES = ("notes/credentials.toml", "notes/.credentials.json", "notes/auth.json", "x/session_index.jsonl",
             "x/123e4567-e89b-42d3-a456-426614174000.jsonl", "x/rollout-2026-11-23T01-00-00-abc.jsonl",
             "x/001-start-stdout.txt", "x/fingerprints.json")

    def test_both_scans_refuse_each_login_and_session_file_name(self):
        for rel in self.NAMES:
            with self.subTest(file=rel), tempfile.TemporaryDirectory() as t:
                root = os.path.join(t, "repo")
                git(t, "init", "-q", root)
                write(os.path.join(root, "README.md"), "a public file\n")
                write(os.path.join(root, rel), 'token = "fixture.devin.value"\n')
                git(root, "add", "-f", "README.md", rel)
                export = os.path.join(t, "export")
                git(root, "checkout-index", "-a", "--prefix=" + export + "/")
                for args in ([export], ["--git", root]):  # the pre-commit hook's two scans
                    r = scan(args, t)
                    self.assertEqual(r.returncode, 1, (args, r.stdout, r.stderr))
                    self.assertIn(os.path.basename(rel), r.stdout)

    def test_the_ignore_rules_cover_devins_login(self):
        with open(os.path.join(HERE, "..", ".gitignore")) as f:
            self.assertIn("**/credentials.toml", f.read().split())

    def test_a_child_only_value_in_a_usage_field_never_reaches_the_public_record(self):
        # The review's marker case: Muse Code puts the exact value of META_API_KEY in a structured usage field.
        marker = "review.fixture.value"
        base = self.client_home()
        shape = fx("muse", "warm")["stdout"].replace("muse-wonder-1.0", marker)

        def execution(argv, **kw):
            return (0, "fixture-version", "") if argv[-1] == "--version" else (0, shape, "")

        def two_events(h, *, log, **kw):
            _, u = h.start("ordinary fixture prompt")
            log({"event": "baseline", "usage": u})
            log({"event": "done"})
        out = os.path.join(self.repo, "results")
        with mock.patch.dict(os.environ, {"META_API_KEY": marker}), mock.patch.object(C, "_run", side_effect=execution), \
                mock.patch.object(probe, "run_probe", side_effect=two_events), redirect_stdout(io.StringIO()) as printed:
            probe.main(["--harness", "muse", "--model", "m", "--label", "S4", "--replicas", "0", "--out", out,
                        "--keep-raw", os.path.join(base, f"night-{DATE}", "raw", "S4")])
        with open(os.path.join(out, "S4.jsonl")) as f:
            public = f.read()
        self.assertNotIn(marker, public)
        self.assertNotIn(marker, printed.getvalue())
        kept = os.path.join(base, f"night-{DATE}", "raw", "S4")
        for name in os.listdir(kept):
            with open(os.path.join(kept, name)) as f:
                self.assertNotIn(marker, f.read())


class ConsoleLogsScrubbed(Owner):
    """Console logs mode 600 and scrubbed of the child's secrets; no error path puts a folder in the public JSONL."""

    def test_the_review_s_version_diagnostic_case(self):
        # A stand-in client prints its home folder in a failing version diagnostic: the launcher's console log is 600,
        # holds no traceback and no home folder. (The review's case was Muse's; the first night runs no Muse Code.)
        base = self.client_home()
        value = self.user
        bin_ = os.path.join(self.tmp, "bin")
        write(os.path.join(bin_, "codex"), "#!" + sys.executable + "\nimport os,sys\n"
              "if sys.argv[1:3] == ['login', 'status']:\n    print('Logged in using ChatGPT'); sys.exit(0)\n"
              "print('fixture diagnostic: ' + os.environ['HOME'] + ' ' + " + repr(self.user) + ", file=sys.stderr)\n"
              "sys.exit(1)\n", 0o700)
        repo = os.path.join(self.tmp, "tree")
        shutil.copytree(os.path.join(ROOT, "harness"), os.path.join(repo, "harness"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        # the launched probe keeps the day rule (harness/day.py, 2026-12-01); this case is about its console log at any
        # hour, so the copy's rule refuses nothing
        with open(os.path.join(repo, "harness", "day.py"), "a") as f:
            f.write("\n\ndef refusal(t0, t1=None, who='the run'):\n    return None\n")
        # and, off macOS, the rule that the harness runs only there passes for it, its commands unwrapped: its client
        # is a stand-in (test/mac_rule.py)
        if not mac_rule.ON_MAC:
            with open(os.path.join(repo, "harness", "ports.py"), "a") as f:
                f.write("\n\ndef require_mac(who):\n    return None\n\n\ndef sandboxed(argv, profile, who):\n"
                        "    return list(argv)\n")
        night.make_night_dir(DATE)
        for p in (night.everyday_path(DATE), night.reviewed_path(DATE)):
            write(p, "fixture")
        children = []

        def popen(*a, **kw):
            p = subprocess.Popen(*a, **kw)
            children.append(p)
            return p
        env = {"PATH": bin_ + os.pathsep + "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": self.user,
               "SCAN_FINGERPRINTS": os.path.join(self.tmp, "fp.json"), "GROUNDTRUTH_CLIENT_HOME": base}
        try:
            with mock.patch.dict(os.environ, env), mock.patch.object(night, "ROOT", repo), \
                    mock.patch.dict(night.PARTS, {"codex": [night.PARTS["codex"][0]]}):
                night.go_clients(["codex"], DATE, popen=popen, out=lambda *_: None)
            self.assertNotEqual(children[0].wait(timeout=60), 0)
        finally:
            for p in children:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGTERM)
        log = os.path.join(repo, night.folders(DATE)["own"], "logs", "CX1.log")
        with open(log) as f:
            text = f.read()
        self.assertIn("--version failed", text)
        self.assertNotIn(value, text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(mode(log), 0o600)

    def test_a_timeout_keeps_every_folder_out_of_the_public_record(self):
        # The review's case: a subprocess timeout, whose text holds the sandbox profile with the owner's folders.
        base = self.client_home()
        out = os.path.join(self.repo, "results")

        def timeout_or_status(argv, **kw):
            if "--version" in argv:
                return 0, "fixture v1", ""
            raise subprocess.TimeoutExpired(argv, 900)
        with mock.patch.object(C, "_run", side_effect=timeout_or_status), \
                mock.patch.dict(os.environ, {"META_API_KEY": "fixture-muse-key-000"}), \
                mock.patch.object(probe.Clock, "sleep", lambda self, n: None), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            probe.main(["--harness", "muse", "--model", "muse-wonder-1.0", "--label", "S4", "--out", out,
                        "--replicas", "0"])
        with open(os.path.join(out, "S4.jsonl")) as f:
            public = f.read()
        self.assertIn('"error_kind": "timeout"', public)
        for folder in (self.user, os.path.realpath(self.user), base, "sandbox-exec", "subpath"):
            self.assertNotIn(folder, public)
        r = subprocess.run([sys.executable, SCAN, "--own-clients", out], capture_output=True, text=True,
                           env=no_sources(self.tmp))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_unexpected_error_reaches_the_console_redacted(self):
        self.client_home()
        value = "synthetic.review.only.99"

        def boom(*a, **kw):
            raise RuntimeError("failed with " + value + " in " + self.user)
        with mock.patch.dict(os.environ, {"META_API_KEY": value}), mock.patch.object(C, "state_folder", boom), \
                self.assertRaises(SystemExit) as e:
            probe.main(["--harness", "muse", "--model", "m", "--label", "MC1", "--out", self.repo, "--replicas", "0"])
        self.assertNotIn(value, str(e.exception.code))
        self.assertNotIn(self.user, str(e.exception.code))


class ChecklistScan(unittest.TestCase):
    """The RUN checklist's scan reads no proxy or pi file, finds the Muse key by the night's fingerprint, and
    reads the console logs."""

    def test_no_proxy_file_is_opened_and_the_fingerprint_is_found_in_a_console_log(self):
        with tempfile.TemporaryDirectory() as t:
            config = os.path.join(t, "provimux.conf")
            write(config, "api-keys: [x]\n", 0o000)  # unreadable: the review denied it
            value = "synthetic-muse-key-0123456789"
            import scan_secrets
            fp = os.path.join(t, "fingerprints.json")
            scan_secrets.remember(value, "META_API_KEY", path=fp)
            root = os.path.join(t, "repo")
            subprocess.run(["git", "init", "-q", root], check=True)
            write(os.path.join(root, ".gitignore"), "results/**/logs/\n")
            write(os.path.join(root, "results", "own-clients-x", "MC1.jsonl"), '{"event": "done"}\n')
            env = no_sources(t, SCAN_CONFIG=config, SCAN_CLIENT_KEYS=config, SCAN_FINGERPRINTS=fp)
            for args in (["--own-clients", "--git", root], ["--own-clients", os.path.join(root, "results")]):
                r = subprocess.run([sys.executable, SCAN, *args], env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, (args, r.stdout, r.stderr))
            write(os.path.join(root, "results", "own-clients-x", "logs", "MC1.log"), "diagnostic " + value + "\n")
            r = subprocess.run([sys.executable, SCAN, "--own-clients", os.path.join(root, "results")], env=env,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("MC1.log", r.stdout)
            self.assertNotIn(value, r.stdout)

    def test_the_run_document_names_the_scan(self):
        with open(os.path.join(ROOT, "docs", "own-clients-RUN.md")) as f:
            text = f.read()
        self.assertTrue("scan_secrets.py --own-clients" in text)
        self.assertFalse("python3 harness/scan_secrets.py --git .` ends" in text)


class PublicErrorsAreKinds(Owner):
    """A public result carries no client error text at all, only its kind from a closed list; the detail goes to
    the console log only, redacted whole before any clipping."""

    VALUE = "synthetic.review." + "0123456789abcdef"  # 33 characters, as the review's
    EXTERNAL = "/Volumes/FixtureOwnerDrive/PrivateCustomer/Diagnostics/muse.log"

    def run_probe(self, variant):
        self.client_home()
        out = os.path.join(self.repo, "results", variant)

        def reader(argv, **kw):
            if "--version" in argv:
                return 0, "fixture v1", ""
            if variant == "private-path":
                return 1, "", "fixture could not load " + self.EXTERNAL
            padding = (" detail" * 120)[:600 - len(self.VALUE) + 1 - len("\nexit 1")]  # the review's clipping limit
            return 1, "", "fixture key " + self.VALUE + padding
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"META_API_KEY": self.VALUE}), mock.patch.object(C, "_run", side_effect=reader), \
                mock.patch.object(probe.Clock, "sleep", lambda s, n: None), redirect_stdout(io.StringIO()), \
                redirect_stderr(err):
            probe.main(["--harness", "muse", "--model", "muse-wonder-1.0", "--label", "S4", "--out", out,
                        "--replicas", "0"])
        with open(os.path.join(out, "S4.jsonl")) as f:
            return f.read(), err.getvalue()

    def assert_clean(self, text):
        for n in range(8, len(self.VALUE) + 1):  # no fragment of the key of 8 characters or more, anywhere
            for i in range(0, len(self.VALUE) - n + 1):
                self.assertNotIn(self.VALUE[i:i + n], text)
        self.assertNotIn("/Volumes/", text)
        self.assertNotIn("PrivateCustomer", text)

    def test_the_review_s_two_cases(self):
        for variant in ("key-at-limit", "private-path"):
            with self.subTest(variant=variant):
                public, console = self.run_probe(variant)
                self.assert_clean(public)
                events = [json.loads(x) for x in public.splitlines()]
                retries = [e for e in events if e["event"] == "retry"]
                self.assertEqual(len(retries), 3)
                for e in events:
                    self.assertNotIn("error", e)
                    if "error_kind" in e:
                        self.assertIn(e["error_kind"], C.ERROR_KINDS)
                self.assertEqual({e["error_kind"] for e in retries}, {"exit-nonzero"})
                for n in range(8, len(self.VALUE) + 1):  # the console's detail: redacted whole, then clipped
                    for i in range(0, len(self.VALUE) - n + 1):
                        self.assertNotIn(self.VALUE[i:i + n], console)
                self.assertIn("detail:", console)

    def test_a_version_diagnostic_at_the_clipping_limit(self):
        env = {"META_API_KEY": self.VALUE}
        tail = "x" * (300 - len(self.VALUE) + 1)

        def run(argv, **kw):
            return 1, "", "fixture " + self.VALUE + tail
        with self.assertRaises(C.ClientError) as e:
            C.Muse("m").version(env, run=run)
        self.assert_clean(str(e.exception))
        self.assertEqual(e.exception.kind, "exit-nonzero")


class OwnersPartOfTheRunDocument(unittest.TestCase):
    """The owner's part is step 1, two logins (Codex, Devin), no Muse key, the report."""

    def test_the_owner_part(self):
        with open(os.path.join(ROOT, "docs", "own-clients-RUN.md")) as f:
            text = f.read()
        owner = text.split("## The night", 1)[0]
        self.assertTrue("login codex" in owner and "login devin" in owner)
        self.assertFalse("login claude" in owner or "META_API_KEY" in owner or "security add-generic-password" in owner)
        self.assertTrue("**2. The two logins**" in owner)
        self.assertTrue("Up to about 870 Devin sessions" in owner)  # the fifth review's wording


class DevinStatusSaysLoggedIn(unittest.TestCase):
    """Devin's status must say it is logged in; an exit code of 0 alone is never a login (owner.log:16)."""

    def test_the_review_s_status_replies(self):
        devin = C.Devin("m")
        for code, reply, ok in ((0, "", False), (0, "Not logged in", False),
                                (0, "Not logged in. Run `devin auth login`", False),
                                (0, "Logged in with an API key", False), (0, "Logged in with provided API key.", False),
                                (0, "Logged in (via WINDSURF_API_KEY)", False), (1, "Logged in", False),
                                (0, "Logged out successfully", False), (0, "Logged in", True), (0, "Logged in.", True),
                                (0, "Logged in as someone", True)):
            with self.subTest(code=code, reply=reply):
                self.assertEqual(C.login_ok(devin, code, reply, "") is None, ok)


class KeychainAndSessionNotes(unittest.TestCase):
    """The RUN document: what the Keychain report shows (not that no key was written), and Devin's session count."""

    def test_the_two_notes(self):
        with open(os.path.join(ROOT, "docs", "own-clients-RUN.md")) as f:
            text = " ".join(f.read().split())
        self.assertIn("Up to about 870 Devin sessions", text)
        self.assertIn("fewer if a control misses", text)
        self.assertNotIn("823", text)
        self.assertIn("It cannot prove that no key was written", text)
        self.assertNotIn("No key goes in the Keychain", text)
        self.assertNotIn("Nothing of the night's should appear in your Keychain", text)


class DevinStatusNamesNoKey(unittest.TestCase):
    """Terminal styling removed before matching; only a positive `Logged in` line, and no mention of an API, a
    token or a key anywhere (status-variants.log)."""

    def test_the_review_s_replies(self):
        devin = C.Devin("m")
        for out, err, ok in (("Logged in (via API token)", "", False), ("Logged in (via \x1b[1mAPI\x1b[0m key)", "", False),
                             ("\x1b[1mLogged in\x1b[0m (via \x1b[2mtoken\x1b[0m)", "", False),
                             ("Logged in (via AP\x1b[0mI k\x1b[0mey)", "", False),
                             ("Logged in as fixture", "You are no longer logged in.", False),
                             ("Logged in as fixture", "You are now signed out.", False),
                             ("Logged in as fixture", "Not logged in", False), ("", "", False),
                             ("Logged in (via WINDSURF_API_KEY)", "", False), ("Logged in with an api_key", "", False),
                             ("\x1b[32mLogged in\x1b[0m", "", True), ("Logged in as fixture", "", True),
                             ("Logged in (via browser)", "", True)):
            with self.subTest(out=out, err=err):
                self.assertEqual(C.login_ok(devin, 0, out, err) is None, ok, C.login_ok(devin, 0, out, err))

    def test_both_entry_points_use_it(self):
        # The owner's login and every run's preflight read the status through login_status -> login_ok.
        devin = C.Devin("m")
        run = lambda argv, **kw: (0, "Logged in (via API token)", "")  # noqa: E731
        with tempfile.TemporaryDirectory() as t, mock.patch.object(C, "CONFINED", False):
            self.assertIn("an API, a token, a key", C.login_status(devin, t, env={"HOME": t, "TMPDIR": t}, run=run))


class NoClientVersionInPublic(CodexNight):
    """No client version in any public result: the console log and a private record (600, under <client-home>)
    only; the builder publishes none for an own client. The review's warning-first versions (variants.log:11)."""

    VERSION = "WARNING: workspace at 10.23.45.67 uses schema 2.4\ncodex-cli 0.171.0"

    def test_the_review_s_variants_never_reach_a_public_file(self):
        path, text, events, row = self.run_case("matching-evidence")
        self.assertNotIn("client_version", events[0])
        for word in ("10.23.45.67", "2.4", "0.171.0", "WARNING", "workspace"):
            self.assertNotIn(word, text)
        self.assertIn("detail: client version: WARNING: workspace at 10.23.45.67", self.console)
        base = os.environ["GROUNDTRUTH_CLIENT_HOME"]
        folder = os.path.join(base, probe.PRIVATE_RUNS)
        records = os.listdir(folder)
        self.assertEqual(len(records), 1)
        self.assertEqual(stat.S_IMODE(os.lstat(folder).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(folder, records[0])).st_mode), 0o600)
        with open(os.path.join(folder, records[0])) as f:
            self.assertIn("10.23.45.67", json.load(f)["client_version"])
        self.assertNotIn("client_version", build_in_night(events))

    def test_the_builder_publishes_no_version_and_the_smoke_check_refuses_one(self):
        with open(os.path.join(SAVED, "CX6-old-context-after-complete.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        for r in rows:
            if r["event"] == "check":
                r["usage"]["model_evidence"] = "own-turn"
                if isinstance(r.get("usage"), dict) and "model" in r["usage"]:  # the ninth review's public form
                    r["usage"]["model_matches"] = r["usage"].pop("model") == MODEL
        rows.insert(-1, {"event": "model-scan", "final": True, "other_models": 0, "unreadable": False})
        rows[0]["client_version"] = "0.171.0"
        self.assertNotIn("client_version", build_in_night(rows))
        self.assertFalse(hasattr(B, "VERSION_TOKEN") or hasattr(C, "VERSION_TOKEN"))


class AuditBeforeTheBuild(unittest.TestCase):
    """No own-client run of the new design is built before its night's AUDIT.md, with the fixed first line."""

    def rows(self):
        with open(os.path.join(SAVED, "CX6-old-context-after-complete.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        for r in rows:
            if r["event"] == "check":
                r["usage"]["model_evidence"] = "own-turn"
                if isinstance(r.get("usage"), dict) and "model" in r["usage"]:  # the ninth review's public form
                    r["usage"]["model_matches"] = r["usage"].pop("model") == MODEL
        rows.insert(-1, {"event": "model-scan", "final": True, "other_models": 0, "unreadable": False})
        return rows

    def test_the_gate(self):
        rows = self.rows()
        self.assertEqual(build_in_night(rows)["model"], MODEL)
        with self.assertRaisesRegex(SystemExit, "no AUDIT.md"):
            build_in_night(rows, audit=False)
        with tempfile.TemporaryDirectory() as root:
            for folder, first in ((NIGHT, "# Own-client night audit: pending"),
                                  (NIGHT, "fixture\n" + B.AUDIT_FIRST_LINE), ("results/elsewhere", B.AUDIT_FIRST_LINE)):
                with self.subTest(folder=folder, first=first):
                    write(os.path.join(root, folder, "AUDIT.md"), first + "\n")
                    write(os.path.join(root, folder, "CX6.jsonl"), "".join(json.dumps(r) + "\n" for r in rows))
                    with mock.patch.object(B, "ROOT", root), self.assertRaises(SystemExit):
                        build(folder + "/CX6.jsonl")

    def test_the_tracked_artifact_is_unchanged(self):
        r = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "build_observed.py"), "--check"],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_run_document_has_the_audit(self):
        with open(os.path.join(ROOT, "docs", "own-clients-RUN.md")) as f:
            text = f.read()
        morning = text.split("## The morning", 1)[1]
        self.assertLess(morning.index("The audit, before anything is built"), morning.index("The build"))
        self.assertIn("### The audit checklist", morning)
        self.assertIn(f"`{B.AUDIT_FIRST_LINE}`", morning)
        for item in ("The raw results", "Codex's session files, for reroutes", "for anything private"):
            self.assertIn(item, morning)


class RetryWording(unittest.TestCase):
    def test_the_retry_wording(self):
        with open(os.path.join(ROOT, "docs", "own-clients-RUN.md")) as f:
            text = " ".join(f.read().split())
        self.assertIn("up to one extra session per priming retry", text)


class DevinStatusAcceptedLines(unittest.TestCase):
    """Every control character removed (C0, C1, escape sequences of both); no `api`, `token`, `key`, `pat` (a word)
    or `personal access`; only the accepted whole lines; any other reply refused and shown (status-profile.log:5)."""

    def test_the_review_s_replies_and_the_accepted_lines(self):
        devin = C.Devin("m")
        for out, ok in (("Logged in (via PAT)", False), ("Logged in (via to\u009b0mken)", False),
                        ("Logged in (via to\x9b0mken)", False), ("Logged in (via pat)", False),
                        ("Logged in (via personal access)", False), ("Logged in (via Personal  Access token)", False),
                        ("Logged in (via sso)", False), ("Logged in (via Browser)", False),
                        ("Logged in as two words", False), ("Logged in\nOrganisation: x", False),
                        ("Logged in (via \x1b]8;;http://x/token\x07web\x1b]8;;\x07)", False), ("", False),
                        ("Logged in", True), ("Logged in.", True), ("Logged in as fixture", True),
                        ("Logged in (via browser)", True), ("Logged in (via web)", True), ("Logged in (via oauth)", True),
                        ("\x1b[1mLogged in\x1b[0m", True), ("\u009b1mLogged in\u009b0m as fixture", True),
                        ("Logged in as patron", True)):
            with self.subTest(out=out):
                why = C.login_ok(devin, 0, out, "")
                self.assertEqual(why is None, ok, why)
        why = C.login_ok(devin, 0, "Logged in (via sso)\nWorkspace fixture", "")
        self.assertIn('"Logged in (via sso)\\nWorkspace fixture"', why)  # shown to the owner as it reads

    def test_bytes_that_are_not_text_are_refused(self):
        def run(argv, **kw):
            raise UnicodeDecodeError("utf-8", b"\x9b", 0, 1, "invalid start byte")
        with tempfile.TemporaryDirectory() as t, mock.patch.object(C, "CONFINED", False):
            self.assertIn("not text", C.login_status(C.Devin("m"), t, env={"HOME": t, "TMPDIR": t}, run=run))


class UnauditedNightStaysPrivate(unittest.TestCase):
    """Nothing of an unaudited night is published or committed: no link under results/own-clients-*, the night
    read from where the file lies, whatever its timestamp, its `excluded` entries too, and the commit hook
    (audit.log:6, raw-staging.log)."""

    def rows(self, at="2026-11-23T01:00:00+00:00"):
        with open(os.path.join(SAVED, "CX6-old-context-after-complete.jsonl")) as f:
            rows = [json.loads(x) for x in f]
        for r in rows:
            if r["event"] == "check":
                r["usage"]["model_evidence"] = "own-turn"
                if isinstance(r.get("usage"), dict) and "model" in r["usage"]:  # the ninth review's public form
                    r["usage"]["model_matches"] = r["usage"].pop("model") == MODEL
        rows.insert(-1, {"event": "model-scan", "final": True, "other_models": 0, "unreadable": False})
        rows[0]["at"] = at
        return rows

    def tree(self, root, rows, audited=()):
        for night_date in audited:
            write(os.path.join(root, "results", f"own-clients-{night_date}", "AUDIT.md"), B.AUDIT_FIRST_LINE + "\n")
        write(os.path.join(root, "results", "own-clients-2026-11-23", "CX6.jsonl"),
              "".join(json.dumps(r) + "\n" for r in rows))

    def build(self, root, path, excluded=()):
        with mock.patch.object(B, "ROOT", root):
            return B.build_cache({"runs": [{"id": "own-clients-2026-11-23/CX6", "route": "codex-subscription",
                                            "file": path, "model": MODEL}]}) if path else B.build_excluded(
                {"excluded": list(excluded)})

    def test_a_link_from_an_audited_night(self):
        with tempfile.TemporaryDirectory() as root:
            self.tree(root, self.rows(), audited=("2026-11-22",))
            os.symlink(os.path.join(root, "results", "own-clients-2026-11-23", "CX6.jsonl"),
                       os.path.join(root, "results", "own-clients-2026-11-22", "CX6.jsonl"))
            with self.assertRaisesRegex(SystemExit, "symbolic link"):
                self.build(root, "results/own-clients-2026-11-22/CX6.jsonl")
            self.assertTrue(any("symbolic link" in p for p in B.audit_gate(root)))

    def test_any_link_under_a_night_stops_the_build(self):
        with tempfile.TemporaryDirectory() as root:
            self.tree(root, self.rows(), audited=("2026-11-23",))
            self.assertEqual(self.build(root, "results/own-clients-2026-11-23/CX6.jsonl")[0]["model"], MODEL)
            os.symlink("/tmp", os.path.join(root, "results", "own-clients-2026-11-23", "elsewhere"))
            with self.assertRaisesRegex(SystemExit, "symbolic link"):
                self.build(root, "results/own-clients-2026-11-23/CX6.jsonl")

    def test_an_older_timestamp_in_the_night_s_folder(self):
        with tempfile.TemporaryDirectory() as root:
            self.tree(root, self.rows(at="2026-11-21T23:58:59+00:00"))
            with self.assertRaisesRegex(SystemExit, "no AUDIT.md"):
                self.build(root, "results/own-clients-2026-11-23/CX6.jsonl")

    def test_an_excluded_entry_of_an_unaudited_night(self):
        with tempfile.TemporaryDirectory() as root:
            self.tree(root, self.rows())
            entry = {"id": "own-clients-2026-11-23/CX6", "reason": "Control was cold."}
            with self.assertRaisesRegex(SystemExit, "no AUDIT.md"):
                self.build(root, None, [entry])
            write(os.path.join(root, "results", "own-clients-2026-11-23", "AUDIT.md"), B.AUDIT_FIRST_LINE + "\n")
            self.assertEqual(self.build(root, None, [entry]), [entry])
            self.assertEqual(self.build(root, None, [{"id": "cpa-8.0.53/C2", "reason": "x"}]),
                             [{"id": "cpa-8.0.53/C2", "reason": "x"}])

    def test_the_commit_hook_refuses_a_raw_file_before_the_audit(self):
        # raw-staging.log: a disposable clone of the branch with this tree's hook and code; a night's raw JSONL staged
        # alone, then with its AUDIT.md.
        with tempfile.TemporaryDirectory() as t:
            clone = os.path.join(t, "clone")
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            subprocess.run(["git", "clone", "-q", ROOT, clone], check=True, env=env)
            for rel in ("scripts/pre-commit", "scripts/build_observed.py", "harness/scan_secrets.py",
                        "harness/clients.py", "harness/clients_answers.py", "harness/clients_isolation.py",
                        "harness/observed_proof.py", "harness/observed_readers.py", "harness/documented_ages.py",
                        "harness/google_c2.py", "harness/parity_c3.py", "harness/spend_cap.py"):
                shutil.copyfile(os.path.join(ROOT, rel), os.path.join(clone, rel))
            nothing = os.path.join(t, "nothing")
            env.update(SCAN_CLIENT_KEYS=nothing, SCAN_KEYS_FILE=nothing, SCAN_CONFIG=nothing,
                       SCAN_LOGINS=nothing + "/*.json", SCAN_FINGERPRINTS=nothing)
            git = lambda *a: subprocess.run(["git", *a], cwd=clone, env=env, check=True)  # noqa: E731
            git("add", "-A")
            git("-c", "user.name=t", "-c", "user.email=t" + "@" + "example.invalid", "commit", "-q", "--no-verify", "--allow-empty", "-m", "code")
            # A night no real one can have: the clone carries the published, audited nights of the repository.
            write(os.path.join(clone, "results", "own-clients-2099-01-01", "CX6.jsonl"), '{"event": "done"}\n')
            git("add", "results/own-clients-2099-01-01/CX6.jsonl")
            hook = lambda: subprocess.run(["bash", "scripts/pre-commit"], cwd=clone, env=env,  # noqa: E731
                                          capture_output=True, text=True)
            r = hook()
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("audit gate: refused", r.stderr)
            write(os.path.join(clone, "results", "own-clients-2099-01-01", "AUDIT.md"), "# Pending audit\n")
            git("add", "results/own-clients-2099-01-01/AUDIT.md")
            self.assertNotEqual(hook().returncode, 0)
            write(os.path.join(clone, "results", "own-clients-2099-01-01", "AUDIT.md"), B.AUDIT_FIRST_LINE + "\n")
            git("add", "results/own-clients-2099-01-01/AUDIT.md")
            r = hook()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class PublicLinesByAllowlist(CodexNight):
    """Every public line is written by one allowlist (probe.Public): listed keys; numbers and booleans; strings of
    a fixed set or of the run's own plan. The client- or vendor-reported model is `model_matches`
    (model-fixtures/current-turn-same-label/.../CX6.jsonl:9 had copied it into check-invalid.usage.model)."""

    KEY = "sk-" + "t345syntheticCanary1234567890"
    VALUES = (KEY, KEY.lower(), "internal-project-label", "19.28.3746", "nested/model/diagnostic",
              "/Volumes/FixtureData/test-campaign/" + "codex" + "-cli", "MixedCase-FixTure-Label")

    def assert_public(self, text, values):
        lines = [json.loads(x) for x in text.splitlines()]
        start = lines[0]
        self.assertEqual(start["event"], "start")
        ages = start["ages"].split(",")
        ok = allowed_strings(ages)
        keys = set(getattr(probe, "FIELDS", {})) | set(getattr(probe, "USAGE", {})) | {"at"}

        def walk(v, key, where):
            if isinstance(v, dict):
                for k, x in v.items():
                    self.assertIn(k, keys, where)
                    walk(x, k, where)
            elif isinstance(v, str):
                if key == "at":
                    self.assertRegex(v, TIME)
                else:
                    self.assertIn(v, ok, f"{where}: {key}")
            else:
                self.assertIn(type(v), (int, float, bool), f"{where}: {key}")
        for n, ev in enumerate(lines[1:], 2):
            walk(ev, None, f"line {n}")
        low = text.lower()
        for v in values:
            self.assertNotIn(v.lower(), low)

    def replay(self, placement, values):
        """The review's model-replay.py: the fixture value in the baseline's diagnostic records (`baseline`), or as
        the measured turn's own `turn_context.model` (`own-turn`, in place of the other model), or none (`clean`)."""
        self.PRIVATE = values
        variant = {"baseline": "private-strings", "own-turn": "other-model", "clean": "matching-evidence"}[placement]
        # Each replay its own results file and session files, as the review's were.
        shutil.rmtree(os.path.join(self.repo, "results", variant), True)
        shutil.rmtree(os.path.join(os.environ.get("GROUNDTRUTH_CLIENT_HOME", "/nonexistent"), "codex-cli", "sessions"),
                      True)
        real = json.dumps

        def records(obj, *a, **kw):
            if placement == "own-turn" and isinstance(obj, dict) and obj.get("type") == "turn_context" \
                    and obj["payload"].get("model") == "gpt-6-astra":
                obj = {**obj, "payload": {**obj["payload"], "model": values[0]}}
            return real(obj, *a, **kw)
        with mock.patch.object(json, "dumps", side_effect=records):
            return self.run_case(variant)

    def test_every_variant_of_the_review(self):
        cases = [("previous-baseline", "baseline", self.VALUES[:5]),
                 ("case-and-duplicate", "baseline", self.VALUES + (self.VALUES[2],))]
        cases += [(f"current-turn-{v}", "own-turn", (v,)) for v in self.VALUES]
        for name, placement, values in cases:
            with self.subTest(case=name):
                path, text, events, row = self.replay(placement, values)
                self.assert_public(text, values)
                if placement == "own-turn":
                    # other-model; or no-model, for a value the redaction already takes for a key
                    self.assertEqual(row["event"], "check-invalid")
                    self.assertIn(row["reason"], ("other-model", "no-model"))
                    self.assertIsNot(row["usage"].get("model_matches"), True)
                    if row["reason"] == "other-model":
                        self.assertIs(row["usage"]["model_matches"], False)
                        self.assertIn(values[0], self.console)  # kept, privately, for the audit
                with self.assertRaises(SystemExit):
                    build_in_night(events)

    def test_a_clean_run_is_published_from_model_matches(self):
        path, text, events, row = self.replay("clean", ())
        self.assert_public(text, ())
        self.assertEqual((row["event"], row["usage"]["model_matches"]), ("check", True))
        self.assertEqual(build_in_night(events)["model"], MODEL)

    def test_the_writer_itself(self):
        with tempfile.TemporaryDirectory() as t:
            path, kept = os.path.join(t, "X.jsonl"), []
            plan = {"event": "start", "harness": "codex", "model": MODEL, "ages": "2.5m,5m"}
            w = probe.Public(path, plan, private=kept.append, now=lambda: "2026-11-23T01:00:00+00:00")
            plan["model"] = "changed after the writer was made"
            w.line({"event": "start", "client_version": "codex-cli 9", "model": "x"})
            hostile = {"event": "check-invalid", "age": "2.5m", "ageSec": "150", "late": 1, "warm": True,
                       "reason": "other-model", "error_kind": "sk-abc", "handle": "thread-uuid", "session": 3,
                       "note": "free text", "usage": {"total": 1, "calls": True, "model": "internal-project-label",
                                                      "model_issue": "other-model", "model_evidence": "/x",
                                                      "raw": {"total": 2, "cached": "3", "extra": 4}},
                       "prime": {"model": MODEL.upper(), "total": 5}}
            w.line(hostile)
            w.line({"event": "whatever", "reason": "quota"})
            w.line({"event": "check", "age": "3h", "usage": {"model": MODEL}})
            with open(path) as f:
                lines = [json.loads(x) for x in f]
        self.assertEqual(lines[0], {"event": "start", "harness": "codex", "model": MODEL, "ages": "2.5m,5m",
                                    "at": "2026-11-23T01:00:00+00:00"})
        self.assertEqual(lines[1], {"event": "check-invalid", "age": "2.5m", "warm": True, "reason": "other-model",
                                    "session": 3, "usage": {"total": 1, "model_matches": False,
                                                            "model_issue": "other-model", "raw": {"total": 2}},
                                    "prime": {"model_matches": False, "total": 5}, "at": "2026-11-23T01:00:00+00:00"})
        self.assertEqual(lines[2], {"event": "check", "usage": {"model_matches": True},
                                    "at": "2026-11-23T01:00:00+00:00"})  # an unknown event: not written; `3h`: no age
        self.assertEqual(len(lines), 3)
        dropped = "\n".join(kept)
        for v in ("thread-uuid", "free text", "internal-project-label", "sk-abc", "'150'", "whatever"):
            self.assertIn(v, dropped)

    def test_a_devin_model_matches_with_its_own_suffixes(self):
        with tempfile.TemporaryDirectory() as t:
            w = probe.Public(os.path.join(t, "D.jsonl"), {"harness": "devin", "model": "glm-5-3-low", "ages": "2.5m"})
            for reported, matches in (("glm-5-3-low", True), ("GLM-5-3-LOW", True), ("glm-5-3-low-20261001", True),
                                      ("glm-5-3", False), ("glm-5-4-low", False), ("internal-project-label", False)):
                with self.subTest(reported=reported):
                    self.assertEqual(w.clean({"usage": {"model": reported}}, probe.FIELDS, "x"),
                                     {"usage": {"model_matches": matches}})

    def test_the_builder_wants_model_matches(self):
        path, text, events, row = self.replay("clean", ())
        last = max(i for i, r in enumerate(events) if r["event"] == "check")
        for change, message in (({"model_matches": False}, "model_matches"), ({"model_matches": None}, "model_matches"),
                                ({"model": MODEL}, "client-reported model text")):
            with self.subTest(change=change):
                rows = [dict(r, usage=dict(r["usage"], **change)) if i == last else r for i, r in enumerate(events)]
                with self.assertRaisesRegex(SystemExit, message):
                    build_in_night(rows)

    def test_one_writer(self):
        # The probe opens its public file in one place: Public.line.
        with open(os.path.join(ROOT, "harness", "probe.py")) as f:
            source = f.read()
        self.assertEqual(source.count('open(self.path, "a")'), 1)
        self.assertNotIn('open(path, "a")', source)
        self.assertFalse(hasattr(C, "handle_text"))

    def test_the_audit_checklist_reads_the_new_fields(self):
        with open(os.path.join(ROOT, "docs", "own-clients-RUN.md")) as f:
            run = f.read()
        self.assertIn('"model_matches": true', run)
        self.assertNotIn("usage.model`", run)
        self.assertIn("detail: session", run)


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
