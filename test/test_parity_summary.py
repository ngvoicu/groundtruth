"""harness/parity_summary.py: a parity window's summary from its rows.

The golden case is the published Muse Ember window of 2026-12-03: every number of its committed summary, in the
module's one wording. The codex Sol window of 2026-12-02 adds samples not counted and the small sizes. Then a window
still running, the fields that must never be printed, harness/scan_secrets.py over the output, the edges and the
command. No network; temporary files only."""
import ast
import contextlib
import copy
import glob
import json
import os
import re
import subprocess
import sys
import io
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import parity_summary as PS  # noqa: E402
import scan_secrets as S  # noqa: E402

MUSE = os.path.join(ROOT, "results", "muse-2026-12-03")
CODEX = os.path.join(ROOT, "results", "parity-2026-12-02-codex")
CLAUDE = os.path.join(ROOT, "results", "parity-2026-12-05-claude")
SONNET = os.path.join(ROOT, "results", "parity-2026-12-08-claude-sonnet-1h")


def muse():
    return (PS.load(os.path.join(MUSE, "muse-ember.jsonl")),
            PS.load(os.path.join(MUSE, "muse-ember-upstream-public.jsonl")))


def before_end(rows):
    """The rows a window had written before its end row: a window still running."""
    return rows[:next(i for i, r in enumerate(rows) if r.get("kind") == "end")]


def per_arm(arm, size, minutes, warm_counted, not_counted, reads):
    return (f"  {arm:<8} {size:<10} {minutes:5.1f} min: {warm_counted}  not counted {not_counted}  reads {reads}  "
            "cold rounds")


