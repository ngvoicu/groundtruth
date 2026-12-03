#!/usr/bin/env python3
"""Build observed.json: every published measurement in one machine-readable file.

    python3 scripts/build_observed.py           # write observed.json
    python3 scripts/build_observed.py --check   # fail if observed.json is out of date

observed/manifest.json says which raw files count and what each one measured (route, model, request
options). Everything else in observed.json (dates, counts per age, the summary numbers) is computed here
from the raw files under results/, so the file can't drift from the data.
"""
import json
import os
import re
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))
from clients import same_model  # noqa: E402  (one rule for the probe's model_matches and for the manifest's model)
import documented_ages  # noqa: E402  (the ages every run checks around a documented lifetime)
import counting_rules  # noqa: E402  (when a run counts and what it gives: docs/counting-rules.md)
MANIFEST = "observed/manifest.json"
OUT = "observed.json"

ROUTES = {
    "anthropic-api": "Anthropic API key",
    "claude-subscription": "Claude Pro/Max login (the Claude Code subscription)",
    "codex-subscription": "ChatGPT plan through the Codex login",
    "devin": "Devin subscription",
    "meta-subscription": "Muse Code subscription key on Meta's Model API",
    "openai-api": "OpenAI API key",
    "openrouter": "OpenRouter API key",
    "antigravity": "Google Antigravity login",
}
CLIENTS = {
    "pi+cliproxyapi": "Pi with pi-provimux, through Provimux: real sessions, resumed once. From 27 November 2026 harness/agent_gateway.py, which records the account that answered and the versions of Pi, pi-provimux and Provimux (tools); from 7 to 11 November 2026 harness/probe.py: Pi with pi-cliproxyapi-provider (the extension pi-provimux was forked from) through CLIProxyAPI 8.0.53, the versions of Pi and the extension not recorded; from 30 November 2026 also the gw arm of harness/parity.py (Pi through a scratch Provimux, a new session per sample; the versions in tools, from the window's versions line from 3 December 2026, from its run logs before, docs/proof.md)",
    "pi": "Pi straight to the provider with the login's or the key's own credential, a new session per sample: the pi arm of harness/parity.py (from 30 November 2026); Pi's version in tools, from the window's versions line from 3 December 2026, from its run logs before (docs/proof.md)",
    "cliproxyapi": "groundtruth's probe (the TypeScript probe, its version in tools): plain HTTP requests through Provimux (CLIProxyAPI 8.0.53 before 22 November 2026)",
    "direct": "groundtruth's probe (the TypeScript probe, its version in tools): plain HTTP requests straight to the vendor",
    "codex-cli": "OpenAI's Codex CLI (harness/probe.py; its version in tools from the night of 23 November 2026)",
    "devin-cli": "the Devin CLI (harness/probe.py; its version in tools from the night of 23 November 2026)",
    "muse-code": "Meta's Muse Code CLI (harness/probe.py)",
    "claude-code": "Anthropic's Claude Code (harness/probe.py; from 30 November 2026 also the own arm of harness/parity.py, in the same isolation, harness/clients.py)",
    "antigravity-cli": "Google's Antigravity CLI (harness/probe.py)",
}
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
}
# The one route an own client may measure: its vendor's login.
OWN_CLIENT_ROUTE = {"claude-code": "claude-subscription", "codex-cli": "codex-subscription", "devin-cli": "devin",
                    "muse-code": "meta-subscription", "antigravity-cli": "antigravity"}
# Own-client limits rows: refused until harness/client_limits.py is trusted (the first night measures none).
OWN_CLIENT_LIMITS = False
# From this design on, an own-client run must record its state folder, its throwaway HOME and its empty working folder.
OWN_CLIENTS_SINCE = "2026-11-22"
ISOLATION = {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}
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


# The publication gate of a night (docs/own-clients-RUN.md, "The morning"; docs/weekly-night.md, "Tuesday"): nothing of
# a night (no run, no `excluded` entry, no raw file in a commit) is published until a person has audited its raw
# results, the Codex session files and the console logs, and written its AUDIT.md with exactly the first line of its
# kind: results/own-clients-<date>/ (the first own-client night, by hand) or results/night-<date>/ (the weekly Monday
# night, harness/weekly.py). No symbolic link is accepted anywhere under either: a file is the night's only where it
# lies.
AUDIT_FIRST_LINE = "# Own-client night audit: passed"
NIGHT_AUDIT_FIRST_LINE = "# Night audit: passed"
FIRST_LINES = {"own-clients": AUDIT_FIRST_LINE, "night": NIGHT_AUDIT_FIRST_LINE}
NIGHT_FOLDER = re.compile(r"^results/((?:own-clients|night)-(\d{4}-\d{2}-\d{2}))(?:/|$)")
NIGHT_NAME = re.compile(r"(?<![\w-])((?:own-clients|night)-\d{4}-\d{2}-\d{2})(?![\w-])")
NIGHT_PREFIXES = ("own-clients-", "night-")


def night_folder(night):
    """A night's folder name under results/: `own-clients-<date>` or `night-<date>`; a bare date is the first kind's."""
    return night if night.startswith(NIGHT_PREFIXES) else f"own-clients-{night}"


def night_links(root):
    """Every symbolic link under results/own-clients-* and results/night-* of `root` (the night folders themselves
    included), relative."""
    results, found = os.path.join(root, "results"), []
    if not os.path.isdir(results):
        return found
    for name in sorted(os.listdir(results)):
        top = os.path.join(results, name)
        if not name.startswith(NIGHT_PREFIXES):
            continue
        if os.path.islink(top):
            found.append(os.path.relpath(top, root))
            continue
        for d, dirs, files in os.walk(top, followlinks=False):
            found += [os.path.relpath(os.path.join(d, n), root) for n in dirs + files if os.path.islink(os.path.join(d, n))]
    return found


def audit_problem(root, night):
    """None when results/<night>/AUDIT.md of `root` is a regular file whose first line is its kind's (FIRST_LINES);
    else why not. `night`: the folder's name (`own-clients-<date>`, `night-<date>`), or a date (the first kind)."""
    folder = night_folder(night)
    first_line = FIRST_LINES[folder.rsplit("-", 3)[0]]
    audit = os.path.join(root, "results", folder, "AUDIT.md")
    if os.path.islink(audit) or not os.path.isfile(audit):
        return f"the night {folder} has no AUDIT.md: nothing of it is published before its audit " \
               "(docs/own-clients-RUN.md, \"The morning\"; docs/weekly-night.md, \"Tuesday\")"
    with open(audit, errors="replace") as f:
        first = f.readline().rstrip("\n")
    if first != first_line:
        return f"results/{folder}/AUDIT.md does not begin with {first_line!r}: the night's audit is " \
               "not passed"
    return None


def night_of(name, path):
    """The night (its folder's name) a raw file belongs to, read both from the path the manifest gives and from the
    file it resolves to; None when neither is under results/own-clients-* or results/night-*. Refused when the two
    disagree."""
    lexical = os.path.normpath(path).replace(os.sep, "/")
    resolved = os.path.relpath(os.path.realpath(os.path.join(ROOT, path)), os.path.realpath(ROOT)).replace(os.sep, "/")
    nights = {m.group(1) for m in (NIGHT_FOLDER.match(lexical), NIGHT_FOLDER.match(resolved)) if m}
    if len(nights) > 1 or (nights and lexical != resolved):
        raise SystemExit(f"{name}: {path} resolves to {resolved}: a raw file of an own-client night is published only "
                         "from where it lies")
    return nights.pop() if nights else None


def check_audit(name, night):
    why = audit_problem(ROOT, night)
    if why:
        raise SystemExit(f"{name}: {why}")


def audit_gate(root):
    """The commit hook's gate (and CI's), over a tree: no link under results/own-clients-* or results/night-*, and
    every night folder that holds any file has its AUDIT.md with its kind's first line (FIRST_LINES). Returns the problems (empty: the tree may be
    committed)."""
    problems = [f"{link}: a symbolic link under a night's folder (results/own-clients-*, results/night-*): refused"
                for link in night_links(root)]
    results = os.path.join(root, "results")
    for name in sorted(os.listdir(results)) if os.path.isdir(results) else []:
        m = NIGHT_FOLDER.match(f"results/{name}")
        top = os.path.join(results, name)
        if not m or os.path.islink(top) or not os.path.isdir(top):
            continue
        if any(files for _, _, files in os.walk(top)):
            why = audit_problem(root, m.group(1))
            if why:
                problems.append(f"results/{name}: {why}")
    return problems


def read_harness(path):
    """harness/probe.py event log: one JSON object per line."""
    with open(os.path.join(ROOT, path)) as f:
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


def read_gateway(path):
    """harness/agent_gateway.py, as published: one JSON object per line (kind start, request, end, ...). Only a check
    the run counted (one model request for its priming and for itself, both answered by the same login of the intended
    kind, by the requested model) is a check here; every other one is counted in not_counted and left out. The labels
    of the accounts that answered the counted checks are carried into the run (answered_by)."""
    with open(os.path.join(ROOT, path)) as f:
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


