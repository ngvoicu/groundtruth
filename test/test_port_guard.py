"""The two gaps of the port guard's review (T-1384, on proof-field 213bc20), closed:

1. The static guard read code line by line: a flag and its value on separate lines ("--port",\\n "8317") escaped it.
   It now reads each file as tokens, Python as its syntax tree and a shell script as the shell splits it.
2. Redirects: a run checked the address it starts from, but an HTTP client that follows a redirect sends the request
   on (Pi's direct transport: Node's fetch follows by default). Every process the harness runs under sandbox-exec
   (Pi, the vendors' clients, a scratch Provimux) is refused any connection to 8317 or 8787 by macOS, the harness's
   own urllib and the TypeScript probe refuse such a redirect, and the relay passes none on.

Plus: a legal scratch port runs in every arm (codex_cache_ab's arm d built `127.0.0.1:None` from a check that returned
nothing). Nothing here connects to 8317 or 8787: the live tests put stand-in ports from 18500 to 18599 in
harness/ports.py's FORBIDDEN_PORTS, and the checks of the real two are made on text alone.

    python3 -m unittest discover -s test -t test -p test_port_guard.py
"""
import argparse
import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import agent_gateway  # noqa: E402
import clients  # noqa: E402
import codex_cache_ab  # noqa: E402
import limits  # noqa: E402
import parity  # noqa: E402
import pool  # noqa: E402
import ports  # noqa: E402
import test_ports  # noqa: E402  (its NoDefault: imported as a module, so that its tests run once)

FORBIDDEN = test_ports.FORBIDDEN

# the review's receipts: guard-format.py is kept here as it was (test/fixtures/review-t1384); redirect.mjs imports
# undici from another checkout, so it runs only where the receipts are (GT_T1384_REVIEW, default its folder)
REVIEW = os.environ.get("GT_T1384_REVIEW", "/private/tmp/t1384-review.3GFjt0")
GUARD_FORMAT = os.path.join(HERE, "fixtures", "review-t1384", "guard-format.py")
DARWIN = sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec")


def findings(name, text):
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "harness", name)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write(text)
        return test_ports.NoDefault().found(root)


# --- 1. the static guard, whatever the formatting ------------------------------------------------------------------

