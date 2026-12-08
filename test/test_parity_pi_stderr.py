"""Tests for PiDriver._run failure diagnostics (exit_code and sanitized stderr_excerpt)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))

import parity as P  # noqa: E402


def _make_gw_driver(scratch):
    gw = SimpleNamespace(base_url="http://127.0.0.1:18560", key="gt-" + "a1b2c3d4" * 4)
    return P.PiDriver(
        arm="gw",
        route="claude-subscription",
        model="claude-sonnet-5-5",
        effort="low",
        scratch=scratch,
        credential_env={},
        gateway=gw,
        extension="/opt/fake-ext",
    )


class TestPiDriverStderrExcerpt(unittest.TestCase):
    def test_nonzero_exit_records_exit_code_and_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            drv = _make_gw_driver(tmp)
            env_secret = "gt-" + "a1b2c3d4" * 4
            bearer_short = "tokShort99"
            bearer_long = "xyz" * 10
            api_key = "sk-" + "ant-oat01-" + "Z" * 24
            jwt_tok = "eyJ" + "headerPart123" + "." + "payloadPart456"
            cookie_val = "sid=secretCookie123; csrftoken=csrfVal987"
            email = "alice.dev" + "@example.org"
            other_home = "/" + "Users" + "/alice/private/key.json"
            raw_stderr = "\n".join([
                "Error: HTTP 410 Gone from endpoint",
                f"Authorization: Bearer {bearer_short}",
                f"Proxy-Authorization: Basic dXNlcjpwYXNz",
                f"X-Api-Key: {api_key}",
                f"Cookie: {cookie_val}",
                f"Set-Cookie: session=abc987; HttpOnly",
                f"env_leak={env_secret} Bearer {bearer_long}",
                f"tok={jwt_tok} access_token=myAccTok42",
                '{"token": "jsonTokSecret77", "detail": "keep-detail"}',
                f"contact={email} path={other_home} scratch={tmp}/records/x",
            ])
            fake_proc = SimpleNamespace(returncode=2, stdout="", stderr=raw_stderr)
            with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                 mock.patch.object(P.subprocess, "run", return_value=fake_proc):
                out = drv._run("sid-fail", "baseline", "hi")

            self.assertFalse(out["ok"])
            self.assertEqual(out["exit_code"], 2)
            excerpt = out["stderr_excerpt"]
            self.assertIsInstance(excerpt, str)
            self.assertLessEqual(len(excerpt), P.STDERR_EXCERPT_LIMIT)
            self.assertIn("HTTP 410 Gone", excerpt)
            self.assertIn("keep-detail", excerpt)
            for forbidden in (
                env_secret,
                bearer_short,
                bearer_long,
                "dXNlcjpwYXNz",
                api_key,
                jwt_tok,
                "secretCookie123",
                "csrfVal987",
                "abc987",
                "myAccTok42",
                "jsonTokSecret77",
                email,
                "alice",
                tmp,
            ):
                self.assertNotIn(forbidden, excerpt, f"secret leaked: {forbidden!r}")

    def test_window_call_emits_exit_code_and_stderr_excerpt_to_raw_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            drv = _make_gw_driver(tmp)
            raw_path = os.path.join(tmp, "raw.jsonl")
            secret = "sk-" + "live1234567890"
            fake_proc = SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=f"model lookup failed (Authorization: Bearer {secret})",
            )
            with open(raw_path, "w") as rawf:
                win = P.Window(
                    {"route": "claude-subscription", "model": "claude-sonnet-5-5", "lifetime": "1h", "arms": ["gw"]},
                    {"gw": drv},
                    lambda row: rawf.write(json.dumps(row) + "\n"),
                )
                with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                     mock.patch.object(P.subprocess, "run", return_value=fake_proc):
                    win.call("gw", "baseline", "sid-raw", lambda: drv.baseline("sid-raw"))

            with open(raw_path) as f:
                rows = [json.loads(line) for line in f]
            req_rows = [r for r in rows if r.get("kind") == "request"]
            self.assertEqual(len(req_rows), 1)
            row = req_rows[0]
            self.assertFalse(row["ok"])
            self.assertEqual(row["exit_code"], 1)
            self.assertIn("model lookup failed", row["stderr_excerpt"])
            self.assertNotIn(secret, row["stderr_excerpt"])

    def test_truncates_long_stderr_to_limit(self):
        long_err = "failure detail " * 80
        excerpt = P.sanitize_stderr_excerpt(long_err)
        self.assertLessEqual(len(excerpt), P.STDERR_EXCERPT_LIMIT)
        self.assertTrue(excerpt.endswith("..."))

    def test_timeout_records_timeout_exit_code_and_sanitized_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            drv = _make_gw_driver(tmp)
            tok = "sk-" + "timeout9876543"
            acct = "a." + "abcdefg234567abcdefg"
            rid = "resp_" + "abc123XYZ789"
            home_p = "/" + "Users" + "/alice/secret/subpath.json"
            exc = subprocess.TimeoutExpired(
                cmd=["pi"],
                timeout=5,
                stderr=f"hung with X-Api-Key: {tok} acct={acct} id={rid} file={home_p} x-codex-primary-used-percent: 42".encode(),
            )
            with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                 mock.patch.object(P.subprocess, "run", side_effect=exc):
                out = drv._run("sid-to", "baseline", "hi")
            self.assertFalse(out["ok"])
            self.assertEqual(out["exit_code"], "timeout")
            self.assertIn("hung with", out["stderr_excerpt"])
            for forbidden in (tok, acct, rid, "alice", "secret/subpath.json", "42"):
                self.assertNotIn(forbidden, out["stderr_excerpt"], forbidden)

    def test_sanitize_stderr_home_before_redactor_ids_and_quota(self):
        acct = "s." + "bcdefgh234567bcdefgh"
        resp_id = "resp_" + "NonHexId98765"
        msg_id = "msg_" + "0123456789abcd"
        req_id = "req_" + "0123456789abcd"
        wrksp_id = "wrksp_" + "0123456789ab"
        acct_id = "acct_" + "0123456789ab"
        org_id = "org-" + "0123456789ab"
        gt_tag = "gt-1a2b3c4d-gw-real-3600s-r0"
        home_dir = "/" + "Users" + "/bob"
        raw = (
            f"open {home_dir}/private/nested/config.json failed; "
            f"{acct} {resp_id} {msg_id} {req_id} {wrksp_id} {acct_id} {org_id} {gt_tag} "
            "anthropic-ratelimit-unified-7d-utilization=0.87 retry-after: 19 you used 87% of your weekly quota"
        )
        out = P.sanitize_stderr_excerpt(raw, paths=[home_dir], limit=1000)
        self.assertIn("open <home> failed", out)
        for forbidden in (
            "bob", "private/nested/config.json", acct, resp_id, msg_id, req_id,
            wrksp_id, acct_id, org_id, gt_tag, "0.87", "19", "87%",
        ):
            self.assertNotIn(forbidden, out, forbidden)

    def test_ok_run_omits_exit_code_and_stderr_excerpt(self):
        with tempfile.TemporaryDirectory() as tmp:
            drv = _make_gw_driver(tmp)

            def fake_run(argv, env, **kwargs):
                recf = env["GT_RECORD"]
                with open(recf, "w") as f:
                    f.write(json.dumps({"ev": "request", "model": "claude-sonnet-5-5"}) + "\n")
                    f.write(json.dumps({"ev": "response", "status": 200, "account": "a.aaaaaaaaaaaaaaaaaaaa", "auth_kind": "oauth"}) + "\n")
                    f.write(json.dumps({"ev": "answer", "type": "message_stop", "model": "claude-sonnet-5-5",
                                        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 2}}) + "\n")
                return SimpleNamespace(returncode=0, stdout="ok", stderr="Warning: benign")

            with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                 mock.patch.object(P.subprocess, "run", side_effect=fake_run):
                out = drv._run("sid-ok", "baseline", "hi")
            self.assertTrue(out["ok"])
            self.assertNotIn("exit_code", out)
            self.assertNotIn("stderr_excerpt", out)


if __name__ == "__main__":
    unittest.main()
