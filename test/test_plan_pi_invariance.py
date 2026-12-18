"""harness/plan.py never lets Pi's catalog decide. The same `/api/v3/planning` document with its Pi fields (`pi`,
`pi_standing` beside a window's or a cache lifetime's documented value) left out, silent, or as contradictory as they
can be (`agrees`, `differs`, `only`, any value) gives the same plan: the same states (new or given), verdicts, order,
PLAN.md and plan/values.json. A value only Pi states is new, and planned. Nothing is sent: fixtures only.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
import plan as P  # noqa: E402

DATE = "2026-11-30"  # the window: models released on or after 2026-10-30
KINDS = {"direct": "direct", "codex-cli": "own_client", "devin-cli": "own_client"}

# provider, model, release date, (documented, models.dev status) of the short cache lifetime, the same of the window
ENTRIES = (
    ("openrouter", "a/undocumented", "2026-11-20", (None, None), (None, None)),
    ("openrouter", "a/documented", "2026-11-19", (300, None), (200000, None)),
    ("openrouter", "a/contradicted", "2026-11-18", (300, "contradicted"), (200000, "contradicted")),
    ("openrouter", "a/not-contradicted", "2026-11-17", (0, "not_contradicted"), (128000, "not_contradicted")),
    ("openrouter", "a/measured", "2026-11-16", (None, None), (None, None)),
    ("openrouter", "a/old", "2026-10-01", (None, None), (None, None)),
    ("anthropic", "claude-x", "2026-11-21", (None, None), (1000000, None)),
    ("openai", "gpt-x", "2026-11-22", (None, None), (None, None)),
    ("devin", "swe-x", "2026-11-23", (None, None), (None, None)),
    ("openai-codex", "gpt-c", "2026-11-24", (1800, "not_contradicted"), (None, None)),
)


def silent(documented, status, n):
    return {"pi": None, "pi_standing": "silent"}


def agrees(documented, status, n):
    """Pi states the documented value (else a value of its own, `only`)."""
    return {"pi": 4096 if documented is None else documented, "pi_standing": "only" if documented is None else "agrees"}


def differs(documented, status, n):
    """Pi states another value than the documented one (else a value of its own, `only`)."""
    return {"pi": 1234 if documented is None else documented * 3 + 1234,
            "pi_standing": "only" if documented is None else "differs"}


def only(documented, status, n):
    """Pi states a value of its own and calls itself the only source, documented or not."""
    return {"pi": 4096, "pi_standing": "only"}


def zero(documented, status, n):
    """Pi states 0 (a value, as a documented 0 is)."""
    return {"pi": 0, "pi_standing": "only" if documented is None else "differs"}


def contrary(documented, status, n):
    """Pi against models.dev: it agrees where models.dev is contradicted, differs where not, and otherwise takes each
    standing in turn."""
    standing = {"contradicted": "agrees", "not_contradicted": "differs"}.get(status) or ("agrees", "differs", "only")[n % 3]
    return {"pi": 7 + n, "pi_standing": standing}


# Pi's fields laid over each comparison (None: the document has no Pi field at all)
VARIANTS = {"absent": None, "silent": silent, "agrees": agrees, "differs": differs, "only": only, "zero": zero,
            "contrary": contrary}


def comparison(documented, status, pi, n):
    out = {}
    if documented is not None:
        out["documented"] = documented
    if status is not None:
        out["status"] = status
    if pi is not None:
        out.update(pi(documented, status, n))
    return out


def planning(variant):
    """A `/api/v3/planning` document of ENTRIES with the variant's Pi fields, and the logins' listings."""
    pi, providers, n = VARIANTS[variant], {}, 0
    for provider, model, release, cache, window in ENTRIES:
        row = {"model": model, "type": "chat", "release_date": release, "canonical_id": None, "price_in": 1.0,
               "price_out": 4.0, "price_write": 1.25, "context": window[0], "max_output": 32000,
               "cache": comparison(*cache, pi, n), "window": comparison(*window, pi, n + 1)}
        n += 2
        providers.setdefault(provider, []).append(row)
    listings = {"devin": [{"id": "swe-x", "released": "2026-11-23"}],
                "openai-codex": [{"id": "gpt-c", "released": "2026-11-24", "owner": "openai"}]}
    return {"meta": {"contract_version": 3, "dataset_version": "fixture", "generated_at": "2026-11-29T00:00:00Z"},
            "data": {"providers": [{"provider": p, "entries": rows, "listing": listings.get(p, [])}
                                   for p, rows in sorted(providers.items())]}}


OBSERVED = {"client_kinds": KINDS, "excluded": [],
            "cache": [{"id": "c1", "route": "openrouter", "model": "a/measured", "client": "direct", "date": "2026-11-20",
                       "all_warm_through_s": 600, "source": "results/x/a-measured.json"},
                      {"id": "c2", "route": "openrouter", "model": "a/contradicted", "client": "direct",
                       "date": "2026-11-21", "all_warm_through_s": 150, "source": "results/x/a-contradicted.json"}],
            "limits": [{"route": "openrouter", "model": "a/measured", "client": "direct", "date": "2026-11-20",
                        "context": 131072, "source": "results/x/a-measured-window.json"}]}
# A record written before Pi's catalog stopped being read: kept as written, whatever the variant
PREVIOUS = {"values": {"openrouter|a/measured|cache": {"count": 1, "date": "2026-11-20", "value": 600,
                                                       "stated": {"models_dev": None, "pi": 300},
                                                       "stated_date": "2026-11-22"}}}


def outputs(site):
    """Everything the plan gives from one view of providers.dev: the plan, PLAN.md and plan/values.json."""
    with tempfile.TemporaryDirectory() as root:
        plan = P.build(DATE, OBSERVED, site, json.loads(json.dumps(PREVIOUS)), None, root=root)
    values = P.values_file(OBSERVED, site, json.loads(json.dumps(PREVIOUS)), today=DATE,
                           first_seen=plan["newly_seen"])
    return plan, P.render(plan), values


def by_key(plan):
    return {i["key"]: (i["state"], i["verdict"], i["given"], i.get("why")) for i in plan["items"]}


def poisoned(site, lay):
    """The summaries of `site` as a hand-made view could hold them: Pi's fields beside every quantity."""
    out = json.loads(json.dumps(site))
    for n, e in enumerate(out["entries"].values()):
        for q in P.QUANTITIES:
            e[q].update(lay(e[q].get("documented"), e[q].get("status"), n))
    return out


