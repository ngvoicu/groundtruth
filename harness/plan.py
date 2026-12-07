#!/usr/bin/env python3
"""What a weekly Monday night measures, and in what order (docs/weekly-night.md; Provimux's design
`.github/provimux/design/model-lists.md`, section 9.2, with the owner's decisions of 2026-11-22 over it).

    python3 harness/plan.py --date 2026-11-30 --site-data <providers.dev v2 data folder>   # the plan, printed
    python3 harness/plan.py --date 2026-11-30 --site-data <folder> --json                  # as JSON
    python3 harness/plan.py --date 2026-11-30 --site-data <folder> --write-values          # plan/values.json

Nothing is sent: the plan reads files (observed.json, plan/values.json, listed.json, the nights' result folders and
a copy of providers.dev's public dataset). harness/weekly.py reads providers.dev's dataset itself, from the site.

A **value** is one quantity of one model on one route: its cache lifetime (`cache`), its input window (`window`), its
output limit (`output`). The owner's rules of 2026-11-26: only models released in the **31 days before the night**,
and of those only the values **no source gives yet**. Every value offered on a route the night drives is in exactly
one state:

  new             planned: inside the window, a method for it, and no source gives it (providers.dev states no
                  documented value for it, from models.dev or the provider's own documentation; Pi's catalog states
                  none; we have not measured it)
  -  given        a source gives it: providers.dev's documented value (models.dev, or the provider's documentation as
                  providers.dev records it) or Pi's catalog (as providers.dev publishes it): never measured
  -  measured     we measured it already (our own source): never measured again
  -  unsteady     three measurements or more, no two agree: never measured again, and an ask (a decision)
  -  waiting      a measurement of it is in a night still waiting for its audit or its publication
  -  no method    the harness has no method for it on this route (named, never left out without a word)
  -  too old      released more than 31 days before the night: never measured
  -  no release date  no release date is known for the model: never measured, and PLAN.md and the morning report
                  name the model, so that nobody takes it for measured

The release date: providers.dev's entry on the route (`release_date`); else, for a login's own id, the `released` of
its row in the login's listing on providers.dev; else the release date of the lab's own model it names, when exactly
one is known (the lab's own entry, else the lab's listing row, else any entry naming that canonical model). The day
a model was first listed or discovered is not a release date: it orders the new ones (first seen since the last
night first), it never puts a model in the window. Cost is never a reason to leave a value out (the owner,
2026-11-26): an API-key value's worst case is worked out for the record (the night's estimate), never compared with
any cap.

The order of the new values: the models first seen since the last night first; then the newest release first; then
logins in the vendor's own list order and API keys cheapest first; then the id. The same inputs give the same plan.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import ports  # noqa: E402,F401  (urllib follows no redirect to 8317 or 8787: ports.guard_urllib)

# The routes a weekly night drives: two logins through their vendors' own clients, three API keys straight.
ROUTES = {
    "codex-subscription": {"kind": "login", "part": "codex", "client": "codex-cli", "provider": "openai-codex",
                           "label": "ChatGPT plan through Codex CLI"},
    "devin": {"kind": "login", "part": "devin", "client": "devin-cli", "provider": "devin",
              "label": "Devin subscription through the Devin CLI"},
    "openrouter": {"kind": "api_key", "part": "keys", "client": "direct", "provider": "openrouter",
                   "label": "OpenRouter key, straight"},
    "openai-api": {"kind": "api_key", "part": "keys", "client": "direct", "provider": "openai",
                   "label": "OpenAI key, straight"},
    "anthropic-api": {"kind": "api_key", "part": "keys", "client": "direct", "provider": "anthropic",
                      "label": "Anthropic key, straight"},
}
LOGIN_ROUTES = tuple(r for r, d in ROUTES.items() if d["kind"] == "login")
KEY_ROUTES = tuple(r for r, d in ROUTES.items() if d["kind"] == "api_key")
LOGIN_PROVIDERS = tuple(ROUTES[r]["provider"] for r in LOGIN_ROUTES)
PROVIDER_ROUTE = {d["provider"]: r for r, d in ROUTES.items()}
QUANTITIES = ("cache", "window", "output")
# Where the harness has a method (design 9.2): cache lifetimes on every route the night drives; windows on API-key
# routes (one request that should be refused); no window through the own clients yet; no output limit anywhere.
NO_METHOD = {("window", "login"): "no method yet: no window through the own clients (docs/own-clients.md 4.4)",
             ("output", "login"): "no method yet: the output limit is not measured",
             ("output", "api_key"): "no method yet: the output limit is not measured"}
# The clients whose runs count for a route (observed.json's client kinds): on an API key, only direct requests; on a
# login, direct requests and the vendor's own client. A proxy's runs (Provimux) are parity checks, never routine:
# they do not make a value measured.
COUNTING = {"api_key": ("direct",), "login": ("direct", "own_client")}
HARNESS_ROUTE = {"codex": "codex-subscription", "devin": "devin"}
EFFORT_SUFFIX = re.compile(r"-(?:none|minimal|low|medium|high|xhigh|max)$")

NEW, GIVEN, MEASURED, UNSTEADY = "new", "given by a source", "measured already", "unsteady"
WAITING, NO_METHOD_STATE, TOO_OLD, UNDATED = "waiting for its audit", "no method yet", "too old", "no release date"
PLANNED = (NEW,)
STATES = PLANNED + (GIVEN, MEASURED, UNSTEADY, WAITING, NO_METHOD_STATE, TOO_OLD, UNDATED)
WINDOW_DAYS = 31  # the owner, 2026-11-26: models released in the 31 days before the night
# Two window measurements agree within this share (a bracket's two ends, a count's rounding).
WINDOW_TOLERANCE = 0.01


def window_start(day):
    """The first day of the window of the night of `day` (a date): WINDOW_DAYS before it. A model released on that
    day or later is inside; the night's own date is the only clock (never today's)."""
    return day - dt.timedelta(days=WINDOW_DAYS)


def parse_day(s):
    try:
        return dt.date.fromisoformat(s[:10]) if isinstance(s, str) and len(s) >= 10 else None
    except ValueError:
        return None


def base_id(model):
    """A login's model id without the client's effort suffix (Devin's `-low`, `-none`)."""
    return EFFORT_SUFFIX.sub("", model)


def norm(model):
    """A model id compared across a login and a lab: lower case, dots as dashes, no effort suffix."""
    return base_id(model.lower()).replace(".", "-").replace("_", "-")


# --- providers.dev's v2 dataset -------------------------------------------------------------------------------------

V2_BASE = "/api/v2"
V2_PAGE_LIMIT = 200
_REQUEST_OPTIONS = ("caching:auto", "caching:other", "cache:explicit", "cache:implicit")
_FACT_KEYS = ("billing_mode", "api", "service_tier", "batch", "region", "cache_hint", "request_option",
              "input_tokens", "at")


def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _tests_fact(when, key):
    if key == "input_tokens":
        return "context_tokens_gt" in when
    if key == "at":
        return "date_range" in when or "utc_window" in when
    return key in when


def _match_fact(when, facts, key):
    if key == "input_tokens":
        return facts["input_tokens"] > when["context_tokens_gt"]
    if key != "at":
        return facts[key] == when[key]
    at = facts["at"]
    day = at[:10]
    dr = when.get("date_range")
    if dr and ((dr.get("from") is not None and day < dr["from"]) or
               (dr.get("until") is not None and day >= dr["until"])):
        return False
    uw = when.get("utc_window")
    if not uw:
        return True
    instant = dt.datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    minute = instant.hour * 60 + instant.minute
    return instant.isoweekday() in uw["days"] and uw["start"] <= minute < uw["end"]


def _match_when(when, facts):
    missing = False
    for key in _FACT_KEYS:
        if not _tests_fact(when, key):
            continue
        if key not in facts:
            missing = True
        elif not _match_fact(when, facts, key):
            return False
    return None if missing else True


def _representatives(key, predicates):
    if key == "batch":
        return (False, True)
    if key == "input_tokens":
        return sorted({0} | {w["context_tokens_gt"] + 1 for w in predicates if "context_tokens_gt" in w})
    literals = []
    seen = set()
    for w in predicates:
        if key in w and w[key] not in seen:
            seen.add(w[key])
            literals.append(w[key])
    if key == "request_option":
        other = next((opt for opt in _REQUEST_OPTIONS if opt not in seen), None)
        return literals if other is None else literals + [other]
    other = "_"
    while other in seen:
        other += "_"
    return literals + [other]


def _select_from(table, start, facts, project):
    """Evaluate a v2 decision table as providers.dev's src/core/v2/rules.ts does: first matching rule wins; an
    omitted fact yields a value only when every representative branch produces the same projected value."""
    for i in range(start, len(table)):
        row = table[i]
        when = row.get("when") or {}
        result = _match_when(when, facts)
        if result is False:
            continue
        if result is True:
            return project(row.get("value"))
        key = next(name for name in _FACT_KEYS if name not in facts and _tests_fact(when, name))
        if key == "at":
            return None
        predicates = [r.get("when") or {} for r in table[i:]]
        outcome = None
        have = False
        for rep in _representatives(key, predicates):
            candidate = _select_from(table, i, {**facts, key: rep}, project)
            if have and ((type(candidate) is bool) != (type(outcome) is bool) or candidate != outcome):
                return None
            outcome = candidate
            have = True
        return outcome
    return None


def _base_facts(reading, generated_at=None):
    """Default request facts matching providers.dev's v2 EntrySummary projection (src/core/v2/entries.ts)."""
    facts = {"service_tier": "standard", "batch": False, "input_tokens": 0, "region": "global", "cache_hint": "none"}
    if isinstance(generated_at, str) and generated_at:
        facts["at"] = generated_at
    rec = reading.get("recommended_api")
    if isinstance(rec, str) and rec:
        facts["api"] = rec
    if reading.get("access") == "subscription":
        facts["billing_mode"] = "included"
    if reading.get("provider") in ("alibaba", "alibaba-cn"):
        facts["request_option"] = "cache:implicit"
    return facts


def _write_price(card, profile):
    """Short-profile cache-write price from a v2 text rate card (src/core/v2/pricing.ts: writePrice)."""
    if not isinstance(card, dict):
        return None
    writes = card.get("cache_write")
    if not isinstance(writes, dict):
        return None
    if profile is not None and profile in writes:
        return _num(writes[profile])
    return _num(writes.get("*"))


def summarize_entry(row, reading=None, generated_at=None):
    """What the plan needs of one providers.dev v2 entry: its summary (`row`, from `/api/v2/entries` or `index.json`)
    and, for the night's own providers, its reading (`reading`, `entry: true` from `/api/v2/readings/{provider}`,
    carrying cache profiles, pi.dev comparisons, and full text pricing rules including cache-write rates)."""
    if reading is None:
        limits = row.get("limits") or {}
        price = row.get("price") or {}
        return {
            "provider": row["provider"], "model": row["model"], "type": row.get("type"),
            "release_date": row.get("release_date"), "canonical_id": row.get("canonical_id"),
            "price_in": _num(price.get("input")), "price_out": _num(price.get("output")), "price_write": None,
            "context": _num(limits.get("context")), "input": _num(limits.get("input_cap")),
            "cache": {"documented": None, "status": None, "pi": None, "pi_standing": None},
            "window": {"documented": None, "status": None, "pi": None, "pi_standing": None},
            "output": {"documented": _num(limits.get("max_output")), "status": None, "pi": None, "pi_standing": None,
                       "unavailable": True},
        }
    limits = reading.get("limits") or {}
    cache = reading.get("cache") or {}
    short_id = cache.get("short_profile")
    short_prof = (cache.get("profiles") or {}).get(short_id) if isinstance(short_id, str) else None
    cdoc = (short_prof or {}).get("documented") or {}
    wdoc = ((reading.get("comparison") or {}).get("input_window")) or {}
    rates = (((reading.get("pricing") or {}).get("rates") or {}).get("text")) or []
    facts = _base_facts(reading, generated_at)
    price_in = _select_from(rates, 0, facts, lambda c: _num(c.get("input")) if isinstance(c, dict) else None)
    price_out = _select_from(rates, 0, facts, lambda c: _num(c.get("output")) if isinstance(c, dict) else None)
    price_write = _select_from(rates, 0, facts, lambda c: _write_price(c, short_id))
    return {
        "provider": reading["provider"], "model": reading["model"], "type": reading.get("type"),
        "release_date": reading.get("release_date"), "canonical_id": reading.get("canonical_id"),
        "price_in": price_in, "price_out": price_out, "price_write": price_write,
        "context": _num(limits.get("context")), "input": _num(limits.get("input_cap")),
        "cache": {"documented": _num(cdoc.get("documented")), "status": cdoc.get("status"),
                  "pi": _num(cdoc.get("pi")), "pi_standing": cdoc.get("pi_standing")},
        "window": {"documented": _num(wdoc.get("documented")), "status": wdoc.get("status"),
                   "pi": _num(wdoc.get("pi")), "pi_standing": wdoc.get("pi_standing")},
        "output": {"documented": _num(limits.get("max_output")), "status": None, "pi": None, "pi_standing": None,
                   "unavailable": True},
    }


def _check_snapshot(label, doc, header=None, expected_version=None):
    """Verify contract_version == 2 and snapshot dataset_version agreement between body, header, and meta."""
    if not isinstance(doc, dict):
        raise SiteDataError(f"providers.dev: {label} is not a JSON object")
    snap = doc.get("meta") if isinstance(doc.get("meta"), dict) else doc
    cv = snap.get("contract_version")
    if cv is not None and cv != 2:
        raise SiteDataError(f"providers.dev: {label} has contract_version {cv!r}; expected 2")
    body_ver = snap.get("dataset_version")
    if body_ver and header and body_ver != header:
        raise Inconsistent(f"providers.dev: {label} body is of dataset {body_ver}, header of {header}")
    got = body_ver or header
    if expected_version and got and got != expected_version:
        raise Inconsistent(f"providers.dev: {label} is of dataset {got}, meta of {expected_version}")
    return got


def _v2_root(folder):
    """Resolve a published v2 snapshot folder (`data/published/v2`, parent `data/published`, or
    `dist/data/v2/<generation>` containing `readings/`)."""
    if (not os.path.isfile(os.path.join(folder, "meta.json"))
            and not os.path.isdir(os.path.join(folder, "readings"))
            and os.path.isdir(os.path.join(folder, "v2"))):
        return os.path.join(folder, "v2")
    return folder


def _load_json_strict(path, label):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise SiteDataError(f"providers.dev: could not read {label}: {e}") from None


def load_site(folder):
    """providers.dev's v2 dataset from a local copy of its published snapshot folder (`data/published/v2` with
    `meta.json`, optional `index.json`, and `readings/<provider>.json`; parent `data/published`; or
    `dist/data/v2/<generation>` containing `readings/*.json`). Read once: any missing model or skewed file fails at
    once with SiteDataError."""
    root = _v2_root(folder)
    meta_path = os.path.join(root, "meta.json")
    readings_dir = os.path.join(root, "readings")
    if os.path.isfile(meta_path):
        meta = _load_json_strict(meta_path, "meta.json")
        if meta.get("contract_version") != 2:
            raise SiteDataError(f"providers.dev: meta.json has contract_version {meta.get('contract_version')!r}; "
                                "expected 2")
        version = _check_snapshot("meta.json", meta)
        summaries = None
        index_path = os.path.join(root, "index.json")
        if os.path.isfile(index_path):
            index = _load_json_strict(index_path, "index.json")
            _check_snapshot("index.json", index, expected_version=version)
            summaries = index.get("entries")
            if not isinstance(summaries, list):
                raise SiteDataError("providers.dev: index.json is missing its entries list")

        def read_local(provider):
            label = f"readings/{provider}.json"
            doc = _load_json_strict(os.path.join(readings_dir, f"{provider}.json"), label)
            _check_snapshot(label, doc, expected_version=version)
            return doc
        return site_from(meta, summaries, read_local)

    if os.path.isdir(readings_dir):
        files = sorted(glob.glob(os.path.join(readings_dir, "*.json")))
        if not files:
            raise SiteDataError(f"providers.dev: {readings_dir} holds no readings/*.json files")
        docs = {}
        version = None
        generated_at = None
        for path in files:
            name = os.path.basename(path)
            provider = name[:-len(".json")]
            label = f"readings/{name}"
            doc = _load_json_strict(path, label)
            snap = doc.get("meta") if isinstance(doc, dict) and isinstance(doc.get("meta"), dict) else {}
            if snap.get("contract_version") != 2:
                raise SiteDataError(f"providers.dev: {label} has contract_version {snap.get('contract_version')!r}; "
                                    "expected 2")
            got = _check_snapshot(label, doc, expected_version=version)
            if version is None:
                version = got
                generated_at = snap.get("generated_at")
            docs[provider] = doc
        meta = {"contract_version": 2, "dataset_version": version, "generated_at": generated_at,
                "directory": {"providers": sorted(docs)}}
        return site_from(meta, None, docs.get)

    raise SiteDataError(f"providers.dev: {folder} is not a v2 snapshot folder (expected meta.json or readings/)")


# --- reading providers.dev itself -----------------------------------------------------------------------------------

SITE = "https://providers.dev"


class SiteDataError(SystemExit):
    """providers.dev's data could not be read whole and consistent: the plan stops rather than go on with part of it."""


class Inconsistent(SiteDataError):
    """Meta, entries, and a provider reading disagree: a model is missing, an asset is temporarily unavailable, or two
    responses belong to different dataset versions. Read again once past caches (read_site); a copy on disk stops at
    once."""


def decode_body(data, encoding=None):
    """An answer's bytes as sent: gzip (said by Content-Encoding, or recognized by its magic bytes) is inflated, a plain
    answer passes as it is. JSON never starts with the gzip magic, so the sniffing can't mistake one for the other."""
    encoding = (encoding or "").strip().lower()
    if encoding in ("gzip", "x-gzip") or data[:2] == b"\x1f\x8b":
        import gzip
        return gzip.decompress(data)
    if encoding not in ("", "identity"):
        raise SiteDataError(f"providers.dev answered with Content-Encoding {encoding!r}; groundtruth asked for gzip")
    return data


def fetch_json(path, fresh=False, base=SITE, urlopen=None):
    """(document, X-Dataset-Version or None) of one providers.dev `/api/v2/*` endpoint. Asks for gzip (urllib alone
    sends `Accept-Encoding: identity`) and reads a plain answer the same. `fresh`: sends `Cache-Control: no-cache` and
    `Pragma: no-cache` without adding a query parameter (`/api/v2/*` rejects unknown query parameters with HTTP 400)."""
    import urllib.request
    url = base + path
    headers = {"User-Agent": "groundtruth", "Accept-Encoding": "gzip"}
    if fresh:
        headers.update({"Cache-Control": "no-cache", "Pragma": "no-cache"})
    req = urllib.request.Request(url, headers=headers)
    with (urlopen or ports.open_url)(req, timeout=120) as r:
        data = r.read()
        encoding = r.headers.get("Content-Encoding")
        version = r.headers.get("X-Dataset-Version")
    return json.loads(decode_body(data, encoding)), version


def read_site(read_meta, read_entries, read_reading):
    """site_from over providers.dev `/api/v2/*`, never on part of a snapshot. `read_meta(fresh)` returns
    `(meta, X-Dataset-Version or None)`; `read_entries(fresh, version)` returns the full list of entry summaries (all
    pages checked against `version`); `read_reading(provider, fresh)` returns `(doc_or_None, X-Dataset-Version or None)`.

    If meta, entries, or any provider reading disagree on `dataset_version` or on which models exist (e.g. across a
    publication rollover while a response was cached), reads everything again once with `fresh=True`; still skewed or
    incomplete raises SiteDataError naming the model or resource."""
    first = None
    for fresh in (False, True):
        try:
            meta, header = read_meta(fresh)
            if not isinstance(meta, dict):
                raise SiteDataError("providers.dev: /api/v2/meta is not a JSON object")
            if meta.get("contract_version") != 2:
                raise SiteDataError(f"providers.dev: /api/v2/meta has contract_version "
                                    f"{meta.get('contract_version')!r}; expected 2")
            version = _check_snapshot("/api/v2/meta", meta, header)
            summaries = read_entries(fresh, version)

            def reading(provider, fresh=fresh, version=version):
                doc, got = read_reading(provider, fresh)
                if doc is None:
                    return None
                _check_snapshot(f"/api/v2/readings/{provider}", doc, got, version)
                return doc
            return site_from(meta, summaries, reading)
        except Inconsistent as e:
            if fresh:
                raise SiteDataError(f"{e} (still, read again past caches; first: {first}): the plan stops rather than "
                                    "go on with part of the data") from None
            first = e


def fetch_site(get=fetch_json):
    """providers.dev's dataset from `/api/v2/*` (meta, paginated entries, per-provider readings), every request asking
    for gzip (`get`: fetch_json)."""
    import urllib.error
    import urllib.parse

    def get_checked(path, fresh, allow_404=False):
        try:
            return get(path, fresh)
        except urllib.error.HTTPError as e:
            e.close()
            if allow_404 and e.code == 404:
                return None, None
            if e.code == 503:
                raise Inconsistent(f"providers.dev: {path} answered HTTP 503 (snapshot incomplete)") from None
            raise

    def read_meta(fresh):
        return get_checked(f"{V2_BASE}/meta", fresh)

    def read_entries(fresh, version):
        out = []
        offset = 0
        total = None
        while True:
            path = f"{V2_BASE}/entries?limit={V2_PAGE_LIMIT}&offset={offset}"
            doc, header = get_checked(path, fresh)
            _check_snapshot(path, doc, header, version)
            page = doc.get("data")
            if not isinstance(page, list):
                raise SiteDataError(f"providers.dev: {path} is missing its data list")
            out.extend(page)
            page_total = doc.get("total")
            if isinstance(page_total, int) and not isinstance(page_total, bool):
                if total is not None and page_total != total:
                    raise Inconsistent(f"providers.dev: {path} total changed from {total} to {page_total}")
                total = page_total
            next_offset = doc.get("next_offset")
            if next_offset is None:
                break
            if not isinstance(next_offset, int) or isinstance(next_offset, bool) or next_offset <= offset:
                raise SiteDataError(f"providers.dev: {path} returned invalid next_offset {next_offset!r}")
            offset = next_offset
        if total is not None and len(out) != total:
            raise Inconsistent(f"providers.dev: /api/v2/entries returned {len(out)} rows, expected total {total}")
        return out

    def read_reading(provider, fresh):
        encoded = urllib.parse.quote(provider, safe="")
        return get_checked(f"{V2_BASE}/readings/{encoded}", fresh, allow_404=True)

    return read_site(read_meta, read_entries, read_reading)


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def listing_rows(doc):
    """A provider's listing rows from `/api/v2/readings/{provider}` (`{meta, data: {readings: [{offers: [...]}]}}` or
    unwrapped `{readings: [...]}`), ordered by each offer's `position`: each row's id, its `released` day (None when
    it states none or not a whole day), its canonical id and owner."""
    data = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), dict) else doc
    readings = data.get("readings") if isinstance(data, dict) else None
    offers = []
    for r in readings if isinstance(readings, list) else []:
        if not isinstance(r, dict):
            continue
        for m in r.get("offers") if isinstance(r.get("offers"), list) else []:
            if isinstance(m, dict) and isinstance(m.get("id"), str):
                offers.append(m)
    offers.sort(key=lambda m: m["position"] if isinstance(m.get("position"), int) and not isinstance(m["position"], bool)
                else 0)
    rows = []
    for m in offers:
        day = parse_day(m.get("released"))
        rows.append({"id": m["id"], "released": day.isoformat() if day else None,
                     "canonical": m.get("canonical") if isinstance(m.get("canonical"), str) else None,
                     "owner": m.get("owner") if isinstance(m.get("owner"), str) else None})
    return rows


