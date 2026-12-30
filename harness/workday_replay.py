"""A request priced from an entry of the run's snapshot, only at rates in effect all day (requirement G0), and the
reference run replayed at those prices for the dry run (docs/benchmark/working-day.md, section 3.4).
harness/workday_price.py makes the snapshot."""
import datetime as dt
import json
import os
import sys
import time
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from workday_v3 import PARTS, Refused  # noqa: E402


# --- pricing over the run's stored price_entry snapshot -------------------------------------------------------------

def _ts(s):
    if isinstance(s, (int, float)):
        return float(s)
    if len(s) == 10:
        s += "T00:00:00Z"
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def asked_lifetime(entry, value):
    """The lifetime value a request carries (else the control's default) and what the control says it is:
    (value, selected, retention_s, profile). No value: the short profile. A value no option names selects nothing."""
    ret = entry.get("retention")
    if value is None and ret:
        value = ret["default"]
    if value is None:
        return None, True, None, "short"
    option = next((o for o in (ret or {}).get("options") or [] if o["value"] == value), None)
    if option is None:
        return value, False, None, None
    profile = option["profile"] if option["profile"] in ("short", "long") else None
    return value, True, option["retention_s"], profile


def _write(writes, unkeyed, asked_known, retention_s):
    """Cache-write price among rates keyed by lifetime and one keyed by none."""
    if not asked_known:
        if unkeyed is not None:
            return unkeyed
        return writes[min(writes)] if writes else None
    if retention_s is not None and retention_s in writes:
        return writes[retention_s]
    return unkeyed if not writes else None


def _split(rates):
    base = {m: next((r["usd_per_million"] for r in rates if r["meter"] == m and r["lifetime_s"] is None), None)
            for m in PARTS}
    writes = {r["lifetime_s"]: r["usd_per_million"] for r in rates
              if r["meter"] == "cache_write" and r["lifetime_s"] is not None}
    return base, writes


def effective(entry, input_tokens, at, service_tier=None):
    """The rates in effect for a request over a stored `price_entry` snapshot, before the write's lifetime is chosen:
    (parts, writes keyed by lifetime in seconds, the write keyed by none, is_intro). None where unknown."""
    intro = entry.get("introductory")
    if intro and _ts(at) < _ts(intro["list_from"]):
        if service_tier is not None or any(input_tokens > t["input_tokens_above"] for t in entry.get("tiers") or []):
            return None
        return {"input": intro["price_in"], "output": intro["price_out"], "cache_read": None}, {}, None, True
    if service_tier is not None and service_tier != "standard":
        tier = next((s for s in entry.get("service_tiers") or [] if s["value"] == service_tier), None)
        if tier is None:
            return None
        rates, tiers, change = tier["rates"], tier["tiers"], tier["next_change"]
    else:
        rates, tiers, change = entry["rates"], entry.get("tiers") or [], entry.get("next_change")
    if change and _ts(at) >= _ts(change["at"]):
        rates = change["rates"]
        if change.get("tiers") is not None:
            tiers = change["tiers"]
    base, writes = _split(rates)
    parts = {m: base[m] for m in ("input", "output", "cache_read")}
    unkeyed = base["cache_write"]
    for t in sorted(tiers, key=lambda t: t["input_tokens_above"]):
        if not input_tokens > t["input_tokens_above"]:
            break
        tb, tw = _split(t["rates"])
        for m in ("input", "output", "cache_read"):
            if tb[m] is not None:
                parts[m] = tb[m]
        if tw or tb["cache_write"] is not None:
            writes, unkeyed = tw, tb["cache_write"]
    return parts, writes, unkeyed, False


def in_effect(entry, situation):
    """Effective price per million (`{input, output, cache_read, cache_write}`, None where unknown) and safe lifetime
    from a stored `price_entry` snapshot, for `{input_tokens, lifetime, service_tier, at}`."""
    value, selected, retention_s, profile = asked_lifetime(entry, situation.get("lifetime"))
    if selected and profile is not None:
        lifetime_s = entry["cache_short_s"] if profile == "short" else entry["cache_long_s"]
    else:
        lifetime_s = None
    if entry["billing"] not in ("per_use", "reference"):
        return dict.fromkeys(PARTS), lifetime_s
    eff = effective(entry, situation["input_tokens"], situation["at"], situation.get("service_tier"))
    if eff is None:
        return dict.fromkeys(PARTS), lifetime_s
    parts, writes, unkeyed, intro = eff
    write = None if intro or not selected else _write(writes, unkeyed, value is not None, retention_s)
    return dict(parts, cache_write=write), lifetime_s