def parity_backfill():
    """PARITY_BACKFILL: {window file: {"versions": {key: version}, "from": {key: where it was read},
    "not_recorded": {key: why}}}; {} when there is none."""
    path = os.path.join(ROOT, PARITY_BACKFILL)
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


def parity_tools(path, start, rows, arm, client):
    """(tools, tools_missing) of one arm of a window: the versions its `versions` line records (harness/parity.py
    from PARITY_VERSIONS_SINCE), its `gateway` line's Provimux, then PARITY_BACKFILL; each version the arm needs
    (PARITY_NEEDS) that none of them gives is null, with why."""
    own = next((r.get("versions") for r in rows if r.get("kind") == "versions"), None) or {}
    gateway = next((r for r in rows if r.get("kind") == "gateway"), {})
    # a window without a scratch gateway records its settings as the text "default settings" (harness/parity.py)
    settings = gateway.get("settings") if isinstance(gateway.get("settings"), dict) else {}
    pmx = settings.get("provimux") if isinstance(settings.get("provimux"), dict) else {}
    pmx = pmx.get("version") if is_version(pmx.get("version")) else None
    back = parity_backfill().get(path, {})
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


def read_parity(path, arm):
    """One arm of a harness/parity.py window. A sample is a check only when the run counted it (`outcome` counted)
    and its priming and its check were each one model request, answered, by the requested model, with an account
    named, over the intended transport; a sample the run did not count is in not_counted. On time by the gateway's
    rule (counting_rules.late), as its controls."""
    with open(os.path.join(ROOT, path)) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    starts = [r for r in rows if r.get("kind") == "start" and r.get("tool") == "parity"]
    if len(starts) != 1:
        raise SystemExit(f"{path}: not one window of harness/parity.py")
    start = starts[0]
    if arm not in PARITY_ARMS or arm not in (start.get("arms") or []):
        raise SystemExit(f"{path}: arm {arm!r} is not a published arm of this window (one of {sorted(PARITY_ARMS)} "
                         "that the window ran)")
    if not any(r.get("kind") == "end" for r in rows):
        raise SystemExit(f"{path}: the window has no end line: not published")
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
        "prompt_tokens": target,
        **dict(zip(("tools", "tools_missing"), parity_tools(path, start, rows, arm, client))),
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


def read_run(path, arm=None):
    """The raw file of a run, by its kind: the TypeScript probe (.json), harness/probe.py, harness/agent_gateway.py or
    one arm of a harness/parity.py window (.jsonl; the manifest names the arm, and only there)."""
    if not path.endswith(".jsonl"):
        if arm is not None:
            raise SystemExit(f"{path}: arm is only for a window of harness/parity.py")
        return read_plain(path)
    with open(os.path.join(ROOT, path)) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    # A window of harness/parity.py is known by its start line, wherever the runner put it (from 2026-12-03 it writes
    # `gateway`, `versions`, then `start`).
    if any(r.get("kind") == "start" and r.get("tool") == "parity" for r in rows):
        if arm is None:
            raise SystemExit(f"{path}: a window of harness/parity.py is published one arm at a time (arm)")
        return read_parity(path, arm)
    if arm is not None:
        raise SystemExit(f"{path}: arm is only for a window of harness/parity.py")
    first = rows[0]
    return read_gateway(path) if first.get("tool") == "agent_gateway" else read_harness(path)


def read_plain(path):
    """Result file of the TypeScript probe."""
    j = json.load(open(os.path.join(ROOT, path)))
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
    request = j.get("request") or {}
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


# The rules in force (harness/counting_rules.py), written at the top of observed.json so that a reader need not know
# docs/counting-rules.md.
COUNTING_RULES = {"version": counting_rules.RULES_VERSION, "control": counting_rules.CONTROL,
                  "min_samples": counting_rules.MIN_SAMPLES, "sparse_ratio": counting_rules.SPARSE_RATIO,
                  "revive": counting_rules.REVIVE, "doc": "docs/counting-rules.md"}
# The fields counting_rules.read_run gives, in their place in every cache run, always present.
READ_RUN_KEYS = ("counts", "all_warm_through_s", "first_miss_s", "tested_from_s", "why_not", "thin_ages_s",
                 "unchecked_between_s")


def raw_counts(checks):
    """Raw counts, read by no rule: last_warm_s, the largest age with any warm check; first_all_cold_s, the smallest
    age with none. The safe value and the rest are counting_rules.read_run's."""
    ages = sorted(checks)
    warm_ages = [a for a in ages if any(checks[a])]
    cold_ages = [a for a in ages if not any(checks[a])]
    return {
        "last_warm_s": max(warm_ages) if warm_ages else None,
        "first_all_cold_s": min(cold_ages) if cold_ages else None,
    }


def counted(entry):
    """What the rules give for a run (counting_rules.read_run), over its control and checks as published (the whole
    chain's)."""
    got = counting_rules.read_run((entry["control"]["warm"], entry["control"]["total"]), entry["checks"])
    return {k: got[k] for k in READ_RUN_KEYS}


LADDER_SINCE = "2026-11-14"


def check_kinds():
    """Every client and every route has a kind, and nothing else has one."""
    if set(CLIENT_KINDS) != set(CLIENTS) or set(ROUTE_KINDS) != set(ROUTES):
        raise SystemExit("every client and every route needs a kind, and only they (CLIENT_KINDS, ROUTE_KINDS): "
                         f"clients {sorted(set(CLIENTS) ^ set(CLIENT_KINDS))}, routes {sorted(set(ROUTES) ^ set(ROUTE_KINDS))}")
    if set(CLIENT_KINDS.values()) - {"direct", "own_client", "proxy"} or set(ROUTE_KINDS.values()) - {"api_key", "login"}:
        raise SystemExit("a kind is not one of direct, own_client, proxy (clients) or api_key, login (routes)")
    for client, route in OWN_CLIENT_ROUTE.items():
        if CLIENT_KINDS.get(client) != "own_client" or ROUTE_KINDS.get(route) != "login":
            raise SystemExit(f"{client}: an own client of {route}, which is not a login")
    missing = [c for c, k in CLIENT_KINDS.items() if k == "own_client" and c not in OWN_CLIENT_ROUTE]
    if missing:
        raise SystemExit(f"own clients with no vendor's route: {missing}")


def check_own_route(name, client, route):
    """An own client measures only its vendor's login."""
    if CLIENT_KINDS.get(client) == "own_client" and OWN_CLIENT_ROUTE.get(client) != route:
        raise SystemExit(f"{name}: {client} is the own client of {OWN_CLIENT_ROUTE.get(client)}, not of {route}")


def check_answered_model(run, data):
    """M-1: a check answered by another model than the manifest's is never published under the manifest's model."""
    same = (lambda a, m: a == m) if data.get("exact_model") else same_model
    # A gateway can serve a login's models under ids with the login's provider in front (devin/swe-2-1 on the Devin
    # login); the manifest names the model as the route does (swe-2-1). Only that one provider part is set aside.
    login = data.get("gateway_login")
    own = (lambda m: m[len(login) + 1:] if m.startswith(login + "/") else m) if login else (lambda m: m)
    other = [m for m in data.get("answered_models") or [] if not same(own(m), run["model"])]
    asked = data.get("requested_model")
    if data.get("exact_model") and asked is not None and asked != run["model"]:
        raise SystemExit(f"{run['id']}: the run asked for {asked}, not the manifest's {run['model']}: not published "
                         "under that model")
    if other:
        raise SystemExit(f"{run['id']}: its checks were answered by {', '.join(other)}, not {run['model']} (a reroute): "
                         "not published under that model; the run goes in excluded")


def check_model_scan(run, data):
    """Codex, at the run's level: the probe read every session file of the run whole, at each check and at the end
    (model-scan events: final, other_models, a count, and unreadable). A run whose files name any model but the
    requested one anywhere, or could not all be read, or that ended on either, or whose end scan is missing, is not
    published."""
    if data.get("harness") != "codex":
        return
    if data.get("stop") in ("other-model", "unreadable-session"):
        raise SystemExit(f"{run['id']}: the run stopped on its session files ({data['stop']}): not published")
    scans = data.get("model_scans") or []
    if not any(s.get("final") is True for s in scans):
        raise SystemExit(f"{run['id']}: no end-of-run scan of its Codex session files (model-scan): not published")
    def clean(s):
        # The count of other models (an int, never a bool) is 0 and every session file could be read.
        return type(s.get("other_models")) is int and s["other_models"] == 0 and s.get("unreadable") is False
    if not all(clean(s) for s in scans):
        raise SystemExit(f"{run['id']}: its Codex session files name another model than {run['model']}, or could not "
                         "all be read (model-scan): the whole run is excluded")


