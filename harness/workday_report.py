#!/usr/bin/env python3
"""From a working-day run's raw files to its record, run.json (docs/benchmark/working-day.md, sections 1.3 to 1.8
and 3.5).

    python3 harness/workday_report.py results/workday/<run>            # writes requests.jsonl per arm and run.json
    python3 harness/workday_report.py results/workday/<run> --check    # exit 1 when they differ from a fresh build
    python3 harness/workday.py report results/workday/<run>            # the same, from the runner's command

It reads the run's folder and sends nothing:
- `manifest.json` (the runner's, docs/benchmark/schema/workday-manifest.schema.json): the run's id, kind, scenario,
  route, models, start, pins, and each arm as built: its packages, the settings written before its first request,
  its sessions' models and windows, its extension's log, and any settings change the runner saw;
- `prices.json`: the snapshot of providers.dev read at the start, the run's `prices` block;
- `notes.json` (docs/benchmark/schema/workday-notes.schema.json), the one hand-written file: what did not run,
  the caveats, the account's word, and the recall scores by hand;
- per arm: `steps.jsonl` (the runner's line per step: id, to, kind, recall, scheduled, t_sent, t_first, t_done, ok,
  context, answer), `<session>-recorder.jsonl` (harness/parity_recorder.ts), `<session>-events.jsonl` (the
  client's compactions and refusals) and the extension's log the manifest names (its keep-warm refreshes);
- the scenario, plan/workday/<id>-<version>.json, whose sha256 must be the manifest's.

It writes each arm's requests.jsonl and the run's run.json, valid by harness/workday_schema.py or not written at all,
and the request count in the run's README.md (between README_BEGIN and README_END): counted, never typed.
"""
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import workday_price as wp  # noqa: E402
import workday_schema as ws  # noqa: E402
from workday_schema import iso, read_json, read_jsonl, ts_of  # noqa: E402

MIN_READ_SHARE = 0.5     # a hit read at least half of the session's previous prompt ...
MIN_READ_TOKENS = 500    # ... and at least this many tokens (groundtruth's rule for a warm check)
REWRITE_SHARE = 0.5      # a prompt under half the previous one replaced the context: not judged
EDGE = 0.10              # a break within this share of the lifetime is `edge`
MARGIN_FLOOR_PCT = 5.0
MARGIN_PROVISIONAL_PCT = 10.0
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        12: 2.179, 15: 2.131, 20: 2.086, 30: 2.042}   # Student's t, 97.5%, by degrees of freedom
SETTLE_GRACE_S = 5       # a request this soon after its step settled is still the step's (run 1's report)
SENT_GRACE_S = 0.5
ANSWER_CUT = ws.ANSWER_CUT
REPO_URL = "https://github.com/ngvoicu/groundtruth"

TTL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


# ---------------------------------------------------------------------------------------------------------------
# Prices

def entry_for(prices, ref):
    return next((e for e in prices["entries"] if e["ref"] == ref), None)


def _price_service_tier(tier):
    """Map OpenAI's wire `"default"` (on-demand standard pricing) to `None` while passing non-standard tiers
    (`"priority"`, `"flex"`, `"fast"`, `"batch"`, etc.) straight to `workday_price.price_request`."""
    if not tier or tier in ("default", "standard"):
        return None
    return tier


def price_row(entry, row):
    split = {int(k): v for k, v in row["write_by_lifetime"].items()} if row.get("write_by_lifetime") else None
    try:
        usd = wp.price_request(entry, row["tokens"], row["write_lifetime_s"], row["at"], split,
                               service_tier=_price_service_tier(row.get("service_tier")))
    except wp.Refused as e:
        raise SystemExit(f"request at {row['at']}: {e}")
    return round(usd, 9)


def day_bounds(date, timezone):
    """The run's local day, from midnight to midnight, as POSIX seconds."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    start = dt.datetime.fromisoformat(date).replace(tzinfo=ZoneInfo(timezone))
    return start.timestamp(), (start + dt.timedelta(days=1)).timestamp()


def day_refusals(prices, refs, date, timezone):
    """Section 1.3: an entry whose price is not the same all the run's day is not priced (workday_price.day_refusal)."""
    first, last = day_bounds(date, timezone)
    out = []
    for ref in sorted(set(refs)):
        entry = entry_for(prices, ref)
        why = wp.day_refusal(entry, first, last) if entry else None
        if why:
            out.append(why)
    return out


safe_lifetime = wp.safe_lifetime


def ttl_seconds(v):
    m = re.fullmatch(r"(\d+)\s*([smhd])", str(v or "").strip())
    return int(m.group(1)) * TTL_UNITS[m.group(2)] if m else None


# ---------------------------------------------------------------------------------------------------------------
# Requests

def _pi_write_split(u):
    """Pi's cache-write total and per-lifetime split (or None when Pi gave no breakdown).

    Pi 1.11.0 reports `cacheWrite` (total) and `cacheWrite1h` (the 1h subset; 0 when the provider omitted the split
    or when no 1h tokens were written). A bare `cacheWrite1h: 0` without `cacheWrite5m` therefore yields no split so
    R5 takes the next source; a positive `cacheWrite1h <= cacheWrite` splits into `{300: cacheWrite - cacheWrite1h,
    3600: cacheWrite1h}`; explicit `cacheWrite<ttl>` keys (e.g. `cacheWrite5m` + `cacheWrite1h`) are kept when
    non-negative and summing to `cacheWrite`."""
    raw = {}
    for k, n in u.items():
        m = re.fullmatch(r"cacheWrite(\d+[smhd])", k)
        if m and n is not None:
            ttl = ttl_seconds(m.group(1))
            if ttl:
                raw[ttl] = int(n)
    has_total = u.get("cacheWrite") is not None
    if not raw or any(v < 0 for v in raw.values()):
        return int(u.get("cacheWrite") or 0), None
    if list(raw) == [3600]:
        w1h = raw[3600]
        write = int(u["cacheWrite"] or 0) if has_total else w1h
        if w1h <= 0 or w1h > write:
            return write, None
        return write, {300: write - w1h, 3600: w1h}
    write = int(u["cacheWrite"] or 0) if has_total else sum(raw.values())
    return write, (raw if sum(raw.values()) == write else None)


