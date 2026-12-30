"""How a step of the working day reaches an arm (docs/benchmark/working-day.md, sections 1.2 and 3.7): one session of Pi in
RPC mode, or of the vendor's own client (Claude Code, the Codex CLI), each writing its requests in the recorder's shape.
harness/workday_arms.py builds the arms."""
import glob
import inspect
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import clients as CL  # noqa: E402
import parity as P  # noqa: E402


def sandbox_profile(run_dir):
    """The sandbox-exec profile of every child: everything allowed but writing under the user's home outside
    `run_dir` (parity.py's, which run 1 used)."""
    return P.sandbox_profile(run_dir)


def sandboxed(argv, run_dir):
    if sys.platform == "darwin":
        return ["sandbox-exec", "-p", sandbox_profile(run_dir)] + list(argv)
    return list(argv)


def own_state(arm_dir):
    return os.path.join(arm_dir, "state")


# --- the driver (from run 1's day.py) -------------------------------------------------------------------------------

EVENT_MAX = 300000
EVENT_KEEP = ("type", "id", "command", "success", "error", "reason", "aborted", "willRetry", "method", "message")


def event_line(ev, at):
    """One line of <session>-events.jsonl: Pi's event whole, with `at`; an event too long for a line keeps what the
    report reads (type, the command's answer and error, a compaction's reason, abort flag, usage and tokens before)
    and says it was cut. Never a line cut into invalid JSON."""
    line = json.dumps({"at": round(at, 3), **ev})
    if len(line) <= EVENT_MAX:
        return line
    small = {"at": round(at, 3), **{k: ev[k] for k in EVENT_KEEP if k in ev and not isinstance(ev[k], (dict, list))}}
    res = ev.get("result")
    if isinstance(res, dict):
        small["result"] = {k: res[k] for k in ("usage", "tokensBefore") if k in res}
    small["cut"] = True
    return json.dumps(small)


class NotSent(RuntimeError):
    """A step that was not sent: the gate just before the command reaches the client said no (the day's end, read at
    that moment, or the session aborted by the day's stop). Nothing was written to the client."""


def dispatch_gate(day, aborted):
    """Why nothing may be dispatched now, or None: the session aborted (the day stopped, or its end was swept), or the
    day's end, with the time read now (harness/day.py: nothing from 20:30, nor in its last MIN_LEFT_S)."""
    if aborted:
        return "the day stopped: the session was aborted"
    if day is not None and not day.may_send():
        return "the day's end (no request after it)"
    return None