def listing_providers(meta_or_providers, entries, login_rows=()):
    """The lab readings read for listings: every provider in providers.dev's v2 directory (`meta.directory.providers`)
    that is the lab of some entry's canonical id or an owner named by a login's listing, excluding the logins
    themselves."""
    if isinstance(meta_or_providers, dict):
        raw = ((meta_or_providers.get("directory") or {}).get("providers")) or []
    else:
        raw = meta_or_providers or []
    known = {p for p in raw if isinstance(p, str)}
    labs = {(e.get("canonical_id") or "").split("/", 1)[0] for e in entries.values() if "/" in (e.get("canonical_id")
                                                                                               or "")}
    owners = {r["owner"] for r in login_rows if r.get("owner")}
    return sorted((labs | owners) & known - set(LOGIN_PROVIDERS))


def site_from(meta, summaries, reading_reader):
    """The plan's view of providers.dev from v2 `meta`, `summaries` (all `/api/v2/entries` rows, or None when loading
    from a directory of `readings/*.json` alone), and `reading_reader(provider)` (a `/api/v2/readings/{provider}`
    document, or None when 404).

    Every entry of the night's own providers (`PROVIDER_ROUTE`) is matched against its `entry: true` reading in
    `readings/{provider}`; a model present in one and absent from the other, or a missing directory reading, raises
    Inconsistent (read_site retries once past caches; load_site stops at once)."""
    version = meta.get("dataset_version")
    generated_at = meta.get("generated_at")
    directory = ((meta.get("directory") or {}).get("providers")) or []
    known = {p for p in directory if isinstance(p, str)}
    readings_cache = {}
    entry_readings = {}

    def get_reading(provider):
        if provider not in readings_cache:
            doc = reading_reader(provider)
            data = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), dict) else doc
            if not isinstance(data, dict) or not isinstance(data.get("readings"), list):
                readings_cache[provider] = None
                entry_readings[provider] = {}
            else:
                readings_cache[provider] = data
                entry_readings[provider] = {
                    r["model"]: r for r in data["readings"]
                    if isinstance(r, dict) and r.get("entry") is True and isinstance(r.get("model"), str)
                }
        return readings_cache[provider]

    entries = {}
    if summaries is not None:
        seen_route = {}
        for row in summaries:
            p, m = row["provider"], row["model"]
            if p in PROVIDER_ROUTE:
                if get_reading(p) is None:
                    raise Inconsistent(f"providers.dev: {p}/{m} is in /api/v2/entries (dataset {version}) but "
                                       f"readings/{p} is missing")
                full = entry_readings[p].get(m)
                if full is None:
                    raise Inconsistent(f"providers.dev: {p}/{m} is in /api/v2/entries (dataset {version}) but not in "
                                       f"readings/{p}")
                seen_route.setdefault(p, set()).add(m)
                entries[f"{p}/{m}"] = summarize_entry(row, full, generated_at)
            else:
                entries[f"{p}/{m}"] = summarize_entry(row)
        for p in PROVIDER_ROUTE:
            if p in known and get_reading(p) is None:
                raise Inconsistent(f"providers.dev: {p} is in meta directory (dataset {version}) but readings/{p} is "
                                   "missing")
            if p in readings_cache and readings_cache[p] is not None:
                extra = sorted(set(entry_readings[p]) - seen_route.get(p, set()))
                if extra:
                    raise Inconsistent(f"providers.dev: {p}/{extra[0]} is in readings/{p} (dataset {version}) but not "
                                       "in /api/v2/entries")
    else:
        for p in sorted(known):
            rdata = get_reading(p)
            if rdata is None:
                raise Inconsistent(f"providers.dev: {p} is in meta directory (dataset {version}) but readings/{p}.json "
                                   "is missing")
            for m, full in entry_readings[p].items():
                entries[f"{p}/{m}"] = summarize_entry(full, full, generated_at)

    listings = {}
    for p in LOGIN_PROVIDERS:
        if p in known or p in readings_cache:
            rdata = get_reading(p)
            if rdata is None:
                raise Inconsistent(f"providers.dev: {p} is in meta directory (dataset {version}) but readings/{p} is "
                                   "missing")
            rows = listing_rows(rdata)
            if rows:
                listings[p] = rows
    login_rows = [r for p in listings for r in listings[p]]
    for p in listing_providers(known, entries, login_rows):
        rdata = get_reading(p)
        if rdata is None:
            raise Inconsistent(f"providers.dev: {p} is in meta directory (dataset {version}) but readings/{p} is "
                               "missing")
        rows = listing_rows(rdata)
        if rows:
            listings[p] = rows
    return {"dataset": version, "generated_at": generated_at, "entries": entries, "listings": listings}


