#!/usr/bin/env python3
"""The clients that harness/probe.py and harness/client_limits.py drive: one class per client, with the same parts,
so the loops know no client by name (docs/own-clients.md, sections 1 and 5).

    harness       the --harness value
    client_id     the client's id in observed.json
    cumulative    the client reports a session's running total, so a check is the difference to its priming
    environment() the allow-list and the state folder's variables: nothing else of the caller's shell
    version()     `<client> --version`
    command()     the argument list of one invocation (a new session, or one resumed)
    parse()       a pure function of what the client printed: a Usage, or Refused / ClientError
    preflight()   the state folder's own settings checked against the route (Codex: the provider its config selects)
    allowed_link() the links a client itself makes in its state folder that may leave it (Codex's two helpers)
    answered_model() the model that answered, where the output leaves it out (Codex: its session file, bound to the
                  invocation's one new turn by its id, and only when it is the requested model)

Every client process runs under sandbox-exec on macOS (confine): no file write under the owner's home folder except
in its state folder, its throwaway HOME and its temporary folder.

Usage: total (input tokens of the request, cached or not), cached (read from the cache), write (written to it, where
the client reports it), calls (model requests the turn made; a check counts only when it is 1), model, and
write_5m / write_1h where the client says which lifetime it wrote (Claude Code).

Nothing here sends a request by itself: Session runs a command, and only harness/probe.py and harness/client_limits.py
make Sessions.
"""
import glob
import json
import os
import re
import subprocess
import sys
import unicodedata  # noqa: F401  (with dataclass, a name of this module, for its readers)
import uuid
from dataclasses import dataclass  # noqa: F401

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ports  # noqa: E402  (no client process connects to 8317 or 8787: sandbox_rules)
from clients_answers import (CODEX_MODEL_KEYS, CODEX_MODEL_RECORDS, CODEX_TURN_EVENTS, ClientError,  # noqa: E402
                             DATE_SUFFIX, DEVIN_EFFORT, DEVIN_RATE_LIMIT, ERROR_KINDS, INPUT_TOO_LONG, LOGIN_FAILURE,
                             MODEL_ISSUES, PLAN_LIMIT, QUOTA, Refused, Usage, classify, codex_answer, codex_mark,
                             codex_models, codex_records, error_kind, json_lines, rate_reset, reset_wait, same_model)
from clients_isolation import (ALLOW, CLOUD_PART, CLOUD_SYNC, CONTROLS, DEVIN_FIELDS, DEVIN_LABELLED,  # noqa: E402
                               DEVIN_LOGGED_IN, DEVIN_REFUSED, DEVIN_SECRET_LABEL, DEVIN_SECTIONS, EMAIL, ESCAPES,
                               EVERYDAY, HOME_PATH, LOGIN_NAMES, MODEL_TEXT, OPAQUE, Redactor, SECRET_NAME, TOKEN_FILE,
                               TOKEN_PREFIX, TOKEN_SHAPE, _run, ancestors, check_folder, check_private, everyday_folder,
                               folded, in_cloud_sync, in_git_checkout, inside, links_out, login_files, login_ok,
                               model_text, read_token, same_folder, strip_controls, throwaway_home, throwaway_tmp,
                               within, write_private)

OK_PROMPT = "Reply with OK only. Do not use any tools."


