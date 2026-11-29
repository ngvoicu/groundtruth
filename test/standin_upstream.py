"""A stand-in provider on 127.0.0.1 for a scratch Provimux (docs/cache-parity.md, P4 and P5): it answers the three
upstream formats the parity pairs meet, with a prompt cache of its own, and never reaches anything but loopback.

- OpenAI Responses (`POST .../responses`, the Codex plan's and an OpenAI key's format): an SSE stream ending in
  `response.completed` with `usage.input_tokens_details.cached_tokens`, `service_tier` and a response id.
- Anthropic Messages (`POST .../v1/messages`): an SSE stream (`message_start` ... `message_stop`) with
  `cache_read_input_tokens`, `cache_creation_input_tokens` and the 5-minute / 1-hour split.
- Devin (`POST .../GetChatMessage`, Connect-proto): one data frame with the text and the usage message (field 7:
  prompt, output, cache write, cache read), then the end-of-stream frame.

The cache: an entry per prefix (the request with its last user turn taken away, as the provider would see the priming),
kept for `ttl` seconds of the clock it is given. A prompt's size is its length in characters / 4.
"""
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field(num, wire, payload):
    tag = _varint((num << 3) | wire)
    if wire == 0:
        return tag + _varint(payload)
    data = payload if isinstance(payload, bytes) else payload.encode()
    return tag + _varint(len(data)) + data


def connect_frame(flag, payload):
    return bytes([flag]) + len(payload).to_bytes(4, "big") + payload