def listed_release(site, provider, model):
    """The `released` day of a model's row in a provider's listing (its id exactly, else the one row whose normalized
    id is the model's), or None."""
    rows = (site.get("listings") or {}).get(provider) or []
    for r in rows:
        if r["id"] == model:
            return r["released"]
    days = {r["released"] for r in rows if norm(r["id"]) == norm(model)}
    if len(days) == 1:
        return next(iter(days))
    return None


def lab_dates(site):
    """normalized model id -> the set of release dates of the lab's own model: how a login's own id without a date
    of its own gets one. The lab's own entries (an entry whose provider is the lab of its canonical id) where there
    are any; else the lab's own listing rows (`released`, providers.dev's listings of the labs); else the entries of
    other providers that name the same canonical model (providers.dev holds many labs' models only through
    OpenRouter: `google/gemini-3.5-flash`), whose release date is the model's."""
    own, listed, named = {}, {}, {}
    for e in site["entries"].values():
        cid = e.get("canonical_id") or ""
        if "/" not in cid or not e.get("release_date"):
            continue
        lab, model = cid.split("/", 1)
        day = e["release_date"][:10]
        if e["provider"] == lab:
            own.setdefault(norm(model), set()).add(day)
            own.setdefault(norm(e["model"]), set()).add(day)
        else:
            named.setdefault(norm(model), set()).add(day)
    for lab, rows in (site.get("listings") or {}).items():
        if lab in LOGIN_PROVIDERS:
            continue
        for r in rows:
            cid = r.get("canonical") or ""
            # The lab's own model only: a row another owner's (a reseller listing a lab's model) or naming another
            # lab's canonical model is not this lab's date.
            if not r["released"] or (r.get("owner") or lab) != lab or ("/" in cid and not cid.startswith(lab + "/")):
                continue
            listed.setdefault(norm(r["id"]), set()).add(r["released"])
            if cid:
                listed.setdefault(norm(cid.split("/", 1)[1]), set()).add(r["released"])
    out = dict(named)
    out.update(listed)
    out.update(own)
    return out


