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
V3_BASE = PL.V3_BASE
READINGS_API = f"{SITE}{V3_BASE}/readings"

ROUTE_PROVIDER = {"openai-api": "openai", "anthropic-api": "anthropic", "openrouter": "openrouter",
                  "claude-subscription": "claude-subscription", "codex-subscription": "openai-codex"}
PARTS = ("input", "output", "cache_read", "cache_write")
CLAUDE_TTLS = ("5m", "1h")
DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
FACT_KEYS = ("billing_mode", "api", "service_tier", "batch", "region", "cache_hint", "request_option",
             "input_tokens", "at")
REQUEST_OPTIONS = ("caching:auto", "caching:other", "cache:explicit", "cache:implicit")
_INSTANT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?Z$")
_MIN_DAY = dt.date(1, 1, 1)
_SENTINEL_END = 3652060  # date(9999, 12, 31).toordinal() + 1
_ZERO_PROFILE = {"rely_on_s": 0, "retention_s": 0}


class Refused(ValueError):
    """A price the benchmark will not give: unknown, introductory or promotional, or not the same all day."""


# --- API v3 reading evaluator (providers.dev src/core/v3/) ----------------------------------------------------------

def _num(x):
    return PL._num(x)


def _duration_s(text):
    m = re.fullmatch(r"(\d+)\s*([smhd])", str(text or "").strip())
    return int(m.group(1)) * DURATION_UNITS[m.group(2)] if m else None


def is_instant(value):
    """An ISO UTC instant with a real calendar day (src/core/v3/select.ts: isInstant)."""
    if not isinstance(value, str) or not _INSTANT_RE.match(value):
        return False
    try:
        dt.date.fromisoformat(value[:10])
    except ValueError:
        return False
    return True


def _valid_fact(key, value):
    if key == "batch":
        return isinstance(value, bool)
    if key == "input_tokens":
        return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2 ** 53 - 1
    if key == "at":
        return is_instant(value)
    if key == "request_option":
        return value in REQUEST_OPTIONS
    return isinstance(value, str) and value != ""


def normalize_facts(raw):
    """Keep the valid, non-null request facts (src/core/v3/select.ts: normalizeFacts)."""
    if not isinstance(raw, dict):
        return {}
    return {k: raw[k] for k in FACT_KEYS if raw.get(k) is not None and _valid_fact(k, raw[k])}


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
    """Canonical JSON representation (src/core/v3/select.ts: structuralKey)."""
    return json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"))


def instant_key(at):
    """Lexicographic key for ISO UTC instants (src/core/v3/select.ts: instantKey)."""
    whole, _, frac = at[:-1].partition(".")
    if len(whole) == 16:
        whole += ":00"
    return f"{whole}.{frac.rstrip('0')}"


def tests_fact(when, key):
    if key == "input_tokens":
        return "context_tokens_gt" in when
    if key == "at":
        return "date_range" in when or "utc_window" in when
    return key in when


def _matches(when, facts, key):
    if key == "input_tokens":
        return facts["input_tokens"] > when["context_tokens_gt"]
    if key != "at":
        return facts[key] == when[key]
    day = facts["at"][:10]
    dr = when.get("date_range")
    if dr and ((dr.get("from") is not None and day < dr["from"]) or
               (dr.get("until") is not None and day >= dr["until"])):
        return False
    uw = when.get("utc_window")
    if not uw:
        return True
    instant = dt.datetime.fromisoformat(facts["at"].replace("Z", "+00:00"))
    minute = instant.hour * 60 + instant.minute
    return instant.isoweekday() in uw["days"] and uw["start"] <= minute < uw["end"]


def match(when, facts):
    """True, False, or None where a fact the guard tests is missing (src/core/v3/select.ts: match)."""
    missing = False
    for key in FACT_KEYS:
        if not tests_fact(when, key):
            continue
        if key not in facts:
            missing = True
        elif not _matches(when, facts, key):
            return False
    return None if missing else True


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
    span = 7 if has_window else 1      # without a window the weekday never matters: one day per segment is enough
    for i in range(len(days) - 1):
        for ordinal in range(days[i], min(days[i + 1], days[i] + span)):
            d = dt.date.fromordinal(ordinal).isoformat()
            for minute in sorted(minutes):
                hh, mm = divmod(minute, 60)
                yield f"{d}T{hh:02d}:{mm:02d}:00.000Z"