def check_own_run(run, client, data, options):
    """The refusals of docs/own-clients.md, section 3, for a run file of harness/probe.py. Returns the written ttl."""
    ttls = data.get("written_ttls") or []
    if len(ttls) > 1:
        raise SystemExit(f"{run['id']}: its replies wrote the cache with more than one lifetime ({', '.join(ttls)})")
    written = ttls[0] if ttls else None
    asked = data.get("client_env", {}).get("CLAUDE_CODE_PROMPT_CACHE_TTL")
    if asked is not None and options.get("ttl") != asked:
        raise SystemExit(f"{run['id']}: the run set CLAUDE_CODE_PROMPT_CACHE_TTL={asked}; its options must say ttl {asked}")
    if options.get("ttl") and written and options["ttl"] != written:
        raise SystemExit(f"{run['id']}: options ask ttl {options['ttl']}, but the replies wrote {written}")
    if CLIENT_KINDS.get(client) != "own_client" or "any_cached" not in data:
        return written
    if not data["any_cached"]:
        raise SystemExit(f"{run['id']}: no reply of this own-client run reported a cached token: it measured nothing, "
                         f"and goes in excluded, not in runs")
    # A parity window's own arm runs in harness/clients.py's isolation by construction (harness/parity.py, OwnDriver),
    # which its public file does not repeat.
    if data["date"] >= OWN_CLIENTS_SINCE and data.get("isolation") != ISOLATION and not data.get("parity"):
        raise SystemExit(f"{run['id']}: an own-client run from {OWN_CLIENTS_SINCE} on must record its dedicated state "
                         f"folder, throwaway HOME and temporary working folder (isolation {json.dumps(ISOLATION)})")
    return written


# A lifetime a proxy asks the provider for on every request of a route, whatever the client sends (a proxy-kind
# client only): Provimux, as CLIProxyAPI, places the cache markers on requests from Claude logins itself and asks
# Anthropic for the 1-hour cache (the `known` row of claude-subscription / cliproxyapi; results/claude-login-2026-11-16,
# tier.jsonl). A run on such a route is filed by that lifetime: its options must hold it.
PROXY_LIFETIMES = {"claude-subscription": {"ttl": "1h"}}


def check_lifetime_reached(run, client, data, options, written):
    """A run is filed by the lifetime that reached the provider, not by the one the client asked for: `options` hold
    what the provider received, and `added_by_proxy` names the fields of it that a proxy added (the client did not
    send them). Refused: a field there that is not in the options with the same value, or that the run file records
    the client sending; a proxy's lifetime without a note to prove it; a ttl the run file shows the client did not send
    with no added_by_proxy to say who did; replies that wrote the 1-hour cache with options that do not say ttl 1h;
    a run through a proxy on a route where the proxy always asks for a lifetime (PROXY_LIFETIMES) without it."""
    added = run.get("added_by_proxy") or {}
    if added and CLIENT_KINDS.get(client) != "proxy":
        raise SystemExit(f"{run['id']}: added_by_proxy is only for a run through a proxy, not {client}")
    sent = data.get("body_extra") or {}
    for field, value in added.items():
        if options.get(field) != value:
            raise SystemExit(f"{run['id']}: added_by_proxy names {field} = {json.dumps(value)}; its options must hold "
                             "it too (options are what the provider received)")
        if field in sent:
            raise SystemExit(f"{run['id']}: added_by_proxy names {field}, which the run file records the client "
                             "sending")
    if added and not run.get("note"):
        raise SystemExit(f"{run['id']}: added_by_proxy needs a note with the proof (the proxy's source or rule, and "
                         "what the provider reported)")
    sent_ttls = data.get("sent_ttls")
    if sent_ttls is not None:
        if "ttl" in added and sent_ttls:
            raise SystemExit(f"{run['id']}: added_by_proxy names ttl, but the run file records the client sending "
                             f"ttl {', '.join(sent_ttls)}")
        if options.get("ttl") and options["ttl"] not in sent_ttls and added.get("ttl") != options["ttl"]:
            raise SystemExit(f"{run['id']}: its options say ttl {options['ttl']}, which the run file shows the client "
                             "did not send: added_by_proxy must say that the proxy asked for it")
    if written == "1h" and options.get("ttl") != "1h":
        raise SystemExit(f"{run['id']}: its replies wrote the 1-hour cache: its options must say ttl 1h, the lifetime "
                         "that reached the provider (with added_by_proxy where a proxy asked for it)")
    if CLIENT_KINDS.get(client) == "proxy":
        for field, value in PROXY_LIFETIMES.get(run["route"], {}).items():
            if options.get(field) != value:
                raise SystemExit(f"{run['id']}: the proxy asks for {field} {value} on every request of "
                                 f"{run['route']}: its options must say so (added_by_proxy where the client did not "
                                 "send it)")


# --- client versions, stale runs and the proof (docs/proof.md) ------------------------------------------------------

# The versions a run of each client must name to say what sent its requests (the proof's P3: "with the versions
# recorded"). A gateway's version is `provimux`, or `cliproxyapi` for CLIProxyAPI before it became Provimux.
TOOLS_NEEDED = {"pi+cliproxyapi": ("pi", "pi_provimux", "provimux"), "pi": ("pi",), "cliproxyapi": ("probe", "provimux"),
                "direct": ("probe",), **{c: ("client",) for c, k in CLIENT_KINDS.items() if k == "own_client"}}


def tools_missing(tools, client, given=None):
    """{key: why} of each version the run's client needs (TOOLS_NEEDED) that its tools leave null; `given`: the
    reasons the raw file's reader found (a window's backfill), kept where they apply."""
    out = {}
    for key in TOOLS_NEEDED.get(client, ()):
        if tools.get(key) or (key == "provimux" and tools.get("cliproxyapi")):
            continue
        out[key] = (given or {}).get(key) or "not recorded by the harness that ran it"
    return out


# The proof's P3 and the stale-run rule (docs/counting-rules.md, I6): measured on or after this day, and through
# Provimux of this version or later (not CLIProxyAPI 8.0.53, not Provimux 8.1.7).
STALE_BEFORE = "2026-11-24"
STALE_GATEWAY = (8, 1, 8)
GATEWAY_CLIENTS = ("pi+cliproxyapi", "cliproxyapi")


def gateway_version(tools):
    """(version tuple, text) of the gateway a run went through: Provimux's (8.1.8-pmx.1 -> (8, 1, 8)), CLIProxyAPI's,
    or (None, None) when the run records none."""
    text = tools.get("provimux") or tools.get("cliproxyapi")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", text or "")
    return (tuple(int(x) for x in m.groups()) if m else None), text


def gateway_problem(tools, date=None):
    """Why a run through a gateway is not through Provimux STALE_GATEWAY or later, or None. `date`: the run's day (a
    run before PROVIMUX_SINCE that names no gateway went through CLIProxyAPI)."""
    version, text = gateway_version(tools)
    if tools.get("cliproxyapi") and not tools.get("provimux"):
        return f"through CLIProxyAPI {text}, before Provimux"
    if version is None and date and date < PROVIMUX_SINCE:
        return f"through CLIProxyAPI (before Provimux, {PROVIMUX_SINCE})"
    if version is None:
        return "through a gateway whose version is not recorded"
    if version < STALE_GATEWAY:
        return f"through Provimux {text}, older than {'.'.join(map(str, STALE_GATEWAY))}"
    return None


def stale_reason(e):
    """Why a run is stale (I6), or None: measured before STALE_BEFORE, or through a gateway that is not Provimux
    STALE_GATEWAY or later."""
    if e["date"] < STALE_BEFORE:
        return f"measured on {e['date']}, before {STALE_BEFORE}"
    if e["client"] in GATEWAY_CLIENTS:
        return gateway_problem(e["tools"], e["date"])
    return None


def request_setting(e):
    """The run's route, client, model and request setting without the size band: the runs a newer current run of the
    same setting retires when they are stale, whatever their size."""
    return (e["route"], e["client"], e["model"], counting_rules.setting_id(e["options"], e.get("added_by_proxy")))


# The proof (docs/proof.md; the owner's bar, P1 to P5): which clients people use on each route, each by itself. On a
# login the vendor's client, Pi direct where Pi has a provider for the login, and Pi through Provimux; on a key Pi
# direct and Pi through Provimux.
PI_DIRECT_LOGINS = ("claude-subscription", "codex-subscription")   # Pi's anthropic and openai-codex providers


def proof_clients(route):
    if ROUTE_KINDS[route] == "api_key":
        return ["pi", "pi+cliproxyapi"]
    own = [c for c, r in OWN_CLIENT_ROUTE.items() if r == route]
    return own + (["pi"] if route in PI_DIRECT_LOGINS else []) + ["pi+cliproxyapi"]


