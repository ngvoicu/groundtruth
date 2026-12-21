"""scripts/build_observed.py: removed_by_proxy (a field the client sent that the proxy removes before the provider), the
ladder rule of 14 November, a chain's control (every run's own control, counted once), and the counting rules
(docs/counting-rules.md): the fields every cache run carries, on made runs and on the published file.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("build_observed", os.path.join(HERE, "..", "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)


def run_file(body_extra):
    return {"probeVersion": "0.3.3", "label": "T", "model": "m", "startedAt": "2026-11-17T16:27:48.000Z",
            "status": "completed", "control": {"warm": True},
            "request": {"bodyExtra": body_extra},
            "checks": [{"targetAgeMs": 150000, "actualAgeMs": 150500, "warm": True}]}


class RemovedByProxy(unittest.TestCase):
    def build(self, body_extra, **run):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "T.json"), "w") as f:
                json.dump(run_file(body_extra), f)
            bo.ROOT = root
            entry = {"id": "x/T", "file": "results/T.json", "route": "codex-subscription", "client": "cliproxyapi",
                     "model": "m", **run}
            return bo.build_cache({"runs": [entry]})[0]

    def test_a_sent_field_must_be_in_options(self):
        with self.assertRaisesRegex(SystemExit, "must say so"):
            self.build({"prompt_cache_retention": "24h"}, options={})

    def test_in_options_as_before(self):
        e = self.build({"prompt_cache_retention": "24h"}, options={"prompt_cache_retention": "24h"})
        self.assertEqual(e["options"], {"prompt_cache_retention": "24h"})
        self.assertNotIn("removed_by_proxy", e)

    def test_removed_by_proxy_keeps_it_out_of_options_and_in_the_entry(self):
        e = self.build({"prompt_cache_retention": "24h"}, options={},
                       removed_by_proxy={"prompt_cache_retention": "24h"}, note="the proxy deletes it: proof")
        self.assertEqual(e["options"], {})
        self.assertEqual(e["removed_by_proxy"], {"prompt_cache_retention": "24h"})

    def test_removed_by_proxy_needs_a_note(self):
        with self.assertRaisesRegex(SystemExit, "needs a note"):
            self.build({"prompt_cache_retention": "24h"}, options={}, removed_by_proxy={"prompt_cache_retention": "24h"})

    def test_removed_by_proxy_only_names_what_was_sent(self):
        # Another value than the one sent: the sent field is accounted for nowhere.
        with self.assertRaisesRegex(SystemExit, "must say so"):
            self.build({"prompt_cache_retention": "24h"}, options={}, removed_by_proxy={"prompt_cache_retention": "12h"}, note="n")
        # A field the run did not send.
        with self.assertRaisesRegex(SystemExit, "does not record as sent"):
            self.build({"prompt_cache_retention": "24h"}, options={"prompt_cache_retention": "24h"},
                       removed_by_proxy={"prompt_cache_options": {"ttl": "12h"}}, note="n")
        with self.assertRaisesRegex(SystemExit, "also in its options"):
            self.build({"prompt_cache_retention": "24h"}, options={"prompt_cache_retention": "24h"},
                       removed_by_proxy={"prompt_cache_retention": "24h"}, note="n")


class Ladder(unittest.TestCase):
    def build(self, control_warm, checks):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            f = {**run_file(None), "control": {"warm": control_warm}, "checks": checks}
            with open(os.path.join(root, "results", "T.json"), "w") as out:
                json.dump(f, out)
            bo.ROOT = root
            return bo.build_cache({"runs": [{"id": "x/T", "file": "results/T.json", "route": "antigravity",
                                             "client": "cliproxyapi", "model": "m"}]})[0]

    def test_a_missed_control_is_published_without_ages(self):
        e = self.build(False, [])
        self.assertEqual(e["control"], {"warm": 0, "total": 1})
        self.assertEqual(e["checks"], [])

    def test_a_hit_control_still_needs_2_5_minutes_first(self):
        with self.assertRaisesRegex(SystemExit, "2.5 minutes"):
            self.build(True, [])
        with self.assertRaisesRegex(SystemExit, "2.5 minutes"):
            self.build(True, [{"targetAgeMs": 300000, "actualAgeMs": 300500, "warm": True}])


def check(age_s, warm):
    return {"targetAgeMs": age_s * 1000, "actualAgeMs": age_s * 1000 + 500, "warm": warm}


class ChainControl(unittest.TestCase):
    """A run that continues another carries every control of the chain, each run's own counted once."""

    def build(self, runs):
        # runs: [(label, started, control_warm or None, checks, continues)]
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            manifest = []
            for label, started, control, checks, continues in runs:
                f = {**run_file(None), "label": label, "startedAt": started, "checks": checks}
                if control is None:
                    del f["control"]
                else:
                    f["control"] = {"warm": control}
                with open(os.path.join(root, "results", f"{label}.json"), "w") as out:
                    json.dump(f, out)
                entry = {"id": f"x/{label}", "file": f"results/{label}.json", "route": "codex-subscription",
                         "client": "cliproxyapi", "model": "m"}
                if continues:
                    entry["continues"] = f"x/{continues}"
                manifest.append(entry)
            bo.ROOT = root
            return {e["id"].split("/")[1]: e for e in bo.build_cache({"runs": manifest})}

    def test_all_hit_three_runs(self):
        e = self.build([("A", "2026-11-17T10:00:00.000Z", True, [check(150, True)], None),
                        ("B", "2026-11-17T11:00:00.000Z", True, [check(150, True)], "A"),
                        ("C", "2026-11-17T12:00:00.000Z", True, [check(300, True)], "B")])
        self.assertEqual(e["A"]["control"], {"warm": 1, "total": 1})
        self.assertEqual(e["B"]["control"], {"warm": 2, "total": 2})
        self.assertEqual(e["C"]["control"], {"warm": 3, "total": 3})  # A's counted once, not again through B
        self.assertEqual(e["C"]["checks"], [{"age": "2.5m", "age_s": 150, "warm": 2, "total": 2},
                                            {"age": "5m", "age_s": 300, "warm": 1, "total": 1}])

    def test_mixed_outcome_is_kept(self):
        # LC4 / CL4: the first run's control hit, the continuation's missed and it has no check.
        e = self.build([("A", "2026-11-17T10:00:00.000Z", True, [check(150, False), check(150, True)], None),
                        ("B", "2026-11-17T14:00:00.000Z", False, [], "A")])
        self.assertEqual(e["B"]["control"], {"warm": 1, "total": 2})
        self.assertEqual(e["B"]["checks"], [{"age": "2.5m", "age_s": 150, "warm": 1, "total": 2}])
        # The chain's control missed once: it ends there, with 0 (docs/counting-rules.md, K2)
        self.assertEqual((e["B"]["counts"], e["B"]["all_warm_through_s"], e["B"]["first_miss_s"]), (True, 0, 0))
        self.assertEqual(e["A"]["control"], {"warm": 1, "total": 1})  # the earlier run keeps its own

    def test_the_only_control_missed(self):
        # The earlier run recorded no control (before 14 November); the continuation's control missed.
        e = self.build([("A", "2026-11-10T10:00:00.000Z", None, [check(300, True)], None),
                        ("B", "2026-11-17T14:00:00.000Z", False, [], "A")])
        self.assertEqual(e["A"]["control"], {"warm": 0, "total": 0})
        self.assertEqual(e["B"]["control"], {"warm": 0, "total": 1})


