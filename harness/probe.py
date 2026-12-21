#!/usr/bin/env python3
"""Cache-lifetime probe through real coding harnesses (Claude Code, Codex CLI, Devin CLI, Muse Code).

The clients themselves (how each is driven and how its output is read) are in harness/clients.py.

Each sample starts a new harness session whose first message carries a unique block of ~N tokens, then, after a fixed
age, resumes that session with a short message and reads the cached-token count the harness reports. Harnesses share a
large system prompt between sessions, so a check is warm only when the cache covers the shared part *and* at least half
of the sample's unique block: cached >= baseline + unique / 2, where baseline is the prompt size of a session without
the block (measured once at start). One check per sample, like the TypeScript probe in src/.

With --stop-on-first-refusal the first failed request ends the run, including an unrecognized client error.
The probe never retries in this mode. The rules below describe the default.

Six rules for every client (docs/own-clients.md, section 1):
1. One model request per check. A check whose turn was not one model request (a tool call, then the answer) is
   logged as `check-invalid` and left out: the second request would read what the first one wrote.
2. A check is never sent twice, and its session is never resumed again: a check that fails after it was sent, for any
   reason (a refusal, a rate limit, an error, a turn without an answer), is logged as `check-failed` with its kind
   and its sample is lost; a call that failed may have written cache already. A priming may be tried again, only in a
   new session with a new block: 3 tries, 30 seconds apart after an error, after the named reset on a rate limit.
3. The control comes first: it is primed, checked at 30 seconds, and only then are the others primed. A control that
   misses gets one more control, in a fresh session (another unique block); the run ends (`stop`,
   `no-observable-cache`) only when both miss, after five requests, and both are recorded. A control that would be
   late (more than 30 x 1.1 + 90 s after its priming, or its two clocks apart: rule 6) is not sent and ends the run
   (`stop`, `control-late`): the gate and the check's recorded ages are one pair of clock readings, so a control row
   is never late.
4. A quota refusal ends the run (`stop`, `quota`), never retried; the samples already primed are not checked. Only
   Devin's own rate-limit text ("Reached request rate limit ... reset in N seconds (at HH:MM UTC)") is
   `rate-limited` (clients.classify): a priming waits for its reset and is tried again (rule 2), a check is lost
   (rule 2). Three rate-limited refusals in a row end the run as `quota`, and five failed requests in a row of any
   kind (an error, a refusal, a text no rule knows) end it as `failing`: it never loops.
5. The night spaces a client's runs ahead of time (harness/night.py: each run's start, planned so that the client's
   requests stay under a limit per 60 s and per 15 minutes); nothing paces a run while it runs.
6. Every check's age is measured by the wall clock and by the monotonic clock (`realAgeSec`, `monoAgeSec`); apart by
   more than 5 s (a clock step, a sleep macOS's monotonic clock does not count), the check is `late` and left out.
Also: ages count from the start of the priming request; a check more than age x 1.1 + 90 s after it is `late`; a run
whose replies change the lifetime they write (Claude Code in overage) ends (`stop`, `tier-changed`).

The day rule (harness/day.py, the chief's decision of 2026-12-01): a run starts from 08:00 to 20:00 Bucharest time and
is planned to end by 20:30 (`planned_end`, refused before anything is sent); no request is sent with less than 5 s
left before 20:30 (the run ends, `stop`, `day-end`), and each client invocation's timeout is capped at the time left.

Samples (the chief's decision of 2026-12-01, the plan's G1): 4 checks per age (--replicas), 6 at the expected edge
(--edge-replicas at the ages of --edge; by default each documented lifetime of the run and the age after it).

Usage:
  harness/probe.py --harness claude|codex|devin|muse --model ID [--schedule std|long | --ages 30m,1h] [--replicas 4] \
      [--edge 2.5m,5m,7.5m --edge-replicas 6] --label H1 --out DIR [--filler random|list] [--stop-on-first-refusal] [--dry-run [--at HH:MM]]
"""
import argparse, heapq, json, os, random, re, shutil, sys, tempfile, time
sys.dont_write_bytecode = True  # a dry run writes nothing, not even the interpreter's cache
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clients as C  # noqa: E402
import counting_rules as CR  # noqa: E402
import day as DAY  # noqa: E402
import documented_ages as DA  # noqa: E402

OK_PROMPT = C.OK_PROMPT


# Where every evaluation starts: the control (sent again at once) is always made, then these ages, whatever else
# is asked for. The same lists as src/schedule.ts (test/schedule.test.ts checks it).
LADDER_START = ["2.5m", "5m", "7.5m"]
STD_REST = ["10m", "15m", "20m", "25m", "30m", "40m", "50m", "60m", "75m", "90m", "120m"]
LONG_REST = ["4h", "8h", "12h"]
SCHEDULES = {"std": LADDER_START + STD_REST, "long": LADDER_START + STD_REST + LONG_REST}
CONTROL_AGE = 30.0
PRIME_TRIES, RETRY_WAIT = 3, 30
# Devin's rate limit (rule 4): its rate-limited refusals in a row that end the run as quota, the longest wait for a
# reset before a priming is tried again, and the random seconds added to it (the runs do not all come back at once).
RATE_LIMITED_STOP, RATE_WAIT_CAP, RATE_JITTER = 3, 300.0, (1.0, 5.0)
FAILING_STOP = 5  # rule 4: failed requests in a row, of any kind, that end the run (`stop`, `failing`)
CLOCK_SKEW = 5.0  # rule 6: seconds the wall and the monotonic clock may disagree on a check's age
CONTROLS = 2  # rule 3: a cold control gets one more, in a fresh session
REPLICAS, EDGE_REPLICAS = 4, 6  # checks per age, and at the expected edge (G1 of the plan of 2026-12-01)
# The planned end (planned_end): the baseline and the controls, then every priming one after the other, then the
# oldest age and its answer. An upper bound: the oldest ages are primed first in each wave.
SETUP_S, PRIME_EST_S, END_SLACK_S = 180, 30, 60


