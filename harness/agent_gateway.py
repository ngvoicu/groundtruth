#!/usr/bin/env python3
"""The cache lifetime Pi with pi-provimux gets through Provimux, with the account that answered every request.

Pi (a coding agent), with its extension pi-provimux, talks to Provimux (a distribution of CLIProxyAPI) as its user's Pi does. Each sample is a new
Pi session whose first message carries a block no other sample has; after its age the session is resumed once with a
short message, and the check is warm when the cache covers Pi's own prompt and at least half of the block. This is
the method of the published `pi+cliproxyapi` runs made by harness/probe.py until 22 November 2026; this file replaced
its Pi client. What it adds: a loopback relay between Pi and the gateway, one per Pi process, that records for every
request the gateway's `X-Provimux-Account` (an opaque marker of the account that answered), the model the provider's
answer names and the usage as the provider reports it. A sample counts only when one login of the intended kind
answered both its priming and its check, with one model request each; any other sample is kept and marked.

Measure (the gateway's client key in PROVIMUX_API_KEY, never on the command line), through a scratch gateway only
(--gateway-port, 18500 to 18599 on 127.0.0.1; 8317, the owner's live gateway, and 8787 are refused: harness/ports.py;
harness/parity.py brings one up for a login):

    python3 harness/agent_gateway.py --model claude-fable-5-2 --login claude --ages 4,6,30,55,65 \
        --extend 120 --lazy-extend --replicas 3 --scratch <a new folder> --gateway-port 18520 \
        --extension <the pi-provimux package> --outfile raw/F1.jsonl \
        --budget 3 --price-in 8 --price-cached 0.2 --price-write 16 --price-out 40

Publish (the gateway's account markers become neutral labels such as claude-login-1; ids the provider gives its
answers are dropped; the whole set of files is labelled together, so one account has one label in all of them):

    python3 harness/agent_gateway.py publish --out results/<folder> raw/F1.jsonl raw/S1.jsonl ...

A run first sends Pi's prompt without a block (the baseline), then the control: a sample checked after 30 seconds,
and one more in a fresh session if that one is cold (as harness/probe.py). Every sample is primed once, up front, and
checked once at its age.

The size of the whole prompt (Pi's own prompt and tools plus the block) decides how long some backends keep it
(docs/cache-parity.md, section 1.1), so a run is sized to a whole-prompt target, --prompt-tokens (default 24,000, the
realistic size of a working session), not to a number of words. The block's length is first estimated from the
baseline at 2.5 tokens a word; the control's priming then gives the real tokens per word, and a control that lands
outside 3% of the target is not checked: it is primed once more, in a new session, at the corrected length. A run still
outside 3% stops before any sample is primed. A sample whose priming lands outside 3% is not counted. The target is in
the start line (prompt_tokens) and the block's words in a `size` line. --words N gives a fixed block instead (the
method before 29 November 2026; the start line's prompt_tokens is then null). A run stops at the first answer from an API key (a paid route), at any limit or overage
sign (a refusal that names a quota or limit, a limit header), after four failed requests in a row, or when its
list-price budget is reached. Two runs on one login never overlap: they share a lock in --scratch.

Pi runs with PI_CODING_AGENT_DIR, HOME and TMPDIR inside --scratch, cache warming off, the SSE transport (so that the
relay sees each answer's headers), only the pi-provimux extension, no skills, prompt templates or context files, and
on macOS under sandbox-exec with no file write under the home folder outside --scratch. GT_DRY_DIR=<folder> writes
every model request there instead of sending it (a look at what Pi sends, at no cost).
"""
import argparse
import datetime as dt
try:
    import fcntl
except ImportError:
    fcntl = None
import hashlib
import http.server
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clients import same_model  # noqa: E402  (the probe's rule for a reported model)
import counting_rules as CR  # noqa: E402  (when a run counts; the ages a plan may not jump over)
from counting_rules import late  # noqa: E402  (the one lateness rule of its checks and controls)
import documented_ages as DA  # noqa: E402  (the ages every run checks around a documented lifetime)
import parity_upstream as PU  # noqa: E402  (shared protocol-3 answered_attempt receipt parser)

TOOL = "agent_gateway"
CLIENT_ID = "pi+cliproxyapi"  # the client id of observed.json (providers.dev: agent+cliproxyapi)
import ports  # noqa: E402  (never 8317 or 8787; a scratch gateway on 18500 to 18599)

# The scratch gateway Pi's requests go through: 127.0.0.1 and the port of --gateway-port (18500 to 18599), set by
# parse_args. There is no default: the owner's live gateway (8317) is never measured through.
GATEWAY = None


def gateway():
    if GATEWAY is None:
        raise SystemExit("agent_gateway: no gateway (--gateway-port, a scratch gateway on 18500 to 18599)")
    return GATEWAY
DRY = os.environ.get("GT_DRY_DIR")  # a folder: model requests are written there and never sent
MODEL_PATHS = ("/v1/messages", "/v1/responses", "/v1/chat/completions", "/v1beta/models", "/backend-api/codex/responses")
FIRST_LINE = "groundtruth cache measurement {salt} (an automated test, not a task)."
ASK = "Reply with OK only. Do not use any tools."
SYLL = ["ka", "lo", "mi", "ne", "su", "ta", "ri", "po", "de", "fu", "ga", "hi", "jo", "ku", "ma", "no", "pe", "ra",
        "si", "to", "vu", "we", "ya", "zo", "bi", "ce", "da", "fe", "gu", "ho"]
