import asyncio
import hashlib
import json
import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any, Optional

import httpx
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.auth import (
    check_login_rate_limit,
    clear_login_failures,
    clear_session_cookie,
    ensure_admin_config,
    is_admin_request,
    is_env_password_active,
    record_login_failure,
    require_admin,
    set_session_cookie,
    update_password,
    verify_password,
)
from app.classifier import resolve_goofish_query
from app.config import (
    CATEGORIES,
    CATEGORY_MAP,
    CREDENTIAL_SOURCE_MAP,
    CREDENTIAL_SOURCES,
    DEVICE_TYPES,
    HTTP_HEADERS,
    IS_POSTGRES,
    MANUAL_PORTALS,
    REFRESH_INTERVAL_MINUTES,
    SOURCE_MAP,
    SOURCES,
    STATIC_DIR,
    TEMPLATES_DIR,
)
from app.crawlers import crawl_all_sources, enrich_missing_contents
from app.db import (
    add_item_comment,
    backfill_missing_device_types,
    cast_item_vote,
    delete_item_comment,
    get_conn,
    get_credential,
    get_daily_picks,
    get_embedding_config,
    get_embedding_stats,
    get_item_by_id,
    get_llm_config,
    get_proxy_config,
    get_related_items,
    get_stats,
    get_user_vote,
    init_db,
    is_item_publicly_visible,
    list_credentials,
    list_item_comments,
    query_items,
    refresh_price_snapshots,
    reset_all_embeddings,
    reset_source_content_flag,
    save_credential,
    save_embedding_config,
    save_llm_config,
    save_proxy_config,
)
from app.llm import (
    DEAL_TYPES,
    analyze_batch,
    backfill_price_verdicts,
    get_llm_progress,
    is_llm_running,
    test_llm_connection,
)
from app.migrate_sqlite_to_pg import migrate_sqlite_to_postgres
from app.rag import (
    embed_pending_batch,
    get_embed_progress,
    is_embed_running,
    stream_rag_answer,
    test_embedding_connection,
)

# Simple in-memory response cache invalidated whenever data updates
_cache_version = int(time.time())
_api_cache: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 45.0
_crawl_lock = asyncio.Lock()
_bg_task: Optional[asyncio.Task] = None
_llm_bg_task: Optional[asyncio.Task] = None
_embed_bg_task: Optional[asyncio.Task] = None
_llm_wake_event = asyncio.Event()
_embed_wake_event = asyncio.Event()


def _invalidate_cache() -> None:
    global _cache_version
    _cache_version = int(time.time())
    _api_cache.clear()


def _format_rel_time(ts: int) -> str:
    if not ts:
        return "未知"
    diff = max(0, int(time.time()) - int(ts))
    if diff < 60:
        return "刚刚"
    if diff < 3600:
        return f"{diff // 60}分钟前"
    if diff < 86400:
        return f"{diff // 3600}小时前"
    if diff < 86400 * 30:
        return f"{diff // 86400}天前"
    return "更早"


async def _background_refresh_loop() -> None:
    """Periodically refresh all sources in the background."""
    stats = get_stats()
    if stats["total"] == 0:
        try:
            async with _crawl_lock:
                await crawl_all_sources()
                _invalidate_cache()
        except Exception:
            pass

    while True:
        await asyncio.sleep(REFRESH_INTERVAL_MINUTES * 60)
        try:
            async with _crawl_lock:
                await crawl_all_sources()
                _invalidate_cache()
            await analyze_batch(force_run=False)
            _invalidate_cache()
        except asyncio.CancelledError:
            break
        except Exception:
            pass


async def _background_llm_loop() -> None:
    """Continuously drain pending LLM review queue whenever auto-analysis is enabled."""
    await asyncio.sleep(5)
    while True:
        sleep_sec = 25.0
        try:
            cfg = get_llm_config()
            if cfg.get("enabled") and not is_llm_running():
                st = get_stats()
                if st["ai_pending"] > 0:
                    res = await analyze_batch(force_run=False)
                    if res.get("analyzed"):
                        _invalidate_cache()
                        # Keep draining pending review queue briskly while items remain
                        if get_stats()["ai_pending"] > 0:
                            sleep_sec = 2.0
                else:
                    # Backfill real-time price verdicts for already-analyzed priced items
                    pres = await backfill_price_verdicts(limit=8)
                    if pres.get("compared"):
                        _invalidate_cache()
        except asyncio.CancelledError:
            break
        except Exception:
            pass

        _llm_wake_event.clear()
        try:
            await asyncio.wait_for(_llm_wake_event.wait(), timeout=sleep_sec)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            break


