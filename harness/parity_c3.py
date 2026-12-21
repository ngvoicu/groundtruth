"""The Gemini 4 two-arm campaign only. Validate C2 evidence and describe the mixed planning ledger."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

import google_c2 as C2
import spend_cap as SC
from parity_preflight import GEMINI_SETTINGS as SETTINGS

INSTALLED = "/opt/homebrew/bin/provimux"
# Keep the gateway's normal Gemini URL, one key and one attempt. Neither these
# settings nor Pi's one-call rule can guarantee what the installed binary sends.
VALID_C3_CLIENT_PATHS = ("/v1/responses", "/backend-api/codex/responses")
MODE = "c3-estimated"
LADDER = "c3-ladder.json"
FORECAST = "c3-forecast.json"
CLIENTS = {"pi": "pi", "gw": "pi+cliproxyapi"}
BASIS = ("Standard Gemini prices. Direct Pi uses the full hold and raw Google counters. Gateway estimates use "
         "translated input, cache read and output including thoughts when available. Budget at least 3000 baseline "
         "or 24000 other uncached input plus 500 output per turn, including unknown usage. Upstream changes, "
         "retries and the exact bill are unknown. This is a planning budget with no guarantee.")


@dataclass(frozen=True)
class Plan:
    model: str
    ages: tuple
    c2_sha256: str
    source: bytes = field(repr=False, compare=False)
    window_id: str = field(default_factory=lambda: secrets.token_hex(16), compare=False)


def forecast_account(body, model):
    """One named account on the official route, before even the direct baseline is sent."""
    from parity_upstream import RECEIPT_ACCOUNT_RE
    try:
        catalog = json.loads(body)
        row, = catalog["data"]
        account, = row["accounts"]
        forecast = account["forecast"]
        if (catalog["gateway_protocol"] == 3 and row["id"] == model and account["provider"] == "gemini"
                and account["kind"] == "apikey" and account["host"] == "generativelanguage.googleapis.com"
                and forecast["model"] == model and forecast["expected"] == "google/" + model
                and RECEIPT_ACCOUNT_RE.fullmatch(forecast["account"])):
            return forecast["account"]
    except (ValueError, KeyError, TypeError):
        pass
    raise SystemExit("C3 scratch gateway did not confirm the requested Google model and account")


def from_ladder(path, model):
    """The two ages of the C2 ladder the published run would read, from its valid evidence only (harness/google_c2.py:
    the fixed probe's model, prompt and cache counts on every measured answer, its source, status and ages, a first
    check at 2.5 minutes and nothing unfinished). Never the plan's placeholder ages, never an extended ladder."""
    import probe
    standard = [int(s * 1000) for s in probe.ages_of("std", None)[0]]
    try:
        raw = Path(path).read_bytes()
        ages = C2.campaign_ages(json.loads(raw), model, prefix_tokens=SC.CAMPAIGN_PROMPT_TOKENS,
                                standard_ms=standard)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SystemExit("C3 requires a matching finished C2 standard ladder with valid Google evidence, a warm "
                         f"control and a positive lifetime at two measured ages: {exc}") from exc
    return Plan(model, ages, hashlib.sha256(raw).hexdigest(), raw)


def claim_id(model, rerun=False):
    return "c3-" + model + ("-rerun" if rerun else "")


def _campaign_holds(rows, model):
    return [r for r in rows if r["kind"] == "reserve" and r["model"] == model
            and (r.get("meta", {}).get("cost_mode") == MODE
                 or r["id"] in (claim_id(model), claim_id(model, rerun=True)))]