class StandInUpstream:
    def __init__(self, clock=None, ttl=1900):
        self.clock = clock or time
        self.ttl = ttl
        self.cache = {}
        self.seen = []
        self.n = 0
        self.used_percent = 31.5
        self.usage_reads = []
        owner = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.split("?")[0].endswith("/wham/usage"):
                    # the Codex plan's usage, as the endpoint Codex CLI's status reads (a fresh meter reading)
                    owner.usage_reads.append({k.lower(): v for k, v in self.headers.items()})
                    w = {"used_percent": owner.used_percent, "limit_window_seconds": 604800,
                         "reset_after_seconds": 3 * 86400, "reset_at": int(owner.clock.time()) + 3 * 86400}
                    data = json.dumps({"plan_type": "pro", "rate_limit": {"allowed": True, "limit_reached": False,
                                                                          "primary_window": w}}).encode()
                else:
                    data = json.dumps({"object": "list", "data": []}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}})
                if self.path.endswith("GetChatMessage") or "application/connect" in (self.headers.get("Content-Type") or ""):
                    return owner.devin(self, raw)
                body = json.loads(raw or b"{}")
                if self.path.split("?")[0].endswith("/messages"):
                    return owner.messages(self, body)
                return owner.responses(self, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # the cache -------------------------------------------------------------------------------------------------------
    def _lookup(self, items, rest):
        """(input tokens, cached tokens, written tokens): `items` the whole prompt as a list of parts, `rest` the parts
        before the last user turn. The longest earlier prompt that `rest` (or the whole) begins with is read, when it
        was written within ttl; the whole prompt is written."""
        now = self.clock.time()
        tokens = max(1, len(json.dumps(items)) // 4)
        read = 0
        for k in range(len(items), 0, -1):
            hit = self.cache.get(hashlib.sha256(json.dumps(items[:k], sort_keys=True).encode()).hexdigest())
            if hit and now - hit[1] < self.ttl:
                read = min(hit[0], tokens)
                break
        self.cache[hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()] = (tokens, now)
        return tokens, read, tokens - read

    def _id(self, prefix):
        self.n += 1
        return f"{prefix}{hashlib.sha256(f'{self.port}-{self.n}'.encode()).hexdigest()[:24]}"

    @staticmethod
    def _sse(h, events):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("x-codex-primary-used-percent", "31.5")
        h.send_header("x-request-id", "req-standin-" + str(len(events)))
        h.send_header("Connection", "close")
        h.end_headers()
        for name, data in events:
            h.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
        h.wfile.flush()
        h.close_connection = True

    # OpenAI Responses ------------------------------------------------------------------------------------------------
    def responses(self, h, b):
        inp = b.get("input") or []
        last_user = max((i for i, x in enumerate(inp) if isinstance(x, dict) and x.get("role") == "user"), default=len(inp))
        head = [b.get("instructions"), b.get("tools")]
        tokens, read, _ = self._lookup(head + inp, head + inp[:last_user])
        rid = self._id("resp_")
        resp = {"id": rid, "object": "response", "status": "completed", "model": b.get("model"),
                "service_tier": "default",
                "output": [{"type": "message", "role": "assistant", "id": self._id("msg_"),
                            "content": [{"type": "output_text", "text": "OK", "annotations": []}]}],
                "usage": {"input_tokens": tokens, "input_tokens_details": {"cached_tokens": read},
                          "output_tokens": 1, "output_tokens_details": {"reasoning_tokens": 0},
                          "total_tokens": tokens + 1}}
        created = dict(resp, status="in_progress", output=[], usage=None)
        self._sse(h, [("response.created", {"type": "response.created", "response": created}),
                      ("response.output_text.delta", {"type": "response.output_text.delta", "delta": "OK",
                                                      "output_index": 0, "content_index": 0}),
                      ("response.completed", {"type": "response.completed", "response": resp})])

    # Anthropic Messages ----------------------------------------------------------------------------------------------
    def messages(self, h, b):
        msgs = b.get("messages") or []
        last_user = max((i for i, x in enumerate(msgs) if x.get("role") == "user"), default=len(msgs))
        strip = lambda o: json.loads(json.dumps(o).replace('"cache_control"', '"_cc"'))  # noqa: E731
        head = [strip(b.get("system")), strip(b.get("tools"))]
        tokens, read, write = self._lookup(head + strip(msgs), head + strip(msgs[:last_user]))
        one_hour = '"ttl": "1h"' in json.dumps(b) or '"ttl":"1h"' in json.dumps(b)
        usage = {"input_tokens": 3, "cache_read_input_tokens": read, "cache_creation_input_tokens": write - 3 if write > 3 else 0,
                 "cache_creation": {"ephemeral_5m_input_tokens": 0 if one_hour else max(write - 3, 0),
                                    "ephemeral_1h_input_tokens": max(write - 3, 0) if one_hour else 0},
                 "output_tokens": 1, "service_tier": "standard"}
        mid = self._id("msg_")
        self._sse(h, [("message_start", {"type": "message_start", "message": {
            "id": mid, "type": "message", "role": "assistant", "model": b.get("model"), "content": [],
            "stop_reason": None, "usage": usage}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "OK"}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                               "usage": {"output_tokens": 1}}),
            ("message_stop", {"type": "message_stop"})])

    # Devin (Connect-proto) -------------------------------------------------------------------------------------------
    def devin(self, h, raw):
        body = raw[5:] if len(raw) > 5 else raw
        tokens = max(1, len(body) // 4)
        key = hashlib.sha256(body[: max(0, len(body) - 64)]).hexdigest()
        now = self.clock.time()
        hit = self.cache.get(key)
        read = min(hit[0], tokens) if hit and now - hit[1] < self.ttl else 0
        self.cache[hashlib.sha256(body).hexdigest()] = (tokens, now)
        usage = (_field(2, 0, tokens - read) + _field(3, 0, 1) + _field(4, 0, tokens - read) + _field(5, 0, read)
                 + _field(9, 2, "swe-2-1"))
        frame = _field(1, 2, self._id("out-")) + _field(3, 2, "OK") + _field(7, 2, usage) + _field(5, 0, 1)
        data = connect_frame(0, frame) + connect_frame(2, b"{}")
        h.send_response(200)
        h.send_header("Content-Type", "application/connect+proto")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
