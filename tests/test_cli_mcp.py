"""CLI 与 MCP 服务的离线单元测试。"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TMP_HOME = tempfile.mkdtemp(prefix="resource-radar-cli-test-")
os.environ["RESOURCE_RADAR_HOME"] = TMP_HOME
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import radar  # noqa: E402
import radar_mcp  # noqa: E402


class CliUnitTest(unittest.TestCase):
    def test_build_params_maps_filters(self):
        args = Namespace(
            q="AI 绘画", limit=20, offset=5, kind="freebie", category="ai",
            obtain="free", tag="绘画", min_score=60, free=True, codes=True,
            sort="score", since=None, days=7, unexpired=True, max_age=None,
            no_merge=True, include_noise=True,
        )
        params = radar.build_params(args)
        self.assertEqual(params["search"], "AI 绘画")
        self.assertEqual(params["offset"], 5)
        self.assertEqual(params["minScore"], 60)
        self.assertEqual(params["freeOnly"], "1")
        self.assertEqual(params["hasCodes"], "1")
        self.assertEqual(params["merge"], "0")
        self.assertEqual(params["maxAgeDays"], 14)
        self.assertTrue(params["since"].endswith("Z"))

    def test_build_params_noise_doubles_limit(self):
        args = Namespace(q=None, limit=20, offset=0, include_noise=False)
        params = radar.build_params(args)
        self.assertEqual(params["limit"], 40)

    def test_fmt_item_keeps_link_and_codes(self):
        item = {
            "id": 170609,
            "kind": "freebie",
            "category": "ai",
            "score": 88,
            "obtain": "free",
            "is_free": True,
            "published_at": "2026-12-01T10:00:00Z",
            "source_id": "radar",
            "title": "免费额度",
            "summary": "一段摘要",
            "url": "https://example.com/item",
            "codes": ["ABC"],
            "tags": ["ai", "额度"],
            "expires_at": "2026-12-31T00:00:00Z",
        }
        text = radar.fmt_item(item, with_summary=True)
        self.assertIn("170609", text)
        self.assertIn("https://example.com/item", text)
        self.assertIn("兑换码 ABC", text)
        self.assertIn("截止 2026-12-31", text)

    def test_merge_by_token_dedupes_and_ranks(self):
        items_by_token = {
            "ai": [
                {"id": 1, "title": "AI 绘画", "score": 50},
                {"id": 2, "title": "AI 写作", "score": 80},
            ],
            "绘画": [
                {"id": 1, "title": "AI 绘画", "score": 50},
                {"id": 3, "title": "绘画素材", "score": 20},
            ],
        }

        def fake_get_json(cfg, path, params, ttl=None, no_cache=False):
            return {"items": items_by_token.get(params["search"], [])}

        with mock.patch.object(radar, "get_json", fake_get_json):
            payload = radar.merge_by_token(
                {"cache_ttl": 600},
                Namespace(limit=3, no_cache=False),
                {},
                ["ai", "绘画"],
            )
        self.assertEqual(payload["total"], 3)
        self.assertEqual(payload["items"][0]["id"], 1)

    def test_cli_help_lists_commands(self):
        out = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "radar.py"), "--help"],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(out.returncode, 0)
        for cmd in ("hunt", "papers", "repos", "freebie", "serve", "health"):
            self.assertIn(cmd, out.stdout)


class McpUnitTest(unittest.TestCase):
    def test_format_search(self):
        payload = {
            "query": "宏基因组",
            "total": 1,
            "elapsed_ms": 120,
            "groups": [
                {
                    "label": "PubMed 文献",
                    "count": 1,
                    "error": None,
                    "items": [
                        {
                            "title": "A paper",
                            "url": "https://pubmed.ncbi.nlm.nih.gov/1/",
                            "author": "Doe",
                            "published": "2025",
                            "category": "biomed",
                            "summary": "abstract",
                            "extra": {"doi": "10.1/x"},
                        }
                    ],
                }
            ],
        }
        text = radar_mcp.format_search(payload)
        self.assertIn("查询 宏基因组 共 1 条", text)
        self.assertIn("doi 10.1/x", text)

    def test_call_tool_dispatch(self):
        with mock.patch.object(radar_mcp, "ensure_service", return_value=True), \
             mock.patch.object(radar_mcp, "request") as req:
            req.return_value = {
                "query": "x", "total": 0, "elapsed_ms": 3, "groups": [],
            }
            text, is_error = radar_mcp.call_tool(
                "search_resources", {"query": "x", "sources": "radar", "limit": 3}
            )
        self.assertFalse(is_error)
        self.assertIn("查询 x", text)
        self.assertEqual(req.call_args.args[0], "/search")

        with mock.patch.object(radar_mcp, "ensure_service", return_value=True), \
             mock.patch.object(radar_mcp, "request", return_value={"error": "not found"}):
            text, is_error = radar_mcp.call_tool("get_resource", {"id": 1})
        self.assertTrue(is_error)

        with mock.patch.object(radar_mcp, "ensure_service", return_value=True), \
             mock.patch.object(radar_mcp, "request", return_value={"local_items": 10, "last_sync": "now", "upstream": {}}):
            text, is_error = radar_mcp.call_tool("radar_stats", {})
        self.assertFalse(is_error)
        self.assertIn("本地索引 10 条", text)

        with mock.patch.object(radar_mcp, "ensure_service", return_value=True), \
             mock.patch.object(radar_mcp, "request", return_value={"sources": [{"key": "radar", "label": "福利与资源"}]}):
            text, is_error = radar_mcp.call_tool("list_sources", {})
        self.assertIn("radar  福利与资源", text)

        with mock.patch.object(radar_mcp, "ensure_service", return_value=True):
            text, is_error = radar_mcp.call_tool("nonexistent", {})
        self.assertTrue(is_error)

    def test_handle_initialize_and_tools_list(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            radar_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(payload["result"]["serverInfo"]["name"], "resource-radar")

        buf = io.StringIO()
        with redirect_stdout(buf):
            radar_mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        payload = json.loads(buf.getvalue().strip())
        names = [t["name"] for t in payload["result"]["tools"]]
        self.assertEqual(
            names,
            ["search_resources", "get_resource", "radar_stats", "refresh_index", "list_sources"],
        )


if __name__ == "__main__":
    unittest.main()