def parse_age(s):
    s = s.strip()
    if s.endswith("h"): return float(s[:-1]) * 3600
    if s.endswith("m"): return float(s[:-1]) * 60
    if s.endswith("s"): return float(s[:-1])
    return float(s)


def ages_of(schedule, extra):
    """Custom ages are added to the start of the ladder, never put in its place; each age once, shortest first."""
    wanted = LADDER_START + [x.strip() for x in extra.split(",")] if extra else SCHEDULES[schedule]
    by_age = {}
    for x in wanted:
        by_age.setdefault(parse_age(x), x)
    ages = sorted(by_age)
    return ages, [by_age[x] for x in ages]


def planned_ages(a):
    """(ages, labels, documented lifetimes) of a run: its schedule (ages_of), with each documented lifetime of its
    route, or of the lifetime it asks (CLAUDE_CODE_PROMPT_CACHE_TTL), and the age after it (harness/documented_ages.py,
    the rule every kind of run keeps). --documented adds lifetimes (providers.dev's, from harness/weekly.py). A plan with
a jump (an age more than three times the one before it) is refused (harness/counting_rules.py, require_dense)."""
    ages, labels = ages_of(a.schedule, a.ages)
    lifetimes = DA.documented_lifetimes(DA.HARNESS_ROUTE.get(a.harness), a.model, client_env=settings_of(a.client_env),
                                        site_documented_s=[parse_age(x) for x in (a.documented or "").split(",") if x.strip()])
    by_age = dict(zip(ages, labels))
    full = [float(x) for x in DA.with_documented(ages, lifetimes)]
    DA.require_documented(full, lifetimes, a.label)
    CR.require_dense(full, a.label)
    return full, [by_age.get(x) or DA.label(x) for x in full], lifetimes


def edge_ages(a, ages, labels, lifetimes):
    """The ages of the expected edge, as labels: --edge's (each must be one of the run's ages), or by default each
    documented lifetime of the run and its next age (harness/documented_ages.py)."""
    if a.edge:
        wanted = {parse_age(x) for x in a.edge.split(",") if x.strip()}
        unknown = sorted(wanted - set(ages))
        if unknown:
            raise SystemExit(f"--edge: {', '.join(DA.label(x) for x in unknown)} is not an age of the run")
        return [l for x, l in zip(ages, labels) if x in wanted]
    edge = set()
    for L in lifetimes:
        edge.add(float(L))
        after = [x for x in ages if L < x <= DA.next_age_s(L)]
        edge.update(after[:1])
    return [l for x, l in zip(ages, labels) if x in edge]


def replicas_of(a, labels, edge):
    """{label: samples}: --replicas at every age, --edge-replicas at the edge's."""
    return {l: (a.edge_replicas if l in edge else a.replicas) for l in labels}


def planned_end(t0, ages, reps, delay=0.0):
    """When a run started at t0 is planned to end (an upper bound): SETUP_S, every priming one after the other
    (PRIME_EST_S each), then the oldest age and END_SLACK_S."""
    n = sum(reps.values()) if isinstance(reps, dict) else reps * len(ages)
    return t0 + delay + SETUP_S + n * PRIME_EST_S + (max(ages) if ages else 0) + END_SLACK_S


def unique_block(salt, words):
    rnd = random.Random(salt)
    cons, vows = "bcdfghjklmnprstvz", "aeiou"
    out = []
    for _ in range(words):
        out.append("".join(rnd.choice(cons) + rnd.choice(vows) for _ in range(rnd.randint(2, 4))))
    return " ".join(out)


