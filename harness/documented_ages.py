#!/usr/bin/env python3
"""The ages every cache run checks around a documented lifetime: one rule, used by every kind of run.

The owner, 2026-11-29: a run that reaches a documented lifetime checks that lifetime itself. A run warm at 55 minutes
and cold at 65 on a route with Anthropic's 1-hour cache says "55 minutes" only because 60 was never checked; a safe
value must never fall short of a documented lifetime for that reason.

The rule (`plan_ages`, from `documented_lifetimes` and `with_documented`):

1. The ages a run checks always include **each documented lifetime of its route and of the lifetime it asks**,
   exactly: from providers.dev's data (its documented value of the entry, passed as `site_documented_s`) and from
   DOCUMENTED below (groundtruth's own table, each row with its source). A lifetime the run asks for itself (an
   explicit `ttl`, `prompt_cache_retention`, `prompt_cache_options.ttl`, Claude Code's CLAUDE_CODE_PROMPT_CACHE_TTL)
   is documented by the request: it takes the place of the route's defaults.
2. And **the next age after it** (`next_age_s`): some age of the run in (L, next_age_s(L)]; when the run has none,
   next_age_s(L) is added. next_age_s(L) = L + max(2.5 min, L / 12, rounded up to 2.5 min): 5 min -> 7.5 min,
   30 min -> 32.5 min, 1 h -> 65 min, 12 h -> 13 h, 24 h -> 26 h.
3. A run warm through an age below a documented lifetime L, whose next age checked is above L, with L itself not
   checked, **is not finished** (`unchecked_documented_ages`): the schedule must check L. The runners refuse a plan
   without it (`require_documented`), and build_observed.py marks a published run that has the gap
   (`unchecked_documented_age_s` in observed.json) without changing its numbers.

Who uses it: src/schedule.ts (the TypeScript probe, `--documented`, the same rule, test/fixtures/documented-ages.json
holds the cases both test), harness/probe.py (own clients), harness/agent_gateway.py, harness/weekly.py (through
both), scripts/build_observed.py and scripts/documented_age_gaps.py, and the parity run (harness/parity.py):
`plan_ages(ages_s, route, model, ...)`. Nothing here sends anything.
"""
import fnmatch
import math
import re

STEP_S = 150  # 2.5 minutes: the ladder's step, the smallest gap the next age keeps

ANTHROPIC_DOC = "https://platform.claude.com/docs/en/build-with-claude/prompt-caching"
CLAUDE_CODE_DOC = "https://code.claude.com/docs/en/prompt-caching"
CLIPROXYAPI_SRC = "https://github.com/router-for-me/CLIProxyAPI/blob/dev/internal/runtime/executor/claude_executor_execute.go"
OPENAI_DOC = "https://platform.openai.com/docs/guides/prompt-caching"
OPENROUTER_DOC = "https://openrouter.ai/docs/features/prompt-caching"

