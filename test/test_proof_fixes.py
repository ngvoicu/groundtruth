"""The seven findings of the proof-field review (T-1336), each through the normal build path (build_cache,
build_limits, read_run, parity_backfill as build() calls them), and G7's planner. Nothing is sent.

    python3 -m unittest discover -s test -p "test_proof_fixes.py"
"""
import contextlib
import copy
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("build_observed", os.path.join(ROOT, "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)
sys.path.insert(0, os.path.join(ROOT, "harness"))

with open(os.path.join(ROOT, bo.MANIFEST)) as f:
    MANIFEST = json.load(f)
RUNS = {r["id"]: r for r in MANIFEST["runs"]}
WINDOW = "results/parity-2026-11-30-openai-key/openai-sol.jsonl"   # arms pi, gw, session


def codes(p):
    return [r.split(":")[0] for r in p["reasons"]]


def read_rows(path, root=ROOT):
    with open(os.path.join(root, path)) as f:
        return [json.loads(x) for x in f if x.strip()]


def write_rows(root, path, rows):
    os.makedirs(os.path.join(root, os.path.dirname(path)), exist_ok=True)
    with open(os.path.join(root, path), "w") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


@contextlib.contextmanager
def at_root(root):
    old, bo.ROOT = bo.ROOT, root
    try:
        yield root
    finally:
        bo.ROOT = old


def build(*ids, **override):
    """build_cache over the manifest's runs `ids`, as build() runs it."""
    return {e["id"]: e for e in bo.build_cache({"runs": [dict(RUNS[i], **override) for i in ids]})}


class F1TheSizeHasTwoBounds(unittest.TestCase):
    def test_devin_s_own_client_ladders_primed_at_30k_are_above_the_bar(self):
        got = build("own-clients-2026-11-24/DV1")["own-clients-2026-11-24/DV1"]
        self.assertGreater(got["prompt_tokens"], 24000 * 1.03)
        self.assertIn("size_above_realistic", codes(got["proof"]))
        self.assertFalse(got["proof"]["met"])

    def test_the_bounds(self):
        base = {"id": "x", "route": "openai-api", "client": "pi", "model": "m", "options": {}, "date": "2026-11-30",
                "tools": {**bo.NO_TOOLS, "pi": "1.7.0"}, "counts": True, "why_not": None, "stands": True,
                "thin_ages_s": [], "unchecked_between_s": None, "unchecked_documented_age_s": None, "first_miss_s": 0,
                "checks": []}
        for size, code in ((23279, "size_below_realistic"), (23280, None), (24720, None), (24721, "size_above_realistic"),
                           (30221, "size_above_realistic")):
            got = [r.split(":")[0] for r in bo.cache_reasons({**base, "prompt_tokens": size}) if r.startswith("size_")]
            self.assertEqual(got, [code] if code else [], size)

    def test_the_published_file(self):
        with open(os.path.join(ROOT, bo.OUT)) as f:
            cache = {e["id"]: e for e in json.load(f)["cache"]}
        for rid in ("own-clients-2026-11-24/DV1", "own-clients-2026-11-24/DV2", "own-clients-2026-11-24/DV3"):
            self.assertIn("size_above_realistic", codes(cache[rid]["proof"]), rid)
        for model in ("haiku", "opus", "sonnet"):
            p = cache[f"parity-2026-12-02-devin/{model}-gw"]["proof"]
            self.assertEqual((p["met"], p["clients_missing"]), (False, ["devin-cli"]), model)
        self.assertEqual(sum(e["proof"]["met"] for e in cache.values()), 26)


class F2TheSizeARunRecords(unittest.TestCase):
    def test_a_typescript_run_s_recorded_sizes_and_what_is_missing(self):
        got = build("direct-2026-11-17/an-fable-1h")["direct-2026-11-17/an-fable-1h"]
        reasons = [r for r in got["proof"]["reasons"] if r.startswith("size_")]
        self.assertEqual(len(reasons), 1, reasons)
        self.assertTrue(reasons[0].startswith("size_not_established:"), reasons)
        self.assertIn("control's priming at 4,328 tokens", reasons[0])
        self.assertIn("checks' prompts at", reasons[0])
        self.assertIn("samples' primings", reasons[0])
        self.assertIsNone(got["prompt_tokens"])   # the whole run's size stays unknown: its setting is as it was

    def test_a_pi_run_whose_primings_report_3_tokens(self):
        got = build("harness-2026-11-07/H10")["harness-2026-11-07/H10"]
        reason = next(r for r in got["proof"]["reasons"] if r.startswith("size_"))
        self.assertTrue(reason.startswith("size_not_established:"), reason)
        self.assertIn("primings at 3 tokens, below 1,000", reason)

    def test_a_run_that_records_nothing(self):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "n.json"), "w") as f:
                json.dump({"probeVersion": "0.3.4", "startedAt": "2026-11-17T10:00:00Z", "status": "completed",
                           "control": {"warm": True}, "request": {},
                           "checks": [{"targetAgeMs": a * 1000, "actualAgeMs": a * 1000, "warm": True}
                                      for a in (150, 150, 300, 300)]}, f)
            got = bo.build_cache({"runs": [{"id": "n", "file": "results/n.json", "route": "openai-api",
                                            "client": "direct", "model": "m"}]})[0]
        self.assertIn("size_not_recorded: the run records no prompt size", got["proof"]["reasons"])

    def test_the_published_file_says_so_on_every_run_that_records_a_size(self):
        with open(os.path.join(ROOT, bo.OUT)) as f:
            cache = json.load(f)["cache"]
        typescript = [e for e in cache if e["source"].endswith(".json") and not e.get("parity_arm")]
        c2_expected = {
            "google-api-2026-12-20/gemini-4-hydrogen": 22680,
            "google-api-2026-12-21/gemini-helium": 22699,
        }
        self.assertEqual(len(typescript), 229)
        # the 0.3.7 Google C2 ladders record their priming medians; the 227 other runs do not
        older = [e for e in typescript if e["id"] not in c2_expected]
        self.assertEqual(len(older), 227)
        for e in older:
            # 23 ended at their cold control and primed no sample: they say so instead (test_proof_round3.py)
            if "stopped_at_cold_control" not in codes(e["proof"]):
                self.assertIn("size_not_established", codes(e["proof"]), e["id"])
            self.assertNotIn("size_not_recorded", codes(e["proof"]), e["id"])
        self.assertEqual(sum("stopped_at_cold_control" in codes(e["proof"]) for e in older), 23)
        c2 = {e["id"]: e for e in typescript if e["id"] in c2_expected}
        self.assertEqual({k: v["prompt_tokens"] for k, v in c2.items()}, c2_expected)
        for rid, e in c2.items():
            self.assertIn("size_below_realistic", codes(e["proof"]), rid)