LIMIT_WORDS = re.compile(r"overage|extra[ _-]usage|usage[ _-]limit|quota|rate[ _-]?limit|limit reached|out of credits"
                         r"|insufficient|billing|exceeded", re.I)
REALISTIC_TOKENS = 24000  # the whole-prompt size of a working session (docs/cache-parity.md, 3.2; the owner's choice)
SIZE_TOLERANCE = 0.03  # a priming counts within 3% of the target
FIRST_TOKENS_PER_WORD = 2.5  # the first estimate of a block's tokens per word (Codex, 27 November 2026: about 2.5)
MIN_BLOCK_WORDS = 100
SECRETISH = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+\S+|[A-Za-z0-9_\-]{32,})")


def gateway_ages(ages_min, login, model, documented=None):
    """(ages in minutes, documented lifetimes in seconds) of a run: the ages asked, with each documented lifetime of
    the login's route and the age after it (harness/documented_ages.py, the rule every kind of run keeps). A plan with
    a jump (an age more than three times the one before it; the first age is free) is refused
    (harness/counting_rules.py). `documented`: more lifetimes, comma-separated durations (providers.dev's)."""
    extra = [DA.seconds(x) for x in (documented or "").split(",") if x.strip()]
    if None in extra:
        raise SystemExit(f"--documented {documented}: durations such as 30m, 1h")
    route = DA.LOGIN_ROUTE.get(login)
    ages_s, lifetimes = DA.plan_ages([round(m * 60, 3) for m in ages_min], route, model, site_documented_s=extra)
    DA.require_documented(ages_s, lifetimes, f"{model} on the {login} login")
    CR.require_dense(ages_s, f"{model} on the {login} login")
    minutes = [s / 60 for s in ages_s]
    return [int(m) if m == int(m) else m for m in minutes], lifetimes


def on_time(rows):
    """{target_age_s: (warm, total)} of the counted, answered and on-time rows: the one tally of what a run checked,
    as the builder will count it."""
    by_age = {}
    for r in rows:
        if r.get("counted") and r.get("warm") is not None and not late(r["age_s"], r["target_age_s"]):
            w, t = by_age.get(r["target_age_s"], (0, 0))
            by_age[r["target_age_s"]] = (w + bool(r["warm"]), t + 1)
    return by_age


def control_tally(controls):
    """(warm, total) of a run's controls that count (counted and on time), for the walk."""
    return next(iter(on_time(controls).values()), (0, 0)) if controls else (0, 0)


def unfinished(results, lifetimes, control=(1, 1)):
    """The documented lifetimes a run warm just below them never checked (a lost or late check), from its on-time
    counted checks: the run is not finished, a continuation must check them (harness/documented_ages.py). None for a
    run that ended at its control: checking them would not change it."""
    if CR.control_missed(control):
        return []
    return DA.unchecked_documented_ages(on_time(results), lifetimes)


def still_needs(results, lifetimes, control=(1, 1)):
    """The ages a run still needs a sample at, {age_s: samples missing}, by the counting rules
    (harness/counting_rules.py, unfinished): its thin ages, the ages a dense plan has over a jump after its value, and
    the documented lifetimes it has not finished with. A continuation of the run takes them."""
    return CR.unfinished(control, on_time(results), lifetimes)


def now_iso(t=None):
    return dt.datetime.fromtimestamp(t if t is not None else time.time(), dt.timezone.utc).isoformat(timespec="milliseconds")


def block(salt, words):
    rnd = random.Random(salt)
    out, line = [], []
    for i in range(words):
        line.append("".join(rnd.choice(SYLL) for _ in range(rnd.randint(2, 4))))
        if len(line) == 12:
            out.append(" ".join(line) + ".")
            line = []
    if line:
        out.append(" ".join(line) + ".")
    return "\n".join(out)


def within_target(size, target):
    """Whether a priming's whole prompt (as the provider counts it) is within 3% of the target."""
    return isinstance(size, int) and size > 0 and abs(size - target) <= SIZE_TOLERANCE * target


def block_words(target, baseline, tokens_per_word):
    """The block's length in words that brings a priming of a prompt whose own part is `baseline` tokens to `target`
    tokens. None when the target leaves no room for a block of MIN_BLOCK_WORDS."""
    if not (baseline and tokens_per_word and tokens_per_word > 0):
        return None
    words = round((target - baseline) / tokens_per_word)
    return words if words >= MIN_BLOCK_WORDS else None


def tokens_per_word(prime_size, baseline, words):
    """The tokens a word of the block costs, as one priming shows it (the first line and the ask ride along)."""
    return (prime_size - baseline) / words if prime_size and baseline and words and prime_size > baseline else None


def answered_by_model(reported, requested):
    """Whether the model an answer names is the requested one: the same id, or that id with a dated snapshot or the
    effort suffix the gateway's id carries (gemini-4-hydrogen-low answered as gemini-4-hydrogen). No name: not known,
    which is no evidence of another model."""
    if not reported:
        return True
    base = re.sub(r"-(?:none|minimal|low|medium|high|xhigh|max)$", "", requested)
    return same_model(reported, requested) or same_model(reported, base)


# --- the relay ----------------------------------------------------------------------------------------------------

def _num(x):
    return x if isinstance(x, int) else 0


