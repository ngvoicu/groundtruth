#!/usr/bin/env python3
"""The upstream record of a cache-parity window (docs/cache-parity.md, 3.6): one row per model request that passed the
scratch gateway, read from the gateway's own request log before the gateway goes down, and its public projection.

Provimux writes one log file per client request (`request_logger_format.go`): the client's request (`=== REQUEST INFO
===`, `=== HEADERS ===`, `=== REQUEST BODY ===`), then every upstream attempt's request (`=== API REQUEST n ===`: URL,
the final headers, the body as sent), then the errors (`=== API ERROR RESPONSE ===`), then every attempt's answer
(`=== API RESPONSE n ===`: status, headers, body), then the answer to the client (`=== RESPONSE ===`). All the
requests come before all the answers. Header values of credentials are masked by Provimux itself (`gt-f...0000`).

    rows = window_rows(log_folder, samples)     # private: hashes and flags only, but per request
    public = [project(r) for r in rows]          # what may be published
    summary(rows)                                # per arm: requests, affinity and cache key equal, prefix kept, ...

A row says, for its request (the fields of 3.6): the affinity header and the cache key (present, equal to the client's
session, the same as at the priming), the lifetime asked and the cache marks (count and places), whether
`previous_response_id` was sent, fingerprints of the tools and the system part and whether the part before the new
turn is byte for byte the priming's, the field names the gateway added, removed or replaced, `service_tier` asked and
answered, a hash of the response id, the usage, and the account's label.

**Never in a row**: a session id, a cache key, a response id, an account id, a header's value, a prompt, a line of any
configuration. Values are compared and hashed here, in the run, and dropped. `project` keeps an allow-list of fields
and checks every string it keeps against the shapes it allows.

The three formats: OpenAI Responses (`/responses`: the Codex plan and an OpenAI key), Anthropic Messages
(`/v1/messages`: a Claude login and an Anthropic key), Devin (`GetChatMessage`: Provimux logs a rebuilt JSON of the
call, not the bytes; its row has the session mapping, the usage and the account, as 3.6 says). A log whose upstream is a
WebSocket timeline is one connection with many requests (the long session's `websocket-cached`): Provimux logs each
upstream request of it as an `api.websocket.request` event with its URL, final headers and body, and each frame of the
answer after it, so the connection is split into its requests (`split_websocket`), each paired with the client's
request it answers. A WebSocket client's connection that Provimux sends upstream over HTTP (`Upstream Transport:
http`, as the long session's turns were in the first real window, 2026-11-29) has its turns in the downstream
timeline and one numbered `API REQUEST n` / `API RESPONSE n` pair per upstream attempt, each with its timestamp: it
is split by those timestamps (`split_websocket_http`). On either, the answering account is the marker Provimux puts on
the turn's `response.created` frame, at the frame's top level. A connection that cannot be split is recorded as one
`websocket_unsplit` row, never guessed into rows.

A request the gateway retried is one row: the final attempt's request and status, and the number of attempts
(`upstream.status`, `upstream.attempts`). Earlier attempts' statuses are not itemised.
"""
import hashlib
import json
import os
import re

SECTION = re.compile(r"^=== (REQUEST INFO|HEADERS|REQUEST BODY|API REQUEST(?: \d+)?|API RESPONSE(?: \d+)?|"
                     r"API ERROR RESPONSE(?: \d+)?|RESPONSE|WEBSOCKET TIMELINE|API WEBSOCKET TIMELINE) ===\r?$", re.M)
CHECK_TEXT = "Reply with OK only. Do not use any tools."
AFFINITY = {"responses": "session-id", "messages": "x-claude-code-session-id", "openrouter": "x-session-id",
            "devin": "cascade_id"}
# Headers whose change between the client's request and the upstream one says nothing about the cache (transport,
# credentials, lengths): left out of `changed_by_gateway`.
QUIET_HEADERS = {"authorization", "x-api-key", "content-length", "host", "connection", "accept-encoding", "accept",
                 "content-type", "x-stainless-retry-count", "x-stainless-timeout", "sentry-trace"}
ROLES = ("prime", "check", "control", "control-prime", "baseline", "keep-warm")


def h12(s):
    return "sha12:" + hashlib.sha256(str(s).encode()).hexdigest()[:12]


# --- reading one log ------------------------------------------------------------------------------------------------

def _headers(text):
    out = {}
    for line in text.splitlines():
        if ":" in line and not line.startswith(" "):
            k, _, v = line.partition(":")
            out.setdefault(k.strip().lower(), v.strip())
    return out


