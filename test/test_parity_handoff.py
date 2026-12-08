"""Cache parity P3 (docs/cache-parity.md, section 8): the credential hand-off of Codex, Claude and Devin, and
`night.py login claude`. No network but 127.0.0.1, no model, no provider, no real login: made-up logins in a made-up
<client-home>, stand-in `pi` and `provimux` executables (test/standin_tools.py), a stand-in provider.

The design's tests: the scratch credential never holds a refresh token (a test reads the file the code writes); it is
gone after `gateway-down`, also after a crash; no token in any log line (the secret scan over a full stand-in window).
And the chief's: `gateway-down` also removes the window's own login lock when the process that took it is gone.
"""
import argparse
import base64
import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, HERE)
import handoff as H  # noqa: E402
import night  # noqa: E402
import parity as W  # noqa: E402
import standin_tools as T  # noqa: E402
from standin_upstream import StandInUpstream  # noqa: E402
from test_parity import VirtualClock  # noqa: E402
import mac_rule  # noqa: E402

PARITY = os.path.join(ROOT, "harness", "parity.py")
SCAN = os.path.join(ROOT, "harness", "scan_secrets.py")


def b64(o):
    return base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")


def fake_jwt(exp, account="acct-planted-0123456789abcdef"):
    return ".".join([b64({"alg": "RS256", "typ": "JWT"}),
                     b64({"exp": int(exp), "https://api.openai.com/auth": {"chatgpt_account_id": account,
                                                                           "chatgpt_plan_type": "pro"}}),
                     "c2lnbmF0dXJlLXBsYW50ZWQtZm9yLXRoZS10ZXN0LTAxMjM0NTY3ODk"])


PLANTED = {
    "codex_refresh": "rt_PLANTED-CODEX-REFRESH-0123456789abcdef",
    "codex_id": fake_jwt(time.time() + 3600, "acct-id-token-planted"),
    # built at run time: a token's shape written out would stop the commit hook's scan, rightly
    "claude_access": "sk-" + "ant-oat01-PLANTED-CLAUDE-ACCESS-0123456789abcdefghijkl",
    "claude_refresh": "sk-" + "ant-ort01-PLANTED-CLAUDE-REFRESH-0123456789abcdefghij",
    "devin_token": "devin-session-token$PLANTED-DEVIN-SESSION-0123456789abcdef",
}


def make_client_home(tmp, exp=None):
    """A <client-home> with the three own clients' logins, as their logins write them (mode 600, folders 700)."""
    g = os.path.join(tmp, "client-home")
    exp = exp or time.time() + 10 * 86400
    access = fake_jwt(exp)
    for d in ("codex-cli", "claude-code", "devin-cli/data/devin"):
        os.makedirs(os.path.join(g, d), mode=0o700, exist_ok=True)
    os.chmod(g, 0o700)
    files = {
        "codex-cli/auth.json": json.dumps({"OPENAI_API_KEY": None, "tokens": {
            "access_token": access, "refresh_token": PLANTED["codex_refresh"], "id_token": PLANTED["codex_id"],
            "account_id": "acct-planted-0123456789abcdef"}, "last_refresh": "2026-11-29T00:00:00Z"}),
        # the owner's `claude setup-token` token, alone (the owner's decision of 2026-11-29)
        "claude-code/oauth-token": PLANTED["claude_access"],
        "devin-cli/data/devin/credentials.toml": f'windsurf_api_key = "{PLANTED["devin_token"]}"\n'
                                                  'api_server_url = "https://server.example.invalid"\n',
    }
    for rel, text in files.items():
        path = os.path.join(g, rel)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o600)
    return g, access


def all_text(folder):
    out = []
    for d, _, files in os.walk(folder):
        for f in files:
            try:
                out.append((os.path.join(d, f), open(os.path.join(d, f), errors="replace").read()))
            except OSError:
                pass
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-p3-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.g, self.access = make_client_home(self.tmp)


