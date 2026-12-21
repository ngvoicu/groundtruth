"""The two Google routes (spec google-gemini4-ultra, phase B1): `google-api` (a Gemini API key, providers.dev's provider
`google`) and `google-ai-ultra` (the Google AI Ultra plan login, no vendor client). Their definitions in
scripts/build_observed.py and harness/documented_ages.py, and observed.json unchanged until a row is published on
them. Nothing here sends a request.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(REPO, "harness"))
import agent_gateway as ag  # noqa: E402
import documented_ages as DA  # noqa: E402

spec = importlib.util.spec_from_file_location("build_observed", os.path.join(REPO, "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)


class Definitions(unittest.TestCase):
    def test_kinds(self):
        bo.check_kinds()
        self.assertEqual(bo.ROUTE_KINDS["google-api"], "api_key")
        self.assertEqual(bo.ROUTE_KINDS["google-ai-ultra"], "login")
        self.assertIn("google-api", bo.ROUTES)
        self.assertIn("google-ai-ultra", bo.ROUTES)
        self.assertIn("provider google", bo.ROUTES["google-api"])
        self.assertIn("no vendor client", bo.ROUTES["google-ai-ultra"])
        self.assertEqual(set(bo.NAMED_FROM_FIRST_ROW), {"google-api", "google-ai-ultra"})

    def test_no_own_client_on_either(self):
        self.assertNotIn("google-api", bo.OWN_CLIENT_ROUTE.values())
        self.assertNotIn("google-ai-ultra", bo.OWN_CLIENT_ROUTE.values())
        self.assertEqual(bo.OWN_CLIENT_ROUTE["antigravity-cli"], "antigravity", "Antigravity's client stays on its route")

    def test_proof_clients_are_pi_direct_and_pi_through_provimux(self):
        # a key: Pi direct and Pi through Provimux, as every key route
        self.assertEqual(bo.proof_clients("google-api"), ["pi", "pi+cliproxyapi"])
        # the Ultra login: no vendor client, Pi has a provider of its own (google-ai-ultra)
        self.assertIn("google-ai-ultra", bo.PI_DIRECT_LOGINS)
        self.assertEqual(bo.proof_clients("google-ai-ultra"), ["pi", "pi+cliproxyapi"])
        # the other logins as before
        self.assertEqual(bo.proof_clients("claude-subscription"), ["claude-code", "pi", "pi+cliproxyapi"])
        self.assertEqual(bo.proof_clients("antigravity"), ["antigravity-cli", "pi+cliproxyapi"])

    def test_named_from_first_row_names_only_routes(self):
        saved = bo.NAMED_FROM_FIRST_ROW
        try:
            bo.NAMED_FROM_FIRST_ROW = saved + ("google-nowhere",)
            with self.assertRaisesRegex(SystemExit, "google-nowhere"):
                bo.check_kinds()
        finally:
            bo.NAMED_FROM_FIRST_ROW = saved


class DocumentedAges(unittest.TestCase):
    def test_no_documented_lifetime_on_either_route(self):
        for route in ("google-api", "google-ai-ultra"):
            for model in ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"):
                self.assertEqual(DA.documented_lifetimes(route, model), [], (route, model))
                self.assertEqual(DA.table_rows(route, model), [])

    def test_provimux_login_name_maps_to_the_route(self):
        self.assertEqual(DA.LOGIN_ROUTE["google-ultra"], "google-ai-ultra")
        self.assertEqual(DA.LOGIN_ROUTE["antigravity"], "antigravity")
        # agent_gateway.py plans a Google AI Ultra login's ages with no documented age added
        ages, lifetimes = ag.gateway_ages([2.5, 5, 7.5, 10], "google-ultra", "gemini-4-neon")
        self.assertEqual((ages, lifetimes), ([2.5, 5, 7.5, 10], []))


class ObservedUnchanged(unittest.TestCase):
    def test_named_from_the_first_row(self):
        none = bo.named_routes([])
        self.assertEqual(none, [r for r in bo.ROUTES if r not in ("google-api", "google-ai-ultra")])
        some = bo.named_routes([{"route": "google-api"}, {"route": None}, {"route": "devin"}])
        self.assertIn("google-api", some)
        self.assertNotIn("google-ai-ultra", some)
        self.assertEqual(some, [r for r in bo.ROUTES if r in some], "in ROUTES' order")

    def test_the_built_maps_are_the_committed_ones(self):
        bo.ROOT = REPO
        out = bo.build()
        with open(os.path.join(REPO, "observed.json")) as f:
            committed = json.load(f)
        self.assertEqual(out["routes"], committed["routes"])
        self.assertEqual(list(out["route_kinds"].items()), list(committed["route_kinds"].items()))
        self.assertIn("google-api", out["routes"])
        self.assertEqual(out["route_kinds"]["google-api"], "api_key")
        self.assertIn("google-ai-ultra", out["routes"])
        self.assertEqual(out["route_kinds"]["google-ai-ultra"], "login")

    def test_check_passes(self):
        done = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "build_observed.py"), "--check"],
                              cwd=REPO, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("observed.json is up to date", done.stdout)


def probe_file(fmt, reasoning=None):
    """A run file of the TypeScript probe 0.3.6 on a Google format (synthetic: no request was sent)."""
    body = {"model": "gemini-4-neon", "store": False, "stream": False, "system_instruction": "<prefix>",
            "generation_config": {"max_output_tokens": 16},
            "input": [{"type": "user_input", "content": [{"type": "text", "text": "Reply with the single word OK."}]}]}
    if reasoning:
        body["generation_config"]["thinking_level"] = reasoning
    out = {"probeVersion": "0.3.6", "label": "T", "format": fmt, "model": "gemini-4-neon",
           "startedAt": "2026-12-12T10:00:00.000Z", "status": "completed",
           "control": {"warm": True, "prime": {"promptTokens": 24000, "cachedTokens": 0},
                       "check": {"promptTokens": 24000, "cachedTokens": 21946}},
           "request": {"path": "/interactions", "bodyExtra": None, "cacheKey": "none",
                       "headers": {"content-type": "application/json", "x-goog-api-key": "(not recorded)"},
                       "body": body},
           "checks": [{"sampleId": f"2.5m-r{i}", "targetAgeMs": 150000, "actualAgeMs": 150500, "warm": True,
                       "promptTokens": 24000, "cachedTokens": 21946} for i in (1, 2, 3)]}
    if reasoning:
        out["reasoning"] = reasoning
    return out


class ManifestHandling(unittest.TestCase):
    """A probe run on google-api builds like any key run; the thinking level it asked is its options.reasoning."""

    def build(self, run_file, route="google-api", client="direct", **run):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "T.json"), "w") as f:
                json.dump(run_file, f)
            bo.ROOT = root
            entry = {"id": "x/T", "file": "results/T.json", "route": route, "client": client,
                     "model": "gemini-4-neon", **run}
            return bo.build_cache({"runs": [entry]})[0]

    def test_reasoning_from_the_run_file(self):
        e = self.build(probe_file("interactions", "low"))
        self.assertEqual((e["route"], e["client"], e["model"]), ("google-api", "direct", "gemini-4-neon"))
        self.assertEqual(e["options"], {"reasoning": "low"})
        self.assertEqual(e["tools"]["probe"], "0.3.6")

    def test_no_reasoning_no_option(self):
        e = self.build(probe_file("generate-content"))
        self.assertEqual(e["options"], {})

    def test_the_ultra_login_builds_too(self):
        e = self.build(probe_file("interactions", "low"), route="google-ai-ultra")
        self.assertEqual(e["route"], "google-ai-ultra")

    def test_an_unknown_route_is_still_refused(self):
        with self.assertRaisesRegex(SystemExit, "unknown client or route"):
            self.build(probe_file("interactions", "low"), route="google-nowhere")


if __name__ == "__main__":
    unittest.main()