def harness_file(controls, ages):
    rows = [{"event": "start", "harness": "pi", "at": "2026-11-17T10:00:00Z"}]
    rows += [{"event": "check", "age": "control", "warm": w} for w in controls]
    rows += [{"event": "check", "age": a, "warm": True} for a in ages]
    return "".join(json.dumps(r) + "\n" for r in rows)


class MixedControlLadder(unittest.TestCase):
    """The ladder rule reads a run's own control: only a run whose every control missed may end without ages."""

    def build(self, controls, ages):
        with tempfile.TemporaryDirectory() as root:
            audited(root)
            with open(os.path.join(root, NIGHT, "H.jsonl"), "w") as out:
                out.write(harness_file(controls, ages))
            bo.ROOT = root
            return bo.build_cache({"runs": [{"id": "x/H", "file": NIGHT + "/H.jsonl", "route": "antigravity",
                                             "model": "m"}]})[0]

    def test_mixed_control_without_ages_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "2.5 minutes"):
            self.build([True, False], [])

    def test_mixed_control_with_the_ladder_is_published_as_recorded(self):
        e = self.build([True, False], ["2.5m", "5m"])
        self.assertEqual(e["control"], {"warm": 1, "total": 2})

    def test_every_control_missed_without_ages_is_accepted(self):
        e = self.build([False, False], [])
        self.assertEqual(e["control"], {"warm": 0, "total": 2})


NIGHT = "results/own-clients-2026-11-23"


def audited(root):
    """An own-client night folder whose audit is passed (the publication gate: scripts/build_observed.py, check_audit)."""
    os.makedirs(os.path.join(root, NIGHT))
    with open(os.path.join(root, NIGHT, "AUDIT.md"), "w") as f:
        f.write(bo.AUDIT_FIRST_LINE + "\nfixture\n")


def own_file(harness="claude", date="2026-11-23", cached=18000, w1=0, w5=0, client_env=None, isolation=True):
    start = {"event": "start", "harness": harness, "client": bo.HARNESS_CLIENT[harness], "at": f"{date}T10:00:00Z",
             "effort": "low", "model": "m"}
    if isolation:
        start["isolation"] = {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}
    if client_env:
        start["client_env"] = client_env
    usage = {"total": 29000, "cached": cached, "write": 11000, "calls": 1, "write_1h": w1, "write_5m": w5,
             "model_matches": True}
    rows = [start, {"event": "baseline", "usage": usage}, {"event": "prime", "age": "control", "usage": usage},
            {"event": "check", "age": "control", "warm": bool(cached), "usage": usage},
            {"event": "check-invalid", "age": "2.5m", "usage": usage},
            {"event": "check", "age": "2.5m", "warm": bool(cached), "usage": usage}]
    return "".join(json.dumps(r) + "\n" for r in rows)


