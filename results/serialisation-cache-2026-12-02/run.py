#!/usr/bin/env python3
"""Does a re-serialised conversation miss OpenAI's prompt cache after an idle gap?

Direct HTTP to https://api.openai.com/v1/responses with the owner's OpenAI key (<client-home>/keys.env, OPENAI_API_KEY, as
harness/parity.py's credential_env; never printed or written). The day rule is harness/day.py's.

The prompt: unique first line (per arm and round) + fixed instructions + 6 function tools, then a conversation of
20 tool calls: user message, then 20 x (assistant message whose output_text carries "logprobs": [], function_call
with spaced JSON arguments, function_call_output of a file's text), then a final user message. Fixed
prompt_cache_key per arm, no retention option (prompt_cache_options absent), store false.

Arms (each: send, wait, resend):
  A  resend byte-identical after 18 min
  B  resend with every function_call's arguments compacted (separators "," ":") after 18 min
  C  as B after 5 min
  D  resend with only "logprobs" removed from the assistant messages after 18 min
The wait is measured from the first answer's arrival to the second request's send.

    python3 run.py --round 1 --model gpt-6.2-sol --arms A,B,C,D [--go]
Without --go: builds the bodies and prints their sizes and the first difference of each resend; sends nothing.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import random
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "harness"))
import day as DAY  # noqa: E402
import ports as PORTS  # noqa: E402

URL = "https://api.openai.com/v1/responses"
WAIT_S = {"A": 18 * 60, "B": 18 * 60, "C": 5 * 60, "D": 18 * 60}
# $ per million: input, cache read, write 30m, write 12h, output
# (providers.dev /api/v3/readings/openai, dataset 6f655a7669755a93, 2027-01-01; standard global <= 272k)
PRICES = {
    "gpt-6.2-sol": (2, 0.1, 2.5, 5, 10),
    "gpt-6.2-astra": (8, 0.4, 10, 20, 40),
    "gpt-6.3-astra": (8, 0.4, 10, 20, 40),
    "gpt-6.1-terra": (1, 0.05, 1.25, 2.5, 5),
}
BUDGET_USD = 2.9   # hard stop across rounds (spent.json beside this file)
SPENT = os.path.join(HERE, "spent.json")
RAW = os.path.join(HERE, "raw.jsonl")
LOCK = threading.Lock()
IN_FLIGHT_USD = 0.0

WORDS = ("const let return if else for while function class import export from async await new this value key "
         "index item list map set get put path file line offset limit read write edit bash result error status "
         "cache token prompt request response session model usage input output tool call args json string number "
         "object array true false null undefined parse stringify buffer stream chunk encode decode hash prefix "
         "suffix window retry timeout socket connect close open handle event emit listen config option default").split()


def key():
    g = os.environ.get("GROUNDTRUTH_CLIENT_HOME") or os.path.expanduser("~/groundtruth-clients")
    path = os.path.join(g, "keys.env")
    if os.stat(path).st_mode & 0o077:
        raise SystemExit("keys.env is readable by others: refused")
    for line in open(path):
        k, _, v = line.strip().partition("=")
        if k == "OPENAI_API_KEY" and v.strip().strip('"'):
            return v.strip().strip('"')
    raise SystemExit("no OPENAI_API_KEY in keys.env")


def file_text(rng, i, lines):
    out = [f"// src/module_{i:02d}.ts"]
    for n in range(lines):
        ws = [rng.choice(WORDS) for _ in range(rng.randint(4, 11))]
        num = rng.randint(0, 99999)
        out.append(f"{n + 1:4d}\t{'  ' * rng.randint(0, 3)}{ws[0]} {'_'.join(ws[1:3])}({', '.join(ws[3:])}) = {num};")
    return "\n".join(out)


TOOLS = [
    {"type": "function", "name": n, "description": d, "strict": False,
     "parameters": {"type": "object", "properties": p, "required": list(p)[:1], "additionalProperties": False}}
    for n, d, p in [
        ("read", "Read the contents of a file. Output is truncated to 2000 lines. Use offset/limit for large files.",
         {"path": {"type": "string"}, "offset": {"type": "number"}, "limit": {"type": "number"}}),
        ("bash", "Execute a bash command in the current working directory. Returns stdout and stderr.",
         {"command": {"type": "string"}, "timeout": {"type": "number"}}),
        ("edit", "Edit a single file using exact text replacement.",
         {"path": {"type": "string"}, "oldText": {"type": "string"}, "newText": {"type": "string"}}),
        ("write", "Write content to a file. Creates the file if it doesn't exist, overwrites if it does.",
         {"path": {"type": "string"}, "content": {"type": "string"}}),
        ("grep", "Search file contents for a pattern. Returns matching lines with file paths and line numbers.",
         {"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string"}}),
        ("ls", "List directory contents, sorted alphabetically, with a trailing / for directories.",
         {"path": {"type": "string"}, "limit": {"type": "number"}}),
    ]]


def conversation(lines_per_file):
    """The fixed conversation (the same for every arm: the unique first line keeps the arms' caches apart)."""
    rng = random.Random(20261202)
    base = ("You are a coding assistant working in a TypeScript repository. Use the tools to inspect files and run "
            "commands. Be concise. ") + " ".join(rng.choice(WORDS) for _ in range(2200))
    items = [{"type": "message", "role": "user",
              "content": [{"type": "input_text", "text": "Read the twenty modules under src/ and summarise them."}]}]
    for i in range(20):
        items.append({"type": "message", "role": "assistant", "status": "completed",
                      "content": [{"type": "output_text", "text": f"Reading module {i:02d} next.", "annotations": [],
                                   "logprobs": []}]})
        args = {"path": f"src/module_{i:02d}.ts", "offset": 1, "limit": 2000}
        items.append({"type": "function_call", "call_id": f"call_gtsc_{i:02d}", "name": "read",
                      "arguments": json.dumps(args)})   # spaced: ", " and ": "
        items.append({"type": "function_call_output", "call_id": f"call_gtsc_{i:02d}",
                      "output": file_text(rng, i, lines_per_file)})
    items.append({"type": "message", "role": "user",
                  "content": [{"type": "input_text", "text": "Reply with the single word OK."}]})
    return base, items


def body(first_line, cache_key, model, base, items):
    return {"model": model, "instructions": first_line + "\n" + base, "tools": TOOLS, "input": items,
            "prompt_cache_key": cache_key, "store": False, "stream": False,
            "reasoning": {"effort": "low"}, "max_output_tokens": 64}


def compacted(items):
    out = json.loads(json.dumps(items))
    for it in out:
        if it["type"] == "function_call":
            it["arguments"] = json.dumps(json.loads(it["arguments"]), separators=(",", ":"))
    return out


def no_logprobs(items):
    out = json.loads(json.dumps(items))
    for it in out:
        if it["type"] == "message" and it["role"] == "assistant":
            for c in it["content"]:
                c.pop("logprobs", None)
    return out


def encode(b):
    return json.dumps(b).encode()


def first_diff(a, b):
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


def usage_row(u, model):
    det = (u or {}).get("input_tokens_details") or {}
    wd = det.get("cache_write_tokens_details") or {}
    inp, read, out = u.get("input_tokens") or 0, det.get("cached_tokens") or 0, u.get("output_tokens") or 0
    w = det.get("cache_write_tokens") or 0
    w30, w12 = wd.get("ttl_30m_tokens") or 0, wd.get("ttl_12h_tokens") or 0
    p = PRICES[model]
    other = max(0, inp - read - w)
    usd = (read * p[1] + w30 * p[2] + w12 * p[3] + (w - w30 - w12) * p[2] + other * p[0] + out * p[4]) / 1e6
    return {"input": inp, "cached_tokens": read, "cache_write_tokens": w, "ttl_30m_tokens": w30,
            "ttl_12h_tokens": w12, "output": out, "usd": round(usd, 5)}


def public_answer(ans):
    """Public summary of a Responses answer without raw provider object IDs (resp_, msg_, req_)."""
    if not isinstance(ans, dict):
        return None
    if "error" in ans:
        err = ans["error"]
        if isinstance(err, dict):
            return {"error": {k: err.get(k) for k in ("type", "code", "param", "message")}}
        return {"error": str(err)}
    texts = []
    for item in ans.get("output") or []:
        if isinstance(item, dict):
            for c in item.get("content") or []:
                if isinstance(c, dict) and isinstance(c.get("text"), str):
                    texts.append(c["text"])
    return {
        "model": ans.get("model"),
        "status": ans.get("status"),
        "prompt_cache_options": ans.get("prompt_cache_options"),
        "output_text": "".join(texts)[:200] if texts else None,
    }


def spent():
    try:
        with open(SPENT) as f:
            return json.load(f)["usd"]
    except (OSError, ValueError, KeyError):
        return 0.0


def add_spent(usd):
    with open(SPENT, "w") as f:
        json.dump({"usd": round(spent() + usd, 5)}, f)


def send(day, k, b, model, worst_usd):
    global IN_FLIGHT_USD
    with LOCK:
        if spent() + IN_FLIGHT_USD + worst_usd > BUDGET_USD:
            return None, (f"budget: {spent():.3f} spent + {IN_FLIGHT_USD:.3f} in flight "
                          f"+ {worst_usd:.3f} worst case > {BUDGET_USD}")
        if not day.may_send():
            return None, "day rule: past 20:30"
        IN_FLIGHT_USD += worst_usd
    data = encode(b)
    req = urllib.request.Request(URL, data=data, method="POST",
                                 headers={"Authorization": f"Bearer {k}", "Content-Type": "application/json"})
    t = time.time()
    try:
        with PORTS.open_url(req, timeout=day.timeout(300)) as r:
            status, ans, hdr = r.status, json.loads(r.read()), dict(r.headers)
    except urllib.error.HTTPError as e:
        status, hdr = e.code, dict(e.headers)
        try:
            ans = json.loads(e.read())
        except ValueError:
            ans = None
    except BaseException:
        with LOCK:
            IN_FLIGHT_USD = max(0.0, IN_FLIGHT_USD - worst_usd)
        raise
    u = usage_row((ans or {}).get("usage") or {}, model) if status == 200 else None
    with LOCK:
        IN_FLIGHT_USD = max(0.0, IN_FLIGHT_USD - worst_usd)
        if u:
            add_spent(u["usd"])
    return {"status": status, "answer": ans, "usage": u, "has_request_id": bool(hdr.get("x-request-id")),
            "sent_t": t, "answered_t": time.time(), "body_sha256": hashlib.sha256(data).hexdigest(),
            "body_bytes": len(data)}, None


def record(row):
    with LOCK:
        with open(RAW, "a") as f:
            f.write(json.dumps(row) + "\n")


def iso(t):
    return DAY.local(t).isoformat(timespec="seconds")


def arm_run(arm, rnd, model, day, k, base, items, nonce, say):
    first_line = f"GT serialisation-cache round {rnd} arm {arm} model {model} nonce {nonce}"
    ck = f"gt-sc-r{rnd}-{arm}-{model}-{nonce}"
    b1 = body(first_line, ck, model, base, items)
    second_items = {"A": items, "B": compacted(items), "C": compacted(items), "D": no_logprobs(items)}[arm]
    b2 = body(first_line, ck, model, base, second_items)
    worst = 2 * 46000 * PRICES[model][2] / 1e6 + 2 * 64 * PRICES[model][4] / 1e6
    prev_answered = None
    for step, b in (("first", b1), ("second", b2)):
        if step == "second":
            wait = WAIT_S[arm] - (time.time() - prev_answered)
            say(f"{arm} r{rnd}: waiting {wait:.0f} s")
            time.sleep(max(0, wait))
        r, why = send(day, k, b, model, worst if step == "first" else worst / 2)
        if r is None:
            say(f"{arm} r{rnd} {step}: not sent: {why}")
            record({"round": rnd, "arm": arm, "step": step, "model": model, "not_sent": why, "t": iso(time.time())})
            return
        u = r["usage"]
        row = {"round": rnd, "arm": arm, "step": step, "model": model, "prompt_cache_key": ck,
               "first_line": first_line, "idle_s": round(r["sent_t"] - prev_answered, 1) if step == "second" else None,
               "sent": iso(r["sent_t"]), "answered": iso(r["answered_t"]), "status": r["status"],
               "has_request_id": r["has_request_id"], "body_sha256": r["body_sha256"], "body_bytes": r["body_bytes"],
               "first_byte_diff_vs_first": first_diff(encode(b1), encode(b)) if step == "second" else None,
               "usage": u, "answer": public_answer(r["answer"])}
        record(row)
        say(f"{arm} r{rnd} {step}: status {r['status']} usage {u}")
        if r["status"] != 200:
            return
        prev_answered = r["answered_t"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, required=True)
    ap.add_argument("--model", default="gpt-6.2-sol", choices=sorted(PRICES))
    ap.add_argument("--arms", default="A,B,C,D")
    ap.add_argument("--lines", type=int, default=88)
    ap.add_argument("--go", action="store_true")
    ap.add_argument("--count", action="store_true", help="POST /v1/responses/input_tokens once (no generation)")
    a = ap.parse_args()
    if a.count:
        why = DAY.refusal(time.time())
        if why:
            raise SystemExit(why)
        base, items = conversation(a.lines)
        b = body("GT serialisation-cache count " + secrets.token_hex(4), "gt-sc-count", a.model, base, items)
        for f in ("store", "stream", "max_output_tokens", "prompt_cache_key"):
            b.pop(f)
        req = urllib.request.Request(URL + "/input_tokens", data=encode(b), method="POST",
                                     headers={"Authorization": f"Bearer {key()}", "Content-Type": "application/json"})
        try:
            print(PORTS.open_url(req, timeout=60).read().decode())
        except urllib.error.HTTPError as e:
            print(e.code, e.read().decode()[:500])
        return
    arms = a.arms.split(",")
    base, items = conversation(a.lines)
    if not a.go:
        b1 = encode(body("X", "k", a.model, base, items))
        for arm, its in (("B/C", compacted(items)), ("D", no_logprobs(items))):
            b2 = encode(body("X", "k", a.model, base, its))
            print(f"{arm}: {len(b1)} -> {len(b2)} bytes, first difference at byte {first_diff(b1, b2)}")
        print(f"chars: instructions {len(base)}, input {len(json.dumps(items))}")
        return
    # one run at a time: a second process (a doubled launch) exits here before sending anything
    import fcntl
    lockf = open(os.path.join(HERE, f".run-{a.model}.lock"), "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("another run.py holds the lock: this one sends nothing")
    t0 = time.time()
    why = DAY.refusal(t0, t0 + max(WAIT_S[x] for x in arms) + 600, who=f"round {a.round}")
    if why:
        raise SystemExit(why)
    day = DAY.Day(t0)
    k = key()
    nonce = secrets.token_hex(4)

    def say(s):
        with LOCK:
            print(f"{dt.datetime.now():%H:%M:%S} {s}", flush=True)

    # one sample body (round 1's arm B, first step) kept for inspection: the conversation is synthetic
    sample = os.path.join(HERE, f"body-r{a.round}-{a.model}-first.json.gz")
    with gzip.open(sample, "wb") as f:
        f.write(encode(body(f"GT serialisation-cache round {a.round} arm <arm> model {a.model} nonce {nonce}",
                            "<key>", a.model, base, items)))
    ts = []
    for arm in arms:
        th = threading.Thread(target=arm_run, args=(arm, a.round, a.model, day, k, base, items, nonce, say))
        th.start()
        ts.append(th)
        time.sleep(3)
    for th in ts:
        th.join()
    say(f"done; spent so far ${spent():.4f}")


if __name__ == "__main__":
    main()