class Client:
    harness = client_id = binary = None
    own = True                # a client its route's vendor ships (driven apart from everyday use)
    isolated = True           # driven with a state folder of its own and the short environment
    cumulative = False
    prompt_mode = "file"      # stdin: the prompt file on stdin; file: its path on the command line; arg: its text
    settable = ()             # variables a run may set for the client (recorded in the run's start event)
    passthrough = ()          # variables passed from the caller's environment as they are (a key, never logged)
    defaults = ()             # the client's everyday folders under the home folder: never a state folder
    retries_note = None       # what is known of the client's own retries (recorded in the run's start event)

    def __init__(self, model, effort="low", settings=None):
        self.model, self.effort = model, effort
        self.settings = dict(settings or {})
        bad = sorted(set(self.settings) - set(self.settable))
        if bad:
            raise SystemExit(f"{self.client_id}: a run may not set {', '.join(bad)} (allowed: {', '.join(self.settable) or 'none'})")

    def effective_effort(self):
        """The reasoning level the client is actually asked for (recorded in the run's start event)."""
        return self.effort

    def run_info(self):
        """What the run records about how the client was driven, beyond its settings (None: nothing)."""
        return None

    # --- the state folder and the environment -------------------------------------------------------------------
    def home_vars(self, home):
        return {}

    def run_vars(self):
        return {}

    def environment(self, home, base=None):
        base = os.environ if base is None else base
        env = {k: base[k] for k in ALLOW if k in base}
        env["HOME"] = throwaway_home(home)
        env["TMPDIR"] = throwaway_tmp(home)
        env.update(self.home_vars(home))
        env.update(self.run_vars())
        env.update(self.settings)
        for k in self.passthrough:
            if base.get(k):
                env[k] = base[k]
        return env

    def login_command(self):
        """A command that exits 0 when the state folder is logged in (None: checked otherwise)."""
        return None

    def preflight(self, state):
        """Raise SystemExit when the state folder would send the runs elsewhere than the route (Codex's config)."""

    # The login file the client's own login writes in its state folder (relative), or None. `login_evidence` finds it.
    login_file = None

    def login_evidence(self, state):
        """The client's login file in its state folder, a regular non-empty file not a link; None when there is none.
        (Devin: any credentials.toml or auth.json under the folder; the others: their one file.)"""
        found = [os.path.join(state, self.login_file)] if self.login_file else \
            [f for f in login_files(state) if os.path.basename(f) in ("credentials.toml", "auth.json")]
        for f in found:
            if os.path.isfile(f) and not os.path.islink(f) and os.path.getsize(f) > 0:
                return f
        return None

    # The login is checked by its file too before every run (Claude: its status alone can be answered by a login
    # kept elsewhere, the everyday one in the Keychain).
    needs_login_file = False

    # macOS: a client that would store into the Keychain by itself (Claude Code). no_keychain: every process of it runs
    # under the Keychain barrier (confine), checked by a probe first, and never unconfined.
    no_keychain = False

    def allowed_link(self, rel, target, env=None):
        """Whether a link the client itself makes in its state folder may leave it (none but Codex's helpers)."""
        return False

    def allowed_link_for(self, env=None):
        return lambda rel, target: self.allowed_link(rel, target, env)

    def answered_model(self, state, handle, after=None):
        """(model, issue, evidence): the model that answered, where the client's output leaves it out but its state
        folder has it (Codex), bound to this invocation (`after`: turn_mark before it). The others: nothing to add."""
        return None, None, None

    def turn_mark(self, state, handle):
        """What the session's record holds before an invocation (Codex: its file, size and turn ids), or None."""
        return None

    def other_models(self, state, handle):
        """(names, unreadable): the models other than the requested one that the session's whole record names, and
        whether it could not all be read (Codex); None where the client keeps no such record (the run-level check
        does not apply). The names are the record's own text: harness/probe.py never writes them to a public file."""
        return None

    def version_command(self):
        return [self.binary, "--version"]

    def version(self, env, run=None, writable=None):
        run = run or _run
        if writable is None:
            refuse_unconfined(self)
        argv = self.version_command() if writable is None else confine(self.version_command(), env, writable,
                                                                        no_keychain=self.no_keychain)
        redact = Redactor(env, [env.get("HOME"), env.get("TMPDIR"), *(writable or ()), os.path.expanduser("~")])
        try:
            code, out, err = run(argv, env=env, cwd=None, stdin=None, timeout=60)
        except subprocess.TimeoutExpired:
            raise ClientError(f"{self.binary} --version did not answer within 60 s", kind="timeout") from None
        except OSError as e:
            raise ClientError(f"{self.binary} --version could not be run ({type(e).__name__})", kind="spawn") from None
        line = (out or err).strip().splitlines()
        if code or not line:
            # What the client printed is redacted whole, then clipped (never clipped first: a clipped key escapes its
            # redaction); it reaches only the console log.
            raise ClientError(f"{self.binary} --version failed: {redact(err or out)[-300:]}", kind="exit-nonzero")
        # What the client printed, redacted whole, then clipped: for the run's console log and its private record
        # only (harness/probe.py). No public result carries a client version.
        return redact((out or err).strip())[:300]

    # --- one invocation -----------------------------------------------------------------------------------------
    def new_session(self):
        """The session id a new session is given on its command line, or None where the client names it."""
        return None

    def files(self, io, tag, session):
        """Files the invocation writes that parse() reads: name -> (path or glob, keep afterwards)."""
        return {}

    def command(self, prompt_file, resume=None, session=None, files=None):
        raise NotImplementedError

    def parse(self, stdout, stderr, code, files, expect=None):
        """`expect`: {"prompt": the text sent, "session": the session resumed or None}, where the output can be tied
        to them."""
        raise NotImplementedError

    def shown(self, argv, prompt_file, files=None):
        """The command as recorded in a run's start event: the prompt, the files and the session ids by name."""
        names = {prompt_file: "<prompt>"}
        for name, (path, _) in (files or {}).items():
            names[path] = f"<{name}>"
        return [names.get(a, a) for a in argv]