# groundtruth's own table of documented lifetimes, for a request that asks no lifetime: route (or "*"), a model
# pattern (fnmatch, lower case), the lifetimes in seconds, why, and the source. Every row that matches counts.
# A lifetime is documented for a route only where the route documents it, or passes on the cache of a lab that does:
# Anthropic's lifetimes reach a Claude login and an Anthropic model served by Devin or OpenRouter (the request's
# cache_control asks them); OpenAI's 30 minutes is the OpenAI API's, and OpenRouter's `openai/*` passes OpenAI's
# cache. The ChatGPT plan (Codex) and Devin's GPT models document no lifetime of their own and pass nothing that asks
# for one: they have no row (the chief, 2026-11-29). Their runs still check 30 minutes where they choose to, as a
# plain age.
DOCUMENTED = (
    {"route": "anthropic-api", "model": "claude-*", "lifetimes_s": (300,),
     "basis": "Anthropic's default cache lifetime, 5 minutes; 1 hour only when the request asks for it (ttl).",
     "source": ANTHROPIC_DOC},
    {"route": "claude-subscription", "model": "*", "lifetimes_s": (300, 3600),
     "basis": "Anthropic's two lifetimes; the client chooses: Claude Code asks for 1 hour inside the plan's included "
              "usage and 5 minutes in overage; Provimux (CLIProxyAPI) asks for 1 hour on Claude logins.",
     "source": (ANTHROPIC_DOC, CLAUDE_CODE_DOC, CLIPROXYAPI_SRC)},
    {"route": "devin", "model": "claude-*", "lifetimes_s": (300,),
     "basis": "Devin documents no lifetime and its requests ask for none: Anthropic's default 5 minutes of the model it "
              "serves (1 hour only when a request asks, as on Anthropic's API). Measured: Devin serves the 5-minute "
              "cache (observed.json `served`: Opus, Sonnet and Haiku 5.5). From 2026-12-01 (the plan's Devin ages "
              "240, 300 and 390 s); 1 hour before.",
     "source": ANTHROPIC_DOC},
    {"route": "openrouter", "model": "anthropic/claude-*", "lifetimes_s": (300,),
     "basis": "Anthropic's default 5 minutes through OpenRouter's cache_control; 1 hour only when the request asks.",
     "source": (OPENROUTER_DOC, ANTHROPIC_DOC)},
    {"route": "openai-api", "model": "gpt-*", "lifetimes_s": (1800,),
     "basis": "OpenAI's documented 30 minutes for a request that asks no retention (results/direct-2026-11-17).",
     "source": OPENAI_DOC},
    {"route": "openrouter", "model": "openai/gpt-*", "lifetimes_s": (1800,),
     "basis": "OpenAI's documented 30 minutes of the model, through OpenRouter.",
     "source": (OPENROUTER_DOC, OPENAI_DOC)},
)
# No row for google-api or google-ai-ultra: Gemini 4 caches implicitly only (no explicit cache, no cache.retention in
# the published data), so neither route documents a lifetime, and no request of theirs asks for one.

# The request settings that ask for a lifetime (as observed.json's options, and providers.dev's lifetimeAsked).
LIFETIME_SETTINGS = (("ttl",), ("prompt_cache_retention",), ("prompt_cache_options", "ttl"))
UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}
# The route each own client of harness/probe.py measures, and each login of harness/agent_gateway.py.
HARNESS_ROUTE = {"claude": "claude-subscription", "codex": "codex-subscription", "devin": "devin",
                 "muse": "meta-subscription", "antigravity": "antigravity"}
# google-ultra: Provimux's provider id of the Google AI Ultra login (internal/constant/constant.go), whose route is
# Pi's provider id, google-ai-ultra.
LOGIN_ROUTE = {"claude": "claude-subscription", "codex": "codex-subscription", "devin": "devin",
               "antigravity": "antigravity", "meta": "meta-subscription", "google-ultra": "google-ai-ultra"}


