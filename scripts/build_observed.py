#!/usr/bin/env python3
"""Build observed.json: every published measurement in one machine-readable file.

    python3 scripts/build_observed.py           # write observed.json
    python3 scripts/build_observed.py --check   # fail if observed.json is out of date

observed/manifest.json says which raw files count and what each one measured (route, model, request
options). Everything else in observed.json (dates, counts per age, the summary numbers) is computed here
from the raw files under results/, so the file can't drift from the data.
"""
from collections import Counter, defaultdict  # noqa: F401  (the imports marked F401: names of this module)
from datetime import datetime  # noqa: F401
import hashlib  # noqa: F401
import json
import os
import re
import statistics  # noqa: F401
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))
from clients import same_model  # noqa: E402  (one rule for the probe's model_matches and for the manifest's model)
import documented_ages  # noqa: E402  (the ages every run checks around a documented lifetime)
import counting_rules  # noqa: E402  (when a run counts and what it gives: docs/counting-rules.md)
import google_c2 as C2  # noqa: E402
import observed_readers as _readers  # noqa: E402
import parity_c3 as C3  # noqa: E402, F401  (scripts/export_public_window.py reads it here)
import spend_cap as SC  # noqa: E402  (only the campaign models and size)
from observed_proof import (COUNTING_RULES, GATEWAY_CLIENTS, ISOLATION, NOT_APPLICABLE, PI_DIRECT_LOGINS,  # noqa: E402
                            PROOF_SINCE, PROOF_TOKENS, PROOF_TOKENS_DEFAULT, PROXY_LIFETIMES, READ_RUN_KEYS,
                            STALE_BEFORE, STALE_GATEWAY, TOOLS_NEEDED, cache_proofs, cache_reasons, cache_value,
                            check_answered_model, check_c2_links, check_lifetime_reached, check_model_scan,
                            check_own_route, check_own_run, counted, gateway_problem, gateway_version, known_proof,
                            not_applicable, proof, proof_clients, raw_counts, request_setting, stale_reason,
                            tools_missing)
from observed_readers import (CLIENT_KINDS, GATEWAY_LABEL, HARNESS_CLIENT, MIN_PROMPT_TOKENS, NO_TOOLS,  # noqa: E402
                              OWN_CLIENTS_SINCE, OWN_CLIENT_ROUTE, OWN_VERSION_KEY, PARITY_ARMS, PARITY_BACKFILL,
                              PARITY_NEEDS, PARITY_PI_SETTINGS, PARITY_VERSIONS_SINCE, PROBE_PI, PROMPT_TOLERANCE,
                              PROVIMUX_SINCE, ROUTE_KINDS, UNIT, VERSION_TEXT, age_label, age_seconds, any_cached,
                              check_google_window, gateway_late, gateway_prompt_tokens, gateway_tools, google_time,
                              google_turns, harness_prompt_tokens, harness_size_evidence, is_version, marker_ttls,
                              reply_usages, tokens_range, too_few, tools_of, window_needs)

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
    "google-api": "Gemini API key (providers.dev's provider google)",
    "google-ai-ultra": "Google AI Ultra plan login on the Gemini API's per-user quota (Interactions); no vendor client",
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
# Routes the harness can measure before anything is published on them: observed.json names such a route (in `routes`
# and `route_kinds`) from its first row on, so the file does not change before its first measurement is published.
# google-api and google-ai-ultra: the runs of the google-gemini4-ultra spec, whose publication waits.
NAMED_FROM_FIRST_ROW = ("google-api", "google-ai-ultra")
# Own-client limits rows: refused until harness/client_limits.py is trusted (the first night measures none).
OWN_CLIENT_LIMITS = False


# --- the raw files, read from ROOT (harness/observed_readers.py) ----------------------------------------------------

def read_harness(path):
    """harness/probe.py event log: one JSON object per line."""
    return _readers.read_harness(ROOT, path)


def read_gateway(path):
    """harness/agent_gateway.py event log."""
    return _readers.read_gateway(ROOT, path)


def parity_backfill():
    """What a parity window's file does not say, from its run logs (PARITY_BACKFILL)."""
    return _readers.parity_backfill(ROOT)


def parity_tools(path, start, rows, arm, client):
    """The versions one arm of a parity window ran, and those it does not say."""
    return _readers.parity_tools(parity_backfill, path, start, rows, arm, client)


def read_parity(path, arm, rows=None):
    """One arm of a cache-parity window."""
    return _readers.read_parity(ROOT, path, arm, rows, parity_tools)


def read_plain(path, campaign_model=None):
    """A result of the TypeScript probe."""
    return _readers.read_plain(ROOT, path, campaign_model)