def tokens_of_usage(u):
    """A provider's usage as (tokens, writes by lifetime or None, cached_reported). OpenAI's Responses usage counts
    cached and written tokens inside input_tokens; Anthropic's Messages usage counts them apart; Pi's own usage
    (input, cacheRead, cacheWrite, output, optional cacheWrite1h/cacheWrite5m) is uncached input apart too."""
    if u is None:
        return None, None, False
    if "input_tokens_details" in u or ("input_tokens" in u and "cache_read_input_tokens" not in u
                                       and "cacheRead" not in u):
        d = u.get("input_tokens_details") or {}
        cached = d.get("cached_tokens")
        wd = d.get("cache_write_tokens_details") or {}
        split = None
        if wd:
            split = {}
            for k, n in wd.items():
                m = re.fullmatch(r"ttl_(\d+[smhd])_tokens", k)
                if m:
                    split[ttl_seconds(m.group(1))] = int(n or 0)
        write = sum(split.values()) if split else int(d.get("cache_write_tokens") or 0)
        uncached = int(u.get("input_tokens") or 0) - int(cached or 0) - write
        return ({"uncached": uncached, "cache_read": int(cached or 0), "cache_write": write,
                 "output": int(u.get("output_tokens") or 0)}, split, cached is not None)
    if "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
        cc = u.get("cache_creation") or {}
        split = None
        if cc:
            split = {}
            for k, n in cc.items():
                m = re.fullmatch(r"ephemeral_(\d+[smhd])_input_tokens", k)
                if m:
                    split[ttl_seconds(m.group(1))] = int(n or 0)
        write = int(u.get("cache_creation_input_tokens") or 0)
        if split and sum(split.values()) != write:
            split = None
        return ({"uncached": int(u.get("input_tokens") or 0), "cache_read": int(u.get("cache_read_input_tokens") or 0),
                 "cache_write": write, "output": int(u.get("output_tokens") or 0)}, split, True)
    write, split = _pi_write_split(u)
    return ({"uncached": int(u.get("input") or 0), "cache_read": int(u.get("cacheRead") or 0),
             "cache_write": write, "output": int(u.get("output") or 0)}, split,
            "cacheRead" in u)


def asked_of(req):
    """What a request asked of the cache, as sent, in words; with the lifetime it asked in seconds."""
    parts, seconds = [], None
    opts = req.get("prompt_cache_options")
    if isinstance(opts, dict):
        for k in sorted(opts):
            parts.append(f"prompt_cache_options.{k}={opts[k]}")
        seconds = ttl_seconds(opts.get("ttl"))
    if req.get("prompt_cache_retention"):
        parts.append(f"prompt_cache_retention={req['prompt_cache_retention']}")
        if seconds is None:
            seconds = {"in_memory": None, "24h": 86400}.get(req["prompt_cache_retention"], ttl_seconds(req["prompt_cache_retention"]))
    ttl = req.get("cache_ttl")       # Anthropic's cache_control.ttl, as harness/parity_recorder.ts records it
    if isinstance(ttl, list):        # breakpoints that differ: no one lifetime asked, the entry's default prices it
        parts.append("cache_control.ttl=" + ",".join("unset" if v is None else str(v) for v in ttl))
    elif ttl:
        parts.append(f"cache_control.ttl={ttl}")
        seconds = seconds or ttl_seconds(ttl)
    return ("; ".join(parts) or None), seconds


def judge(tokens, prior_prompt, cached_reported):
    """first, rewrite, hit, miss or not_reported (section 1.4), against the session's previous request's prompt."""
    if prior_prompt is None:
        return "first"
    if not cached_reported:
        return "not_reported"
    prompt = tokens["uncached"] + tokens["cache_read"] + tokens["cache_write"]
    if prompt < REWRITE_SHARE * prior_prompt:
        return "rewrite"
    if tokens["cache_read"] >= MIN_READ_SHARE * prior_prompt and tokens["cache_read"] >= MIN_READ_TOKENS:
        return "hit"
    return "miss"


def outcome(tokens, prior_prompt_tokens, cached_reported):
    """first, rewrite, hit, miss or not_reported (section 1.4)."""
    return judge(tokens, prior_prompt_tokens, cached_reported)


def _session_of_model(arm, model):
    names = [s["session"] for s in arm["sessions"] if model and (model == s["model"] or model.endswith("/" + s["model"]))]
    return names[0] if len(names) == 1 else None


