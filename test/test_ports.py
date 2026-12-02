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

FORBIDDEN = (8317, 8787)
GATEWAY_ARGS = ["--model", "claude-fable-5-2", "--login", "claude", "--ages", "4,6,15,30,55,65", "--scratch", "/nowhere",
                "--extension", "/nowhere", "--outfile", "/nowhere/x.jsonl", "--budget", "1", "--price-in", "1",
                "--price-cached", "1", "--price-write", "1", "--price-out", "1"]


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
    # a port set by name or flag (port = 8317, --port 8787, "port": 8317), or after any host (http://$H:8317)
    PORT = re.compile(r"(?:\bport\w*[\"']?\s*[:=]\s*|--port[= ]\s*|[\w\]})]:)[\"']?(?:8317|8787)\b", re.I)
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
                if name.endswith(cls.CODE) or os.access(path, os.X_OK):
                    yield path
                    continue
                try:
                    with open(path, "rb") as f:
                        if f.read(2) == b"#!":
                            yield path
                except OSError:
                    pass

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
        out = []
        for path in self.code_files(root):
            rel = os.path.relpath(path, root)
            if rel in self.EXCEPT or rel in self.TESTS:
                continue
            with open(path, errors="replace") as f:
                hits = [f"{rel}:{n}: {line.strip()}" for n, line in enumerate(f, 1)
                        if self.ADDRESS.search(line) or self.PORT.search(line)]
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
                 "PORT = 8787", "--port 8317", '{"port": 8787}']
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


if __name__ == "__main__":
    unittest.main()