def write_lifetimes(entry):
    """The cache-write lifetimes the entry prices, shortest first."""
    return sorted({r["lifetime_s"] for r in entry["rates"] if r["meter"] == "cache_write" and r["lifetime_s"]})


def safe_lifetime(entry, write_lifetime_s):
    """The safe lifetime (`rely_on_s`) to rely on for a lifetime written: the profile of the control's option with
    those seconds; where the snapshot holds no control, the shortest lifetime the entry prices is the short profile."""
    options = (entry.get("retention") or {}).get("options") or []
    option = next((o for o in options if o["retention_s"] == write_lifetime_s and write_lifetime_s is not None), None)
    if option and option["profile"] in ("short", "long"):
        return entry["cache_short_s"] if option["profile"] == "short" else entry["cache_long_s"]
    levels = write_lifetimes(entry)
    if write_lifetime_s is None or not levels or write_lifetime_s <= levels[0]:
        return entry["cache_short_s"]
    return entry["cache_long_s"]


def lifetime_in_effect(entry, asked, reported):
    """The lifetime of a request, from what the answer reported writing, else what the request carried, else the
    entry's default; with where it came from (answer, request, default). None where none is known."""
    if reported:
        written = [s for s, n in reported.items() if n]
        if written:
            return max(written), "answer"
        return min(reported), "answer"
    if asked is not None:
        return asked, "request"
    _, _, seconds, _ = asked_lifetime(entry, None)
    if seconds is not None:
        return seconds, "default"
    levels = write_lifetimes(entry)
    return (levels[0], "default") if levels else (None, "default")


def day_bounds_of(ts, timezone):
    """Local calendar day bounds `[midnight, next_midnight]` around POSIX timestamp `ts` in `timezone`."""
    tz = ZoneInfo(timezone)
    day = dt.datetime.fromtimestamp(ts, tz=tz).date()
    start = dt.datetime(day.year, day.month, day.day, tzinfo=tz)
    return start.timestamp(), (start + dt.timedelta(days=1)).timestamp()


def day_refusal(entry, first_ts, last_ts):
    """Requirement G0: why the benchmark will not price `entry` for a run spanning `[first_ts, last_ts]`: an
    introductory price in effect during the run, or a dated/time-window price change falling inside it. None when
    the rates in the snapshot hold throughout."""
    intro = entry.get("introductory")
    if intro and first_ts < _ts(intro["list_from"]):
        return (f"{entry['ref']}: an introductory price is in effect until {intro['list_from']}: "
                "the benchmark does not price it")
    changes = [entry.get("next_change")] + [s.get("next_change") for s in entry.get("service_tiers") or []]
    for c in changes:
        if c and first_ts <= _ts(c["at"]) <= last_ts:
            return f"{entry['ref']}: its price changes at {c['at']}, inside the run's day: the benchmark does not price it"
    return None