class TestGoldenMuseEmber(unittest.TestCase):
    """Each line of the committed muse-ember-summary.txt, read with its own wording, is a line of the summary in the
    module's. Left out by design: reference_why and thinking (the operator's prose) and the header names the gateway
    changed (not a count)."""

    @classmethod
    def setUpClass(cls):
        rows, upstream = muse()
        cls.out = PS.summarize(rows, upstream)
        cls.lines = cls.out.splitlines()
        with open(os.path.join(MUSE, "muse-ember-summary.txt"), encoding="utf-8") as f:
            cls.committed = f.read().splitlines()

    def committed_line(self, prefix):
        return next(line for line in self.committed if line.startswith(prefix))

    def test_the_window_line(self):
        m = re.fullmatch(r"window (\S+) (\S+) start (\S+) arms \[(.*?)\] reference (\S+) ages \[(.*?)\] "
                         r"real_tokens (\d+) rounds (\d+)", self.committed_line("window "))
        route, model, t, arms, reference, ages, real_tokens, rounds = m.groups()
        arms = ", ".join(ast.literal_eval(f"[{arms}]"))
        ages = ", ".join(f"{a} s" for a in ast.literal_eval(f"[{ages}]"))
        expected = (f"window {route} {model} start {t}; arms {arms}; reference {reference}; ages {ages}; "
                    f"rounds {rounds}; effort low; size real; ")
        self.assertTrue(self.lines[0].startswith(expected), self.lines[0])
        self.assertTrue(self.lines[0].endswith(f"real_tokens {real_tokens}"))

    def test_the_versions(self):
        extensions = ast.literal_eval(self.committed_line("extensions ").split(" ", 1)[1])
        provimux = json.loads(self.committed_line("gateway settings ").split(" ", 2)[2])["provimux"]
        versions = next(line for line in self.lines if line.startswith("versions: "))
        for package, version in extensions.items():
            self.assertIn(f"{package} {version}", versions)
        self.assertIn(f"provimux {provimux['version']} ({provimux['commit']})", versions)

    def test_the_sizes_and_baselines(self):
        sizes = ast.literal_eval(self.committed_line("sizes ").split(" ", 1)[1])
        baselines = ", ".join(f"{arm} {n}" for arm, n in sizes["baselines"].items())
        self.assertIn(f"sizes: target {sizes['target']}, real {sizes['real']}, vendor_floor {sizes['vendor_floor']}; "
                      f"baselines {baselines}", self.lines)

    def test_every_control(self):
        expected, seen = [], {}
        for line in self.committed:
            m = re.fullmatch(r"control (\S+): warm (True|False) at (\S+), read (\d+) of (\d+)", line)
            if m:
                arm, warm, at, read, input_ = m.groups()
                seen[arm] = seen.get(arm, 0) + 1
                state = "warm" if warm == "True" else "cold"
                expected.append(f"  {arm} #{seen[arm]}: {state}, read {read} of {input_} at {at}")
        self.assertEqual(len(expected), 4)
        start = self.lines.index("controls:")
        self.assertEqual(self.lines[start + 1:start + 1 + len(expected)], expected)

    def test_every_arm_size_and_age(self):
        expected = []
        for line in self.committed:
            m = re.fullmatch(r"\s+(\S+)\s+(\S+)\s+([\d.]+) min: (\d+/\d+)\s+reads (\S+)\s+cold rounds (\[.*\])", line)
            if m:
                arm, size, minutes, warm_counted, reads, cold = m.groups()
                expected.append(per_arm(arm, size, float(minutes), warm_counted, 0, reads) + f" {cold}")
        self.assertEqual(len(expected), 4)
        self.assertEqual([line for line in self.lines if " min: " in line], expected)

    def test_every_comparison(self):
        expected = []
        for line in self.committed:
            m = re.fullmatch(r"\s+(\S+\|\S+\|\d+): n (\d+) b (\d+) c (\d+) p (\S+) (\S+)", line)
            if m:
                key, n, b, c, p, result = m.groups()
                expected.append(f"  {key}: {result} (n {n}, b {b}, c {c}, p {p})")
        self.assertEqual(len(expected), 2)
        start = self.lines.index("comparisons against gw (harness/parity_rule.py, from the end row):")
        self.assertEqual(self.lines[start + 1:start + 3], expected)

    def test_the_end_line(self):
        m = re.fullmatch(r"end (\S+) stopped (\S+) outcomes (\{.*?\}) observable (\{.*\})", self.committed_line("end "))
        reason, stopped, outcomes, observable = m.groups()
        outcomes, observable = ast.literal_eval(outcomes), ast.literal_eval(observable)
        self.assertIn(f"end {reason}; stopped {stopped}; samples {sum(outcomes.values())}; outcomes "
                      + ", ".join(f"{k} {v}" for k, v in outcomes.items()) + "; observable "
                      + ", ".join(f"{k} {v}" for k, v in observable.items()), self.lines)

    def test_the_requests_by_arm_and_role(self):
        total, by = self.committed_line("requests ").split(" ", 2)[1:]
        by = ast.literal_eval(by)
        by_arm_and_role = ", ".join(f"{arm} {role} {n}" for (arm, role), n in by.items())
        self.assertIn(f"requests {total}: {by_arm_and_role}", self.lines)

    def test_the_upstream_statuses(self):
        m = re.fullmatch(r"upstream (\d+) rows; by arm and status (\{.*\})", self.committed_line("upstream "))
        rows, by = m.group(1), ast.literal_eval(m.group(2))
        self.assertIn(f"upstream {rows} rows; by arm and status: "
                      + ", ".join(f"{arm} {status}: {n}" for (arm, status), n in by.items()), self.lines)

    def test_the_result(self):
        self.assertEqual(self.lines[-1], "result done; upstream complete")
        self.assertNotIn("not counted because:", self.lines)   # all 48 samples counted


class TestCodexSol(unittest.TestCase):
    """Samples not counted, the small sizes and every comparison, against the window's committed summary."""

    @classmethod
    def setUpClass(cls):
        cls.lines = PS.summarize(PS.load(os.path.join(CODEX, "codex-sol.jsonl"))).splitlines()
        with open(os.path.join(CODEX, "codex-sol-summary.txt"), encoding="utf-8") as f:
            cls.committed = f.read().splitlines()

    def test_every_arm_size_and_age(self):
        expected = []
        for line in self.committed:
            m = re.fullmatch(r"\s+(\S+)\s+(\S+)\s+([\d.]+) min: (\d+/\d+)\s+not counted (\d+) reads (\S+)", line)
            if m:
                arm, size, minutes, warm_counted, not_counted, reads = m.groups()
                expected.append(per_arm(arm, size, float(minutes), warm_counted, not_counted, reads))
        self.assertEqual(len(expected), 8)
        got = [line for line in self.lines if " min: " in line]
        self.assertEqual([line[:len(e)] for line, e in zip(got, expected)], expected)

    def test_every_comparison(self):
        line = next(line for line in self.committed if line.startswith("comparisons "))
        committed = json.loads(line.split(" ", 1)[1])
        for key, c in committed.items():
            self.assertIn(f"  {key}: {c['result']} (n {c['n']}, b {c['b']}, c {c['c']}, p {c['p']})", self.lines)

    def test_why_samples_were_not_counted(self):
        start = self.lines.index("not counted because:")
        self.assertEqual(self.lines[start + 1], "  6 x late")
        self.assertIn("  1 x priming 23105 tokens, outside 3% of 24000", self.lines)


