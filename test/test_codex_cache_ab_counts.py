"""harness/codex_cache_ab_counts.py: the README of codex-cache-ab-2026-11-29 against its raw files. Reads files only."""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import codex_cache_ab_counts as C  # noqa: E402

FOLDER = os.path.join(ROOT, "results", "codex-cache-ab-2026-11-29")


def run(folder):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = C.main(["codex_cache_ab_counts.py", folder])
    return code, out.getvalue()


class TestCounts(unittest.TestCase):
    def test_the_readme_matches_the_three_files(self):
        code, out = run(FOLDER)
        self.assertEqual(code, 0, out)
        self.assertIn("README: matches the files", out)
        self.assertIn("AB1: 65 request rows", out)
        self.assertIn("AB2: 36 request rows", out)
        self.assertIn("AB3: 39 request rows", out)

    def test_three_tables_one_per_run(self):
        with open(os.path.join(FOLDER, "README.md")) as f:
            found = [t[0] for t in C.tables(f.read())]
        self.assertEqual(found, ["AB1", "AB2", "AB3"])

    def test_the_cache_reads_cell(self):
        self.assertEqual(C.parse_cached("8,192 ×4, 0"), [0, 8192, 8192, 8192, 8192])
        self.assertEqual(C.parse_cached("7,936, 8,192, 0"), [0, 7936, 8192])

    def _changed(self, old, new):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for name in ("AB1.jsonl", "AB2.jsonl", "AB3.jsonl"):
            shutil.copy(os.path.join(FOLDER, name), tmp)
        with open(os.path.join(FOLDER, "README.md")) as f:
            text = f.read()
        self.assertEqual(text.count(old), 1, old)
        with open(os.path.join(tmp, "README.md"), "w") as f:
            f.write(text.replace(old, new))
        return run(tmp)

    def test_a_wrong_warm_count_is_a_mismatch(self):
        code, out = self._changed("| warm (2,560 of 2,912) | **2 / 5** |", "| warm (2,560 of 2,912) | **3 / 5** |")
        self.assertEqual(code, 1)
        self.assertIn("MISMATCH AB3 arm b: checks 3 / 5, the file 2 / 5", out)

    def test_a_wrong_cache_read_is_a_mismatch(self):
        code, out = self._changed("| 24,064, 0, 24,064 |", "| 24,064 ×3 |")
        self.assertEqual(code, 1)
        self.assertIn("MISMATCH AB2 arm c: cached", out)

    def test_a_wrong_request_total_is_a_mismatch(self):
        code, out = self._changed("(39 requests)", "(36 requests)")
        self.assertEqual(code, 1)
        self.assertIn("MISMATCH AB3: '36 requests', the file 39 request rows", out)


if __name__ == "__main__":
    unittest.main()