def list_block(salt, words):
    """Plain numbered lines, every one naming the sample (for a model that refuses the random filler)."""
    return "\n".join(f"{i}. Entry {i} of list {salt}: item {salt}-{i}." for i in range(1, max(words // 6, 1) + 1))


FILLERS = {"random": unique_block, "list": list_block}


# The first line of every new session names the measurement, so that a vendor that lists sessions in the account
# (Devin) shows them as groundtruth's, not as the owner's work.
FIRST_LINE = "groundtruth cache measurement {salt} (an automated test, not a task)."


def baseline_prompt(salt):
    return FIRST_LINE.format(salt=salt) + "\n" + OK_PROMPT


def prime_prompt(salt, words, filler="random"):
    return (FIRST_LINE.format(salt=salt) + f"\nReference document {salt}, keep it for later. Do not use any tools. "
            "Reply with OK only.\n\n<doc>\n" + FILLERS[filler](salt, words) + "\n</doc>")


class Clock:
    def now(self):
        return time.time()

    def mono(self):
        return time.monotonic()

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)


class Stop(Exception):
    def __init__(self, reason, text=None):
        super().__init__(reason)
        self.reason, self.text = reason, text


def written_ttl(usage):
    """The lifetime a reply's cache write had, where the client says (Claude Code): 1h, 5m, mixed, or None."""
    h1, m5 = usage.get("write_1h") or 0, usage.get("write_5m") or 0
    if h1 and m5:
        return "mixed"
    return "1h" if h1 else "5m" if m5 else None


WAVES, WAVE_GAP = 3, 300.0


# --- the public record: every line of results/<folder>/<id>.jsonl is written by Public.line, and only so ------------

# What a public line may hold: these keys only, each a number, a boolean, or a string of a fixed set (an event name, a
# reason, an error kind) or of the run's own plan (an age label). Anything else, and every string a client or vendor
# reported, never reaches the public file: it goes to the run's console log (private, mode 600), for the audit.
NUMBER, BOOL, AGE = "number", "bool", "age"
EVENTS = ("start", "baseline", "prime", "check", "check-invalid", "check-failed", "retry", "prime-refused",
          "prime-failed", "model-scan", "stop", "done")
STOP_REASONS = ("baseline-failed", "control-failed", "control-late", "no-observable-cache", "quota", "login", "tier-changed",
                "other-model", "unreadable-session", "failing")
REASONS = tuple(dict.fromkeys(STOP_REASONS + C.MODEL_ISSUES + ("not-one-call",)))
# A reply's usage. The model a client or vendor reported is never kept as text: Public.line turns it into
# `model_matches` (whether it is the run's requested model: clients.same_model).
USAGE = {"total": NUMBER, "cached": NUMBER, "write": NUMBER, "calls": NUMBER, "write_5m": NUMBER, "write_1h": NUMBER,
         "model_matches": BOOL, "model_issue": C.MODEL_ISSUES, "model_evidence": ("own-turn",),
         "raw": {"total": NUMBER, "cached": NUMBER, "write": NUMBER}}
FIELDS = {"event": EVENTS, "age": AGE, "ageSec": NUMBER, "realAgeSec": NUMBER, "rep": NUMBER, "wave": NUMBER,
          "try": NUMBER, "waitSec": NUMBER, "monoAgeSec": NUMBER, "unique": NUMBER, "session": NUMBER, "late": BOOL, "warm": BOOL, "final": BOOL,
          "unreadable": BOOL, "other_models": NUMBER, "reason": REASONS, "kind": C.ERROR_KINDS,
          "error_kind": C.ERROR_KINDS, "usage": USAGE, "prime": USAGE}


class Public:
    """The writer of a run's public record. `plan` is the run's start record, built from its arguments and the code
    before any client is invoked; it is frozen here and is the only `start` line ever written (whatever the caller
    passes with it). Every other event is passed through FIELDS: a key not listed, a value of another type, a string
    outside its fixed set, and the client-reported model (made `model_matches`) are left out of the line and told to
    `private` (the console log). `scrub` is a last redaction of the whole line."""

    def __init__(self, path, plan, private=None, scrub=None, now=None):
        self.path, self.plan = path, json.loads(json.dumps(plan))
        self.ages = {"baseline", "control", *str(plan.get("ages", "")).split(",")}
        self.private = private or (lambda text: None)
        self.scrub = scrub or (lambda text: text)
        self.now = now or (lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def keep(self, spec, value):
        if spec == NUMBER:
            return type(value) in (int, float)
        if spec == BOOL:
            return type(value) is bool
        if spec == AGE:
            return type(value) is str and value in self.ages
        return isinstance(spec, tuple) and type(value) is str and value in spec

    def clean(self, ev, schema, where):
        out = {}
        for k, v in ev.items():
            spec = schema.get(k)
            if schema is USAGE and k == "model":
                out["model_matches"] = type(v) is str and C.same_model(v, self.plan["model"],
                                                                        exact=self.plan["harness"] == "codex")
                if not out["model_matches"]:
                    self.private(f"{where}: the model the client reported, kept private: {v!r}")
            elif isinstance(spec, dict) and isinstance(v, dict):
                out[k] = self.clean(v, spec, f"{where}.{k}")
            elif spec is not None and self.keep(spec, v):
                out[k] = v
            else:
                self.private(f"{where}: {k} kept private: {v!r}")
        return out

    def line(self, ev):
        """Writes one public line (appended to `path`), and returns it."""
        if ev.get("event") == "start":
            rec = dict(self.plan)
        else:
            rec = self.clean(ev, FIELDS, str(ev.get("event")))
            if "event" not in rec:
                return None  # not an event of this record: told to `private`, nothing written
        rec["at"] = self.now()
        text = self.scrub(json.dumps(rec))
        with open(self.path, "a") as f:
            f.write(text + "\n")
        return text


def late_after(age):
    """A check made more than this many seconds after its priming started is `late`."""
    return age * 1.1 + 90


def run_probe(h, *, ages, labels, replicas, words, salt, log, clock=None, filler="random", cumulative=None,
              waves=WAVES, wave_gap=WAVE_GAP, detail=None, rng=None, may_send=None, stop_on_first_refusal=False):
    """The loop. `h` has start(prompt) -> (handle, usage dict) and resume(handle, prompt) -> usage dict and raises
    clients.Refused / another exception; `log` takes one event (public); `detail` takes a failure's text (the console
    log only: a public event carries only its kind, one of clients.ERROR_KINDS); `clock` has now() and sleep(), and
    mono() (a monotonic clock) when it can; `rng` draws the jitter of a rate limit's wait. `replicas`: samples per
    age, a number or {label: number}. `may_send()`: False once the day is over (the run ends, `stop`, `day-end`),
    asked before every request. Returns the stop reason or None."""
    clock = clock or Clock()
    detail = detail or (lambda text: None)
    rng = rng or random.Random()
    mono = getattr(clock, "mono", clock.now)
    in_a_row = [0]  # rate-limited refusals in a row (rule 4)
    fails = [0]  # failed requests in a row, of any kind (rule 4)
    sessions = []  # every session the run started (baseline, control, samples): read whole by the model scans
    cumulative = getattr(h, "cumulative", False) if cumulative is None else cumulative
    seen_ttl = [None]

    def number(handle):
        """The session's number in this run (1: the baseline): what a public line names it by. The client's own id
        for it goes to the console log (detail) only, once, for the audit."""
        if handle not in sessions:
            sessions.append(handle)
            detail(f"session {len(sessions)}: {handle}")
        return sessions.index(handle) + 1

    def failed(where, e):
        kind = C.error_kind(e)
        detail(f"{where}: {kind}: {type(e).__name__}: {e}")
        return kind

    def outcome(e=None):
        """A request's outcome: None for one answered, else its exception. Counts rate-limited refusals in a row (any
        other outcome ends that row) and failed requests in a row (an answered one ends it); a quota refusal, or the
        RATE_LIMITED_STOP-th rate-limited refusal in a row, ends the run (`stop`, `quota`), the FAILING_STOP-th failed
        request in a row (`stop`, `failing`)."""
        if e is not None and stop_on_first_refusal:
            # Unknown failures may also be refusals. Stop before any backoff or queued request.
            kind = C.error_kind(e)
            if kind in ("quota", "rate-limited"):
                raise Stop("quota")
            raise Stop("login" if kind == "login" else "failing")
        if isinstance(e, C.Refused) and e.kind == "quota":
            raise Stop("quota")
        in_a_row[0] = in_a_row[0] + 1 if isinstance(e, C.Refused) and e.kind == "rate-limited" else 0
        fails[0] = fails[0] + 1 if e is not None else 0
        if in_a_row[0] >= RATE_LIMITED_STOP:
            raise Stop("quota", f"{in_a_row[0]} rate-limited refusals in a row")
        if fails[0] >= FAILING_STOP:
            raise Stop("failing", f"{fails[0]} failed requests in a row")

    def watch(usage):
        t = written_ttl(usage)
        if t == "mixed" or (t and seen_ttl[0] and t != seen_ttl[0]):
            raise Stop("tier-changed", f"a reply wrote {t} after {seen_ttl[0]}")
        seen_ttl[0] = seen_ttl[0] or t

    def day_gate():
        if may_send is not None and not may_send():
            raise Stop("day-end", "the day's end (20:30): nothing more is sent")

    def attempt(prompt, name, i):
        """One try (`i`, from 0) of a priming, in a new session: ("ok", handle, usage, wall start, monotonic start),
        ("again", seconds to wait) or ("lost",). A rate-limited refusal waits for the reset Devin named (at most
        RATE_WAIT_CAP) plus RATE_JITTER seconds, an error RETRY_WAIT seconds; another refusal loses the sample. A
        priming that was not one explicit model request (Muse's `calls: 0`, or no count) is no priming: tried again."""
        day_gate()
        t0, m0 = clock.now(), mono()
        last = i + 1 >= PRIME_TRIES
        try:
            handle, usage = h.start(prompt)
            if usage.get("calls") != 1:
                raise C.ClientError(f"the priming made {usage.get('calls')!r} model requests, not 1",
                                    kind="not-one-call")
        except C.Refused as e:
            kind = failed(f"priming {name}", e)
            if (e.kind == "rate-limited" and not stop_on_first_refusal and not last
                    and in_a_row[0] + 1 < RATE_LIMITED_STOP):
                outcome(e)
                wait = min(C.reset_wait(e.reset, clock.now()), RATE_WAIT_CAP) + rng.uniform(*RATE_JITTER)
                log({"event": "retry", "age": name, "error_kind": kind, "try": i + 1, "waitSec": round(wait, 1)})
                return ("again", wait)
            if stop_on_first_refusal or e.kind != "quota":
                log({"event": "prime-refused", "age": name, "kind": kind})
            outcome(e)
            return ("lost",)
        except Exception as e:  # noqa: BLE001 - any client failure: the priming again, in a new session
            kind = failed(f"priming {name}", e)
            if stop_on_first_refusal:
                log({"event": "prime-failed", "age": name, "error_kind": kind})
            outcome(e)
            log({"event": "retry", "age": name, "error_kind": kind, "try": i + 1})
            if last:
                log({"event": "prime-failed", "age": name})
                return ("lost",)
            return ("again", RETRY_WAIT)
        outcome()
        watch(usage)
        number(handle)
        return ("ok", handle, usage, t0, m0)

    def prime(prompt_of, name):
        """(handle, usage, wall start, monotonic start) or None: the tries one after the other (baseline, controls).
        `prompt_of(i)`: the prompt of try i (a new session each, and for a sample a new block)."""
        for i in range(PRIME_TRIES):
            r = attempt(prompt_of(i), name, i)
            if r[0] == "ok":
                return r[1:]
            if r[0] == "lost":
                return None
            clock.sleep(r[1])
        return None

    def scan(handles, final=False):
        """The run-level model check (Codex): each session's whole record, after every check and at the run's end. A
        model other than the requested one anywhere, or a record that cannot all be read, excludes the whole run
        (scripts/build_observed.py), and a check that finds either stops it (`stop`, `other-model` or
        `unreadable-session`). Nothing for a client that keeps no such record. The public event carries no text from
        any session file: `final`, how many other models were named (`other_models`, a count) and `unreadable`; the
        names go to the console log (detail, private) only, for the audit."""
        read = getattr(h, "other_models", None)
        if read is None:
            return
        other, unreadable = set(), False
        for x in handles:
            found = read(x)
            if found is None:
                return
            names, bad = found
            other |= set(names)
            unreadable = unreadable or bool(bad)
        if other:
            detail(f"model-scan: other models named in the session files: {sorted(other)!r}")
        log({"event": "model-scan", "final": bool(final), "other_models": len(other), "unreadable": bool(unreadable)})
        if not final and (other or unreadable):
            raise Stop("other-model" if other else "unreadable-session")

    def check(name, age, handle, primed, t0, m0, baseline, rep=0, gate=False):
        warm = check_once(name, age, handle, primed, t0, m0, baseline, rep, gate)
        scan([handle])
        return warm

    def check_once(name, age, handle, primed, t0, m0, baseline, rep=0, gate=False):
        """True / False for a counted check, None for one that is not (failed, invalid). Sent once, whatever happens:
        a check that fails after it was sent (a refusal, a rate limit included, an error, a turn without an answer) is
        `check-failed` and its sample is lost; its session is never resumed again (rule 2). Its age is measured by the
        wall clock and by the monotonic one: apart by more than CLOCK_SKEW seconds (a clock step, a sleep), it is
        `late` (rule 6). `gate` (the control): a check that would be late is not sent, and ends the run
        (`control-late`); the gate and the recorded ages are this one pair of readings."""
        started, m_started = clock.now(), mono()
        real, m_real = started - t0, m_started - m0
        skewed = abs(real - m_real) > CLOCK_SKEW
        late = skewed or max(real, m_real) > late_after(age)
        if gate and late:
            # Checked late (a slow priming, a clock step, a sleep): the check would show nothing; it is not sent.
            raise Stop("control-late", f"the control could be checked only {round(real)} s (monotonic "
                                       f"{round(m_real)} s) after its priming")
        base = {"age": name, "ageSec": age, "realAgeSec": round(real), "monoAgeSec": round(m_real),
                "session": number(handle), "rep": rep}
        day_gate()
        try:
            r = h.resume(handle, OK_PROMPT)
        except C.Refused as e:
            kind = failed(f"check {name}", e)
            log({"event": "check-failed", **base, "kind": kind})
            outcome(e)
            return None
        except Exception as e:  # noqa: BLE001 - a failed check is never sent again
            log({"event": "check-failed", **base, "error_kind": failed(f"check {name}", e)})
            outcome(e)
            return None
        outcome()
        if cumulative:
            r = dict(r, raw={k: r.get(k) for k in ("total", "cached", "write")},
                     **{k: (r.get(k) or 0) - (primed.get(k) or 0) for k in ("total", "cached", "write")})
        if r.get("calls") != 1:
            log({"event": "check-invalid", **base, "reason": "not-one-call", "usage": r, "prime": primed})
            watch(r)
            return None
        issue = r.get("model_issue")
        if issue or not r.get("model"):
            # No model evidence of this turn's own, evidence that is not certainly this turn's, or another model than
            # the one asked for (Codex: clients.codex_answer): not a measurement of the requested model.
            log({"event": "check-invalid", **base, "reason": issue if issue in C.MODEL_ISSUES else "no-model",
                 "usage": r, "prime": primed})
            watch(r)
            return None
        watch(r)
        unique = max(primed["total"] - baseline, 1)
        warm = r["cached"] >= baseline + unique / 2
        if skewed:
            detail(f"check {name}: the wall clock says {real:.0f} s since its priming, the monotonic clock "
                   f"{m_real:.0f} s: late")
        log({"event": "check", **base, "late": late, "warm": warm, "usage": r, "prime": primed, "unique": unique})
        return warm

    try:
        b = prime(lambda i: baseline_prompt(salt), "baseline")
        if not b:
            raise Stop("baseline-failed")
        baseline = b[1]["total"]
        log({"event": "baseline", "usage": b[1]})

        def control(k):
            """The k-th control (0, then 1): its own session and unique block, primed, checked at 30 seconds."""
            first = f"{salt}-0" if k == 0 else f"{salt}-c{k}"
            c = prime(lambda i: prime_prompt(first if i == 0 else f"{first}r{i}", words, filler), "control")
            if not c:
                raise Stop("control-failed")
            handle, primed, t0, m0 = c
            log({"event": "prime", "age": "control", "rep": k, "session": number(handle), "usage": primed})
            clock.sleep(t0 + CONTROL_AGE - clock.now())
            # One pair of clock readings is the gate (late: not sent, control-late) and the check's recorded ages.
            warm = check("control", CONTROL_AGE, handle, primed, t0, m0, baseline, k, gate=True)
            if warm is None:
                raise Stop("control-failed")
            return warm

        # The control first: primed, checked at 30 seconds, and only then the others. One cold sample is not enough to
        # give up on a model: a cold control gets one more, in a fresh session; both cold end the run.
        k = 0
        while not control(k):
            k += 1
            if k >= CONTROLS:
                raise Stop("no-observable-cache")
            detail("the control was cold: one more control, in a fresh session")

        # The samples of one age are primed in waves (replica r in wave r mod `waves`), a wave starting at least
        # `wave_gap` seconds after the one before, and two replicas of one age primed at least `wave_gap` seconds
        # apart, whatever a slow priming did to the wave (M-3 of the parity design). Within a wave, long ages first,
        # so the short checks do not wait behind a long queue of primings; a check that falls due is made before the
        # next priming, and before a priming tried again (its wait is the queue's, never a sleep that holds a check).
        reps = replicas if isinstance(replicas, dict) else {x: replicas for x in labels}
        waves = max(1, min(waves, max(reps.values(), default=0) or 1))
        samples = sorted([(x, ag, r, r % waves, 0, None) for x, ag in zip(labels, ages) for r in range(reps.get(x, 0))],
                         key=lambda s: (s[3], -s[1], s[2]))
        queue, due, n, wave_start, age_primed = list(samples), [], 0, {}, {}
        while queue or due:
            now = clock.now()
            if due and due[0][0] <= now:
                _, _, name, age, rep, handle, primed, t0, m0 = heapq.heappop(due)
                check(name, age, handle, primed, t0, m0, baseline, rep)
                continue
            if queue:
                name, age, rep, wave, tries, not_before = queue[0]
                ready = wave_start[wave - 1] + wave_gap if wave and wave - 1 in wave_start else None
                if name in age_primed:
                    ready = max(ready or 0, age_primed[name] + wave_gap)
                if not_before is not None:
                    ready = max(ready or 0, not_before)
                if ready is not None and now < ready:
                    clock.sleep(min(ready, due[0][0]) - now if due else ready - now)
                    continue
                queue.pop(0)
                n += 1
                p = attempt(prime_prompt(f"{salt}-{n}", words, filler), name, tries)
                if p[0] == "ok":
                    _, handle, primed, t0, m0 = p
                    wave_start.setdefault(wave, t0)
                    age_primed[name] = t0
                    log({"event": "prime", "age": name, "rep": rep, "wave": wave, "session": number(handle),
                         "usage": primed})
                    heapq.heappush(due, (t0 + age, n, name, age, rep, handle, primed, t0, m0))
                elif p[0] == "again":
                    queue.insert(0, (name, age, rep, wave, tries + 1, clock.now() + p[1]))
                else:
                    wave_start.setdefault(wave, clock.now())
            else:
                clock.sleep(due[0][0] - now)
    except Stop as s:
        if s.text:
            detail(f"stop {s.reason}: {s.text}")
        scan(sessions, final=True)
        log({"event": "stop", "reason": s.reason})
        return s.reason
    scan(sessions, final=True)
    log({"event": "done"})
    return None


class Harness:
    """start/resume as run_probe calls them, over a client of harness/clients.py."""

    def __init__(s, session, day=None):
        s.session, s.cumulative, s.day = session, session.client.cumulative, day
        s.most = session.timeout

    def cap(s):
        # each invocation's timeout is the time left before the day's end (harness/day.py)
        if s.day is not None:
            s.session.timeout = s.day.timeout(s.most)

    def start(s, prompt):
        s.cap()
        handle, u = s.session.start(prompt)
        return handle, u.record()

    def resume(s, handle, prompt):
        s.cap()
        return s.session.resume(handle, prompt).record()

    def other_models(s, handle):
        if handle is None:
            return set(), True
        return s.session.client.other_models(s.session.home, handle)


HARNESSES = C.CLIENTS


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True, choices=HARNESSES)
    ap.add_argument("--model", required=True)
    ap.add_argument("--schedule", choices=sorted(SCHEDULES), default="std", help="std: 2.5m to 2h; long: std + 4h, 8h, 12h")
    ap.add_argument("--ages", help="more ages instead of --schedule, e.g. 30m,1h; 2.5m, 5m and 7.5m are always added")
    ap.add_argument("--documented", help="more documented lifetimes (e.g. 30m, providers.dev's); the route's own and the "
                                           "lifetime asked are always added, each with the age after it")
    ap.add_argument("--replicas", type=int, default=REPLICAS, help=f"samples per age (default {REPLICAS})")
    ap.add_argument("--edge", help="the ages of the expected edge, e.g. 2.5m,5m,7.5m (default: each documented "
                                   "lifetime of the run and the age after it)")
    ap.add_argument("--edge-replicas", type=int, default=EDGE_REPLICAS,
                    help=f"samples at each age of the edge (default {EDGE_REPLICAS})")
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--words", type=int, default=3000, help="unique block size in words (~2 tokens each)")
    ap.add_argument("--filler", choices=sorted(FILLERS), default="random", help="random syllables, or plain numbered lines")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--stop-on-first-refusal", action="store_true",
                    help="stop with a nonzero exit on the first refusal or client error, without a probe retry")
    ap.add_argument("--client-home", default=os.environ.get("GROUNDTRUTH_CLIENT_HOME"),
                    help="the folder of the clients' state folders (<client-home>/<client id>, logged in once by the owner); "
                         "default: GROUNDTRUTH_CLIENT_HOME. Required for an own client")
    ap.add_argument("--client-env", action="append", default=[], metavar="KEY=VALUE",
                    help="a setting the run makes for the client (Claude Code: CLAUDE_CODE_PROMPT_CACHE_TTL=5m); recorded")
    ap.add_argument("--waves", type=int, default=WAVES,
                    help=f"prime an age's samples in this many waves (default {WAVES}; M-3 of the parity design)")
    ap.add_argument("--wave-gap", type=float, default=WAVE_GAP, help=f"seconds between two waves (default {WAVE_GAP:g})")
    ap.add_argument("--devin-daemon", action="store_true",
                    help="Devin only (pair DV-5): leave the process model and the cache keepalive as the client has them")
    ap.add_argument("--keep-raw", metavar="DIR",
                    help="keep every invocation's output, redacted, in DIR, under --client-home (never a link, never in "
                         "the repository, a checkout, an everyday or a synced folder; mode 700, files 600): for the "
                         "smoke runs, to correct the fixtures")
    ap.add_argument("--delay", type=float, default=0.0,
                    help="seconds to wait before the run's checks and first request (harness/night.py staggers starts)")
    ap.add_argument("--launch-id", help="harness/night.py's mark of the launch this run belongs to (process identity)")
    ap.add_argument("--dry-run", action="store_true", help="print the run's start event and plan; run nothing, send nothing")
    ap.add_argument("--at", help="with --dry-run: the local start time (HH:MM, today) the day rule is checked for")
    return ap


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# home: the state folder; HOME: a throwaway home beside it (clients.throwaway_home); work: the working folder.
ISOLATION = {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}
CONFINEMENT = ("sandbox-exec: no file write under the home folder but the state folder, the throwaway HOME and the "
               "temporary folder")


def settings_of(pairs):
    out = {}
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"--client-env {p}: KEY=VALUE")
        k, v = p.split("=", 1)
        out[k] = v
    return out


