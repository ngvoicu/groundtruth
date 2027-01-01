"""The raw files behind observed.json, read: harness/probe.py's and harness/agent_gateway.py's logs, a cache-parity
window, a guarded Gemini run and the TypeScript probe's results. Each reader takes the `root` its path is relative to;
scripts/build_observed.py passes its own, and picks a run's reader (read_run)."""
import hashlib
import json
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import counting_rules  # noqa: E402  (when a run counts and what it gives: docs/counting-rules.md)
import google_c2 as C2  # noqa: E402
import parity_c3 as C3  # noqa: E402
import spend_cap as SC  # noqa: E402  (only the campaign models and size)

HARNESS_CLIENT = {"pi": "pi+cliproxyapi", "codex": "codex-cli", "devin": "devin-cli", "muse": "muse-code",
                  "claude": "claude-code"}
# What each client and route is (docs/own-clients.md, section 3). providers.dev applies the rule: on an api_key route
# only direct runs count; on a login, for one value, the first kind present in the order own_client, direct, proxy.
CLIENT_KINDS = {
    "direct": "direct", "pi": "direct",
    "claude-code": "own_client", "codex-cli": "own_client", "devin-cli": "own_client", "muse-code": "own_client",
    "antigravity-cli": "own_client",
    "cliproxyapi": "proxy", "pi+cliproxyapi": "proxy",
}
ROUTE_KINDS = {
    "anthropic-api": "api_key", "openai-api": "api_key", "openrouter": "api_key",
    "claude-subscription": "login", "codex-subscription": "login", "devin": "login", "meta-subscription": "login",
    "antigravity": "login",
    "google-api": "api_key", "google-ai-ultra": "login",
}
# The one route an own client may measure: its vendor's login.
OWN_CLIENT_ROUTE = {"claude-code": "claude-subscription", "codex-cli": "codex-subscription", "devin-cli": "devin",
                    "muse-code": "meta-subscription", "antigravity-cli": "antigravity"}
# From this design on, an own-client run must record its state folder, its throwaway HOME and its empty working folder.
OWN_CLIENTS_SINCE = "2026-11-22"
UNIT = {"s": 1, "m": 60, "h": 3600}


def age_seconds(label):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smh])", label)
    if not m:
        raise ValueError(f"bad age {label!r}")
    return round(float(m.group(1)) * UNIT[m.group(2)])


def age_label(seconds):
    for unit, size in (("h", 3600), ("m", 60)):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
        if unit == "m" and seconds % 30 == 0 and seconds >= 60:
            return f"{seconds / 60:g}m"
    return f"{seconds}s"


def read_harness(root, path):
    """harness/probe.py event log: one JSON object per line."""
    with open(os.path.join(root, path)) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    start = next(r for r in rows if r["event"] == "start")
    control, checks, late = [], {}, 0
    # Controls that are no valid control: late, or not one model request (check-invalid). Counted for the reason a
    # run without a valid warm control is refused (build_cache).
    control_late = sum(1 for r in rows if r["event"] == "check" and r.get("age") == "control" and r.get("late"))
    control_invalid = sum(1 for r in rows if r["event"] == "check-invalid" and r.get("age") == "control")
    # Every reply's usage: whether any reported a cached token, and which lifetime its cache writes had.
    usages = reply_usages(rows)
    ttls = set()
    for u in usages:
        for key, ttl in (("write_1h", "1h"), ("write_5m", "5m")):
            if u.get(key):
                ttls.add(ttl)
    # check-invalid (a turn of more than one request) and check-failed rows are not checks.
    answered = set()
    for r in rows:
        if r["event"] != "check":
            continue
        u = r.get("usage") if isinstance(r.get("usage"), dict) else {}
        # A check is one model request, said so explicitly: a check whose usage gives another count (0: no call at
        # all) is never published; from the own-client design on the count must be there.
        if "calls" in u and u["calls"] != 1:
            raise SystemExit(f"{path}: a {r['event']} at {r.get('age')} records {u['calls']!r} model requests, not 1: "
                             "it is not a check (the run goes in excluded, or its file is repaired from the probe)")
        if "calls" not in u and start["at"][:10] >= OWN_CLIENTS_SINCE and start.get("isolation"):
            raise SystemExit(f"{path}: a check at {r.get('age')} records no count of model requests: not published")
        own = start["at"][:10] >= OWN_CLIENTS_SINCE and start.get("isolation")
        if own and "model" in u:
            # From the own-client design on, a public line holds no model text a client reported (harness/probe.py,
            # Public): only `model_matches`, whether it was the run's requested model.
            raise SystemExit(f"{path}: a check at {r.get('age')} carries a client-reported model text: not published "
                             "(the probe's public record holds only model_matches)")
        if own and u.get("model_matches") is not True:
            # M-1: a check whose own turn named no model, or another than the requested one, is not a measurement of
            # the manifest's model.
            raise SystemExit(f"{path}: a check at {r.get('age')} has no model evidence of its own turn naming the "
                             "requested model (model_matches): not published (the run goes in excluded)")
        if u.get("model_issue"):
            raise SystemExit(f"{path}: a check at {r.get('age')} records {u['model_issue']!r}: its answering model is not "
                             "certain; not published")
        if own and start.get("harness") == "codex" and u.get("model_evidence") != "own-turn":
            # Codex names no model in its output: only a model bound to the check's own single new turn, and equal to
            # the requested one (harness/clients.py, codex_answer), says which model answered.
            raise SystemExit(f"{path}: a Codex check at {r.get('age')} has no model evidence bound to its own turn "
                             "(model_evidence own-turn): not published (the run goes in excluded)")
        if own:
            answered.add(start["model"])  # model_matches: answered by the run's requested model
        elif u.get("model"):
            answered.add(u["model"])
        if r.get("late"):
            # A late control is no control: a 30-second re-send made minutes later shows nothing about the cache.
            late += 1
        elif r["age"] == "control":
            control.append(bool(r["warm"]))
        else:
            checks.setdefault(age_seconds(r["age"]), []).append(bool(r["warm"]))
    return {
        "client": HARNESS_CLIENT[start["harness"]],
        "date": start["at"][:10],
        "started": start["at"],
        "control": control,
        "control_late": control_late,
        "control_invalid": control_invalid,
        "checks": checks,
        "late": late,
        "effort": start.get("effort"),
        "client_env": start.get("client_env") or {},
        "isolation": start.get("isolation"),
        "any_cached": any_cached(usages),
        "written_ttls": sorted(ttls),
        "stop": next((r.get("reason") for r in rows if r["event"] == "stop"), None),
        "answered_models": sorted(answered),
        "requested_model": start.get("model"),
        "exact_model": start.get("harness") == "codex",
        "model_scans": [r for r in rows if r["event"] == "model-scan"],
        "harness": start.get("harness"),
        "own_since": bool(start["at"][:10] >= OWN_CLIENTS_SINCE and start.get("isolation")),
        "prompt_tokens": harness_prompt_tokens(rows),
        "size_evidence": harness_size_evidence(rows),
    }


