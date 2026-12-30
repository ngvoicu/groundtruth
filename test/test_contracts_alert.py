"""The alert of the daily cross-repo contracts run: the script of the `alert` job in
.github/workflows/cross-repo-contracts.yml, run as it is written there, with a stand-in `gh` that applies the script's
own --jq filter to a made-up list of issues. Nothing is sent.

    python3 -m unittest discover -s test -p test_contracts_alert.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "cross-repo-contracts.yml")
ISSUES = "repos/owner/name/issues"
RUN = "https://github.com/owner/name/actions/runs/1/attempts/1"

GH = """#!%s
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as f:
    f.write(json.dumps(args) + "\\n")
if "--jq" in args:
    if "ISSUES" not in os.environ:
        sys.exit("gh: HTTP 502")
    sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=os.environ["ISSUES"], text=True).returncode)
""" % sys.executable


def alert_job():
    with open(WORKFLOW) as f:
        return f.read().split("\n  alert:\n")[1]


TITLE = re.search(r'TITLE: "(.+)"', alert_job()).group(1)
SCRIPT = textwrap.dedent(alert_job().split("        run: |\n")[1])


def issue(number, title=TITLE, author="github-actions[bot]", **more):
    return {"number": number, "title": title, "user": {"login": author}, **more}


@unittest.skipUnless(shutil.which("jq"), "needs jq, which gh has built in")
class TheAlertIssue(unittest.TestCase):
    def run_script(self, result, issues):
        """The exit code, and the calls after the listing."""
        with tempfile.TemporaryDirectory() as tmp:
            gh, calls = os.path.join(tmp, "gh"), os.path.join(tmp, "calls")
            with open(gh, "w") as f:
                f.write(GH)
            os.chmod(gh, 0o755)
            env = {"PATH": tmp + os.pathsep + os.environ["PATH"], "CALLS": calls, "RESULT": result, "TITLE": TITLE,
                   "RUN_URL": RUN, "GITHUB_REPOSITORY": "owner/name"}
            if issues is not None:
                env["ISSUES"] = json.dumps(issues)
            r = subprocess.run(["bash", "-e", "-c", SCRIPT], env=env, capture_output=True, text=True, timeout=60)
            with open(calls) as f:
                listing, *writes = map(json.loads, f)
        self.assertIn(f"{ISSUES}?state=open&per_page=100", listing)
        self.assertIn("--paginate", listing)
        return r.returncode, writes

    def test_the_first_failed_run_opens_it(self):
        for result in ("failure", "cancelled"):  # cancelled: the job ran past its time limit
            code, writes = self.run_script(result, [issue(3, title="something else")])
            self.assertEqual((code, len(writes)), (0, 1))
            self.assertEqual(writes[0][1], ISSUES)
            self.assertIn("title=" + TITLE, writes[0])
            self.assertIn(f"({result}): {RUN}", writes[0][-1])

    def test_a_later_failed_run_adds_nothing(self):
        self.assertEqual(self.run_script("failure", [issue(3, title="else"), issue(7)]), (0, []))

    def test_the_next_run_that_succeeds_closes_it(self):
        code, writes = self.run_script("success", [issue(9), issue(7)])
        self.assertEqual((code, len(writes)), (0, 2))
        self.assertEqual(writes[0][1], f"{ISSUES}/9/comments")
        self.assertIn(RUN, writes[0][-1])
        self.assertEqual(writes[1][1:4], ["--method", "PATCH", f"{ISSUES}/9"])
        self.assertIn("state=closed", writes[1])

    def test_a_run_that_succeeds_with_no_alert_open_writes_nothing(self):
        self.assertEqual(self.run_script("success", []), (0, []))

    def test_an_issue_by_anyone_else_or_a_pull_request_is_not_the_alert(self):
        others = [issue(4, author="someone"), issue(5, author="github-actions"), issue(6, pull_request={"url": "x"})]
        self.assertEqual(self.run_script("success", others), (0, []))
        code, writes = self.run_script("failure", others)
        self.assertEqual((code, [w[1] for w in writes]), (0, [ISSUES]))

    def test_a_list_that_cannot_be_read_stops_it_before_any_write(self):
        for result in ("failure", "success"):
            code, writes = self.run_script(result, None)
            self.assertNotEqual(code, 0)
            self.assertEqual(writes, [])


class TheToken(unittest.TestCase):
    def test_only_the_alert_job_writes_and_only_issues(self):
        with open(WORKFLOW) as f:
            before = f.read().split("\n  alert:\n")[0]
        self.assertNotIn("write", re.findall(r"^\s+[\w-]+: (\w+)$", before, re.M))
        self.assertIn("\n    permissions:\n      issues: write\n    steps:\n", alert_job())
        self.assertNotIn("uses:", alert_job())


if __name__ == "__main__":
    unittest.main()
