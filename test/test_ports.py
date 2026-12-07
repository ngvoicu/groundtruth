"""Ports 8317 (the owner's live gateway) and 8787 (reserved) are refused everywhere groundtruth sends from, and a
gateway it measures through is a scratch one on 127.0.0.1:18500-18599 (harness/ports.py). Nothing here sends anything.

    python3 -m unittest test.test_ports
"""
import contextlib
import io
import json
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import agent_gateway  # noqa: E402
import codex_cache_ab  # noqa: E402
import limits  # noqa: E402
import parity  # noqa: E402
import pool  # noqa: E402
import ports  # noqa: E402
import mac_rule  # noqa: E402

FORBIDDEN = (8317, 8787)
GATEWAY_ARGS = ["--model", "claude-fable-5-2", "--login", "claude", "--ages", "4,6,15,30,55,65", "--scratch", "/nowhere",
                "--extension", "/nowhere", "--outfile", "/nowhere/x.jsonl", "--budget", "1", "--price-in", "1",
                "--price-cached", "1", "--price-write", "1", "--price-out", "1"]


# --- the static guard's readers: a place is a (first line, last line) span ------------------------------------------

FORBIDDEN_TEXT = {str(p) for p in FORBIDDEN}
# a flag or a name that holds "port" (--gateway-port, -port, gatewayPort, GATEWAY_PORT, port:, "port")
PORT_NAME = re.compile(r"^-{0,2}[\w.$-]*port[\w.-]*[:=]?$", re.I)
# this Mac, as a host alone: ("::1", 8787), localhost 8317
HOST_NAME = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\]|::1|0\.0\.0\.0)$", re.I)
TRIPLE = ('"' * 3, "'" * 3)
# the file as tokens: comments, then strings, then markup tags, separators, brackets (which end a pair) and words.
# Separators (, ; = whitespace, a backslash before a line end, a colon before a space) and tags (<key>...</key>) join a
# flag to its value whatever lies between them.
TOKEN = re.compile(r"""
    (?P<comment>/\*[\s\S]*?\*/ | (?<![:\w/\\])//[^\n]* | (?:(?<=[\s;(\[{,])|^)\#[^\n]*)
  | (?P<string>"{3}[\s\S]*?"{3} | '{3}[\s\S]*?'{3} | "(?:[^"\\\n]|\\.)*" | '(?:[^'\\\n]|\\.)*' | `(?:[^`\\]|\\.)*`)
  | (?P<tag></?[A-Za-z][\w:.-]*\s*/?>)
  | (?P<sep>[\s,;=]+ | \\\n | :(?=\s))
  | (?P<bracket>[()\[\]{}<>])
  | (?P<word>[^\s,;=()\[\]{}<>"'`]+)
""", re.X | re.M)


def line_of(text, offset):
    return text.count("\n", 0, offset) + 1


def is_forbidden(value):
    return str(value).strip().strip("\"'`").strip() in FORBIDDEN_TEXT


def quote_len(tok):
    """How many characters open a string token (3, 1), or 0 for a word."""
    return 3 if tok[:3] in TRIPLE else 1 if tok[:1] in "\"'`" else 0


def scan_text(text, address, port):
    """Each line as written, then the whole file as tokens: a string or word that holds an address or a port setting
    (`address`, `port`: the line patterns), and a flag, a name or a host followed by 8317 or 8787 as the next token,
    whatever separates them (a line end, a comment, a comma)."""
    spans = [(n, n) for n, line in enumerate(text.split("\n"), 1) if address.search(line) or port.search(line)]
    prev = None   # (value, line) of the last string or word since the last bracket
    for m in TOKEN.finditer(text):
        kind = m.lastgroup
        if kind in ("comment", "sep", "tag"):
            continue
        if kind == "bracket":
            prev = None
            continue
        q = quote_len(m.group())
        value, line = m.group()[q:len(m.group()) - q], line_of(text, m.start())
        for pat in (address, port):
            for hit in pat.finditer(value):
                at = line_of(text, m.start() + q + hit.start())
                spans.append((at, at))
        if prev and is_forbidden(value) and (PORT_NAME.match(prev[0]) or HOST_NAME.match(prev[0])):
            spans.append((prev[1], line))
        prev = (value, line)
    return spans