def representatives(key, predicates):
    """One value of `key` per outcome the guards can give (src/core/v3/select.ts: representatives)."""
    if key == "at":
        return _instants(predicates)
    if key == "batch":
        return (False, True)
    if key == "input_tokens":
        return sorted({0} | {w["context_tokens_gt"] + 1 for w in predicates if "context_tokens_gt" in w})
    literals = list(dict.fromkeys(w[key] for w in predicates if key in w))
    if key == "request_option":
        other = next((opt for opt in REQUEST_OPTIONS if opt not in literals), None)
        return literals if other is None else literals + [other]
    other = "_"
    while other in literals:
        other += "_"
    return literals + [other]


def _select_from(table, start, facts, project):
    for i in range(start, len(table)):
        row = table[i]
        when = row.get("when") or {}
        result = match(when, facts)
        if result is False:
            continue
        if result is True:
            return project(row.get("value"))
        key = next(name for name in FACT_KEYS if name not in facts and tests_fact(when, name))
        outcome = None
        signature = None
        for rep in representatives(key, [r.get("when") or {} for r in table[i:]]):
            candidate = _select_from(table, i, {**facts, key: rep}, project)
            sig = structural_key(candidate)
            if signature is not None and sig != signature:
                return None
            outcome = candidate
            signature = sig
        return outcome
    return None


def select_rule(table, facts, project=None):
    """Evaluate a decision table: the first matching rule wins; an omitted fact gives a value only when every outcome
    it could have gives the same (src/core/v3/select.ts: select)."""
    return _select_from(table or [], 0, normalize_facts(facts), project or (lambda v: v))


def price_rule(table, raw_facts, generated_at, project):
    """A pricing decision table, never before the snapshot's own time (src/core/v3/select.ts: price)."""
    facts = normalize_facts(raw_facts)
    if "at" not in facts or instant_key(facts["at"]) < instant_key(generated_at):
        return None
    return _select_from(table or [], 0, facts, project)


def write_price(card, profile_id):
    """Cache-write price for `profile_id` from a text card (src/core/v3/select.ts: writePrice)."""
    writes = card.get("cache_write") if isinstance(card, dict) else None
    if not isinstance(writes, dict) or profile_id is None:
        return None
    if profile_id in writes:
        return _num(writes[profile_id])
    return _num(writes.get("*"))


def expand_cache(cache):
    """A reading's `cache` with v3's shorthands spelled out (src/core/v3/select.ts: expandCache): omitted is unknown;
    `{support: "no"}` is two 0-second profiles; a bare `{support: "yes"}` is one implicit profile; regimes default to
    the short profile; a retention without `default` defaults to the short profile, and `default: null` is a default
    providers.dev does not know (never the short profile)."""
    if not isinstance(cache, dict):
        return {"support": "unknown", "short_profile": None, "long_profile": None, "profiles": {}, "regimes": [],
                "retention_support": "unknown", "retention_default": None, "retention_options": []}
    if cache.get("support") == "no":
        return {"support": "no", "short_profile": "short", "long_profile": "long",
                "profiles": {"short": dict(_ZERO_PROFILE), "long": dict(_ZERO_PROFILE)}, "regimes": [],
                "retention_support": "unsupported", "retention_default": None, "retention_options": []}
    bare_yes = cache.get("support") == "yes" and "profiles" not in cache
    short = "implicit" if bare_yes else cache.get("short_profile")
    out = {
        "support": cache.get("support"),
        "short_profile": short,
        "long_profile": cache.get("long_profile"),
        "profiles": {"implicit": {}} if bare_yes else (cache.get("profiles") or {}),
        "regimes": cache["regimes"] if "regimes" in cache else ([{"when": {}, "value": short}] if short else []),
    }
    retention = cache.get("retention")
    if not isinstance(retention, dict):
        return {**out, "retention_support": "unknown", "retention_default": None, "retention_options": []}
    unstated = "default" in retention and retention["default"] is None
    return {**out, "retention_support": "supported", "retention_default": None if unstated else short,
            "retention_options": retention.get("options") or []}


def _at_pointer(value, pointer):
    cur = value
    for part in pointer.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