# Where the bar cannot apply to a client, and why (the plan of 2026-12-01, section 1.1): (route, client, model pattern,
# lifetimes asked (None: none asked) or "*", the reason).
NOT_APPLICABLE = (
    ("claude-subscription", "pi+cliproxyapi", "*", (None, 300),
     "through Provimux every cache mark on a Claude login is written for 1 hour, so Pi through Provimux has no "
     "5-minute value (docs/cache-parity.md, 2.2)"),
    ("devin", "devin-cli", "gpt-*", "*", "the Devin CLI reports no cached tokens on GPT models"),
)
PROOF_TOKENS = {"claude-subscription": 32000}   # the realistic size: 24,000 tokens, 32,000 on the Claude plan
PROOF_TOKENS_DEFAULT = 24000
PROOF_SINCE = STALE_BEFORE


def not_applicable(route, model, lifetime):
    import fnmatch
    return {c: why for r, c, pattern, lifetimes, why in NOT_APPLICABLE
            if r == route and fnmatch.fnmatchcase(model.lower(), pattern) and (lifetimes == "*" or lifetime in lifetimes)}


def cache_value(e):
    """The value a cache run gives: its route, model and the lifetime it asked (None: none asked, the default)."""
    return e["route"], e["model"], documented_ages.asked_lifetime_s(e["options"])


def cache_reasons(e):
    """Why one cache run is no proof by itself (P1, P3 to P5, and whether its client is one of the route's), as
    "code: words"; [] when it is."""
    out = []
    if e["client"] not in proof_clients(e["route"]):
        out.append(f"not_a_client_people_use: {e['client']} is not a client people use on {e['route']} (only "
                   f"{', '.join(proof_clients(e['route']))})")
    if e.get("retired_by"):
        out.append(f"stale: {e['stale']}; {e['retired_by']} replaces it")
    elif not e["stands"]:
        out.append("not_standing: " + (f"held back ({e['why_not']})" if not e["counts"] else
                                       "another run of its setting gives the value"))
    if e["date"] < PROOF_SINCE:
        out.append(f"before_{PROOF_SINCE}: measured on {e['date']}")
    if e["client"] in GATEWAY_CLIENTS:
        why = gateway_problem(e["tools"], e["date"])
        if why:
            out.append(f"old_gateway: {why}")
    if e.get("tools_missing"):
        out.append(f"versions_not_recorded: {', '.join(sorted(e['tools_missing']))}")
    target = PROOF_TOKENS.get(e["route"], PROOF_TOKENS_DEFAULT)
    evidence = e.get("_size_evidence") or {}
    stopped = bool(evidence.get("stopped_at_control"))
    if stopped:
        # the run's own control read nothing from the cache, so it ended there (the method): it primed no sample, so
        # the size its samples were primed at is not what it lacks; a size it did record is still judged below, and a
        # run it continues answers for its own checks
        cont = (f"; the checks published with it are those of {e['continues']}, which it continues"
                if e.get("continues") else "")
        out.append(f"stopped_at_cold_control: its control read nothing from the cache, so it ended there and primed "
                   f"no sample{cont}")
    if stopped and e.get("prompt_tokens") is None:
        pass
    elif e.get("prompt_tokens") is None and evidence.get("recorded"):
        # the run records sizes, but not the one its samples were primed at (P4 needs the whole run's)
        out.append(f"size_not_established: the run records {'; '.join(evidence['recorded'])}; not "
                   f"{evidence['missing']}, so the size its samples were primed at is not established")
    elif e.get("prompt_tokens") is None:
        out.append("size_not_recorded: the run records no prompt size")
    elif e["prompt_tokens"] < target * (1 - PROMPT_TOLERANCE):
        out.append(f"size_below_realistic: {e['prompt_tokens']:,} tokens, the bar is {target:,} within 3%")
    elif e["prompt_tokens"] > target * (1 + PROMPT_TOLERANCE):
        out.append(f"size_above_realistic: {e['prompt_tokens']:,} tokens, the bar is {target:,} within 3%")
    if not e["counts"]:
        out.append(f"counting_rules: held back ({e['why_not']})")
    if e["thin_ages_s"]:
        out.append(f"thin_ages: {', '.join(age_label(a) for a in e['thin_ages_s'])} checked fewer than "
                   f"{counting_rules.MIN_SAMPLES} times")
    if e["unchecked_between_s"]:
        out.append("ages_jump: nothing checked from {} to {}".format(*map(age_label, e["unchecked_between_s"])))
    if e["unchecked_documented_age_s"]:
        out.append(f"documented_age_unchecked: {age_label(e['unchecked_documented_age_s'])}")
    elif e["first_miss_s"] != 0:
        lifetimes = documented_ages.documented_lifetimes(e["route"], e["model"], e["options"],
                                                         written_ttl=e.get("written_ttl"))
        # only the ages that could change the value: below the run's first miss (after it the walk has ended)
        lacks = [a for a in documented_ages.missing_from_plan([c["age_s"] for c in e["checks"] if c["total"]], lifetimes)
                 if e["first_miss_s"] is None or a < e["first_miss_s"]]
        if lacks:
            out.append(f"documented_ages_missing: not checked at {', '.join(age_label(int(a)) for a in lacks)} "
                       "(each documented lifetime and the age after it)")
    return out


def proof(own_reasons, clients, present, na):
    """The published proof of one value: met when the item meets the bar by itself and every client people use on
    the route (but those the bar cannot apply to) has an item of the value that does."""
    missing = [c for c in clients if c not in present and c not in na]
    reasons = list(own_reasons) + [f"client_missing: no run through {c} meets the bar" for c in missing]
    out = {"met": not reasons, "clients_present": [c for c in clients if c in present],
           "clients_missing": missing, "reasons": reasons}
    if na:
        out["not_applicable"] = dict(sorted(na.items()))
    return out


def cache_proofs(entries):
    """`proof` on every cache run: its own reasons, and the clients of its value (route, model, lifetime asked) that
    have a run meeting the bar by itself."""
    own = {e["id"]: cache_reasons(e) for e in entries}
    present = {}
    for e in entries:
        if not own[e["id"]]:
            present.setdefault(cache_value(e), set()).add(e["client"])
    for e in entries:
        route, model, lifetime = cache_value(e)
        e["proof"] = proof(own[e["id"]], proof_clients(route), present.get(cache_value(e), set()),
                           not_applicable(route, model, lifetime))


# Windows and output limits (the plan, 1.1): measured since PROOF_SINCE through the path that could cap them, Pi through
# Provimux; a walk of harness/limits.py through a scratch Provimux (client cliproxyapi) is that path's request, and
# stands for it. A refusal that names or bounds the window counts.
LIMITS_CLIENT = "pi+cliproxyapi"


# A refusal that bounds the window: the provider says the input passes the model's context window ("Your input exceeds
# the context window", "prompt is too long: N tokens > M maximum", "maximum context length is N tokens"). A rate
# limit (429), a server error or a refusal of the request for another reason bounds nothing; nor does a refusal that
# only mentions the context window ("Unsupported parameter: context window cannot be configured for this model"): the
# message must say the input passes it, or name the window's size as the most a request may hold.
CONTEXT_REFUSAL = re.compile(
    r"exceed(?:s|ed)?\s+(?:the\s+|this\s+)?(?:model's\s+)?(?:maximum\s+)?context\s+(?:window|length)"
    r"|context\s+(?:window|length)\s+(?:of\s+\d+\s+tokens\s+)?(?:was\s+|is\s+|has\s+been\s+)?exceeded"
    r"|maximum\s+context\s+length\s+is\s+\d+"
    r"|prompt\s+is\s+too\s+long|input\s+is\s+too\s+long|too\s+many\s+input\s+tokens", re.I)
# a refusal of a parameter, whatever it names, is no refusal of the input's size
NOT_A_WINDOW_REFUSAL = re.compile(r"unsupported\s+parameter|unknown\s+parameter|unrecognized\s+(?:request\s+)?"
                                  r"(?:argument|parameter|field)|cannot\s+be\s+configured|invalid\s+parameter", re.I)


def window_refusal(status, message):
    message = message or ""
    return (status in (400, 413) and bool(CONTEXT_REFUSAL.search(message))
            and not NOT_A_WINDOW_REFUSAL.search(message))


def refusal_of(row):
    """(status, message) of a raw limits row's refusal: its own, or its context step's (ctx: [status, message])."""
    if refused(row):
        return row.get("status"), row.get("message") or ""
    ctx = row.get("ctx")
    if isinstance(ctx, list) and len(ctx) >= 2 and ctx[0] != 200:
        return ctx[0], str(ctx[1])
    return None