class PiInvariance(unittest.TestCase):
    def setUp(self):
        self.base = P.site_from(planning("absent"))
        self.plan, self.md, self.values = outputs(self.base)

    def test_the_fixture_lays_pi_beside_every_value(self):
        for name, lay in VARIANTS.items():
            if lay is None:
                continue
            for p in planning(name)["data"]["providers"]:
                for row in p["entries"]:
                    for q in ("cache", "window"):
                        self.assertIn("pi_standing", row[q], (name, p["provider"], row["model"], q))
        standings = {row[q]["pi_standing"] for name in VARIANTS if VARIANTS[name]
                     for p in planning(name)["data"]["providers"] for row in p["entries"] for q in ("cache", "window")}
        self.assertEqual(standings, {"silent", "agrees", "differs", "only"})

    def test_the_summaries_hold_no_pi(self):
        for name in VARIANTS:
            with self.subTest(variant=name):
                s = P.site_from(planning(name))
                self.assertEqual(s, self.base)
                self.assertNotIn('"pi', json.dumps(s))

    def test_the_plan_is_the_same_whatever_pi_says(self):
        for name in VARIANTS:
            with self.subTest(variant=name):
                plan, md, values = outputs(P.site_from(planning(name)))
                self.assertEqual(by_key(plan), by_key(self.plan))
                self.assertEqual([i["key"] for i in plan["planned"]], [i["key"] for i in self.plan["planned"]])
                self.assertEqual(json.dumps(plan, sort_keys=True), json.dumps(self.plan, sort_keys=True))
                self.assertEqual(md, self.md)
                self.assertEqual(json.dumps(values, sort_keys=True), json.dumps(self.values, sort_keys=True))

    def test_hand_made_summaries_with_pi_give_the_same_plan(self):
        for name, lay in VARIANTS.items():
            if lay is None:
                continue
            with self.subTest(variant=name):
                s = poisoned(self.base, lay)
                for ref, e in s["entries"].items():
                    for q in P.QUANTITIES:
                        clean = self.base["entries"][ref]
                        self.assertEqual((P.given_by(e, q), P.verdict(e, q), P.stated(e, q)),
                                         (P.given_by(clean, q), P.verdict(clean, q), P.stated(clean, q)), (ref, q))
                plan, md, values = outputs(s)
                self.assertEqual(json.dumps(plan, sort_keys=True), json.dumps(self.plan, sort_keys=True))
                self.assertEqual(md, self.md)
                self.assertEqual(json.dumps(values, sort_keys=True), json.dumps(self.values, sort_keys=True))

    def test_a_value_only_pi_states_is_new_and_planned(self):
        planned = [i["key"] for i in self.plan["planned"]]
        for key in ("openrouter|a/undocumented|cache", "openrouter|a/undocumented|window",
                    "anthropic-api|claude-x|cache", "openai-api|gpt-x|cache", "openai-api|gpt-x|window",
                    "devin|swe-x|cache"):
            state, _, given, _ = by_key(self.plan)[key]
            self.assertEqual((state, given), (P.NEW, []), key)
            self.assertIn(key, planned)
        items = by_key(self.plan)
        self.assertEqual(items["openrouter|a/documented|cache"][:3], (P.GIVEN, "none", ["documented: 300"]))
        self.assertEqual(items["openrouter|a/measured|cache"][0], P.MEASURED)
        self.assertEqual(items["openrouter|a/measured|window"][0], P.MEASURED)
        self.assertEqual(items["openrouter|a/old|cache"][0], P.TOO_OLD)
        self.assertEqual(items["codex-subscription|gpt-c|cache"][:3], (P.GIVEN, "agree", ["documented: 1800"]))
        self.assertNotIn("Pi", self.md)

    def test_only_models_dev_makes_a_verdict(self):
        items = by_key(self.plan)
        for key, want in (("openrouter|a/documented|cache", "none"), ("openrouter|a/documented|window", "none"),
                          ("openrouter|a/contradicted|cache", "disagree"),
                          ("openrouter|a/contradicted|window", "disagree"),
                          ("openrouter|a/not-contradicted|cache", "agree"),
                          ("openrouter|a/not-contradicted|window", "agree"),
                          ("openrouter|a/undocumented|cache", "none"), ("openrouter|a/undocumented|output", "unavailable")):
            self.assertEqual(items[key][1], want, key)

    def test_values_json_records_models_dev_only_and_keeps_old_records_as_written(self):
        recs = self.values["values"]
        self.assertEqual(recs["openrouter|a/measured|cache"], PREVIOUS["values"]["openrouter|a/measured|cache"])
        self.assertEqual(recs["openrouter|a/contradicted|cache"]["stated"], {"models_dev": 300})
        self.assertEqual(recs["openrouter|a/measured|window"]["stated"], {"models_dev": None})


if __name__ == "__main__":
    unittest.main()
