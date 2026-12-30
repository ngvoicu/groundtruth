"""The first night's plan and what it reads (docs/own-clients.md): the runs, their selection, folders and planned schedule,
what changed in the everyday state, and the checks of a smoke run's results. Nothing here starts a client or asks for
<client-home>; harness/night.py is the command."""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import clients as C  # noqa: E402
import night_plan as NP  # noqa: E402

STD65 = "10m,15m,20m,25m,30m,40m,50m,60m,65m,75m,90m,120m"

# Samples per age, as harness/probe.py's defaults (the chief's decision of 2026-12-01, the plan's G1): 4 at every age,
# 6 at the expected edge (each documented lifetime of the run and the age after it). 3 per age until 2026-12-02.
REPLICAS, EDGE_REPLICAS = 4, 6


def probe(id_, harness, model, ages=None, schedule=None, filler=None, env=None, extra=(), pair=None, after=0):
    args = ["--harness", harness, "--model", model, "--replicas", str(REPLICAS), "--edge-replicas", str(EDGE_REPLICAS),
            "--label", id_]
    args += ["--ages", ages] if ages else ["--schedule", schedule or "std"]
    if filler:
        args += ["--filler", filler]
    for k, v in (env or {}).items():
        args += ["--client-env", f"{k}={v}"]
    args += list(extra)
    return {"id": id_, "kind": "probe", "harness": harness, "model": model, "args": args, "pair": pair, "after": after}


def smoke(id_, harness, model, filler=None):
    """Baseline and the control checked at 30 s; the output kept, redacted, outside the repository."""
    return {"id": id_, "kind": "smoke", "harness": harness, "model": model,
            "args": ["--harness", harness, "--model", model, "--replicas", "0", "--waves", "1", "--label", id_,
                     "--schedule", "std", *(["--filler", filler] if filler else [])]}


