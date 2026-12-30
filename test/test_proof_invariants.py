"""What a published run's proof must hold, each through the normal build path (build_cache, build_limits, read_run,
parity_backfill as build() calls them): the size's two bounds, the versions it names, a run stopped at its cold control,
and the planner's count of the samples. The cases come from two reviews of the proof field; "the review" in a test is
the one that found it. A limits row carries no proof (test/test_proof.py, LimitsCarryNoProof). Nothing is sent.

    python3 -m unittest discover -s test -p "test_proof_invariants.py"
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


def published():
    """observed.json, as committed."""
    with open(os.path.join(ROOT, bo.OUT)) as f:
        return json.load(f)


def typescript_runs(data):
    """The published runs of the TypeScript probe: {id: (the entry, its raw file)}."""
    out = {}
    for e in data["cache"]:
        if e["source"].endswith(".json") and not e.get("parity_arm"):
            with open(os.path.join(ROOT, e["source"])) as f:
                out[e["id"]] = (e, json.load(f))
    return out


def ended_at_a_cold_control(raw):
    """Whether a raw file of the TypeScript probe is of a run that ended at its control, which missed."""
    return raw["status"] == "no-observable-cache" and not raw["checks"] and not raw["control"]["warm"]


def primed_at(raw):
    """The median size a raw file of the TypeScript probe records for its samples' primings, None when it records
    none (only the Google C2 ladders do)."""
    sizes = sorted(c["prime"]["promptTokens"] for c in raw["checks"] if "prime" in c)
    return sizes[len(sizes) // 2] if sizes else None


# Two Google C2 ladders, and that median.
C2_PROMPT_TOKENS = {"google-api-2026-12-20/gemini-4-hydrogen": 22680, "google-api-2026-12-21/gemini-helium": 22699}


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


class TheSizeHasTwoBounds(unittest.TestCase):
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
        cache = {e["id"]: e for e in published()["cache"]}
        for rid in ("own-clients-2026-11-24/DV1", "own-clients-2026-11-24/DV2", "own-clients-2026-11-24/DV3"):
            self.assertIn("size_above_realistic", codes(cache[rid]["proof"]), rid)
        for model in ("haiku", "opus", "sonnet"):
            p = cache[f"parity-2026-12-02-devin/{model}-gw"]["proof"]
            self.assertEqual((p["met"], p["clients_missing"]), (False, ["devin-cli"]), model)

    def test_every_published_proof_judges_the_size_its_run_records(self):
        met = 0
        for e in published()["cache"]:
            size, target = e["prompt_tokens"], bo.PROOF_TOKENS.get(e["route"], bo.PROOF_TOKENS_DEFAULT)
            judged = [c for c in codes(e["proof"]) if c in ("size_below_realistic", "size_above_realistic")]
            expected = ([] if size is None or abs(size - target) <= target * 0.03 else
                        ["size_below_realistic" if size < target else "size_above_realistic"])
            self.assertEqual(judged, expected, e["id"])
            if e["proof"]["met"]:
                met += 1
                self.assertIsNotNone(size, e["id"])
                self.assertEqual((e["proof"]["reasons"], e["proof"]["clients_missing"]), ([], []), e["id"])
                self.assertTrue(e["counts"] and not e.get("stale"), e["id"])
            else:
                self.assertTrue(e["proof"]["reasons"], e["id"])
        self.assertTrue(met)


class TheSizeARunRecords(unittest.TestCase):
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
        runs = typescript_runs(published())
        # none is lost on the way: each run the manifest gives such a file is there
        self.assertEqual(set(runs), {r["id"] for r in MANIFEST["runs"] if r["file"].endswith(".json") and "arm" not in r})
        for rid, (e, raw) in runs.items():
            self.assertEqual(e["prompt_tokens"], primed_at(raw), rid)
            # a run that ended at its cold control primed no sample: it says so instead (ARunStoppedAtItsColdControl)
            said = [c for c in codes(e["proof"]) if c in ("size_not_established", "size_not_recorded",
                                                          "stopped_at_cold_control")]
            expected = ([] if primed_at(raw) else ["stopped_at_cold_control"] if ended_at_a_cold_control(raw) else
                        ["size_not_established"])
            self.assertEqual(said, expected, rid)
        self.assertEqual({rid: runs[rid][0]["prompt_tokens"] for rid in C2_PROMPT_TOKENS}, C2_PROMPT_TOKENS)
        for rid in C2_PROMPT_TOKENS:
            self.assertIn("size_below_realistic", codes(runs[rid][0]["proof"]), rid)


class NewWindowsArePublished(unittest.TestCase):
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


class TheMuseDay(unittest.TestCase):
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


class TheReplacementStands(unittest.TestCase):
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

    @staticmethod
    def item(e):
        """What makes two runs one published item, said here again so as not to trust the builder's own key: the
        route, client, model, the options asked and those the proxy added."""
        return json.dumps([e["route"], e["client"], e["model"], e["options"] or {}, e.get("added_by_proxy") or {}],
                          sort_keys=True)

    def test_a_stale_run_is_replaced_by_the_newest_current_run_that_stands_or_by_none(self):
        # the file as committed, and as the builder makes it now
        for name, runs in (("published", published()["cache"]), ("built", bo.build_cache(copy.deepcopy(MANIFEST)))):
            items = {}
            for e in runs:
                items.setdefault(self.item(e), []).append(e)
            replaced = 0
            for e in runs:
                newer = [o for o in items[self.item(e)]
                         if o["counts"] and not o.get("stale") and o["date"] > e["date"]] if e.get("stale") else []
                # the proof's own standing (no not_standing reason): the published `stands` is computed with no run
                # set aside, and a denser replaced run may still hold it (H8, D1p, D2p)
                standing = {o["id"]: o["date"] for o in newer if "not_standing" not in codes(o["proof"])}
                by = e.get("replaced_by")
                self.assertEqual(by is not None, bool(standing), (name, e["id"], by))
                self.assertEqual("stale" in codes(e["proof"]), by is not None, (name, e["id"]))
                if by:
                    self.assertIn(by, standing, (name, e["id"]))
                    self.assertEqual(standing[by], max(standing.values()), (name, e["id"]))
                    replaced += 1
            self.assertTrue(replaced, name)

    def test_a_run_of_another_setting_replaces_nothing(self):
        # Fable for 1 hour through Provimux: the proxy added the hour to F1, and the later window asked it itself
        for runs in (published()["cache"], bo.build_cache(copy.deepcopy(MANIFEST))):
            by_id = {e["id"]: e for e in runs}
            old, new = by_id["agent-gateway-2026-11-27/F1"], by_id["parity-2026-12-05-claude/fable-1h-gw"]
            self.assertEqual([old[k] for k in ("route", "client", "model", "options")],
                             [new[k] for k in ("route", "client", "model", "options")])
            self.assertEqual((old["added_by_proxy"], new.get("added_by_proxy")), ({"ttl": "1h"}, None))
            self.assertTrue(old["stale"] and new["counts"] and not new.get("stale") and old["date"] < new["date"])
            self.assertNotEqual(old.get("replaced_by"), new["id"])
            for e in runs:
                if e.get("replaced_by"):
                    self.assertEqual(self.item(e), self.item(by_id[e["replaced_by"]]), e["id"])


class LimitsCarryNoProof(unittest.TestCase):
    """The limits proof is a piece of its own: no limits row of the published file carries one."""

    def test_the_published_limits(self):
        limits = published()["limits"]
        self.assertTrue(limits)
        self.assertEqual(sorted((r["route"], r["client"], r["model"]) for r in limits),
                         sorted((r["route"], r["client"], r["model"]) for r in MANIFEST["limits"]))
        self.assertFalse([r for r in limits if "proof" in r or "met" in r])


class ThePlannerCountsWhatTheProbeSchedules(unittest.TestCase):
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


class ARunStoppedAtItsColdControl(unittest.TestCase):
    def test_they_say_they_stopped_not_that_a_size_is_missing(self):
        data = published()
        cache = {e["id"]: e for e in data["cache"]}
        stopped = {rid: e for rid, (e, raw) in typescript_runs(data).items() if ended_at_a_cold_control(raw)}
        for rid, e in stopped.items():
            self.assertIn("stopped_at_cold_control", codes(e["proof"]), rid)
            self.assertFalse([c for c in codes(e["proof"]) if c.startswith("size_")], rid)
            self.assertFalse(e["proof"]["met"], rid)
        # CL4 continues LC4: the checks it publishes are LC4's, which carries its own size reason
        cl4 = next(r for r in stopped["logins-long-2026-11-17/CL4"]["proof"]["reasons"]
                   if r.startswith("stopped_at_cold_control"))
        self.assertIn("logins-2026-11-17/LC4, which it continues", cl4)
        self.assertIn("size_not_established", codes(cache["logins-2026-11-17/LC4"]["proof"]))

    def test_the_words_say_the_control_missed_the_threshold_not_that_it_read_nothing(self):
        """D3's control read 448 of its 3,032 tokens from the cache, below the warm threshold: "read nothing" was
        wrong. Every run that stopped at its cold control, and no other, says its control did not meet the warm
        threshold."""
        data = published()
        cache = {e["id"]: e for e in data["cache"]}
        typescript = typescript_runs(data)
        with open(os.path.join(ROOT, cache["cpa-8.0.53/D3"]["source"])) as f:
            control = json.load(f)["control"]
        self.assertEqual((control["check"]["cachedTokens"], control["check"]["promptTokens"], control["warm"]),
                         (448, 3032, False))
        ended = {rid for rid, (_, raw) in typescript.items() if ended_at_a_cold_control(raw)}
        # a harness run (A1): its control missed, and it has no check
        ended |= {e["id"] for e in cache.values() if e["id"] not in typescript and not e["checks"]
                  and e["control"]["total"] and not e["control"]["warm"]}
        self.assertLessEqual({"cpa-8.0.53/D3", "agent-gateway-2026-11-27/A1"}, ended)
        stopped = [e for e in cache.values() if "stopped_at_cold_control" in codes(e["proof"])]
        self.assertEqual({e["id"] for e in stopped}, ended)
        for e in stopped:
            reason = next(r for r in e["proof"]["reasons"] if r.startswith("stopped_at_cold_control"))
            self.assertTrue(reason.startswith("stopped_at_cold_control: its control did not meet the warm threshold, "
                                              "so it ended there and primed no sample"), reason)
            self.assertNotIn("read nothing", reason)

    def test_a_run_that_stopped_keeps_a_size_it_did_record(self):
        # agent-gateway-2026-11-27/A1: a harness run whose control missed, primed at 2,880 tokens: the stop is said,
        # and its size is still judged (below the bar)
        a1 = next(e for e in published()["cache"] if e["id"] == "agent-gateway-2026-11-27/A1")
        self.assertEqual((a1["control"], a1["checks"], a1["prompt_tokens"]), ({"warm": 0, "total": 1}, [], 2880))
        self.assertIn("stopped_at_cold_control", codes(a1["proof"]))
        self.assertIn("size_below_realistic", codes(a1["proof"]))

    def typescript(self, control_warm, checks):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "n.json"), "w") as f:
                json.dump({"probeVersion": "0.3.4", "startedAt": "2026-11-17T10:00:00Z",
                           "status": "completed" if checks else "no-observable-cache",
                           "control": {"warm": control_warm, "prime": {"promptTokens": 3000}}, "request": {},
                           "checks": [{"targetAgeMs": a * 1000, "actualAgeMs": a * 1000, "warm": True,
                                       "promptTokens": 3010} for a in checks]}, f)
            return bo.build_cache({"runs": [{"id": "n", "file": "results/n.json", "route": "openai-api",
                                             "client": "direct", "model": "m"}]})[0]["proof"]

    def test_through_the_build(self):
        stopped = self.typescript(False, [])
        self.assertIn("stopped_at_cold_control", codes(stopped))
        self.assertFalse([c for c in codes(stopped) if c.startswith("size_")])
        ran = self.typescript(True, [150, 150, 300, 300])
        self.assertNotIn("stopped_at_cold_control", codes(ran))
        self.assertIn("size_not_established", codes(ran))


class AnOwnArmsClientVersion(unittest.TestCase):
    def test_the_real_version_forms_are_accepted(self):
        run = {"id": "x", "client_version": None}
        for version in ("0.173.0", "2.1.332", "1.4.25-R9361.1", "8.1.8-pmx.4"):
            got = bo.tools_of({**run, "client_version": version}, "muse-code", {"date": "2026-12-03"})
            self.assertEqual(got["client"], version)
        for bad in ("Muse Code 1.4.25 (1.4.25-R9361.1)", "1.4.25 (1.4.25-R9361.1)", "unknown", "", "1", "v1.4.25",
                    "2.1.330 (Claude Code)"):
            with self.assertRaisesRegex(SystemExit, "the number alone"):
                bo.tools_of({**run, "client_version": bad}, "muse-code", {"date": "2026-12-03"})
        with self.assertRaisesRegex(SystemExit, "only for an own client"):
            bo.tools_of({**run, "client_version": "1.7.0"}, "pi", {"date": "2026-12-03"})

    def muse_window(self, root):
        """The review's fixture: the Codex Luna window of 2026-12-02 as a complete Muse window of 2026-12-03 (arms own,
        gw, session), its versions in the backfill as for the Muse day."""
        base = RUNS["parity-2026-12-02-codex/luna-own"]
        rows = [json.loads(x.replace("2026-12-02", "2026-12-03").replace("gpt-6-luna", "muse-wonder-1.0"))
                for x in open(os.path.join(ROOT, base["file"])) if x.strip()]
        for row in rows:
            if row.get("kind") == "start":
                row.update(route="meta-subscription", model="muse-wonder-1.0", arms=["own", "gw", "session"])
                del row["drivers"]["pi"]
                row["drivers"]["own"]["client"] = "muse-code"
                row["drivers"]["session"]["extensions"]["pi-provimux"] = "105.0.13"
            if row.get("kind") == "end":
                row["observable"].pop("pi", None)
                row["comparisons"] = {k: v for k, v in row["comparisons"].items() if not k.startswith("pi|")}
                total = sum(x.get("kind") == "sample" and x.get("arm") != "pi" for x in rows)
                row["samples"], row["outcomes"] = total, {"counted": total}
            if row.get("arm") == "own" and "client" in row:
                row["client"] = "muse-code"
        rows = [r for r in rows if r.get("arm") != "pi"]
        path = "results/muse-fixture/m1.jsonl"
        write_rows(root, path, rows)
        versions = {"muse_code": "1.4.25-R9361.1", "pi": "1.7.0", "provimux": "8.1.8-pmx.4", "pi_provimux": "105.0.13",
                    "pi_cache_keeper": "0.12.1"}
        os.makedirs(os.path.join(root, "observed"), exist_ok=True)
        with open(os.path.join(root, bo.PARITY_BACKFILL), "w") as f:
            json.dump({"windows": {path: {"versions": versions, "from": {k: "fixture record" for k in versions}}}}, f)
        return {"id": "fixture-muse-own", "file": path, "route": "meta-subscription", "model": "muse-wonder-1.0",
                "client": "muse-code", "arm": "own"}

    def test_the_review_s_muse_window_builds_with_its_version_in_the_manifest(self):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            item = self.muse_window(root)
            self.assertEqual(bo.build_cache({"runs": [item]})[0]["tools"]["client"], "1.4.25-R9361.1")
            got = bo.build_cache({"runs": [dict(item, client_version="1.4.25-R9361.1")]})[0]
            self.assertEqual(got["tools"]["client"], "1.4.25-R9361.1")
            # a manifest version that is not the one the window records is refused, not published over it
            with self.assertRaisesRegex(SystemExit, "differs from the 1.4.25-R9361.1 the run records"):
                bo.build_cache({"runs": [dict(item, client_version="1.4.26-R9400.1")]})


if __name__ == "__main__":
    unittest.main()