def scan_python(text, address, port):
    """Python as its syntax tree: a flag or a host followed by 8317 or 8787 in any list, tuple, set or call's
    arguments; a name, a keyword, a default or a dict key that holds "port" given either; a module name bound to
    either; a string (joined, an f-string, a + of strings) that holds an address. A value is 8317 or 8787 as a number,
    a text, str(...) or int(...) of one, or a module name bound to one."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    bound = set()   # module names bound to 8317 or 8787 (LIVE = 8317)

    def const(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, int)) and not isinstance(node.value, bool):
            return str(node.value)
        if isinstance(node, ast.JoinedStr):
            return "".join(str(v.value) if isinstance(v, ast.Constant) else (const(v) or "{}") for v in node.values)
        if isinstance(node, ast.FormattedValue):
            return const(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            a, b = const(node.left), const(node.right)
            return None if a is None or b is None else a + b
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("str", "int") and len(node.args) == 1:
            return const(node.args[0])
        if isinstance(node, ast.Name) and node.id in bound:
            return sorted(FORBIDDEN_TEXT)[0]
        return None

    def forbidden(node):
        v = const(node)
        return v is not None and is_forbidden(v)

    def name(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Subscript):
            return const(node.slice)
        return const(node)

    def span(a, b=None):
        b = b or a
        return (a.lineno, getattr(b, "end_lineno", None) or b.lineno)

    for node in tree.body:
        if isinstance(node, ast.Assign) and forbidden(node.value) and all(isinstance(x, ast.Name) for x in node.targets):
            bound.update(x.id for x in node.targets)
    spans = []
    for node in ast.walk(tree):
        seqs = []
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            seqs.append(node.elts)
        if isinstance(node, ast.Call):
            seqs.append(node.args)
            spans += [span(k.value) for k in node.keywords
                      if k.arg and re.search("port", k.arg, re.I) and forbidden(k.value)]
        for elts in seqs:
            for a, b in zip(elts, elts[1:]):
                flag = const(a) if isinstance(a, (ast.Constant, ast.JoinedStr)) else None
                if flag is not None and (PORT_NAME.match(flag) or HOST_NAME.match(flag)) and forbidden(b):
                    spans.append(span(a, b))
        if isinstance(node, ast.Dict):
            spans += [span(k, v) for k, v in zip(node.keys, node.values)
                      if k is not None and re.search("port", name(k) or "", re.I) and forbidden(v)]
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if forbidden(node.value) and (any(re.search("port", name(x) or "", re.I) for x in targets)
                                          or node in tree.body and not isinstance(node.value, ast.Name)):
                spans.append(span(node))   # a port setting, or a module name bound to either (LIVE = 8317)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = node.args
            pos = args.posonlyargs + args.args
            pairs = list(zip(pos[len(pos) - len(args.defaults):], args.defaults))
            pairs += [(x, d) for x, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
            spans += [span(d) for x, d in pairs if re.search("port", x.arg, re.I) and forbidden(d)]
        if isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Constant)):
            v = const(node)
            if isinstance(v, str) and (address.search(v) or port.search(v)):
                spans.append(span(node))
    return spans


def scan_shell(text, address, port):
    """A shell script as the shell splits it (quotes removed, comments and line continuations gone): a word that
    holds an address or a port setting, and a flag, a name or a host followed by 8317 or 8787."""
    import shlex
    lex = shlex.shlex(text.replace("\\\n", " \n"), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    words = []
    try:
        while True:
            w = lex.get_token()
            if w is None or w == lex.eof:
                break
            words.append((w, lex.lineno))
    except ValueError:   # an unbalanced quote: the line and token readers still apply
        return []
    spans = []
    for i, (w, n) in enumerate(words):
        if address.search(w) or port.search(w):
            spans.append((n, n))
        if "=" in w and PORT_NAME.match(w.split("=", 1)[0]) and is_forbidden(w.split("=", 1)[1]):
            spans.append((n, n))
        if i and is_forbidden(w) and (PORT_NAME.match(words[i - 1][0]) or HOST_NAME.match(words[i - 1][0])):
            spans.append((words[i - 1][1], n))
    return spans


def merge(spans):
    """Overlapping spans are one place."""
    out = []
    for lo, hi in sorted(set(spans)):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


class OneRule(unittest.TestCase):
    def test_every_copy_of_the_constants_agrees(self):
        self.assertEqual(ports.FORBIDDEN_PORTS, FORBIDDEN)
        for module in (parity, codex_cache_ab, limits):
            self.assertEqual(tuple(module.FORBIDDEN_PORTS), FORBIDDEN, module.__name__)
        for module in (parity, codex_cache_ab):
            self.assertEqual(tuple(module.PORT_RANGE), ports.PORT_RANGE, module.__name__)

    def test_the_shared_checks_refuse_both(self):
        for port in FORBIDDEN:
            with self.assertRaisesRegex(SystemExit, "refused"):
                ports.check_port(port)
            for host in ("127.0.0.1", "localhost", "gw.example"):
                with self.assertRaisesRegex(SystemExit, "refused"):
                    ports.check_url(f"http://{host}:{port}/v1")
        self.assertEqual(ports.check_port(18530), 18530)
        for port in (18499, 18600, 443):
            with self.assertRaisesRegex(SystemExit, "18500 to 18599"):
                ports.check_port(port)


class EveryRunner(unittest.TestCase):
    def test_parity_and_its_limits_mode(self):
        for port in FORBIDDEN:
            with self.assertRaisesRegex(SystemExit, "refused"):
                parity.check_port(port)
            with self.assertRaisesRegex(SystemExit, "refused"), contextlib.redirect_stdout(io.StringIO()):
                parity.main(["limits", "--route", "devin", "--model", "m", "--format", "messages", "--lo", "1",
                             "--hi", "2", "--out", "/nowhere", "--port", str(port), "--dry-run"])
            with self.assertRaisesRegex(SystemExit, "refused"):
                parity.limits_argv("devin", "m", f"http://127.0.0.1:{port}", None, "8.1.8", "/nowhere/m.jsonl")

    def test_codex_cache_ab(self):
        for port in FORBIDDEN:
            with self.assertRaisesRegex(SystemExit, "refused"):
                codex_cache_ab.check_port(port)

    def test_limits(self):
        for port in FORBIDDEN:
            with self.assertRaisesRegex(SystemExit, "refused"):
                limits.check_base(f"http://127.0.0.1:{port}/v1")
        with mock.patch.object(limits, "BASE", None), self.assertRaisesRegex(SystemExit, "none given"):
            limits.post("/responses", {})   # no default base: the module is wired to no gateway

    def test_agent_gateway_has_no_gateway_but_the_one_given(self):
        with open(agent_gateway.__file__) as f:
            self.assertIn("\nGATEWAY = None\n", f.read())   # as loaded: no default (other tests' parse_args set it)
        with mock.patch.object(agent_gateway, "GATEWAY", None), self.assertRaisesRegex(SystemExit, "--gateway-port"):
            agent_gateway.gateway()
        for port in FORBIDDEN:
            with self.assertRaisesRegex(SystemExit, "refused"):
                agent_gateway.parse_args(GATEWAY_ARGS + ["--gateway-port", str(port)])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            agent_gateway.parse_args(GATEWAY_ARGS)   # --gateway-port is required
        try:
            a = agent_gateway.parse_args(GATEWAY_ARGS + ["--gateway-port", "18520"])
            self.assertEqual(agent_gateway.gateway(), ("127.0.0.1", 18520))
            self.assertEqual(a.gateway_port, 18520)
        finally:
            agent_gateway.GATEWAY = None

    def test_pool(self):
        for port in FORBIDDEN:
            with mock.patch.object(sys, "argv", ["pool.py", "--base-url", f"http://127.0.0.1:{port}", "list"]), \
                    mock.patch.object(pool, "Api", side_effect=AssertionError("reached the gateway")), \
                    self.assertRaisesRegex(SystemExit, "refused"):
                pool.main()


class NoDefault(unittest.TestCase):
    """No code is wired to 8317 or 8787: no code names them as an address, in any spelling of this Mac (localhost,
    127.0.0.1, [::1], 0.0.0.0) or as a port it sets, in any folder that holds code. The one exception is discovery,
    which reads the owner's Provimux's model lists (a management request, no model request; docs/discovery.md). A
    historical script under results/ that sent there is kept as the record of what was sent, and refuses before it
    does anything (HISTORICAL). A test may hand them to the code it tests, to see them refused (TESTS)."""

    HOST = r"(?:127\.0\.0\.1|localhost|\[::1\]|::1|0\.0\.0\.0)"
    ADDRESS = re.compile(HOST + r"[\"'\]]?\s*[:,]\s*[\"']?(?:8317|8787)\b", re.I)
    # a port set by any name or flag that holds "port" (port = 8317, gateway_port = 8317, "gatewayPort": 8317,
    # --port 8787, --gateway-port=8317), a flag and its value given as separate arguments ("--gateway-port", "8317"),
    # or after any host (http://$H:8317)
    PORT = re.compile(r"(?:port\w*[\"']?\s*[:=]\s*|--[\w-]*port[\w-]*[\"']?(?:\s*[=,]\s*|\s+)|[\w\]})]:)"
                      r"[\"']?(?:8317|8787)\b", re.I)
    CODE = (".py", ".sh", ".bash", ".zsh", ".ts", ".js", ".mjs", ".cjs", ".go", ".yml", ".yaml", ".plist", ".conf")
    SKIP = {".git", "node_modules", "worktrees", "dist", "__pycache__"}
    EXCEPT = {os.path.join("harness", "discover.py")}
    # each hands the ports to the code it tests, which must refuse them
    TESTS = {os.path.join("test", n) for n in ("test_ports.py", "ports.test.ts", "test_day.py", "test_parity.py",
                                                  "test_discover.py")}
    REFUSAL = "refused: a historical record"

    @classmethod
    def code_files(cls, root):
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x not in cls.SKIP]
            for name in files:
                path = os.path.join(d, name)
                if not os.path.isfile(path):
                    continue
                if name.endswith(cls.CODE):
                    yield path
                    continue
                executable = os.access(path, os.X_OK)
                try:
                    with open(path, "rb") as f:
                        head = f.read(4096) if executable else f.read(2)
                        if not executable and head == b"#!":
                            head += f.read(4094)
                except OSError:
                    continue
                if (executable or head.startswith(b"#!")) and b"\x00" not in head:
                    yield path

    @classmethod
    def refuses_first(cls, path):
        """Whether a historical script refuses before it does anything: a Python file's first statement after its
        docstring raises SystemExit with REFUSAL; a shell script's first command (after its comments) prints REFUSAL
        and exits non-zero."""
        with open(path, errors="replace") as f:
            text = f.read()
        if path.endswith(".py"):
            import ast
            try:
                body = ast.parse(text).body
            except SyntaxError:
                return False
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                body = body[1:]
            first = body[0] if body else None
            return (isinstance(first, ast.Raise) and isinstance(first.exc, ast.Call)
                    and getattr(first.exc.func, "id", None) == "SystemExit" and cls.REFUSAL in ast.unparse(first))
        commands = [x.strip() for x in text.split("\n")[1:] if x.strip() and not x.strip().startswith("#")]
        return bool(commands) and cls.REFUSAL in commands[0] and re.search(r";\s*exit [1-9]\d*$", commands[0])

    def found(self, root):
        """Every place a code file names 8317 or 8787 as an address or a port, whatever its formatting: each line as
        written (comments too), the whole file as tokens (a flag and its value on separate lines, with a comment or a
        comma between), Python as its syntax tree (str(8317), a name bound to it, "a" "b" joined) and a shell script
        as the shell splits it (quotes, line continuations). One entry per place: `path:line: text`."""
        out = []
        for path in self.code_files(root):
            rel = os.path.relpath(path, root)
            if rel in self.EXCEPT or rel in self.TESTS:
                continue
            with open(path, errors="replace") as f:
                text = f.read()
            first = text.split("\n", 1)[0] if text.startswith("#!") else ""
            spans = scan_text(text, self.ADDRESS, self.PORT)
            if path.endswith(".py") or "python" in first:
                spans += scan_python(text, self.ADDRESS, self.PORT)
            if path.endswith((".sh", ".bash", ".zsh")) or re.search(r"\b(?:ba|z|da|k)?sh\b", first):
                spans += scan_shell(text, self.ADDRESS, self.PORT)
            lines = text.split("\n")
            hits = [f"{rel}:{lo}: " + " ".join(x.strip() for x in lines[lo - 1:hi]) for lo, hi in merge(spans)]
            if hits and rel.split(os.sep)[0] == "results" and self.refuses_first(path):
                continue
            out.extend(hits)
        return out

    def test_no_code_names_them_as_an_address(self):
        self.assertEqual(self.found(ROOT), [])

    def test_every_spelling_in_every_folder(self):
        # the review's cases ([::1]:8787 under harness, localhost:8787 under results) and every other spelling
        import tempfile
        lines = ['BASE = "http://localhost:8317/v1"', 'BASE = "http://127.0.0.1:8787/v1"', 'BASE = "http://[::1]:8787/v1"',
                 'BASE = "http://0.0.0.0:8317/v1"', 'S.connect(("::1", 8787))', "B=http://$HOST:8317/v1",
                 "PORT = 8787", "--port 8317", '{"port": 8787}',
                 # the second review's misses: a flag and its value as separate arguments, a port under another name
                 'ARGV = ["--gateway-port", "8317"]', "run --gateway-port 8317", 'ARGV = ["--port", "8787"]',
                 "--gateway-port=8787", "gateway_port = 8317", '{"gatewayPort": 8787}', "GATEWAY_PORT=8317"]
        for folder in ("harness", "results/x-2026-11-17", "scripts", "src", "plan", "test", "anywhere/else"):
            for line in lines:
                with tempfile.TemporaryDirectory() as root:
                    os.makedirs(os.path.join(root, folder))
                    with open(os.path.join(root, folder, "x.py"), "w") as f:
                        f.write(f'"""A script."""\nimport json\n{line}\n')
                    self.assertEqual(len(self.found(root)), 1, (folder, line))
        # a historical script that refuses first is kept; one that refuses later is not
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results", "x"))
            ok, late = os.path.join(root, "results", "x", "ok.py"), os.path.join(root, "results", "x", "late.py")
            with open(ok, "w") as f:
                f.write(f'"""Old."""\nraise SystemExit("{self.REFUSAL}, kept as it ran")\nB = "http://127.0.0.1:8317"\n')
            with open(late, "w") as f:
                f.write(f'"""Old."""\nB = "http://127.0.0.1:8317"\nraise SystemExit("{self.REFUSAL}")\n')
            with open(os.path.join(root, "results", "x", "run.sh"), "w") as f:
                f.write(f'#!/bin/bash\n# old\necho "{self.REFUSAL}" >&2; exit 1\nB=http://127.0.0.1:8317/v1\n')
            self.assertEqual([x.split(":")[0] for x in self.found(root)], [os.path.join("results", "x", "late.py")])

    def test_executable_binary_skipped_and_extensionless_text_script_caught(self):
        import stat
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "e2e", ".artifacts"))
            binary = os.path.join(root, "e2e", ".artifacts", "tool-bin")
            with open(binary, "wb") as f:
                f.write(b"\x7fELF\x02\x01\x01\x00" + b"http://127.0.0.1:8317\n")
            os.chmod(binary, os.stat(binary).st_mode | stat.S_IXUSR)

            shebang = os.path.join(root, "run-shebang")
            with open(shebang, "w") as f:
                f.write("#!/bin/sh\ncurl http://127.0.0.1:8317/v1\n")
            os.chmod(shebang, os.stat(shebang).st_mode | stat.S_IXUSR)

            plain = os.path.join(root, "run-plain")
            with open(plain, "w") as f:
                f.write("GATEWAY_PORT=8317\n")
            os.chmod(plain, os.stat(plain).st_mode | stat.S_IXUSR)

            scanned = {os.path.relpath(p, root) for p in self.code_files(root)}
            self.assertEqual(scanned, {"run-shebang", "run-plain"})
            self.assertEqual({x.split(":")[0] for x in self.found(root)}, {"run-plain", "run-shebang"})

    def test_the_historical_scripts_refuse_before_anything(self):
        import subprocess
        for rel in ("results/logins-long-2026-11-17/fieldtest.py", "results/logins-2026-11-17/supervise.py"):
            r = subprocess.run([sys.executable, os.path.join(ROOT, rel), "out.jsonl", "/v1/responses", "m", "{}"],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=HERE, timeout=60,
                               env={"PATH": os.environ.get("PATH", ""), "HOME": "/nonexistent"})
            self.assertEqual(r.returncode, 1, rel)
            self.assertIn(self.REFUSAL, r.stderr, rel)
        r = subprocess.run(["bash", os.path.join(ROOT, "results/cpa-8.0.53/run-matrix.sh")], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, cwd=HERE, timeout=60,
                           env={"PATH": os.environ.get("PATH", ""), "HOME": "/nonexistent"})
        self.assertEqual(r.returncode, 1)
        self.assertIn(self.REFUSAL, r.stderr)


class CodexSetup(unittest.TestCase):
    def test_a_dry_base_url_on_8317_or_8787_is_refused_before_anything_is_written(self):
        import argparse
        import tempfile
        for host in ("127.0.0.1", "localhost", "[::1]", "0.0.0.0"):
            for port in FORBIDDEN:
                with tempfile.TemporaryDirectory() as home, \
                        mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
                    scratch = os.path.join(home, "s")
                    with self.assertRaisesRegex(SystemExit, "refused"), contextlib.redirect_stdout(io.StringIO()):
                        codex_cache_ab.setup(argparse.Namespace(scratch=scratch,
                                                                dry_base_url=f"http://{host}:{port}/v1"))
                    self.assertFalse(os.path.exists(scratch), (host, port))
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}), \
                contextlib.redirect_stdout(io.StringIO()):
            codex_cache_ab.setup(argparse.Namespace(scratch=os.path.join(home, "s"),
                                                    dry_base_url="http://127.0.0.1:18530/v1"))
            with open(os.path.join(home, "s", "agent-b", "models.json")) as f:
                self.assertEqual(json.load(f)["providers"]["openai-codex"]["baseUrl"], "http://127.0.0.1:18530/v1")


class CodexRunTrustsNothingSaved(unittest.TestCase):
    """The second review: `codex_cache_ab.py run` sent Pi's direct arm to a saved base URL on 8317 or 8787 (a scratch
    folder set up before the dry-base-url check, or edited after). `run` now reads every Pi arm's saved settings
    before anything, at any hour, and again before each Pi invocation."""

    def scratch(self, home, base=None, settings_extra=None):
        import argparse
        s = os.path.join(home, "s")
        with contextlib.redirect_stdout(io.StringIO()):
            codex_cache_ab.setup(argparse.Namespace(scratch=s, dry_base_url=None))
        for arm in "bcef":
            if base is not None:
                with open(os.path.join(s, f"agent-{arm}", "models.json"), "w") as f:
                    json.dump({"providers": {"openai-codex": {"apiKey": "$GT_CODEX_TOKEN", "baseUrl": base}}}, f)
            if settings_extra:
                path = os.path.join(s, f"agent-{arm}", "settings.json")
                with open(path) as f:
                    settings = json.load(f)
                with open(path, "w") as f:
                    json.dump({**settings, **settings_extra}, f)
        return s

    def start_run(self, s, *extra):
        out = os.path.join(os.path.dirname(s), "raw.jsonl")
        argv = ["ab", "run", "--scratch", s, "--outfile", out, "--smoke", *extra]
        # nothing past the check may be reached: the day, the login, any child
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(codex_cache_ab.DAY, "refusal", side_effect=AssertionError("reached the day")), \
                mock.patch.object(codex_cache_ab, "codex_login", side_effect=AssertionError("reached the login")), \
                mock.patch.object(codex_cache_ab.subprocess, "run", side_effect=AssertionError("reached a child")):
            codex_cache_ab.main()
        self.assertFalse(os.path.exists(out))

    def test_a_saved_base_url_on_8317_or_8787_is_refused_before_anything(self):
        import tempfile
        for port in FORBIDDEN:
            for base in (f"http://127.0.0.1:{port}/v1", f"http://localhost:{port}/v1", f"http://[::1]:{port}/v1",
                         f"http://0.0.0.0:{port}", f"127.0.0.1:{port}", f"https://gw.example:{port}/v1"):
                with tempfile.TemporaryDirectory() as home, \
                        mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
                    s = self.scratch(home, base)
                    for arms in ("b", "abcdef", "e"):
                        with self.assertRaisesRegex(SystemExit, "refused"):
                            self.start_run(s, "--arms", arms)

    def test_a_saved_port_under_any_name_is_refused(self):
        import tempfile
        for extra in ({"port": 8317}, {"gatewayPort": "8787"}, {"provider": {"gateway-port": 8317}},
                      {"proxy": ["http://localhost:8787"]}):
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
                s = self.scratch(home, settings_extra=extra)
                with self.assertRaisesRegex(SystemExit, "refused"):
                    self.start_run(s, "--arms", "b")

    def test_a_given_port_is_refused_whatever_the_arms(self):
        import tempfile
        for port in FORBIDDEN:
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
                s = self.scratch(home)
                for spelling in (["--port", str(port)], [f"--port={port}"]):
                    with self.assertRaisesRegex(SystemExit, "refused"):
                        self.start_run(s, "--arms", "b", *spelling)

    def test_a_folder_edited_during_the_run_is_refused_at_the_next_invocation(self):
        import argparse
        import tempfile
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
            s = self.scratch(home, "http://127.0.0.1:18530/v1")
            arms = codex_cache_ab.Arms.__new__(codex_cache_ab.Arms)
            arms.a, arms.s, arms.n = argparse.Namespace(port=0), s, 0
            with open(os.path.join(s, "agent-b", "models.json"), "w") as f:
                json.dump({"providers": {"openai-codex": {"baseUrl": "http://localhost:8317/v1"}}}, f)
            with mock.patch.object(codex_cache_ab, "codex_login", side_effect=AssertionError("reached the login")), \
                    mock.patch.object(codex_cache_ab.subprocess, "run", side_effect=AssertionError("reached Pi")), \
                    self.assertRaisesRegex(SystemExit, "refused"):
                arms.run_pi("b", "baseline", "x", "text")

    def test_arm_d_reaches_pi_on_a_legal_scratch_port(self):
        """The third review: check_port returned None, so arm d built http://127.0.0.1:None and exited before Pi
        started. On a port from the scratch range it reaches Pi, its base URL on that port."""
        import argparse
        import tempfile
        self.assertEqual(codex_cache_ab.check_port(18530), 18530)
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
            s = self.scratch(home)
            os.makedirs(os.path.join(s, "pmx"), exist_ok=True)
            with open(os.path.join(s, "pmx", "client.key"), "w") as f:
                f.write("fixture-key\n")
            arms = codex_cache_ab.Arms.__new__(codex_cache_ab.Arms)
            arms.a, arms.s, arms.n = argparse.Namespace(port=18530, extension="/nowhere/extension"), s, 0
            seen = []

            class ReachedPi(Exception):
                pass

            def pi(argv, env, **kw):
                seen.append((argv, env))
                raise ReachedPi()
            with mock.patch.object(codex_cache_ab, "codex_login", side_effect=AssertionError("arm d uses no login")), \
                    mock.patch.object(codex_cache_ab, "THE_DAY", None), \
                    mock.patch.object(codex_cache_ab.subprocess, "run", side_effect=pi), \
                    self.assertRaises(ReachedPi):
                arms.run_pi("d", "baseline", "x", "text")
            argv, env = seen[0]
            self.assertEqual(env["PROVIMUX_BASE_URL"], "http://127.0.0.1:18530")
            self.assertIn("provimux/" + codex_cache_ab.MODEL, argv)
            # a port outside the range or a forbidden one still stops arm d before Pi
            for port in (8317, 8787, 18600):
                arms.a.port = port
                with mock.patch.object(codex_cache_ab.subprocess, "run", side_effect=AssertionError("reached Pi")), \
                        self.assertRaisesRegex(SystemExit, "refused"):
                    arms.run_pi("d", "baseline", "x", "text")

    def test_a_clean_folder_passes_the_check(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": home}):
            s = self.scratch(home, "http://127.0.0.1:18530/v1")
            with open(os.path.join(s, "agent-b", "auth.json"), "w") as f:
                f.write("not read")   # a credential file is never read
            codex_cache_ab.check_saved_arms(s, "bcdef")

    def test_the_shared_saved_check(self):
        for bad in ({"a": "localhost:8317"}, {"port": "8787"}, [{"x": {"ProxyPort": 8317}}], "http://h:8787",
                    {"u": "http://h:notaport/v1"}):
            with self.assertRaisesRegex(SystemExit, "refused"):
                ports.check_saved(bad, "t")
        ports.check_saved({"port": 18530, "u": "http://127.0.0.1:18530/v1", "n": 8317, "t": "sse"}, "t")


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