class Session:
    """One session of one arm (the scenario's `main` or `side`), on one model."""

    compactions = ()
    last_error = None
    on_request = None       # the day's spend monitor (Day.watch_spend): called as each request is recorded

    def recorded(self):
        """A request (or a compaction) was just recorded: the day prices it, and stops at the ceiling."""
        if self.on_request is not None:
            self.on_request()

    def step(self, kind, text):
        """Send one step and wait until the client has settled. Returns (first_answer_time, answer_text, ok).
        `kind` is the scenario's: message, recall or compact."""
        raise NotImplementedError

    def context(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError


def format_exit_status(rc):
    """Human-readable exit status for a subprocess return code (`signal 9 (SIGKILL)`, `exit 1`, or unknown)."""
    if not isinstance(rc, int) or isinstance(rc, bool):
        return "unknown exit status"
    if rc < 0:
        sig = -rc
        try:
            name = signal.Signals(sig).name
        except ValueError:
            return f"signal {sig}"
        return f"signal {sig} ({name})"
    return f"exit {rc}"


class PiSession(Session):
    """Pi in RPC mode with harness/parity_recorder.ts loaded, which records every request's cache fields and usage
    and changes nothing. Arms A, N, K and KP. `day` (harness/day.py's Day) caps every wait at the day's end."""

    def __init__(self, arm, name, model, env, arm_dir, run_dir, pi, thinking, say=print, day=None, popen=None,
                 on_unexpected_exit=None, day_ended=None):
        self.arm, self.name, self.say, self.day = arm, name, say, day
        self.on_unexpected_exit = on_unexpected_exit
        self._day_ended_fn = day_ended
        rec = os.path.join(arm_dir, "records")
        self.events = open(f"{rec}/{name}-events.jsonl", "a", buffering=1)
        os.makedirs(f"{arm_dir}/sessions/{name}", exist_ok=True)
        argv = self.sandboxed([pi, "--mode", "rpc", "--no-approve", "--model", model, "--thinking", thinking,
                               "-e", os.path.join(run_dir, "recorder.ts"),
                               "--session-dir", f"{arm_dir}/sessions/{name}"], run_dir)
        env = dict(env, GT_RECORD=f"{rec}/{name}-recorder.jsonl")
        env.pop("GT_CACHE_TTL", None)
        env.pop("GT_ADD_THREAD_ID", None)
        self.p = (popen or subprocess.Popen)(argv, env=env, cwd=f"{arm_dir}/work", stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=open(f"{rec}/{name}-stderr.log", "a"))
        self.q = queue.Queue()
        self.n = 0
        self.compactions = []
        self.wlock = threading.RLock()
        self.aborted = False
        self._closing = False
        self._busy = False
        self._exited_detail = None
        self.last_error = self.failure = None
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def sandboxed(self, argv, run_dir):
        """Pi's command under the run's sandbox (harness/workday_arms.py's PiSession calls its own `sandboxed`)."""
        return sandboxed(argv, run_dir)

    def _day_ended(self):
        if self._day_ended_fn is not None:
            try:
                if self._day_ended_fn():
                    return True
            except Exception:  # noqa: BLE001
                pass
        if self.day is None:
            return False
        ended = getattr(self.day, "ended", None)
        if callable(ended):
            try:
                if ended():
                    return True
            except Exception:  # noqa: BLE001
                pass
        may_send = getattr(self.day, "may_send", None)
        if callable(may_send):
            try:
                if not may_send():
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _exit_detail(self):
        rc = None
        try:
            rc = self.p.wait(timeout=2)
        except Exception:  # noqa: BLE001
            poll = getattr(self.p, "poll", None)
            if callable(poll):
                try:
                    rc = poll()
                except Exception:  # noqa: BLE001
                    rc = None
        return format_exit_status(rc)

    def _is_dead(self):
        with self.wlock:
            if self._exited_detail is not None:
                return True
        poll = getattr(self.p, "poll", None)
        if callable(poll):
            try:
                return poll() is not None
            except Exception:  # noqa: BLE001
                return False
        return False

    def _client_exited_error(self):
        with self.wlock:
            detail = self._exited_detail
        if detail is None:
            detail = self._exit_detail()
            with self.wlock:
                self._exited_detail = detail
        msg = f"client exited ({detail})"
        self.failure = msg
        self.last_error = msg
        return msg

    def _read(self):
        buf = b""
        for chunk in iter(lambda: self.p.stdout.read1(65536), b""):
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    ev = json.loads(line.rstrip(b"\r"))
                except ValueError:
                    continue
                t = ev.get("type")
                if t not in ("message_update", "tool_execution_update"):
                    self.events.write(event_line(ev, time.time()) + "\n")
                if t == "compaction_end" and ev.get("result") and not ev.get("aborted"):
                    res = ev.get("result") or {}
                    self.compactions.append({"at": time.time(), "reason": ev.get("reason"),
                                             "usage": res.get("usage"), "tokensBefore": res.get("tokensBefore")})
                    self.say(f"[{self.arm}/{self.name}] compaction_end", ev.get("reason"))
                if t == "extension_ui_request":
                    m = ev.get("method")
                    if m in ("select", "confirm", "input", "editor"):
                        self._write({"type": "extension_ui_response", "id": ev["id"], "cancelled": True})
                    elif m == "notify":     # its words stay out of the day's log, which is published
                        self.say(f"[{self.arm}/{self.name}] a notice from an extension")
                self.q.put(ev)
                # the recorder wrote the request's answer before Pi ends the message: the day prices it now
                if (t == "message_end" and (ev.get("message") or {}).get("role") == "assistant") \
                        or t == "compaction_end":
                    try:
                        self.recorded()
                    except Exception as e:  # noqa: BLE001 - the reader goes on; the day's poll prices it again
                        self.say(f"[{self.arm}/{self.name}] the spend monitor failed ({type(e).__name__})")
        with self.wlock:
            closing = self._closing or self.aborted
            busy = self._busy
        intentional = closing or self._day_ended()
        detail = None
        if not intentional:
            detail = self._exit_detail()
            with self.wlock:
                self._exited_detail = detail
        self.q.put({"type": "__eof__"})
        if not intentional:
            when = "during a step" if busy else "while idle"
            self.say(f"[{self.arm}/{self.name}] Pi exited unexpectedly ({detail}) {when}; "
                     "no restart — remaining steps on this session will fail")
            cb = self.on_unexpected_exit
            if cb is not None:
                try:
                    cb(self.arm, self.name, detail)
                except Exception as e:  # noqa: BLE001 - alert callback must never crash the reader thread
                    self.say(f"[{self.arm}/{self.name}] unexpected-exit alert failed ({type(e).__name__})")

    def _write(self, obj):
        with self.wlock:
            self.p.stdin.write((json.dumps(obj) + "\n").encode())
            self.p.stdin.flush()

    def abort(self):
        """Abort the turn running, and every later one: from here no command that reaches a model is written."""
        with self.wlock:
            self.aborted = True
            self._closing = True
            try:
                self._write({"type": "abort"})
            except Exception:  # noqa: BLE001
                pass

    # The commands that reach a model: gated, just before they are written, by the day's end read at that moment
    DISPATCH = ("prompt", "compact", "steer", "follow_up")

    def call(self, cmd, timeout=3600, settle=False):
        if self.day is not None:
            timeout = self.day.timeout(timeout)
        self.n += 1
        cid = f"c{self.n}"
        with self.wlock:      # the gate and the write as one: abort() cannot fall between them
            if cmd.get("type") in self.DISPATCH:
                why = dispatch_gate(self.day, self.aborted)
                if why:
                    raise NotSent(why)
            if self._is_dead():
                raise RuntimeError(self._client_exited_error())
            try:
                self._write({"id": cid, **cmd})
            except (BrokenPipeError, OSError, ValueError) as e:
                if isinstance(e, BrokenPipeError) or self._is_dead():
                    raise RuntimeError(self._client_exited_error()) from e
                raise
            self._busy = True
        try:
            self.failure = None
            resp, settled, first, text = None, not settle, None, []
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    ev = self.q.get(timeout=2)
                except queue.Empty:
                    continue
                t = ev.get("type")
                if t == "__eof__":
                    self.q.put(ev)
                    raise RuntimeError(self._client_exited_error())
                if t == "message_update" and first is None:
                    first = time.time()
                if t == "message_end" and (ev.get("message") or {}).get("role") == "assistant":
                    msg = ev["message"]
                    for b in msg.get("content") or []:
                        if b.get("type") == "text":
                            text.append(b.get("text", ""))
                    # the provider's failure (a 429, an overload): the turn ends in it unless a later answer replaces it
                    if msg.get("stopReason") == "error":
                        self.failure = str(msg.get("errorMessage") or "the provider answered with an error")
                    elif msg.get("stopReason") != "aborted":
                        self.failure = None
                if t == "response" and ev.get("id") == cid:
                    resp = ev
                    if not ev.get("success") or (settle and (ev.get("data") or {}).get("disposition") == "handled"):
                        return resp, first, text
                if t == "agent_settled":
                    settled = True
                if resp is not None and settled:
                    return resp, first, text
            raise RuntimeError(f"timeout on {cmd.get('type')}")
        finally:
            with self.wlock:
                self._busy = False

    def context(self):
        r, _, _ = self.call({"type": "get_session_stats"}, timeout=60)
        d = r.get("data") or {}
        return {"context": (d.get("contextUsage") or {}).get("tokens"), "tokens": d.get("tokens"), "cost": d.get("cost")}

    def step(self, kind, text):
        self.last_error = None
        if kind == "compact":
            r, first, _ = self.call({"type": "compact"}, timeout=1800)
            return first, ((r.get("data") or {}).get("summary") or r.get("error") or "")[:4000], r.get("success")
        r, first, out = self.call({"type": "prompt", "message": text}, timeout=5400, settle=True)
        if self.failure:
            self.last_error = self.failure
            return first, f"ERROR {self.failure}", False
        if not r.get("success"):
            self.last_error = str(r.get("error") or "Pi refused the prompt")
        return first, "\n".join(out), r.get("success")

    def close(self):
        with self.wlock:
            self._closing = True
        try:
            self.p.stdin.close()
            self.p.wait(timeout=30)
        except Exception:  # noqa: BLE001
            try:
                self.p.terminate()
            except OSError:
                pass


def iso_ms(t):
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def own_sandboxed(argv, run_dir, client, env=None, probe=None):
    """Arm C's child under sandbox-exec on macOS: no write under the user's home folder outside the run's folder; for
    Claude Code also the Keychain barrier (harness/clients.py's confine: it would otherwise store into a keychain under
    its throwaway HOME and make macOS offer to reset the login keychain), shown to hold before it is started."""
    if sys.platform != "darwin":
        return list(argv)
    return CL.confine(list(argv), env or {}, [run_dir], no_keychain=client == "claude", probe=probe)


# The words of a refusal of the credential itself, on an arm's first step: the arm never started (section 1.8)
REFUSED_CREDENTIAL = re.compile(r"cannot be used for codex|codex_byok|not allowed|unauthori[sz]ed|forbidden|\b40[13]\b"
                                r"|invalid (?:api )?key|invalid x-api-key|authentication|not logged in|log in"
                                r"|organization (?:has been )?(?:disabled|restricted)|credit balance is too low", re.I)


class OwnSession(Session):
    """Arm C: one session of the vendor's own client, resumed at every step, one process per step, in the arm's state
    folder and sandbox. Every request the client reports in its own records becomes a pair of lines of
    <session>-recorder.jsonl in the recorder's shape (`request`, then `answer` with the provider's usage), so the
    report prices them as it prices Pi's. Its events go to <session>-events.jsonl without streaming deltas and without
    any reading of a plan's meter, which goes to `meter(reading, reset_at, source)` only (the run's private records).
    `answered` counts the requests answered, so that a first step refused before any answer is an arm that never
    started (section 1.8)."""

    client = None

    def __init__(self, arm, name, model, env, arm_dir, run_dir, binary, thinking, say=print, day=None, popen=None,
                 meter=None, probe=None, clock=time.time, credential=None):
        self.arm, self.name, self.model, self.env = arm, name, model, dict(env)
        self.arm_dir, self.run_dir, self.binary, self.thinking = arm_dir, run_dir, binary, thinking
        self.say, self.day, self.popen, self.meter = say, day, popen or subprocess.Popen, meter
        self.probe, self.clock = probe, clock
        rec = os.path.join(arm_dir, "records")
        os.makedirs(rec, exist_ok=True)
        self.events = open(f"{rec}/{name}-events.jsonl", "a", buffering=1)
        self.recorder = open(f"{rec}/{name}-recorder.jsonl", "a", buffering=1)
        self.stderr_path = f"{rec}/{name}-stderr.log"
        self.handle = None
        self.compactions = []
        self.answered = 0
        self.last_prompt = None
        self.last_turn = None
        self.last_error = None
        self.proc = None
        self.plock = threading.Lock()
        self.aborted = False
        red = CL.Redactor({**self.env, **(credential or {})}, [run_dir, arm_dir, os.path.expanduser("~")])
        # the client's words as they are (an error code stays readable), less the run's credential ({"GT_KEY": value}),
        # any secret of its environment, any folder of the run or the home folder, any token's shape and any e-mail
        # address
        self.redact = lambda text: CL.EMAIL.sub("<e-mail>", CL.TOKEN_SHAPE.sub("<token>", red.scrub(text or "")))

    # the process ----------------------------------------------------------------------------------------------------
    def sandboxed(self, argv):
        """`argv` as it is started (harness/workday_arms.py's classes call their module's `own_sandboxed`)."""
        return own_sandboxed(argv, self.run_dir, self.client, self.env, self.probe)

    def _lines(self, argv, text, timeout):
        """Run one invocation with `text` on stdin; yield (time, parsed JSON line) as they come; then the exit code
        as self.code. Killed at `timeout` (capped at the day's end)."""
        if self.day is not None:
            timeout = self.day.timeout(timeout)
        argv = self.sandboxed(argv)
        with self.plock:      # the gate and the start as one: abort() cannot fall between them
            why = dispatch_gate(self.day, self.aborted)
            if why:
                raise NotSent(why)
            err = open(self.stderr_path, "a")
            popen_kw = dict(env=self.env, cwd=os.path.join(self.arm_dir, "work"),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
            try:
                sig = inspect.signature(self.popen)
                if "start_new_session" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    popen_kw["start_new_session"] = True
            except (TypeError, ValueError):
                popen_kw["start_new_session"] = True
            self.proc = self.popen(argv, **popen_kw)
        q = queue.Queue()

        def pump():
            for raw in iter(self.proc.stdout.readline, b""):
                q.put(raw)
            q.put(None)
        threading.Thread(target=pump, daemon=True).start()
        with self.plock:      # the gate again, as the prompt is written (Pi's is at its write): past 20:30, nothing
            why = dispatch_gate(self.day, self.aborted)
            if why:
                self._kill()
                err.close()
                raise NotSent(why)
            try:
                self.proc.stdin.write((text or "").encode())
                self.proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        deadline = self.clock() + timeout
        while True:
            try:
                raw = q.get(timeout=max(0.05, min(2.0, deadline - self.clock())))
            except queue.Empty:
                if self.clock() >= deadline:
                    self._terminate()
                    self.last_error = f"no answer within {timeout:.0f} s: stopped"
                    break
                continue
            if raw is None:
                break
            try:
                ev = json.loads(raw.decode("utf-8", "replace").strip() or "null")
            except ValueError:
                continue
            if isinstance(ev, dict):
                yield self.clock(), ev
        try:
            self.code = self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.code = -9
        err.close()

    def _kill(self):
        """The process started for a prompt it will never get: killed, its stdin closed unwritten."""
        p = self.proc
        pid = getattr(p, "pid", None)
        if isinstance(pid, int) and pid > 0 and hasattr(os, "killpg"):
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            p.kill()
        except OSError:
            pass
        try:
            p.stdin.close()
        except (OSError, AttributeError):
            pass
        try:
            p.wait(timeout=30)
        except Exception:  # noqa: BLE001
            pass

    def _terminate(self, wait_s=5.0):
        p = self.proc
        if p is None or p.poll() is not None:
            return
        pid = getattr(p, "pid", None)
        sent_pg = False
        if isinstance(pid, int) and pid > 0 and hasattr(os, "killpg"):
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, signal.SIGTERM)
                    sent_pg = True
            except (ProcessLookupError, PermissionError, OSError):
                pass
        if not sent_pg:
            try:
                p.terminate()
            except OSError:
                return
        try:
            p.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            if sent_pg:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            try:
                p.kill()
            except OSError:
                pass
            try:
                p.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def abort(self):
        """Stop the invocation running, and every later one: from here no process of the client is started."""
        with self.plock:
            self.aborted = True
            self._terminate()

    def event(self, ev, t):
        self.events.write(event_line(ev, t) + "\n")

    def native_compaction(self, t, reason, tokens_before, usage=None):
        """A compaction the client made by itself: kept for the day (the after-compaction questions follow it) and
        written to <session>-events.jsonl as a `native_compaction` line, which the report reads as a compaction of
        the session; its cost unknown where the client gives no usage for it (`usage` null)."""
        self.compactions.append({"at": t, "reason": reason, "usage": usage, "tokensBefore": tokens_before})
        self.events.write(json.dumps({"at": round(t, 3), "type": "native_compaction", "client": self.client,
                                      "reason": reason, "tokensBefore": tokens_before, "usage": usage}) + "\n")
        self.recorded()

    def request_row(self, t_sent, t_done, model, usage, answer_type, source):
        """One request, from the client's own record, as the recorder writes one: never a body or a header's value."""
        self.recorder.write(json.dumps({"t": iso_ms(t_sent), "ev": "request", "model": model, "source": source}) + "\n")
        self.recorder.write(json.dumps({"t": iso_ms(t_done), "ev": "answer", "type": answer_type, "model": model,
                                        "usage": usage, "source": source}) + "\n")
        self.answered += 1
        self.recorder.flush()
        self.recorded()

    def stderr_tail(self):
        try:
            with open(self.stderr_path) as f:
                return self.redact(f.read()[-2000:])
        except OSError:
            return ""

    def refusal(self):
        """The client's own words when its first step was refused before any request was answered, else None."""
        if self.answered:
            return None
        words = self.redact((self.last_error or "") + "\n" + self.stderr_tail()).strip()
        return words[-1000:] if REFUSED_CREDENTIAL.search(words) else None

    def context(self):
        return {"context": self.last_prompt, "tokens": self.last_turn, "cost": None}

    def close(self):
        self._terminate()
        for f in (self.events, self.recorder):
            try:
                f.close()
            except OSError:
                pass


class ClaudeCodeSession(OwnSession):
    """Claude Code alone (arm C on Anthropic's routes): `claude -p --output-format stream-json --verbose`, the first
    step with --session-id and every later one with --resume, so one long session per scenario session, in the
    arm's CLAUDE_CONFIG_DIR. Tools allowed without a prompt (--permission-mode bypassPermissions: nobody answers one,
    and the sandbox bounds what it may write). A compact step is Claude Code's own `/compact`.

    Its requests: every assistant message of the stream, by its message id, with the usage of its last block
    (Anthropic's Messages usage: input, cache read, cache creation by lifetime, output); sent when the event before
    it arrived, answered when its last block did. Its compactions: the stream's compact_boundary. A rate_limit_event
    (the plan's meter) goes to the private meter only, as a reading when it names the weekly window."""

    client = "claude"

    def argv(self):
        sess = ["--resume", self.handle] if self.handle else ["--session-id", self.new_id()]
        return [self.binary, "-p", "--output-format", "stream-json", "--verbose", "--model", self.model,
                "--effort", self.thinking, "--permission-mode", "bypassPermissions", *sess]

    def new_id(self):
        self.pending = str(uuid.uuid4())
        return self.pending

    def meter_event(self, ev):
        info = ev.get("rate_limit_info") or {}
        u = info.get("utilization")
        if self.meter and info.get("rateLimitType") == "seven_day" and isinstance(u, (int, float)) \
                and not isinstance(u, bool):
            reset = info.get("resetsAt")
            self.meter(float(u) * 100.0, float(reset) if isinstance(reset, (int, float)) else None, "claude-code")

    def step(self, kind, text):
        prompt = "/compact" if kind == "compact" else text
        self.pending = None
        argv = self.argv()
        t_prev, first, texts, result = self.clock(), None, [], None
        cur = None
        self.last_error = None

        def _has_nonzero_usage(u):
            return isinstance(u, dict) and any(
                isinstance(u.get(k), (int, float)) and not isinstance(u.get(k), bool) and u.get(k) > 0
                for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                          "output_tokens", "input", "cacheRead", "cacheWrite", "output")
            )

        assistant_had_usage = False
        pending_compactions = []

        def done(c, t):
            nonlocal assistant_had_usage
            if c and c["usage"]:
                assistant_had_usage = True
                self.request_row(c["sent"], t, c["model"], c["usage"], "message_stop", "claude-code stream-json")
                u = c["usage"]
                self.last_prompt = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                                     "cache_creation_input_tokens"))
        last_t = t_prev
        for t, ev in self._lines(argv, prompt, 5400):
            typ = ev.get("type")
            if typ == "rate_limit_event":
                self.meter_event(ev)
                continue
            self.event(ev, t)
            if typ == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
                self.handle = ev["session_id"]
            elif typ == "system" and ev.get("subtype") == "compact_boundary":
                meta = ev.get("compact_metadata") or {}
                pending_compactions.append((t, meta.get("trigger"), meta.get("pre_tokens")))
                self.say(f"[{self.arm}/{self.name}] compaction ({meta.get('trigger')})")
            elif typ == "assistant":
                msg = ev.get("message") or {}
                if first is None:
                    first = t
                if cur is None or msg.get("id") != cur["id"]:
                    done(cur, last_t)
                    cur = {"id": msg.get("id"), "sent": t_prev, "model": msg.get("model"), "usage": None}
                if msg.get("usage"):
                    cur["usage"] = msg["usage"]
                for b in msg.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "text":
                        texts.append(b.get("text", ""))
                last_t = t
            elif typ == "result":
                result = ev
                if ev.get("session_id"):
                    self.handle = ev["session_id"]
            t_prev = t
        done(cur, last_t)
        res_usage = (result or {}).get("usage")
        attach_usage = (
            res_usage
            if (kind == "compact" or pending_compactions) and not assistant_had_usage and _has_nonzero_usage(res_usage)
            else None
        )
        if pending_compactions:
            for idx, (ct, ctrig, cpre) in enumerate(pending_compactions):
                u = attach_usage if idx == len(pending_compactions) - 1 else None
                self.native_compaction(ct, ctrig, cpre, usage=u)
        elif kind == "compact" and attach_usage is not None:
            self.native_compaction(last_t, "manual", None, usage=attach_usage)
        if self.handle is None and self.answered:
            self.handle = self.pending
        if result is not None:
            self.last_turn = result.get("usage")
        ok = result is not None and not result.get("is_error") and self.code == 0
        if not ok:
            self.last_error = self.last_error or self.redact(str((result or {}).get("result") or "")
                                                             or f"exit {self.code}")
        answer = (result or {}).get("result") if isinstance((result or {}).get("result"), str) else "\n".join(texts)
        return first, answer if ok else (answer or f"ERROR {self.last_error}"), ok


