"""Arm drivers, usage normalization, model matching, and stderr redaction for cache-parity windows."""
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ports  # noqa: E402
from parity_gateway import sandbox_profile  # noqa: E402
from parity_plan import CHECK, LOGIN_CLIENT, REQUEST_TIMEOUT_S, ROOT, h12  # noqa: E402
from parity_preflight import version_number  # noqa: E402


# --- the arms -------------------------------------------------------------------------------------------------------

class Driver:
    """One arm. Each call is one invocation of the arm's client and returns a dict: ok, calls (model requests),
    usage {input, cache_read}, model_ok, account (a label or hash), transport_ok, limit_headers, limit_sign,
    error_kind; prime() also a `handle` the check resumes."""
    arm = None
    client = None
    time_left = None        # optional fallback cap; Window.call passes per-call timeout instead of mutating this

    def timeout_s(self, most=None, time_left=None):
        """The request's timeout: REQUEST_TIMEOUT_S, capped at the time left before the day's end (a slow
        last answer must not be in flight after 20:30)."""
        most = REQUEST_TIMEOUT_S if most is None else most
        left = self.time_left if time_left is None else time_left
        return most if left is None else max(0.0, min(most, left))

    def baseline(self, sid, timeout=None):
        raise NotImplementedError

    def prime(self, sid, words, timeout=None):
        raise NotImplementedError

    def check(self, sid, primed, timeout=None):
        raise NotImplementedError

    def close(self):
        pass

    def shown(self):
        return {"arm": self.arm, "client": self.client}


class OwnDriver(Driver):
    """The vendor's own client: harness/clients.py's driver in its state folder under <client-home>, a new session per
    sample, resumed once for the check, confined by sandbox-exec. Codex CLI's resume reports the thread's running total:
    the check's own usage is the difference."""
    arm = "own"

    def __init__(self, harness, model, effort, g, env_extra=None, login_checked=False):
        import clients as C
        import probe as P
        self.C, self.P = C, P
        self.client = {"codex": "codex-cli", "claude": "claude-code", "devin": "devin-cli", "muse": "muse-code"}[harness]
        self.harness, self.model = harness, model
        self.c = C.CLIENTS[harness](model, effort)
        # the window ran the client's status once already (handoff.refresh, with the login's lock held): not again
        self.home = C.state_folder(self.c, g, ROOT, check_login=not login_checked)
        self.env = self.c.environment(self.home)
        self.env.update(env_extra or {})
        self.tmp = tempfile.mkdtemp(prefix="groundtruth-parity-")
        writable = [self.home, self.env.get("HOME"), self.env.get("TMPDIR"), self.tmp]
        self.sess = C.Session(self.c, env=self.env, io=os.path.join(self.tmp, "io"), work=os.path.join(self.tmp, "work"),
                              home=self.home, writable=writable)
        self.cumulative = harness == "codex"
        self.writable = writable

    def version(self):
        """The client's version number alone (`<client> --version`, run as the arm runs it), for the window's
        `versions` line; None when it gives none."""
        return version_number(self.c.version(self.env, writable=self.writable))

    def _call(self, text, resume=None, timeout=None):
        base_to = getattr(self.sess, "timeout", REQUEST_TIMEOUT_S)
        call_timeout = self.timeout_s(base_to, time_left=timeout) if (timeout is not None or self.time_left is not None) else None
        try:
            if resume:
                u = _driver_call(self.sess.resume, resume, text, timeout=call_timeout)
                handle = resume
            else:
                handle, u = _driver_call(self.sess.start, text, timeout=call_timeout)
        except self.C.Refused as e:
            return {"ok": False, "error_kind": e.kind, "limit_sign": True}
        except self.C.ClientError as e:
            return {"ok": False, "error_kind": getattr(e, "kind", None) or "error"}
        r = u.record()
        ok_model = bool(u.model) and not u.model_issue and self.C.same_model(u.model, self.model, exact=True)
        # the writes too, and the 5-minute and 1-hour parts where the client reports them (Claude Code): what tells a
        # 1-hour window that the plan went to 5 minutes (overage)
        return {"ok": True, "handle": handle, "calls": r.get("calls"),
                "usage": {"input": r.get("total") or 0, "cache_read": r.get("cached") or 0,
                          "cache_write": r.get("write"), "cache_write_5m": r.get("write_5m"),
                          "cache_write_1h": r.get("write_1h")},
                "model_ok": ok_model, "account": "own-login", "transport_ok": True, "limit_headers": {}}

    def baseline(self, sid, timeout=None):
        return self._call(self.P.baseline_prompt(sid), timeout=timeout)

    def prime(self, sid, words, timeout=None):
        return self._call(self.P.prime_prompt(sid, words), timeout=timeout)

    def check(self, sid, primed, timeout=None):
        r = self._call(CHECK, resume=primed.get("handle"), timeout=timeout)
        if r.get("ok") and self.cumulative and primed.get("usage"):
            pu = primed["usage"]
            r["usage"] = dict(r["usage"], input=r["usage"]["input"] - pu["input"],
                              cache_read=r["usage"]["cache_read"] - pu["cache_read"])
        return r

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def norm_usage(u):
    """An answer's usage as {input, cache_read, cache_write}: OpenAI's Responses or Anthropic's Messages shape."""
    if not isinstance(u, dict):
        return None
    if "input_tokens_details" in u or "cached_tokens" in str(u.get("input_tokens_details", "")):
        det = u.get("input_tokens_details") or {}
        # an OpenAI key reports its writes (cache_write_tokens, by lifetime); the ChatGPT plan reports none (0)
        wd = det.get("cache_write_tokens_details") or {}
        out = {"input": u.get("input_tokens") or 0, "cache_read": det.get("cached_tokens") or 0,
               "cache_write": det.get("cache_write_tokens") or 0}
        if wd:
            out.update(cache_write_30m=wd.get("ttl_30m_tokens"), cache_write_12h=wd.get("ttl_12h_tokens"))
        if isinstance(u.get("output_tokens"), int):
            out["output"] = u["output_tokens"]
        return out
    if "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
        read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
        return {"input": (u.get("input_tokens") or 0) + read + write, "cache_read": read, "cache_write": write,
                "cache_write_5m": cc.get("ephemeral_5m_input_tokens"), "cache_write_1h": cc.get("ephemeral_1h_input_tokens")}
    if "input" in u:  # pi-ai's own usage shape
        return {"input": (u.get("input") or 0) + (u.get("cacheRead") or 0) + (u.get("cacheWrite") or 0),
                "cache_read": u.get("cacheRead") or 0, "cache_write": u.get("cacheWrite") or 0}
    return None