def observe_cache_body(provider, reading, facts, body, block=None):
    """Normalize an observed cacheable request/prefix (src/core/v3/wire-facts.ts: observeCacheBody). Alibaba's Qwen 4
    bodies (wire-facts.ts: qwenCache) are not read here: no worked example holds one and the benchmark sends none."""
    if not isinstance(body, dict):
        return {}
    clean = normalize_facts(facts)
    if provider == "vercel":
        ttl = body.get("cache_ttl")
        return {
            "request_option": "caching:auto" if body.get("caching") == "auto" else "caching:other",
            "cache_hint": ttl if isinstance(ttl, str) and ttl != "" else "none",
        }
    if provider == "openai" and clean.get("api") == "responses":
        ttl = _at_pointer(block, "/prompt_cache_breakpoint/ttl")
        if ttl is None:
            ttl = _at_pointer(body, "/prompt_cache_options/ttl")
        return {"cache_hint": ttl if isinstance(ttl, str) and ttl != "" else "none"}
    options = expand_cache(reading.get("cache"))["retention_options"]
    for opt in sorted(options, key=lambda o: len(o.get("settings") or []), reverse=True):
        settings = opt.get("settings") or []
        if not settings or match(opt.get("when") or {}, clean) is not True:
            continue
        if all(s.get("location") == "body"
               and _at_pointer(body if s.get("scope") == "request" else block, s["path"]) == s.get("value")
               for s in settings):
            return {"cache_hint": opt.get("profile") or "none"}
    return {"cache_hint": "none"}


def capture_block_ttls(body):
    """Observe markers in the final Claude request body in wire order (src/core/v3/claude.ts: captureBlockTtls)."""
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
    """Forecast cache_hint or unknown rewrite for a Claude block (src/core/v3/claude.ts: forecastClaudeBlock)."""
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
    """Build an AnsweredAttempt from a Claude response observation (src/core/v3/claude.ts: observeClaudeAnswer)."""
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


def settle_claude_write(provider, reading, facts, generated_at, answer, receipt, total):
    """Value Claude cache-write tokens from an answering attempt receipt (src/core/v3/claude.ts: settleClaudeWrite)."""
    unknown = {"settled_mode": None, "billing": None, "block_ttls": None, "write_tokens": None, "write_usd": None}
    if (answer.get("request_id") != receipt.get("request_id")
            or answer.get("attempt_id") != receipt.get("attempt_id")
            or answer.get("account") != receipt.get("account")
            or answer.get("entry") != receipt.get("entry")
            or receipt.get("entry") != f"{provider}/{reading['model']}"):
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
        if (wt.get(ttl) if wt.get(ttl) is not None else total) == total and (wt.get(other) or 0) == 0:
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
    """Client registration facts of a reading on an optional API (src/core/v3/readings.ts: readingRegistration). The
    effort facts hold only on one of the reading's own APIs; `request` (what the API accepts in a request for the model)
    is read for any API asked, since a listing-only reading has request blocks without `apis`: None where no block is
    published for it."""
    valid = api if api is not None and api in (reading.get("apis") or []) else None
    updates = reading.get("effort_updates")
    return {
        "input_kinds": (reading.get("modalities") or {}).get("input"),
        "effort_levels": reading.get("effort_levels"),
        "effort_default": None if valid is None else reading.get("effort_default"),
        "effort_updates": None if valid is None else (updates[valid] if isinstance(updates, dict)
                                                      and valid in updates else False),
        "request": None if api is None else (reading.get("request") or {}).get(api),
    }


def evaluate_reading(reading, facts, generated_at, client=None, unknown_rewrite=False):
    """Evaluate a v3 Reading against request facts (src/core/v3/readings.ts: evaluateReading)."""
    cache = expand_cache(reading.get("cache"))
    profile_id = None if unknown_rewrite else select_rule(cache["regimes"], facts)
    profile = cache["profiles"].get(profile_id) if profile_id is not None else None
    profile = profile if isinstance(profile, dict) else {}
    price = reading.get("price") or {}
    rates = price.get("text") or []
    apis = reading.get("apis") or []
    api = facts.get("api") if isinstance(facts.get("api"), str) else None  # registration_of checks it
    through = profile.get("through") or {}
    through_client = through[client]["rely_on_s"] if client is not None and client in through else None
    prices = [price_rule(rates, facts, generated_at,
                         lambda card, m=meter: _num(card.get(m)) if isinstance(card, dict) else None)
              for meter in ("input", "output", "cache_read")]
    if unknown_rewrite:
        prices.append(None)
    else:
        prices.append(price_rule(
            rates, facts, generated_at,
            lambda card: (_num((card.get("cache_write") or {}).get("*")) if isinstance(card, dict) else None)
            if profile_id is None else write_price(card, profile_id),
        ))
    reference = price.get("reference")
    limits = reading.get("limits") or {}
    return {
        "access": reading.get("access"),
        "billing": select_rule(price.get("billing") or [], facts),
        "reference": reference,
        "reference_ref": reference.get("ref") if isinstance(reference, dict) and reference.get("status") == "known"
        else None,
        "price": prices,
        "retention_s": profile.get("retention_s"),
        "rely_on_s": through_client if through_client is not None else profile.get("rely_on_s"),
        "recommended_api": apis[0] if apis else None,
        "registration": registration_of(reading, api),
        "limits": {k: (limits.get(k) or {}).get("value") for k in ("input_window", "max_output")},
        "output_kinds": (reading.get("modalities") or {}).get("output"),
        "conditions": price.get("conditions") or [],
        "promotional": price.get("promotional") is True,
    }