def seconds(text):
    """'90s', '2.5m', '1h', '24h', '1d' -> seconds (a whole number when it is one); None for anything else
    ('in_memory', '', a number without a unit)."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd])\s*", text) if isinstance(text, str) else None
    if not m:
        return None
    s = float(m.group(1)) * UNIT_S[m.group(2)]
    return int(s) if s == int(s) else s


def asked_lifetime_s(options=None, client_env=None, written_ttl=None):
    """The lifetime a run asked for, in seconds, or None: a request setting (options), Claude Code's
    CLAUDE_CODE_PROMPT_CACHE_TTL, else the lifetime the provider reports it wrote (written_ttl: Claude Code's and
    Provimux's 1-hour writes on a Claude login)."""
    for path in LIFETIME_SETTINGS:
        v = options or {}
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
        if isinstance(v, str) and v:
            return seconds(v)
    env = (client_env or {}).get("CLAUDE_CODE_PROMPT_CACHE_TTL")
    if env:
        return seconds(env)
    return seconds(written_ttl) if written_ttl else None


def table_rows(route, model):
    """The rows of DOCUMENTED for a route and a model (a request that asks no lifetime)."""
    m = (model or "").lower()
    return [r for r in DOCUMENTED if r["route"] in (route, "*") and fnmatch.fnmatchcase(m, r["model"])]


def documented_lifetimes(route, model, options=None, client_env=None, written_ttl=None, site_documented_s=()):
    """The documented lifetimes a run of `model` on `route` checks, in seconds, shortest first: the one it asks for
    (asked_lifetime_s), else the route's (DOCUMENTED) and providers.dev's documented values (site_documented_s:
    its documented value of the entry, models.dev's or the provider's documentation as providers.dev records it)."""
    asked = asked_lifetime_s(options, client_env, written_ttl)
    if asked:
        return [asked]
    found = {s for r in table_rows(route, model) for s in r["lifetimes_s"]}
    found |= {s for s in site_documented_s or () if isinstance(s, (int, float)) and not isinstance(s, bool) and s > 0}
    return sorted(found)


def next_age_s(lifetime_s):
    """The age a run checks after a documented lifetime: L + max(2.5 min, L / 12), rounded up to 2.5 minutes."""
    return lifetime_s + max(STEP_S, math.ceil(lifetime_s / 12 / STEP_S) * STEP_S)


def with_documented(ages_s, lifetimes_s):
    """The rule: the run's ages, each documented lifetime exactly, and an age after each within next_age_s (added
    when the run has none there). Sorted, each age once; nothing of the run's own ages is taken away."""
    out = set(ages_s)
    for L in lifetimes_s:
        out.add(L)
        if not any(L < a <= next_age_s(L) for a in out):
            out.add(next_age_s(L))
    return sorted(out)


def plan_ages(ages_s, route, model, options=None, client_env=None, written_ttl=None, site_documented_s=()):
    """(ages in seconds, the documented lifetimes they were planned around): the one call a runner makes."""
    lifetimes = documented_lifetimes(route, model, options, client_env, written_ttl, site_documented_s)
    return with_documented(ages_s, lifetimes), lifetimes


def missing_from_plan(ages_s, lifetimes_s):
    """What a plan lacks by the rule: each documented lifetime not in it, and each without an age after it in
    (L, next_age_s(L)]. [] for a plan that keeps the rule."""
    ages = set(ages_s)
    missing = []
    for L in lifetimes_s:
        if L not in ages:
            missing.append(L)
        if not any(L < a <= next_age_s(L) for a in ages):
            missing.append(next_age_s(L))
    return sorted(set(missing))


def require_documented(ages_s, lifetimes_s, who="the run"):
    """Refuse a plan that does not keep the rule (SystemExit, naming the ages it lacks)."""
    missing = missing_from_plan(ages_s, lifetimes_s)
    if missing:
        raise SystemExit(f"{who}: its ages miss {', '.join(label(a) for a in missing)}, around the documented "
                         f"lifetimes {', '.join(label(L) for L in lifetimes_s)} (harness/documented_ages.py)")


def unchecked_documented_ages(checks, lifetimes_s):
    """The documented lifetimes a run has not finished with: L not checked, every age checked below L fully warm
    (at least one), and the first age checked above L not fully warm. `checks`: {age_s: (warm, total)} or a list of
    observed.json's checks ({age_s, warm, total}). Such a run's safe value falls short of L only because L was not
    checked."""
    if isinstance(checks, list):
        checks = {c["age_s"]: (c["warm"], c["total"]) for c in checks}
    ages = sorted(a for a, (w, t) in checks.items() if t)
    out = []
    for L in lifetimes_s:
        if L in ages:
            continue
        below = [a for a in ages if a < L]
        above = [a for a in ages if a > L]
        if not below or not above:
            continue
        if all(checks[a][0] == checks[a][1] for a in below) and checks[above[0]][0] < checks[above[0]][1]:
            out.append(L)
    return out


def label(age_s):
    """A number of seconds as the ladders write it: 3600 -> '1h', 3900 -> '65m', 450 -> '7.5m', 45 -> '45s'."""
    if age_s % 3600 == 0:
        return f"{int(age_s // 3600)}h"
    if age_s % 30 == 0 and age_s >= 60:
        return f"{age_s / 60:g}m"
    return f"{age_s:g}s"