class TestClaudeWindows(unittest.TestCase):
    def test_the_versions_row(self):
        lines = PS.summarize(PS.load(os.path.join(SONNET, "claude-sonnet-1h.jsonl"))).splitlines()
        versions = next(line for line in lines if line.startswith("versions: "))
        for version in ("pi 1.8.0", "claude_code 2.1.335", "pi_provimux 105.1.2", "provimux 8.1.17-pmx.1 (1e4556a63)"):
            self.assertIn(version, versions)

    def test_the_efforts_pi_sent(self):
        lines = PS.summarize(PS.load(os.path.join(CLAUDE, "claude-fable-1h.jsonl"))).splitlines()
        self.assertIn("efforts sent (Pi's requests): pi none 76; gw none 75", lines)
        self.assertNotIn("efforts sent", PS.summarize(muse()[0]))   # an end row without them

    def test_a_gateway_on_its_default_settings(self):
        lines = PS.summarize(PS.load(os.path.join(CLAUDE, "claude-fable-5m.jsonl"))).splitlines()
        self.assertTrue(lines[0].startswith("window claude-subscription claude-fable-5-2 start "), lines[0])
        self.assertFalse(any(line.startswith("versions: ") and "provimux" in line for line in lines))


class TestEveryPublishedWindow(unittest.TestCase):
    def test_each_summarizes_with_nothing_masked(self):
        """Every published window with its end row, with its upstream record when there is one: no error, and no mask
        in the summary (each mask in these would be a false one: the published rows hold nothing private)."""
        windows = 0
        for path in sorted(glob.glob(os.path.join(ROOT, "results", "*", "*.jsonl"))):
            rows = PS.load(path)
            if "upstream" in os.path.basename(path) or not any(r.get("kind") == "end" for r in rows):
                continue
            upstream = path[:-len(".jsonl")] + "-upstream-public.jsonl"
            out = PS.summarize(rows, PS.load(upstream) if os.path.exists(upstream) else None)
            with self.subTest(window=os.path.relpath(path, ROOT)):
                self.assertIsNone(re.search(r"<(path|token|id|account|e-mail|withheld)>", out))
            windows += 1
        self.assertGreaterEqual(windows, 50)


class TestLiveWindow(unittest.TestCase):
    def test_a_sample_by_its_public_name_and_no_session_id_anywhere(self):
        rows = before_end(muse()[0]) + [
            {"kind": "request", "arm": "pi", "role": "check", "sample": "gt-1a2b3c4d-pi-real-1800s-r1", "ok": False,
             "error_kind": "refused after gt-1a2b3c4d-gw-real-300s-r0"},
            {"kind": "request", "arm": "gw", "role": "prime", "sample": "gt-smoke2-gw-real-300s-r0", "ok": False}]
        out = PS.summarize(rows)
        self.assertIn("  pi check pi-real-1800s-r1: not ok; error refused after gw-real-300s-r0", out.splitlines())
        self.assertIn("  gw prime gw-real-300s-r0: not ok; error -", out.splitlines())
        self.assertNotIn("gt-", out)

    def setUp(self):
        self.rows = before_end(muse()[0])
        self.failed = {"kind": "request", "arm": "pi", "role": "check", "sample": "pi-real-1800s-r1", "ok": False,
                       "model_ok": False, "transport_ok": False, "limit_sign": True, "error_kind": "timeout",
                       "usage": {"input": 7654321}, "prompt": "a payload the summary must not carry"}

    def test_counts_by_kind_and_the_failed_requests_without_their_payload(self):
        out = PS.summarize(self.rows + [self.failed])
        lines = out.splitlines()
        self.assertIn("live: no end row yet", lines)
        kinds = next(line for line in lines if line.startswith("rows by kind: "))
        for kind in ("request", "sample", "control", "sizing", "meter"):
            n = sum(1 for r in self.rows + [self.failed] if r.get("kind") == kind)
            self.assertIn(f"{kind} {n}", kinds)
        self.assertIn("  pi check pi-real-1800s-r1: not ok, limit sign, model not shown, transport not shown; "
                      "error timeout", lines)
        for absent in ("7654321", "payload", "comparisons", "end done", "result "):
            self.assertNotIn(absent, out)

    def test_no_failed_request_and_warm_of_counted_so_far(self):
        lines = PS.summarize(self.rows).splitlines()
        start = lines.index("requests that failed or carried a sign (arm role sample: what; error kind):")
        self.assertEqual(lines[start + 1], "  none")
        samples = [r for r in self.rows if r.get("kind") == "sample" and r["arm"] == "gw" and r["age_s"] == 300]
        self.assertTrue(samples)
        warm = sum(1 for r in samples if r["warm"])
        self.assertIn(per_arm("gw", "real", 5.0, f"{warm}/{len(samples)}", 0, "34804-34932-35060") + " []", lines)