class AnyFormatting(unittest.TestCase):
    # each names one port once, in a layout the line reader missed (the review's case first)
    LAYOUTS = {
        "x.py": [
            'args = [\n    "--gateway-port",\n    "{p}",\n]\n',
            'ARGV = ["--port",  # the gateway\n\n        "{p}"]\n',
            "ARGV = ['--gateway-port',\n         {p}]\n",
            'subprocess.run(["pi", "--port",\n                str({p})])\n',
            "run(\n    gateway_port=\n        {p},\n)\n",
            'GW = (\n    "127.0.0.1",\n    {p},\n)\n',
            'URL = ("http://localhost:"\n       "{p}/v1")\n',
            'URL = "http://127.0.0.1:" + \\\n    "{p}"\n',
            "def serve(port=\n          {p}):\n    pass\n",
            'S = {{"gatewayPort":\n     "{p}"}}\n',
            'H = "localhost"\nURL = f"http://{{H}}:{p}/v1"\n',
        ],
        "x.sh": [
            "#!/bin/sh\npi \\\n  --gateway-port \\\n  {p}\n",
            '#!/bin/bash\nrun --port\\\n    "{p}"\n',
            "#!/bin/bash\ncurl \"http://localhost:\"'{p}'/v1\n",
            "#!/bin/bash\nnc localhost \\\n   {p}\n",
        ],
        "x.ts": [
            'spawn("pi", [\n  "--port",\n  "{p}",\n]);\n',
            "const o = {{\n  port:\n    {p},\n}};\n",
            'const a = ["--gateway-port", // the gateway\n  "{p}"];\n',
        ],
        "x.yml": ["server:\n  port:\n    {p}\n"],
        "x.plist": ["<array>\n  <string>--port</string>\n  <string>{p}</string>\n</array>\n",
                    "<dict>\n  <key>Port</key>\n  <integer>{p}</integer>\n</dict>\n"],
    }

    def test_every_layout_is_one_finding(self):
        for name, layouts in self.LAYOUTS.items():
            for layout in layouts:
                for p in FORBIDDEN:
                    text = layout.format(p=p)
                    self.assertEqual(len(findings(name, text)), 1, (name, text, findings(name, text)))

    def test_a_legal_port_in_the_same_layouts_is_no_finding(self):
        for name, layouts in self.LAYOUTS.items():
            for layout in layouts:
                text = layout.format(p=18530)
                self.assertEqual(findings(name, text), [], (name, text))

    def test_a_name_bound_to_either_is_found_with_its_use(self):
        for p in FORBIDDEN:
            hits = findings("x.py", f'LIVE = {p}\n\nARGV = ["--port",\n        str(LIVE)]\n')
            self.assertEqual([h.split(":")[1] for h in hits], ["1", "3"], hits)

    def test_the_guards_own_constants_are_no_finding(self):
        text = ("FORBIDDEN_PORTS = (8317, 8787)\nPORT_RANGE = (18500, 18599)\n"
                'FORBIDDEN_IN_TEXT = re.compile(r":\\s*(?:%s)" % "|".join(map(str, FORBIDDEN_PORTS)))\n')
        self.assertEqual(findings("ports.py", text), [])

    def test_the_reviewers_script(self):
        """The review's guard-format.py (test/fixtures/review-t1384, as it was): its fixture formatted two ways; 1
        finding each (it was 1 and 0)."""
        r = subprocess.run([sys.executable, GUARD_FORMAT], cwd=ROOT, capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.strip().splitlines()
        self.assertEqual(len(lines), 4, r.stdout)
        for line in lines:
            self.assertTrue(line.endswith("findings 1"), line)

    def test_the_repository_is_clean(self):
        self.assertEqual(test_ports.NoDefault().found(ROOT), [])


# --- 2. redirects ---------------------------------------------------------------------------------------------------

class Server:
    """A loopback stand-in on a scratch port: `redirect_to` answers 307 to it; otherwise 200 "fixture". Counts what
    reaches it."""

    def __init__(self, port, redirect_to=None):
        self.hits = 0
        owner = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                owner.hits += 1
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                if redirect_to:
                    self.send_response(307)
                    self.send_header("Location", redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"fixture"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

        ports.check_port(port)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def free_ports(n):
    out = []
    for port in range(18560, 18600):
        try:
            Server(port).close()
        except OSError:
            continue
        out.append(port)
        if len(out) == n:
            return out
    raise unittest.SkipTest("no free scratch ports")


@contextlib.contextmanager
def stand_in(port):
    """harness/ports.py with `port` as its one forbidden port (the real two never get a connection here)."""
    import re
    with mock.patch.object(ports, "FORBIDDEN_PORTS", (port,)), \
            mock.patch.object(ports, "FORBIDDEN_IN_TEXT", re.compile(r":\s*%d(?!\d)" % port)):
        yield


NODE_FETCH = ("const r = await fetch(process.argv[1], {method: 'POST', body: 'x'}).then("
              "async (r) => 'reached ' + r.url + ' ' + await r.text(), (e) => 'failed ' + (e.cause?.code ?? e.message));"
              "console.log(r);")


class TheOSRefusesTheConnection(unittest.TestCase):
    """Pi's direct transport is Node's fetch, which follows a redirect (the review's redirect.mjs: `follow`). Every
    profile Pi, a client or a scratch Provimux runs under now holds ports.sandbox_rules(): the redirect is followed,
    but macOS refuses the connection, whatever the host. Shown with Node itself, under each runner's own profile, a
    scratch port standing in for 8317."""

    def test_the_rules_name_both_ports_whatever_the_host(self):
        rules = ports.sandbox_rules()
        for p in FORBIDDEN:
            self.assertIn(f'(remote ip "*:{p}")', rules)
        self.assertTrue(rules.startswith("(deny network-outbound "))

    def test_every_profile_holds_them(self):
        with tempfile.TemporaryDirectory() as s:
            profiles = {"agent_gateway (and codex_cache_ab's arms, its gateway)": agent_gateway.sandbox_profile(s),
                        "parity (Pi's arms, the session, the scratch gateway)": parity.sandbox_profile(s),
                        "clients": clients.sandbox_profile([s], "/nowhere"),
                        "clients, Claude Code": clients.sandbox_profile([s], "/nowhere", no_keychain=True)}
        self.assertIs(codex_cache_ab.sandbox_profile, agent_gateway.sandbox_profile)
        import parity_session   # the session arm: parity's profile (`import parity as W`, W.sandbox_profile)
        with open(parity_session.__file__) as f:
            source = f.read()
        self.assertIn("import parity as W", source)
        self.assertIn('"sandbox-exec", "-p", W.sandbox_profile(self.s)', source)
        for who, profile in profiles.items():
            self.assertIn(ports.sandbox_rules(), profile, who)
            self.assertTrue(profile.startswith("(version 1)(allow default)"), who)

    @unittest.skipUnless(shutil.which("node"), "Node")
    def test_the_reviewers_redirect_script(self):
        """The review's redirect.mjs (in memory, no connection): Node's fetch follows a redirect
        by default, to whatever port the Location names. What closes it is below: the connection is refused."""
        script = os.path.join(REVIEW, "redirect.mjs")
        if not os.path.exists(script):
            self.skipTest("the review's receipts are not on this machine")
        r = subprocess.run(["node", script], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Redirect default: follow", r.stdout)
        self.assertIn("final URL: http://example.invalid:18531/health", r.stdout)

    @unittest.skipUnless(DARWIN and shutil.which("node"), "macOS sandbox-exec and Node")
    def test_a_followed_redirect_never_connects(self):
        start, target = free_ports(2)
        to = Server(target)
        frm = Server(start, redirect_to=f"http://localhost:{target}/v1/responses")
        try:
            url = f"http://127.0.0.1:{start}/v1/responses"
            # without the rules, Node follows the redirect (as Pi would) and reaches the target
            r = subprocess.run(["node", "--input-type=module", "-e", NODE_FETCH, url], capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
            self.assertEqual(r.stdout.strip(), f"reached http://localhost:{target}/v1/responses fixture", r.stderr)
            self.assertEqual(to.hits, 1)
            with tempfile.TemporaryDirectory() as s, stand_in(target):
                for who, profile in (("agent_gateway", agent_gateway.sandbox_profile(s)),
                                     ("parity", parity.sandbox_profile(s)),
                                     ("clients", clients.sandbox_profile([s], os.path.realpath(s) + "-home"))):
                    self.assertIn(f'(remote ip "*:{target}")', profile, who)
                    r = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, "node", "--input-type=module", "-e",
                                        NODE_FETCH, url], capture_output=True, text=True, timeout=60,
                                       stdin=subprocess.DEVNULL)
                    self.assertTrue(r.stdout.startswith("failed"), (who, r.stdout, r.stderr))
                    # the first answer came; the redirect's target never got a connection
                    self.assertEqual(to.hits, 1, who)
            self.assertEqual(frm.hits, 4)
        finally:
            frm.close()
            to.close()

    @unittest.skipUnless(DARWIN and shutil.which("curl"), "macOS sandbox-exec")
    def test_every_spelling_of_this_mac(self):
        (port,) = free_ports(1)
        srv = Server(port)
        try:
            hosts = ("127.0.0.1", "localhost")
            with tempfile.TemporaryDirectory() as s, stand_in(port):
                profile = parity.sandbox_profile(s)
                for host in hosts:
                    url = f"http://x.invalid:{port}/"
                    route = ["--connect-to", f"x.invalid:{port}:{host}:{port}"]
                    plain = subprocess.run(["curl", "-s", "-o", "/dev/null", *route, url], timeout=60)
                    self.assertEqual(plain.returncode, 0, host)   # the stand-in answers without the sandbox
                    boxed = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, "curl", "-s", "-o", "/dev/null",
                                            *route, url], timeout=60)
                    self.assertNotEqual(boxed.returncode, 0, host)
            self.assertEqual(srv.hits, len(hosts))   # the plain ones only
        finally:
            srv.close()