# --- what is offered ------------------------------------------------------------------------------------------------

def listed_levels(m):
    """A listed.json model's reasoning levels (`reasoning.levels`, docs/discovery.md), in the vendor's order; [] when
    the list states no reasoning for it."""
    levels = (m.get("reasoning") or {}).get("levels") if isinstance(m.get("reasoning"), dict) else None
    return [x for x in levels if isinstance(x, str)] if isinstance(levels, list) else []


def offered(site, listed=None):
    """route -> the models offered there, in order, each {model, efforts, from}.
    Logins: listed.json (discovery, G1), in the vendor's own list order; without it, providers.dev's entries of the
    login (said in the plan). API keys: providers.dev's chat entries of openrouter, openai and anthropic.
    listed.json states no release date and no first-seen day (its schema allows neither, harness/listed_schema.py):
    a model's date comes from providers.dev and plan/values.json (release_of). Its reasoning levels are
    `reasoning.levels` (`efforts` here: [] when it states none, None when the list is not discovery's)."""
    out, notes = {}, []
    listed_providers = (listed or {}).get("providers") or {}
    for route, d in ROUTES.items():
        rows = []
        lp = listed_providers.get(d["provider"])
        if d["kind"] == "login" and lp and lp.get("models"):
            for m in lp["models"]:
                m = {"id": m} if isinstance(m, str) else m
                rows.append({"model": m["id"], "efforts": listed_levels(m), "from": "listed"})
        else:
            if d["kind"] == "login":
                notes.append(f"{route}: no list of {d['provider']} in listed.json (discovery, step G1, is not running "
                             "yet): the models offered are providers.dev's entries of the login")
            for ref in sorted(site["entries"]):
                e = site["entries"][ref]
                if e["provider"] != d["provider"] or (d["kind"] == "api_key" and e.get("type") != "chat"):
                    continue
                rows.append({"model": e["model"], "efforts": None, "from": "providers.dev"})
        out[route] = rows
    return out, notes