class TestNoRefreshToken(Base):
    """The scratch credential never holds a refresh token: the file the code writes, read back by the test."""

    def test_the_file_the_code_writes_for_each_login(self):
        expect = {"codex-subscription": ("codex", self.access), "claude-subscription": ("claude", PLANTED["claude_access"]),
                  "devin": ("devin", PLANTED["devin_token"])}
        for route, (kind, access) in expect.items():
            with self.subTest(route=route):
                folder = os.path.join(self.tmp, f"auths-{kind}")
                os.makedirs(folder, mode=0o700)
                login = H.read_login(route, self.g)
                self.assertNotIn(access, repr(login))               # the token is never shown
                path = H.gateway_credential(login, folder)
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                text = open(path).read()
                rec = json.loads(text)
                self.assertEqual(rec["type"], kind)
                for k in ("refresh_token", "refreshToken", "refresh"):
                    self.assertFalse(rec.get(k), k)                 # empty, or not there at all (Devin)
                for planted in (PLANTED["codex_refresh"], PLANTED["claude_refresh"], PLANTED["codex_id"]):
                    self.assertNotIn(planted, text)                 # neither the refresh token nor the id token
                self.assertIn(access, text)                         # the access token only
                if kind != "devin":
                    self.assertEqual(H.pi_env(login), {"GT_KEY": access})
                    # Codex's token says when it ends; the setup-token token does not (Anthropic gives a year)
                    self.assertEqual(bool(rec["expired"]), kind == "codex")

    def test_through_the_gateway_s_own_start(self):
        """Gateway.up writes the hand-off's file in its auth folder; the stand-in gateway reads it and says whether a
        refresh token was there (it never was)."""
        up = StandInUpstream()
        self.addCleanup(up.close)
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), up.url)
        login = H.read_login("claude-subscription", self.g)
        scratch = os.path.join(self.tmp, "w")
        os.makedirs(scratch, mode=0o700)
        with mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"]}):
            g = W.Gateway(scratch, W.free_port(), credential=lambda folder: H.gateway_credential(login, folder),
                          wait_s=30)
            try:
                g.up()
                files = os.listdir(os.path.join(scratch, "pmx", "auths"))
                self.assertEqual(files, ["claude-parity.json"])
                cred = json.load(open(os.path.join(scratch, "pmx", "auths", files[0])))
                self.assertEqual(cred["refresh_token"], "")
            finally:
                g.down()
        console = open(os.path.join(scratch, "pmx", "console.log")).read()
        self.assertIn("refresh token present: False", console)
        self.assertEqual(os.listdir(os.path.join(scratch, "pmx", "auths")), [])

    def test_refusals(self):
        # a login file others can read is refused
        p = os.path.join(self.g, "codex-cli", "auth.json")
        os.chmod(p, 0o644)
        with self.assertRaisesRegex(SystemExit, "readable by others"):
            H.read_login("codex-subscription", self.g)
        os.chmod(p, 0o600)
        # a token that expires before the window ends is refused before anything is sent
        login = H.read_login("codex-subscription", self.g)
        with self.assertRaisesRegex(SystemExit, "expires in"):
            H.check_fresh(login, until=login.expires)
        with self.assertRaisesRegex(SystemExit, "expired"):
            H.check_fresh(login, until=0, now=login.expires + 1)
        H.check_fresh(login, until=time.time() + 3600)
        # no login file: the owner is told the one command that makes it
        shutil.rmtree(os.path.join(self.g, "claude-code"))
        with self.assertRaisesRegex(SystemExit, "night.py --date <today> login claude"):
            H.read_login("claude-subscription", self.g)
        # a refresh token never reaches the gateway's record, whatever the login holds
        bad = H.Login("codex-subscription", "codex", self.access, expires=time.time() + 9999)
        bad_rec = H.gateway_record(bad)
        self.assertEqual(bad_rec["refresh_token"], "")


