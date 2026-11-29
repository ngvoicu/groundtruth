"""scripts/build_observed.py: a run is filed by the lifetime that reached the provider, not by the one the client asked
for (options), and added_by_proxy names what a proxy added.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
import agent_gateway as ag  # noqa: E402
from test_agent_gateway import run_rows  # noqa: E402

spec = importlib.util.spec_from_file_location("build_observed", os.path.join(HERE, "..", "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)

ONE_HOUR = {"input_tokens": 2, "cache_creation_input_tokens": 2567, "cache_read_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 2567}}
PROOF = "Provimux asked Anthropic for the 1-hour cache: every write in the usage was a 1-hour one"


def gateway_rows(sent_ttls=(), usage=ONE_HOUR):
    """A Claude-login run of harness/agent_gateway.py whose client sent markers with `sent_ttls` and whose replies
    report `usage`."""
    rows = run_rows([(150, 150.0, True, True)])
    for r in rows:
        for q in r.get("requests") or []:
            q["cache_control_ttls"] = list(sent_ttls)
            q["usage_raw"] = [{"event": "message_start", "usage": usage}]
    return rows


def plain_file(marker):
    """A run file of the TypeScript probe (0.3.0 on) that records its request body with one cache marker."""
    return {"probeVersion": "0.3.1", "label": "T", "model": "m", "startedAt": "2026-11-17T14:37:20.000Z",
            "status": "completed", "control": {"warm": True},
            "request": {"bodyExtra": None, "body": {"system": [{"type": "text", "text": "x", "cache_control": marker}]}},
            "checks": [{"targetAgeMs": 150000, "actualAgeMs": 150004, "warm": True}]}


class Root:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "results"))
        bo.ROOT = self.tmp.name

    def put(self, name, content):
        with open(os.path.join(self.tmp.name, "results", name), "w") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return f"results/{name}"


class Gateway(Root, unittest.TestCase):
    def build(self, rows, route="claude-subscription", **run):
        labels = ag.account_labels(rows)
        path = self.put("R.jsonl", "".join(json.dumps(ag.public_row(r, labels)) + "\n" for r in rows))
        return bo.build_cache({"runs": [{"id": "x/R", "file": path, "route": route, "client": "pi+cliproxyapi",
                                         "model": "m", **run}]})[0]

    def test_one_hour_writes_are_not_filed_without_a_ttl(self):
        with self.assertRaisesRegex(SystemExit, "wrote the 1-hour cache"):
            self.build(gateway_rows(), route="codex-subscription")

    def test_a_ttl_the_client_did_not_send_needs_added_by_proxy(self):
        with self.assertRaisesRegex(SystemExit, "client did not send: added_by_proxy"):
            self.build(gateway_rows(), options={"ttl": "1h"}, note=PROOF)

    def test_filed_by_what_reached_the_provider(self):
        e = self.build(gateway_rows(), options={"ttl": "1h"}, added_by_proxy={"ttl": "1h"}, note=PROOF)
        self.assertEqual(e["options"], {"ttl": "1h", "reasoning": "low"})
        self.assertEqual(e["added_by_proxy"], {"ttl": "1h"})
        self.assertEqual(e["written_ttl"], "1h")

    def test_added_by_proxy_needs_a_note(self):
        with self.assertRaisesRegex(SystemExit, "needs a note"):
            self.build(gateway_rows(), options={"ttl": "1h"}, added_by_proxy={"ttl": "1h"})

    def test_added_by_proxy_is_refused_where_the_client_sent_it(self):
        with self.assertRaisesRegex(SystemExit, "records the client sending ttl 1h"):
            self.build(gateway_rows(sent_ttls=["1h"]), options={"ttl": "1h"}, added_by_proxy={"ttl": "1h"}, note=PROOF)
        e = self.build(gateway_rows(sent_ttls=["1h"]), options={"ttl": "1h"})
        self.assertNotIn("added_by_proxy", e)

    def test_added_by_proxy_must_be_in_the_options(self):
        with self.assertRaisesRegex(SystemExit, "options must hold it too"):
            self.build(gateway_rows(), options={}, added_by_proxy={"ttl": "1h"}, note=PROOF)

    def test_a_proxy_run_on_a_claude_login_says_the_one_hour_ttl(self):
        five = {**ONE_HOUR, "cache_creation": {"ephemeral_5m_input_tokens": 2567, "ephemeral_1h_input_tokens": 0}}
        with self.assertRaisesRegex(SystemExit, "asks for ttl 1h on every request of claude-subscription"):
            self.build(gateway_rows(usage=five))


class Plain(Root, unittest.TestCase):
    def build(self, marker, client="cliproxyapi", route="claude-subscription", **run):
        path = self.put("T.json", plain_file(marker))
        return bo.build_cache({"runs": [{"id": "x/T", "file": path, "route": route, "client": client, "model": "m",
                                         **run}]})[0]

    def test_no_ttl_sent_and_none_in_the_options_is_refused_on_a_claude_login(self):
        with self.assertRaisesRegex(SystemExit, "asks for ttl 1h"):
            self.build({"type": "ephemeral"}, options={"format": "messages"})

    def test_the_recorded_body_shows_who_asked(self):
        with self.assertRaisesRegex(SystemExit, "client did not send"):
            self.build({"type": "ephemeral"}, options={"format": "messages", "ttl": "1h"})
        e = self.build({"type": "ephemeral"}, options={"format": "messages", "ttl": "1h"},
                       added_by_proxy={"ttl": "1h"}, note=PROOF)
        self.assertEqual(e["options"]["ttl"], "1h")
        e = self.build({"type": "ephemeral", "ttl": "1h"}, options={"format": "messages", "ttl": "1h"})
        self.assertNotIn("added_by_proxy", e)

    def test_an_api_key_without_a_ttl_stays_as_it_was(self):
        e = self.build({"type": "ephemeral"}, route="anthropic-api", options={"format": "messages"})
        self.assertNotIn("ttl", e["options"])

    def test_added_by_proxy_only_through_a_proxy(self):
        with self.assertRaisesRegex(SystemExit, "only for a run through a proxy"):
            self.build({"type": "ephemeral"}, client="direct", route="anthropic-api",
                       options={"ttl": "1h"}, added_by_proxy={"ttl": "1h"}, note=PROOF)

    def test_a_field_the_client_sent_is_not_added_by_the_proxy(self):
        f = {**plain_file({"type": "ephemeral"}), "request": {"bodyExtra": {"prompt_cache_retention": "24h"}}}
        path = self.put("M.json", f)
        with self.assertRaisesRegex(SystemExit, "records the client sending"):
            bo.build_cache({"runs": [{"id": "x/M", "file": path, "route": "meta-subscription", "client": "cliproxyapi",
                                      "model": "m", "options": {"prompt_cache_retention": "24h"},
                                      "added_by_proxy": {"prompt_cache_retention": "24h"}, "note": "n"}]})

    def test_a_run_the_proxy_raised_does_not_replace_one_the_client_asked_for(self):
        a = self.put("A.json", plain_file({"type": "ephemeral"}))
        b = self.put("B.json", {**plain_file({"type": "ephemeral", "ttl": "1h"}), "startedAt": "2026-11-17T14:37:35.000Z"})
        base = {"route": "claude-subscription", "client": "cliproxyapi", "model": "m",
                "options": {"format": "messages", "ttl": "1h"}}
        out = bo.build_cache({"runs": [{"id": "x/A", "file": a, **base, "added_by_proxy": {"ttl": "1h"}, "note": PROOF},
                                       {"id": "x/B", "file": b, **base}]})
        self.assertEqual({e["id"]: e["latest"] for e in out}, {"x/A": True, "x/B": True})


class Published(unittest.TestCase):
    """observed.json as committed: no run through Provimux on a Claude login is filed without the 1-hour lifetime."""

    def test_claude_login_runs_through_provimux(self):
        with open(os.path.join(HERE, "..", "observed.json")) as f:
            cache = json.load(f)["cache"]
        runs = [e for e in cache if e["route"] == "claude-subscription" and bo.CLIENT_KINDS[e["client"]] == "proxy"]
        self.assertTrue(runs)
        for e in runs:
            self.assertEqual(e["options"].get("ttl"), "1h", e["id"])
        added = {e["id"] for e in runs if e.get("added_by_proxy") == {"ttl": "1h"}}
        self.assertEqual(added, {"agent-gateway-2026-11-27/F1", "logins-2026-11-17/LF1", "claude-login-2026-11-16/CS1",
                                 "claude-login-2026-11-16/CS3", "claude-login-2026-11-16/CS7"})


if __name__ == "__main__":
    unittest.main()
