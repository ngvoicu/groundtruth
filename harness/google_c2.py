"""What a generate-content ladder of the TypeScript probe measured on the Gemini API, when its file is valid evidence.

One boundary for every reader of such a file: harness/parity_c3.py takes the C3 ages from it, and a builder can read
a run the same way. A parsed result of src/run.ts runProbe in (from the probe whose generate-content checks carry
`modelVersion` and their priming's counts), a `Reading` or `Invalid` out. Nothing here opens a file, reads a clock or
sends anything, and it imports only counting_rules, so it runs on the system Python 3.9 too.

`read` takes a file as evidence or refuses it as a whole. A row is never dropped to rescue a file: a cold check left
out turns 2 of 3 into 2 of 2. Failed (`error`) and late rows are the probe's own exclusions and stay excluded. Then:

- the source: format, the official Gemini URL, the model (recorded as asked, in either spelling src/run.ts accepts:
  the ID alone or with one `models/` in front; the ladder is the bare ID's, and only that ID is expected), the
  recorded path, method, headers and body, the thinking level asked and sent, no extra body field, cache key or
  session;
- the result: finished (`completed` or `stopped-early`), with no error, not the control alone, a warm control;
- every measured answer (the control's priming and re-send, each check and its sample's priming): Google's own
  modelVersion naming the model asked (src/run.ts: one optional `models/` prefix, one optional eight-digit snapshot
  suffix on the answer, nothing else), a prompt of 1 to 1,048,576 tokens and 0 to that many cached (an absent cached
  count is no cache read: Google omits it on a cold answer), and the warm flag that those counts give;
- the ages: planned, a replica of the plan at most once (a re-primed sample keeps its slot), sent at or after its age
  (a second's timer granularity allowed) and within the run, the late flag where the probe's rule puts it, and an
  early stop only where the probe's stop rule (two consecutive fully cold ages) holds on the rows.

`campaign_ages` adds the campaign's setting and the counting rules (docs/counting-rules.md): the standard ladder,
three replicas, low thinking, the 24k prompt and its size band on every measured answer above (the size published
stays the primings' median), a first valid on-time check at 2.5 minutes (the start scripts/build_observed.py
publishes), nothing unfinished (no thin age before the first miss, no jump), and a positive lifetime. The two ages
are the last safe age and the first miss, or, warm through the whole ladder, its two longest ages with at least two
on-time checks.
"""
from dataclasses import dataclass
from datetime import datetime
import re

import counting_rules as CR

API = "https://generativelanguage.googleapis.com"
BASE_URLS = (API + "/v1beta", API + "/v1")
MAX_PROMPT_TOKENS = 1_048_576   # src/spendcap.ts GOOGLE_LIMITS
MAX_OUTPUT_TOKENS = 65_536
WARM_FRACTION = 0.5             # the probe's default share of the prompt a warm check reads from cache
MIN_WARM_TOKENS = 500           # src/formats.ts isWarm
EARLY_MS = 1_000                # a check is sent when its age is reached; allow the timers' granularity
REPRIMES = 2                    # src/run.ts MAX_REPRIMES: a sample primed again is `<id>~2` or `<id>~3`
HEADERS = ("content-type", "x-goog-api-key")
STANDARD_MS = tuple(s * 1000 for s in CR.LADDER_S if s <= 7200)  # harness/probe.py and src/schedule.ts "std"
SAMPLE = re.compile(r"(?P<age>[0-9]+(?:\.[0-9])?[smh])-r(?P<replica>[1-9][0-9]*)(?:~(?P<again>[0-9]+))?")
MODEL = re.compile(r"(?:models/)?[a-z0-9-]+")  # src/run.ts requestProblems: a model the probe sends to Google
BARE = re.compile(r"[a-z0-9-]+")
SNAPSHOT = re.compile(r"-[0-9]{8}\Z")


class Invalid(ValueError):
    """The file is not valid C2 evidence, or not the ladder asked for. The message says why."""


@dataclass(frozen=True)
class Reading:
    control: tuple       # (warm, total) of the run's one control: (1, 1)
    checks: dict         # {age_s: [warm, ...]} of the valid on-time checks (scripts/build_observed.py read_plain's form)
    late: int            # valid checks sent late, left out
    errors: int          # failed checks, neither warm nor cold
    prompt_tokens: tuple  # the prompt Google counted at each priming: the control's, then each checked sample's
    walk: dict           # counting_rules.read_run over control and checks
    unfinished: dict     # counting_rules.unfinished: {age_s: samples still needed}


