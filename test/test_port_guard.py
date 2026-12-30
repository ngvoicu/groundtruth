"""The port guard's gaps, closed: the first review's two (T-1384, on proof-field 213bc20) and the second's five
(T-1408, on e501f85).

1. The static guard read code line by line: a flag and its value on separate lines ("--port",\\n "8317") escaped it.
   It now reads each file as tokens, Python as its syntax tree and a shell script as the shell splits it.
2. Redirects and every HTTP request of the harness's Python: one opener, ports.open_url (no proxy, no redirect
   followed, the port checked on the connection urllib builds, after its own unquoting), and a test that fails on any
   other way of sending (OneOpener). Processes the harness starts (Pi, the vendors' clients, a scratch Provimux) run
   under sandbox-exec with ports.sandbox_rules(): macOS refuses them any connection to 8317 or 8787, whatever a
   redirect says; off macOS every such arm refuses to start (OnlyOnTheMac).
3. The Devin limits walk of `devin/swe-2-1` writes devin--swe-2-1.jsonl (DevinLimitsFile); the seven historical
   scripts keep their executable bit (HistoricalScripts); a legal scratch port runs in every arm (ALegalPortInEveryArm).

Nothing here connects to 8317 or 8787: the live tests put stand-in ports from 18500 to 18599 in harness/ports.py's
FORBIDDEN_PORTS, and the checks of the real two refuse before any socket.

    python3 -m unittest discover -s test -t test -p test_port_guard.py
"""
import argparse
import contextlib
import http.server
import importlib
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
import mac_rule  # noqa: E402
from test_codex_cache_ab_login import LOGIN as CODEX_LOGIN  # noqa: E402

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
    with mock.patch.object(ports, "FORBIDDEN_PORTS", (port,)):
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
        self.assertIn("W.ports.sandboxed(argv, W.sandbox_profile(self.s)", source)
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