def limits_proofs(rows, starts):
    """`proof` on every limits row. `starts`: {(source, model): the walk's first row} (its tags name the gateway),
    joined by the raw model id of the row's evidence (`_row_models`; the walk's own, `devin/swe-2-1`), else by its
    public one. `_refusals`, where given: the (status, message) of each refusal its window rests on."""
    own = {}
    for i, r in enumerate(rows):
        out = []
        if r["client"] not in GATEWAY_CLIENTS:
            out.append(f"not_through_provimux: {r['client']} is not the path that could cap the window (Pi through "
                       "Provimux)")
        if (r.get("date") or "") < PROOF_SINCE:
            out.append(f"before_{PROOF_SINCE}: measured on {r.get('date')}")
        if r["client"] in GATEWAY_CLIENTS:
            start = next((starts[(r["source"], m)] for m in [*(r.get("_row_models") or []), r["model"]]
                          if (r["source"], m) in starts), {})
            tags = start.get("tags") or {}
            m = re.match(r"(?:Provimux Version: )?(\S+)", tags.get("provimux") or "")
            why = gateway_problem({"provimux": m.group(1) if m else None}, r.get("date"))
            if why:
                out.append(f"old_gateway: {why}")
        if r.get("input_refused") is None and r.get("context") is None:
            out.append("no_refusal: nothing refused bounds the window (input_accepted is a floor)")
        elif "_refusals" in r and not any(window_refusal(*x) for x in r["_refusals"]):
            got = "; ".join(sorted({f"HTTP {s}: {(m or '')[:80]}" for s, m in r["_refusals"]})) or "none"
            out.append(f"no_window_refusal: the refusal at the published bound does not say the input passes the "
                       f"context window ({got}); only such a refusal, of the request at that bound, bounds it")
        own[i] = out
    present = {}
    for i, r in enumerate(rows):
        if not own[i]:
            present.setdefault((r["route"], r["model"]), set()).add(LIMITS_CLIENT)
    for i, r in enumerate(rows):
        r["proof"] = proof(own[i], [LIMITS_CLIENT], present.get((r["route"], r["model"]), set()), {})


def known_proof(item):
    return proof(["not_measured: follows from how requests are built, not from a measurement"], [], set(), {})


