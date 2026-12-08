"""The proof of each published value (docs/proof.md), the stale-run rule (docs/counting-rules.md, I6) and the client
versions of the parity windows (scripts/build_observed.py; harness/parity.py's `versions` line). Nothing is sent.

    python3 -m unittest discover -s test -p "test_proof.py"
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("build_observed", os.path.join(ROOT, "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import parity as W  # noqa: E402

PROOF_KEYS = {"met", "clients_present", "clients_missing", "reasons"}
GOOD_GW = {**bo.NO_TOOLS, "pi": "1.7.0", "pi_extension": "pi-provimux", "pi_provimux": "105.0.12",
           "provimux": "8.1.8-pmx.3"}


def run(rid, route="openai-api", client="pi", model="gpt-6.2-sol", **kw):
    """A cache run as build_cache leaves it before cache_proofs, at the bar unless told otherwise."""
    e = {"id": rid, "route": route, "client": client, "model": model, "options": {"reasoning": "low"},
         "date": "2026-11-30", "tools": dict(GOOD_GW) if client == "pi+cliproxyapi" else {**bo.NO_TOOLS, "pi": "1.7.0"},
         "prompt_tokens": 24000, "counts": True, "why_not": None, "stands": True, "thin_ages_s": [],
         "unchecked_between_s": None, "unchecked_documented_age_s": None, "first_miss_s": 1950,
         "checks": [{"age_s": a, "warm": 12, "total": 12} for a in (300, 1800, 1950)]}
    if client not in ("pi", "pi+cliproxyapi"):
        e["tools"] = {**bo.NO_TOOLS, "client": "1.0.0"}
    e.update(kw)
    missing = bo.tools_missing(e["tools"], e["client"])
    if missing:
        e["tools_missing"] = missing
    return e


def proofs(*entries):
    entries = list(entries)
    bo.cache_proofs(entries)
    return {e["id"]: e["proof"] for e in entries}


def codes(p):
    return [r.split(":")[0] for r in p["reasons"]]


class TheBar(unittest.TestCase):
    def test_a_key_route_needs_pi_and_pi_through_provimux(self):
        p = proofs(run("pi"), run("gw", client="pi+cliproxyapi"))
        for rid in ("pi", "gw"):
            self.assertEqual(set(p[rid]), PROOF_KEYS)
            self.assertEqual(p[rid], {"met": True, "clients_present": ["pi", "pi+cliproxyapi"], "clients_missing": [],
                                      "reasons": []}, rid)
        p = proofs(run("pi"))
        self.assertEqual((p["pi"]["met"], p["pi"]["clients_missing"]), (False, ["pi+cliproxyapi"]))
        self.assertEqual(codes(p["pi"]), ["client_missing"])

    def test_each_client_by_itself_and_only_a_client_people_use(self):
        # groundtruth's probe straight to the vendor is measured, and is no client people use on a key
        p = proofs(run("pi"), run("gw", client="pi+cliproxyapi"), run("probe", client="direct", tools={**bo.NO_TOOLS,
                                                                                                        "probe": "0.3.4"}))
        self.assertTrue(p["pi"]["met"])
        self.assertEqual(codes(p["probe"]), ["not_a_client_people_use"])
        self.assertEqual(p["probe"]["clients_present"], ["pi", "pi+cliproxyapi"])

    def test_a_login_needs_the_vendor_s_client_pi_where_pi_has_it_and_pi_through_provimux(self):
        self.assertEqual(bo.proof_clients("codex-subscription"), ["codex-cli", "pi", "pi+cliproxyapi"])
        self.assertEqual(bo.proof_clients("claude-subscription"), ["claude-code", "pi", "pi+cliproxyapi"])
        self.assertEqual(bo.proof_clients("devin"), ["devin-cli", "pi+cliproxyapi"])          # Pi has no Devin provider
        self.assertEqual(bo.proof_clients("meta-subscription"), ["muse-code", "pi+cliproxyapi"])
        self.assertEqual(bo.proof_clients("anthropic-api"), ["pi", "pi+cliproxyapi"])
        one_h = {"reasoning": "low", "ttl": "1h"}
        p = proofs(*(run(c, route="claude-subscription", client=c, model="claude-opus-5-5", options=one_h,
                         prompt_tokens=32000, checks=[{"age_s": a, "warm": 12, "total": 12} for a in (3300, 3600, 3900)],
                         first_miss_s=3900) for c in ("claude-code", "pi", "pi+cliproxyapi")))
        self.assertTrue(all(x["met"] for x in p.values()), p)
        # the Claude plan's realistic size is 32,000: a 24,000-token run falls short
        p = proofs(run("cc", route="claude-subscription", client="claude-code", model="claude-opus-5-5", options=one_h,
                       checks=[{"age_s": a, "warm": 12, "total": 12} for a in (3300, 3600, 3900)], first_miss_s=3900))
        self.assertIn("size_below_realistic", codes(p["cc"]))

    def test_where_the_bar_cannot_apply_it_says_why(self):
        # every mark through Provimux on a Claude login is 1 hour: no 5-minute value for Pi through Provimux
        five = [{"age_s": a, "warm": 12, "total": 12} for a in (240, 300, 450)]
        p = proofs(*(run(c, route="claude-subscription", client=c, model="claude-opus-5-5", prompt_tokens=32000,
                         checks=five, first_miss_s=450) for c in ("claude-code", "pi")))
        self.assertTrue(p["pi"]["met"], p["pi"])
        self.assertEqual(list(p["pi"]["not_applicable"]), ["pi+cliproxyapi"])
        # the Devin CLI reports no cached tokens on GPT models: Pi through Provimux alone
        p = proofs(run("gw", route="devin", client="pi+cliproxyapi", model="gpt-6-1-terra"))
        self.assertTrue(p["gw"]["met"], p["gw"])
        self.assertEqual(list(p["gw"]["not_applicable"]), ["devin-cli"])

    def test_recent_and_through_provimux_8_1_8(self):
        p = proofs(run("pi", date="2026-11-23"), run("gw", client="pi+cliproxyapi"))
        self.assertIn("before_2026-11-24", codes(p["pi"]))
        for tools, why in (({**GOOD_GW, "provimux": "8.1.7-pmx.3"}, "Provimux 8.1.7-pmx.3, older than 8.1.8"),
                           ({**GOOD_GW, "provimux": None, "cliproxyapi": "8.0.53"}, "CLIProxyAPI 8.0.53"),
                           ({**GOOD_GW, "provimux": None}, "version is not recorded")):
            p = proofs(run("pi"), run("gw", client="pi+cliproxyapi", tools=tools))
            self.assertFalse(p["gw"]["met"])
            self.assertIn("old_gateway", codes(p["gw"]))
            self.assertIn(why, " ".join(p["gw"]["reasons"]))
            self.assertEqual(p["pi"]["clients_missing"], ["pi+cliproxyapi"])
        for v in ("8.1.8", "8.1.8-pmx.1", "8.1.9", "8.2.0-pmx.1", "9.0.0"):
            self.assertIsNone(bo.gateway_problem({"provimux": v}), v)

    def test_the_versions_are_recorded(self):
        p = proofs(run("pi", tools={**bo.NO_TOOLS}), run("gw", client="pi+cliproxyapi"))
        self.assertEqual(codes(p["pi"]), ["versions_not_recorded", "client_missing"])

    def test_the_size_is_recorded_and_realistic(self):
        gw = run("gw", client="pi+cliproxyapi")
        self.assertIn("size_not_recorded", codes(proofs(run("pi", prompt_tokens=None), gw)["pi"]))
        self.assertIn("size_below_realistic", codes(proofs(run("pi", prompt_tokens=2870), gw)["pi"]))
        self.assertIn("size_above_realistic", codes(proofs(run("pi", prompt_tokens=30221), gw)["pi"]))
        self.assertTrue(proofs(run("pi", prompt_tokens=23300), gw)["pi"]["met"])   # within 3% of 24,000
        self.assertTrue(proofs(run("pi", prompt_tokens=24700), gw)["pi"]["met"])

    def test_the_counting_rules(self):
        gw = run("gw", client="pi+cliproxyapi")
        self.assertIn("counting_rules", codes(proofs(run("pi", counts=False, why_not="thin", stands=False), gw)["pi"]))
        self.assertIn("not_standing", codes(proofs(run("pi", stands=False), gw)["pi"]))
        self.assertIn("thin_ages", codes(proofs(run("pi", thin_ages_s=[1800]), gw)["pi"]))
        self.assertIn("ages_jump", codes(proofs(run("pi", unchecked_between_s=[300, 1800]), gw)["pi"]))
        self.assertIn("documented_age_unchecked", codes(proofs(run("pi", unchecked_documented_age_s=1800), gw)["pi"]))
        # OpenAI's documented 30 minutes, checked exactly, and the age after it
        lacks = run("pi", checks=[{"age_s": a, "warm": 12, "total": 12} for a in (300, 2100)], first_miss_s=2100)
        self.assertIn("documented_ages_missing", codes(proofs(lacks, gw)["pi"]))
        # only the ages below the first miss: after it nothing could change the value
        early = run("pi", checks=[{"age_s": 150, "warm": 12, "total": 12}, {"age_s": 300, "warm": 0, "total": 12}],
                    first_miss_s=300)
        self.assertTrue(proofs(early, gw)["pi"]["met"])
        # a run that ended at its control: the ages after it would change nothing
        self.assertTrue(proofs(run("pi", checks=[], first_miss_s=0), gw)["pi"]["met"])

    def test_one_value_is_one_lifetime_asked(self):
        twelve = {"reasoning": "low", "prompt_cache_options": {"ttl": "12h"}}
        p = proofs(run("pi"), run("gw12", client="pi+cliproxyapi", options=twelve, first_miss_s=43500,
                                  checks=[{"age_s": a, "warm": 11, "total": 11} for a in (42300, 43200, 43500)]))
        self.assertEqual(p["pi"]["clients_missing"], ["pi+cliproxyapi"])   # the 12h run is another value
        self.assertEqual(p["gw12"]["clients_missing"], ["pi"])


class LimitsCarryNoProof(unittest.TestCase):
    """Limits get no proof label in this piece: the builder has no limits proof path, and no limits row carries
    `proof` (or `met`). Their proof is a piece of its own."""

    def test_the_build_has_no_limits_proof_path(self):
        for name in ("limits_proofs", "window_refusal", "window_refusals", "refusal_of", "CONTEXT_REFUSAL",
                     "NOT_A_WINDOW_REFUSAL", "LIMITS_CLIENT", "WINDOW_EVIDENCE"):
            self.assertFalse(hasattr(bo, name), name)

    def test_build_limits_writes_no_proof(self):
        with open(os.path.join(ROOT, bo.MANIFEST)) as f:
            manifest = json.load(f)
        rows = bo.build_limits(manifest)
        self.assertTrue(rows)
        for r in rows:
            self.assertNotIn("proof", r, r)
            self.assertNotIn("met", r, r)
            self.assertLessEqual(set(r), set(bo.LIMIT_KEYS) | {"source"}, r)


class StaleRuns(unittest.TestCase):
    """I6: a run from before 2026-11-24, or through a gateway older than Provimux 8.1.8, is replaced for the proof
    once a newer run of its setting exists that is not stale itself, counts and stands. Replacement never changes
    `stands` or `latest`: no published reading leaves."""

    def build(self, runs):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            entries = []
            for rid, started, checks in runs:
                path = f"results/{rid}.json"
                with open(os.path.join(root, path), "w") as f:
                    json.dump({"probeVersion": "0.3.4", "label": rid, "model": "m", "startedAt": started,
                               "status": "completed", "control": {"warm": True}, "request": {},
                               "checks": [{"targetAgeMs": a * 1000, "actualAgeMs": a * 1000, "warm": w}
                                          for a, w in checks]}, f)
                entries.append({"id": rid, "file": path, "route": "openai-api", "client": "direct", "model": "m"})
            old_root, bo.ROOT = bo.ROOT, root
            try:
                return {e["id"]: e for e in bo.build_cache({"runs": entries})}
            finally:
                bo.ROOT = old_root

    LADDER = [(150, True), (150, True), (300, True), (300, True), (450, False), (450, False)]

    def test_a_newer_current_run_that_counts_replaces_a_stale_one(self):
        got = self.build([("old", "2026-11-17T10:00:00Z", self.LADDER),
                          ("new", "2026-11-25T10:00:00Z", [(150, True), (150, False)])])   # counts: 0
        self.assertEqual((got["new"]["counts"], got["new"]["stands"]), (True, True))
        # the old run's size is unknown, so the newer run of its options stands over it by I4, as on main
        self.assertEqual((got["old"]["counts"], got["old"]["stands"]), (True, False))
        self.assertEqual(got["old"]["stale"], "measured on 2026-11-17, before 2026-11-24")
        self.assertEqual(got["old"]["replaced_by"], "new")
        self.assertNotIn("retired_by", got["old"])
        self.assertIn("stale", codes(got["old"]["proof"]))

    def test_a_replaced_run_that_stands_keeps_standing(self):
        """The four replacements of the review (S1, S2, E1, H6): a stale run of another size band than its
        replacement stands in its own band and keeps its published reading; only its proof says it is replaced."""
        e = run("old", client="pi+cliproxyapi", date="2026-11-10", stale="measured on 2026-11-10, before 2026-11-24",
                replaced_by="new", prompt_tokens=11000)
        self.assertTrue(e["stands"])
        p = proofs(e, run("new", client="pi+cliproxyapi", date="2026-12-03"))["old"]
        self.assertFalse(p["met"])
        self.assertIn("stale", codes(p))
        self.assertNotIn("not_standing", codes(p))

    def test_replacement_changes_no_published_reading(self):
        """The whole manifest, built as it is and built with no run stale: `stands` and `latest`, which decide what
        providers.dev publishes, are the same on every run."""
        with open(os.path.join(ROOT, bo.MANIFEST)) as f:
            manifest = json.load(f)
        built = {e["id"]: e for e in bo.build_cache(json.loads(json.dumps(manifest)))}
        stale_reason, bo.stale_reason = bo.stale_reason, lambda e: None
        try:
            plain = {e["id"]: e for e in bo.build_cache(json.loads(json.dumps(manifest)))}
        finally:
            bo.stale_reason = stale_reason
        self.assertEqual(built.keys(), plain.keys())
        for rid, e in built.items():
            self.assertEqual((e["stands"], e["latest"]), (plain[rid]["stands"], plain[rid]["latest"]), rid)
        replaced = {rid: e["replaced_by"] for rid, e in built.items() if e.get("replaced_by")}
        for rid in ("agent-gateway-2026-11-27/S1", "agent-gateway-2026-11-27/S2", "ember-2026-11-10/E1",
                    "harness-2026-11-07/H6"):
            self.assertIn(rid, replaced)
            self.assertIn("stale", codes(built[rid]["proof"]), rid)
            self.assertTrue(built[replaced[rid]]["stands"], rid)
        # the three whose per-setting readings the review saw disappear (Codex Sol 0 s, Muse Ember 300 s, Muse Wonder
        # 7,200 s) stand, as on main
        for rid in ("agent-gateway-2026-11-27/S2", "ember-2026-11-10/E1", "harness-2026-11-07/H6"):
            self.assertTrue(built[rid]["stands"] and built[rid]["latest"], rid)
        # Devin's opus: H8 (stale, denser) still stands and gives the published reading; for the proof the gw arm of
        # 2026-12-02 that replaces it is the run that stands
        self.assertTrue(built["harness-2026-11-07/H8"]["stands"])
        self.assertFalse(built["parity-2026-12-02-devin/opus-gw"]["stands"])
        self.assertEqual(replaced["harness-2026-11-07/H8"], "parity-2026-12-02-devin/opus-gw")
        self.assertNotIn("not_standing", codes(built["parity-2026-12-02-devin/opus-gw"]["proof"]))
        self.assertIn("pi+cliproxyapi", built["parity-2026-12-02-devin/opus-gw"]["proof"]["clients_present"])
        for e in built.values():
            self.assertNotIn("_proof_stands", e)

    def test_a_newer_run_held_back_replaces_nothing(self):
        # no published value goes to unknown because a run that gives none came after one that does (H1 and CX3)
        got = self.build([("old", "2026-11-17T10:00:00Z", self.LADDER),
                          ("new", "2026-11-25T10:00:00Z", [(150, True)])])     # thin: held back
        self.assertEqual((got["new"]["counts"], got["new"]["stands"]), (False, False))
        self.assertTrue(got["old"]["stands"])
        self.assertEqual(got["old"]["stale"], "measured on 2026-11-17, before 2026-11-24")
        self.assertNotIn("replaced_by", got["old"])

    def test_a_stale_run_alone_still_stands_marked(self):
        got = self.build([("old", "2026-11-17T10:00:00Z", self.LADDER)])
        self.assertTrue(got["old"]["stands"])
        self.assertEqual(got["old"]["stale"], "measured on 2026-11-17, before 2026-11-24")
        self.assertNotIn("replaced_by", got["old"])

    def test_a_newer_stale_run_replaces_nothing(self):
        got = self.build([("old", "2026-11-10T10:00:00Z", self.LADDER),
                          ("newer", "2026-11-20T10:00:00Z", [(150, True)])])
        self.assertTrue(got["old"]["stands"])    # the counting rules' I4: the newest held back, the older stands
        self.assertNotIn("replaced_by", got["old"])

    def test_a_current_run_is_not_stale(self):
        got = self.build([("new", "2026-11-25T10:00:00Z", self.LADDER)])
        self.assertNotIn("stale", got["new"])
        self.assertTrue(got["new"]["stands"])

    def test_the_gateway_s_version_makes_a_run_stale(self):
        e = {"date": "2026-11-27", "client": "pi+cliproxyapi", "tools": {**GOOD_GW, "provimux": "8.1.7-pmx.3"}}
        self.assertEqual(bo.stale_reason(e), "through Provimux 8.1.7-pmx.3, older than 8.1.8")
        self.assertIsNone(bo.stale_reason({**e, "tools": GOOD_GW}))
        self.assertIsNone(bo.stale_reason({**e, "client": "pi", "tools": {"pi": "1.7.0"}}))   # not through a gateway


class ParityVersions(unittest.TestCase):
    WINDOW = "results/parity-2026-11-30-openai-key/openai-sol.jsonl"

    def test_a_published_window_takes_its_versions_from_its_logs(self):
        gw = bo.read_parity(self.WINDOW, "gw")
        self.assertEqual({k: gw["tools"][k] for k in ("pi", "pi_extension", "pi_provimux", "provimux")},
                         {"pi": "1.7.0", "pi_extension": "pi-provimux", "pi_provimux": "105.0.10",
                          "provimux": "8.1.8-pmx.1"})
        self.assertEqual(gw["tools_missing"], {})
        pi = bo.read_parity(self.WINDOW, "pi")
        self.assertEqual((pi["tools"]["pi"], pi["tools"]["provimux"]), ("1.7.0", None))

    def test_a_version_found_nowhere_is_null_with_its_reason(self):
        gw = bo.read_parity("results/parity-2026-12-01-openai-key-12h/openai-sol-12h.jsonl", "gw")
        self.assertIsNone(gw["tools"]["pi_provimux"])
        self.assertEqual(gw["tools"]["provimux"], "8.1.8-pmx.2")          # the window's own gateway line
        self.assertIn("shared checkout", gw["tools_missing"]["pi_provimux"])

    def window(self, root, versions):
        rows = [json.loads(x) for x in open(os.path.join(ROOT, self.WINDOW))]
        for r in rows:
            if r.get("kind") == "start":
                r["t"] = "2026-12-03T08:00:00+00:00"
        if versions is not None:
            rows.insert(1, {"kind": "versions", "versions": versions})
        path = "results/parity-2026-12-03-x/openai-sol.jsonl"
        os.makedirs(os.path.join(root, os.path.dirname(path)))
        with open(os.path.join(root, path), "w") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def test_from_2026_12_03_a_window_names_every_version_itself(self):
        with tempfile.TemporaryDirectory() as root:
            old_root, bo.ROOT = bo.ROOT, root
            try:
                path = self.window(root, None)
                with self.assertRaisesRegex(SystemExit, "records no version of pi, pi_provimux, provimux"):
                    bo.read_parity(path, "gw")
                shutil.rmtree(os.path.join(root, "results"))
                # the window's arms run pi-cache-keeper too (its long session): without its version it is refused
                path = self.window(root, {"pi": "1.7.0", "pi_provimux": "105.0.13", "provimux": "8.1.8-pmx.4"})
                with self.assertRaisesRegex(SystemExit, "records no version of pi_cache_keeper"):
                    bo.read_parity(path, "gw")
                shutil.rmtree(os.path.join(root, "results"))
                path = self.window(root, {"pi": "1.7.0", "pi_provimux": "105.0.13", "provimux": "8.1.8-pmx.4",
                                          "pi_cache_keeper": "0.12.1"})
                gw = bo.read_parity(path, "gw")
                self.assertEqual((gw["tools"]["pi_provimux"], gw["tools"]["provimux"], gw["tools_missing"]),
                                 ("105.0.13", "8.1.8-pmx.4", {}))
            finally:
                bo.ROOT = old_root


class WindowVersions(unittest.TestCase):
    """harness/parity.py: the `versions` line, never empty."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-versions-")
        for name, v in (("pi-provimux", "105.0.13"), ("pi-cache-keeper", "0.12.1")):
            os.makedirs(os.path.join(self.tmp, name))
            with open(os.path.join(self.tmp, name, "package.json"), "w") as f:
                json.dump({"version": v}, f)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_every_client_of_the_arms(self):
        class Own:
            client = "codex-cli"

            def version(self):
                return W.version_number("codex-cli 0.172.0")
        got = W.window_versions(["own", "pi", "gw", "session"], {"own": Own()}, os.path.join(self.tmp, "pi-provimux"),
                                os.path.join(self.tmp, "pi-cache-keeper"), {"version": "8.1.8-pmx.4", "commit": "0bff7cce1"},
                                self.tmp, pi=lambda scratch: "1.7.0")
        self.assertEqual(got, {"pi": "1.7.0", "codex_cli": "0.172.0", "pi_provimux": "105.0.13",
                               "provimux": "8.1.8-pmx.4", "pi_cache_keeper": "0.12.1"})

    def test_an_empty_one_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "no version of pi_provimux"):
            W.window_versions(["pi", "gw"], {}, os.path.join(self.tmp, "absent"), None, {"version": "8.1.8-pmx.4"},
                              self.tmp, pi=lambda scratch: "1.7.0")
        with self.assertRaisesRegex(SystemExit, "no version of pi"):
            W.window_versions(["pi"], {}, None, None, None, self.tmp, pi=lambda scratch: None)

    def test_the_number_alone(self):
        for text, number in (("1.7.0", "1.7.0"), ("codex-cli 0.172.0", "0.172.0"), ("2.1.332 (Claude Code)", "2.1.332"),
                             ("Provimux Version: 8.1.8-pmx.4 (based on", "8.1.8-pmx.4"),
                             ("muse 1.4.25-R9361.1", "1.4.25-R9361.1"), ("no number", None)):
            self.assertEqual(W.version_number(text), number, text)