class F3NewWindowsArePublished(unittest.TestCase):
    """harness/parity.py writes `gateway`, `versions`, then `start`."""

    VERSIONS = {"pi": "1.7.0", "pi_provimux": "105.0.13", "provimux": "8.1.8-pmx.4", "pi_cache_keeper": "0.12.1"}

    def window(self, root, versions, settings=None):
        rows = read_rows(WINDOW)
        gateway = next(r for r in rows if r.get("kind") == "gateway")
        rest = [r for r in rows if r.get("kind") != "gateway"]
        for r in rest:
            if r.get("kind") == "start":
                r["t"] = "2026-12-03T08:00:00+00:00"
        if settings is not None:
            gateway = {"kind": "gateway", "settings": settings}
        head = [gateway] + ([{"kind": "versions", "versions": versions}] if versions is not None else [])
        path = "results/parity-2026-12-03-x/openai-sol.jsonl"
        write_rows(root, path, head + rest)
        return path

    def arm(self, arm, path):
        rid = f"parity-2026-11-30-openai-key/sol-{arm}"
        return bo.build_cache({"runs": [dict(RUNS[rid], file=path)]})[0]

    def test_gateway_versions_start_is_built(self):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            path = self.window(root, self.VERSIONS)
            self.assertEqual([r.get("kind") for r in read_rows(path, root)[:3]], ["gateway", "versions", "start"])
            gw = self.arm("gw", path)
            self.assertEqual({k: gw["tools"][k] for k in ("pi", "pi_provimux", "provimux")},
                             {"pi": "1.7.0", "pi_provimux": "105.0.13", "provimux": "8.1.8-pmx.4"})
            self.assertNotIn("tools_missing", gw)
            self.assertEqual(gw["date"], "2026-12-03")

    def test_a_window_without_a_gateway_records_default_settings(self):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            path = self.window(root, self.VERSIONS, settings="default settings")
            pi = self.arm("pi", path)
            self.assertEqual(pi["tools"]["pi"], "1.7.0")

    def test_an_unknown_or_missing_version_is_a_missing_version(self):
        for versions, missing in (({**self.VERSIONS, "pi": "unknown", "pi_provimux": "unknown"}, "pi, pi_provimux"),
                                  ({k: v for k, v in self.VERSIONS.items() if k != "pi_cache_keeper"},
                                   "pi_cache_keeper"),
                                  ({**self.VERSIONS, "pi_cache_keeper": ""}, "pi_cache_keeper"),
                                  (None, "pi")):
            for arm in ("gw", "pi"):
                with tempfile.TemporaryDirectory() as root, at_root(root):
                    path = self.window(root, versions)
                    with self.assertRaisesRegex(SystemExit, "records no version of " + missing.split(",")[0]):
                        self.arm(arm, path)

    def test_before_2026_12_03_an_unknown_version_is_null_with_why(self):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            rows = read_rows(WINDOW)
            path = "results/parity-old/openai-sol.jsonl"
            write_rows(root, path, rows[:1] + [{"kind": "versions", "versions": {"pi": "unknown"}}] + rows[1:])
            pi = self.arm("pi", path)
            self.assertIsNone(pi["tools"]["pi"])
            self.assertIn("'unknown', not a version number", pi["tools_missing"]["pi"])


