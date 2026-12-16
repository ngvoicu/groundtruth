"""harness/plan.py reading providers.dev's `/api/v3/planning`: one atomic document, asked for as gzip. A header/body
dataset skew or HTTP 503 reads it again once with `Cache-Control: no-cache` (never a query parameter, which `/api/v3/*`
rejects with HTTP 400), then stops with SiteDataError; another contract, another HTTP error, an answer that is not JSON
or a malformed document stops at once. Offline `--site-data` reads a copy of the same document. Nothing is sent: fake
answers only.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
import plan as P  # noqa: E402

GENERATED_AT = "2026-12-07T07:56:50.174Z"


def planning(version, providers=None, contract=3):
    """A `/api/v3/planning` document: openai with two entries and a listing, the codex login's listing, and a lab
    (mistral) no entry and no login row names."""
    if providers is None:
        providers = [
            {"provider": "mistral", "entries": [], "listing": [{"id": "m", "released": "2026-11-01"}]},
            {"provider": "openai", "entries": [
                {"model": "gpt-x", "type": "chat", "release_date": "2026-11-20", "canonical_id": "openai/gpt-x",
                 "price_in": 1.25, "price_out": 10, "price_write": 0, "context": 400000, "input_cap": 272000,
                 "max_output": 128000, "window": {"documented": 272000, "pi": 400000, "pi_standing": "differs"},
                 "cache": {"documented": 0, "status": "not_contradicted", "pi_standing": "silent"}},
                {"model": "bare"}],
             "listing": [{"id": "gpt-x", "released": "2026-11-20", "canonical": "openai/gpt-x", "owner": "openai"},
                         {"id": "older", "released": "2026-11", "removed_on": "2026-12-01"}]},
            {"provider": "openai-codex", "entries": [],
             "listing": [{"id": "gpt-x", "owner": "openai"}, {"id": "codex-only"}]},
        ]
    return {"meta": {"contract_version": contract, "dataset_version": version, "generated_at": GENERATED_AT},
            "data": {"providers": providers}}


class FakeSite:
    """providers.dev's `/api/v3/planning` behind a cache: a cached read answers `cached`, a fresh read `fresh`. Each is a
    `(document, X-Dataset-Version)` pair or an HTTP status to raise."""

    def __init__(self, cached, fresh=None):
        self.cached, self.fresh = cached, fresh if fresh is not None else cached
        self.calls = []

    def get(self, path, fresh=False):
        self.calls.append((path, fresh))
        if "?" in path:
            raise urllib.error.HTTPError(path, 400, "Bad Request", {}, io.BytesIO(b"no query params"))
        if path != "/api/v3/planning":
            raise urllib.error.HTTPError(path, 404, "Not found", {}, io.BytesIO())
        answer = self.fresh if fresh else self.cached
        if isinstance(answer, int):
            raise urllib.error.HTTPError(path, answer, "status", {}, io.BytesIO())
        return answer


class OneDocument(unittest.TestCase):
    def test_one_request_gives_every_entry_and_the_listings_the_plan_reads(self):
        site = FakeSite((planning("d1"), "d1"))
        s = P.fetch_site(site.get)
        self.assertEqual(site.calls, [("/api/v3/planning", False)])
        self.assertEqual((s["dataset"], s["generated_at"]), ("d1", GENERATED_AT))
        self.assertEqual(sorted(s["entries"]), ["openai/bare", "openai/gpt-x"])
        # the login's listing, then the labs a canonical id or a login row names (mistral is neither)
        self.assertEqual(list(s["listings"]), ["openai-codex", "openai"])
        self.assertEqual(s["listings"]["openai"], [
            {"id": "gpt-x", "released": "2026-11-20", "canonical": "openai/gpt-x", "owner": "openai"},
            {"id": "older", "released": None, "canonical": None, "owner": None}])

    def test_an_entry_s_summary(self):
        s = P.site_from(planning("d1"))
        self.assertEqual(s["entries"]["openai/gpt-x"], {
            "provider": "openai", "model": "gpt-x", "type": "chat", "release_date": "2026-11-20",
            "canonical_id": "openai/gpt-x", "price_in": 1.25, "price_out": 10, "price_write": 0,
            "context": 400000, "input": 272000,
            "cache": {"documented": 0, "status": "not_contradicted", "pi": None, "pi_standing": "silent"},
            "window": {"documented": 272000, "status": None, "pi": 400000, "pi_standing": "differs"},
            "output": {"documented": 128000, "status": None, "pi": None, "pi_standing": None, "unavailable": True}})
        # every field left out is unknown
        bare = s["entries"]["openai/bare"]
        unknown = {"documented": None, "status": None, "pi": None, "pi_standing": None}
        self.assertEqual((bare["price_in"], bare["price_write"], bare["release_date"], bare["cache"], bare["window"]),
                         (None, None, None, unknown, unknown))
        # a documented 0 (no caching) is a value
        self.assertEqual(P.given_by(s["entries"]["openai/gpt-x"], "cache"), ["documented: 0"])


class Refetch(unittest.TestCase):
    def test_a_header_skew_reads_again_once_past_caches(self):
        site = FakeSite((planning("d1"), "d2"), (planning("d2"), "d2"))
        self.assertEqual(P.fetch_site(site.get)["dataset"], "d2")
        self.assertEqual(site.calls, [("/api/v3/planning", False), ("/api/v3/planning", True)])

    def test_a_skew_still_there_is_an_error(self):
        site = FakeSite((planning("d1"), "d2"))
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn("body is of dataset d1, header of d2", str(c.exception))
        self.assertIn("still", str(c.exception))
        self.assertEqual(len(site.calls), 2)

    def test_a_transient_503_reads_again_once_and_a_persistent_one_fails_closed(self):
        site = FakeSite(503, (planning("d1"), "d1"))
        self.assertEqual(P.fetch_site(site.get)["dataset"], "d1")
        self.assertEqual([fresh for _, fresh in site.calls], [False, True])
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(FakeSite(503).get)
        self.assertIn("HTTP 503", str(c.exception))

    def test_without_a_header_the_body_s_version_counts(self):
        self.assertEqual(P.fetch_site(FakeSite((planning("d1"), None)).get)["dataset"], "d1")


class StopsAtOnce(unittest.TestCase):
    def stops(self, site, words):
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertNotIn("still", str(c.exception))
        self.assertIn(words, str(c.exception))
        self.assertEqual(len(site.calls), 1)

    def test_another_contract_version(self):
        self.stops(FakeSite((planning("d1", contract=2), "d1")), "contract_version 2; expected 3")

    def test_another_http_error(self):
        self.stops(FakeSite(404), "HTTP 404")

    def test_a_malformed_document(self):
        for providers, words in (
                ("x", "missing its providers list"),
                ([{"provider": "openai", "entries": [{"type": "chat"}], "listing": []}], "malformed entry of openai"),
                ([{"provider": "openai", "entries": [], "listing": []}] * 2, "malformed or repeated provider"),
                ([{"provider": "openai", "entries": []}], "malformed or repeated provider")):
            with self.subTest(words):
                self.stops(FakeSite((planning("d1", providers), "d1")), words)


class LocalCopies(unittest.TestCase):
    def write(self, folder, doc):
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "planning.json")
        with open(path, "w") as f:
            json.dump(doc, f)
        return path

    def test_the_file_a_v3_folder_its_parent_and_a_dist_generation(self):
        with tempfile.TemporaryDirectory() as t:
            published = os.path.join(t, "data", "published")
            path = self.write(os.path.join(published, "v3"), planning("d1"))
            generation = os.path.join(t, "dist", "data", "v3", "d1-2026-12-07T075650.174Z")
            self.write(generation, planning("d1"))
            for where in (path, os.path.dirname(path), published, generation):
                with self.subTest(where=os.path.relpath(where, t)):
                    self.assertEqual(P.load_site(where)["dataset"], "d1")

    def test_a_folder_without_the_document_or_of_another_contract_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            v2 = os.path.join(t, "v2")
            os.makedirs(os.path.join(v2, "readings"))
            with open(os.path.join(v2, "meta.json"), "w") as f:
                json.dump({"contract_version": 2, "dataset_version": "old"}, f)
            with self.assertRaises(P.SiteDataError):
                P.load_site(v2)
            with self.assertRaises(P.SiteDataError):
                P.load_site(self.write(os.path.join(t, "v3"), planning("d1", contract=2)))
            bad = os.path.join(t, "bad", "planning.json")
            os.makedirs(os.path.dirname(bad))
            with open(bad, "w") as f:
                f.write("{")
            with self.assertRaises(P.SiteDataError):
                P.load_site(bad)


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers


class Gzip(unittest.TestCase):
    DOC = planning("d1")

    def fetch(self, body, headers, fresh=False):
        sent = []

        def urlopen(req, timeout=None):
            sent.append(req)
            return FakeResponse(body, headers)
        doc, version = P.fetch_json("/api/v3/planning", fresh=fresh, urlopen=urlopen)
        return doc, version, sent[0]

    def test_gzip_and_plain_answers_read_the_same(self):
        plain = json.dumps(self.DOC).encode()
        a = self.fetch(gzip.compress(plain), {"Content-Encoding": "gzip", "X-Dataset-Version": "d1"})
        b = self.fetch(plain, {"X-Dataset-Version": "d1"})
        c = self.fetch(gzip.compress(plain), {})  # gzip bytes without the header (a stored .gz passed on)
        self.assertEqual(a[:2], b[:2])
        self.assertEqual(a[:2], (self.DOC, "d1"))
        self.assertEqual(c[0], self.DOC)

    def test_every_request_asks_for_gzip(self):
        _, _, req = self.fetch(b"{}", {})
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(req.full_url, "https://providers.dev/api/v3/planning")
        self.assertIsNone(req.get_header("Cache-control"))

    def test_a_fresh_read_sends_no_cache_without_query_string(self):
        _, _, req = self.fetch(b"{}", {}, fresh=True)
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(req.get_header("Cache-control"), "no-cache")
        self.assertEqual(req.get_header("Pragma"), "no-cache")
        self.assertEqual(req.full_url, "https://providers.dev/api/v3/planning")

    def test_an_unknown_encoding_or_an_answer_that_is_not_json_is_an_error(self):
        with self.assertRaises(P.SiteDataError):
            self.fetch(b"\x00\x01", {"Content-Encoding": "br"})
        with self.assertRaises(P.SiteDataError):
            self.fetch(b"<html>", {})

    def test_urllib_sends_gzip_not_identity(self):
        """http.client adds `Accept-Encoding: identity` only when the request has none: ours goes on the wire."""
        import http.client
        lines = []

        class Conn(http.client.HTTPConnection):
            def send(self, data):
                lines.append(data)

            def connect(self):
                pass
        conn = Conn("providers.dev")
        conn.request("GET", "/api/v3/planning", headers={"Accept-Encoding": "gzip", "User-Agent": "groundtruth"})
        wire = b"".join(lines).decode()
        self.assertIn("Accept-Encoding: gzip", wire)
        self.assertNotIn("identity", wire)


if __name__ == "__main__":
    unittest.main()
