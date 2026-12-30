"""What an own client's process answered, read (harness/clients.py): its usage, a refusal or an error by its wording, and
which model answered a Codex turn, from Codex's session file."""
import json
import os
import re
from dataclasses import dataclass


@dataclass
class Usage:
    total: int
    cached: int
    write: int | None = 0
    calls: int | None = None
    model: str | None = None
    write_5m: int | None = None
    write_1h: int | None = None
    # Codex: why the answering model is not known for certain (`no-model`, `ambiguous-model`, `other-model`), or None;
    # and, when it is, `own-turn` (bound to this invocation's one new turn, and the requested model).
    model_issue: str | None = None
    model_evidence: str | None = None
    handle: str | None = None  # the session id the client reported (Codex thread, Devin session); not logged here

    def record(self):
        """The dict harness/probe.py logs (None fields left out, the handle logged apart)."""
        return {k: v for k, v in self.__dict__.items() if v is not None and k != "handle"}


class Refused(Exception):
    """A refusal: kind `quota` (a plan's limit, or any rate text but Devin's known one), `rate-limited` (Devin's rate
    limit, which says when it resets: `reset`, see rate_reset), `input` (the input is too long, from the provider), or `client-cap`
    (the client refused before sending anything: Codex's message size)."""

    def __init__(self, kind, text, reset=None):
        super().__init__(f"{kind}: {text}")
        self.kind, self.text, self.reset = kind, text, reset


class ClientError(Exception):
    """Anything else: no reading, a crash, an output this module does not know. `kind` is one of ERROR_KINDS (None:
    decided by the Session from the exit code)."""

    def __init__(self, text="", kind=None):
        super().__init__(text)
        self.kind = kind


# The only error text a public result carries: one of these kinds. The client's own words (which can hold a key, a
# path, anything) go only to the run's console log, redacted, never into a public file.
ERROR_KINDS = ("timeout", "spawn", "exit-nonzero", "quota", "rate-limited", "input", "client-cap", "parse", "no-usage",
               "wrong-turn", "not-one-call", "no-model", "login", "other")
# Why a check's answering model is not taken (harness/probe.py logs the check `check-invalid` with this reason).
MODEL_ISSUES = ("no-model", "ambiguous-model", "other-model")


def error_kind(e):
    """The public kind of a client failure: always one of ERROR_KINDS."""
    kind = getattr(e, "kind", None) if isinstance(e, (Refused, ClientError)) else None
    return kind if kind in ERROR_KINDS else "other"


# A reported model that is the requested one with the client's own additions: Devin's effort suffix, a dated snapshot.
# Lightning variants put the effort before the final suffix, e.g. swe-2-1-low-lightning.
DEVIN_EFFORT = re.compile(r"-(none|minimal|low|medium|high|xhigh|max)(?=-lightning$|$)")
DATE_SUFFIX = re.compile(r"-\d{8}$")


def same_model(reported, requested, exact=False):
    """Whether a reported model is `requested`: the same id (`exact`: Codex), or else, case aside, that id with the
    client's own additions on the reported side (DEVIN_EFFORT, DATE_SUFFIX). The one rule of harness/probe.py's public
    `model_matches` (reported: the client's, requested: the run's) and of scripts/build_observed.py (the run's against
    the manifest's)."""
    if exact:
        return reported == requested
    a, m = reported.lower(), requested.lower()
    for _ in range(2):
        if a == m:
            return True
        a = DATE_SUFFIX.sub("", DEVIN_EFFORT.sub("", a))
    return a == m


# The wording of a refusal, as far as the documentation and the source show it; the smoke runs correct this.
LOGIN_FAILURE = re.compile(r"\b40[13]\b|unauthori[sz]ed|forbidden|unauthenticated|authentication|not logged in"
                           r"|\blog ?in\b|\bsign in\b|(?:invalid|expired) (?:access |refresh )?token|token (?:has )?expired", re.I)
INPUT_TOO_LONG = re.compile(r"prompt is too long|input is too long|too many (?:input )?tokens|context[ _]?(?:length|window)"
                            r"(?:[ _]exceeded| is exceeded)?|maximum context|contextoverflow|context overflow"
                            r"|exceeds? (?:the )?(?:model'?s? )?(?:maximum|context|limit)", re.I)
