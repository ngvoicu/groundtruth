"""One working day as it runs (docs/benchmark/working-day.md, sections 3.3 and 3.5): the plan's meter (`DayMeter`), the
priced spend, the critical alerts, and `Day`, the arms' threads on one clock. harness/workday.py starts it."""
import datetime as dt
import inspect
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import day as D  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_price as WP  # noqa: E402
import workday_schema as WS  # noqa: E402
from workday_guards import (ceiling_problem, keep_warm_minutes, keep_warm_refusal, private_write_row,  # noqa: E402
                            profile_of, read_rows)

METER_EVERY_S = 900               # the meter is also read this often during the day, between the breaks
SPEND_EVERY_S = 10                # the spend monitor also reads the spend this often, for a refresh between steps


def say(*a, log=None):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    if log:
        with open(log, "a") as f:
            f.write(line + "\n")


def iso(t):
    return None if t is None else dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


class DayMeter:
    """The plan's meter on a whole day (section 3.3): a private guard. Readings come fresh from `fresh()` (the Codex
    plan's usage endpoint: (reading, reset time) or (None, None)) at the start, at every break, every METER_EVERY_S
    and after the last request; and as the answers carry them (`see`: Claude Code's rate_limit_event, the Codex CLI's
    session file, the header Pi's recorder kept). Each is a row of <private>/meter.jsonl (mode 600); none is printed.

    - **The reserve**: a reading at or above it stops the run (`stopped`), in words.
    - **Blind**: with a fresh reader, no reading for BLIND_S stops the run too: the reserve cannot be kept unseen.
    - **Unexplained**: a reading that moved more than UNEXPLAINED_POINTS since the previous one while the run sent no
      step is other use of the account; and at the end, a day that moved the meter by more than twice its pilot's
      projection (plus one point). The run goes on and carries it as a caveat, in words, without the readings."""

    BLIND_S = 45 * 60
    UNEXPLAINED_POINTS = 1.0

    def __init__(self, route, reserve, private, fresh=None, clock=time.time, say=print, projected=None):
        self.route, self.reserve, self.fresh = route, float(reserve), fresh
        self.path = os.path.join(private, "meter.jsonl")
        self.clock, self.say, self.projected = clock, say, projected
        self.first = self.last = self.last_t = None
        self.started_t = None
        self.sent_since = 0
        self.stopped = None
        self.caveats = []
        self.lock = threading.Lock()

    def _row(self, row):
        private_write_row(self.path, {"route": self.route, **row})

    def caveat(self, words):
        if words not in self.caveats:
            self.caveats.append(words)
            self.say(f"caveat: {words}")
            self._row({"at": self.clock(), "caveat": words})

    def sent(self):
        with self.lock:
            self.sent_since += 1

    def see(self, reading, reset_at, source, where="an answer", t=None):
        """One reading. Returns why the run stops, or None."""
        t = self.clock() if t is None else t
        with self.lock:
            if self.last is not None and reading == self.last and where == "an answer":
                self.last_t = t
                return self.stopped
            prev, quiet = self.last, self.sent_since == 0
            self._row({"at": t, "where": where, "source": source, "reading": reading, "reset_at": reset_at})
            if prev is not None and quiet and reading - prev > self.UNEXPLAINED_POINTS:
                self.caveat("the plan's meter moved more than the run's own requests explain (other use of the "
                            f"account), seen {where}")
            self.sent_since = 0
            if self.first is None:
                self.first = reading
            self.last, self.last_t = reading, t
            if reading >= self.reserve and not self.stopped:
                self.stopped = "the plan's meter reached the reserve"
                self.say(f"the run stops: {self.stopped} (seen {where})")
            return self.stopped

    def read(self, where):
        """A fresh reading, where there is a reader. Returns why the run stops, or None."""
        t = self.clock()
        if self.started_t is None:
            self.started_t = t
        if self.fresh is None:
            return self.stopped
        try:
            v, reset = self.fresh()
        except Exception:  # noqa: BLE001 - no reading: recorded as such, the blind rule decides
            v, reset = None, None
        if v is None:
            self._row({"at": t, "where": where, "source": "usage endpoint", "reading": None})
            since = self.last_t if self.last_t is not None else self.started_t
            if t - since > self.BLIND_S and not self.stopped:
                self.stopped = f"the plan's meter could not be read for {self.BLIND_S // 60} minutes"
                self.say(f"the run stops: {self.stopped}")
            return self.stopped
        return self.see(float(v), reset, "usage endpoint", where, t)

    def start(self, saved=None):
        """Before the first request: a fresh reading (the Codex plan: required), else the newest saved one of the
        period (the Claude plan, whose first fresh reading is its first answer's). Why the day must not start, or
        None; in words."""
        self.started_t = self.clock()
        if self.fresh is not None:
            why = self.read("before the first request")
            if self.last is None:
                return "the plan's meter could not be read before the first request"
            if why:
                return why
        elif saved is not None:
            self._row({"at": self.clock(), "where": "saved, before the first request", "source": "saved",
                       "reading": saved[0], "saved_at": saved[1]})
            if saved[0] >= self.reserve:
                return "the newest saved reading of the plan's meter is at or above the reserve"
        if self.projected is not None and self.last is not None and self.last + self.projected >= self.reserve:
            return "the pilot projects the day past the reserve from the reading before the first request"
        self.first = self.last
        self.sent_since = 0
        return None

    def end(self):
        """After the last request: a fresh reading, and the whole day's movement against its projection."""
        self.read("after the last request")
        if self.projected is not None and self.first is not None and self.last is not None \
                and self.last - self.first > 2 * self.projected + 1:
            self.caveat("the plan's meter moved more than twice what the pilot projected for the day")
        self._row({"at": self.clock(), "where": "the end", "moved": None if self.first is None or self.last is None
                   else round(self.last - self.first, 3), "stopped": self.stopped, "caveats": self.caveats})
        return self.caveats


