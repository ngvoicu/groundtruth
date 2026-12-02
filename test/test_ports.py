"""Ports 8317 (the owner's live gateway) and 8787 (reserved) are refused everywhere groundtruth sends from, and a
gateway it measures through is a scratch one on 127.0.0.1:18500-18599 (harness/ports.py). Nothing here sends anything.

    python3 -m unittest test.test_ports
"""
import contextlib
import io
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
    """No runner is wired to 8317 or 8787: no code names them as an address. The one exception is discovery, which
    reads the owner's Provimux's model lists (a management request, no model request; docs/discovery.md)."""

    ADDRESS = re.compile(r"(127\.0\.0\.1|localhost)[\"']?\s*[:,]\s*(8317|8787)\b")
    EXCEPT = {os.path.join("harness", "discover.py")}

    def test_no_code_names_them_as_an_address(self):
        found = []
        for folder, ext in (("harness", ".py"), ("scripts", ""), ("src", ".ts"), ("plan", ".sh")):
            for d, _, files in os.walk(os.path.join(ROOT, folder)):
                for name in files:
                    if not name.endswith(ext) or "__pycache__" in d:
                        continue
                    rel = os.path.relpath(os.path.join(d, name), ROOT)
                    if rel in self.EXCEPT:
                        continue
                    with open(os.path.join(d, name), errors="replace") as f:
                        for n, line in enumerate(f, 1):
                            if self.ADDRESS.search(line):
                                found.append(f"{rel}:{n}: {line.strip()}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