class Claude(Client):
    """Claude Code, on a Claude subscription (claude-subscription), through a token of `claude setup-token` (the
    owner's decision of 2026-11-29): the owner makes it with his everyday Claude Code and saves it, the token alone, as
    <state folder>/oauth-token (mode 600). Every process gets it as CLAUDE_CODE_OAUTH_TOKEN, which Claude Code reads
    and never stores, with CLAUDE_CONFIG_DIR the state folder and the throwaway HOME. No `claude auth login` is run.

    Why not its own login: on macOS its credential store is "keychain with plaintext fallback", fixed in the build
    (2.1.330 to 2.1.332: no variable or setting selects the file alone). Every write of a login (a login, a token
    refresh) runs `security -i add-generic-password` on the default keychain first; under the throwaway HOME there is
    none, macOS shows "Keychain Not Found" with "Reset To Defaults" (it would replace the owner's login keychain), and
    the 2-second timeout counts as transient, so nothing is written at all. Hence no_keychain too: on macOS every
    process of it runs where it cannot execute `security` (confine)."""
    harness, client_id, binary = "claude", "claude-code", "claude"
    login_file, needs_login_file = TOKEN_FILE, True
    no_keychain = True
    prompt_mode = "stdin"
    settable = ("CLAUDE_CODE_PROMPT_CACHE_TTL",)
    defaults = ("~/.claude", "~/.claude.json")

    def home_vars(self, home):
        token = read_token(home)
        return {"CLAUDE_CONFIG_DIR": home, **({"CLAUDE_CODE_OAUTH_TOKEN": token} if token else {})}

    def run_vars(self):
        # Claude Code retries a failed request up to ten times by itself (design, 1.1), unseen by the harness: a check
        # could then be a re-send. CLAUDE_CODE_MAX_RETRIES=0 switches that off (the variable is in the 2.1.330 binary;
        # whether it is honoured is shown only by a failure, so every run records it and the retries note).
        return {"DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_MAX_RETRIES": "0"}

    retries_note = ("internal retries switched off with CLAUDE_CODE_MAX_RETRIES=0 (found in the client's binary, not "
                    "verified by a failure): a check may hide a retry if the client does not honour it")

    def login_command(self):
        return ["claude", "auth", "status", "--json"]

    def new_session(self):
        return str(uuid.uuid4())

    def command(self, prompt_file, resume=None, session=None, files=None):
        # Never --bare (it reads no login), never --no-session-persistence (the session could not be resumed). No MCP
        # server at all (--strict-mcp-config without --mcp-config); nobody answers a permission prompt.
        return ["claude", "-p", "--output-format", "json", "--model", self.model, "--effort", self.effort,
                *(["--resume", resume] if resume else ["--session-id", session]),
                "--strict-mcp-config", "--disable-slash-commands", "--permission-prompts", "none"]

    def parse(self, stdout, stderr, code, files, expect=None):
        result = None
        for d in json_lines(stdout):
            if d.get("type") == "result" or "usage" in d:
                result = d
        if result is None:
            try:
                result = json.loads(stdout)
            except ValueError:
                raise classify((stdout or "") + "\n" + (stderr or ""))
        if result.get("is_error") or code:
            raise classify(f"{result.get('subtype') or ''}: {result.get('result') or ''}\n{stderr or ''}")
        u = result.get("usage") or {}
        if not u:
            raise ClientError("no usage in the result", kind="no-usage")
        read, created = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        made = u.get("cache_creation") or {}
        models = list((result.get("modelUsage") or {}).keys())
        turns = result.get("num_turns")
        calls = 1 if turns == 1 and len(models) == 1 else max(turns or 0, len(models), 2)
        return Usage(total=(u.get("input_tokens") or 0) + read + created, cached=read, write=created, calls=calls,
                     model=models[0] if len(models) == 1 else None,
                     write_5m=made.get("ephemeral_5m_input_tokens"), write_1h=made.get("ephemeral_1h_input_tokens"),
                     handle=result.get("session_id"))


# The item types of a Codex turn that are not a tool call: a turn with any other item made more than one request.
CODEX_TEXT_ITEMS = {"agent_message", "reasoning"}
# Codex refuses a message above MAX_USER_INPUT_TEXT_CHARS (1,048,576 characters) before it sends anything.
CODEX_CAP = re.compile(r"1,?048,?576|(?:maximum|max) (?:input |message )?(?:length|size).{0,40}characters", re.I)


