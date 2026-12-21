"""The whole-prompt size of a run of harness/agent_gateway.py (docs/cache-parity.md, task P12): the block sized to a
target (default 24,000 tokens) within 3%, the target in the start line, and build_observed.py's prompt_tokens on every
cache run (from the start line; from the run's own primings on the files of 2026-11-27; null where none is known).

No network: the stand-in run uses a stand-in gateway on loopback (a free port, never 8317 or 8787), a stand-in `pi`
and a stand-in `provimux` on PATH, and a clock that skips the waits.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import argparse
import hashlib
import http.server
import importlib.util
import json
import os
import stat
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "harness"))
import agent_gateway as ag  # noqa: E402
import mac_rule  # noqa: E402

spec = importlib.util.spec_from_file_location("build_observed_p12", os.path.join(ROOT, "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)

MARKER = "a." + "q1w2e3r4t5y6u7i8o9p0"  # built so that no file holds it whole
MODEL = "gpt-6.2-sol"
FORBIDDEN = (8317, 8787)


class Sizing(unittest.TestCase):
    def test_within_three_percent(self):
        self.assertTrue(ag.within_target(24720, 24000))
        self.assertTrue(ag.within_target(23280, 24000))
        self.assertFalse(ag.within_target(24721, 24000))
        self.assertFalse(ag.within_target(23279, 24000))
        self.assertFalse(ag.within_target(None, 24000))

    def test_block_words(self):
        self.assertEqual(ag.block_words(24000, 1200, 2.5), 9120)
        self.assertEqual(ag.block_words(2900, 1111, 2.5), 716)
        self.assertIsNone(ag.block_words(1300, 1200, 2.5))  # no room for a block of 100 words
        self.assertIsNone(ag.block_words(24000, 1200, None))

    def test_tokens_per_word(self):
        self.assertAlmostEqual(ag.tokens_per_word(2879, 1111, 700), 2.5257, places=3)
        self.assertIsNone(ag.tokens_per_word(1000, 1111, 700))

    def test_the_default_is_the_realistic_size(self):
        base = ["--model", "m", "--login", "codex", "--ages", "5", "--scratch", "s", "--gateway-port", "18520", "--extension", "e",
                "--outfile", "o", "--budget", "1", "--price-in", "1", "--price-cached", "1", "--price-write", "1",
                "--price-out", "1"]
        a = ag.parse_args(base)
        self.assertEqual((a.prompt_tokens, a.words), (24000, None))
        self.assertEqual(ag.parse_args(base + ["--prompt-tokens", "2900"]).prompt_tokens, 2900)
        self.assertEqual(ag.parse_args(base + ["--words", "700"]).words, 700)
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            ag.parse_args(base + ["--words", "700", "--prompt-tokens", "2900"])


# --- the stand-in run ---------------------------------------------------------------------------------------------

PI = r'''#!{python}
"""A stand-in for Pi: one session per --session-id in --session-dir, one model request per run to the address in
PROVIMUX_BASE_URL. Its own prompt is short; the stand-in gateway counts it as Pi's."""
import json, os, sys, urllib.request
argv = sys.argv[1:]
if argv == ["--version"]:
    print("0.0.0-standin"); sys.exit(0)
def opt(name):
    return argv[argv.index(name) + 1]
sdir, sid, model, text = opt("--session-dir"), opt("--session-id"), opt("--model"), argv[-1]
path = os.path.join(sdir, sid + ".json")
history = json.load(open(path)) if os.path.exists(path) else []
history.append({{"role": "user", "content": text}})
body = json.dumps({{"model": model.split("/", 1)[1], "stream": True, "prompt_cache_key": sid,
                    "instructions": "stand-in", "input": history}}).encode()
req = urllib.request.Request(os.environ["PROVIMUX_BASE_URL"] + "/v1/responses", data=body,
                             headers={{"Content-Type": "application/json",
                                       "Authorization": "Bearer " + os.environ["PROVIMUX_API_KEY"]}})