def _aborted_window(raw_path, ledger, plan, design, holds, summary):
    """Admit only the stopped Pi + unsent gateway baseline sequence. No partial or extra records.

    Older reservations identify the directory, C2 digest and tagged samples, but omit the public
    c3_window. The independent forecast in that directory binds the ID to the raw start.
    """
    if summary["in_flight_rows"]:
        raise SC.BudgetLedgerError("C3 rerun requires zero open reservations")
    if (len(holds) != 2 or holds[0]["id"] != claim_id(plan.model)
            or holds[1]["id"] == claim_id(plan.model, rerun=True)):
        raise SC.BudgetLedgerError("C3 rerun requires exactly one prior two-baseline attempt")
    raw = Path(raw_path)
    folder = raw.parent
    if (raw.name != "raw.jsonl" or raw.is_symlink() or folder.is_symlink()
            or folder.resolve().parent != Path(ledger.path).resolve().parent):
        raise SC.BudgetLedgerError("C3 rerun requires the original raw.jsonl beside the campaign ledger")
    try:
        rows = SC._read_rows(str(raw))
    except SC.BudgetLedgerError as exc:
        raise SC.BudgetLedgerError("C3 rerun requires an intact raw.jsonl") from exc
    kinds = ["gateway", "versions", "start", "request", "request", "upstream", "end", "result"]
    if any(not isinstance(r, dict) for r in rows) or [r.get("kind") for r in rows] != kinds:
        raise SC.BudgetLedgerError("C3 rerun requires a complete baseline-only record with no timed checks")
    _, _, start, pi, gw, upstream, end, result = rows
    account, window = read_forecast(raw)
    if (not design(start, plan, window) or not re.fullmatch(r"gw:[a-f0-9]{12}", str(account))
            or not re.fullmatch("[0-9a-f]{8}", str(start.get("tag")))
            or raw.with_name(LADDER).read_bytes() != plan.source):
        raise SC.BudgetLedgerError("C3 rerun window does not match the forecast, model or C2 ladder")
    for arm, request, hold in zip(("pi", "gw"), (pi, gw), holds):
        meta = hold.get("meta", {})
        sample = f"gt-{start['tag']}-{arm}-base"
        if (meta.get("window") != folder.name or meta.get("c3_window", window) != window
                or meta.get("c2_sha256") != plan.c2_sha256 or meta.get("cost_mode") != MODE
                or meta.get("rerun_of") is not None or request.get("client") != CLIENTS[arm]
                or any(row.get("sample") != sample or row.get("role") != "baseline" or row.get("arm") != arm
                       for row in (meta, request))):
            raise SC.BudgetLedgerError("C3 rerun baselines do not match the original ledger window")
    direct, estimate = (summary["settled_rows"][h["id"]] for h in holds)
    if (direct["reason"] != "metered" or direct["status"] != 200 or pi.get("spend_usd") != direct["settled_usd"]
            or estimate["reason"] != "c3_gateway_estimate" or estimate["status"] is not None
            or estimate["tokens"] is not None or gw.get("estimated_usd") != estimate["settled_usd"]):
        raise SC.BudgetLedgerError("C3 rerun requires a metered direct and unused gateway settlement")
    counts = (end.get("samples"), gw.get("calls"), upstream.get("rows"), upstream.get("logs_without_a_sample"),
              upstream.get("other_rows"))
    if (any(type(n) is not int or n != 0 for n in counts) or upstream.get("requests_made") != {"gw": 0}
            or upstream.get("by_arm") != {} or upstream.get("missing") != []
            or any(raw.with_name(name).stat().st_size for name in ("upstream.jsonl", "upstream-public.jsonl"))):
        raise SC.BudgetLedgerError("C3 rerun requires zero samples and zero gateway calls")
    if (turn_error("pi", pi, plan.model, account) or gw.get("ok") is not False or not gw.get("stop")
            or gw.get("response_statuses") != [] or gw.get("usage") is not None or gw.get("calls_unconfirmed")
            or gw.get("account") is not None or gw.get("efforts") != [] or gw.get("transport_ok") is not False
            or gw.get("limit_sign") is not False or end.get("stopped") is not True
            or end.get("reason") != gw["stop"] or result.get("reason") != gw["stop"]
            or result.get("result") != "stopped, upstream incomplete" or end.get("comparisons") != {}
            or end.get("outcomes") != {} or end.get("observable") != {}):
        raise SC.BudgetLedgerError("C3 rerun requires a local gateway baseline stop")
    return window