class Codex(Client):
    """OpenAI's Codex CLI, on a ChatGPT plan (codex-subscription)."""
    harness, client_id, binary = "codex", "codex-cli", "codex"
    login_file = "auth.json"
    cumulative = True  # `codex exec resume --json` reports the thread's running total, not the last turn
    prompt_mode = "stdin"
    defaults = ("~/.codex",)

    def home_vars(self, home):
        return {"CODEX_HOME": home}

    # The ChatGPT plan's route is Codex's built-in provider `openai` with the ChatGPT login: forced on every command
    # line (`-c model_provider="openai"`, Codex's documented `-c key=value` override of config.toml), and a state
    # folder whose config.toml selects anything else is refused before any run (preflight).
    PROVIDER = "openai"
    # config.toml keys that could send a run elsewhere: a provider, a profile (its model_provider would win over the
    # command line's), provider definitions, other base URLs.
    ROUTE_KEYS = ("model_provider", "profile", "profiles", "model_providers", "chatgpt_base_url", "openai_base_url")
    # The helpers Codex links into CODEX_HOME at every start (arg0 dispatch): both point to the codex executable.
    HELPER_LINK = re.compile(r"^tmp/arg0(?:-macos)?/codex-arg0[A-Za-z0-9]{6}/(?:apply_patch|applypatch)$")

    def _config(self):
        # The login is a file in the state folder; never the Keychain, where the everyday login may be.
        return ["-c", 'cli_auth_credentials_store="file"', "-c", f'model_provider="{self.PROVIDER}"',
                "-c", f'model_reasoning_effort="{self.effort}"']

    def login_command(self):
        return ["codex", "login", "status", "-c", 'cli_auth_credentials_store="file"',
                "-c", f'model_provider="{self.PROVIDER}"']

    def preflight(self, state):
        path = os.path.join(state, "config.toml")
        if not os.path.lexists(path):
            return
        import tomllib
        try:
            with open(path, "rb") as f:
                cfg = tomllib.load(f)
        except (OSError, ValueError) as e:
            raise SystemExit(f"codex-cli: <client-home>/codex-cli/config.toml cannot be read ({type(e).__name__}): "
                             "refused (the route must be the ChatGPT plan's)")
        bad = [k for k in self.ROUTE_KEYS if k in cfg and not (k == "model_provider" and cfg[k] == self.PROVIDER)]
        if bad:
            raise SystemExit(f"codex-cli: <client-home>/codex-cli/config.toml sets {', '.join(bad)}: a run could go to "
                             f"another provider than `{self.PROVIDER}` (the ChatGPT plan): remove them")

    def allowed_link(self, rel, target, env=None):
        import shutil
        exe = shutil.which("codex", path=(env or os.environ).get("PATH"))
        return bool(self.HELPER_LINK.match(rel)) and bool(exe) and target == os.path.realpath(exe)

    def rollout(self, state, handle):
        if not state or not handle or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", str(handle)):
            return None
        found = sorted(glob.glob(os.path.join(state, "sessions", "*", "*", "*", f"rollout-*-{handle}.jsonl")))
        return found[-1] if found else None

    def turn_mark(self, state, handle):
        # A new session (no handle yet): its file is all this invocation's.
        return codex_mark(self.rollout(state, handle) if handle else None)

    def answered_model(self, state, handle, after=None):
        """From the thread's session file in CODEX_HOME/sessions (`codex exec --json` prints no model): the model of
        the one turn this invocation added, bound to it by its turn id, and only when it is the requested model (see
        codex_answer; `after` is turn_mark before the invocation). Only that one string is read out; the file stays in
        the state folder."""
        return codex_answer(self.rollout(state, handle), after, self.model)

    def other_models(self, state, handle):
        """Every model but the requested one that the thread's session file names anywhere, read whole (codex_models),
        and whether it was unreadable (no file at all counts as unreadable)."""
        path = self.rollout(state, handle)
        if not path:
            return set(), True
        names, unreadable = codex_models(path)
        return {m for m in names if m != self.model}, unreadable

    def command(self, prompt_file, resume=None, session=None, files=None):
        base = ["--json", "--skip-git-repo-check", "-m", self.model, *self._config()]
        if resume:
            return ["codex", "exec", "resume", resume, *base, "-"]
        return ["codex", "exec", *base, "-s", "read-only", "-"]

    def parse(self, stdout, stderr, code, files, expect=None):
        tid, usage, tools, failure, turns = None, None, set(), None, 0
        for d in json_lines(stdout):
            t = d.get("type")
            if t == "thread.started":
                tid = d.get("thread_id")
            elif t == "turn.completed":
                usage = d.get("usage")
                turns += 1
            elif t in ("error", "turn.failed"):
                e = d.get("error")
                failure = (failure or "") + " " + str((e or {}).get("message") if isinstance(e, dict) else d.get("message") or e)
            elif t and t.startswith("item.") and isinstance(d.get("item"), dict):
                item = d["item"]
                if item.get("type") not in CODEX_TEXT_ITEMS:
                    tools.add(item.get("id") or len(tools))
        text = (failure or "") + "\n" + (stderr or "")
        # A failure is a failure, whatever usage came with it: a non-zero exit, an error or a failed turn.
        if usage is None or code or failure:
            if CODEX_CAP.search(text):
                raise Refused("client-cap", text.strip())
            raise classify(text if text.strip() else (stdout or f"exit {code}"))
        if expect and expect.get("session") and tid and tid != expect["session"]:
            raise ClientError(f"the output is of thread {tid}, not of the resumed one", kind="wrong-turn")
        # One model request: one completed turn and no tool item in it.
        return Usage(total=usage.get("input_tokens", 0), cached=usage.get("cached_input_tokens", 0),
                     write=usage.get("cache_write_input_tokens", 0), calls=turns + len(tools), handle=tid)