def normalise(usage):
    """(input incl. cached, cache_read, cache_write, output) from one usage object of any of the three formats."""
    if not isinstance(usage, dict):
        return None
    if "input_tokens" in usage and ("cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage):
        read, write = _num(usage.get("cache_read_input_tokens")), _num(usage.get("cache_creation_input_tokens"))
        return {"input": _num(usage.get("input_tokens")) + read + write, "cache_read": read, "cache_write": write,
                "output": _num(usage.get("output_tokens"))}
    if "input_tokens" in usage:  # Responses
        det = usage.get("input_tokens_details") or {}
        return {"input": _num(usage.get("input_tokens")), "cache_read": _num(det.get("cached_tokens")),
                "cache_write": None, "output": _num(usage.get("output_tokens"))}
    if "prompt_tokens" in usage:  # Chat Completions
        det = usage.get("prompt_tokens_details") or {}
        return {"input": _num(usage.get("prompt_tokens")), "cache_read": _num(det.get("cached_tokens")),
                "cache_write": _num(det.get("cache_write_tokens")) if "cache_write_tokens" in det else None,
                "output": _num(usage.get("completion_tokens"))}
    if "promptTokenCount" in usage:  # Gemini
        return {"input": _num(usage.get("promptTokenCount")), "cache_read": _num(usage.get("cachedContentTokenCount")),
                "cache_write": None, "output": _num(usage.get("candidatesTokenCount"))}
    return None


def read_answer(raw):
    """The model the answer names, every usage object it carries (raw), the merged usage, and event types."""
    model, usages, types = None, [], []
    anth_start = anth_delta = None
    texts = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line.startswith("{"):
            continue
        texts.append(line)
    if not texts and raw.strip().startswith("{"):
        texts = [raw.strip()]
    for t in texts:
        try:
            ev = json.loads(t)
        except ValueError:
            continue
        typ = ev.get("type")
        if typ:
            types.append(typ)
        if typ == "message_start":
            msg = ev.get("message") or {}
            model = msg.get("model") or model
            anth_start = msg.get("usage")
            usages.append({"event": typ, "usage": anth_start})
        elif typ == "message_delta" and ev.get("usage"):
            anth_delta = ev["usage"]
            usages.append({"event": typ, "usage": anth_delta})
        elif isinstance(ev.get("response"), dict):
            r = ev["response"]
            model = r.get("model") or model
            if r.get("usage"):
                usages.append({"event": typ, "usage": r["usage"]})
        else:
            if ev.get("model"):
                model = ev.get("model") or model
            if ev.get("modelVersion"):
                model = ev["modelVersion"]
            for k in ("usage", "usageMetadata"):
                if isinstance(ev.get(k), dict) and ev[k]:
                    usages.append({"event": typ or "chunk", "usage": ev[k]})
    merged = None
    if anth_start is not None or anth_delta is not None:
        u = dict(anth_start or {})
        for k, v in (anth_delta or {}).items():
            if v is not None:
                u[k] = v
        merged = normalise(u)
    elif usages:
        merged = normalise(usages[-1]["usage"])
    return model, usages, merged, sorted(set(types))


class _BoundedStreamBuffer:
    """Bounded head+tail response buffer that also retains any mid-stream `provimux.answered_attempt` SSE frame,
    so streams larger than 4 MB never drop terminal protocol-3 receipts or closing usage events."""

    def __init__(self, head_bytes=512 * 1024, tail_bytes=512 * 1024, mid_receipt_bytes=64 * 1024):
        self.head_bytes = head_bytes
        self.tail_bytes = tail_bytes
        self.mid_receipt_bytes = mid_receipt_bytes
        self.head = bytearray()
        self.tail = bytearray()
        self.mid_receipts = bytearray()
        self.truncated = False
        self._sse_carry = bytearray()

    def append(self, chunk):
        if not chunk:
            return
        if not self.truncated:
            need = self.head_bytes - len(self.head)
            if need > 0:
                self.head += chunk[:need]
                chunk = chunk[need:]
            if not chunk:
                return
            self.tail += chunk
            if len(self.tail) > self.tail_bytes:
                overflow = len(self.tail) - self.tail_bytes
                evicted = bytes(self.tail[:overflow])
                del self.tail[:overflow]
                self.truncated = True
                self._sse_carry = bytearray(self.head[-8192:])
                self._scan_evicted(evicted)
            return
        if len(chunk) >= self.tail_bytes:
            self._scan_evicted(bytes(self.tail))
            self._scan_evicted(chunk[:-self.tail_bytes])
            self.tail = bytearray(chunk[-self.tail_bytes:])
        else:
            self.tail += chunk
            overflow = len(self.tail) - self.tail_bytes
            if overflow > 0:
                evicted = bytes(self.tail[:overflow])
                del self.tail[:overflow]
                self._scan_evicted(evicted)

    def _scan_evicted(self, data):
        if len(self.mid_receipts) >= self.mid_receipt_bytes:
            return
        buf = bytes(self._sse_carry) + data
        parts = re.split(rb"\r\n\r\n|\n\n|\r\n\n|\n\r\n", buf)
        self._sse_carry = bytearray(parts.pop()[-8192:]) if parts else bytearray()
        for frame in parts:
            if b"provimux.answered_attempt" in frame:
                self._keep_receipt(frame)

    def _keep_receipt(self, frame):
        if len(self.mid_receipts) + len(frame) + 2 <= self.mid_receipt_bytes:
            if self.mid_receipts:
                self.mid_receipts += b"\n\n"
            self.mid_receipts += frame

    def decode(self):
        if not self.truncated:
            return (bytes(self.head) + bytes(self.tail)).decode("utf-8", "replace")
        pieces = [bytes(self.head)]
        if self.mid_receipts:
            pieces.append(bytes(self.mid_receipts))
        if self._sse_carry:
            joined = bytes(self._sse_carry) + bytes(self.tail[:8192])
            first_frame = re.split(rb"\r\n\r\n|\n\n|\r\n\n|\n\r\n", joined, maxsplit=1)[0]
            if b"provimux.answered_attempt" in first_frame:
                pieces.append(first_frame)
        pieces.append(bytes(self.tail))
        return b"\n\n".join(pieces).decode("utf-8", "replace")


class Relay:
    """One loopback relay to the gateway for one Pi process: forwards every request as it is, streams the answer
    back, and records what the answer says about who answered and what it used."""

    def __init__(self):
        self.records = []
        relay = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def handle_any(self):
                t0 = time.time()
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                rec = {"t_start": now_iso(t0), "method": self.command, "path": self.path.split("?")[0],
                       "query": ("?" + self.path.split("?", 1)[1]) if "?" in self.path else ""}
                if body:
                    rec["request_bytes"] = len(body)
                    rec["request_sha256"] = hashlib.sha256(body).hexdigest()[:16]
                    try:
                        plain = body
                        if (self.headers.get("Content-Encoding") or "").lower() == "zstd":
                            from compression import zstd
                            plain = zstd.decompress(body)
                            rec["request_encoding"] = "zstd"
                        jb = json.loads(plain)
                        rec["requested_model"] = jb.get("model")
                        rec["stream"] = jb.get("stream")
                        s = json.dumps(jb)
                        rec["cache_control_ttls"] = sorted(set(re.findall(r'"ttl": "([^"]+)"', s)))
                        rec["cache_control_marks"] = s.count('"cache_control"')
                        for k in ("prompt_cache_key", "prompt_cache_retention", "previous_response_id"):
                            if k in jb:
                                rec[k] = "<set>" if k != "prompt_cache_retention" else jb[k]
                    except Exception:  # noqa: BLE001
                        pass
                if DRY and self.command == "POST":
                    with open(os.path.join(DRY, "dry-%d.json" % int(t0 * 1000)), "wb") as f:
                        f.write(body)
                    rec.update(status=400, error="dry run", t_end=now_iso())
                    relay.records.append(rec)
                    data = b'{"error":{"type":"invalid_request_error","message":"dry run"}}'
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                    self.close_connection = True
                    return
                fwd = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "content-length",
                                                                                 "accept-encoding", "keep-alive")}
                fwd["Host"] = "%s:%d" % gateway()
                fwd["Accept-Encoding"] = "identity"
                if body:
                    fwd["Content-Length"] = str(len(body))
                try:
                    # through ports.open_url as every request of the harness: no proxy, no redirect followed, the
                    # destination checked where it connects; an error status is passed on as it came
                    r = ports.open_url(urllib.request.Request("http://%s:%d%s" % (*gateway(), self.path),
                                                              data=body or None, headers=fwd, method=self.command),
                                       timeout=600)
                except urllib.error.HTTPError as e:
                    r = e
                except Exception as e:  # noqa: BLE001
                    rec.update(status=None, error="relay: " + type(e).__name__, t_end=now_iso())
                    relay.records.append(rec)
                    self.send_error(502)
                    return
                if 300 <= r.status < 400:
                    # the relay never passes a redirect on: Pi would follow it (Node's fetch), and the scratch
                    # gateway has no reason to send one (harness/ports.py)
                    r.close()
                    rec.update(status=r.status, error="relay: a redirect, refused", t_end=now_iso())
                    relay.records.append(rec)
                    self.send_error(502, "the relay passes no redirect on")
                    return
                rec["status"] = r.status
                hdrs = list(r.headers.items())
                hl = {k.lower(): v for k, v in hdrs}
                rec["account"] = hl.get("x-provimux-account")
                rec["auth_kind"] = hl.get("x-cpa-auth-kind")
                rec["auth_provider"] = hl.get("x-cpa-auth-provider")
                rec["header_names"] = sorted(hl)
                rec["limit_headers"] = {k: v for k, v in hl.items()
                                        if re.search(r"ratelimit|overage|quota|limit|retry|usage", k)}
                self.send_response(r.status)
                for k, v in hdrs:
                    if k.lower() in ("transfer-encoding", "connection", "content-length", "keep-alive"):
                        continue
                    self.send_header(k, v)
                self.send_header("Connection", "close")
                self.end_headers()
                buf = _BoundedStreamBuffer()
                while True:
                    chunk = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
                    if not chunk:
                        break
                    buf.append(chunk)
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except OSError:
                        break
                self.close_connection = True
                rec["t_end"] = now_iso()
                text = buf.decode()
                if not rec["account"]:
                    acct, acct_err = PU.response_receipt_account(text, hl)
                    if acct is not None:
                        rec["account"] = acct
                    elif acct_err:
                        rec["account_error"] = acct_err
                if rec["path"].startswith(MODEL_PATHS) or rec["method"] == "POST":
                    model, usages, merged, types = read_answer(text)
                    rec.update(answer_model=model, usage_raw=usages, usage=merged, event_types=types)
                    if r.status >= 400 or "error" in types:
                        rec["error_text"] = SECRETISH.sub("<redacted>", text[:600])
                    if LIMIT_WORDS.search(text) and (r.status >= 400 or "error" in types):
                        rec["limit_sign"] = True
                if any(LIMIT_WORDS.search(k + " " + str(v)) for k, v in rec["limit_headers"].items()):
                    rec["limit_header_sign"] = True
                relay.records.append(rec)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = handle_any

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


