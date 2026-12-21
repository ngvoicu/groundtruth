#!/usr/bin/env python3
"""Atomic pre-request cumulative monetary spend cap for paid `google-api` runs.

Provides:
- Exact standard-tier Gemini API pricing table (USD per 1M tokens) with fail-closed lookup for unpriced models.
- Conservative worst-case pre-request cost reservation:
      prompt_tokens * input_rate + max_output_tokens * output_rate
- Persistent, atomic (`fcntl.flock`) JSONL spend ledger tracking both committed settled spend and open in-flight
  reservations, refusing before any HTTP request leaves when `committed + in_flight + next_reserve > max_spend_usd`.
- Fail-safe post-response settlement to actual metered usage (prompt uncached + cached read discount + output and
  thinking tokens), retaining the conservative worst-case reservation whenever usage is missing or the reply is
  incomplete/cut off.
- Post-smoke campaign cost projection matching `.specs/google-gemini4-ultra/cost.py`.

The explicit C3 scratch gateway exception in parity.py reserves a planning amount for a Pi turn, not each
upstream attempt. This ledger never releases such an estimate or represents it as an actual charge.
"""
import argparse
import contextlib
from dataclasses import dataclass
import datetime as dt
from decimal import Decimal
import json
import math
import os
import sys
import threading
import time
import uuid

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fail-closed
    fcntl = None

DEFAULT_MAX_SPEND_USD = 50.0
# Provider limits for the priced models (Google readings, 2026-12-12; Gemini Helium 2026-12-18).
# The full input window includes history, tools and system instructions. Output
# includes thinking. No context price tier applies to these standard text calls.
# Gemini Helium may answer up to 1,048,576 output tokens when a request asks for them; every paid sender here asks
# for at most 65,536 (src/run.ts requestProblems, harness/parity_recorder.ts), so this hold stays its ceiling.
MAX_INPUT_TOKENS = 1_048_576
MAX_OUTPUT_TOKENS = 65_536
DEFAULT_COST_OUT_CEIL = 500
DEFAULT_COST_OUT_EXP = 150

# Standard-tier, non-batch Gemini API rates in USD per 1M tokens (implicit caching only: no write or storage fee).
GEMINI_API_PRICES_PER_MTOK = {
    "gemini-4-hydrogen": {"input": 1.50, "cache_read": 0.075, "output": 7.50},
    "gemini-4-neon": {"input": 3.00, "cache_read": 0.15, "output": 15.00},
    "gemini-4-carbon": {"input": 4.00, "cache_read": 0.20, "output": 20.00},
    # Google's pricing page and models.dev, both read on 2026-12-18 (the model's release day).
    "gemini-helium": {"input": 1.50, "cache_read": 0.075, "output": 7.50},
}
# The table is Google's tariff through 2027-01-11. From 2027-01-12 Google bills cache writes on Gemini 4 models at
# 1.25x the input rate (its pricing page, read 2026-12-18; models.dev prices a Helium write from the same day): neither
# a hold nor a settlement here prices them, so no request is reserved from that UTC date on (and the tests that
# reserve through the clock fail from that day until the table carries the new tariff).
TARIFF_LAST_DAY = dt.date(2027, 1, 11)

_ONE_MILLION = Decimal("1000000")
_USD_PREC = Decimal("0.0000000001")  # 1e-10 USD preserves single-token precision without float drift


class SpendCapError(Exception):
    """Base error for spend-cap refusals and invalid budget state."""


class UnpricedModelError(SpendCapError):
    """Raised fail-closed when a paid model has no pricing entry."""


class BudgetCapExceeded(SpendCapError):
    """Raised before HTTP when committed + in-flight + reservation would exceed max_spend_usd."""


class BudgetLedgerError(SpendCapError):
    """Raised fail-closed when the spend ledger cannot be safely read or locked."""


def _dec(value):
    return Decimal(str(value))


def _round_usd(d):
    return float(d.quantize(_USD_PREC))


def _non_neg_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a non-negative finite number, got {value!r}")
    return value


def parse_max_spend_usd(raw):
    """Parse and validate a positive finite USD ceiling; raises ValueError otherwise."""
    if isinstance(raw, bool):
        raise ValueError(f"max_spend_usd must be a positive finite number, got {raw!r}")
    try:
        v = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"max_spend_usd must be a positive finite number, got {raw!r}") from exc
    if not math.isfinite(v) or v <= 0:
        raise ValueError(f"max_spend_usd must be a positive finite number, got {raw!r}")
    if v > DEFAULT_MAX_SPEND_USD:
        raise ValueError("the cumulative Google spend cap cannot exceed $50.00")
    return v


