"""Offline tests for results/serialisation-cache-2026-12-02/run.py.

No network, no model, no API key.
"""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDER = os.path.join(REPO, "results", "serialisation-cache-2026-12-02")
SCRIPT = os.path.join(FOLDER, "run.py")
README = os.path.join(FOLDER, "README.md")


def load_runner():
    spec = importlib.util.spec_from_file_location("serialisation_cache_run", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestSerialisationCacheRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_runner()

    def test_no_board_id_in_script_or_readme(self):
        for path in (SCRIPT, README):
            with open(path) as f:
                text = f.read()
            self.assertNotRegex(text, r"\bT-\d+\b")
            self.assertNotIn("1171", text)

    def test_body_differences_and_sizes(self):
        base, items = self.mod.conversation(88)
        b1 = self.mod.encode(self.mod.body("X", "k", "gpt-6.2-sol", base, items))
        bc = self.mod.encode(self.mod.body("X", "k", "gpt-6.2-sol", base, self.mod.compacted(items)))
        bd = self.mod.encode(self.mod.body("X", "k", "gpt-6.2-sol", base, self.mod.no_logprobs(items)))
        self.assertGreater(len(b1), len(bc))
        self.assertGreater(len(b1), len(bd))
        self.assertEqual(len(b1) - len(bc), 100)  # 20 tool calls x 5 spaces removed (", " and ": ")
        self.assertGreater(self.mod.first_diff(b1, bc), self.mod.first_diff(b1, bd))

    def test_prices_and_budget_stop(self):
        self.assertEqual(self.mod.BUDGET_USD, 2.9)
        self.assertEqual(self.mod.PRICES["gpt-6.2-sol"], (2, 0.1, 2.5, 5, 10))
        self.assertEqual(self.mod.PRICES["gpt-6.2-astra"], (8, 0.4, 10, 20, 40))
        self.assertEqual(self.mod.PRICES["gpt-6.3-astra"], (8, 0.4, 10, 20, 40))
        self.assertEqual(self.mod.PRICES["gpt-6.1-terra"], (1, 0.05, 1.25, 2.5, 5))
        u = self.mod.usage_row({
            "input_tokens": 40662,
            "output_tokens": 5,
            "input_tokens_details": {
                "cached_tokens": 0,
                "cache_write_tokens": 40659,
                "cache_write_tokens_details": {"ttl_30m_tokens": 40659, "ttl_12h_tokens": 0},
            },
        }, "gpt-6.2-sol")
        self.assertAlmostEqual(u["usd"], 0.10170, places=4)

    def test_send_refuses_above_budget_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            spent_file = os.path.join(tmp, "spent.json")
            with open(spent_file, "w") as f:
                json.dump({"usd": 2.8}, f)
            day = mock.Mock()
            day.may_send.return_value = True
            with mock.patch.object(self.mod, "SPENT", spent_file), \
                    mock.patch.object(self.mod, "IN_FLIGHT_USD", 0.0), \
                    mock.patch.object(self.mod.urllib.request, "urlopen", side_effect=AssertionError("must not send")):
                r, why = self.mod.send(day, "sk-fake", {"ok": True}, "gpt-6.2-sol", 0.2)
            self.assertIsNone(r)
            self.assertIn("budget:", why)

    def test_public_answer_drops_provider_ids(self):
        ans = {
            "id": "resp_0123456789abcdef",
            "model": "gpt-6.2-sol",
            "status": "completed",
            "prompt_cache_options": {"ttl": "30m"},
            "output": [{"id": "msg_0123456789abcdef", "content": [{"type": "output_text", "text": "OK"}]}],
        }
        pub = self.mod.public_answer(ans)
        text = json.dumps(pub)
        self.assertEqual(pub["output_text"], "OK")
        self.assertNotRegex(text, r"(?:resp|msg|req)_[A-Za-z0-9_-]{8,}")


if __name__ == "__main__":
    unittest.main()