# --- Pi -----------------------------------------------------------------------------------------------------------

def package_version(folder):
    with open(os.path.join(folder, "package.json")) as f:
        return json.load(f)["version"]


def sandbox_profile(scratch):
    home = os.path.realpath(os.path.expanduser("~"))
    return ('(version 1)(allow default)(deny file-write* (subpath "%s"))'
            '(allow file-write* (subpath "%s"))' % (home, os.path.realpath(scratch))) + ports.sandbox_rules()


class Pi:
    def __init__(self, a, key):
        self.a, self.key = a, key
        self.agent = os.path.join(a.scratch, "agent-" + re.sub(r"[^A-Za-z0-9.-]", "_", a.model))
        self.sessions = os.path.join(a.scratch, "sessions")
        self.work = os.path.join(a.scratch, "work")
        for d in (self.agent, self.sessions, self.work, os.path.join(a.scratch, "home"), os.path.join(a.scratch, "tmp")):
            os.makedirs(d, mode=0o700, exist_ok=True)
        settings = os.path.join(self.agent, "settings.json")
        want = {"cacheWarming": "off", "transport": "sse", "defaultThinkingLevel": a.thinking, "quietStartup": True}
        with open(settings, "w") as f:
            json.dump(want, f)

    def env(self, port):
        e = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        e.update(HOME=os.path.join(self.a.scratch, "home"), TMPDIR=os.path.join(self.a.scratch, "tmp"),
                 PI_CODING_AGENT_DIR=self.agent, PI_SKIP_VERSION_CHECK="1", PROVIMUX_BASE_URL=f"http://127.0.0.1:{port}",
                 PROVIMUX_API_KEY=self.key, PROVIMUX_FAST="false")
        return e

    def run(self, session, text):
        with Relay() as relay:
            argv = ["pi", "-p", "--no-extensions", "-e", self.a.extension, "--no-skills", "--no-prompt-templates",
                    "--no-context-files", "--session-dir", self.sessions, "--session-id", session,
                    "--model", f"provimux/{self.a.model}", "--thinking", self.a.thinking, text]
            argv = ports.sandboxed(argv, sandbox_profile(self.a.scratch), "agent_gateway: Pi")
            t0 = time.time()
            try:
                p = subprocess.run(argv, env=self.env(relay.port), cwd=self.work, capture_output=True, text=True,
                                   timeout=600, stdin=subprocess.DEVNULL)
                code, out, err = p.returncode, p.stdout, p.stderr
            except subprocess.TimeoutExpired:
                code, out, err = "timeout", "", ""
            t1 = time.time()
        calls = [r for r in relay.records if r["method"] == "POST" and r["path"].startswith(MODEL_PATHS)]
        others = [{"method": r["method"], "path": r["path"], "status": r.get("status")} for r in relay.records
                  if r not in calls]
        redact = lambda s: SECRETISH.sub("<redacted>", (s or "")[-400:])  # noqa: E731
        return {"t_start": now_iso(t0), "t0": t0, "t_end": now_iso(t1), "exit": code, "stdout": redact(out).strip(),
                "stderr": redact(err).strip() if code else "", "requests": calls, "other_requests": others}