class Devin(Client):
    """The Devin CLI, on a Devin subscription (devin). The export (ATIF) is the record: -p has no JSON output."""
    harness, client_id, binary = "devin", "devin-cli", "devin"

    def effective_effort(self):
        # The model id carries the level (nemotron-3-5-super-none, swe-2-medium); --effort is not passed to Devin.
        level = DEVIN_EFFORT.search(self.model)
        return level.group(1) if level else None

    defaults = ("~/.devin", "~/.config", "~/.local/share", "~/.local/state", "~/.cache")

    # M-2 of the parity design: in-process (no shared daemon) and the client's cache keepalive off; the run records
    # both. `daemon=True` (pair DV-5 only) leaves both as the client has them, and says so.
    daemon = False

    def home_vars(self, home):
        return {"XDG_CONFIG_HOME": os.path.join(home, "config"), "XDG_DATA_HOME": os.path.join(home, "data"),
                "XDG_STATE_HOME": os.path.join(home, "state"), "XDG_CACHE_HOME": os.path.join(home, "cache"),
                "DEVIN_SESSIONS_DIR": os.path.join(home, "sessions")}

    def run_vars(self):
        return {} if self.daemon else {"DEVIN_CACHE_KEEPALIVE_MAX_PINGS": "0"}

    def run_info(self):
        return {"process_model": "client default (daemon)" if self.daemon else "in-process",
                "keepalive_max_pings": "client default" if self.daemon else 0}

    def _process(self):
        return [] if self.daemon else ["--process-model", "in-process"]

    def login_command(self):
        return ["devin", "auth", "--process-model", "in-process", "status"]

    def files(self, io, tag, session):
        return {"export": (os.path.join(io, f"export-{tag}.json"), False)}

    def command(self, prompt_file, resume=None, session=None, files=None):
        # in-process: a sample is a process that ends, never a shared background daemon that could touch its cache.
        # The model id carries the reasoning level (claude-opus-5-5-low); a resumed session keeps its model.
        return ["devin", *self._process(), *(["-r", resume] if resume else ["--model", self.model]),
                "--prompt-file", prompt_file, "-p", "--respect-workspace-trust", "false",
                "--export", (files or {})["export"][0]]

    def parse(self, stdout, stderr, code, files, expect=None):
        raw = files.get("export")
        if code or not raw:
            # A failed invocation is a failure even when an export is there: it may be the priming's, unchanged.
            raise classify(f"exit {code}{'' if raw else ', no export'}: {stderr or ''}\n{stdout or ''}")
        d = json.loads(raw)
        steps = d.get("steps") or []
        last_user = max((i for i, s in enumerate(steps) if s.get("source") == "user"), default=-1)
        if expect:
            # The turn must be this invocation's: the session resumed, and the last user step the prompt just sent.
            if expect.get("session") and d.get("session_id") != expect["session"]:
                raise ClientError(f"the export is of session {d.get('session_id')}, not of the resumed one",
                                  kind="wrong-turn")
            said = steps[last_user].get("message") if last_user >= 0 else None
            said = said if isinstance(said, str) else json.dumps(said)
            if (expect.get("prompt") or "").strip()[:200] not in (said or ""):
                raise ClientError("the export's last user step is not the prompt just sent: no new turn", kind="wrong-turn")
        turn = [s for s in steps[last_user + 1:] if s.get("metrics")]
        if not turn:
            raise classify(f"no step with metrics in the export (exit {code}): {stderr or ''}\n{stdout or ''}")
        m = turn[-1]["metrics"]
        return Usage(total=m.get("prompt_tokens", 0), cached=m.get("cached_tokens", 0),
                     write=(m.get("extra") or {}).get("cache_creation_input_tokens", 0), calls=len(turn),
                     model=turn[-1].get("model_name"), handle=d.get("session_id"))


class Muse(Client):
    """Meta's Muse Code, on the Muse Code subscription key (meta-subscription). The key comes in META_API_KEY."""
    harness, client_id, binary = "muse", "muse-code", "muse"
    passthrough = ("META_API_KEY",)
    defaults = ("~/.muse", "~/.config", "~/.local/share", "~/.local/state", "~/.cache")

    def home_vars(self, home):
        return {"XDG_CONFIG_HOME": os.path.join(home, "config"), "XDG_DATA_HOME": os.path.join(home, "data"),
                "XDG_STATE_HOME": os.path.join(home, "state"), "XDG_CACHE_HOME": os.path.join(home, "cache")}

    def run_vars(self):
        return {"MUSE_NO_AUTO_UPDATE": "1"}

    def new_session(self):
        return str(uuid.uuid4())

    def command(self, prompt_file, resume=None, session=None, files=None):
        # A session id that exists is continued: the check names its priming's id.
        return ["muse", "exec", "--json", "--model", self.model, "--reasoning-effort", self.effort,
                "--session-id", resume or session, "--prompt-file", prompt_file]

    def parse(self, stdout, stderr, code, files, expect=None):
        u, failure, other, usages, runs = None, [], [], [], 0
        for d in json_lines(stdout):
            kind = str(d.get("payload_type") or d.get("type") or "")
            if kind == "run.started":
                runs += 1
            elif kind == "run.usage":
                u = d.get("payload") or {}
                usages.append(u)
            elif "error" in kind or "fail" in kind:
                failure.append(json.dumps(d.get("payload") or d))
            elif "usage" in kind:
                other.append(json.dumps(d)[:400])
        if failure or code:
            # A failure is a failure, whatever usage came with it.
            raise classify("\n".join(failure) + "\n" + (stderr or "") + (f"\nexit {code}" if code else ""))
        if u is None:
            # No run.usage line is no reading, never zero (Muse leaves it out when it cannot count a run). An event
            # that looks like usage is kept (redacted by the Session) so that the fixture can be corrected.
            raise ClientError("no run.usage line" + (f"; usage-like events: {' | '.join(other[:2])}" if other else ""),
                              kind="no-usage")
        # Every run in the output counts: two runs (two run.started, or two run.usage) are at least two calls, never
        # the last run's figures alone.
        # A count is what Muse said: an explicit 0 is no call, an absent or non-integer count is unknown (None), and
        # neither is ever promoted to one; a check counts only on an explicit single call (harness/probe.py).
        ms = [m for x in usages for m in (x.get("models") or [])]
        counts = [x.get("calls") for x in usages]
        if not all(isinstance(c, int) and not isinstance(c, bool) and c >= 0 for c in counts):
            calls = None
        else:
            calls = sum(counts)
            if runs > 1 or len(usages) > 1:
                calls = max(calls, runs, len(usages))
        names = {m.get("model") for m in ms}
        return Usage(total=sum(m.get("input_tokens", 0) for m in ms), cached=sum(m.get("cached_tokens", 0) for m in ms),
                     write=None, calls=calls, model=ms[0].get("model") if len(names) == 1 and ms else None)


