#!/usr/bin/env python3
"""The working-day benchmark's prices (docs/benchmark/working-day.md, sections 1.3 and 3.4).

List prices come from providers.dev's API v3 (`/api/v3/meta` and `/api/v3/readings/{provider}`) on the run date and
are stored with the run: `snapshot` reads a version-consistent snapshot over `harness/plan.py`'s HTTP discipline
(`Accept-Encoding: gzip`, `Cache-Control: no-cache` / `Pragma: no-cache` on its single retry, no query parameter,
every socket routed through `ports.open_url`). `load_reading` reads the same contract from a local v3 snapshot folder
(`data/published/v3`) without touching the network.

The module implements API v3's reading evaluator (`select_rule`, `price_rule`, `expand_cache`, `evaluate_reading`,
`observe_cache_body`, `forecast_claude_block`, `capture_block_ttls`, `observe_claude_answer`, `settle_claude_write`),
matching providers.dev's `src/core/v3/{select,readings,wire-facts,claude}.ts`. `test/test_workday_price.py` holds it
to every worked example in `test/fixtures/reading-examples.json` (`/api/v3/examples.json`, pinned by SHA-256 in
`harness/reading-examples.pin.json`).

The benchmark prices a request only from rates in effect all day (requirement G0). It refuses an entry whose price is
flagged promotional (`price.promotional`), an active introductory price, a dated change (`date_range` /
`next_change.at`) or time-of-day window (`utc_window`) transition falling inside the run's day or replay window
(`day_refusal`, `reading_day_refusal`), and any request whose price a rule leaves unknown (`price_request`).
"""
import datetime as dt
import json  # noqa: F401
import os
import re  # noqa: F401
import sys
import time  # noqa: F401
import urllib.error
import urllib.parse
from zoneinfo import ZoneInfo  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import plan as PL  # noqa: E402,F401  (as the others marked F401: a name of this module, for its readers)
from workday_replay import (EXPIRY_LEAD_S, PI_WARM_IDLE_PROB, PI_WARM_MAX_AGE_S, PI_WARM_MAX_IDLE_AGE_S,  # noqa: E402
                            PI_WARM_MIN_SAVINGS_USD, REFRESH_OUTPUT_TOKENS, _at, _session, _split, _ts, _ts_of, _write,
                            asked_lifetime, cold, day_bounds_of, day_refusal, effective, in_effect, lifetime_in_effect,
                            pi_warm_delay_s, pi_warm_pays, pi_warm_times, price_request, prompt_of, rates_at,
                            read_reference, refresh_limit, refresh_times, replay, retime, safe_lifetime, warm_lead_s,
                            write_lifetimes)
from workday_v3 import (CLAUDE_TTLS, DURATION_UNITS, FACT_KEYS, PARTS, READINGS_API, REQUEST_OPTIONS,  # noqa: E402
                        ROUTE_PROVIDER, Refused, SITE, V3_BASE, _INSTANT_RE, _MIN_DAY, _SENTINEL_END, _ZERO_PROFILE,
                        _at_pointer, _canonical, _check_generated_at, _duration_s, _instants, _matches, _num,
                        _select_from, _unwrap_readings, _valid_fact, capture_block_ttls, evaluate_reading, expand_cache,
                        fetch_reading, forecast_claude_block, instant_key, is_instant, load_reading, match,
                        normalize_facts, observe_cache_body, observe_claude_answer, price_rule, registration_of,
                        representatives, select_rule, settle_claude_write, structural_key, tests_fact, write_price)


# --- projecting a v3 Reading into the run's price_entry snapshot ----------------------------------------------------

def _iso(s):
    """An ISO time as the run's schema writes it: seconds, Z."""
    if not s:
        return None
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _profile_lifetime_s(pid, profiles):
    if pid in ("*", "implicit"):
        return None
    prof = profiles.get(pid)
    if isinstance(prof, dict) and _num(prof.get("retention_s")) is not None:
        return int(prof["retention_s"])
    return _duration_s(pid)