# --- API v3 fetching & local snapshot loading (over harness/plan.py) -----------------------------------------------

def _check_generated_at(label, doc, expected):
    snap = doc.get("meta") if isinstance(doc.get("meta"), dict) else doc
    got = snap.get("generated_at") if isinstance(snap, dict) else None
    if expected and got and got != expected:
        raise PL.Inconsistent(f"providers.dev: {label} generated_at is {got}, meta is {expected}")
    return got


def _unwrap_readings(label, doc, provider):
    data = doc.get("data")
    readings = data.get("readings") if isinstance(data, dict) else None
    if not isinstance(readings, list) or data.get("provider") != provider:
        raise PL.SiteDataError(f"providers.dev: {label} is not the readings of {provider}")
    return readings


def fetch_reading(provider, get=PL.fetch_json):
    """Fetch one provider's readings from `/api/v3/meta` and `/api/v3/readings/{provider}`, verified as a single
    snapshot (`contract_version` 3, the same `dataset_version` and `generated_at`). Reads both again once past caches
    with `Cache-Control: no-cache` / `Pragma: no-cache` (never a query parameter) on a mismatch or HTTP 503.
    Returns `(snapshot, readings)`."""
    meta_path = f"{V3_BASE}/meta"
    rpath = f"{V3_BASE}/readings/{urllib.parse.quote(provider, safe='')}"

    def get_checked(path, fresh):
        try:
            return get(path, fresh)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 503:
                raise PL.Inconsistent(f"providers.dev: {path} answered HTTP 503 (snapshot incomplete)") from None
            raise PL.SiteDataError(f"providers.dev: {path} answered HTTP {e.code}") from None

    first = None
    for fresh in (False, True):
        try:
            meta, mhdr = get_checked(meta_path, fresh)
            version = PL.check_snapshot(meta_path, meta, mhdr)
            known = (meta.get("directory") or {}).get("providers")
            if not isinstance(known, list) or provider not in known:
                raise PL.Inconsistent(f"providers.dev: provider {provider!r} is not in {meta_path} directory")
            doc, rhdr = get_checked(rpath, fresh)
            PL.check_snapshot(rpath, doc, rhdr, version)
            generated_at = meta.get("generated_at")
            _check_generated_at(rpath, doc, generated_at)
            return ({"contract_version": PL.CONTRACT_VERSION, "dataset_version": version, "generated_at": generated_at},
                    _unwrap_readings(rpath, doc, provider))
        except PL.Inconsistent as e:
            if fresh:
                raise PL.SiteDataError(
                    f"{e} (still, read again past caches; first: {first}): refusing partial snapshot") from None
            first = e


