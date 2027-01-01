"""Offline publication of synthetic Google windows, through the real manifest reader."""
from collections import Counter
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "scripts"), str(HERE)]
import build_observed as B
import export_public_window as E
import parity
from test_google_c2 import MODEL, stock

PRIVATE = "NeverPublishThis"
WINDOW = "1" * 32
GATEWAY = "gw:" + "a" * 12


def stamp(seconds):
    return (datetime(2026, 12, 16, tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat()


def first(rows, **fields):
    return next(r for r in rows if all(r.get(k) == v for k, v in fields.items()))


def fixture(c3, stopped=False, ladder_s=None):
    """A C3 window, or a C4 one: the quick ladder with its misses, or the ages `ladder_s`, warm throughout."""
    model = MODEL if c3 else "gemini-4-carbon"
    clients = B.C3.CLIENTS if c3 else {"pi": "pi"}
    ages, rounds = ([600, 900], 12) if c3 else (list(ladder_s or parity.ULTRA_LADDERS["quick"]), 3)
    warm_from = {} if c3 or ladder_s else {300: 1, 450: 1, 600: 2}     # the first round whose check is warm
    ladder = json.dumps(stock()).encode()
    versions = {"pi": "1.10.0"}
    start = dict(kind="start", tag=PRIVATE, tool="parity", t=stamp(0), model=model, arms=list(clients),
                 route="google-api" if c3 else "google-ai-ultra", ages_s=ages, rounds=rounds, round_gap_s=120,
                 reference="pi", effort="low", size="real", real_tokens=24000, extend=False, small=False,
                 drivers={a: dict(arm=a, client=c) for a, c in clients.items()})
    if c3:
        versions.update(pi_provimux="105.1.8", provimux="8.1.20-pmx.2")
        start.update(cost_mode=B.C3.MODE, c2_sha256=hashlib.sha256(ladder).hexdigest(), c3_window=WINDOW)
    raw = [dict(kind="gateway", settings=PRIVATE), dict(kind="versions", versions=versions), start,
           dict(kind="sizes", real=24000, target=24000, baselines=dict.fromkeys(clients, 1500))]
    turns, samples = [], []
    calls = Counter()

    def request(arm, suffix, role, t, tokens=24000, cached=0):
        label = f"{arm}-{suffix}"
        usage = dict(input=tokens, cache_read=cached)
        r = dict(kind="request", arm=arm, role=role, t=stamp(t), sample=f"gt-{PRIVATE}-{label}", client=clients[arm],
                 account=GATEWAY if arm == "gw" else "login", auth_kinds=[], calls=1, ok=True, model_ok=True, transport_ok=True, efforts=["low"],
                 limit_sign=False, limit_headers={"retry-after": PRIVATE, PRIVATE: PRIVATE},
                 usage=dict(usage, cache_write=0, extra=PRIVATE), response_statuses=[200], spend_usd=PRIVATE)
        if c3:
            r.update(requested_model=model, answer_model=model)
        raw.append(r)
        calls[arm] += 1
        if arm == "gw":
            turns.append(dict(sample=label, arm=arm, c3_confirmed=True, c3_window=WINDOW, effort="low",
                              role="control-prime" if suffix.startswith("c-") and role == "prime" else role,
                              usage=usage, answer_model=model, private=PRIVATE,
                              upstream=dict(path=f"/v1beta/models/{model}:streamGenerateContent",
                                            format="generate-content", transport="sse", attempts=1, status=200)))
        return r["sample"]

    for arm in clients:
        request(arm, "base", "baseline", 0, 1500)
        for i, tokens in enumerate([25484, 24000], 1):
            request(arm, f"c-{i}", "prime", i, tokens)
            raw.append(dict(kind="sizing", arm=arm, control=i, target=24000, priming_tokens=tokens))
        request(arm, "c-2", "control", 32, cached=22000)
        raw.append(dict(kind="control", arm=arm, control=1, age_s=30, warm=True))
        for rnd in range(rounds):
            for age in ages:
                suffix, t = f"real-{age}s-r{rnd}", 60 + rnd * 120
                sid = request(arm, suffix, "prime", t)
                s = dict(kind="sample", sample=sid, arm=arm, round=rnd, size="real", target_tokens=24000,
                         age_s=age, prime_sent=True, primed=stamp(t))
                if stopped and rnd == rounds - 1 and age == ages[-1]:
                    s.update(outcome="not checked", not_counted_because=[PRIVATE])
                else:
                    cached = 22000 if rnd >= warm_from.get(age, 0) else 0
                    request(arm, suffix, "check", t + age, cached=cached)
                    s.update(outcome="counted", warm=bool(cached), check_cache_read=cached,
                             real_age_s=age, priming_tokens=24000, not_counted_because=[])
                samples.append(s)
    if c3:
        raw.append(dict(kind="upstream", rows=len(turns), requests_made={"gw": len(turns)},
                        logs_without_a_sample=0, missing=[], every_prime_and_check_has_its_row=True))
    raw.extend(samples)
    reason = PRIVATE if stopped else "done"
    raw.append(dict(kind="end", t=stamp(3000 + ages[-1]), stopped=stopped, samples=len(samples), rounds_planned=rounds,
                    observable=dict.fromkeys(clients, True), efforts_sent={a: {"low": n} for a, n in calls.items()},
                    outcomes=Counter(s["outcome"] for s in samples), comparisons=[PRIVATE], reason=reason))
    raw.append(dict(kind="result", result="stopped" if stopped else "done", reason=reason,
                    upstream={"complete": True} if c3 else None))
    for r in raw:
        r.update(prompt=PRIVATE, answer=PRIVATE, future_field={PRIVATE: PRIVATE}, path="/tmp/" + PRIVATE)
    return raw, turns, ladder


class PublicWindow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.private = self.root / "private"
        self.private.mkdir()
        (self.root / B.MANIFEST).parent.mkdir()
        self.output = self.root / "window.json"

    def write(self, raw, turns, ladder):
        for name, rows in (("raw.jsonl", raw), ("upstream-public.jsonl", turns)):
            if rows:
                (self.private / name).write_text("".join(json.dumps(r) + "\n" for r in rows))
        if turns:
            (self.private / "c3-forecast.json").write_text(json.dumps(dict(account=GATEWAY, c3_window=WINDOW)))
            (self.private / "c3-ladder.json").write_bytes(ladder)
            (self.root / "probe.json").write_bytes(ladder)

    def build(self, runs):
        (self.root / B.MANIFEST).write_text(json.dumps(dict(runs=runs, limits=[], excluded=[])))
        with patch.object(B, "ROOT", str(self.root)):
            return {r["id"]: r for r in B.build()["cache"]}

    def arms(self):
        common = dict(route="google-api", model=MODEL)
        return [dict(common, id="parent", file="probe.json", client="direct")] + [
            dict(common, id=arm, arm=arm, file=self.output.name, c2_run="parent") for arm in ("pi", "gw")]

    def test_direct_and_deterministic(self):
        self.write(*fixture(False))
        E.export(self.private, self.output)
        again = self.root / "second.json"
        E.export(self.private / "raw.jsonl", again)
        self.assertEqual(self.output.read_bytes(), again.read_bytes())
        self.assertNotIn(PRIVATE, self.output.read_text())
        rows = json.loads(self.output.read_text())
        self.assertTrue(all(r["kind"] != "upstream" and r.get("arm") != "gw" for r in rows))
        self.assertEqual(first(rows, kind="request")["limit_headers"], ["retry-after"])
        self.assertEqual(sum(r["kind"] == "request" for r in rows), 28)
        direct = dict(id="direct", route="google-ai-ultra", model="gemini-4-carbon", file=self.output.name, arm="pi")
        e = self.build([direct])["direct"]
        with self.assertRaises(SystemExit):
            self.build([dict(direct, options={"reasoning": "high"})])
        self.assertEqual((e["counts"], e["all_warm_through_s"], e["first_miss_s"]), (True, 150, 300))
        self.assertEqual([(c["warm"], c["total"]) for c in e["checks"]], [(3, 3), (2, 3), (2, 3), (1, 3)])
        self.assertFalse(e["proof"]["met"])

    def test_join_all_setup_and_timed_turns(self):
        self.write(*fixture(True))
        self.output = self.root / "window.jsonl"
        E.export(self.private, self.output)
        self.assertNotIn(PRIVATE, self.output.read_text())
        self.assertEqual(sum("c3_confirmed" in r for r in E.read_rows(self.output)), 52)
        runs = self.arms()
        entries = self.build(runs)
        for arm in ("pi", "gw"):
            self.assertTrue(entries[arm]["proof"]["met"])
            self.assertEqual([x["total"] for x in entries[arm]["checks"]], [12, 12])
        (self.root / "other.jsonl").write_bytes(self.output.read_bytes())
        for bad in (runs[:2], runs[1:], runs[:2] + [dict(runs[2], file="other.jsonl")],
                    runs[:2] + [dict(runs[2], c2_run="wrong")]):
            with self.assertRaises(SystemExit):
                self.build(bad)

    def test_stopped(self):
        self.write(*fixture(True, stopped=True))
        E.export(self.private, self.output)
        self.assertNotIn(PRIVATE, self.output.read_text())
        entries = self.build(self.arms())
        for arm in ("pi", "gw"):
            self.assertEqual(entries[arm]["not_counted"], 1)
            self.assertEqual([x["total"] for x in entries[arm]["checks"]], [12, 11])

    def test_stopped_before_dispatch_and_false_stop(self):
        raw, turns, ladder = fixture(False, stopped=True)
        s = first(raw, outcome="not checked")
        raw.remove(first(raw, kind="request", role="prime", sample=s["sample"]))
        del s["prime_sent"], s["primed"]
        s["outcome"] = "not primed"
        end = first(raw, kind="end")
        end.update(efforts_sent={"pi": {"low": 26}}, outcomes={"counted": 11, "not primed": 1})
        self.write(raw, turns, ladder)
        rows = E.public_window(self.private)
        self.assertNotIn(PRIVATE, json.dumps(rows))
        self.assertEqual(first(rows, outcome="not primed")["not_counted_because"], ["excluded"])
        end.update(stopped=False, reason="done")
        first(raw, kind="result").update(result="done", reason="done")
        self.write(raw, turns, ladder)
        with self.assertRaises(ValueError):
            E.export(self.private, self.output)

    def test_fractional_c3_requests_and_whole_second_sample_and_end(self):
        raw, turns, ladder = fixture(True)
        for q in raw:
            if q["kind"] == "request":
                q["t"] = q["t"].replace("+00:00", ".123456+00:00")
        end = first(raw, kind="end")
        end["t"] = stamp(60 + 11 * 120 + 900)
        self.write(raw, turns, ladder)
        E.export(self.private, self.output)
        self.assertIn(".123456+00:00", self.output.read_text())
        self.assertEqual(self.build(self.arms())["gw"]["not_counted"], 0)
        sample = first(raw, kind="sample")
        for recorded in (stamp(59), stamp(60.123457)):
            sample["primed"] = recorded
            self.write(raw, turns, ladder)
            with self.assertRaises(ValueError):
                E.public_window(self.private)
        sample["primed"] = stamp(60.123456)
        end["t"] = stamp(60 + 11 * 120 + 900.1)
        self.write(raw, turns, ladder)
        with self.assertRaises(ValueError):
            E.public_window(self.private)

    def test_c4_tenths_must_fit_the_truncated_timestamps(self):
        raw, turns, ladder = fixture(False)
        s = first(raw, kind="sample", age_s=150)
        first(raw, kind="control")["age_s"] = 30.1
        s["real_age_s"] = 150.1
        self.write(raw, turns, ladder)
        self.assertEqual(first(E.public_window(self.private), kind="sample")["real_age_s"], 150.1)
        for age in (149.9, 150.11, 151.1):
            s["real_age_s"] = age
            self.write(raw, turns, ladder)
            with self.subTest(age=age), self.assertRaises(ValueError):
                E.public_window(self.private)

    def test_private_attribution_is_checked_before_redaction(self):
        for c3, arm, patch in (
                (False, "pi", dict(account=GATEWAY)), (False, "pi", dict(auth_kinds=["apikey"])),
                (True, "pi", dict(account=GATEWAY)), (True, "pi", dict(auth_kinds=["apikey"])),
                (True, "gw", dict(account="login")), (True, "gw", dict(account="gw:" + "b" * 12)),
                (True, "gw", dict(auth_kinds=["oauth"]))):
            raw, turns, ladder = fixture(c3)
            for q in raw:
                if q["kind"] == "request" and q["arm"] == arm:
                    q.update(patch)
            self.write(raw, turns, ladder)
            with self.subTest(c3=c3, arm=arm, patch=patch), self.assertRaises(ValueError):
                E.public_window(self.private)
        raw, turns, ladder = fixture(True)
        first(raw, arm="gw", kind="request")["auth_kinds"] = ["apikey"]
        self.write(raw, turns, ladder)
        self.assertNotIn(GATEWAY, json.dumps(E.public_window(self.private)))
        (self.private / "c3-forecast.json").write_text(json.dumps(dict(account=GATEWAY, c3_window="2" * 32)))
        with self.assertRaises(ValueError):
            E.public_window(self.private)

    def test_request_cap_matches_dispatches_including_calibration(self):
        raw, turns, ladder = fixture(False)
        end = first(raw, kind="end")
        cap = dict(max_requests=28, requests_sent=28, requests_refused_by_cap=0)
        end["request_cap"] = cap
        self.write(raw, turns, ladder)
        self.assertNotIn("request_cap", first(E.public_window(self.private), kind="end"))
        for changes in (dict(requests_sent=27), dict(max_requests=27), dict(requests_refused_by_cap=-1),
                        dict(requests_refused_by_cap=1), dict(requests_sent=28.0)):
            end["request_cap"] = dict(cap, **changes)
            self.write(raw, turns, ladder)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                E.public_window(self.private)

    def test_collapsed_rounds_and_late_setup(self):
        for c3 in (False, True):
            raw, turns, ladder = fixture(c3)
            for s in raw:
                if s["kind"] == "sample":
                    s["primed"] = stamp(60)
                    first(raw, sample=s["sample"], role="prime")["t"] = stamp(60)
                    first(raw, sample=s["sample"], role="check")["t"] = stamp(60 + s["age_s"])
            self.write(raw, turns, ladder)
            with self.assertRaisesRegex(ValueError, "rounds"):
                E.public_window(self.private)
            raw, turns, ladder = fixture(c3)
            control = first(raw, kind="request", role="control")
            first(raw, sample=control["sample"], role="prime")["t"] = stamp(2300)
            control["t"] = stamp(2330)
            self.write(raw, turns, ladder)
            with self.assertRaisesRegex(ValueError, "setup"):
                E.public_window(self.private)

    def test_every_ultra_ladder_is_one_setting_and_the_newest_stands(self):
        runs = []
        for day, (name, ages) in enumerate(parity.ULTRA_LADDERS.items(), 16):
            self.write(*fixture(False, ladder_s=ages))
            output = self.root / f"{name}.json"
            E.export(self.private, output)
            output.write_text(output.read_text().replace("2026-12-16T", f"2026-12-{day}T"))
            runs.append(dict(id=name, route="google-ai-ultra", model="gemini-4-carbon", file=output.name, arm="pi"))
            entries = self.build(runs)
            self.assertEqual([c["age_s"] for c in entries[name]["checks"]], list(ages))
            self.assertEqual({k: entries[name][k] for k in ("counts", "all_warm_through_s", "first_miss_s",
                                                            "thin_ages_s", "unchecked_between_s", "not_counted")},
                             dict(counts=True, all_warm_through_s=ages[-1], first_miss_s=None, thin_ages_s=[],
                                  unchecked_between_s=None, not_counted=0))
            self.assertEqual([n for n, e in entries.items() if e["stands"]], [name])
        self.assertEqual(len({e["setting_id"] for e in entries.values()}), 1)

    def test_c4_refuses_other_ages_and_rounds(self):
        extended = parity.ULTRA_LADDERS["extended"]
        for ages in ([150, 300, 1800], [150, 300, 450, 600, 700], extended[:-1], extended[::-1]):
            self.write(*fixture(False, ladder_s=ages))
            with self.subTest(ages=ages), self.assertRaisesRegex(ValueError, "invalid C4 direct window"):
                E.public_window(self.private)
        raw, turns, ladder = fixture(False, ladder_s=extended)
        for rounds in (2, 12):
            first(raw, kind="start")["rounds"] = first(raw, kind="end")["rounds_planned"] = rounds
            self.write(raw, turns, ladder)
            with self.subTest(rounds=rounds), self.assertRaisesRegex(ValueError, "invalid Google campaign design"):
                E.public_window(self.private)

    def test_c4_judge_retains_and_validates_excluded_counters(self):
        raw, turns, ladder = fixture(False)
        s = first(raw, kind="sample")
        pr = first(raw, sample=s["sample"], role="prime")
        cr = first(raw, sample=s["sample"], role="check")
        pr["usage"]["input"] = 25000
        window = parity.Window(first(raw, kind="start"), {"pi": None}, lambda r: None)
        window.baseline = first(raw, kind="sizes")["baselines"]
        window.judge(s, dict(pr, t0=60), cr, 210)
        self.assertEqual((s["outcome"], s["warm"], s["check_cache_read"]), ("not counted", True, 22000))
        first(raw, kind="end")["outcomes"] = {"counted": 11, "not counted": 1}
        self.write(raw, turns, ladder)
        E.export(self.private, self.output)
        entry = self.build([dict(id="direct", route="google-ai-ultra", model="gemini-4-carbon",
                                 file=self.output.name, arm="pi")])["direct"]
        self.assertEqual((entry["not_counted"], entry["checks"][0]["total"]), (1, 2))
        for warm, read in ((None, None), (False, 22000), (True, 21000)):
            s.update(warm=warm, check_cache_read=read)
            self.write(raw, turns, ladder)
            with self.assertRaises(ValueError):
                E.public_window(self.private)

    def test_missing_duplicate_or_mismatched_gateway_turns(self):
        raw, turns, ladder = fixture(True)
        for role in ("baseline", "control-prime", "control", "prime", "check"):
            for action in ("drop", "duplicate", "wrong window", "wrong usage", "wrong sample", "not confirmed"):
                rows = copy.deepcopy(turns)
                turn = first(rows, role=role)
                if action == "drop":
                    rows.remove(turn)
                elif action == "duplicate":
                    rows.append(turn)
                elif action == "wrong window":
                    turn["c3_window"] = "2" * 32
                elif action == "wrong usage":
                    turn["usage"]["input"] += 1
                elif action == "wrong sample":
                    turn["sample"] = "gw-real-900s-r99"
                else:
                    turn["c3_confirmed"] = False
                self.write(raw, rows, ladder)
                with self.subTest(role=role, action=action), self.assertRaises(ValueError):
                    E.export(self.private, self.output)
                self.assertFalse(self.output.exists())
        self.write(raw, turns, ladder + b" ")
        with self.assertRaises(ValueError):
            E.export(self.private, self.output)

    def test_ambiguous_or_incomplete_direct_evidence(self):
        for kind, change in (
                ("request", {"account": ""}), ("request", {"account": "other"}), ("request", {"calls": 2}),
                ("request", {"sample": "gt-unrelated-pi-base"}), ("request", {"model_ok": False}),
                ("request", {"blocked_calls": 1}), ("request", {"response_statuses": [429]}),
                ("request", {"transport_ok": False}), ("sample", {"warm": False}), ("sample", {"round": 1}),
                ("sample", {"priming_tokens": 123}), ("sample", {"real_age_s": 1}), ("control", {"warm": False}),
                ("end", {"stopped": True}), ("versions", {"versions": {"pi": PRIVATE}}),
                ("result", {"upstream": {"complete": True}})):
            raw, turns, ladder = fixture(False)
            first(raw, kind=kind).update(change)
            self.write(raw, turns, ladder)
            with self.subTest(change=change), self.assertRaises(ValueError):
                E.export(self.private, self.output)
            self.assertFalse(self.output.exists())
        for kind in ("versions", "start", "request", "sizes", "sizing", "control", "sample", "end", "result"):
            for remove in (True, False):
                raw, turns, ladder = fixture(False)
                row = first(raw, kind=kind)
                if remove:
                    raw.remove(row)
                else:
                    raw.insert(raw.index(row), row)
                self.write(raw, turns, ladder)
                with self.subTest(kind=kind, remove=remove), self.assertRaises(ValueError):
                    E.export(self.private, self.output)
                self.assertFalse(self.output.exists())

    def test_duplicate_keys_and_no_clobber(self):
        self.write(*fixture(False))
        source = self.private / "raw.jsonl"
        original = source.read_bytes()
        with self.assertRaises(FileExistsError):
            E.export(source, source)
        self.assertEqual(source.read_bytes(), original)
        source.write_bytes(original.replace(b'"calls": 1', b'"calls": 2, "calls": 1', 1))
        with self.assertRaises(ValueError):
            E.export(source, self.output)
        self.assertFalse(self.output.exists())