async def _background_embed_loop() -> None:
    """Continuously vectorize reviewed valid items whenever Embedding auto-indexing is enabled."""
    await asyncio.sleep(10)
    while True:
        sleep_sec = 30.0
        try:
            ecfg = get_embedding_config()
            if ecfg.get("enabled") and not is_embed_running():
                est = get_embedding_stats()
                if est["pending_embed_count"] > 0:
                    res = await embed_pending_batch(force_run=False)
                    if res.get("embedded", 0) > 0 and get_embedding_stats()["pending_embed_count"] > 0:
                        sleep_sec = 3.0
        except asyncio.CancelledError:
            break
        except Exception:
            pass

        _embed_wake_event.clear()
        try:
            await asyncio.wait_for(_embed_wake_event.wait(), timeout=sleep_sec)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            break


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _bg_task, _llm_bg_task, _embed_bg_task
    init_db()
    if IS_POSTGRES:
        try:
            migrate_sqlite_to_postgres(force=False)
        except Exception:
            pass
    backfill_missing_device_types()
    try:
        refresh_price_snapshots()
    except Exception:
        pass
    ensure_admin_config()
    _bg_task = asyncio.create_task(_background_refresh_loop())
    _llm_bg_task = asyncio.create_task(_background_llm_loop())
    _embed_bg_task = asyncio.create_task(_background_embed_loop())
    try:
        yield
    finally:
        for t in (_bg_task, _llm_bg_task, _embed_bg_task):
            if t:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass


app = FastAPI(
    title="拾荒台 // BINLOG",
    description="极简高速的垃圾佬电子设备与捡垃圾信息聚合站",
    lifespan=lifespan,
)

# GZip compression for HTML / JSON / CSS / JS
app.add_middleware(GZipMiddleware, minimum_size=500)


class CachedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        resp = await super().get_response(path, scope)
        if resp.status_code == 200:
            resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp


app.mount("/static", CachedStaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["reltime"] = _format_rel_time

ASSET_VERSION = "20261222a"
VISITOR_COOKIE_NAME = "binlog_vid"
_comment_rate: dict[str, list[float]] = defaultdict(list)


def _client_ip_hash(request: Request) -> str:
    ip = (
        request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )
    return hashlib.sha256(f"binlog:{ip}".encode("utf-8")).hexdigest()[:16]


def _get_or_make_voter_key(request: Request) -> tuple[str, Optional[str]]:
    vid = (request.cookies.get(VISITOR_COOKIE_NAME) or "").strip()
    if len(vid) >= 16 and vid.isalnum():
        return f"v:{vid[:32]}", None
    new_vid = secrets.token_hex(12)
    return f"v:{new_vid}", new_vid


def _compute_etag(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return '"' + hashlib.md5(raw).hexdigest()[:16] + '"'


# =============================================================================
# Public Read-Only Routes
# =============================================================================


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    category: str = Query("all"),
    source: str = Query(""),
    deal_type: str = Query(""),
    device_type: str = Query(""),
    q: str = Query(""),
    max_price: Optional[float] = Query(None),
    worth_buy: bool = Query(False),
    sort: str = Query("latest"),
):
    if category not in CATEGORY_MAP:
        category = "all"
    data = query_items(
        category=category,
        source_id=source,
        deal_type=deal_type,
        device_type=device_type,
        q=q,
        max_price=max_price,
        worth_buy_only=worth_buy,
        sort=sort,
        limit=45,
        offset=0,
    )
    for it in data["items"]:
        it["goofish_query"] = resolve_goofish_query(it)
    daily_picks = get_daily_picks(limit=6)
    for p in daily_picks["items"]:
        p["goofish_query"] = resolve_goofish_query(p)
    show_daily_picks = (
        category == "all"
        and not source
        and not deal_type
        and not device_type
        and not q
        and max_price is None
        and not worth_buy
    )
    stats = get_stats()
    ecfg = get_embedding_config()
    rag_visible = bool(ecfg.get("rag_enabled", True)) and (bool(ecfg.get("rag_public", True)) or is_admin_request(request))

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "asset_v": ASSET_VERSION,
            "categories": CATEGORIES,
            "deal_types": DEAL_TYPES,
            "device_types": DEVICE_TYPES,
            "manual_portals": MANUAL_PORTALS,
            "initial_items": data["items"],
            "initial_total": data["total"],
            "daily_picks": daily_picks,
            "show_daily_picks": show_daily_picks,
            "stats": stats,
            "active_category": category,
            "active_deal_type": deal_type,
            "active_device_type": device_type,
            "active_q": q,
            "active_max_price": max_price,
            "active_worth_buy": worth_buy,
            "active_sort": sort,
            "rag_visible": rag_visible,
            "refresh_minutes": REFRESH_INTERVAL_MINUTES,
        },
    )