# --- the day (from run 1's day.py) ----------------------------------------------------------------------------------

def arm_files_stat(workdir, arm):
    """What the spend of an arm is priced from, as (name, size, mtime) of its records' and its extension's files."""
    out = []
    for sub in ("records", "agent"):
        d = os.path.join(workdir, arm, sub)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith(".jsonl"):
                try:
                    st = os.stat(os.path.join(d, f))
                except OSError:
                    continue
                out.append((sub, f, st.st_size, st.st_mtime_ns))
    return tuple(out)


def priced_spend(workdir, arms, scenario, models, route, prices):
    """What the run's requests have cost so far, in dollars: every arm's recorder rows, its client's compactions and
    its extension's refreshes in the work folder, priced from the run's snapshot as the report prices them
    (harness/workday_report.py's requests_of). Raises when a request cannot be priced."""
    import workday_report as WR
    provider = WP.ROUTE_PROVIDER[route]
    total = 0.0
    for a in arms:
        agent = os.path.join(workdir, a, "agent")
        logs = sorted(f for f in os.listdir(agent) if f.endswith(".jsonl")) if os.path.isdir(agent) else []
        arm = {"id": a, "extension_log": os.path.join(agent, logs[0]) if logs else None,
               "sessions": [{"session": s["id"], "model": models[s["role"]],
                             "entry": f"{provider}/{models[s['role']]}"} for s in scenario["sessions"]]}
        rows, _ = WR.requests_of(os.path.join(workdir, a, "records"), prices, arm)
        # a client's own compaction without usage has no known cost (null, in no total, as in the report)
        total += sum(r["usd"] for r in rows if r["usd"] is not None)
    return total


def _accepts_kw(callable_obj, name):
    try:
        params = inspect.signature(callable_obj).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        (p.name == name and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY))
        or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in params
    )