def private_capture_folder(keep, client_home, root, user_home=None):
    """The folder of a run's redacted raw output (finding 13): under <client-home>, reached through no link at any
    level below it, outside the repository, every checkout, every everyday and every synced folder; made mode 700,
    and refused when it exists with any access for others."""
    user_home = os.path.realpath(user_home or os.path.expanduser("~"))
    if not client_home:
        raise SystemExit("--keep-raw: --client-home (GROUNDTRUTH_CLIENT_HOME) is required: the raw output stays there")
    base, keep = os.path.abspath(client_home), os.path.abspath(keep)
    if not C.inside(keep, base) or keep == base:
        raise SystemExit("--keep-raw: a folder under <client-home> (the raw output is never published)")
    p = base
    for part in os.path.relpath(keep, base).split(os.sep):
        p = os.path.join(p, part)
        if os.path.islink(p):
            raise SystemExit(f"--keep-raw: <client-home>/{os.path.relpath(p, base)} is a link: refused")
        if os.path.lexists(p) and not os.path.isdir(p):
            raise SystemExit(f"--keep-raw: <client-home>/{os.path.relpath(p, base)} is not a folder: refused")
    if not C.inside(os.path.realpath(keep), os.path.realpath(base)):
        raise SystemExit("--keep-raw: the folder resolves outside <client-home>: refused")
    C.check_folder("--keep-raw", base, root, user_home)
    C.check_folder("--keep-raw", keep, root, user_home)
    p = base
    for part in os.path.relpath(keep, base).split(os.sep):
        p = os.path.join(p, part)
        if not os.path.isdir(p):
            os.mkdir(p, 0o700)
            os.chmod(p, 0o700)
    C.check_private("--keep-raw: the raw folder", keep)
    return keep


