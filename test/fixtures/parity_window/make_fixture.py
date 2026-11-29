#!/usr/bin/env python3
"""The real-shape fixture of a cache-parity window (test/test_parity_window_replay.py), made from a window's private
scratch folder under <G>, with every identifying value replaced.

    python3 test/fixtures/parity_window/make_fixture.py <G>/parity/<window> test/fixtures/parity_window/<name> \
        --rounds 4

The output has a scratch folder's layout (`raw.jsonl`, `records/`, `pmx/writable/logs/`), so that
`harness/parity.py replay --scratch <it>` reads it as it reads a window's. It takes the window's `raw.jsonl` (the rows of the chosen samples), the `session` arm's recorder files
(`records/*-session-*.jsonl`) and the scratch gateway's request logs (`pmx/writable/logs`) of the `gw` and `session`
arms, for the baselines, the controls and the rounds below `--rounds`. Nothing of it is read into this repository but
what passes the rules below; the source folder is only read.

**What is replaced.** The window's tag (in every session id, cache key and prompt) by `--tag`; every header value but
an allow-list of plain ones (transport, status, method, URL path, the weekly meter's percentage and reset); in every
JSON value (bodies, frames, recorder rows), every string but an allow-list of enumerated keys (`type`, `model`,
`status`, ...) and the harness's own fixed texts: ids (response, item, safety, request), the account marker, the
system prompt, tool descriptions, the random words of a block. A replaced value gets a placeholder that is the same
wherever the value was the same (so a check's prefix still equals its priming's, and a priming and its check still
name one account), and keeps an id's prefix (`resp_`, `msg_`). The block's words are cut to one placeholder word,
and a tool list to its first two tools (the same two everywhere).
Every replaced value is then looked for in the output, and the run fails if one is found.
"""
import argparse
import hashlib
import json
import os
import re
import sys

KEEP_HEADERS = {"version", "url", "method", "downstream transport", "upstream transport", "timestamp", "upstream url",
                "http method", "status", "content-type", "upgrade", "connection", "accept", "accept-encoding",
                "cache-control", "pragma", "sec-fetch-mode", "openai-beta", "originator", "content-encoding",
                "transfer-encoding", "sec-websocket-version", "sec-websocket-extensions", "x-content-type-options",
                "x-codex-primary-used-percent", "x-codex-primary-reset-after-seconds", "x-codex-primary-reset-at",
                "x-codex-primary-window-minutes", "x-codex-secondary-used-percent",
                "x-codex-secondary-reset-after-seconds", "x-codex-secondary-reset-at",
                "x-codex-secondary-window-minutes", "date", "x-cpa-auth-kind", "x-cpa-auth-provider", "vary",
                "access-control-allow-headers", "access-control-allow-methods", "access-control-allow-origin",
                "access-control-expose-headers", "x-provimux-model", "x-provimux-model-basis", "x-provimux-model-sent",
                "x-provimux-entry"}
# headers whose value is the session id (the tag is replaced in them, nothing else)
SID_HEADERS = {"session-id", "x-client-request-id", "thread-id"}
KEEP_KEYS = {"type", "model", "object", "status", "role", "effort", "summary", "verbosity", "tool_choice",
             "service_tier", "phase", "truncation", "cpa_auth_kind", "cpa_auth_provider", "provimux_model",
             "provimux_model_basis", "provimux_model_sent", "provimux_entry", "ev", "event", "name", "include",
             "kind", "arm", "role_hint", "outcome", "size", "client", "route", "lifetime", "tool", "reason", "t",
             "primed", "transport", "auth_kinds", "names", "header_names", "error_kind", "context_compression",
             "format", "action", "openai_beta", "not_counted_because", "header", "usage_url", "reference",
             "arms", "rounds_from", "stop", "short", "refused", "detail", "required", "additionalProperties",
             "auth_kind", "auth_provider", "media_type", "encoding"}
