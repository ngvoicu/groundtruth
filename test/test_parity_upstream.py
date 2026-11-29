"""Cache parity P4 (docs/cache-parity.md, section 8): the upstream record of 3.6 from the gateway's log, and its public
projection. The fixtures are request logs a scratch Provimux (the installed one) wrote against the stand-in provider
on 127.0.0.1 (test/fixtures/parity_upstream/make_fixtures.py): the three formats, equal and not-equal cases, a tool the
gateway added, a field it removed, a prefix it changed. No network in the test.
"""
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import parity_upstream as U  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "parity_upstream")
SAMPLES = {"gt-fx01-gw-real-300s-r0": {"arm": "gw"}, "gt-fx02-gw-real-3600s-r0": {"arm": "gw"},
           "gt-fx03-gw-real-300s-r0": {"arm": "gw"}, "gt-fx04-session-real-300s-r0": {"arm": "session"}}


def rows_of(fmt):
    rows, unmatched = U.window_rows(os.path.join(FIX, fmt), SAMPLES)
    return rows, unmatched


def by(rows, sample, role):
    return [r for r in rows if r["sample"] == sample and r["role"] == role]


class TestThreeFormats(unittest.TestCase):
    def test_every_request_has_one_row_with_its_role(self):
        expect = {"codex": [("gt-fx01-gw-real-300s-r0", ["prime", "check"]),
                            ("gt-fx04-session-real-300s-r0", ["prime", "keep-warm", "check"])],
                  "claude": [("gt-fx02-gw-real-3600s-r0", ["prime", "check"])],
                  "devin": [("gt-fx03-gw-real-300s-r0", ["prime", "check"])]}
        for fmt, samples in expect.items():
            rows, unmatched = rows_of(fmt)
            self.assertEqual(unmatched, 0)
            self.assertEqual(len(rows), len(os.listdir(os.path.join(FIX, fmt))))
            for sid, roles in samples:
                self.assertEqual([r["role"] for r in rows if r["sample"] == sid], roles, fmt)
            self.assertEqual({r["upstream"]["format"] for r in rows},
                             {"codex": {"responses"}, "claude": {"messages"}, "devin": {"devin"}}[fmt])

    def test_equal_and_not_equal(self):
        codex, _ = rows_of("codex")
        for r in codex:
            # the Codex format: Pi's session id reaches the backend as the session header and the cache key
            self.assertEqual(r["affinity"], {"header": "session-id", "present": True, "equals_client_session": True,
                                             "same_as_priming": True})
            self.assertEqual(r["cache_key"]["field"], "prompt_cache_key")
            self.assertTrue(r["cache_key"]["equals_client_session"] and r["cache_key"]["same_as_priming"])
        claude, _ = rows_of("claude")
        for r in claude:
            # Claude Code's session header is the gateway's own id: not Pi's, but one for the whole conversation
            self.assertEqual(r["affinity"]["header"], "x-claude-code-session-id")
            self.assertEqual((r["affinity"]["equals_client_session"], r["affinity"]["same_as_priming"]), (False, True))
            self.assertFalse(r["cache_key"]["present"])
        devin, _ = rows_of("devin")
        for r in devin:
            self.assertEqual((r["cache_key"]["field"], r["cache_key"]["equals_client_session"],
                              r["cache_key"]["same_as_priming"]), ("cascade_id", False, True))

    def test_an_added_tool_a_removed_field_a_changed_prefix(self):
        codex, _ = rows_of("codex")
        for r in codex:
            self.assertIn("tools[image_generation]", r["changed_by_gateway"]["added"])
            self.assertIn("prompt_cache_options", r["changed_by_gateway"]["removed"])
            self.assertIn("header:originator", r["changed_by_gateway"]["replaced"])
            self.assertEqual(r["tools"], ["read", "image_generation"])
        # the Codex check and keep-warm keep the priming's prefix byte for byte; the stand-in's cache reads it
        for r in by(codex, "gt-fx01-gw-real-300s-r0", "check") + by(codex, "gt-fx04-session-real-300s-r0", "keep-warm"):
            self.assertIs(r["fingerprints"]["prefix_same_as_priming"], True)
            self.assertGreater(r["usage"]["cache_read"], 0)
        # Claude: the gateway puts Pi's system part elsewhere in the check than in the priming: the prefix changed,
        # and the stand-in's cache missed it; the cache marks moved with it
        claude, _ = rows_of("claude")
        prime, check = by(claude, "gt-fx02-gw-real-3600s-r0", "prime")[0], by(claude, "gt-fx02-gw-real-3600s-r0", "check")[0]
        self.assertIs(check["fingerprints"]["prefix_same_as_priming"], False)
        self.assertNotEqual(prime["fingerprints"]["system"], check["fingerprints"]["system"])
        self.assertEqual(check["usage"]["cache_read"], 0)
        self.assertIn("metadata", prime["changed_by_gateway"]["added"])
        self.assertIn("header:x-claude-code-session-id", prime["changed_by_gateway"]["added"])
        self.assertEqual(prime["lifetime"]["marks"], 4)
        self.assertIn("messages[-1]", prime["lifetime"]["mark_places"])
        self.assertIsNone(prime["lifetime"]["asked"])            # a key's marks: no lifetime written (1.2)
        self.assertEqual(prime["usage"]["cache_write_5m"], prime["usage"]["cache_write"])
        # Devin: the log is a rebuilt call, so no prefix or system is judged from it
        devin, _ = rows_of("devin")
        for r in devin:
            self.assertIsNone(r["fingerprints"]["prefix_same_as_priming"])
            self.assertEqual(r["changed_by_gateway"], {"added": [], "removed": [], "replaced": []})
            self.assertTrue(r["usage"]["input"] > 0)

    def test_lifetime_asked(self):
        body = {"system": [{"type": "text", "text": "s", "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
                "messages": [{"role": "user", "content": [{"type": "text", "text": "x",
                                                           "cache_control": {"type": "ephemeral", "ttl": "1h"}}]}]}
        self.assertEqual(U.lifetime_of("messages", body),
                         {"asked": "1h", "field": "cache_control.ttl", "marks": 2,
                          "mark_places": ["messages[-1]", "system[-1]"]})
        self.assertEqual(U.lifetime_of("responses", {"prompt_cache_retention": "24h"})["field"], "prompt_cache_retention")
        self.assertEqual(U.lifetime_of("responses", {"prompt_cache_options": {"ttl": "30m"}})["asked"], "30m")


class TestPublished(unittest.TestCase):
    """No session id, key, response id or header value in any published row."""

    def forbidden(self):
        """Every value a published row must not hold, gathered from the logs themselves."""
        out = set(SAMPLES)
        for fmt in ("codex", "claude", "devin"):
            for f in os.listdir(os.path.join(FIX, fmt)):
                text = open(os.path.join(FIX, fmt, f)).read()
                p = U.parse_log(text)
                heads = [p["client"].get("headers") or {}, (p.get("response") or {}).get("headers") or {}]
                for up in p["upstream"]:
                    heads += [up.get("headers") or {}, up.get("response_headers") or {}]
                    b = up.get("body") or {}
                    for k in ("prompt_cache_key", "cascade_id"):
                        if b.get(k):
                            out.add(b[k])
                    meta = (b.get("metadata") or {}).get("user_id")
                    if meta:
                        for v in json.loads(meta).values():
                            if v:
                                out.add(v)
                for h in heads:
                    for v in h.values():
                        if len(v) >= 12:            # a header's value (short words like "oauth" are enumerated values)
                            out.add(v)
                out.update(re.findall(r'"id":\s*"((?:resp|msg|interaction)_[^"]+)"', text))
                out.update(re.findall(r"value=(\S+)", text))
        return {v for v in out if len(v) >= 6}

    def test_no_session_id_key_response_id_or_header_value(self):
        bad = self.forbidden()
        self.assertGreater(len(bad), 30)
        for fmt in ("codex", "claude", "devin"):
            rows, _ = rows_of(fmt)
            published = json.dumps([U.project(r) for r in rows])
            for v in bad:
                self.assertNotIn(v, published, f"{fmt}: a value of the log is in a published row")
            # the private rows hold no such value either: they are hashes and flags already
            private = json.dumps([{k: v for k, v in r.items() if k != "sample"} for r in rows])
            for v in bad - set(SAMPLES):
                self.assertNotIn(v, private, f"{fmt}: a value of the log is in a private row")
        pub = U.project(rows_of("codex")[0][0])
        self.assertEqual(pub["sample"], "gw-real-300s-r0")          # the sample's name, never its session id
        self.assertTrue(pub["response_id"].startswith("sha12:"))

    def test_a_value_out_of_its_shape_is_refused(self):
        row, = by(rows_of("codex")[0], "gt-fx01-gw-real-300s-r0", "prime")
        for path, value in ((("service_tier", "answered"), "sk-PLANTED-0123456789"),
                            (("account",), "a.nb4sbp3cnoway6hwnwrw"),
                            (("response_id",), "resp_0123456789abcdef"),
                            (("changed_by_gateway", "added"), ["header:session-id=gt-fx01"]),
                            (("upstream", "path"), "/responses?key=PLANTED"),
                            (("lifetime", "asked"), "PLANTED"),
                            (("affinity", "header"), "x-planted")):
            r = json.loads(json.dumps(row))
            node = r
            for k in path[:-1]:
                node = node[k]
            node[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                U.project(r)
        with self.assertRaises(ValueError):
            U.project(dict(row, sample="not-a-window-sample"))

    def test_summary(self):
        rows, _ = rows_of("codex")
        s = U.summary(rows)
        self.assertEqual(s["session"]["keep_warm"], 1)
        self.assertEqual((s["gw"]["requests"], s["gw"]["affinity_equal"], s["gw"]["cache_key_equal"],
                          s["gw"]["prefix_checked"], s["gw"]["prefix_same_as_priming"]), (2, 2, 2, 1, 1))
        self.assertIn("added:tools[image_generation]", s["gw"]["changed_by_gateway"])

    def test_a_websocket_log_is_not_guessed_into_rows(self):
        text = ("=== REQUEST INFO ===\nURL: /v1/responses\nTimestamp: 2026-11-29T00:00:00Z\n\n=== HEADERS ===\n"
                "Upgrade: websocket\n\n=== REQUEST BODY ===\n{\"input\": \"gt-ws01-session-real-300s-r0\"}\n\n"
                "=== WEBSOCKET TIMELINE ===\n{\"type\": \"response.create\"}\n\n=== RESPONSE ===\nStatus: 101\n")
        import tempfile
        import shutil
        d = tempfile.mkdtemp(prefix="gt-parity-ws-")
        try:
            with open(os.path.join(d, "v1-responses-ws.log"), "w") as f:
                f.write(text.replace("=== WEBSOCKET TIMELINE ===", "=== API WEBSOCKET TIMELINE ==="))
            rows, _ = U.window_rows(d, {"gt-ws01-session-real-300s-r0": {"arm": "session"}})
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["websocket_unsplit"])
            self.assertEqual(U.project(rows[0])["upstream"]["transport"], "websocket")
            self.assertEqual(U.summary(rows)["session"]["websocket_unsplit"], 1)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