# --- the run ------------------------------------------------------------------------------------------------------

class Run:
    def __init__(self, a):
        self.a = a
        key = os.environ.get("PROVIMUX_API_KEY")
        if not key:
            raise SystemExit("PROVIMUX_API_KEY is not set")
        self.key = key
        self.pi = Pi(a, key)
        self.out = open(a.outfile, "a", buffering=1)
        self.lockfile = open(os.path.join(a.scratch, f"login-{a.login}.lock"), "a")
        self.stop_reason = None
        self.target = self.words = None
        self.fails = 0
        self.cost = 0.0
        self.tokens = {"requests": 0, "input": 0, "cache_read": 0, "cache_write": 0, "output": 0}

    def log(self, rec):
        rec.setdefault("model", self.a.model)
        rec.setdefault("login", self.a.login)
        self.out.write(json.dumps(rec) + "\n")

    def accounts(self):
        req = urllib.request.Request("http://%s:%d/v1/models?include=accounts" % gateway(),
                                     headers={"Authorization": "Bearer " + self.key})
        data = json.load(ports.open_url(req, timeout=30))["data"]
        m = next((x for x in data if x["id"] == self.a.model), None)
        if not m:
            raise SystemExit(f"{self.a.model}: not listed by the gateway")
        accts = m.get("accounts") or []
        intended = sorted({x["account"] for x in accts if x.get("provider") == self.a.login and x.get("kind") == "oauth"})
        return accts, intended

    def invoke(self, role, sample, text):
        if fcntl is None:
            ports.require_mac("agent_gateway")
            raise SystemExit("agent_gateway: refused: file locking requires POSIX fcntl")
        fcntl.flock(self.lockfile, fcntl.LOCK_EX)  # one request at a time on this login, across models
        try:
            res = self.pi.run(sample, text)
        finally:
            fcntl.flock(self.lockfile, fcntl.LOCK_UN)
        reqs = res["requests"]
        rec = {"kind": "request", "role": role, "sample": sample, **{k: v for k, v in res.items() if k != "t0"}}
        rec["calls"] = len(reqs)
        last = reqs[-1] if reqs else {}
        rec["account"] = last.get("account")
        rec["answer_model"] = last.get("answer_model")
        rec["usage"] = last.get("usage")
        rec["status"] = last.get("status")
        signs = [r for r in reqs if r.get("limit_sign") or r.get("limit_header_sign")]
        kinds = {r.get("auth_kind") for r in reqs if r.get("auth_kind")}
        if signs:
            self.stop_reason = "limit or overage sign in an answer"
        if "apikey" in kinds:
            self.stop_reason = "an API key (paid route) answered"
        self.spend(reqs)
        if self.cost > self.a.budget:
            self.stop_reason = f"list-price budget reached ({self.cost:.2f} of {self.a.budget:.2f} USD)"
        ok = res["exit"] == 0 and last.get("status") == 200 and rec["usage"]
        self.fails = 0 if ok else self.fails + 1
        if self.fails >= 4:
            self.stop_reason = "four failed requests in a row"
        return rec, res["t0"]

    def spend(self, reqs):
        a = self.a
        for r in reqs:
            u = r.get("usage") or {}
            if not u:
                continue
            self.tokens["requests"] += 1
            w = u.get("cache_write") or 0
            fresh = max(u["input"] - u["cache_read"] - w, 0)
            for k, v in (("input", u["input"]), ("cache_read", u["cache_read"]), ("cache_write", w), ("output", u["output"])):
                self.tokens[k] += v
            self.cost += (fresh * a.price_in + u["cache_read"] * a.price_cached + w * a.price_write
                          + u["output"] * a.price_out) / 1e6

    def warm(self, prime, check):
        u, pu = check.get("usage") or {}, prime.get("usage") or {}
        if not u or not pu or self.baseline is None:
            return None
        blk = max(pu["input"] - self.baseline, 0)  # the block, as the provider counts it
        return u["cache_read"] >= self.baseline + blk / 2

    def counted(self, prime, check):
        why = []
        for name, r in (("prime", prime), ("check", check)):
            if r["calls"] != 1:
                why.append(f"{name}: {r['calls']} model requests")
            if r.get("status") != 200 or not r.get("usage"):
                why.append(f"{name}: no answer (status {r.get('status')}, exit {r.get('exit')})")
            if r.get("account") not in self.intended:
                why.append(f"{name}: answered by {r.get('account')} (not the intended login)")
        for name, r in (("prime", prime), ("check", check)):
            if not answered_by_model(r.get("answer_model"), self.a.model):
                why.append(f"{name}: the answer names another model ({r.get('answer_model')})")
        if prime.get("account") and check.get("account") and prime["account"] != check["account"]:
            why.append("prime and check answered by different accounts")
        size = (prime.get("usage") or {}).get("input")
        if self.target and size and not within_target(size, self.target):
            why.append(f"prime: a whole prompt of {size} tokens, outside 3% of the target {self.target}")
        return (not why), why

    def main(self):
        import parity as PAR
        a = self.a
        accts, self.intended = self.accounts()
        self.target = a.prompt_tokens if a.words is None else None
        if getattr(a, "scratch", None):
            pi_ver = PAR.pi_version(a.scratch, run=subprocess.run) or ""
        else:
            import tempfile
            with tempfile.TemporaryDirectory(prefix="gt-ag-ver-") as tmp_scratch:
                pi_ver = PAR.pi_version(tmp_scratch, run=subprocess.run) or ""
        self.log({"kind": "start", "tool": TOOL, "client": CLIENT_ID, "t": now_iso(), "accounts": accts, "intended": self.intended, "ages_min": a.ages,
                  "documented_s": a.documented_s,
                  "extend_min": a.extend, "replicas": a.replicas, "prompt_tokens": self.target, "words": a.words,
                  "thinking": a.thinking,
                  "pi": pi_ver,
                  "provimux": subprocess.run(["provimux", "-v"], capture_output=True, text=True).stdout.strip()[:120],
                  "pi_provimux": package_version(a.extension),
                  "transport": "sse", "cache_warming": "off"})
        if not self.intended:
            raise SystemExit("no login of that kind serves the model")
        time.sleep(a.delay)
        tag = uuid.uuid4().hex[:8]
        # baseline: Pi's own prompt without a block
        b, _ = self.invoke("baseline", f"gt-{tag}-base", ASK)
        self.log(b)
        self.baseline = (b.get("usage") or {}).get("input")
        if self.stop_reason or not self.baseline:
            return self.end(self.stop_reason or "no baseline")
        if self.target:
            self.words = block_words(self.target, self.baseline, FIRST_TOKENS_PER_WORD)
            if not self.words:
                return self.end(f"the target of {self.target} tokens leaves no room for a block beside Pi's own "
                                f"prompt ({self.baseline} tokens)")
        else:
            self.words = a.words

        def prime(sid):
            text = FIRST_LINE.format(salt=sid) + "\n\n" + block(sid, self.words) + "\n\n" + ASK
            r, t0 = self.invoke("prime", sid, text)
            self.log(r)
            return r, t0

        def check(sid, pr, t0, age_s, role="check"):
            r, t1 = self.invoke(role, sid, ASK)
            r["target_age_s"] = age_s
            r["age_s"] = round(t1 - t0, 1)
            ok, why = self.counted(pr, r)
            r["counted"], r["not_counted_because"] = ok, why
            r["warm"] = self.warm(pr, r)
            r["prime_usage"] = pr.get("usage")
            r["baseline_input"] = self.baseline
            self.log(r)
            return r

        # control: primed, checked at 30 s; a cold one gets one more, in a fresh session (as harness/probe.py). With a
        # target, a control primed outside 3% of it is not checked: it is primed once more, in a new session, at the
        # length its priming shows is right; one still outside 3% stops the run before any sample is primed.
        k, cold, invalid, corrected = 0, 0, 0, False
        self.controls = []  # every control checked, for the walk (control_tally: counted and on time only)
        while True:
            cid = f"gt-{tag}-c{k}"
            k += 1
            cp, ct0 = prime(cid)
            if self.stop_reason:
                return self.end(self.stop_reason)
            size = (cp.get("usage") or {}).get("input")
            if self.target and size and not within_target(size, self.target):  # unanswered: checked, not counted
                was = self.words
                words = block_words(self.target, self.baseline, tokens_per_word(size, self.baseline, was))
                self.log({"kind": "size", "sample": cid, "target": self.target, "baseline": self.baseline,
                          "words": was, "prime_tokens": size, "within": False})
                if corrected or not words:
                    return self.end(f"the priming is outside 3% of the target of {self.target} tokens "
                                    f"({size} tokens at {was} words){' after one correction' if corrected else ''}")
                self.log({"kind": "not-checked", "sample": cid, "target_age_s": 30,
                          "reason": f"its priming ({size} tokens) is outside 3% of the target: primed again at {words} words"})
                self.words, corrected = words, True
                continue
            time.sleep(max(0, ct0 + 30 - time.time()))
            c = check(cid, cp, ct0, 30, role="control")
            self.controls.append(c)
            if self.stop_reason:
                return self.end(self.stop_reason)
            # Only a control the builder will count (counted, answered, on time: on_time) lets the run go on: a late
            # one is no control, and the samples primed after it would be refused with the file.
            valid = next(iter(on_time([c]).values()), None)
            if valid and valid[0]:
                break
            if valid:
                cold += 1
                if cold == 2:
                    return self.end("no observable cache: both controls cold")
                continue
            invalid += 1
            self.log({"kind": "not-counted-control", "sample": cid, "age_s": c.get("age_s"),
                      "reason": "late" if c.get("counted") and c.get("warm") is not None else "not counted",
                      "then": "primed again" if invalid < 2 else "the run stops"})
            if invalid == 2:
                return self.end("no valid control: two controls were late or not counted, so no sample is primed")
        self.log({"kind": "size", "sample": cid, "target": self.target, "baseline": self.baseline, "words": self.words,
                  "prime_tokens": size, "within": within_target(size, self.target) if self.target else None})
        # every sample primed once, up front (the extension's too, so no 2-hour wait after 65 minutes)
        plan = [(age, r) for age in a.ages + ([a.extend] if a.extend and not a.lazy_extend else [])
                for r in range(a.replicas)]
        primed = []
        for age, rep in plan:
            sid = f"gt-{tag}-{age}m-{rep}"
            pr, t0 = prime(sid)
            primed.append({"sid": sid, "age": age, "prime": pr, "t0": t0})
            if self.stop_reason:
                return self.end(self.stop_reason)
            time.sleep(a.gap)
        primed.sort(key=lambda s: s["t0"] + s["age"] * 60)
        results = self.results = {}
        for s in primed:
            if s["age"] == a.extend:
                last = [r for (age, _), r in results.items() if age == max(a.ages) and r.get("counted")]
                if not any(r.get("warm") for r in last):
                    self.log({"kind": "not-checked", "sample": s["sid"], "target_age_s": s["age"] * 60,
                              "reason": f"no counted {max(a.ages)}-minute check read the cache"})
                    continue
            time.sleep(max(0, s["t0"] + s["age"] * 60 - time.time()))
            results[(s["age"], s["sid"])] = check(s["sid"], s["prime"], s["t0"], s["age"] * 60)
            if self.stop_reason:
                return self.end(self.stop_reason)
        if a.extend and a.lazy_extend:
            last = [r for (age, _), r in results.items() if age == max(a.ages) and r.get("counted")]
            if not any(r.get("warm") for r in last):
                self.log({"kind": "not-primed", "target_age_s": a.extend * 60,
                          "reason": f"no counted {max(a.ages)}-minute check read the cache"})
                return self.end("done")
            ext = []
            for rep in range(a.replicas):
                sid = f"gt-{tag}-{a.extend}m-{rep}"
                pr, t0 = prime(sid)
                ext.append((sid, pr, t0))
                if self.stop_reason:
                    return self.end(self.stop_reason)
                time.sleep(a.gap)
            for sid, pr, t0 in ext:
                time.sleep(max(0, t0 + a.extend * 60 - time.time()))
                check(sid, pr, t0, a.extend * 60)
                if self.stop_reason:
                    return self.end(self.stop_reason)
        return self.end("done")

    def end(self, why):
        if why == "done":
            results = list(getattr(self, "results", {}).values())
            control = control_tally(getattr(self, "controls", []))
            for L in unfinished(results, self.a.documented_s, control):
                self.log({"kind": "unfinished", "documented_age_s": L,
                          "reason": f"warm below the documented {DA.label(L)}, which no counted check reached: a "
                                    "continuation of this run must check it"})
                print(f"{self.a.model}: not finished: the documented {DA.label(L)} is still to be checked", flush=True)
            needs = still_needs(results, self.a.documented_s, control)
            if needs:
                self.log({"kind": "still-needs", "ages_s": {str(age): n for age, n in needs.items()},
                          "reason": "thin ages, ages over a jump, or a documented lifetime not finished "
                                    "(harness/counting_rules.py): a continuation of this run must check them"})
                print(f"{self.a.model}: not finished: still needs "
                      + ", ".join(f"{DA.label(age)} x{n}" for age, n in needs.items()), flush=True)
        self.log({"kind": "end", "t": now_iso(), "reason": why, "used": self.tokens,
                  "list_price_usd": round(self.cost, 4)})
        print(f"{self.a.model}: {why}", flush=True)