def gateway_model(route, model):
    """The model id the scratch gateway registers for a route's model: Provimux puts Devin's models in the `devin/`
    namespace (`devin/swe-2-1`: sdk/cliproxy/service_models.go, applyModelNamespace); the others keep their id. Pi
    asks for it as `provimux/<that id>`."""
    return f"devin/{model}" if route == "devin" and not model.startswith("devin/") else model


def model_answered(reported, route, model):
    """Whether an answer names the requested model (its own id, or the gateway's id of it)."""
    from agent_gateway import answered_by_model
    return bool(reported) and (answered_by_model(reported, model)
                               or answered_by_model(reported, gateway_model(route, model)))


STDERR_EXCERPT_LIMIT = 500
_STDERR_JSON_SECRET = re.compile(
    r'(?i)"(authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-goog-api-key|x-auth-token'
    r'|api[-_]?key|access_token|refresh_token|id_token|auth_token|token|secret|password)"\s*:\s*"[^"]*"'
)
_STDERR_HEADER_SECRET = re.compile(
    r"(?im)(?<![A-Za-z0-9_\"'-])(authorization|proxy-authorization|cookie|set-cookie|x-api-key"
    r"|x-goog-api-key|x-auth-token|api-key)\s*:\s*[^\r\n]+"
)
_STDERR_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)\s+[^\s\"',;\]}]+")
_STDERR_KV_SECRET = re.compile(
    r"(?i)\b(access_token|refresh_token|id_token|api[-_]?key|apikey|auth_token|token|jwt|secret|password"
    r"|cookie|session_id)\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s;,&\"'\]}]+)"
)
_STDERR_KEY_PREFIX = re.compile(
    r"(?<![A-Za-z0-9_+-])(?:(?:sk|pk|xox[baprs])-[A-Za-z0-9_+/=-]{6,}|gt-[0-9a-f]{16,}"
    r"|gt-[0-9a-f]{8}-[A-Za-z0-9_-]+"
    r"|gh[pousr]_[A-Za-z0-9_+/=-]{6,}|(?:AIza|AKIA)[A-Za-z0-9_+/=-]{8,}"
    r"|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_.-]{6,})"
)
_STDERR_ACCOUNT_ID = re.compile(r"(?<![A-Za-z0-9._-])[as]\.[a-z2-7]{20}(?![A-Za-z0-9._-])")
_STDERR_PROVIDER_ID = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(?:resp|msg|req|wrksp|acct)_[A-Za-z0-9_-]{8,}|(?:chatcmpl|org)-[A-Za-z0-9_-]{8,})"
)
_STDERR_HOME = re.compile(r"(?:/(?:Users|home)/[^\s\"'<>:,;)]+|[A-Za-z]:\\Users\\[^\s\"'<>:,;)]+)")