CLIENTS = {c.harness: c for c in (Claude, Codex, Devin, Muse)}


def prepare_home(what, state, base, root, user_home, allowed=None):
    """The client's throwaway HOME (throwaway_home), made when missing (mode 700): under <client-home>, never a link out
    of it, outside the repository, every Git checkout, every everyday folder and every synced folder, private (700),
    holding no link that leaves it."""
    home = throwaway_home(state)
    for kind, folder in (("HOME", home), ("TMPDIR", throwaway_tmp(state))):
        rel = f"<client-home>/{os.path.basename(os.path.dirname(folder))}/{os.path.basename(state)}"
        if os.path.islink(folder) or os.path.islink(os.path.dirname(folder)) or \
                (os.path.lexists(folder) and not os.path.isdir(folder)):
            raise SystemExit(f"{what}: its {kind} {rel} is not under <client-home> (a link out of it, or not a folder): "
                             "refused")
        check_folder(f"{what}: its {kind}", folder, root, user_home)  # before anything is made
        for d in (os.path.dirname(folder), folder):
            if not os.path.isdir(d):
                os.mkdir(d, 0o700)
                os.chmod(d, 0o700)
        real, real_base = os.path.realpath(folder), os.path.realpath(base)
        if not inside(real, real_base) or real == real_base:
            raise SystemExit(f"{what}: its {kind} {rel} is not under <client-home> (a link out of it): refused")
        check_folder(f"{what}: its {kind}", folder, root, user_home)  # and again, made: as it resolves now
        check_private(f"{what}: {os.path.dirname(rel)}", os.path.dirname(folder))
        check_private(f"{what}: its {kind} {rel}", folder)
        out = links_out(folder, allowed)
        if out:
            raise SystemExit(f"{what}: its {kind} holds links that leave it: {', '.join(out[:5])}")
    return home


def state_folder(client, base, root, user_home=None, env=None, run=None, check_login=True):
    """The client's state folder, `<base>/<client id>` made absolute, or SystemExit. It must exist, lie outside the
    repository, every Git checkout, every everyday folder and every synced folder, be private (700, as <client-home>
    is), hold no symbolic link that leaves it but the ones the client itself makes (Client.allowed_link), keep its
    login file at mode 600, pass the client's own preflight (Codex: the provider its config selects), and be logged in
    with the login the route needs (its status output read, not only its exit code)."""
    if not base:
        raise SystemExit(f"{client.client_id}: --client-home (or GROUNDTRUTH_CLIENT_HOME) is required for an own client")
    user_home = os.path.realpath(user_home or os.path.expanduser("~"))
    name = client.client_id
    lexical = os.path.abspath(os.path.join(base, name))
    home = os.path.realpath(lexical)
    if not os.path.isdir(home):
        raise SystemExit(f"{client.client_id}: its state folder <client-home>/{name} does not exist: "
                         "create it and log the client in there first (docs/own-clients-RUN.md)")
    check_folder(f"{client.client_id}: <client-home>", base, root, user_home)
    check_private(f"{client.client_id}: <client-home>", os.path.abspath(base))
    check_folder(f"{client.client_id}: the state folder", home, root, user_home)
    check_private(f"{client.client_id}: the state folder <client-home>/{name}", lexical)
    allowed = client.allowed_link_for(env)
    out = links_out(home, allowed)
    if out:
        raise SystemExit(f"{client.client_id}: the state folder holds links that leave it: {', '.join(out[:5])}")
    for f in login_files(home):
        check_private(f"{client.client_id}: the login file <client-home>/{name}/{os.path.relpath(f, home)}", f, 0o600)
    client.preflight(home)
    prepare_home(f"{client.client_id}", home, base, root, user_home)
    if check_login:
        if client.needs_login_file and not client.login_evidence(home):
            raise SystemExit(f"{client.client_id}: refused: no login file in its state folder (<client-home>/{name}/"
                             f"{client.login_file}, non-empty): its status could be answered by a login kept elsewhere")
        why = login_status(client, home, env, run)
        if why:
            raise SystemExit(f"{client.client_id}: refused: {why}")
        for k in client.passthrough:
            if not (env if env is not None else os.environ).get(k):
                raise SystemExit(f"{client.client_id}: {k} is not set (read it from the Keychain into the environment)")
    return home


def login_status(client, state, env=None, run=None):
    """None when the client's own status command, run in its folders and sandbox, shows the subscription login; else
    why not."""
    cmd = client.login_command()
    if not cmd:
        return None
    e = env if env is not None else client.environment(state)
    try:
        code, o, er = (run or _run)(confine(cmd, e, [state, e.get("HOME"), e.get("TMPDIR")],
                                            no_keychain=client.no_keychain), env=e, cwd=None, stdin=None, timeout=120)
    except subprocess.TimeoutExpired:
        return f"the status command did not answer within 120 s ({' '.join(cmd[:4])})"
    except ValueError:  # bytes that are not text (UnicodeDecodeError): no status can be read from them
        return f"the status command printed bytes that are not text ({' '.join(cmd[:4])})"
    why = login_ok(client, code, o, er)
    return f"{why} ({' '.join(cmd[:4])})" if why else None