def build_cache(manifest):
    links = night_links(ROOT)
    if links:
        raise SystemExit(f"{links[0]}: a symbolic link under a night's folder: nothing is built while one is there")
    entries = []
    for run in manifest["runs"]:
        path = run["file"]
        night_of(run["id"], path)  # before the file is read: a link out of a night or into one is refused
        data = read_run(path, run.get("arm"))
        if data.get("parity") and (data["route"] != run["route"] or data["requested_model"] != run["model"]):
            raise SystemExit(f"{run['id']}: the window measured {data['route']} {data['requested_model']}, not the "
                             f"manifest's {run['route']} {run['model']}")
        client = run.get("client") or data["client"]
        # The client is the raw file's: the manifest may name it again, never another one.
        if data.get("client") and run.get("client") and run["client"] != data["client"]:
            raise SystemExit(f"{run['id']}: the manifest says client {run['client']}, its raw file records "
                             f"{data['client']}")
        if CLIENT_KINDS.get(client) == "own_client" and not data.get("client"):
            raise SystemExit(f"{run['id']}: an own-client entry needs a raw file of harness/probe.py that records the "
                             f"client; {path} records none")
        if data.get("own_since") and data["checks"] and not any(data["control"]):
            # An own-client run's samples (harness/probe.py, from OWN_CLIENTS_SINCE) count only beside a valid warm
            # control (not late, one model request): without one, nothing shows that the cache was observable when
            # they were primed. (Earlier runs, published before the rule, are as they were.)
            n = sum(len(v) for v in data["checks"].values())
            raise SystemExit(f"{run['id']}: no valid warm control (valid controls {len(data['control'])}, warm 0; "
                             f"late {data['control_late']}, invalid {data['control_invalid']}): its {n} samples are "
                             "not counted; the whole run goes in excluded")
        if data.get("stop") == "tier-changed":
            raise SystemExit(f"{run['id']}: the run stopped because its replies changed the lifetime they wrote "
                             f"(tier-changed); its checks mix two lifetimes: it goes in excluded")
        if client not in CLIENTS or run["route"] not in ROUTES:
            raise SystemExit(f"{run['id']}: unknown client or route")
        check_own_route(run["id"], client, run["route"])
        options = dict(run.get("options") or {})
        written = check_own_run(run, client, data, options)
        check_lifetime_reached(run, client, data, options, written)
        check_answered_model(run, data)
        night = night_of(run["id"], path)
        if night:
            check_audit(run["id"], night)  # whatever the run's date or client: its night is audited first
        elif CLIENT_KINDS.get(client) == "own_client" and data.get("own_since"):
            raise SystemExit(f"{run['id']}: an own-client run is published only from results/own-clients-<date>/ or "
                             f"results/night-<date>/ (its audited night); {path} is not there")
        if CLIENT_KINDS.get(client) == "own_client" and data.get("own_since"):
            check_model_scan(run, data)
        # A run file that records its extra body fields: each must be in the manifest's options, as sent, or in
        # removed_by_proxy: a field the client sent that is shown not to reach the provider on this route and build
        # (options are what the provider received; the proof goes in the run's note).
        removed = run.get("removed_by_proxy") or {}
        sent = data.get("body_extra") or {}
        for field, value in sent.items():
            if options.get(field) != value and removed.get(field) != value:
                raise SystemExit(f"{run['id']}: the run file sent {field} = {json.dumps(value)}; its options in "
                                 f"{MANIFEST} must say so, or removed_by_proxy where the proxy removes it")
        for field, value in removed.items():
            if sent.get(field) != value or field in options:
                raise SystemExit(f"{run['id']}: removed_by_proxy names {field} = {json.dumps(value)}, which the run "
                                 f"file does not record as sent, or which is also in its options")
        if removed and not run.get("note"):
            raise SystemExit(f"{run['id']}: removed_by_proxy needs a note with the proof of the removal")
        if data.get("effort") and "reasoning" not in options:
            options["reasoning"] = data["effort"]
        entry = {
            "id": run["id"],
            "route": run["route"],
            "client": client,
            "model": run["model"],
            "models_dev": run.get("models_dev"),
            "base_model": run.get("base_model"),
            "options": options,
            "setting_id": counting_rules.setting_id(options, run.get("added_by_proxy"),
                                                     counting_rules.size_band(data.get("prompt_tokens"))),
            "date": data["date"],
            "source": path,
            "control": {"warm": sum(data["control"]), "total": len(data["control"])},
            "checks": [
                {"age": age_label(age), "age_s": age, "warm": sum(v), "total": len(v)}
                for age, v in sorted(data["checks"].items())
            ],
            "late_excluded": data["late"],
            **{k: None for k in READ_RUN_KEYS},  # set once the chain is merged (counted)
            "unchecked_documented_age_s": None,
            **raw_counts(data["checks"]),
            "tools": tools_of(run, client, data),
            "prompt_tokens": data.get("prompt_tokens"),
            "_size_evidence": data.get("size_evidence"),
        }
        missing = tools_missing(entry["tools"], client, data.get("tools_missing"))
        if missing:
            entry["tools_missing"] = missing
        if written:
            entry["written_ttl"] = written
        if data.get("gateway"):
            entry["answered_by"] = data["answered_by"]
            entry["not_counted"] = data["not_counted"]
        if data.get("parity"):
            entry["not_counted"] = data["not_counted"]
            entry["parity_arm"] = run["arm"]
        # From 14 November 2026 every evaluation starts the same way: a control (the prompt sent again at once), then
        # 2.5 minutes as its first age. A run that continues another one carries on from where that one stopped. A run
        # whose control missed has no ages by the method (it ends at the control), as cpa-8.0.53/D6 and O1 before that
        # date. The rule reads the run's own control, never a chain's: only a run whose every control missed may have no
        # ages. A mixed control (some hit) showed the cache, so the run must go on to its ages like one whose control hit.
        control_missed = bool(data["control"]) and not any(data["control"]) and not data["checks"]
        if control_missed:
            # it ended at its cold control: no sample was primed, so no samples' size is missing (the proof says why
            # it is no proof: the stop, not the size)
            entry["_size_evidence"] = {**(entry["_size_evidence"] or {}), "stopped_at_control": True}
        # A run of harness/agent_gateway.py may instead give its ages by the documented lifetimes it brackets: the
        # manifest says so (first_ages), and the run's own youngest age is published as it is (tested from there).
        # A parity window's ages are its pair's, around the documented lifetime (harness/parity.py, which the runners'
        # ladder and jump refusals do not apply to): tested from its youngest age, as such a run.
        planned = (data.get("gateway") and run.get("first_ages")) or data.get("parity")
        if run.get("first_ages") and not data.get("gateway"):
            raise SystemExit(f"{run['id']}: first_ages is only for runs of harness/agent_gateway.py")
        if entry["date"] >= LADDER_SINCE and not run.get("continues") and not control_missed and not planned:
            first = min(data["checks"]) if data["checks"] else None
            if not data["control"] or first != 150:
                raise SystemExit(f"{run['id']}: an evaluation must start with a control and a check at 2.5 minutes "
                                 f"(control checks: {len(data['control'])}, first age: {first} s)")
        if planned and not data["control"]:
            raise SystemExit(f"{run['id']}: first_ages needs a control like any run")
        for key in ("requires", "lacks", "note", "continues", "removed_by_proxy", "added_by_proxy", "first_ages"):
            if run.get(key):
                entry[key] = run[key]
        entry["_started"] = data["started"]
        entry["_checks"] = data["checks"]
        entry["_control"] = list(data["control"])
        entries.append(entry)

    # "continues": a run that adds checks to an earlier one (older ages, or more samples of an age; same route,
    # client, model and options). Its `checks` and its three summary numbers then cover the earlier run too, and the
    # runs that one continues, so the entry stays consistent in itself for a reader that doesn't know the field (a
    # run with only cold, old ages would otherwise read as "never cached"). Its `control` is likewise every control of
    # the chain, each run's own counted once (warm and total summed; a missed one stays a miss beside one that hit).
    by_id = {e["id"]: e for e in entries}
    for e in sorted(entries, key=lambda e: e["_started"]):
        e["_merged"] = e["_checks"]
        e["_merged_control"] = e["_control"]
        if "continues" not in e:
            continue
        base = by_id.get(e["continues"])
        same = base and all(base.get(k) == e.get(k) for k in ("route", "client", "model", "options", "added_by_proxy"))
        if not same or "_merged" not in base:
            raise SystemExit(f"{e['id']}: continues {e['continues']}, which is missing, differs, or started later")
        merged = {age: list(v) for age, v in base["_merged"].items()}
        for age, v in e["_checks"].items():
            merged.setdefault(age, []).extend(v)
        e["_merged"] = merged
        e["_merged_control"] = base["_merged_control"] + e["_control"]
        e["control"] = {"warm": sum(e["_merged_control"]), "total": len(e["_merged_control"])}
        e["checks"] = [{"age": age_label(age), "age_s": age, "warm": sum(v), "total": len(v)} for age, v in sorted(merged.items())]
        e.update(raw_counts(merged))

    # When the run counts and what it gives (docs/counting-rules.md, section 2.5): the control first, two on-time
    # checks an age, a jump marked. One walk, here; providers.dev reads the result.
    for e in entries:
        e.update(counted(e))

    # A run warm through an age below a documented lifetime of its route (or of the lifetime it asked), whose next
    # age checked is above it and not fully warm, never checked that lifetime: its safe value falls short of it only
    # for that. Its numbers stay as measured; `unchecked_documented_age_s` says which documented age is still to be
    # checked (the shortest, where two are), so that providers.dev can say so (harness/documented_ages.py).
    for e in entries:
        lifetimes = documented_ages.documented_lifetimes(e["route"], e["model"], e["options"],
                                                         written_ttl=e.get("written_ttl"))
        gaps = documented_ages.unchecked_documented_ages(e["checks"], lifetimes)
        # A run that ended at its control (first miss 0) is not changed by checking that age: no mark.
        e["unchecked_documented_age_s"] = gaps[0] if gaps and e["first_miss_s"] != 0 else None

    # "latest": the newest run of the same route, client, model and setting: options, the fields a proxy added (a run
    # whose client asked for a lifetime is not replaced by one where the proxy did, nor the other way round) and the
    # prompt's size band (a 2.9k run never replaces a 24k one): one setting_id.
    def same_setting(e):
        return (e["route"], e["client"], e["model"], e["setting_id"])
    # A stale run (from before STALE_BEFORE, or through a gateway older than Provimux STALE_GATEWAY) no longer stands
    # once a newer run of its request setting exists, at any size, that is not stale itself, counts by the current
    # rules and itself stands in the end (docs/counting-rules.md, I6): a run that gives no value never retires one that
    # does, nor does one that another run of its setting stands over. It stays in the file as history: `stale` says
    # why, `retired_by` names the newest such run.
    current = {}
    for e in entries:
        e["stale"] = stale_reason(e)
        if not e["stale"] and e["counts"]:
            current.setdefault(request_setting(e), []).append(e)
    newest = {}
    for e in entries:
        key = same_setting(e)
        if key not in newest or e["_started"] > newest[key]["_started"]:
            newest[key] = e
    # A run whose size is not known (no band) cannot say it measured another size than a newer run of its options: a
    # newer run of the same options at any size replaces it, as before the size joined the setting (latest), and so
    # does one that counts (stands).
    unsized = {}
    for e in entries:
        unsized.setdefault(same_setting(e)[:3] + (counting_rules.setting_id(e["options"], e.get("added_by_proxy")),),
                           []).append(e)

    def resolve_stands(retired):
        """Set `stands` and `latest` of every run, the runs in `retired` set aside."""
        groups = {}
        for e in entries:
            if e["id"] not in retired:
                groups.setdefault(same_setting(e), []).append(e)
        # "stands": the run that gives its setting's value, the newest that counts (counting_rules.standing): where the
        # newest is held back, an older one that counts still stands (docs/counting-rules.md, I4); an arm of a
        # side-by-side window never stands over a denser run of its setting that counts (D3 of 2026-12-01).
        standing = {key: counting_rules.standing([{"id": e["id"], "started": e["_started"], "counts": e["counts"],
                                                   "parity": bool(e.get("parity_arm")),
                                                   "ages": sum(1 for c in e["checks"] if c["total"])}
                                                  for e in runs]) for key, runs in groups.items()}
        for e in entries:
            key = same_setting(e)
            e["stands"] = standing.get(key) == e["id"]
            e["latest"] = newest[key] is e
            if e.get("prompt_tokens") is None or counting_rules.size_band(e["prompt_tokens"]) is None:
                later = [o for o in unsized[key[:3] + (counting_rules.setting_id(e["options"],
                                                                                 e.get("added_by_proxy")),)]
                         if o is not e and o["_started"] > e["_started"]]
                e["latest"] = e["latest"] and not later
                e["stands"] = e["stands"] and not any(o["counts"] for o in later)

    def newer_current(e):
        return [o for o in current.get(request_setting(e), []) if o["_started"] > e["_started"]] if e["stale"] else []

    # Every stale run with a newer current run that counts is set aside first; then, until nothing changes, one whose
    # newer current runs all fail to stand comes back (it may then stand over them). Only ever fewer are set aside, so
    # this ends, and at its end every run set aside has a replacement that stands.
    retired = {e["id"] for e in entries if newer_current(e)}
    while True:
        resolve_stands(retired)
        back = {e["id"] for e in entries if e["id"] in retired and not any(o["stands"] for o in newer_current(e))}
        if not back:
            break
        retired -= back
    for e in entries:
        standing_newer = [o for o in newer_current(e) if o["stands"]]
        e["retired_by"] = (max(standing_newer, key=lambda o: o["_started"])["id"]
                           if e["id"] in retired and standing_newer else None)
    for e in entries:
        del e["_started"], e["_checks"], e["_merged"], e["_control"], e["_merged_control"]
        if not e["stale"]:
            del e["stale"], e["retired_by"]
        elif not e["retired_by"]:
            del e["retired_by"]
    cache_proofs(entries)
    for e in entries:
        del e["_size_evidence"]
    entries.sort(key=lambda e: (e["route"], e["model"], e["client"], e["date"], e["id"]))
    return entries


# The fields of a limits row that count tokens, as providers.dev reads them (site/src/core/schema.ts, ObservedLimit).
LIMIT_TOKEN_FIELDS = ("context", "output", "input_accepted", "input_refused", "input_read", "output_accepted")
LIMIT_KEYS = ("route", "client", "model", "models_dev", "base_model", *LIMIT_TOKEN_FIELDS, "note", "date")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def raw_n(row):
    """The size of a request in filler words. The 2026-11-08 Devin rows carry it only in their kind (devin-gpt-925000)."""
    if isinstance(row.get("n"), int):
        return row["n"]
    m = re.search(r"-(\d+)$", row.get("kind") or "")
    return int(m.group(1)) if m else None


def refused(row):
    return row.get("status") is not None and row.get("status") != 200