PRIVATE_RUNS = "private-runs"


def private_record(client_home, label, salt, record):
    """The run's private record, <client-home>/private-runs/<label>-<salt>.json (folder 700, file 600; checked as the
    raw-output folder is): what a public result never carries (the client's version as it printed it)."""
    folder = private_capture_folder(os.path.join(client_home, PRIVATE_RUNS), client_home, ROOT)
    record = dict(record, at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    C.write_private(os.path.join(folder, f"{label}-{salt}.json"), json.dumps(record) + "\n")


def main(argv=None):
    """The probe; any failure before or outside the run's own log reaches the console redacted (the console log of a
    launched run is kept, mode 600, beside the results): never a traceback, a child-only value or a folder."""
    redact = C.Redactor(os.environ, [os.environ.get("GROUNDTRUTH_CLIENT_HOME"), os.path.expanduser("~")])
    try:
        return _main(argv)
    except SystemExit as e:
        if isinstance(e.code, str):
            raise SystemExit(redact.scrub(e.code)) from None  # printed by Python, exit 1
        raise
    except Exception as e:  # noqa: BLE001 - reported redacted, never as a traceback
        raise SystemExit(redact.scrub(f"probe: {type(e).__name__}: {e}")) from None


# Seconds a launched run waits for its pid to be in the launch's lock before its first client call.
RECORD_WAIT = 5.0
LAUNCH_ID = re.compile(r"(\d{4}-\d{2}-\d{2})-([a-z]+)-[0-9a-f]{12}")


class NightStop:
    """A launched run's guard (harness/night.py): the night's stop mark is the authority. `run` is the runner of every
    client invocation of the run (status, version, each priming and check): it looks for the mark immediately before
    each one and exits (SystemExit) without calling the client once the mark exists. `wait_recorded` holds the run
    before its first client call until its own pid is in the lock under its label and launch id, and exits if it is
    not there within RECORD_WAIT seconds (a launcher ended before recording it) or the mark appears meanwhile."""

    def __init__(self, client_home, launch_id, label, harness):
        m = LAUNCH_ID.fullmatch(launch_id or "")
        if not client_home or not m or m.group(2) != harness:
            raise SystemExit(f"{label}: --launch-id {launch_id!r} is not a launch of {harness} under <client-home>: "
                             "not run")
        folder = os.path.join(client_home, f"night-{m.group(1)}", "launch")
        self.lock, self.mark = os.path.join(folder, harness + ".json"), os.path.join(folder, harness + ".stop")
        self.launch_id, self.label = launch_id, label

    def check(self):
        if os.path.lexists(self.mark):
            raise SystemExit(f"{self.label}: the night's stop mark is set: no client call; the run ends here")

    def recorded(self):
        try:
            with open(self.lock) as f:
                lock = json.load(f)
            run = lock["runs"][self.label]
            return lock["launch_id"] == self.launch_id and run["pid"] == os.getpid()
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def wait_recorded(self, wait=RECORD_WAIT):
        end = time.monotonic() + wait
        while True:
            self.check()
            if self.recorded():
                return
            if time.monotonic() >= end:
                raise SystemExit(f"{self.label}: its pid is not in the launch's lock after {wait:g} s: no client call; "
                                 "the run ends here")
            time.sleep(0.05)

    def run(self, *a, **kw):
        self.check()
        return C._run(*a, **kw)


def stay_awake_and_stoppable(launched):
    """A launched run (harness/night.py) is its own process: `stop` signals its pid alone. SIGTERM, SIGINT and SIGHUP
    are taken out of any inherited blocked set and end the probe through an exception, so that the client invocation
    under way is killed with it (subprocess.run kills its child on any exception) and the temporary folder removed.
    On macOS it keeps the computer awake for as long as this pid lives (`caffeinate -i -w <pid>`, which ends with it)."""
    if not launched:
        return  # a run in the foreground (smoke, a test): Ctrl-C interrupts it as usual
    import signal

    def end(signum, frame):
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, end)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM, signal.SIGINT, signal.SIGHUP})
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        import subprocess
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _main(argv=None):
    a = parser().parse_args(argv)
    if a.at and not a.dry_run:
        raise SystemExit("--at is for --dry-run only")
    ages, labels, lifetimes = planned_ages(a)
    edge = edge_ages(a, ages, labels, lifetimes)
    reps = replicas_of(a, labels, edge)
    settings = settings_of(a.client_env)
    client = HARNESSES[a.harness](a.model, a.effort, settings=settings)
    if a.devin_daemon:
        if a.harness != "devin":
            raise SystemExit("--devin-daemon is for the Devin CLI only")
        client.daemon = True
    salt = os.urandom(4).hex()
    start = {"event": "start", "harness": a.harness, "client": client.client_id, "model": a.model,
             "ages": ",".join(labels), "documented": ",".join(DA.label(x) for x in lifetimes), "replicas": a.replicas, "words": a.words, "filler": a.filler, "effort": client.effective_effort(),
             "salt": salt}
    if a.stop_on_first_refusal:
        start["stop_on_first_refusal"] = True
    if settings:
        start["client_env"] = settings
    fixed = client.run_vars()
    if fixed:
        start["client_settings"] = fixed  # what the run sets for every invocation (no secret, no path)
    if client.retries_note:
        start["retries"] = client.retries_note
    if client.isolated:
        start["isolation"] = dict(ISOLATION)
        start["confinement"] = CONFINEMENT if C.CONFINED else "none (not macOS): the environment's isolation only"
    if edge:
        start["edge"] = {"ages": ",".join(edge), "replicas": a.edge_replicas}
    start["waves"] = {"waves": max(1, min(a.waves, max(reps.values(), default=0) or 1)), "gap_s": a.wave_gap}
    if client.run_info():
        start[a.harness] = client.run_info()
    # The commands as the plan has them (no folder of this machine): the start record is complete before any client
    # is invoked, and is the plan Public writes.
    plan = C.Session(client, env=None, io="<io>", work="<work>", create=False)
    start.update(command={"prime": plan.plan(), "check": plan.plan(resume="<session>")})
    frozen = json.dumps(start)  # the plan, before any client is invoked
    if a.dry_run:
        env = client.environment("<client-home>/" + client.client_id, base={k: "<" + k + ">" for k in C.ALLOW})
        n = sum(reps.values())
        requests = 1 + 2 * CONTROLS + 2 * n
        print(json.dumps(start))
        print(f"{a.label}: {a.harness} {a.model}: baseline, control (checked at 30 s; a second one in a fresh session "
              f"if it is cold), then {n} samples, {a.replicas} per age"
              + (f" and {a.edge_replicas} at {', '.join(edge)}" if edge else "")
              + f" ({', '.join(labels)}): at most {requests} "
              f"requests ({requests - 2} with a warm first control)"
              + (". Stop on the first refusal or error, no probe retries." if a.stop_on_first_refusal else
                 f", and up to {PRIME_TRIES - 1} more tries of a priming, each in a new session."))
        t0 = time.time()
        if a.at:
            hh, mm = (int(x) for x in a.at.split(":"))
            t0 = DAY.local(t0).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
        t1 = planned_end(t0, ages, reps, a.delay)
        why = DAY.refusal(t0 + a.delay, t1, a.label)
        print(f"{a.label}: from {DAY.local(t0 + a.delay):%H:%M}, planned to end by {DAY.local(t1):%H:%M} (an upper "
              f"bound): " + (f"REFUSED: {why}" if why else "inside the day (08:00 to 20:30)"))
        if a.delay:
            print(f"{a.label}: starts {a.delay:g} s after its launch.")
        if client.isolated:
            print(f"{a.label}: environment {json.dumps(env)}; working folder: a new empty folder under the system's "
                  "temporary folder. Dry run: nothing run, nothing sent.")
        else:
            print(f"{a.label}: the caller's environment (a proxy client). Dry run: nothing run, nothing sent.")
        return
    # The day rule, before anything is run: the start, and the planned end by 20:30 (harness/day.py).
    why = DAY.refusal(time.time() + a.delay, planned_end(time.time(), ages, reps, a.delay), a.label)
    if why:
        raise SystemExit(why)
    stay_awake_and_stoppable(bool(a.launch_id))
    night = NightStop(a.client_home, a.launch_id, a.label, a.harness) if a.launch_id else None
    if night:
        night.wait_recorded()
    run = night.run if night else None  # every client invocation of a launched run passes the stop mark first
    if a.delay > 0:
        # A staggered start (harness/night.py): waits first, so that the checks below are made just before the run.
        time.sleep(a.delay)
    day = DAY.Day()
    keep = private_capture_folder(a.keep_raw, a.client_home, ROOT) if a.keep_raw else None
    home = None
    if client.isolated:
        home = C.state_folder(client, a.client_home, ROOT, run=run)
        env = client.environment(home)
        import scan_secrets
        for k in client.passthrough:  # a value only the child knows: its fingerprint, for the scan at commit time
            scan_secrets.remember(env.get(k), k)
    else:
        env = None
    # A new empty working folder outside every repository (a client reads CLAUDE.md / AGENTS.md from the folders above
    # it), kept until the last check: a session is resumed from the folder it was started in. The folder it is made in
    # is checked first (outside every checkout and every everyday folder, whatever TMPDIR says), then the folder itself.
    user_home = os.path.realpath(os.path.expanduser("~"))
    C.check_folder("the working folder (TMPDIR)", tempfile.gettempdir(), ROOT, user_home)
    tmp = tempfile.mkdtemp(prefix=f"groundtruth-{a.label}-")
    try:
        C.check_folder("the working folder (TMPDIR)", tmp, ROOT, user_home)
        writable = None
        if env is not None:
            # The client's TMPDIR is its own under <client-home> (clients.throwaway_tmp), never the shell's.
            writable = [home, env.get("HOME"), env.get("TMPDIR"), tmp]  # what the client may write (confine)
        session = C.Session(client, env=env, io=os.path.join(tmp, "io"), work=os.path.join(tmp, "work"),
                            home=home, keep=keep, writable=writable, run=run)
        # The client's version is its own text: never in a public result. It goes to the console log (mode 600) and to
        # the run's private record under <client-home> (private_record), for the audit.
        version = client.version(env, run=run, writable=writable)
        print(f"detail: client version: {version}", file=sys.stderr, flush=True)
        if a.client_home:
            private_record(a.client_home, a.label, salt, {"label": a.label, "salt": salt, "client": client.client_id,
                                                          "model": a.model, "launch_id": a.launch_id,
                                                          "client_version": version, "results": a.out})
        os.makedirs(a.out, exist_ok=True)
        path = os.path.join(a.out, f"{a.label}.jsonl")

        def note(text):
            # A failure's detail: only on the console (the launched run's log, mode 600), redacted whole and only then
            # clipped; a public event carries its kind alone.
            print(f"detail: {session.redact(str(text))[-1500:]}", file=sys.stderr, flush=True)

        # The only writer of the public record; the last guard, the scrub, leaves no value of the child's secret
        # variables in any field.
        public = Public(path, json.loads(frozen), private=note, scrub=session.redact.scrub)

        def log(ev):
            line = public.line(ev)
            if line:
                print(line, flush=True)

        log({"event": "start"})
        reason = run_probe(Harness(session, day), ages=ages, labels=labels, replicas=reps, words=a.words, salt=salt,
                           log=log, filler=a.filler, waves=a.waves, wave_gap=a.wave_gap, detail=note,
                           may_send=day.may_send, stop_on_first_refusal=a.stop_on_first_refusal)
        if a.stop_on_first_refusal and reason and reason != "no-observable-cache":
            raise SystemExit(f"{a.label}: probe stopped ({reason})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