# --- what we measured -----------------------------------------------------------------------------------------------

def counting(observed, route, client):
    kind = (observed.get("client_kinds") or {}).get(client)
    return kind in COUNTING[ROUTES[route]["kind"]]


LIFETIME_SETTINGS = (("ttl",), ("prompt_cache_retention",), ("prompt_cache_options", "ttl"))
UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def short_profile(options):
    """Whether a run measured the short retention profile, as providers.dev decides it (site/src/core/cache.ts,
    profileOf): no lifetime asked, or one of at most 5 minutes (the shortest any provider documents). The night asks
    for none, so only those runs count for its cache values; a run that asked for 1 hour or 24 hours measured another
    value (the long profile), which the night has no method for."""
    for path in LIFETIME_SETTINGS:
        v = options or {}
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
        if isinstance(v, str) and v:
            m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd])", v.strip())
            return bool(m) and float(m.group(1)) * UNIT_S[m.group(2)] <= 300
    return True


def measurements(observed):
    """(route, model, quantity) -> [{value, date, id}] of the published runs of the clients that count (for a cache
    lifetime, the runs of the short profile only)."""
    out = {}
    for c in observed.get("cache") or []:
        if c.get("route") in ROUTES and counting(observed, c["route"], c.get("client")) and \
                short_profile(c.get("options")):
            if c.get("counts") is False:
                continue  # held back: it gives no value (harness/counting_rules.py)
            v = c.get("all_warm_through_s")
            out.setdefault((c["route"], c["model"], "cache"), []).append(
                {"value": v if v is not None else 0, "date": c.get("date"), "id": c.get("id")})
    for row in observed.get("limits") or []:
        if row.get("route") in ROUTES and counting(observed, row["route"], row.get("client")):
            v = row.get("context") or row.get("input_refused") or row.get("input_accepted")
            if v:
                out.setdefault((row["route"], row["model"], "window"), []).append(
                    {"value": v, "date": row.get("date"), "id": row.get("source")})
    for k in out:
        out[k].sort(key=lambda m: (m.get("date") or "", m.get("id") or ""))
    return out


def warm_at_two_hours(observed):
    """(route, model) whose last cache run of any client was still warm at 2 hours: its next run is `long`."""
    last = {}
    for c in observed.get("cache") or []:
        key = (c.get("route"), c.get("model"))
        if (c.get("date") or "") >= (last.get(key, {}).get("date") or ""):
            last[key] = c
    return {k for k, c in last.items() if (c.get("all_warm_through_s") or 0) >= 7200}