def requests_of(arm_dir, prices, arm=None):
    """Every model request of the arm as one row each (the design's section 3.5): the recorder's requests, the
    client's compactions and the extension's refreshes, a refresh that also passed the recorder counted once; each
    with its tokens, the lifetime written and where that is known from, its idle time, its outcome and its dollars,
    and what it asked of the cache: a session whose requests differ in that has `one_level` false (section 1.2).

    `arm` is the manifest's arm (its sessions' models and entries, its extension log). Returns (rows, sessions),
    `sessions` being run.json's per-session record."""
    rows = []
    sessions = {s["session"]: s for s in arm["sessions"]}
    reported = {s: False for s in sessions}
    for sess in sessions:
        pending = None
        status = None
        warm_pending = False
        for r in read_jsonl(os.path.join(arm_dir, f"{sess}-recorder.jsonl")):
            ev = r.get("ev")
            if ev == "warming":
                warm_pending = r.get("action") == "warm"
            elif ev in ("agent_start", "settled"):
                warm_pending = False
            elif ev == "request":
                if pending is not None:
                    pending.pop("_from_warming", None)
                    rows.append(pending)
                asked, asked_s = asked_of(r)
                pending = {"at": r["t"], "done": None, "session": sess, "kind": "work", "by": "client",
                           "trigger": None, "model": r.get("model"), "status": None, "tokens": None,
                           "write_by_lifetime": None, "asked": asked, "asked_s": asked_s, "asked_recorded": True,
                           "service_tier": None, "_from_warming": warm_pending}
                warm_pending = False
                status = None
            elif ev == "response":
                status = r.get("status")
                if pending is not None:
                    pending["status"] = status
            elif ev == "answer" and pending is not None:
                usage = r.get("usage")
                tokens, split, cached = tokens_of_usage(usage)
                tier = r.get("service_tier")
                if tier is None and isinstance(usage, dict):
                    tier = usage.get("service_tier")
                from_warming = pending.pop("_from_warming", False)
                pending.update({"done": r["t"], "model": r.get("model") or pending["model"], "tokens": tokens,
                                "write_by_lifetime": split, "answer_type": r.get("type"),
                                "service_tier": tier})
                # Pi 1.11.0's built-in cache_warm emits `warming: warm` right before sending a 1-token replay;
                # require both conditions because in arm K `warming: warm` also appears when pi-cache-keeper stops it.
                if from_warming and tokens is not None and tokens["output"] == 1:
                    pending["kind"] = "keep-warm"
                    pending["by"] = "client"
                    pending["trigger"] = "cache_warm"
                if pending["status"] is None and r.get("type") in ("response.completed", "message_stop"):
                    pending["status"] = 200
                reported[sess] = reported[sess] or cached
                rows.append(pending)
                pending = None
        if pending is not None:
            pending.pop("_from_warming", None)
            rows.append(pending)
        # the client's compactions: Pi's compaction_end with the summary request's usage; and arm C's own client's
        # (Claude Code's compact_boundary, the Codex CLI's compacted record), which the runner writes as a
        # `native_compaction` line: a compaction of the session, its cost unknown where the client gives no usage
        start = None
        for e in read_jsonl(os.path.join(arm_dir, f"{sess}-events.jsonl")):
            if e.get("type") == "native_compaction":
                u = e.get("usage")
                tokens, split, _ = tokens_of_usage(u) if u else (None, None, False)
                rows.append({"at": iso(ts_of(e["at"])), "done": iso(ts_of(e["at"])), "session": sess,
                             "kind": "compaction", "by": "client", "trigger": e.get("reason"),
                             "model": sessions[sess]["model"], "status": None, "tokens": tokens,
                             "write_by_lifetime": split, "asked": None, "asked_s": None, "asked_recorded": False,
                             "service_tier": u.get("service_tier") if isinstance(u, dict) else None,
                             "context_before": e.get("tokensBefore"), "context_after": None,
                             "cost_unknown": tokens is None})
                continue
            if e.get("type") == "compaction_start":
                start = e.get("at")
            elif e.get("type") == "compaction_end":
                res = e.get("result") or {}
                if e.get("aborted") or not res.get("usage"):
                    start = None
                    continue
                tokens, split, _ = tokens_of_usage(res["usage"])
                rows.append({"at": iso(ts_of(start if start is not None else e["at"])), "done": iso(ts_of(e["at"])),
                             "session": sess, "kind": "compaction", "by": "client", "trigger": e.get("reason"),
                             "model": sessions[sess]["model"], "status": None, "tokens": tokens,
                             "write_by_lifetime": split, "asked": None, "asked_s": None, "asked_recorded": False,
                             "context_before": res.get("tokensBefore"),
                             "context_after": res.get("estimatedTokensAfter")})
                start = None
    # the extension's log: keep-warm refreshes, and who started a compaction
    log = read_jsonl(os.path.join(arm_dir, arm["extension_log"])) if arm.get("extension_log") else []
    for x in log:
        if x.get("event") == "result" and x.get("usage"):
            done = ts_of(x["at"])
            for r in rows:
                if r["kind"] == "compaction" and abs(ts_of(r["done"]) - done) < 60 \
                        and r["tokens"]["cache_read"] == int(x["usage"].get("cacheRead") or 0):
                    r["by"] = x.get("by") or "extension"
                    r["trigger"] = x.get("trigger") or r["trigger"]
        if x.get("event") == "warm" and x.get("usage") and x.get("action") in ("warm", "missed", "cancelled"):
            tokens, split, _ = tokens_of_usage(x["usage"])
            model = (x.get("model") or "").split("/")[-1]
            sess = _session_of_model(arm, model)
            if sess is None:   # one model in both sessions: the session whose context it refreshed
                ctx = x.get("contextTokens")
                sess = min(sessions, key=lambda s: min((abs(_prompt(r) - (ctx or 0)) for r in rows
                                                        if r["session"] == s and r["tokens"]), default=math.inf))
            done = ts_of(x["at"])
            sent = done - float(x.get("seconds") or 0)
            twin = next((r for r in rows if r["by"] == "client" and r["kind"] in ("work", "keep-warm")
                         and r["session"] == sess and r["tokens"]
                         and abs(ts_of(r["at"]) - sent) < 3 and r["tokens"]["cache_read"] == tokens["cache_read"]), None)
            if twin is not None:   # it also passed the recorder: counted once, as the refresh
                twin["kind"], twin["by"], twin["trigger"] = "keep-warm", "extension", x.get("action")
                continue
            rows.append({"at": iso(sent), "done": iso(done), "session": sess, "kind": "keep-warm", "by": "extension",
                         "trigger": x.get("action"), "model": model, "status": None, "tokens": tokens,
                         "write_by_lifetime": split, "asked": None, "asked_s": None, "asked_recorded": False})
    rows.sort(key=lambda r: (ts_of(r["at"]), r["session"]))
    # per session: the lifetime written, the idle time, the outcome, the dollars
    out_sessions = []
    for sess, info in sessions.items():
        entry = entry_for(prices, info["entry"]) if info.get("entry") else None
        srows = [r for r in rows if r["session"] == sess]
        asked_set = {r["asked"] for r in srows if r["asked_recorded"]}
        asked_s = next((r["asked_s"] for r in srows if r["asked_recorded"] and r["asked_s"]), None)
        answered_writes = [
            wp.lifetime_in_effect(entry, None, r["write_by_lifetime"])[0]
            for r in srows
            if entry is not None and r["tokens"] and r["tokens"]["cache_write"] and r["write_by_lifetime"]
        ]
        answered_s = max(dict.fromkeys(answered_writes), key=answered_writes.count) if answered_writes else None
        prior_prompt, prior_done = None, None
        written = []
        for r in srows:
            r["entry"] = info.get("entry")
            if r["tokens"] is None:
                r.update({"write_lifetime_s": None, "write_lifetime_from": None, "idle_s": None,
                          "prior_prompt_tokens": prior_prompt, "outcome": None,
                          "usd": None if r.get("cost_unknown") else 0.0})
                continue
            if entry is None:
                raise SystemExit(f"{arm['id']}/{sess}: entry {info.get('entry')!r} is not in prices.json")
            asked_for_row = r["asked_s"] if r["asked_recorded"] else asked_s
            lifetime, source = wp.lifetime_in_effect(entry, asked_for_row, r["write_by_lifetime"])
            # Keeper's journal omits cacheWrite1h and refreshes bypass the recorder: when a keep-warm row carries no
            # write split and the session sent no explicit ttl (e.g. KP Claude login promoted to 1h by Provimux),
            # inherit the session's answered cache-write lifetime instead of silently falling back to the entry default.
            if (r["kind"] == "keep-warm" and r["write_by_lifetime"] is None
                    and asked_for_row is None and answered_s is not None):
                lifetime, source = answered_s, "session_answer"
            r["write_lifetime_s"], r["write_lifetime_from"] = lifetime, source
            if r["tokens"]["cache_write"]:
                written.append(lifetime)
            r["idle_s"] = round(ts_of(r["at"]) - prior_done, 3) if prior_done is not None else None
            r["prior_prompt_tokens"] = prior_prompt
            r["outcome"] = judge(r["tokens"], prior_prompt, reported[sess] if r["kind"] == "work" or r["by"] == "client"
                                 else reported[sess])
            r["usd"] = price_row(entry, r)
            prior_prompt = _prompt(r)
            prior_done = ts_of(r["done"] or r["at"])
        level = max(set(written), key=written.count) if written else (asked_s if asked_s else None)
        if entry is not None and level is None:
            level, _ = wp.lifetime_in_effect(entry, None, None)
        out_sessions.append({
            "session": sess, "model": info["model"], "entry": info.get("entry"),
            "cache_asked": next(iter(asked_set)) if len(asked_set) == 1 else None,
            "one_level": len(asked_set) <= 1,
            "lifetime_s": safe_lifetime(entry, level) if entry else None,
            "window_tokens": info.get("window_tokens"),
            "cached_reported": reported[sess]})
    return rows, out_sessions


def usd_of(r):
    """A row's dollars in a sum: a compaction whose cost the client did not give (None) adds nothing, and says so
    apart (the `compaction-cost-unknown` caveat)."""
    return r["usd"] or 0.0


