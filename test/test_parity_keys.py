"""Cache parity on a key route (P9, for the OpenAI key): the scratch gateway holds the route's key as one group
of Provimux's `api-keys`, `gw` and `session` are no longer refused there, and a lifetime asked with
`prompt_cache_options.ttl` (`12h`) goes to Pi's arms as GT_CACHE_TTL (the recorder adds the field).

No network, no model, no provider.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "harness"))
import parity as W  # noqa: E402


class TestKeyGateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-keys-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_the_key_is_one_codex_group_on_the_api(self):
        g = W.Gateway(self.tmp, 18555, settings="requests:\n  payload: {}\n",
                      upstream_key=W.KEY_UPSTREAM["openai-api"] + ("sk-test-123",))
        g.key = "client"
        text = g.config_text()
        self.assertIn('api-keys:\n  codex:\n    - name: "parity-codex"\n      base-url: "https://api.openai.com/v1"\n'
                      '      keys:\n        - api-key: "sk-test-123"\n', text)
        self.assertTrue(text.endswith("requests:\n  payload: {}\n"))   # the copied settings stay last
        self.assertEqual(text.count("api-keys:"), 2)                    # access.api-keys and the provider root

    def test_a_login_gateway_has_no_key_group(self):
        g = W.Gateway(self.tmp, 18555)
        g.key = "client"
        self.assertNotIn("\napi-keys:", g.config_text())

    def test_the_config_and_its_key_are_removed_by_gateway_down(self):
        g = W.Gateway(self.tmp, 18555, upstream_key=W.KEY_UPSTREAM["openai-api"] + ("sk-test-123",))
        g.key = "client"
        os.makedirs(os.path.join(self.tmp, "pmx"), mode=0o700)
        W._private_write(os.path.join(self.tmp, "pmx", "config.yaml"), g.config_text())
        W.gateway_down(self.tmp)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "pmx", "config.yaml")))

    def test_the_openai_key_arms_are_built_and_the_other_keys_still_wait(self):
        for arm in ("pi", "gw", "session"):
            self.assertIsNone(W.not_built("openai-api", arm), arm)
        for route in ("anthropic-api", "openrouter"):
            self.assertIn("P9", W.not_built(route, "gw"))
            self.assertIn("P9", W.not_built(route, "session"))

    def test_the_12h_pair_of_the_plan(self):
        plan = W.load_plan()
        pair = W.pair_plan(plan, "openai-api", "gpt-6.2-sol", "12h")
        self.assertEqual(pair["lifetime"], "12h")
        self.assertEqual(pair["arms"], ["pi", "gw"])
        self.assertIn(43200, pair["documented_s"])
        self.assertTrue(any(a < 43200 for a in pair["ages_s"]) and any(a > 43200 for a in pair["ages_s"]))


class TestRouteSettings(unittest.TestCase):
    def test_the_openai_key_turns_codex_cloaking_off(self):
        pair = W.pair_plan(W.load_plan(), "openai-api", "gpt-6.2-sol")
        text, names = W.gateway_add_yaml(pair["gateway_add"], ["routing.session-affinity", "requests.payload"])
        self.assertEqual(text, "upstream:\n  codex:\n    disable-codex-cloaking: true\n")
        self.assertEqual(names, ["upstream.codex.disable-codex-cloaking"])

    def test_a_copied_section_of_the_same_root_is_refused(self):
        with self.assertRaises(SystemExit):
            W.gateway_add_yaml({"upstream": {"codex": {"disable-codex-cloaking": True}}}, ["upstream.claude"])

    def test_the_login_routes_add_nothing(self):
        self.assertIsNone(W.pair_plan(W.load_plan(), "codex-subscription", "gpt-6.2-sol")["gateway_add"])


class TestOpenAIUsage(unittest.TestCase):
    def test_a_key_reports_its_writes_by_lifetime(self):
        u = {"input_tokens": 1245, "output_tokens": 5, "input_tokens_details": {
            "cached_tokens": 0, "cache_write_tokens": 1242,
            "cache_write_tokens_details": {"ttl_30m_tokens": 0, "ttl_12h_tokens": 1242}}}
        self.assertEqual(W.norm_usage(u), {"input": 1245, "cache_read": 0, "cache_write": 1242, "cache_write_30m": 0,
                                           "cache_write_12h": 1242, "output": 5})

    def test_the_plan_reports_none(self):
        u = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 64}}
        self.assertEqual(W.norm_usage(u), {"input": 100, "cache_read": 64, "cache_write": 0})


if __name__ == "__main__":
    unittest.main()