class TestGoneAfterGatewayDown(Base):
    """The credential is gone after `gateway-down`, also after a crash; and the crashed window's login lock with it."""

    CHILD = r'''
import json, os, signal, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import handoff as H, parity as W
sys.path.insert(0, os.path.join(os.path.dirname(sys.argv[1]), "test"))
import mac_rule
mac_rule.allow()  # off macOS the rule passes, commands unwrapped: the gateway is a stand-in (test/mac_rule.py)
g, scratch, keep = sys.argv[2], sys.argv[3], sys.argv[4] == "keep"
lock = W.NightLock(g, "codex", time.time()).take(W.launcher_identity())
os.makedirs(scratch, mode=0o700)
W.record_window_lock(scratch, lock)
login = H.read_login("codex-subscription", g)
popen = lambda argv, **kw: subprocess.Popen(["sleep", "300"], start_new_session=True, stdout=kw.get("stdout"),
                                            stderr=subprocess.STDOUT)
W.Gateway(scratch, W.free_port(), credential=lambda f: H.gateway_credential(login, f), popen=popen,
          ready=lambda: True).up()
print("up", flush=True)
if keep:
    time.sleep(300)
os.kill(os.getpid(), signal.SIGKILL)       # a crash: no finally, no cleanup
'''

    def child(self, scratch, keep=False):
        env = dict(os.environ, GROUNDTRUTH_CLIENT_HOME=self.g)
        return subprocess.Popen([sys.executable, "-B", "-c", self.CHILD, os.path.join(ROOT, "harness"), self.g, scratch,
                                 "keep" if keep else "crash"], env=env, stdout=subprocess.PIPE, text=True)

    def lock_files(self):
        return [os.path.join(d, f) for d, _, fs in os.walk(self.g) for f in fs if d.endswith("launch")]

    def down(self, scratch):
        return subprocess.run([sys.executable, "-B", PARITY, "gateway-down", "--scratch", scratch],
                              capture_output=True, text=True, env=dict(os.environ, GROUNDTRUTH_CLIENT_HOME=self.g))

    def test_after_a_crash(self):
        scratch = os.path.join(self.g, "parity", "w-crash")
        p = self.child(scratch)
        self.assertEqual(p.stdout.readline().strip(), "up")
        p.wait(timeout=30)
        self.assertEqual(p.returncode, -signal.SIGKILL)
        auths = os.path.join(scratch, "pmx", "auths")
        self.assertEqual(os.listdir(auths), ["codex-parity.json"])        # left behind by the crash
        pid = int(open(os.path.join(scratch, "pmx", "pid")).read())
        os.kill(pid, 0)                                                     # the gateway's process too
        self.assertEqual(len(self.lock_files()), 1)                         # and the login lock
        r = self.down(scratch)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("login lock removed", r.stdout)
        self.assertEqual(os.listdir(auths), [])
        self.assertFalse(os.path.exists(os.path.join(scratch, "pmx", "client.key")))
        self.assertFalse(os.path.exists(os.path.join(scratch, "pmx", "config.yaml")))
        self.assertEqual(self.lock_files(), [])
        for _ in range(50):
            try:
                os.kill(pid, 0)
                time.sleep(0.1)
            except ProcessLookupError:
                break
        else:
            self.fail("the gateway's process is still alive")
        for name, text in all_text(scratch):
            self.assertNotIn(self.access, text, name)

    def test_a_lock_whose_process_is_alive_stays(self):
        scratch = os.path.join(self.g, "parity", "w-alive")
        p = self.child(scratch, keep=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "up")
            r = self.down(scratch)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("is alive: left in place", r.stdout)
            self.assertEqual(len(self.lock_files()), 1)
            self.assertEqual(os.listdir(os.path.join(scratch, "pmx", "auths")), [])   # the credential goes anyway
        finally:
            p.kill()
            p.wait()
        r = self.down(scratch)
        self.assertIn("login lock removed", r.stdout)
        self.assertEqual(self.lock_files(), [])

    def test_a_lock_that_is_not_the_window_s_stays(self):
        scratch = os.path.join(self.g, "parity", "w-other")
        os.makedirs(scratch)
        lock = os.path.join(self.g, "night-2099-01-01", "launch", "codex.json")
        os.makedirs(os.path.dirname(lock))
        with open(lock, "w") as f:
            json.dump({"launch_id": "a-night-of-its-own", "launcher_pid": 999999}, f)
        for named, why in (("night-2099-01-01/launch/codex.json", "not this window's"),
                           (lock, "not under <client-home>"), ("../../elsewhere.json", "not under <client-home>")):
            with open(os.path.join(scratch, W.WINDOW_FILE), "w") as f:
                json.dump({"lock": named, "launch_id": "parity-xyz"}, f)
            self.assertIn(why, W.release_window_lock(scratch, alive=lambda lock: False))
            self.assertTrue(os.path.exists(lock))