def check_evidence(rows, item, name):
    """Every number in a limits entry must be backed by a row of the raw limits file. Returns the rows that back it
    and the values each piece of evidence proves ({field: value})."""
    used, proves = [], {}

    def prove(field, value):
        proves.setdefault(field, set()).add(value)

    for ev in item["evidence"]:
        model = ev["row_model"]
        mine = [r for r in rows if r.get("model") == model]
        if "accepted" in ev:
            hits = [r for r in mine if r.get("status") == 200 and r.get("promptTokens") == ev["accepted"]]
            prove("input_accepted", ev["accepted"])
        elif "read" in ev:
            # A request with a code word before the filler and one after it, both returned: the input was read to the end.
            words = ev.get("words") or []
            hits = [r for r in mine if r.get("kind") == "recall" and r.get("status") == 200
                    and r.get("promptTokens") == ev["read"] and words and all(w in (r.get("reply") or "") for w in words)]
            prove("input_read", ev["read"])
        elif "refused_tokens" in ev:
            # A refusal that states no count: its size in filler words, converted with tokens = per_n × N + overhead,
            # which every accepted request of the same model in the file must fit exactly.
            per, over, size = ev["per_n"], ev["overhead"], ev["refused_n"]
            if per * size + over != ev["refused_tokens"]:
                raise SystemExit(f"{name}: {per} × {size} + {over} is not {ev['refused_tokens']}")
            hits = [r for r in mine if refused(r) and raw_n(r) == size]
            fits = [r for r in mine if r.get("status") == 200 and isinstance(r.get("promptTokens"), int) and r["promptTokens"] > 0
                    and raw_n(r) is not None and r.get("kind") not in ("output", "output-step")]
            if not fits or any(per * raw_n(r) + over != r["promptTokens"] for r in fits):
                raise SystemExit(f"{name}: the accepted requests of {model} do not fit tokens = {per} × N + {over}")
            prove("input_refused", ev["refused_tokens"])
        elif "refused_stated" in ev:
            # A refusal that states its own count ("The input (1050182 tokens) exceeds ...").
            hits = [r for r in mine if refused(r) and re.search(rf"\b{ev['refused_stated']} tokens", r.get("message") or "")]
            prove("input_refused", ev["refused_stated"])
        elif "refused_n" in ev:
            hits = [r for r in mine if refused(r) and r.get("n") == ev["refused_n"]]
        elif "refused_kind" in ev:
            hits = [r for r in mine if refused(r) and r.get("kind") == ev["refused_kind"]]
        elif "output_step" in ev:
            hits = [r for r in mine if r.get("status") == 200 and r.get("maxTokens") == ev["output_step"]]
            prove("output_accepted", ev["output_step"])
        elif "message_has" in ev:
            hits = [r for r in mine if ev["message_has"] in (r.get("message") or "")]
            for n in re.findall(r"\d+", ev["message_has"]):
                prove("named", int(n))
        elif "ctx_message_has" in ev:
            hits = [r for r in mine if ev["ctx_message_has"] in str((r.get("ctx") or ["", ""])[1])]
            for n in re.findall(r"\d+", ev["ctx_message_has"]):
                prove("named", int(n))
        else:
            hits = []
        if not hits:
            raise SystemExit(f"{name}: no raw row backs {ev}")
        used.extend(hits)
    return used, proves


def check_limit(entry, name):
    """What providers.dev refuses in a limits row (site/design/usable-input-window.md, sections 6 and 9)."""
    if entry["route"] not in ROUTES or entry["client"] not in CLIENTS:
        raise SystemExit(f"{name}: unknown route or client")
    check_own_route(name, entry["client"], entry["route"])
    # No own-client input limit is published for now: the first night measures none, and harness/client_limits.py is
    # not yet trusted (review of own-clients, finding 11). A login's input limits stay the proxy's.
    if CLIENT_KINDS.get(entry["client"]) == "own_client" and not OWN_CLIENT_LIMITS:
        raise SystemExit(f"{name}: own-client input limits are not published yet (harness/client_limits.py is not yet "
                         f"trusted); the login's limits stay the proxy's")
    # When they are: a row counts only where the provider refused. An input_accepted alone (a walk that ended at a cap
    # of the client's) would stand in front of the proxy's refusal and publish less than the login accepts.
    if CLIENT_KINDS.get(entry["client"]) == "own_client" and entry.get("context") is None and entry.get("input_refused") is None:
        raise SystemExit(f"{name}: an own client's limits row needs context or input_refused, from the provider's refusal")
    for field in LIMIT_TOKEN_FIELDS:
        value = entry.get(field)
        if value is not None and not (isinstance(value, int) and not isinstance(value, bool) and value >= 0):
            raise SystemExit(f"{name}: {field} {value!r} is not a token count (a whole number, 0 or more)")
    accepted, refused_, named, read = (entry.get(k) for k in ("input_accepted", "input_refused", "context", "input_read"))
    if refused_ is not None and accepted is None:
        raise SystemExit(f"{name}: input_refused {refused_} with no input_accepted from the same walk")
    if accepted is not None and refused_ is not None and not accepted < refused_:
        raise SystemExit(f"{name}: input_accepted {accepted} is not below input_refused {refused_}")
    if accepted is not None and named is not None and accepted > named:
        raise SystemExit(f"{name}: input_accepted {accepted} is above context {named}")
    if read is not None and accepted is None:
        raise SystemExit(f"{name}: input_read {read} with no input_accepted")
    if read is not None and read > accepted:
        raise SystemExit(f"{name}: input_read {read} is above input_accepted {accepted}")
    if not any(entry.get(f) is not None for f in LIMIT_TOKEN_FIELDS):
        raise SystemExit(f"{name}: no limit in the row")
    if entry.get("date") is not None and not (isinstance(entry["date"], str) and DATE.fullmatch(entry["date"])):
        raise SystemExit(f"{name}: date {entry.get('date')!r} is not YYYY-MM-DD")
    if entry.get("note") is not None and not isinstance(entry["note"], str):
        raise SystemExit(f"{name}: note is not text")


def check_limit_provenance(item, used, name):
    """An own client's row rests only on raw rows that its own walk wrote (harness/client_limits.py records the
    client in every row): a proxy's refusal never becomes an own client's limit."""
    if CLIENT_KINDS.get(item["client"]) != "own_client":
        return
    other = sorted({str(r.get("client")) for r in used if r.get("client") != item["client"]})
    if other:
        raise SystemExit(f"{name}: its evidence rows were written by {', '.join(other)}, not by {item['client']}")


def build_limits(manifest):
    files = {}
    out = []
    seen = set()
    for item in manifest["limits"]:
        name = f"limits row {item.get('route')} / {item.get('client')} / {item.get('model')}"
        unknown = set(item) - set(LIMIT_KEYS) - {"evidence", "file"}
        if unknown:
            raise SystemExit(f"{name}: unknown keys {sorted(unknown)}")
        key = (item["route"], item["client"], item["model"])
        if key in seen:
            raise SystemExit(f"{name}: two rows with the same route, client and model (one row each; a new walk replaces it)")
        seen.add(key)
        check_limit(item, name)
        path = item.get("file") or manifest["limits_file"]
        if path not in files:
            files[path] = [json.loads(line) for line in open(os.path.join(ROOT, path)) if line.strip()]
        used, proves = check_evidence(files[path], item, name)
        check_limit_provenance(item, used, name)
        # Every token count of the row is one that a piece of its evidence proves.
        for field in ("input_accepted", "input_refused", "input_read", "output_accepted"):
            if item.get(field) is not None and item[field] not in proves.get(field, ()):
                raise SystemExit(f"{name}: {field} {item[field]} is not backed by its evidence")
        for field in ("context", "output"):
            if item.get(field) is not None and item[field] not in proves.get("named", ()):
                raise SystemExit(f"{name}: {field} {item[field]} is not named in a raw row's message")
        # The date: the day the requests were sent, from the raw rows (the newest that backs the row). Only rows that
        # carry no time may take it from the manifest.
        days = sorted({r["at"][:10] for r in used if isinstance(r.get("at"), str)})
        if days:
            if item.get("date") not in (None, days[-1]):
                raise SystemExit(f"{name}: date {item['date']} differs from its raw rows ({days[-1]})")
            date = days[-1]
        elif item.get("date"):
            date = item["date"]
        else:
            raise SystemExit(f"{name}: its raw rows carry no time, so the manifest must give the date")
        entry = {"models_dev": None, **{k: v for k, v in item.items() if k not in ("evidence", "file")}, "date": date}
        entry = {k: entry[k] for k in LIMIT_KEYS if k in entry}
        entry["source"] = path
        # for the proof: the walk's raw model ids, and the refusals its window rests on (those of the evidence that
        # bounds the input: a refusal at a size, or a message naming the window)
        entry["_row_models"] = sorted({ev["row_model"] for ev in item["evidence"]})
        entry["_refusals"] = window_refusals(files[path], item, name)
        out.append(entry)
    out.sort(key=lambda e: (e["route"], e["model"], e["client"]))
    # the first row of each walk (harness/limits.py): its tags name the client and the gateway's version
    starts = {(path, r.get("model")): r for path, rows in files.items() for r in rows if r.get("kind") == "start"}
    limits_proofs(out, starts)
    for e in out:
        del e["_row_models"], e["_refusals"]
    return out


WINDOW_EVIDENCE = ("refused_tokens", "refused_stated", "refused_n", "refused_kind", "message_has", "ctx_message_has")