def pending_runs(root, observed):
    """(route, model, quantity) -> [night folder] of runs in a night's folder that observed.json does not hold yet
    and that no audit excluded: a night waiting for its audit or its publication."""
    published = {c.get("source") for c in observed.get("cache") or []}
    published |= {r.get("source") for r in observed.get("limits") or []}
    excluded = {e.get("id") for e in observed.get("excluded") or []}
    out = {}

    def add(key, folder):
        out.setdefault(key, []).append(folder)
    for top in sorted(glob.glob(os.path.join(root, "results", "own-clients-*")) +
                      sorted(glob.glob(os.path.join(root, "results", "night-*")))):
        folder = os.path.basename(top)
        listed = os.path.join(top, "runs.json")
        if os.path.isfile(listed):  # a weekly night: the runs it started, public
            for r in _read_json(listed).get("runs") or []:
                rel = r.get("file")
                if not rel or not os.path.exists(os.path.join(root, rel)) or rel in published:
                    continue
                if f"{folder}/{r.get('label')}" in excluded:
                    continue
                add((r["route"], r["model"], r.get("quantity", "cache")), folder)
            continue
        for path in sorted(glob.glob(os.path.join(top, "*.jsonl"))):  # the first night: the probe's files
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            label = os.path.basename(path)[:-len(".jsonl")]
            if rel in published or f"{folder}/{label}" in excluded:
                continue
            try:
                with open(path) as f:
                    start = json.loads(f.readline() or "{}")
            except (OSError, ValueError):
                continue
            route = HARNESS_ROUTE.get(start.get("harness"))
            if route and start.get("model"):
                add((route, base_id(start["model"]), "cache"), folder)
    return out


# --- the sources -----------------------------------------------------------------------------------------------------

def verdict(e, quantity):
    """providers.dev's verdict on our value, worked out there and never again here: `disagree` (models.dev
    contradicted, or pi.dev differs), `agree` (a source states it and none disagrees), `none` (no source states it),
    or `unavailable` (no verdict published for this quantity yet). Kept in the plan for the record only: since
    2026-11-26 a measured value is never measured again, whatever the verdict."""
    if e is None:
        return "none"
    q = e[quantity]
    if q.get("unavailable"):
        return "unavailable"
    if q.get("status") == "contradicted" or q.get("pi_standing") == "differs":
        return "disagree"
    if q.get("status") == "not_contradicted" or q.get("pi_standing") == "agrees":
        return "agree"
    return "none"


def stated(e, quantity):
    """What models.dev and pi.dev state now for a value: {models_dev, pi}."""
    if e is None:
        return {"models_dev": None, "pi": None}
    return {"models_dev": e[quantity].get("documented"), "pi": e[quantity].get("pi")}


def given_by(e, quantity):
    """The sources that already give a value, read from providers.dev's v2 reading on the route (`e`): its documented
    value (`documented`: models.dev's, or the provider's own documentation as providers.dev records it: for a cache
    lifetime `cache.profiles[short_profile].documented.documented`, for a window `comparison.input_window.documented`,
    for an output limit `limits.max_output`) and Pi's catalog (`pi`: the value providers.dev publishes from Pi,
    `cache.profiles[short_profile].documented.pi` or `comparison.input_window.pi`). A value of 0 is a value (a
    provider that documents no caching). [] when none gives it."""
    if e is None:
        return []
    q = e[quantity]
    out = []
    if q.get("documented") is not None:
        out.append(f"documented: {q['documented']}")
    if q.get("pi") is not None:
        out.append(f"Pi's catalog: {q['pi']}")
    return out


def same(quantity, a, b):
    if quantity == "window":
        return abs(a - b) <= WINDOW_TOLERANCE * max(a, b)
    return a == b


def agreeing_pair(quantity, values):
    """The value two of `values` share (the latest such), or None when no two agree."""
    for i in range(len(values) - 1, -1, -1):
        for j in range(i - 1, -1, -1):
            if same(quantity, values[i], values[j]):
                return values[i]
    return None


def state_of(quantity, ms, pending, given):
    """One value's state, inside the window and with a method (build decides those first): from its counting
    measurements (oldest first), the nights that hold it waiting, and the sources that give it (given_by)."""
    if pending:
        return WAITING
    if ms:
        values = [m["value"] for m in ms]
        if len(ms) >= 3 and agreeing_pair(quantity, values) is None:
            return UNSTEADY
        return MEASURED
    if given:
        return GIVEN
    return NEW


# --- the plan ---------------------------------------------------------------------------------------------------------

NO_DATE = "no release date known"


def release_of(route, row, site, labs):
    """(date, basis) of a model on a route: providers.dev's entry; else, for a login, the `released` of the model's
    row in the login's listing on providers.dev ("listed release"); else the lab's own model it names (lab_dates: the
    lab's own entry, else the lab's listing row, else an entry naming that model; exactly one date known); else
    (None, NO_DATE). The day a model was first listed is not its release date (the owner, 2026-11-26)."""
    e = site["entries"].get(f"{ROUTES[route]['provider']}/{row['model']}")
    if e and e.get("release_date"):
        return e["release_date"][:10], "release"
    if ROUTES[route]["kind"] == "login":
        day = listed_release(site, ROUTES[route]["provider"], row["model"])
        if day:
            return day, "listed release"
    dates = labs.get(norm(row["model"])) if ROUTES[route]["kind"] == "login" else None
    if dates and len(dates) == 1:
        return next(iter(dates)), "lab release"
    return None, NO_DATE


REQUESTS = {"std": 3 + 2 * 3 * 14, "long": 3 + 2 * 3 * 17}


def cache_ages(schedule, route, model, documented_s=None):
    """(ages in seconds, documented lifetimes) of a night's cache run: its schedule, with each documented lifetime of
    its route and the age after it (harness/documented_ages.py; providers.dev's documented value too, where it states
    one)."""
    import documented_ages as DA
    import probe as PR
    ages, _ = PR.ages_of(schedule, None)
    return DA.plan_ages(ages, route, model, site_documented_s=[documented_s] if documented_s else ())


def estimate_usd(e, schedule="std", route=None, model=None):
    """The worst case of one API-key cache run, as on 18 November: every request (control 3, then priming and check
    3 per age, the documented lifetimes' ages included when the route is given) of 3,000 prompt tokens billed at the
    higher of the input and the cache-write price, plus 32 output tokens. None when providers.dev states no input
    price. For the record (the night's estimate), never a limit."""
    if not e or e.get("price_in") is None:
        return None
    requests = REQUESTS[schedule]
    if route:
        requests = 3 + 2 * 3 * len(cache_ages(schedule, route, model, (e.get("cache") or {}).get("documented"))[0])
    pin = max(e["price_in"], e.get("price_write") or 0)
    return round((requests * 3000 * pin + requests * 32 * (e.get("price_out") or 0)) / 1e6, 4)


def window_words(e):
    """How large a window request is: 10 % above the larger documented figure, else 1.2 million words."""
    e = e or {}
    figures = [x for x in (e.get("context"), e.get("input"), (e.get("window") or {}).get("documented")) if x]
    return int(max(figures) * 1.1) + 1000 if figures else 1_200_000


def window_usd(e, words):
    """The worst case of a window request answered instead of refused: every word a token, at the input price."""
    if not e or e.get("price_in") is None:
        return None
    return round(words * e["price_in"] / 1e6, 4)


def value_key(text):
    """`<route>:<model>:<quantity>` (as --value takes it) -> `route|model|quantity`; None when it is not one."""
    route, _, rest = text.partition(":")
    model, _, q = rest.rpartition(":")
    if route not in ROUTES or not model or q not in QUANTITIES:
        return None
    return f"{route}|{model}|{q}"