def claim_rerun(ledger, plan, raw_path, design, prior, window):
    """Consume the rerun before setup, even if the gateway never starts or no request is sent.

    The existing ledger format represents the marker as a zero-token hold closed in the same
    append. There is no usage to meter. The marker never grants a paid request permit.
    """
    with SC.budget_lock(ledger.path):
        rows = SC._read_rows(ledger.path)
        summary = SC._summarize_rows(rows)
        holds = _campaign_holds(rows, plan.model)
        if _aborted_window(raw_path, ledger, plan, design, holds, summary) != prior:
            raise SC.BudgetLedgerError("C3 rerun evidence changed during preflight")
        identity = dict(id=claim_id(plan.model, rerun=True), at=SC._now_iso(), route="google-api",
                        model=plan.model, reserve_usd=0)
        meta = dict(cost_mode=MODE, role="rerun_claim", window=window, c3_window=plan.window_id,
                    rerun_of=prior, c2_sha256=plan.c2_sha256)
        claim = dict(identity, kind="reserve", prompt_tokens=0, max_output_tokens=0,
                     max_spend_usd=ledger.max_spend_usd, meta=meta)
        closed = dict(identity, kind="settle", settled_usd=0, actual_usd=None, tokens=None, status=None,
                      kept_reserve=True, reason="missing_usage_kept_reserve")
        SC._summarize_rows([*rows, claim, closed])
        SC._append_rows(ledger.path, claim, closed)


def budget_status(ledger, plan=None, rerun=None, design=None):
    """One locked snapshot including earlier probes, retained and outstanding holds, and previous C3 windows."""
    rows = []
    if os.path.lexists(ledger.path):
        with SC.budget_lock(ledger.path):
            rows = SC._read_rows(ledger.path)
    s = SC._summarize_rows(rows)
    admission = {}
    if plan:
        holds = _campaign_holds(rows, plan.model)
        if rerun is not None:
            admission["rerun_of"] = _aborted_window(rerun, ledger, plan, design, holds, s)
        elif holds:
            raise SC.BudgetLedgerError("C3 already started for this model, no repeat window")
    settled = s["settled_rows"].values()
    gw = [r for r in settled if r["reason"] == "c3_gateway_estimate"]
    booked = sum((Decimal(str(r["settled_usd"])) for r in gw), Decimal(0))
    metered = sum((Decimal(str(r["actual_usd"])) for r in settled if r["actual_usd"] is not None), Decimal(0))
    usage = [SC.metered_request_decimal(r["model"], r["tokens"]) for r in gw if (r["tokens"] or {}).get("has_output")]
    return {**admission, "ledger_present": bool(rows), "total_usd": float(s["total"]), "metered_usd": float(metered),
            "retained_usd": float(s["committed"] - metered - booked),
            "open_usd": float(s["in_flight_reserved"]), "gateway_estimated_usd": float(booked),
            "gateway_usage_estimate_usd": float(sum(usage)) if usage else None,
            "gateway_usage_available": len(usage), "gateway_usage_unavailable": len(gw) - len(usage)}


def describe(plan, cap, status, say):
    cost = SC.project_campaign_cost(models=[plan.model])["by_model"][plan.model]
    say(f"  C3: installed {INSTALLED}, scratch settings, only {plan.model}, retries off. Up to 54 turns per arm (108 total). "
        f"Window estimate ${cost['window_worst_usd']:.4f} at 500 output tokens, planning budget ${cap:g}.")
    say("  " + BASIS)
    say("  C3 prior USD: " + (json.dumps(status, sort_keys=True) if status is not None else "unavailable"))
    if not status or not status["ledger_present"]:
        say("  No earlier ledger found. Previous spend is unknown. Use the same client home as C1 and C2.")


def counts(prompt, cached):
    """Total prompt (including cache reads) and cached subset. No output fields are needed to judge a hit."""
    if (type(prompt) is int and 0 < prompt <= SC.MAX_INPUT_TOKENS
            and type(cached) is int and 0 <= cached <= prompt):
        return prompt, cached
    return None


def turn_error(arm, result, model, forecast):
    if (result.get("ok") is not True or type(result.get("calls")) is not int or result["calls"] != 1
            or result.get("response_statuses") != [200] or result.get("stop") or result.get("calls_unconfirmed")
            or result.get("blocked_calls") or result.get("limit_sign") is not False):
        return f"C3 {arm}: first refusal or failed turn, never retried"
    usage = result.get("usage")
    if (result.get("model_ok") is not True or result.get("requested_model") != model
            or not C2.confirms(result.get("answer_model"), model)
            or result.get("efforts") != ["low"] or result.get("transport_ok") is not True
            or not SC.extract_usage_tokens(usage) or not counts(usage.get("input"), usage.get("cache_read"))
            or usage.get("cache_write") != 0
            or (arm == "gw" and any(kind != "apikey" for kind in result.get("auth_kinds") or []))
            or (arm == "gw" and not re.fullmatch(r"gw:[a-f0-9]{12}", str(forecast)))
            or result.get("account") != (forecast if arm == "gw" else "login")):
        return f"C3 {arm}: missing or mismatched model, effort, transport, usage or attribution"
    return None