# Built at run time, so that this file holds no home path, e-mail address or token shape the commit scan would flag.
HOME_DIR = "/" + "Users" + "/zz-sentinel-user"
SENTINELS = ("zz-sentinel-user", "zz-limit-sentinel", "zz-account-sentinel", "zz-prompt-sentinel", "scratch-sentinel",
             "61.375", "62.4375", "zzsentinel", "sentinel.example", "/" + "Users" + "/", "/private/")


def with_sentinels(rows, upstream):
    """The window with a private value in every field the summary must never print, and in two reasons it does print."""
    rows, upstream = copy.deepcopy(rows), copy.deepcopy(upstream)
    for r in rows:
        kind = r.get("kind")
        if kind == "request":
            r["limit_headers"] = {"x-codex-primary-used-percent": "61.375", "x-zz": "zz-limit-sentinel"}
            r.update(account="zz-account-sentinel", prompt="zz-prompt-sentinel",
                     scratch="/private/var/scratch-sentinel")
        elif kind == "start":
            r["scratch"] = HOME_DIR + "/groundtruth-clients/parity/scratch-sentinel"
            r["reference_why"] = "notes in " + HOME_DIR + "/notes.md"
            r["drivers"]["session"]["settings"]["path"] = HOME_DIR + "/.pi/agent/settings.json"
        elif kind == "gateway":
            r["settings"]["copied"] = HOME_DIR + "/.provimux/config.yaml"
        elif kind == "end":
            r["meter"] = {"reading_first": 61.375, "reading_last": 62.4375}
            r["reason"] = "meter at 62.4375%: the owner's ceiling is 60%"
    first, second = [r for r in rows if r.get("kind") == "sample"][:2]
    first.update(outcome="not counted", not_counted_because=[
        "check: answered from " + HOME_DIR + "/x by zz" + "@" + "sentinel.example with sk"
        + "-zzsentinel0123456789abcdef", 'answered with "x-codex-primary-used-percent": "61.375"'])
    second.update(outcome="not checked", not_counted_because=[
        "meter: the window would bring the meter to about 62.4375%, at or past the owner's ceiling of 60%: "
        "nothing primed"])
    end_at = next(i for i, r in enumerate(rows) if r.get("kind") == "end")
    rows[end_at:end_at] = [{"kind": "meter", "reading_first": 61.375, "reading_last": 62.4375},
                           {"kind": "meter-reading", "reading_first": 61.375, "reading_last": 62.4375, "from": "gw"}]
    for u in upstream:
        u["account"] = "zz-account-sentinel"
    return rows, upstream