class OwnClients(unittest.TestCase):
    """The kinds and the refusals of docs/own-clients.md, section 3."""

    def build(self, text, route="claude-subscription", **run):
        with tempfile.TemporaryDirectory() as root:
            audited(root)
            with open(os.path.join(root, NIGHT, "H.jsonl"), "w") as out:
                out.write(text)
            bo.ROOT = root
            return bo.build_cache({"runs": [{"id": "x/H", "file": NIGHT + "/H.jsonl", "route": route, "model": "m", **run}]})[0]

    def test_every_client_and_route_has_a_kind(self):
        bo.check_kinds()
        self.assertEqual(set(bo.CLIENT_KINDS), set(bo.CLIENTS))
        self.assertEqual(set(bo.ROUTE_KINDS), set(bo.ROUTES))
        self.assertEqual(set(bo.CLIENT_KINDS.values()), {"direct", "own_client", "proxy"})
        self.assertEqual(set(bo.ROUTE_KINDS.values()), {"api_key", "login"})
        self.assertTrue(all(isinstance(v, str) for v in bo.CLIENTS.values()))  # clients stays a map of texts
        saved = dict(bo.CLIENTS)
        try:
            bo.CLIENTS["new-client"] = "a client without a kind"
            with self.assertRaisesRegex(SystemExit, "needs a kind"):
                bo.check_kinds()
        finally:
            bo.CLIENTS.clear()
            bo.CLIENTS.update(saved)

    def test_proxy_client_texts_keep_the_existing_ids(self):
        expected = {
            "pi+cliproxyapi": "Pi with pi-provimux, through Provimux: real sessions, resumed once. From 27 November "
                              "2026 harness/agent_gateway.py, which records the account that answered and the versions "
                              "of Pi, pi-provimux and Provimux (tools); from 7 to 11 November 2026 harness/probe.py: Pi "
                              "with pi-cliproxyapi-provider (the extension pi-provimux was forked from) through "
                              "CLIProxyAPI 8.0.53, the versions of Pi and the extension not recorded; from 30 November "
                              "2026 also the gw arm of harness/parity.py (Pi through a scratch Provimux, a new session "
                              "per sample; the versions in tools, from the window's versions line from 3 December "
                              "2026, from its run logs before, docs/proof.md)",
            "cliproxyapi": "groundtruth's probe (the TypeScript probe, its version in tools): plain HTTP requests "
                           "through Provimux (CLIProxyAPI 8.0.53 before 22 November 2026)",
        }
        with open(os.path.join(HERE, "..", "observed.json")) as f:
            published = json.load(f)["clients"]
        for client, description in expected.items():
            self.assertEqual(bo.CLIENTS[client], description)
            self.assertEqual(published[client], description)
            self.assertEqual(bo.CLIENT_KINDS[client], "proxy")
        self.assertEqual(bo.HARNESS_CLIENT["pi"], "pi+cliproxyapi")

    def test_an_own_client_on_another_vendors_route_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "own client of claude-subscription"):
            self.build(own_file(w1=11000), route="devin")
        with self.assertRaisesRegex(SystemExit, "own client of"):
            bo.check_limit({"route": "codex-subscription", "client": "devin-cli", "model": "m", "context": 1000}, "row")
        with self.assertRaisesRegex(SystemExit, "own client of"):
            bo.check_own_route("known", "claude-code", "anthropic-api")

    def test_a_run_with_no_cached_token_in_any_reply_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "goes in excluded"):
            self.build(own_file(cached=0, w1=11000))

    def test_an_own_clients_version_is_the_number_alone_from_the_manifest(self):
        e = self.build(own_file(w1=11000), options={"ttl": "1h"}, client_version="2.1.330")
        self.assertEqual(e["tools"], {**bo.NO_TOOLS, "client": "2.1.330"})
        self.assertNotIn("client_version", e)
        self.assertEqual(self.build(own_file(w1=11000), options={"ttl": "1h"})["tools"], bo.NO_TOOLS)
        for bad in ("2.1.330 (Claude Code)", "WARNING: workspace at 10.23.45.67"):
            with self.assertRaisesRegex(SystemExit, "the number alone"):
                self.build(own_file(w1=11000), options={"ttl": "1h"}, client_version=bad)
        with self.assertRaisesRegex(SystemExit, "only for an own client"):
            self.build(own_file(harness="pi", isolation=False), route="devin", client_version="1.6.0")

    def test_pi_through_harness_probe_before_provimux(self):
        early = self.build(own_file(harness="pi", date="2026-11-08", isolation=False), route="devin")
        self.assertEqual(early["tools"], {**bo.NO_TOOLS, "pi_extension": "pi-cliproxyapi-provider", "cliproxyapi": "8.0.53"})
        self.assertEqual(self.build(own_file(harness="pi", isolation=False), route="devin")["tools"], bo.NO_TOOLS)

    def test_a_proxy_run_with_no_cached_token_is_not_this_rule(self):
        e = self.build(own_file(harness="pi", cached=0, isolation=False), route="devin")
        self.assertEqual(e["client"], "pi+cliproxyapi")

    def test_the_written_ttl_is_recorded_and_checked_against_the_options(self):
        # Filed by the lifetime that reached the provider: Claude Code asked for one hour by itself.
        e = self.build(own_file(w1=11000), options={"ttl": "1h"})
        self.assertEqual(e["written_ttl"], "1h")
        self.assertNotIn("client_version", e)  # never published for an own client
        self.assertEqual(e["options"]["ttl"], "1h")
        with self.assertRaisesRegex(SystemExit, "wrote the 1-hour cache: its options must say ttl 1h"):
            self.build(own_file(w1=11000))
        with self.assertRaisesRegex(SystemExit, "replies wrote 1h"):
            self.build(own_file(w1=11000), options={"ttl": "5m"})
        with self.assertRaisesRegex(SystemExit, "more than one lifetime"):
            self.build(own_file(w1=11000, w5=200), options={"ttl": "1h"})

    def test_a_ttl_the_run_set_must_be_in_the_options(self):
        env = {"CLAUDE_CODE_PROMPT_CACHE_TTL": "5m"}
        with self.assertRaisesRegex(SystemExit, "options must say ttl 5m"):
            self.build(own_file(w5=11000, client_env=env))
        e = self.build(own_file(w5=11000, client_env=env), options={"ttl": "5m"})
        self.assertEqual((e["options"]["ttl"], e["written_ttl"]), ("5m", "5m"))

    def test_a_new_own_client_run_must_record_its_isolation(self):
        with self.assertRaisesRegex(SystemExit, "isolation"):
            self.build(own_file(w1=11000, isolation=False))
        e = self.build(own_file(harness="codex", date="2026-11-07", isolation=False), route="codex-subscription")
        self.assertNotIn("written_ttl", e)  # an older run: no isolation recorded, accepted as before

    def test_check_invalid_rows_are_not_checks(self):
        e = self.build(own_file(w1=11000), options={"ttl": "1h"})
        self.assertEqual(e["checks"], [{"age": "2.5m", "age_s": 150, "warm": 1, "total": 1}])

    def test_an_own_client_limits_row_needs_the_providers_refusal(self):
        row = {"route": "claude-subscription", "client": "claude-code", "model": "m", "input_accepted": 900000}
        saved, bo.OWN_CLIENT_LIMITS = bo.OWN_CLIENT_LIMITS, True
        self.addCleanup(setattr, bo, "OWN_CLIENT_LIMITS", saved)
        with self.assertRaisesRegex(SystemExit, "needs context or input_refused"):
            bo.check_limit(row, "row")
        bo.check_limit({**row, "context": 1000000}, "row")
        bo.check_limit({**row, "input_refused": 1003000}, "row")
        bo.check_limit({**row, "client": "cliproxyapi"}, "row")  # a proxy row as before

    def test_no_own_client_limits_row_for_now(self):
        row = {"route": "claude-subscription", "client": "claude-code", "model": "m", "context": 1000000}
        with self.assertRaisesRegex(SystemExit, "not published yet"):
            bo.check_limit(row, "row")

    def test_the_maps_are_in_the_output(self):
        bo.ROOT = os.path.join(HERE, "..")
        out = bo.build()
        self.assertEqual(out["client_kinds"], bo.CLIENT_KINDS)
        # google-api is published; google-ai-ultra stays omitted until its first row exists
        self.assertEqual(out["route_kinds"], {r: k for r, k in bo.ROUTE_KINDS.items() if r != "google-ai-ultra"})
        self.assertEqual(out["schema"], 1)
        known = [k for k in out["known"] if k["client"] == "claude-code"]
        self.assertEqual(sorted(k["ttl_s"] for k in known), [300, 3600])