# the harness's own fixed texts (harness/probe.py, harness/parity.py)
KEEP_TEXTS = {"Reply with OK only. Do not use any tools.", "OK", ""}
ID_PREFIX = re.compile(r"^([a-z]{1,8}_)[A-Za-z0-9]+$")
ID_KEY = re.compile(r"^(msg|rs|resp|fc|call|item|ws)_[A-Za-z0-9]{8,}$")
HEADER_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9 -]*): ?(.*)$")
DOC = re.compile(r"(<doc>\n)(.*?)(\n</doc>)", re.S)


class Anon:
    def __init__(self, real_tag, fake_tag):
        self.real, self.fake = real_tag, fake_tag
        self.map = {}          # an original value -> its placeholder
        self.n = {}
        self.accounts = {}

    def _new(self, kind):
        self.n[kind] = self.n.get(kind, 0) + 1
        return self.n[kind]

    def ph(self, v, kind="v"):
        if v not in self.map:
            m = ID_PREFIX.match(v)
            if m:
                self.map[v] = f"{m.group(1)}fixture{self._new(m.group(1)):06d}"
            else:
                self.map[v] = f"<{kind}-{self._new(kind)}>"
        return self.map[v]

    def account(self, v):
        if v not in self.accounts:
            self.accounts[v] = f"codex-login-{len(self.accounts) + 1}"
            self.map[v] = self.accounts[v]
        return self.accounts[v]

    def tagged(self, s):
        """A text that names the window's samples: the tag replaced, a block's words cut to one placeholder."""
        s = s.replace(self.real, self.fake)

        def cut(m):
            words = m.group(2)
            if words not in self.map:
                self.map[words] = "words" + hashlib.sha256(words.encode()).hexdigest()[:8]
            return m.group(1) + self.map[words] + m.group(3)
        return DOC.sub(cut, s)

    def string(self, key, v):
        if key in KEEP_KEYS or v in KEEP_TEXTS:
            return v.replace(self.real, self.fake)
        if key == "account" and v in ("own-login", "login"):
            return v      # the harness's names of an arm's own login, not an account
        if key in ("provimux_account", "account") and v and not v.startswith("gw:"):
            return self.account(v)
        if key == "account" and v.startswith("gw:"):
            return "gw:" + ",".join(self.hashed_account(x) for x in v[3:].split(","))
        if key == "account_hash":
            return self.ph(v, "account-hash")
        if self.real in v:
            return self.tagged(v)
        return self.ph(v, key or "v")

    def hashed_account(self, h):
        """A `gw:` account in raw.jsonl is the first 12 hex digits of the label's SHA-256 (harness/parity.py's h12):
        the same hash of its placeholder."""
        for real, fake in self.accounts.items():
            if hashlib.sha256(real.encode()).hexdigest()[:12] == h:
                return hashlib.sha256(fake.encode()).hexdigest()[:12]
        return self.ph(h, "account-hash")

    def json(self, o, key=None):
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                nk = self.ph(k, "id") if ID_KEY.match(k) else k
                if k in ("limit_headers",) and isinstance(v, dict):
                    out[nk] = {h: x for h, x in v.items() if h in KEEP_HEADERS}
                    continue
                if k == "drivers":
                    continue      # versions and the checkouts' paths: not needed by a replay
                if k == "tools" and isinstance(v, list):
                    v = v[:2]     # the same two tools wherever the list is: the fingerprints stay equal
                out[nk] = self.json(v, k)
            return out
        if isinstance(o, list):
            return [self.json(x, key) for x in o]
        if isinstance(o, str):
            return self.string(key, o)
        return o

    # a gateway log -------------------------------------------------------------------------------------------------
    def log(self, text):
        out = []
        for line in text.split("\n"):
            if line.startswith("{"):
                out.append(self.json_line(line))
            elif line.startswith("data: {"):
                out.append("data: " + self.json_line(line[6:]))
            elif line.startswith(("===", "event: ", "Event: ", "Timestamp: ", "Headers:", "Body:")) or not line.strip():
                out.append(line)
            elif line.startswith("websocket: close"):
                out.append("websocket: close 1000 (normal)")
            else:
                m = HEADER_LINE.match(line)
                if not m:
                    out.append("<line>")
                    continue
                k, v = m.group(1), m.group(2)
                kl = k.lower()
                if kl in KEEP_HEADERS:
                    nv = v.replace(self.real, self.fake)
                elif kl in SID_HEADERS and self.real in v:
                    nv = v.replace(self.real, self.fake)
                elif kl == "x-provimux-account":
                    nv = self.account(v)
                else:
                    nv = self.ph(v, "header") if v else v
                out.append(f"{k}: {nv}")
        return "\n".join(out)

    def json_line(self, s):
        try:
            o = json.loads(s)
        except ValueError:
            return "<not json>"
        return json.dumps(self.json(o), ensure_ascii=False)