def campaign_cap(explicit=None):
    """Neither an explicit flag nor the environment can raise the other ceiling."""
    env = os.environ.get("GT_MAX_SPEND_USD", DEFAULT_MAX_SPEND_USD)
    return min(parse_max_spend_usd(env), parse_max_spend_usd(explicit if explicit is not None else DEFAULT_MAX_SPEND_USD))


def campaign_budget_file(home, *requested):
    """Output directories, working directories and per-run flags must never split the campaign."""
    if not home or not os.path.isabs(home) or not os.path.isdir(home):
        raise BudgetLedgerError("paid Google requests require an existing absolute GROUNDTRUTH_CLIENT_HOME")
    path = os.path.join(os.path.abspath(home), "parity", "google-api-budget.jsonl")
    if any(item is not None and os.path.abspath(item) != path for item in requested):
        raise BudgetLedgerError("cannot replace the shared Google budget file under GROUNDTRUTH_CLIENT_HOME")
    return path


def max_spend_arg(text):
    """argparse type for --max-spend-usd."""
    try:
        return parse_max_spend_usd(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def normalize_gemini_model(model):
    """Strip single provider/resource prefix (`models/`, `google/`, `provimux/`) if present."""
    if not isinstance(model, str):
        return ""
    m = model.strip()
    for prefix in ("provimux/", "google/", "models/"):
        if m.startswith(prefix):
            m = m[len(prefix):]
            break
    return m


def gemini_prices(model):
    """Return {input, cache_read, output} USD/1M tokens for `model`, or raise UnpricedModelError (fail-closed)."""
    norm = normalize_gemini_model(model)
    entry = GEMINI_API_PRICES_PER_MTOK.get(norm)
    if not isinstance(entry, dict):
        known = ", ".join(sorted(GEMINI_API_PRICES_PER_MTOK))
        raise UnpricedModelError(
            f"paid model {model!r} has no pricing entry in Gemini API table (known: {known}); refused fail-closed"
        )
    for field in ("input", "cache_read", "output"):
        val = entry.get(field)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
            raise UnpricedModelError(f"invalid {field} price for model {model!r}: {val!r}")
    return dict(entry)


def is_priced_model(model):
    """Whether `model` has a valid pricing entry in GEMINI_API_PRICES_PER_MTOK."""
    try:
        gemini_prices(model)
        return True
    except UnpricedModelError:
        return False


def worst_case_request_decimal(model, prompt_tokens, max_output_tokens):
    """Conservative worst-case pre-request USD cost as Decimal (0% cached, max_output_tokens billed)."""
    prices = gemini_prices(model)
    p_tok = _non_neg_number(prompt_tokens, "prompt_tokens")
    o_tok = _non_neg_number(max_output_tokens, "max_output_tokens")
    return (_dec(p_tok) * _dec(prices["input"]) + _dec(o_tok) * _dec(prices["output"])) / _ONE_MILLION


def worst_case_request_usd(model, prompt_tokens, max_output_tokens):
    """Conservative worst-case pre-request USD cost as float."""
    return _round_usd(worst_case_request_decimal(model, prompt_tokens, max_output_tokens))


def check_tariff(today=None):
    """Refuse a reservation on a UTC date (default: the clock's) past TARIFF_LAST_DAY: the table no longer prices it."""
    if (today or dt.datetime.now(dt.timezone.utc).date()) > TARIFF_LAST_DAY:
        raise UnpricedModelError(
            f"the Gemini API prices here hold through {TARIFF_LAST_DAY}; from 2027-01-12 Google bills cache writes at "
            "1.25x the input rate, which neither the hold nor the settlement prices: refused fail-closed until the "
            "table carries the new tariff")


def _count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def extract_usage_tokens(usage, *, final=False):
    """Only consistent raw Google counters can release a reservation. The
    reporting helper also accepts normalized counters for estimates."""
    if not isinstance(usage, dict):
        return None
    if "promptTokenCount" in usage:
        fields = ("promptTokenCount", "cachedContentTokenCount", "candidatesTokenCount",
                  "thoughtsTokenCount", "totalTokenCount", "toolUsePromptTokenCount")
    elif "total_input_tokens" in usage:
        fields = ("total_input_tokens", "total_cached_tokens", "total_output_tokens",
                  "total_thought_tokens", "total_tokens", "total_tool_use_tokens")
    elif not final:
        fields = next((f for f in (("input", "cache_read", "output", "thoughts"),
                                   ("promptTokens", "cachedTokens", "outputTokens", "thoughtTokens"),
                                   ("prompt", "cached", "output", "thoughts")) if f[0] in usage), None)
        if not fields:
            return None
    else:
        return None
    prompt_key, cache_key, output_key, thoughts_key, *raw = fields
    prompt = usage.get(prompt_key)
    cached = usage.get(cache_key, 0)
    output = usage.get(output_key)
    thoughts = usage.get(thoughts_key, 0)
    if not all(_count(n) for n in (prompt, cached, thoughts)) or cached > prompt:
        return None
    if output is not None and not _count(output):
        return None
    if raw:
        total, tools = raw
        if output is None and thoughts:
            output = 0  # an answer that was all thinking: Google leaves out the (zero) answer count
        if output is not None:
            output += thoughts
        if final and (not prompt or not output or not _count(usage.get(total)) or usage[total] != prompt + output
                      or not _count(usage.get(tools, 0)) or usage.get(tools, 0)):
            return None
    elif output is not None and thoughts > output:
        return None
    return {"prompt": prompt, "cached": cached, "uncached": prompt - cached, "output": output,
            "thoughts": thoughts, "has_output": output is not None}


def metered_request_decimal(model, usage, fallback_max_output_tokens=None):
    """Compute actual USD cost from usage as Decimal, or None if usage is missing/insufficient."""
    prices = gemini_prices(model)
    toks = extract_usage_tokens(usage)
    if toks is None:
        return None
    if toks["has_output"]:
        out_tokens = toks["output"]
    elif fallback_max_output_tokens is not None:
        out_tokens = _non_neg_number(fallback_max_output_tokens, "fallback_max_output_tokens")
    else:
        return None
    return (
        _dec(toks["uncached"]) * _dec(prices["input"])
        + _dec(toks["cached"]) * _dec(prices["cache_read"])
        + _dec(out_tokens) * _dec(prices["output"])
    ) / _ONE_MILLION


def metered_request_usd(model, usage, fallback_max_output_tokens=None):
    """Compute actual USD cost from usage as float, or None if usage is missing/insufficient."""
    d = metered_request_decimal(model, usage, fallback_max_output_tokens=fallback_max_output_tokens)
    return _round_usd(d) if d is not None else None


@contextlib.contextmanager
def budget_lock(path):
    """Exclusive cross-process `fcntl.flock` lock on `<path>.lock` (mode 0o600)."""
    if not path:
        raise BudgetLedgerError("budget_file path is required for spend-cap locking")
    if fcntl is None:
        raise BudgetLedgerError("spend cap requires POSIX fcntl for atomic locking")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON member {key!r}")
        result[key] = value
    return result


def _read_rows(path):
    """Only a missing ledger is a fresh campaign. A torn last row is never extended."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return []
    rows = []
    with os.fdopen(fd, "rb") as f:
        for lineno, line in enumerate(f, 1):
            try:
                if not line.endswith(b"\n"):
                    raise ValueError("missing final newline")
                rows.append(json.loads(line.decode("utf-8"), object_pairs_hook=_unique,
                                       parse_constant=_invalid_number))
            except ValueError as exc:
                raise BudgetLedgerError(f"corrupted spend ledger {path} at line {lineno}: {exc}") from exc
    if not rows:
        raise BudgetLedgerError("empty spend ledger")
    return rows


def _invalid_number(_):
    raise ValueError("nonfinite JSON value")


def _money(row, name):
    return _dec(_non_neg_number(row[name], name))


def _c3_gateway(orig):
    """Only the campaign's scratch gateway may book a planning amount. It can never refund its hold."""
    meta = orig.get("meta", {})
    return meta.get("cost_mode") == "c3-estimated" and meta.get("arm") == "gw"


def _gateway_amount(orig, tokens):
    reserved = _money(orig, "reserve_usd")
    if tokens is None:
        return reserved
    usage = extract_usage_tokens(tokens)
    if (not usage or not usage["prompt"] or usage != tokens or not _count(tokens["uncached"])
            or type(tokens["has_output"]) is not bool):
        raise ValueError("invalid C3 gateway usage")
    return max(reserved, metered_request_decimal(orig["model"], usage, orig["max_output_tokens"]))


def _validate_settlement(row, orig):
    if any(row[k] != orig[k] for k in ("model", "route", "reserve_usd")):
        raise ValueError("settlement does not match reservation")
    reserved = _money(row, "reserve_usd")
    settled = _money(row, "settled_usd")
    if row["tokens"] is not None and not isinstance(row["tokens"], dict):
        raise ValueError("invalid usage")
    if _c3_gateway(orig):
        if (row["reason"] != "c3_gateway_estimate" or row["actual_usd"] is not None
                or (row["tokens"] is not None and row["status"] != 200)
                or row["kept_reserve"] is not True or settled != _gateway_amount(orig, row["tokens"])):
            raise ValueError("invalid C3 gateway estimate")
    elif row["kept_reserve"] is True:
        if (row["actual_usd"] is not None or settled != reserved
                or row["reason"] not in ("incomplete_kept_reserve", "missing_usage_kept_reserve")):
            raise ValueError("invalid retained charge")
    else:
        tokens = row["tokens"]
        overrun = row["reason"] == "reported_overrun" and settled > reserved
        if (row["kept_reserve"] is not False or row["status"] not in (None, 200)
                or (not overrun and row["reason"] != "metered") or not isinstance(tokens, dict)
                or not all(_count(tokens[k]) for k in ("prompt", "cached", "uncached", "output", "thoughts"))
                or (not overrun and (not tokens["prompt"] or not tokens["output"]))
                or tokens["thoughts"] > tokens["output"]
                or tokens["uncached"] + tokens["cached"] != tokens["prompt"]
                or _money(row, "actual_usd") != settled or metered_request_decimal(row["model"], tokens) != settled):
            raise ValueError("invalid metered charge")
    return settled


def _summarize_rows(rows):
    """Replay the append-only reserve -> settle transitions, verifying the amounts."""
    in_flight = {}
    settled = {}
    committed = reserved = Decimal(0)
    for lineno, row in enumerate(rows, 1):
        try:
            rid = row["id"]
            if (not isinstance(rid, str) or not rid.strip() or row["route"] != "google-api"
                    or row["model"] not in GEMINI_API_PRICES_PER_MTOK or not isinstance(row["at"], str)
                    or not row["at"] or not isinstance(row.get("meta", {}), dict)):
                raise ValueError("invalid identity")
            if row["kind"] == "reserve":
                if rid in in_flight or rid in settled:
                    raise ValueError("duplicate reservation id")
                amount = _money(row, "reserve_usd")
                p, o = row["prompt_tokens"], row["max_output_tokens"]
                ceiling = _money(row, "max_spend_usd")
                if (not _count(p) or not _count(o) or worst_case_request_decimal(row["model"], p, o) != amount
                        or not 0 < ceiling <= DEFAULT_MAX_SPEND_USD or committed + reserved + amount > ceiling):
                    raise ValueError("invalid reservation amount")
                in_flight[rid] = row
                reserved += amount
            elif row["kind"] == "settle" and rid in in_flight:
                committed += _validate_settlement(row, in_flight.pop(rid))
                reserved -= _money(row, "reserve_usd")
                settled[rid] = row
            else:
                raise ValueError("unknown row or settlement without open reservation")
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            raise BudgetLedgerError(f"invalid spend ledger line {lineno}: {exc}") from exc
    return {"committed": committed, "in_flight_reserved": reserved, "total": committed + reserved,
            "in_flight_rows": in_flight, "settled_rows": settled}


def _append_rows(path, *rows):
    """Append one locked transaction, with a single flush for a multi-row claim."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    data = "".join(json.dumps(row, sort_keys=True, allow_nan=False) + "\n" for row in rows).encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if not written:
                raise BudgetLedgerError("could not write spend ledger")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Reservation:
    id: str
    model: str
    route: str
    prompt_tokens: int
    max_output_tokens: int
    reserve_usd: float
    max_spend_usd: float


class SpendLedger:
    """Thread-safe and process-safe (`fcntl.flock`) persistent cumulative USD budget ledger."""

    def __init__(self, path, max_spend_usd=DEFAULT_MAX_SPEND_USD, today=None):
        self.path = os.path.abspath(path)
        self.max_spend_usd = parse_max_spend_usd(max_spend_usd)
        self.today = today  # the UTC date check_tariff judges a reservation on; None: the clock's
        self._lock = threading.RLock()

    def status(self, max_spend_usd=None):
        """Return current committed, in-flight, and remaining USD without creating or modifying the ledger."""
        cap = self.max_spend_usd if max_spend_usd is None else min(self.max_spend_usd, parse_max_spend_usd(max_spend_usd))
        if not os.path.exists(self.path):
            return {
                "committed_usd": 0.0,
                "in_flight_reserved_usd": 0.0,
                "total_usd": 0.0,
                "remaining_usd": _round_usd(_dec(cap)),
                "max_spend_usd": cap,
                "open_reservations": 0,
                "settled_count": 0,
            }
        with self._lock, budget_lock(self.path):
            s = _summarize_rows(_read_rows(self.path))
        cap_d = _dec(cap)
        rem = max(Decimal("0"), cap_d - s["total"])
        return {
            "committed_usd": _round_usd(s["committed"]),
            "in_flight_reserved_usd": _round_usd(s["in_flight_reserved"]),
            "total_usd": _round_usd(s["total"]),
            "remaining_usd": _round_usd(rem),
            "max_spend_usd": cap,
            "open_reservations": len(s["in_flight_rows"]),
            "settled_count": len(s["settled_rows"]),
        }

    def _check(self, s, route, norm, this_res, cap):
        projected = s["total"] + this_res
        if projected > _dec(cap):
            raise BudgetCapExceeded(
                f"{route} spend cap exceeded for {norm}: committed ${s['committed']:.10f} + "
                f"in-flight reserved ${s['in_flight_reserved']:.10f} + next reserve ${this_res:.10f} = "
                f"${projected:.10f} > cap ${_dec(cap):.10f} (budget: {self.path})"
            )

    def check_allowed(self, model, prompt_tokens, max_output_tokens, max_spend_usd=None, route="google-api"):
        """Read-only check whether `reserve(...)` would pass. Raises SpendCapError if not."""
        cap = self.max_spend_usd if max_spend_usd is None else min(self.max_spend_usd, parse_max_spend_usd(max_spend_usd))
        check_tariff(self.today)
        norm = normalize_gemini_model(model)
        this_res = worst_case_request_decimal(norm, prompt_tokens, max_output_tokens)
        if os.path.exists(self.path):
            with self._lock, budget_lock(self.path):
                s = _summarize_rows(_read_rows(self.path))
        else:
            s = {"committed": Decimal("0"), "in_flight_reserved": Decimal("0"), "total": Decimal("0")}
        self._check(s, route, norm, this_res, cap)
        return _round_usd(this_res)

    def reserve(self, model, prompt_tokens, max_output_tokens, max_spend_usd=None, route="google-api",
                reservation_id=None, meta=None, *, require_idle=False):
        """Atomically check cap and write a worst-case pre-request reservation under `fcntl.flock`.

        If `committed + in_flight_reserved + this_reserve > max_spend_usd` or `model` is unpriced, raises
        `BudgetCapExceeded` / `UnpricedModelError` BEFORE any HTTP call and leaves the ledger unchanged. So does a
        date past the tariff's (check_tariff).
        """
        cap = self.max_spend_usd if max_spend_usd is None else min(self.max_spend_usd, parse_max_spend_usd(max_spend_usd))
        check_tariff(self.today)
        norm = normalize_gemini_model(model)
        this_res = worst_case_request_decimal(norm, prompt_tokens, max_output_tokens)
        if route != "google-api" or not _count(prompt_tokens) or not _count(max_output_tokens):
            raise BudgetLedgerError("expected google-api and non-negative integer token counts")
        if reservation_id is not None and (not isinstance(reservation_id, str) or not reservation_id.strip()):
            raise BudgetLedgerError("invalid reservation id")
        rid = reservation_id or f"res-{uuid.uuid4().hex}"
        with self._lock, budget_lock(self.path):
            s = _summarize_rows(_read_rows(self.path))
            if rid in s["in_flight_rows"] or rid in s["settled_rows"]:
                raise BudgetLedgerError(f"duplicate reservation id {rid!r}")
            if require_idle and s["in_flight_rows"]:
                raise BudgetLedgerError("open reservations prevent an exclusive start")
            self._check(s, route, norm, this_res, cap)
            row = {
                "kind": "reserve",
                "id": rid,
                "at": _now_iso(),
                "route": route,
                "model": norm,
                "prompt_tokens": int(prompt_tokens),
                "max_output_tokens": int(max_output_tokens),
                "reserve_usd": _round_usd(this_res),
                "max_spend_usd": cap,
            }
            if isinstance(meta, dict) and meta:
                row["meta"] = meta
            _append_rows(self.path, row)
        return Reservation(
            id=rid,
            model=norm,
            route=route,
            prompt_tokens=int(prompt_tokens),
            max_output_tokens=int(max_output_tokens),
            reserve_usd=_round_usd(this_res),
            max_spend_usd=cap,
        )

    def settle(self, reservation_id, model=None, reserve_usd=None, usage=None, complete=True, status=None,
               max_output_tokens=None, route="google-api", meta=None):
        """Atomically settle an open reservation to actual metered cost, or keep reserve_usd on missing/incomplete usage."""
        with self._lock, budget_lock(self.path):
            s = _summarize_rows(_read_rows(self.path))
            if reservation_id in s["settled_rows"]:
                raise BudgetLedgerError("reservation already settled")
            orig = s["in_flight_rows"].get(reservation_id)
            if orig is None:
                raise BudgetLedgerError(f"cannot settle unknown reservation id {reservation_id!r}")
            norm = orig["model"]
            if ((model is not None and normalize_gemini_model(model) != norm) or route != orig["route"]
                    or (reserve_usd is not None and reserve_usd != orig["reserve_usd"])
                    or (max_output_tokens is not None and max_output_tokens != orig["max_output_tokens"])):
                raise BudgetLedgerError("cannot change reservation terms at settlement")
            res_d = _dec(orig["reserve_usd"])
            toks = extract_usage_tokens(usage, final=True)
            actual_d = metered_request_decimal(norm, usage) if toks is not None else None
            if _c3_gateway(orig):
                # The Responses translation is evidence for an estimate only. A lost
                # answer keeps the planning amount. Higher usage increases the debit.
                estimate = extract_usage_tokens(usage) if status == 200 else None
                if not estimate or not estimate["prompt"]:
                    estimate = None
                elif not estimate["output"] or complete is not True:
                    # Preserve high observed input even if the output is unavailable.
                    estimate.update(output=None, has_output=False)
                row = {"kind": "settle", "id": reservation_id, "at": _now_iso(), "route": route,
                       "model": norm, "reserve_usd": orig["reserve_usd"], "actual_usd": None,
                       "settled_usd": _round_usd(_gateway_amount(orig, estimate)), "kept_reserve": True,
                       "reason": "c3_gateway_estimate", "status": status, "tokens": estimate}
                _append_rows(self.path, row)
                return row
            if complete is not True or (status is not None and status != 200):
                actual_d = None
                reason = "incomplete_kept_reserve"
            elif actual_d is None:
                # A partial report can never release funds. If its known costs
                # already exceed a hold, preserve that higher charge as evidence.
                reported = metered_request_decimal(norm, usage)
                if reported is not None and reported > res_d:
                    actual_d, toks = reported, extract_usage_tokens(usage)
                    reason = "reported_overrun"
                else:
                    reason = "missing_usage_kept_reserve"
            else:
                reason = "metered"
            kept_reserve = actual_d is None
            settled_d = res_d if kept_reserve else actual_d
            row = {
                "kind": "settle",
                "id": reservation_id,
                "at": _now_iso(),
                "route": route or orig.get("route", "google-api"),
                "model": norm,
                "reserve_usd": _round_usd(res_d),
                "actual_usd": _round_usd(actual_d) if actual_d is not None else None,
                "settled_usd": _round_usd(settled_d),
                "kept_reserve": kept_reserve,
                "reason": reason,
                "status": status,
                "tokens": {
                    "prompt": toks["prompt"],
                    "cached": toks["cached"],
                    "uncached": toks["uncached"],
                    "output": toks["output"],
                    "thoughts": toks["thoughts"],
                } if toks is not None else None,
            }
            if isinstance(meta, dict) and meta:
                row["meta"] = meta
            _append_rows(self.path, row)
            return row


# --- Post-smoke campaign recalculation helper (matches `.specs/google-gemini4-ultra/cost.py`) -------------------------

# The three models cost.py priced the $50 plan for: the projection's default. Gemini Helium came later and is
# projected only when named (`project --models`).
COST_PLAN_MODELS = ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon")
# Every model whose C2 and C3 evidence the campaign verifies (google_c2, parity_c3, build_observed, parity's C3 gate).
CAMPAIGN_MODELS = COST_PLAN_MODELS + ("gemini-helium",)
CAMPAIGN_PROMPT_TOKENS = 24_000
CAMPAIGN_TAIL_TOKENS = 2_050
CAMPAIGN_WARM_CACHED = CAMPAIGN_PROMPT_TOKENS - CAMPAIGN_TAIL_TOKENS
CAMPAIGN_BASELINE_TOKENS = 3_000


def _cost_for_tokens(model, uncached, cached, requests, out_per_req):
    p = gemini_prices(model)
    return (
        _dec(uncached) * _dec(p["input"])
        + _dec(cached) * _dec(p["cache_read"])
        + _dec(requests) * _dec(out_per_req) * _dec(p["output"])
    ) / _ONE_MILLION


def project_campaign_cost(
    models=COST_PLAN_MODELS,
    probe_out_tokens=DEFAULT_COST_OUT_CEIL,
    pi_out_tokens=DEFAULT_COST_OUT_CEIL,
    expected_out_tokens=DEFAULT_COST_OUT_EXP,
    max_spend_usd=DEFAULT_MAX_SPEND_USD,
    smokes=2,
    ladder_replicas=3,
    ladder_ages=14,
    window_ages=2,
    window_rounds=12,
    window_arms=2,
):
    """Re-price the C1+C2+C3 `google-api` campaign from observed smoke output tokens.

    Matches `.specs/google-gemini4-ultra/cost.py` exactly:
    - At `probe_out_tokens=500, pi_out_tokens=500` across all 3 Gemini 4 models:
      worst case = `$44.47`, expected = `$28.51` (within `$50.00`).
    - At `probe_out_tokens=500, pi_out_tokens=2000` across all 3 Gemini 4 models:
      worst case = `$51.35` (exceeds `$50.00` by `$1.35`).
    """
    cap = parse_max_spend_usd(max_spend_usd)
    _non_neg_number(probe_out_tokens, "probe_out_tokens")
    _non_neg_number(pi_out_tokens, "pi_out_tokens")
    _non_neg_number(expected_out_tokens, "expected_out_tokens")

    T = CAMPAIGN_PROMPT_TOKENS
    TAIL = CAMPAIGN_TAIL_TOKENS
    WARM = CAMPAIGN_WARM_CACHED
    BASE = CAMPAIGN_BASELINE_TOKENS

    # Standard ladder (TS probe)
    n_lad = ladder_ages * ladder_replicas
    lad_ceil_req = 3 + 2 * n_lad
    lad_sent = 5 * ladder_replicas
    lad_warm = round(4 * ladder_replicas / 3)
    lad_exp_req = 2 + n_lad + lad_sent

    # Parity window (2-age Pi + gw, --no-extend)
    n_win = window_rounds * window_ages
    win_ceil_req = 1 + 5 + 2 * n_win
    win_warm_share = 0.5 if window_ages <= 2 else 0.25
    win_warm = round(n_win * win_warm_share)
    win_exp_req = 1 + 2 + 2 * n_win

    by_model = {}
    smokes_c = smokes_e = Decimal("0")
    ladders_c = ladders_e = Decimal("0")
    windows_c = windows_e = Decimal("0")

    for raw_m in models:
        m = normalize_gemini_model(raw_m)
        gemini_prices(m)  # fail-closed if unpriced
        sm_c = Decimal(smokes) * _cost_for_tokens(m, 2 * T, 0, 2, probe_out_tokens)
        sm_e = Decimal(smokes) * _cost_for_tokens(m, T + TAIL, WARM, 2, expected_out_tokens)
        ld_c = _cost_for_tokens(m, lad_ceil_req * T, 0, lad_ceil_req, probe_out_tokens)
        ld_e = _cost_for_tokens(
            m,
            (1 + n_lad + lad_sent - lad_warm) * T + (1 + lad_warm) * TAIL,
            (1 + lad_warm) * WARM,
            lad_exp_req,
            expected_out_tokens,
        )
        wn_c = Decimal(window_arms) * _cost_for_tokens(m, BASE + (5 + 2 * n_win) * T, 0, win_ceil_req, pi_out_tokens)
        wn_e = Decimal(window_arms) * _cost_for_tokens(
            m,
            BASE + (1 + n_win + n_win - win_warm) * T + (1 + win_warm) * TAIL,
            (1 + win_warm) * WARM,
            win_exp_req,
            expected_out_tokens,
        )
        smokes_c += sm_c
        smokes_e += sm_e
        ladders_c += ld_c
        ladders_e += ld_e
        windows_c += wn_c
        windows_e += wn_e
        tot_mc = sm_c + ld_c + wn_c
        tot_me = sm_e + ld_e + wn_e
        by_model[m] = {
            "smokes_worst_usd": round(float(sm_c), 4),
            "smokes_expected_usd": round(float(sm_e), 4),
            "ladder_worst_usd": round(float(ld_c), 4),
            "ladder_expected_usd": round(float(ld_e), 4),
            "window_worst_usd": round(float(wn_c), 4),
            "window_expected_usd": round(float(wn_e), 4),
            "total_worst_usd": round(float(tot_mc), 4),
            "total_expected_usd": round(float(tot_me), 4),
        }

    total_worst = smokes_c + ladders_c + windows_c
    total_exp = smokes_e + ladders_e + windows_e
    worst_rounded = round(float(total_worst), 2)
    exp_rounded = round(float(total_exp), 2)
    return {
        "models": [normalize_gemini_model(m) for m in models],
        "probe_out_tokens": probe_out_tokens,
        "pi_out_tokens": pi_out_tokens,
        "expected_out_tokens": expected_out_tokens,
        "max_spend_usd": cap,
        "smokes_worst_usd": round(float(smokes_c), 2),
        "smokes_expected_usd": round(float(smokes_e), 2),
        "ladders_worst_usd": round(float(ladders_c), 2),
        "ladders_expected_usd": round(float(ladders_e), 2),
        "windows_worst_usd": round(float(windows_c), 2),
        "windows_expected_usd": round(float(windows_e), 2),
        "worst_case_usd": worst_rounded,
        "expected_usd": exp_rounded,
        "exact_worst_case_usd": round(float(total_worst), 4),
        "exact_expected_usd": round(float(total_exp), 4),
        "within_cap": float(total_worst) <= cap,
        "over_cap_usd": max(0.0, round(float(total_worst) - cap, 2)),
        "by_model": by_model,
    }


def _build_cli():
    ap = argparse.ArgumentParser(description="Atomic pre-request spend cap ledger for paid google-api runs.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_stat = sub.add_parser("status", help="Inspect current committed and in-flight reserved spend")
    p_stat.add_argument("--budget-file", required=True)
    p_stat.add_argument("--max-spend-usd", type=max_spend_arg, default=DEFAULT_MAX_SPEND_USD)

    p_chk = sub.add_parser("check", help="Dry check whether a worst-case reservation fits under the cap")
    p_chk.add_argument("--budget-file", required=True)
    p_chk.add_argument("--model", required=True)
    p_chk.add_argument("--prompt-tokens", type=int, required=True)
    p_chk.add_argument("--max-output-tokens", type=int, required=True)
    p_chk.add_argument("--max-spend-usd", type=max_spend_arg, default=DEFAULT_MAX_SPEND_USD)
    p_chk.add_argument("--route", default="google-api")

    p_res = sub.add_parser("reserve", help="Atomically reserve worst-case USD before sending HTTP")
    p_res.add_argument("--budget-file", required=True)
    p_res.add_argument("--model", required=True)
    p_res.add_argument("--prompt-tokens", type=int, required=True)
    p_res.add_argument("--max-output-tokens", type=int, required=True)
    p_res.add_argument("--max-spend-usd", type=max_spend_arg, default=DEFAULT_MAX_SPEND_USD)
    p_res.add_argument("--route", default="google-api")
    p_res.add_argument("--id")

    p_set = sub.add_parser("settle", help="Atomically settle a reservation to metered usage or keep reserve")
    p_set.add_argument("--budget-file", required=True)
    p_set.add_argument("--id", required=True)
    p_set.add_argument("--model")
    p_set.add_argument("--usage-json")
    p_set.add_argument("--complete", type=int, choices=(0, 1), default=1)
    p_set.add_argument("--status", type=int)
    p_set.add_argument("--route", default="google-api")

    p_proj = sub.add_parser("project", help="Post-smoke campaign cost projection matching cost.py")
    p_proj.add_argument("--models", default=",".join(COST_PLAN_MODELS))
    p_proj.add_argument("--probe-out", type=int, default=DEFAULT_COST_OUT_CEIL)
    p_proj.add_argument("--pi-out", type=int, default=DEFAULT_COST_OUT_CEIL)
    p_proj.add_argument("--expected-out", type=int, default=DEFAULT_COST_OUT_EXP)
    p_proj.add_argument("--max-spend-usd", type=max_spend_arg, default=DEFAULT_MAX_SPEND_USD)
    p_proj.add_argument("--smokes", type=int, default=2)
    p_proj.add_argument("--json", action="store_true")
    return ap


def main(argv=None):
    args = _build_cli().parse_args(argv)
    try:
        if args.cmd == "status":
            led = SpendLedger(args.budget_file, max_spend_usd=args.max_spend_usd)
            print(json.dumps(led.status()))
            return 0
        if args.cmd == "check":
            led = SpendLedger(args.budget_file, max_spend_usd=args.max_spend_usd)
            est = led.check_allowed(args.model, args.prompt_tokens, args.max_output_tokens, route=args.route)
            print(json.dumps({"allowed": True, "reserve_usd": est, "max_spend_usd": args.max_spend_usd}))
            return 0
        if args.cmd == "reserve":
            led = SpendLedger(args.budget_file, max_spend_usd=args.max_spend_usd)
            res = led.reserve(args.model, args.prompt_tokens, args.max_output_tokens, route=args.route,
                              reservation_id=args.id)
            print(json.dumps(res.__dict__))
            return 0
        if args.cmd == "settle":
            led = SpendLedger(args.budget_file)
            usage = json.loads(args.usage_json, object_pairs_hook=_unique, parse_constant=_invalid_number) if args.usage_json else None
            row = led.settle(args.id, model=args.model, usage=usage, complete=bool(args.complete), status=args.status,
                             route=args.route)
            print(json.dumps(row))
            return 0
        if args.cmd == "project":
            models = [m.strip() for m in args.models.split(",") if m.strip()]
            proj = project_campaign_cost(models=models, probe_out_tokens=args.probe_out, pi_out_tokens=args.pi_out,
                                         expected_out_tokens=args.expected_out, max_spend_usd=args.max_spend_usd,
                                         smokes=args.smokes)
            if args.json:
                print(json.dumps(proj, indent=2))
            else:
                verdict = "WITHIN CAP" if proj["within_cap"] else f"OVER CAP by ${proj['over_cap_usd']:.2f}"
                print(
                    f"campaign projection ({', '.join(proj['models'])}; probe_out={proj['probe_out_tokens']}, "
                    f"pi_out={proj['pi_out_tokens']}, expected_out={proj['expected_out_tokens']}): "
                    f"worst ${proj['worst_case_usd']:.2f} / expected ${proj['expected_usd']:.2f} "
                    f"(smokes ${proj['smokes_worst_usd']:.2f}, ladders ${proj['ladders_worst_usd']:.2f}, "
                    f"windows ${proj['windows_worst_usd']:.2f}; cap ${proj['max_spend_usd']:.2f} -> {verdict})"
                )
            return 0 if proj["within_cap"] else 3
    except (OSError, ValueError, SpendCapError) as exc:
        print(f"spend_cap: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