# --- the OS-level layer: each client process under sandbox-exec, no write under the home folder but its own folders --

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# The Keychain barrier: no program named `security` may be executed (by path, through PATH, or by a shell). Claude Code
# reaches the Keychain only through that command-line tool (`security find-generic-password`, `security -i` with
# `add-generic-password`, `delete-generic-password`, `show-keychain-info`: the 2.1.332 binary's strings), so under
# the barrier it can neither read nor write a keychain, nor make macOS show a keychain dialog: every attempt fails at
# once with "Operation not permitted".
KEYCHAIN_BARRIER = '(deny process-exec* (regex #"/security$"))'


def sandbox_profile(writable, user_home=None, no_keychain=False):
    """A Seatbelt profile: everything as usual, but no file write under the owner's real home folder except under
    `writable` (the client's state folder, its throwaway HOME, its temporary folder); with `no_keychain`, also the
    Keychain barrier (KEYCHAIN_BARRIER)."""
    user_home = os.path.realpath(user_home or os.path.expanduser("~"))
    paths = sorted({os.path.realpath(w) for w in writable if w})
    for p in [user_home, *paths]:
        if '"' in p or "\\" in p:
            raise SystemExit(f"sandbox: a folder name with a quote or a backslash cannot be confined: {p!r}")
    for p in paths:
        if inside(user_home, p):
            raise SystemExit("sandbox: an allowed folder is the home folder or holds it: refused (it would allow every "
                             "write the profile exists to deny)")
    allow = " ".join(f'(subpath "{p}")' for p in paths)
    return (f'(version 1)(allow default)(deny file-write* (subpath "{user_home}"))'
            + (f"(allow file-write* {allow})" if allow else "") + ports.sandbox_rules()
            + (KEYCHAIN_BARRIER if no_keychain else ""))


_BARRIER_SHOWN = set()


def keychain_barrier_holds(profile, run=None):
    """None when, under `profile`, a stand-in program named `security` (a two-line shell script in a private temporary
    folder, never the real tool) cannot be executed while /usr/bin/true can; else why not. Nothing touches the
    Keychain: the real `security` is never run, with the barrier or without. Remembered per profile."""
    if profile in _BARRIER_SHOWN:
        return None
    if KEYCHAIN_BARRIER not in profile:
        return "its sandbox profile has no Keychain barrier"
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=30,
                                              stdin=subprocess.DEVNULL))
    import shutil
    import tempfile
    folder = tempfile.mkdtemp(prefix="groundtruth-barrier-")
    try:
        stand_in = os.path.join(folder, "security")
        with open(stand_in, "w") as f:
            f.write("#!/bin/sh\necho stand-in-ran\n")
        os.chmod(stand_in, 0o700)
        try:
            control = run([SANDBOX_EXEC, "-p", profile, "/usr/bin/true"])
            barred = run([SANDBOX_EXEC, "-p", profile, stand_in])
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"the Keychain barrier could not be checked ({type(e).__name__})"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if control.returncode != 0:
        return f"the Keychain barrier could not be checked (sandbox-exec exited {control.returncode} for /usr/bin/true)"
    if barred.returncode == 0 or "stand-in-ran" in (barred.stdout or ""):
        return "the sandbox lets it execute a program named `security` (the Keychain barrier does not hold)"
    _BARRIER_SHOWN.add(profile)
    return None


CONFINED = sys.platform == "darwin"  # elsewhere confine() refuses (ports.require_mac); False in tests only


def confine(argv, env, writable, user_home=None, no_keychain=False, probe=None):
    """`argv` under sandbox-exec on macOS (see sandbox_profile); as it is elsewhere (no Keychain there). With
    `no_keychain` (Claude Code), the profile holds the Keychain barrier, and the barrier is first shown to hold
    (keychain_barrier_holds, once per profile): otherwise the client is not started."""
    ports.require_mac(os.path.basename(str(argv[0])) if argv else "a client")   # the harness runs only on macOS
    if not CONFINED:   # the tests' stand-ins only (CONFINED is True on macOS)
        return list(argv)
    if not os.path.exists(SANDBOX_EXEC):
        raise SystemExit(f"{SANDBOX_EXEC} is missing: a client is never run without its write boundary on macOS")
    profile = sandbox_profile(writable, user_home, no_keychain)
    if no_keychain:
        why = (probe or keychain_barrier_holds)(profile)
        if why:
            raise SystemExit(f"refused to start {os.path.basename(str(argv[0]))}: {why}. Under its throwaway HOME it "
                             "could reach the Keychain and make macOS offer to reset the login keychain; nothing was run")
    return [SANDBOX_EXEC, "-p", profile, *argv]


def refuse_unconfined(client):
    """SystemExit when `client` would be started on macOS outside its sandbox while it needs the Keychain barrier."""
    if CONFINED and client.no_keychain:
        raise SystemExit(f"refused to start {client.binary} outside its sandbox on macOS: without the Keychain barrier it "
                         "could reach the Keychain; nothing was run")