def duration(ms):
    """src/schedule.ts formatDuration: the age in a sample id ("2.5m", "15m", "2h")."""
    if ms % 3_600_000 == 0:
        return f"{ms // 3_600_000}h"
    if ms % 60_000 == 0:
        return f"{ms // 60_000}m"
    return f"{ms / 60_000:.1f}m" if ms >= 60_000 else f"{round(ms / 1000)}s"


def canonical(model):
    """The ID a model the probe sends names (src/formats.ts: the path and body carry it without `models/`), or None
    when the whole spelling is not one src/run.ts accepts: no second prefix, alias, case, suffix or whitespace."""
    if type(model) is not str or not MODEL.fullmatch(model):
        return None
    return model[len("models/"):] if model.startswith("models/") else model


def claims(run, models):
    """Which of `models` a probe result names by itself, from its recorded model or its recorded `/models/<id>:`
    path, before any manifest label is read; None when it names none. A file that names one is that model's ladder:
    valid C2 evidence of it or refused, never read another way. Invalid when it names two."""
    if not isinstance(run, dict):
        return None
    req = run.get("request")
    path = req.get("path") if isinstance(req, dict) else None
    named = {canonical(run.get("model"))}
    if type(path) is str and path.startswith("/models/"):
        named.add(canonical(path[len("/models/"):].partition(":")[0]))
    named &= set(models)
    if len(named) > 1:
        raise Invalid(f"recorded model {run.get('model')!r} and path {path!r} name {' and '.join(sorted(named))}")
    return named.pop() if named else None


def confirms(version, model):
    """src/run.ts: Google's modelVersion names the model asked. One `models/` prefix on either side and one terminal
    `-YYYYMMDD` snapshot on the answer are allowed; no numbered revision, provider prefix or other suffix."""
    if type(version) is not str or not version or type(model) is not str:
        return False
    answered = SNAPSHOT.sub("", version[len("models/"):] if version.startswith("models/") else version, count=1)
    return answered == (model[len("models/"):] if model.startswith("models/") else model)


def warm(prompt, cached, fraction):
    """src/formats.ts isWarm."""
    return prompt > 0 and cached >= fraction * prompt and cached >= MIN_WARM_TOKENS


def stops(planned, done, replicas):
    """src/schedule.ts shouldStop: every age up to two consecutive fully cold ones has all its replicas done (a failed
    or late check counts as done and never as cold). `done`: {age_ms: [warm, ...]}."""
    cold = 0
    for age in planned:
        flags = done.get(age) or []
        if len(flags) < replicas:
            return False
        cold = cold + 1 if not any(flags) else 0
        if cold >= 2:
            return True
    return False


def _int(value, low, high):
    return type(value) is int and low <= value <= high


def _ms(stamp):
    """Milliseconds of the probe's ISO time (`Date.toISOString`), None when it is not one."""
    if type(stamp) is not str or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", stamp):
        return None
    try:
        return round(datetime.fromisoformat(stamp[:-1] + "+00:00").timestamp() * 1000)
    except ValueError:
        return None


def measured(m, model, fraction, what):
    """(prompt, cached, warm) of one answer the probe measured, or Invalid."""
    if not isinstance(m, dict):
        raise Invalid(f"{what}: no measured answer")
    if not confirms(m.get("modelVersion"), model):
        raise Invalid(f"{what}: modelVersion {m.get('modelVersion')!r} does not confirm {model}")
    prompt, cached = m.get("promptTokens"), m.get("cachedTokens", 0)
    if not _int(prompt, 1, MAX_PROMPT_TOKENS) or not _int(cached, 0, prompt):
        raise Invalid(f"{what}: no usable prompt and cached counts ({prompt!r}, {m.get('cachedTokens')!r})")
    return prompt, cached, warm(prompt, cached, fraction)