class OneOpener(unittest.TestCase):
    """The second review (T-1408): every HTTP request the harness's Python makes goes through ports.open_url: no
    proxy, no redirect followed, the port checked where urllib connects (after its own parsing and unquoting)."""

    def test_an_encoded_authority_hides_no_port(self):
        """urllib unquotes the host (`127.0.0.1%3A8317` connects to 8317) where urlsplit sees no port: the check is
        made on the connection urllib builds, before any socket."""
        for p in FORBIDDEN:
            for url in (f"http://127.0.0.1%3A{p}/v1", f"http://localhost%3a{p}/", f"https://gw.example%3A{p}/v1",
                        f"http://127.0.0.1:{p}/v1", f"http://user@localhost:{p}/", f"http://[::1]:{p}/"):
                with mock.patch("socket.create_connection", side_effect=AssertionError("a socket")), \
                        self.assertRaisesRegex(SystemExit, "refused"):
                    ports.open_url(url, timeout=5)
                with mock.patch("socket.create_connection", side_effect=AssertionError("a socket")), \
                        self.assertRaisesRegex(SystemExit, "refused"):
                    ports.open_url(urllib.request.Request(url, data=b"{}", method="POST"), timeout=5)

    def test_an_encoded_authority_live(self):
        (port,) = free_ports(1)
        srv = Server(port)
        try:
            url = f"http://127.0.0.1%3A{port}/v1"
            # plain urllib connects to the port the text hides (the review's trace) ...
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=10) as r:
                self.assertEqual(r.read(), b"fixture")
            self.assertEqual(srv.hits, 1)
            # ... open_url refuses it, the port a forbidden one (a stand-in), before a connection
            with stand_in(port), self.assertRaisesRegex(SystemExit, "refused"):
                ports.open_url(url, timeout=10)
            self.assertEqual(srv.hits, 1)
        finally:
            srv.close()

    def test_no_redirect_is_followed(self):
        start, target = free_ports(2)
        to = Server(target)
        frm = Server(start, redirect_to=f"http://127.0.0.1:{target}/v1")
        try:
            for req in (f"http://127.0.0.1:{start}/v1",
                        urllib.request.Request(f"http://127.0.0.1:{start}/v1", data=b"{}", method="POST")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    ports.open_url(req, timeout=10)
                self.assertEqual(e.exception.code, 307)
                self.assertIn("refused", str(e.exception))
            self.assertEqual((frm.hits, to.hits), (2, 0))   # not even a legal target is asked
        finally:
            frm.close()
            to.close()

    def test_no_proxy(self):
        target, proxy = free_ports(2)
        to, px = Server(target), Server(proxy)
        try:
            env = {"http_proxy": f"http://127.0.0.1:{proxy}", "HTTP_PROXY": f"http://127.0.0.1:{proxy}",
                   "https_proxy": f"http://127.0.0.1:{proxy}", "no_proxy": "", "NO_PROXY": ""}
            with mock.patch.dict(os.environ, env):
                # plain urllib (its default opener, built now, as urlopen's first call builds it) asks the proxy
                with urllib.request.build_opener().open(f"http://127.0.0.1:{target}/v1", timeout=10) as r:
                    r.read()
                self.assertEqual((px.hits, to.hits), (1, 0))
                with ports.open_url(f"http://127.0.0.1:{target}/v1", timeout=10) as r:
                    self.assertEqual(r.read(), b"fixture")
            self.assertEqual((px.hits, to.hits), (1, 1))
        finally:
            to.close()
            px.close()

    def test_http_and_https_only(self):
        for url in ("file:///etc/hosts", "ftp://example.invalid/x", "data:,x"):
            with self.assertRaisesRegex(SystemExit, "http or https only"):
                ports.open_url(url)

    def test_the_meter_s_saved_usage_url(self):
        """Blocker 1: parity's codex_usage read a saved meter.usage_url with urllib's defaults (a proxy, redirects, a
        port in any spelling). On 8317 or 8787, in any spelling, the window stops (SystemExit, not a missing
        reading), before a socket."""
        from types import SimpleNamespace
        login = SimpleNamespace(access="fixture", account=None)
        for p in FORBIDDEN:
            for url in (f"http://127.0.0.1:{p}/meter", f"http://127.0.0.1%3A{p}/meter", f"http://localhost:{p}"):
                with mock.patch("socket.create_connection", side_effect=AssertionError("a socket")), \
                        self.assertRaisesRegex(SystemExit, "refused"):
                    parity.codex_usage(url, login)
        with mock.patch.object(ports, "open_url", side_effect=urllib.error.URLError("stand-in")) as opened:
            self.assertEqual(parity.codex_usage("https://chatgpt.com/backend-api/wham/usage", login), (None, None))
        self.assertTrue(opened.called)

    def test_the_review_s_openrouter_helpers(self):
        """Blocker 3: results/openrouter-2026-11-18's key_usage.py and status.py's model list (and its plan.py,
        upstream.py, results/cpa-8.0.53/openrouter-guard.py) sent with urllib's default opener."""
        folder = os.path.join(ROOT, "results", "openrouter-2026-11-18")
        # status.py puts its folder on sys.path itself, and imports the ledger.py beside it: the harness has a module of
        # that name, so neither may outlive this test, nor may the harness's stand in for the folder's here.
        with mock.patch.object(sys, "path", [folder, *sys.path]), mock.patch.dict(sys.modules):
            sys.modules.pop("ledger", None)
            status = importlib.import_module("status")
            for module in (status, status.L):
                self.assertTrue(module.__file__.startswith(folder), module.__file__)
            with mock.patch.object(ports, "open_url", return_value=io.BytesIO(b'{"data": [{"id": "m"}]}')) as o:
                self.assertEqual(list(status.offered_now()), ["m"])
            self.assertEqual(o.call_args.args[0].full_url, "https://openrouter.ai/api/v1/models")
        self.assertNotIn(folder, sys.path)
        self.assertNotIn("status", sys.modules)
        self.assertIsNot(sys.modules.get("ledger"), status.L)

    # -- the rule, for every file to come ----------------------------------------------------------------------------
    FOLDERS = ("harness", "scripts", "results")
    # named, each with its reason
    EXEMPT = {
        os.path.join("harness", "ports.py"): "the one opener itself (open_url)",
        os.path.join("harness", "discover.py"): "the owner's daily discovery, his exception by design: it reads his "
                                                "gateway on 8317 with its own opener (no proxy, no redirect)",
        os.path.join("results", "logins-long-2026-11-17", "fieldtest.py"): "a historical record: it refuses before "
                                                                             "anything (its urlopen never runs)",
    }
    ATTRS = {"urlopen", "build_opener", "install_opener", "OpenerDirector", "URLopener", "FancyURLopener", "urlretrieve",
             "HTTPConnection", "HTTPSConnection", "HTTPHandler", "HTTPSHandler", "create_connection", "ServerProxy"}
    MODULES = ("http.client", "xmlrpc.client", "requests", "httpx", "urllib3", "aiohttp", "pycurl", "websocket",
               "websockets")
    TOOLS = ("curl", "wget", "nc", "ncat", "telnet", "httpie")

    @classmethod
    def http_calls(cls, path):
        """Where a Python file makes an HTTP request any other way than ports.open_url."""
        import ast
        with open(path, errors="replace") as f:
            tree = ast.parse(f.read(), path)
        imports_socket = False
        out = []
        for node in ast.walk(tree):
            line = getattr(node, "lineno", 0)
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith(cls.MODULES):
                        out.append(f"{line}: import {a.name}")
                    imports_socket |= a.name == "socket"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod.startswith(cls.MODULES) or (
                        mod in ("http", "xmlrpc") and any(a.name == "client" for a in node.names)):
                    out.append(f"{line}: from {mod} import")
                out += [f"{line}: from {mod} import {a.name}" for a in node.names if a.name in cls.ATTRS]
                imports_socket |= mod == "socket"
            elif isinstance(node, ast.Attribute) and node.attr in cls.ATTRS:
                out.append(f"{line}: .{node.attr}")
            elif isinstance(node, (ast.List, ast.Tuple)) and node.elts and isinstance(node.elts[0], ast.Constant) \
                    and isinstance(node.elts[0].value, str) and os.path.basename(node.elts[0].value) in cls.TOOLS:
                out.append(f"{line}: runs {node.elts[0].value}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and node.value.split(" ", 1)[0] in ("curl", "wget") and " " in node.value:
                out.append(f"{line}: a shell command {node.value.split(' ', 1)[0]}")
        if imports_socket:   # a socket's connect: a name bound to socket.socket(...) (=, with ... as)
            def a_socket(v):
                return isinstance(v, ast.Call) and (getattr(v.func, "attr", None) == "socket"
                                                    or getattr(v.func, "id", None) == "socket")
            socks = {x.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and a_socket(n.value)
                     for x in n.targets if isinstance(x, ast.Name)}
            socks |= {i.optional_vars.id for n in ast.walk(tree) if isinstance(n, ast.With) for i in n.items
                      if a_socket(i.context_expr) and isinstance(i.optional_vars, ast.Name)}
            out += [f"{n.lineno}: socket .{n.func.attr}()" for n in ast.walk(tree) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute) and n.func.attr in ("connect", "connect_ex", "sendto")
                    and (getattr(n.func.value, "id", None) in socks or a_socket(n.func.value))]
        return out

    def python_files(self, root):
        for folder in self.FOLDERS:
            for d, dirs, files in os.walk(os.path.join(root, folder)):
                dirs[:] = [x for x in dirs if x not in ("__pycache__", "node_modules")]
                for name in files:
                    path = os.path.join(d, name)
                    if name.endswith(".py") or (os.access(path, os.X_OK) and open(path, "rb").read(64).startswith(
                            b"#!") and b"python" in open(path, "rb").readline()):
                        yield os.path.relpath(path, root), path

    def test_every_http_call_goes_through_open_url(self):
        found = {}
        for rel, path in self.python_files(ROOT):
            if rel in self.EXEMPT:
                continue
            calls = self.http_calls(path)
            if calls:
                found[rel] = calls
        self.assertEqual(found, {}, "an HTTP request made otherwise than ports.open_url")

    def test_the_exemptions_are_still_needed(self):
        for rel in self.EXEMPT:
            self.assertTrue(self.http_calls(os.path.join(ROOT, rel)), f"{rel} needs no exemption now")
        self.assertTrue(test_ports.NoDefault.refuses_first(
            os.path.join(ROOT, "results", "logins-long-2026-11-17", "fieldtest.py")))

    def test_non_destination_ports_in_path_query_and_fragment_are_allowed(self):
        for p in FORBIDDEN:
            allowed = (
                f"https://example.com/items/ref:{p}/detail",
                f"https://example.com/search?next=http://127.0.0.1:{p}/v1",
                f"https://example.com/docs#section:{p}",
                f"http://127.0.0.1:18530/v1/item:{p}?back=localhost:{p}#frag:{p}",
                f"http://[::1]:18530/v1?ref=[::1]:{p}#{p}",
                f"http://[::1]/path:{p}?q=:{p}#f:{p}",
                f"http://[::1%25lo0]:18530/v1?q=:{p}",
                f"http://user:{p}@example.com",
                f"http:/example.com/foo:{p}",
                f"http://example.com/?next=http://127.0.0.1:{p}",
                f"http://example.com/foo:{p}#bar:{FORBIDDEN[1]}",
                f"127.0.0.1:18530/path:{p}?q=:{p}#f:{p}",
                f"example.com/path:{p}?q=:{p}#f:{p}",
                f"/local/path:{p}?q=:{p}#f:{p}",
            )
            for url in allowed:
                self.assertEqual(ports.check_url(url), url, url)
            pct_port = "".join(f"%{ord(c):02x}" for c in str(p))
            refused = (
                f"http://127.0.0.1:{p}/v1",
                f"http:/127.0.0.1:{p}/v1",
                f"http:127.0.0.1:{p}",
                f"http:\\\\127.0.0.1:{p}",
                f"http:///127.0.0.1:{p}",
                f"https:/127.0.0.1:{p}/x",
                f"http:\\/127.0.0.1:{p}",
                f"ws:/127.0.0.1:{p}",
                f"wss:127.0.0.1:{p}",
                f"http:user:pass@127.0.0.1:{p}/v1",
                f"http:127.0.0.1%3a{p}/v1",
                f"http:\\/127.0.0.1:{pct_port}/v1",
                f"http:%2f%2f127.0.0.1:{p}/v1",
                f"http://127.0.0.1:0{p}/v1",
                f"http://127.0.0.1%3A{p}/v1",
                f"http://127.0.0.1%3a{p}/v1",
                f"http://user@localhost:{p}/",
                f"http://user:pass@127.0.0.1%3A{p}/v1",
                f"http://[::1]:{p}/v1",
                f"http://[::1%25lo0]:{p}/v1",
                f"https://gw.example:{p}/v1",
                f"//127.0.0.1:{p}/v1",
                f"127.0.0.1:{p}",
                f"127.0.0.1:{p}/v1?ok=1",
                f"localhost:{p}",
                f"[::1]:{p}",
                f"[::1]:{p}/v1",
                f"127.0.0.1%3A{p}/v1",
                f"http://127.0.0.1:{p}\\@example.com/",
            )
            for url in refused:
                with self.assertRaisesRegex(SystemExit, "refused", msg=url):
                    ports.check_url(url)
        with self.assertRaisesRegex(SystemExit, "refused"):
            ports.check_url("http://[::1/v1")
        with mock.patch.object(ports, "FORBIDDEN_PORTS", (80,)):
            with self.assertRaisesRegex(SystemExit, "refused"):
                ports.check_url("http://example.com/v1")
            self.assertEqual(ports.check_url("https://example.com/v1"), "https://example.com/v1")
        with mock.patch.object(ports, "FORBIDDEN_PORTS", (443,)):
            with self.assertRaisesRegex(SystemExit, "refused"):
                ports.check_url("https://example.com/v1")
            self.assertEqual(ports.check_url("http://example.com/v1"), "http://example.com/v1")
        (port,) = free_ports(1)
        srv = Server(port)
        try:
            p = FORBIDDEN[0]
            url = f"http://127.0.0.1:{port}/path:{p}?next=http://127.0.0.1:{p}#sec:{FORBIDDEN[1]}"
            with ports.open_url(url, timeout=10) as r:
                self.assertEqual(r.read(), b"fixture")
            self.assertEqual(srv.hits, 1)
        finally:
            srv.close()

    def test_the_rule_catches_each_way(self):
        ways = ["import urllib.request\nurllib.request.urlopen('https://x')\n",
                "from urllib.request import urlopen\nurlopen('https://x')\n",
                "import urllib.request as U\nU.build_opener().open('https://x')\n",
                "import http.client\nhttp.client.HTTPSConnection('x').request('GET', '/')\n",
                "from http import client\n",
                "import xmlrpc.client\nxmlrpc.client.ServerProxy('https://x')\n",
                "from xmlrpc import client\n",
                "from xmlrpc.client import ServerProxy\nServerProxy('https://x')\n",
                "import requests\nrequests.get('https://x')\n",
                "import socket\ns = socket.socket()\ns.connect(('x', 1))\n",
                "import socket\nsocket.create_connection(('x', 1))\n",
                "import subprocess\nsubprocess.run(['curl', '-s', 'https://x'])\n",
                "import os\nos.system('curl -s https://x')\n", "import httpx\n"]
        with tempfile.TemporaryDirectory() as root:
            for i, way in enumerate(ways):
                path = os.path.join(root, f"w{i}.py")
                with open(path, "w") as f:
                    f.write(way)
                self.assertTrue(self.http_calls(path), way)
            path = os.path.join(root, "ok.py")
            with open(path, "w") as f:
                f.write("import sqlite3, socket, ports\nsqlite3.connect(':memory:')\ns = socket.socket()\n"
                        "s.bind(('127.0.0.1', 0))\nports.open_url('https://x')\n")
            self.assertEqual(self.http_calls(path), [])


class OnlyOnTheMac(unittest.TestCase):
    """Blocker 4: off macOS there is no sandbox-exec, so no sandbox_rules: every arm that needs it refuses to start,
    with one line, and starts nothing."""

    def refused(self, fn):
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("started")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started")), \
                self.assertRaises(SystemExit) as e:
            fn()
        why = str(e.exception.code)
        self.assertIn("refused: the harness runs only on macOS", why)
        self.assertNotIn("\n", why)
        return why

    def test_the_shared_rule(self):
        self.refused(lambda: ports.require_mac("x"))
        self.refused(lambda: ports.sandboxed(["pi"], "(version 1)", "x"))
        with mock.patch.object(os.path, "exists", return_value=False):
            with self.assertRaisesRegex(SystemExit, "runs only on macOS"):
                ports.require_mac("x")
        if DARWIN:
            self.assertEqual(ports.sandboxed(["pi"], "P", "x"), ["sandbox-exec", "-p", "P", "pi"])

    def test_missing_fcntl_reaches_platform_refusal(self):
        harness_dir = os.path.join(ROOT, "harness")
        for mod in ("agent_gateway", "discover", "workday"):
            code = (
                f"import sys; sys.path.insert(0, {harness_dir!r}); "
                "sys.modules['fcntl'] = None; "
                f"m = __import__({mod!r}); assert m.fcntl is None"
            )
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                               stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, (mod, r.stderr))
        argv = ["agent_gateway.py", "--model", "m", "--login", "codex", "--ages", "5", "--scratch", "/nowhere",
                "--gateway-port", "18530", "--extension", "/nowhere", "--outfile", "/nowhere/o", "--budget", "1",
                "--price-in", "1", "--price-cached", "1", "--price-write", "1", "--price-out", "1"]
        code = (
            f"import sys; sys.path.insert(0, {harness_dir!r}); "
            f"sys.modules['fcntl'] = None; sys.argv = {argv!r}; "
            "import agent_gateway; sys.platform = 'win32'; agent_gateway.main()"
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refused: the harness runs only on macOS", r.stderr)
        self.assertNotIn("ModuleNotFoundError", r.stderr)
        with mock.patch.object(agent_gateway, "fcntl", None):
            gw = agent_gateway.Run.__new__(agent_gateway.Run)
            self.refused(lambda: gw.invoke("baseline", 1, "x"))
            with mock.patch.object(agent_gateway.ports, "require_mac", lambda who: None), \
                    self.assertRaisesRegex(SystemExit, "POSIX fcntl"):
                gw.invoke("baseline", 1, "x")
        import discover
        with mock.patch.object(discover, "fcntl", None), tempfile.TemporaryDirectory() as home:
            with self.assertRaisesRegex(discover.Failure, "POSIX fcntl"):
                discover.take_lock(home)
            self.assertFalse(os.path.exists(os.path.join(home, "discovery.lock")))
        import workday
        with mock.patch.object(workday, "fcntl", None), tempfile.TemporaryDirectory() as home:
            self.refused(lambda: workday.claim(home, {"route": "openai-api", "date": "2026-12-09"}))
            with mock.patch.object(workday.P.ports, "require_mac", lambda who: None), \
                    self.assertRaisesRegex(SystemExit, "POSIX fcntl"):
                workday.claim(home, {"route": "openai-api", "date": "2026-12-09"})
            self.assertFalse(os.path.exists(os.path.join(home, "workday", "runs.jsonl.lock")))

    def test_every_arm(self):
        import datetime as dt
        import time
        tz = parity.TZ or dt.datetime.now().astimezone().tzinfo
        noon = dt.datetime(2026, 12, 2, 12, 0, tzinfo=tz).timestamp()
        with mock.patch.object(time, "time", return_value=noon):
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
                s = os.path.join(home, "s")
                with contextlib.redirect_stdout(io.StringIO()):
                    codex_cache_ab.setup(argparse.Namespace(scratch=s, dry_base_url=None))
                arms = codex_cache_ab.Arms.__new__(codex_cache_ab.Arms)
                arms.a, arms.s, arms.n = argparse.Namespace(port=18530, extension="/nowhere"), s, 0
                with mock.patch.object(codex_cache_ab, "codex_login", return_value=CODEX_LOGIN):
                    self.refused(lambda: arms.run_pi("b", "baseline", "x", "text"))   # codex_cache_ab's Pi arms
                self.refused(lambda: codex_cache_ab.gateway_up(argparse.Namespace(port=18530, scratch=s)))
                argv = ["ab", "run", "--scratch", s, "--outfile", os.path.join(home, "raw.jsonl"), "--arms", "abcdef"]
                with mock.patch.object(sys, "argv", argv):
                    self.refused(codex_cache_ab.main)
                # parity: the scratch gateway, Pi's arms, the session arm, the vendors' clients, --go and limits --go
                self.refused(lambda: parity.Gateway(os.path.join(home, "g"), 18530).up())
                self.assertFalse(os.path.exists(os.path.join(home, "g", "pmx")))   # nothing written first
                pd = parity.PiDriver("pi", "openrouter", "m", "low", os.path.join(home, "p"), {"GT_KEY": "v"})
                with mock.patch.object(pd, "timeout_s", return_value=60, create=True):
                    self.refused(lambda: pd._run("sid", "baseline", "text"))
                import parity_session
                sd = parity_session.SessionDriver("session", "devin", "swe-2-1", "low", os.path.join(home, "q"),
                                                  argparse.Namespace(base_url="http://127.0.0.1:18530", key="k"), {}, [],
                                                  [])
                self.assertTrue(sd.sandbox)
                self.refused(lambda: clients.confine(["codex"], {}, [home]))
                self.refused(lambda: parity.go({"route": "devin", "arms": ["pi"]}, argparse.Namespace()))
                self.refused(lambda: parity.limits_mode(["--route", "devin", "--model", "m", "--format", "chat", "--lo",
                                                         "1", "--hi", "2", "--out", home, "--go"],
                                                        run=lambda *a, **k: None))
            with mock.patch.object(sys, "argv", ["agent_gateway.py", "--model", "m", "--login", "codex", "--ages", "5",
                                                 "--scratch", "/nowhere", "--gateway-port", "18530", "--extension",
                                                 "/nowhere", "--outfile", "/nowhere/o", "--budget", "1", "--price-in",
                                                 "1", "--price-cached", "1", "--price-write", "1", "--price-out", "1"]):
                try:
                    self.refused(agent_gateway.main)
                finally:
                    agent_gateway.GATEWAY = None


class DevinLimitsFile(unittest.TestCase):
    """Blocker 5: `parity.py limits --route devin --model devin/swe-2-1` made <out>/devin/swe-2-1.jsonl, in a folder
    that is not there (FileNotFoundError). Each model's file is directly in --out, its / written --."""

    def setUp(self):
        mac_rule.allow_in(self)  # off macOS the rule passes, commands unwrapped (test/mac_rule.py)

    def test_both_spellings(self):
        self.assertEqual(parity.limits_file("/o", "swe-2-1"), "/o/swe-2-1.jsonl")
        self.assertEqual(parity.limits_file("/o", "devin/swe-2-1"), "/o/devin--swe-2-1.jsonl")
        self.assertEqual(parity.limits_file("/o", "../../x y"), "/o/--..--x-y.jsonl")   # never out of --out
        with self.assertRaisesRegex(SystemExit, "names no file"):
            parity.limits_file("/o", "...")

    def test_the_walk_writes_both(self):
        """The review's limits-output.py, as a test: limits_mode with a stand-in login and gateway, limits.py's
        main run in this process with its walk stubbed; no network."""
        import handoff
        for model, name in (("swe-2-1", "swe-2-1.jsonl"), ("devin/swe-2-1", "devin--swe-2-1.jsonl")):
            with tempfile.TemporaryDirectory() as g:
                out = os.path.join(g, "results")
                seen = []

                def invoke(cmd, env):
                    seen.append(cmd[cmd.index("--out") + 1])
                    with mock.patch.object(sys, "argv", cmd[1:]), mock.patch.dict(os.environ, env), \
                            mock.patch.object(limits.DAY, "refusal", return_value=None), \
                            mock.patch.object(limits, "walk", return_value=None):
                        limits.main()
                    return mock.Mock(returncode=0)
                gateway = mock.Mock(base_url="http://127.0.0.1:18530", key="fixture")
                with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), \
                        mock.patch.object(parity, "daytime_refusal", return_value=None), \
                        mock.patch.object(parity, "NightLock"), mock.patch.object(parity, "launcher_identity"), \
                        mock.patch.object(parity, "record_window_lock"), \
                        mock.patch.object(parity, "provimux_version", return_value={"version": "fixture"}), \
                        mock.patch.object(parity, "Gateway", return_value=gateway), \
                        mock.patch.object(handoff, "refresh"), mock.patch.object(handoff, "read_login"), \
                        mock.patch.object(handoff, "check_fresh"):
                    status = parity.limits_mode(["--route", "devin", "--model", model, "--format", "chat", "--lo",
                                                 "1", "--hi", "2", "--port", "18530", "--out", out, "--tvs-lock",
                                                 os.path.join(g, "absent"), "--go"], run=invoke, say=lambda *a: None)
                self.assertEqual(status, 0, model)
                self.assertEqual(seen, [os.path.join(out, name)])
                self.assertTrue(os.path.exists(os.path.join(out, name)), model)