class Session:
    """start() and resume() for the loops, from a client's command() and parse(). `io` holds the prompt and export
    files (deleted after each invocation); `work` is the client's working folder and stays empty."""

    def __init__(self, client, env, io, work, run=None, timeout=900, create=True, home=None, keep=None, writable=None):
        self.client, self.env, self.io, self.work = client, env, io, work
        self.run, self.timeout = run or _run, timeout
        # `writable`: the folders the client may write under the owner's home folder (its state folder, its throwaway
        # HOME, its temporary folder); every invocation then runs under sandbox-exec (confine). None: not confined.
        self.writable, self.home = writable, home
        # Every text of the client's that leaves this object (an error, a refusal, a kept output) is redacted.
        self.redact = Redactor(env, [home, home and os.path.dirname(home), io, work, os.path.dirname(io),
                                     (env or {}).get("HOME"), (env or {}).get("TMPDIR"), *(writable or ()),
                                     os.path.expanduser("~")])
        # A private folder for the redacted raw output (smoke runs), or None: checked and made (mode 700) by the
        # caller (harness/probe.py, private_capture_folder); every file in it is written mode 600.
        self.keep, self.count = keep, 0
        if create:
            os.makedirs(io, exist_ok=True)
            os.makedirs(work, exist_ok=True)

    def plan(self, resume=None):
        """The command of one invocation as a start event records it (nothing is run)."""
        tag, session = "x", (None if resume else self.client.new_session())
        files = self.client.files(self.io, tag, session or resume)
        pf = os.path.join(self.io, f"prompt-{tag}.txt")
        argv = self.client.command(pf, resume=resume and "<session>", session=session and "<session>", files=files)
        shown = self.client.shown(argv, pf, files)
        return shown + (["<", "<prompt>"] if self.client.prompt_mode == "stdin" else [])

    def _go(self, prompt, resume=None, timeout=None):
        if self.writable is None:
            refuse_unconfined(self.client)
        eff_timeout = self.timeout if timeout is None else timeout
        tag = uuid.uuid4().hex[:10]
        session = None if resume else self.client.new_session()
        files = self.client.files(self.io, tag, session or resume)
        for path, keep in files.values():
            os.makedirs(os.path.dirname(path), exist_ok=True)
        pf = os.path.join(self.io, f"prompt-{tag}.txt")
        with open(pf, "w") as f:
            f.write(prompt)
        argv = self.client.command(pf, resume=resume, session=session, files=files)
        # The session's turns before this invocation: a model read from its record afterwards must be a newer turn's.
        mark = self.client.turn_mark(self.home, resume)
        if self.client.prompt_mode == "arg":
            argv = [prompt if a == pf else a for a in argv]
        try:
            if self.writable is not None:
                argv = confine(argv, self.env, self.writable, no_keychain=self.client.no_keychain)
            with open(pf) as stdin:
                try:
                    code, out, err = self.run(argv, env=self.env, cwd=self.work,
                                              stdin=stdin if self.client.prompt_mode == "stdin" else None,
                                              timeout=eff_timeout)
                except subprocess.TimeoutExpired:
                    # Never the exception's text: it holds the command line, the sandbox profile and its folders.
                    raise ClientError(f"the client did not answer within {eff_timeout} s", kind="timeout") from None
                except OSError as e:
                    raise ClientError(f"the client could not be run ({type(e).__name__})", kind="spawn") from None
            contents = {}
            for name, (path, keep) in files.items():
                found = sorted(glob.glob(path)) if any(c in path for c in "*?[") else [path]
                for p in found:
                    if os.path.exists(p):
                        with open(p) as f:
                            contents[name] = f.read()
                        if not keep:
                            os.remove(p)
        finally:
            if os.path.exists(pf):
                os.remove(pf)
        self.count += 1
        if self.keep:
            # The minimum to correct a fixture from: what the client printed and wrote, redacted, kept privately.
            for name, text in (("stdout", out), ("stderr", err), *contents.items()):
                write_private(os.path.join(self.keep, f"{self.count:03d}-{'check' if resume else 'start'}-{name}.txt"),
                              self.redact(text))
        expect = {"prompt": prompt, "session": resume}
        try:
            u = self.client.parse(out, err, code, contents, expect=expect)
        except Refused as e:
            # Redacted whole, then clipped: a clipped key would escape its redaction. Its text is for the console log
            # and the limits walk; a public result records only the kind.
            r = Refused(e.kind, self.redact(e.text)[-2000:], reset=e.reset)
            r.code = code  # the client's exit code, kept with a refusal row
            raise r from None
        except ClientError as e:
            r = ClientError(self.redact(str(e))[-1500:], kind=e.kind or ("exit-nonzero" if code else "parse"))
            r.code = code
            raise r from None
        except (ValueError, KeyError, TypeError) as e:
            r = ClientError(self.redact(f"unreadable output ({type(e).__name__}): {e}")[-1500:], kind="parse")
            r.code = code
            raise r from None
        if u.handle is None:
            u.handle = resume or session
        if u.model is None:
            # Only this invocation's own turn: never a model carried over from an earlier one.
            u.model, u.model_issue, u.model_evidence = self.client.answered_model(self.home, u.handle, after=mark)
        if u.model is not None:
            shown = model_text(self.redact(str(u.model)))
            if shown != u.model:
                # A model name a public record cannot hold as it is: no model evidence at all.
                u.model, u.model_issue, u.model_evidence = None, "no-model", None
        return u

    def start(self, prompt, timeout=None):
        u = self._go(prompt, timeout=timeout)
        return u.handle, u

    def resume(self, handle, prompt, timeout=None):
        return self._go(prompt, resume=handle, timeout=timeout)
