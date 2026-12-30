"""What scripts/build_observed.py checks of a cache run and says of it: the refusals of its client, answering model and
lifetime (docs/own-clients.md, section 3), the versions it must name, when it is stale, and its proof (docs/proof.md)."""
import json
import os
import re
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import counting_rules  # noqa: E402  (when a run counts and what it gives: docs/counting-rules.md)
import documented_ages  # noqa: E402  (the ages every run checks around a documented lifetime)
import google_c2 as C2  # noqa: E402
import spend_cap as SC  # noqa: E402  (only the campaign models and size)
from clients import same_model  # noqa: E402  (one rule for the probe's model_matches and for the manifest's model)
from observed_readers import (CLIENT_KINDS, OWN_CLIENTS_SINCE, OWN_CLIENT_ROUTE, PROMPT_TOLERANCE,  # noqa: E402
                              PROVIMUX_SINCE, ROUTE_KINDS, age_label)

ISOLATION = {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}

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
# Pi's anthropic, openai-codex and google-ai-ultra providers; Google AI Ultra has no vendor client, so Pi direct and Pi
# through Provimux are its clients.
PI_DIRECT_LOGINS = ("claude-subscription", "codex-subscription", "google-ai-ultra")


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
    ("meta-subscription", "muse-code", "*", (86400,), "Muse Code 1.4.25 sends no prompt_cache_retention"),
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
    # the proof's own standing (`_proof_stands`: with the stale runs a newer current run replaces set aside, I6); the
    # published `stands` is computed with none set aside, so a replaced run may still give its published value
    stands = e.get("_proof_stands", e["stands"])
    if e.get("replaced_by"):
        out.append(f"stale: {e['stale']}; {e['replaced_by']} replaces it")
    elif not stands:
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
        # the run's own control did not meet the warm threshold (it may have read some tokens: D3's read 448 of 3,032),
        # so it ended there (the method): it primed no sample, so
        # the size its samples were primed at is not what it lacks; a size it did record is still judged below, and a
        # run it continues answers for its own checks
        cont = (f"; the checks published with it are those of {e['continues']}, which it continues"
                if e.get("continues") else "")
        out.append(f"stopped_at_cold_control: its control did not meet the warm threshold, so it ended there and primed "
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


# Windows and output limits carry no proof here: their proof is a piece of its own (docs/proof.md).


def known_proof(item):
    return proof(["not_measured: follows from how requests are built, not from a measurement"], [], set(), {})


def check_c2_links(ladders, windows):
    """Resolve only manifest runs, after their normal file and provenance checks. Never infer a parent by date,
    file name or ordering. Both arms name the same ladder. Even a whitespace edit invalidates its digest."""
    paired = defaultdict(list)
    for run, start in windows:
        paired[start["c3_window"]].append(run)
    for runs in paired.values():
        if (sorted(r["arm"] for r in runs) != ["gw", "pi"] or runs[0]["id"] == runs[1]["id"]
                or runs[0]["file"] != runs[1]["file"] or not runs[0].get("c2_run")
                or runs[0]["c2_run"] != runs[1].get("c2_run")):
            raise SystemExit("C3 requires both arms of one file and one explicit C2 run")
    for run, start in windows:
        digest, model = start["c2_sha256"], start["model"]
        matches = [data for name, data in ladders if name == run["c2_run"]]
        if len(matches) != 1 or matches[0]["sha256"] != digest or matches[0]["requested_model"] != model:
            raise SystemExit(f"{run['id']}: no unique matching C2 source for the C3 model and digest")
        try:
            ages = C2.campaign_ages(matches[0]["c2"], model, prefix_tokens=SC.CAMPAIGN_PROMPT_TOKENS)
        except C2.Invalid as exc:
            raise SystemExit(f"{run['id']}: C2 source does not qualify for C3: {exc}") from exc
        if list(ages) != start["ages_s"]:
            raise SystemExit(f"{run['id']}: C3 ages differ from the C2 source's {ages}")