def _card_to_rates(card, profiles):
    if not isinstance(card, dict):
        return []
    out = []
    for meter in ("input", "cache_read", "output"):
        v = _num(card.get(meter))
        if v is not None:
            out.append({"meter": meter, "lifetime_s": None, "usd_per_million": v})
    writes = card.get("cache_write")
    if isinstance(writes, dict):
        seen = {}
        for pid, raw in writes.items():
            v = _num(raw)
            if v is None:
                continue
            ls = _profile_lifetime_s(pid, profiles)
            if ls not in seen:
                seen[ls] = v
        for ls in sorted(seen, key=lambda x: (-1 if x is None else x)):
            out.append({"meter": "cache_write", "lifetime_s": ls, "usd_per_million": seen[ls]})
    return out


def request_scope(provider, reading):
    """The request facts a run fixes for a reading whatever its size, time or tier: the recommended API (`apis[0]`),
    the plan's own billing on a subscription, and Alibaba's implicit cache."""
    scope = {"batch": False, "region": "global"}
    apis = reading.get("apis") or []
    if apis:
        scope["api"] = apis[0]
    if reading.get("access") == "subscription":
        scope["billing_mode"] = "included"
    if provider in ("alibaba", "alibaba-cn"):
        scope["request_option"] = "cache:implicit"
    return scope


def _tier_facts(scope, tier_value, tokens, at_iso):
    return {**scope, "service_tier": tier_value, "input_tokens": tokens, "at": at_iso}


def _in_scope(when, scope, tier_value):
    probe = {**scope, "service_tier": tier_value}
    return all(when[k] == probe[k] for k in ("billing_mode", "api", "service_tier", "batch", "region", "request_option")
               if k in when and k in probe)


def _extract_schedule_at(text_rows, scope, profiles, tier_value, thresholds, at_iso):
    base_rates = _card_to_rates(select_rule(text_rows, _tier_facts(scope, tier_value, 0, at_iso)), profiles)
    prev_key = structural_key(base_rates)
    tiers = []
    for th in thresholds:
        rates = _card_to_rates(select_rule(text_rows, _tier_facts(scope, tier_value, th + 1, at_iso)), profiles)
        key = structural_key(rates)
        if rates and key != prev_key:
            tiers.append({"input_tokens_above": int(th), "rates": rates})
            prev_key = key
    return base_rates, tiers


def _detect_introductory(text_rows, scope, ref_day):
    """Detect an active introductory price encoded as a `{from: null, until: list_from}` standard-tier rule: before
    `list_from`, input/output are set with no cache prices (or cheaper), while on `list_from` the regular list rates
    take effect."""
    untils = set()
    for row in text_rows:
        when = row.get("when") or {}
        dr = when.get("date_range")
        if not dr or dr.get("from") is not None or not dr.get("until") or not _in_scope(when, scope, "standard"):
            continue
        if ref_day is None or dr["until"] > ref_day:
            untils.add(dr["until"])
    for until in sorted(untils):
        before_day = (dt.date.fromisoformat(until) - dt.timedelta(days=1)).isoformat()
        before = select_rule(text_rows, _tier_facts(scope, "standard", 0, f"{before_day}T00:00:00Z"))
        after = select_rule(text_rows, _tier_facts(scope, "standard", 0, f"{until}T00:00:00Z"))
        if not isinstance(before, dict) or not isinstance(after, dict):
            continue
        b_in, b_out = _num(before.get("input")), _num(before.get("output"))
        a_in, a_out = _num(after.get("input")), _num(after.get("output"))
        b_read = _num(before.get("cache_read"))
        b_writes = {k: _num(v) for k, v in (before.get("cache_write") or {}).items() if _num(v) is not None}
        if (b_in is None and b_out is None) or structural_key(before) == structural_key(after):
            continue
        no_cache_intro = (b_read is None and not b_writes)
        cheaper_intro = ((b_in is not None and a_in is not None and b_in < a_in)
                         or (b_out is not None and a_out is not None and b_out < a_out))
        if no_cache_intro or cheaper_intro:
            return {"list_from": until, "price_in": b_in, "price_out": b_out}
    return None


