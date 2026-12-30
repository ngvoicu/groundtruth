"""What the own-client nights' tests share: a simulated owner (`Owner`: a home folder, a repository and a client home in a
temporary folder), a stand-in Codex under the real probe (`CodexNight`), the builder over an audited night, Devin's own
rate-limit text, and a client whose checks fail (`FailingCheckClient`). A module of its own, so that no test is collected twice.
"""
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
import build_observed as B  # noqa: E402
import clients as C  # noqa: E402
import day_clock  # noqa: E402
import night  # noqa: E402
import probe  # noqa: E402
import scan_secrets as ss  # noqa: E402
from test_probe import FakeClient, FakeClock  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "clients")
DATE = "2099-06-19"
# Claude Code's login: the owner's setup-token token in claude-code/oauth-token (made up; split so no scan takes it)
TOKEN = "sk-" + "ant-oat01-" + "FIXTURE-TOKEN-0123456789abcdefghij"
STATUS = {"claude": '{"loggedIn": true, "authMethod": "oauth_token", "apiProvider": "firstParty"}',
          "codex": "Logged in using ChatGPT", "devin": "Logged in", "muse": ""}
MODEL = "gpt-6-luna"
NIGHT = "results/own-clients-2099-06-19"
SAVED = os.path.join(HERE, "fixtures", "review5")  # the review's own probe output at 7cc500c (publication.log)
# What Devin printed tonight (results/own-clients-2026-11-23/logs/DV1.log, 11:14:17 UTC), on its stderr.
DEVIN_RATE = ("Error: Agent error: Reached request rate limit. Please switch to a different model or contact support. "
              "Your limit will reset in 2 seconds (at 11:15 UTC).: {\n  \"cognition.ai/errorKind\": \"unavailable\",\n"
              "  \"cognition.ai/retryable\": true\n}")


def fx(client, case):
    with open(os.path.join(FIXTURES, client, case + ".json")) as f:
        return json.load(f)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def status_run(argv, env, cwd, stdin, timeout):
    i = argv.index("--version") if "--version" in argv else None
    name = next(a for a in argv if a in STATUS)
    return (0, f"{name} 1.0", "") if i else (0, STATUS[name], "")


def no_sources(tmp, **extra):
    """An environment whose scan sources all point at nothing."""
    gone = os.path.join(tmp, "absent")
    env = {k: v for k, v in os.environ.items() if k not in ("CACHE_PROBE_KEY", "GROUNDTRUTH_CLIENT_HOME", "META_API_KEY",
                                                             "PYTHONDONTWRITEBYTECODE") and not k.startswith("GIT_")}
    env.update(SCAN_CLIENT_KEYS=gone, SCAN_KEYS_FILE=gone, SCAN_CONFIG=gone, SCAN_LOGINS=gone + "/*.json",
               SCAN_FINGERPRINTS=gone + "/fingerprints.json")
    env.update(extra)
    return env


