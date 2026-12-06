"""在线冒烟测试：跑真实实例、真实数据源和真实 MCP 协议。

不属于单元测试，需要联网。用法：
    python3 tests/smoke_live.py

任一检查失败则以非零码退出。
"""

import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import radar  # noqa: E402

CFG = radar.load_config()
BASE = CFG["instance"]
LOCAL = f"http://127.0.0.1:{CFG['local_port']}"
UA = "resource-radar-smoke/1.0"


def get_json(url, params=None, timeout=40):
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", [], 0)}
        if clean:
            url += "?" + urllib.parse.urlencode(clean, doseq=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check(name, fn):
    started = time.time()
    try:
        detail = fn()
        print(f"PASS  {name}  {int((time.time() - started) * 1000)}ms  {detail}")
        return True
    except Exception as err:
        print(f"FAIL  {name}  {type(err).__name__}: {err}")
        return False


def instance_health():
    data = get_json(BASE + "/health", timeout=15)
    assert data.get("ok") is True, data
    return f"version {data.get('version')}"


def instance_items():
    data = get_json(BASE + "/api/items", {"limit": 3, "unexpired": "1"}, timeout=20)
    items = data.get("items") or []
    assert items, data
    return f"{len(items)} items, first={items[0].get('title', '')[:30]}"


def local_health():
    data = get_json(LOCAL + "/health", timeout=5)
    assert data.get("ok") is True, data
    return f"{data.get('local_items')} local items"


def local_multi_source():
    data = get_json(
        LOCAL + "/search",
        {"q": "metagenomics", "sources": "radar,arxiv,pubmed,github", "limit": 3},
        timeout=75,
    )
    groups = data.get("groups") or []
    assert groups, data
    ok_groups = [g for g in groups if g.get("count")]
    assert ok_groups, [(g.get("source"), g.get("error")) for g in groups]
    return "groups " + ", ".join(f"{g['source']}={g['count']}" for g in groups)


def cli_papers():
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "radar.py"), "papers", "causal inference", "--limit", "2", "--json"],
        capture_output=True, text=True, timeout=90,
    )
    assert out.returncode == 0, out.stderr[-300:]
    payload = json.loads(out.stdout)
    assert payload.get("total", 0) > 0, payload
    return f"total {payload['total']}"


def mcp_roundtrip():
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "radar_mcp.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1,
    )

    def send(message):
        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        assert line, f"MCP 没有响应，stderr={proc.stderr.read()[-300:]}"
        return json.loads(line)

    try:
        init = send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init["result"]["serverInfo"]["name"] == "resource-radar", init
        listed = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        names = [t["name"] for t in listed["result"]["tools"]]
        assert "search_resources" in names, names
        called = send({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_sources", "arguments": {}},
        })
        text = called["result"]["content"][0]["text"]
        assert "radar" in text, text
        return f"{len(names)} tools"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    checks = [
        ("实例健康", instance_health),
        ("实例条目", instance_items),
        ("本地服务", local_health),
        ("本地多源检索", local_multi_source),
        ("CLI papers", cli_papers),
        ("MCP 协议", mcp_roundtrip),
    ]
    results = [check(name, fn) for name, fn in checks]
    print()
    print(f"{sum(results)}/{len(results)} 通过")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
