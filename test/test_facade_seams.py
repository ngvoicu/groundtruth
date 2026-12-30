"""What is replaced on a split module is what its code uses, wherever that code now lies: harness/night.py, weekly.py,
clients.py, workday.py, workday_arms.py and scripts/build_observed.py were split into siblings, and a name replaced on
one of them must reach the code behind it, or a test would list the real Keychain, write under the real <client-home>
or alert the owner. In every test here a real process, a real request and the real <client-home> are failures.

    python3 -m unittest discover -s test -p "test_facade_seams.py"
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "harness"), os.path.join(ROOT, "scripts")]
import build_observed as BO  # noqa: E402
import clients as C  # noqa: E402
import night as N  # noqa: E402
import ports  # noqa: E402
import weekly as WN  # noqa: E402
import workday as W  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_price  # noqa: E402
import workday_report  # noqa: E402
import workday_schema  # noqa: E402

DATE = "2026-11-30"


class Reached(Exception):
    """Raised by a stand-in: the code asked the replaced name."""


class Sealed(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = os.path.realpath(folder.name)
        self.real_home = os.path.join(self.tmp, "real-client-home")
        os.mkdir(self.real_home, 0o700)
        self.replace(os.environ, GROUNDTRUTH_CLIENT_HOME=self.real_home)
        for target in ("subprocess.run", "subprocess.Popen"):
            p = mock.patch(target, side_effect=AssertionError(f"{target}: a real process was asked for"))
            p.start()
            self.addCleanup(p.stop)
        self.replace(ports, open_url=mock.Mock(side_effect=AssertionError("a real request was asked for")))
        self.addCleanup(lambda: self.assertEqual(os.listdir(self.real_home), [], "written under the real client home"))

    def replace(self, target, **names):
        for name, value in names.items():
            p = mock.patch.dict(target, {name: value}) if target is os.environ else mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def folder(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path, 0o700)
        return path


class Night(Sealed):
    def test_the_keychain_is_listed_by_night_s_dump_keychain(self):
        self.replace(N, dump_keychain=lambda: 'keychain: "k"\nclass: "genp"\n    "svce"<blob>="stand-in"\n')
        self.assertEqual([json.loads(i) for i in N.keychain_items()], [{"class": '"genp"', "svce": '"stand-in"'}])
        self.replace(N, dump_keychain=lambda: None)
        self.assertIsNone(N.keychain_items())

    def test_the_night_s_folder_lies_under_night_s_client_home(self):
        home = self.folder("home")
        self.replace(N, client_home=lambda: home)
        self.assertEqual(N.night_dir(DATE), os.path.join(home, f"night-{DATE}"))
        self.assertEqual(N.need_client_home("night"), home)
        self.assertEqual(os.path.realpath(N.make_night_dir(DATE)), os.path.join(home, f"night-{DATE}"))
        self.assertEqual(os.listdir(home), [f"night-{DATE}"])
        self.replace(N, client_home=lambda: None)
        with self.assertRaises(SystemExit):
            N.need_client_home("night")

    def test_the_everyday_state_is_read_from_night_s_list(self):
        self.folder("only")
        self.replace(N, EVERYDAY=["~/only"])
        self.assertEqual(list(N.snapshot_files(self.tmp)), ["~/only"])
        self.assertEqual(N.top_folder("added: ~/only/file"), "~/only")


class Weekly(Sealed):
    def test_the_checkout_is_read_with_weekly_s_git(self):
        asked = []

        def git(root, *args):
            asked.append((root, args[0]))
            return 1, "", "no repository here"
        self.replace(WN, _git=git)
        got = WN.check_checkout(self.tmp, dry=True)
        self.assertEqual(got["problems"], ["`git status` failed (no repository here)"])
        self.assertEqual({root for root, _ in asked}, {self.tmp})
        self.assertIn((self.tmp, "status"), asked)

    def test_the_world_looks_at_the_checkout_with_weekly_s_check(self):
        asked = []

        def check(root, update=False, dry=False):
            asked.append((root, update, dry))
            return {"problems": []}
        self.replace(WN, check_checkout=check)
        world = WN.World(self.real_home, self.tmp)
        self.assertEqual(world.checkout(True), {"problems": []})
        self.assertEqual(world.checkout(False), {"problems": []})
        self.replace(os.environ, **{WN.UPDATED_ENV: "old..new"})   # started again: it updates no more
        self.assertEqual(world.checkout(True), {"problems": [], "restarted_after": ["old", "new"]})
        self.assertEqual(asked, [(self.tmp, True, False), (self.tmp, False, True), (self.tmp, False, False)])

    def test_the_world_s_clock_audit_and_measured_value_are_weekly_s(self):
        self.replace(WN, now_local=lambda: "the stand-in's time", audit=lambda *a: ("audit", *a),
                     new_value=lambda *a: ("value", *a))
        world = WN.World(self.real_home, self.tmp)
        self.assertEqual(world.now(), "the stand-in's time")
        self.assertEqual(world.audit(DATE), ("audit", DATE, self.real_home, self.tmp))
        self.assertEqual(world.new_value({"id": "x"}), ("value", {"id": "x"}, self.tmp))


class Clients(Sealed):
    def test_the_sandbox_and_the_keychain_barrier_run_the_same_program(self):
        program = os.path.join(self.tmp, "sandbox-exec")
        with open(program, "w"):
            pass
        ran = []

        def run(argv, **_):
            ran.append(argv)
            return types.SimpleNamespace(returncode=0 if argv[-1] == "/usr/bin/true" else 1, stdout="", stderr="")
        self.replace(C, SANDBOX_EXEC=program, CONFINED=True, _BARRIER_SHOWN=set())
        self.replace(ports, require_mac=lambda who: None)
        home = self.folder("home")
        with mock.patch("subprocess.run", run):
            argv = C.confine(["claude"], {}, [os.path.join(home, "state")], user_home=home, no_keychain=True)
        self.assertEqual([a[0] for a in ran], [program, program])   # /usr/bin/true, then the stand-in `security`
        self.assertEqual((argv[0], argv[-1]), (program, "claude"))
        self.assertEqual(C._BARRIER_SHOWN, {argv[2]})

    def test_a_throwaway_home_is_made_only_where_clients_check_folder_allows(self):
        base = self.folder("base")
        self.replace(C, check_folder=mock.Mock(side_effect=Reached))
        with self.assertRaises(Reached):
            C.prepare_home("claude-code", os.path.join(base, "claude-code"), base, ROOT, self.real_home)
        self.assertEqual(os.listdir(base), [])


class BuildObserved(Sealed):
    def test_a_run_is_read_by_build_observed_s_reader_of_its_kind(self):
        self.replace(BO, ROOT=self.tmp, **{name: lambda *a, name=name: (name, *a) for name in
                                           ("read_plain", "read_parity", "read_gateway", "read_harness")})
        window = [{"kind": "versions"}, {"kind": "start", "tool": "parity"}]
        for name, rows in (("window", window), ("gateway", [{"tool": "agent_gateway"}]), ("probe", [{"kind": "start"}])):
            with open(os.path.join(self.tmp, name + ".jsonl"), "w") as f:
                f.writelines(json.dumps(r) + "\n" for r in rows)
        self.assertEqual(BO.read_run("a.json", campaign_model="m"), ("read_plain", "a.json", "m"))
        self.assertEqual(BO.read_run("a.json", "pi"), ("read_parity", "a.json", "pi"))
        self.assertEqual(BO.read_run("window.jsonl", "pi"), ("read_parity", "window.jsonl", "pi", window))
        self.assertEqual(BO.read_run("gateway.jsonl"), ("read_gateway", "gateway.jsonl"))
        self.assertEqual(BO.read_run("probe.jsonl"), ("read_harness", "probe.jsonl"))

    def test_a_window_s_versions_come_from_build_observed_s_functions(self):
        needs = BO.PARITY_NEEDS["pi"]
        self.replace(BO, parity_backfill=lambda: {"w.jsonl": {"versions": dict.fromkeys(needs, "1.2.3")}})
        tools, missing = BO.parity_tools("w.jsonl", {"t": "2026-11-20T00:00:00Z"}, [], "pi", "pi")
        self.assertEqual(([tools[k] for k in needs], missing), (["1.2.3"] * len(needs), {}))
        with open(os.path.join(ROOT, BO.MANIFEST)) as f:
            run = next(r for r in json.load(f)["runs"] if r.get("arm"))
        self.replace(BO, parity_tools=mock.Mock(side_effect=Reached))
        with self.assertRaises(Reached):
            BO.read_parity(run["file"], run["arm"])


class Workday(Sealed):
    def test_an_alert_goes_through_workday_s_critical_alert(self):
        said = []
        self.replace(W, critical_alert=lambda title, message, run_id=None, popen=None: said.append((title, run_id)))
        W.alert_unexpected_exit("K", "main", "exit 1", run_id="r")
        W.alert_keep_warm_refused("K", "b1-01", "why", run_id="r")
        self.assertEqual(said, [("Workday Pi exited unexpectedly (K/main)", "r"), ("Workday keep-warm refused (K)", "r")])

    def test_the_day_s_guards_read_the_ledger_a_run_is_claimed_in(self):
        ledger, pilots = os.path.join(self.tmp, "runs.jsonl"), os.path.join(self.tmp, "pilots.jsonl")
        self.replace(W, ledger_path=lambda g: ledger, pilots_path=lambda g: pilots)
        W.claim(self.real_home, {"run": "one", "date": DATE, "route": "openai-api"})
        self.assertEqual([r["run"] for r in W.ledger(self.real_home)], ["one"])
        self.assertFalse(W.guard_account_day("openai-api", DATE, self.real_home, results=())[1])
        self.assertIn("1 other working-day run", W.guard_machine_day("openrouter", DATE, self.real_home)[2])
        pilot = {"route": "codex-subscription", "model": "m", "points": 2, "tokens": 10}
        W.private_write_row(pilots, pilot)
        self.assertEqual(W.latest_pilot(self.real_home, "codex-subscription", "m"), pilot)


class WorkdayArms(Sealed):
    def test_an_own_client_starts_under_workday_arms_own_sandboxed(self):
        self.replace(WA, own_sandboxed=mock.Mock(side_effect=Reached))
        for route, name in (("claude-subscription", "ClaudeCodeSession"), ("codex-subscription", "CodexSession")):
            cls = WA.own_session_class(route)
            self.assertIs(cls, getattr(WA, name))
            session = cls("C", "main", "m", {}, self.folder(name), self.tmp, "client", "medium", say=lambda *a: None)
            self.addCleanup(session.close)
            with self.assertRaises(Reached):
                list(session._lines(["client"], "a message", 5))

    def test_the_session_class_of_a_route_is_workday_arms_own(self):
        self.replace(WA, ClaudeCodeSession="claude's", CodexSession="codex's")
        self.assertEqual([WA.own_session_class(r) for r in ("claude-subscription", "codex-subscription")],
                         ["claude's", "codex's"])

    def test_the_pins_are_resolved_by_workday_arms_functions(self):
        self.replace(WA, resolve_npm=lambda name, wanted, view: types.SimpleNamespace(name=name),
                     resolve_provimux=lambda wanted, releases: types.SimpleNamespace(name="provimux"))
        arm = {"id": "KP", "client": "pi", "packages": ["pi-provimux"], "through": "provimux"}
        pins = WA.resolve_pins({"arms": [arm]}, ["KP"], "openai-api")
        self.assertEqual([p.name for p in pins], [WA.PI_PACKAGE, "pi-provimux", "provimux"])


class Names(unittest.TestCase):
    # The imports the split left without a use in the module itself; a reader may still reach them through it.
    KEPT = {
        BO: "Counter datetime defaultdict hashlib statistics", C: "dataclass unicodedata", N: "NP",
        WN: "ZoneInfo glob ports signal time", W: "WS dt hashlib inspect math",
        WA: "CL PT inspect queue signal threading time uuid", workday_price: "PL ZoneInfo json re time",
        workday_report: "iso wp", workday_schema: "hashlib json math"}

    def test_a_split_module_keeps_every_name_it_had(self):
        gone = [f"{module.__name__}.{name}" for module, names in self.KEPT.items() for name in names.split()
                if not hasattr(module, name)]
        self.assertEqual(gone, [])


if __name__ == "__main__":
    unittest.main()