@app.get("/item/{item_id}", response_class=HTMLResponse)
async def item_detail_page(request: Request, item_id: int):
    """Local SSR item detail page showing extracted structured fields, full body, worth votes, and comments."""
    item = get_item_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="该情报条目不存在或已被清理")
    is_admin = is_admin_request(request)
    if not is_admin and not is_item_publicly_visible(item):
        raise HTTPException(status_code=404, detail="该情报尚未通过核验或未公开展示")
    cat_info = CATEGORY_MAP.get(item["category"], {"id": item["category"], "label": item["category"]})
    body_raw = (item.get("content") or item.get("summary") or "").strip()
    body_paragraphs = [p.strip() for p in body_raw.split("\n\n") if p.strip()] if body_raw else []
    related = get_related_items(item["category"], item["id"], limit=6)
    goofish_kw = resolve_goofish_query(item)
    item["goofish_query"] = goofish_kw

    vid = (request.cookies.get(VISITOR_COOKIE_NAME) or "").strip()
    my_vote = get_user_vote(item_id, f"v:{vid[:32]}") if (len(vid) >= 16 and vid.isalnum()) else 0
    comments = list_item_comments(item_id, limit=100)
    total_votes = int(item.get("worth_up") or 0) + int(item.get("worth_down") or 0)
    worth_pct = round(int(item.get("worth_up") or 0) * 100 / total_votes) if total_votes > 0 else 0

    return templates.TemplateResponse(
        request=request,
        name="item_detail.html",
        context={
            "asset_v": ASSET_VERSION,
            "item": item,
            "cat_info": cat_info,
            "body_paragraphs": body_paragraphs,
            "related_items": related,
            "goofish_kw": goofish_kw,
            "my_vote": my_vote,
            "total_votes": total_votes,
            "worth_pct": worth_pct,
            "comments": comments,
            "is_admin": is_admin_request(request),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/items/{item_id}/vote")
async def api_item_vote(request: Request, item_id: int, payload: dict[str, Any] = Body(...)):
    vote = int(payload.get("vote") or 0)
    voter_key, new_vid = _get_or_make_voter_key(request)
    try:
        result = cast_item_vote(item_id, voter_key, vote)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    _invalidate_cache()
    resp = JSONResponse(content={"ok": True, **result})
    if new_vid:
        is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        resp.set_cookie(
            key=VISITOR_COOKIE_NAME,
            value=new_vid,
            max_age=365 * 86400,
            httponly=True,
            samesite="lax",
            secure=is_https,
            path="/",
        )
    return resp


@app.get("/api/items/{item_id}/comments")
async def api_item_comments(request: Request, item_id: int):
    comments = list_item_comments(item_id, limit=100)
    for c in comments:
        c["rel_time"] = _format_rel_time(c["created_ts"])
    return {"comments": comments, "is_admin": is_admin_request(request)}


@app.post("/api/items/{item_id}/comments")
async def api_add_comment(request: Request, item_id: int, payload: dict[str, Any] = Body(...)):
    ip_h = _client_ip_hash(request)
    now = time.time()
    recent = [t for t in _comment_rate[ip_h] if now - t < 60.0]
    _comment_rate[ip_h] = recent
    if len(recent) >= 5:
        raise HTTPException(status_code=429, detail="发言太快啦，请 1 分钟后再试")

    nickname = str(payload.get("nickname") or "")
    stance = str(payload.get("stance") or "")
    body = str(payload.get("body") or "")
    try:
        created = add_item_comment(item_id, nickname=nickname, body=body, stance=stance, ip_hash=ip_h)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    _comment_rate[ip_h].append(now)
    _invalidate_cache()
    created["rel_time"] = "刚刚"
    return JSONResponse(status_code=201, content={"ok": True, "comment": created})


@app.delete("/api/admin/comments/{comment_id}", dependencies=[Depends(require_admin)])
async def api_admin_delete_comment(comment_id: int):
    cnt = delete_item_comment(comment_id)
    if cnt is None:
        raise HTTPException(status_code=404, detail="评论不存在")
    _invalidate_cache()
    return {"ok": True, "comment_count": cnt}


@app.get("/api/items")
async def api_items(
    request: Request,
    category: str = Query("all"),
    source: str = Query(""),
    deal_type: str = Query(""),
    device_type: str = Query(""),
    q: str = Query(""),
    max_price: Optional[float] = Query(None),
    has_price: bool = Query(False),
    ai_only: bool = Query(False),
    worth_buy: bool = Query(False),
    sort: str = Query("latest"),
    limit: int = Query(45, ge=1, le=120),
    offset: int = Query(0, ge=0),
):
    cache_key = f"items:{_cache_version}:{category}:{source}:{deal_type}:{device_type}:{q}:{max_price}:{has_price}:{ai_only}:{worth_buy}:{sort}:{limit}:{offset}"
    now = time.time()
    cached = _api_cache.get(cache_key)
    if cached and now - cached[0] < _CACHE_TTL:
        payload = cached[1]
    else:
        payload = query_items(
            category=category,
            source_id=source,
            deal_type=deal_type,
            device_type=device_type,
            q=q,
            max_price=max_price,
            has_price_only=has_price,
            ai_only=ai_only,
            worth_buy_only=worth_buy,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        for it in payload["items"]:
            it["rel_time"] = _format_rel_time(it["published_ts"])
            it["goofish_query"] = resolve_goofish_query(it)
        _api_cache[cache_key] = (now, payload)

    etag = _compute_etag({"v": _cache_version, "total": payload["total"], "ids": [i["id"] for i in payload["items"]]})
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})

    return JSONResponse(
        content=payload,
        headers={
            "ETag": etag,
            "Cache-Control": "public, max-age=15",
        },
    )


@app.get("/api/items/{item_id}")
async def api_item_detail(request: Request, item_id: int):
    """Public read-only full content + AI report for a single item (loaded on demand to keep list ultra-fast)."""
    item = get_item_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="条目不存在")
    if not is_admin_request(request) and not is_item_publicly_visible(item):
        raise HTTPException(status_code=404, detail="该情报尚未通过核验或未公开展示")
    item["rel_time"] = _format_rel_time(item["published_ts"])
    item["goofish_query"] = resolve_goofish_query(item)
    if item.get("llm_analyzed_ts"):
        item["llm_analyzed_rel"] = _format_rel_time(item["llm_analyzed_ts"])
    return JSONResponse(
        content=item,
        headers={"Cache-Control": "public, max-age=30"},
    )