class TestFullStandInWindow(Base):
    """A whole window through `go`: Pi straight and through the scratch gateway, the hand-off of a Codex login, the
    copied settings, the upstream record (P4) and the gateway down; then the secret scan over everything the window
    left, with the login's every value known to it."""

    def test_no_token_in_any_log_line(self):
        clock = VirtualClock()
        up = StandInUpstream(clock=clock)
        self.addCleanup(up.close)
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), up.url, leak=True)
        plan = json.load(open(os.path.join(ROOT, "plan", "parity.json")))
        r = plan["routes"]["codex-subscription"]
        r.update(arms=["pi", "gw"], reference="pi", small_arms=[])
        r["meter"]["usage_url"] = up.url + "/backend-api/wham/usage"      # the fresh reading: the stand-in
        plan_path = os.path.join(self.tmp, "plan.json")
        with open(plan_path, "w") as f:
            json.dump(plan, f)
        live = os.path.join(self.tmp, "provimux.conf")
        with open(live, "w") as f:
            f.write('access:\n  api-keys:\n    - "PLANTED-LIVE-CLIENT-KEY-0123456789"\nmultimedia:\n'
                    '  disable-image-generation: false\nrequests:\n  payload:\n    default: []\n')
        args = argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no-round.lock"), rounds=4, small=False, smoke=False,
                                  port=0, live_config=live, extension=os.path.join(self.tmp, "pi-provimux"),
                                  cache_keeper=os.path.join(self.tmp, "pi-cache-keeper"),
                                  owner_settings=os.path.join(self.tmp, "absent.json"))
        pair = W.pair_plan(W.load_plan(plan_path), "codex-subscription", "gpt-6.2-sol")
        statuses = []

        def status_run(argv, env, cwd, stdin, timeout):
            statuses.append(argv)
            return 0, "Logged in using ChatGPT", ""
        said = []
        env = {"PATH": bin_ + os.pathsep + os.environ["PATH"], "GROUNDTRUTH_CLIENT_HOME": self.g}
        with mock.patch.dict(os.environ, env):
            code = W.go(pair, args, say=said.append, clock=clock, status_run=status_run)
        self.assertEqual(code, 0, said)
        # the own client's status ran first, in its folder (the hand-off reads the login only after it)
        self.assertIn(["codex", "login", "status"], [a[i:i + 3] for a in statuses for i in range(len(a))])
        wins = [d for d in os.listdir(os.path.join(self.g, "parity")) if os.path.isdir(os.path.join(self.g, "parity", d))]
        self.assertEqual(len(wins), 1)
        scratch = os.path.join(self.g, "parity", wins[0])
        raw = [json.loads(x) for x in open(os.path.join(scratch, "raw.jsonl"))]
        end = [x for x in raw if x["kind"] == "end"][0]
        self.assertEqual(end["reason"], "done")
        self.assertEqual(set(end["outcomes"]), {"counted"})
        # the window names the version of every client its arms ran, before its first round (Pi and the gateway's
        # arm: Pi, pi-provimux and Provimux), the numbers alone
        versions = [x for x in raw if x["kind"] == "versions"]
        self.assertEqual(versions, [{"kind": "versions", "versions": {
            "pi": T.STANDIN_PI, "pi_provimux": T.STANDIN_EXTENSIONS["pi-provimux"], "provimux": "8.1.8-pmx.4"}}])
        self.assertLess(raw.index(versions[0]), min(i for i, x in enumerate(raw) if x["kind"] == "request"))
        # the gateway is down: no credential, client key or configuration; its log stays, private (never deleted)
        pmx = os.path.join(scratch, "pmx")
        self.assertEqual(os.listdir(os.path.join(pmx, "auths")), [])
        for gone in ("client.key", "config.yaml", "pid"):
            self.assertFalse(os.path.exists(os.path.join(pmx, gone)), gone)
        self.assertTrue(os.listdir(os.path.join(pmx, "writable", "logs")))
        self.assertIn("refresh token present: False", open(os.path.join(pmx, "console.log")).read())
        upstream = [x for x in raw if x["kind"] == "upstream"][0]
        self.assertTrue(upstream["every_prime_and_check_has_its_row"])
        self.assertEqual(upstream["by_arm"]["gw"]["requests"], upstream["requests_made"]["gw"])
        self.assertGreaterEqual(upstream["requests_made"]["gw"], 3 + 4 * len(pair["ages_s"]) * 2)
        # the night lock the window took is released, the ledger written
        self.assertEqual([f for d, _, fs in os.walk(self.g) for f in fs if d.endswith("launch")], [])
        # no token, no planted value, in any file the window left (the stand-in Pi printed its token on stderr)
        tokens = [self.access, PLANTED["codex_refresh"], PLANTED["codex_id"], "PLANTED-LIVE-CLIENT-KEY-0123456789"]
        for name, text in all_text(scratch):
            for t in tokens:
                self.assertNotIn(t, text, name)
        # and the repository's own secret scan agrees, knowing every value of the login (as keys.env lines)
        with open(os.path.join(self.g, "keys.env"), "w") as f:
            f.write("".join(f"PLANTED_{i}={t}\n" for i, t in enumerate(tokens)))
        os.chmod(os.path.join(self.g, "keys.env"), 0o600)
        scan_env = {k: v for k, v in os.environ.items() if not k.startswith(("CONSENSFLOW_", "CF_"))}
        scan_env["GROUNDTRUTH_CLIENT_HOME"] = self.g
        r = subprocess.run([sys.executable, "-B", SCAN, "--own-clients", scratch], capture_output=True, text=True,
                           env=scan_env)
        # Private scratch logs intentionally retain raw provider IDs and meter headers before public projection;
        # no planted credential, token shape, email, home path, or state folder may appear anywhere in scratch.
        allowed = {"a raw provider identifier", "a quota or rate-limit header value", "a raw gateway account marker"}
        finding_lines = [ln for ln in r.stdout.splitlines() if ": " in ln and not ln.endswith("with findings")
                         and "files scanned against" not in ln]
        for ln in finding_lines:
            reasons = {part.strip() for part in ln.split(": ", 1)[1].split(",")}
            self.assertTrue(reasons <= allowed, ln)
        # the four planted values, and Claude Code's token file under <client-home> (the owner's setup-token token)
        self.assertIn("against 5 credentials:", r.stdout)