def selected(label, rounds):
    """The samples of the fixture, by their public name: the baselines, the controls, rounds below `rounds`."""
    m = re.search(r"-r(\d+)$", label)
    if m:
        return int(m.group(1)) < rounds
    return "-base" in label or "-c-" in label


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("source")
    ap.add_argument("out")
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--tag", default="fx0129aa")
    a = ap.parse_args(argv)
    raw = [json.loads(x) for x in open(os.path.join(a.source, "raw.jsonl"))]
    real = next(r["tag"] for r in raw if r.get("kind") == "start")
    an = Anon(real, a.tag)
    pre = f"gt-{real}-"

    def keep_sid(sid):
        return bool(sid) and sid.startswith(pre) and selected(sid[len(pre):], a.rounds)

    out_logs = os.path.join(a.out, "pmx", "writable", "logs")   # where a window's scratch folder has them
    os.makedirs(out_logs, exist_ok=True)
    os.makedirs(os.path.join(a.out, "records"), exist_ok=True)
    # the gateway's logs first: they name the accounts, which the records and raw.jsonl hash
    logs = os.path.join(a.source, "pmx", "writable", "logs")
    n_logs = 0
    for f in sorted(os.listdir(logs)):
        if f.startswith("main") or not f.endswith(".log"):
            continue
        text = open(os.path.join(logs, f), errors="replace").read()
        found = sorted(set(re.findall(re.escape(pre) + r"[a-z0-9-]+", text)), key=len)
        sid = found[-1] if found else None
        if not keep_sid(sid):
            continue
        n_logs += 1
        with open(os.path.join(out_logs, f"{n_logs:03d}.log"), "w") as o:
            o.write(an.log(text))
    n_rec = 0
    recs = os.path.join(a.source, "records")
    for f in sorted(os.listdir(recs)):
        m = re.match(re.escape(pre) + r"(session-[a-z0-9-]+?)-session-(\d+)\.jsonl$", f)
        if not m or not selected(m.group(1), a.rounds):
            continue
        n_rec += 1
        rows = [an.json(json.loads(x)) for x in open(os.path.join(recs, f)) if x.strip()]
        with open(os.path.join(a.out, "records", f.replace(real, a.tag)), "w") as o:
            o.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    out = []
    for r in raw:
        k = r.get("kind")
        if k in ("request", "sample") and not keep_sid(r.get("sample")):
            continue
        if k in ("upstream", "end", "result", "extend", "gateway"):
            continue      # the window's own conclusions, which a replay makes again
        out.append(an.json(r))
    with open(os.path.join(a.out, "raw.jsonl"), "w") as o:
        o.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out))
    # every replaced value, looked for in what was written
    written = ""
    for d, _, fs in os.walk(a.out):
        for f in fs:
            if f != os.path.basename(__file__):
                written += open(os.path.join(d, f)).read()
    # (a plain lowercase word, as `default`, is an enumerated value that may also stand where it was kept)
    leaks = [v for v, p in an.map.items() if len(v) >= 6 and v != p and not re.match(r"^[a-z_]{1,16}$", v)
             and v in written]
    if real in written or leaks:
        print(f"refused: {len(leaks)} replaced value(s) still in the output", file=sys.stderr)
        return 1
    print(f"fixture: {n_logs} logs, {n_rec} session records, {len(out)} raw rows; {len(an.map)} values replaced, "
          f"{len(an.accounts)} account(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
