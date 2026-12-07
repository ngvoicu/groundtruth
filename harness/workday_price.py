#!/usr/bin/env python3
"""The working-day benchmark's prices (docs/benchmark/working-day.md, sections 1.3 and 3.4).

List prices come from providers.dev's API v2 (`/api/v2/meta` and `/api/v2/readings/{provider}`) on the run date and
are stored with the run: `snapshot` reads a version-consistent snapshot via `harness/plan.py`'s HTTP discipline
(`Accept-Encoding: gzip`, `Cache-Control: no-cache` / `Pragma: no-cache` on single retry, zero `?fresh=` query
parameters, every socket routed through `ports.open_url`). `load_reading` reads the same contract from a local v2
snapshot folder (`data/published/v2`) without touching the network.

The module implements the full API v2 decision-table evaluator (`evaluate_reading`, `select_rule`, `price_rule`,
`observe_cache_body`, `forecast_claude_block`, `capture_block_ttls`, `observe_claude_answer`, `settle_claude_write`),
matching providers.dev's `src/core/v2/{rules,pricing,readings,wire-facts,claude}.ts`. `test/test_workday_price.py`
holds it to every worked example in `test/fixtures/reading-examples.json` (`/api/v2/examples.json`, pinned by
SHA-256 in `harness/reading-examples.pin.json`).

The benchmark prices a request only from rates in effect all day (requirement G0). It refuses an entry with an active
introductory or open-ended promotional price, a dated change (`date_range` / `next_change.at`) or time-of-day window
(`utc_window`) transition falling inside the run's day or replay window (`day_refusal`, `reading_day_refusal`), and
any request whose price a rule leaves unknown (`price_request`).
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import plan as PL  # noqa: E402

SITE = PL.SITE
V2_BASE = PL.V2_BASE
META_API = f"{SITE}{V2_BASE}/meta"
ENTRIES_API = f"{SITE}{V2_BASE}/entries"
READINGS_API = f"{SITE}{V2_BASE}/readings"
EXAMPLES_API = f"{SITE}{V2_BASE}/examples.json"

ROUTE_PROVIDER = {"openai-api": "openai", "anthropic-api": "anthropic", "openrouter": "openrouter",
                  "claude-subscription": "claude-subscription", "codex-subscription": "openai-codex"}
PARTS = ("input", "output", "cache_read", "cache_write")
CLAUDE_TTLS = ("5m", "1h")
DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_INSTANT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_STR_FACTS = ("billing_mode", "api", "service_tier", "region", "cache_hint")
_PROMO_CONDITION = re.compile(r"\b(?:introductory|promotional)\b", re.I)
_MIN_DAY = dt.date(1, 1, 1)
_MAX_DAY = dt.date(9999, 12, 31)
_SENTINEL_END = 3652060  # date(9999, 12, 31).toordinal() + 1


class Refused(ValueError):
    """A price the benchmark will not give: unknown, introductory, or not the same all day."""


# --- API v2 decision-table evaluator (providers.dev src/core/v2/) ---------------------------------------------------

def _num(x):
    return PL._num(x)


def _duration_s(text):
    m = re.fullmatch(r"(\d+)\s*([smhd])", str(text or "").strip())
    return int(m.group(1)) * DURATION_UNITS[m.group(2)] if m else None


def _valid_instant(value):
    if not isinstance(value, str) or not _INSTANT_RE.match(value):
        return False
    try:
        dt.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return False
    return True


def normalize_facts(raw):
    """Keep valid, non-null v2 request facts (matching src/core/v2/rules.ts: normalizeFacts)."""
    if not isinstance(raw, dict):
        return {}
    clean = {}
    for key in _STR_FACTS:
        v = raw.get(key)
        if isinstance(v, str) and v != "":
            clean[key] = v
    ro = raw.get("request_option")
    if isinstance(ro, str) and ro in PL._REQUEST_OPTIONS:
        clean["request_option"] = ro
    b = raw.get("batch")
    if isinstance(b, bool):
        clean["batch"] = b
    tok = raw.get("input_tokens")
    if isinstance(tok, int) and not isinstance(tok, bool) and tok >= 0:
        clean["input_tokens"] = tok
    at = raw.get("at")
    if _valid_instant(at):
        clean["at"] = at
    return clean


def _canonical(value):
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, list):
        return [_canonical(x) for x in value]
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in sorted(value.items())}
    return value


def structural_key(value):
    """Canonical JSON representation matching src/core/v2/rules.ts: structuralKey."""
    return json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"))


def instant_key(at):
    """Lexicographic key for ISO UTC instants, matching src/core/v2/rules.ts: instantKey."""
    whole, _, frac = at[:-1].partition(".")
    if len(whole) == 16:
        whole += ":00"
    return f"{whole}.{frac.rstrip('0')}"


def _instants(predicates):
    """Representative UTC instants partitioning all date_range and utc_window guards in `predicates`."""
    boundaries = {_MIN_DAY.toordinal(), _SENTINEL_END}
    minutes = {0}
    has_window = False
    for w in predicates:
        dr = w.get("date_range")
        if dr:
            if dr.get("from"):
                boundaries.add(dt.date.fromisoformat(dr["from"]).toordinal())
            if dr.get("until"):
                boundaries.add(dt.date.fromisoformat(dr["until"]).toordinal())
        uw = w.get("utc_window")
        if uw:
            has_window = True
            minutes.add(uw["start"])
            if uw["end"] < 1440:
                minutes.add(uw["end"])
    days = sorted(boundaries)
    sorted_minutes = sorted(minutes)
    span = 7 if has_window else 1
    for i in range(len(days) - 1):
        lo, hi = days[i], min(days[i + 1], days[i] + span)
        for ordinal in range(lo, hi):
            d = dt.date.fromordinal(ordinal).isoformat()
            for minute in sorted_minutes:
                hh, mm = divmod(minute, 60)
                yield f"{d}T{hh:02d}:{mm:02d}:00.000Z"


def _representatives(key, predicates):
    if key == "at":
        return _instants(predicates)
    return PL._representatives(key, predicates)


def _select_from(table, start, facts, project):
    for i in range(start, len(table)):
        row = table[i]
        when = row.get("when") or {}
        result = PL._match_when(when, facts)
        if result is False:
            continue
        if result is True:
            return project(row.get("value"))
        key = next(name for name in PL._FACT_KEYS if name not in facts and PL._tests_fact(when, name))
        predicates = [r.get("when") or {} for r in table[i:]]
        outcome = None
        signature = None
        for rep in _representatives(key, predicates):
            candidate = _select_from(table, i, {**facts, key: rep}, project)
            sig = structural_key(candidate)
            if signature is not None and sig != signature:
                return None
            outcome = candidate
            signature = sig
        return outcome
    return None


def select_rule(table, facts, project=None):
    """Evaluate a v2 decision table (src/core/v2/rules.ts: select)."""
    fn = (lambda v: v) if project is None else project
    return _select_from(table or [], 0, normalize_facts(facts), fn)


def price_rule(table, raw_facts, generated_at, project):
    """Evaluate a v2 pricing decision table with the pre-snapshot guard (src/core/v2/rules.ts: price)."""
    facts = normalize_facts(raw_facts)
    at = facts.get("at")
    if at is None or not _valid_instant(generated_at) or instant_key(at) < instant_key(generated_at):
        return None
    return _select_from(table or [], 0, facts, project)


def write_price(card, profile_id):
    """Cache-write price for `profile_id` from a v2 text card (src/core/v2/pricing.ts: writePrice)."""
    if not isinstance(card, dict) or profile_id is None:
        return None
    writes = card.get("cache_write")
    if not isinstance(writes, dict):
        return None
    if profile_id in writes:
        return _num(writes[profile_id])
    return _num(writes.get("*"))


def _at_pointer(value, pointer):
    cur = value
    for part in pointer.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


def observe_cache_body(reading, facts, body, block=None):
    """Normalize an observed cacheable request/prefix (src/core/v2/wire-facts.ts: observeCacheBody)."""
    if not isinstance(body, dict):
        return {}
    clean = normalize_facts(facts)
    if reading.get("provider") == "vercel":
        ttl = body.get("cache_ttl")
        return {
            "request_option": "caching:auto" if body.get("caching") == "auto" else "caching:other",
            "cache_hint": ttl if isinstance(ttl, str) and ttl != "" else "none",
        }
    if reading.get("provider") == "openai" and clean.get("api") == "responses":
        ttl = _at_pointer(block, "/prompt_cache_breakpoint/ttl")
        if ttl is None:
            ttl = _at_pointer(body, "/prompt_cache_options/ttl")
        return {"cache_hint": ttl if isinstance(ttl, str) and ttl != "" else "none"}
    options = ((reading.get("controls") or {}).get("cache.retention") or {}).get("options") or []
    ordered = sorted(options, key=lambda o: len(o.get("settings") or []), reverse=True)
    for opt in ordered:
        settings = opt.get("settings") or []
        if not settings or PL._match_when(opt.get("when") or {}, clean) is not True:
            continue
        if all(s.get("location") == "body"
               and _at_pointer(body if s.get("scope") == "request" else block, s["path"]) == s.get("value")
               for s in settings):
            return {"cache_hint": opt.get("value") or "none"}
    return {"cache_hint": "none"}


def capture_block_ttls(body):
    """Observe markers in the final Claude request body in wire order (src/core/v2/claude.ts: captureBlockTtls)."""
    if not isinstance(body, dict):
        return None
    slots = [body]
    for key in ("tools", "system"):
        items = body.get(key)
        if isinstance(items, list):
            slots.extend(items)
    msgs = body.get("messages")
    if isinstance(msgs, list):
        for m in msgs:
            if isinstance(m, dict) and isinstance(m.get("content"), list):
                slots.extend(m["content"])
    out = []
    for slot in slots:
        if not isinstance(slot, dict) or "cache_control" not in slot:
            continue
        marker = slot["cache_control"]
        if not isinstance(marker, dict) or marker.get("type") != "ephemeral":
            out.append(None)
        elif "ttl" in marker:
            ttl = marker["ttl"]
            out.append(ttl if ttl in CLAUDE_TTLS else None)
        else:
            out.append("5m")
    return out


def forecast_claude_block(forecast, block):
    """Forecast cache_hint or unknown rewrite for a Claude block (src/core/v2/claude.ts: forecastClaudeBlock)."""
    ttl = block.get("ttl")
    preserved = block.get("preserved")
    if ttl and preserved:
        return {"cache_hint": ttl, "unknown_rewrite": False}
    adds = forecast.get("adds")
    if not preserved or adds is None:
        return {"unknown_rewrite": True}
    addition = adds.get("cache.retention")
    eligible = block.get("eligible")
    if addition and eligible is None:
        return {"unknown_rewrite": True}
    hint = addition if (addition and eligible) else (block.get("client_default") or "none")
    return {"cache_hint": hint, "unknown_rewrite": False}


def observe_claude_answer(attempt, observation):
    """Build an AnsweredAttempt from a Claude response observation (src/core/v2/claude.ts: observeClaudeAnswer)."""
    def accepts(val):
        return isinstance(val, str) and val.strip().lower() in ("allowed", "allowed_warning")

    billing_mode = None
    if observation.get("credential_attributed"):
        status = observation.get("status")
        if accepts(status):
            billing_mode = "included"
        elif isinstance(status, str) and status.strip().lower() == "rejected" and accepts(observation.get("overage")):
            billing_mode = "usage_credits"
    return {**attempt, "gateway_protocol": 3, "billing_mode": billing_mode,
            "block_ttls": capture_block_ttls(observation.get("body"))}


def settle_claude_write(reading, facts, generated_at, answer, receipt, total):
    """Value Claude cache-write tokens from an answering attempt receipt (src/core/v2/claude.ts: settleClaudeWrite)."""
    unknown = {"settled_mode": None, "billing": None, "block_ttls": None, "write_tokens": None, "write_usd": None}
    ref = f"{reading['provider']}/{reading['model']}"
    if (answer.get("request_id") != receipt.get("request_id")
            or answer.get("attempt_id") != receipt.get("attempt_id")
            or answer.get("account") != receipt.get("account")
            or answer.get("entry") != receipt.get("entry")
            or receipt.get("entry") != ref):
        return unknown
    block_ttls = receipt.get("block_ttls")
    billing_mode = receipt.get("billing_mode")
    actual = {**facts, "api": receipt.get("api"), "billing_mode": billing_mode}
    billing = evaluate_reading(reading, actual, generated_at)["billing"]
    write_tokens = receipt.get("write_tokens")
    if (total is not None and block_ttls and block_ttls[0] is not None
            and all(ttl == block_ttls[0] for ttl in block_ttls)):
        ttl = block_ttls[0]
        other = "1h" if ttl == "5m" else "5m"
        wt = write_tokens or {}
        if (wt.get(ttl) if ttl in wt else total) == total and (wt.get(other) or 0) == 0:
            write_tokens = {"5m": 0, "1h": 0, ttl: total}
    write_usd = None if write_tokens is None else 0.0
    for ttl in CLAUDE_TTLS:
        if write_usd is None:
            break
        count = write_tokens.get(ttl)
        if count == 0:
            continue
        rate = evaluate_reading(reading, {**actual, "cache_hint": ttl}, generated_at)["price"][3]
        if count is None or rate is None:
            write_usd = None
        else:
            write_usd += count * rate / 1_000_000
    return {"settled_mode": billing_mode, "billing": billing, "block_ttls": block_ttls,
            "write_tokens": write_tokens, "write_usd": write_usd}


def registration_of(reading, api):
    """Effective client registration fields for a v2 reading (src/core/v2/entries.ts: registration)."""
    offers = sorted(reading.get("offers") or [],
                    key=lambda o: o["position"] if isinstance(o.get("position"), int)
                    and not isinstance(o.get("position"), bool) else 0)
    provider, model = reading.get("provider"), reading.get("model")
    listing = next((o for o in offers if isinstance(o.get("entry"), dict)
                    and o["entry"].get("provider") == provider and o["entry"].get("model") == model), None)
    if listing is None:
        listing = next((o for o in offers if o.get("id") == model), None)
    apis = reading.get("apis") or {}
    spec = apis.get(api) if isinstance(api, str) and api in apis else None
    reasoning = (listing or {}).get("reasoning") if isinstance(listing, dict) else None
    if spec is not None and spec.get("effort_levels") is not None:
        effort_levels = spec["effort_levels"]
    elif isinstance(reasoning, dict):
        effort_levels = [] if reasoning.get("supported") is False else reasoning.get("levels")
    else:
        effort_levels = None
    modalities = reading.get("modalities") or {}
    return {
        "input_kinds": (listing.get("input_modalities") if isinstance(listing, dict)
                        and listing.get("input_modalities") is not None else modalities.get("input")),
        "effort_levels": effort_levels,
        "effort_default": spec.get("effort_default") if isinstance(spec, dict) else None,
        "effort_updates": spec.get("effort_updates") if isinstance(spec, dict) else None,
    }


def evaluate_reading(reading, facts, generated_at, client=None, unknown_rewrite=False):
    """Evaluate a v2 ModelReading against request facts (src/core/v2/readings.ts: evaluateReading)."""
    cache = reading.get("cache") or {}
    profiles = cache.get("profiles") or {}
    profile_id = None if unknown_rewrite else select_rule(cache.get("regimes") or [], facts)
    profile = profiles.get(profile_id) if profile_id is not None else None
    pricing = reading.get("pricing") or {}
    rates = ((pricing.get("rates") or {}).get("text")) or []
    clean = normalize_facts(facts)
    apis = reading.get("apis") or {}
    api = clean.get("api") if isinstance(clean.get("api"), str) and clean.get("api") in apis else None
    reference = pricing.get("reference")
    prices = [
        price_rule(rates, facts, generated_at,
                   lambda card, m=meter: _num(card.get(m)) if isinstance(card, dict) else None)
        for meter in ("input", "output", "cache_read")
    ]
    if unknown_rewrite:
        prices.append(None)
    else:
        prices.append(price_rule(
            rates, facts, generated_at,
            lambda card: (_num((card.get("cache_write") or {}).get("*")) if isinstance(card, dict) else None)
            if profile_id is None else write_price(card, profile_id),
        ))
    through = (profile.get("through") or {}) if isinstance(profile, dict) else {}
    rely_on_s = (through.get(client) if client is not None and client in through else None)
    if rely_on_s is None and isinstance(profile, dict):
        rely_on_s = profile.get("rely_on_s")
    return {
        "access": reading.get("access"),
        "billing": select_rule(pricing.get("billing") or [], facts),
        "reference": reference,
        "reference_ref": reference.get("ref") if isinstance(reference, dict) else None,
        "price": prices,
        "retention_s": profile.get("retention_s") if isinstance(profile, dict) else None,
        "rely_on_s": rely_on_s,
        "recommended_api": reading.get("recommended_api"),
        "registration": registration_of(reading, api),
        "limits": reading.get("limits"),
        "output_kinds": (reading.get("modalities") or {}).get("output"),
        "withheld": (pricing.get("rates") or {}).get("withheld") or [],
        "conditions": pricing.get("conditions") or [],
    }


# --- API v2 fetching & local snapshot loading (reusing harness/plan.py) ---------------------------------------------

def _check_generated_at(label, doc, expected):
    snap = doc.get("meta") if isinstance(doc.get("meta"), dict) else doc
    got = snap.get("generated_at") if isinstance(snap, dict) else None
    if expected and got and got != expected:
        raise PL.Inconsistent(f"providers.dev: {label} generated_at is {got}, meta is {expected}")
    return got


def _unwrap_readings(label, doc):
    data = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), dict) else doc
    readings = data.get("readings") if isinstance(data, dict) else None
    if not isinstance(readings, list):
        raise PL.SiteDataError(f"providers.dev: {label} is missing its readings list")
    return readings


def fetch_reading(provider, get=PL.fetch_json):
    """Fetch one provider's v2 readings from `/api/v2/meta` and `/api/v2/readings/{provider}`, verified as a single
    snapshot (`contract_version == 2`, matching `dataset_version` and `generated_at`). Retries once past caches with
    `Cache-Control: no-cache` / `Pragma: no-cache` (never a `?fresh=` query param) on mismatch or HTTP 503.
    Returns `(meta, readings)`."""
    encoded = urllib.parse.quote(provider, safe="")
    rpath = f"{V2_BASE}/readings/{encoded}"

    def get_checked(path, fresh, allow_404=False):
        try:
            return get(path, fresh)
        except urllib.error.HTTPError as e:
            e.close()
            if allow_404 and e.code == 404:
                return None, None
            if e.code == 503:
                raise PL.Inconsistent(f"providers.dev: {path} answered HTTP 503 (snapshot incomplete)") from None
            raise PL.SiteDataError(f"providers.dev: {path} answered HTTP {e.code}") from None

    first = None
    for fresh in (False, True):
        try:
            meta, mhdr = get_checked(f"{V2_BASE}/meta", fresh)
            if not isinstance(meta, dict):
                raise PL.SiteDataError("providers.dev: /api/v2/meta is not a JSON object")
            if meta.get("contract_version") != 2:
                raise PL.SiteDataError(
                    f"providers.dev: /api/v2/meta has contract_version {meta.get('contract_version')!r}; expected 2")
            version = PL._check_snapshot("/api/v2/meta", meta, mhdr)
            generated_at = meta.get("generated_at")
            known = ((meta.get("directory") or {}).get("providers"))
            if isinstance(known, list) and provider not in known:
                raise PL.Inconsistent(f"providers.dev: provider {provider!r} is not in /api/v2/meta directory")
            doc, rhdr = get_checked(rpath, fresh, allow_404=True)
            if doc is None:
                if isinstance(known, list) and provider in known:
                    raise PL.Inconsistent(f"providers.dev: {rpath} returned HTTP 404 although listed in /api/v2/meta")
                raise PL.SiteDataError(f"providers.dev: no readings for provider {provider!r} (HTTP 404)")
            PL._check_snapshot(rpath, doc, rhdr, version)
            _check_generated_at(rpath, doc, generated_at)
            snap_meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else meta
            return {
                "contract_version": 2,
                "dataset_version": version or snap_meta.get("dataset_version"),
                "generated_at": generated_at or snap_meta.get("generated_at"),
            }, _unwrap_readings(rpath, doc)
        except PL.Inconsistent as e:
            if fresh:
                raise PL.SiteDataError(
                    f"{e} (still, read again past caches; first: {first}): refusing partial snapshot") from None
            first = e


def load_reading(folder, provider):
    """Read one provider's v2 readings from a local snapshot folder (`data/published/v2`, parent `data/published`, or
    a directory holding `readings/<provider>.json`). Stops immediately on any snapshot mismatch."""
    root = PL._v2_root(folder)
    meta_path = os.path.join(root, "meta.json")
    rlabel = f"readings/{provider}.json"
    rpath = os.path.join(root, "readings", f"{provider}.json")
    if not os.path.isfile(rpath):
        raise PL.SiteDataError(f"providers.dev: missing {rlabel} in {root}")
    meta = None
    version = None
    generated_at = None
    if os.path.isfile(meta_path):
        meta = PL._load_json_strict(meta_path, "meta.json")
        if meta.get("contract_version") != 2:
            raise PL.SiteDataError(
                f"providers.dev: meta.json has contract_version {meta.get('contract_version')!r}; expected 2")
        version = PL._check_snapshot("meta.json", meta)
        generated_at = meta.get("generated_at")
    doc = PL._load_json_strict(rpath, rlabel)
    snap = doc.get("meta") if isinstance(doc, dict) and isinstance(doc.get("meta"), dict) else {}
    if snap.get("contract_version") != 2:
        raise PL.SiteDataError(
            f"providers.dev: {rlabel} has contract_version {snap.get('contract_version')!r}; expected 2")
    version = PL._check_snapshot(rlabel, doc, expected_version=version)
    generated_at = _check_generated_at(rlabel, doc, generated_at) or generated_at
    return {
        "contract_version": 2,
        "dataset_version": version,
        "generated_at": generated_at,
    }, _unwrap_readings(rlabel, doc)


# --- projecting a v2 ModelReading into the run's price_entry snapshot -----------------------------------------------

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


def _tier_base_facts(reading, tier_value, tokens, at_iso):
    facts = {"service_tier": tier_value, "batch": False, "region": "global", "input_tokens": tokens, "at": at_iso}
    rec = reading.get("recommended_api")
    if isinstance(rec, str) and rec:
        facts["api"] = rec
    if reading.get("access") == "subscription":
        facts["billing_mode"] = "included"
    if reading.get("provider") in ("alibaba", "alibaba-cn"):
        facts["request_option"] = "cache:implicit"
    return facts


def _tier_matches_scope(when, reading, tier_value):
    probe = {"service_tier": tier_value, "batch": False, "region": "global"}
    rec = reading.get("recommended_api")
    if isinstance(rec, str) and rec:
        probe["api"] = rec
    if reading.get("access") == "subscription":
        probe["billing_mode"] = "included"
    if reading.get("provider") in ("alibaba", "alibaba-cn"):
        probe["request_option"] = "cache:implicit"
    for key in ("billing_mode", "api", "service_tier", "batch", "region", "request_option"):
        if key in when and key in probe and when[key] != probe[key]:
            return False
    return True


def _extract_schedule_at(text_rows, reading, profiles, tier_value, thresholds, at_iso):
    base_card = select_rule(text_rows, _tier_base_facts(reading, tier_value, 0, at_iso))
    base_rates = _card_to_rates(base_card, profiles)
    prev_key = structural_key(base_rates)
    tiers = []
    for th in thresholds:
        card = select_rule(text_rows, _tier_base_facts(reading, tier_value, th + 1, at_iso))
        rates = _card_to_rates(card, profiles)
        key = structural_key(rates)
        if rates and key != prev_key:
            tiers.append({"input_tokens_above": int(th), "rates": rates})
            prev_key = key
    return base_rates, tiers


def _detect_introductory(text_rows, reading, ref_day):
    """Detect an active introductory price encoded as a `{from: null, until: list_from}` standard-tier rule
    (providers.dev `src/core/v2/pricing.ts: compileRates` lines 227-238): before `list_from`, input/output are set
    with no cache prices, while on `list_from` regular list rates take effect."""
    untils = set()
    for row in text_rows:
        when = row.get("when") or {}
        dr = when.get("date_range")
        if not dr or dr.get("from") is not None or not dr.get("until"):
            continue
        if not _tier_matches_scope(when, reading, "standard"):
            continue
        if ref_day is None or dr["until"] > ref_day:
            untils.add(dr["until"])
    for until in sorted(untils):
        before_day = (dt.date.fromisoformat(until) - dt.timedelta(days=1)).isoformat()
        before = select_rule(text_rows, _tier_base_facts(reading, "standard", 0, f"{before_day}T00:00:00Z"))
        after = select_rule(text_rows, _tier_base_facts(reading, "standard", 0, f"{until}T00:00:00Z"))
        if not isinstance(before, dict) or not isinstance(after, dict):
            continue
        b_in, b_out = _num(before.get("input")), _num(before.get("output"))
        a_in, a_out = _num(after.get("input")), _num(after.get("output"))
        b_read = _num(before.get("cache_read"))
        b_writes = {k: _num(v) for k, v in (before.get("cache_write") or {}).items() if _num(v) is not None}
        if b_in is None and b_out is None:
            continue
        if structural_key(before) == structural_key(after):
            continue
        no_cache_intro = (b_read is None and not b_writes)
        cheaper_intro = ((b_in is not None and a_in is not None and b_in < a_in)
                         or (b_out is not None and a_out is not None and b_out < a_out))
        if no_cache_intro or cheaper_intro:
            return {"list_from": until, "price_in": b_in, "price_out": b_out}
    return None


def _next_change_for_tier(text_rows, reading, profiles, tier_value, thresholds, base_instant, base_rates, base_tiers):
    """Earliest timestamp strictly after `base_instant` where either a `date_range` boundary or a `utc_window`
    transition changes `(rates, tiers)` for `tier_value`."""
    scoped = [r.get("when") or {} for r in text_rows if _tier_matches_scope(r.get("when") or {}, reading, tier_value)]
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
            if uw["end"] < 1440:
                window_minutes.add(uw["end"])
            else:
                window_minutes.add(0)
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
        r_new, t_new = _extract_schedule_at(text_rows, reading, profiles, tier_value, thresholds, cand)
        if structural_key([r_new, t_new]) != base_key:
            return {"at": cand, "rates": r_new,
                    "tiers": t_new if structural_key(t_new) != structural_key(base_tiers) else None}
    return None


def _promotional_condition(reading):
    for cond in (reading.get("pricing") or {}).get("conditions") or []:
        if isinstance(cond, str) and _PROMO_CONDITION.search(cond):
            return cond
    return None


def _retention_control(reading, profiles, short_id, long_id):
    ctrl = ((reading.get("controls") or {}).get("cache.retention"))
    if not isinstance(ctrl, dict):
        return None
    raw_opts = ctrl.get("options")
    if ctrl.get("support") != "supported" and not raw_opts:
        return None
    rec_api = reading.get("recommended_api")
    facts = {"api": rec_api} if isinstance(rec_api, str) and rec_api else {}
    opts = []
    seen = set()
    for prefer_api in ((True, False) if rec_api else (False,)):
        for o in raw_opts or []:
            val = o.get("value")
            if not isinstance(val, str) or val in seen:
                continue
            w = o.get("when") or {}
            if prefer_api and "api" in w and w["api"] != rec_api:
                continue
            if not prefer_api and rec_api and "api" in w and w["api"] != rec_api:
                continue
            seen.add(val)
            pid = o.get("profile") or val
            kind = "short" if pid == short_id else "long" if pid == long_id else None
            opts.append({"value": val, "retention_s": _profile_lifetime_s(pid, profiles), "profile": kind})
    default_val = select_rule(ctrl.get("default") or [], facts)
    if default_val is not None:
        default_val = str(default_val)
    if not opts and default_val is None and ctrl.get("support") != "supported":
        return None
    return {"options": opts, "default": default_val}


def _resolve_billing(reading, ref):
    pricing = reading.get("pricing") or {}
    billing_table = pricing.get("billing") or []
    is_sub = reading.get("access") == "subscription"
    reference = pricing.get("reference") if isinstance(pricing.get("reference"), dict) else None
    if is_sub:
        own_billing = select_rule(billing_table, {"service_tier": "standard", "batch": False})
        if own_billing == "per_use":
            return "per_use", None
        inc_billing = select_rule(billing_table, {"billing_mode": "included", "service_tier": "standard",
                                                  "batch": False})
        if reference and reference.get("status") == "known" and isinstance(reference.get("ref"), str):
            return "reference", reference["ref"]
        if inc_billing == "per_use":
            return "per_use", None
        raise SystemExit(f"prices: {ref} has no list or reference price on providers.dev: refused")
    b = select_rule(billing_table, {"service_tier": "standard", "batch": False})
    if b != "per_use":
        raise SystemExit(f"prices: {ref} has no list price on providers.dev: refused")
    return "per_use", None


def _ref_day_of(reading, generated_at):
    if isinstance(generated_at, str) and len(generated_at) >= 10:
        return generated_at[:10]
    stamp_date = ((reading.get("pricing") or {}).get("stamp") or {}).get("date")
    if isinstance(stamp_date, str) and len(stamp_date) >= 10:
        return stamp_date[:10]
    return "1970-01-01"


def price_entry(reading, generated_at=None):
    """Project one API v2 `ModelReading` (`entry: true`) into the run's `price_entry` snapshot shape
    (`docs/benchmark/schema/workday-run.schema.json#/$defs/price_entry`). Refuses listing-only entries, entries with
    no list/reference input+output price, and entries carrying an open-ended promotional/introductory condition."""
    if not isinstance(reading, dict) or "provider" not in reading or "model" not in reading:
        raise SystemExit("prices: expected an API v2 provider reading object with provider and model")
    ref = f"{reading['provider']}/{reading['model']}"
    if reading.get("entry") is False:
        raise SystemExit(f"prices: {ref} is listing-only on providers.dev (no entry): refused")
    promo = _promotional_condition(reading)
    if promo:
        raise SystemExit(f"prices: {ref}: introductory/promotional price with no regular list price ({promo}): refused")
    billing, price_from = _resolve_billing(reading, ref)
    pricing = reading.get("pricing") or {}
    text_rows = ((pricing.get("rates") or {}).get("text")) or []
    if not text_rows and billing == "reference":
        ref_obj = pricing.get("reference") or {}
        text_rows = ((ref_obj.get("rates") or {}).get("text")) or []
    cache = reading.get("cache") or {}
    profiles = cache.get("profiles") or {}
    short_id = cache.get("short_profile")
    long_id = cache.get("long_profile")
    cache_short_s = _num((profiles.get(short_id) or {}).get("rely_on_s")) if isinstance(short_id, str) else None
    cache_long_s = _num((profiles.get(long_id) or {}).get("rely_on_s")) if isinstance(long_id, str) else None
    if cache_short_s is not None:
        cache_short_s = int(cache_short_s)
    if cache_long_s is not None:
        cache_long_s = int(cache_long_s)

    ref_day = _ref_day_of(reading, generated_at)
    intro = _detect_introductory(text_rows, reading, ref_day)
    base_day = intro["list_from"] if intro else ref_day
    base_instant = f"{base_day}T00:00:00Z"

    def thresholds_for(tier_value):
        return sorted({int(w["context_tokens_gt"]) for r in text_rows
                       for w in (r.get("when") or {},)
                       if "context_tokens_gt" in w and _tier_matches_scope(w, reading, tier_value)})

    std_thresholds = thresholds_for("standard")
    rates, tiers = _extract_schedule_at(text_rows, reading, profiles, "standard", std_thresholds, base_instant)
    if not any(r["meter"] == "input" for r in rates) or not any(r["meter"] == "output" for r in rates):
        raise SystemExit(f"prices: {ref} has no list price on providers.dev: refused")
    next_change = _next_change_for_tier(text_rows, reading, profiles, "standard", std_thresholds,
                                        base_instant, rates, tiers)

    other_tiers = sorted({(r.get("when") or {}).get("service_tier") for r in text_rows
                          if isinstance((r.get("when") or {}).get("service_tier"), str)
                          and (r.get("when") or {}).get("service_tier") != "standard"})
    service_tiers = []
    for st in other_tiers:
        st_th = thresholds_for(st)
        st_rates, st_tiers = _extract_schedule_at(text_rows, reading, profiles, st, st_th, base_instant)
        st_change = _next_change_for_tier(text_rows, reading, profiles, st, st_th, base_instant, st_rates, st_tiers)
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
        "retention": _retention_control(reading, profiles, short_id, long_id),
        "cache_short_s": cache_short_s,
        "cache_long_s": cache_long_s,
    }


def snapshot(route, models, now=None, fetch=None, site_data=None):
    """Read the entries a run will use from `/api/v2/readings/{provider}` (or a local v2 snapshot folder when
    `site_data` is given) and return the run's `prices` block (`docs/benchmark/schema/workday-run.schema.json`).
    Refuses listing-only models, unpriced models, or inconsistent snapshots."""
    provider = ROUTE_PROVIDER.get(route)
    if not provider:
        raise SystemExit(f"prices: route {route}: its entries on providers.dev are not mapped yet")
    if site_data is not None:
        meta, readings = load_reading(site_data, provider)
    else:
        meta, readings = (fetch or fetch_reading)(provider)
    by_model = {r.get("model"): r for r in readings if isinstance(r, dict) and r.get("entry") is True}
    generated_at = _iso((meta or {}).get("generated_at"))
    out = []
    for m in dict.fromkeys(models):
        r = by_model.get(m)
        if not r:
            raise SystemExit(f"prices: providers.dev has no entry {provider}/{m}: refused")
        out.append(price_entry(r, generated_at=generated_at))
    read_at = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    encoded = urllib.parse.quote(provider, safe="")
    return {
        "source": f"{READINGS_API}/{encoded}",
        "dataset_version": (meta or {}).get("dataset_version"),
        "generated_at": generated_at,
        "read_at": read_at,
        "reader": None,
        "entries": out,
    }


def reading_day_refusal(reading, first_ts, last_ts, generated_at=None):
    """Requirement G0 directly over a raw API v2 `ModelReading`: refuses an active introductory price, an open-ended
    promotional condition, any `date_range` boundary changing effective rates inside `[first_ts, last_ts]` (standard
    or service tier), or any `utc_window` transition changing standard rates inside `[first_ts, last_ts]`."""
    ref = f"{reading.get('provider')}/{reading.get('model')}"
    promo = _promotional_condition(reading)
    if promo:
        return f"{ref}: an introductory/promotional price is in effect ({promo}): the benchmark does not price it"
    text_rows = (((reading.get("pricing") or {}).get("rates") or {}).get("text")) or []
    profiles = ((reading.get("cache") or {}).get("profiles")) or {}
    first_dt = dt.datetime.fromtimestamp(first_ts, tz=dt.timezone.utc)
    last_dt = dt.datetime.fromtimestamp(last_ts, tz=dt.timezone.utc)
    ref_day = generated_at[:10] if isinstance(generated_at, str) and len(generated_at) >= 10 else first_dt.date().isoformat()
    intro = _detect_introductory(text_rows, reading, ref_day)
    if intro and first_ts < _ts(intro["list_from"]):
        return f"{ref}: an introductory price is in effect until {intro['list_from']}: the benchmark does not price it"

    tiers_to_check = ["standard"] + sorted({
        (r.get("when") or {}).get("service_tier") for r in text_rows
        if isinstance((r.get("when") or {}).get("service_tier"), str)
        and (r.get("when") or {}).get("service_tier") != "standard"
    })
    for tv in tiers_to_check:
        scoped = [r.get("when") or {} for r in text_rows if _tier_matches_scope(r.get("when") or {}, reading, tv)]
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
            r0, t0 = _extract_schedule_at(text_rows, reading, profiles, tv, thresholds, before_iso)
            r1, t1 = _extract_schedule_at(text_rows, reading, profiles, tv, thresholds, cand)
            if structural_key([r0, t0]) != structural_key([r1, t1]):
                return f"{ref}: its price changes at {cand}, inside the run's day: the benchmark does not price it"
    return None


# --- pricing over the run's stored price_entry snapshot -------------------------------------------------------------

def _ts(s):
    if isinstance(s, (int, float)):
        return float(s)
    if len(s) == 10:
        s += "T00:00:00Z"
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def asked_lifetime(entry, value):
    """The lifetime value a request carries (else the control's default) and what the control says it is:
    (value, selected, retention_s, profile). No value: the short profile. A value no option names selects nothing."""
    ret = entry.get("retention")
    if value is None and ret:
        value = ret["default"]
    if value is None:
        return None, True, None, "short"
    option = next((o for o in (ret or {}).get("options") or [] if o["value"] == value), None)
    if option is None:
        return value, False, None, None
    profile = option["profile"] if option["profile"] in ("short", "long") else None
    return value, True, option["retention_s"], profile


def _write(writes, unkeyed, asked_known, retention_s):
    """Cache-write price among rates keyed by lifetime and one keyed by none."""
    if not asked_known:
        if unkeyed is not None:
            return unkeyed
        return writes[min(writes)] if writes else None
    if retention_s is not None and retention_s in writes:
        return writes[retention_s]
    return unkeyed if not writes else None


def _split(rates):
    base = {m: next((r["usd_per_million"] for r in rates if r["meter"] == m and r["lifetime_s"] is None), None)
            for m in PARTS}
    writes = {r["lifetime_s"]: r["usd_per_million"] for r in rates
              if r["meter"] == "cache_write" and r["lifetime_s"] is not None}
    return base, writes


def effective(entry, input_tokens, at, service_tier=None):
    """The rates in effect for a request over a stored `price_entry` snapshot, before the write's lifetime is chosen:
    (parts, writes keyed by lifetime in seconds, the write keyed by none, is_intro). None where unknown."""
    intro = entry.get("introductory")
    if intro and _ts(at) < _ts(intro["list_from"]):
        if service_tier is not None or any(input_tokens > t["input_tokens_above"] for t in entry.get("tiers") or []):
            return None
        return {"input": intro["price_in"], "output": intro["price_out"], "cache_read": None}, {}, None, True
    if service_tier is not None and service_tier != "standard":
        tier = next((s for s in entry.get("service_tiers") or [] if s["value"] == service_tier), None)
        if tier is None:
            return None
        rates, tiers, change = tier["rates"], tier["tiers"], tier["next_change"]
    else:
        rates, tiers, change = entry["rates"], entry.get("tiers") or [], entry.get("next_change")
    if change and _ts(at) >= _ts(change["at"]):
        rates = change["rates"]
        if change.get("tiers") is not None:
            tiers = change["tiers"]
    base, writes = _split(rates)
    parts = {m: base[m] for m in ("input", "output", "cache_read")}
    unkeyed = base["cache_write"]
    for t in sorted(tiers, key=lambda t: t["input_tokens_above"]):
        if not input_tokens > t["input_tokens_above"]:
            break
        tb, tw = _split(t["rates"])
        for m in ("input", "output", "cache_read"):
            if tb[m] is not None:
                parts[m] = tb[m]
        if tw or tb["cache_write"] is not None:
            writes, unkeyed = tw, tb["cache_write"]
    return parts, writes, unkeyed, False


def in_effect(entry, situation):
    """Effective price per million (`{input, output, cache_read, cache_write}`, None where unknown) and safe lifetime
    from a stored `price_entry` snapshot, for `{input_tokens, lifetime, service_tier, at}`."""
    value, selected, retention_s, profile = asked_lifetime(entry, situation.get("lifetime"))
    if selected and profile is not None:
        lifetime_s = entry["cache_short_s"] if profile == "short" else entry["cache_long_s"]
    else:
        lifetime_s = None
    if entry["billing"] not in ("per_use", "reference"):
        return dict.fromkeys(PARTS), lifetime_s
    eff = effective(entry, situation["input_tokens"], situation["at"], situation.get("service_tier"))
    if eff is None:
        return dict.fromkeys(PARTS), lifetime_s
    parts, writes, unkeyed, intro = eff
    write = None if intro or not selected else _write(writes, unkeyed, value is not None, retention_s)
    return dict(parts, cache_write=write), lifetime_s


def write_lifetimes(entry):
    """The cache-write lifetimes the entry prices, shortest first."""
    return sorted({r["lifetime_s"] for r in entry["rates"] if r["meter"] == "cache_write" and r["lifetime_s"]})


def safe_lifetime(entry, write_lifetime_s):
    """The safe lifetime (`rely_on_s`) to rely on for a lifetime written: the profile of the control's option with
    those seconds; where the snapshot holds no control, the shortest lifetime the entry prices is the short profile."""
    options = (entry.get("retention") or {}).get("options") or []
    option = next((o for o in options if o["retention_s"] == write_lifetime_s and write_lifetime_s is not None), None)
    if option and option["profile"] in ("short", "long"):
        return entry["cache_short_s"] if option["profile"] == "short" else entry["cache_long_s"]
    levels = write_lifetimes(entry)
    if write_lifetime_s is None or not levels or write_lifetime_s <= levels[0]:
        return entry["cache_short_s"]
    return entry["cache_long_s"]


def lifetime_in_effect(entry, asked, reported):
    """The lifetime of a request, from what the answer reported writing, else what the request carried, else the
    entry's default; with where it came from (answer, request, default). None where none is known."""
    if reported:
        written = [s for s, n in reported.items() if n]
        if written:
            return max(written), "answer"
        return min(reported), "answer"
    if asked is not None:
        return asked, "request"
    _, _, seconds, _ = asked_lifetime(entry, None)
    if seconds is not None:
        return seconds, "default"
    levels = write_lifetimes(entry)
    return (levels[0], "default") if levels else (None, "default")


def day_bounds_of(ts, timezone):
    """Local calendar day bounds `[midnight, next_midnight]` around POSIX timestamp `ts` in `timezone`."""
    tz = ZoneInfo(timezone)
    day = dt.datetime.fromtimestamp(ts, tz=tz).date()
    start = dt.datetime(day.year, day.month, day.day, tzinfo=tz)
    return start.timestamp(), (start + dt.timedelta(days=1)).timestamp()


def day_refusal(entry, first_ts, last_ts):
    """Requirement G0: why the benchmark will not price `entry` for a run spanning `[first_ts, last_ts]`: an
    introductory price in effect during the run, or a dated/time-window price change falling inside it. None when
    the rates in the snapshot hold throughout."""
    intro = entry.get("introductory")
    if intro and first_ts < _ts(intro["list_from"]):
        return (f"{entry['ref']}: an introductory price is in effect until {intro['list_from']}: "
                "the benchmark does not price it")
    changes = [entry.get("next_change")] + [s.get("next_change") for s in entry.get("service_tiers") or []]
    for c in changes:
        if c and first_ts <= _ts(c["at"]) <= last_ts:
            return f"{entry['ref']}: its price changes at {c['at']}, inside the run's day: the benchmark does not price it"
    return None


def price_request(entry, tokens, write_lifetime_s, at=None, write_split=None, service_tier=None):
    """One request's dollars from a stored `price_entry` snapshot: input-size tier (cached tokens included), active
    date rules, cache-write rate of `write_lifetime_s` (or per-bucket `write_split`), and optional `service_tier`.
    Raises `Refused` for an introductory price in effect, a dated change already taken effect, or an unknown rate."""
    when = at if at is not None else dt.datetime.now(dt.timezone.utc).isoformat()
    intro = entry.get("introductory")
    if intro and _ts(when) < _ts(intro["list_from"]):
        raise Refused(f"{entry['ref']}: an introductory price is in effect at {when}: not priced")
    if service_tier is not None and service_tier != "standard":
        tier_obj = next((s for s in entry.get("service_tiers") or [] if s["value"] == service_tier), None)
        if tier_obj is None:
            raise Refused(f"{entry['ref']}: no {service_tier} service tier price: not priced")
        change = tier_obj.get("next_change")
    else:
        change = entry.get("next_change")
    if change and _ts(when) >= _ts(change["at"]):
        raise Refused(f"{entry['ref']}: its price changed at {change['at']}, before this request: read the prices again")
    if entry["billing"] not in ("per_use", "reference"):
        raise Refused(f"{entry['ref']}: billing {entry['billing']}: no price")
    prompt = tokens["uncached"] + tokens["cache_read"] + tokens["cache_write"]
    eff = effective(entry, prompt, when, service_tier=service_tier)
    if eff is None:
        raise Refused(f"{entry['ref']}: price unknown for this request: not priced")
    parts, writes, unkeyed, _ = eff
    items = [("input", tokens["uncached"], parts["input"]), ("cache_read", tokens["cache_read"], parts["cache_read"]),
             ("output", tokens["output"], parts["output"])]
    if write_split and sum(write_split.values()) == tokens["cache_write"]:
        items += [("cache_write", n, _write(writes, unkeyed, True, int(s))) for s, n in sorted(write_split.items())]
    else:
        items.append(("cache_write", tokens["cache_write"], _write(writes, unkeyed, write_lifetime_s is not None,
                                                                   write_lifetime_s)))
    usd = 0.0
    for meter, n, rate in items:
        if not n:
            continue
        if rate is None:
            raise Refused(f"{entry['ref']}: no {meter} price for this request (lifetime {write_lifetime_s}): not priced")
        usd += n * rate
    return usd / 1e6


def rates_at(entry, input_tokens, write_lifetime_s, at=None, service_tier=None):
    """The write and read price per million for a request's size and lifetime: what a miss cost is reckoned by."""
    when = at if at is not None else dt.datetime.now(dt.timezone.utc).isoformat()
    eff = effective(entry, input_tokens, when, service_tier=service_tier)
    if eff is None:
        return None, None
    parts, writes, unkeyed, _ = eff
    return _write(writes, unkeyed, write_lifetime_s is not None, write_lifetime_s), parts["cache_read"]


# --- the dry run's price: the reference run replayed (section 3.4) -------------------------------------------------

EXPIRY_LEAD_S = 20             # pi-cache-keeper's EXPIRY_LEAD_MS: it compacts before expiry this long before it
REFRESH_OUTPUT_TOKENS = 16     # what run 1's refreshes answered (a one-token cap that some APIs raise)


def _at(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def prompt_of(tokens):
    return tokens["uncached"] + tokens["cache_read"] + tokens["cache_write"]


def cold(tokens):
    """A request that came back to a cold cache: all of its prompt is written and nothing is read."""
    return dict(tokens, cache_read=0, cache_write=tokens["cache_read"] + tokens["cache_write"])


def warm_lead_s(lifetime_s):
    """pi-cache-keeper's `warmLeadMs`: how long before expiry it refreshes, 5% of the lifetime and at least 25 s."""
    return max(EXPIRY_LEAD_S + 5, int(lifetime_s * 1000 * 0.05) / 1000)


def refresh_limit(entry, prompt, write_lifetime_s, at):
    """pi-cache-keeper's `warmBudget`: the refreshes one idle period may send, fixed at its start, as many as one cache
    miss pays for: the miss (the prompt at the write price less the read price, at the rates of its size) over one
    refresh (the prompt read, one token out). 0 where a price it needs is unknown or a miss pays for none."""
    write, read = rates_at(entry, prompt, write_lifetime_s, at)
    if not prompt or write is None or read is None:
        return 0
    refresh = price_request(entry, {"uncached": 0, "cache_read": prompt, "cache_write": 0, "output": 1},
                            write_lifetime_s, at)
    miss = max(0.0, prompt * (write - read) / 1e6)
    return int(miss // refresh) if refresh > 0 and miss > refresh else 0


def refresh_times(idle_from, next_at, lifetime_s, keep_warm_minutes, limit):
    """When pi-cache-keeper refreshes in an idle period that starts at `idle_from` (the last answer) and ends at
    `next_at` (the next request): each `warm_lead_s` before the cache expires, the cache counted from the last send,
    while the period's limit allows and while the cache would expire inside `keep_warm_minutes` of the period's start
    (`wantsWarm`). Its own rule, so the count follows the target's lifetime and prices, not run 1's times."""
    if not lifetime_s or keep_warm_minutes <= 0 or limit < 1:
        return []
    every = lifetime_s - warm_lead_s(lifetime_s)
    out, last = [], idle_from
    while len(out) < limit and last + lifetime_s < idle_from + keep_warm_minutes * 60:
        t = last + every
        if t >= next_at:
            break
        out.append(t)
        last = t
    return out


def read_reference(run_dir):
    """A reference run as the replay reads it: its run.json (route, models, scenario, prices) and each arm's rows of
    requests.jsonl, in order of sending."""
    with open(os.path.join(run_dir, "run.json")) as f:
        run = json.load(f)
    arms = {}
    for a in run["arms"]:
        path = os.path.join(run_dir, a["id"], "requests.jsonl")
        if os.path.exists(path):
            with open(path) as f:
                rows = [json.loads(line) for line in f if line.strip()]
            arms[a["id"]] = sorted(rows, key=lambda r: _at(r["at"]))
    return {"run": run["id"], "scenario": run["scenario"], "models": run["models"], "prices": run["prices"],
            "arms": arms}


def retime(rows, steps, start_ts):
    """The reference's rows of another scenario of its major (a smoke day): the rows of each of `steps` (the scenario's
    steps, in order), moved to the step's own time from `start_ts`, or to when the session's previous step settled if
    that is later. The rows of the idle time (refreshes, a compaction before expiry) are left out: the replay makes
    its own. A step the reference lacks is one request of the session's last prompt written cold, marked `made`."""
    by_step = {}
    for r in rows:
        if r["step"] is not None:
            by_step.setdefault(r["step"], []).append(r)
    out, settled, last_prompt = [], {}, {}
    for st in steps:
        sess = st["session"]
        when = max(start_ts + st["at_min"] * 60, settled.get(sess, 0))
        mine = [r for r in by_step.get(st["id"], []) if r["session"] == sess]
        if not mine:
            t = {"uncached": 0, "cache_read": 0, "cache_write": last_prompt.get(sess, 0), "output": 1000}
            mine = [{"at": when, "done": when + 30, "session": sess, "step": st["id"], "kind": "work", "trigger": None,
                     "tokens": t, "outcome": "miss", "made": True}]
            shift = 0
        else:
            shift = when - _at(mine[0]["at"])
        for r in mine:
            r = dict(r)
            if not r.get("made"):
                r["at"], r["done"] = _at(r["at"]) + shift, _at(r["done"]) + shift
            if out and not [x for x in out if x["session"] == sess]:
                r["outcome"] = "first"
            out.append(r)
            settled[sess] = r["done"]
            last_prompt[sess] = prompt_of(r["tokens"])
    firsts = set()
    for r in out:      # each session's first row is its first, whatever the reference's was
        if r["session"] not in firsts:
            r["outcome"] = "first"
            firsts.add(r["session"])
    return out


def _ts_of(t):
    return t if isinstance(t, (int, float)) else _at(t)


def _session(rows, target, ref_lifetime_s, keep_warm_minutes, at, end_ts=None):
    """One session of one arm, replayed. `target` is {entry, write_lifetime_s, lifetime_s}: the target's entry for
    the session's model, the lifetime the arm's requests write there, and the lifetime in effect for it (None: not
    known). `ref_lifetime_s(row)` is the reference's lifetime in effect for a row; `end_ts` the end of the arm's day
    (its last request's answer), to which the session's last idle time runs."""
    e, W, L = target["entry"], target["write_lifetime_s"], target["lifetime_s"]

    def usd(tokens):
        return price_request(e, tokens, W, at)

    kw_by_rule = keep_warm_minutes > 0
    exp = ceil = 0.0
    counts = {"expected": {"refreshes": 0, "cold": 0}, "ceiling": {"refreshes": 0, "cold": 0}}
    prev, ref_kw = None, []
    for r in rows:
        if r["kind"] == "keep-warm":
            ref_kw.append(r)
            continue
        t, Lr = r["tokens"], ref_lifetime_s(r)
        if prev is None:
            cost = usd(t)
            exp, ceil = exp + cost, ceil + cost
            prev, ref_kw = r, []
            continue
        start, at_r = _ts_of(prev["done"]), _ts_of(r["at"])
        pi_idle = prev["step"] is None or r["step"] is None or prev["step"] != r["step"]
        by_rule = r["kind"] == "compaction" and r.get("trigger") == "expiry"
        judged = r.get("outcome") not in ("first", "not_reported") and not by_rule
        # the reference's own gap: its refreshes, and the idle time after the last of them
        ref_cost = sum(usd(k["tokens"]) for k in ref_kw)
        ref_idle = at_r - (_ts_of(ref_kw[-1]["done"]) if ref_kw else start)
        # the extension's rule on the target
        made, made_cost, made_idle = [], 0.0, at_r - start
        if kw_by_rule and pi_idle and prev["kind"] != "compaction":
            P = prompt_of(prev["tokens"])
            made = refresh_times(start, at_r, L, keep_warm_minutes, refresh_limit(e, P, W, at))
            made_cost = len(made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0,
                                         "output": REFRESH_OUTPUT_TOKENS})
            made_idle = at_r - (made[-1] if made else start)
        # expected
        as_ref = not kw_by_rule or (L is not None and L == Lr)
        kw_cost, idle, n_kw = (ref_cost, ref_idle, len(ref_kw)) if as_ref else (made_cost, made_idle, len(made))
        goes_cold = judged and L is not None and Lr is not None and L < Lr and idle > L
        e_gap = kw_cost + usd(cold(t) if goes_cold else t)
        # ceiling
        c_kw, c_idle, c_n = (made_cost, made_idle, len(made)) if kw_by_rule else (ref_cost, ref_idle, len(ref_kw))
        c_cold = judged and (L is None or c_idle > L)
        c_gap = c_kw + usd(cold(t) if c_cold else t)
        exp += e_gap
        ceil += max(e_gap, c_gap)
        counts["expected"]["refreshes"] += n_kw
        missed = r.get("outcome") == "miss"
        reads = t["cache_read"] > 0      # a request that read nothing (a rewrite) costs the same cold
        e_cold, c_cold = int(missed or (goes_cold and reads)), int(missed or (c_cold and reads))
        counts["expected"]["cold"] += e_cold
        counts["ceiling"]["refreshes"] += c_n if c_gap >= e_gap else n_kw
        counts["ceiling"]["cold"] += c_cold if c_gap >= e_gap else e_cold
        prev, ref_kw = r, []
    # the session's last idle time, to the end of the arm's day: its refreshes, and nothing after them
    if prev is not None and end_ts is not None:
        start = _ts_of(prev["done"])
        ref_cost = sum(usd(k["tokens"]) for k in ref_kw)
        made_cost, made = 0.0, []
        if kw_by_rule and prev["kind"] != "compaction":
            P = prompt_of(prev["tokens"])
            made = refresh_times(start, end_ts, L, keep_warm_minutes, refresh_limit(e, P, W, at))
            made_cost = len(made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0,
                                         "output": REFRESH_OUTPUT_TOKENS})
        as_ref = not kw_by_rule or (L is not None and L == ref_lifetime_s(prev))
        e_gap, n_kw = (ref_cost, len(ref_kw)) if as_ref else (made_cost, len(made))
        c_gap, c_n = (made_cost, len(made)) if kw_by_rule else (ref_cost, len(ref_kw))
        exp += e_gap
        ceil += max(e_gap, c_gap)
        counts["expected"]["refreshes"] += n_kw
        counts["ceiling"]["refreshes"] += c_n if c_gap >= e_gap else n_kw
    return exp, ceil, counts


def replay(reference, arms, entries, at=None, rows_of=None, end_at=None):
    """The dry run's price (section 3.4): each arm's reference requests walked in order per session (`_session`) and
    priced from the snapshot by section 1.3's rules, each request at the rates of its own size. Enforces G0
    (`day_refusal`) across the full run window `[first_ts, last_ts]` before pricing any arm."""
    ref_entries = {x["ref"]: x for x in reference["prices"]["entries"]}
    role_of = {"main": "main", "side": "side"}

    def ref_lifetime_s(r):
        e = ref_entries.get(r.get("entry"))
        if e is None:
            return None
        return safe_lifetime(e, r.get("write_lifetime_s"))

    prepared = []
    span_s = 0.0
    for arm in arms:
        rows = reference["arms"].get(arm["as"])
        if rows is None:
            raise SystemExit(f"replay: the reference run {reference['run']} has no arm {arm['as']}")
        # retime (a smoke day) keeps the rows of its steps only, and a compaction is no step's
        unknown = 0 if rows_of else sum(1 for r in rows if not r.get("tokens"))
        rows = [r for r in rows if r.get("tokens")]
        if rows_of:
            rows = rows_of(rows)
        if rows:
            lo = min(_ts_of(r["at"]) for r in rows)
            hi = max(_ts_of(r["done"]) for r in rows)
            span_s = max(span_s, hi - lo)
        prepared.append((arm, rows, unknown))

    first_ts = time.time() if at is None else _ts(at)
    last_ts = _ts(end_at) if end_at is not None else first_ts + span_s
    seen_refs = set()
    for e in entries.values():
        if e["ref"] in seen_refs:
            continue
        seen_refs.add(e["ref"])
        why = day_refusal(e, first_ts, last_ts)
        if why:
            raise Refused(why)

    out = {}
    for arm, rows, unknown in prepared:
        res = {"expected": 0.0, "ceiling": 0.0, "as": arm["as"], "marked": arm.get("marked"), "lifetime_s": {},
               "write_lifetime_s": {}, "refreshes": {"expected": 0, "ceiling": 0}, "cold": {"expected": 0, "ceiling": 0},
               "unknown": unknown}
        end_ts = max(_ts_of(r["done"]) for r in rows)
        for sess in dict.fromkeys(r["session"] for r in rows):
            role = role_of.get(sess, "main")
            e = entries[role]
            W = arm["write_lifetime_s"][role]
            L = safe_lifetime(e, W)
            res["lifetime_s"][sess], res["write_lifetime_s"][sess] = L, W
            x, c, n = _session([r for r in rows if r["session"] == sess],
                               {"entry": e, "write_lifetime_s": W, "lifetime_s": L},
                               ref_lifetime_s, arm.get("keep_warm_minutes") or 0, first_ts, end_ts)
            res["expected"] += x
            res["ceiling"] += c
            for k in ("expected", "ceiling"):
                res["refreshes"][k] += n[k]["refreshes"]
                res["cold"][k] += n[k]["cold"]
        out[arm["id"]] = res
    return out