def read_run(path, arm=None, campaign_model=None):
    """The raw file of a run, by its kind: the TypeScript probe (.json), harness/probe.py, harness/agent_gateway.py or
    one arm of a harness/parity.py window (.jsonl; the manifest names the arm, and only there)."""
    if path.endswith(".json") and arm is not None:
        return read_parity(path, arm)
    if not path.endswith(".jsonl"):
        if arm is not None:
            raise SystemExit(f"{path}: arm is only for a window of harness/parity.py")
        return read_plain(path, campaign_model)
    with open(os.path.join(ROOT, path)) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    # A window of harness/parity.py is known by its start line, wherever the runner put it (from 2026-12-03 it writes
    # `gateway`, `versions`, then `start`).
    if any(r.get("kind") == "start" and r.get("tool") == "parity" for r in rows):
        if arm is None:
            raise SystemExit(f"{path}: a window of harness/parity.py is published one arm at a time (arm)")
        return read_parity(path, arm, rows)
    if arm is not None:
        raise SystemExit(f"{path}: arm is only for a window of harness/parity.py")
    first = rows[0]
    return read_gateway(path) if first.get("tool") == "agent_gateway" else read_harness(path)


# --- the audit gate, and the manifest built into observed.json ------------------------------------------------------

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
    if set(NAMED_FROM_FIRST_ROW) - set(ROUTES):
        raise SystemExit(f"NAMED_FROM_FIRST_ROW names routes that are not routes: "
                         f"{sorted(set(NAMED_FROM_FIRST_ROW) - set(ROUTES))}")


def build_cache(manifest):
    links = night_links(ROOT)
    if links:
        raise SystemExit(f"{links[0]}: a symbolic link under a night's folder: nothing is built while one is there")
    entries = []
    ladders, windows = [], []
    for run in manifest["runs"]:
        path = run["file"]
        night_of(run["id"], path)  # before the file is read: a link out of a night or into one is refused
        if C2.canonical(run["model"]) in SC.CAMPAIGN_MODELS and run["model"] not in SC.CAMPAIGN_MODELS:
            raise SystemExit(f"{run['id']}: a campaign model is published under its ID alone, "
                             f"{C2.canonical(run['model'])}, not {run['model']}")
        campaign_model = run["model"] if run["route"] == "google-api" and run["model"] in SC.CAMPAIGN_MODELS else None
        data = read_run(path, run.get("arm"), campaign_model)
        if "c2" in data or "c3" in data or (data.get("parity") and data["route"] == "google-ai-ultra"):
            if (run["route"] != data["route"] or run["model"] != data["requested_model"]
                    or run.get("options") not in (None, {}, {"reasoning": data["effort"]})
                    or run.get("added_by_proxy") or run.get("removed_by_proxy") or run.get("continues")):
                raise SystemExit(f"{run['id']}: manifest conflicts with the measured Gemini route, model or settings")
            if "c2" in data:
                ladders.append((run["id"], data))
            elif "c3" in data:
                windows.append((run, data["c3"]))
        if "c2_run" in run and "c3" not in data:
            raise SystemExit(f"{run['id']}: c2_run needs a verified C3 window")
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
        if planned and not run.get("continues") and not data["control"]:
            raise SystemExit(f"{run['id']}: first_ages needs a control like any run")
        for key in ("requires", "lacks", "note", "continues", "removed_by_proxy", "added_by_proxy", "first_ages"):
            if run.get(key):
                entry[key] = run[key]
        entry["_started"] = data["started"]
        entry["_checks"] = data["checks"]
        entry["_control"] = list(data["control"])
        entry["_planned"] = bool(planned)
        entries.append(entry)

    check_c2_links(ladders, windows)

    def _tool_major(v):
        if not v:
            return None
        m = re.match(r"^v?(\d+)", str(v).strip())
        return int(m.group(1)) if m else None

    _CONTINUES_TOOL_KEYS = ("probe", "client", "pi", "pi_provimux", "pi_cache_keeper", "provimux", "cliproxyapi")

    # "continues": a run that adds checks to an earlier one (older ages, or more samples of an age; same route,
    # client, model, options, size band, and tool/gateway major versions; a current run cannot continue a stale base).
    # Its `checks` and its three summary numbers then cover the earlier run too, and the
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
        if counting_rules.size_band(base.get("prompt_tokens")) != counting_rules.size_band(e.get("prompt_tokens")):
            raise SystemExit(f"{e['id']}: continues {e['continues']}, whose size band differs "
                             f"({counting_rules.size_band(base.get('prompt_tokens'))} vs "
                             f"{counting_rules.size_band(e.get('prompt_tokens'))})")
        if not stale_reason(e) and stale_reason(base):
            raise SystemExit(f"{e['id']}: continues stale base {e['continues']} ({stale_reason(base)})")
        bt, et = base.get("tools") or {}, e.get("tools") or {}
        for tk in _CONTINUES_TOOL_KEYS:
            bm, em = _tool_major(bt.get(tk)), _tool_major(et.get(tk))
            if bm != em:
                raise SystemExit(f"{e['id']}: continues {e['continues']}, whose {tk} major version differs "
                                 f"({bt.get(tk)!r} vs {et.get(tk)!r})")
        merged = {age: list(v) for age, v in base["_merged"].items()}
        for age, v in e["_checks"].items():
            merged.setdefault(age, []).extend(v)
        e["_merged"] = merged
        e["_merged_control"] = base["_merged_control"] + e["_control"]
        e["control"] = {"warm": sum(e["_merged_control"]), "total": len(e["_merged_control"])}
        e["late_excluded"] = (base.get("late_excluded") or 0) + (e.get("late_excluded") or 0)
        e["checks"] = [{"age": age_label(age), "age_s": age, "warm": sum(v), "total": len(v)} for age, v in sorted(merged.items())]
        e.update(raw_counts(merged))

    for e in entries:
        if e.get("_planned") and not e["_merged_control"]:
            raise SystemExit(f"{e['id']}: first_ages needs a control like any run")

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
    # A stale run (from before STALE_BEFORE, or through a gateway older than Provimux STALE_GATEWAY) is replaced, for the
    # proof only, once a newer run of its request setting exists, at any size, that is not stale itself, counts by the
    # current rules and itself stands once the replaced runs are set aside (docs/counting-rules.md, I6): `stale` says
    # why, `replaced_by` names the newest such run. A run that gives no value, or one another run of its setting stands
    # over, replaces nothing. Replacement never touches `stands` or `latest`, which decide what is published: those are
    # computed with no run set aside, and the proof reads its own standing (`_proof_stands`).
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
        """{run id: whether it stands} with the runs in `retired` set aside, and `latest` of every run."""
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
        stands, latest = {}, {}
        for e in entries:
            key = same_setting(e)
            stands[e["id"]] = standing.get(key) == e["id"]
            latest[e["id"]] = newest[key] is e
            if e.get("prompt_tokens") is None or counting_rules.size_band(e["prompt_tokens"]) is None:
                e_ages = sum(1 for c in e["checks"] if c["total"])
                later = [o for o in unsized[key[:3] + (counting_rules.setting_id(e["options"],
                                                                                 e.get("added_by_proxy")),)]
                         if o is not e and o["_started"] > e["_started"]]
                latest[e["id"]] = latest[e["id"]] and not later
                stands[e["id"]] = stands[e["id"]] and not any(
                    o["counts"] and o["id"] not in retired
                    and not (o.get("parity_arm") and not e.get("parity_arm")
                             and e_ages > sum(1 for c in o["checks"] if c["total"]))
                    for o in later
                )
        return stands, latest

    # What is published: every run, none set aside.
    stands, latest = resolve_stands(set())
    for e in entries:
        e["stands"], e["latest"] = stands[e["id"]], latest[e["id"]]

    def newer_current(e):
        return [o for o in current.get(request_setting(e), []) if o["_started"] > e["_started"]] if e["stale"] else []

    # For the proof only: every stale run with a newer current run that counts is set aside first; then, until nothing
    # changes, one whose newer current runs all fail to stand comes back (it may then stand over them). Only ever fewer
    # are set aside, so this ends, and at its end every run set aside has a replacement that stands.
    retired = {e["id"] for e in entries if newer_current(e)}
    while True:
        proof_stands, _ = resolve_stands(retired)
        back = {e["id"] for e in entries if e["id"] in retired
                and not any(proof_stands[o["id"]] for o in newer_current(e))}
        if not back:
            break
        retired -= back
    for e in entries:
        e["_proof_stands"] = proof_stands[e["id"]]
        standing_newer = [o for o in newer_current(e) if proof_stands[o["id"]]]
        if e["id"] in retired and standing_newer:
            e["replaced_by"] = max(standing_newer, key=lambda o: o["_started"])["id"]
    for e in entries:
        del e["_started"], e["_checks"], e["_merged"], e["_control"], e["_merged_control"], e["_planned"]
        if not e["stale"]:
            del e["stale"]
    cache_proofs(entries)
    for e in entries:
        del e["_size_evidence"], e["_proof_stands"]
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
        out.append(entry)
    out.sort(key=lambda e: (e["route"], e["model"], e["client"]))
    return out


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