# --- publishing ---------------------------------------------------------------------------------------------------

MARKER = re.compile(r"\b[as]\.[a-z0-9]{20}\b")


def account_labels(rows):
    """One neutral label per account marker over all the rows given: <provider>-<login|apikey>-<n>, numbered per
    provider and kind, the accounts that answered first (in order of first answer), then the others as listed."""
    seen = []
    for r in rows:
        for q in r.get("requests") or []:
            if q.get("account") and q["account"] not in seen:
                seen.append(q["account"])
    info = {}
    for r in rows:
        for x in r.get("accounts") or []:
            info.setdefault(x["account"], x)
            if x["account"] not in seen:
                seen.append(x["account"])
    labels, count = {}, {}
    for m in seen:
        x = info.get(m)
        if not x:
            raise SystemExit("an answer names an account that no account list of these files holds: not labelled")
        provider = re.sub(r"^openai-compatible-", "", x.get("provider") or "unknown")
        kind = "login" if x.get("kind") == "oauth" else "apikey"
        n = count[(provider, kind)] = count.get((provider, kind), 0) + 1
        labels[m] = f"{provider}-{kind}-{n}"
    return labels


def public_row(row, labels):
    """A row with every account marker replaced by its label, and the ids a provider gives its answers (the usage
    attribution of the Responses API, keyed by message id) dropped. Refuses a row that still holds a marker."""
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items() if k != "attribution"}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str):
            return labels.get(x, x)
        return x
    out = walk(row)
    if out.get("kind") == "start":
        out.setdefault("tool", TOOL)
        out.setdefault("client", CLIENT_ID)
        out["accounts_note"] = "labels stand for the gateway's account markers"
    left = MARKER.findall(json.dumps(out))
    if left:
        raise SystemExit(f"a row still holds {len(left)} account marker(s) after labelling: not written")
    return out