def _next_change_for_tier(text_rows, scope, profiles, tier_value, thresholds, base_instant, base_rates, base_tiers):
    """Earliest timestamp strictly after `base_instant` where either a `date_range` boundary or a `utc_window`
    transition changes `(rates, tiers)` for `tier_value`."""
    scoped = [r.get("when") or {} for r in text_rows if _in_scope(r.get("when") or {}, scope, tier_value)]
    base_day = base_instant[:10]
    candidates = set()
    window_minutes = set()
    for w in scoped:
        dr = w.get("date_range")
        if dr:
            for bound in (dr.get("from"), dr.get("until")):
                if bound and bound > base_day:
                    candidates.add(f"{bound}T00:00:00Z")
        uw = w.get("utc_window")
        if uw:
            window_minutes.add(uw["start"])
            window_minutes.add(uw["end"] if uw["end"] < 1440 else 0)
    if window_minutes:
        start_day = dt.date.fromisoformat(base_day)
        for offset in range(8):
            d = (start_day + dt.timedelta(days=offset)).isoformat()
            for minute in sorted(window_minutes):
                hh, mm = divmod(minute, 60)
                cand = f"{d}T{hh:02d}:{mm:02d}:00Z"
                if cand > base_instant:
                    candidates.add(cand)
    base_key = structural_key([base_rates, base_tiers])
    for cand in sorted(candidates):
        r_new, t_new = _extract_schedule_at(text_rows, scope, profiles, tier_value, thresholds, cand)
        if structural_key([r_new, t_new]) != base_key:
            return {"at": cand, "rates": r_new,
                    "tiers": t_new if structural_key(t_new) != structural_key(base_tiers) else None}
    return None


def _retention_control(cache, scope):
    """The run's view of a reading's retention control: each option the recommended API can send (its value is the
    profile it selects), and the default (None where providers.dev states none)."""
    if cache["retention_support"] != "supported":
        return None
    profiles = cache["profiles"]
    api = scope.get("api")
    opts = []
    for o in cache["retention_options"]:
        pid = o.get("profile")
        when = o.get("when") or {}
        if not isinstance(pid, str) or any(x["value"] == pid for x in opts) or (
                api and "api" in when and when["api"] != api):
            continue
        kind = "short" if pid == cache["short_profile"] else "long" if pid == cache["long_profile"] else None
        opts.append({"value": pid, "retention_s": _profile_lifetime_s(pid, profiles), "profile": kind})
    return {"options": opts, "default": cache["retention_default"]}


def _resolve_billing(reading, ref):
    price = reading.get("price") or {}
    billing_table = price.get("billing") or []
    reference = price.get("reference") if isinstance(price.get("reference"), dict) else None
    if reading.get("access") == "subscription":
        if select_rule(billing_table, {"service_tier": "standard", "batch": False}) == "per_use":
            return "per_use", None
        if reference and reference.get("status") == "known" and isinstance(reference.get("ref"), str):
            return "reference", reference["ref"]
        if select_rule(billing_table, {"billing_mode": "included", "service_tier": "standard",
                                       "batch": False}) == "per_use":
            return "per_use", None
        raise SystemExit(f"prices: {ref} has no list or reference price on providers.dev: refused")
    if select_rule(billing_table, {"service_tier": "standard", "batch": False}) != "per_use":
        raise SystemExit(f"prices: {ref} has no list price on providers.dev: refused")
    return "per_use", None


def _ref_day_of(reading, generated_at):
    for stamp in (generated_at, (reading.get("price") or {}).get("date")):
        if isinstance(stamp, str) and len(stamp) >= 10:
            return stamp[:10]
    return "1970-01-01"


def _promotional_refusal(ref, reading):
    if (reading.get("price") or {}).get("promotional") is True:
        conditions = "; ".join((reading.get("price") or {}).get("conditions") or [])
        return f"{ref}: its price is promotional ({conditions or 'price.promotional'})"
    return None