def critical_alert(title, message, run_id=None, popen=None):
    """Fire-and-forget critical macOS alert via /usr/bin/osascript (never blocks, never raises)."""
    if popen is None and sys.platform != "darwin":
        return None
    if run_id:
        message = f"Run {run_id}: {message}"
    argv = [
        "/usr/bin/osascript",
        "-e", "on run argv",
        "-e", "display alert (item 1 of argv) message (item 2 of argv) as critical giving up after 10800",
        "-e", "end run",
        title,
        message,
    ]
    spawn = popen or subprocess.Popen

    def _run():
        try:
            p = spawn(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            wait = getattr(p, "wait", None)
            if callable(wait):
                wait()
        except Exception:  # noqa: BLE001 - alert must never interrupt the run
            pass

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


class Day:
    """One run's day: its schedule, the arms' records, the stop at the end, on a subscription the plan's meter
    (`meter`, a DayMeter), whose reserve stops it too, and on a key the approved ceiling (`ceiling_usd`), held by a
    plain monitor: a step (a message, a recall question, a compaction) is sent only while the priced spend so far is
    below the ceiling, and every request is priced as it is recorded (each session calls `watch_spend`; the spend is
    also read every SPEND_EVERY_S for a refresh an extension sends between the steps). The moment the spend reaches
    the ceiling every session is aborted and the day stops, as a stop. What can pass the ceiling is the requests
    already in flight then: at most one per arm session, as a session sends one request at a time.

    A failure is written to the public steps.jsonl by its category and HTTP status only (workday_schema's
    public_failure); the provider's or the client's own words go to `private` (<client-home>/workday/<run>/
    failures.jsonl), never to a public file."""

    stop_reason = None
    meter = None
    meter_header = None
    meter_arms = ()
    ceiling_usd = None
    on_unexpected_exit = None
    on_keep_warm_refused = None
    swept = False
    done = False

    def __init__(self, scenario, sched, workdir, models, route, tools, credential, gateway, records, day=None,
                 session_class=None, clock=time.time, sleep=None, meter=None, own_session_class=None,
                 ceiling_usd=None, prices=None, spend=None, private=None, meter_header=None, meter_arms=(),
                 on_unexpected_exit=None, on_keep_warm_refused=None):
        self.s, self.sched, self.workdir, self.models, self.route = scenario, sched, workdir, models, route
        self.tools, self.credential, self.gateway, self.records = tools, credential, gateway, records
        self.day = day or D.Day(sched["t0"])
        self.session_class = session_class or WA.PiSession
        self.own_session_class = own_session_class or session_class or WA.own_session_class(route)
        self.on_unexpected_exit = on_unexpected_exit
        self.on_keep_warm_refused = on_keep_warm_refused
        self.clock = clock
        self.wake = threading.Event()
        self.sleep = sleep or (lambda s: self.wake.wait(s))
        self.meter = meter
        self.meter_header = meter_header
        self.meter_arms = tuple(meter_arms) if meter_arms else tuple(records)
        self.meter_scan_lock = threading.Lock()
        self.meter_seen_at = {}     # recorder path: (last_t, seen (reading, reset_at) at last_t)
        self.meter_file_stat = {}   # recorder path: (st_size, st_mtime_ns)
        self.stop_reason = None
        self.meter_done = set()
        self.live = []
        self.swept = False
        self.done = False
        self.lock = threading.Lock()
        why = ceiling_problem(ceiling_usd)
        if why:
            raise SystemExit(why)
        self.ceiling_usd, self.prices = ceiling_usd, prices
        self.spend = spend
        self.private = private
        self.stop_public = None
        self.spend_lock = threading.Lock()
        self.priced = {}        # arm: (the stat of its files, their dollars): an arm whose files did not move
        self.log = os.path.join(workdir, "day.log")
        self.at = dict(sched["steps"])
        self.questions = {q["id"]: q for q in scenario["recall"]["questions"]}
        self.break_before = {b["before_step"]: b for b in scenario["breaks"]}
        self.break_after = {b["after_step"]: b for b in scenario["breaks"]}

    def say(self, *a):
        with self.lock:
            say(*a, log=self.log)

    def private_row(self, row):
        """A provider's or a client's own words, into the run's private failures.jsonl (never a public file)."""
        if self.private:
            private_write_row(os.path.join(self.private, "failures.jsonl"), row)

    def jappend(self, path, obj):
        with self.lock:
            with open(path, "a") as f:
                f.write(json.dumps(obj) + "\n")

    def ended(self):
        return self.done or self.stop_reason is not None or self.clock() >= self.sched["end"] or not self.day.may_send()

    STOPS = {"ceiling": "the day stopped at its dollar ceiling", "unpriced": "the day stopped: its spend could not "
             "be priced", "meter": "the day stopped at the plan's meter"}

    def stop(self, reason, kind="meter"):
        """The run stops (the plan's meter reached the reserve, or could not be read; the ceiling): nothing more is
        sent, every turn still running is aborted, a session opened later is aborted as it opens, and every step left
        is skipped. The log says `reason`; the public files say the stop's fixed sentence (STOPS[kind])."""
        with self.lock:
            if self.stop_reason is not None:
                return
            self.stop_reason = reason
            self.stop_public = self.STOPS[kind]
            self.swept = True
            live = list(self.live)
        self.say(f"the run stops: {reason}; aborting any turn still running")
        for sess in live:
            getattr(sess, "abort", lambda: None)()
        self.wake.set()

    def enlist(self, sess):
        """A session joins the day's live ones, its recorded requests watched by the spend and meter monitors; once
        the end or a stop has swept them, it is aborted at once."""
        if self.ceiling_usd is not None or (self.meter is not None and self.meter_header):
            sess.on_request = self.watch_spend
        with self.lock:
            self.live.append(sess)
            late = self.swept
        if late:
            getattr(sess, "abort", lambda: None)()
        return sess

    # --- the ceiling and meter monitors -----------------------------------------------------------------------------

    def price_arm(self, arm):
        """One arm's priced spend so far (harness/workday.py's Day calls its own `priced_spend`)."""
        return priced_spend(self.workdir, [arm], self.s, self.models, self.route, self.prices)

    def spent(self):
        """The priced spend so far: each arm's files priced again only when they moved."""
        if self.spend is not None:
            return self.spend()
        total = 0.0
        for a in self.records:
            sig = arm_files_stat(self.workdir, a)
            if self.priced.get(a, (None,))[0] != sig:
                self.priced[a] = (sig, self.price_arm(a))
            total += self.priced[a][1]
        return total

    def scan_recorder_meters(self, header=None, arms=()):
        """Read new plan-meter header rows from non-C arms' recorder files, deduplicated per file.
        Returns why the run stops, or None."""
        if self.meter is None:
            return None
        header = self.meter_header if header is None else header
        if not header:
            return self.meter.stopped
        arms = tuple(arms) if arms else (self.meter_arms or tuple(self.records))
        stop_why = None
        with self.meter_scan_lock:
            if self.meter.stopped:
                return self.meter.stopped
            for a in arms:
                if a.split(".")[0] == "C":
                    continue
                rec = os.path.join(self.workdir, a, "records")
                for name in (sorted(os.listdir(rec)) if os.path.isdir(rec) else []):
                    if not name.endswith("-recorder.jsonl"):
                        continue
                    path = os.path.join(rec, name)
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    sig = (st.st_size, st.st_mtime_ns)
                    if self.meter_file_stat.get(path) == sig:
                        continue
                    last_t, seen_keys = self.meter_seen_at.get(path, (None, set()))
                    for t, v, reset in WA.meter_readings(path, header):
                        key = (v, reset)
                        if last_t is not None and (t < last_t or (t == last_t and key in seen_keys)):
                            continue
                        if last_t is None or t > last_t:
                            last_t, seen_keys = t, {key}
                        else:
                            seen_keys.add(key)
                        why = self.meter.see(v, reset, f"{a}'s answers", "an answer", t)
                        if why:
                            self.meter_seen_at[path] = (last_t, seen_keys)
                            stop_why = why
                            break
                    if stop_why:
                        break
                    if last_t is not None:
                        self.meter_seen_at[path] = (last_t, seen_keys)
                    self.meter_file_stat[path] = sig
                if stop_why:
                    break
            if stop_why is None:
                return self.meter.stopped
        self.stop(stop_why)
        return stop_why

    def watch_spend(self):
        """The monitor: scans recorder plan-meter headers on a subscription, and when a dollar ceiling is set, prices
        the spend now (a request was just recorded, or the poll); at or past either limit, or when spend cannot be
        priced, the day stops and every session is aborted. Returns why it stopped, or None."""
        if self.stop_reason is not None:
            return self.stop_reason
        if self.meter is not None:
            why = self.scan_recorder_meters()
            if why:
                return why
        if self.ceiling_usd is None:
            return self.stop_reason
        with self.spend_lock:
            if self.stop_reason is not None:
                return self.stop_reason
            try:
                spent = self.spent()
            except (Exception, SystemExit) as e:  # noqa: BLE001 - unpriced spend cannot be held to a ceiling
                why, kind = f"the spend so far could not be priced ({str(e)[:200]}): the ceiling cannot be kept", \
                    "unpriced"
            else:
                if spent < self.ceiling_usd:
                    return None
                why, kind = f"the ceiling: ${spent:.2f} spent reaches --ceiling-usd {self.ceiling_usd:.2f}", "ceiling"
        self.stop(why, kind)
        return why

    def admit(self):
        """Before a step is sent: the priced spend so far must be below the ceiling. Returns why not, or None."""
        return self.watch_spend()

    def spend_poll(self):
        """Every SPEND_EVERY_S until the day ends: the monitor, for what no session reports as it records it (an
        extension's refreshes between the steps, or Pi recorder limit headers without arm C)."""
        while not self.ended():
            self.sleep(SPEND_EVERY_S)
            if self.ended() or self.watch_spend():
                break

    def meter_point(self, where):
        """The meter at a named point (a break's start or end, the poll), once per point across the arms."""
        if self.meter is None:
            return
        with self.lock:
            if where in self.meter_done:
                return
            self.meter_done.add(where)
        why = self.scan_recorder_meters() or self.meter.read(where) or self.meter.stopped
        if why:
            self.stop(why)

    def meter_seen(self, reading, reset_at, source):
        """A reading an answer carried (arm C's client): the private meter, and the stop at the reserve."""
        if self.meter is None:
            return
        why = self.meter.see(reading, reset_at, source)
        if why:
            self.stop(why)

    def meter_poll(self, header=None, arms=()):
        """Every METER_EVERY_S until the day ends: a fresh reading, and any new readings Pi's recorders kept from the
        answers' headers."""
        n = 0
        while not self.ended():
            self.sleep(METER_EVERY_S)
            if self.ended():
                break
            n += 1
            if self.scan_recorder_meters(header, arms):
                break
            self.meter_point(f"poll {n}")

    def settings_check(self, arm, where):
        rec = self.records[arm]
        path = rec.get("settings_path") or os.path.join(self.workdir, arm, "agent", "settings.json")
        now = WA.sha256_file(path) if os.path.exists(path) else None
        row = {"at": iso(self.clock()), "where": where, "sha256": now, "same": now == rec["settings_sha256"]}
        self.jappend(os.path.join(self.workdir, arm, "records", "settings-checks.jsonl"), row)
        if not row["same"]:
            self.say(f"[{arm}] the settings file changed ({where}): the arm is partial from here")

    def keep_warm_check(self, arm, step):
        """After an arm's first answered step: a day.log warning and an alert when pi-cache-keeper refused to keep
        its cache warm, which would otherwise show only in the report, after the day."""
        why = keep_warm_refusal(os.path.join(self.workdir, arm, "agent", "cache-keeper.jsonl"))
        if why is None:
            return
        self.say(f"[{arm}] WARNING: pi-cache-keeper refused keep-warm after {step}: {why}")
        if self.on_keep_warm_refused is not None:
            self.on_keep_warm_refused(arm, step, why)

    def open_session(self, arm, name):
        profile = profile_of(self.s, arm)
        role = next(x["role"] for x in self.s["sessions"] if x["id"] == name)
        arm_dir = os.path.join(self.workdir, arm)
        if profile["client"] == "own":
            client = WA.OWN_CLIENT[self.route]
            env = WA.own_env(arm_dir, self.route, os.path.dirname(self.tools[client]))
            sess = self.own_session_class(arm, name, self.models[role], env, arm_dir, self.workdir,
                                          self.tools[client], self.s["thinking"], say=self.say, day=self.day,
                                          meter=self.meter_seen, clock=self.clock, credential=self.credential)
            return self.enlist(sess)
        env = WA.arm_env(arm_dir, profile, os.path.dirname(self.tools["pi"]), self.gateway)
        model = WA.pi_model(profile, self.route, self.models[role])
        kw = dict(say=self.say, day=self.day)
        if _accepts_kw(self.session_class, "on_unexpected_exit"):
            kw["on_unexpected_exit"] = self.on_unexpected_exit
        if _accepts_kw(self.session_class, "day_ended"):
            kw["day_ended"] = self.ended
        sess = self.session_class(arm, name, model, env, arm_dir, self.workdir, self.tools["pi"], self.s["thinking"],
                                  **kw)
        return self.enlist(sess)

    RUN1_KIND = {"message": "msg", "recall": "msg", "compact": "compact"}

    def skipped(self, arm, st, rec, why=None):
        why = why or self.stop_public or "the day's end (no request after it)"
        self.jappend(rec, {"arm": arm, "id": st["id"], "to": st["session"], "kind": self.RUN1_KIND[st["kind"]],
                           "recall": st["kind"] == "recall", "question": st.get("question"), "skipped": why})

    def send(self, arm, sess, st, rec):
        """One step, and its line of steps.jsonl in run 1's shape: id, to, kind (msg or compact), recall,
        scheduled, t_sent, t_first, t_done (POSIX seconds), ok, context, tokens, cost, answer; plus the question."""
        if self.ended():
            self.skipped(arm, st, rec)
            return None
        if self.admit():
            self.skipped(arm, st, rec)
            return None
        t_sent = self.clock()
        if self.meter is not None:
            self.meter.sent()
        try:
            first, out, ok = sess.step(st["kind"], st.get("text"))
        except WA.NotSent as e:     # the gate just before the client: nothing reached it
            self.skipped(arm, st, rec, self.stop_public or str(e))
            self.say(f"[{arm}] {st['id']} not sent: {e}")
            return None
        except Exception as e:  # noqa: BLE001
            first, out, ok = None, f"ERROR {e}", False
        t_done = self.clock()
        error = None
        if not ok:      # its category in public, its own words in private
            words = getattr(sess, "last_error", None) or (out or "")[:2000] or "no answer"
            error = WS.public_failure(words)
            self.private_row({"arm": arm, "step": st["id"], "at": iso(t_done), "category": error, "words": words})
            self.say(f"[{arm}] step {st['id']} failed: {error}")
            out = ""
        ctx = {}
        try:
            ctx = sess.context()
        except Exception:  # noqa: BLE001
            pass
        planned = self.at.get(st["id"])
        self.jappend(rec, {"arm": arm, "id": st["id"], "to": st["session"], "kind": self.RUN1_KIND[st["kind"]],
                           "recall": st["kind"] == "recall", "question": st.get("question"),
                           "scheduled": round(planned, 1) if planned else None, "t_sent": round(t_sent, 3),
                           "t_first": round(first, 3) if first else None, "t_done": round(t_done, 3), "ok": ok,
                           **ctx, "answer": (out or "")[:20000], **({"error": error} if error else {})})
        self.say(f"[{arm}] {st['id']} {'ok' if ok else 'FAILED'} {t_done - t_sent:.0f}s context={ctx.get('context')}")
        return ok

    def run_arm(self, arm):
        """The arm's day, as run 1's: every step at its time or once the previous one settled; after a step during
        which the main session compacted, the scenario's after-compaction questions at once, as r-cmp-<n>@after-<step>
        (recall), before anything else."""
        rec = os.path.join(self.workdir, arm, "records", "steps.jsonl")
        sessions, seen = {}, {}
        profile = profile_of(self.s, arm)
        own = profile["client"] == "own"
        keep_warm_unchecked = keep_warm_minutes(profile) > 0
        never = None
        try:
            for step in self.s["steps"]:
                name = step["session"]
                if never:
                    self.skipped(arm, step, rec, "the arm never started")
                    continue
                wait = self.at[step["id"]] - self.clock()
                if wait > 0 and not self.ended():
                    self.sleep(min(wait, max(0.0, self.sched["end"] - self.clock())))
                if step["id"] in self.break_before:
                    self.meter_point(f"after the break {self.break_before[step['id']]['id']}")
                    self.settings_check(arm, f"after the break {self.break_before[step['id']]['id']}")
                if self.ended():
                    self.skipped(arm, step, rec)
                    continue
                if name not in sessions:
                    sessions[name] = self.open_session(arm, name)
                    seen[name] = 0
                sess = sessions[name]
                ok = self.send(arm, sess, step, rec)
                if own and ok is False and not any(getattr(s, "answered", 1) for s in sessions.values()):
                    words = getattr(sess, "refusal", lambda: None)()
                    if words:
                        public = WS.public_failure(words)
                        never = {"reason": public.split(" ")[0], "evidence": public}
                        self.private_row({"arm": arm, "step": step["id"], "at": iso(self.clock()),
                                          "category": public, "words": words, "never_started": True})
                        self.records.setdefault(arm, {})["not_run"] = never
                        self.say(f"[{arm}] never started: {never['reason']}")
                        continue
                if ok and name == "main" and keep_warm_unchecked:
                    keep_warm_unchecked = False
                    self.keep_warm_check(arm, step["id"])
                if step["id"] in self.break_after:
                    self.meter_point(f"at the break {self.break_after[step['id']]['id']}")
                n = len(sess.compactions)
                if name == "main" and n > seen[name]:
                    for i, qid in enumerate(self.s["recall"]["after_compaction"], 1):
                        self.send(arm, sess, {"id": f"r-cmp-{i}@after-{step['id']}", "session": "main",
                                              "kind": "recall", "question": qid,
                                              "text": self.questions[qid]["text"]}, rec)
                    n = len(sess.compactions)
                seen[name] = n
        finally:
            for sess in sessions.values():
                sess.close()
            self.settings_check(arm, "the end")
            self.say(f"[{arm}] done")

    def stop_at_end(self):
        """The day-end watchdog: at the end, every turn still running is aborted, and so is any session that opens
        after this sweep (enlist)."""
        while not self.done and self.stop_reason is None and self.clock() < self.sched["end"]:
            self.sleep(max(0.0, self.sched["end"] - self.clock()))
        with self.lock:
            if self.done or self.stop_reason is not None:
                return
            self.swept = True
            live = list(self.live)
        self.say("the day's end: aborting any turn still running")
        for sess in live:
            getattr(sess, "abort", lambda: None)()

    def run(self, arms, meter_header=None):
        if meter_header is not None:
            self.meter_header = meter_header
        self.meter_arms = tuple(arms)
        bg = [threading.Thread(target=self.stop_at_end, daemon=True)]
        if self.ceiling_usd is not None or (self.meter is not None and self.meter_header):
            bg.append(threading.Thread(target=self.spend_poll, daemon=True))
        if self.meter is not None:
            bg.append(threading.Thread(target=self.meter_poll, args=(self.meter_header, arms), daemon=True))
        for t in bg:
            t.start()
        threads = [threading.Thread(target=self.run_arm, args=(a,), daemon=True) for a in arms]
        try:
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            with self.lock:
                self.done = True
            self.wake.set()
            for t in bg:
                t.join()


def own_tokens(arm_dir):
    """The input tokens (uncached, read and written) arm C's requests carried, from its recorder files: a pilot's
    size, which its rate is per."""
    total = 0
    rec = os.path.join(arm_dir, "records")
    for name in (sorted(os.listdir(rec)) if os.path.isdir(rec) else []):
        if name.endswith("-recorder.jsonl"):
            for r in read_rows(os.path.join(rec, name)):
                u = r.get("usage") if r.get("ev") == "answer" else None
                if isinstance(u, dict):
                    total += int(u.get("input_tokens") or 0) + (int(u.get("cache_read_input_tokens") or 0)
                                                                + int(u.get("cache_creation_input_tokens") or 0)
                                                                if "cache_read_input_tokens" in u else 0)
    return total
