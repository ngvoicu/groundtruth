"""providers.dev's API v3 as the working day reads it: the reading evaluator, matching providers.dev's
`src/core/v3/{select,readings,wire-facts,claude}.ts`, and a reading fetched, or loaded from a local v3 snapshot folder.
harness/workday_price.py prices entries with it."""
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse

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