class CodexSession(OwnSession):
    """The Codex CLI alone (arm C on OpenAI's routes): `codex exec --json`, the first step a new thread and every
    later one `codex exec resume <thread>`, in the arm's CODEX_HOME. Its own sandbox is off
    (--dangerously-bypass-approvals-and-sandbox): one Seatbelt sandbox cannot be applied inside another, and the run's
    sandbox-exec bounds what it may write; nobody answers an approval. `codex exec` has no /compact: a compact step is
    recorded as not sent.

    Its requests: the thread's own session file (CODEX_HOME/sessions/.../rollout-*-<thread>.jsonl), read after each
    step from where the last one ended: every token_count whose running total moved is one request, with its
    last_token_usage. The file gives no time a request was sent: a turn's first request is dated at the turn's
    task_started, each later one at the first record after the token_count before it. A request's end is its
    token_count, written once the tools it called are done. Its compactions: the session file's compacted records. The
    file's rate_limits (the plan's meter) go to the private meter only; the session file itself is never copied out of
    the work folder."""

    client = "codex"
    COMPACTED = ("compacted", "context_compacted")

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.offset = 0
        self.total = None
        self.req_start = None

    def argv(self):
        head = [self.binary, "exec"] + (["resume", self.handle] if self.handle else [])
        return head + ["--json", "--dangerously-bypass-approvals-and-sandbox", "-m", self.model, "-"]

    def rollout(self):
        if not self.handle or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", str(self.handle)):
            return None
        found = sorted(glob.glob(os.path.join(own_state(self.arm_dir), "sessions", "*", "*", "*",
                                              f"rollout-*-{self.handle}.jsonl")))
        return found[-1] if found else None

    @staticmethod
    def ts(d, fallback):
        import datetime as dt
        try:
            return dt.datetime.fromisoformat(str(d.get("timestamp")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return fallback

    def read_rollout(self, t_now):
        """The requests, compactions and meter readings the thread's session file gained since the last read: read
        during the step, at each line the client prints, so that the day prices each request as it is recorded."""
        path = self.rollout()
        if not path:
            return
        with open(path, "rb") as f:
            f.seek(self.offset)
            data = f.read()
        cut = data.rfind(b"\n") + 1
        if not cut:
            return
        self.offset += cut
        start = self.req_start
        for raw in data[:cut].decode("utf-8", "replace").splitlines():
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = self.ts(d, t_now)
            p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
            # the turn before ends with records of its own after its last token_count: they start no request
            if start is None or p.get("type") == "task_started":
                start = t
            if d.get("type") in self.COMPACTED or p.get("type") in self.COMPACTED:
                self.native_compaction(t, "codex", None)
                self.say(f"[{self.arm}/{self.name}] compaction")
            if d.get("type") != "event_msg" or p.get("type") != "token_count":
                continue
            rl = (p.get("rate_limits") or {}).get("primary") or {}
            if self.meter and isinstance(rl.get("used_percent"), (int, float)):
                reset = rl.get("resets_at")
                self.meter(float(rl["used_percent"]), float(reset) if isinstance(reset, (int, float)) else None,
                           "codex-cli")
            info = p.get("info") or {}
            last, total = info.get("last_token_usage"), info.get("total_token_usage")
            if not isinstance(last, dict) or total == self.total:
                continue
            self.total = total
            usage = {"input_tokens": int(last.get("input_tokens") or 0),
                     "input_tokens_details": {"cached_tokens": int(last.get("cached_input_tokens") or 0),
                                              "cache_write_tokens": int(last.get("cache_write_input_tokens") or 0)},
                     "output_tokens": int(last.get("output_tokens") or 0),
                     "output_tokens_details": {"reasoning_tokens": int(last.get("reasoning_output_tokens") or 0)}}
            self.last_prompt = usage["input_tokens"]
            sent, self.req_start, start = start, None, None
            self.request_row(sent, t, self.model, usage, "response.completed", "codex-cli session file")
        self.req_start = start

    def step(self, kind, text):
        if kind == "compact":
            raise NotSent("codex exec has no compact command")
        first, texts, ok, failure = None, [], False, None
        self.last_error = None
        for t, ev in self._lines(self.argv(), text, 5400):
            typ = ev.get("type") or ""
            if typ == "item.updated":
                continue
            self.event(ev, t)
            try:
                self.read_rollout(t)
            except OSError:
                pass
            if typ == "thread.started" and ev.get("thread_id"):
                self.handle = ev["thread_id"]
            elif typ.startswith("item."):
                first = first or t
                item = ev.get("item") or {}
                if typ == "item.completed" and item.get("type") == "agent_message":
                    texts.append(item.get("text", ""))
            elif typ == "turn.completed":
                ok = True
                self.last_turn = ev.get("usage")
            elif typ in ("turn.failed", "error"):
                e = ev.get("error")
                msg = str((e or {}).get("message") if isinstance(e, dict) else ev.get("message") or e)
                if msg not in (failure or ""):
                    failure = ((failure or "") + " " + msg).strip()
        try:
            self.read_rollout(self.clock())
        except OSError as e:
            self.say(f"[{self.arm}/{self.name}] the session file could not be read ({type(e).__name__})")
        ok = ok and not failure and self.code == 0
        if not ok:
            self.last_error = self.redact((failure or "").strip() or f"exit {self.code}")
        return first, "\n".join(texts) if ok else ("\n".join(texts) or f"ERROR {self.last_error}"), ok