class Review(unittest.TestCase):
    """The review of own-clients (findings 7, 8): a late control, a run stopped on a change of lifetime, a client the
    manifest gives that the raw file does not record, a proxy's limits row given to an own client."""

    def build(self, rows, route="claude-subscription", **run):
        with tempfile.TemporaryDirectory() as root:
            audited(root)
            with open(os.path.join(root, NIGHT, "H.jsonl"), "w") as out:
                out.write("".join(json.dumps(r) + "\n" for r in rows))
            bo.ROOT = root
            # Claude Code's replies wrote the 1-hour cache: the lifetime that reached the provider is in the options.
            run = {"options": {"ttl": "1h"}, **run}
            return bo.build_cache({"runs": [{"id": "x/H", "file": NIGHT + "/H.jsonl", "route": route, "model": "m", **run}]})[0]

    def rows(self, control_late=False, stop=None):
        start = {"event": "start", "harness": "claude", "at": "2026-11-23T10:00:00Z", "effort": "low", "model": "m",
                 "isolation": {"home": "dedicated", "HOME": "throwaway", "work": "temporary"}}
        u = {"total": 29000, "cached": 28000, "write": 100, "calls": 1, "write_1h": 100, "model_matches": True}
        rows = [start, {"event": "baseline", "usage": u},
                {"event": "check", "age": "control", "ageSec": 30, "realAgeSec": 600 if control_late else 31,
                 "late": control_late, "warm": True, "usage": u},
                {"event": "check", "age": "2.5m", "late": False, "warm": True, "usage": u}]
        if stop:
            rows.append({"event": "stop", "reason": stop})
        return rows

    def test_a_late_control_is_no_control(self):
        # Refused either way: by the ladder rule, or (an own-client run) for having no valid warm control.
        with self.assertRaisesRegex(SystemExit, "must start with a control|no valid warm control .*late 1"):
            self.build(self.rows(control_late=True))
        e = self.build(self.rows())
        self.assertEqual(e["control"], {"warm": 1, "total": 1})

    def test_a_run_stopped_on_a_change_of_lifetime_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "tier-changed"):
            self.build(self.rows(stop="tier-changed"))
        self.build(self.rows(stop="quota"))  # another stop publishes what was measured, as before

    def test_the_manifest_cannot_change_the_raw_files_client(self):
        bo.ROOT = os.path.join(HERE, "..")
        run = {"id": "relabel", "file": "results/harness-2026-11-07/H1.jsonl", "route": "claude-subscription",
               "client": "claude-code", "model": "m"}
        with self.assertRaisesRegex(SystemExit, "raw file records codex-cli"):
            bo.build_cache({"runs": [run]})

    def test_an_own_client_entry_needs_its_own_raw_file(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "T.json"), "w") as f:
                json.dump(run_file(None), f)
            bo.ROOT = root
            with self.assertRaisesRegex(SystemExit, "records none"):
                bo.build_cache({"runs": [{"id": "x/T", "file": "results/T.json", "route": "claude-subscription",
                                          "client": "claude-code", "model": "m"}]})

    def test_a_proxy_limits_row_never_becomes_an_own_clients(self):
        bo.ROOT = os.path.join(HERE, "..")
        with open(os.path.join(bo.ROOT, "observed", "manifest.json")) as f:
            manifest = json.load(f)
        proxy = next(e for e in manifest["limits"] if e["route"] == "claude-subscription" and e["client"] == "cliproxyapi")
        with self.assertRaisesRegex(SystemExit, "not published yet"):
            bo.build_limits({**manifest, "limits": [{**proxy, "client": "claude-code"}]})
        # and once own-client rows are allowed, the evidence must be the client's own
        saved, bo.OWN_CLIENT_LIMITS = bo.OWN_CLIENT_LIMITS, True
        self.addCleanup(setattr, bo, "OWN_CLIENT_LIMITS", saved)
        with self.assertRaisesRegex(SystemExit, "written by None, not by claude-code"):
            bo.build_limits({**manifest, "limits": [{**proxy, "client": "claude-code"}]})