def price_entry(provider, reading, generated_at=None):
    """Project one API v3 `Reading` of `provider` into the run's `price_entry` snapshot shape
    (`docs/benchmark/schema/workday-run.schema.json#/$defs/price_entry`). Refuses listing-only rows, readings with no
    list or reference input+output price, and readings whose price is flagged promotional (`price.promotional`)."""
    if not isinstance(reading, dict) or not isinstance(reading.get("model"), str):
        raise SystemExit("prices: expected an API v3 reading object with its model")
    ref = f"{provider}/{reading['model']}"
    if reading.get("listing_only") is True:
        raise SystemExit(f"prices: {ref} is listing-only on providers.dev (no entry): refused")
    promo = _promotional_refusal(ref, reading)
    if promo:
        raise SystemExit(f"prices: {promo}, with no regular list price: refused")
    billing, price_from = _resolve_billing(reading, ref)
    price = reading.get("price") or {}
    text_rows = price.get("text") or []
    if not text_rows and billing == "reference":
        text_rows = (price.get("reference") or {}).get("text") or []
    cache = expand_cache(reading.get("cache"))
    profiles = cache["profiles"]

    def rely_on(pid):
        s = _num((profiles.get(pid) or {}).get("rely_on_s")) if isinstance(pid, str) else None
        return None if s is None else int(s)

    scope = request_scope(provider, reading)
    ref_day = _ref_day_of(reading, generated_at)
    intro = _detect_introductory(text_rows, scope, ref_day)
    base_instant = f"{intro['list_from'] if intro else ref_day}T00:00:00Z"

    def schedule(tier_value):
        thresholds = sorted({int(w["context_tokens_gt"]) for w in (r.get("when") or {} for r in text_rows)
                             if "context_tokens_gt" in w and _in_scope(w, scope, tier_value)})
        rates, tiers = _extract_schedule_at(text_rows, scope, profiles, tier_value, thresholds, base_instant)
        change = _next_change_for_tier(text_rows, scope, profiles, tier_value, thresholds, base_instant, rates, tiers)
        return rates, tiers, change

    rates, tiers, next_change = schedule("standard")
    if not any(r["meter"] == "input" for r in rates) or not any(r["meter"] == "output" for r in rates):
        raise SystemExit(f"prices: {ref} has no list price on providers.dev: refused")
    service_tiers = []
    for st in sorted({w["service_tier"] for w in (r.get("when") or {} for r in text_rows)
                      if isinstance(w.get("service_tier"), str) and w["service_tier"] != "standard"}):
        st_rates, st_tiers, st_change = schedule(st)
        if st_rates or st_tiers or st_change is not None:
            service_tiers.append({"value": st, "rates": st_rates, "tiers": st_tiers, "next_change": st_change})

    return {
        "ref": ref,
        "billing": billing,
        "price_from": price_from,
        "rates": rates,
        "tiers": tiers,
        "next_change": next_change,
        "introductory": intro,
        "service_tiers": service_tiers,
        "retention": _retention_control(cache, scope),
        "cache_short_s": rely_on(cache["short_profile"]),
        "cache_long_s": rely_on(cache["long_profile"]),
    }