def source(run, model):
    """The recorded request is the generate-content request for `model` (its bare ID) on the official Gemini API, as
    the probe sends it (src/formats.ts buildRequest); returns the warm fraction. Invalid otherwise."""
    req = run.get("request")
    if run.get("format") != "generate-content" or type(model) is not str or not BARE.fullmatch(model) \
            or canonical(run.get("model")) != model:
        raise Invalid(f"not a generate-content ladder of {model}: {run.get('format')!r}, {run.get('model')!r}")
    if type(run.get("baseUrl")) is not str or run["baseUrl"].rstrip("/") not in BASE_URLS:
        raise Invalid(f"not the official Gemini API: {run.get('baseUrl')!r}")
    if not isinstance(req, dict):
        raise Invalid("no recorded request")
    stream = req.get("stream")
    path = f"/models/{model}:" + ("streamGenerateContent?alt=sse" if stream else "generateContent")
    if type(stream) is not bool or req.get("method") != "POST" or req.get("path") != path:
        raise Invalid(f"recorded request path {req.get('path')!r} ({req.get('method')!r}, stream {stream!r}) is not "
                      f"POST {path}")
    headers = req.get("headers")
    if (not isinstance(headers, dict) or any(str(h).lower() not in HEADERS for h in headers)
            or headers.get("content-type") != "application/json"):
        raise Invalid(f"recorded headers {sorted(headers) if isinstance(headers, dict) else headers!r}")
    if req.get("bodyExtra") is not None or run.get("cacheKey") is not False or req.get("cacheKey") != "none" \
            or req.get("sessionId") != "none":
        raise Invalid("an extra body field, cache key or session id was sent")
    body, effort = req.get("body"), run.get("reasoning")
    config = body.get("generationConfig") if isinstance(body, dict) else None
    thinking = {"thinkingLevel": effort.upper()} if type(effort) is str else None  # none asked: none sent
    if (not isinstance(config, dict) or set(body) != {"contents", "systemInstruction", "generationConfig"}
            or set(config) - {"maxOutputTokens", "thinkingConfig"} or (effort is not None and thinking is None)
            or config.get("thinkingConfig") != thinking):
        raise Invalid(f"recorded body does not send thinking level {effort!r} alone: "
                      f"{config.get('thinkingConfig') if isinstance(config, dict) else config!r}")
    if not _int(req.get("maxOutput"), 1, MAX_OUTPUT_TOKENS) or config.get("maxOutputTokens") != req["maxOutput"]:
        raise Invalid(f"recorded max output {req.get('maxOutput')!r} is not the body's")
    try:
        prefix = body["systemInstruction"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        prefix = None
    if (not _int(req.get("prefixTokens"), 1, MAX_PROMPT_TOKENS) or type(prefix) is not str
            or not prefix.startswith(f"<prefix: about {req['prefixTokens']} tokens of ")):
        raise Invalid(f"recorded prefix {req.get('prefixTokens')!r} is not the body's")
    fraction = req.get("warmFraction")
    if type(fraction) not in (int, float) or not 0 < fraction <= 1:
        raise Invalid(f"warm fraction {fraction!r}")
    return fraction


def read(run, model, documented_s=()):
    """The valid on-time checks of a finished generate-content ladder of `model` and what the counting rules give,
    or Invalid (module docstring). `documented_s`: the route's documented lifetimes (none on google-api)."""
    if not isinstance(run, dict):
        raise Invalid("not a probe result")
    fraction = source(run, model)
    if run.get("status") not in ("completed", "stopped-early") or run.get("error") or run.get("controlOnly"):
        raise Invalid(f"not a finished ladder: {run.get('status')!r}")
    started, finished = _ms(run.get("startedAt")), _ms(run.get("finishedAt"))
    if started is None or finished is None or finished < started:
        raise Invalid(f"no run time: {run.get('startedAt')!r} to {run.get('finishedAt')!r}")
    planned, replicas = run.get("plannedAges"), run.get("replicas")
    if (not isinstance(planned, list) or not planned or not all(_int(a, 1000, 10 ** 9) and a % 1000 == 0
                                                                for a in planned)
            or planned != sorted(set(planned)) or not _int(replicas, 1, 100)):
        raise Invalid(f"no plan: ages {planned!r}, replicas {replicas!r}")
    control = run.get("control")
    if not isinstance(control, dict) or control.get("warm") is not True:
        raise Invalid("no warm control")
    primings = [measured(control.get("prime"), model, fraction, "control priming")[0]]
    if not measured(control.get("check"), model, fraction, "control re-send")[2]:
        raise Invalid("control marked warm, but its re-send's counts are cold")
    if not isinstance(run.get("checks"), list):
        raise Invalid("no checks")
    checks, done, slots, late, errors = {}, {}, set(), 0, 0
    for i, c in enumerate(run["checks"]):
        where = f"check {i}"
        if not isinstance(c, dict):
            raise Invalid(f"{where}: not a check")
        target, age, sample = c.get("targetAgeMs"), c.get("actualAgeMs"), c.get("sampleId")
        where = f"check {i} ({sample!r})"
        if not _int(target, 1000, 10 ** 9) or target not in planned or not _int(age, target - EARLY_MS,
                                                                                finished - started):
            raise Invalid(f"{where}: actual age {age!r} is impossible for planned age {target!r}")
        got = SAMPLE.fullmatch(sample) if type(sample) is str else None
        again = got and got["again"]
        if (not got or got["age"] != duration(target) or int(got["replica"]) > replicas
                or (again and not 2 <= int(again) <= REPRIMES + 1) or (target, got["replica"]) in slots):
            raise Invalid(f"{where}: not a replica of {duration(target)} checked once")
        slots.add((target, got["replica"]))
        flags = done.setdefault(target, [])
        if c.get("error"):
            # src/run.ts: a failed check keeps its sample's id and placeholders, and is never late or measured
            if (type(c["error"]) is not str or again or c.get("warm") is not False
                    or any(k in c for k in ("late", "modelVersion", "prime"))):
                raise Invalid(f"{where}: a failed check with a result")
            errors += 1
            flags.append(True)
            continue
        prompt, cached, hit = measured(c, model, fraction, where)
        primings.append(measured(c.get("prime"), model, fraction, where + " priming")[0])
        if c.get("warm") is not hit:
            raise Invalid(f"{where}: marked {c.get('warm')!r}, but {cached} of {prompt} cached is "
                          f"{'warm' if hit else 'cold'}")
        is_late = age - target > max(30_000, round(target * 0.1))
        if c.get("late", False) is not is_late:
            raise Invalid(f"{where}: late flag {c.get('late')!r} at {age} ms for {target} ms")
        flags.append(is_late or hit)
        if is_late:
            late += 1
        else:
            checks.setdefault(target // 1000, []).append(hit)
    if run["status"] == "stopped-early" and not stops(planned, done, replicas):
        raise Invalid("stopped early, but its rows do not end on two consecutive fully cold ages")
    counts = {a: (sum(v), len(v)) for a, v in checks.items()}
    return Reading(control=(1, 1), checks=dict(sorted(checks.items())), late=late, errors=errors,
                   prompt_tokens=tuple(primings), walk=CR.read_run((1, 1), counts),
                   unfinished=CR.unfinished((1, 1), counts, documented_s))


def campaign_reading(run, model, *, prefix_tokens, effort="low", replicas=3, standard_ms=STANDARD_MS):
    """The publishable C2 evidence, including a real first age. A measured zero can stand without qualifying for C3."""
    reading = read(run, model)
    req = run["request"]
    if (run.get("reasoning") != effort or req["prefixTokens"] != prefix_tokens or run["replicas"] != replicas
            or run["plannedAges"] != list(standard_ms) or req["warmFraction"] != WARM_FRACTION):
        raise Invalid(f"not the campaign's standard ladder: {run.get('reasoning')!r}, {req['prefixTokens']!r} tokens, "
                      f"{run['replicas']!r} replicas, warm fraction {req['warmFraction']!r}, "
                      f"{len(run['plannedAges'])} ages")
    band = CR.size_band(prefix_tokens)
    # Every measured prompt: the primings (prompt_tokens), the control's re-send and each check, late ones too.
    prompts = set(reading.prompt_tokens) | {run["control"]["check"]["promptTokens"]} \
        | {c["promptTokens"] for c in run["checks"] if not c.get("error")}
    if any(CR.size_band(p) != band for p in prompts):
        raise Invalid(f"a prompt outside the {band} band of {prefix_tokens} tokens: {sorted(prompts)}")
    walk, first = reading.walk, standard_ms[0] // 1000
    if walk["tested_from_s"] != first:
        raise Invalid(f"no valid on-time check at {first} s, the first age a ladder is published from "
                      f"(tested from {walk['tested_from_s']!r} s)")
    return reading


def campaign_ages(run, model, *, prefix_tokens, effort="low", replicas=3, standard_ms=STANDARD_MS):
    """The two ages a C3 window measures, from a valid C2 ladder of the campaign's setting (module docstring)."""
    reading = campaign_reading(run, model, prefix_tokens=prefix_tokens, effort=effort, replicas=replicas,
                               standard_ms=standard_ms)
    walk = reading.walk
    if reading.unfinished:
        raise Invalid(f"unfinished under the counting rules, still needs {reading.unfinished} "
                      f"(thin {walk['thin_ages_s']}, unchecked {walk['unchecked_between_s']})")
    safe, miss = walk["all_warm_through_s"], walk["first_miss_s"]
    if not walk["counts"] or not safe:
        raise Invalid(f"no positive lifetime: {safe!r} s, first miss {miss!r} s ({walk['why_not']})")
    if miss:
        return safe, miss
    last = standard_ms[-1] // 1000
    ages = tuple(sorted(a for a, v in reading.checks.items() if len(v) >= CR.MIN_SAMPLES)[-2:])
    if safe != last or len(ages) != 2:
        raise Invalid(f"no miss, but warm only through {safe} s of {last} s")
    return ages