class NightSamples(unittest.TestCase):
    """G7: the nights' client runs take 4 samples per age and 6 at the expected edge, as harness/probe.py."""

    def test_every_night_run_as_the_probe(self):
        import night as N
        import probe as PR
        self.assertEqual((N.REPLICAS, N.EDGE_REPLICAS), (PR.REPLICAS, PR.EDGE_REPLICAS))
        self.assertEqual((PR.REPLICAS, PR.EDGE_REPLICAS), (4, 6))
        for s in N.ALL_STEPS.values():
            if s["kind"] != "probe":
                continue
            a = PR.parser().parse_args([*s["args"], "--out", "-"])
            self.assertEqual((a.replicas, a.edge_replicas), (4, 6), s["id"])
            ages, labels, lifetimes = PR.planned_ages(a)
            reps = PR.replicas_of(a, labels, PR.edge_ages(a, ages, labels, lifetimes))
            self.assertEqual(set(reps.values()) - {4, 6}, set(), s["id"])
            if lifetimes:
                self.assertIn(6, reps.values(), s["id"])


class PublishedFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "observed.json")) as f:
            cls.observed = json.load(f)

    def test_every_published_value_carries_its_proof(self):
        for section in ("cache", "known"):
            for item in self.observed[section]:
                p = item["proof"]
                self.assertLessEqual(PROOF_KEYS, set(p), item)
                self.assertEqual(p["met"], not p["reasons"] and not p["clients_missing"], item)
                for c in p["clients_present"] + p["clients_missing"]:
                    self.assertIn(c, self.observed["clients"])

    def test_the_claude_plan_s_hour_and_the_openai_key_s_30_minutes_meet_the_bar(self):
        runs = {c["id"]: c for c in self.observed["cache"]}
        for arm in ("own", "pi", "gw"):
            self.assertTrue(runs[f"parity-2026-11-29/opus-{arm}"]["proof"]["met"], ("opus", arm))
            self.assertFalse(runs[f"parity-2026-11-29/fable-{arm}"]["proof"]["met"], ("fable-old", arm))
        for model, met in (("fable", True), ("sonnet", False), ("haiku", True)):
            for arm in ("own", "pi", "gw"):
                self.assertEqual(runs[f"parity-2026-12-05-claude/{model}-1h-{arm}"]["proof"]["met"], met,
                                 (model, "1h", arm))
        for arm in ("own", "pi", "gw"):
            self.assertTrue(runs[f"parity-2026-12-08-claude-sonnet-1h/sonnet-1h-{arm}"]["proof"]["met"],
                            ("sonnet-b7b", "1h", arm))
        for model in ("opus", "fable", "sonnet", "haiku"):
            for arm in ("own", "pi"):
                self.assertTrue(runs[f"parity-2026-12-05-claude/{model}-5m-{arm}"]["proof"]["met"], (model, "5m", arm))
        for model in ("sol", "astra", "terra"):
            for arm in ("pi", "gw"):
                self.assertTrue(runs[f"parity-2026-11-30-openai-key/{model}-{arm}"]["proof"]["met"], (model, arm))

    def test_a_parity_arm_names_its_versions_or_why_not(self):
        for c in self.observed["cache"]:
            if c.get("parity_arm"):
                for key in bo.PARITY_NEEDS[c["parity_arm"]]:
                    self.assertTrue(c["tools"][key] or c.get("tools_missing", {}).get(key), (c["id"], key))


if __name__ == "__main__":
    unittest.main()
