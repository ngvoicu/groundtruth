#!/usr/bin/env python3
"""A parity window's summary, from the rows harness/parity.py wrote (its raw.jsonl, or a published results/*.jsonl)
and, when given, its upstream record (upstream-public.jsonl).

    python3 harness/parity_summary.py <raw.jsonl> [--upstream <upstream-public.jsonl>]

A finished window (it has its `end` row) is summarized whole: the start, the versions, the sizes, the controls, warm
of counted per arm, size and age with the check's cache reads, the comparisons the end row holds
(harness/parity_rule.py), the outcomes and why samples were not counted, the requests by arm and role, the efforts
Pi's requests carried, the upstream statuses and the result. A window still running (no `end` row) gets its rows by
kind, the requests that failed or carried a sign (by their public sample names), and warm of counted so far.

`summarize(rows, upstream=None)` is pure: it reads only the rows it is given. The command reads the files it names,
writes to stdout only and sends nothing. The summary holds counts, sizes and the harness's own names and reasons. It
never reads a header value (`limit_headers`), the meter (`meter` and `meter-reading` rows, the end row's `meter`), an
account, a prompt or a path, and every line passes `scrub`, which masks what harness/scan_secrets.py looks for, a
path, a credential, a session's window tag, and a meter reading or a quota header's value inside a reason
(harness/parity.py words a meter stop with it).
"""
import argparse
import json
import os
import re
import statistics
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import parity_upstream as U  # noqa: E402
import scan_secrets as S  # noqa: E402

PATH = re.compile(r"(?<![\w.-])(?:~|/[\w.@-]+)/[^\s'\",;)\]]*")
# a credential wherever it stands (after `=` too, where scan_secrets' TOKEN_SHAPES does not look): an OpenAI-style
# key, a JWT, or what follows Bearer or Basic in any case (with a capital or a digit: "basic settings" stays)
CREDENTIAL = re.compile(r"(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*)*)"
                        r"|\b(?i:bearer|basic)\s+(?=[\w.~+/=-]*[A-Z0-9])[\w.~+/=-]{12,}")
# an unbroken run of 32 letters and digits, a key of no known shape; model ids break theirs with - . / :
LONG_RUN = re.compile(r"(?<![A-Za-z0-9_+=])(?=[A-Za-z0-9_+=]*\d)(?=[A-Za-z0-9_+=]*[A-Za-z])[A-Za-z0-9_+=]{32,}")
# a sample's id is its Pi session id, `gt-<window tag>-<sample>`: only the sample is public (parity_upstream)
WINDOW_TAG = re.compile(r"(?<![\w-])gt-[0-9a-f]{8}-")
# the meter's stops: "meter at 61.5%", "the meter reads 61.5% now", "would bring the meter to about 63.0%"
METER_READING = re.compile(r"((?:meter at|meter reads|to about) )[0-9][0-9.]*%?")
# a quota or rate-limit header, or a meter field, with its value: quoted, escaped (\"), single-quoted (a Python
# repr) or bare
QUOTA_VALUE = re.compile(r"((?:x-codex-|[\w-]*(?:ratelimit|rate-limit|quota|used[_-]percent|utilization))[\w-]*"
                         r"|reading_\w+|projected_\w+)"
                         r"((?:\\?[\"'])?\s*[:=]\s*(?:\\?[\"'])?)[^\s\"'\\,;)}\]]+", re.I)
MASKS = ((PATH, "<path>"), (S.HOME_PATH, "<path>"), (S.STATE_PATH, "<path>"), (S.EMAIL, "<e-mail>"),
         (CREDENTIAL, "<token>"), (S.TOKEN_SHAPES, "<token>"), (S.SESSION_ID, "<id>"), (S.ACCOUNT_MARKER, "<account>"),
         (S.PROVIDER_ID, "<id>"), (LONG_RUN, "<token>"), (WINDOW_TAG, ""), (METER_READING, r"\1<withheld>"),
         (QUOTA_VALUE, r"\1\2<withheld>"))


def scrub(text):
    """The text with every path, e-mail address, credential, raw identifier, window tag and meter or quota reading
    masked."""
    for pattern, mask in MASKS:
        text = pattern.sub(mask, text)
    return text


def obj(v):
    """`v` if it is a JSON object, else an empty one: a field of another shape is read as missing."""
    return v if isinstance(v, dict) else {}


def ordered(v):
    """A sort key that puts numbers first, in order, and anything else after them as text."""
    return (0, v) if isinstance(v, (int, float)) and not isinstance(v, bool) else (1, str(v))