def build(date, observed, site, values=None, listed=None, root=ROOT, last_night=None):
    """The plan of the night of `date` (YYYY-MM-DD, a Monday; the plan's only clock): every value offered on the
    night's routes with its state, the planned ones in order, the models with no release date (named, never
    measured), and the asks the plan raises (unsteady values)."""
    day = dt.date.fromisoformat(date)
    since = window_start(day)
    values = values or {}
    first_seen = values.get("first_seen") or {}
    last_night = last_night or values.get("last_night") or (day - dt.timedelta(days=7)).isoformat()
    offers, notes = offered(site, listed)
    ms_all = measurements(observed)
    pend = pending_runs(root, observed)
    long_warm = warm_at_two_hours(observed)
    labs = lab_dates(site)
    items, newly_seen = [], {}
    for route, rows in offers.items():
        kind = ROUTES[route]["kind"]
        for pos, row in enumerate(rows):
            model = row["model"]
            known = first_seen.get(route) or {}
            if model in known:
                seen = known[model]  # a day, or null: listed before discovery began
            else:
                newly_seen.setdefault(route, {})[model] = date
                seen = date
            released, basis = release_of(route, row, site, labs)
            e = site["entries"].get(f"{ROUTES[route]['provider']}/{model}")
            for q in QUANTITIES:
                key = f"{route}|{model}|{q}"
                ms = ms_all.get((route, model, q), [])
                given = given_by(e, q)
                item = {"key": key, "route": route, "model": model, "quantity": q, "position": pos,
                        "release": released, "release_basis": basis, "first_seen": seen,
                        "fresh": bool(seen) and seen > last_night, "count": len(ms),
                        "last_measured": ms[-1]["date"] if ms else None,
                        "oldest_measured": ms[0]["date"] if ms else None,
                        "values": [m["value"] for m in ms], "verdict": verdict(e, q), "given": given,
                        "pending": pend.get((route, model, q), []), "efforts": row.get("efforts")}
                rel = parse_day(released)
                if (q, kind) in NO_METHOD:
                    item["state"], item["why"] = NO_METHOD_STATE, NO_METHOD[(q, kind)]
                elif rel is None:
                    item["state"], item["why"] = UNDATED, "no release date known: not measured"
                elif rel < since:
                    item["state"], item["why"] = TOO_OLD, f"released {released} ({basis}), before {since.isoformat()}"
                else:
                    item["state"] = state_of(q, ms, item["pending"], given)
                    if item["state"] == GIVEN:
                        item["why"] = "; ".join(given)
                if kind == "api_key" and e:
                    item["prices"] = {"in": e.get("price_in"), "out": e.get("price_out"), "write": e.get("price_write")}
                if q == "cache":
                    item["schedule"] = "long" if (route, model) in long_warm else "std"
                    item["documented_s"] = ((e or {}).get("cache") or {}).get("documented")
                    if kind == "api_key":
                        item["estimate_usd"] = estimate_usd(e, item["schedule"], route, model)
                elif q == "window" and kind == "api_key":
                    item["words"] = window_words(e)
                    item["estimate_usd"] = window_usd(e, item["words"])
                items.append(item)

    def sort_key(i):
        rel = parse_day(i["release"]) or dt.date.min
        cost = i.get("estimate_usd")
        return (0 if i["fresh"] else 1, -rel.toordinal(),
                i["position"] if ROUTES[i["route"]]["kind"] == "login" else (cost if cost is not None else 1e9),
                i["route"], i["model"], i["quantity"])
    planned = sorted((i for i in items if i["state"] in PLANNED), key=sort_key)
    asks = [{"kind": "unsteady-value", "route": i["route"], "model": i["model"], "quantity": i["quantity"],
             "values": i["values"]} for i in items if i["state"] == UNSTEADY]
    return {"date": date, "window_since": since.isoformat(), "window_days": WINDOW_DAYS, "last_night": last_night,
            "dataset": site.get("dataset"), "notes": notes, "items": items, "planned": planned, "asks": asks,
            "newly_seen": newly_seen, "undated": undated(items)}


def undated(items, routes=None):
    """The models offered with no release date known, once each: [(route, model)], in the plan's order of routes and
    the vendor's order. Never measured; named so that nobody takes them for measured."""
    out = []
    for i in items:
        if i["release"] is None and i["quantity"] == "cache" and (routes is None or i["route"] in routes):
            out.append((i["route"], i["model"]))
    return out


def estimate(planned):
    """The night's cost estimate from its planned API-key values (for the record: the log, PLAN.md and the morning
    report; never a limit): {cache: worst case of the cache runs, windows: the window checks' worst case if every one
    were answered (refused, as expected, they cost nothing), unpriced: values with no price known, runs: how many}."""
    cache = sum(i.get("estimate_usd") or 0.0 for i in planned
                if ROUTES[i["route"]]["kind"] == "api_key" and i["quantity"] == "cache")
    windows = sum(i.get("estimate_usd") or 0.0 for i in planned
                  if ROUTES[i["route"]]["kind"] == "api_key" and i["quantity"] == "window")
    unpriced = [i["key"] for i in planned if ROUTES[i["route"]]["kind"] == "api_key" and i.get("estimate_usd") is None]
    return {"cache": round(cache, 4), "windows": round(windows, 4), "unpriced": unpriced,
            "key_values": sum(1 for i in planned if ROUTES[i["route"]]["kind"] == "api_key"),
            "login_values": sum(1 for i in planned if ROUTES[i["route"]]["kind"] == "login")}


def estimate_line(est):
    """The estimate in words (the night's log, PLAN.md, the morning report)."""
    line = (f"Estimate: API keys ${est['cache']:.2f} at most for {est['key_values']} values (the cache runs' worst "
            f"case; the window checks are expected to be refused and cost nothing, ${est['windows']:.2f} if every one "
            f"were answered); logins: {est['login_values']} values on the subscriptions, no dollars.")
    if est["unpriced"]:
        line += f" No price known for {len(est['unpriced'])} of them: measured all the same, cost unknown."
    return line


def counts(plan):
    out = {}
    for i in plan["items"]:
        out.setdefault(i["route"], {}).setdefault(i["state"], 0)
        out[i["route"]][i["state"]] += 1
    return out


def undated_lines(pairs):
    """The models with no release date known, by route, each by name."""
    by = {}
    for route, model in pairs:
        by.setdefault(route, []).append(f"`{model}`")
    return [f"- {route} ({len(ms)}): {', '.join(ms)}" for route, ms in by.items()] or ["- none"]