RULE_FIELDS = ("counts", "all_warm_through_s", "first_miss_s", "tested_from_s", "why_not", "thin_ages_s",
               "unchecked_between_s", "unchecked_documented_age_s", "setting_id", "stands", "latest")


class CountingRules(unittest.TestCase):
    """Made runs: what build_cache writes by the counting rules (harness/counting_rules.py)."""

    def build(self, runs):
        # runs: [(label, started, control_warm, checks, options)]
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results"))
            manifest = []
            for label, started, control, checks, options in runs:
                f = {**run_file(None), "label": label, "startedAt": started, "checks": checks,
                     "control": {"warm": control}}
                with open(os.path.join(root, "results", f"{label}.json"), "w") as out:
                    json.dump(f, out)
                manifest.append({"id": f"x/{label}", "file": f"results/{label}.json", "route": "codex-subscription",
                                 "client": "cliproxyapi", "model": "m", "options": options})
            bo.ROOT = root
            return {e["id"].split("/")[1]: e for e in bo.build_cache({"runs": manifest})}

    def checks(self, *ages):
        # ages: (age_s, warm, total)
        return [check(a, i < w) for a, w, t in ages for i in range(t)]

    def test_every_field_on_every_run(self):
        e = self.build([("A", "2026-11-17T10:00:00.000Z", True, self.checks((150, 2, 2), (300, 2, 2), (450, 1, 2)), {}),
                        ("B", "2026-11-17T11:00:00.000Z", False, self.checks((150, 2, 2)), {"reasoning": "low"})])
        for run in e.values():
            for key in RULE_FIELDS:
                self.assertIn(key, run)
        a = e["A"]
        self.assertEqual({k: a[k] for k in RULE_FIELDS[:8]},
                         {"counts": True, "all_warm_through_s": 300, "first_miss_s": 450, "tested_from_s": 150,
                          "why_not": None, "thin_ages_s": [], "unchecked_between_s": None,
                          "unchecked_documented_age_s": None})
        self.assertEqual((a["last_warm_s"], a["first_all_cold_s"]), (450, None))  # raw counts, as before
        self.assertEqual((e["B"]["all_warm_through_s"], e["B"]["first_miss_s"]), (0, 0))  # its control missed
        self.assertNotEqual(a["setting_id"], e["B"]["setting_id"])
        self.assertEqual(a["setting_id"], bo.counting_rules.setting_id({}, {}))

    def test_a_held_back_newest_run_leaves_the_older_standing(self):
        e = self.build([("OLD", "2026-11-07T10:00:00.000Z", True, self.checks((150, 3, 3), (300, 1, 3)), {}),
                        ("NEW", "2026-11-24T10:00:00.000Z", True, self.checks((150, 1, 1), (300, 1, 3)), {})])
        self.assertEqual((e["NEW"]["counts"], e["NEW"]["why_not"], e["NEW"]["all_warm_through_s"]), (False, "thin", None))
        self.assertEqual(e["NEW"]["thin_ages_s"], [150])
        self.assertEqual((e["NEW"]["latest"], e["NEW"]["stands"]), (True, False))
        self.assertEqual((e["OLD"]["latest"], e["OLD"]["stands"]), (False, True))

    def test_a_jump_is_marked_and_the_value_stays(self):
        e = self.build([("J", "2026-11-17T10:00:00.000Z", True, self.checks((150, 2, 2), (300, 2, 2), (3600, 0, 2)), {})])
        self.assertEqual((e["J"]["all_warm_through_s"], e["J"]["unchecked_between_s"]), (300, [300, 3600]))

    def test_the_rules_in_force_are_at_the_top(self):
        self.assertEqual(bo.COUNTING_RULES, {"version": 1, "control": "walk", "min_samples": 2, "sparse_ratio": 3,
                                             "revive": True, "doc": "docs/counting-rules.md"})


def parity_window(samples=None, controls=None, end=True, model="claude-opus-5-5"):
    """A made window of harness/parity.py (the public projection's shape): arms own, pi and gw, one control each."""
    start = {"kind": "start", "t": "2026-11-30T06:16:36+00:00", "tool": "parity", "route": "claude-subscription",
             "model": model, "lifetime": "1h", "effort": "low", "arms": ["own", "pi", "gw", "session"],
             "size": "real", "real_tokens": 32000,
             "drivers": {"own": {"client": "claude-code"}, "pi": {"client": "pi"}, "gw": {"client": "pi+cliproxyapi"},
                         "session": {"client": "pi+cliproxyapi+session"}}}
    rows = [{"kind": "gateway"}, start]
    usage = {"input": 32000, "cache_read": 30000, "cache_write": 1000, "cache_write_5m": 0, "cache_write_1h": 1000}
    def request(arm, role, sample, **over):
        return {"kind": "request", "arm": arm, "client": start["drivers"][arm]["client"], "role": role,
                "sample": sample, "ok": True, "calls": 1, "usage": usage, "model_ok": True, "transport_ok": True,
                "account_named": True, **over}
    for arm in ("own", "pi", "gw", "session"):
        rows.append(request(arm, "control", f"{arm}-c"))
        rows.append({"kind": "control", "arm": arm, "warm": (controls or {}).get(arm, True), "age_s": 30.0})
    for arm, age, warm, extra in samples or []:
        name = f"{arm}-real-{age}s-r{len(rows)}"
        rows.append(request(arm, "prime", name))
        rows.append(request(arm, "check", name, **extra.get("check", {})))
        rows.append({"kind": "sample", "sample": name, "arm": arm, "size": "real", "age_s": age,
                     "outcome": extra.get("outcome", "counted"), "real_age_s": age + extra.get("late", 0),
                     "priming_tokens": extra.get("priming", 31900), "warm": warm,
                     "not_counted_because": [] if extra.get("outcome", "counted") == "counted" else ["stopped"]})
    if end:
        rows.append({"kind": "end", "reason": "done"})
    return rows