# A plan's limit (it does not reset in seconds): any of these words makes a text `quota`, even beside Devin's rate-limit
# wording (a mixed diagnostic).
PLAN_LIMIT = re.compile(r"billing (?:period|cycle)|monthly|\bcredits?\b|usage limit|\bACUs?\b|out of (?:credits|usage)"
                        r"|quota|insufficient[ _](?:credits|balance|funds)|plan limit|subscription limit", re.I)
QUOTA = re.compile(r"usage limit|rate[ _-]?limit|quota|too many requests|\b429\b|out of (?:credits|usage)|limit reached"
                   r"|hit your|insufficient[ _](?:credits|balance|quota)", re.I)
# Devin's own rate limit, the one shape known (2026-11-23, seven runs within nine seconds): "Error: Agent error: Reached
# request rate limit. Please switch to a different model or contact support. Your limit will reset in 2 seconds (at
# 11:15 UTC)." Only this, within one line and with no PLAN_LIMIT word anywhere in the text, is `rate-limited`; every
# other text that QUOTA or PLAN_LIMIT matches is `quota` and ends the run.
DEVIN_RATE_LIMIT = re.compile(r"Reached request rate limit\b[^\n]*?reset in (\d+(?:\.\d+)?) seconds?[ \t]*"
                              r"\(at (\d{1,2}):(\d{2}) UTC\)", re.I)


def rate_reset(text):
    """{"in": seconds, "at": the UTC second of the day} of Devin's rate-limit refusal, or None for any other text."""
    m = DEVIN_RATE_LIMIT.search(text or "")
    if not m or PLAN_LIMIT.search(text) or int(m.group(2)) > 23 or int(m.group(3)) > 59:
        return None
    return {"in": float(m.group(1)), "at": int(m.group(2)) * 3600 + int(m.group(3)) * 60}


def reset_wait(reset, now):
    """Seconds from `now` (epoch seconds) until the reset the refusal named: the later of its two forms ("reset in 2
    seconds (at 11:15 UTC)" at 11:14:17 waits until 11:15:00). A time that has just passed (by up to 12 hours, a clock
    apart) counts as now. Never negative."""
    waits = [0.0]
    if reset and reset.get("in") is not None:
        waits.append(float(reset["in"]))
    if reset and reset.get("at") is not None:
        ahead = (reset["at"] - now % 86400) % 86400
        waits.append(ahead if ahead <= 12 * 3600 else 0.0)
    return max(waits)


def classify(text):
    """The exception for a client's failure text: a login error, an input refusal, Devin's rate limit (`rate-limited`, with its
    reset: rate_reset); any other quota or rate text (`quota`, it ends the run); or another error."""
    text = (text or "").strip()  # never clipped here: redaction comes first, then any clipping (Session)
    if INPUT_TOO_LONG.search(text):
        return Refused("input", text)
    reset = rate_reset(text)
    if reset:
        return Refused("rate-limited", text, reset=reset)
    if QUOTA.search(text) or PLAN_LIMIT.search(text):
        return Refused("quota", text)
    if LOGIN_FAILURE.search(text):
        return ClientError(text, kind="login")
    return ClientError(text or "no output")


def json_lines(text):
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            yield json.loads(line)
        except ValueError:
            continue


# The records of a Codex session file that bear on which model answered a turn, and on which turn a record is of.
CODEX_MODEL_RECORDS = ("turn_context", "model_reroute")
CODEX_TURN_EVENTS = ("task_started", "task_complete", "turn_started", "turn_complete", "turn_aborted")