raw = urllib.request.urlopen(req, timeout=60).read().decode()
history.append({{"role": "assistant", "content": "OK"}})
json.dump(history, open(path, "w"))
print("OK")
'''

PROVIMUX = '''#!/bin/sh
echo "Provimux Version: 0.0.0-standin (based on CLIProxyAPI 0.0.0) by providers.dev, Commit: standin"
'''


class StandIn:
    """A gateway on loopback: lists one login for the model, answers /v1/responses with the usage a provider would
    report. Pi's own prompt counts `own` tokens, every word of a message `per_word` (with a jitter of up to 0.5% per
    message, so that two blocks of one length differ as real ones do); a request read again under the same cache key
    reads its earlier prompt, in steps of 128 tokens. `drift` multiplies the cost of a word by itself after every
    priming (a backend whose counting the run cannot follow)."""

    def __init__(self, own=1175, per_word=2.8, drift=1.0):
        self.own, self.per_word, self.drift = own, per_word, drift
        self.cache, self.requests = {}, []
        st = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def reply(self, status, data, ctype="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Provimux-Account", MARKER)
                self.send_header("X-Cpa-Auth-Kind", "oauth")
                self.send_header("X-Cpa-Auth-Provider", "codex")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                data = {"data": [{"id": MODEL, "accounts": [{"provider": "codex", "kind": "oauth", "account": MARKER}]}]}
                self.reply(200, json.dumps(data).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                tokens = st.own
                for m in body["input"]:
                    words = len(m["content"].split())
                    jitter = int(hashlib.sha256(m["content"].encode()).hexdigest()[:4], 16) / 0xFFFF * 0.01 - 0.005
                    tokens += round(words * st.per_word * (1 + jitter)) if m["role"] == "user" else 1
                key = body["prompt_cache_key"]
                read = min(st.cache.get(key, 0), tokens) // 128 * 128
                if key not in st.cache:
                    st.per_word *= st.drift
                st.cache[key] = tokens
                st.requests.append({"key": key, "input": tokens, "read": read})
                ev = {"type": "response.completed", "response": {"model": body["model"], "usage": {
                    "input_tokens": tokens, "input_tokens_details": {"cached_tokens": read}, "output_tokens": 1}}}
                self.reply(200, ("data: " + json.dumps(ev) + "\n\n").encode(), "text/event-stream")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        assert self.port not in FORBIDDEN

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


class Clock:
    """time for agent_gateway: real time plus the waits it skipped."""

    def __init__(self):
        self.skipped = 0.0

    def time(self):
        return time.time() + self.skipped

    def sleep(self, s):
        self.skipped += max(0.0, s)


def stand_in_run(test, **gateway):
    """One run of agent_gateway.Run against the stand-ins, at the default target; returns (rows, gateway)."""
    tmp = tempfile.mkdtemp(prefix="gt-p12-")
    test.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
    bin_ = os.path.join(tmp, "bin")
    ext = os.path.join(tmp, "ext")
    scratch = os.path.join(tmp, "scratch")
    for d in (bin_, ext, scratch):
        os.makedirs(d)
    for name, text in (("pi", PI.format(python=sys.executable)), ("provimux", PROVIMUX)):
        p = os.path.join(bin_, name)
        with open(p, "w") as f:
            f.write(textwrap.dedent(text))
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    with open(os.path.join(ext, "package.json"), "w") as f:
        json.dump({"version": "0.0.0-standin"}, f)
    out = os.path.join(tmp, "run.jsonl")
    # documented_s: what parse_args takes from gateway_ages; the Codex plan documents no lifetime of its own
    a = argparse.Namespace(model=MODEL, login="codex", ages=[5], documented_s=[], extend=0, replicas=2, words=None,
                           prompt_tokens=ag.REALISTIC_TOKENS, thinking="low", delay=0, gap=0, scratch=scratch,
                           extension=ext, outfile=out, budget=1e9, lazy_extend=False,
                           price_in=0, price_cached=0, price_write=0, price_out=0)
    with StandIn(**gateway) as gw, \
            mock.patch.object(ag, "GATEWAY", ("127.0.0.1", gw.port)), \
            mock.patch.object(ag, "time", Clock()), \
            mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"],
                                         "PROVIMUX_API_KEY": "standin-client-key"}), \
            mock.patch("builtins.print"):
        run = ag.Run(a)
        try:
            run.main()
        finally:
            run.out.close()
            run.lockfile.close()
    with open(out) as f:
        return [json.loads(x) for x in f if x.strip()], gw


class StandInRun(unittest.TestCase):
    def test_a_1200_token_baseline_primes_within_3_percent_of_the_target(self):
        rows, gw = stand_in_run(self)
        start, end = rows[0], rows[-1]
        self.assertEqual(start["prompt_tokens"], 24000)
        self.assertIsNone(start["words"])
        self.assertEqual(end["reason"], "done")
        base = next(r for r in rows if r.get("role") == "baseline")
        self.assertEqual(base["usage"]["input"], 1200)
        # The first estimate (2.5 tokens a word) is 11% high on this backend (2.8): that control is not checked,
        # and the next one, primed at the corrected length, is.
        sizes = [r for r in rows if r.get("kind") == "size"]
        self.assertEqual([s["within"] for s in sizes], [False, True])
        self.assertTrue(any(r.get("kind") == "not-checked" and r["target_age_s"] == 30 for r in rows))
        primes = [r for r in rows if r.get("role") == "prime"]
        self.assertEqual(len(primes), 4)  # the control twice, then the two samples
        for p in primes[1:]:
            self.assertTrue(ag.within_target(p["usage"]["input"], 24000), p["usage"]["input"])
        checks = [r for r in rows if r.get("role") in ("check", "control")]
        self.assertEqual(len(checks), 3)
        self.assertTrue(all(c["counted"] and c["warm"] for c in checks), checks)
        self.assertEqual(len(gw.requests), 1 + 4 + 3)

    def test_still_outside_after_one_correction_stops_before_any_sample(self):
        rows, gw = stand_in_run(self, drift=1.2)
        self.assertIn("outside 3% of the target", rows[-1]["reason"])
        self.assertIn("after one correction", rows[-1]["reason"])
        self.assertEqual([r["role"] for r in rows if r.get("kind") == "request"], ["baseline", "prime", "prime"])
        self.assertFalse(any(r.get("role") in ("check", "control") for r in rows))

    def test_a_sample_primed_outside_the_target_is_not_counted(self):
        run = ag.Run.__new__(ag.Run)
        run.a = argparse.Namespace(model=MODEL)
        run.intended, run.target = [MARKER], 24000
        one = {"calls": 1, "status": 200, "account": MARKER, "answer_model": MODEL}
        ok, why = run.counted({**one, "usage": {"input": 25000}}, {**one, "usage": {"input": 25022}})
        self.assertFalse(ok)
        self.assertIn("outside 3% of the target 24000", why[0])
        self.assertTrue(run.counted({**one, "usage": {"input": 24500}}, {**one, "usage": {"input": 24522}})[0])


# --- build_observed.py --------------------------------------------------------------------------------------------

START = {"kind": "start", "tool": "agent_gateway", "client": "pi+cliproxyapi", "t": "2026-11-30T10:00:00.000+00:00",
         "intended": ["codex-login-1"], "accounts": [], "model": "m", "thinking": "low", "pi": "1.7.0",
         "pi_provimux": "105.0.8", "provimux": "Provimux Version: 8.1.8-pmx.1 (based on CLIProxyAPI 8.1.8)",
         "transport": "sse", "cache_warming": "off"}


def gateway_rows(primes, target="absent"):
    """A published run: a control and a 2.5-minute check per priming size, each counted."""
    start = dict(START)
    if target != "absent":
        start["prompt_tokens"] = target
    rows = [start]
    for i, size in enumerate(primes):
        q = [{"method": "POST", "path": "/v1/responses", "status": 200, "account": "codex-login-1"}]
        rows.append({"kind": "request", "role": "prime", "sample": f"s{i}", "calls": 1, "account": "codex-login-1",
                     "requests": q, "usage": {"input": size, "cache_read": 0, "cache_write": None, "output": 1}})
        rows.append({"kind": "request", "role": "control" if i == 0 else "check", "sample": f"s{i}", "calls": 1,
                     "account": "codex-login-1", "answer_model": "m", "requests": q, "counted": True, "warm": True,
                     "target_age_s": 30 if i == 0 else 150, "age_s": 30.0 if i == 0 else 150.0,
                     "prime_usage": {"input": size}, "usage": {"input": size + 20, "cache_read": size}})
    rows.append({"kind": "end", "reason": "done"})
    return rows


class Builder(unittest.TestCase):
    def build(self, rows):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "R.jsonl"), "w") as f:
                f.write("".join(json.dumps(r) + "\n" for r in rows))
            bo.ROOT = root
            entry = {"id": "x/R", "file": "results/R.jsonl", "route": "codex-subscription", "client": "pi+cliproxyapi",
                     "model": "m"}
            return bo.build_cache({"runs": [entry]})[0]

    def test_the_start_lines_target_is_carried(self):
        self.assertEqual(self.build(gateway_rows([24100, 23900], target=24000))["prompt_tokens"], 24000)

    def test_a_counted_check_outside_3_percent_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "outside 3% of the run's prompt_tokens"):
            self.build(gateway_rows([24100, 24800], target=24000))

    def test_a_target_that_is_not_a_number_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "not a positive number"):
            self.build(gateway_rows([24100], target="24k"))

    def test_an_older_file_gives_the_median_of_its_primings(self):
        self.assertEqual(self.build(gateway_rows([2842, 2897, 2879]))["prompt_tokens"], 2879)
        self.assertEqual(self.build(gateway_rows([2842, 2897]))["prompt_tokens"], 2870)  # 2869.5, rounded up

    def test_a_file_whose_start_says_null_reads_its_primings(self):
        self.assertEqual(self.build(gateway_rows([7021, 7062, 7138], target=None))["prompt_tokens"], 7062)

    def test_no_answered_priming_is_null(self):
        rows = [r for r in gateway_rows([2900, 2900]) if r.get("role") != "prime"]
        self.assertIsNone(self.build(rows)["prompt_tokens"])

    def test_a_run_of_another_tool_is_null(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "P.json"), "w") as f:
                json.dump({"probeVersion": "0.3.5", "startedAt": "2026-11-27T10:00:00.000Z", "control": {"warm": True},
                           "checks": [{"targetAgeMs": 150000, "actualAgeMs": 150000, "warm": True}]}, f)
            bo.ROOT = root
            e = bo.build_cache({"runs": [{"id": "x/P", "file": "results/P.json", "route": "codex-subscription",
                                          "client": "cliproxyapi", "model": "m"}]})[0]
            self.assertIn("prompt_tokens", e)
            self.assertIsNone(e["prompt_tokens"])


class Published(unittest.TestCase):
    """observed.json as committed."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "observed.json")) as f:
            cls.cache = json.load(f)["cache"]
        with open(os.path.join(ROOT, "observed", "manifest.json")) as f:
            cls.files = {r["id"]: r["file"] for r in json.load(f)["runs"]}

    def gateway_runs(self):
        out = []
        for e in self.cache:
            path = os.path.join(ROOT, e["source"])
            if path.endswith(".jsonl"):
                with open(path) as f:
                    if json.loads(f.readline()).get("tool") == "agent_gateway":
                        out.append(e)
        return out

    def test_every_cache_run_has_the_key(self):
        self.assertTrue(all("prompt_tokens" in e for e in self.cache))

    def test_every_agent_gateway_run_carries_its_size(self):
        runs = self.gateway_runs()
        self.assertEqual(len(runs), 6)
        for e in runs:
            self.assertIsInstance(e["prompt_tokens"], int, e["id"])
        # A parity window's arms carry the window's size (from 2026-11-30); every other run none. On the Muse
        # subscription the vendor floor raised it: Muse Code's own prompt is about 32,400 tokens (2026-12-03).
        sizes = {"claude-subscription": 32000, "meta-subscription": 35000}
        parity = [e for e in self.cache if e.get("parity_arm")]
        self.assertTrue(parity and all(e["prompt_tokens"] == sizes.get(e["route"], 24000) for e in parity))
        # A run of harness/probe.py: the median of its primings as the provider counted them (from 2026-12-01, where
        # the client reported a count of 1,000 tokens or more); pre-0.3.7 TypeScript probe runs none (the 0.3.7 Google
        # C2 ladders record their priming medians).
        others = [e for e in self.cache if e not in runs and e not in parity]
        c2 = {e["id"]: e["prompt_tokens"] for e in others
              if e["id"] in ("google-api-2026-12-20/gemini-4-hydrogen", "google-api-2026-12-21/gemini-helium")}
        self.assertEqual(c2, {
            "google-api-2026-12-20/gemini-4-hydrogen": 22680,
            "google-api-2026-12-21/gemini-helium": 22699,
        })
        self.assertTrue(all(e["prompt_tokens"] is None for e in others
                            if e["source"].endswith(".json") and e["id"] not in c2))
        cx1 = next(e for e in self.cache if e["id"] == "own-clients-2026-11-24/CX1")
        self.assertEqual(cx1["prompt_tokens"], 24314)
        self.assertIsNone(next(e for e in self.cache if e["id"] == "harness-2026-11-07/H10")["prompt_tokens"])

    def test_s2_reads_about_2850(self):
        s2 = next(e for e in self.cache if e["id"] == "agent-gateway-2026-11-27/S2")
        self.assertEqual(s2["prompt_tokens"], 2879)  # the median of its 13 primings, 2,836 to 2,897
        self.assertLess(abs(s2["prompt_tokens"] - 2850), 0.03 * 2850)


def setUpModule():
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    mac_rule.restore()


if __name__ == "__main__":
    unittest.main()
