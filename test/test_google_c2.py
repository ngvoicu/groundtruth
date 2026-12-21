"""The C2 ladder of the Gemini campaign as evidence (harness/google_c2.py). The results are built here in the shape the
fixed TypeScript probe writes (src/run.ts runProbe, generate-content, a virtual clock): no file, socket or
credential."""
import copy
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness"))
import counting_rules as CR  # noqa: E402
import google_c2 as G  # noqa: E402

MODEL = "gemini-4-neon"
CAMPAIGN = ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon", "gemini-helium")  # spend_cap.CAMPAIGN_MODELS
STANDARD = [s * 1000 for s in CR.LADDER_S if s <= 7200]
T0_MS = 1797062400000  # 2026-12-12T08:00:00Z
PROMPT, WARM_CACHED = 24000, 22000


def label(ms):
    """src/schedule.ts formatDuration, written again here so that the helper's copy is checked against it."""
    if ms % 3_600_000 == 0:
        return f"{ms // 3_600_000}h"
    if ms % 60_000 == 0:
        return f"{ms // 60_000}m"
    return f"{ms / 60_000:.1f}m" if ms >= 60_000 else f"{round(ms / 1000)}s"


def iso(ms):
    return datetime.fromtimestamp(ms // 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{ms % 1000:03d}Z"


def should_stop(ages, done, replicas):
    """src/schedule.ts shouldStop, written again here: two consecutive fully cold ages, every age before them done."""
    cold = 0
    for age in ages:
        if len(done.get(age, ())) < replicas:
            return False
        cold = cold + 1 if not any(done[age]) else 0
        if cold >= 2:
            return True
    return False


def edge(age_s, replica):
    return "warm" if age_s <= 600 else "cold"


def stock(outcome=edge, *, model=MODEL, version=None, prompt=PROMPT, ages=STANDARD, replicas=3, reasoning="low",
          prefix=24000, fraction=0.5):
    """A finished ladder as runProbe writes it with an injected send and clock: the control (its re-send 3 s later),
    then every sample primed at that instant, each checked at its age, the stop rule (two fully cold ages, an error
    or a late check counting as done) before each check. `outcome(age_s, replica)` is "warm", "cold" (the wire
    omitted cachedContentTokenCount, written 0), "late" (a cold reply sent after the lateness bound), "error" (a
    failed check: placeholders, neither warm nor cold) or "drop" (its priming failed: no check). Rows are the probe's,
    key for key. `model` is recorded as asked; the path and Google's answer name the ID without its `models/` prefix
    (src/formats.ts buildRequest)."""
    bare = model[len("models/"):] if model.startswith("models/") else model
    version = version or bare
    warm_cached = WARM_CACHED if prompt == PROMPT else int(prompt * 0.92)

    def measured(cached):
        return {"promptTokens": prompt, "cachedTokens": cached, "outputTokens": 9, "thoughtTokens": 8,
                "modelVersion": version}

    t = T0_MS + 3000
    run = {
        "probeVersion": "0.3.7", "label": "synthetic", "baseUrl": "https://generativelanguage.googleapis.com/v1beta",
        "format": "generate-content", "model": model, "reasoning": reasoning,
        "request": {
            "method": "POST", "path": f"/models/{bare}:generateContent", "bodyExtra": None, "prefixTokens": prefix,
            "maxOutput": 16, "stream": False, "cacheKey": "none", "sessionId": "none", "warmFraction": fraction,
            "headers": {"content-type": "application/json", "x-goog-api-key": "(not recorded)"},
            "body": {"contents": [{"role": "user", "parts": [{"text": "Reply with the single word OK."}]}],
                     "systemInstruction": {"role": "user", "parts": [
                         {"text": f"<prefix: about {prefix} tokens of words filler, one per sample>"}]},
                     "generationConfig": {"maxOutputTokens": 16,
                                          "thinkingConfig": {"thinkingLevel": reasoning.upper()}}}},
        "runSalt": "synthetic", "replicas": replicas, "cacheKey": False, "plannedAges": list(ages),
        "startedAt": iso(T0_MS), "status": "running", "checks": [],
        "control": {"prime": measured(0), "check": measured(warm_cached), "warm": True,
                    "cachedShare": round(warm_cached / prompt, 4),
                    "replyHeaders": {"prime": {"x-cpa-auth-kind": "(absent)"}, "check": {"x-cpa-auth-kind": "(absent)"}}},
    }
    due = [(a, r) for a in ages for r in range(1, replicas + 1) if outcome(a // 1000, r) != "drop"]
    done, now, status = {}, t, "completed"
    for age, r in due:
        if should_stop(ages, done, replicas):
            status = "stopped-early"
            break
        kind = outcome(age // 1000, r)
        # A check is sent at its age, or at once when a slow one before it ran past that.
        now = max(now, t + age + (max(30000, round(age * 0.1)) + 1 if kind == "late" else 0))
        c = {"sampleId": f"{label(age)}-r{r}", "targetAgeMs": age, "actualAgeMs": now - t}
        if kind == "error":
            c.update(error="HTTP 500: simulated lost check", promptTokens=0, cachedTokens=0, warm=False)
            done.setdefault(age, []).append(True)
        else:
            late = now - t - age > max(30000, round(age * 0.1))
            if late:
                c["late"] = True
            c.update(promptTokens=prompt, cachedTokens=warm_cached if kind == "warm" else 0, modelVersion=version,
                     prime={"modelVersion": version, "promptTokens": prompt, "cachedTokens": 0}, warm=kind == "warm",
                     replyHeaders={"x-cpa-auth-kind": "(absent)"})
            done.setdefault(age, []).append(late or kind == "warm")
        run["checks"].append(c)
    run.update(status=status, finishedAt=iso(now))
    return run


def row(run, sample):
    return next(c for c in run["checks"] if c["sampleId"] == sample)


def changed(run, edit):
    run = copy.deepcopy(run)
    edit(run)
    return run


class Evidence(unittest.TestCase):
    def ages(self, run, model=MODEL):
        return G.campaign_ages(run, model, prefix_tokens=24000)

    def refused(self, run, words, model=MODEL):
        with self.assertRaises(G.Invalid) as got:
            self.ages(run, model)
        self.assertIn(words, str(got.exception))
        return str(got.exception)

    def test_stock_edge_and_controls(self):
        run = stock()
        self.assertEqual((run["status"], len(run["checks"])), ("stopped-early", 18))
        self.assertEqual(self.ages(run), (600, 900))
        reading = G.read(run, MODEL)
        self.assertEqual(reading.control, (1, 1))
        self.assertEqual(reading.checks, {a: [a <= 600] * 3 for a in (150, 300, 450, 600, 900, 1200)})
        self.assertEqual((reading.late, reading.errors, reading.unfinished), (0, 0, {}))
        self.assertEqual(set(reading.prompt_tokens), {PROMPT})
        self.assertEqual(len(reading.prompt_tokens), 1 + 18)
        everything = stock(lambda a, r: "warm")
        self.assertEqual((everything["status"], len(everything["checks"])), ("completed", 42))
        self.assertEqual(self.ages(everything), (5400, 7200))
        self.assertEqual([self.ages(stock(version=v)) for v in ("models/gemini-4-neon", "gemini-4-neon-20261212",
                                                              "models/gemini-4-neon-20261212")], [(600, 900)] * 3)

    def test_a_valid_cold_reply_is_a_miss_and_an_absent_cached_count_is_zero(self):
        cold = stock(lambda a, r: "cold" if (a, r) == (300, 1) or a > 600 else "warm")
        self.assertEqual(row(cold, "5m-r1")["cachedTokens"], 0)
        self.assertEqual(self.ages(cold), (150, 300))
        del row(cold, "5m-r1")["cachedTokens"]
        del row(cold, "5m-r1")["prime"]["cachedTokens"]
        self.assertEqual(self.ages(cold), (150, 300))

    def test_failed_rows_are_neither_warm_nor_cold(self):
        # The fixed probe's badusage and wrongmodel results: an error row at 5 min, 2 of 2 warm left.
        failed = stock(lambda a, r: "error" if (a, r) == (300, 1) else edge(a, r))
        self.assertEqual(self.ages(failed), (600, 900))
        self.assertEqual(G.read(failed, MODEL).errors, 1)
        # A priming that failed leaves no check: that age never completes, so the probe walks the whole ladder.
        dropped = stock(lambda a, r: "drop" if (a, r) == (300, 1) else edge(a, r))
        self.assertEqual((dropped["status"], len(dropped["checks"])), ("completed", 41))
        self.assertEqual(self.ages(dropped), (600, 900))
        # One valid check at 2.5 min, covered by 5 min that holds: the counting rules' thin age, still published.
        thin_start = stock(lambda a, r: "error" if a == 150 and r > 1 else edge(a, r))
        self.assertEqual(self.ages(thin_start), (600, 900))
        self.assertEqual(G.read(thin_start, MODEL).walk["thin_ages_s"], [])

    def test_unusable_evidence_refuses_the_whole_ladder(self):
        # The stock results before the probe's fix: a 200 STOP with only candidatesTokenCount became a 0/0 cold
        # check, and a Carbon answer a Neon one. Neither row may be dropped, or 2 of 3 would read as 2 of 2.
        def before_fix(c):
            c.pop("modelVersion"), c.pop("prime")
            return c
        cases = {
            "no counts": lambda r: row(r, "5m-r1").update(promptTokens=0, cachedTokens=0, warm=False),
            "zero prompt": lambda r: row(r, "5m-r1").update(promptTokens=0, cachedTokens=0, warm=False,
                                                            modelVersion=MODEL),
            "carbon": lambda r: row(r, "5m-r1").update(modelVersion="gemini-4-carbon"),
            "carbon priming": lambda r: row(r, "5m-r1")["prime"].update(modelVersion="gemini-4-carbon"),
            "numbered": lambda r: row(r, "5m-r1").update(modelVersion="gemini-4-neon-001"),
            "preview": lambda r: row(r, "5m-r1").update(modelVersion="gemini-4-neon-preview"),
            "provider": lambda r: row(r, "5m-r1").update(modelVersion="google/gemini-4-neon"),
            "two prefixes": lambda r: row(r, "5m-r1").update(modelVersion="models/models/gemini-4-neon"),
            "two snapshots": lambda r: row(r, "5m-r1").update(modelVersion="gemini-4-neon-20261212-20261213"),
            "newline": lambda r: row(r, "5m-r1").update(modelVersion="gemini-4-neon\n"),
            "empty version": lambda r: row(r, "5m-r1").update(modelVersion=""),
            "no version": lambda r: before_fix(row(r, "5m-r1")),
            "every row before the fix": lambda r: [before_fix(c) for c in r["checks"]],
            "no priming": lambda r: row(r, "5m-r1").pop("prime"),
            "priming without prompt": lambda r: row(r, "5m-r1")["prime"].update(promptTokens=0),
            "null cached": lambda r: row(r, "5m-r1").update(cachedTokens=None),
            "boolean prompt": lambda r: row(r, "5m-r1").update(promptTokens=True),
            "float prompt": lambda r: row(r, "5m-r1").update(promptTokens=24000.0),
            "huge prompt": lambda r: row(r, "5m-r1").update(promptTokens=1048577),
            "cached above prompt": lambda r: row(r, "5m-r1").update(cachedTokens=24001),
            "negative cached": lambda r: row(r, "5m-r1").update(cachedTokens=-1),
            "warm flag on a cold count": lambda r: row(r, "15m-r1").update(warm=True),
            "cold flag on a warm count": lambda r: row(r, "5m-r1").update(warm=False),
            "below the 500-token floor": lambda r: row(r, "5m-r1").update(promptTokens=900, cachedTokens=450),
            "warm error row": lambda r: row(r, "5m-r1").update(error="HTTP 500", warm=True),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                self.assertRaises(G.Invalid, self.ages, changed(stock(), edit))
        # A completed ladder has no stop rule that a dropped row would break.
        for name in ("no counts", "carbon", "carbon priming", "no version", "null cached", "cold flag on a warm count"):
            with self.subTest(name, ladder="completed"):
                self.assertRaises(G.Invalid, self.ages, changed(stock(lambda a, r: "warm"), cases[name]))

    def test_the_control_must_be_warm_and_confirmed(self):
        cases = {
            "no control": lambda r: r.pop("control"),
            "cold control": lambda r: r["control"].update(warm=False),
            "carbon re-send": lambda r: r["control"]["check"].update(modelVersion="gemini-4-carbon"),
            "carbon priming": lambda r: r["control"]["prime"].update(modelVersion="gemini-4-carbon"),
            "no version": lambda r: r["control"]["check"].pop("modelVersion"),
            "cold counts": lambda r: r["control"]["check"].update(cachedTokens=100),
            "no prompt": lambda r: r["control"]["prime"].update(promptTokens=0),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                self.refused(changed(stock(), edit), "control")

    def test_source_identity(self):
        def body(r):
            return r["request"]["body"]
        cases = {
            "asked model": lambda r: r.update(model="gemini-4-carbon"),
            "path model": lambda r: r["request"].update(path="/models/gemini-4-carbon:generateContent"),
            "stream path": lambda r: r["request"].update(path=f"/models/{MODEL}:streamGenerateContent?alt=sse"),
            "streamed without its path": lambda r: r["request"].update(stream=True),
            "high in the body": lambda r: body(r)["generationConfig"].update(thinkingConfig={"thinkingLevel": "HIGH"}),
            "high asked": lambda r: r.update(reasoning="high"),
            "no thinking level": lambda r: body(r)["generationConfig"].pop("thinkingConfig"),
            "no reasoning": lambda r: r.pop("reasoning"),
            "extra body field": lambda r: body(r).update(cachedContent="cachedContents/x"),
            "extra generation field": lambda r: body(r)["generationConfig"].update(temperature=0),
            "body extra": lambda r: r["request"].update(bodyExtra={"cachedContent": "x"}),
            "proxy": lambda r: r.update(baseUrl="http://127.0.0.1:18500/v1beta"),
            "other host": lambda r: r.update(baseUrl="https://example.invalid/v1beta"),
            "interactions": lambda r: r.update(format="interactions"),
            "header": lambda r: r["request"]["headers"].update(authorization="(not recorded)"),
            "cache key": lambda r: r["request"].update(cacheKey="per-sample"),
            "session": lambda r: r["request"].update(sessionId="per-sample"),
            "method": lambda r: r["request"].update(method="GET"),
            "prefix placeholder": lambda r: body(r)["systemInstruction"]["parts"][0].update(text="<prefix: about 8000 "
                                                                                              "tokens of words filler>"),
            "max output": lambda r: body(r)["generationConfig"].update(maxOutputTokens=32),
            "no request": lambda r: r.pop("request"),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                self.assertRaises(G.Invalid, self.ages, changed(stock(), edit))
        self.refused(stock(), "gemini-4-carbon", model="gemini-4-carbon")
        streamed = changed(stock(), lambda r: r["request"].update(
            stream=True, path=f"/models/{MODEL}:streamGenerateContent?alt=sse"))
        self.assertEqual(self.ages(streamed), (600, 900))

    def test_status_must_be_a_finished_ladder_and_agree_with_its_rows(self):
        cases = {
            "running": lambda r: r.update(status="running"),
            "failed": lambda r: r.update(status="failed", error="every priming request failed"),
            "no observable cache": lambda r: r.update(status="no-observable-cache"),
            "error": lambda r: r.update(error="the run stopped"),
            "control only": lambda r: r.update(controlOnly=True),
            "unfinished file": lambda r: r.pop("finishedAt"),
            "finished first": lambda r: r.update(finishedAt=iso(T0_MS - 1)),
            "stopped early with a warm age": lambda r: r.update(status="stopped-early", checks=[
                c for c in r["checks"] if c["targetAgeMs"] <= 1500000]),
            "stopped before its stop": lambda r: r.update(checks=r["checks"][:-1]),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                base = stock(lambda a, r: "warm") if "warm age" in name else stock()
                self.assertRaises(G.Invalid, self.ages, changed(base, edit))

    def test_impossible_or_conflicting_ages(self):
        cases = {
            "early": lambda r: row(r, "5m-r1").update(actualAgeMs=298000),
            "negative": lambda r: row(r, "5m-r1").update(actualAgeMs=-1),
            "not an integer": lambda r: row(r, "5m-r1").update(actualAgeMs=300000.5),
            "after the run": lambda r: row(r, "5m-r1").update(actualAgeMs=1300000),
            "unplanned": lambda r: row(r, "5m-r1").update(targetAgeMs=330000, sampleId="5.5m-r1"),
            "other age's sample": lambda r: row(r, "5m-r1").update(sampleId="10m-r1"),
            "fourth replica": lambda r: row(r, "5m-r1").update(sampleId="5m-r4"),
            "twice": lambda r: row(r, "5m-r2").update(sampleId="5m-r1"),
            "third repriming": lambda r: row(r, "5m-r1").update(sampleId="5m-r1~4"),
            "late without the flag": lambda r: row(r, "15m-r1").update(actualAgeMs=990001),
            "flag without lateness": lambda r: row(r, "15m-r1").update(late=True),
            "failed check reprimed": lambda r: row(r, "5m-r1").update(sampleId="5m-r1~2", error="HTTP 500",
                                                                      promptTokens=0, cachedTokens=0, warm=False),
            "not standard": lambda r: r.update(plannedAges=STANDARD[:-1]),
            "unsorted plan": lambda r: r.update(plannedAges=list(reversed(STANDARD))),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                self.assertRaises(G.Invalid, self.ages, changed(stock(), edit))
        # A check up to a second before its age is timer granularity; a reprimed sample keeps its slot.
        fine = changed(stock(), lambda r: row(r, "5m-r1").update(actualAgeMs=299001, sampleId="5m-r1~3"))
        self.assertEqual(self.ages(fine), (600, 900))
        late = stock(lambda a, r: "late" if (a, r) == (900, 3) else edge(a, r))
        self.assertEqual((row(late, "15m-r3")["actualAgeMs"], late["status"], len(late["checks"])),
                         (990001, "stopped-early", 21))
        self.assertEqual(self.ages(late), (600, 900))
        self.assertEqual(G.read(late, MODEL).late, 1)
        self.assertRaises(G.Invalid, self.ages, changed(late, lambda r: row(r, "15m-r3").pop("late")))

    def test_counting_rules_decide_the_two_ages(self):
        lost_start = stock(lambda a, r: "error" if a == 150 else "warm")  # completed, 39 valid, none at 2.5 min
        self.assertEqual((lost_start["status"], len(lost_start["checks"])), ("completed", 42))
        self.refused(lost_start, "150")
        cases = {
            "thin before the miss": (lambda a, r: "error" if a == 600 and r > 1 else edge(a, r), "unfinished"),
            "thin at the end": (lambda a, r: "error" if a == 7200 and r > 1 else "warm", "unfinished"),
            "jump": (lambda a, r: "error" if a in (300, 450) else "warm" if a == 150 else "cold", "unfinished"),
            "youngest age missed": (lambda a, r: "cold" if (a, r) == (150, 2) else edge(a, r), "positive"),
            "cold at once": (lambda a, r: "cold", "positive"),
            "ladder not walked to its end": (lambda a, r: "drop" if a >= 5400 else "warm", "7200"),
        }
        for name, (outcome, words) in cases.items():
            with self.subTest(name):
                self.refused(stock(outcome), words)
        # A gap below the safe age is no jump (docs/counting-rules.md U2): every check up to 10 min hit.
        self.assertEqual(self.ages(stock(lambda a, r: "error" if a in (300, 450) else edge(a, r))), (600, 900))
        reading = G.read(stock(cases["jump"][0]), MODEL)
        self.assertEqual((reading.walk["unchecked_between_s"], reading.unfinished), ([150, 600], {300: 2, 450: 2}))
        reading = G.read(stock(cases["thin before the miss"][0]), MODEL)
        self.assertEqual((reading.walk["all_warm_through_s"], reading.walk["thin_ages_s"]), (450, [600]))
        self.assertEqual(reading.unfinished, CR.unfinished((1, 1), {a: (sum(v), len(v)) for a, v in
                                                                    reading.checks.items()}))

    def test_campaign_setting(self):
        cases = {
            "8k prefix": stock(prefix=8000, prompt=8000),
            "two replicas": stock(replicas=2),
            "high": stock(reasoning="high"),
            "short ladder": stock(ages=STANDARD[:8]),
            "other warm fraction": stock(fraction=0.9),
            "prompt outside its size band": stock(prompt=12000),
            "no thinking level": changed(stock(), lambda r: (r.pop("reasoning"), r["request"]["body"][
                "generationConfig"].pop("thinkingConfig"))),
        }
        for name, run in cases.items():
            with self.subTest(name):
                G.read(run, MODEL)  # valid evidence of another setting
                self.assertRaises(G.Invalid, self.ages, run)

    def test_the_control_re_send_is_in_the_size_band(self):
        # The control's re-send is a measured prompt like any check: a stock probe answered by usage counts of
        # another size (1,100 prompt, 800 cached: warm by src/formats.ts isWarm) is valid C2 evidence of some
        # setting, never the campaign's ladder. Its size is not a priming: the primings and their median stay.
        def resend(prompt, cached):
            def edit(r):
                r["control"]["check"].update(promptTokens=prompt, cachedTokens=cached)
                r["control"]["cachedShare"] = round(cached / prompt, 4)
            return edit
        sizes = ((1100, 800, False), (15999, 14719, False), (16000, 14720, True), (23000, 21160, True),
                 (47999, 44159, True), (48000, 44160, False), (60000, 55200, False))
        for asked in (MODEL, "models/" + MODEL):
            for ladder, outcome, ages in (("edge", edge, (600, 900)), ("all warm", lambda a, r: "warm", (5400, 7200))):
                for prompt, cached, fits in sizes:
                    with self.subTest(asked=asked, ladder=ladder, resend=prompt):
                        run = changed(stock(outcome, model=asked), resend(prompt, cached))
                        before = copy.deepcopy(run)
                        reading = G.read(run, MODEL)
                        self.assertEqual(reading.prompt_tokens, (PROMPT,) * (1 + len(run["checks"])))
                        if fits:
                            self.assertEqual(G.campaign_reading(run, MODEL, prefix_tokens=24000), reading)
                            self.assertEqual(self.ages(run), ages)
                        else:
                            words = f"a prompt outside the 16k-48k band of 24000 tokens: {sorted({PROMPT, prompt})}"
                            with self.assertRaises(G.Invalid) as got:
                                G.campaign_reading(run, MODEL, prefix_tokens=24000)  # what the builder publishes
                            self.assertEqual(str(got.exception), words)
                            self.assertEqual(self.refused(run, words), words)  # what C3 plans from
                        self.assertEqual(run, before)

    def test_every_timed_prompt_stays_in_the_size_band(self):
        # The prompts checked before: the control's priming, each check (late ones too) and each check's priming. A
        # failed check's placeholder 0 is no prompt.
        late = stock(lambda a, r: "late" if (a, r) == (900, 3) else edge(a, r))
        cases = {
            "warm check": (stock(), lambda r: row(r, "5m-r1").update(promptTokens=1100, cachedTokens=800)),
            "cold check": (stock(), lambda r: row(r, "15m-r1").update(promptTokens=1100)),
            "large check": (stock(), lambda r: row(r, "5m-r1").update(promptTokens=48000, cachedTokens=44160)),
            "check priming": (stock(), lambda r: row(r, "5m-r1")["prime"].update(promptTokens=1100)),
            "late check": (late, lambda r: row(r, "15m-r3").update(promptTokens=1100)),
            "control priming": (stock(), lambda r: r["control"]["prime"].update(promptTokens=60000)),
        }
        for name, (base, edit) in cases.items():
            with self.subTest(name):
                run = changed(base, edit)
                G.read(run, MODEL)
                self.refused(run, "a prompt outside the 16k-48k band of 24000 tokens")
        failed = stock(lambda a, r: "error" if (a, r) == (300, 1) else edge(a, r))
        self.assertEqual(row(failed, "5m-r1")["promptTokens"], 0)
        self.assertEqual(self.ages(failed), (600, 900))

    def test_either_stock_spelling_of_every_campaign_model(self):
        # src/run.ts accepts one optional `models/` on the ID and sends the same path and body either way; Google
        # answers with or without its prefix and snapshot. The file is the ladder of the ID without the prefix.
        for model in CAMPAIGN:
            for asked in (model, "models/" + model):
                for version in ("{}", "models/{}", "{}-20261212", "models/{}-20261212"):
                    with self.subTest(model=model, asked=asked, version=version):
                        run = stock(model=asked, version=version.format(model))
                        before = copy.deepcopy(run)
                        self.assertEqual(run["request"]["path"], f"/models/{model}:generateContent")
                        self.assertEqual(G.campaign_ages(run, model, prefix_tokens=24000), (600, 900))
                        self.assertEqual(run, before)  # read, never normalized in place
                        self.assertEqual((G.canonical(asked), G.claims(run, CAMPAIGN)), (model, model))
                with self.subTest(model=model, asked=asked, stream=True):
                    streamed = changed(stock(model=asked), lambda r: r["request"].update(
                        stream=True, path=f"/models/{model}:streamGenerateContent?alt=sse"))
                    self.assertEqual(G.campaign_ages(streamed, model, prefix_tokens=24000), (600, 900))
                    # The ladder is read as its canonical ID only: a prefixed label or another model is refused.
                    for label in ("models/" + model, *(m for m in CAMPAIGN if m != model)):
                        self.assertRaises(G.Invalid, G.read, stock(model=asked), label)

    def test_a_malformed_or_missing_recorded_id_is_refused(self):
        # The stock path still names gemini-4-neon, so the file is that ladder; its recorded ID is checked whole
        # before the one prefix is removed. No second prefix, alias, other case, suffix or whitespace.
        for value in ("absent", None, "", "models/", "models/models/gemini-4-neon", "Models/gemini-4-neon",
                      "/models/gemini-4-neon", "models//gemini-4-neon", "models/gemini-4-neon/", "google/gemini-4-neon",
                      "models/google/gemini-4-neon", "gemini-4-neon-20261212", "models/gemini-4-neon-20261212",
                      "gemini-4-neon-001", "GEMINI-4-NEON", "gemini-4-neon\n", "models/gemini-4-neon\n",
                      " models/gemini-4-neon", "models/gemini-4-neon ", "models/gemini-4-carbon", "gemini-4-carbon",
                      ["models/gemini-4-neon"], 4):
            with self.subTest(model=value):
                run = changed(stock(), lambda r: r.pop("model") if value == "absent" else r.update(model=value))
                self.assertNotEqual(G.canonical(run.get("model")), MODEL)
                if value in ("models/gemini-4-carbon", "gemini-4-carbon"):
                    self.assertRaises(G.Invalid, G.claims, run, CAMPAIGN)  # its ID and its path name two models
                else:
                    self.assertEqual(G.claims(run, CAMPAIGN), MODEL)  # named by its path
                self.assertRaises(G.Invalid, G.read, run, MODEL)
                self.assertRaises(G.Invalid, self.ages, run)

    def test_the_recorded_path_stays_the_stock_one(self):
        for asked in (MODEL, "models/" + MODEL):
            for path in ("absent", None, "/models/models/gemini-4-neon:generateContent",
                         "/models/gemini-4-carbon:generateContent", "/models/gemini-4-neon-20261212:generateContent",
                         "/models/Gemini-4-neon:generateContent", "/models/google/gemini-4-neon:generateContent",
                         "/models/gemini-4-neon:generateContent?alt=sse", "/models/gemini-4-neon",
                         "/v1beta/models/gemini-4-neon:generateContent", "models/gemini-4-neon:generateContent"):
                with self.subTest(asked=asked, path=path):
                    run = changed(stock(model=asked), lambda r: r["request"].pop("path") if path == "absent"
                                  else r["request"].update(path=path))
                    if path == "/models/gemini-4-carbon:generateContent":
                        self.assertRaises(G.Invalid, G.claims, run, CAMPAIGN)
                    else:
                        self.assertEqual(G.claims(run, CAMPAIGN), MODEL)  # named by its recorded ID
                    self.assertRaises(G.Invalid, self.ages, run)

    def test_what_names_no_campaign_model(self):
        # Other providers' files, other Gemini models and IDs outside the stock syntax name none.
        for run in ({"format": "responses", "model": "google/gemini-4-carbon", "request": {"path": "/responses"}},
                    {"format": "responses", "model": "probe-o4", "request": {"path": None}},
                    {"format": "generate-content", "model": "gemini-4-neon-001",
                     "request": {"path": "/models/gemini-4-neon-001:generateContent"}},
                    {"format": "generate-content", "model": "models/gemini-4-argon",
                     "request": {"path": "/models/gemini-4-argon:generateContent"}},
                    {"model": "gemini-4-neon-20261212"}, {"model": "models/models/gemini-4-neon"},
                    {"model": "google/gemini-4-neon", "request": []}, {"request": None}, {}, None, []):
            with self.subTest(run=run):
                self.assertIsNone(G.claims(run, CAMPAIGN))
        self.assertEqual([G.canonical(m) for m in ("gemini-4-neon", "models/gemini-4-neon", "models/models",
                                                   "models/models/x", "models/", "x/y", "x\n", None, 4)],
                         ["gemini-4-neon", "gemini-4-neon", "models", None, None, None, None, None, None])

    def test_gemini_helium_is_read_by_its_own_id_alone(self):
        # Google's ID is gemini-helium (no "4"); aggregators' spellings never name the campaign model.
        helium = "gemini-helium"
        self.assertEqual(G.campaign_ages(stock(model=helium), helium, prefix_tokens=24000), (600, 900))
        self.assertTrue(G.confirms("models/gemini-helium-20261218", helium))
        for version in ("gemini-4-helium", "gemini-helium-latest", "gemini-4-hydrogen", "gemini-helium-001"):
            self.assertFalse(G.confirms(version, helium), version)
        for spelling in ("gemini-4-helium", "google/gemini-helium", "google/gemini-4-helium",
                         "~google/gemini-helium-latest"):
            run = {"format": "generate-content", "model": spelling,
                   "request": {"path": f"/models/{spelling}:generateContent"}}
            self.assertIsNone(G.claims(run, CAMPAIGN), spelling)
        self.assertRaises(G.Invalid, G.read, stock(model=helium), "gemini-4-hydrogen")  # same tariff, another ladder

    def test_the_rules_are_the_probes(self):
        for ms in STANDARD + [45000, 90000, 3900000, 14400000]:
            self.assertEqual(G.duration(ms), label(ms))
        self.assertEqual(list(G.STANDARD_MS), STANDARD)
        for done in ({}, {150000: [False] * 3, 300000: [False] * 3}, {150000: [True, False, False]},
                     {150000: [False] * 3, 300000: [False, False]}, {150000: [True] * 3, 300000: [False] * 3,
                                                                     450000: [False] * 3}):
            self.assertEqual(G.stops(STANDARD, done, 3), should_stop(STANDARD, done, 3))


if __name__ == "__main__":
    unittest.main()