def window_refusals(rows, item, name):
    """(status, message) of every refused raw row that backs the published bound itself: the evidence that proves the
    row's input_refused (the request of that size), and the messages that name its context. A refusal of any other
    request (a larger one: refused_n or refused_kind, which prove no number) proves nothing about the bound, and a
    message about max_tokens bounds the output."""
    got = []
    for ev in item["evidence"]:
        if not any(k in ev for k in WINDOW_EVIDENCE):
            continue
        text = ev.get("message_has") or ev.get("ctx_message_has") or ""
        if text and "max_tokens" in text:
            continue
        used, proves = check_evidence(rows, {"evidence": [ev]}, name)
        at_bound = ((item.get("input_refused") is not None and item["input_refused"] in proves.get("input_refused", ()))
                    or (item.get("context") is not None and item["context"] in proves.get("named", ())))
        if at_bound:
            got.extend(x for x in map(refusal_of, used) if x)
    return got


def build_known(manifest):
    """Lifetimes that follow from how requests are built (not measured): passed through after a shape check."""
    out = []
    for item in manifest.get("known", []):
        if item.get("route") not in ROUTES or item.get("client") not in CLIENTS:
            raise SystemExit(f"known: unknown route or client in {item}")
        check_own_route("known", item["client"], item["route"])
        if not isinstance(item.get("ttl_s"), int) or not item.get("basis") or not item.get("source") or not item.get("model"):
            raise SystemExit(f"known: ttl_s, model, basis and source are required in {item}")
        out.append({**item, "proof": known_proof(item)})
    return out


def build():
    check_kinds()
    manifest = json.load(open(os.path.join(ROOT, MANIFEST)))
    return {
        "schema": 1,
        "repository": "https://github.com/ngvoicu/groundtruth",
        "about": "Prompt-cache lifetimes and limits as measured, not as documented. Built from results/ by "
                 "scripts/build_observed.py; see README.md, section 'observed.json'.",
        "routes": ROUTES,
        "clients": CLIENTS,
        "client_kinds": CLIENT_KINDS,
        "route_kinds": ROUTE_KINDS,
        "counting_rules": COUNTING_RULES,
        **cache_and_served(manifest),
        "limits": build_limits(manifest),
        "known": build_known(manifest),
        "excluded": build_excluded(manifest),
    }


def cache_and_served(manifest):
    """`cache`, then `served`, which rests on the published runs of `cache`."""
    cache = build_cache(manifest)
    return {"cache": cache, "served": build_served(manifest, cache)}


# An own client by name, in the words a page uses in a sentence ("the Devin CLI reported no cached tokens").
OWN_CLIENT_NAME = {"claude-code": "Claude Code", "codex-cli": "the Codex CLI", "devin-cli": "the Devin CLI",
                   "muse-code": "Muse Code", "antigravity-cli": "the Antigravity CLI"}


def no_cached_tokens(e):
    """An excluded own-client run marked `no_cached_tokens` (decision 1 of client-parity, 2026-11-22): checked against its
    raw file (harness/probe.py) and published with its route, client, model, date, source and mark, so that the entry's
    page can say why the own client sets no value there. Refused: a client that is not an own client, a route not its
    vendor's, a raw file of another client or model, with no reply, or with any reply that reported a cached token."""
    name = f"excluded {e.get('id')}"
    client, route, model, path = e.get("client"), e.get("route"), e.get("model"), e.get("file")
    if CLIENT_KINDS.get(client) != "own_client":
        raise SystemExit(f"{name}: no_cached_tokens is for an own client's run, not {client!r}")
    check_own_route(name, client, route)
    if not (isinstance(model, str) and model and isinstance(path, str) and path.endswith(".jsonl")):
        raise SystemExit(f"{name}: no_cached_tokens needs the run's model and its raw file (file, harness/probe.py)")
    night_of(name, path)
    with open(os.path.join(ROOT, path)) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    start = rows[0] if rows else {}
    if start.get("event") != "start" or HARNESS_CLIENT.get(start.get("harness")) != client:
        raise SystemExit(f"{name}: {path} is not a run of {client} (harness/probe.py)")
    if not same_model(start.get("model") or "", model):
        raise SystemExit(f"{name}: {path} asked for {start.get('model')}, not {model}")
    usages = reply_usages(rows)
    if not usages:
        raise SystemExit(f"{name}: {path} records no reply: it is no run whose client reported no cached token")
    if any_cached(usages):
        raise SystemExit(f"{name}: a reply of {path} reported a cached token: it is not marked no_cached_tokens")
    out = {k: v for k, v in e.items() if k != "file"}
    return {**out, "date": start["at"][:10], "source": path, "no_cached_tokens": True,
            "mark": f"{OWN_CLIENT_NAME[client]} reported no cached tokens"}


def build_excluded(manifest):
    """The manifest's excluded runs; an entry of a night (its id or file names own-clients-<date> or night-<date>) only
    once that night is audited: nothing of an unaudited night is published, not even why a run was left out. An entry
    marked no_cached_tokens is checked against its raw file and published with what a page needs (no_cached_tokens)."""
    out = []
    for e in manifest["excluded"]:
        for value in (e.get("id"), e.get("file")):
            m = NIGHT_NAME.search(value) if isinstance(value, str) else None
            if m:
                check_audit(f"excluded {e.get('id')}", m.group(1))
        if "no_cached_tokens" in e and e["no_cached_tokens"] is not True:
            raise SystemExit(f"excluded {e.get('id')}: no_cached_tokens is true or absent")
        out.append(no_cached_tokens(e) if e.get("no_cached_tokens") else e)
    return out


# Who serves a route's models, by name, for a `served` statement ("Devin serves the 5-minute cache").
SERVED_BY = {"devin": "Devin"}
SERVED_LIFETIME = {300: "5-minute", 3600: "1-hour"}


def build_served(manifest, cache):
    """`served`: the one cache lifetime a provider serves a model with, read from its published runs (`runs`, ids of
    `cache` of the same route and model). Refused unless every one of those runs hit at some age, none hit after ttl_s,
    each has an age at which every check missed, and none wrote a longer cache. Published with its words (`text`)."""
    by_id = {r["id"]: r for r in cache}
    out = []
    for item in manifest.get("served", []):
        name = f"served {item.get('route')} / {item.get('model')}"
        if set(item) != {"route", "model", "ttl_s", "runs"}:
            raise SystemExit(f"{name}: route, model, ttl_s and runs, and nothing else")
        route, model, ttl, runs = item["route"], item["model"], item["ttl_s"], item["runs"]
        if route not in SERVED_BY or ttl not in SERVED_LIFETIME:
            raise SystemExit(f"{name}: no words for route {route!r} or lifetime {ttl!r} (SERVED_BY, SERVED_LIFETIME)")
        if not runs or len(set(runs)) != len(runs):
            raise SystemExit(f"{name}: runs is a list of published runs, each once")
        for rid in runs:
            run = by_id.get(rid)
            if run is None or run["route"] != route or run["model"] != model:
                raise SystemExit(f"{name}: {rid} is no published run of {route} / {model}")
            if run["last_warm_s"] is None and not run["control"]["warm"]:
                raise SystemExit(f"{name}: {rid} never hit: it shows no cache at all")
            late = [c["age"] for c in run["checks"] if c["warm"] and c["age_s"] > ttl]
            if late:
                raise SystemExit(f"{name}: {rid} hit at {', '.join(late)}, after {ttl} s")
            if run["first_all_cold_s"] is None:
                raise SystemExit(f"{name}: {rid} has no age at which every check missed")
            if run.get("written_ttl") and age_seconds(run["written_ttl"]) > ttl:
                raise SystemExit(f"{name}: {rid} wrote the {run['written_ttl']} cache")
        out.append({"route": route, "model": model, "ttl_s": ttl,
                    "text": f"{SERVED_BY[route]} serves the {SERVED_LIFETIME[ttl]} cache", "runs": sorted(runs)})
    return out


def main():
    if "--audit-gate" in sys.argv:
        tree = sys.argv[sys.argv.index("--audit-gate") + 1]
        problems = audit_gate(tree)
        for p in problems:
            print(p, file=sys.stderr)
        if problems:
            raise SystemExit("audit gate: refused: nothing under results/own-clients-* or results/night-* is committed "
                             "before its night's audit (docs/own-clients-RUN.md, \"The morning\"; docs/weekly-night.md)")
        print("audit gate: every night in the tree is audited (or there is none)")
        return
    text = json.dumps(build(), indent=1, ensure_ascii=False) + "\n"
    target = os.path.join(ROOT, OUT)
    if "--check" in sys.argv:
        current = open(target).read() if os.path.exists(target) else ""
        if current != text:
            raise SystemExit(f"{OUT} is out of date: run python3 scripts/build_observed.py")
        print(f"{OUT} is up to date")
        return
    open(target, "w").write(text)
    data = json.loads(text)
    print(f"wrote {OUT}: {len(data['cache'])} cache runs, {len(data['limits'])} limits")


if __name__ == "__main__":
    main()