class TestLoginClaude(unittest.TestCase):
    """`night.py login claude` (5.4, the owner's decision of 2026-11-29): no browser login. It checks the owner's
    `claude setup-token` token in <client-home>/claude-code/oauth-token (mode 600) and Claude Code's status with it as
    CLAUDE_CODE_OAUTH_TOKEN; the date's snapshot first when there is none, the state folder made when there is none."""

    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="gt-parity-login-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.user = os.path.join(tmp, "person")
        self.g = os.path.join(self.user, "groundtruth-clients")
        for d in (self.g, os.path.join(self.g, "codex-cli"), os.path.join(self.g, "devin-cli")):
            os.makedirs(d, mode=0o700)
            os.chmod(d, 0o700)
        self.token = os.path.join(self.g, "claude-code", "oauth-token")
        for p in (mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": self.g, "HOME": self.user}),
                  mock.patch.object(night, "hook_problem", return_value=None),
                  mock.patch.object(night.C, "CONFINED", False)):
            p.start()
            self.addCleanup(p.stop)

    def login(self, status=None):
        lines, envs = [], []

        def status_run(argv, env, cwd, stdin, timeout):
            envs.append(env)
            self.assertEqual(argv[-4:], ["claude", "auth", "status", "--json"])
            return 0, status or '{"loggedIn": true, "authMethod": "oauth_token", "apiProvider": "firstParty"}', ""
        night.login("claude", "2099-02-01", run=lambda *a, **k: self.fail("a login was run"), out=lines.append,
                    user_home=self.user, status_run=status_run, lister=lambda: "")
        return lines, envs

    def save(self, text, mode=0o600):
        fd = os.open(self.token, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        os.write(fd, text.encode())
        os.close(fd)
        os.chmod(self.token, mode)

    def test_the_owner_s_one_command(self):
        # before the owner saved his token: the snapshot is taken, the folder made, and the step named
        with self.assertRaisesRegex(SystemExit, "no token file <client-home>/claude-code/oauth-token: .*setup-token"):
            self.login()
        self.assertTrue(os.path.exists(os.path.join(self.g, "night-2099-02-01", "everyday-before.json")))
        self.assertEqual(os.stat(os.path.join(self.g, "claude-code")).st_mode & 0o777, 0o700)
        self.save(PLANTED["claude_access"])  # no newline needed
        lines, envs = self.login()
        self.assertIn("done", lines[-1])
        self.assertEqual(envs[0]["CLAUDE_CODE_OAUTH_TOKEN"], PLANTED["claude_access"])
        self.assertEqual(envs[0]["CLAUDE_CONFIG_DIR"], os.path.join(self.g, "claude-code"))
        self.assertTrue(envs[0]["HOME"].startswith(self.g))
        self.assertNotIn(PLANTED["claude_access"], "".join(lines))
        self.save(PLANTED["claude_access"] + "\n")  # a newline is fine too
        self.assertIn("done", self.login()[0][-1])
        # every other night command still refuses Claude Code
        for argv in (["--go", "claude"], ["stop", "claude"], ["--dry-run", "claude"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
                night.main(["--date", "2099-02-01", *argv])

    def test_what_is_refused(self):
        os.makedirs(os.path.dirname(self.token), mode=0o700)
        cases = [(PLANTED["claude_access"], 0o644, "mode 644, not 600"),
                 ("", 0o600, "is empty"),
                 ("sk-" + "ant-api03-PLANTED-API-KEY-0123456789abcdef", 0o600, "does not hold one Claude subscription"),
                 (PLANTED["claude_access"] + " " + PLANTED["claude_access"], 0o600, "does not hold one")]
        for text, mode, why in cases:
            with self.subTest(why=why):
                self.save(text, mode)
                with self.assertRaisesRegex(SystemExit, why) as e:
                    self.login()
                self.assertNotIn(PLANTED["claude_access"], str(e.exception))
        self.assertEqual(os.stat(self.token).st_mode & 0o777, 0o600)  # never chmod-ed by the check
        self.save(PLANTED["claude_access"])
        for status, why in (('{"loggedIn": true, "authMethod": "claude.ai"}', "not the subscription token"),
                            ('{"loggedIn": false}', "not logged in"),
                            ('{"loggedIn": true, "authMethod": "oauth_token", "apiKeySource": "ANTHROPIC_API_KEY"}',
                             "API key")):
            with self.subTest(status=status), self.assertRaisesRegex(SystemExit, "status refuses: .*" + why):
                self.login(status)
        os.remove(self.token)
        os.symlink(os.path.join(self.user, "elsewhere"), self.token)
        with self.assertRaisesRegex(SystemExit, "a link"):
            self.login()

    def test_the_secret_scan_knows_the_token_file(self):
        os.makedirs(os.path.dirname(self.token), mode=0o700)
        self.save(PLANTED["claude_access"])
        out = os.path.join(self.user, "results")
        os.makedirs(out)
        with open(os.path.join(out, "console.log"), "w") as f:
            f.write("a line that leaked " + PLANTED["claude_access"] + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CONSENSFLOW_", "CF_", "SCAN_"))}
        gone = os.path.join(self.user, "absent")
        env.update(SCAN_CLIENT_KEYS=gone, SCAN_KEYS_FILE=gone, SCAN_CONFIG=gone, SCAN_LOGINS=gone + "/*.json",
                   SCAN_FINGERPRINTS=gone + "/f.json", GROUNDTRUTH_CLIENT_HOME=self.g)
        for mode in (["--own-clients"], []):
            with self.subTest(mode=mode):
                r = subprocess.run([sys.executable, "-B", SCAN, *mode, out], capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("Claude Code's token file", r.stdout)
                self.assertNotIn(PLANTED["claude_access"], r.stdout + r.stderr)

    def test_the_dry_run_runs_nothing(self):
        lines = []
        night.login("claude", "2099-02-01", dry=True, out=lines.append, run=lambda *a, **k: self.fail("ran"))
        self.assertIn("no login command", lines[0])
        self.assertFalse(os.path.exists(os.path.join(self.g, "claude-code")))


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