def _same_turn(fmt, body, sid, checking):
    """Verify both sides of the translation. A substring match would accept r1 in place of r11."""
    import parity_upstream as U
    users = [U._text(x) for x in U.turns_of(fmt, body) if U._is_user(fmt, x)]
    if not users or set(re.findall(r"\bgt-[a-zA-Z0-9]+-[a-z0-9-]+", "\n".join(users))) != {sid}:
        return False
    return (len(users) > 1 and U.CHECK_TEXT in users[-1]) if checking else sid in users[-1]


def _sse_events(body):
    """The events of an answer framed as SSE, or None. Each event is one `data:` line holding one JSON object. Blank
    lines (LF, CRLF or CR) end it, and comment lines may sit between events. Any other line (a whole JSON answer, a
    bare object, another field, the gateway's truncation mark) refuses the body. Unlike the generic reader, nothing is
    skipped."""
    events, open_event = [], False
    for line in re.split(r"\r\n|\r|\n", body or ""):
        if not line:
            open_event = False
        elif line.startswith(":"):
            continue
        elif line.startswith("data:") and not open_event:
            data = line[5:]
            try:
                event = json.loads(data[1:] if data.startswith(" ") else data)
            except ValueError:
                return None
            if type(event) is not dict:
                return None
            events.append(event)
            open_event = True
        else:
            return None
    return events or None


# RFC 9110 media-type: type "/" subtype *( OWS ";" OWS [ name "=" ( token / quoted-string ) ] ), ASCII tokens only.
_TOKEN = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_QUOTED = r'"(?:[^"\\\x00-\x08\x0a-\x1f\x7f]|\\[^\x00-\x08\x0a-\x1f\x7f])*"'
_MEDIA_TYPE = re.compile(rf"[ \t]*({_TOKEN})/({_TOKEN})")
_PARAMETER = re.compile(rf"[ \t]*;[ \t]*(?:({_TOKEN})=({_TOKEN}|{_QUOTED}))?")


def _event_stream(value):
    """Google's SSE media type: the whole field value is one `text/event-stream` (any case) and its parameters. Each
    `;` holds at most one: a token name, `=` and a token or a quoted string (which may hold commas, semicolons and
    escaped quotes). A `;` alone is an empty slot. A second type, a parameter missing its name, `=` or value, or
    anything else left over refuses the field. A charset, when given in either form, can only be UTF-8."""
    if not isinstance(value, str):
        return False
    kind = _MEDIA_TYPE.match(value)
    if not kind or f"{kind[1]}/{kind[2]}".lower() != "text/event-stream":
        return False
    at, charsets = kind.end(), []
    while parameter := _PARAMETER.match(value, at):
        name, given = parameter.groups()  # both None in an empty slot
        if name is not None and name.lower() == "charset":
            charsets.append(re.sub(r"\\(.)", r"\1", given[1:-1]) if given.startswith('"') else given)
        at = parameter.end()
    return value[at:].strip(" \t") == "" and all(c.lower() == "utf-8" for c in charsets)


def _google_sse(final, model, *, api_origin=None):
    """The events of Google's answer when the log shows SSE in all three places, else None. The request asked for it
    (the gateway's URL with `alt=sse` alone), Google's answer is typed `text/event-stream` and its body is SSE
    framing. A URL or a media type that the attempt's log repeats with another value is ambiguous, whichever comes
    first (parity_upstream.parse_log keeps the first). The generic reader also takes whole JSON answers for other
    routes. Nothing from the URL, a header or the body is returned or reported."""
    events = _sse_events(final.get("response_body"))
    request, response = final.get("conflicts"), final.get("response_conflicts")
    if (final.get("url") != f"{api_origin or C2.API}/v1beta/models/{model}:streamGenerateContent?alt=sse"
            or type(request) is not list or "upstream url" in request
            or not _event_stream((final.get("response_headers") or {}).get("content-type"))
            or type(response) is not list or "content-type" in response or not events):
        return None
    return events


