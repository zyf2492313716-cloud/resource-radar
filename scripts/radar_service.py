#!/usr/bin/env python3
"""资源雷达本地服务。

标准库实现，不需要 Docker、不需要任何 API key。做三件事：
1. 把资源雷达实例的条目增量同步到本地 SQLite，查询不受上游限流影响
2. 按需并联 arXiv、PubMed、GitHub、Hacker News，统一字段和去重
3. 在 127.0.0.1 上提供 JSON 接口，给 CLI 和 MCP 调用

只跑在回环地址，不对外暴露。
"""

import json
import os
import re
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.1.0"
SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.json"
UA = "resource-radar-local/1.1 (+doubao-work)"
ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
START_TS = time.time()


def load_config():
    cfg = {
        "instance": "https://radar.zichuanlan.top",
        "local_port": 8791,
        "sync_minutes": 15,
        "timeout": 15,
        "cache_ttl": 600,
    }
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text("utf-8")))
    except Exception:
        pass
    if os.environ.get("RADAR_INSTANCE"):
        cfg["instance"] = os.environ["RADAR_INSTANCE"]
    cfg["instance"] = str(cfg["instance"]).rstrip("/")
    home = os.environ.get("RESOURCE_RADAR_HOME")
    cfg["home"] = home or str(
        Path.home() / "Library" / "Application Support" / "ResourceRadar"
    )
    return cfg


CONFIG = load_config()
HOME_DIR = Path(CONFIG["home"])
DB_PATH = HOME_DIR / "radar.db"
LOG_DIR = HOME_DIR / "logs"


def now_ts():
    return time.time()