def price_request(entry, tokens, write_lifetime_s, at=None, write_split=None, service_tier=None):
    """One request's dollars from a stored `price_entry` snapshot: input-size tier (cached tokens included), active
    date rules, cache-write rate of `write_lifetime_s` (or per-bucket `write_split`), and optional `service_tier`.
    Raises `Refused` for an introductory price in effect, a dated change already taken effect, or an unknown rate."""
    when = at if at is not None else dt.datetime.now(dt.timezone.utc).isoformat()
    intro = entry.get("introductory")
    if intro and _ts(when) < _ts(intro["list_from"]):
        raise Refused(f"{entry['ref']}: an introductory price is in effect at {when}: not priced")
    if service_tier is not None and service_tier != "standard":
        tier_obj = next((s for s in entry.get("service_tiers") or [] if s["value"] == service_tier), None)
        if tier_obj is None:
            raise Refused(f"{entry['ref']}: no {service_tier} service tier price: not priced")
        change = tier_obj.get("next_change")
    else:
        change = entry.get("next_change")
    if change and _ts(when) >= _ts(change["at"]):
        raise Refused(f"{entry['ref']}: its price changed at {change['at']}, before this request: read the prices again")
    if entry["billing"] not in ("per_use", "reference"):
        raise Refused(f"{entry['ref']}: billing {entry['billing']}: no price")
    prompt = tokens["uncached"] + tokens["cache_read"] + tokens["cache_write"]
    eff = effective(entry, prompt, when, service_tier=service_tier)
    if eff is None:
        raise Refused(f"{entry['ref']}: price unknown for this request: not priced")
    parts, writes, unkeyed, _ = eff
    items = [("input", tokens["uncached"], parts["input"]), ("cache_read", tokens["cache_read"], parts["cache_read"]),
             ("output", tokens["output"], parts["output"])]
    if write_split and sum(write_split.values()) == tokens["cache_write"]:
        items += [("cache_write", n, _write(writes, unkeyed, True, int(s))) for s, n in sorted(write_split.items())]
    else:
        items.append(("cache_write", tokens["cache_write"], _write(writes, unkeyed, write_lifetime_s is not None,
                                                                   write_lifetime_s)))
    usd = 0.0
    for meter, n, rate in items:
        if not n:
            continue
        if rate is None:
            raise Refused(f"{entry['ref']}: no {meter} price for this request (lifetime {write_lifetime_s}): not priced")
        usd += n * rate
    return usd / 1e6


def rates_at(entry, input_tokens, write_lifetime_s, at=None, service_tier=None):
    """The write and read price per million for a request's size and lifetime: what a miss cost is reckoned by."""
    when = at if at is not None else dt.datetime.now(dt.timezone.utc).isoformat()
    eff = effective(entry, input_tokens, when, service_tier=service_tier)
    if eff is None:
        return None, None
    parts, writes, unkeyed, _ = eff
    return _write(writes, unkeyed, write_lifetime_s is not None, write_lifetime_s), parts["cache_read"]


# --- the dry run's price: the reference run replayed (section 3.4) -------------------------------------------------

EXPIRY_LEAD_S = 20             # pi-cache-keeper's EXPIRY_LEAD_MS: it compacts before expiry this long before it
REFRESH_OUTPUT_TOKENS = 16     # what run 1's refreshes answered (a one-token cap that some APIs raise)
PI_WARM_MAX_AGE_S = 60 * 60    # Pi 1.11.0 CACHE_WARMING_MAX_AGE_MS (streaming safety limit: 60 minutes)
PI_WARM_MAX_IDLE_AGE_S = 30 * 60  # Pi 1.11.0 CACHE_WARMING_MAX_IDLE_AGE_MS (idle safety limit: 30 minutes)
PI_WARM_MIN_SAVINGS_USD = 0.05    # Pi 1.11.0 CACHE_WARMING_MINIMUM_EXPECTED_SAVINGS ($0.05)
PI_WARM_IDLE_PROB = 0.15          # Pi 1.11.0 CACHE_WARMING_IDLE_CONTINUATION_PROBABILITY (15%)