def _unprefixed(version):
    """A modelVersion as src/formats.ts compares one answer's chunks: one `models/` prefix removed, the rest exact."""
    return version[len("models/"):] if type(version) is str and version.startswith("models/") else version


def _confirmed_answer(log, sid, role, request, model, forecast, *, api_origin=None):
    """The gateway can echo the asked model. Require Google's own final model and counters for this exact turn."""
    import parity_upstream as U
    client, response = log["client"], log["response"]
    headers = response.get("headers") or {}
    account = response.get("account")
    if (not isinstance(account, str) or not account.strip()
            or "gw:" + U.h12(account).removeprefix("sha12:") != forecast
            or log["websocket"] or len(log["upstream"]) != 1 or not log["one_success"]
            or response.get("status") != 200 or response.get("account_error")
            or headers.get("x-provimux-account") not in (None, "", account)
            or headers.get("x-cpa-auth-kind", "apikey") != "apikey"
            or headers.get("x-cpa-auth-provider", "gemini") != "gemini"
            or client.get("method") != "POST" or client.get("url") not in VALID_C3_CLIENT_PATHS
            or client.get("upstream_transport") != "http"):
        return None
    final = log["upstream"][0]
    sent, translated = client.get("body") or {}, final.get("body") or {}
    config = translated.get("generationConfig") or {}
    level = (config.get("thinkingConfig") or {}).get("thinkingLevel")
    checking = role in ("check", "control")
    events = _google_sse(final, model, api_origin=api_origin)
    if (final["status"] != 200 or not events or final.get("method") != "POST"
            or sent.get("model") != model or (sent.get("reasoning") or {}).get("effort") != "low"
            or sent.get("stream") is not True or str(level).lower() != "low"
            or not _same_turn("responses", sent, sid, checking)
            or not _same_turn("generate-content", translated, sid, checking)):
        return None
    if any("error" in event or ("modelVersion" in event and not C2.confirms(event["modelVersion"], model))
           for event in events):
        return None
    last = events[-1]
    candidates = last.get("candidates") or []
    if (not C2.confirms(last.get("modelVersion"), model) or len(candidates) != 1
            or candidates[0].get("finishReason") != "STOP"):
        return None
    # One answer names one version (src/formats.ts generationOf). A chunk may leave it out, but every chunk that
    # names one names the final chunk's, one `models/` prefix aside and snapshot included: neither another date nor
    # a bare name beside a dated one. Separate turns may still name different snapshots.
    if any("modelVersion" in event and _unprefixed(event["modelVersion"]) != _unprefixed(last["modelVersion"])
           for event in events):
        return None
    raw = last.get("usageMetadata") or {}
    # Responses input_tokens and Google promptTokenCount both include cache reads. Only billing
    # subtracts the cached part. A valid Google cold reply may omit cachedContentTokenCount.
    reported = request["usage"]
    # The public row carries the generic reader's counts, which must be the ones verified here.
    published = U.usage_of("generate-content", final) or {}
    if (counts(raw.get("promptTokenCount"), raw.get("cachedContentTokenCount", 0)) != (
            reported["input"], reported["cache_read"])
            or (published.get("input"), published.get("cache_read")) != (reported["input"], reported["cache_read"])):
        return None
    return last["modelVersion"], raw


def completed_error(folder, seen, sid, role, request, model, forecast, *, api_origin=None):
    """Stop on a contradiction already visible when Pi returns. A log still being flushed is neither a failure
    nor evidence of success. Never wait for it or send a replacement. The final pass reads every log afresh."""
    import parity_upstream as U
    try:
        for log in U.read_logs(folder, skip=seen):
            if not log["response"].get("status"):
                continue
            if _same_turn("responses", log["client"].get("body"), sid, role in ("control", "check")):
                seen.add(log["file"])
                if not _confirmed_answer(log, sid, role, request, model, forecast, api_origin=api_origin):
                    return "C3 gateway turn contradicts the request or lacks final Google evidence"
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError):
        return "C3 gateway turn could not be verified"
    return None


@dataclass
class Evidence:
    rows: list
    unmatched: int
    confirmed: set
    cost: dict  # None when the gateway record is incomplete


def valid_window_id(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value) is not None