def iso_utc(dt=None):
    return (dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def days_ago(days):
    return iso_utc(datetime.now(timezone.utc) - timedelta(days=max(1, int(days))))


def strip_tags(text):
    return re.sub(r"<[^>]+>", "", text or "")


def clip(text, size):
    text = " ".join((text or "").split())
    return text[:size] + "…" if len(text) > size else text


def connect():
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=12)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS radar_items(
  rid INTEGER PRIMARY KEY,
  title TEXT,
  url TEXT,
  summary TEXT,
  kind TEXT,
  category TEXT,
  obtain TEXT,
  score INTEGER,
  source_id TEXT,
  published TEXT,
  expires TEXT,
  codes TEXT,
  tags TEXT,
  updated REAL
);
CREATE INDEX IF NOT EXISTS idx_radar_kind ON radar_items(kind);
CREATE INDEX IF NOT EXISTS idx_radar_category ON radar_items(category);
CREATE INDEX IF NOT EXISTS idx_radar_score ON radar_items(score);
CREATE TABLE IF NOT EXISTS cache(
  key TEXT PRIMARY KEY,
  body TEXT,
  fetched REAL
);
CREATE TABLE IF NOT EXISTS meta(
  key TEXT PRIMARY KEY,
  value TEXT
);
"""


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)


def meta_get(key):
    with connect() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def meta_set(key, value):
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value))
        )


def cache_get(key, ttl):
    with connect() as conn:
        row = conn.execute(
            "SELECT body, fetched FROM cache WHERE key = ?", (key,)
        ).fetchone()
    if not row:
        return None
    if now_ts() - float(row["fetched"]) > ttl:
        return None
    try:
        return json.loads(row["body"])
    except Exception:
        return None


def cache_set(key, body):
    try:
        with connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO cache(key, body, fetched) VALUES(?, ?, ?)",
                (key, json.dumps(body, ensure_ascii=False), now_ts()),
            )
    except Exception:
        pass


def http_raw(url, timeout=15, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    req.add_header("User-Agent", UA)
    req.add_header("Accept-Encoding", "identity")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def http_json(url, params=None, timeout=15, retry_429=True):
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", [])}
        if clean:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
    try:
        body = http_raw(url, timeout=timeout, headers={"Accept": "application/json"})
        return json.loads(body)
    except urllib.error.HTTPError as err:
        if err.code == 429 and retry_429:
            try:
                payload = json.loads(err.read().decode("utf-8", "replace"))
            except Exception:
                payload = {}
            wait = min(float(payload.get("retryAfter") or 5), 20)
            time.sleep(wait + 1)
            return http_json(url, None, timeout, retry_429=False)
        raise


# ---------------------------------------------------------------- radar 同步


def normalize_radar(row):
    try:
        codes = json.loads(row["codes"] or "[]")
    except Exception:
        codes = []
    try:
        tags = json.loads(row["tags"] or "[]")
    except Exception:
        tags = []
    return {
        "origin": "radar",
        "id": row["rid"],
        "title": row["title"] or "",
        "url": row["url"] or "",
        "summary": clip(row["summary"] or "", 240),
        "author": row["source_id"] or "",
        "published": (row["published"] or "")[:19],
        "kind": row["kind"] or "",
        "category": row["category"] or "",
        "obtain": row["obtain"] or "",
        "score": row["score"] or 0,
        "tags": tags[:6],
        "extra": {"codes": codes, "expires": row["expires"] or ""},
    }


def upsert_radar(items):
    if not items:
        return 0
    rows = [
        (
            it.get("id"),
            it.get("title") or "",
            it.get("url") or "",
            it.get("summary") or "",
            it.get("kind") or "",
            it.get("category") or "",
            it.get("obtain") or "",
            it.get("score") or 0,
            it.get("source_id") or "",
            (it.get("published_at") or it.get("first_seen_at") or "")[:19],
            it.get("expires_at") or "",
            json.dumps(it.get("codes") or [], ensure_ascii=False),
            json.dumps(it.get("tags") or [], ensure_ascii=False),
            now_ts(),
        )
        for it in items
        if it.get("id")
    ]
    with connect() as conn:
        conn.executemany(
            """INSERT INTO radar_items
               (rid,title,url,summary,kind,category,obtain,score,source_id,published,expires,codes,tags,updated)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(rid) DO UPDATE SET
                 title=excluded.title, url=excluded.url, summary=excluded.summary,
                 kind=excluded.kind, category=excluded.category, obtain=excluded.obtain,
                 score=excluded.score, source_id=excluded.source_id,
                 published=excluded.published, expires=excluded.expires,
                 codes=excluded.codes, tags=excluded.tags, updated=excluded.updated""",
            rows,
        )
    return len(rows)


def sync_radar():
    """拉最近与高分两批，单次同步最多两个请求。"""
    synced = 0
    jobs = [
        {"limit": 200, "sort": "newest", "unexpired": "1", "maxAgeDays": 30},
        {
            "limit": 200,
            "sort": "score",
            "minScore": 70,
            "unexpired": "1",
            "maxAgeDays": 180,
        },
    ]
    for params in jobs:
        try:
            payload = http_json(
                CONFIG["instance"] + "/api/items", params, timeout=CONFIG["timeout"]
            )
            synced += upsert_radar(payload.get("items") or [])
        except Exception as err:
            print(f"[sync] {err}", flush=True)
    meta_set("last_sync", iso_utc())
    meta_set("last_sync_count", synced)
    return synced


def local_count():
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM radar_items").fetchone()["n"]


# ------------------------------------------------------------------ 适配器


def search_radar_local(q, limit, kind=None, category=None, obtain=None, days=None, min_score=None):
    tokens = [t for t in re.split(r"[\s,，、]+", q or "") if len(t) >= 1]
    base_where = []
    base_params = []
    if kind:
        base_where.append("kind = ?")
        base_params.append(kind)
    if category:
        base_where.append("category = ?")
        base_params.append(category)
    if obtain:
        base_where.append("obtain IN (" + ",".join("?" * len(obtain.split(","))) + ")")
        base_params.extend(obtain.split(","))
    if min_score:
        base_where.append("score >= ?")
        base_params.append(int(min_score))
    if days:
        base_where.append("(published >= ? OR published IS NULL)")
        base_params.append(days_ago(days))
    base_where.append("(expires = '' OR expires > ?)")
    base_params.append(iso_utc())

    def query(and_mode):
        where = list(base_where)
        params = list(base_params)
        for token in tokens:
            if and_mode:
                where.append("(title LIKE ? OR summary LIKE ?)")
                params.extend(["%" + token + "%", "%" + token + "%"])
            else:
                terms = []
                for token in tokens:
                    terms.append("(title LIKE ? OR summary LIKE ?)")
                    params.extend(["%" + token + "%", "%" + token + "%"])
                where.append("(" + " OR ".join(terms) + ")")
                break
        sql = "SELECT * FROM radar_items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += (
            " ORDER BY published DESC LIMIT ?"
            if not tokens
            else " ORDER BY score DESC, published DESC LIMIT ?"
        )
        params.append(limit)
        with connect() as conn:
            return conn.execute(sql, params).fetchall()

    rows = query(True) if len(tokens) > 1 else query(False)
    if not rows and len(tokens) > 1:
        rows = query(False)
    return [normalize_radar(r) for r in rows]


def search_radar(q, limit, kind=None, category=None, obtain=None, days=None, min_score=None, allow_remote=True):
    rows = search_radar_local(q, limit, kind, category, obtain, days, min_score)
    if len(rows) >= min(limit, 5) or not allow_remote:
        return rows
    params = {
        "search": q or None,
        "limit": max(limit - len(rows), 5),
        "kind": kind,
        "category": category,
        "obtain": obtain,
        "minScore": min_score,
        "since": days_ago(days) if days else None,
        "unexpired": "1",
        "maxAgeDays": 180,
        "sort": "score" if q else "newest",
    }
    key = "radar|" + json.dumps(params, sort_keys=True)
    payload = cache_get(key, 120)
    if payload is None:
        try:
            payload = http_json(
                CONFIG["instance"] + "/api/items", params, timeout=CONFIG["timeout"]
            )
            cache_set(key, payload)
        except Exception as err:
            print(f"[radar] remote {err}", flush=True)
            return rows
    remote_rows = []
    for it in payload.get("items") or []:
        remote_rows.append(
            {
                "origin": "radar",
                "id": it.get("id"),
                "title": it.get("title") or "",
                "url": it.get("url") or "",
                "summary": clip(it.get("summary") or "", 240),
                "author": it.get("source_id") or "",
                "published": (it.get("published_at") or "")[:19],
                "kind": it.get("kind") or "",
                "category": it.get("category") or "",
                "obtain": it.get("obtain") or "",
                "score": it.get("score") or 0,
                "tags": (it.get("tags") or [])[:6],
                "extra": {"codes": it.get("codes") or [], "expires": it.get("expires_at") or ""},
            }
        )
    upsert_radar(payload.get("items") or [])
    seen = {row["id"] for row in rows}
    for row in remote_rows:
        if row["id"] not in seen:
            rows.append(row)
            seen.add(row["id"])
    if q:
        rows.sort(key=lambda r: (r.get("score") or 0, r.get("published") or ""), reverse=True)
    else:
        rows.sort(key=lambda r: r.get("published") or "", reverse=True)
    return rows[:limit]


def search_arxiv(q, limit=6):
    key = f"arxiv|{q}|{limit}"
    cached = cache_get(key, CONFIG["cache_ttl"])
    if cached is not None:
        return cached
    query = urllib.parse.quote(f'all:"{q}"')
    url = (
        "https://export.arxiv.org/api/query?search_query="
        + query
        + f"&start=0&max_results={limit}&sortBy=relevance"
    )
    body = http_raw(url, timeout=CONFIG["timeout"])
    root = ET.fromstring(body)
    out = []
    for entry in root.findall("a:entry", ATOM):
        title = " ".join((entry.findtext("a:title", "", ATOM) or "").split())
        summary = " ".join((entry.findtext("a:summary", "", ATOM) or "").split())
        link = entry.findtext("a:id", "", ATOM) or ""
        published = (entry.findtext("a:published", "", ATOM) or "")[:10]
        authors = [
            a.findtext("a:name", "", ATOM)
            for a in entry.findall("a:author", ATOM)[:3]
        ]
        cats = [c.get("term") for c in entry.findall("a:category", ATOM)][:3]
        pdf = ""
        for link_node in entry.findall("a:link", ATOM):
            if link_node.get("title") == "pdf" or link_node.get("type") == "application/pdf":
                pdf = link_node.get("href") or ""
        out.append(
            {
                "origin": "arxiv",
                "id": link.rsplit("/", 1)[-1],
                "title": title,
                "url": link,
                "summary": clip(summary, 240),
                "author": "，".join([a for a in authors if a]),
                "published": published,
                "kind": "paper",
                "category": (cats[0] if cats else "arxiv"),
                "obtain": "free",
                "score": 0,
                "tags": cats,
                "extra": {"pdf": pdf},
            }
        )
    if out:
        cache_set(key, out)
    return out


def search_pubmed(q, limit=6):
    key = f"pubmed|{q}|{limit}"
    cached = cache_get(key, CONFIG["cache_ttl"])
    if cached is not None:
        return cached
    search = http_json(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        {"db": "pubmed", "term": q, "retmode": "json", "retmax": limit, "sort": "relevance"},
        timeout=CONFIG["timeout"],
    )
    ids = (search.get("esearchresult") or {}).get("idlist") or []
    if not ids:
        cache_set(key, [])
        return []
    xml_body = http_raw(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
        f"?db=pubmed&id={','.join(ids)}&retmode=xml",
        timeout=CONFIG["timeout"],
    )
    root = ET.fromstring(xml_body)
    out = []
    for art in root.findall(".//PubmedArticle"):
        pmid = art.findtext(".//PMID") or ""
        title = "".join(art.find(".//ArticleTitle").itertext()) if art.find(".//ArticleTitle") is not None else ""
        abstract_parts = []
        for node in art.findall(".//Abstract/AbstractText"):
            label = node.get("Label")
            text = "".join(node.itertext())
            abstract_parts.append((label + ": " if label else "") + text)
        journal = art.findtext(".//Journal/Title") or ""
        year = art.findtext(".//PubDate/Year") or art.findtext(".//PubDate/MedlineDate") or ""
        doi = ""
        for el in art.findall(".//ELocationID"):
            if el.get("EIdType") == "doi":
                doi = el.text or ""
        first_author = art.findtext(".//AuthorList/Author/LastName") or ""
        out.append(
            {
                "origin": "pubmed",
                "id": pmid,
                "title": " ".join(title.split()),
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
                "summary": clip(" ".join(abstract_parts), 240),
                "author": first_author,
                "published": year,
                "kind": "paper",
                "category": "biomed",
                "obtain": "free",
                "score": 0,
                "tags": [journal] if journal else [],
                "extra": {"doi": doi, "pmid": pmid},
            }
        )
    if out:
        cache_set(key, out)
    return out


def search_github(q, limit=6):
    key = f"github|{q}|{limit}"
    cached = cache_get(key, CONFIG["cache_ttl"])
    if cached is not None:
        return cached
    payload = http_json(
        "https://api.github.com/search/repositories",
        {"q": q, "sort": "stars", "order": "desc", "per_page": limit},
        timeout=CONFIG["timeout"],
    )
    out = []
    for repo in payload.get("items") or []:
        out.append(
            {
                "origin": "github",
                "id": repo.get("full_name") or "",
                "title": repo.get("full_name") or "",
                "url": repo.get("html_url") or "",
                "summary": clip(repo.get("description") or "", 240),
                "author": (repo.get("owner") or {}).get("login") or "",
                "published": (repo.get("pushed_at") or "")[:10],
                "kind": "opensource",
                "category": "opensource",
                "obtain": "free",
                "score": min(int(repo.get("stargazers_count") or 0), 100),
                "tags": (repo.get("topics") or [])[:5],
                "extra": {
                    "stars": repo.get("stargazers_count"),
                    "language": repo.get("language"),
                },
            }
        )
    if out:
        cache_set(key, out)
    return out


def search_hn(q, limit=6):
    key = f"hn|{q}|{limit}"
    cached = cache_get(key, CONFIG["cache_ttl"])
    if cached is not None:
        return cached
    payload = http_json(
        "https://hn.algolia.com/api/v1/search",
        {"query": q, "tags": "story", "hitsPerPage": limit},
        timeout=CONFIG["timeout"],
    )
    out = []
    for hit in payload.get("hits") or []:
        object_id = hit.get("objectID") or ""
        title = hit.get("title") or hit.get("story_title") or ""
        url = hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}"
        out.append(
            {
                "origin": "hn",
                "id": object_id,
                "title": title,
                "url": url,
                "summary": clip(strip_tags(hit.get("story_text") or hit.get("comment_text") or ""), 200),
                "author": hit.get("author") or "",
                "published": (hit.get("created_at") or "")[:10],
                "kind": "news",
                "category": "tech",
                "obtain": "free",
                "score": min(int(hit.get("points") or 0), 100),
                "tags": [],
                "extra": {"points": hit.get("points"), "comments": hit.get("num_comments")},
            }
        )
    if out:
        cache_set(key, out)
    return out


ADAPTERS = {
    "radar": ("福利与资源", search_radar),
    "arxiv": ("arXiv 论文", search_arxiv),
    "pubmed": ("PubMed 文献", search_pubmed),
    "github": ("GitHub 仓库", search_github),
    "hn": ("Hacker News", search_hn),
}


def parse_sources(text):
    if not text:
        return ["radar"]
    if text.strip().lower() == "all":
        return list(ADAPTERS)
    keys = [s.strip() for s in text.split(",") if s.strip()]
    return [k for k in keys if k in ADAPTERS] or ["radar"]


def run_search(params):
    started = now_ts()
    q = (params.get("q") or [""])[0].strip()
    sources = parse_sources((params.get("sources") or ["radar"])[0])
    limit = max(1, min(int((params.get("limit") or ["6"])[0]), 30))
    common = {
        "kind": (params.get("kind") or [None])[0],
        "category": (params.get("category") or [None])[0],
        "obtain": (params.get("obtain") or [None])[0],
        "days": int((params.get("days") or ["0"])[0] or 0) or None,
        "min_score": int((params.get("min_score") or ["0"])[0] or 0) or None,
    }
    groups = []
    with ThreadPoolExecutor(max_workers=min(len(sources), 5)) as pool:
        futures = {}
        for source in sources:
            label, fn = ADAPTERS[source]
            if source == "radar":
                future = pool.submit(fn, q, limit, **common)
            else:
                future = pool.submit(fn, q, limit)
            futures[future] = (source, label)
        for future in as_completed(futures):
            source, label = futures[future]
            try:
                items = future.result()
                group = {"source": source, "label": label, "count": len(items), "items": items, "error": None}
            except Exception as err:
                group = {"source": source, "label": label, "count": 0, "items": [], "error": str(err)[:120]}
            groups.append(group)
    order = {name: i for i, name in enumerate(sources)}
    groups.sort(key=lambda g: order.get(g["source"], 99))
    total = sum(g["count"] for g in groups)
    return {
        "query": q,
        "sources": sources,
        "total": total,
        "elapsed_ms": int((now_ts() - started) * 1000),
        "groups": groups,
    }


def get_item(item_id):
    try:
        rid = int(item_id)
    except Exception:
        return None
    with connect() as conn:
        row = conn.execute("SELECT * FROM radar_items WHERE rid = ?", (rid,)).fetchone()
    if row:
        return normalize_radar(row)
    try:
        detail = http_json(f"{CONFIG['instance']}/api/items/{rid}", timeout=CONFIG["timeout"])
        detail["origin"] = "radar"
        detail["id"] = rid
        return detail
    except Exception:
        return None


def stats_payload():
    payload = cache_get("stats|global", 600)
    if payload is None:
        try:
            payload = http_json(CONFIG["instance"] + "/api/stats", timeout=CONFIG["timeout"])
            cache_set("stats|global", payload)
        except Exception as err:
            payload = {"error": str(err)}
    return {
        "local_items": local_count(),
        "last_sync": meta_get("last_sync"),
        "last_sync_count": meta_get("last_sync_count"),
        "upstream": payload,
    }


def health_payload():
    return {
        "ok": True,
        "version": VERSION,
        "uptime_s": int(now_ts() - START_TS),
        "local_items": local_count(),
        "last_sync": meta_get("last_sync"),
        "instance": CONFIG["instance"],
        "port": CONFIG["local_port"],
    }


def scheduler_loop():
    while True:
        try:
            sync_radar()
        except Exception:
            traceback.print_exc()
        time.sleep(max(60, int(CONFIG["sync_minutes"]) * 60))


class Handler(BaseHTTPRequestHandler):
    server_version = "ResourceRadar/" + VERSION

    def log_message(self, fmt, *args):
        print(f"[http] {self.address_string()} {fmt % args}", flush=True)

    def _send(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/health":
                return self._send(health_payload())
            if parsed.path == "/search":
                return self._send(run_search(params))
            if parsed.path == "/item":
                item = get_item((params.get("id") or [""])[0])
                if not item:
                    return self._send({"error": "not found"}, 404)
                return self._send(item)
            if parsed.path == "/stats":
                return self._send(stats_payload())
            if parsed.path == "/sources":
                return self._send(
                    {
                        "sources": [
                            {"key": k, "label": v[0]} for k, v in ADAPTERS.items()
                        ]
                    }
                )
            return self._send({"error": "未知路径"}, 404)
        except Exception as err:
            traceback.print_exc()
            return self._send({"error": str(err)}, 500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/refresh":
            threading.Thread(target=sync_radar, daemon=True).start()
            return self._send({"ok": True, "message": "同步已在后台开始"})
        return self._send({"error": "未知路径"}, 404)


def main():
    init_db()
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=scheduler_loop, daemon=True).start()
    port = int(CONFIG["local_port"])
    host = os.environ.get("RADAR_HOST", "127.0.0.1")
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"resource-radar 已启动 http://{host}:{port}  DB={DB_PATH}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