def _at(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def prompt_of(tokens):
    return tokens["uncached"] + tokens["cache_read"] + tokens["cache_write"]


def cold(tokens):
    """A request that came back to a cold cache: all of its prompt is written and nothing is read."""
    return dict(tokens, cache_read=0, cache_write=tokens["cache_read"] + tokens["cache_write"])


def warm_lead_s(lifetime_s):
    """pi-cache-keeper's `warmLeadMs`: how long before expiry it refreshes, 5% of the lifetime and at least 25 s."""
    return max(EXPIRY_LEAD_S + 5, int(lifetime_s * 1000 * 0.05) / 1000)


def refresh_limit(entry, prompt, write_lifetime_s, at):
    """pi-cache-keeper's `warmBudget`: the refreshes one idle period may send, fixed at its start, as many as one cache
    miss pays for: the miss (the prompt at the write price less the read price, at the rates of its size) over one
    refresh (the prompt read, one token out). 0 where a price it needs is unknown or a miss pays for none."""
    write, read = rates_at(entry, prompt, write_lifetime_s, at)
    if not prompt or write is None or read is None:
        return 0
    refresh = price_request(entry, {"uncached": 0, "cache_read": prompt, "cache_write": 0, "output": 1},
                            write_lifetime_s, at)
    miss = max(0.0, prompt * (write - read) / 1e6)
    return int(miss // refresh) if refresh > 0 and miss > refresh else 0


def refresh_times(idle_from, next_at, lifetime_s, keep_warm_minutes, limit):
    """When pi-cache-keeper refreshes in an idle period that starts at `idle_from` (the last answer) and ends at
    `next_at` (the next request): each `warm_lead_s` before the cache expires, the cache counted from the last send,
    while the period's limit allows and while the cache would expire inside `keep_warm_minutes` of the period's start
    (`wantsWarm`). Its own rule, so the count follows the target's lifetime and prices, not run 1's times."""
    if not lifetime_s or keep_warm_minutes <= 0 or limit < 1:
        return []
    every = lifetime_s - warm_lead_s(lifetime_s)
    out, last = [], idle_from
    while len(out) < limit and last + lifetime_s < idle_from + keep_warm_minutes * 60:
        t = last + every
        if t >= next_at:
            break
        out.append(t)
        last = t
    return out


def pi_warm_delay_s(ttl_s):
    """Pi 1.11.0's `getCacheWarmingDelayMs` in seconds: 90% of TTL while keeping at least 10 s of margin."""
    if not ttl_s or ttl_s <= 10:
        return None
    return max(1, int(min(ttl_s * 0.9, ttl_s - 10)))


def pi_warm_pays(entry, prompt, write_lifetime_s, at, phase="idle"):
    """Pi 1.11.0's `evaluateCacheWarming`: whether a refresh of `prompt` tokens in `phase` ('idle' or 'streaming')
    meets the `$0.05` minimum expected-savings threshold (`prob * missCost - warmCost >= 0.05`)."""
    if not prompt:
        return False
    write, read = rates_at(entry, prompt, write_lifetime_s, at)
    if read is None:
        return False
    if write is None:
        eff = effective(entry, prompt, at)
        if eff is None or eff[0]["input"] is None:
            return False
        write = eff[0]["input"]
    warm = price_request(entry, {"uncached": 0, "cache_read": prompt, "cache_write": 0, "output": 1},
                         write_lifetime_s, at)
    miss = max(0.0, prompt * (write - read) / 1e6)
    prob = PI_WARM_IDLE_PROB if phase == "idle" else 1.0
    return (prob * miss - warm) >= PI_WARM_MIN_SAVINGS_USD


def pi_warm_times(idle_from, next_at, ttl_s, entry, prompt, write_lifetime_s, at, phase="idle"):
    """When Pi 1.11.0's built-in `CacheWarmer` refreshes between `idle_from` and `next_at`: every
    `pi_warm_delay_s(ttl_s)` until the fixed safety cap (30 min idle, 60 min streaming) when `pi_warm_pays` holds."""
    delay = pi_warm_delay_s(ttl_s)
    if delay is None or not pi_warm_pays(entry, prompt, write_lifetime_s, at, phase=phase):
        return []
    deadline = idle_from + (PI_WARM_MAX_IDLE_AGE_S if phase == "idle" else PI_WARM_MAX_AGE_S)
    out, last = [], idle_from
    while True:
        t = last + delay
        if t > deadline or t >= next_at:
            break
        out.append(t)
        last = t
    return out


def read_reference(run_dir):
    """A reference run as the replay reads it: its run.json (route, models, scenario, prices) and each arm's rows of
    requests.jsonl, in order of sending."""
    with open(os.path.join(run_dir, "run.json")) as f:
        run = json.load(f)
    arms = {}
    for a in run["arms"]:
        path = os.path.join(run_dir, a["id"], "requests.jsonl")
        if os.path.exists(path):
            with open(path) as f:
                rows = [json.loads(line) for line in f if line.strip()]
            arms[a["id"]] = sorted(rows, key=lambda r: _at(r["at"]))
    return {"run": run["id"], "scenario": run["scenario"], "models": run["models"], "prices": run["prices"],
            "arms": arms}


def retime(rows, steps, start_ts):
    """The reference's rows of another scenario of its major (a smoke day): the rows of each of `steps` (the scenario's
    steps, in order), moved to the step's own time from `start_ts`, or to when the session's previous step settled if
    that is later. The rows of the idle time (refreshes, a compaction before expiry) are left out: the replay makes
    its own. A step the reference lacks is one request of the session's last prompt written cold, marked `made`."""
    by_step = {}
    for r in rows:
        if r["step"] is not None:
            by_step.setdefault(r["step"], []).append(r)
    out, settled, last_prompt = [], {}, {}
    for st in steps:
        sess = st["session"]
        when = max(start_ts + st["at_min"] * 60, settled.get(sess, 0))
        mine = [r for r in by_step.get(st["id"], []) if r["session"] == sess]
        if not mine:
            t = {"uncached": 0, "cache_read": 0, "cache_write": last_prompt.get(sess, 0), "output": 1000}
            mine = [{"at": when, "done": when + 30, "session": sess, "step": st["id"], "kind": "work", "trigger": None,
                     "tokens": t, "outcome": "miss", "made": True}]
            shift = 0
        else:
            shift = when - _at(mine[0]["at"])
        for r in mine:
            r = dict(r)
            if not r.get("made"):
                r["at"], r["done"] = _at(r["at"]) + shift, _at(r["done"]) + shift
            if out and not [x for x in out if x["session"] == sess]:
                r["outcome"] = "first"
            out.append(r)
            settled[sess] = r["done"]
            last_prompt[sess] = prompt_of(r["tokens"])
    firsts = set()
    for r in out:      # each session's first row is its first, whatever the reference's was
        if r["session"] not in firsts:
            r["outcome"] = "first"
            firsts.add(r["session"])
    return out


def _ts_of(t):
    return t if isinstance(t, (int, float)) else _at(t)


def _session(rows, target, ref_lifetime_s, keep_warm_minutes, at, end_ts=None, pi_cache_warming="off",
             pi_warmer_ttl_s=None):
    """One session of one arm, replayed. `target` is {entry, write_lifetime_s, lifetime_s}: the target's entry for
    the session's model, the lifetime the arm's requests write there, and the lifetime in effect for it (None: not
    known). `ref_lifetime_s(row)` is the reference's lifetime in effect for a row; `end_ts` the end of the arm's day
    (its last request's answer), to which the session's last idle time runs. When `pi_warmer_ttl_s` is set (Pi
    1.11.0's catalog `promptCache` TTL — Claude models only), `expected` accounts for Pi's built-in `cacheWarming`
    ('idle' or 'streaming') while `ceiling` keeps the no-Pi-warmer worst-case bound."""
    e, W, L = target["entry"], target["write_lifetime_s"], target["lifetime_s"]

    def usd(tokens):
        return price_request(e, tokens, W, at)

    kw_by_rule = keep_warm_minutes > 0
    exp = ceil = 0.0
    counts = {"expected": {"refreshes": 0, "cold": 0}, "ceiling": {"refreshes": 0, "cold": 0}}
    prev, ref_kw = None, []
    for r in rows:
        if r["kind"] == "keep-warm":
            ref_kw.append(r)
            continue
        t, Lr = r["tokens"], ref_lifetime_s(r)
        if prev is None:
            cost = usd(t)
            exp, ceil = exp + cost, ceil + cost
            prev, ref_kw = r, []
            continue
        start, at_r = _ts_of(prev["done"]), _ts_of(r["at"])
        pi_idle = prev["step"] is None or r["step"] is None or prev["step"] != r["step"]
        by_rule = r["kind"] == "compaction" and r.get("trigger") == "expiry"
        judged = r.get("outcome") not in ("first", "not_reported") and not by_rule
        # the reference's own gap: its refreshes, and the idle time after the last of them
        ref_cost = sum(usd(k["tokens"]) for k in ref_kw)
        ref_idle = at_r - (_ts_of(ref_kw[-1]["done"]) if ref_kw else start)
        has_client_kw = any(k.get("by") == "client" for k in ref_kw)
        # the extension's rule on the target
        made, made_cost, made_idle = [], 0.0, at_r - start
        if kw_by_rule and pi_idle and prev["kind"] != "compaction":
            P = prompt_of(prev["tokens"])
            made = refresh_times(start, at_r, L, keep_warm_minutes, refresh_limit(e, P, W, at))
            made_cost = len(made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0,
                                         "output": REFRESH_OUTPUT_TOKENS})
            made_idle = at_r - (made[-1] if made else start)
        # Pi 1.11.0's built-in cache warmer (active on Claude models where Pi's catalog has a TTL):
        # idle gaps when pi-cache-keeper is not keeping the gap warm, and streaming gaps while a tool runs.
        pi_made, pi_cost, pi_made_idle = [], 0.0, at_r - start
        pi_active = bool(pi_warmer_ttl_s and prev["kind"] != "compaction" and (
            (pi_idle and not kw_by_rule and pi_cache_warming == "idle")
            or (not pi_idle and pi_cache_warming in ("idle", "streaming"))))
        if pi_active:
            P = prompt_of(prev["tokens"])
            phase = "idle" if pi_idle else "streaming"
            pi_made = pi_warm_times(start, at_r, pi_warmer_ttl_s, e, P, W, at, phase=phase)
            pi_cost = len(pi_made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0, "output": 1})
            pi_made_idle = at_r - (pi_made[-1] if pi_made else start)
        # expected
        if pi_active:
            as_ref = False
            kw_cost, idle, n_kw = pi_cost, pi_made_idle, len(pi_made)
        elif kw_by_rule:
            as_ref = L is not None and L == Lr and not has_client_kw
            kw_cost, idle, n_kw = (ref_cost, ref_idle, len(ref_kw)) if as_ref else (made_cost, made_idle, len(made))
        else:
            as_ref = not has_client_kw
            kw_cost, idle, n_kw = (0.0, at_r - start, 0) if has_client_kw else (ref_cost, ref_idle, len(ref_kw))
        goes_cold = judged and L is not None and idle > L and (
            (Lr is not None and L < Lr) or (bool(ref_kw) and not as_ref))
        e_gap = kw_cost + usd(cold(t) if goes_cold else t)
        # ceiling
        if kw_by_rule:
            c_kw, c_idle, c_n = made_cost, made_idle, len(made)
        else:
            c_kw, c_idle, c_n = (0.0, at_r - start, 0) if has_client_kw else (ref_cost, ref_idle, len(ref_kw))
        c_cold = judged and (L is None or c_idle > L)
        c_gap = c_kw + usd(cold(t) if c_cold else t)
        exp += e_gap
        ceil += max(e_gap, c_gap)
        counts["expected"]["refreshes"] += n_kw
        missed = r.get("outcome") == "miss"
        reads = t["cache_read"] > 0      # a request that read nothing (a rewrite) costs the same cold
        e_cold, c_cold = int(missed or (goes_cold and reads)), int(missed or (c_cold and reads))
        counts["expected"]["cold"] += e_cold
        counts["ceiling"]["refreshes"] += c_n if c_gap >= e_gap else n_kw
        counts["ceiling"]["cold"] += c_cold if c_gap >= e_gap else e_cold
        prev, ref_kw = r, []
    # the session's last idle time, to the end of the arm's day: its refreshes, and nothing after them
    if prev is not None and end_ts is not None:
        start = _ts_of(prev["done"])
        ref_cost = sum(usd(k["tokens"]) for k in ref_kw)
        has_client_kw = any(k.get("by") == "client" for k in ref_kw)
        made_cost, made = 0.0, []
        if kw_by_rule and prev["kind"] != "compaction":
            P = prompt_of(prev["tokens"])
            made = refresh_times(start, end_ts, L, keep_warm_minutes, refresh_limit(e, P, W, at))
            made_cost = len(made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0,
                                         "output": REFRESH_OUTPUT_TOKENS})
        pi_end_active = bool(pi_warmer_ttl_s and not kw_by_rule and pi_cache_warming == "idle"
                             and prev["kind"] != "compaction")
        pi_end_made, pi_end_cost = [], 0.0
        if pi_end_active:
            P = prompt_of(prev["tokens"])
            pi_end_made = pi_warm_times(start, end_ts, pi_warmer_ttl_s, e, P, W, at, phase="idle")
            pi_end_cost = len(pi_end_made) * usd({"uncached": 0, "cache_read": P, "cache_write": 0, "output": 1})
        if pi_end_active:
            e_gap, n_kw = pi_end_cost, len(pi_end_made)
        elif kw_by_rule:
            as_ref = L is not None and L == ref_lifetime_s(prev) and not has_client_kw
            e_gap, n_kw = (ref_cost, len(ref_kw)) if as_ref else (made_cost, len(made))
        else:
            e_gap, n_kw = (0.0, 0) if has_client_kw else (ref_cost, len(ref_kw))
        if kw_by_rule:
            c_gap, c_n = made_cost, len(made)
        else:
            c_gap, c_n = (0.0, 0) if has_client_kw else (ref_cost, len(ref_kw))
        exp += e_gap
        ceil += max(e_gap, c_gap)
        counts["expected"]["refreshes"] += n_kw
        counts["ceiling"]["refreshes"] += c_n if c_gap >= e_gap else n_kw
    return exp, ceil, counts


