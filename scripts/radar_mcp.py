#!/usr/bin/env python3
"""资源雷达 MCP 服务（stdio）。

把本地聚合服务的检索能力暴露成标准 MCP 工具，供支持 MCP 的客户端直接调用。
不依赖第三方库，协议按 JSON-RPC 2.0 逐行处理，日志只写 stderr。
"""

import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.1.0"
SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.json"
UA = "resource-radar-mcp/1.1"


def load_config():
    cfg = {"instance": "https://radar.zichuanlan.top", "local_port": 8791, "timeout": 20}
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text("utf-8")))
    except Exception:
        pass
    if os.environ.get("RADAR_INSTANCE"):
        cfg["instance"] = os.environ["RADAR_INSTANCE"]
    cfg["instance"] = str(cfg["instance"]).rstrip("/")
    return cfg


CONFIG = load_config()


def local_base():
    return "http://127.0.0.1:%d" % int(CONFIG.get("local_port", 8791))


def request(path, params=None, timeout=40):
    url = local_base() + path
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", [], 0)}
        if clean:
            url += "?" + urllib.parse.urlencode(clean, doseq=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def alive():
    try:
        request("/health", timeout=1)
        return True
    except Exception:
        return False


def ensure_service():
    if alive():
        return True
    service = SKILL_DIR / "scripts" / "radar_service.py"
    home = Path(
        os.environ.get("RESOURCE_RADAR_HOME")
        or (Path.home() / "Library" / "Application Support" / "ResourceRadar")
    )
    try:
        (home / "logs").mkdir(parents=True, exist_ok=True)
        log = open(home / "logs" / "service.log", "a")
        subprocess.Popen(
            [sys.executable, str(service)],
            stdout=log,
            stderr=log,
            start_new_session=True,
            cwd=str(SKILL_DIR),
        )
    except Exception:
        return False
    for _ in range(24):
        time.sleep(0.25)
        if alive():
            return True
    return False


def clip(text, size=200):
    text = " ".join((text or "").split())
    return text[:size] + "…" if len(text) > size else text


def format_search(payload):
    lines = [
        "查询 %s 共 %s 条，耗时 %sms"
        % (payload.get("query") or "（空）", payload.get("total"), payload.get("elapsed_ms"))
    ]
    for group in payload.get("groups") or []:
        lines.append("")
        if group.get("error"):
            lines.append("[%s] 失败：%s" % (group.get("label"), group["error"]))
            continue
        lines.append("[%s] %s 条" % (group.get("label"), group.get("count")))
        for item in group.get("items") or []:
            lines.append("- %s" % item.get("title"))
            lines.append("  %s" % item.get("url"))
            meta = "  ".join(
                str(x)
                for x in (item.get("author"), item.get("published"), item.get("category"))
                if x
            )
            if meta:
                lines.append("  " + meta)
            if item.get("summary"):
                lines.append("  " + clip(item["summary"], 180))
            extra = item.get("extra") or {}
            notes = []
            if extra.get("codes"):
                notes.append("兑换码 " + " / ".join(str(c) for c in extra["codes"]))
            if extra.get("stars"):
                notes.append("star %s" % extra["stars"])
            if extra.get("points"):
                notes.append("%s 分" % extra["points"])
            if extra.get("doi"):
                notes.append("doi %s" % extra["doi"])
            if notes:
                lines.append("  " + "  ".join(notes))
    return "\n".join(lines)


def format_item(item):
    lines = [item.get("title") or ""]
    if item.get("url"):
        lines.append(item["url"])
    meta = [
        str(x)
        for x in (item.get("author"), item.get("published"), item.get("kind"), item.get("category"))
        if x
    ]
    if meta:
        lines.append("  ".join(meta))
    if item.get("summary"):
        lines.append(clip(item["summary"], 600))
    if item.get("codes"):
        lines.append("兑换码 " + " / ".join(str(c) for c in item["codes"]))
    if item.get("expires_at"):
        lines.append("截止 " + str(item["expires_at"])[:19])
    if item.get("content"):
        lines.append(clip(item["content"], 4000))
    return "\n".join([line for line in lines if line])


TOOLS = [
    {
        "name": "search_resources",
        "description": "跨源检索资源与资料。来源可选福利库 radar、arXiv 论文、PubMed 文献、GitHub 仓库、Hacker News。适合找免费福利、网盘分享、开源项目、论文和技术讨论。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词，中文英文都可以"},
                "sources": {
                    "type": "string",
                    "description": "逗号分隔：radar,arxiv,pubmed,github,hn，all 表示全查，默认 radar",
                },
                "limit": {"type": "integer", "description": "每个来源返回多少条，默认 6，最多 30"},
                "kind": {"type": "string", "description": "只对 radar 生效：freebie,deal,opensource,news,info"},
                "category": {"type": "string", "description": "只对 radar 生效，比如 pan,ai,game,software"},
                "days": {"type": "integer", "description": "只对 radar 生效，最近多少天"},
                "min_score": {"type": "integer", "description": "只对 radar 生效，质量分下限 0 到 100"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_resource",
        "description": "取单条资源的详情。id 来自 search_resources 返回的 radar 条目编号。",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "integer", "description": "radar 条目 id"}},
            "required": ["id"],
        },
    },
    {
        "name": "radar_stats",
        "description": "看资源库概况：本地索引多少条、上游总量、各形态与分类分布、最近同步时间。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "refresh_index",
        "description": "立刻触发一次资源库增量同步。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_sources",
        "description": "列出可用检索来源。",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def call_tool(name, arguments):
    if not ensure_service():
        return "本地服务没起来。先运行 install.sh，或者手动执行 scripts/radar_service.py。", True

    if name == "search_resources":
        params = {
            "q": arguments.get("query"),
            "sources": arguments.get("sources") or "radar",
            "limit": arguments.get("limit") or 6,
            "kind": arguments.get("kind"),
            "category": arguments.get("category"),
            "days": arguments.get("days"),
            "min_score": arguments.get("min_score"),
        }
        return format_search(request("/search", params, timeout=60)), False

    if name == "get_resource":
        item = request("/item", {"id": arguments.get("id")}, timeout=30)
        if item.get("error"):
            return "没有找到这条资源，可能已经过期。", True
        return format_item(item), False

    if name == "radar_stats":
        data = request("/stats", timeout=30)
        upstream = data.get("upstream") or {}
        totals = upstream.get("totals") or {}
        kinds = "，".join("%s %s" % (k.get("kind"), k.get("n")) for k in upstream.get("byKind") or [])
        return (
            "本地索引 %s 条，最近同步 %s\n"
            "上游总量 %s，在架 %s，白嫖 %s\n"
            "形态分布 %s"
            % (
                data.get("local_items"),
                data.get("last_sync"),
                totals.get("total"),
                totals.get("active"),
                totals.get("cleanFree"),
                kinds,
            )
        ), False

    if name == "refresh_index":
        request("/refresh", timeout=10)
        return "已触发后台同步。", False

    if name == "list_sources":
        data = request("/sources", timeout=10)
        return "\n".join("%s  %s" % (s["key"], s["label"]) for s in data.get("sources") or []), False

    return "未知工具：%s" % name, True


def respond(payload, msg_id):
    payload["id"] = msg_id
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(message):
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}

    if method == "initialize":
        respond(
            {
                "jsonrpc": "2.0",
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "resource-radar", "version": VERSION},
                },
            },
            msg_id,
        )
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        respond({"jsonrpc": "2.0", "result": {}}, msg_id)
        return
    if method == "tools/list":
        respond({"jsonrpc": "2.0", "result": {"tools": TOOLS}}, msg_id)
        return
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            text, is_error = call_tool(name, arguments)
        except Exception as err:
            text, is_error = "调用失败：%s" % err, True
        respond(
            {
                "jsonrpc": "2.0",
                "result": {"content": [{"type": "text", "text": text}], "isError": is_error},
            },
            msg_id,
        )
        return
    if msg_id is not None:
        respond(
            {"jsonrpc": "2.0", "error": {"code": -32601, "message": "method not found"}},
            msg_id,
        )


def main():
    print("resource-radar mcp 启动", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except Exception:
            sys.stdout.write(
                json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                + "\n"
            )
            sys.stdout.flush()
            continue
        try:
            handle(message)
        except Exception as err:
            print("处理失败：%s" % err, file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
