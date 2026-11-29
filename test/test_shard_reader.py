"""harness/plan.py reading providers.dev: a model missing from the shard the index names reads the index again once
past every cache, then stops with an error naming the model and the shard, never a record without values; shards
of another dataset version than the index the same; every request asks for gzip and a plain answer reads the same.
Nothing is sent: fake answers only.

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

PROVIDER = next(iter(P.PROVIDER_ROUTE))  # one of the night's own providers: its full records are read


def record(model, write=0.5, window=400000):
    return {"id": model, "cost": {"text": {"input": {"cache": {"write": write}}}},
            "providers_dev": {"pi": {"values": [{"field": "context_window", "pi": window, "standing": "agrees"}]}}}


def index(version, shards):
    """An index of `version` placing each model (model -> shard number) of PROVIDER."""
    return {"dataset_version": version, "providers": [{"id": PROVIDER}],
            "entries": [{"provider": PROVIDER, "model": m, "shard": n, "type": "chat"} for m, n in shards.items()]}


# Before a publication `m-b` was in shard 0; the publication moved it to shard 1.
OLD_INDEX = index("v1", {"m-a": 0, "m-b": 0})
NEW_INDEX = index("v2", {"m-a": 0, "m-b": 1})
NEW_SHARDS = {0: {"m-a": record("m-a")}, 1: {"m-b": record("m-b", write=1.25, window=1000000)}}


class FakeSite:
    """providers.dev behind a cache: a cached read gives `cached` (index), a fresh one `index`; shards per number.
    Records every path asked for and whether fresh."""

    def __init__(self, cached, fresh, shards, shard_version="v2", index_header=None):
        self.cached, self.fresh, self.shards = cached, fresh, shards
        self.shard_version, self.index_header = shard_version, index_header
        self.calls = []

    def get(self, path, fresh=False):
        self.calls.append((path, fresh))
        if path == "/data/index.json":
            return (self.fresh if fresh else self.cached), self.index_header
        if path.startswith("/data/listings/"):
            raise urllib.error.HTTPError(path, 404, "Not found", {}, io.BytesIO())
        n = int(path.rsplit("/", 1)[1].split(".")[0])
        if n not in self.shards:
            raise urllib.error.HTTPError(path, 404, "Not found", {}, io.BytesIO())
        return self.shards[n], self.shard_version


class Refetch(unittest.TestCase):
    def test_an_old_index_with_new_shards_reads_the_index_again_then_succeeds(self):
        site = FakeSite(OLD_INDEX, NEW_INDEX, NEW_SHARDS)
        s = P.fetch_site(site.get)
        e = s["entries"][f"{PROVIDER}/m-b"]
        self.assertEqual((e["price_write"], e["window"]["pi"]), (1.25, 1000000))  # nothing lost
        self.assertEqual(s["dataset"], "v2")
        index_reads = [c for c in site.calls if c[0] == "/data/index.json"]
        self.assertEqual(index_reads, [("/data/index.json", False), ("/data/index.json", True)])  # once again, fresh
        self.assertIn((f"/data/entries/{PROVIDER}/1.json", True), site.calls)

    def test_a_shard_of_another_version_reads_again_even_with_the_model_in_it(self):
        old_shards = {0: {"m-a": record("m-a"), "m-b": record("m-b")}}
        calls = []

        def get(path, fresh=False):
            calls.append((path, fresh))
            if path == "/data/index.json":
                return (NEW_INDEX if fresh else index("v1", {"m-a": 0, "m-b": 0})), None
            if path.startswith("/data/listings/"):
                raise urllib.error.HTTPError(path, 404, "Not found", {}, io.BytesIO())
            n = int(path.rsplit("/", 1)[1].split(".")[0])
            return (NEW_SHARDS if fresh else old_shards)[n], ("v2" if fresh else "v0")
        s = P.fetch_site(get)
        self.assertEqual(s["dataset"], "v2")
        self.assertEqual(s["entries"][f"{PROVIDER}/m-b"]["price_write"], 1.25)
        self.assertIn(("/data/index.json", True), calls)

    def test_both_fresh_reads_the_index_once(self):
        site = FakeSite(NEW_INDEX, NEW_INDEX, NEW_SHARDS)
        P.fetch_site(site.get)
        self.assertEqual([c for c in site.calls if c[0] == "/data/index.json"], [("/data/index.json", False)])
        self.assertFalse(any(fresh for _, fresh in site.calls))

    def test_a_model_still_missing_is_an_error_naming_it_and_its_shard_not_none(self):
        broken = {0: {"m-a": record("m-a")}, 1: {}}  # the index names m-b in shard 1 even fresh; it isn't there
        site = FakeSite(NEW_INDEX, NEW_INDEX, broken)
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        text = str(c.exception)
        self.assertIn(f"{PROVIDER}/m-b", text)
        self.assertIn(f"entries/{PROVIDER}/1.json", text)
        self.assertEqual([c for c in site.calls if c[0] == "/data/index.json"],
                         [("/data/index.json", False), ("/data/index.json", True)])  # tried again once, no more

    def test_a_shard_gone_still_after_a_fresh_index_is_an_error(self):
        site = FakeSite(NEW_INDEX, NEW_INDEX, {0: {"m-a": record("m-a")}})  # shard 1: 404 every time
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn(f"entries/{PROVIDER}/1.json", str(c.exception))

    def test_versions_still_mismatched_are_an_error(self):
        site = FakeSite(NEW_INDEX, NEW_INDEX, NEW_SHARDS, shard_version="v3")
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn("v3", str(c.exception))

    def test_a_shard_without_a_version_header_is_compared_by_its_models_alone(self):
        site = FakeSite(NEW_INDEX, NEW_INDEX, NEW_SHARDS, shard_version=None)
        self.assertEqual(P.fetch_site(site.get)["entries"][f"{PROVIDER}/m-b"]["window"]["pi"], 1000000)

    def test_a_copy_on_disk_missing_a_model_is_an_error_at_once(self):
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "entries", PROVIDER))
            with open(os.path.join(folder, "index.json"), "w") as f:
                json.dump(OLD_INDEX, f)
            with open(os.path.join(folder, "entries", PROVIDER, "0.json"), "w") as f:
                json.dump(NEW_SHARDS[0], f)
            with self.assertRaises(P.SiteDataError) as c:
                P.load_site(folder)
            self.assertIn(f"{PROVIDER}/m-b", str(c.exception))
            self.assertIn(f"entries/{PROVIDER}/0.json", str(c.exception))


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers


class Gzip(unittest.TestCase):
    DOC = {"dataset_version": "v2", "entries": [], "text": "é" * 100}

    def fetch(self, body, headers, fresh=False):
        sent = []

        def urlopen(req, timeout=None):
            sent.append(req)
            return FakeResponse(body, headers)
        doc, version = P.fetch_json("/data/index.json", fresh=fresh, urlopen=urlopen)
        return doc, version, sent[0]

    def test_gzip_and_plain_answers_read_the_same(self):
        plain = json.dumps(self.DOC).encode()
        a = self.fetch(gzip.compress(plain), {"Content-Encoding": "gzip", "X-Dataset-Version": "v2"})
        b = self.fetch(plain, {"X-Dataset-Version": "v2"})
        c = self.fetch(gzip.compress(plain), {})  # gzip bytes without the header (a stored .gz passed on)
        self.assertEqual(a[:2], b[:2])
        self.assertEqual(a[:2], (self.DOC, "v2"))
        self.assertEqual(c[0], self.DOC)

    def test_every_request_asks_for_gzip(self):
        _, _, req = self.fetch(b"{}", {})
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(req.full_url, "https://providers.dev/data/index.json")
        self.assertIsNone(req.get_header("Cache-control"))

    def test_a_fresh_read_passes_every_cache(self):
        _, _, req = self.fetch(b"{}", {}, fresh=True)
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(req.get_header("Cache-control"), "no-cache")
        self.assertRegex(req.full_url, r"^https://providers\.dev/data/index\.json\?fresh=\d+$")

    def test_an_unknown_encoding_is_an_error(self):
        with self.assertRaises(P.SiteDataError):
            self.fetch(b"\x00\x01", {"Content-Encoding": "br"})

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
        conn.request("GET", "/data/index.json", headers={"Accept-Encoding": "gzip", "User-Agent": "groundtruth"})
        wire = b"".join(lines).decode()
        self.assertIn("Accept-Encoding: gzip", wire)
        self.assertNotIn("identity", wire)


if __name__ == "__main__":
    unittest.main()