def inherited_keep_warm_impact(rows, prices):
    """Count and dollar impact of keep-warm rows that inherited the session's answered cache-write lifetime
    (`write_lifetime_from == 'session_answer'`) relative to pricing them at the entry's default lifetime."""
    rows_total = writes_count = write_tokens = 0
    usd_total = default_total = 0.0
    by_arm = {}
    for arm_id, arm_rows in rows.items():
        arm_rows_n = arm_writes_n = arm_tokens = 0
        arm_usd = arm_default = 0.0
        for r in arm_rows:
            if r.get("kind") != "keep-warm" or r.get("write_lifetime_from") != "session_answer":
                continue
            arm_rows_n += 1
            toks = r.get("tokens")
            if not toks or not toks.get("cache_write"):
                continue
            entry = entry_for(prices, r.get("entry"))
            if entry is None:
                continue
            default_lt, _ = wp.lifetime_in_effect(entry, None, None)
            default_usd = price_row(entry, dict(r, write_lifetime_s=default_lt, write_by_lifetime=None))
            arm_writes_n += 1
            arm_tokens += toks["cache_write"]
            arm_usd += usd_of(r)
            arm_default += default_usd
        if arm_rows_n:
            by_arm[arm_id] = {
                "rows": arm_rows_n, "writes_count": arm_writes_n, "write_tokens": arm_tokens,
                "usd": round(arm_usd, 6), "default_usd": round(arm_default, 6),
                "delta_usd": round(arm_usd - arm_default, 6),
            }
            rows_total += arm_rows_n
            writes_count += arm_writes_n
            write_tokens += arm_tokens
            usd_total += arm_usd
            default_total += arm_default
    return {
        "rows": rows_total, "writes_count": writes_count, "write_tokens": write_tokens,
        "usd": round(usd_total, 6), "default_usd": round(default_total, 6),
        "delta_usd": round(usd_total - default_total, 6), "by_arm": by_arm,
    }


def _prompt(r):
    t = r["tokens"]
    return t["uncached"] + t["cache_read"] + t["cache_write"]


def public_row(r):
    """A row as requests.jsonl holds it."""
    keys = ("at", "done", "session", "step", "kind", "by", "trigger", "model", "entry", "status", "tokens",
            "write_by_lifetime", "write_lifetime_s", "write_lifetime_from", "asked", "asked_recorded", "idle_s",
            "prior_prompt_tokens", "outcome", "usd")
    out = {k: r.get(k) for k in keys}
    if out["write_by_lifetime"]:
        out["write_by_lifetime"] = {str(k): v for k, v in sorted(out["write_by_lifetime"].items())}
    tier = _price_service_tier(r.get("service_tier"))
    if tier is not None:
        out["service_tier"] = tier
    return out


# ---------------------------------------------------------------------------------------------------------------
# Steps, points, breaks, misses, events

def _refusals(arm_dir, sessions):
    """The client's own words where it refused a step: Pi's `response` to a command with success false."""
    out = {}
    for sess in sessions:
        for e in read_jsonl(os.path.join(arm_dir, f"{sess}-events.jsonl")):
            if e.get("type") == "response" and e.get("success") is False:
                out.setdefault(sess, []).append((ts_of(e["at"]), e.get("command"), e.get("error")))
    return out


def step_row(s):
    """A line of steps.jsonl in one shape: run 1's (t_sent, t_first, t_done and scheduled in POSIX seconds, `to`)
    or the runner's (sent, first_answer, settled and scheduled as UTC times, `session`, `skipped`)."""
    def t(*keys):
        for k in keys:
            if s.get(k) is not None:
                return ts_of(s[k])
        return None
    return dict(s, t_sent=t("t_sent", "sent"), t_first=t("t_first", "first_answer"), t_done=t("t_done", "settled"),
                scheduled=t("scheduled"), to=s.get("to") or s.get("session"),
                reason=s.get("skipped") or s.get("reason"))


def steps_of(arm_dir, scenario, rows, sessions=("main", "side")):
    """Each step with its own requests' dollars, what the arm sent after it settled and before the next step, and
    the running total. A request belongs to the last step sent before it; once that step has settled, it belongs
    to the idle time after it."""
    raw = [step_row(s) for s in read_jsonl(os.path.join(arm_dir, "steps.jsonl")) if s.get("id")]
    refusals = _refusals(arm_dir, sessions)
    by_scn = {s["id"]: s for s in scenario["steps"]}
    sent = sorted((s for s in raw if s.get("t_sent") is not None), key=lambda s: s["t_sent"])
    slot = {s["id"]: {"usd": 0.0, "idle": 0.0, "n": 0} for s in raw}
    for r in rows:
        t = ts_of(r["at"])
        prev = [s for s in sent if s["t_sent"] <= t + SENT_GRACE_S]
        if not prev:
            r["step"], r["_slot"] = None, None
            continue
        s = prev[-1]
        r["_slot"] = s["id"]
        if r["kind"] == "work" and t <= (s.get("t_done") or s["t_sent"]) + SETTLE_GRACE_S:
            r["step"] = s["id"]
            slot[s["id"]]["usd"] += usd_of(r)
            slot[s["id"]]["n"] += 1
        else:
            r["step"] = None
            slot[s["id"]]["idle"] += usd_of(r)
    out, running = [], 0.0
    seen = set()
    for s in raw:
        sid = s["id"]
        if sid in seen:
            continue
        seen.add(sid)
        scn = by_scn.get(sid)
        session = s.get("to") or (scn["session"] if scn else "main")
        status, reason = "sent", None
        if s.get("t_sent") is None:
            status, reason = "skipped", s.get("reason") or "not sent"
        elif not s.get("ok"):
            # never the provider's or the client's words: a category (Pi's own "Nothing to compact" as it is)
            words = next((w for t, c, w in refusals.get(session, []) if abs(t - s["t_sent"]) < 60), None)
            if words and s.get("kind") == "compact":
                reason = f"refused by the client: {ws.public_refusal(words)}"
            else:
                status, reason = "failed", ws.public_refusal(words or s.get("error") or "provider_error")
        running += slot[sid]["usd"] + slot[sid]["idle"]
        t_sent = s.get("t_sent")
        out.append({
            "step": sid, "session": session, "status": status, "reason": reason, "extra": ws.is_extra(sid),
            "sent": iso(t_sent),
            "late_s": round(t_sent - s["scheduled"], 3) if t_sent is not None and s.get("scheduled") is not None else None,
            "first_answer_s": round(s["t_first"] - t_sent, 3) if t_sent is not None and s.get("t_first") else None,
            "settled_s": round(s["t_done"] - t_sent, 3) if t_sent is not None and s.get("t_done") else None,
            "requests": slot[sid]["n"], "usd": round(slot[sid]["usd"], 6), "idle_usd": round(slot[sid]["idle"], 6),
            "running_usd": round(running, 6), "context_tokens": s.get("context"),
            "_raw": s})
    # the scenario's steps the arm never reached are skipped
    for scn in scenario["steps"]:
        if scn["id"] not in seen:
            out.append({"step": scn["id"], "session": scn["session"], "status": "skipped",
                        "reason": "not reached before the day's end", "extra": False, "sent": None, "late_s": None,
                        "first_answer_s": None, "settled_s": None, "requests": 0, "usd": 0.0, "idle_usd": 0.0,
                        "running_usd": round(running, 6), "context_tokens": None, "_raw": {}})
    return out