def codex_records(path, start=0):
    """[(kind, turn id or None, model or None)] of the records of a Codex session file from byte `start` on: every
    `turn_context` (its model), every `model_reroute` (the model it rerouted to), every turn event, and any other
    record that carries a turn id (kind `other`). A line that is not JSON is kind `unreadable`."""
    out = []
    with open(path, "rb") as f:
        f.seek(start)
        data = f.read()
    for raw in data.decode("utf-8", "replace").splitlines():
        if not raw.strip():
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            out.append(("unreadable", None, None))
            continue
        if not isinstance(d, dict):
            continue
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        tid = p.get("turn_id") if isinstance(p.get("turn_id"), str) and p.get("turn_id") else None
        if d.get("type") == "turn_context":
            out.append(("turn_context", tid, p.get("model") if isinstance(p.get("model"), str) else None))
        elif d.get("type") == "event_msg" and p.get("type") == "model_reroute":
            out.append(("model_reroute", tid, p.get("to_model") if isinstance(p.get("to_model"), str) else None))
        elif d.get("type") == "event_msg" and p.get("type") in CODEX_TURN_EVENTS:
            out.append((p["type"], tid, None))
        elif tid:
            out.append(("other", tid, None))
    return out


def codex_mark(path):
    """What a Codex session file holds before an invocation: its path, its size and every turn id in it."""
    if not path:
        return {"path": None, "size": 0, "ids": []}
    try:
        size = os.path.getsize(path)
        ids = sorted({tid for _, tid, _ in codex_records(path) if tid})
    except OSError:
        return {"path": None, "size": 0, "ids": [], "unreadable": True}
    return {"path": path, "size": size, "ids": ids}


def codex_answer(path, mark, requested):
    """(model, issue, evidence) of the one invocation that ran after `mark` (codex_mark before it), read from the
    records it added to the session file. The check counts only when:
      - the records added carry exactly one turn id, never seen before in the file (a repeated or older id is not
        this invocation's turn), and every turn record added carries an id;
      - every model record added (`turn_context`, `model_reroute`) carries that turn's id, and together they name
        exactly one model;
      - that model is the requested one.
    Otherwise: `no-model` (no new turn, or a new turn with no model record), `ambiguous-model` (a model record of no
    turn or of another turn, an older turn id, two new turns, two models for the turn, a file that changed under the
    mark, or a line that cannot be read), or `other-model` (one clear model, not the requested one)."""
    if not path:
        return None, "no-model", None
    if mark is None or mark.get("unreadable") or (mark.get("path") and mark["path"] != path):
        return None, "ambiguous-model", None
    try:
        if os.path.getsize(path) < mark["size"]:
            return None, "ambiguous-model", None
        records = codex_records(path, mark["size"])
    except OSError:
        return None, "ambiguous-model", None
    if any(kind == "unreadable" for kind, _, _ in records):
        return None, "ambiguous-model", None
    old = set(mark.get("ids") or ())
    ids = []
    for kind, tid, _ in records:
        if tid and tid not in ids:
            ids.append(tid)
        if not tid and kind != "other":
            return None, "ambiguous-model", None  # a turn or model record of no turn
    if any(t in old for t in ids) or len(ids) > 1:
        return None, "ambiguous-model", None
    if not ids:
        return None, "no-model", None
    models = {m for kind, tid, m in records if kind in CODEX_MODEL_RECORDS}
    if any(kind in CODEX_MODEL_RECORDS and not m for kind, _, m in records):
        return None, "ambiguous-model", None  # a model record without a model name
    if not models:
        return None, "no-model", None
    if len(models) > 1:
        return None, "ambiguous-model", None
    model = models.pop()
    if model != requested:
        return model, "other-model", None
    return model, None, "own-turn"


CODEX_MODEL_KEYS = ("model", "to_model", "from_model")


def codex_models(path):
    """(names, unreadable) of a Codex session file read whole from its first byte: every `model`, `to_model` or
    `from_model` string at any depth of any record, and whether any line was not JSON or the file could not be read
    (then it cannot be shown to name only one model). The names are the file's own text: never public as they are."""
    found, unreadable = set(), False

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in CODEX_MODEL_KEYS and isinstance(v, str):
                    found.add(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    try:
        with open(path, "rb") as f:
            for raw in f.read().decode("utf-8", "replace").splitlines():
                if not raw.strip():
                    continue
                try:
                    walk(json.loads(raw))
                except ValueError:
                    unreadable = True
    except OSError:
        unreadable = True
    return found, unreadable