def number(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


def listed(pairs):
    return ", ".join(f"{k} {v}" for k, v in pairs) or "none"


def header(start, versions, gateway):
    """The start row's line, then the versions: the drivers' extensions and the `versions` row's clients, with
    Provimux's commit from the gateway row."""
    arms = ", ".join(str(a) for a in start.get("arms") or [])
    ages = ", ".join(f"{a} s" for a in start.get("ages_s") or [])
    out = [f"window {start.get('route')} {start.get('model')} start {start.get('t')}; arms {arms}; "
           f"reference {start.get('reference')}; ages {ages}; rounds {start.get('rounds')}; "
           f"effort {start.get('effort')}; size {start.get('size')}; real_tokens {start.get('real_tokens')}"]
    known = {}
    for driver in obj(start.get("drivers")).values():
        known.update(obj(obj(driver).get("extensions")))
    known.update(versions)
    gateway_provimux = obj(obj(gateway.get("settings")).get("provimux"))   # settings may be a sentence (defaults)
    provimux = known.pop("provimux", None) or gateway_provimux.get("version")
    parts = [listed(sorted(known.items()))] if known else []
    if provimux:
        commit = gateway_provimux.get("commit") if gateway_provimux.get("version") == provimux else None
        parts.append(f"provimux {provimux}" + (f" ({commit})" if commit else ""))
    if parts:
        out.append("versions: " + "; ".join(parts))
    return out


def sizes_line(sizes):
    numbers = [(k, sizes[k]) for k in ("target", "real", "vendor_floor") if isinstance(sizes.get(k), (int, float))]
    return f"sizes: {listed(numbers)}; baselines {listed(obj(sizes.get('baselines')).items())}"


def control_lines(rows):
    """Each control row with the control request of its arm that came just before it (its read and input)."""
    out, last = [], {}
    for r in rows:
        if r.get("kind") == "request" and r.get("role") == "control":
            last[str(r.get("arm"))] = r
        elif r.get("kind") == "control":
            req = last.pop(str(r.get("arm")), None) or {}
            usage = obj(req.get("usage"))
            at = f" at {req['t'][11:19]}Z" if isinstance(req.get("t"), str) and len(req["t"]) >= 19 else ""
            late = " (late)" if r.get("late") else ""
            out.append(f"  {r.get('arm')} #{r.get('control')}: {'warm' if r.get('warm') else 'cold'}, read "
                       f"{usage.get('cache_read', '?')} of {usage.get('input', '?')}{at}{late}")
    return ["controls:"] + out if out else []


def sample_lines(samples, arms):
    """Warm of counted per arm, size and age, with the samples not counted, the check's cache reads (min, median,
    max of the counted ones) and the rounds whose counted check was cold."""
    groups = defaultdict(list)
    for s in samples:
        age = s.get("age_s")
        groups[(str(s.get("arm")), str(s.get("size")), age if isinstance(age, (int, float)) else 0)].append(s)
    rank = {str(a): i for i, a in enumerate(arms)}
    out = []
    for arm, size, age in sorted(groups, key=lambda k: (rank.get(k[0], len(rank)), k[0], k[1] != "real", k[1], k[2])):
        group = groups[(arm, size, age)]
        counted = [s for s in group if s.get("outcome") == "counted"]
        warm = sum(1 for s in counted if s.get("warm"))
        reads = sorted(s["check_cache_read"] for s in counted if isinstance(s.get("check_cache_read"), (int, float)))
        spread = f"{reads[0]}-{number(statistics.median(reads))}-{reads[-1]}" if reads else "none"
        cold = sorted((s.get("round") for s in counted if not s.get("warm")), key=ordered)
        out.append(f"  {arm:<8} {size:<10} {age / 60:5.1f} min: {warm}/{len(counted)}  "
                   f"not counted {len(group) - len(counted)}  reads {spread}  cold rounds {cold}")
    title = "per arm, size and age (warm/counted; not counted; check cache reads min-median-max; cold rounds):"
    return [title] + out if out else []


def reasons(sample):
    """A sample's reasons for not counting: the harness writes a list of sentences; one sentence alone is read as
    one, anything else as none."""
    why = sample.get("not_counted_because")
    return [x for x in (why if isinstance(why, list) else [why]) if isinstance(x, str)]


def finished_lines(rows, end, reference):
    comparisons = {key: c for key, c in obj(end.get("comparisons")).items() if isinstance(c, dict)}
    out = [f"comparisons against {reference} (harness/parity_rule.py, from the end row):" if comparisons
           else "comparisons: none in the end row"]
    out += [f"  {key}: {c.get('result')} (n {c.get('n')}, b {c.get('b')}, c {c.get('c')}, p {c.get('p')})"
            for key, c in comparisons.items()]
    broken = end.get("broken")   # a list of arms, or {arm: {samples, why}}
    broken = f"; broken {', '.join(str(a) for a in broken)}" if isinstance(broken, (list, dict)) and broken else ""
    out.append(f"end {end.get('reason')}; stopped {end.get('stopped')}; samples {end.get('samples')}; "
               f"outcomes {listed(obj(end.get('outcomes')).items())}; "
               f"observable {listed(obj(end.get('observable')).items())}{broken}")
    why_not = Counter(why for r in rows if r.get("kind") == "sample" for why in reasons(r))
    if why_not:
        out += ["not counted because:"] + [f"  {n} x {why}" for why, n in why_not.most_common()]
    requests = Counter((str(r.get("arm")), str(r.get("role"))) for r in rows if r.get("kind") == "request")
    out.append(f"requests {sum(requests.values())}: " + listed((f"{a} {role}", n) for (a, role), n in requests.items()))
    efforts = obj(end.get("efforts_sent"))
    if efforts:
        out.append("efforts sent (Pi's requests): " + "; ".join(
            f"{arm} " + listed(sorted(obj(by).items())) for arm, by in efforts.items()))
    return out


def live_lines(rows):
    out = ["live: no end row yet", "rows by kind: " + listed(Counter(str(r.get("kind")) for r in rows).items())]
    failed = []
    for r in rows:
        if r.get("kind") != "request":
            continue
        signs = [what for what, bad in (("not ok", r.get("ok") is False), ("limit sign", bool(r.get("limit_sign"))),
                                        ("model not shown", r.get("model_ok") is False),
                                        ("transport not shown", r.get("transport_ok") is False)) if bad]
        if signs:
            sample = r.get("sample")
            sample = (U.sample_label(sample) or sample) if isinstance(sample, str) else sample
            failed.append(f"  {r.get('arm')} {r.get('role')} {sample}: {', '.join(signs)}; "
                          f"error {r.get('error_kind') or '-'}")
    title = "requests that failed or carried a sign (arm role sample: what; error kind):"
    return out + [title] + (failed or ["  none"])


def summarize(rows, upstream=None):
    """The window's summary as text (see the module's docstring); `rows`: its raw.jsonl rows, `upstream`: its
    upstream-public.jsonl rows or None. A row that is not a JSON object is left out."""
    rows = [r for r in rows if isinstance(r, dict)]
    if not rows:
        return "no rows: nothing to summarize"
    first = {}
    for r in rows:
        first.setdefault(str(r.get("kind")), r)
    start, end = first.get("start") or {}, first.get("end")
    versions = obj(obj(first.get("versions")).get("versions"))
    out = header(start, versions, obj(first.get("gateway"))) if start else []
    if first.get("sizes"):
        out.append(sizes_line(first["sizes"]))
    out += control_lines(rows)
    out += finished_lines(rows, end, start.get("reference")) if end else live_lines(rows)
    out += sample_lines([r for r in rows if r.get("kind") == "sample"], start.get("arms") or [])
    if upstream is not None:
        upstream = [u for u in upstream if isinstance(u, dict)]
        statuses = Counter((str(u.get("arm")), str(obj(u.get("upstream")).get("status"))) for u in upstream)
        out.append(f"upstream {len(upstream)} rows; by arm and status: "
                   + listed((f"{arm} {status}:", n) for (arm, status), n in statuses.items()))
    if first.get("result"):
        result = first["result"]
        record = obj(result.get("upstream"))
        state = "" if not record else "; upstream complete" if record.get("complete") else \
            f"; upstream incomplete ({record.get('why')})"
        out.append(f"result {result.get('result')}{state}")
    return scrub("\n".join(out))


def load(path):
    """A JSON-lines file's rows (JSON objects); a line that is not one (the last line, while the window still writes
    it) is skipped and counted on stderr."""
    rows, skipped = [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if isinstance(row, dict):
                rows.append(row)
            else:
                skipped += 1
    if skipped:
        print(f"{os.path.basename(path)}: {skipped} line(s) not a JSON object, skipped", file=sys.stderr)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("raw", help="the window's raw.jsonl (or a published results/*.jsonl)")
    ap.add_argument("--upstream", help="the window's upstream-public.jsonl")
    a = ap.parse_args(argv)
    print(summarize(load(a.raw), load(a.upstream) if a.upstream else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