def points_of(scenario, steps):
    by = {s["step"]: s for s in steps}
    out = []
    for p in scenario["points"]:
        s = by.get(p["after_step"])
        done = None
        if s and s["sent"]:
            raw = s["_raw"]
            done = iso(raw.get("t_done") or raw.get("t_sent"))
        out.append({"point": p["id"], "at": done, "usd": s["running_usd"] if s and s["status"] != "skipped" else None,
                    "context_tokens": s["context_tokens"] if s else None})
    return out


def _miss_usd(entry, r):
    """What a miss cost over a hit: the tokens it could have read and did not, at the write rate less the read."""
    could = min(r["prior_prompt_tokens"], _prompt(r)) - r["tokens"]["cache_read"]
    if could <= 0:
        return 0.0
    write, read = wp.rates_at(entry, _prompt(r), r["write_lifetime_s"], r["at"])
    return round(could * max((write or 0.0) - (read or 0.0), 0.0) / 1e6, 6)


def breaks_of(scenario, rows, lifetimes, steps=None, prices=None):
    """Each break of the scenario for the arm: the idle time measured from its requests, the lifetime in effect,
    warm, cold or edge by those two alone, what was spent during it, the first request's outcome and what a miss
    cost over a hit."""
    by_step = {s["step"]: s for s in (steps or [])}
    out = []
    for b in scenario["breaks"]:
        sess = b["session"]
        before = by_step.get(b["before_step"])
        lifetime = lifetimes.get(sess)
        rec = {"break": b["id"], "idle_s": None, "lifetime_s": lifetime, "expected": "unknown", "kept_warm": 0,
               "compactions": 0, "spent_usd": 0.0, "first_request": "not_sent", "prompt_tokens": None,
               "read_tokens": None, "first_message_usd": None, "first_answer_s": None, "miss_usd": None}
        if before is None or before["sent"] is None:
            out.append(rec)
            continue
        t0 = ts_of(before["sent"])
        work = [r for r in rows if r["session"] == sess and r["kind"] == "work" and r["tokens"]]
        last = [r for r in work if ts_of(r["at"]) < t0 - SENT_GRACE_S]
        nxt = [r for r in work if ts_of(r["at"]) >= t0 - SENT_GRACE_S]
        if not nxt:
            out.append(rec)
            continue
        first = nxt[0]
        start = ts_of(last[-1]["done"] or last[-1]["at"]) if last else None
        end = ts_of(first["at"])
        during = [r for r in rows if r["session"] == sess and r["kind"] != "work"
                  and (r["tokens"] or r.get("cost_unknown")) and start is not None and start <= ts_of(r["at"]) < end]
        idle = round(end - start, 3) if start is not None else None
        expected = "unknown"
        if idle is not None and lifetime:
            expected = "warm" if idle < (1 - EDGE) * lifetime else "cold" if idle > (1 + EDGE) * lifetime else "edge"
        entry = entry_for(prices, first["entry"]) if prices else None
        # the first message after the break: the step that sent the first request (a refused /compact sends none)
        msg = by_step.get(first.get("_slot")) or before
        rec.update({
            "idle_s": idle, "expected": expected,
            "kept_warm": sum(1 for r in during if r["kind"] == "keep-warm"),
            "compactions": sum(1 for r in during if r["kind"] == "compaction"),
            "spent_usd": round(sum(usd_of(r) for r in during), 6),
            "first_request": first["outcome"] if first["outcome"] in ("hit", "miss", "rewrite", "not_reported") else "not_sent",
            "prompt_tokens": _prompt(first), "read_tokens": first["tokens"]["cache_read"],
            "first_message_usd": msg["usd"], "first_answer_s": msg["first_answer_s"],
            "miss_usd": 0.0 if first["outcome"] == "hit" else (_miss_usd(entry, first) if first["outcome"] == "miss" and entry else None)})
        first["_break"] = b["id"]
        for r in during:
            r["_break"] = b["id"]
        out.append(rec)
    return out


def misses_of(rows, lifetimes, prices=None):
    """Every miss, at a break or at work, explained (idle longer than the lifetime in effect) or not."""
    out = []
    for r in rows:
        if r.get("outcome") != "miss":
            continue
        lifetime = lifetimes.get(r["session"])
        idle = r["idle_s"] or 0.0
        entry = entry_for(prices, r["entry"]) if prices else None
        explained = lifetime is not None and idle > lifetime
        note = None
        if lifetime is None:
            note = "the lifetime in effect is not known"
        out.append({"at": r["at"], "session": r["session"], "step": r["step"] or r.get("_slot"),
                    "break": r.get("_break"), "during": "break" if r.get("_break") else "work",
                    "idle_s": round(idle, 3), "lifetime_s": lifetime, "prompt_tokens": _prompt(r),
                    "read_tokens": r["tokens"]["cache_read"],
                    "usd_over_hit": _miss_usd(entry, r) if entry else 0.0, "explained": explained, "note": note})
    return out


def events_of(rows):
    out = []
    for r in rows:
        if r["kind"] == "work" or (r["tokens"] is None and not r.get("cost_unknown")):
            continue
        before = r.get("context_before") if r["kind"] == "compaction" else r["prior_prompt_tokens"]
        after = r.get("context_after") if r["kind"] == "compaction" else _prompt(r)
        out.append({"at": r["at"], "session": r["session"], "kind": r["kind"], "by": r["by"], "trigger": r["trigger"],
                    "usd": None if r["usd"] is None else round(r["usd"], 6), "tokens": r["tokens"],
                    "verdict": r["outcome"] if r["outcome"] in ("hit", "miss") else None,
                    "context_before": before, "context_after": after})
    return out


# ---------------------------------------------------------------------------------------------------------------
# Recall

def _question_of(step_id, scenario, raw):
    if raw.get("question"):
        return raw["question"]
    base = step_id.split("@", 1)[0]
    by = {s["id"]: s for s in scenario["steps"]}
    if base in by:
        return by[base]["question"]
    qs = {q["id"] for q in scenario["recall"]["questions"]}
    if base in qs:
        return base
    m = re.search(r"(\d+)$", base)     # run 1's day script: r-cmp-<n>, the n-th after-compaction question
    after = scenario["recall"]["after_compaction"]
    if m and 1 <= int(m.group(1)) <= len(after):
        return after[int(m.group(1)) - 1]
    return None


def rule_score(question, answer, decline):
    """By rule (section 1.6): right when an accept pattern matches, declined when none does and a decline pattern
    does, wrong otherwise; None (by hand) for a key read from the arm's records, or for an answer that matches and
    also holds a second, different value of the key's shape."""
    key = question["key"]
    if key["kind"] != "fixed":
        return None
    text = answer or ""
    if any(re.search(p, text, re.I) for p in key["accept"]):
        if key["shape"]:
            values = {m.group(0) for m in re.finditer(key["shape"], text, re.I)}
            others = {v for v in values if not any(re.fullmatch(p, v, re.I) or re.search(p, v, re.I) for p in key["accept"])}
            if others:
                return None
        return "right"
    if any(re.search(p, text, re.I | re.S) for p in decline):
        return "declined"
    return "wrong"