def replay(reference, arms, entries, at=None, rows_of=None, end_at=None):
    """The dry run's price (section 3.4): each arm's reference requests walked in order per session (`_session`) and
    priced from the snapshot by section 1.3's rules, each request at the rates of its own size. Enforces G0
    (`day_refusal`) across the full run window `[first_ts, last_ts]` before pricing any arm."""
    ref_entries = {x["ref"]: x for x in reference["prices"]["entries"]}
    role_of = {"main": "main", "side": "side"}

    def ref_lifetime_s(r):
        e = ref_entries.get(r.get("entry"))
        if e is None:
            return None
        return safe_lifetime(e, r.get("write_lifetime_s"))

    prepared = []
    span_s = 0.0
    for arm in arms:
        rows = reference["arms"].get(arm["as"])
        if rows is None:
            raise SystemExit(f"replay: the reference run {reference['run']} has no arm {arm['as']}")
        # retime (a smoke day) keeps the rows of its steps only, and a compaction is no step's
        unknown = 0 if rows_of else sum(1 for r in rows if not r.get("tokens"))
        rows = [r for r in rows if r.get("tokens")]
        if rows_of:
            rows = rows_of(rows)
        if rows:
            lo = min(_ts_of(r["at"]) for r in rows)
            hi = max(_ts_of(r["done"]) for r in rows)
            span_s = max(span_s, hi - lo)
        prepared.append((arm, rows, unknown))

    first_ts = time.time() if at is None else _ts(at)
    last_ts = _ts(end_at) if end_at is not None else first_ts + span_s
    seen_refs = set()
    for e in entries.values():
        if e["ref"] in seen_refs:
            continue
        seen_refs.add(e["ref"])
        why = day_refusal(e, first_ts, last_ts)
        if why:
            raise Refused(why)

    out = {}
    for arm, rows, unknown in prepared:
        res = {"expected": 0.0, "ceiling": 0.0, "as": arm["as"], "marked": arm.get("marked"), "lifetime_s": {},
               "write_lifetime_s": {}, "refreshes": {"expected": 0, "ceiling": 0}, "cold": {"expected": 0, "ceiling": 0},
               "unknown": unknown}
        end_ts = max(_ts_of(r["done"]) for r in rows)
        for sess in dict.fromkeys(r["session"] for r in rows):
            role = role_of.get(sess, "main")
            e = entries[role]
            W = arm["write_lifetime_s"][role]
            L = safe_lifetime(e, W)
            res["lifetime_s"][sess], res["write_lifetime_s"][sess] = L, W
            x, c, n = _session([r for r in rows if r["session"] == sess],
                               {"entry": e, "write_lifetime_s": W, "lifetime_s": L},
                               ref_lifetime_s, arm.get("keep_warm_minutes") or 0, first_ts, end_ts,
                               pi_cache_warming=arm.get("pi_cache_warming", "off"),
                               pi_warmer_ttl_s=(arm.get("pi_warmer_ttl_s") or {}).get(role))
            res["expected"] += x
            res["ceiling"] += c
            for k in ("expected", "ceiling"):
                res["refreshes"][k] += n[k]["refreshes"]
                res["cold"][k] += n[k]["cold"]
        out[arm["id"]] = res
    return out