class F4TheMuseDay(unittest.TestCase):
    def backfill(self, root, versions, where):
        os.makedirs(os.path.join(root, "observed"), exist_ok=True)
        with open(os.path.join(root, bo.PARITY_BACKFILL), "w") as f:
            json.dump({"windows": {"results/muse-2026-12-03/m1.jsonl": {"versions": versions, "from": where}}}, f)

    def test_muse_code_s_version_number_is_a_version(self):
        here = "results/muse-2026-12-03/versions.json"
        with tempfile.TemporaryDirectory() as root, at_root(root):
            self.backfill(root, {"muse_code": "1.4.25-R9361.1", "provimux": "8.1.8-pmx.4"},
                          {"muse_code": here, "provimux": here})
            self.assertEqual(bo.parity_backfill()["results/muse-2026-12-03/m1.jsonl"]["versions"]["muse_code"],
                             "1.4.25-R9361.1")
            for bad in ("unknown", "muse 1.4.25-R9361.1", "8.1.8-pmx.4 (0bff7cce1)", "1.4.25-R"):
                self.backfill(root, {"muse_code": bad}, {"muse_code": here})
                with self.assertRaisesRegex(SystemExit, "is not a version number"):
                    bo.parity_backfill()

    def test_a_backfilled_window_of_the_day_is_built_only_with_pi_s_version(self):
        here = "results/muse-2026-12-03/versions.json"
        with tempfile.TemporaryDirectory() as root, at_root(root):
            rows = read_rows(WINDOW)
            for r in rows:
                if r.get("kind") == "start":
                    r["t"] = "2026-12-03T08:20:00+00:00"
            path = "results/muse-2026-12-03/m1.jsonl"
            write_rows(root, path, rows)
            day = {"pi_provimux": "105.0.13", "provimux": "8.1.8-pmx.4", "pi_cache_keeper": "0.12.1"}
            self.backfill(root, day, {k: here for k in day})
            run = dict(RUNS["parity-2026-11-30-openai-key/sol-gw"], file=path)
            with self.assertRaisesRegex(SystemExit, "records no version of pi"):
                bo.build_cache({"runs": [run]})
            self.backfill(root, {**day, "pi": "1.7.0"}, {**{k: here for k in day}, "pi": "the window's private folder"})
            self.assertEqual(bo.build_cache({"runs": [run]})[0]["tools"]["pi"], "1.7.0")

    def test_the_muse_day_publishes_as_the_note_said(self):
        # the note asked for: one entry per published JSONL path, versions.json's numbers alone, Pi's version from
        # evidence tied to that window (its own private folder); it is done, so no note stays pending
        with open(os.path.join(ROOT, bo.PARITY_BACKFILL)) as f:
            data = json.load(f)
        self.assertNotIn("pending", data)
        self.assertFalse([k for k in data["windows"] if k.endswith("/")])
        for name, folder in (("muse-ember", "T1204-meta-subscription-muse-ember"),
                             ("muse-wonder", "T1259-meta-subscription-muse-wonder")):
            item = data["windows"][f"results/muse-2026-12-03/{name}.jsonl"]
            self.assertEqual(item["versions"], {"pi": "1.7.0", "provimux": "8.1.8-pmx.4", "pi_provimux": "105.0.13",
                                                "pi_cache_keeper": "0.12.1", "muse_code": "1.4.25-R9361.1"})
            self.assertIn(folder, item["from"]["pi"])
            for key in ("provimux", "pi_provimux", "pi_cache_keeper", "muse_code"):
                self.assertIn("results/muse-2026-12-03/versions.json", item["from"][key])
        sol = data["windows"]["results/parity-2026-12-03-codex-sol-gw/codex-sol.jsonl"]
        self.assertEqual(sol["versions"]["codex_cli"], "0.173.0")
        self.assertIn("T1107-codex-subscription-gpt-6.2-sol", sol["from"]["pi"])