def snapshot(route, models, now=None, fetch=None, site_data=None):
    """Read the entries a run will use from `/api/v3/readings/{provider}` (or a local v3 snapshot folder when
    `site_data` is given) and return the run's `prices` block (`docs/benchmark/schema/workday-run.schema.json`).
    Refuses listing-only, unpriced or promotional models, and inconsistent snapshots."""
    provider = ROUTE_PROVIDER.get(route)
    if not provider:
        raise SystemExit(f"prices: route {route}: its entries on providers.dev are not mapped yet")
    if site_data is not None:
        meta, readings = load_reading(site_data, provider)
    else:
        meta, readings = (fetch or fetch_reading)(provider)
    by_model = {r.get("model"): r for r in readings if isinstance(r, dict) and r.get("listing_only") is not True}
    generated_at = _iso(meta.get("generated_at"))
    out = []
    for m in dict.fromkeys(models):
        r = by_model.get(m)
        if not r:
            raise SystemExit(f"prices: providers.dev has no entry {provider}/{m}: refused")
        out.append(price_entry(provider, r, generated_at=generated_at))
    return {
        "source": f"{READINGS_API}/{urllib.parse.quote(provider, safe='')}",
        "dataset_version": meta.get("dataset_version"),
        "generated_at": generated_at,
        "read_at": (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reader": None,
        "entries": out,
    }


def reading_day_refusal(provider, reading, first_ts, last_ts, generated_at=None):
    """Requirement G0 directly over a raw API v3 `Reading`: refuses a price flagged promotional, an active introductory
    price, any `date_range` boundary changing effective rates inside `[first_ts, last_ts]` (standard or service tier),
    or any `utc_window` transition changing standard rates inside `[first_ts, last_ts]`."""
    ref = f"{provider}/{reading.get('model')}"
    promo = _promotional_refusal(ref, reading)
    if promo:
        return f"{promo}: the benchmark does not price it"
    text_rows = (reading.get("price") or {}).get("text") or []
    profiles = expand_cache(reading.get("cache"))["profiles"]
    scope = request_scope(provider, reading)
    first_dt = dt.datetime.fromtimestamp(first_ts, tz=dt.timezone.utc)
    last_dt = dt.datetime.fromtimestamp(last_ts, tz=dt.timezone.utc)
    ref_day = generated_at[:10] if isinstance(generated_at, str) and len(generated_at) >= 10 else first_dt.date().isoformat()
    intro = _detect_introductory(text_rows, scope, ref_day)
    if intro and first_ts < _ts(intro["list_from"]):
        return f"{ref}: an introductory price is in effect until {intro['list_from']}: the benchmark does not price it"

    tiers_to_check = ["standard"] + sorted({
        (r.get("when") or {}).get("service_tier") for r in text_rows
        if isinstance((r.get("when") or {}).get("service_tier"), str)
        and (r.get("when") or {}).get("service_tier") != "standard"
    })
    for tv in tiers_to_check:
        scoped = [r.get("when") or {} for r in text_rows if _in_scope(r.get("when") or {}, scope, tv)]
        thresholds = sorted({int(w["context_tokens_gt"]) for w in scoped if "context_tokens_gt" in w})
        bounds = set()
        for w in scoped:
            dr = w.get("date_range")
            if dr:
                for b in (dr.get("from"), dr.get("until")):
                    if b:
                        b_iso = f"{b}T00:00:00Z"
                        if first_ts <= _ts(b_iso) <= last_ts:
                            bounds.add(b_iso)
        if tv == "standard":
            mins = set()
            for w in scoped:
                uw = w.get("utc_window")
                if uw:
                    mins.add(uw["start"])
                    mins.add(uw["end"] if uw["end"] < 1440 else 0)
            if mins:
                day = first_dt.date()
                while day <= last_dt.date() + dt.timedelta(days=1):
                    for m in sorted(mins):
                        hh, mm = divmod(m, 60)
                        cand = f"{day.isoformat()}T{hh:02d}:{mm:02d}:00Z"
                        if first_ts < _ts(cand) <= last_ts:
                            bounds.add(cand)
                    day += dt.timedelta(days=1)
        for cand in sorted(bounds):
            before_iso = (dt.datetime.fromisoformat(cand.replace("Z", "+00:00"))
                          - dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            r0, t0 = _extract_schedule_at(text_rows, scope, profiles, tv, thresholds, before_iso)
            r1, t1 = _extract_schedule_at(text_rows, scope, profiles, tv, thresholds, cand)
            if structural_key([r0, t0]) != structural_key([r1, t1]):
                return f"{ref}: its price changes at {cand}, inside the run's day: the benchmark does not price it"
    return None
