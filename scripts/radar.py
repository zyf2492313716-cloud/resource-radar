#!/usr/bin/env python3
"""资源雷达 CLI。

把 freebie-radar（github.com/ZiChuanLan/freebie-radar）的公开只读接口
接到命令行，供模型在任意会话里检索福利、网盘、开源、资讯条目。

只用标准库，Python 3.9+。
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.json"
DEFAULT_INSTANCE = "https://radar.zichuanlan.top"
CACHE_DIR = Path(
    os.environ.get("RADAR_CACHE_DIR") or (Path.home() / ".cache" / "resource-radar")
)
UA = "resource-radar-skill/1.0 (+doubao-work)"

KINDS = ("freebie", "deal", "opensource", "news", "info")
OBTAINS = ("free", "conditional", "lottery", "trial", "promo", "paid")


def load_config() -> dict:
    cfg = {"instance": DEFAULT_INSTANCE, "timeout": 20, "cache_ttl": 180}
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text("utf-8")))
    except Exception:
        pass
    env = os.environ.get("RADAR_INSTANCE")
    if env:
        cfg["instance"] = env
    cfg["instance"] = str(cfg["instance"]).rstrip("/")
    return cfg


def _cache_path(url: str) -> Path:
    return CACHE_DIR / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")


def _read_cache(url: str, ttl: float):
    try:
        blob = json.loads(_cache_path(url).read_text("utf-8"))
        if time.time() - float(blob["t"]) <= ttl:
            return blob["d"]
    except Exception:
        return None


def _write_cache(url: str, data) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _cache_path(url).write_text(
            json.dumps({"t": time.time(), "d": data}, ensure_ascii=False), "utf-8"
        )
    except Exception:
        pass


def get_json(cfg: dict, path: str, params=None, ttl=None, no_cache=False):
    url = cfg["instance"] + path
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", [])}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    ttl = cfg["cache_ttl"] if ttl is None else ttl
    if not no_cache:
        hit = _read_cache(url, ttl)
        if hit is not None:
            return hit

    attempts = 0
    while True:
        req = urllib.request.Request(
            url, headers={"User-Agent": UA, "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=cfg["timeout"]) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            _write_cache(url, data)
            return data
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except Exception:
                payload = {}
            wait = payload.get("retryAfter") or payload.get("retry_after") or 0
            if err.code == 429 and wait and attempts == 0 and float(wait) <= 30:
                print(f"实例限流，等 {wait} 秒再试。", file=sys.stderr)
                time.sleep(float(wait) + 1)
                attempts += 1
                continue
            msg = payload.get("error") or f"HTTP {err.code}"
            raise SystemExit(f"请求失败：{msg}")
        except urllib.error.URLError as err:
            raise SystemExit(
                f"连不上 {cfg['instance']}：{err.reason}。"
                "可以设环境变量 RADAR_INSTANCE 指向自建实例。"
            )
        except json.JSONDecodeError:
            raise SystemExit("实例返回的不是 JSON，确认地址指向 API 而不是前端页面。")


def service_home() -> Path:
    return Path(
        os.environ.get("RESOURCE_RADAR_HOME")
        or (Path.home() / "Library" / "Application Support" / "ResourceRadar")
    )


def local_base(cfg: dict) -> str:
    return "http://127.0.0.1:%d" % int(cfg.get("local_port", 8791))


def local_json(cfg: dict, path: str, params=None, timeout: int = 35):
    url = local_base(cfg) + path
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", 0, [])}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def local_alive(cfg: dict) -> bool:
    try:
        local_json(cfg, "/health", timeout=1)
        return True
    except Exception:
        return False


def ensure_local(cfg: dict) -> bool:
    if local_alive(cfg):
        return True
    service = SKILL_DIR / "scripts" / "radar_service.py"
    try:
        log_dir = service_home() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = open(log_dir / "service.log", "a")
        subprocess.Popen(
            [sys.executable, str(service)],
            stdout=log,
            stderr=log,
            start_new_session=True,
            cwd=str(SKILL_DIR),
        )
    except Exception as err:
        print(f"本地服务启动失败：{err}", file=sys.stderr)
        return False
    for _ in range(24):
        time.sleep(0.25)
        if local_alive(cfg):
            return True
    return False


def service_item(item: dict) -> dict:
    extra = item.get("extra") or {}
    return {
        "id": item.get("id"),
        "kind": item.get("kind"),
        "category": item.get("category"),
        "obtain": item.get("obtain"),
        "score": item.get("score"),
        "published_at": item.get("published"),
        "source_id": item.get("author"),
        "title": item.get("title"),
        "url": item.get("url"),
        "summary": item.get("summary"),
        "tags": item.get("tags") or [],
        "codes": extra.get("codes") or [],
        "expires_at": extra.get("expires") or None,
    }


def clip(text, size=140):
    text = " ".join((text or "").split())
    return text[:size] + "…" if len(text) > size else text


def iso_days_ago(days: int) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(days=max(1, days))
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_item(item: dict, with_summary: bool = False) -> str:
    pub = (item.get("published_at") or item.get("first_seen_at") or "")[:16].replace(
        "T", " "
    )
    bits = [
        f"[{item.get('kind')}/{item.get('category')}]",
        f"分 {item.get('score')}",
        f"获取 {item.get('obtain')}",
    ]
    if item.get("is_free"):
        bits.append("免费")
    if item.get("price"):
        bits.append(f"{item['price']} 元")
    if item.get("expires_at"):
        bits.append("截止 " + str(item["expires_at"])[:10])
    lines = [f"{item.get('id')}  " + "  ".join(bits) + f"  {pub}  {item.get('source_id')}"]
    lines.append("  " + " ".join((item.get("title") or "").split()))
    if with_summary and item.get("summary"):
        s = " ".join(str(item["summary"]).split())
        lines.append("  " + (s[:180] + "…" if len(s) > 180 else s))
    lines.append("  " + (item.get("url") or ""))
    extra = []
    if item.get("codes"):
        extra.append("兑换码 " + " / ".join(str(c) for c in item["codes"]))
    if item.get("tags"):
        extra.append("标签 " + "，".join(str(t) for t in item["tags"][:6]))
    if extra:
        lines.append("  " + "  ".join(extra))
    return "\n".join(lines)


def print_items(payload: dict, args, dropped: int = 0) -> None:
    items = payload.get("items") or []
    note = f"，已滤掉 {dropped} 条噪音" if dropped else ""
    print(
        f"命中 {payload.get('total', len(items))} 条，返回 {len(items)} 条"
        f"（实例 {args.instance_label}{note}）"
    )
    for item in items:
        print()
        print(fmt_item(item, with_summary=getattr(args, "summary", False)))


def build_params(args) -> dict:
    params = {"search": getattr(args, "q", None), "limit": args.limit}
    if getattr(args, "offset", 0):
        params["offset"] = args.offset
    if getattr(args, "kind", None):
        params["kind"] = args.kind
    if getattr(args, "category", None):
        params["category"] = args.category
    if getattr(args, "obtain", None):
        params["obtain"] = args.obtain
    if getattr(args, "tag", None):
        params["tag"] = args.tag
    if getattr(args, "min_score", None):
        params["minScore"] = args.min_score
    if getattr(args, "free", False):
        params["freeOnly"] = "1"
    if getattr(args, "codes", False):
        params["hasCodes"] = "1"
    if getattr(args, "sort", None):
        params["sort"] = args.sort
    if getattr(args, "since", None):
        params["since"] = args.since
    elif getattr(args, "days", None):
        params["since"] = iso_days_ago(args.days)
    if getattr(args, "unexpired", False):
        params["unexpired"] = "1"
        params["maxAgeDays"] = getattr(args, "max_age", None) or 14
    if getattr(args, "no_merge", False):
        params["merge"] = "0"
    if not getattr(args, "include_noise", True):
        params["limit"] = min(max(args.limit * 2, args.limit + 5), 200)
    return params


def run_search(args, cfg: dict, preset: str = "search") -> None:
    defaults = {
        "search": {"sort": "score"},
        "latest": {"sort": "newest", "unexpired": True, "max_age": 3},
        "freebie": {
            "kind": "freebie",
            "obtain": "free",
            "min_score": 60,
            "sort": "score",
            "unexpired": True,
            "max_age": 14,
        },
        "pan": {"category": "pan", "sort": "score", "unexpired": True, "max_age": 90},
        "news": {"kind": "news", "sort": "newest", "unexpired": True, "max_age": 7},
        "opensource": {
            "kind": "opensource",
            "sort": "score",
            "unexpired": True,
            "max_age": 60,
        },
    }[preset]
    for key, value in defaults.items():
        if getattr(args, key, None) in (None, False):
            setattr(args, key, value)
    params = build_params(args)
    q = getattr(args, "q", None)
    tokens = []
    if q:
        tokens = [t for t in re.split(r"[\s,，、]+", q) if len(t) >= 2][:3]

    payload = None
    if (
        not args.no_local
        and args.offset == 0
        and not args.since
        and not getattr(args, "free", False)
        and not getattr(args, "codes", False)
        and not getattr(args, "tag", None)
        and getattr(args, "sort", None) in (None, "score", "newest")
        and ensure_local(cfg)
    ):
        try:
            data = local_json(
                cfg,
                "/search",
                {
                    "q": q,
                    "sources": "radar",
                    "limit": args.limit,
                    "kind": getattr(args, "kind", None),
                    "category": getattr(args, "category", None),
                    "obtain": getattr(args, "obtain", None),
                    "min_score": getattr(args, "min_score", None),
                    "days": getattr(args, "days", None),
                },
            )
            group = (data.get("groups") or [{}])[0]
            if group.get("items"):
                payload = {
                    "total": data.get("total", len(group["items"])),
                    "items": [service_item(i) for i in group["items"]],
                }
        except Exception:
            payload = None

    if payload is None:
        if args.any and len(tokens) > 1:
            payload = merge_by_token(cfg, args, params, tokens)
        else:
            payload = get_json(
                cfg, "/api/items", params, ttl=cfg["cache_ttl"], no_cache=args.no_cache
            )
            if len(tokens) > 1 and (payload.get("total") or 0) == 0:
                print("整句没命中，改按词拆开再查。", file=sys.stderr)
                payload = merge_by_token(cfg, args, params, tokens)

    items = payload.get("items") or []
    dropped = 0
    if not args.include_noise:
        kept = [i for i in items if (i.get("kind") or "") != "noise"]
        dropped = len(items) - len(kept)
        payload = dict(payload, items=kept[: args.limit])
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print_items(payload, args, dropped)


def merge_by_token(cfg: dict, args, params: dict, tokens: list[str]) -> dict:
    merged = {}
    for token in tokens:
        sub = dict(params, search=token, limit=min(args.limit * 2, 200), offset=0)
        payload = get_json(cfg, "/api/items", sub, ttl=cfg["cache_ttl"], no_cache=args.no_cache)
        for item in payload.get("items") or []:
            merged.setdefault(item.get("id"), item)

    def hits(item: dict) -> int:
        text = ((item.get("title") or "") + " " + (item.get("summary") or "")).lower()
        return sum(1 for token in tokens if token.lower() in text)

    items = sorted(
        merged.values(), key=lambda x: (-hits(x), -(x.get("score") or 0))
    )
    return {"total": len(items), "items": items[: args.limit]}


def run_hunt(args, cfg: dict) -> None:
    if not ensure_local(cfg):
        raise SystemExit("本地服务没起来，先跑 install.sh，或者手动执行 scripts/radar_service.py。")
    payload = local_json(
        cfg,
        "/search",
        {"q": args.q, "sources": args.sources, "limit": args.limit},
        timeout=60,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print(
        f"查询 {payload.get('query')} 共 {payload.get('total')} 条 "
        f"{payload.get('elapsed_ms')}ms"
    )
    for group in payload.get("groups") or []:
        print()
        state = f"失败 {group['error']}" if group.get("error") else f"{group['count']} 条"
        print(f"[{group.get('label')}] {state}")
        for item in group.get("items") or []:
            print(f"  {item.get('title')}")
            print(f"  {item.get('url')}")
            meta = "  ".join(
                str(x)
                for x in (item.get("author"), item.get("published"), item.get("category"))
                if x
            )
            if meta:
                print("  " + meta)
            summary = item.get("summary")
            if summary:
                print("  " + clip(summary, 160))
            extra = item.get("extra") or {}
            notes = []
            if extra.get("codes"):
                notes.append("兑换码 " + " / ".join(str(c) for c in extra["codes"]))
            if extra.get("stars"):
                notes.append(f"star {extra['stars']}")
            if extra.get("points"):
                notes.append(f"{extra['points']} 分")
            if extra.get("doi"):
                notes.append("doi " + str(extra["doi"]))
            if notes:
                print("  " + "  ".join(notes))


def run_papers(args, cfg: dict) -> None:
    args.sources = "arxiv,pubmed"
    run_hunt(args, cfg)


def run_repos(args, cfg: dict) -> None:
    args.sources = "github"
    run_hunt(args, cfg)


def run_serve(args, cfg: dict) -> None:
    service = SKILL_DIR / "scripts" / "radar_service.py"
    subprocess.call([sys.executable, str(service)])



def run_show(args, cfg: dict) -> None:
    payload = get_json(cfg, f"/api/items/{args.id}", ttl=86400, no_cache=args.no_cache)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    ai = payload.get("ai") or {}
    print(f"{payload.get('title')}")
    print(f"链接 {payload.get('url')}")
    print(
        f"来源 {payload.get('source_id')}  形态 {payload.get('kind')}  "
        f"分类 {payload.get('category')}  获取方式 {payload.get('obtain')}  "
        f"质量分 {payload.get('score')}"
    )
    if ai.get("reason"):
        print(f"审核理由 {ai['reason']}")
    if payload.get("tags"):
        print("标签 " + "，".join(str(t) for t in payload["tags"]))
    if payload.get("codes"):
        print("兑换码 " + " / ".join(str(c) for c in payload["codes"]))
    if payload.get("expires_at"):
        print("截止 " + str(payload["expires_at"])[:19])
    body = payload.get("content") or payload.get("summary") or ""
    body = body.strip()
    if body:
        if len(body) > args.max_chars:
            body = body[: args.max_chars] + "\n…（已截断，需要全文加 --max-chars 0）"
        print("\n" + body)


def run_stats(args, cfg: dict) -> None:
    payload = get_json(cfg, "/api/stats", ttl=600, no_cache=args.no_cache)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    t = payload.get("totals") or {}
    print(
        f"总量 {t.get('total')}  在架 {t.get('active')}  近 24h {t.get('last24h')}  "
        f"白嫖 {t.get('cleanFree')}  带兑换码 {t.get('withCodes')}  已过期 {t.get('expired')}"
    )
    kinds = "，".join(f"{k['kind']} {k['n']}" for k in payload.get("byKind") or [])
    print("形态 " + kinds)
    cats = "，".join(f"{c['category']} {c['n']}" for c in (payload.get("byCategory") or [])[:10])
    print("分类前 10 " + cats)
    srcs = "，".join(f"{s['source_id']} {s['n']}" for s in (payload.get("bySource") or [])[:8])
    print("数据源前 8 " + srcs)


def run_taxonomy(args, cfg: dict) -> None:
    payload = get_json(cfg, "/api/taxonomy", ttl=86400, no_cache=args.no_cache)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print("形态 " + "，".join(f"{k['key']}={k['label']}" for k in payload.get("kinds") or []))
    print("获取方式 " + "，".join(f"{o['key']}={o['label']}" for o in payload.get("obtains") or []))
    print("分类")
    for c in payload.get("categories") or []:
        print(f"  {c['key']}  {c['label']}  {c.get('desc') or ''}")


def run_external(args, cfg: dict) -> None:
    params = {"q": args.q}
    if args.providers:
        params["providers"] = args.providers
    url = cfg["instance"] + "/api/external/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "text/event-stream"}
    )
    events = []
    try:
        with urllib.request.urlopen(req, timeout=max(cfg["timeout"], 45)) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    events.append(json.loads(line[5:].strip()))
                except Exception:
                    continue
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", "replace")
        raise SystemExit(f"外部检索失败：HTTP {err.code} {body[:200]}")
    except urllib.error.URLError as err:
        raise SystemExit(f"连不上实例：{err.reason}")

    if args.json:
        print(json.dumps(events, ensure_ascii=False, indent=2))
        return

    for ev in events:
        if ev.get("type") != "provider":
            continue
        v = ev.get("value") or {}
        hits = v.get("hits") or []
        state = "ok" if v.get("ok") else f"失败 {v.get('error')}"
        print(f"[{v.get('label') or v.get('provider')}] {state}  {len(hits)} 条  {v.get('elapsedMs')}ms")
        for hit in hits[: args.limit]:
            print(f"  {hit.get('title')}")
            print(f"  {hit.get('url')}")
            extra = [x for x in (hit.get("summary"), hit.get("extractCode")) if x]
            if extra:
                print("  " + "  ".join(str(x) for x in extra))
        print()
    done = next((e for e in events if e.get("type") == "done"), None)
    if done:
        print(f"共 {done.get('providers')} 个源，{done.get('hits')} 条，其中 {done.get('existing')} 条已在索引库")


def run_health(args, cfg: dict) -> None:
    payload = get_json(cfg, "/health", ttl=60, no_cache=True)
    print(json.dumps(payload, ensure_ascii=False))


def add_common(parser, keyword=True):
    if keyword:
        parser.add_argument("q", help="搜索关键词")
    parser.add_argument("--kind", choices=KINDS)
    parser.add_argument("--category")
    parser.add_argument("--obtain", help="逗号分隔：" + ",".join(OBTAINS))
    parser.add_argument("--tag")
    parser.add_argument("--min-score", type=int)
    parser.add_argument("--free", action="store_true", help="只看完全免费 / 0 元")
    parser.add_argument("--codes", action="store_true", help="只看带兑换码的")
    parser.add_argument("--sort", choices=("score", "newest", "oldest", "expiring", "price_asc"))
    parser.add_argument("--since", help="ISO 时间下界，例如 2026-11-01")
    parser.add_argument("--days", type=int, help="最近 N 天")
    parser.add_argument("--unexpired", action="store_true", help="排除已过期")
    parser.add_argument("--max-age", type=int, help="配合 --unexpired，保鲜天数，默认 14")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--no-merge", action="store_true", help="关闭跨源同事件合并")
    parser.add_argument("--summary", action="store_true", help="附带摘要")
    parser.add_argument("--include-noise", action="store_true", help="保留 AI 判为噪音的条目")
    parser.add_argument("--any", action="store_true", help="把关键词按空格拆开分别查再合并")
    parser.add_argument("--no-local", action="store_true", help="跳过本地服务，直接查远端")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--instance", help="临时指定实例地址")


def main() -> None:
    ap = argparse.ArgumentParser(description="资源雷达 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    add_common(sub.add_parser("search", help="关键词检索索引库"))

    p_latest = sub.add_parser("latest", help="最新入库")
    add_common(p_latest, keyword=False)

    p_free = sub.add_parser("freebie", help="真福利精选（AI 验真的免费项）")
    add_common(p_free, keyword=False)

    p_pan = sub.add_parser("pan", help="网盘资源")
    add_common(p_pan, keyword=False)

    p_news = sub.add_parser("news", help="重要新闻")
    add_common(p_news, keyword=False)

    p_os = sub.add_parser("opensource", help="开源项目")
    add_common(p_os, keyword=False)

    p_hunt = sub.add_parser("hunt", help="多源检索：福利、论文、仓库、新闻")
    p_hunt.add_argument("q", help="搜索关键词")
    p_hunt.add_argument("--sources", default="all", help="radar,arxiv,pubmed,github,hn 或 all")
    p_hunt.add_argument("--limit", type=int, default=6)
    p_hunt.add_argument("--json", action="store_true")
    p_hunt.add_argument("--instance")

    p_papers = sub.add_parser("papers", help="只查 arXiv 和 PubMed")
    p_papers.add_argument("q")
    p_papers.add_argument("--limit", type=int, default=6)
    p_papers.add_argument("--json", action="store_true")
    p_papers.add_argument("--instance")

    p_repos = sub.add_parser("repos", help="只查 GitHub 仓库")
    p_repos.add_argument("q")
    p_repos.add_argument("--limit", type=int, default=6)
    p_repos.add_argument("--json", action="store_true")
    p_repos.add_argument("--instance")

    p_serve = sub.add_parser("serve", help="前台启动本地聚合服务")
    p_serve.add_argument("--instance")

    p_show = sub.add_parser("show", help="取单条详情")
    p_show.add_argument("id", type=int)
    p_show.add_argument("--max-chars", type=int, default=4000)
    p_show.add_argument("--json", action="store_true")
    p_show.add_argument("--no-cache", action="store_true")
    p_show.add_argument("--instance")

    p_stats = sub.add_parser("stats", help="库概况与分类分布")
    p_stats.add_argument("--json", action="store_true")
    p_stats.add_argument("--no-cache", action="store_true")
    p_stats.add_argument("--instance")

    p_tax = sub.add_parser("taxonomy", help="分类口径")
    p_tax.add_argument("--json", action="store_true")
    p_tax.add_argument("--no-cache", action="store_true")
    p_tax.add_argument("--instance")

    p_ext = sub.add_parser("external", help="外部检索（网盘 / 网页 / galgame）")
    p_ext.add_argument("q")
    p_ext.add_argument("--providers", help="pansou,searxng,searchgal")
    p_ext.add_argument("--limit", type=int, default=10)
    p_ext.add_argument("--json", action="store_true")
    p_ext.add_argument("--instance")

    p_health = sub.add_parser("health", help="实例连通性")
    p_health.add_argument("--instance")

    args = ap.parse_args()
    cfg = load_config()
    if getattr(args, "instance", None):
        cfg["instance"] = args.instance.rstrip("/")
    args.instance_label = cfg["instance"]

    handlers = {
        "search": lambda: run_search(args, cfg, "search"),
        "latest": lambda: run_search(args, cfg, "latest"),
        "freebie": lambda: run_search(args, cfg, "freebie"),
        "pan": lambda: run_search(args, cfg, "pan"),
        "news": lambda: run_search(args, cfg, "news"),
        "opensource": lambda: run_search(args, cfg, "opensource"),
        "show": lambda: run_show(args, cfg),
        "stats": lambda: run_stats(args, cfg),
        "taxonomy": lambda: run_taxonomy(args, cfg),
        "external": lambda: run_external(args, cfg),
        "hunt": lambda: run_hunt(args, cfg),
        "papers": lambda: run_papers(args, cfg),
        "repos": lambda: run_repos(args, cfg),
        "serve": lambda: run_serve(args, cfg),
        "health": lambda: run_health(args, cfg),
    }
    handlers[args.cmd]()


if __name__ == "__main__":
    main()
