"""Unit tests for gateway protocol-3 `provimux.answered_attempt` account attribution.

Covers `parity_upstream.py` (HTTP SSE LF/CRLF, multi-line data, non-stream JSON, WebSocket envelope,
`request_id` verification, legacy v2 header precedence), `parity_recorder.ts` (`provimux:bridge:v5`
discover/ready and `message_end` `confirmedAttemptKey` fallback + dedup), `parity.py` (`PiDriver._run`),
`parity_session.py` (`phases` and `SessionDriver._result`), `workday_arms.public_line` scrubbing,
`agent_gateway.py` (`Relay` SSE/JSON fallback, mismatch rejection, legacy precedence, `public_row` scrubbing),
and `codex_cache_ab_recorder.ts` + `codex_cache_ab.py` (`run_pi` arm `d` and `publish` scrubbing).
"""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from email.message import Message
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))

import agent_gateway as AG  # noqa: E402
import codex_cache_ab as AB  # noqa: E402
import parity as P  # noqa: E402
import parity_session as S  # noqa: E402
import parity_upstream as U  # noqa: E402
import workday_arms as WA  # noqa: E402

ACCT_A = "s." + "mockaaaaaaaaaaaaaaaa"
ACCT_B = "s." + "mockbbbbbbbbbbbbbbbb"
ACCT_V2 = "s." + "legacycccccccccccccc"
SID = "gt-p301-gw-real-300s-r0"