def publish(argv):
    ap = argparse.ArgumentParser(prog="agent_gateway.py publish")
    ap.add_argument("--out", required=True, help="the results folder")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    rows = {f: [json.loads(x) for x in open(f) if x.strip()] for f in a.files}
    labels = account_labels([r for rs in rows.values() for r in rs])
    os.makedirs(a.out, exist_ok=True)
    for f, rs in rows.items():
        with open(os.path.join(a.out, os.path.basename(f)), "w") as out:
            for r in rs:
                out.write(json.dumps(public_row(r, labels)) + "\n")
    for m, label in sorted(labels.items(), key=lambda kv: kv[1]):
        print(label)


def parse_args(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--login", required=True, help="the provider of the intended login in include=accounts")
    ap.add_argument("--ages", required=True, help="minutes, comma-separated; each documented lifetime of the login's "
                                                   "route and the age after it are always added")
    ap.add_argument("--documented", help="more documented lifetimes, e.g. 30m (providers.dev's)")
    ap.add_argument("--extend", type=float, default=0, help="minutes; checked only if a counted last-age check was warm")
    ap.add_argument("--replicas", type=int, default=3)
    size = ap.add_mutually_exclusive_group()
    size.add_argument("--prompt-tokens", type=int, default=REALISTIC_TOKENS,
                      help="the whole prompt at priming, as the provider counts it (default %(default)s); the block is "
                           "sized to it within 3%%")
    size.add_argument("--words", type=int, default=None,
                      help="a fixed block of this many words instead of a whole-prompt target")
    ap.add_argument("--thinking", default="low")
    ap.add_argument("--delay", type=float, default=0)
    ap.add_argument("--gap", type=float, default=2)
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--gateway-port", type=int, required=True,
                    help="the scratch gateway's port on 127.0.0.1: 18500 to 18599, never 8317 or 8787")
    ap.add_argument("--extension", required=True, help="the pi-provimux package Pi loads")
    ap.add_argument("--outfile", required=True)
    ap.add_argument("--budget", type=float, required=True, help="USD at list prices; the run stops when it is reached")
    ap.add_argument("--lazy-extend", action="store_true", help="prime the extension only after a warm last age")
    for k in ("in", "cached", "write", "out"):
        ap.add_argument(f"--price-{k}", type=float, required=True, help="USD per million tokens")
    a = ap.parse_args(argv)
    global GATEWAY
    GATEWAY = ("127.0.0.1", ports.check_port(a.gateway_port, "--gateway-port"))
    a.ages = [float(x) if "." in x else int(x) for x in a.ages.split(",")]
    a.ages, a.documented_s = gateway_ages(a.ages, a.login, a.model, a.documented)
    a.extend = int(a.extend) if a.extend == int(a.extend) else a.extend
    if a.extend:  # the extension is one more age of the plan: no jump to it either
        CR.require_dense([round(m * 60, 3) for m in a.ages + [a.extend]], f"{a.model} on the {a.login} login")
    if a.words is None and a.prompt_tokens <= 0:
        ap.error("--prompt-tokens must be a positive number of tokens")
    return a


def main():
    if sys.argv[1:2] == ["publish"]:
        return publish(sys.argv[2:])
    a = parse_args(sys.argv[1:])
    ports.require_mac("agent_gateway")   # Pi runs under sandbox-exec
    Run(a).main()


if __name__ == "__main__":
    main()