def load_reading(folder, provider):
    """Read one provider's readings from a local v3 snapshot folder (`data/published/v3`, its parent
    `data/published`, or `dist/data/v3/<generation>`). Stops at once on any snapshot mismatch."""
    root = PL.v3_root(folder)
    rlabel = f"readings/{provider}.json"
    rpath = os.path.join(root, "readings", f"{provider}.json")
    if not os.path.isfile(rpath):
        raise PL.SiteDataError(f"providers.dev: missing {rlabel} in {root}")
    version = generated_at = None
    meta_path = os.path.join(root, "meta.json")
    if os.path.isfile(meta_path):
        meta = PL.load_json_strict(meta_path, "meta.json")
        version = PL.check_snapshot("meta.json", meta)
        generated_at = meta.get("generated_at")
    doc = PL.load_json_strict(rpath, rlabel)
    version = PL.check_snapshot(rlabel, doc, expected_version=version)
    generated_at = _check_generated_at(rlabel, doc, generated_at) or generated_at
    return ({"contract_version": PL.CONTRACT_VERSION, "dataset_version": version, "generated_at": generated_at},
            _unwrap_readings(rlabel, doc, provider))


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
PI_WARM_MAX_AGE_S = 60 * 60    # Pi 1.11.0 CACHE_WARMING_MAX_AGE_MS (streaming safety limit: 60 minutes)
PI_WARM_MAX_IDLE_AGE_S = 30 * 60  # Pi 1.11.0 CACHE_WARMING_MAX_IDLE_AGE_MS (idle safety limit: 30 minutes)
PI_WARM_MIN_SAVINGS_USD = 0.05    # Pi 1.11.0 CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS ($0.05)
PI_WARM_IDLE_PROB = 0.15          # Pi 1.11.0 CACHE_WARMING_IDLE_CONTINUATION_PROBABILITY (15%)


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


def pi_warm_delay_s(ttl_s):
    """Pi 1.11.0's `getCacheWarmingDelayMs` in seconds: 90% of TTL while keeping at least 10 s of margin."""
    if not ttl_s or ttl_s <= 10:
        return None
    return max(1, int(min(ttl_s * 0.9, ttl_s - 10)))


def pi_warm_pays(entry, prompt, write_lifetime_s, at, phase="idle"):
    """Pi 1.11.0's `evaluateCacheWarming`: whether a refresh of `prompt` tokens in `phase` ('idle' or 'streaming')
    meets the `$0.05` minimum expected-savings threshold (`prob * missCost - warmCost >= 0.05`)."""
    if not prompt:
        return False
    write, read = rates_at(entry, prompt, write_lifetime_s, at)
    if read is None:
        return False
    if write is None:
        eff = effective(entry, prompt, at)
        if eff is None or eff[0]["input"] is None:
            return False
        write = eff[0]["input"]
    warm = price_request(entry, {"uncached": 0, "cache_read": prompt, "cache_write": 0, "output": 1},
                         write_lifetime_s, at)
    miss = max(0.0, prompt * (write - read) / 1e6)
    prob = PI_WARM_IDLE_PROB if phase == "idle" else 1.0
    return (prob * miss - warm) >= PI_WARM_MIN_SAVINGS_USD


def pi_warm_times(idle_from, next_at, ttl_s, entry, prompt, write_lifetime_s, at, phase="idle"):
    """When Pi 1.11.0's built-in `CacheWarmer` refreshes between `idle_from` and `next_at`: every
    `pi_warm_delay_s(ttl_s)` until the fixed safety cap (30 min idle, 60 min streaming) when `pi_warm_pays` holds."""
    delay = pi_warm_delay_s(ttl_s)
    if delay is None or not pi_warm_pays(entry, prompt, write_lifetime_s, at, phase=phase):
        return []
    deadline = idle_from + (PI_WARM_MAX_IDLE_AGE_S if phase == "idle" else PI_WARM_MAX_AGE_S)
    out, last = [], idle_from
    while True:
        t = last + delay
        if t > deadline or t >= next_at:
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


