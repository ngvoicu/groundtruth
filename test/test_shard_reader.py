"""harness/plan.py reading providers.dev `/api/v2/*`: a model missing from `/api/v2/readings/{provider}`, an extra
reading model absent from `/api/v2/entries`, a dataset-version mismatch across meta/entries/readings, or HTTP 503
reads the whole snapshot again once with `Cache-Control: no-cache` (never a `?fresh=` query parameter, which `/api/v2/*`
rejects with HTTP 400), then stops with SiteDataError naming the model or resource. Every request asks for gzip and a
plain answer reads the same. Offline `--site-data` supports published v2 snapshots cleanly. Nothing is sent: fake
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
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
import plan as P  # noqa: E402

PROVIDER = next(iter(P.PROVIDER_ROUTE))  # one of the night's own providers: its readings are matched
GENERATED_AT = "2026-12-07T07:56:50.174Z"


def snapshot(version, generated_at=GENERATED_AT):
    return {"contract_version": 2, "dataset_version": version, "generated_at": generated_at}


def meta_doc(version, providers=(PROVIDER,), generated_at=GENERATED_AT):
    return {**snapshot(version, generated_at), "directory": {"providers": list(providers), "pi_routes": []}}


def summary(model, provider=PROVIDER, typ="chat", release=None, canonical=None, price_in=1.0, price_out=4.0):
    return {
        "provider": provider, "model": model, "name": model, "canonical_id": canonical, "type": typ,
        "release_date": release, "access": "api", "limits": {"context": None, "input_cap": None,
                                                             "input_window": None, "max_output": None},
        "price": {"input": price_in, "output": price_out, "basis": "per_use", "conditional": False},
    }


def reading(model, provider=PROVIDER, write=0.5, window=400000, short_profile="5m", price_in=1.0, price_out=4.0,
            cache_doc=None, cache_status=None, cache_pi=None, cache_standing="silent", win_doc=None, win_status=None,
            win_standing="agrees", rates=None, offers=(), recommended_api=None, access="api"):
    writes = write if isinstance(write, dict) else ({"*": write} if write is not None else {})
    text_rates = rates if rates is not None else [{"when": {}, "value": {
        "input": price_in, "output": price_out, "cache_read": None, "cache_write": writes}}]
    profiles = {}
    if short_profile is not None:
        profiles[short_profile] = {"documented": {"documented": cache_doc, "status": cache_status,
                                                  "pi": cache_pi, "pi_standing": cache_standing}}
    return {
        "provider": provider, "model": model, "name": model, "canonical_id": None, "type": "chat",
        "release_date": None, "access": access, "entry": True, "offers": list(offers), "pi": [],
        "recommended_api": recommended_api,
        "limits": {"context": win_doc, "input_cap": None, "input_window": win_doc, "max_output": None},
        "pricing": {"rates": {"text": text_rates, "other": [], "withheld": []}},
        "cache": {"support": "unknown", "short_profile": short_profile, "long_profile": None, "profiles": profiles,
                  "regimes": []},
        "comparison": {
            "input_window": {"documented": win_doc, "status": win_status, "pi": window, "pi_standing": win_standing},
            "max_output": {"documented": None, "status": "unavailable", "pi": None, "pi_standing": "silent"},
        },
    }


def readings_envelope(version, models, provider=PROVIDER, generated_at=GENERATED_AT):
    return {"meta": snapshot(version, generated_at),
            "data": {"provider": provider, "listing": None, "readings": list(models)}}


OLD_META = meta_doc("v1")
OLD_SUMMARIES = [summary("m-a"), summary("m-b")]
NEW_META = meta_doc("v2")
NEW_SUMMARIES = [summary("m-a"), summary("m-b")]
NEW_READINGS = {PROVIDER: [reading("m-a"), reading("m-b", write={"5m": 1.25, "1h": 2.0}, window=1000000)]}


class FakeV2Site:
    """providers.dev `/api/v2/*` behind a cache: cached read returns `cached_*`, fresh read returns `fresh_*`."""

    def __init__(self, cached_meta, fresh_meta, cached_summaries, fresh_summaries, readings,
                 reading_version="v2", meta_header=None, entries_version=None, reading_header="v2",
                 page_size=200):
        self.cached_meta, self.fresh_meta = cached_meta, fresh_meta
        self.cached_summaries, self.fresh_summaries = cached_summaries, fresh_summaries
        self.readings = readings
        self.reading_version = reading_version
        self.reading_header = reading_header
        self.meta_header = meta_header
        self.entries_version = entries_version
        self.page_size = page_size
        self.calls = []

    def get(self, path, fresh=False):
        self.calls.append((path, fresh))
        parsed = urllib.parse.urlsplit(path)
        if parsed.path == "/api/v2/meta":
            if parsed.query:
                raise urllib.error.HTTPError(path, 400, "Bad Request", {}, io.BytesIO(b"no query params"))
            return (self.fresh_meta if fresh else self.cached_meta), self.meta_header
        if parsed.path == "/api/v2/entries":
            params = urllib.parse.parse_qs(parsed.query)
            if set(params) - {"limit", "offset"}:
                raise urllib.error.HTTPError(path, 400, "Bad Request", {}, io.BytesIO(b"invalid params"))
            offset = int(params.get("offset", ["0"])[0])
            rows = self.fresh_summaries if fresh else self.cached_summaries
            chunk = rows[offset:offset + self.page_size]
            nxt = offset + self.page_size if offset + self.page_size < len(rows) else None
            ver = self.entries_version
            if ver is None:
                ver = (self.fresh_meta if fresh else self.cached_meta)["dataset_version"]
            return {"meta": snapshot(ver), "total": len(rows), "limit": self.page_size,
                    "offset": offset, "next_offset": nxt, "data": chunk}, ver
        if parsed.path.startswith("/api/v2/readings/"):
            if parsed.query:
                raise urllib.error.HTTPError(path, 400, "Bad Request", {}, io.BytesIO(b"no query params"))
            provider = urllib.parse.unquote(parsed.path.rsplit("/", 1)[1])
            if provider not in self.readings:
                raise urllib.error.HTTPError(path, 404, "Not found", {}, io.BytesIO())
            return readings_envelope(self.reading_version, self.readings[provider], provider), self.reading_header
        raise urllib.error.HTTPError(path, 404, "Not found", {}, io.BytesIO())


class Refetch(unittest.TestCase):
    def test_stale_meta_and_entries_with_new_reading_retries_once_then_succeeds(self):
        site = FakeV2Site(OLD_META, NEW_META, [summary("m-a"), summary("m-old")], NEW_SUMMARIES, NEW_READINGS)
        s = P.fetch_site(site.get)
        e = s["entries"][f"{PROVIDER}/m-b"]
        self.assertEqual((e["price_write"], e["window"]["pi"]), (1.25, 1000000))
        self.assertEqual(s["dataset"], "v2")
        meta_reads = [c for c in site.calls if c[0] == "/api/v2/meta"]
        self.assertEqual(meta_reads, [("/api/v2/meta", False), ("/api/v2/meta", True)])
        self.assertIn((f"/api/v2/readings/{PROVIDER}", True), site.calls)

    def test_a_reading_of_another_version_retries_once_even_with_matching_models(self):
        old_readings = [reading("m-a"), reading("m-b", write=0.5)]
        calls = []

        def get(path, fresh=False):
            calls.append((path, fresh))
            if path == "/api/v2/meta":
                return (NEW_META if fresh else OLD_META), None
            if path.startswith("/api/v2/entries?"):
                ver = "v2" if fresh else "v1"
                return {"meta": snapshot(ver), "total": 2, "limit": 200, "offset": 0, "next_offset": None,
                        "data": NEW_SUMMARIES}, ver
            return readings_envelope("v2" if fresh else "v0",
                                     NEW_READINGS[PROVIDER] if fresh else old_readings), ("v2" if fresh else "v0")
        s = P.fetch_site(get)
        self.assertEqual(s["dataset"], "v2")
        self.assertEqual(s["entries"][f"{PROVIDER}/m-b"]["price_write"], 1.25)
        self.assertIn(("/api/v2/meta", True), calls)

    def test_transient_503_retries_once_then_succeeds_and_persistent_503_fails_closed(self):
        attempts = [0]
        base = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, NEW_READINGS)

        def flaky(path, fresh=False):
            if path == f"/api/v2/readings/{PROVIDER}" and not fresh and attempts[0] == 0:
                attempts[0] += 1
                raise urllib.error.HTTPError(path, 503, "Service Unavailable", {}, io.BytesIO())
            return base.get(path, fresh)
        self.assertEqual(P.fetch_site(flaky)["dataset"], "v2")

        def always_503(path, fresh=False):
            raise urllib.error.HTTPError(path, 503, "Service Unavailable", {}, io.BytesIO())
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(always_503)
        self.assertIn("503", str(c.exception))

    def test_paginated_entries_reads_all_pages_and_checks_each_page_version(self):
        rows = [summary("m-a"), summary("m-b")]
        site = FakeV2Site(NEW_META, NEW_META, rows, rows, NEW_READINGS, page_size=1)
        s = P.fetch_site(site.get)
        self.assertEqual(sorted(s["entries"]), [f"{PROVIDER}/m-a", f"{PROVIDER}/m-b"])
        entry_calls = [p for p, _ in site.calls if p.startswith("/api/v2/entries?")]
        self.assertEqual(entry_calls, ["/api/v2/entries?limit=200&offset=0", "/api/v2/entries?limit=200&offset=1"])

        bad = FakeV2Site(NEW_META, NEW_META, rows, rows, NEW_READINGS, entries_version="v9", page_size=1)
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(bad.get)
        self.assertIn("v9", str(c.exception))

    def test_both_fresh_reads_meta_once(self):
        site = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, NEW_READINGS)
        P.fetch_site(site.get)
        self.assertEqual([c for c in site.calls if c[0] == "/api/v2/meta"], [("/api/v2/meta", False)])
        self.assertFalse(any(fresh for _, fresh in site.calls))

    def test_a_model_still_missing_is_an_error_naming_it_and_its_reading(self):
        broken = {PROVIDER: [reading("m-a")]}  # m-b absent even after fresh retry
        site = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, broken)
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        text = str(c.exception)
        self.assertIn(f"{PROVIDER}/m-b", text)
        self.assertIn(f"readings/{PROVIDER}", text)
        self.assertEqual([c for c in site.calls if c[0] == "/api/v2/meta"],
                         [("/api/v2/meta", False), ("/api/v2/meta", True)])

    def test_an_extra_entry_in_reading_not_in_entries_is_an_error(self):
        site = FakeV2Site(NEW_META, NEW_META, [summary("m-a")], [summary("m-a")], NEW_READINGS)
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn(f"{PROVIDER}/m-b", str(c.exception))

    def test_a_reading_404_still_after_fresh_meta_is_an_error(self):
        site = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, {})
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn(f"readings/{PROVIDER}", str(c.exception))

    def test_versions_still_mismatched_are_an_error(self):
        site = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, NEW_READINGS,
                          reading_version="v3", reading_header="v3")
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn("v3", str(c.exception))

    def test_a_header_mismatch_with_body_is_an_error(self):
        site = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, NEW_READINGS,
                          reading_version="v2", reading_header="v3")
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn("v3", str(c.exception))

    def test_a_reading_without_a_version_header_checks_body_version(self):
        site = FakeV2Site(NEW_META, NEW_META, NEW_SUMMARIES, NEW_SUMMARIES, NEW_READINGS,
                          reading_version="v2", reading_header=None)
        self.assertEqual(P.fetch_site(site.get)["entries"][f"{PROVIDER}/m-b"]["window"]["pi"], 1000000)

    def test_wrong_contract_version_is_an_error(self):
        bad_meta = {**NEW_META, "contract_version": 1}
        site = FakeV2Site(bad_meta, bad_meta, NEW_SUMMARIES, NEW_SUMMARIES, NEW_READINGS)
        with self.assertRaises(P.SiteDataError) as c:
            P.fetch_site(site.get)
        self.assertIn("contract_version", str(c.exception))


class LocalSnapshots(unittest.TestCase):
    def _write_v2(self, folder, version="v2", models=None, reading_models=None, reading_version=None,
                  include_meta=True, include_index=True):
        os.makedirs(os.path.join(folder, "readings"), exist_ok=True)
        models = NEW_SUMMARIES if models is None else models
        reading_models = NEW_READINGS[PROVIDER] if reading_models is None else reading_models
        if include_meta:
            with open(os.path.join(folder, "meta.json"), "w") as f:
                json.dump(meta_doc(version), f)
        if include_index:
            with open(os.path.join(folder, "index.json"), "w") as f:
                json.dump({"meta": snapshot(version), "providers": [], "entries": models}, f)
        with open(os.path.join(folder, "readings", f"{PROVIDER}.json"), "w") as f:
            json.dump(readings_envelope(reading_version or version, reading_models), f)

    def test_a_copy_on_disk_missing_a_model_is_an_error_at_once(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_v2(folder, reading_models=[reading("m-a")])
            with self.assertRaises(P.SiteDataError) as c:
                P.load_site(folder)
            self.assertIn(f"{PROVIDER}/m-b", str(c.exception))
            self.assertIn(f"readings/{PROVIDER}", str(c.exception))

    def test_a_copy_on_disk_with_skewed_version_is_an_error_at_once(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_v2(folder, version="v2", reading_version="v3")
            with self.assertRaises(P.SiteDataError) as c:
                P.load_site(folder)
            self.assertIn("v3", str(c.exception))

    def test_supports_published_parent_and_meta_without_index_and_readings_only(self):
        with tempfile.TemporaryDirectory() as parent:
            self._write_v2(os.path.join(parent, "v2"))
            s = P.load_site(parent)
            self.assertEqual(s["entries"][f"{PROVIDER}/m-b"]["price_write"], 1.25)
        with tempfile.TemporaryDirectory() as folder:
            self._write_v2(folder, include_meta=True, include_index=False)
            self.assertEqual(P.load_site(folder)["entries"][f"{PROVIDER}/m-b"]["window"]["pi"], 1000000)
        with tempfile.TemporaryDirectory() as dist_gen:
            self._write_v2(dist_gen, include_meta=False, include_index=False)
            s = P.load_site(dist_gen)
            self.assertEqual(s["dataset"], "v2")
            self.assertEqual(s["entries"][f"{PROVIDER}/m-b"]["price_write"], 1.25)

    def test_legacy_or_empty_folder_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "index.json"), "w") as f:
                json.dump({"dataset_version": "v1", "entries": []}, f)
            with self.assertRaises(P.SiteDataError):
                P.load_site(folder)


class PricingRules(unittest.TestCase):
    def test_selects_short_profile_write_price_date_range_and_invariant_branch(self):
        rates = [
            {"when": {"date_range": {"from": None, "until": "2026-12-01"}},
             "value": {"input": 99.0, "output": 99.0, "cache_read": None, "cache_write": {"5m": 99.0}}},
            {"when": {"service_tier": "priority"},
             "value": {"input": 20.0, "output": 80.0, "cache_read": None, "cache_write": {"5m": 25.0}}},
            {"when": {"api": "messages"},
             "value": {"input": 4.0, "output": 20.0, "cache_read": 0.4, "cache_write": {"5m": 5.0, "1h": 8.0}}},
            {"when": {},
             "value": {"input": 4.0, "output": 25.0, "cache_read": 0.4, "cache_write": {"5m": 5.0, "1h": 8.0}}},
        ]
        # recommended_api omitted: input (4.0) and write (5.0) match across branches; output (20 vs 25) is None
        r = reading("c-1", short_profile="5m", rates=rates, recommended_api=None)
        got = P.summarize_entry(r, r, generated_at=GENERATED_AT)
        self.assertEqual((got["price_in"], got["price_out"], got["price_write"]), (4.0, None, 5.0))
        # with recommended_api = "messages", output resolves too
        r2 = reading("c-1", short_profile="5m", rates=rates, recommended_api="messages")
        got2 = P.summarize_entry(r2, r2, generated_at=GENERATED_AT)
        self.assertEqual((got2["price_in"], got2["price_out"], got2["price_write"]), (4.0, 20.0, 5.0))
        # wildcard fallback when short_profile is None
        r3 = reading("c-2", short_profile=None, write={"*": 1.5})
        self.assertEqual(P.summarize_entry(r3, r3, generated_at=GENERATED_AT)["price_write"], 1.5)


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers


class Gzip(unittest.TestCase):
    DOC = {"contract_version": 2, "dataset_version": "v2", "directory": {"providers": []}, "text": "é" * 100}

    def fetch(self, body, headers, fresh=False):
        sent = []

        def urlopen(req, timeout=None):
            sent.append(req)
            return FakeResponse(body, headers)
        doc, version = P.fetch_json("/api/v2/meta", fresh=fresh, urlopen=urlopen)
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
        self.assertEqual(req.full_url, "https://providers.dev/api/v2/meta")
        self.assertIsNone(req.get_header("Cache-control"))

    def test_a_fresh_read_sends_no_cache_without_query_string(self):
        _, _, req = self.fetch(b"{}", {}, fresh=True)
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(req.get_header("Cache-control"), "no-cache")
        self.assertEqual(req.get_header("Pragma"), "no-cache")
        self.assertEqual(req.full_url, "https://providers.dev/api/v2/meta")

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
        conn.request("GET", "/api/v2/meta", headers={"Accept-Encoding": "gzip", "User-Agent": "groundtruth"})
        wire = b"".join(lines).decode()
        self.assertIn("Accept-Encoding: gzip", wire)
        self.assertNotIn("identity", wire)


if __name__ == "__main__":
    unittest.main()
