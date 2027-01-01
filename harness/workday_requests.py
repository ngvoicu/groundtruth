"""A working-day arm's raw files as priced requests, steps, breaks, misses and events
(docs/benchmark/working-day.md, sections 1.3 to 1.6). harness/workday_report.py builds run.json from them."""
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import workday_price as wp  # noqa: E402
import workday_schema as ws  # noqa: E402
from workday_schema import iso, read_jsonl, ts_of  # noqa: E402

MIN_READ_SHARE = 0.5     # a hit read at least half of the session's previous prompt ...
MIN_READ_TOKENS = 500    # ... and at least this many tokens (groundtruth's rule for a warm check)
REWRITE_SHARE = 0.5      # a prompt under half the previous one replaced the context: not judged
EDGE = 0.10              # a break within this share of the lifetime is `edge`
SETTLE_GRACE_S = 5       # a request this soon after its step settled is still the step's (run 1's report)
SENT_GRACE_S = 0.5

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
    """Group requests by the last step sent. Its running total includes idle costs up to the next step.
    Refreshes and compactions count as idle even when they finish while the step is still running."""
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


def points_of(scenario, steps, rows):
    """A point counts requests completed in either session by its time. The step's running total can include
    refreshes and compactions from the break that follows."""
    by = {s["step"]: s for s in steps}
    completed = [(ts_of(r["done"]), usd_of(r)) for r in rows if r["done"] is not None]
    out = []
    for p in scenario["points"]:
        s = by.get(p["after_step"])
        done = usd = None
        if s and s["sent"]:
            raw = s["_raw"]
            done = iso(raw.get("t_done") or raw.get("t_sent"))
            cutoff = ts_of(done)
            usd = round(math.fsum(cost for t, cost in completed if t <= cutoff), 6)
        out.append({"point": p["id"], "at": done, "usd": usd,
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