def _session(rows, target, ref_lifetime_s, keep_warm_minutes, at, end_ts=None, pi_cache_warming="off",
             pi_warmer_ttl_s=None):
    """One session of one arm, replayed. `target` is {entry, write_lifetime_s, lifetime_s}: the target's entry for
    the session's model, the lifetime the arm's requests write there, and the lifetime in effect for it (None: not
    known). `ref_lifetime_s(row)` is the reference's lifetime in effect for a row; `end_ts` the end of the arm's day
    (its last request's answer), to which the session's last idle time runs. When `pi_warmer_ttl_s` is set (Pi
    1.11.0's catalog `promptCache` TTL — Claude models only), `expected` accounts for Pi's built-in `cacheWarming`
    ('idle' or 'streaming') while `ceiling` keeps the no-Pi-warmer worst-case bound."""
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
        has_client_kw = any(k.get("by") == "client" for k in ref_kw)
        # the extension's rule on the target
        made, made_cost, made_idle = [], 0.0, at_r - start
        if kw_by_rule and pi_idle and prev["kind"] != "compaction":
            P = prompt_of(prev["tokens"])
            made = refresh_times(start, at_r, L, keep_warm_minutes, refresh_limit(e, P, W, at))
            made_cost = len(made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0,
                                         "output": REFRESH_OUTPUT_TOKENS})
            made_idle = at_r - (made[-1] if made else start)
        # Pi 1.11.0's built-in cache warmer (active on Claude models where Pi's catalog has a TTL):
        # idle gaps when pi-cache-keeper is not keeping the gap warm, and streaming gaps while a tool runs.
        pi_made, pi_cost, pi_made_idle = [], 0.0, at_r - start
        pi_active = bool(pi_warmer_ttl_s and prev["kind"] != "compaction" and (
            (pi_idle and not kw_by_rule and pi_cache_warming == "idle")
            or (not pi_idle and pi_cache_warming in ("idle", "streaming"))))
        if pi_active:
            P = prompt_of(prev["tokens"])
            phase = "idle" if pi_idle else "streaming"
            pi_made = pi_warm_times(start, at_r, pi_warmer_ttl_s, e, P, W, at, phase=phase)
            pi_cost = len(pi_made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0, "output": 1})
            pi_made_idle = at_r - (pi_made[-1] if pi_made else start)
        # expected
        if pi_active:
            as_ref = False
            kw_cost, idle, n_kw = pi_cost, pi_made_idle, len(pi_made)
        elif kw_by_rule:
            as_ref = L is not None and L == Lr and not has_client_kw
            kw_cost, idle, n_kw = (ref_cost, ref_idle, len(ref_kw)) if as_ref else (made_cost, made_idle, len(made))
        else:
            as_ref = not has_client_kw
            kw_cost, idle, n_kw = (0.0, at_r - start, 0) if has_client_kw else (ref_cost, ref_idle, len(ref_kw))
        goes_cold = judged and L is not None and idle > L and (
            (Lr is not None and L < Lr) or (bool(ref_kw) and not as_ref))
        e_gap = kw_cost + usd(cold(t) if goes_cold else t)
        # ceiling
        if kw_by_rule:
            c_kw, c_idle, c_n = made_cost, made_idle, len(made)
        else:
            c_kw, c_idle, c_n = (0.0, at_r - start, 0) if has_client_kw else (ref_cost, ref_idle, len(ref_kw))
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
        has_client_kw = any(k.get("by") == "client" for k in ref_kw)
        made_cost, made = 0.0, []
        if kw_by_rule and prev["kind"] != "compaction":
            P = prompt_of(prev["tokens"])
            made = refresh_times(start, end_ts, L, keep_warm_minutes, refresh_limit(e, P, W, at))
            made_cost = len(made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0,
                                         "output": REFRESH_OUTPUT_TOKENS})
        pi_end_active = bool(pi_warmer_ttl_s and not kw_by_rule and pi_cache_warming == "idle"
                             and prev["kind"] != "compaction")
        pi_end_made, pi_end_cost = [], 0.0
        if pi_end_active:
            P = prompt_of(prev["tokens"])
            pi_end_made = pi_warm_times(start, end_ts, pi_warmer_ttl_s, e, P, W, at, phase="idle")
            pi_end_cost = len(pi_end_made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0, "output": 1})
        if pi_end_active:
            e_gap, n_kw = pi_end_cost, len(pi_end_made)
        elif kw_by_rule:
            as_ref = L is not None and L == ref_lifetime_s(prev) and not has_client_kw
            e_gap, n_kw = (ref_cost, len(ref_kw)) if as_ref else (made_cost, len(made))
        else:
            e_gap, n_kw = (0.0, 0) if has_client_kw else (ref_cost, len(ref_kw))
        if kw_by_rule:
            c_gap, c_n = made_cost, len(made)
        else:
            c_gap, c_n = (0.0, 0) if has_client_kw else (ref_cost, len(ref_kw))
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
                               ref_lifetime_s, arm.get("keep_warm_minutes") or 0, first_ts, end_ts,
                               pi_cache_warming=arm.get("pi_cache_warming", "off"),
                               pi_warmer_ttl_s=(arm.get("pi_warmer_ttl_s") or {}).get(role))
            res["expected"] += x
            res["ceiling"] += c
            for k in ("expected", "ceiling"):
                res["refreshes"][k] += n[k]["refreshes"]
                res["cold"][k] += n[k]["cold"]
        out[arm["id"]] = res
    return out