class TestNothingPrivateIsPrinted(unittest.TestCase):
    def setUp(self):
        self.rows, self.upstream = with_sentinels(*muse())

    def assert_clean(self, out):
        for sentinel in SENTINELS:
            self.assertNotIn(sentinel, out)

    def test_a_finished_window(self):
        out = PS.summarize(self.rows, self.upstream)
        self.assert_clean(out)
        self.assertIn("end meter at <withheld>: the owner's ceiling is 60%;", out)
        lines = out.splitlines()
        self.assertIn("  1 x check: answered from <path> by <e-mail> with <token>", lines)
        self.assertIn('  1 x answered with "x-codex-primary-used-percent": "<withheld>"', lines)
        self.assertIn("  1 x meter: the window would bring the meter to about <withheld>, at or past the owner's "
                      "ceiling of 60%: nothing primed", lines)

    def test_a_live_window(self):
        rows = before_end(self.rows)
        self.assertIn("meter-reading", {r.get("kind") for r in rows})
        failed = [{"kind": "request", "arm": "gw", "role": "check", "sample": "gw-real-300s-r1", "ok": False,
                   "error_kind": "refused at " + HOME_DIR + "/.codex/auth.json",
                   "limit_headers": {"x-zz": "zz-limit-sentinel"}},
                  {"kind": "request", "arm": "own", "role": "prime", "sample": "own-real-300s-r2", "ok": False,
                   "limit_sign": True, "error_kind": "quota (anthropic-ratelimit-unified-5h-utilization: 61.375)"}]
        out = PS.summarize(rows + failed, self.upstream)
        self.assert_clean(out)
        self.assertIn("  gw check gw-real-300s-r1: not ok; error refused at <path>", out)
        self.assertIn("  own prime own-real-300s-r2: not ok, limit sign; "
                      "error quota (anthropic-ratelimit-unified-5h-utilization: <withheld>)", out)

    def test_scrub_masks_what_the_scan_looks_for(self):
        self.assertEqual(PS.scrub("see ~/x and /tmp/y/z, a" + "@" + "b.example, Bearer " + "x" * 24),
                         "see <path> and <path>, <e-mail>, <token>")
        kept = ("deepseek/deepseek-pro-latest accounts/fireworks/models/qwen2p5-coder-32b-instruct "
                "meta-llama-3.1-405b-instruct-turbo-fp8 session|real|300 sha12:7c546dec1501 "
                "(harness/parity_rule.py) 11/12")
        self.assertEqual(PS.scrub(kept), kept)
        self.assertEqual(PS.scrub("key " + "a1" * 20), "key <token>")
        self.assertEqual(PS.scrub("route: the meter reads 61.5% now: no window at or above 60%; meter: the window "
                                  "would bring the week to about 12.3 points, past the owner's 10"),
                         "route: the meter reads <withheld> now: no window at or above 60%; meter: the window "
                         "would bring the week to about <withheld> points, past the owner's 10")
        self.assertEqual(PS.scrub('{"reading_last": 62.4, "x-codex-primary-reset-at": "1765900000"}'),
                         '{"reading_last": <withheld>, "x-codex-primary-reset-at": "<withheld>"}')


# Each way past `scrub` the review found, and what `scrub` makes of it. Built at run time: the commit scan reads
# this file.
HOME = "/" + "Users" + "/alice"
BYPASSES = (
    ("." + HOME + "/foo", ".<path>/foo"),
    ("x." + HOME + "/foo", "x.<path>/foo"),
    ("x./srv/clients/claude" + "-code/auth.json", "x.<path>/auth.json"),
    ('{\\"x-codex-primary-used-percent\\": \\"61\\"}', '{\\"x-codex-primary-used-percent\\": \\"<withheld>\\"}'),
    ("{'anthropic-ratelimit-unified-5h-utilization': '0.61', 'reading_last': 62.4}",
     "{'anthropic-ratelimit-unified-5h-utilization': '<withheld>', 'reading_last': <withheld>}"),
    ("x-ratelimit-remaining-requests: 4999", "x-ratelimit-remaining-requests: <withheld>"),
    ("quota_remaining=12", "quota_remaining=<withheld>"),
    ("used_percent: 61", "used_percent: <withheld>"),
    ("utilization=0.61", "utilization=<withheld>"),
    ('"reading_first": 61.375', '"reading_first": <withheld>'),
    ("key=sk" + "-projA1b2C3d4E5f6G7h8", "key=<token>"),
    ("token=eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig", "token=<token>"),
    ("auth=Bear" + "er AbC123dEf456GhI789", "auth=<token>"),
    ("Authorization: Bas" + "ic dXNlcjpwYXNzd29yZA==", "Authorization: <token>"),
    ("authorization: bear" + "er abcDEF123456789xyz", "authorization: <token>"),
    ("check of gt-1a2b3c4d-gw-real-300s-r1 refused", "check of gw-real-300s-r1 refused"),
)


class TestEveryBypassIsClosed(unittest.TestCase):
    def test_each_is_masked(self):
        for text, masked in BYPASSES:
            with self.subTest(text=text):
                self.assertEqual(PS.scrub(text), masked)

    def test_the_harness_words_stay(self):
        kept = "basic settings; a limit, quota or wait sign in an answer; error quota; the window's quota is 12"
        self.assertEqual(PS.scrub(kept), kept)