CX = [probe(f"CX{i}", "codex", m, schedule="long") for i, m in enumerate(
    ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-astra", "gpt-6-luna"], 1)]
DEVIN = [("DV1", "claude-opus-5-5-low", "std"), ("DV2", "claude-sonnet-5-5-low", "std"), ("DV3", "claude-haiku-5-5-low", "std"),
         ("DV4", "gpt-6-1-sol-low", "std"), ("DV5", "gpt-6-1-terra-low", "std"), ("DV6", "gpt-6-astra-low", "std"),
         ("DV7", "gpt-6-luna-low", "std"),
         ("DV8", "deepseek-v4-1-flash-1017-low", "long"), ("DV9", "glm-5-3-low", "std"), ("DV10", "kimi-k3-1-pro-low", "long"),
         ("DV11", "nemotron-3-5-super-none", "long"),
         # DV12: DeepSeek V4 Pro has no `low` on Devin ("Unknown model" on 2026-11-23): `high` is its lowest level.
         ("DV12", "deepseek-v4-pro-high", "std"), ("DV13", "gemini-4-argon-low", "std"), ("DV14", "grok-4-7-low", "std"),
         ("DV15", "kimi-k3-low", "std"), ("DV16", "muse-wonder-1-0-low", "std"), ("DV17", "swe-2-medium", "std"),
         ("DV18", "gemini-4-neon-low", "std")]
# DV9d: DV9 again with Devin's own process model and keepalive (pair DV-5 compares the two; both are Devin runs).
DV = [probe(i, "devin", m, schedule=s) for i, m, s in DEVIN] + [
    probe("DV9d", "devin", "glm-5-3-low", schedule="std", extra=["--devin-daemon"], pair="DV-5")]
PARTS = {
    "smoke": [smoke("S2", "codex", "gpt-6-luna"), smoke("S3", "devin", "claude-haiku-5-5-low"),
              smoke("S3b", "devin", "gpt-6-1-terra-low")],
    "codex": CX,
    "devin": DV,
}
CLIENT_PARTS = ("codex", "devin")
# Clients whose drivers stay in harness/clients.py (and their tests) but that no night command reaches.
NOT_THIS_NIGHT = {"claude": "Claude Code", "muse": "Muse Code"}
ORDER = ["smoke", *CLIENT_PARTS]
ALL_STEPS = {s["id"]: s for part in ORDER for s in PARTS[part]}
PART_OF = {s["id"]: part for part in ORDER for s in PARTS[part]}
# Seconds between two starts of one client's runs (Devin's as on 8 November).
SPACING = {"devin": 20}
SPACING_DEFAULT = 15
# Each client's request limits, per window of seconds (harness/night_plan.py; `--limit devin=36/270`): every run's
# start is planned so that the client's whole schedule keeps under them.
LIMITS = {c: dict(v) for c, v in NP.LIMITS.items()}
STATE_FOLDERS = tuple(C.CLIENTS[h].client_id for h in CLIENT_PARTS)
LOGINS = {"codex": ["codex", "login", "-c", 'cli_auth_credentials_store="file"', "-c", 'model_provider="openai"'],
          "devin": ["devin", "auth", "--process-model", "in-process", "login"],
          # cache parity's (docs/cache-parity.md, 5.4): no login command. The owner's `claude setup-token` token in
          # <client-home>/claude-code/oauth-token is checked (check_token): Claude Code's own login would be written
          # to the Keychain first, and under its throwaway HOME macOS then offers to reset the login keychain
          "claude": None}
# Logins that exist for cache parity, not for a night: their state folder is made by the login (mode 700), and the
# everyday snapshot of the date is taken first when there is none (the morning report compares against it).
PARITY_LOGINS = ("claude",)


def folders(date):
    own = os.path.join("results", f"own-clients-{date}")
    return {"own": own, "smoke": os.path.join(own, "smoke")}


def folder_of(step, date):
    f = folders(date)
    return f["smoke"] if step["kind"] == "smoke" else f["own"]


def delay_of(step, index):
    """When a client's run begins after its go: its place in the client's list, spaced, plus its own wait."""
    return index * SPACING.get(step.get("harness"), SPACING_DEFAULT) + step.get("after", 0)


def runs_of(items):
    """{client: [its steps, in the plan's order]} of `--go`'s or `--dry-run`'s words: a client (all its runs), `all`
    (both clients), or run ids of the clients' parts, comma-separated or not (`CX1,CX3,DV1`). SystemExit on any other
    word: a smoke run, an unknown id."""
    words = [w for item in items for w in item.split(",") if w]
    refuse_other_clients("--go", words)
    if not words:
        raise SystemExit("--go: a client, all, or a list of run ids")
    chosen = set()
    for w in words:
        if w == "all":
            chosen |= {s["id"] for n in CLIENT_PARTS for s in PARTS[n]}
        elif w in CLIENT_PARTS:
            chosen |= {s["id"] for s in PARTS[w]}
        elif PART_OF.get(w) in CLIENT_PARTS:
            chosen.add(w)
        else:
            raise SystemExit(f"--go: smoke, or one of {', '.join(CLIENT_PARTS)}, or all (the two), or run ids of theirs "
                             f"(CX1,DV1): {w} is none of them (the smoke runs go alone, with `--go smoke`)")
    return {n: [s for s in PARTS[n] if s["id"] in chosen] for n in CLIENT_PARTS
            if any(s["id"] in chosen for s in PARTS[n])}


def whole(selection):
    """Whether a selection is every run of each client it names (a plain `--go codex|devin|all`)."""
    return all(len(steps) == len(PARTS[n]) for n, steps in selection.items())


def select(names):
    if names == ["all"]:
        names = list(CLIENT_PARTS)
    steps = []
    for n in names:
        if n in PARTS:
            steps += [s for s in PARTS[n] if s not in steps]
        elif n in ALL_STEPS:
            steps.append(ALL_STEPS[n])
        else:
            raise SystemExit(f"{n}: not a part ({', '.join(ORDER)}, all) nor an id of the plan")
    return steps


# --- the everyday state, before and after (harness/night.py takes it) -------------------------------------------------

def compare_everyday(before, now):
    """What changed, as lines (empty: nothing): every path added, changed or removed under the everyday folders, and
    every Keychain item added, removed or changed (its modification date), by name."""
    lines = []
    bf, nf = before["files"], now["files"]
    for p in sorted(set(bf) | set(nf)):
        if p not in nf:
            lines.append(f"removed: {p}")
        elif p not in bf:
            lines.append(f"added: {p}")
        elif bf[p] != nf[p]:
            lines.append(f"changed: {p}")
    if before.get("keychain") is None or now.get("keychain") is None:
        return lines  # untouched() says the Keychain could not be compared
    bk, nk = set(before["keychain"]), set(now["keychain"])
    gone = {identity(i): i for i in bk - nk}
    new = {identity(i): i for i in nk - bk}
    for ident in sorted(set(gone) | set(new)):
        item = new.get(ident) or gone[ident]
        what = "changed" if ident in gone and ident in new else "added" if ident in new else "removed"
        lines.append(f"Keychain item {what}: {describe_item(item)}")
    return lines


def identity(item):
    """An item without its modification date."""
    d = json.loads(item)
    d.pop("mdat", None)
    return json.dumps(d, sort_keys=True)


def describe_item(item):
    d = json.loads(item)
    return ", ".join(f"{k} {d[k]}" for k in ("class", "svce", "labl", "srvr") if k in d)


# --- the smoke runs (in the foreground) and their review ----------------------------------------------------------

def read_events(path):
    try:
        with open(path) as f:
            return [json.loads(x) for x in f if x.strip()]
    except (OSError, ValueError):
        return None


BAD_EVENTS = ("check-invalid", "check-failed", "prime-failed", "prime-refused", "retry")
ISOLATION = {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}
# S3b asks whether Devin still reports no cached token for gpt-6-1-terra: a control that reads none is an answer.
COLD_EXPECTED = {"S3b"}


def smoke_problems(sid, ev, cold_expected=False):
    """(problems, notes) of one smoke run's public lines `ev` (smoke_verdict; harness/weekly.py's smoke)."""
    problems, notes = [], []
    if not ev:
        return [f"{sid}: no results"], notes
    start, last = ev[0], ev[-1]
    if start.get("event") != "start":
        problems.append(f"{sid}: its first line is not the run's start")
    if "client_version" in start:
        problems.append(f"{sid}: its start line carries a client version (a public result never does)")
    if start.get("isolation") != ISOLATION:
        problems.append(f"{sid}: its start line does not show the isolation")
    bad = sorted({e.get("event") for e in ev if e.get("event") in BAD_EVENTS})
    if bad:
        problems.append(f"{sid}: {', '.join(bad)}")
    if last.get("event") == "stop" and last.get("reason") == "control-late":
        problems.append(f"{sid}: the control could not be checked in time (control-late)")
        return problems, notes
    if last.get("event") == "stop" and last.get("reason") == "failing":
        problems.append(f"{sid}: the run ended on failed requests in a row (failing; harness/probe.py, rule 4)")
        return problems, notes
    checks = [e for e in ev if e.get("event") == "check"]
    # The control, and its second chance when it was cold (harness/probe.py, rule 3): one or two checks, both controls.
    if not 1 <= len(checks) <= 2 or any(c.get("age") != "control" for c in checks):
        problems.append(f"{sid}: {len(checks)} checks, not the control alone (or the control and its second chance)")
        return problems, notes
    if len(checks) == 2 and checks[0].get("warm") is not False:
        problems.append(f"{sid}: a second control after a first that was not cold")
        return problems, notes
    for c in checks:
        if (c.get("usage") or {}).get("calls") != 1:
            problems.append(f"{sid}: its check is not the control's single model request")
        if c.get("late") is not False:
            problems.append(f"{sid}: the control was checked late ({c.get('realAgeSec')} s after its priming)")
            return problems, notes
    c = checks[-1]
    if last.get("event") == "done" and c.get("warm") is True:
        if len(checks) == 2:
            notes.append(f"{sid}: the first control was cold, the second (a fresh session) warm: noted")
        return problems, notes
    if cold_expected and last.get("event") == "stop" and last.get("reason") == "no-observable-cache" \
            and all(x.get("warm") is False for x in checks):
        notes.append(f"{sid}: the control was cold (stop/no-observable-cache): the expected answer, noted")
        return problems, notes
    problems.append(f"{sid}: ended {last.get('event')}{'/' + str(last.get('reason')) if last.get('reason') else ''}"
                    f" with the control {'warm' if c.get('warm') else 'cold'}")
    return problems, notes


# --- a selection's planned schedule -------------------------------------------------------------------------------

def refuse_other_clients(what, names):
    other = [NOT_THIS_NIGHT[n] for n in names if n in NOT_THIS_NIGHT]
    if other:
        raise SystemExit(f"{what}: {' and '.join(other)} not in the first night (Codex and Devin only)")


def sim_runs(steps):
    """The runs as harness/night_plan.py takes them: each one's id, ages and waves."""
    import probe as PR
    runs = []
    for s in steps:
        a = PR.parser().parse_args([*s["args"], "--out", "-"])
        ages, labels, lifetimes = PR.planned_ages(a)  # with the documented lifetimes, as the run will check them
        # the samples of each age as the run takes them (harness/probe.py, _main): --replicas, --edge-replicas at the
        # expected edge
        reps = PR.replicas_of(a, labels, PR.edge_ages(a, ages, labels, lifetimes))
        runs.append({"id": s["id"], "ages": ages, "labels": labels, "replicas": reps, "waves": a.waves,
                     "wave_gap": a.wave_gap})
    return runs


def plan(selection):
    """{client: {"starts": {run id: seconds after the go}, "limits", "max": {window: requests}, "ends", "requests"}}:
    each client's runs placed by night_plan.schedule under its LIMITS (none: the plain spacing), and measured."""
    out = {}
    for name, steps in selection.items():
        runs, limits = sim_runs(steps), {w: n for w, n in LIMITS.get(name, {}).items() if n}
        took = NP.TOOK.get(name, (4.0,))
        try:
            starts = NP.schedule(runs, limits, took, SPACING.get(name, SPACING_DEFAULT))
        except ValueError as e:
            raise SystemExit(f"plan: {name}: {e}") from None
        out[name] = dict(NP.report(runs, starts, limits, took), starts=starts, limits=limits)
    return out


def refuse_over_limits(planned, what):
    over = [f"{n}: {p['max'][w]} requests in {w} s, over {lim}" for n, p in planned.items()
            for w, lim in p["limits"].items() if p["max"][w] > lim]
    if over:
        raise SystemExit(f"{what}: refused: the schedule passes its limits ({'; '.join(over)}); nothing started")


def hm(seconds):
    m = int(round(seconds / 60))
    return f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{m} min"


def plan_report(selection, out=print, at=None, planned=None):
    """The planned schedule of a selection: per client, each run's start and end after the go, its requests, the
    most requests in any 60 s and any 15 minutes against its limits; and the last end. `at`: the go's time (epoch
    seconds), for clock times too. Returns the plan (plan())."""
    planned = planned or plan(selection)
    clock = (lambda sec: f" ({time.strftime('%Y-%m-%d %H:%M', time.localtime(at + sec))})") if at else (lambda sec: "")
    for name, p in planned.items():
        lim = p["limits"]
        mx = ", ".join(f"{p['max'][w]} in any {hm(w) if w >= 60 else str(w) + ' s'}"
                       + (f" (limit {lim[w]})" if w in lim else "") for w in sorted(p["max"]))
        end = max(p["ends"].values())
        out(f"  {name}: {len(p['starts'])} runs, {p['requests']} requests with every first control cold (2 fewer a "
            f"run when it is warm); most requests: {mx}; the last run ends {hm(end)} after the go{clock(end)}")
        out("    each run (start + m:ss, end after the go): " + ", ".join(
            f"{rid} +{int(st) // 60}:{int(st) % 60:02d} to {hm(p['ends'][rid])}" for rid, st in p["starts"].items()))
    end = max(max(p["ends"].values()) for p in planned.values())
    out(f"  expected: {sum(p['requests'] for p in planned.values())} requests; the last run ends {hm(end)} after the "
        f"go{clock(end)}; later by each priming tried again (30 s, or a rate limit's reset).")
    return planned