def score_recall(scenario, steps, notes, arm_id=None):
    """Each recall answer right, wrong or declined: by the key's patterns where the key is fixed, from notes.json
    where it is read from the arm's records or where an answer holds a second value of the key's shape. An answer
    that needs a hand score and has none in notes.json stops the report."""
    questions = {q["id"]: q for q in scenario["recall"]["questions"]}
    hand = {(h["arm"], h["step"]): h for h in notes.get("recall", [])}
    by_step = {s["step"]: s for s in steps}
    answers = []
    for s in [x for x in steps if x["extra"]] + [x for x in scenario["steps"] if x["kind"] == "recall"]:
        if isinstance(s, dict) and "at_min" in s:     # a scenario step
            st = by_step.get(s["id"])
            sid, extra = s["id"], False
        else:
            st, sid, extra = s, s["step"], True
        raw = st["_raw"] if st else {}
        qid = _question_of(sid, scenario, raw)
        if qid not in questions:
            raise SystemExit(f"arm {arm_id}: step {sid}: no question of the scenario")
        q = questions[qid]
        if st is None or st["status"] != "sent":
            answers.append({"step": sid, "question": qid, "extra": extra, "outcome": "not_asked", "by": None,
                            "key": None, "note": None, "answer": None})
            continue
        text = raw.get("answer") or ""
        h = hand.get((arm_id, sid))
        score = rule_score(q, text, scenario["recall"]["decline"])
        if h is not None:
            outcome, by, key, note = h["outcome"], "hand", h["key"], h["note"]
        elif score is not None:
            outcome, by, key, note = score, "rule", q["key"]["answer"], None
        else:
            raise SystemExit(f"arm {arm_id}: step {sid} ({qid}) needs a score by hand in notes.json: "
                             f"{text[:200]!r}")
        answers.append({"step": sid, "question": qid, "extra": extra, "outcome": outcome, "by": by, "key": key,
                        "note": note, "answer": text[:ANSWER_CUT]})
    main = [a for a in answers if not a["extra"]]
    extra = [a for a in answers if a["extra"]]
    for (a, sid) in hand:
        if a == arm_id and not any(x["step"] == sid for x in answers):
            raise SystemExit(f"notes.json: a hand score for {a} {sid}, which is no recall answer of the arm")
    return {"asked": sum(1 for a in main if a["outcome"] != "not_asked"),
            "right": sum(1 for a in main if a["outcome"] == "right"),
            "wrong": sum(1 for a in main if a["outcome"] == "wrong"),
            "declined": sum(1 for a in main if a["outcome"] == "declined"),
            "extra_asked": len(extra), "extra_right": sum(1 for a in extra if a["outcome"] == "right"),
            "answers": answers}


# ---------------------------------------------------------------------------------------------------------------
# Margin and comparisons

def margin(calibration_runs):
    """The margin in force for a scenario major, in percent, and its basis: t x sqrt(2) x s from the pooled
    calibration runs, never under MARGIN_FLOOR_PCT; MARGIN_PROVISIONAL_PCT while there is none.

    `calibration_runs` is a list of runs' records of kind calibration. Returns (margin_pct, basis, run ids,
    spread_pct, arms)."""
    groups = []
    for r in calibration_runs:
        totals = [a["totals"]["usd"] for a in r["arms"] if a["status"] == "ran" and a["totals"]]
        if len(totals) >= 2:
            groups.append(totals)
    if not groups:
        return MARGIN_PROVISIONAL_PCT, "provisional", [], None, None
    # pooled relative spread: each run's deviations from its own mean, as shares of that mean
    ss, dof, n = 0.0, 0, 0
    for totals in groups:
        mean = sum(totals) / len(totals)
        ss += sum(((t - mean) / mean) ** 2 for t in totals)
        dof += len(totals) - 1
        n += len(totals)
    s = math.sqrt(ss / dof) * 100
    t = T975.get(dof) or T975[max(k for k in T975 if k <= dof)]
    m = max(MARGIN_FLOOR_PCT, t * math.sqrt(2) * s)
    return round(m, 2), "calibration", [r["id"] for r in calibration_runs], round(s, 3), n


def verdict(pct, margin_pct):
    if pct < -margin_pct:
        return "less"
    if pct > margin_pct:
        return "more"
    return "not_told_apart"


def compare(arms, margin_pct, profiles=None):
    """Each arm that ran against the baseline, and the three checks of the arm through Provimux against the direct
    one (section 1.7). An arm that is not `ran` is in no comparison; a variant is also compared with its parent
    (section 1.9). Returns (comparisons, through_provimux)."""
    profiles = profiles or {}
    ran = {a["id"]: a for a in arms if a["status"] == "ran"}
    base = next((a for a in arms if profiles.get(a["profile"], {}).get("baseline")), None)
    comps = []

    def one(a, b):
        usd = a["totals"]["usd"] - b["totals"]["usd"]
        pct = 100 * usd / b["totals"]["usd"] if b["totals"]["usd"] else 0.0
        return {"arm": a["id"], "against": b["id"], "usd": round(usd, 6), "pct": round(pct, 2),
                "verdict": verdict(pct, margin_pct), "margin_pct": margin_pct}

    if base is not None and base["id"] in ran:
        for a in arms:
            if a["id"] != base["id"] and a["id"] in ran:
                comps.append(one(a, base))
    for a in arms:
        if a["variant_of"] and a["id"] in ran and a["variant_of"] in ran and a["variant_of"] != (base or {}).get("id"):
            comps.append(one(a, ran[a["variant_of"]]))
    tp = None
    gw = next((a for a in arms if a["through"] == "provimux" and a["variant_of"] is None), None)
    if gw is not None:
        direct = next((a for a in arms if a["through"] == "direct" and a["profile"] != gw["profile"]
                       and sorted(p["name"] for p in a["packages"]) == sorted(p["name"] for p in gw["packages"]
                                                                              if p["name"] != "pi-provimux")), None)
        if direct is not None and gw["id"] in ran and direct["id"] in ran:
            c = one(gw, direct)
            colder = [b2["break"] for b1, b2 in zip(direct["breaks"], gw["breaks"])
                      if b1["first_request"] == "hit" and b2["first_request"] == "miss"]
            within = c["pct"] <= margin_pct
            unexplained = gw["totals"]["unexplained_misses"]
            tp = {"arm": gw["id"], "against": direct["id"], "usd": c["usd"], "pct": c["pct"], "within_margin": within,
                  "colder_breaks": colder, "unexplained_misses": unexplained,
                  "holds": within and not colder and unexplained == 0}
    return comps, tp


# ---------------------------------------------------------------------------------------------------------------
# The run