def scan(folder):
    """harness/scan_secrets.py over `folder`, its credential sources off (no file of this machine is read)."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("SCAN_") and k != "GROUNDTRUTH_CLIENT_HOME" and k not in S.KEY_ENVS}
    env.update({v: "/nonexistent" for v in S.OPT_IN + ("SCAN_CLIENT_HOME",)})
    return subprocess.run([sys.executable, os.path.join(ROOT, "harness", "scan_secrets.py"), folder],
                          env=env, capture_output=True, text=True, timeout=120)


class TestTheScanFindsNothing(unittest.TestCase):
    def test_every_summary_scans_clean(self):
        rows, upstream = muse()
        private, private_upstream = with_sentinels(rows, upstream)
        outputs = {"finished.txt": PS.summarize(rows, upstream), "live.txt": PS.summarize(before_end(rows)),
                   "finished-private.txt": PS.summarize(private, private_upstream),
                   "live-private.txt": PS.summarize(before_end(private), private_upstream)}
        with tempfile.TemporaryDirectory() as d:
            for name, text in outputs.items():
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(text + "\n")
            p = scan(d)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("4 files scanned", p.stdout)
        self.assertIn("CLEAN", p.stdout)

    def test_every_bypass_scans_clean_once_masked(self):
        with tempfile.TemporaryDirectory() as d:
            for i, (text, _) in enumerate(BYPASSES):
                with open(os.path.join(d, f"bypass-{i}.txt"), "w", encoding="utf-8") as f:
                    f.write(PS.scrub(text) + "\n")
            p = scan(d)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"{len(BYPASSES)} files scanned", p.stdout)
        self.assertIn("CLEAN", p.stdout)

    def test_the_scan_is_not_blind_here(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "unscrubbed.txt"), "w", encoding="utf-8") as f:
                f.write("read 0 of 35236 at " + HOME_DIR + "/x\n")
            p = scan(d)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("a home folder path", p.stdout)
        with tempfile.TemporaryDirectory() as d:   # the bypasses unmasked: a home path and a state folder
            with open(os.path.join(d, "unscrubbed.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(text for text, _ in BYPASSES[:3]) + "\n")
            p = scan(d)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)


class TestEdges(unittest.TestCase):
    def test_no_rows(self):
        self.assertEqual(PS.summarize([]), "no rows: nothing to summarize")
        self.assertEqual(PS.summarize([], []), "no rows: nothing to summarize")

    def test_without_the_upstream_record(self):
        out = PS.summarize(muse()[0])
        self.assertFalse(any(line.startswith("upstream ") for line in out.splitlines()))
        self.assertTrue(out.endswith("result done; upstream complete"))

    def test_an_end_row_without_comparisons(self):
        rows = copy.deepcopy(muse()[0])
        for r in rows:
            if r.get("kind") == "end":
                del r["comparisons"]
        out = PS.summarize(rows)
        self.assertIn("comparisons: none in the end row", out.splitlines())
        self.assertNotIn("comparisons against", out)

    def test_rows_without_start_sizes_or_a_control_request(self):
        rows = [{"kind": "control", "arm": "gw", "control": 1, "warm": True, "age_s": 30.0},
                {"kind": "sample", "arm": "gw", "size": "real", "age_s": 300, "round": 0, "outcome": "counted",
                 "warm": True, "check_cache_read": 100},
                {"kind": "sample", "arm": "gw", "size": "real", "age_s": 300, "round": 1, "outcome": "not counted"}]
        lines = PS.summarize(rows).splitlines()
        self.assertEqual(lines[:2], ["controls:", "  gw #1: warm, read ? of ?"])
        self.assertIn(per_arm("gw", "real", 5.0, "1/1", 1, "100-100-100") + " []", lines)

    def test_a_control_row_reads_the_check_just_before_it(self):
        # a check that raised wrote its request row and no control row: the next check's request is the one read
        rows = [{"kind": "request", "arm": "gw", "role": "control", "sample": "gw-c-1", "ok": False, "usage": None},
                {"kind": "request", "arm": "gw", "role": "control", "sample": "gw-c-2",
                 "t": "2026-12-03T10:07:04+00:00", "ok": True, "usage": {"input": 35099, "cache_read": 34932}},
                {"kind": "control", "arm": "gw", "control": 1, "warm": True, "age_s": 30.0}]
        self.assertEqual(PS.summarize(rows).splitlines()[:2],
                         ["controls:", "  gw #1: warm, read 34932 of 35099 at 10:07:04Z"])

    def test_broken_arms_in_both_shapes_of_the_end_row(self):
        for broken in (["own"], {"own": {"samples": 36, "why": "late"}}):
            rows = copy.deepcopy(muse()[0])
            for r in rows:
                if r.get("kind") == "end":
                    r["broken"] = broken
            self.assertIn("observable own False, gw True, session True; broken own", PS.summarize(rows))

    def test_rows_that_are_not_objects_and_fields_of_odd_shapes(self):
        rows = [None, 123, [], "str",
                {"kind": "start", "arms": ["gw"], "reference": "gw", "drivers": {"gw": None}},
                {"kind": "sample", "arm": None, "size": None, "age_s": "300", "round": None, "outcome": "counted",
                 "warm": False, "check_cache_read": 5},
                {"kind": "sample", "arm": "gw", "size": "real", "age_s": 300, "round": "r2", "outcome": "counted"},
                {"kind": "sample", "arm": "gw", "size": "real", "age_s": 300, "round": 1, "outcome": "counted"},
                {"kind": "sample", "arm": "gw", "size": "real", "age_s": 300, "round": 0, "outcome": "not counted",
                 "not_counted_because": "late"},
                {"kind": "sample", "arm": "gw", "size": "real", "age_s": 300, "round": 3, "outcome": "not counted",
                 "not_counted_because": {"why": "late"}},
                {"kind": "request", "arm": ["gw"], "role": None, "usage": "n/a"},
                {"kind": "end", "reason": "done", "comparisons": {"gw|real|300": "n/a"}, "outcomes": [], "broken": "gw",
                 "efforts_sent": {"gw": "low"}}]
        lines = PS.summarize(rows, [None, "x", {"arm": "gw", "upstream": "n/a"}]).splitlines()
        for line in ("comparisons: none in the end row",
                     "end done; stopped None; samples None; outcomes none; observable none",
                     "not counted because:", "  1 x late", "requests 1: ['gw'] None 1",
                     "efforts sent (Pi's requests): gw none",
                     per_arm("gw", "real", 5.0, "0/2", 2, "none") + " [1, 'r2']",
                     per_arm("None", "None", 0.0, "0/1", 0, "5-5-5") + " [None]",
                     "upstream 1 rows; by arm and status: gw None: 1"):
            self.assertIn(line, lines)

    def test_lines_that_are_not_json_objects(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "raw.jsonl")
            with open(path, "w", encoding="utf-8") as f:
                f.write('null\n123\n[]\n"str"\n\n{"kind": "start"}\n{"kind": "sam\n')
            with contextlib.redirect_stderr(io.StringIO()) as err:
                rows = PS.load(path)
        self.assertEqual(rows, [{"kind": "start"}])
        self.assertEqual(err.getvalue(), "raw.jsonl: 5 line(s) not a JSON object, skipped\n")

    def test_an_incomplete_upstream_record(self):
        rows = copy.deepcopy(muse()[0])
        for r in rows:
            if r.get("kind") == "result":
                r["upstream"] = {"complete": False, "why": "not written (OSError)"}
        self.assertTrue(PS.summarize(rows).endswith("result done; upstream incomplete (not written (OSError))"))


class TestTheCommand(unittest.TestCase):
    def run_command(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "harness", "parity_summary.py"), *args],
                              capture_output=True, text=True, timeout=60)

    def test_prints_the_summary_and_nothing_else(self):
        raw = os.path.join(MUSE, "muse-ember.jsonl")
        upstream = os.path.join(MUSE, "muse-ember-upstream-public.jsonl")
        p = self.run_command(raw, "--upstream", upstream)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, PS.summarize(*muse()) + "\n")
        self.assertEqual(p.stderr, "")

    def test_a_last_line_still_being_written(self):
        with open(os.path.join(MUSE, "muse-ember.jsonl"), encoding="utf-8") as f:
            text = f.read()
        with tempfile.TemporaryDirectory() as d:
            raw = os.path.join(d, "raw.jsonl")
            with open(raw, "w", encoding="utf-8") as f:
                f.write(text[:text.index('{"kind": "end"')] + '{"kind": "samp')
            p = self.run_command(raw)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("live: no end row yet", p.stdout)
        self.assertEqual(p.stderr, "raw.jsonl: 1 line(s) not a JSON object, skipped\n")


if __name__ == "__main__":
    unittest.main()