class Owner(unittest.TestCase):
    """A simulated owner: a home folder, a repository and <client-home> under a temporary folder (umask 022, as a shell
    has it), the sandbox off (tested apart)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-review2-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.user = os.path.join(self.tmp, "person")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.user)
        os.makedirs(os.path.join(self.repo, ".git"))
        mask = os.umask(0o022)
        self.addCleanup(os.umask, mask)
        # The fixture repository is no Git checkout: its commit-hook check (night.hook_problem) is tested apart.
        for p in (mock.patch.object(night, "hook_problem", return_value=None),
                  mock.patch.object(C, "CONFINED", False, create=True), mock.patch.object(night, "ROOT", self.repo),
                  mock.patch.object(probe, "ROOT", self.repo), mock.patch.object(ss, "remember")):
            p.start()
            self.addCleanup(p.stop)
        day_clock.pin(self, probe)  # the day rule reads 10:00, whatever the hour the tests run (test/day_clock.py)

    def client_home(self, base=None, folder_mode=0o700):
        base = base or os.path.join(self.user, "groundtruth-clients")
        os.makedirs(base, exist_ok=True)
        os.chmod(base, folder_mode)
        # Every driver's folder (Claude's and Muse's drivers stay in the tree, tested, though no night reaches them).
        for name in sorted({c.client_id for c in C.CLIENTS.values()}):
            os.makedirs(os.path.join(base, name), exist_ok=True)
            os.chmod(os.path.join(base, name), folder_mode)
        p = mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": base, "HOME": self.user})
        p.start()
        self.addCleanup(p.stop)
        return base

    def state(self, client, base):
        return C.state_folder(client, base, self.repo, user_home=self.user, run=status_run, env=client.environment(
            os.path.join(base, client.client_id)) | {"META_API_KEY": "k" * 20})


def build(path, model=MODEL):
    return B.build_cache({"runs": [{"id": "CX6", "route": "codex-subscription", "file": path, "model": model}]})[0]


def build_in_night(rows, model=MODEL, audit=True):
    """The rows as a run of an audited night (results/own-clients-<date>/AUDIT.md, the publication gate), built."""
    with tempfile.TemporaryDirectory() as root:
        os.makedirs(os.path.join(root, NIGHT))
        if audit:
            write(os.path.join(root, NIGHT, "AUDIT.md"), B.AUDIT_FIRST_LINE + "\nfixture\n")
        write(os.path.join(root, NIGHT, "CX6.jsonl"), "".join(json.dumps(r) + "\n" for r in rows))
        with mock.patch.object(B, "ROOT", root):
            return build(NIGHT + "/CX6.jsonl", model)


class CodexNight(Owner):
    """The review's end-to-end replay (end_to_end.py): the real probe and builder, a stand-in Codex whose session file
    each variant writes; at 150 s the stand-in's answer comes from gpt-6-astra (except `matching-evidence`).
    VERSION is what its `--version` prints; `console` keeps what the probe printed to the console log."""

    VERSION = "codex-cli 0.171.0"
    PRIVATE = ("19.28.3746", "<model unavailable in fixture workspace>", "sk-" + "t345syntheticCanary1234567890",
               "/Volumes/FixtureData/test-campaign/" + "codex" + "-cli", "<unavailable in ~/.codex/" + "auth" + ".json>", "Gpt-Upper")

    def run_case(self, variant):
        base = self.client_home()
        state = os.path.join(base, "codex-cli")
        write(os.path.join(state, "auth.json"), "{}", 0o600)
        clock, sessions = FakeClock(), {}

        def append(sid, events):
            path = os.path.join(state, "sessions", "2099", "01", "01", f"rollout-2099-01-01T00-00-00-{sid}.jsonl")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a") as f:
                f.write("".join(json.dumps(e) + "\n" for e in events))

        def ev(kind, turn, **kv):
            payload = dict(type=kind, **kv)
            if turn:
                payload["turn_id"] = turn
            return {"type": "event_msg", "payload": payload}

        def ctx(turn, model=MODEL):
            return {"type": "turn_context", "payload": {"turn_id": turn, "model": model}}

        def standin(argv, env, cwd, stdin, timeout):
            if "--version" in argv:
                return 0, self.VERSION, ""
            if "status" in argv:
                return 0, "Logged in using ChatGPT", ""
            new = "resume" not in argv
            sid = str(uuid.uuid4()) if new else argv[argv.index("resume") + 1]
            stdin.read()
            now = clock.now()
            if new:
                sessions[sid] = {"at": now, "n": len(sessions)}
            s = sessions[sid]
            age = round(now - s["at"])
            clock.t += 1
            changed = s["n"] >= 2 and not new and age == 150
            turn = str(uuid.uuid4())
            if new:
                s["prime_turn"] = turn
            astra = "gpt-6-astra"
            cases = {
                "old-context-after-complete": [ev("task_started", turn), ev("task_complete", turn), ctx(s["prime_turn"])],
                "context-after-reroute": [ev("task_started", turn), ctx(turn),
                                          ev("model_reroute", turn, from_model=MODEL, to_model=astra), ctx(turn),
                                          ev("task_complete", turn)],
                "explicit-reroute": [ev("task_started", turn), ctx(turn),
                                     ev("model_reroute", turn, from_model=MODEL, to_model=astra), ev("task_complete", turn)],
                # Codex's own ModelRerouteEvent has no turn id (from_model, to_model, reason).
                "reroute-without-id": [ev("task_started", turn), ctx(turn),
                                       ev("model_reroute", None, from_model=MODEL, to_model=astra),
                                       ev("task_complete", turn)],
                "other-model": [ev("task_started", turn), ctx(turn, astra), ev("task_complete", turn)],
                "two-turns": [ev("task_started", turn), ctx(turn), ev("task_complete", turn),
                              ev("task_started", turn + "b"), ctx(turn + "b"), ev("task_complete", turn + "b")],
                "no-model": [ev("task_started", turn), ev("task_complete", turn)],
                "complete-only": [ev("task_complete", turn)],
                "unchanged-rollout": [],
            }
            roll = cases[variant] if changed and variant in cases else \
                [ev("task_started", turn), ctx(turn), ev("task_complete", turn)]
            # The sixth review's run-level cases: the measured turn's own evidence is Luna, but the session file names
            # Astra elsewhere: in a record of no turn, before the saved offset after a rewrite, or in another session.
            if changed and variant == "astra-record-elsewhere":
                roll.insert(1, {"type": "event_msg", "payload": {"type": "token_count", "info": {"model": astra}}})
            if changed and variant == "rewrite-before-offset":
                path = os.path.join(state, "sessions", "2099", "01", "01", f"rollout-2099-01-01T00-00-00-{sid}.jsonl")
                with open(path) as f:
                    old = f.read()
                with open(path, "w") as f:
                    f.write(json.dumps(ev("model_reroute", None, from_model=MODEL, to_model=astra)) + "\n" + old)
            if new and s["n"] == 0 and variant == "astra-in-the-baseline":
                roll = [ev("task_started", turn), ctx(turn, astra), ev("task_complete", turn)]
            if new and s["n"] == 0 and variant == "private-strings":
                # The seventh review's fixtures (calendar-fixtures.log:2, path-test.log): model fields holding a
                # version, a diagnostic, a key-shaped value and paths, in a record of the never-checked baseline.
                roll = roll + [{"type": "diagnostic", "payload": {"m": [{"model": m} for m in self.PRIVATE]}}]
            append(sid, roll)
            total = (18000 if s["n"] == 0 else 25000) if new else 50020
            cached = 0 if new and s["n"] == 0 else (18000 if new else 43000)
            events = [{"type": "thread.started", "thread_id": sid}, {"type": "turn.started"},
                      {"type": "item.completed", "item": {"type": "agent_message", "id": "m", "text": "OK"}},
                      {"type": "turn.completed", "usage": {"input_tokens": total, "cached_input_tokens": cached,
                                                           "cache_write_input_tokens": total - cached, "output_tokens": 5}}]
            return 0, "".join(json.dumps(x) + "\n" for x in events), ""
        out = os.path.join(self.repo, "results", variant)
        console = io.StringIO()
        with mock.patch.object(C, "_run", side_effect=standin), mock.patch.object(probe, "Clock", return_value=clock), \
                redirect_stdout(io.StringIO()), redirect_stderr(console):
            probe.main(["--harness", "codex", "--model", MODEL, "--label", "CX6", "--ages", "2.5m", "--words", "20",
                        "--replicas", "1", "--out", out])
        self.console = console.getvalue()
        path = os.path.join(out, "CX6.jsonl")
        with open(path) as f:
            text = f.read()
        events = [json.loads(x) for x in text.splitlines()]
        row = next(e for e in events if e["event"] in ("check", "check-invalid") and e["age"] == "2.5m")
        return path, text, events, row


class FailingCheckClient(FakeClient):
    """FakeClient whose checks of the sessions in `fail` (handle -> an exception to raise) fail after being sent (the
    request counted), and whose primings whose prompt holds a key of `refuse` (-> an exception, how many times) fail."""

    def __init__(self, clock, ttl, fail=None, refuse=None, **kw):
        super().__init__(clock, ttl, **kw)
        self.failing, self.refuse, self.prompts = dict(fail or {}), dict(refuse or {}), []

    def start(self, prompt):
        self.prompts.append(prompt)
        for key, (exc, times) in list(self.refuse.items()):
            if key in prompt and times:
                self.refuse[key] = (exc, times - 1)
                self.requests += 1
                self.clock.t += self.took
                raise exc
        return super().start(prompt)

    def resume(self, handle, prompt):
        if handle in self.failing:
            self.requests += 1
            self.resumes.append(handle)
            self.clock.t += self.took
            raise self.failing[handle]
        return super().resume(handle, prompt)