class ParityWindows(unittest.TestCase):
    """A cache-parity window's arms own, pi and gw, each a cache run of its own (docs/cache-parity.md, section 7,
    amended 2026-11-30)."""

    def build(self, rows, arm="own", **run):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "results", "parity-x"))
            with open(os.path.join(root, "results", "parity-x", "w.jsonl"), "w") as f:
                f.write("".join(json.dumps(r) + "\n" for r in rows))
            bo.ROOT = root
            client = {"own": "claude-code", "pi": "pi", "gw": "pi+cliproxyapi"}.get(arm, "pi+cliproxyapi")
            entry = {"id": f"parity-x/{arm}", "file": "results/parity-x/w.jsonl", "arm": arm,
                     "route": "claude-subscription", "client": client, "model": "claude-opus-5-5",
                     "options": {"ttl": "1h"}, **run}
            return bo.build_cache({"runs": [entry]})[0]

    def ladder(self, arm, at_60=(True, True), at_65=(False, False)):
        return ([(arm, 3300, True, {}), (arm, 3300, True, {})] + [(arm, 3600, w, {}) for w in at_60]
                + [(arm, 3900, w, {}) for w in at_65])

    def test_each_arm_is_a_run_with_its_client_and_the_rules_value(self):
        for arm, client in (("own", "claude-code"), ("pi", "pi"), ("gw", "pi+cliproxyapi")):
            e = self.build(parity_window(self.ladder(arm)), arm)
            self.assertEqual((e["client"], e["parity_arm"], e["all_warm_through_s"], e["first_miss_s"],
                              e["tested_from_s"], e["unchecked_between_s"], e["unchecked_documented_age_s"]),
                             (client, arm, 3600, 3900, 3300, None, None), arm)
            self.assertEqual((e["options"], e["written_ttl"], e["prompt_tokens"], e["not_counted"]),
                             ({"ttl": "1h", "reasoning": "low"}, "1h", 32000, 0))

    def test_pi_direct_is_a_direct_client(self):
        self.assertEqual(bo.CLIENT_KINDS["pi"], "direct")

    def test_one_check_at_60_is_thin_and_the_value_stays_55(self):
        e = self.build(parity_window(self.ladder("own", at_60=(True,))))
        self.assertEqual((e["all_warm_through_s"], e["thin_ages_s"], e["first_miss_s"]), (3300, [3600], 3900))

    def test_samples_not_counted_and_late_ones_are_left_out(self):
        rows = parity_window(self.ladder("pi") + [("pi", 3900, False, {"outcome": "not checked"}),
                                                  ("pi", 3600, False, {"late": 400})])
        e = self.build(rows, "pi")
        self.assertEqual((e["not_counted"], e["late_excluded"], e["all_warm_through_s"]), (1, 1, 3600))

    def test_a_missed_control_ends_the_arm(self):
        e = self.build(parity_window(self.ladder("gw"), controls={"gw": False}), "gw")
        self.assertEqual((e["all_warm_through_s"], e["first_miss_s"]), (0, 0))

    def test_the_session_arms_and_a_missing_arm_are_refused(self):
        with self.assertRaisesRegex(SystemExit, "not a published arm"):
            self.build(parity_window(self.ladder("session")), "session")
        with self.assertRaisesRegex(SystemExit, "published one arm at a time"):
            self.build(parity_window(self.ladder("own")), None)

    def test_a_counted_sample_must_be_one_answered_request_of_the_model(self):
        for bad in ({"model_ok": False}, {"calls": 2}, {"account_named": False}, {"ok": False}):
            with self.assertRaisesRegex(SystemExit, "contradicts its own count"):
                self.build(parity_window(self.ladder("own") + [("own", 3300, True, {"check": bad})]))

    def test_a_priming_outside_3_percent_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "outside 3%"):
            self.build(parity_window(self.ladder("own") + [("own", 3300, True, {"priming": 30000})]))

    def test_the_realistic_size_is_the_sizes_rows_when_the_vendor_floor_raised_it(self):
        # the Muse windows of 2026-12-03: real_tokens 24,000 in the start line, raised to 35,000 by Muse Code's prompt
        sizes = {"kind": "sizes", "vendor_floor": 35000, "real": 35000, "target": 35000}
        rows = parity_window([("gw", 300, True, {"priming": 34900}), ("gw", 300, True, {"priming": 35100})])
        rows.insert(2, sizes)
        e = self.build(rows, "gw")
        self.assertEqual((e["prompt_tokens"], e["all_warm_through_s"]), (35000, 300))
        rows = parity_window([("gw", 300, True, {"priming": 31900})])
        rows.insert(2, sizes)
        with self.assertRaisesRegex(SystemExit, "outside 3%"):
            self.build(rows, "gw")
        rows = parity_window([("gw", 300, True, {})])
        rows.insert(2, {**sizes, "real": 20000})
        with self.assertRaisesRegex(SystemExit, "sizes row's real"):
            self.build(rows, "gw")

    def test_the_manifest_must_name_the_windows_model_and_client(self):
        with self.assertRaisesRegex(SystemExit, "not the manifest's"):
            self.build(parity_window(self.ladder("own"), model="claude-fable-5-2"))
        with self.assertRaisesRegex(SystemExit, "raw file records"):
            self.build(parity_window(self.ladder("own")), "own", client="pi")

    def test_a_window_without_its_end_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "no end line"):
            self.build(parity_window(self.ladder("own"), end=False))