def _http_log(
    *,
    url="/v1/messages",
    upstream_url="https://api.anthropic.com/v1/messages",
    resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-1\nX-Cpa-Auth-Kind: oauth",
    resp_body="",
    client_body=None,
    api_resp_body='event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","model":"claude-sonnet-5-5","usage":{"input_tokens":100,"cache_read_input_tokens":0,"cache_creation_input_tokens":0}}}\n',
    eol="\n",
):
    cbody = json.dumps(client_body or {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": SID}]})
    lines = [
        "=== REQUEST INFO ===",
        "Timestamp: 2026-12-08T16:30:00.000Z",
        f"URL: {url}",
        "",
        "=== HEADERS ===",
        "Content-Type: application/json",
        "",
        "=== REQUEST BODY ===",
        cbody,
        "",
        "=== API REQUEST 1 ===",
        "Timestamp: 2026-12-08T16:30:00.010Z",
        f"Upstream URL: {upstream_url}",
        "Auth: provider=claude, auth_id=claude-test.json, label=claude, type=oauth",
        "Headers:",
        "X-Claude-Code-Session-Id: sess-1",
        "Body:",
        cbody,
        "",
        "=== API RESPONSE 1 ===",
        "Status: 200",
        "Headers:",
        "Content-Type: text/event-stream",
        "Body:",
        api_resp_body,
        "",
        "=== RESPONSE ===",
        "Status: 200",
        "",
        "Headers:",
        resp_headers,
        "",
        "Body:",
        resp_body,
        "",
    ]
    return eol.join(lines)


def _receipt_dto(account=ACCT_A, request_id="req-1", attempt_id="att-1", entry="claude-subscription/claude-sonnet-5-5", api="messages"):
    return {
        "gateway_protocol": 3,
        "request_id": request_id,
        "attempt_id": attempt_id,
        "account": account,
        "entry": entry,
        "api": api,
        "billing_mode": "included",
        "block_ttls": ["1h"] if api == "messages" else None,
        "write_tokens": {"5m": 0, "1h": 100} if api == "messages" else None,
    }


def _ws_log(down_frames, *, upstream_http=False):
    down_lines = [
        "=== WEBSOCKET TIMELINE ===",
        "Timestamp: 2026-12-08T16:30:00.000Z",
        "Event: websocket.request",
        json.dumps({"type": "response.create", "model": "muse-wonder-1.0", "prompt_cache_key": SID, "input": [{"role": "user", "content": SID}]}),
    ]
    for i, frame in enumerate(down_frames, 1):
        down_lines += [
            f"Timestamp: 2026-12-08T16:30:00.{i:03d}Z",
            "Event: websocket.response",
            json.dumps(frame),
        ]
    parts = [
        "=== REQUEST INFO ===",
        "Timestamp: 2026-12-08T16:30:00.000Z",
        "URL: /backend-api/codex/responses",
        f"Upstream Transport: {'http' if upstream_http else 'websocket'}",
        "",
        "=== HEADERS ===",
        f"Session-Id: {SID}",
        "",
        *down_lines,
        "",
    ]
    if upstream_http:
        parts += [
            "=== API REQUEST 1 ===",
            "Timestamp: 2026-12-08T16:30:00.001Z",
            "Upstream URL: https://example.invalid/backend-api/codex/responses",
            "Headers:",
            f"Session-Id: {SID}",
            "Body:",
            json.dumps({"model": "muse-wonder-1.0", "prompt_cache_key": SID, "input": [{"role": "user", "content": SID}]}),
            "",
            "=== API RESPONSE 1 ===",
            "Status: 200",
            "Headers:",
            "Content-Type: text/event-stream",
            "Body:",
            'data: {"type":"response.completed","response":{"id":"resp_1","status":"completed","usage":{"input_tokens":50,"output_tokens":5}}}\n',
        ]
    else:
        parts += [
            "=== API WEBSOCKET TIMELINE ===",
            "Timestamp: 2026-12-08T16:30:00.001Z",
            "Event: api.websocket.request",
            "Upstream URL: wss://example.invalid/backend-api/codex/responses",
            "Headers:",
            f"Session-Id: {SID}",
            "Body:",
            json.dumps({"model": "muse-wonder-1.0", "prompt_cache_key": SID, "input": [{"role": "user", "content": SID}]}),
            "Timestamp: 2026-12-08T16:30:00.002Z",
            "Event: api.websocket.response",
            json.dumps({"type": "response.completed", "response": {"id": "resp_1", "status": "completed", "usage": {"input_tokens": 50, "output_tokens": 5}}}),
        ]
    return "\n".join(parts) + "\n"


class TestUpstreamProtocol3Receipts(unittest.TestCase):
    def _window_one(self, log_text, filename="v1-messages-1.log"):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, filename), "w", newline="") as f:
                f.write(log_text)
            rows, unmatched = U.window_rows(tmp, {SID: {"arm": "gw"}})
            self.assertEqual(unmatched, 0)
            self.assertEqual(len(rows), 1)
            return rows[0]

    def test_http_sse_anthropic_lf_and_no_body_retained(self):
        rec = _receipt_dto(ACCT_A, "req-anth-1")
        body = (
            'event: message_start\ndata: {"type":"message_start"}\n\n'
            f"event: provimux.answered_attempt\ndata: {json.dumps(rec)}\n\n"
            'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        )
        log = _http_log(
            resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-anth-1\nX-Cpa-Auth-Kind: oauth",
            resp_body=body,
        )
        parsed = U.parse_log(log)
        self.assertEqual(parsed["response"]["account"], ACCT_A)
        self.assertNotIn("body", parsed["response"])
        self.assertNotIn("account_error", parsed["response"])

        row = self._window_one(log)
        self.assertEqual(row["account"], U.h12(ACCT_A))
        pub = U.project(row)
        self.assertEqual(pub["account"], U.h12(ACCT_A))
        self.assertNotIn(ACCT_A, json.dumps(pub))

    def test_http_sse_responses_crlf_and_multiline_data(self):
        rec = _receipt_dto(ACCT_B, "req-codex-1", entry="meta-subscription/muse-wonder-1.0", api="responses")
        pretty = json.dumps(rec, indent=2).splitlines()
        multiline = "\r\n".join(f"data: {ln}" if i % 2 == 0 else f"data:{ln}" for i, ln in enumerate(pretty))
        body = (
            'event: response.created\r\ndata: {"type":"response.created"}\r\n\r\n'
            f": keep-alive comment\r\nevent: provimux.answered_attempt\r\n{multiline}\r\n\r\n"
            'event: response.completed\r\ndata: {"type":"response.completed"}\r\n\r\n'
        )
        cbody = {"model": "muse-wonder-1.0", "prompt_cache_key": SID, "input": [{"role": "user", "content": SID}]}
        api_resp = 'data: {"type":"response.completed","response":{"id":"resp_1","usage":{"input_tokens":50,"output_tokens":5}}}\r\n\r\n'
        log = _http_log(
            url="/backend-api/codex/responses",
            upstream_url="https://example.invalid/backend-api/codex/responses",
            resp_headers="Content-Type: text/event-stream\r\nX-Provimux-Request-Id: req-codex-1\r\nX-Cpa-Auth-Kind: oauth",
            resp_body=body,
            client_body=cbody,
            api_resp_body=api_resp,
        )
        row = self._window_one(log, "backend-api-codex-responses-1.log")
        self.assertEqual(row["account"], U.h12(ACCT_B))

    def test_http_sse_conflicting_valid_receipts_rejected_and_duplicate_or_stray_handled(self):
        first = _receipt_dto(ACCT_A, "req-multi")
        second = _receipt_dto(ACCT_B, "req-multi", attempt_id="att-2")
        stray = _receipt_dto(ACCT_V2, "req-other", attempt_id="att-3")
        # Two valid receipts for different accounts -> rejected with conflicting_receipts
        conflict_body = (
            f"event: provimux.answered_attempt\ndata: {json.dumps(first)}\n\n"
            f"event: provimux.answered_attempt\ndata: {json.dumps(second)}\n\n"
        )
        conflict_log = _http_log(
            resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-multi",
            resp_body=conflict_body,
        )
        parsed = U.parse_log(conflict_log)
        self.assertIsNone(parsed["response"]["account"])
        self.assertEqual(parsed["response"]["account_error"], "conflicting_receipts")

        # Duplicate valid receipts for the same account plus a stray mismatched receipt -> accepted
        dup_body = (
            f"event: provimux.answered_attempt\ndata: {json.dumps(first)}\n\n"
            f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_A, 'req-multi', attempt_id='att-2'))}\n\n"
            f"event: provimux.answered_attempt\ndata: {json.dumps(stray)}\n\n"
        )
        dup_log = _http_log(
            resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-multi",
            resp_body=dup_body,
        )
        self.assertEqual(U.parse_log(dup_log)["response"]["account"], ACCT_A)

    def test_strict_protocol3_receipt_validation_rejects_incomplete_or_malformed(self):
        # Missing X-Provimux-Request-Id header
        body = f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_A, 'req-1'))}\n\n"
        self.assertEqual(
            U.response_receipt_account(body, {"Content-Type": "text/event-stream"}),
            (None, "missing_expected_request_id"),
        )
        self.assertEqual(
            U.response_receipt_account(body, {"Content-Type": "text/event-stream", "X-Provimux-Request-Id": "   "}),
            (None, "missing_expected_request_id"),
        )
        # Missing or empty receipt.request_id
        for bad_rid in (None, "", "  ", 123):
            dto = _receipt_dto(ACCT_A, "req-1")
            if bad_rid is None:
                dto.pop("request_id")
            else:
                dto["request_id"] = bad_rid
            b = f"event: provimux.answered_attempt\ndata: {json.dumps(dto)}\n\n"
            self.assertEqual(
                U.response_receipt_account(b, {"Content-Type": "text/event-stream", "X-Provimux-Request-Id": "req-1"}),
                (None, "missing_request_id"),
            )
        # Wrong or non-int gateway_protocol (including bool!)
        for bad_proto in (None, 2, 4, "3", 3.0, True, False):
            dto = _receipt_dto(ACCT_A, "req-1")
            if bad_proto is None:
                dto.pop("gateway_protocol")
            else:
                dto["gateway_protocol"] = bad_proto
            b = f"event: provimux.answered_attempt\ndata: {json.dumps(dto)}\n\n"
            self.assertEqual(
                U.response_receipt_account(b, {"Content-Type": "text/event-stream", "X-Provimux-Request-Id": "req-1"}),
                (None, "invalid_gateway_protocol"),
                bad_proto,
            )
        # Invalid account marker shapes
        for bad_acct in ("", "acct-1", "x." + "a" * 20, "a." + "a" * 19, "a." + "a" * 21, "a." + "0189" * 5, "a." + "A" * 20):
            dto = _receipt_dto(bad_acct, "req-1")
            b = f"event: provimux.answered_attempt\ndata: {json.dumps(dto)}\n\n"
            self.assertEqual(
                U.response_receipt_account(b, {"Content-Type": "text/event-stream", "X-Provimux-Request-Id": "req-1"}),
                (None, "invalid_account_marker"),
                bad_acct,
            )

    def test_http_sse_unnamed_envelope(self):
        env = {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "req-env")}
        log = _http_log(
            resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-env",
            resp_body=f"data: {json.dumps(env)}\n\n",
        )
        self.assertEqual(U.parse_log(log)["response"]["account"], ACCT_A)

    def test_non_stream_json_receipt_and_no_sse_spoof_inside_json_text(self):
        payload = {"id": "msg_1", "content": [{"type": "text", "text": "OK"}], "provimux_answered_attempt": _receipt_dto(ACCT_A, "req-json")}
        log = _http_log(
            resp_headers="Content-Type: application/json\nX-Provimux-Request-Id: req-json",
            resp_body=json.dumps(payload),
        )
        row = self._window_one(log)
        self.assertEqual(row["account"], U.h12(ACCT_A))

        spoof = {
            "id": "msg_2",
            "content": [{"type": "text", "text": f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_B, 'req-json'))}\n\n"}],
        }
        spoof_log = _http_log(
            resp_headers="Content-Type: application/json\nX-Provimux-Request-Id: req-json",
            resp_body=json.dumps(spoof),
        )
        self.assertIsNone(U.parse_log(spoof_log)["response"]["account"])

    def test_mismatched_request_id_rejected_http_sse_and_json(self):
        sse_log = _http_log(
            resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-expected",
            resp_body=f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_A, 'req-wrong'))}\n\n",
        )
        parsed_sse = U.parse_log(sse_log)
        self.assertIsNone(parsed_sse["response"]["account"])
        self.assertEqual(parsed_sse["response"]["account_error"], "request_id_mismatch")
        self.assertIsNone(self._window_one(sse_log)["account"])

        json_log = _http_log(
            resp_headers="Content-Type: application/json\nX-Provimux-Request-Id: req-expected",
            resp_body=json.dumps({"id": "msg_1", "provimux_answered_attempt": _receipt_dto(ACCT_A, "req-wrong")}),
        )
        parsed_json = U.parse_log(json_log)
        self.assertIsNone(parsed_json["response"]["account"])
        self.assertEqual(parsed_json["response"]["account_error"], "request_id_mismatch")

    def test_legacy_v2_header_still_wins(self):
        log = _http_log(
            resp_headers=(
                f"Content-Type: text/event-stream\nX-Provimux-Account: {ACCT_V2}\n"
                "X-Provimux-Request-Id: req-1\nX-Cpa-Auth-Kind: oauth"
            ),
            resp_body=f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_A, 'req-1'))}\n\n",
        )
        row = self._window_one(log)
        self.assertEqual(row["account"], U.h12(ACCT_V2))

    def test_websocket_receipt_match_mismatch_retry_and_legacy_precedence(self):
        frames_ok = [
            {"type": "response.created", "provimux_request_id": "ws-1", "cpa_auth_kind": "oauth", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
            {"type": "response.completed", "response": {"id": "resp_1", "status": "completed"}},
        ]
        for upstream_http in (False, True):
            row = self._window_one(_ws_log(frames_ok, upstream_http=upstream_http), f"ws-{upstream_http}.log")
            self.assertEqual(row["account"], U.h12(ACCT_A))
            self.assertEqual(row["auth_kind"], "oauth")

        frames_mismatch = [
            {"type": "response.created", "provimux_request_id": "ws-1", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-other", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertIsNone(self._window_one(_ws_log(frames_mismatch), "ws-bad.log")["account"])

        # Failed first attempt without receipt, then retried attempt with valid receipt -> accepted
        frames_retry_ok = [
            {"type": "response.created", "provimux_request_id": "ws-1", "response": {"id": "resp_1"}},
            {"type": "response.created", "provimux_request_id": "ws-2", "response": {"id": "resp_2"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_B, "ws-2", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertEqual(self._window_one(_ws_log(frames_retry_ok), "ws-retry-ok.log")["account"], U.h12(ACCT_B))

        # Two valid receipts for different accounts in the same WS turn -> rejected (conflicting_receipts)
        frames_conflict = [
            {"type": "response.created", "provimux_request_id": "ws-1", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_B, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertIsNone(self._window_one(_ws_log(frames_conflict), "ws-conflict.log")["account"])

        frames_cross_conflict = [
            {"type": "response.created", "provimux_request_id": "ws-1", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
            {"type": "response.created", "provimux_request_id": "ws-2", "response": {"id": "resp_2"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_B, "ws-2", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertIsNone(self._window_one(_ws_log(frames_cross_conflict), "ws-cross-conflict.log")["account"])

        # Missing response.created provimux_request_id -> rejected
        frames_missing_id = [
            {"type": "response.created", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertIsNone(self._window_one(_ws_log(frames_missing_id), "ws-noid.log")["account"])

        frames_legacy = [
            {"type": "response.created", "provimux_account": ACCT_V2, "provimux_request_id": "ws-1", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertEqual(self._window_one(_ws_log(frames_legacy), "ws-v2.log")["account"], U.h12(ACCT_V2))


class TestRecorderAndDriversProtocol3(unittest.TestCase):
    def _run_recorder_node(self, script_body, rec_path, agent_dir):
        rec_ts = os.path.join(ROOT, "harness", "parity_recorder.ts")
        env = dict(os.environ, GT_RECORD=rec_path, PI_CODING_AGENT_DIR=agent_dir)
        p = subprocess.run(
            ["node", "--input-type=module", "-e", script_body, rec_ts, agent_dir, ACCT_A, ACCT_B, ACCT_V2],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(rec_path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_parity_recorder_bridge_discover_ready_dedup_and_fallback(self):
        script = r"""
import { pathToFileURL } from "node:url";
const [recTs, agentDir, acctA, acctB, acctV2] = process.argv.slice(1);
const { default: register } = await import(pathToFileURL(recTs).href);

function makePi() {
  const hooks = new Map();
  const bus = new Map();
  return {
    agentDir,
    on(name, fn) { hooks.set(name, [...(hooks.get(name) || []), fn]); },
    emitHook(name, ev, ctx) { for (const fn of hooks.get(name) || []) fn(ev, ctx); },
    events: {
      on(ch, fn) {
        const set = bus.get(ch) || new Set();
        set.add(fn); bus.set(ch, set);
        return () => set.delete(fn);
      },
      emit(ch, msg) { for (const fn of [...(bus.get(ch) || [])]) fn(msg); },
    },
  };
}

// 1. Bridge discover handshake + dedup against message_end confirmedAttemptKey
const pi1 = makePi();
const listeners1 = new Set();
const bridge1 = {
  version: 5, agentDir,
  onConfirmedTurnOutcome(fn) { listeners1.add(fn); return () => listeners1.delete(fn); },
};
pi1.events.on("provimux:bridge:v5", (m) => {
  if (m.kind === "discover" && m.version === 5) m.reply(bridge1);
});
register(pi1);
const sym = Symbol("confirmed");
globalThis[Symbol.for("pi-provimux.runtime.v5")] = { confirmedAttemptKey: sym };
const receipt1 = { account: acctA, request_id: "r1", attempt_id: "a1" };
for (const fn of listeners1) {
  fn({ kind: "unattributed_ordinary", reason: "no_receipt" });
  fn({ kind: "attributed", receipt: receipt1 });
}
pi1.emitHook("message_end", { message: { role: "assistant", [sym]: { receipt: receipt1 } } });
pi1.emitHook("session_shutdown");

// 2. Late ready announcement
const pi2 = makePi();
register(pi2);
const listeners2 = new Set();
pi2.events.emit("provimux:bridge:v5", {
  kind: "ready",
  version: 5,
  agentDir,
  bridge: { version: 5, agentDir, onConfirmedTurnOutcome(fn) { listeners2.add(fn); return () => listeners2.delete(fn); } },
});
for (const fn of listeners2) fn({ kind: "attributed", receipt: { account: acctB, request_id: "r2", attempt_id: "a2" } });
pi2.emitHook("session_shutdown");

// 3. No bridge host: message_end fallback + legacy v2 response header
const pi3 = makePi();
register(pi3);
pi3.emitHook("after_provider_response", { status: 200, headers: { "x-provimux-account": acctV2 } });
pi3.emitHook("message_end", { message: { role: "assistant", [sym]: { receipt: { account: acctA, request_id: "r3", attempt_id: "a3" } } } });
pi3.emitHook("session_shutdown");
"""
        with tempfile.TemporaryDirectory() as tmp:
            rec_path = os.path.join(tmp, "rec.jsonl")
            agent_dir = os.path.join(tmp, "agent")
            os.makedirs(agent_dir)
            rows = self._run_recorder_node(script, rec_path, agent_dir)
            receipts = [r for r in rows if r.get("ev") == "receipt"]
            self.assertEqual([r["provimux_account"] for r in receipts], [ACCT_A, ACCT_B, ACCT_A])
            self.assertEqual(set(receipts[0].keys()), {"t", "ev", "provimux_account"})
            resps = [r for r in rows if r.get("ev") == "response"]
            self.assertEqual([r["account"] for r in resps], [ACCT_V2])

    def test_pi_driver_reads_receipt_when_legacy_header_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            gw = SimpleNamespace(base_url="http://127.0.0.1:18561", key="gt-" + "a1b2c3d4" * 4)
            drv = P.PiDriver(
                arm="gw",
                route="claude-subscription",
                model="claude-sonnet-5-5",
                effort=None,
                scratch=tmp,
                credential_env={},
                gateway=gw,
                extension="/opt/fake-ext",
            )

            def fake_run(argv, env=None, **_kw):
                with open(env["GT_RECORD"], "w") as f:
                    for row in (
                        {"t": "2026-12-08T16:30:00Z", "ev": "request", "model": "claude-sonnet-5-5", "effort": None},
                        {"t": "2026-12-08T16:30:00Z", "ev": "response", "status": 200, "account": None,
                         "auth_kind": "oauth", "limit_headers": {}},
                        {"t": "2026-12-08T16:30:01Z", "ev": "answer", "type": "message_stop",
                         "model": "claude-sonnet-5-5",
                         "usage": {"input_tokens": 100, "output_tokens": 2, "cache_read_input_tokens": 0,
                                   "cache_creation_input_tokens": 0},
                         "provimux_account": None},
                        {"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_A},
                    ):
                        f.write(json.dumps(row) + "\n")
                return SimpleNamespace(returncode=0, stdout="OK", stderr="")

            with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                 mock.patch.object(P.subprocess, "run", side_effect=fake_run):
                out = drv._run(SID, "prime", "hi")

            self.assertTrue(out["ok"])
            self.assertEqual(out["account"], f"gw:{P.h12(ACCT_A)}")

            # A 1-call turn collecting two distinct accounts must return account=None (never "gw:h1,h2").
            def fake_run_conflict(argv, env=None, **_kw):
                with open(env["GT_RECORD"], "w") as f:
                    for row in (
                        {"t": "2026-12-08T16:30:00Z", "ev": "request", "model": "claude-sonnet-5-5", "effort": None},
                        {"t": "2026-12-08T16:30:00Z", "ev": "response", "status": 200, "account": None,
                         "auth_kind": "oauth", "limit_headers": {}},
                        {"t": "2026-12-08T16:30:01Z", "ev": "answer", "type": "message_stop",
                         "model": "claude-sonnet-5-5",
                         "usage": {"input_tokens": 100, "output_tokens": 2, "cache_read_input_tokens": 0,
                                   "cache_creation_input_tokens": 0},
                         "provimux_account": None},
                        {"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_A},
                        {"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_B},
                    ):
                        f.write(json.dumps(row) + "\n")
                return SimpleNamespace(returncode=0, stdout="OK", stderr="")

            with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                 mock.patch.object(P.subprocess, "run", side_effect=fake_run_conflict):
                out_conflict = drv._run(SID, "prime", "hi")
            self.assertIsNone(out_conflict["account"])

    def test_session_phases_and_result_include_receipt_and_keep_warm(self):
        recs = [
            {"ev": "agent_start"},
            {"t": "t1", "ev": "request", "effort": None},
            {"ev": "response", "status": 200, "account": None, "auth_kind": "oauth", "limit_headers": {}},
            {"ev": "answer", "type": "response.completed", "model": "muse-wonder-1.0",
             "usage": {"input_tokens": 100, "output_tokens": 2}, "provimux_account": None},
            {"ev": "receipt", "provimux_account": ACCT_A},
            {"ev": "settled"},
            {"t": "t2", "ev": "request", "effort": None},
            {"ev": "response", "status": 200, "account": None, "auth_kind": "oauth", "limit_headers": {}},
            {"ev": "answer", "type": "response.completed", "model": "muse-wonder-1.0",
             "usage": {"input_tokens": 100, "output_tokens": 1}, "provimux_account": None},
            {"ev": "receipt", "provimux_account": ACCT_A},
        ]
        ph = S.phases(recs)
        self.assertEqual(len(ph["prime"][0]["receipts"]), 1)
        self.assertEqual(len(ph["keep-warm"][0]["receipts"]), 1)
        drv = SimpleNamespace(W=P, route="meta-subscription", model="muse-wonder-1.0")
        pr = S.SessionDriver._result(drv, ph["prime"], SID, ok=True)
        kw = S.SessionDriver._result(drv, ph["keep-warm"], SID, ok=True)
        self.assertEqual(pr["account"], f"gw:{P.h12(ACCT_A)}")
        self.assertEqual(kw["account"], f"gw:{P.h12(ACCT_A)}")

        # A 1-call session turn with two distinct account markers returns account=None.
        conflict_recs = [
            {"ev": "agent_start"},
            {"t": "t1", "ev": "request", "effort": None},
            {"ev": "response", "status": 200, "account": None, "auth_kind": "oauth", "limit_headers": {}},
            {"ev": "answer", "type": "response.completed", "model": "muse-wonder-1.0",
             "usage": {"input_tokens": 100, "output_tokens": 2}, "provimux_account": None},
            {"ev": "receipt", "provimux_account": ACCT_A},
            {"ev": "receipt", "provimux_account": ACCT_B},
            {"ev": "settled"},
        ]
        ph_c = S.phases(conflict_recs)
        self.assertIsNone(S.SessionDriver._result(drv, ph_c["prime"], SID, ok=True)["account"])

    def test_workday_public_line_scrubs_receipt_event(self):
        raw = json.dumps({"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_A})
        scrubbed_line = WA.public_line(raw)
        self.assertNotIn(ACCT_A, scrubbed_line)
        once = json.loads(scrubbed_line)
        self.assertEqual(once["ev"], "receipt")
        self.assertRegex(once["provimux_account"], r"^sha12:[0-9a-f]{12}$")
        self.assertEqual(json.loads(WA.public_line(scrubbed_line)), once)


class _FakeUpstreamResponse:
    def __init__(self, status, headers, chunks):
        self.status = status
        msg = Message()
        for k, v in headers:
            msg[k] = v
        self.headers = msg
        self._chunks = list(chunks)

    def read1(self, _n=-1):
        return self._chunks.pop(0) if self._chunks else b""

    def close(self):
        pass


class TestAgentGatewayAndCodexAbProtocol3(unittest.TestCase):
    def _relay_post(self, headers, chunks, path="/v1/messages"):
        real_open = AG.ports.open_url
        fake = _FakeUpstreamResponse(200, headers, chunks)

        def fake_open(req, timeout=None):
            if req.full_url.startswith("http://127.0.0.1:18562"):
                return fake
            return real_open(req, timeout=timeout)

        with mock.patch.object(AG, "GATEWAY", ("127.0.0.1", 18562)), \
             mock.patch.object(AG.ports, "open_url", side_effect=fake_open), \
             AG.Relay() as relay:
            req = urllib.request.Request(
                f"http://127.0.0.1:{relay.port}{path}",
                data=b'{"model":"claude-sonnet-5-5","stream":true}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with real_open(req, timeout=10) as resp:
                resp.read()
            self.assertEqual(len(relay.records), 1)
            return relay.records[0]

    def test_agent_gateway_relay_sse_receipt_and_mixed_case_helper(self):
        sse_body = (
            'event: message_start\ndata: {"type":"message_start","message":{"model":"claude-sonnet-5-5",'
            '"usage":{"input_tokens":10,"cache_read_input_tokens":0,"cache_creation_input_tokens":90,'
            '"output_tokens":1}}}\n\n'
            f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_A, 'req-ag-sse'))}\n\n"
            'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        ).encode()
        acct, err = U.response_receipt_account(
            sse_body.decode(),
            {"Content-Type": "text/event-stream", "X-Provimux-Request-Id": "req-ag-sse"},
        )
        self.assertEqual((acct, err), (ACCT_A, None))

        rec = self._relay_post(
            [("Content-Type", "text/event-stream"), ("X-Provimux-Request-Id", "req-ag-sse")],
            [sse_body[:64], sse_body[64:]],
        )
        self.assertEqual(rec["account"], ACCT_A)
        self.assertNotIn("account_error", rec)
        self.assertEqual(rec["answer_model"], "claude-sonnet-5-5")
        self.assertEqual(rec["usage"], {"input": 100, "cache_read": 0, "cache_write": 90, "output": 1})

        # Public export replaces receipt-derived marker with neutral label and refuses leftovers.
        rows = [
            {"kind": "start", "accounts": [{"provider": "claude", "kind": "oauth", "account": ACCT_A}],
             "intended": [ACCT_A]},
            {"kind": "request", "role": "prime", "account": rec["account"], "requests": [rec]},
        ]
        labels = AG.account_labels(rows)
        self.assertEqual(labels, {ACCT_A: "claude-login-1"})
        pub = [AG.public_row(r, labels) for r in rows]
        self.assertNotIn(ACCT_A, json.dumps(pub))
        self.assertEqual(pub[1]["account"], "claude-login-1")
        self.assertEqual(pub[1]["requests"][0]["account"], "claude-login-1")

    def test_agent_gateway_relay_json_receipt_mismatch_and_legacy_v2_precedence(self):
        payload = json.dumps({
            "id": "msg_1",
            "model": "claude-sonnet-5-5",
            "usage": {"input_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                      "output_tokens": 2},
            "provimux_answered_attempt": _receipt_dto(ACCT_B, "req-ag-json"),
        }).encode()
        rec_json = self._relay_post(
            [("Content-Type", "application/json"), ("X-Provimux-Request-Id", "req-ag-json")],
            [payload],
        )
        self.assertEqual(rec_json["account"], ACCT_B)
        self.assertNotIn("account_error", rec_json)

        rec_bad = self._relay_post(
            [("Content-Type", "application/json"), ("X-Provimux-Request-Id", "req-expected")],
            [payload],
        )
        self.assertIsNone(rec_bad["account"])
        self.assertEqual(rec_bad["account_error"], "request_id_mismatch")

        rec_v2 = self._relay_post(
            [("Content-Type", "application/json"), ("X-Provimux-Account", ACCT_V2),
             ("X-Provimux-Request-Id", "req-ag-json")],
            [payload],
        )
        self.assertEqual(rec_v2["account"], ACCT_V2)

    def test_agent_gateway_relay_captures_terminal_and_mid_receipt_over_4mb(self):
        head_ev = (
            'event: message_start\ndata: {"type":"message_start","message":{"model":"claude-sonnet-5-5",'
            '"usage":{"input_tokens":120,"cache_read_input_tokens":80,"cache_creation_input_tokens":0,'
            '"output_tokens":1}}}\n\n'
        ).encode()
        pad_chunk = (b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"'
                     + b"x" * 65000 + b'"}}\n\n')
        tail_ev = (
            'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":42}}\n\n'
            f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_A, 'req-big-1'))}\n\n"
            'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        ).encode()
        # > 4.5 MB stream so the old 4 MB head-only buffer would drop both message_delta and the receipt
        chunks = [head_ev] + [pad_chunk] * 72 + [tail_ev]
        rec = self._relay_post(
            [("Content-Type", "text/event-stream"), ("X-Provimux-Request-Id", "req-big-1")],
            chunks,
        )
        self.assertEqual(rec["account"], ACCT_A)
        self.assertNotIn("account_error", rec)
        self.assertEqual(rec["answer_model"], "claude-sonnet-5-5")
        self.assertEqual(rec["usage"], {"input": 200, "cache_read": 80, "cache_write": 0, "output": 42})

        # Mid-stream receipt evicted from tail (between head and tail) is still retained by _BoundedStreamBuffer
        buf = AG._BoundedStreamBuffer(head_bytes=256, tail_bytes=256)
        buf.append(b"event: message_start\ndata: {}\n\n" + b"a" * 400 + b"\n\n")
        buf.append(f"event: provimux.answered_attempt\ndata: {json.dumps(_receipt_dto(ACCT_B, 'req-mid'))}\n\n".encode())
        buf.append(b"b" * 600 + b"\n\nevent: message_stop\ndata: {}\n\n")
        self.assertEqual(
            U.response_receipt_account(buf.decode(), {"Content-Type": "text/event-stream", "X-Provimux-Request-Id": "req-mid"}),
            (ACCT_B, None),
        )

    def test_pi_version_is_sandboxed_and_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = {}

            def fake_run(argv, env=None, **_kw):
                seen["argv"] = argv
                seen["env"] = env
                return SimpleNamespace(returncode=0, stdout="1.8.0\n", stderr="")

            with mock.patch.object(P.ports, "sandboxed", side_effect=lambda argv, prof, who: ["SB", who, *argv]):
                ver = P.pi_version(tmp, run=fake_run)
            self.assertEqual(ver, "1.8.0")
            self.assertEqual(seen["argv"], ["SB", "pi --version", "pi", "--version"])
            self.assertEqual(seen["env"]["HOME"], os.path.join(tmp, "home"))
            self.assertEqual(seen["env"]["PI_OFFLINE"], "1")
            self.assertEqual(seen["env"]["PI_CODING_AGENT_DIR"], os.path.join(tmp, "agent-version"))
            # Verify agent_gateway.py and codex_cache_ab.py no longer invoke bare ["pi", "--version"]
            for rel in ("agent_gateway.py", "codex_cache_ab.py"):
                with open(os.path.join(ROOT, "harness", rel)) as f:
                    src = f.read()
                self.assertNotIn('["pi", "--version"]', src, rel)
                self.assertIn("pi_version(", src, rel)

    def test_codex_cache_ab_recorder_bridge_fallback_dedup_and_legacy(self):
        script = r"""
import { pathToFileURL } from "node:url";
const [recTs, agentDir, acctA, acctB, acctV2] = process.argv.slice(1);
const { default: register } = await import(pathToFileURL(recTs).href);

function makePi() {
  const hooks = new Map();
  const bus = new Map();
  return {
    agentDir,
    on(name, fn) { hooks.set(name, [...(hooks.get(name) || []), fn]); },
    emitHook(name, ev, ctx) { for (const fn of hooks.get(name) || []) fn(ev, ctx); },
    events: {
      on(ch, fn) {
        const set = bus.get(ch) || new Set();
        set.add(fn); bus.set(ch, set);
        return () => set.delete(fn);
      },
      emit(ch, msg) { for (const fn of [...(bus.get(ch) || [])]) fn(msg); },
    },
  };
}

const sym = Symbol("confirmed_ab");
globalThis[Symbol.for("pi-provimux.runtime.v5")] = { confirmedAttemptKey: sym };

// 1. Bridge discover + dedup against message_end confirmedAttemptKey
const pi1 = makePi();
const l1 = new Set();
pi1.events.on("provimux:bridge:v5", (m) => {
  if (m.kind === "discover" && m.version === 5) {
    m.reply({ version: 5, agentDir, onConfirmedTurnOutcome(fn) { l1.add(fn); return () => l1.delete(fn); } });
  }
});
register(pi1);
const r1 = { account: acctA, request_id: "r1", attempt_id: "a1" };
for (const fn of l1) {
  fn({ kind: "unattributed_ordinary", reason: "no_receipt" });
  fn({ kind: "attributed", receipt: r1 });
}
pi1.emitHook("message_end", { message: { role: "assistant", [sym]: { receipt: r1 } } });
pi1.emitHook("session_shutdown");

// 2. Late ready announcement
const pi2 = makePi();
register(pi2);
const l2 = new Set();
pi2.events.emit("provimux:bridge:v5", {
  kind: "ready",
  version: 5,
  agentDir,
  bridge: { version: 5, agentDir, onConfirmedTurnOutcome(fn) { l2.add(fn); return () => l2.delete(fn); } },
});
for (const fn of l2) fn({ kind: "attributed", receipt: { account: acctB, request_id: "r2", attempt_id: "a2" } });
pi2.emitHook("session_shutdown");

// 3. No bridge host: message_end fallback + legacy v2 response header + top-level WS created marker
const pi3 = makePi();
register(pi3);
pi3.emitHook("after_provider_response", { status: 200, headers: { "x-provimux-account": acctV2 } });
pi3.emitHook("provider_stream_event", {
  data: { type: "response.created", provimux_account: acctV2, response: { model: "gpt-6" } },
});
pi3.emitHook("message_end", { message: { role: "assistant", [sym]: { receipt: { account: acctA, request_id: "r3", attempt_id: "a3" } } } });
pi3.emitHook("session_shutdown");
"""
        rec_ts = os.path.join(ROOT, "harness", "codex_cache_ab_recorder.ts")
        with tempfile.TemporaryDirectory() as tmp:
            rec_path = os.path.join(tmp, "ab-rec.jsonl")
            agent_dir = os.path.join(tmp, "agent")
            os.makedirs(agent_dir)
            env = dict(os.environ, GT_RECORD=rec_path, PI_CODING_AGENT_DIR=agent_dir)
            p = subprocess.run(
                ["node", "--input-type=module", "-e", script, rec_ts, agent_dir, ACCT_A, ACCT_B, ACCT_V2],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(rec_path) as f:
                rows = [json.loads(line) for line in f if line.strip()]
        receipts = [r for r in rows if r.get("ev") == "receipt"]
        self.assertEqual([r["provimux_account"] for r in receipts], [ACCT_A, ACCT_B, ACCT_A])
        self.assertEqual(set(receipts[0].keys()), {"t", "ev", "provimux_account"})
        self.assertEqual([r["account"] for r in rows if r.get("ev") == "response"], [ACCT_V2])
        self.assertEqual([r["provimux_account"] for r in rows if r.get("ev") == "created"], [ACCT_V2])

    def test_codex_cache_ab_run_pi_and_publish_scrubbing(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "pmx"))
            os.makedirs(os.path.join(tmp, "records"))
            os.makedirs(os.path.join(tmp, "work"))
            os.makedirs(os.path.join(tmp, "home"))
            os.makedirs(os.path.join(tmp, "tmp"))
            with open(os.path.join(tmp, "pmx", "client.key"), "w") as f:
                f.write("gt-" + "a1b2c3d4" * 4)
            arms = AB.Arms.__new__(AB.Arms)
            arms.a = SimpleNamespace(port=18563, extension="/opt/fake-ext")
            arms.s = tmp
            arms.n = 0
            arms.login_hash = "sha12:000000000000"

            def _invoke_with(rec_rows):
                def fake_run(argv, env=None, **_kw):
                    with open(env["GT_RECORD"], "w") as f:
                        for row in rec_rows:
                            f.write(json.dumps(row) + "\n")
                    return SimpleNamespace(returncode=0, stdout="OK", stderr="")

                with mock.patch.object(AB, "check_saved_arms"), \
                     mock.patch.object(AB, "THE_DAY", None), \
                     mock.patch.object(AB.ports, "sandboxed", side_effect=lambda argv, *_: argv), \
                     mock.patch.object(AB.subprocess, "run", side_effect=fake_run):
                    return arms.run_pi("d", "prime", "gt-ab-1", "hi")

            out_v3 = _invoke_with([
                {"t": "2026-12-08T16:30:00Z", "ev": "request", "model": AB.MODEL, "effort": "medium"},
                {"t": "2026-12-08T16:30:00Z", "ev": "response", "status": 200, "account": None,
                 "auth_kind": "oauth", "limit_headers": {}},
                {"t": "2026-12-08T16:30:01Z", "ev": "answer", "type": "response.completed", "model": AB.MODEL,
                 "usage": {"input_tokens": 100, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}},
                 "provimux_account": None},
                {"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_A},
            ])
            self.assertTrue(out_v3["ok"])
            self.assertEqual(out_v3["account"], f"provimux:{ACCT_A}")

            # Legacy v2 header takes precedence if both appear.
            out_v2 = _invoke_with([
                {"t": "2026-12-08T16:30:00Z", "ev": "request", "model": AB.MODEL, "effort": "medium"},
                {"t": "2026-12-08T16:30:00Z", "ev": "response", "status": 200, "account": ACCT_V2,
                 "auth_kind": "oauth", "limit_headers": {}},
                {"t": "2026-12-08T16:30:01Z", "ev": "answer", "type": "response.completed", "model": AB.MODEL,
                 "usage": {"input_tokens": 100, "output_tokens": 2, "input_tokens_details": {"cached_tokens": 0}},
                 "provimux_account": None},
                {"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_A},
            ])
            self.assertEqual(out_v2["account"], f"provimux:{ACCT_V2}")

            # publish() labels both account and provimux_account and refuses any unlabelled marker.
            raw_path = os.path.join(tmp, "raw.jsonl")
            out_dir = os.path.join(tmp, "pub")
            with open(raw_path, "w") as f:
                f.write(json.dumps({"kind": "request", "arm": "d", "account": out_v3["account"]}) + "\n")
                f.write(json.dumps({"ev": "receipt", "provimux_account": ACCT_A}) + "\n")
                f.write(json.dumps({"ev": "receipt", "provimux_account": None}) + "\n")
            with contextlib.redirect_stdout(io.StringIO()):
                AB.publish(argparse.Namespace(raw=raw_path, out=out_dir))
            with open(os.path.join(out_dir, "raw.jsonl")) as f:
                pub_text = f.read()
            self.assertNotIn(ACCT_A, pub_text)
            pub_rows = [json.loads(line) for line in pub_text.splitlines()]
            self.assertEqual(pub_rows[0]["account"], "scratch-provimux-account-1")
            self.assertEqual(pub_rows[1]["provimux_account"], "scratch-provimux-account-1")
            self.assertIsNone(pub_rows[2]["provimux_account"])

            leak_path = os.path.join(tmp, "leak.jsonl")
            leak_dir = os.path.join(tmp, "leak-pub")
            with open(leak_path, "w") as f:
                f.write(json.dumps({"kind": "request", "note": f"raw {ACCT_B}"}) + "\n")
            with self.assertRaisesRegex(SystemExit, "still holds"):
                AB.publish(argparse.Namespace(raw=leak_path, out=leak_dir))
            self.assertFalse(os.path.exists(os.path.join(leak_dir, "leak.jsonl")))


if __name__ == "__main__":
    unittest.main()