def tokens_range(sizes):
    """'4,257 to 4,365 tokens' (or '4,328 tokens' when they are one number)."""
    lo, hi = min(sizes), max(sizes)
    return f"{lo:,} tokens" if lo == hi else f"{lo:,} to {hi:,} tokens"


def too_few(size):
    return f"{size:,} tokens, below {MIN_PROMPT_TOKENS:,}: the client's count is no prompt size"


def harness_size_evidence(rows):
    """What a harness/probe.py file records of its prompt's size when its primings give none (harness_prompt_tokens
    None): {"recorded": [phrases], "missing": phrase} (docs/proof.md, P4)."""
    def totals(event):
        return [r["usage"]["total"] for r in rows if r.get("event") == event and isinstance(r.get("usage"), dict)
                and type(r["usage"].get("total")) is int and r["usage"]["total"] > 0]
    primes, checks, recorded = totals("prime"), totals("check"), []
    if primes:
        recorded.append("its primings at " + (too_few(max(primes)) if max(primes) < MIN_PROMPT_TOKENS
                                               else tokens_range(primes)))
    if checks:
        recorded.append(f"its checks at {tokens_range(checks)}")
    return {"recorded": recorded, "missing": "a count of the whole prompt at a priming"}


def harness_prompt_tokens(rows):
    """The whole prompt at priming of a harness/probe.py run, as the provider counted it: the median of its primings'
    usage totals (each one model request, where the file counts them); None when no priming records one, or when the
    client's count is below MIN_PROMPT_TOKENS (the Devin CLI reports a few tokens on GPT models, I-18: no size). The
    probe writes no target of its own, so this is how a ladder's size joins its setting (counting_rules.size_band)."""
    sizes = sorted(r["usage"]["total"] for r in rows
                   if r.get("event") == "prime" and isinstance(r.get("usage"), dict)
                   and type(r["usage"].get("total")) is int and r["usage"]["total"] > 0
                   and r["usage"].get("calls", 1) == 1)
    size = sizes[len(sizes) // 2] if sizes else None
    return size if size is not None and size >= MIN_PROMPT_TOKENS else None


MIN_PROMPT_TOKENS = 1000  # below this a client's priming count is no prompt size (no backend caches so little)


def reply_usages(rows):
    """The usage of every reply of a harness/probe.py file (baseline, primings, checks), in order."""
    return [r["usage"] for r in rows if isinstance(r.get("usage"), dict)]


def any_cached(usages):
    """Whether any reply reported a cached token (decision 1 of client-parity, 2026-11-22: an own-client run in which
    none did measured nothing)."""
    return any((u.get("cached") or 0) > 0 or (u.get("raw") or {}).get("cached") for u in usages)


# harness/agent_gateway.py: a label of the gateway's account, as its publish step writes it (never a marker).
GATEWAY_LABEL = re.compile(r"^[a-z0-9-]+-(login|apikey)-\d+$")
PROMPT_TOLERANCE = 0.03  # a counted priming is within 3% of the run's whole-prompt target (harness/agent_gateway.py)
# What sent a run's requests, with versions: the same keys on every run, null where none is recorded. From the raw
# file where it records them (the probe's version; harness/agent_gateway.py's start line); an own client's version from
# the manifest (client_version: the number alone, as is_version reads it, 0.171.0 or Muse Code's 1.4.25-R9361.1, written
# by hand from the run's private record; the client's own text is never published); Pi's runs of harness/probe.py, from what that harness was (PROBE_PI).
NO_TOOLS = {"probe": None, "client": None, "pi": None, "pi_extension": None, "pi_provimux": None, "provimux": None,
            "cliproxyapi": None, "transport": None, "cache_warming": None}
# harness/probe.py's Pi client (7 to 11 November 2026): Pi with the extension pi-provimux was later forked from,
# router-for-me's pi-cliproxyapi-provider (pi's model ids `cliproxyapi/<model>`), through CLIProxyAPI 8.0.53, before it
# became Provimux on 22 November 2026 (PROVIMUX_SINCE; a later Pi run of that harness records nothing). No version of
# Pi or of the extension was recorded.
PROBE_PI = {**NO_TOOLS, "pi_extension": "pi-cliproxyapi-provider", "cliproxyapi": "8.0.53"}
PROVIMUX_SINCE = "2026-11-22"


def gateway_tools(start, path):
    """The versions harness/agent_gateway.py writes into its start line: Pi's, pi-provimux's and Provimux's (from
    `provimux -v`, "Provimux Version: 8.1.7-pmx.3 (based on ..."), the transport and Pi's cache warming."""
    m = re.match(r"Provimux Version: (\S+)", start.get("provimux") or "")
    if not (m and start.get("pi") and start.get("pi_provimux") and start.get("transport") and start.get("cache_warming")):
        raise SystemExit(f"{path}: the start line does not record the versions of Pi, pi-provimux and Provimux")
    return {**NO_TOOLS, "pi": start["pi"], "pi_extension": "pi-provimux", "pi_provimux": start["pi_provimux"],
            "provimux": m.group(1),
            "transport": start["transport"], "cache_warming": start["cache_warming"]}


def gateway_prompt_tokens(start, rows, path):
    """The whole prompt at priming (Pi's own prompt and tools plus the block), as the provider counted it. From
    29 November 2026 the start line records the run's target (prompt_tokens), and every counted check's priming must be
    within 3% of it. An older file records none: its size is the median of its own primings' usage (each one model
    request), null when no priming was answered."""
    target = start.get("prompt_tokens")
    if target is not None:
        if type(target) is not int or target <= 0:
            raise SystemExit(f"{path}: prompt_tokens in the start line is not a positive number of tokens")
        for r in rows:
            if r.get("kind") == "request" and r.get("role") in ("check", "control") and r.get("counted"):
                size = (r.get("prime_usage") or {}).get("input")
                if type(size) is not int or abs(size - target) > PROMPT_TOLERANCE * target:
                    raise SystemExit(f"{path}: a counted {r['role']} of {r.get('sample')} was primed at {size} tokens, "
                                     f"outside 3% of the run's prompt_tokens ({target}): the file contradicts its own count")
        return target
    sizes = [r["usage"]["input"] for r in rows if r.get("kind") == "request" and r.get("role") == "prime"
             and r.get("calls") == 1 and type((r.get("usage") or {}).get("input")) is int and r["usage"]["input"] > 0]
    return int(statistics.median(sizes) + 0.5) if sizes else None


# The TypeScript probe's rule, as harness/agent_gateway.py applies it to its own checks and controls: more than 30
# seconds or 10 % of the age late is left out. One definition, harness/counting_rules.py's, the runner's too.
gateway_late = counting_rules.late


def read_gateway(root, path):
    """harness/agent_gateway.py, as published: one JSON object per line (kind start, request, end, ...). Only a check
    the run counted (one model request for its priming and for itself, both answered by the same login of the intended
    kind, by the requested model) is a check here; every other one is counted in not_counted and left out. The labels
    of the accounts that answered the counted checks are carried into the run (answered_by)."""
    with open(os.path.join(root, path)) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    start = rows[0]
    if start.get("kind") != "start" or start.get("tool") != "agent_gateway":
        raise SystemExit(f"{path}: not a file of harness/agent_gateway.py")
    control, checks, late, not_counted, answered, accounts, ttls = [], {}, 0, 0, set(), set(), set()
    # The ttls of the cache markers the client sent (cache_control_ttls of each request, [] for markers without one);
    # None where no request records them.
    sent_ttls = None
    for r in rows:
        if r.get("kind") != "request":
            continue
        for q in r.get("requests") or []:
            if q.get("account") and not GATEWAY_LABEL.match(q["account"]):
                raise SystemExit(f"{path}: an account is not a neutral label (publish the file with "
                                 "harness/agent_gateway.py publish): not published")
            if isinstance(q.get("cache_control_ttls"), list):
                sent_ttls = (sent_ttls or set()) | {t for t in q["cache_control_ttls"] if isinstance(t, str)}
            for u in q.get("usage_raw") or []:
                cc = (u.get("usage") or {}).get("cache_creation") or {}
                for key, ttl in (("ephemeral_1h_input_tokens", "1h"), ("ephemeral_5m_input_tokens", "5m")):
                    if cc.get(key):
                        ttls.add(ttl)
        if r.get("role") not in ("check", "control"):
            continue
        if not r.get("counted"):
            not_counted += 1
            continue
        if r.get("calls") != 1 or not GATEWAY_LABEL.match(r.get("account") or "") or "-login-" not in r["account"]:
            raise SystemExit(f"{path}: a counted {r['role']} of {r.get('sample')} was not one model request answered "
                             "by a login: the file contradicts its own count")
        answered.add(r.get("answer_model") or start["model"])
        accounts.add(r["account"])
        if gateway_late(r["age_s"], r["target_age_s"]):
            # A late control is no control, as a late check is no check: one filter before both counts.
            late += 1
        elif r["role"] == "control":
            control.append(bool(r["warm"]))
        else:
            checks.setdefault(round(r["target_age_s"]), []).append(bool(r["warm"]))
    return {
        "client": start.get("client") or "pi+cliproxyapi",
        "date": start["t"][:10],
        "started": start["t"],
        "control": control,
        "checks": checks,
        "late": late,
        "effort": start.get("thinking"),
        "written_ttls": sorted(ttls),
        "sent_ttls": None if sent_ttls is None else sorted(sent_ttls),
        "answered_models": sorted(answered),
        "requested_model": start.get("model"),
        "gateway_login": start.get("login"),
        "answered_by": sorted(accounts),
        "not_counted": not_counted,
        "gateway": True,
        "tools": gateway_tools(start, path),
        "prompt_tokens": gateway_prompt_tokens(start, rows, path),
    }


# harness/parity.py: one window of a cache-parity pair, as published (the public projection: sample labels, accounts as
# account_named, limit headers by name). Each arm that is one client as it ships is published as its own cache run
# (the manifest names the arm): the vendor's client (`own`), Pi straight to the provider (`pi`) and Pi through
# Provimux (`gw`). The long-session arms (`session`, `session-keepwarm`) are Pi with pi-cache-keeper, whose keep-warm
# requests are no lifetime: they are not published here. The ages are the pair's (around the documented lifetime),
# not the ladder from 2.5 minutes (docs/cache-parity.md, section 7).
PARITY_ARMS = {"own", "pi", "gw"}
# The versions each published arm of a window must name (docs/cache-parity.md, "The versions of a window"): the
# vendor's client on `own`, Pi on `pi`, and Pi, pi-provimux and Provimux on `gw`. From PARITY_VERSIONS_SINCE the
# window's own `versions` line (harness/parity.py) holds every one and the builder refuses an empty one; an older
# window's come from its `gateway` line and from PARITY_BACKFILL (read from the window's run logs, each with where it
# was read), and a version found nowhere stays null with its reason (`tools_missing`).
PARITY_NEEDS = {"own": ("client",), "pi": ("pi",), "gw": ("pi", "pi_provimux", "provimux")}
PARITY_BACKFILL = "observed/parity-versions.json"
# harness/parity.py's Pi arms run with cache warming off over SSE (PiDriver's settings.json): as agent_gateway.py's.
PARITY_PI_SETTINGS = {"transport": "sse", "cache_warming": "off"}
# The vendor's client of each login, by the key harness/parity.py's `versions` line gives its version under.
OWN_VERSION_KEY = {"claude-code": "claude_code", "codex-cli": "codex_cli", "devin-cli": "devin_cli",
                   "muse-code": "muse_code"}


def parity_backfill(root):
    """PARITY_BACKFILL: {window file: {"versions": {key: version}, "from": {key: where it was read},
    "not_recorded": {key: why}}}; {} when there is none."""
    path = os.path.join(root, PARITY_BACKFILL)
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        data = json.load(f)
    for window, item in data.get("windows", {}).items():
        versions, where, why = item.get("versions") or {}, item.get("from") or {}, item.get("not_recorded") or {}
        if set(item) - {"versions", "from", "not_recorded"}:
            raise SystemExit(f"{PARITY_BACKFILL}: {window}: versions, from and not_recorded only")
        for key, value in versions.items():
            if not (isinstance(value, str) and VERSION_TEXT.match(value)):
                raise SystemExit(f"{PARITY_BACKFILL}: {window}: {key} {value!r} is not a version number")
            if not where.get(key):
                raise SystemExit(f"{PARITY_BACKFILL}: {window}: {key} says no log it was read from (from)")
        if set(versions) & set(why):
            raise SystemExit(f"{PARITY_BACKFILL}: {window}: a version both given and not recorded")
    return data.get("windows", {})


# A version number alone, as harness/parity.py's version_number gives it: 1.7.0, 8.1.8-pmx.4, and Muse Code's
# 1.4.25-R9361.1 (its release number). Anything else ("unknown", a client's own text) is no version: a missing one.
VERSION_TEXT = re.compile(r"^\d+(\.\d+)+(-[A-Za-z]+\.\d+|-R\d+(\.\d+)*)?$")
PARITY_VERSIONS_SINCE = "2026-12-03"


def is_version(value):
    return isinstance(value, str) and bool(VERSION_TEXT.match(value))


def window_needs(start):
    """The version keys a window must name (harness/parity.py, window_versions): Pi's for Pi's arms and the long
    session, the vendor's client's for `own`, pi-provimux's and Provimux's for the arms through the scratch gateway,
    pi-cache-keeper's for the long session."""
    arms = start.get("arms") or []
    need = set()
    if any(a in ("pi", "gw") or a.startswith("session") for a in arms):
        need.add("pi")
    if "own" in arms:
        own = ((start.get("drivers") or {}).get("own") or {}).get("client")
        need.add(OWN_VERSION_KEY.get(own, "client"))
    if any(a == "gw" or a.startswith("session") for a in arms):
        need.update(("pi_provimux", "provimux"))
    if any(a.startswith("session") for a in arms):
        need.add("pi_cache_keeper")
    return need


def parity_tools(backfill, path, start, rows, arm, client):
    """(tools, tools_missing) of one arm of a window: the versions its `versions` line records (harness/parity.py
    from PARITY_VERSIONS_SINCE), its `gateway` line's Provimux, then PARITY_BACKFILL as `backfill()` reads it; each
    version the arm needs (PARITY_NEEDS) that none of them gives is null, with why."""
    own = next((r.get("versions") for r in rows if r.get("kind") == "versions"), None) or {}
    gateway = next((r for r in rows if r.get("kind") == "gateway"), {})
    # a window without a scratch gateway records its settings as the text "default settings" (harness/parity.py)
    settings = gateway.get("settings") if isinstance(gateway.get("settings"), dict) else {}
    pmx = settings.get("provimux") if isinstance(settings.get("provimux"), dict) else {}
    pmx = pmx.get("version") if is_version(pmx.get("version")) else None
    back = backfill().get(path, {})
    # an unknown or empty version in the `versions` line is a missing version, never a value
    not_numbers = {k: f"the window's `versions` line gives {v!r}, not a version number" for k, v in own.items()
                   if not is_version(v)}
    found = {**(back.get("versions") or {}), **({"provimux": pmx} if pmx else {}),
             **{k: v for k, v in own.items() if is_version(v)}}
    if client in OWN_VERSION_KEY and found.get(OWN_VERSION_KEY[client]):
        found["client"] = found[OWN_VERSION_KEY[client]]
    tools = dict(NO_TOOLS)
    for key in PARITY_NEEDS[arm]:
        tools[key] = found.get(key)
    if arm in ("pi", "gw"):
        tools.update(PARITY_PI_SETTINGS)
    if arm == "gw":
        tools["pi_extension"] = "pi-provimux"
    missing = {k: (back.get("not_recorded") or {}).get(k) or not_numbers.get(k)
               or "recorded neither in the window's file nor in its run logs"
               for k in PARITY_NEEDS[arm] if not tools.get(k)}
    if start["t"][:10] >= PARITY_VERSIONS_SINCE:
        if missing:
            raise SystemExit(f"{path}: arm {arm} records no version of {', '.join(sorted(missing))}: from "
                             f"{PARITY_VERSIONS_SINCE} a window names every client's version (its `versions` line)")
        absent = sorted(k for k in window_needs(start) if not is_version(found.get(k)))
        if absent:
            raise SystemExit(f"{path}: the window records no version of {', '.join(absent)}: from "
                             f"{PARITY_VERSIONS_SINCE} a window names the version of every client its arms run (its "
                             "`versions` line, or observed/parity-versions.json with where each was read)")
    return tools, missing


def google_time(value):
    """UTC timestamps as written by the parity runner, including C3 request microseconds."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00", value, re.ASCII):
        raise ValueError("invalid UTC timestamp")
    return datetime.fromisoformat(value)


def google_turns(start, rows, clients):
    """One public upstream-public.jsonl row per gateway request, including every setup turn.
    Public rows carry the runner's verdict about the private log and account, never the account itself."""
    model = start["model"]
    gateway = {}
    for r in rows[None]:
        sample = r["sample"]
        role = C3.request_role(sample, r["role"])
        key = sample, role
        # A duplicate or an unconfirmed turn is never filtered out to make a one-to-one match.
        if (not role or key in gateway or r["c3_window"] != start["c3_window"] or r["c3_confirmed"] is not True
                or not C2.confirms(r["answer_model"], model) or r != C3.public_turn(r, sample)
                or type(r["upstream"]["attempts"]) is not int):
            raise ValueError("unconfirmed, duplicate or inconsistent public gateway turn")
        gateway[key] = r["usage"]

    start_at = google_time(start["t"])
    end = rows["end"][0]["t"]
    end_at = google_time(end)
    if "." not in end:  # Window.end records the second containing the final request.
        end_at = end_at.replace(microsecond=999999)
    requests, made = {}, Counter()
    for q in rows["request"]:
        at = google_time(q["t"])
        arm, sample, role = q["arm"], q["sample"], q["role"]
        u = q["usage"]
        key = sample, role
        # Early Ultra logs recorded model_ok alone. C3 must name both models on every turn.
        if "gw" in clients or "requested_model" in q or "answer_model" in q:
            if q["requested_model"] != model or not C2.confirms(q["answer_model"], model):
                raise ValueError("unverified Google model")
        if (key in requests or q["client"] != clients[arm] or q["account_named"] is not True
                or "account" in q or q["ok"] is not True or type(q["calls"]) is not int or q["calls"] != 1
                or q["response_statuses"] != [200] or q.get("stop") or q["limit_sign"] is not False
                or q.get("blocked_calls") or q.get("calls_unconfirmed") or q["transport_ok"] is not True
                or q["model_ok"] is not True or not start_at <= at <= end_at
                or q["efforts"] != ["low"] or not C3.counts(u["input"], u["cache_read"]) or u["cache_write"] != 0):
            raise ValueError(f"unverified {arm} {role} request")
        if arm == "gw" and (any(k != "apikey" for k in q.get("auth_kinds") or [])
                            or gateway.pop(key, None) != {"input": u["input"], "cache_read": u["cache_read"]}):
            raise ValueError(f"missing or contradictory gateway evidence for {sample} {role}")
        made[arm] += 1
        requests[key] = dict(q, at=at)
    if "gw" not in clients:
        return requests, made
    upstream, = rows["upstream"]
    if (gateway or upstream["every_prime_and_check_has_its_row"] is not True or upstream["missing"]
            or upstream["logs_without_a_sample"] or upstream["rows"] != made["gw"]
            or upstream["requests_made"] != {"gw": made["gw"]}):
        raise ValueError("incomplete or unmatched gateway record")
    return requests, made


def check_google_window(start, rows):
    """Check both campaign designs against the recorded turns, including setup and stopped samples."""
    import parity  # design constants only
    versions, = rows["versions"]
    if not all(is_version(versions["versions"].get(k)) for k in window_needs(start)):
        raise ValueError("missing Google campaign tool version")
    sizes, = rows["sizes"]
    end, = rows["end"]
    result, = rows["result"]
    target, ages = SC.CAMPAIGN_PROMPT_TOKENS, start["ages_s"]
    c3 = start["route"] == "google-api"
    clients = C3.CLIENTS if c3 else {"pi": "pi"}
    rounds = parity.ROUNDS if c3 else 3
    if (len(rows["start"]) != 1 or rows["extend"] or start["model"] not in SC.CAMPAIGN_MODELS
            or start["arms"] != list(clients) or start["reference"] != "pi" or start["effort"] != "low"
            or parity.pi_effort(start) != "low" or start["real_tokens"] != target or start["size"] != "real"
            or start["extend"] is not False or any(start.get(k) for k in (
                "ask", "gateway_add", "lifetime", "overnight", "rate", "reference_why", "documented_s", "thinking"))
            or start["small"] is not False or start["rounds"] != rounds or start["round_gap_s"] != parity.ROUND_GAP_S
            or start["drivers"] != {a: {"arm": a, "client": c} for a, c in clients.items()}
            or sizes["real"] != target or sizes["target"] != target or set(sizes["baselines"]) != set(clients)
            or any(type(a) is not int for a in ages)):
        raise ValueError("invalid Google campaign design")
    if c3:
        if (start["cost_mode"] != C3.MODE or not C3.valid_window_id(start["c3_window"])
                or not re.fullmatch("[a-f0-9]{64}", start["c2_sha256"]) or len(ages) != 2 or ages[0] >= ages[1]
                or any(a * 1000 not in C2.STANDARD_MS for a in ages)):
            raise ValueError("invalid C3 window ID, C2 digest or ages")
        status = result["upstream"]
        if status["complete"] is not True or status.get("why") or status.get("not_split"):
            raise ValueError("incomplete gateway evidence")
    elif (start["route"] != "google-ai-ultra" or tuple(ages) not in parity.ULTRA_LADDERS.values() or rows[None]
          or rows["upstream"] or result["upstream"] is not None
          or any(k in start for k in ("cost_mode", "c3_window", "c2_sha256"))):
        raise ValueError("invalid C4 direct window")
    if (type(end["stopped"]) is not bool or result["result"] != ("stopped" if end["stopped"] else "done")
            or end["samples"] != len(rows["sample"]) or end["outcomes"] != Counter(s["outcome"] for s in rows["sample"])
            or end["samples"] != len(clients) * len(ages) * rounds or end["rounds_planned"] != rounds):
        raise ValueError("inconsistent end or incomplete sample grid")
    requests, made = google_turns(start, rows, clients)
    if (end["efforts_sent"] != {a: {"low": n} for a, n in made.items()}
            or any(r["arm"] not in clients for r in rows["sizing"] + rows["control"])):
        raise ValueError("inconsistent arms or efforts sent")

    def turn(arm, sample, role):
        q = requests.pop((sample, role), None)
        if not q or q["arm"] != arm:
            raise ValueError(f"missing {arm} {role} request for {sample}")
        return q

    def reading(arm, pr, cr, reported, target_age):
        # Window.warm uses the arm's own baseline and half of the added block.
        base = sizes["baselines"][arm]
        threshold = base + max(1, pr["usage"]["input"] - base) / 2
        elapsed = (cr["at"] - pr["at"]).total_seconds()
        # C4 records both endpoints truncated to seconds, but judges the actual interval to tenths.
        # Either endpoint can lose nearly a second. Rounding the interval can make the difference 1.0.
        coarse = not c3 and "." not in pr["t"] and "." not in cr["t"]
        if type(reported) not in (int, float) or reported != round(reported, 1):
            raise ValueError("invalid Google turn age")
        matches = abs(elapsed - reported) <= 1 if coarse else reported == round(elapsed, 1)
        if not matches or min(elapsed, reported) < target_age:
            raise ValueError("inconsistent Google turn timing")
        age = reported if coarse else elapsed
        return age, cr["usage"]["cache_read"] >= threshold

    baselines = {a: turn(a, a + "-base", "baseline") for a in clients}
    baseline_end = max(q["at"] for q in baselines.values())
    setup_end = baseline_end
    for arm, baseline in baselines.items():
        previous = baseline_end
        sizing = [r for r in rows["sizing"] if r["arm"] == arm]
        controls = [r for r in rows["control"] if r["arm"] == arm]
        if (sizes["baselines"][arm] != baseline["usage"]["input"] or not 1 <= len(sizing) <= 3
                or not 1 <= len(controls) <= 2 or end["observable"][arm] is not True):
            raise ValueError(f"unverified {arm} setup")
        checked, observed = 0, False
        for i, size in enumerate(sizing, 1):
            sid = f"{arm}-c-{i}"
            pr = turn(arm, sid, "prime")
            if pr["at"] < previous:
                raise ValueError("out-of-order Google calibration")
            previous = pr["at"]
            tokens = pr["usage"]["input"]
            if observed or size["control"] != i or size["target"] != target or size["priming_tokens"] != tokens:
                raise ValueError(f"invalid {arm} sizing")
            if abs(tokens - target) > target * PROMPT_TOLERANCE:
                if i != 1:
                    raise ValueError(f"unverified {arm} control size")
                continue  # the runner corrects the first off-size priming before checking
            cr = turn(arm, sid, "control")
            previous = cr["at"]
            setup_end = max(setup_end, previous)
            control = controls[checked]
            age, warm = reading(arm, pr, cr, control["age_s"], parity.CONTROL_AGE_S)
            checked += 1
            late = counting_rules.late(age, parity.CONTROL_AGE_S)
            if (control["control"] != checked
                    or control["warm"] is not warm or control.get("late", False) is not late):
                raise ValueError(f"inconsistent {arm} control")
            observed = warm and not late
        if not observed or checked != len(controls):
            raise ValueError(f"no verified warm {arm} control")

    seen, round_starts = set(), {}
    for s in rows["sample"]:
        arm, sid, age, rnd = s["arm"], s["sample"], s["age_s"], s["round"]
        if (arm not in clients or age not in ages or type(rnd) is not int or not 0 <= rnd < rounds
                or sid != f"{arm}-real-{age}s-r{rnd}" or sid in seen or s["size"] != "real"
                or s["target_tokens"] != target):
            raise ValueError("duplicate or unplanned Google sample")
        seen.add(sid)
        if s["outcome"] in ("not primed", "not checked"):
            if (not end["stopped"] or not s.get("not_counted_because")
                    or any(s.get(k) is not None for k in ("warm", "real_age_s", "check_cache_read"))):
                raise ValueError("unverified stop")
        if s["outcome"] == "not primed":
            if s.get("priming_tokens") is not None:
                raise ValueError("tokens on unsent prime")
            continue
        pr = turn(arm, sid, "prime")
        if pr["at"] < setup_end:
            raise ValueError("timed prime before Google setup completed")
        round_starts[rnd] = min(round_starts.get(rnd, pr["at"]), pr["at"])
        if s["outcome"] == "not checked":
            if s.get("priming_tokens", pr["usage"]["input"]) != pr["usage"]["input"]:
                raise ValueError("inconsistent stopped prime")
            continue
        cr = turn(arm, sid, "check")
        elapsed, warm = reading(arm, pr, cr, s["real_age_s"], age)
        # With both turns verified, Window.judge can exclude only a late or off-size sample.
        # read_parity still applies the tighter publication lateness rule below.
        excluded = (round(elapsed, 1) > age * 1.1 + 90
                    or abs(pr["usage"]["input"] - target) > target * PROMPT_TOLERANCE)
        # Only validate_c3 clears excluded counters. C4 retains Window.judge's measured values.
        cleared = c3 and excluded
        if (s["outcome"] != ("not counted" if excluded else "counted")
                or bool(s.get("not_counted_because")) != excluded or s["warm"] is not (None if cleared else warm)
                or s["priming_tokens"] != pr["usage"]["input"]
                or s["check_cache_read"] != (None if cleared else cr["usage"]["cache_read"])):
            raise ValueError(f"inconsistent Google sample {sid}")
    for rnd, at in round_starts.items():
        if rnd and (rnd - 1 not in round_starts or (at - round_starts[rnd - 1]).total_seconds() < parity.ROUND_GAP_S):
            raise ValueError("missing or overlapping Google rounds")
    if requests:
        raise ValueError("unmatched Google requests")


def read_parity(root, path, arm, rows, tools_of_arm):
    """One arm of a harness/parity.py window. A sample is a check only when the run counted it (`outcome` counted)
    and its priming and its check were each one model request, answered, by the requested model, with an account
    named, over the intended transport; a sample the run did not count is in not_counted. On time by the gateway's
    rule (counting_rules.late), as its controls. `tools_of_arm` is parity_tools with its backfill."""
    if rows is None:
        with open(os.path.join(root, path)) as f:
            rows = json.load(f) if path.endswith(".json") else [json.loads(line) for line in f if line.strip()]
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise SystemExit(f"{path}: arm is only for a window of harness/parity.py")
    starts = [r for r in rows if r.get("kind") == "start" and r.get("tool") == "parity"]
    if len(starts) != 1:
        raise SystemExit(f"{path}: not one window of harness/parity.py")
    start = starts[0]
    if arm not in PARITY_ARMS or arm not in (start.get("arms") or []):
        raise SystemExit(f"{path}: arm {arm!r} is not a published arm of this window (one of {sorted(PARITY_ARMS)} "
                         "that the window ran)")
    if not any(r.get("kind") == "end" for r in rows):
        raise SystemExit(f"{path}: the window has no end line: not published")
    c3 = ("c2_sha256" in start or "c3_window" in start or start.get("cost_mode") == C3.MODE
          or any("c3_cost" in r or "c3_confirmed" in r for r in rows)
          or (start.get("route") == "google-api" and start.get("model") in SC.CAMPAIGN_MODELS and "gw" in start["arms"]))
    c4 = start.get("route") == "google-ai-ultra" and start.get("model") in SC.CAMPAIGN_MODELS
    if c3 and c4:
        raise SystemExit(f"{path}: gateway evidence on a direct window")
    if c3 or c4:
        grouped = defaultdict(list)
        try:
            for r in rows:
                # The public turn rows have no kind. A conflicting kind must not hide a second verdict.
                grouped[None if "c3_confirmed" in r else r.get("kind")].append(r)
            check_google_window(start, grouped)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
            raise SystemExit(f"{path}: invalid {'C3' if c3 else 'C4'} evidence: {exc}") from exc
    client = (start.get("drivers") or {}).get(arm, {}).get("client")
    requests = [r for r in rows if r.get("kind") == "request" and r.get("arm") == arm]
    if any(r.get("client") != client for r in requests):
        raise SystemExit(f"{path}: a request of arm {arm} names another client than {client}")
    by_sample = {}
    for r in requests:
        by_sample.setdefault((r.get("sample"), r.get("role")), []).append(r)

    def one_request(sample, role):
        got = by_sample.get((sample, role)) or []
        if len(got) != 1:
            raise SystemExit(f"{path}: the counted sample {sample} of arm {arm} has {len(got)} {role} records, not 1")
        q = got[0]
        if not (q.get("ok") and q.get("calls") == 1 and q.get("model_ok") is True and q.get("account_named") is True
                and q.get("transport_ok") is True):
            raise SystemExit(f"{path}: the {role} of the counted sample {sample} of arm {arm} was not one model "
                             "request answered by the requested model with an account named: the file contradicts "
                             "its own count")
        return q

    target = start.get("real_tokens") if start.get("size") == "real" else None
    # The window's realistic size is its sizes row's `real` where it has one: harness/parity.py raises the start line's
    # real_tokens to the vendor floor F when the vendor client's own prompt is larger (sizes_of: max(real, F); Muse
    # Code's ~32k prompt gives 35,000 on the Muse windows of 2026-12-03), and counts its samples against that size.
    sizes = [r for r in rows if r.get("kind") == "sizes"]
    if target is not None and sizes:
        real = sizes[-1].get("real")
        if type(real) is not int or real < target:
            raise SystemExit(f"{path}: the sizes row's real ({real!r}) is not a size at or above real_tokens {target}")
        target = real
    if type(target) is not int or target <= 0:
        raise SystemExit(f"{path}: only a window at the realistic size (size real, real_tokens) is published")
    control, checks, late, not_counted = [], {}, 0, 0
    controls = [r for r in rows if r.get("kind") == "control" and r.get("arm") == arm]
    control_requests = [r for r in requests if r.get("role") == "control"]
    if len(control_requests) != len(controls) or not all(
            q.get("ok") and q.get("calls") == 1 and q.get("model_ok") is True for q in control_requests):
        raise SystemExit(f"{path}: the controls of arm {arm} are not each one answered model request")
    for r in controls:
        if counting_rules.late(r["age_s"], 30):
            late += 1
        else:
            control.append(bool(r["warm"]))
    for s in rows:
        if s.get("kind") != "sample" or s.get("arm") != arm:
            continue
        if str(s.get("size") or "").startswith("small"):
            # the window's small rows (--small: Pi's arms at 2.9k and 8.4k, harness/parity.py) are another size, so
            # another setting (counting_rules.size_band): not this run, counted or not
            continue
        if s.get("outcome") != "counted":
            not_counted += 1
            continue
        if s.get("size") != "real" or s.get("not_counted_because"):
            raise SystemExit(f"{path}: the counted sample {s.get('sample')} is not at the realistic size, or says why "
                             "it is not counted")
        one_request(s["sample"], "prime")
        one_request(s["sample"], "check")
        size = s.get("priming_tokens")
        if type(size) is not int or abs(size - target) > PROMPT_TOLERANCE * target:
            raise SystemExit(f"{path}: the counted sample {s['sample']} was primed at {size} tokens, outside 3% of "
                             f"the window's {target}")
        if counting_rules.late(s["real_age_s"], s["age_s"]):
            late += 1
        else:
            checks.setdefault(round(s["age_s"]), []).append(bool(s["warm"]))
    ttls, cached = set(), False
    for q in requests:
        u = q.get("usage") or {}
        cached = cached or (u.get("cache_read") or 0) > 0
        for key, ttl in (("cache_write_1h", "1h"), ("cache_write_5m", "5m")):
            if u.get(key):
                ttls.add(ttl)
    return {
        "client": client,
        "date": start["t"][:10],
        "started": start["t"],
        "control": control,
        "checks": checks,
        "late": late,
        "effort": start.get("effort"),
        "any_cached": cached,
        "written_ttls": sorted(ttls),
        "answered_models": [start["model"]],  # model_ok on every counted request: the requested model answered
        "requested_model": start.get("model"),
        "exact_model": True,
        "route": start.get("route"),
        "not_counted": not_counted,
        "parity": True,
        **({"c3": start} if c3 else {}),
        "prompt_tokens": target,
        **dict(zip(("tools", "tools_missing"), tools_of_arm(path, start, rows, arm, client))),
    }


def tools_of(run, client, data):
    """The tools of a run (NO_TOOLS): the raw file's, PROBE_PI for harness/probe.py's Pi, and an own client's version
    from the manifest, refused anywhere else and unless it is a version number alone."""
    probe_pi = data.get("harness") == "pi" and data["date"] < PROVIMUX_SINCE
    tools = data.get("tools") or (PROBE_PI if probe_pi else NO_TOOLS)
    version = run.get("client_version")
    if version is None:
        return dict(tools)
    # the same forms the backfill and a window's `versions` line take (is_version): 0.171.0, 8.1.8-pmx.4, 1.4.25-R9361.1
    if CLIENT_KINDS.get(client) != "own_client" or not is_version(version):
        raise SystemExit(f"{run['id']}: client_version is the number alone (0.171.0, 1.4.25-R9361.1), and only for an "
                         "own client")
    if tools.get("client") and tools["client"] != version:
        raise SystemExit(f"{run['id']}: client_version {version} differs from the {tools['client']} the run records")
    return {**tools, "client": version}


def read_plain(root, path, campaign_model=None):
    """Result file of the TypeScript probe."""
    with open(os.path.join(root, path), "rb") as f:
        raw = f.read()
    j = json.loads(raw)
    request = j.get("request") or {}
    # Check both directions: the manifest cannot relabel a campaign file, and a missing or
    # incorrect recorded model cannot opt a campaign ladder out of verification. The file names its model by itself
    # (either stock spelling of its recorded model, or its recorded path), whatever its manifest entry says.
    try:
        named = C2.claims(j, SC.CAMPAIGN_MODELS)
    except C2.Invalid as exc:
        raise SystemExit(f"{path}: invalid C2 evidence: {exc}") from exc
    model = campaign_model or named
    if model in SC.CAMPAIGN_MODELS and (
            not isinstance(request, dict) or str(request.get("path")).startswith("/models/")
            or (isinstance(request.get("body"), dict) and "generationConfig" in request["body"])
            or (j.get("format") == "generate-content" and any(k in j for k in ("plannedAges", "baseUrl", "reasoning")))):
        try:
            reading = C2.campaign_reading(j, model, prefix_tokens=SC.CAMPAIGN_PROMPT_TOKENS)
        except C2.Invalid as exc:
            raise SystemExit(f"{path}: invalid C2 evidence: {exc}") from exc
        # As for harness_prompt_tokens, use the measured median sample priming, excluding the control.
        primes = sorted(reading.prompt_tokens[1:])
        return {
            "date": j["startedAt"][:10], "started": j["startedAt"], "control": [True],
            "checks": reading.checks, "late": reading.late, "prompt_tokens": primes[len(primes) // 2],
            "probe_version": j.get("probeVersion"), "tools": {**NO_TOOLS, "probe": j.get("probeVersion")},
            "effort": j["reasoning"], "client": "direct", "route": "google-api",
            "requested_model": model, "exact_model": True, "c2": j, "sha256": hashlib.sha256(raw).hexdigest(),
        }
    checks, late = {}, 0
    for c in j.get("checks", []):
        if c.get("error"):
            continue
        target = c["targetAgeMs"]
        # The probe's own rule (src/run.ts lateAfterMs); 0.1.0 files carry no flag, so apply it here.
        if c.get("late") or c["actualAgeMs"] - target > max(30_000, round(target * 0.1)):
            late += 1
            continue
        checks.setdefault(round(target / 1000), []).append(bool(c["warm"]))
    control = [bool(j["control"]["warm"])] if j.get("control") else []
    # What the file records of its prompt's size: the control's priming and every check's prompt, as the provider
    # counted them. A sample's priming is not recorded (src/run.ts writes no usage for it): the size each sample was
    # primed at is not, so the run's prompt_tokens stays null and the proof says which evidence is missing.
    recorded = []
    prime = (((j.get("control") or {}).get("prime")) or {}).get("promptTokens")
    if type(prime) is int and prime > 0:
        recorded.append("its control's priming at " + (too_few(prime) if prime < MIN_PROMPT_TOKENS
                                                        else f"{prime:,} tokens"))
    sizes = [c["promptTokens"] for c in j.get("checks", []) if not c.get("error")
             and type(c.get("promptTokens")) is int and c["promptTokens"] > 0]
    if sizes:
        recorded.append(f"its checks' prompts at {tokens_range(sizes)}")
    return {
        "date": j["startedAt"][:10],
        "started": j["startedAt"],
        "control": control,
        "checks": checks,
        "late": late,
        "probe_version": j.get("probeVersion"),
        "tools": {**NO_TOOLS, "probe": j.get("probeVersion")},
        # From probe 0.3.6 the thinking level a Google format asked (--reasoning): the run's options.reasoning.
        "effort": j.get("reasoning"),
        # From probe 0.3.0 the run file records what was sent; --body-extra as given, or None.
        "body_extra": request.get("bodyExtra"),
        # From probe 0.3.0 the run file records the request body: the ttls of its cache markers. None before.
        "sent_ttls": marker_ttls(request["body"]) if isinstance(request.get("body"), dict) else None,
        "size_evidence": {"recorded": recorded,
                          "missing": "its samples' primings (the TypeScript probe writes no usage for them)"},
    }


def marker_ttls(body):
    """The ttls of the cache_control markers anywhere in a recorded request body (empty: markers without one, or
    none)."""
    found = set()

    def walk(value):
        if isinstance(value, dict):
            marker = value.get("cache_control")
            if isinstance(marker, dict) and isinstance(marker.get("ttl"), str):
                found.add(marker["ttl"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(body)
    return sorted(found)