class PublishedFile(unittest.TestCase):
    """observed.json as committed: the seven runs of docs/counting-rules.md, section 3."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, "..", "observed.json")) as f:
            cls.observed = json.load(f)
        cls.runs = {c["id"]: c for c in cls.observed["cache"]}

    def test_the_rules_in_force(self):
        self.assertEqual(self.observed["counting_rules"], bo.COUNTING_RULES)

    def test_every_run_has_every_field(self):
        for c in self.observed["cache"]:
            for key in RULE_FIELDS:
                self.assertIn(key, c, c["id"])
            self.assertEqual(c["counts"], c["all_warm_through_s"] is not None, c["id"])
            self.assertEqual(c["counts"], c["why_not"] is None, c["id"])
            self.assertTrue(c["counts"] or not c["stands"], c["id"])

    def test_a_missed_control_ends_the_run(self):
        for run in ("agent-gateway-2026-11-27/A2", "own-clients-2026-11-24/DV13", "logins-long-2026-11-17/CL4",
                    "own-clients-2026-11-24/DV16"):
            c = self.runs[run]
            self.assertEqual((c["counts"], c["all_warm_through_s"], c["first_miss_s"]), (True, 0, 0), run)

    def test_cx3_is_held_back_and_h1_stands_stale(self):
        # H1 (2026-11-07) is stale (docs/counting-rules.md, I6), and CX3, newer, is held back: a run that gives no value
        # replaces nothing, so H1 still stands, marked stale, with no replaced_by
        cx3, h1 = self.runs["own-clients-2026-11-24/CX3"], self.runs["harness-2026-11-07/H1"]
        self.assertEqual((cx3["counts"], cx3["why_not"], cx3["thin_ages_s"], cx3["first_miss_s"]),
                         (False, "thin", [150, 300, 450], 600))
        self.assertEqual((cx3["latest"], cx3["stands"]), (True, False))
        self.assertEqual((h1["latest"], h1["stands"], h1["all_warm_through_s"], h1["first_miss_s"]), (False, True, 300, 900))
        self.assertEqual(h1["stale"], "measured on 2026-11-07, before 2026-11-24")
        self.assertNotIn("replaced_by", h1)
        self.assertNotIn("stale", cx3)
        self.assertEqual(cx3["setting_id"], h1["setting_id"])

    def test_n1c_and_dv11_are_two_settings(self):
        n1c, dv11 = self.runs["devin-cache-investigation-2026-11-09/N1c"], self.runs["own-clients-2026-11-23/DV11"]
        self.assertNotEqual(n1c["setting_id"], dv11["setting_id"])
        self.assertEqual((n1c["all_warm_through_s"], n1c["first_miss_s"], n1c["stands"]), (0, 0, True))
        self.assertEqual((dv11["all_warm_through_s"], dv11["first_miss_s"], dv11["stands"]), (43200, None, True))

    def test_m3_is_marked_and_lm2_is_not(self):
        m3, lm2 = self.runs["meta-24h-2026-11-10/M3"], self.runs["logins-2026-11-17/LM2"]
        self.assertEqual((m3["all_warm_through_s"], m3["unchecked_between_s"]), (300, [300, 3600]))
        self.assertEqual((lm2["all_warm_through_s"], lm2["unchecked_between_s"]), (600, None))

    def test_exactly_one_run_stands_for_every_setting_that_counts(self):
        groups = {}
        for c in self.observed["cache"]:
            groups.setdefault((c["route"], c["client"], c["model"], c["setting_id"]), []).append(c)
        def replaced_by_a_sized_run(runs):
            # runs of unknown size, all older than a run of the same options whose size is known (D3 of 2026-12-01)
            newest = max(runs, key=lambda c: c["date"])
            return newest["prompt_tokens"] is None and any(
                o["prompt_tokens"] is not None and o["date"] >= newest["date"]
                and (o["route"], o["client"], o["model"], o["options"]) == (newest["route"], newest["client"],
                                                                         newest["model"], newest["options"])
                for o in self.observed["cache"])
        for key, runs in groups.items():
            standing = [c["id"] for c in runs if c["stands"]]
            if replaced_by_a_sized_run(runs):
                self.assertFalse(standing or any(c["latest"] for c in runs), key)
                continue
            # a stale run a newer run replaces for the proof (I6) still stands where it did: replacement changes no
            # published reading
            self.assertEqual(len(standing), 1 if any(c["counts"] for c in runs) else 0, key)
            self.assertEqual(sum(c["latest"] for c in runs), 1, key)
        # H1 stands without being the latest, and so do the denser runs a side-by-side window's arm never stands over
        # (docs/counting-rules.md, I5): the Codex CLI ladders CX1 and CX6 over the windows of 2026-12-02, and Devin's
        # D1p, D2p and H8 over its Pi-through-Provimux arms of that day; every setting has a run that counts. The arms
        # replace D1p, D2p and H8 for the proof only (I6): those still stand and give their published readings
        self.assertEqual(sorted(c["id"] for c in self.observed["cache"] if c["stands"] and not c["latest"]),
                         ["devin-harness-2026-11-08/D1p", "devin-harness-2026-11-08/D2p", "harness-2026-11-07/H1",
                          "harness-2026-11-07/H8", "own-clients-2026-11-24/CX1", "own-clients-2026-11-24/CX6"])
        for rid in ("devin-harness-2026-11-08/D1p", "devin-harness-2026-11-08/D2p", "harness-2026-11-07/H8"):
            self.assertTrue(self.runs[rid]["replaced_by"] and self.runs[rid]["stands"], rid)
        self.assertTrue(all(any(c["counts"] for c in runs) for runs in groups.values()))

    def test_the_marked_runs_that_stand(self):
        jump = sorted(c["id"] for c in self.observed["cache"] if c["stands"] and c["unchecked_between_s"])
        # the Sol window of 2026-12-03: Pi direct warm at 5 minutes, a miss at 30, nothing checked between; the Muse
        # Ember window of the same day: Pi through Provimux likewise (12/12 at 5 minutes, 11/12 at 30)
        # H8 and E1: stale, replaced for the proof only (I6), and still standing
        self.assertEqual(jump, ["ember-2026-11-10/E1", "harness-2026-11-07/H8", "meta-24h-2026-11-10/M3",
                                "parity-2026-12-03-codex-sol-gw/sol-pi", "parity-2026-12-03-muse/ember-gw"])
        self.assertFalse([c["id"] for c in self.observed["cache"] if c["stands"] and c["thin_ages_s"]])


    def test_the_claude_parity_windows_of_2026_11_30(self):
        for model, stands in (("opus", True), ("fable", False)):
            for arm, client in (("own", "claude-code"), ("pi", "pi"), ("gw", "pi+cliproxyapi")):
                c = self.runs[f"parity-2026-11-29/{model}-{arm}"]
                self.assertEqual((c["client"], c["all_warm_through_s"], c["first_miss_s"], c["tested_from_s"],
                                  c["unchecked_documented_age_s"], c["unchecked_between_s"], c["stands"]),
                                 (client, 3600, 3900, 3300, None, None, stands), c["id"])
        self.assertEqual(self.runs["parity-2026-11-29/fable-own"]["not_counted"], 7)
        self.assertEqual(self.runs["parity-2026-11-29/opus-own"]["not_counted"], 0)

    def test_the_claude_parity_weekend_of_2026_12_05(self):
        for model in ("opus", "fable", "sonnet", "haiku"):
            for arm, client in (("own", "claude-code"), ("pi", "pi")):
                c = self.runs[f"parity-2026-12-05-claude/{model}-5m-{arm}"]
                self.assertEqual((c["client"], c["all_warm_through_s"], c["first_miss_s"], c["tested_from_s"],
                                  c["unchecked_documented_age_s"], c["unchecked_between_s"], c["stands"],
                                  c["not_counted"], c["late_excluded"]),
                                 (client, 300, 390, 240, None, None, True, 0, 0), c["id"])
                self.assertIn("pi+cliproxyapi", c["proof"]["not_applicable"], c["id"])
        for model, warm_thru, first_miss, stands in (("fable", 3600, 3900, True), ("sonnet", 3300, 3600, False),
                                                     ("haiku", 3600, 3900, True)):
            for arm, client in (("own", "claude-code"), ("pi", "pi"), ("gw", "pi+cliproxyapi")):
                c = self.runs[f"parity-2026-12-05-claude/{model}-1h-{arm}"]
                self.assertEqual((c["client"], c["all_warm_through_s"], c["first_miss_s"], c["tested_from_s"],
                                  c["unchecked_documented_age_s"], c["unchecked_between_s"], c["stands"],
                                  c["not_counted"], c["late_excluded"]),
                                 (client, warm_thru, first_miss, 3300, None, None, stands, 0, 0), c["id"])
        self.assertEqual(
            {arm: [(x["age_s"], x["warm"], x["total"]) for x in self.runs[f"parity-2026-12-05-claude/sonnet-1h-{arm}"]["checks"]]
             for arm in ("own", "pi", "gw")},
            {
                "own": [(3300, 12, 12), (3600, 9, 12), (3900, 0, 12)],
                "pi": [(3300, 12, 12), (3600, 11, 12), (3900, 0, 12)],
                "gw": [(3300, 12, 12), (3600, 11, 12), (3900, 0, 12)],
            },
        )

    def test_the_claude_sonnet_1h_standalone_window_of_2026_12_08(self):
        for arm, client in (("own", "claude-code"), ("pi", "pi"), ("gw", "pi+cliproxyapi")):
            c = self.runs[f"parity-2026-12-08-claude-sonnet-1h/sonnet-1h-{arm}"]
            self.assertEqual((c["client"], c["all_warm_through_s"], c["first_miss_s"], c["tested_from_s"],
                              c["unchecked_documented_age_s"], c["unchecked_between_s"], c["stands"],
                              c["not_counted"], c["late_excluded"], c.get("continues")),
                             (client, 3600, 3900, 3300, None, None, True, 0, 0, None), c["id"])
            self.assertEqual([(x["age_s"], x["warm"], x["total"]) for x in c["checks"]],
                             [(3300, 12, 12), (3600, 12, 12), (3900, 0, 12)], c["id"])
        gw = self.runs["parity-2026-12-08-claude-sonnet-1h/sonnet-1h-gw"]
        self.assertEqual((gw["tools"]["pi"], gw["tools"]["pi_provimux"], gw["tools"]["provimux"]),
                         ("1.8.0", "105.1.2", "8.1.17-pmx.1"))
        own = self.runs["parity-2026-12-08-claude-sonnet-1h/sonnet-1h-own"]
        self.assertEqual(own["tools"]["client"], "2.1.335")


if __name__ == "__main__":
    unittest.main()