def _arm_record(run_dir, man_arm, scenario, prices, notes):
    a = man_arm["id"]
    base = {"id": a, "profile": man_arm["profile"], "label": man_arm["label"], "variant_of": man_arm["variant_of"],
            "status": "not_run", "reason": man_arm.get("reason"), "evidence": man_arm.get("evidence"),
            "client": man_arm["client"], "packages": man_arm["packages"], "through": man_arm["through"],
            "settings": man_arm["settings"], "settings_changed": man_arm["settings_changed"], "sessions": [],
            "totals": None, "points": [], "steps": [], "breaks": [], "events": [], "misses": [], "recall": None,
            "files": []}
    if man_arm["status"] == "not_run":
        return base, []
    arm_dir = os.path.join(run_dir, a)
    rows, sessions = requests_of(arm_dir, prices, man_arm)
    steps = steps_of(arm_dir, scenario, rows, [s["session"] for s in man_arm["sessions"]])
    lifetimes = {s["session"]: s["lifetime_s"] for s in sessions}
    brks = breaks_of(scenario, rows, lifetimes, steps, prices)
    misses = misses_of(rows, lifetimes, prices)
    recall = score_recall(scenario, steps, notes, a)
    kw = [r for r in rows if r["kind"] == "keep-warm"]
    cp = [r for r in rows if r["kind"] == "compaction"]
    priced = [r for r in rows if r["tokens"]]
    first_reads = 0
    for s in sessions:
        srows = [r for r in priced if r["session"] == s["session"]]
        if srows:
            first_reads += srows[0]["tokens"]["cache_read"]
    failed = sum(1 for s in steps if s["status"] == "failed")
    skipped = sum(1 for s in steps if s["status"] == "skipped")
    status, reason = "ran", None
    if skipped or failed > 2:
        status, reason = "partial", f"{failed} steps failed, {skipped} skipped"
    if man_arm.get("stopped"):
        status, reason = "partial", man_arm["stopped"]
    if not priced:
        status, reason = "failed", man_arm.get("stopped") or "no request was answered"
    totals = {
        "usd": round(sum(usd_of(r) for r in rows), 6), "requests": len(rows),
        "steps_sent": sum(1 for s in steps if s["status"] == "sent"), "steps_skipped": skipped,
        "tokens": {k: sum(r["tokens"][k] for r in priced) for k in ("uncached", "cache_read", "cache_write", "output")},
        "keep_warm_usd": round(sum(usd_of(r) for r in kw), 6), "keep_warm_count": len(kw),
        "compaction_usd": round(sum(usd_of(r) for r in cp), 6), "compaction_count": len(cp),
        "after_compaction_recall_usd": round(sum(s["usd"] for s in steps if s["extra"]), 6),
        "misses_at_breaks": sum(1 for m in misses if m["during"] == "break"),
        "misses_at_work": sum(1 for m in misses if m["during"] == "work"),
        "unexplained_misses": sum(1 for m in misses if not m["explained"]),
        "miss_usd": round(sum(m["usd_over_hit"] for m in misses), 6),
        "first_request_read_tokens": first_reads}
    files = sorted(os.path.relpath(os.path.join(arm_dir, f), run_dir) for f in os.listdir(arm_dir)
                   if os.path.isfile(os.path.join(arm_dir, f)))
    if "requests.jsonl" not in [os.path.basename(f) for f in files]:
        files = sorted(files + [f"{a}/requests.jsonl"])
    base.update({"status": status, "reason": reason, "sessions": sessions, "totals": totals,
                 "points": points_of(scenario, steps),
                 "steps": [{k: v for k, v in s.items() if not k.startswith("_")} for s in steps],
                 "breaks": brks, "events": events_of(rows), "misses": misses, "recall": recall, "files": files})
    return base, rows


def calibration_runs(root, scenario_major, exclude=None):
    import glob
    out = []
    for p in sorted(glob.glob(os.path.join(root, "results", "workday", "*", "run.json"))):
        r = read_json(p)
        if r["id"] != exclude and r["kind"] == "calibration" and r["scenario"]["version"].split(".")[0] == str(scenario_major):
            out.append(r)
    return out


def noise_when_made(root, scenario_major, run_id):
    """The manifest's `noise`: the calibration runs of the major the repository holds now (the run's own excluded)
    and the margin they give. The runner writes it before the first request; the report copies it into run.json and
    never works it out again, so that a later calibration changes no earlier run's margin or verdicts."""
    m, basis, ids, spread, arms = margin(calibration_runs(root, scenario_major, exclude=run_id))
    return {"margin_pct": m, "basis": basis, "calibration_runs": ids, "spread_pct": spread, "arms": arms}


def build(run_dir, root=None):
    """The run's record from its folder, and each arm's request rows. Returns (record, rows by arm); writes
    nothing."""
    run_dir = os.path.abspath(run_dir)
    root = root or os.path.dirname(os.path.dirname(os.path.dirname(run_dir)))
    man = read_json(os.path.join(run_dir, "manifest.json"))
    notes = read_json(os.path.join(run_dir, "notes.json"))
    prices = read_json(os.path.join(run_dir, "prices.json"))
    for name, doc, schema in (("manifest.json", man, "workday-manifest-1"), ("notes.json", notes, "workday-notes-1")):
        problems = ws.check_shape(doc, schema)
        if problems:
            raise SystemExit(f"{name}: " + "; ".join(problems[:10]))
    problems = ws.check_shape(prices, "workday-run-1", "#/properties/prices")
    if problems:
        raise SystemExit("prices.json: " + "; ".join(problems[:10]))
    if os.path.basename(run_dir) != man["id"]:
        raise SystemExit(f"{run_dir}: the folder is not the manifest's run {man['id']}")
    spath = ws.scenario_path(root, man["scenario"]["id"], man["scenario"]["version"])
    if ws.sha256_file(spath) != man["scenario"]["sha256"]:
        raise SystemExit(f"{spath}: its sha256 is not the one the run ran")
    scenario = read_json(spath)
    profiles = {p["id"]: p for p in scenario["arms"]}
    refused = day_refusals(prices, [s["entry"] for a in man["arms"] if a["status"] == "started" for s in a["sessions"]
                                    if s["entry"]], man["date"], man["clock"]["timezone"])
    if refused:
        raise SystemExit("prices: " + "; ".join(refused))
    arms, rows = [], {}
    for man_arm in man["arms"]:
        rec, arm_rows = _arm_record(run_dir, man_arm, scenario, prices, notes)
        arms.append(rec)
        rows[man_arm["id"]] = arm_rows
    # the margin the run was made with, as its manifest recorded it: never worked out again from the calibrations
    # the repository holds now (a later one would change an earlier run's verdicts)
    m, basis, cal_runs = man["noise"]["margin_pct"], man["noise"]["basis"], list(man["noise"]["calibration_runs"])
    own_spread = None
    if man["kind"] == "calibration":
        _, _, _, own_spread, _ = margin([{"id": man["id"], "arms": arms}])
    comps, tp = compare(arms, m, profiles)
    all_rows = [r for rs in rows.values() for r in rs]
    base = next((a for a in arms if profiles.get(a["profile"], {}).get("baseline")), None)
    counts = man["kind"] != "pilot" and base is not None and base["status"] == "ran" and not any(
        c["id"] == "no-comparison" for c in notes["caveats"])
    not_run = list(notes["not_run"])
    caveats = list(notes["caveats"]) + unknown_compaction_caveat(rows)
    record = {
        "schema": "workday-run-1", "id": man["id"], "kind": man["kind"], "scenario": man["scenario"],
        "date": man["date"],
        "clock": {"timezone": man["clock"]["timezone"], "start": man["clock"]["start"],
                  "first_request": min((r["at"] for r in all_rows), default=None),
                  "last_request": max((r["at"] for r in all_rows), default=None)},
        "route": man["route"], "models": man["models"], "thinking": man["thinking"], "prices": prices,
        "pins": man["pins"], "arms": arms, "comparisons": comps, "through_provimux": tp,
        "noise": {"margin_pct": m, "basis": basis, "calibration_runs": cal_runs, "spread_pct": own_spread},
        "account_free": notes["account_free"], "not_run": not_run,
        "caveats": caveats, "counts": counts,
        "raw": {"folder": f"results/workday/{man['id']}/", "url": f"{REPO_URL}/tree/main/results/workday/{man['id']}"}}
    return record, rows