class F6TheReplacementStands(unittest.TestCase):
    def test_a_stale_copy_of_the_codex_luna_window_is_replaced_by_cx6(self):
        manrow = RUNS["parity-2026-12-02-codex/luna-own"]
        old = "results/parity-audit/old-luna.jsonl"
        with tempfile.TemporaryDirectory() as tmp:
            rows = read_rows(manrow["file"])
            for r in rows:
                if r.get("kind") == "start":
                    r["t"] = "2026-11-23T09:00:00+00:00"
            write_rows(tmp, old, rows)
            real = bo.read_run

            def mixed(path, *args):
                with mock.patch.object(bo, "ROOT", tmp if path == old else ROOT):
                    return real(path, *args)
            with mock.patch.object(bo, "read_run", mixed):
                got = {e["id"]: e for e in bo.build_cache({"runs": [dict(manrow, id="audit/old-luna", file=old), manrow,
                                                                    RUNS["own-clients-2026-11-24/CX6"]]})}
        self.assertFalse(got["parity-2026-12-02-codex/luna-own"]["stands"])   # CX6 is denser (D3)
        self.assertTrue(got["own-clients-2026-11-24/CX6"]["stands"])
        self.assertEqual(got["audit/old-luna"]["replaced_by"], "own-clients-2026-11-24/CX6")
        self.assertIn("stale", codes(got["audit/old-luna"]["proof"]))

    def test_a_stale_run_whose_newer_runs_all_fail_to_stand_is_not_replaced(self):
        with open(os.path.join(ROOT, bo.OUT)) as f:
            cache = {e["id"]: e for e in json.load(f)["cache"]}
        retired = {e["id"]: e["replaced_by"] for e in cache.values() if e.get("replaced_by")}
        self.assertEqual(retired, {
            "gpt6-2026-11-11/G2": "parity-2026-12-02-codex/luna-gw",
            "devin-harness-2026-11-08/D1c": "own-clients-2026-11-24/DV3",
            "devin-harness-2026-11-08/D1p": "parity-2026-12-02-devin/haiku-gw",
            "harness-2026-11-07/H7": "own-clients-2026-11-24/DV1",
            "harness-2026-11-07/H8": "parity-2026-12-02-devin/opus-gw",
            "devin-harness-2026-11-08/D2c": "own-clients-2026-11-24/DV2",
            "devin-harness-2026-11-08/D2p": "parity-2026-12-02-devin/sonnet-gw",
            "devin-harness-2026-11-08/D6c": "own-clients-2026-11-24/DV13",
            "devin-harness-2026-11-08/D13c": "own-clients-2026-11-24/DV10",
            # the windows of 2026-12-03 (Pi through Provimux 8.1.8-pmx.3 and pmx.4) replace the older gateway runs
            "agent-gateway-2026-11-27/S1": "parity-2026-12-03-codex-sol-gw/sol-gw",
            "agent-gateway-2026-11-27/S2": "parity-2026-12-03-codex-sol-gw/sol-gw",
            "ember-2026-11-10/E1": "parity-2026-12-03-muse/ember-gw",
            "harness-2026-11-07/H6": "parity-2026-12-03-muse/wonder-gw",
            # OpenRouter's models measured again on 2026-12-23
            **{f"openrouter-2026-11-18/{model}": f"openrouter-2026-12-23/{model}" for model in (
                "alias-deepseek--deepseek-pro-latest", "baidu--ernie-light-dt-1.0-intl",
                "deepseek--deepseek-v4.1-flash-1017", "elorian--glimpse",
                "ibm-granite--granite-4.2-8b", "inclusionai--ling-3.1-flash", "meta--muse-ember",
                "meta--muse-spark-open", "minimax--minimax-m3.1-flash", "nvidia--nemotron-3.5-super-vl",
                "openai--gpt-6.2-astra", "openai--gpt-6.2-sol", "particle-ai--particle-1", "qwen--qwen3.8-flash",
                "qwen--qwen3.8-omni-flash", "qwen--qwen4-max", "reflection--beam-1.0-501b-a23b", "tencent--hy4-flash",
                "thinkingmachines--inkling-2-small", "xiaomi--mimo-v2.6-flash", "xiaomi--mimo-v2.6-pro",
                "z-ai--glm-5.3-prime")},
            **{f"openrouter-2026-11-18/{model}": f"openrouter-2026-12-23/{model}-2" for model in (
                "deepseek--deepseek-v4-flash-vision-exp", "qwen--qwen3.8-max-0902")},  # a second control each
            "openrouter-direct/R6": "openrouter-2026-12-23/x-ai--grok-4.7",
            "openrouter-direct/R8": "openrouter-2026-12-23/deepseek--deepseek-v4-pro",
            "openrouter-direct/R9": "openrouter-2026-12-23/z-ai--glm-5.3",
            "openrouter-direct/R10": "openrouter-2026-12-23/meta--muse-wonder",
            "openrouter-direct/R11": "openrouter-2026-12-23/mistralai--mistral-large-4-0"})
        for rid, by in retired.items():
            # the replacement counts, is current, and meets the proof's standing (no not_standing reason); the
            # published `stands` is main's, which a denser replaced run may still hold (H8, D1p, D2p)
            self.assertTrue(cache[by]["counts"] and not cache[by].get("stale"), (rid, by))
            self.assertNotIn("not_standing", codes(cache[by]["proof"]), (rid, by))