class HistoricalScripts(unittest.TestCase):
    """The review: seven historical scripts under results/ lost their executable bit with their refusal line. They
    keep the mode they had (and still refuse first)."""

    EXECUTABLE = ("cpa-8.0.53-or/run.sh", "cpa-8.0.53/run-matrix.sh", "cpa-codex-long-2026-11-06/run.sh",
                  "cpa-latest-2026-11-06/run.sh", "gpt6-2026-11-11/run.sh", "muse-spark-openrouter-2026-11-12/run.sh",
                  "openrouter-flash-2026-11-12/run.sh")

    def test_their_mode(self):
        r = subprocess.run(["git", "ls-files", "-s", "--", *[f"results/{x}" for x in self.EXECUTABLE]], cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        modes = {line.split("\t")[1]: line.split()[0] for line in r.stdout.splitlines()}
        if not modes:
            self.skipTest("not a git checkout")
        self.assertEqual(modes, {f"results/{x}": "100755" for x in self.EXECUTABLE})
        for x in self.EXECUTABLE:
            self.assertTrue(os.access(os.path.join(ROOT, "results", x), os.X_OK), x)
            self.assertTrue(test_ports.NoDefault.refuses_first(os.path.join(ROOT, "results", x)), x)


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

    def setUp(self):
        mac_rule.allow_in(self)  # off macOS the rule passes, commands unwrapped (test/mac_rule.py)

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

            with mock.patch.object(codex_cache_ab, "codex_login", return_value=CODEX_LOGIN), \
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