@app.get("/api/daily-picks")
async def api_daily_picks(limit: int = Query(6, ge=1, le=12)):
    """Public curated daily top picks with source/device-type diversity."""
    cache_key = f"daily_picks:{_cache_version}:{limit}"
    now = time.time()
    cached = _api_cache.get(cache_key)
    if cached and now - cached[0] < _CACHE_TTL:
        payload = cached[1]
    else:
        payload = get_daily_picks(limit=limit)
        for p in payload["items"]:
            p["rel_time"] = _format_rel_time(p["published_ts"])
            p["goofish_query"] = resolve_goofish_query(p)
        _api_cache[cache_key] = (now, payload)
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "public, max-age=30"},
    )


@app.get("/api/stats")
async def api_stats():
    """Public aggregate counters only (source list & statuses are strictly admin-only)."""
    stats = get_stats()
    return {
        "total": stats["total"],
        "under_100": stats["under_100"],
        "category_counts": stats["category_counts"],
        "device_type_counts": stats["device_type_counts"],
        "last_update_ts": stats["last_update_ts"],
        "last_update_rel": _format_rel_time(stats["last_update_ts"]),
    }


@app.post("/api/rag/ask")
async def api_rag_ask(request: Request, payload: dict[str, Any] = Body(...)):
    """Streaming Hybrid RAG Q&A endpoint (SSE: meta -> delta* -> done)."""
    question = str(payload.get("question") or "").strip()
    ip_h = _client_ip_hash(request)
    is_adm = is_admin_request(request)
    return StreamingResponse(
        stream_rag_answer(question, ip_hash=ip_h, is_admin=is_adm),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "ts": int(time.time())}


# =============================================================================
# Admin Authentication & Protected Backend (/admin & /api/admin/*)
# =============================================================================


@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    headers = {"Cache-Control": "no-store"}
    if not is_admin_request(request):
        return templates.TemplateResponse(
            request=request,
            name="admin_login.html",
            context={"asset_v": ASSET_VERSION},
            headers=headers,
        )
    stats = get_stats()
    online_sources = sum(1 for r in stats["source_runs"].values() if r.get("status") == "ok")
    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={
            "asset_v": ASSET_VERSION,
            "stats": stats,
            "online_sources": online_sources,
            "total_sources": len(SOURCES),
            "env_password_active": is_env_password_active(),
            "refresh_minutes": REFRESH_INTERVAL_MINUTES,
        },
        headers=headers,
    )


