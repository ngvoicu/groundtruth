#!/usr/bin/env python3
"""Offline Google parity export. Read raw.jsonl and, for C3, its public turns and C2 ladder.
Write a new file only after validating the whole window. No credentials or live replay required.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re

import build_observed as builder
import parity_upstream as upstream

HEADERS = {"retry-after", "x-ratelimit-limit-requests", "x-ratelimit-remaining-requests",
           "x-ratelimit-reset-requests", "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens",
           "x-ratelimit-reset-tokens"}
# Only scalar fields here. The shared builder checks their domains and relationships below.
FIELDS = {
    "start": "t tool route model effort reference size real_tokens rounds small round_gap_s extend",
    "versions": "",
    "sizes": "real target",
    "sizing": "arm control target priming_tokens",
    "control": "arm control age_s warm",
    "request": "t arm client role calls ok transport_ok model_ok limit_sign",
    "sample": "arm round size target_tokens age_s outcome",
    "upstream": "rows logs_without_a_sample every_prime_and_check_has_its_row",
    "end": "t samples rounds_planned stopped",
    "result": "result",
}


def require(condition):
    if not condition:
        raise ValueError("inconsistent private window")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def read_rows(path):
    with path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                row = json.loads(line, object_pairs_hook=unique)
                require(isinstance(row, dict))
                yield row


def select(row, names):
    return {name: row[name] for name in names.split()}


def label(row, tag):
    sample = upstream.sample_label(row["sample"])
    require(sample and row["sample"] == f"gt-{tag}-{sample}")
    return sample


def request(row, start, forecast):
    arm, kinds = row["arm"], row.get("auth_kinds", [])
    if arm == "pi":
        # The recorder uses "login" for direct Pi even on the key route. Only a
        # gateway can report x-cpa-auth-kind for the credential that answered.
        require(row["account"] == "login" and kinds == [])
    else:
        require(arm == "gw" and forecast and kinds in ([], ["apikey"]))
    if forecast is not None:
        require(builder.C3.turn_error(arm, row, start["model"], forecast) is None)
    else:
        require(not any(row.get(k) for k in ("stop", "blocked_calls", "calls_unconfirmed")))
        require(row["response_statuses"] == [200] and row["efforts"] == ["low"])
    usage = select(row["usage"], "input cache_read cache_write")
    require(type(usage["cache_write"]) is int and row.get("first_input", usage["input"]) == usage["input"])
    headers = row.get("limit_headers") or {}
    require(isinstance(headers, dict))
    return dict(account_named=True, response_statuses=[200], efforts=["low"], usage=usage,
                limit_headers=sorted(HEADERS.intersection(headers)))


def check_request_cap(cap, sent, stopped):
    require(isinstance(cap, dict))
    limit, recorded, refused = (cap.get(k) for k in ("max_requests", "requests_sent", "requests_refused_by_cap"))
    require(all(type(n) is int for n in (limit, recorded, refused)))
    require(recorded == sent and 0 < sent <= limit and refused >= 0 and (stopped or not refused))


def project(raw, start, forecast):
    arms = start["arms"]
    c3 = forecast is not None
    primes = {}
    samples, calls = Counter(), Counter()
    for row in raw:
        kind = row["kind"]
        require("c3_confirmed" not in row)
        if kind in ("gateway", "meter", "meter-reading"):
            continue  # private settings and quota state
        out = dict(kind=kind, **select(row, FIELDS[kind]))
        if kind == "start":
            require(row["tool"] == "parity" and not any(row.get(k) for k in (
                "ask", "gateway_add", "lifetime", "overnight", "rate", "reference_why", "documented_s", "thinking")))
            require(row.get("pi_effort", "low") == "low")
            out.update(select(row, "arms ages_s"))
            require(set(row["drivers"]) == set(arms))
            out["drivers"] = {a: select(row["drivers"][a], "arm client") for a in arms}
            for key in ("cost_mode", "c3_window", "c2_sha256"):
                if c3:
                    out[key] = row[key]
                else:
                    require(key not in row)
        elif kind == "versions":
            versions = {k: row["versions"][k] for k in builder.window_needs(start)}
            require(all(builder.VERSION_TEXT.fullmatch(v) for v in versions.values()))
            out["versions"] = versions
        elif kind == "sizes":
            out["baselines"] = {a: row["baselines"][a] for a in arms}
        elif kind == "control":
            if "late" in row:
                out["late"] = row["late"]
        elif kind == "request":
            out["sample"] = label(row, start["tag"])
            out.update(request(row, start, forecast))
            calls[row["arm"]] += 1
            if row["role"] == "prime":
                primes[row["sample"]] = builder.google_time(row["t"])
            if c3 or "requested_model" in row or "answer_model" in row:
                out.update(select(row, "requested_model answer_model"))
        elif kind == "sample":
            out["sample"] = label(row, start["tag"])
            require(row["outcome"] in ("counted", "not counted", "not checked", "not primed"))
            samples[row["outcome"]] += 1
            prime = primes.get(row["sample"])
            require(row.get("prime_sent", False) is (prime is not None))
            if prime is None:
                require(row.get("primed") is None)
            else:
                # The sample records now_iso(seconds), even for a fractional C3 request.
                recorded = builder.google_time(row["primed"])
                require(recorded == (prime if "." in row["primed"] else prime.replace(microsecond=0)))
            for k in ("real_age_s", "priming_tokens", "warm", "check_cache_read"):
                if k in row:
                    out[k] = row[k]
            out["not_counted_because"] = ["excluded"] if row.get("not_counted_because") else []
        elif kind == "upstream":
            require(c3 and row["missing"] == [] and not row.get("not_split") and not row.get("other_rows"))
            require(row["requests_made"] == {"gw": calls["gw"]})
            out.update(missing=[], requests_made={"gw": calls["gw"]})
        elif kind == "end":
            require(not row.get("broken") and not row.get("session_rounds"))
            if "request_cap" in row:
                check_request_cap(row["request_cap"], sum(calls.values()), row["stopped"])
            efforts = {a: {"low": calls[a]} for a in arms}
            require(row["outcomes"] == dict(samples) and row["efforts_sent"] == efforts)
            out.update(outcomes=dict(samples), efforts_sent=efforts)
            out["observable"] = {arm: row["observable"][arm] for arm in arms}
        elif kind == "result":
            status = row["upstream"]
            if c3:
                require(status["complete"] is True and not status.get("why") and not status.get("not_split"))
                out["upstream"] = {"complete": True}
            else:
                require(status is None)
                out["upstream"] = None
        yield out


def public_window(source):
    raw_path = source / "raw.jsonl" if source.is_dir() else source
    raw = list(read_rows(raw_path))
    start, = (r for r in raw if r["kind"] == "start")
    require([r["kind"] for r in raw[-2:]] == ["end", "result"] and re.fullmatch("[A-Za-z0-9]+", start["tag"]))
    require(raw[-2]["reason"] == raw[-1]["reason"] and (raw[-1]["reason"] == "done") is (not raw[-2]["stopped"]))
    c3 = start["route"] == "google-api"
    forecast = None
    if c3:
        record = json.loads(raw_path.with_name(builder.C3.FORECAST).read_bytes(), object_pairs_hook=unique)
        require(record["c3_window"] == start["c3_window"] and record["account"])
        forecast = record["account"]
    rows = list(project(raw, start, forecast))
    turns = raw_path.with_name("upstream-public.jsonl")
    if c3:
        ladder = raw_path.with_name(builder.C3.LADDER).read_bytes()
        require(hashlib.sha256(ladder).hexdigest() == start["c2_sha256"])
        ages = builder.C2.campaign_ages(json.loads(ladder, object_pairs_hook=unique), start["model"],
                                       prefix_tokens=builder.SC.CAMPAIGN_PROMPT_TOKENS)
        require(list(ages) == start["ages_s"])
        for turn in read_rows(turns):
            require(turn.get("c3_confirmed") is True and turn["effort"] == "low" and "kind" not in turn
                    and type(turn["upstream"]["attempts"]) is int)
            rows.append(builder.C3.public_turn(turn, turn["sample"]))
    else:
        require(not turns.exists())
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.get("kind")].append(row)
    require(len(grouped["versions"]) == 1)
    builder.check_google_window(grouped["start"][0], grouped)
    return rows


def export(source, output):
    rows = public_window(source)
    require(output.suffix in (".json", ".jsonl"))
    records = rows if output.suffix == ".jsonl" else [rows]
    data = "".join(json.dumps(r, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n" for r in records)
    with output.open("x", encoding="utf-8") as target:
        target.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="private run directory or raw.jsonl")
    parser.add_argument("--output", required=True, type=Path, help="new .json or .jsonl file")
    args = parser.parse_args()
    try:
        export(args.source, args.output)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        parser.error("cannot export window, check the evidence and use a new output file")


if __name__ == "__main__":
    main()