class TheHarnessUrllibRefusesTheRedirect(unittest.TestCase):
    """urllib follows a redirect by default (limits.py, parity.py, weekly.py, plan.py send with it): with
    harness/ports.py imported (each of them, or harness/clients.py, imports it) a redirect to 8317 or 8787, or from a
    remote host to this Mac, ends the run before anything is sent there."""

    def test_the_rule_on_text(self):
        for p in FORBIDDEN:
            for new in (f"http://127.0.0.1:{p}/v1", f"http://localhost:{p}", f"http://[::1]:{p}/v1",
                        f"https://gw.example:{p}/v1", f"http://0.0.0.0:{p}"):
                with self.assertRaisesRegex(SystemExit, "refused"):
                    ports.check_redirect("https://api.openai.com/v1/responses", new)
                with self.assertRaisesRegex(SystemExit, "refused"):
                    ports.check_redirect("http://127.0.0.1:18530/v1", new)
        for new in ("http://127.0.0.1:18530/v1", "http://localhost/x", "http://[::1]:18531/", "http://127.9.9.9/",
                    "http://0.0.0.0:18530"):
            with self.assertRaisesRegex(SystemExit, "remote answer"):
                ports.check_redirect("https://api.anthropic.com/v1/messages", new)
        # a stub on this Mac to another scratch port, a provider to another of its hosts: followed as before
        self.assertEqual(ports.check_redirect("http://127.0.0.1:18530/a", "http://127.0.0.1:18531/b"),
                         "http://127.0.0.1:18531/b")
        self.assertEqual(ports.check_redirect("https://api.openai.com/a", "https://eu.api.openai.com/a"),
                         "https://eu.api.openai.com/a")

    def test_every_opener_is_guarded_without_a_connection(self):
        for opener in (urllib.request.build_opener(), urllib.request.build_opener(urllib.request.ProxyHandler({}))):
            handler = next(h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
            req = urllib.request.Request("https://api.openai.com/v1/responses", data=b"{}")
            for p in FORBIDDEN:
                with self.assertRaisesRegex(SystemExit, "refused"):
                    handler.redirect_request(req, io.BytesIO(), 307, "Temporary Redirect", {},
                                             f"http://localhost:{p}/v1/responses")
        urllib.request.install_opener(None)   # as test_discover_review does: the guard is on the class, it stays
        self.assertIs(urllib.request.HTTPRedirectHandler.redirect_request, ports._guarded_redirect_request)

    def test_a_live_redirect_is_refused_before_the_target_is_reached(self):
        start, target = free_ports(2)
        to = Server(target)
        frm = Server(start, redirect_to=f"http://127.0.0.1:{target}/v1")
        try:
            with stand_in(target), self.assertRaisesRegex(SystemExit, "refused"):
                urllib.request.urlopen(f"http://127.0.0.1:{start}/v1", timeout=10)
            self.assertEqual((frm.hits, to.hits), (1, 0))
            # the same redirect with the target not forbidden: followed (the guard changes nothing else)
            with urllib.request.urlopen(f"http://127.0.0.1:{start}/v1", timeout=10) as r:
                self.assertEqual(r.read(), b"fixture")
            self.assertEqual(to.hits, 1)
        finally:
            frm.close()
            to.close()

    def test_limits_py_stops_on_it(self):
        start, target = free_ports(2)
        to = Server(target)
        frm = Server(start, redirect_to=f"http://localhost:{target}/v1/responses")
        try:
            with stand_in(target), mock.patch.object(limits, "BASE", f"http://127.0.0.1:{start}/v1"), \
                    mock.patch.object(limits, "KEY", "k"), self.assertRaisesRegex(SystemExit, "refused"):
                limits.post("/responses", {"model": "m"})
            self.assertEqual(to.hits, 0)
        finally:
            frm.close()
            to.close()


class TheRelayPassesNoRedirectOn(unittest.TestCase):
    """agent_gateway.py's relay stands between Pi and the scratch gateway: a 3xx from the gateway is answered 502,
    never passed to Pi (which would follow it)."""

    def test_a_redirect_from_the_gateway_is_a_502(self):
        gw_port, target = free_ports(2)
        to = Server(target)
        gw = Server(gw_port, redirect_to=f"http://127.0.0.1:{target}/v1/responses")
        try:
            with mock.patch.object(agent_gateway, "GATEWAY", ("127.0.0.1", gw_port)), \
                    agent_gateway.Relay() as relay:
                req = urllib.request.Request(f"http://127.0.0.1:{relay.port}/v1/responses", data=b'{"model":"m"}',
                                             method="POST")
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(req, timeout=10)
                self.assertEqual(e.exception.code, 502)
                self.assertEqual(relay.records[-1]["error"], "relay: a redirect, refused")
            self.assertEqual((gw.hits, to.hits), (1, 0))
        finally:
            gw.close()
            to.close()


class TheStandInsNeverRedirect(unittest.TestCase):
    """The stubs a run or a test points Pi at (test/standin_upstream.py, test/standin_tools.py's Provimux and
    clients) send no redirect: no 3xx status and no Location header in their source. (test/discover_fakes.py does,
    on purpose: it shows discovery refusing one.)"""

    def test_no_stand_in_sends_a_redirect(self):
        import re
        for name in ("standin_upstream.py", "standin_tools.py"):
            with open(os.path.join(HERE, name)) as f:
                text = f.read()
            self.assertIsNone(re.search(r"send_response\(\s*3\d\d|[\"']Location[\"']|HTTPStatus\.(?:FOUND|MOVED|"
                                        r"SEE_OTHER|TEMPORARY_REDIRECT|PERMANENT_REDIRECT)", text), name)


# --- a legal scratch port runs in every arm --------------------------------------------------------------------------

class ALegalPortInEveryArm(unittest.TestCase):
    PORT = 18530

    def test_codex_cache_ab_every_arm(self):
        """Arms a to f: arm d builds its base URL from --port (the check returned None: `127.0.0.1:None`, refused);
        b, c, e and f send to the base URL setup saved, here a stub on a scratch port."""
        self.assertEqual(codex_cache_ab.check_port(self.PORT), self.PORT)
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
            s = os.path.join(home, "s")
            with contextlib.redirect_stdout(io.StringIO()):
                codex_cache_ab.setup(argparse.Namespace(scratch=s, dry_base_url=f"http://127.0.0.1:{self.PORT}/v1"))
            os.makedirs(os.path.join(s, "pmx"), exist_ok=True)
            with open(os.path.join(s, "pmx", "client.key"), "w") as f:
                f.write("gt-test")
            arms = codex_cache_ab.Arms.__new__(codex_cache_ab.Arms)
            arms.a = argparse.Namespace(port=self.PORT, extension="/nowhere/extension")
            arms.s, arms.n = s, 0
            seen = {}

            def run(argv, env=None, **kw):
                seen[env["PI_CODING_AGENT_DIR"][-1]] = (argv, env)
                return subprocess.CompletedProcess(argv, 0, "", "")

            with mock.patch.object(codex_cache_ab, "codex_login", return_value=("tok", "acct", None)), \
                    mock.patch.object(codex_cache_ab.subprocess, "run", side_effect=run):
                for arm in "bcdef":
                    arms.run_pi(arm, "baseline", f"s{arm}", "x")
            self.assertEqual(sorted(seen), list("bcdef"))
            self.assertEqual(seen["d"][1]["PROVIMUX_BASE_URL"], f"http://127.0.0.1:{self.PORT}")
            for arm in "bcef":
                with open(os.path.join(s, f"agent-{arm}", "models.json")) as f:
                    self.assertEqual(json.load(f)["providers"]["openai-codex"]["baseUrl"],
                                     f"http://127.0.0.1:{self.PORT}/v1")
            if sys.platform == "darwin":
                for argv, _ in seen.values():
                    self.assertEqual(argv[0], "sandbox-exec")
                    self.assertIn(ports.sandbox_rules(), argv[2])
            # `run` passes its checks with a legal --port and every arm (it stops at the day, not at a port)
            argv = ["ab", "run", "--scratch", s, "--outfile", os.path.join(home, "raw.jsonl"), "--smoke", "--arms",
                    "abcdef", "--port", str(self.PORT)]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(codex_cache_ab.DAY, "refusal", return_value="stopped at the day (the test)"), \
                    self.assertRaisesRegex(SystemExit, "stopped at the day"):
                codex_cache_ab.main()

    def test_parity_and_its_limits_mode(self):
        self.assertEqual(parity.check_port(self.PORT), self.PORT)
        with tempfile.TemporaryDirectory() as s:
            self.assertEqual(parity.Gateway(s, self.PORT).base_url, f"http://127.0.0.1:{self.PORT}")
        a = argparse.Namespace(format="messages", lo=1, hi=2, tol=1, check_lo=False, no_output=False)
        argv = parity.limits_argv("devin", "m", f"http://127.0.0.1:{self.PORT}", a, "8.1.8", "/nowhere/m.jsonl")
        self.assertIn(f"http://127.0.0.1:{self.PORT}/v1", argv)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(parity.main(["limits", "--route", "devin", "--model", "m", "--format", "messages", "--lo",
                                          "1", "--hi", "2", "--out", "/nowhere", "--port", str(self.PORT),
                                          "--dry-run", "--at", "09:00"]), 0)
        self.assertIn(f"127.0.0.1:{self.PORT}", out.getvalue())

    def test_agent_gateway_limits_pool_and_the_probe(self):
        try:
            agent_gateway.parse_args(["--model", "m", "--login", "codex", "--ages", "5", "--scratch", "/nowhere",
                                      "--gateway-port", str(self.PORT), "--extension", "/nowhere", "--outfile",
                                      "/nowhere/o", "--budget", "1", "--price-in", "1", "--price-cached", "1",
                                      "--price-write", "1", "--price-out", "1"])
            self.assertEqual(agent_gateway.gateway(), ("127.0.0.1", self.PORT))
        finally:
            agent_gateway.GATEWAY = None
        self.assertEqual(limits.check_base(f"http://127.0.0.1:{self.PORT}/v1"), f"http://127.0.0.1:{self.PORT}/v1")
        with mock.patch.object(sys, "argv", ["pool.py", "--base-url", f"http://127.0.0.1:{self.PORT}", "list"]), \
                mock.patch.object(pool, "management_key", return_value="k"), \
                mock.patch.object(pool, "Api", side_effect=RuntimeError("reached the gateway")), \
                self.assertRaisesRegex(RuntimeError, "reached the gateway"):
            pool.main()


if __name__ == "__main__":
    unittest.main()