def sanitize_stderr_excerpt(text, env=None, paths=(), limit=STDERR_EXCERPT_LIMIT):
    """Redact credentials, headers, cookies, identifiers, quota figures, emails and home paths from stderr."""
    import clients as C
    import workday_arms as WA
    raw = text or ""
    if not raw.strip():
        return ""
    # Strip full home paths and quota header values BEFORE C.Redactor, which replaces only /Users/<name>
    # with <folder> and collapses long header names (e.g. anthropic-ratelimit-unified-7d-utilization) to <opaque>.
    s = _STDERR_HOME.sub("<home>", raw)
    s = WA.QUOTA_IN_TEXT.sub(lambda m: m.group(1) + "<quota>", s)
    s = WA.WEEKLY_FIGURE.sub(lambda m: (m.group(1) or "") + "<quota>", s)
    s = C.Redactor(env, paths)(s)
    if not s.strip():
        return ""
    s = _STDERR_JSON_SECRET.sub(r'"\1": "<redacted>"', s)
    s = _STDERR_HEADER_SECRET.sub(r"\1: <redacted>", s)
    s = _STDERR_AUTH_SCHEME.sub(r"\1 <redacted>", s)
    s = _STDERR_KV_SECRET.sub(r"\1=<redacted>", s)
    s = _STDERR_KEY_PREFIX.sub("<redacted>", s)
    s = _STDERR_ACCOUNT_ID.sub("<redacted>", s)
    s = _STDERR_PROVIDER_ID.sub("<redacted>", s)
    s = WA.QUOTA_IN_TEXT.sub(lambda m: m.group(1) + "<quota>", s)
    s = WA.WEEKLY_FIGURE.sub(lambda m: (m.group(1) or "") + "<quota>", s)
    s = _STDERR_HOME.sub("<home>", s)
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        return (s[: limit - 3].rstrip() + "...") if limit >= 3 else s[:limit]
    return s


PI_BLOCKED_EXIT = 75   # harness/parity_recorder.ts BLOCKED_EXIT: Pi ended before a request past GT_MAX_CALLS