class F7LimitsCarryNoProof(unittest.TestCase):
    """The limits proof is a piece of its own: no limits row of the published file carries one."""

    def test_the_published_limits(self):
        with open(os.path.join(ROOT, bo.OUT)) as f:
            limits = json.load(f)["limits"]
        self.assertEqual(len(limits), 42)
        self.assertFalse([r for r in limits if "proof" in r or "met" in r])


class G7ThePlannerCountsWhatTheProbeSchedules(unittest.TestCase):
    def test_dv1_and_s3(self):
        import night
        import night_plan as NP
        import probe
        for name, samples in (("DV1", 60), ("S3", 12)):
            step = night.ALL_STEPS[name]
            a = probe.parser().parse_args([*step["args"], "--out", "-"])
            ages, labels, lifetimes = probe.planned_ages(a)
            executed = sum(probe.replicas_of(a, labels, probe.edge_ages(a, ages, labels, lifetimes)).values())
            run = night.sim_runs([step])[0]
            planned = sum(run["replicas"].values())
            self.assertEqual((planned, executed), (samples, samples), name)
            # and the simulated loop primes that many samples (each priming one request, besides the controls)
            times, _ = NP.profile(run, 4.0)
            self.assertGreaterEqual(len(times), 2 * samples, name)


if __name__ == "__main__":
    unittest.main()