def unknown_compaction_caveat(rows):
    """The caveat the report adds where a client compacted by itself and gave no usage for it: those compactions are
    counted, and their cost is not known and in no total."""
    unknown = {}
    for a, arm_rows in rows.items():
        for r in arm_rows:
            if r["kind"] == "compaction" and r.get("cost_unknown"):
                unknown.setdefault(a, []).append(r)
    if not unknown:
        return []
    words = "; ".join(f"{a}: {len(rs)} ({', '.join(sorted({r['session'] for r in rs}))})" for a, rs in sorted(unknown.items()))
    return [{"id": "compaction-cost-unknown",
             "text": f"Compactions the client made by itself and reported no usage for ({words}): each is counted as a "
                     "compaction of its session, and its cost is not known, so it is in no total (usd null)."}]


def render(record, rows):
    """The bytes of run.json and of each arm's requests.jsonl."""
    files = {"run.json": json.dumps(record, indent=1, ensure_ascii=False) + "\n"}
    for a, arm_rows in rows.items():
        if arm_rows:
            files[f"{a}/requests.jsonl"] = "".join(json.dumps(public_row(r), ensure_ascii=False) + "\n" for r in arm_rows)
    return files


README_BEGIN = "<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->"
README_END = "<!-- end of the request count -->"


def _count_words(n, one, many):
    return f"{n} {one if n == 1 else many}"


def requests_words(rows):
    """The run's model requests counted from its rows, in words: the README's paragraph between README_BEGIN and
    README_END."""
    def per_arm(pick):
        counts = [(a, sum(1 for r in rs if pick(r))) for a, rs in rows.items()]
        return [(a, n) for a, n in counts if n]
    parts = []
    for pick, one, many in (
            (lambda r: r["asked_recorded"], "recorded as sent", "recorded as sent"),
            (lambda r: not r["asked_recorded"] and r["kind"] == "keep-warm", "keep-warm refresh", "keep-warm refreshes"),
            (lambda r: not r["asked_recorded"] and r["kind"] == "compaction", "compaction", "compactions"),
            (lambda r: not r["asked_recorded"] and r["kind"] not in ("keep-warm", "compaction"), "other", "others")):
        arms = per_arm(pick)
        total = sum(n for _, n in arms)
        if total:
            parts.append(f"{_count_words(total, one, many)} ({', '.join(f'{a} {n}' for a, n in arms)})")
    total = sum(len(rs) for rs in rows.values())
    text = (f"**Model requests.** {total} in all, one line each in `<arm>/requests.jsonl`: "
            + (", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts)) + ".")
    import textwrap
    return "\n".join(textwrap.wrap(text, 118, break_on_hyphens=False, break_long_words=False))


def readme_text(current, rows):
    """The run's README.md with its request count written again from the rows, or None where it has no place for one
    (no README_BEGIN ... README_END)."""
    if current is None or README_BEGIN not in current or README_END not in current:
        return None
    head, rest = current.split(README_BEGIN, 1)
    _, tail = rest.split(README_END, 1)
    return f"{head}{README_BEGIN}\n{requests_words(rows)}\n{README_END}{tail}"


def write(run_dir, root=None, check=False):
    record, rows = build(run_dir, root)
    files = render(record, rows)
    readme = os.path.join(run_dir, "README.md")
    current = None
    if os.path.exists(readme):
        with open(readme) as f:
            current = f.read()
    text = readme_text(current, rows)
    if text is not None:
        files["README.md"] = text
    problems = ws.check_shape(record, "workday-run-1")
    if not problems:
        parsed = {a: [json.loads(l) for l in files.get(f"{a}/requests.jsonl", "").splitlines()] for a in rows}
        problems = ws.check_record(record, parsed, root=root or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(run_dir)))))
    if problems:
        raise SystemExit("the record is not valid; nothing written:\n  " + "\n  ".join(problems[:40]))
    stale = []
    for rel, text in files.items():
        path = os.path.join(run_dir, rel)
        current = open(path).read() if os.path.exists(path) else None
        if current != text:
            stale.append(rel)
            if not check:
                with open(path, "w") as f:
                    f.write(text)
    return record, stale


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        raise SystemExit(__doc__)
    check = "--check" in argv
    run_dir = next(a for a in argv if not a.startswith("--"))
    record, stale = write(run_dir, check=check)
    if check:
        if stale:
            raise SystemExit(f"{run_dir}: out of date: {', '.join(stale)} (python3 harness/workday_report.py {run_dir})")
        print(f"{run_dir}: run.json, requests.jsonl and README.md's request count are up to date")
        return
    for a in record["arms"]:
        t = a["totals"]
        print(f"{a['id']:>3} {a['status']:<8} " + (f"${t['usd']:.2f}, {t['requests']} requests, "
                                                    f"recall {a['recall']['right']}/{a['recall']['asked']}" if t else (a["reason"] or "")))
    by_arm_rows = {a["id"]: read_jsonl(os.path.join(run_dir, a["id"], "requests.jsonl")) for a in record["arms"]
                   if a["totals"]}
    impact = inherited_keep_warm_impact(by_arm_rows, record["prices"])
    if impact["writes_count"]:
        detail = ", ".join(f"{a}: {v['writes_count']} ({v['write_tokens']:,} tok, {v['delta_usd']:+.6f} USD)"
                           for a, v in sorted(impact["by_arm"].items()) if v["writes_count"])
        print(f"note: {impact['writes_count']} keep-warm write row(s) inherited session answered lifetime "
              f"({detail}; total {impact['delta_usd']:+.6f} USD vs default)")
    print(("wrote " + ", ".join(stale)) if stale else "nothing changed")


if __name__ == "__main__":
    main()