def render(plan, limit=None):
    """The plan as Markdown (results/night-<date>/PLAN.md): public, model ids and states only."""
    lines = [f"# Plan of the night of {plan['date']}", "",
             f"providers.dev dataset `{plan['dataset']}`. Window: models released on or after {plan['window_since']} "
             f"(the {plan['window_days']} days before the night), and of those only the values no source gives. "
             f"Last night: {plan['last_night']}.", "", estimate_line(estimate(plan["planned"])), ""]
    for n in plan["notes"]:
        lines.append(f"- {n}")
    if plan["notes"]:
        lines.append("")
    lines += ["## Planned, in order", "", "| # | Route | Model | Value | State | Released | Run |",
              "|---|---|---|---|---|---|---|"]
    for n, i in enumerate(plan["planned"][:limit] if limit else plan["planned"], 1):
        run = i.get("schedule", "window request" if i["quantity"] == "window" else "")
        if i.get("estimate_usd") is not None:
            run += f", worst case ${i['estimate_usd']:.2f}"
        elif ROUTES[i["route"]]["kind"] == "api_key":
            run += ", no price known"
        lines.append(f"| {n} | {i['route']} | `{i['model']}` | {i['quantity']} | {i['state']}"
                     f"{' (first seen since the last night)' if i['fresh'] else ''} | "
                     f"{i['release']} ({i['release_basis']}) | {run} |")
    if not plan["planned"]:
        lines.append("| | | nothing to measure | | | | |")
    lines += ["", "## No release date known: not measured", "",
              "These models are offered, but no release date is known for them (providers.dev's entry, the login's "
              "listing, the lab's own model): the night does not measure them.", ""]
    lines += undated_lines(plan["undated"])
    lines += ["", "## Every value, by state", "", "| Route | " + " | ".join(STATES) + " |",
              "|---|" + "---|" * len(STATES)]
    for route, c in counts(plan).items():
        lines.append(f"| {route} | " + " | ".join(str(c.get(s, 0)) for s in STATES) + " |")
    since = plan["window_since"]
    lines += ["", "## Inside the window, given by a source", ""]
    lines += [f"- {i['route']} `{i['model']}` {i['quantity']}: {i['why']}" for i in plan["items"]
              if i["state"] == GIVEN] or ["- none"]
    lines += ["", "## No method yet, inside the window", ""]
    named = [i for i in plan["items"] if i["state"] == NO_METHOD_STATE and (i["release"] or "") >= since]
    lines += [f"- {i['route']} `{i['model']}` {i['quantity']}: {i['why']}" for i in named] or ["- none"]
    for title, state in (("Unsteady (an ask each)", UNSTEADY), ("Waiting for an audit or a publication", WAITING)):
        rows = [i for i in plan["items"] if i["state"] == state]
        lines += ["", f"## {title}", ""]
        lines += [f"- {i['route']} `{i['model']}` {i['quantity']}" + (f" ({', '.join(i['pending'])})"
                                                                     if i["pending"] else "") for i in rows] or ["- none"]
    return "\n".join(lines) + "\n"


# --- plan/values.json -------------------------------------------------------------------------------------------------

def values_file(observed, site, previous=None, today=None, first_seen=None, last_night=None):
    """plan/values.json, written at each publication: per measured value how often it was measured, when, its last
    value, and what models.dev and pi.dev stated on the day we measured it. A value whose count and date have not
    changed keeps what was stated then; a newly measured one records what the sources state today. The first time,
    every existing measurement records today's sources (else every old value would look moved). `first_seen` keeps,
    per route, the day each model was first listed or discovered."""
    previous = previous or {}
    old = previous.get("values") or {}
    out = {}
    for (route, model, q), ms in sorted(measurements(observed).items()):
        key = f"{route}|{model}|{q}"
        e = site["entries"].get(f"{ROUTES[route]['provider']}/{model}")
        rec = {"count": len(ms), "date": ms[-1]["date"], "value": ms[-1]["value"]}
        prev = old.get(key)
        if prev and prev.get("count") == rec["count"] and prev.get("date") == rec["date"]:
            rec["stated"], rec["stated_date"] = prev.get("stated"), prev.get("stated_date")
        else:
            rec["stated"], rec["stated_date"] = stated(e, q), today
        out[key] = rec
    seen = {r: dict(m) for r, m in (previous.get("first_seen") or {}).items()}
    for r, models in (first_seen or {}).items():
        for m, d in models.items():
            seen.setdefault(r, {}).setdefault(m, d)
    return {"schema": 1, "about": "What the weekly night's plan knows of each measured value (harness/plan.py): how "
            "often it was measured, when, our last value, and what models.dev and pi.dev stated on the day we "
            "measured it; and the day each offered model was first seen (null: listed before discovery began, "
            "2026-11-25, the day unknown). Written at each publication.",
            "dataset": site.get("dataset"), "last_night": last_night or previous.get("last_night"),
            "values": out, "first_seen": {r: dict(sorted(m.items())) for r, m in sorted(seen.items())}}


def record_baseline(values, plan):
    """Records as `first_seen: null` every login model that this plan sees for the first time and has no release date
    (neither providers.dev's nor its lab's): models already listed when discovery began, whose first-listed day is not
    known. Run once, on the first listed.json (2026-11-25). Since 2026-11-26 a model with no release date is never
    measured whatever its first-seen day; the record keeps the order of the new ones (first seen since the last
    night) honest. Returns how many."""
    fs = values.setdefault("first_seen", {})
    added = 0
    for i in plan["items"]:
        if i["quantity"] != "cache" or ROUTES[i["route"]]["kind"] != "login" or i["release_basis"] != NO_DATE:
            continue
        if i["model"] in (plan["newly_seen"].get(i["route"]) or {}):
            fs.setdefault(i["route"], {})[i["model"]] = None
            added += 1
    values["first_seen"] = {r: dict(sorted(m.items())) for r, m in sorted(fs.items())}
    return added


def load(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def main(argv=None):
    ap = argparse.ArgumentParser(description="The weekly night's plan")
    ap.add_argument("--date", required=True)
    ap.add_argument("--site-data", required=True, help="a copy of providers.dev's published v2 data folder")
    ap.add_argument("--observed", default=os.path.join(ROOT, "observed.json"))
    ap.add_argument("--values", default=os.path.join(ROOT, "plan", "values.json"))
    ap.add_argument("--listed", default=os.path.join(ROOT, "listed.json"))
    ap.add_argument("--last-night", help="the date of the last night (default: plan/values.json's, else a week before)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-values", action="store_true", help="write plan/values.json (at a publication)")
    ap.add_argument("--record-baseline", action="store_true",
                    help="record the login models listed before discovery began (no date known) in plan/values.json's "
                         "first_seen as null; changes nothing else")
    a = ap.parse_args(argv)
    site = load_site(a.site_data)
    observed = load(a.observed, {})
    values = load(a.values, {})
    plan = build(a.date, observed, site, values, load(a.listed), last_night=a.last_night)
    if a.record_baseline:
        added = record_baseline(values, plan)
        with open(a.values, "w") as f:
            f.write(json.dumps(values, indent=1, sort_keys=True) + "\n")
        print(f"wrote {os.path.relpath(a.values, ROOT)}: {added} models listed before discovery began")
        return
    if a.write_values:
        data = values_file(observed, site, values, today=a.date, first_seen=plan["newly_seen"],
                           last_night=a.last_night)
        os.makedirs(os.path.dirname(a.values), exist_ok=True)
        with open(a.values, "w") as f:
            f.write(json.dumps(data, indent=1, sort_keys=True) + "\n")
        print(f"wrote {os.path.relpath(a.values, ROOT)}: {len(data['values'])} values")
        return
    if a.json:
        print(json.dumps(plan, indent=1, default=str))
    else:
        sys.stdout.write(render(plan))


if __name__ == "__main__":
    main()