def named_routes(rows):
    """The routes observed.json names: every route of ROUTES, but one of NAMED_FROM_FIRST_ROW only once a row of the
    file (`rows`: its cache, limits, known and excluded items) is on it."""
    used = {row.get("route") for row in rows}
    return [r for r in ROUTES if r not in NAMED_FROM_FIRST_ROW or r in used]


def build():
    check_kinds()
    with open(os.path.join(ROOT, MANIFEST)) as source:
        manifest = json.load(source)
    measured = {
        **cache_and_served(manifest),
        "limits": build_limits(manifest),
        "known": build_known(manifest),
        "excluded": build_excluded(manifest),
    }
    routes = named_routes(row for part in ("cache", "limits", "known", "excluded") for row in measured[part])
    return {
        "schema": 1,
        "repository": "https://github.com/ngvoicu/groundtruth",
        "about": "Prompt-cache lifetimes and limits as measured, not as documented. Built from results/ by "
                 "scripts/build_observed.py; see README.md, section 'observed.json'.",
        "routes": {r: ROUTES[r] for r in routes},
        "clients": CLIENTS,
        "client_kinds": CLIENT_KINDS,
        "route_kinds": {r: k for r, k in ROUTE_KINDS.items() if r in routes},
        "counting_rules": COUNTING_RULES,
        **measured,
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
