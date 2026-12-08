"""Unit tests for gateway protocol-3 `provimux.answered_attempt` account attribution.

Covers `parity_upstream.py` (HTTP SSE LF/CRLF, multi-line data, non-stream JSON, WebSocket envelope,
`request_id` verification, legacy v2 header precedence), `parity_recorder.ts` (`provimux:bridge:v3`
discover/ready and `message_end` `confirmedAttemptKey` fallback + dedup), `parity.py` (`PiDriver._run`),
`parity_session.py` (`phases` and `SessionDriver._result`), and `workday_arms.public_line` scrubbing.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))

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

    def test_http_sse_final_valid_receipt_wins_and_stray_mismatch_ignored(self):
        first = _receipt_dto(ACCT_A, "req-multi")
        second = _receipt_dto(ACCT_B, "req-multi", attempt_id="att-2")
        stray = _receipt_dto(ACCT_V2, "req-other", attempt_id="att-3")
        body = (
            f"event: provimux.answered_attempt\ndata: {json.dumps(first)}\n\n"
            f"event: provimux.answered_attempt\ndata: {json.dumps(second)}\n\n"
            f"event: provimux.answered_attempt\ndata: {json.dumps(stray)}\n\n"
        )
        log = _http_log(
            resp_headers="Content-Type: text/event-stream\nX-Provimux-Request-Id: req-multi",
            resp_body=body,
        )
        self.assertEqual(U.parse_log(log)["response"]["account"], ACCT_B)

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

        frames_retry = [
            {"type": "response.created", "provimux_request_id": "ws-1", "response": {"id": "resp_1"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_A, "ws-1", api="responses", entry="meta-subscription/muse-wonder-1.0")},
            {"type": "response.created", "provimux_request_id": "ws-2", "response": {"id": "resp_2"}},
            {"type": "provimux.answered_attempt", "data": _receipt_dto(ACCT_B, "ws-2", api="responses", entry="meta-subscription/muse-wonder-1.0")},
        ]
        self.assertEqual(self._window_one(_ws_log(frames_retry), "ws-retry.log")["account"], U.h12(ACCT_B))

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
  version: 3,
  onConfirmedTurnOutcome(fn) { listeners1.add(fn); return () => listeners1.delete(fn); },
};
pi1.events.on("provimux:bridge:v3", (m) => {
  if (m.kind === "discover" && m.version === 3) m.reply(bridge1);
});
register(pi1);
const sym = Symbol("confirmed");
globalThis[Symbol.for("pi-provimux.runtime.v3")] = { confirmedAttemptKey: sym };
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
pi2.events.emit("provimux:bridge:v3", {
  kind: "ready",
  version: 3,
  agentDir,
  bridge: { version: 3, onConfirmedTurnOutcome(fn) { listeners2.add(fn); return () => listeners2.delete(fn); } },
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

    def test_workday_public_line_scrubs_receipt_event(self):
        raw = json.dumps({"t": "2026-12-08T16:30:01Z", "ev": "receipt", "provimux_account": ACCT_A})
        scrubbed_line = WA.public_line(raw)
        self.assertNotIn(ACCT_A, scrubbed_line)
        once = json.loads(scrubbed_line)
        self.assertEqual(once["ev"], "receipt")
        self.assertRegex(once["provimux_account"], r"^sha12:[0-9a-f]{12}$")
        self.assertEqual(json.loads(WA.public_line(scrubbed_line)), once)


if __name__ == "__main__":
    unittest.main()