@app.post("/admin/login")
async def admin_login(request: Request, payload: dict[str, Any] = Body(...)):
    client_ip = (request.client.host if request.client else "unknown") or "unknown"
    check_login_rate_limit(client_ip)

    password = str(payload.get("password") or "")
    if not verify_password(password):
        record_login_failure(client_ip)
        raise HTTPException(status_code=401, detail="管理员密码错误")

    clear_login_failures(client_ip)
    resp = JSONResponse(content={"ok": True})
    set_session_cookie(resp, request)
    return resp


@app.post("/admin/logout")
async def admin_logout():
    resp = JSONResponse(content={"ok": True})
    clear_session_cookie(resp)
    return resp


@app.get("/api/admin/overview", dependencies=[Depends(require_admin)])
async def api_admin_overview():
    creds = list_credentials()
    stats = get_stats()

    cred_items = []
    for meta in CREDENTIAL_SOURCES:
        sid = meta["source_id"]
        c = creds.get(sid, {"cookie": "", "user_agent": "", "extra": {}, "updated_ts": 0})
        run = stats["source_runs"].get(sid, {})
        cookie_str = c.get("cookie") or ""
        masked = ""
        if cookie_str:
            masked = f"{cookie_str[:18]}...{cookie_str[-8:]}" if len(cookie_str) > 30 else "***已保存***"
        extra_key = meta["extra_key"]
        extra_val = (c.get("extra") or {}).get(extra_key, meta["extra_default"])
        cred_items.append(
            {
                **meta,
                "has_cookie": bool(cookie_str),
                "cookie_len": len(cookie_str),
                "cookie_masked": masked,
                "user_agent": c.get("user_agent") or "",
                "extra_value": extra_val,
                "updated_rel": _format_rel_time(c.get("updated_ts", 0)) if c.get("updated_ts") else "未配置",
                "run_status": run.get("status", "pending"),
                "http_code": run.get("http_code", 0),
                "latency_ms": run.get("latency_ms", 0),
                "fetched_count": run.get("fetched_count", 0),
                "count": stats["source_counts"].get(sid, 0),
                "error_msg": run.get("error_msg", ""),
                "last_run_rel": _format_rel_time(run.get("last_run_ts", 0)),
            }
        )

    proxy_cfg = get_proxy_config()
    all_sources = []
    for s in SOURCES:
        run = stats["source_runs"].get(s["id"], {})
        sid = s["id"]
        all_sources.append(
            {
                **s,
                "count": stats["source_counts"].get(sid, 0),
                "status": run.get("status", "pending"),
                "http_code": run.get("http_code", 0),
                "latency_ms": run.get("latency_ms", 0),
                "fetched_count": run.get("fetched_count", 0),
                "saved_count": run.get("saved_count", 0),
                "error_msg": run.get("error_msg", ""),
                "last_run_rel": _format_rel_time(run.get("last_run_ts", 0)),
                "proxy_mode": proxy_cfg["source_modes"].get(sid, "direct"),
                "custom_proxy": proxy_cfg["source_custom"].get(sid, ""),
            }
        )

    with get_conn() as conn:
        err_rows = conn.execute(
            "SELECT id, title, llm_error FROM items WHERE llm_status = 'error' ORDER BY id DESC LIMIT 3"
        ).fetchall()
    recent_llm_errors = [
        {"id": r["id"], "title": (r["title"] or "")[:32], "error": r["llm_error"] or "未知超时/错误"}
        for r in err_rows
    ]

    llm_raw = get_llm_config()
    raw_key = llm_raw.get("api_key") or ""
    key_masked = f"{raw_key[:6]}...{raw_key[-4:]}" if len(raw_key) > 12 else ("***已保存***" if raw_key else "")
    llm_view = {
        "enabled": bool(llm_raw.get("enabled")),
        "require_review": bool(llm_raw.get("require_review", True)),
        "min_worth_stars": int(llm_raw.get("min_worth_stars") or 3),
        "api_base_url": llm_raw.get("api_base_url") or "https://api.openai.com/v1",
        "has_api_key": bool(raw_key),
        "api_key_masked": key_masked,
        "model": llm_raw.get("model") or "gpt-4o-mini",
        "batch_size": int(llm_raw.get("batch_size") or 12),
        "concurrency": int(llm_raw.get("concurrency") or 3),
        "updated_rel": _format_rel_time(llm_raw.get("updated_ts", 0)) if llm_raw.get("updated_ts") else "未配置",
        "running": is_llm_running(),
        "progress": get_llm_progress(),
        "recent_errors": recent_llm_errors,
    }

    emb_raw = get_embedding_config()
    emb_key = emb_raw.get("api_key") or ""
    emb_key_masked = f"{emb_key[:6]}...{emb_key[-4:]}" if len(emb_key) > 12 else ("***已保存***" if emb_key else "")
    emb_stats = get_embedding_stats()
    embedding_view = {
        "enabled": bool(emb_raw.get("enabled")),
        "api_base_url": emb_raw.get("api_base_url") or "",
        "has_api_key": bool(emb_key),
        "api_key_masked": emb_key_masked,
        "model": emb_raw.get("model") or "text-embedding-3-small",
        "batch_size": int(emb_raw.get("batch_size") or 24),
        "rag_enabled": bool(emb_raw.get("rag_enabled", True)),
        "rag_public": bool(emb_raw.get("rag_public", True)),
        "rag_rate_per_min": int(emb_raw.get("rag_rate_per_min") or 4),
        "rag_rate_per_day": int(emb_raw.get("rag_rate_per_day") or 30),
        "updated_rel": _format_rel_time(emb_raw.get("updated_ts", 0)) if emb_raw.get("updated_ts") else "未配置",
        "running": is_embed_running(),
        "progress": get_embed_progress(),
        **emb_stats,
    }

    return JSONResponse(
        content={
            "total": stats["total"],
            "raw_total": stats["raw_total"],
            "invalid_count": stats["invalid_count"],
            "low_star_count": stats["low_star_count"],
            "require_review": stats["require_review"],
            "min_worth_stars": stats["min_worth_stars"],
            "under_100": stats["under_100"],
            "with_content": stats["with_content"],
            "ai_done": stats["ai_done"],
            "ai_pending": stats["ai_pending"],
            "ai_error": stats["ai_error"],
            "last_update_rel": _format_rel_time(stats["last_update_ts"]),
            "crawling": _crawl_lock.locked(),
            "env_password_active": is_env_password_active(),
            "llm": llm_view,
            "embedding": embedding_view,
            "proxy": {
                "default_proxy": proxy_cfg.get("default_proxy", ""),
                "updated_rel": _format_rel_time(proxy_cfg.get("updated_ts", 0)) if proxy_cfg.get("updated_ts") else "未配置",
            },
            "credentials": cred_items,
            "sources": all_sources,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/admin/proxy", dependencies=[Depends(require_admin)])
async def api_admin_save_proxy(payload: dict[str, Any] = Body(...)):
    source_id = payload.get("source_id")
    if source_id and source_id not in SOURCE_MAP:
        raise HTTPException(status_code=404, detail="未知信源 ID")
    mode = payload.get("mode")
    if mode is not None and mode not in ("direct", "default", "custom"):
        raise HTTPException(status_code=400, detail="代理模式必须为 direct / default / custom")

    for url_val in (payload.get("default_proxy"), payload.get("custom_proxy")):
        if isinstance(url_val, str) and url_val.strip():
            low = url_val.strip().lower()
            if not low.startswith(("http://", "https://", "socks5://", "socks5h://")):
                raise HTTPException(status_code=400, detail="代理地址必须以 http://、https:// 或 socks5:// 开头")

    saved = save_proxy_config(
        default_proxy=payload.get("default_proxy") if "default_proxy" in payload else None,
        source_id=source_id,
        mode=mode,
        custom_proxy=payload.get("custom_proxy") if "custom_proxy" in payload else None,
    )
    return {"ok": True, "default_proxy": saved.get("default_proxy", "")}


@app.post("/api/admin/proxy/test", dependencies=[Depends(require_admin)])
async def api_admin_test_proxy(payload: dict[str, Any] = Body(...)):
    proxy_url = str(payload.get("proxy_url") or "").strip()
    target_url = str(payload.get("target_url") or "https://www.v2ex.com/api/nodes/show.json?name=deals").strip()
    if proxy_url and not proxy_url.lower().startswith(("http://", "https://", "socks5://", "socks5h://")):
        return {"ok": False, "error": "代理地址必须以 http://、https:// 或 socks5:// 开头"}

    t0 = time.perf_counter()
    try:
        kwargs: dict[str, Any] = {"headers": HTTP_HEADERS, "follow_redirects": True, "timeout": 12.0, "trust_env": False}
        if proxy_url:
            kwargs["proxy"] = proxy_url
        async with httpx.AsyncClient(**kwargs) as client:
            r = await client.get(target_url)
        ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": r.status_code == 200,
            "http_code": r.status_code,
            "latency_ms": ms,
            "message": f"连通成功 (HTTP {r.status_code} · {ms}ms)" if r.status_code == 200 else f"返回 HTTP {r.status_code}",
        }
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        err = f"{type(exc).__name__}: {exc}" if str(exc) else f"{type(exc).__name__}: 代理连接失败或超时"
        return {"ok": False, "latency_ms": ms, "error": err}


@app.put("/api/admin/llm", dependencies=[Depends(require_admin)])
async def api_admin_save_llm(payload: dict[str, Any] = Body(...)):
    saved = save_llm_config(
        enabled=payload.get("enabled"),
        require_review=payload.get("require_review"),
        min_worth_stars=payload.get("min_worth_stars"),
        api_base_url=payload.get("api_base_url"),
        api_key=payload.get("api_key"),
        clear_api_key=bool(payload.get("clear_api_key", False)),
        model=payload.get("model"),
        batch_size=payload.get("batch_size"),
        concurrency=payload.get("concurrency"),
    )
    _invalidate_cache()
    if saved.get("enabled"):
        _llm_wake_event.set()
    return {
        "ok": True,
        "enabled": saved["enabled"],
        "require_review": saved["require_review"],
        "min_worth_stars": saved["min_worth_stars"],
        "api_base_url": saved["api_base_url"],
        "model": saved["model"],
        "has_api_key": bool(saved.get("api_key")),
    }


@app.post("/api/admin/llm/test", dependencies=[Depends(require_admin)])
async def api_admin_test_llm(payload: Optional[dict[str, Any]] = Body(default=None)):
    if payload:
        await api_admin_save_llm(payload)
    res = await test_llm_connection()
    return res


@app.post("/api/admin/llm/analyze", dependencies=[Depends(require_admin)])
async def api_admin_analyze_llm(payload: Optional[dict[str, Any]] = Body(default=None)):
    body = payload or {}
    limit = body.get("limit")
    include_errors = bool(body.get("include_errors", False))
    res = await analyze_batch(
        limit=int(limit) if limit else None,
        include_errors=include_errors,
        force_run=True,
    )
    _invalidate_cache()
    return res


@app.put("/api/admin/embedding", dependencies=[Depends(require_admin)])
async def api_admin_save_embedding(payload: dict[str, Any] = Body(...)):
    saved = save_embedding_config(
        enabled=payload.get("enabled"),
        api_base_url=payload.get("api_base_url") if "api_base_url" in payload else None,
        api_key=payload.get("api_key"),
        clear_api_key=bool(payload.get("clear_api_key", False)),
        model=payload.get("model"),
        batch_size=payload.get("batch_size"),
        rag_enabled=payload.get("rag_enabled"),
        rag_public=payload.get("rag_public"),
        rag_rate_per_min=payload.get("rag_rate_per_min"),
        rag_rate_per_day=payload.get("rag_rate_per_day"),
    )
    if saved.get("enabled"):
        _embed_wake_event.set()
    return {"ok": True, "enabled": saved["enabled"], "model": saved["model"], "rag_enabled": saved["rag_enabled"]}


@app.post("/api/admin/embedding/test", dependencies=[Depends(require_admin)])
async def api_admin_test_embedding(payload: Optional[dict[str, Any]] = Body(default=None)):
    if payload:
        await api_admin_save_embedding(payload)
    return await test_embedding_connection()


@app.post("/api/admin/embedding/run", dependencies=[Depends(require_admin)])
async def api_admin_run_embedding(payload: Optional[dict[str, Any]] = Body(default=None)):
    body = payload or {}
    limit = body.get("limit")
    return await embed_pending_batch(limit=int(limit) if limit else None, force_run=True)


@app.post("/api/admin/embedding/reset", dependencies=[Depends(require_admin)])
async def api_admin_reset_embedding():
    cleared = reset_all_embeddings()
    if get_embedding_config().get("enabled"):
        _embed_wake_event.set()
    return {"ok": True, "cleared": cleared}


@app.post("/api/admin/enrich", dependencies=[Depends(require_admin)])
async def api_admin_enrich(limit: int = Query(25, ge=1, le=80)):
    res = await enrich_missing_contents(limit=limit)
    _invalidate_cache()
    return {"ok": True, **res}


@app.put("/api/admin/credentials/{source_id}", dependencies=[Depends(require_admin)])
async def api_admin_save_credential(source_id: str, payload: dict[str, Any] = Body(...)):
    if source_id not in CREDENTIAL_SOURCE_MAP:
        raise HTTPException(status_code=404, detail="不支持配置凭证的信源")
    meta = CREDENTIAL_SOURCE_MAP[source_id]
    cookie_in = payload.get("cookie")
    clear_cookie = bool(payload.get("clear_cookie", False))
    user_agent = payload.get("user_agent")
    extra_val = payload.get("extra_value")

    extra = None
    if extra_val is not None:
        existing = get_credential(source_id).get("extra") or {}
        extra = {**existing, meta["extra_key"]: str(extra_val).strip() or meta["extra_default"]}

    cookie_to_save = cookie_in if (isinstance(cookie_in, str) and cookie_in.strip()) else None
    saved = save_credential(
        source_id=source_id,
        cookie=cookie_to_save,
        user_agent=user_agent if isinstance(user_agent, str) else None,
        extra=extra,
        clear_cookie=clear_cookie,
    )
    reset_count = 0
    # When user adds/updates a Bilibili SESSDATA cookie, re-queue existing Bilibili items lacking Chinese subtitles
    if source_id == "bilibili_junk" and "SESSDATA=" in (saved.get("cookie") or ""):
        reset_count = reset_source_content_flag("bilibili_junk", missing_marker="【视频中文字幕")
        reset_count += reset_source_content_flag("bilibili_retro", missing_marker="【视频中文字幕")
    return {
        "ok": True,
        "source_id": source_id,
        "has_cookie": bool(saved["cookie"]),
        "cookie_len": len(saved["cookie"]),
        "requeued_subtitles": reset_count,
    }


@app.post("/api/admin/credentials/{source_id}/test", dependencies=[Depends(require_admin)])
async def api_admin_test_credential(source_id: str, payload: Optional[dict[str, Any]] = Body(default=None)):
    if source_id not in CREDENTIAL_SOURCE_MAP:
        raise HTTPException(status_code=404, detail="不支持测试的信源")
    if payload:
        await api_admin_save_credential(source_id, payload)
    async with _crawl_lock:
        results = await crawl_all_sources([source_id], enrich_limit=10)
        _invalidate_cache()
    res = results[0] if results else {"status": "error", "error": "未知错误"}
    if source_id == "bilibili_junk":
        with get_conn() as conn:
            sub_cnt = conn.execute(
                "SELECT COUNT(*) FROM items WHERE source_id = 'bilibili_junk' AND content LIKE '%【视频中文字幕%'"
            ).fetchone()[0]
        cred_ck = get_credential("bilibili_junk").get("cookie") or ""
        res["subtitle_count"] = sub_cnt
        res["has_sessdata"] = "SESSDATA=" in cred_ck
    return {"ok": res.get("status") == "ok", "result": res}


@app.post("/api/admin/crawl", dependencies=[Depends(require_admin)])
async def api_admin_crawl(source: Optional[str] = Query(None)):
    if _crawl_lock.locked():
        return JSONResponse(
            status_code=409,
            content={"ok": False, "message": "已有采集任务正在运行，请稍候片刻"},
        )
    async with _crawl_lock:
        targets = [source] if source else None
        results = await crawl_all_sources(targets)
        _invalidate_cache()
    llm_res = await analyze_batch(force_run=False)
    if llm_res.get("analyzed"):
        _invalidate_cache()
    saved_total = sum(r.get("saved", 0) for r in results)
    fetched_total = sum(r.get("fetched", 0) for r in results)
    ok_count = sum(1 for r in results if r.get("status") == "ok")
    return {
        "ok": True,
        "ok_sources": ok_count,
        "total_sources": len(results),
        "fetched": fetched_total,
        "saved": saved_total,
        "llm_analyzed": llm_res.get("analyzed", 0),
        "results": results,
    }


@app.post("/api/admin/password", dependencies=[Depends(require_admin)])
async def api_admin_change_password(request: Request, payload: dict[str, Any] = Body(...)):
    if is_env_password_active():
        raise HTTPException(status_code=400, detail="当前由环境变量 BINLOG_ADMIN_PASSWORD 控制密码，请修改环境变量后重启服务")
    current_pw = str(payload.get("current_password") or "")
    new_pw = str(payload.get("new_password") or "")
    if not verify_password(current_pw):
        raise HTTPException(status_code=400, detail="当前密码不正确")
    try:
        update_password(new_pw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    resp = JSONResponse(content={"ok": True, "message": "管理员密码已更新，其余会话已失效"})
    set_session_cookie(resp, request)
    return resp