class PiDriver(Driver):
    """Pi, `pi -p`, warming off, SSE, its own agent folder, home and temporary folder under the scratch folder,
    confined by sandbox-exec, the recorder extension (harness/parity_recorder.ts). `pi`: Pi's own provider for
    the route; `gw`: pi-provimux to the scratch gateway. As harness/codex_cache_ab.py's arms b and d.

    `max_calls` (--max-requests: 1): the provider requests one `pi -p` may make. The recorder ends Pi before a further
    one is sent (GT_MAX_CALLS, exit PI_BLOCKED_EXIT), and the turn stops the window."""

    PROVIDER = {"codex-subscription": "openai-codex", "claude-subscription": "anthropic", "anthropic-api": "anthropic",
                "openai-api": "openai", "openrouter": "openrouter"}

    def __init__(self, arm, route, model, effort, scratch, credential_env, gateway=None, extension=None, env_extra=None,
                 max_calls=None):
        self.arm, self.route, self.model, self.effort = arm, route, model, effort
        self.client = "pi" if arm == "pi" else "pi+cliproxyapi"
        self.s = scratch
        if arm == "pi" and credential_env:
            var = next(iter(credential_env))
            # single variable referenced by models.json ("$<var>"), injected only into the direct Pi subprocess env
            self.cred = {var: credential_env[var]}
        else:
            self.cred = {}
        self.gateway = gateway
        self.extension = extension
        self.env_extra = dict(env_extra or {})
        self.max_calls = max_calls
        if max_calls is not None:
            self.env_extra["GT_MAX_CALLS"] = str(int(max_calls))
        self.n = 0
        self._lock = threading.Lock()
        self.agent = os.path.join(scratch, f"agent-{arm}")
        for d in ("home", "tmp", "sessions", "work", "records"):
            os.makedirs(os.path.join(scratch, d), mode=0o700, exist_ok=True)
        os.makedirs(self.agent, mode=0o700, exist_ok=True)
        with open(os.path.join(self.agent, "settings.json"), "w") as f:
            # effort None (--pi-thinking none): no thinking level asked: no defaultThinkingLevel, no --thinking
            json.dump({"cacheWarming": "off", "transport": "sse", "quietStartup": True,
                       "retry": {"enabled": False, "provider": {"maxRetries": 0}},
                       **({"defaultThinkingLevel": effort} if effort is not None else {})}, f)
        if arm == "pi":
            var = next(iter(credential_env))
            with open(os.path.join(self.agent, "models.json"), "w") as f:
                json.dump({"providers": {self.PROVIDER[route]: {"apiKey": "$" + var}}}, f)

    recorder = "parity_recorder.ts"
    sandbox_rules = ""

    def _run(self, sid, role, text, timeout=None):
        import clients as C
        from agent_gateway import LIMIT_WORDS
        with self._lock:
            self.n += 1
            n = self.n
        recf = os.path.join(self.s, "records", f"{sid}-{n:03d}-{role}.jsonl")
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.s, "home"), TMPDIR=os.path.join(self.s, "tmp"), PI_CODING_AGENT_DIR=self.agent,
                   PI_SKIP_VERSION_CHECK="1", PI_OFFLINE="1", GT_RECORD=recf, **self.env_extra)
        exts = []
        if self.arm == "gw":
            env.pop("GT_KEY", None)
            env.update(PROVIMUX_BASE_URL=self.gateway.base_url, PROVIMUX_API_KEY=self.gateway.key, PROVIMUX_FAST="false")
            # pi-provimux 105.0.12 and later register no model offline without a saved list (none in a fresh agent
            # folder): this arm reads the scratch gateway's /v1/models at start, as the session arm does
            env.pop("PI_OFFLINE", None)
            exts += ["-e", self.extension]
            model = f"provimux/{gateway_model(self.route, self.model)}"
        else:
            env.update(self.cred)
            model = f"{self.PROVIDER[self.route]}/{self.model}"
        exts += ["-e", os.path.join(HERE, self.recorder)]
        argv = ["pi", "-p", "--no-extensions", *exts, "--no-skills", "--no-prompt-templates", "--no-context-files",
                "--session-dir", os.path.join(self.s, "sessions"), "--session-id", sid, "--model", model,
                *(["--thinking", self.effort] if self.effort is not None else []), text]
        argv = ports.sandboxed(argv, sandbox_profile(self.s) + self.sandbox_rules, f"parity arm {self.arm}: Pi")
        try:
            p = subprocess.run(argv, env=env, cwd=os.path.join(self.s, "work"), capture_output=True, text=True,
                               timeout=self.timeout_s(time_left=timeout), stdin=subprocess.DEVNULL)
            code, err = p.returncode, p.stderr
        except subprocess.TimeoutExpired as e:
            code = "timeout"
            raw_err = e.stderr or ""
            err = raw_err.decode("utf-8", "replace") if isinstance(raw_err, bytes) else raw_err
        recs = []
        if os.path.exists(recf):
            for line in open(recf):
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
        reqs = [r for r in recs if r.get("ev") == "request"]
        resps = [r for r in recs if r.get("ev") == "response"]
        answers = [r for r in recs if r.get("ev") == "answer"]
        receipts = [r for r in recs if r.get("ev") == "receipt"]
        blocked = [r for r in recs if r.get("ev") == "blocked"]
        # a request past max_calls: the recorder ended Pi before it was sent. The turn is not an answer.
        stopped = self.max_calls is not None and (code == PI_BLOCKED_EXIT or bool(blocked))
        if stopped:
            answers = []
        last = answers[-1] if answers else {}
        usage = norm_usage(last.get("usage"))
        lim = {}
        for r in resps:
            lim.update({k: v for k, v in (r.get("limit_headers") or {}).items()
                        if "turn-state" not in k and len(str(v)) <= 40})
        acc = ({r.get("account") for r in resps}
               | {r.get("provimux_account") for r in answers}
               | {r.get("provimux_account") for r in receipts})
        acc = {a for a in acc if isinstance(a, str) and a}
        if self.arm == "gw":
            if len(reqs) <= 1:
                gw_account = ("gw:" + h12(next(iter(acc)))) if len(acc) == 1 else None
            else:
                gw_account = ("gw:" + ",".join(h12(a) for a in sorted(acc))) if acc else None
        else:
            gw_account = "login" if answers else None
        out = {"ok": code == 0 and usage is not None, "calls": len(reqs), "usage": usage, "handle": sid,
               "model_ok": model_answered(last.get("model"), self.route, self.model),
               "transport_ok": bool(resps), "limit_headers": lim,
               "response_statuses": [r.get("status") for r in resps],
               # the first request's input: a priming's own size when the turn took more requests (Window.size_arm)
               "first_input": (norm_usage(answers[0].get("usage")) or {}).get("input") if answers else None,
               # the reasoning effort each request carried, as Pi built it (the recorder's `effort`; null: no field)
               "efforts": [r.get("effort") for r in reqs],
               # through the gateway: the account marker of a 1-call answer (none on missing or conflicting markers);
               # straight to the provider: the login or key the arm was given
               "account": gw_account,
               "auth_kinds": sorted({r.get("auth_kind") for r in resps if r.get("auth_kind")})}
        redact_paths = [self.s, os.path.expanduser("~")]
        stderr = C.Redactor(env, redact_paths)(err or "")
        out["limit_sign"] = (any(r.get("status") in (402, 429) for r in resps)
                             or (code != 0 and bool(LIMIT_WORDS.search(stderr))))
        if not out["ok"]:
            out["exit_code"] = code
            out["stderr_excerpt"] = sanitize_stderr_excerpt(err or "", env=env, paths=redact_paths)
        if self.arm == "gw" and "apikey" in out["auth_kinds"] and self.route in LOGIN_CLIENT:
            out["stop"] = "an API key answered through the scratch gateway on a login's arm"
        if stopped:
            out["blocked_calls"] = len(blocked) or 1
            if not reqs:
                # the recorder may have lost every row: the allowed calls counted, the count marked unconfirmed
                out.update(calls=self.max_calls, calls_unconfirmed=True)
            out["stop"] = (f"{self.arm}: Pi blocked a provider request (exit {PI_BLOCKED_EXIT} or blocked row), never "
                           "sent, Pi ended")
        return out

    def baseline(self, sid, timeout=None):
        import probe as P
        return self._run(sid, "baseline", P.baseline_prompt(sid), timeout=timeout)

    def prime(self, sid, words, timeout=None):
        import probe as P
        return self._run(sid, "prime", P.prime_prompt(sid, words), timeout=timeout)

    def check(self, sid, primed, timeout=None):
        # `pi -p` with the same --session-id continues the session file: the check is the second turn
        return self._run(sid, "check", CHECK, timeout=timeout)


def _driver_call(method, *args, timeout=None):
    """Invoke a driver method, forwarding per-call `timeout` when the method accepts it."""
    if timeout is not None:
        try:
            sig = inspect.signature(method)
        except (TypeError, ValueError):
            sig = None
        if sig is not None and (
            "timeout" in sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        ):
            return method(*args, timeout=timeout)
    return method(*args)


def _accepts_arg(fn):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                   inspect.Parameter.VAR_POSITIONAL)
        for p in sig.parameters.values()
    )