def _json(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    # a body followed by Provimux's own appended sections (Devin's summary): the first JSON value
    try:
        return json.JSONDecoder().raw_decode(text)[0]
    except ValueError:
        return None


def _events(text):
    """The JSON events of an SSE body (`data: {...}` lines), or of Devin's interaction stream (one JSON per line)."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


RECEIPT_ACCOUNT_RE = re.compile(r"^[as]\.[a-z2-7]{20}$")


def _receipt_account(obj, expected_request_id=None):
    """Account marker from a protocol-3 `provimux.answered_attempt` DTO, strictly matching pi-provimux 105.1.2:
    requires integer `gateway_protocol == 3` (not bool), non-empty `expected_request_id` (`X-Provimux-Request-Id`
    or WS `response.created.provimux_request_id`), non-empty `request_id` matching `expected_request_id`, and
    `account` matching `^[as]\\.[a-z2-7]{20}$`. Returns `(account, error)`."""
    if not isinstance(obj, dict):
        return None, None
    proto = obj.get("gateway_protocol")
    if type(proto) is not int or proto != 3:
        return None, "invalid_gateway_protocol"
    expected = (expected_request_id.strip()
                if isinstance(expected_request_id, str) and expected_request_id.strip() else None)
    if expected is None:
        return None, "missing_expected_request_id"
    rec_rid = obj.get("request_id")
    if not isinstance(rec_rid, str) or not rec_rid.strip():
        return None, "missing_request_id"
    if rec_rid.strip() != expected:
        return None, "request_id_mismatch"
    acct = obj.get("account")
    if not isinstance(acct, str) or not RECEIPT_ACCOUNT_RE.fullmatch(acct.strip()):
        return None, "invalid_account_marker"
    return acct.strip(), None


def response_receipt_account(body, resp_headers):
    """Extract protocol-3 `account` from a gateway response body (HTTP SSE `event: provimux.answered_attempt`
    with LF/CRLF and multi-line `data:`, or non-stream JSON `provimux_answered_attempt`), verifying `request_id`
    against `x-provimux-request-id`. Rejects streams carrying two valid receipts for different accounts with
    `(None, "conflicting_receipts")`."""
    if not body:
        return None, None
    hdrs = {k.lower(): v for k, v in (resp_headers or {}).items()}
    expected = hdrs.get("x-provimux-request-id")
    ct = (hdrs.get("content-type") or "").lower()
    stripped = body.lstrip()
    if stripped.startswith("{") and "text/event-stream" not in ct:
        if "provimux_answered_attempt" not in body:
            return None, None
        obj = _json(stripped)
        if isinstance(obj, dict) and isinstance(obj.get("provimux_answered_attempt"), dict):
            return _receipt_account(obj["provimux_answered_attempt"], expected)
        return None, None
    if "provimux.answered_attempt" in body:
        valid = set()
        err = None
        for frame in re.split(r"\r\n\r\n|\n\n|\r\n\n|\n\r\n", body):
            if "provimux.answered_attempt" not in frame:
                continue
            ev = ""
            data_lines = []
            for line in frame.splitlines():
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[6:] if line.startswith("data: ") else line[5:])
            if not data_lines or (ev and ev != "provimux.answered_attempt"):
                continue
            try:
                parsed = json.loads("\n".join(data_lines).strip())
            except ValueError:
                continue
            if ev == "provimux.answered_attempt":
                cand_obj = parsed
            elif isinstance(parsed, dict) and parsed.get("type") == "provimux.answered_attempt":
                cand_obj = parsed.get("data")
            else:
                continue
            cand, reason = _receipt_account(cand_obj, expected)
            if cand is not None:
                valid.add(cand)
            elif reason and err is None:
                err = reason
        if len(valid) > 1:
            return None, "conflicting_receipts"
        if len(valid) == 1:
            return next(iter(valid)), None
        if err is not None:
            return None, err
    if "provimux_answered_attempt" in body and stripped.startswith("{"):
        obj = _json(stripped)
        if isinstance(obj, dict) and isinstance(obj.get("provimux_answered_attempt"), dict):
            return _receipt_account(obj["provimux_answered_attempt"], expected)
    return None, None


def parse_log(text):
    """One Provimux request log as {timestamp, client: {url, headers, body}, upstream: [{url, auth, headers, body,
    status, response_headers, response_body}], response: {status, headers, account}, websocket: bool}. `upstream` has
    one entry per attempt (an `API REQUEST` section); only the last, the final attempt, carries a status and an answer:
    the `API RESPONSE` section of its number (else the last one, else the last error's status, else the status of the
    answer to the client). Values stay in memory."""
    parts = []
    marks = list(SECTION.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        parts.append((m.group(1), text[m.end():end].strip("\r\n")))
    info = {}
    out = {"client": {}, "upstream": [], "response": {}, "websocket": False, "timestamp": None}
    answers, errors = [], []
    for name, body in parts:
        if name == "REQUEST INFO":
            info = _headers(body)
            out["timestamp"] = info.get("timestamp")
            out["client"]["url"] = info.get("url")
            out["client"]["upstream_transport"] = info.get("upstream transport")
        elif name == "HEADERS":
            out["client"]["headers"] = _headers(body)
        elif name == "REQUEST BODY":
            out["client"]["body"] = _json(body)
        elif name == "WEBSOCKET TIMELINE":
            out["websocket"] = True
            out["ws_down"] = body
        elif name == "API WEBSOCKET TIMELINE":
            out["websocket"] = True
            out["ws_up"] = body
        elif name.startswith("API REQUEST"):
            head, _, rest = body.partition("\nHeaders:\n")
            hdrs, _, b = rest.partition("\nBody:\n")
            h = _headers(head)
            out["upstream"].append({"url": h.get("upstream url"), "auth": h.get("auth"), "headers": _headers(hdrs),
                                    "body": _json(b), "status": None, "response_headers": {}, "response_body": "",
                                    "t": h.get("timestamp")})
        elif name.startswith("API ERROR RESPONSE"):
            m = re.search(r"HTTP Status: (\d+)", body)
            if m:
                errors.append(int(m.group(1)))
        elif name.startswith("API RESPONSE"):
            head, _, b = body.partition("\nBody:\n")
            st = re.search(r"^Status: (\d+)", head, re.M)
            num = name[len("API RESPONSE"):].strip()
            answers.append({"n": int(num) if num.isdigit() else None, "status": int(st.group(1)) if st else None,
                            "headers": _headers(head.split("Headers:\n", 1)[1] if "Headers:\n" in head else ""),
                            "body": b})
        elif name == "RESPONSE":
            st = re.search(r"^Status: (\d+)", body, re.M)
            split = re.split(r"\r?\nBody:\r?\n", body, maxsplit=1)
            head, resp_body = split[0], (split[1] if len(split) == 2 else "")
            hsplit = re.split(r"Headers:\r?\n", head, maxsplit=1)
            resp_h = _headers(hsplit[1] if len(hsplit) == 2 else "")
            acct, acct_err = response_receipt_account(resp_body, resp_h)
            resp_out = {"status": int(st.group(1)) if st else None, "headers": resp_h, "account": acct}
            if acct_err:
                resp_out["account_error"] = acct_err
            out["response"] = resp_out
    # every numbered answer to its own attempt (a WebSocket client's connection over HTTP upstream has one attempt per
    # turn, each with its answer: split_websocket_http); the final attempt's, as below
    out["answers"] = {a["n"]: a for a in answers if a["n"] is not None}
    if out["upstream"]:
        final = out["upstream"][-1]
        n = len(out["upstream"])
        numbered = [a for a in answers if a["n"] is not None]
        ans = next((a for a in numbered if a["n"] == n), None) if numbered else (answers[-1] if answers else None)
        if ans is not None:
            final.update(status=ans["status"], response_headers=ans["headers"], response_body=ans["body"])
        if final["status"] is None:
            final["status"] = errors[-1] if errors else out["response"].get("status")
    return out


def read_logs(folder):
    """Every request log under `folder` (Provimux's `logs`, under WRITABLE_PATH) that holds an upstream request, parsed,
    oldest first. The gateway's own main log and error-only logs without an upstream request are left out."""
    out = []
    for d, _, files in os.walk(folder):
        for f in files:
            if not f.endswith(".log") or f.startswith("main"):
                continue
            try:
                text = open(os.path.join(d, f), errors="replace").read()
            except OSError:
                continue
            if "=== API REQUEST" not in text and "=== API WEBSOCKET TIMELINE" not in text:
                continue
            p = parse_log(text)
            p["file"] = f
            out.append(p)
    out.sort(key=lambda p: (p.get("timestamp") or "", p["file"]))
    return out


# --- what a request asked ------------------------------------------------------------------------------------------

def fmt_of(upstream_url):
    u = (upstream_url or "").split("?")[0]
    if u.endswith("GetChatMessage") or "ApiServerService" in u:
        return "devin"
    if u.endswith("/messages"):
        return "messages"
    if "openrouter" in u:
        return "openrouter"
    return "responses"


def _strip_marks(o):
    if isinstance(o, dict):
        return {k: _strip_marks(v) for k, v in o.items() if k != "cache_control"}
    if isinstance(o, list):
        return [_strip_marks(x) for x in o]
    return o


def _canon(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def turns_of(fmt, body):
    """The conversation of a request body as a list (Responses `input`, Messages `messages`, Devin `prompts`)."""
    b = body or {}
    if fmt == "messages":
        return list(b.get("messages") or [])
    if fmt == "devin":
        return list(b.get("prompts") or [])
    return list(b.get("input") or []) if isinstance(b.get("input"), list) else [b.get("input")]


def _text(x):
    """All the text of one turn."""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        c = x.get("content")
        if isinstance(c, str):
            return c
        if isinstance(c, list):
            return " ".join(_text(p) if isinstance(p, dict) and "content" in p else str(p.get("text") or "")
                            for p in c if isinstance(p, dict))
        return str(x.get("text") or "")
    return ""


def _is_user(fmt, x):
    if not isinstance(x, dict):
        return False
    if fmt == "devin":
        return x.get("source") in (1, "user", "USER") or x.get("role") == "user"
    return x.get("role") == "user"


def last_user_index(fmt, turns):
    return max((i for i, x in enumerate(turns) if _is_user(fmt, x)), default=None)


def system_of(fmt, body):
    b = body or {}
    if fmt == "messages":
        return b.get("system")
    if fmt == "devin":
        return b.get("system_prompt") or b.get("system")
    return b.get("instructions")


def tools_of(body):
    t = (body or {}).get("tools")
    return t if isinstance(t, list) else []


def tool_names(tools):
    out = []
    for t in tools:
        if isinstance(t, dict):
            out.append(t.get("name") or (t.get("function") or {}).get("name") or t.get("type") or "?")
    return out


def lifetime_of(fmt, body):
    """{asked, field, marks, mark_places} of a request as sent upstream."""
    b = body or {}
    places, ttls = [], set()

    def marks_in(node, where):
        if isinstance(node, list):
            for i, x in enumerate(node):
                if isinstance(x, dict):
                    cc = x.get("cache_control")
                    if isinstance(cc, dict):
                        places.append(f"{where}[{i - len(node)}]")
                        if cc.get("ttl"):
                            ttls.add(cc["ttl"])
                    if isinstance(x.get("content"), list):
                        before = len(places)
                        marks_in(x["content"], f"{where}[{i - len(node)}].content")
                        for j in range(before, len(places)):
                            places[j] = f"{where}[{i - len(node)}]"

    if fmt in ("messages", "openrouter"):
        marks_in(b.get("system") if isinstance(b.get("system"), list) else [], "system")
        marks_in(b.get("tools") or [], "tools")
        marks_in(b.get("messages") or [], "messages")
    out = {"asked": None, "field": None, "marks": len(places), "mark_places": sorted(set(places))}
    if ttls:
        out.update(asked=sorted(ttls)[0] if len(ttls) == 1 else "mixed:" + ",".join(sorted(ttls)),
                   field="cache_control.ttl")
    elif isinstance(b.get("prompt_cache_options"), dict) and b["prompt_cache_options"].get("ttl"):
        out.update(asked=str(b["prompt_cache_options"]["ttl"]), field="prompt_cache_options.ttl")
    elif b.get("prompt_cache_retention"):
        out.update(asked=str(b["prompt_cache_retention"]), field="prompt_cache_retention")
    return out


def usage_of(fmt, up):
    """{input, cache_read, cache_write, cache_write_5m, cache_write_1h} from the upstream answer, or None."""
    ev = _events(up.get("response_body"))
    whole = _json(up.get("response_body"))
    if isinstance(whole, dict):
        ev.append(whole)
    if fmt == "devin":
        summary = (up.get("response_body") or "").split("=== DEVIN UPSTREAM RESPONSE SUMMARY ===", 1)
        s = _json(summary[1]) if len(summary) == 2 else None
        u = (s or {}).get("usage") or {}
        if u:
            read = u.get("cached_tokens") or 0
            return {"input": (u.get("prompt_tokens") or 0) + read, "cache_read": read,
                    "cache_write": u.get("cache_write_tokens") or 0, "cache_write_5m": None, "cache_write_1h": None}
        return None
    if fmt in ("messages",):
        u = {}
        for e in ev:
            if e.get("type") == "message_start":
                u.update((e.get("message") or {}).get("usage") or {})
            elif e.get("type") == "message_delta":
                u.update({k: v for k, v in (e.get("usage") or {}).items() if v is not None})
            elif e.get("type") == "message" and isinstance(e.get("usage"), dict):
                u.update(e["usage"])
        if not u:
            return None
        read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        cc = u.get("cache_creation") or {}
        return {"input": (u.get("input_tokens") or 0) + read + write, "cache_read": read, "cache_write": write,
                "cache_write_5m": cc.get("ephemeral_5m_input_tokens"), "cache_write_1h": cc.get("ephemeral_1h_input_tokens")}
    for e in reversed(ev):
        r = e.get("response") if isinstance(e.get("response"), dict) else e
        u = r.get("usage") if isinstance(r, dict) else None
        if isinstance(u, dict) and ("input_tokens" in u or "prompt_tokens" in u):
            det = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
            # an OpenAI key reports its writes and their lifetime (cache_write_tokens, ttl_30m / ttl_12h); the
            # ChatGPT plan reports none (0, as before; until 2026-11-30 the writes were dropped here)
            wd = det.get("cache_write_tokens_details") if isinstance(det.get("cache_write_tokens_details"), dict) \
                else {}
            out = {"input": u.get("input_tokens") or u.get("prompt_tokens") or 0,
                   "cache_read": det.get("cached_tokens") or 0, "cache_write": det.get("cache_write_tokens") or 0,
                   "cache_write_5m": None, "cache_write_1h": None}
            if wd:
                out.update(cache_write_30m=wd.get("ttl_30m_tokens"), cache_write_12h=wd.get("ttl_12h_tokens"))
            if isinstance(u.get("output_tokens"), int):
                out["output"] = u["output_tokens"]
            return out
    return None


def answer_of(fmt, up):
    """(response id, service tier answered) of the upstream answer: kept only to be hashed or enumerated."""
    rid = tier = None
    body = up.get("response_body")
    whole = _json(body)
    for e in _events(body) + ([whole] if isinstance(whole, dict) else []):
        r = e.get("response") if isinstance(e.get("response"), dict) else \
            e.get("message") if isinstance(e.get("message"), dict) else e
        if not isinstance(r, dict):
            continue
        rid = r.get("id") or rid
        usage = r.get("usage") if isinstance(r.get("usage"), dict) else {}
        tier = r.get("service_tier") or usage.get("service_tier") or tier
    return rid, tier


def affinity_of(fmt, up, client_headers):
    """(the header or field that carries the session, its value) as sent upstream."""
    name = AFFINITY.get(fmt)
    if fmt == "devin":
        return name, (up.get("body") or {}).get("cascade_id")
    return name, (up.get("headers") or {}).get(name)


def cache_key_of(fmt, up):
    if fmt == "devin":
        return "cascade_id", (up.get("body") or {}).get("cascade_id")
    if fmt == "messages":
        return None, None
    return "prompt_cache_key", (up.get("body") or {}).get("prompt_cache_key")


def changed_by_gateway(fmt, client, up):
    """Field names only: what the gateway added, removed or replaced between the client's request and the upstream one.
    Body fields at the top level, tools by name (`tools[image_generation]`), headers whose value changed or that one
    side has (credentials, lengths and transport left out). Devin's upstream is a rebuilt call: not compared."""
    out = {"added": [], "removed": [], "replaced": []}
    if fmt == "devin":
        return out
    cb, ub = client.get("body") or {}, up.get("body") or {}
    if isinstance(cb, dict) and isinstance(ub, dict):
        for k in sorted(set(ub) - set(cb)):
            out["added"].append(k)
        for k in sorted(set(cb) - set(ub)):
            out["removed"].append(k)
        for k in sorted(set(cb) & set(ub)):
            if k in ("tools",):
                continue
            if _canon(cb[k]) != _canon(ub[k]) and k not in ("input", "messages"):
                out["replaced"].append(k)
        cn, un = tool_names(tools_of(cb)), tool_names(tools_of(ub))
        out["added"] += [f"tools[{n}]" for n in un if n not in cn]
        out["removed"] += [f"tools[{n}]" for n in cn if n not in un]
        if fmt == "messages" and _canon(cb.get("messages")) != _canon(ub.get("messages")):
            out["replaced"].append("messages")
        if fmt != "messages" and _canon(cb.get("input")) != _canon(ub.get("input")):
            out["replaced"].append("input")
    ch, uh = client.get("headers") or {}, up.get("headers") or {}
    for k in sorted(set(ch) | set(uh)):
        if k in QUIET_HEADERS:
            continue
        if k in ch and k in uh:
            if ch[k] != uh[k]:
                out["replaced"].append(f"header:{k}")
        elif k in uh:
            out["added"].append(f"header:{k}")
        else:
            out["removed"].append(f"header:{k}")
    return out


def prefix_of(fmt, body, upto):
    """The request before its new turn, with the cache marks taken out: tools, system and the first `upto` turns."""
    return _canon({"tools": _strip_marks(tools_of(body)), "system": _strip_marks(system_of(fmt, body)),
                   "turns": _strip_marks(turns_of(fmt, body)[:upto])})


# --- the rows of a window -------------------------------------------------------------------------------------------

def sample_of(text, samples):
    """The sample a request belongs to: the longest sample id its client request names (ids share prefixes)."""
    found = [s for s in samples if s in text]
    return max(found, key=len) if found else None


def window_rows(folder, samples, account_label=None):
    """The rows of every request log under `folder`. `samples`: {sample id: {"arm": ..., "role_hint": ...}}, the
    window's samples (and its baselines and controls), whose ids the prompts carry. `account_label(value)` gives the
    public label of an account (default: a hash). Returns (rows, unmatched): rows in time order, and how many logs
    named no sample of the window.

    One row per **request**: a request the gateway retried is one row, read from its final attempt, with the number
    of attempts (`upstream.attempts`) and the final status (`upstream.status`). A WebSocket connection's log is split
    into its requests (split_websocket); one that cannot be split is one `websocket_unsplit` row, never guessed into
    rows."""
    label = account_label or (lambda v: h12(v) if v else None)
    logs = read_logs(folder)
    rows, unmatched = [], 0
    by_sample = {}
    for p in logs:
        client = p.get("client") or {}
        named = json.dumps(client.get("body"), ensure_ascii=False) + (p.get("ws_down") or "")
        sid = sample_of(named, samples)
        if not sid:
            unmatched += 1
            continue
        if p.get("websocket") and (not p["upstream"] or p.get("ws_down") is not None):
            # a connection: split into its turns from its timelines (upstream over WebSocket: split_websocket; over
            # HTTP, the numbered attempts by their timestamps: split_websocket_http); one that cannot be split is
            # one `websocket_unsplit` row
            reqs = split_websocket(p) if not p["upstream"] else split_websocket_http(p)
            if reqs is None:
                by_sample.setdefault(sid, []).append(("unsplit", p.get("timestamp") or "", p))
                continue
        else:
            resp = p.get("response") or {}
            reqs = [{"t": p.get("timestamp"), "client": client, "attempts": p["upstream"], "websocket": False,
                     "response_headers": resp.get("headers") or {}, "account": None,
                     "response_account": resp.get("account")}]
        for q in reqs:
            by_sample.setdefault(sid, []).append(("request", q.get("t") or "", q))
    for sid, items in by_sample.items():
        info = samples[sid]
        priming = None      # (affinity value, cache key value, prefix, prompt length in turns)
        for kind, _, q in sorted(items, key=lambda x: x[1]):
            if kind == "unsplit":
                rows.append({"sample": sid, "arm": info.get("arm"), "role": None, "websocket_unsplit": True,
                             "t": q.get("timestamp"), "upstream": {"path": None, "transport": "websocket"}})
                continue
            attempts = q["attempts"]
            if not attempts:
                continue
            client = q["client"]
            final = attempts[-1]                  # the final attempt (earlier ones failed and were retried)
            fmt = fmt_of(final.get("url"))
            fb = final.get("body") or {}
            turns = turns_of(fmt, fb)
            li = last_user_index(fmt, turns)
            last = _text(turns[li]) if li is not None else ""
            chained = bool(isinstance(fb, dict) and fb.get("previous_response_id"))
            check_turn = CHECK_TEXT in last and li is not None and (li > 0 or chained)
            if info.get("role_hint") == "baseline":
                # a baseline is one request with no block, whose prompt ends in the check's words: by its sample,
                # never by its text (the gw baseline was read as a check in the first real window, 2026-11-29)
                role = "baseline"
            elif check_turn:
                role = "control" if info.get("role_hint") == "control" else "check"
            elif priming is None:
                role = "baseline" if info.get("role_hint") == "baseline" else \
                    "control-prime" if info.get("role_hint") == "control" else "prime"
            else:
                role = "keep-warm"
            aff_name, aff = affinity_of(fmt, final, client.get("headers") or {})
            _, key = cache_key_of(fmt, final)
            if priming is None or role in ("prime", "control-prime", "baseline"):
                priming = (aff, key, prefix_of(fmt, fb, len(turns)), len(turns))
            resp_h = q.get("response_headers") or {}
            acct = q.get("account") or resp_h.get("x-provimux-account") or q.get("response_account")
            rows.append(_row(sid, info, role, q, client, final, fmt, priming, len(attempts), acct, resp_h, label))
    rows.sort(key=lambda r: (r.get("t") or "", r["sample"]))
    return rows, unmatched


def _row(sid, info, role, q, client, up, fmt, priming, attempts, acct, resp_h, label):
    ub = up.get("body") or {}
    aff_name, aff = affinity_of(fmt, up, client.get("headers") or {})
    key_name, key = cache_key_of(fmt, up)
    chained = bool(isinstance(ub, dict) and ub.get("previous_response_id"))
    if role in ("check", "control", "keep-warm") and fmt != "devin" and not chained:
        same_prefix = prefix_of(fmt, ub, priming[3]) == priming[2]
    else:
        # a priming; Devin's, whose log is a rebuilt call, not the bytes sent; or a request that continues a response
        # by its id (WebSocket), whose prefix is the server's, not in the request
        same_prefix = None
    rid, tier = answer_of(fmt, up)
    return {
        "sample": sid, "arm": info.get("arm"), "role": role, "t": q.get("t"),
        "upstream": {"path": re.sub(r"^(https?|wss?)://[^/]+", "", (up.get("url") or "").split("?")[0]),
                     "transport": (q.get("upstream_transport") or "websocket") if q.get("websocket") else
                     ((client.get("upstream_transport") or "http").replace("http", "sse")),
                     "format": fmt, "status": up.get("status"), "attempts": attempts},
        "affinity": {"header": aff_name, "present": aff is not None,
                     "equals_client_session": (aff == sid) if aff is not None else None,
                     "same_as_priming": (aff == priming[0]) if aff is not None else None},
        "cache_key": {"field": key_name, "present": key is not None,
                      "equals_client_session": (key == sid) if key is not None else None,
                      "same_as_priming": (key == priming[1]) if key is not None else None},
        "lifetime": lifetime_of(fmt, ub),
        "previous_response_id": chained,
        "fingerprints": {"tools": h12(_canon(_strip_marks(tools_of(ub)))) if fmt != "devin" else None,
                         "system": h12(_canon(system_of(fmt, ub))) if system_of(fmt, ub) is not None and fmt != "devin"
                         else None,
                         "prefix_same_as_priming": same_prefix},
        "tools": tool_names(tools_of(ub)),
        "changed_by_gateway": changed_by_gateway(fmt, client, up),
        "service_tier": {"asked": ub.get("service_tier") if isinstance(ub, dict) else None, "answered": tier},
        "response_id": h12(rid) if rid else None,
        "usage": usage_of(fmt, up),
        "account": label(acct) if acct else None,
        "auth_kind": resp_h.get("x-cpa-auth-kind"),
    }


# --- a WebSocket connection's log, split into its requests ----------------------------------------------------------

WS_EVENT = re.compile(r"^Timestamp: (\S+)\nEvent: ([a-z_.]+)\n?", re.M)


def ws_events(text):
    """The events of a WebSocket timeline (Provimux's format: `Timestamp: ...`, `Event: <kind>`, then the event's
    payload), in order: [{"t", "event", "body"}]."""
    marks = list(WS_EVENT.finditer(text or ""))
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.append({"t": m.group(1), "event": m.group(2), "body": text[m.end():end].strip("\n")})
    return out


def _ts(s):
    """An RFC 3339 timestamp (nanoseconds allowed) as a comparable number; None when it is not one."""
    import datetime as dt
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", s or "")
    if not m:
        return None
    base = dt.datetime.fromisoformat(m.group(1) + ((m.group(3) or "+00:00").replace("Z", "+00:00")))
    return base.timestamp() + (float("0" + m.group(2)) if m.group(2) else 0.0)


def split_websocket(p):
    """A WebSocket connection's log as its requests, each as an HTTP log's request: {"t", "client": {headers, body,
    upstream_transport}, "attempts": [{url, auth, headers, body, status, response_headers, response_body}],
    "websocket": True, "account"} (only the final attempt's frames are read into an answer). Provimux logs the
    connection's downstream timeline (`websocket.request` events: the
    client's `response.create` bodies; `websocket.response` events: what the client got, `response.created` carrying
    the answering account's marker) and its upstream timeline (`api.websocket.request`: the URL, final headers and
    body of each upstream request, a retry included; `api.websocket.response`: each frame of the answer). An upstream
    request belongs to the latest downstream request sent before it. Returns None when the log cannot be split this
    way (no upstream request events, or one that comes before any downstream request)."""
    dreqs = _downstream(p)
    up = ws_events(p.get("ws_up"))
    ureqs = [e for e in up if e["event"] == "api.websocket.request"]
    if not dreqs or not ureqs:
        return None
    cur = None
    for e in up:
        if e["event"] == "api.websocket.request":
            head, _, rest = e["body"].partition("Headers:\n")
            hdrs, _, b = ("\n" + rest).partition("\nBody:\n")
            h = _headers(head)
            owner = _owner(dreqs, e["t"])
            if owner is None:
                return None
            cur = {"url": h.get("upstream url"), "auth": h.get("auth"), "headers": _headers(hdrs),
                   "body": _json(b), "status": None, "response_headers": {}, "frames": []}
            owner["attempts"].append(cur)
        elif cur is not None and e["event"] == "api.websocket.handshake":
            st = re.search(r"^Status: (\d+)", e["body"], re.M)
            cur["status"] = int(st.group(1)) if st else cur["status"]
            hdr = e["body"].split("Headers:\n", 1)[1] if "Headers:\n" in e["body"] else ""
            cur["response_headers"] = _headers(hdr)
        elif cur is not None and e["event"] == "api.websocket.response":
            cur["frames"].append(e["body"].strip())
        elif cur is not None and e["event"] == "api.websocket.error":
            cur["error"] = True
    for d in dreqs:
        for a in d["attempts"]:
            a["response_body"] = "\n".join("data: " + f for f in a.pop("frames"))
        if d["attempts"]:
            a = d["attempts"][-1]
            if a["status"] in (None, 101) and '"response.completed"' in a["response_body"]:
                a["status"] = 200
    return _ws_requests(p, dreqs, "websocket")


def split_websocket_http(p):
    """A WebSocket client's connection that Provimux sent upstream over HTTP (`Upstream Transport: http`: the long
    session's turns in the first real window, 2026-11-29): the downstream timeline has the client's turns
    (`websocket.request`, then the frames it got), and the log's numbered `API REQUEST n` sections, each with its
    timestamp, are the upstream attempts, `API RESPONSE n` the answer to attempt n. An attempt belongs to the latest
    turn sent before it, as in split_websocket, so a retried turn is one request with two attempts. Returns the
    requests as split_websocket does, or None when an attempt has no timestamp or comes before every turn."""
    dreqs = _downstream(p)
    if not dreqs or not p.get("upstream"):
        return None
    answers = p.get("answers") or {}
    for i, a in enumerate(p["upstream"], 1):
        owner = _owner(dreqs, a.get("t"))
        if owner is None:
            return None
        att = {k: v for k, v in a.items() if k != "t"}
        ans = answers.get(i)
        if ans is not None:
            att.update(status=ans["status"], response_headers=ans["headers"], response_body=ans["body"])
        owner["attempts"].append(att)
    return _ws_requests(p, dreqs, "sse")


def _downstream(p):
    """The client's turns on a WebSocket connection: [{"t", "ts", "body", "responses", "attempts"}]."""
    dreqs = []
    for e in ws_events(p.get("ws_down")):
        if e["event"] == "websocket.request":
            dreqs.append({"t": e["t"], "ts": _ts(e["t"]), "body": _json(e["body"]), "responses": [], "attempts": []})
        elif e["event"] == "websocket.response" and dreqs:
            dreqs[-1]["responses"].append(_json(e["body"]))
    return dreqs


def _owner(dreqs, t):
    """The turn an upstream attempt sent at `t` belongs to: the latest sent before it; None when there is none."""
    ts = _ts(t)
    owner = [d for d in dreqs if d["ts"] is not None and ts is not None and d["ts"] <= ts]
    return owner[-1] if owner else None


def _ws_requests(p, dreqs, upstream):
    """The turns that reached upstream, each as one request. The answering account is the marker Provimux puts on
    the turn's frames: at the frame's top level on `response.created` (as the real logs have it), or inside its
    `response`; with it the auth kind (`cpa_auth_kind`). `upstream`: how the turns went on, `websocket` or `sse`."""
    out = []
    client_h = (p.get("client") or {}).get("headers") or {}
    for d in dreqs:
        if not d["attempts"]:
            continue
        legacy_acct = turn_req_id = kind = receipt_err = None
        valid_receipts = set()
        for r in d["responses"]:
            if not isinstance(r, dict):
                continue
            resp = r.get("response") if isinstance(r.get("response"), dict) else {}
            rtype = r.get("type")
            if rtype == "response.created":
                rid = r.get("provimux_request_id")
                turn_req_id = rid.strip() if isinstance(rid, str) and rid.strip() else None
            elif rtype == "provimux.answered_attempt":
                cand, reason = _receipt_account(r.get("data"), turn_req_id)
                if cand is not None:
                    valid_receipts.add(cand)
                elif reason and receipt_err is None:
                    receipt_err = reason
            legacy_acct = r.get("provimux_account") or resp.get("provimux_account") or legacy_acct
            kind = r.get("cpa_auth_kind") or resp.get("cpa_auth_kind") or kind
        if len(valid_receipts) > 1:
            receipt_acct, receipt_err = None, "conflicting_receipts"
        elif len(valid_receipts) == 1:
            receipt_acct, receipt_err = next(iter(valid_receipts)), None
        else:
            receipt_acct = None
        acct = legacy_acct or receipt_acct
        body = dict(d["body"]) if isinstance(d["body"], dict) else d["body"]
        req_out = {"t": d["t"], "client": {"headers": client_h, "body": body, "upstream_transport": "websocket"},
                   "attempts": d["attempts"], "websocket": True, "upstream_transport": upstream,
                   "response_headers": {"x-cpa-auth-kind": kind} if kind else {}, "account": acct}
        if not acct and receipt_err:
            req_out["account_error"] = receipt_err
        out.append(req_out)
    return out


# --- what may be published ------------------------------------------------------------------------------------------

ENUMS = {"role": set(ROLES) | {None}, "transport": {"sse", "websocket", None},
         "format": {"responses", "messages", "devin", "openrouter", None},
         "header": {"session-id", "x-claude-code-session-id", "x-session-id", "cascade_id", None},
         "field": {"prompt_cache_key", "cascade_id", "cache_control.ttl", "prompt_cache_options.ttl",
                   "prompt_cache_retention", None},
         "auth_kind": {"oauth", "apikey", "api_key", None}}
NAME = re.compile(r"^(header:)?[a-z0-9_.\-]+(\[[A-Za-z0-9_.\-]+\])?$")
PLACE = re.compile(r"^(system|tools|messages)\[-\d+\]$")
HASH = re.compile(r"^sha12:[0-9a-f]{12}$")
PATH = re.compile(r"^(/[A-Za-z0-9_.\-]+)+$")
LIFETIME = re.compile(r"^(\d+[smhd]|in_memory|24h|mixed:[0-9smhd,]+)$")
TIER = re.compile(r"^[a-z_]{1,20}$")


def sample_label(sid):
    """A sample's public name: its id without the window's `gt-<tag>-` (`gw-real-300s-r0`). The id itself is the Pi
    session id, sent upstream as the session header and the cache key: it is never published."""
    m = re.match(r"^gt-[A-Za-z0-9]+-(.+)$", sid or "")
    return m.group(1) if m else None


def project(row, label=sample_label):
    """The public form of one row: an allow-list of fields, each string checked against what it may be (an enumerated
    value, a field name, a hash, a path). Raises ValueError on anything else, so that nothing unforeseen is published.
    `label(sample id)`: the sample's public name (sample_label)."""
    def enum(kind, v):
        if v not in ENUMS[kind]:
            raise ValueError(f"upstream row: {kind} is not one of the enumerated values")
        return v

    def names(vs):
        for v in vs:
            if not NAME.match(v):
                raise ValueError("upstream row: a changed field is not a field name")
        return list(vs)

    def hashed(v):
        if v is not None and not HASH.match(v):
            raise ValueError("upstream row: a value that should be a hash is not one")
        return v

    up = row.get("upstream") or {}
    path = up.get("path")
    if path is not None and not PATH.match(path):
        raise ValueError("upstream row: the upstream path is not a plain path")
    sample = label(row["sample"])
    if not sample or not re.match(r"^[a-z][a-z0-9\-]*$", sample) or sample == row["sample"]:
        raise ValueError("upstream row: the sample has no public name")
    if row.get("websocket_unsplit"):
        return {"sample": sample, "arm": row.get("arm"), "websocket_unsplit": True,
                "upstream": {"path": None, "transport": "websocket"}}
    lt = row.get("lifetime") or {}
    asked = lt.get("asked")
    if asked is not None and not LIFETIME.match(str(asked)):
        raise ValueError("upstream row: the lifetime asked is not a lifetime")
    for p in lt.get("mark_places") or []:
        if not PLACE.match(p):
            raise ValueError("upstream row: a mark place is not a place")
    tier = row.get("service_tier") or {}
    for v in (tier.get("asked"), tier.get("answered")):
        if v is not None and not TIER.match(str(v)):
            raise ValueError("upstream row: a service tier is not a tier name")
    acct = row.get("account")
    if acct is not None and not re.match(r"^[a-z]+(-[a-z0-9]+)*-\d+$|^sha12:[0-9a-f]{12}$", acct):
        raise ValueError("upstream row: the account is not a label")
    usage = {k: v for k, v in (row.get("usage") or {}).items() if isinstance(v, int) or v is None} \
        if row.get("usage") else None
    fp = row.get("fingerprints") or {}
    aff, key = row.get("affinity") or {}, row.get("cache_key") or {}
    chg = row.get("changed_by_gateway") or {}
    return {
        "sample": sample, "arm": row.get("arm"), "role": enum("role", row.get("role")),
        "upstream": {"path": path, "transport": enum("transport", up.get("transport")),
                     "format": enum("format", up.get("format")),
                     "status": up.get("status") if isinstance(up.get("status"), int) else None,
                     "attempts": up.get("attempts") if isinstance(up.get("attempts"), int) else None},
        "affinity": {"header": enum("header", aff.get("header")), "present": bool(aff.get("present")),
                     "equals_client_session": aff.get("equals_client_session"),
                     "same_as_priming": aff.get("same_as_priming")},
        "cache_key": {"field": enum("field", key.get("field")), "present": bool(key.get("present")),
                      "equals_client_session": key.get("equals_client_session"),
                      "same_as_priming": key.get("same_as_priming")},
        "lifetime": {"asked": asked, "field": enum("field", lt.get("field")), "marks": int(lt.get("marks") or 0),
                     "mark_places": list(lt.get("mark_places") or [])},
        "previous_response_id": bool(row.get("previous_response_id")),
        "fingerprints": {"tools": hashed(fp.get("tools")), "system": hashed(fp.get("system")),
                         "prefix_same_as_priming": fp.get("prefix_same_as_priming")},
        "changed_by_gateway": {k: names(chg.get(k) or []) for k in ("added", "removed", "replaced")},
        "service_tier": {"asked": tier.get("asked"), "answered": tier.get("answered")},
        "response_id": hashed(row.get("response_id")),
        "usage": usage,
        "account": acct,
        "auth_kind": enum("auth_kind", row.get("auth_kind")),
    }


def summary(rows):
    """Per arm, what 7's `upstream` field needs: requests, how many kept the affinity and the cache key, how many
    checks kept the priming's prefix, the gateway's changes seen (names), the lifetime asked by role."""
    out = {}
    for r in rows:
        a = out.setdefault(r.get("arm"), {"requests": 0, "attempts": 0, "retried": 0, "affinity_equal": 0,
                                          "cache_key_equal": 0, "prefix_same_as_priming": 0, "prefix_checked": 0,
                                          "keep_warm": 0, "websocket_unsplit": 0, "websocket": 0,
                                          "changed_by_gateway": set(), "asked": set()})
        if r.get("websocket_unsplit"):
            a["websocket_unsplit"] += 1
            continue
        a["requests"] += 1
        n = (r.get("upstream") or {}).get("attempts") or 1
        a["attempts"] += n
        if n > 1:
            a["retried"] += 1       # a request the gateway retried: one row, its attempts counted
        if (r.get("upstream") or {}).get("transport") == "websocket":
            a["websocket"] += 1
        if (r.get("affinity") or {}).get("same_as_priming"):
            a["affinity_equal"] += 1
        if (r.get("cache_key") or {}).get("same_as_priming"):
            a["cache_key_equal"] += 1
        pref = (r.get("fingerprints") or {}).get("prefix_same_as_priming")
        if pref is not None:
            a["prefix_checked"] += 1
            a["prefix_same_as_priming"] += 1 if pref else 0
        if r.get("role") == "keep-warm":
            a["keep_warm"] += 1
        for k in ("added", "removed", "replaced"):
            for n in (r.get("changed_by_gateway") or {}).get(k) or []:
                a["changed_by_gateway"].add(f"{k}:{n}")
        a["asked"].add(str((r.get("lifetime") or {}).get("asked")))
    for a in out.values():
        a["changed_by_gateway"] = sorted(a["changed_by_gateway"])
        a["asked"] = sorted(a["asked"])
    return out
