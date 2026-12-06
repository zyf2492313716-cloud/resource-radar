"""radar_service.py 的离线单元测试。不碰网络，不碰用户真实数据目录。"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TMP_HOME = tempfile.mkdtemp(prefix="resource-radar-test-")
os.environ["RESOURCE_RADAR_HOME"] = TMP_HOME
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import radar_service as svc  # noqa: E402


def iso(delta_days=0):
    return (datetime.now(timezone.utc) + timedelta(days=delta_days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        svc.init_db()

    def setUp(self):
        with svc.connect() as conn:
            conn.execute("DELETE FROM radar_items")
            conn.execute("DELETE FROM cache")
            conn.execute("DELETE FROM meta")

    def _seed(self):
        rows = [
            {
                "id": 1,
                "title": "免费 AI 绘画额度",
                "summary": "midjourney 试用名额",
                "kind": "freebie",
                "category": "ai",
                "obtain": "free",
                "score": 80,
                "source_id": "demo",
                "published_at": iso(-2),
                "expires_at": iso(10),
                "codes": ["CODE1"],
                "tags": ["ai", "绘画"],
            },
            {
                "id": 2,
                "title": "AI 写作工具限免",
                "summary": "写作助手",
                "kind": "freebie",
                "category": "ai",
                "obtain": "trial",
                "score": 60,
                "source_id": "demo",
                "published_at": iso(-10),
                "expires_at": "",
                "codes": [],
                "tags": ["writing"],
            },
            {
                "id": 3,
                "title": "网盘 建筑资料合集",
                "summary": "建筑图纸",
                "kind": "info",
                "category": "pan",
                "obtain": "free",
                "score": 40,
                "source_id": "demo",
                "published_at": iso(-40),
                "expires_at": "",
                "codes": [],
                "tags": [],
            },
            {
                "id": 4,
                "title": "过期 AI 福利",
                "summary": "早就过期了",
                "kind": "freebie",
                "category": "ai",
                "obtain": "free",
                "score": 90,
                "source_id": "demo",
                "published_at": iso(-1),
                "expires_at": "2020-01-01T00:00:00Z",
                "codes": [],
                "tags": [],
            },
        ]
        svc.upsert_radar(rows)

    def test_normalize_clips_and_survives_bad_json(self):
        row = {
            "rid": 9,
            "title": "T",
            "url": "https://example.com",
            "summary": "x" * 300,
            "kind": "freebie",
            "category": "ai",
            "obtain": "free",
            "score": 0,
            "source_id": "s",
            "published": "2026-01-02T03:04:05Z",
            "expires": "",
            "codes": "{not json",
            "tags": '["a","b"]',
        }
        item = svc.normalize_radar(row)
        self.assertEqual(item["id"], 9)
        self.assertEqual(item["tags"], ["a", "b"])
        self.assertEqual(item["extra"]["codes"], [])
        self.assertEqual(item["published"], "2026-01-02T03:04:05")
        self.assertEqual(len(item["summary"]), 241)
        self.assertTrue(item["summary"].endswith("…"))

    def test_and_mode_and_fallback(self):
        self._seed()
        hit = svc.search_radar_local("AI 绘画", 10)
        self.assertEqual([x["id"] for x in hit], [1])

        relaxed = svc.search_radar_local("AI 建筑", 10)
        self.assertEqual(sorted(x["id"] for x in relaxed), [1, 2, 3])

    def test_filters(self):
        self._seed()
        freebies = svc.search_radar_local("", 10, kind="freebie")
        self.assertEqual(sorted(x["id"] for x in freebies), [1, 2])

        pans = svc.search_radar_local("", 10, category="pan")
        self.assertEqual([x["id"] for x in pans], [3])

        high = svc.search_radar_local("", 10, min_score=70)
        self.assertEqual([x["id"] for x in high], [1])

        recent = svc.search_radar_local("", 10, days=3)
        self.assertEqual([x["id"] for x in recent], [1])

        obtained = svc.search_radar_local("", 10, obtain="free,conditional")
        self.assertEqual(sorted(x["id"] for x in obtained), [1, 3])

    def test_expired_rows_are_never_returned(self):
        self._seed()
        for query in ("", "AI", "过期"):
            ids = [x["id"] for x in svc.search_radar_local(query, 10)]
            self.assertNotIn(4, ids)

    def test_parse_sources(self):
        self.assertEqual(svc.parse_sources(None), ["radar"])
        self.assertEqual(svc.parse_sources(""), ["radar"])
        self.assertEqual(svc.parse_sources("all"), list(svc.ADAPTERS))
        self.assertEqual(svc.parse_sources("radar,arxiv"), ["radar", "arxiv"])
        self.assertEqual(svc.parse_sources("nope,arxiv"), ["arxiv"])
        self.assertEqual(svc.parse_sources("nope"), ["radar"])

    def test_run_search_isolates_adapter_errors_and_keeps_order(self):
        seen = {}

        def fake_radar(q, limit, **kwargs):
            seen["radar_limit"] = limit
            return [{"id": 1, "title": "r"}]

        def fake_arxiv(q, limit):
            raise RuntimeError("upstream down")

        def fake_github(q, limit):
            return [{"id": 2, "title": "g"}, {"id": 3, "title": "g2"}]

        old = svc.ADAPTERS
        svc.ADAPTERS = {
            "radar": ("福利与资源", fake_radar),
            "arxiv": ("arXiv 论文", fake_arxiv),
            "github": ("GitHub 仓库", fake_github),
        }
        try:
            payload = svc.run_search(
                {"q": ["x"], "sources": ["radar,arxiv,github"], "limit": ["999"]}
            )
        finally:
            svc.ADAPTERS = old

        self.assertEqual(seen["radar_limit"], 30)
        self.assertEqual([g["source"] for g in payload["groups"]], ["radar", "arxiv", "github"])
        self.assertEqual(payload["groups"][0]["count"], 1)
        self.assertIn("upstream down", payload["groups"][1]["error"])
        self.assertEqual(payload["groups"][2]["count"], 2)
        self.assertEqual(payload["total"], 3)

    def test_get_item_local_and_missing(self):
        self._seed()
        item = svc.get_item("1")
        self.assertEqual(item["title"], "免费 AI 绘画额度")

        old = svc.http_json
        svc.http_json = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline"))
        try:
            self.assertIsNone(svc.get_item("999999"))
        finally:
            svc.http_json = old

    def test_health_payload(self):
        health = svc.health_payload()
        self.assertTrue(health["ok"])
        self.assertEqual(health["version"], svc.VERSION)
        self.assertIn("local_items", health)


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        svc.init_db()
        cls.server = svc.ThreadingHTTPServer(("127.0.0.1", 0), svc.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        with svc.connect() as conn:
            conn.execute("DELETE FROM radar_items")

    def get(self, path):
        url = f"http://127.0.0.1:{self.port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_health_and_sources(self):
        status, payload = self.get("/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

        status, payload = self.get("/sources")
        self.assertEqual(status, 200)
        keys = [x["key"] for x in payload["sources"]]
        self.assertEqual(keys, ["radar", "arxiv", "pubmed", "github", "hn"])

    def test_search_route_uses_adapters(self):
        old = svc.ADAPTERS
        svc.ADAPTERS = {
            "radar": ("福利与资源", lambda q, limit, **kw: [{"id": 1, "title": "hit"}]),
        }
        try:
            status, payload = self.get("/search?q=test&sources=radar&limit=2")
        finally:
            svc.ADAPTERS = old
        self.assertEqual(status, 200)
        self.assertEqual(payload["query"], "test")
        self.assertEqual(payload["groups"][0]["count"], 1)

    def test_item_route_and_404(self):
        svc.upsert_radar(
            [
                {
                    "id": 7,
                    "title": "单条",
                    "url": "https://example.com/7",
                    "kind": "info",
                    "category": "tech",
                    "obtain": "free",
                    "score": 10,
                    "published_at": iso(-1),
                }
            ]
        )
        status, payload = self.get("/item?id=7")
        self.assertEqual(status, 200)
        self.assertEqual(payload["id"], 7)

        status, payload = self.get("/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", payload)


if __name__ == "__main__":
    unittest.main()