def read_forecast(raw_path):
    """Keep the private forecast out of the start row, including when a failed window is projected."""
    try:
        forecast = json.loads(Path(raw_path).with_name(FORECAST).read_bytes())
        return forecast["account"], forecast["c3_window"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def request_role(sample, role):
    """Map a gateway role to a request role only for the corresponding kind of public sample label."""
    if not isinstance(sample, str) or not isinstance(role, str):
        return None
    if sample == "gw-base" and role == "baseline":
        return role
    if re.fullmatch(r"gw-c-[1-3]", sample):
        return {"control-prime": "prime", "prime": "prime", "control": "control"}.get(role)
    if re.fullmatch(r"gw-real-[0-9]+s-r[0-9]+", sample) and role in ("prime", "check"):
        return role
    return None


def public_turn(row, sample):
    """Minimal allow-list. A failed log can have private values even in paths, field names and model names."""
    import parity_upstream as U
    window, role = row.get("c3_window"), row.get("role")
    if (not valid_window_id(window) or not re.fullmatch(r"gw-(base|c-[1-3]|real-[0-9]+s-r[0-9]+)", sample or "")
            or row["arm"] != "gw" or (role is not None and role not in U.ROLES)):
        raise ValueError("unrecognized C3 gateway row")
    public = {"c3_window": window, "sample": sample, "arm": "gw", "role": role, "c3_confirmed": False}
    if row.get("c3_confirmed") is not True:
        return public
    version, usage = row["answer_model"], row["usage"]
    model = next((m for m in SC.CAMPAIGN_MODELS if C2.confirms(version, m)), None)
    if not model or not request_role(sample, role) or not counts(usage.get("input"), usage.get("cache_read")):
        raise ValueError("invalid C3 turn confirmation")
    expected = {"path": f"/v1beta/models/{model}:streamGenerateContent", "format": "generate-content",
                "transport": "sse", "attempts": 1, "status": 200}
    if row["upstream"] != expected:
        raise ValueError("inconsistent C3 upstream identity")
    return dict(public, c3_confirmed=True, answer_model=version, effort="low", upstream=expected,
                usage={"input": usage["input"], "cache_read": usage["cache_read"]})


def upstream_evidence(folder, model, sent, requests, forecast, window, *, api_origin=None):
    """Inspect each private log once. A duplicate (even a second prime classified as keep-warm) cannot
    confirm either turn. Public rows are bound to an independent per-window identifier."""
    import parity_upstream as U
    expected = defaultdict(list)
    for r in requests:
        if r.get("arm") == "gw":
            expected[r.get("sample"), r.get("role")].append(r)
    costs = []

    def key(row):
        return row["sample"], request_role(U.sample_label(row["sample"]), row["role"])

    def inspect(row, log):
        # The generic row calls any HTTP upstream sse. Keep that tag only where Google's own SSE shows.
        if row["upstream"].get("transport") == "sse" and not (log["upstream"]
                                                              and _google_sse(log["upstream"][-1], model, api_origin=api_origin)):
            row["upstream"]["transport"] = None
        matches = expected.get(key(row), [])
        if row["arm"] != "gw" or len(matches) != 1 or turn_error("gw", matches[0], model, forecast):
            return
        answer = _confirmed_answer(log, row["sample"], row["role"], matches[0], model, forecast, api_origin=api_origin)
        if answer:
            row["answer_model"], usage = answer
            row["c3_confirmed"] = True
            if SC.extract_usage_tokens(usage, final=True):
                costs.append(SC.metered_request_decimal(model, usage))

    try:
        rows, unmatched = U.window_rows(folder, sent, inspect_http=inspect)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError):
        return Evidence([], 1, set(), None)
    seen = Counter(key(row) for row in rows)
    ambiguous = {sid for (sid, role), n in seen.items() if n != 1 or (sid, role) not in expected}
    confirmed = set()
    for row in rows:
        row["c3_window"] = window
        row["c3_confirmed"] = bool(row.get("c3_confirmed") and row["sample"] not in ambiguous)
        if row["c3_confirmed"]:
            confirmed.add(key(row))
    complete = not unmatched and len(confirmed) == len(rows) and confirmed == expected.keys()
    cost = {"final_google_usage_usd": float(sum(costs)) if costs else None, "available": len(costs),
            "unavailable": len(rows) - len(costs)} if complete else None
    return Evidence(rows, unmatched, confirmed, cost)
