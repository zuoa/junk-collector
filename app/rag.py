"""Hybrid RAG (pgvector + pg_trgm/SQL + Historical Price Trends) & Embedding Engine."""

import asyncio
import json
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncGenerator, Optional

import httpx

from app.classifier import classify_device_type
from app.config import DEVICE_TYPE_SET, DEVICE_TYPES
from app.db import (
    get_embedding_config,
    get_embedding_stats,
    get_items_pending_embedding,
    get_llm_config,
    get_price_trend_stats,
    keyword_search_items,
    save_item_embedding,
    vector_search_items,
)
from app.llm import _call_chat_completion, _endpoint_url, _extract_json_object, _is_qwen3_model
from app.pricing import fetch_price_benchmark

_CN_TZ = timezone(timedelta(hours=8))

_embed_lock = asyncio.Lock()
_embed_progress: dict[str, Any] = {
    "running": False,
    "batch_total": 0,
    "done_in_batch": 0,
    "last_summary": "",
    "last_error": "",
    "last_finished_ts": 0,
}

# Per-IP rate limiter & short-term answer cache for public RAG Q&A
_rag_ip_min: dict[str, list[float]] = defaultdict(list)
_rag_ip_day: dict[str, list[float]] = defaultdict(list)
_rag_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_RAG_CACHE_TTL = 600.0


def is_embed_running() -> bool:
    return _embed_lock.locked()


def get_embed_progress() -> dict[str, Any]:
    return {**_embed_progress, "running": _embed_lock.locked()}


def _embedding_endpoint(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/embeddings"):
        return base
    return f"{base}/embeddings"


def _resolve_embedding_creds() -> tuple[str, str, str, dict[str, Any]]:
    ecfg = get_embedding_config()
    lcfg = get_llm_config()
    base_url = (ecfg.get("api_base_url") or lcfg.get("api_base_url") or "").strip()
    api_key = (ecfg.get("api_key") or lcfg.get("api_key") or "").strip()
    model = (ecfg.get("model") or "text-embedding-3-small").strip()
    return base_url, api_key, model, ecfg


async def embed_texts(
    client: httpx.AsyncClient,
    texts: list[str],
    *,
    base_url: str,
    api_key: str,
    model: str,
) -> list[list[float]]:
    url = _embedding_endpoint(base_url)
    if not url:
        raise ValueError("尚未配置 Embedding API Base URL")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {"model": model, "input": texts}
    r = await client.post(url, headers=headers, json=payload, timeout=45.0)
    if r.status_code != 200:
        raise RuntimeError(f"Embedding API HTTP {r.status_code}: {r.text[:220]}")
    body = r.json()
    data = body.get("data") or []
    if len(data) != len(texts):
        raise RuntimeError(f"Embedding 返回条数不匹配 ({len(data)} vs {len(texts)})")
    # Preserve input index order
    data_sorted = sorted(data, key=lambda x: int(x.get("index", 0)))
    return [item["embedding"] for item in data_sorted]


async def test_embedding_connection() -> dict[str, Any]:
    base_url, api_key, model, _ecfg = _resolve_embedding_creds()
    if not base_url or not model:
        return {"ok": False, "error": "请先填写 Embedding API Base URL 和模型名称"}
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=25.0) as client:
            vecs = await embed_texts(
                client,
                ["DDR5 16GB 内存条 近期好价与行情分析"],
                base_url=base_url,
                api_key=api_key,
                model=model,
            )
        ms = int((time.perf_counter() - t0) * 1000)
        dim = len(vecs[0]) if vecs and vecs[0] else 0
        return {
            "ok": dim > 0,
            "model": model,
            "dimension": dim,
            "latency_ms": ms,
            "message": f"向量接口连通成功（维度 {dim} · {ms}ms）",
        }
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        err = f"{type(exc).__name__}: {exc}" if str(exc) else f"{type(exc).__name__}: 请求超时或连接失败"
        return {"ok": False, "latency_ms": ms, "error": err}


def build_item_embedding_text(item: dict[str, Any]) -> str:
    hw = ""
    try:
        hw_list = json.loads(item.get("hardware_json") or "[]") if isinstance(item.get("hardware_json"), str) else (item.get("hardware") or [])
        hw = " ".join(str(x) for x in hw_list)
    except Exception:
        pass
    tags = ""
    try:
        t_list = json.loads(item.get("tags_json") or "[]") if isinstance(item.get("tags_json"), str) else (item.get("tags") or [])
        tags = " ".join(str(x) for x in t_list)
    except Exception:
        pass
    parts = [
        f"标题：{item.get('title') or ''}",
        f"品类：{item.get('device_type') or ''}" if item.get("device_type") else "",
        f"商品：{item.get('product_name') or ''}" if item.get("product_name") else "",
        f"硬件：{hw}" if hw else "",
        f"价格：{item.get('price_text') or ''} {item.get('price_note') or ''}".strip() if item.get("price_text") else "",
        f"标签：{tags}" if tags else "",
        f"结论：{item.get('ai_summary') or ''}" if item.get("ai_summary") else "",
        f"建议：{item.get('ai_verdict') or ''}" if item.get("ai_verdict") else "",
        (item.get("content") or item.get("summary") or "")[:1400],
    ]
    return "\n".join(p for p in parts if p).strip()[:2400]


async def embed_pending_batch(limit: Optional[int] = None, force_run: bool = False) -> dict[str, Any]:
    base_url, api_key, model, ecfg = _resolve_embedding_creds()
    if not force_run and not ecfg.get("enabled"):
        return {"ok": False, "skipped": True, "embedded": 0}
    if not base_url or not model:
        return {"ok": False, "error": "尚未配置 Embedding 接口", "embedded": 0}
    if _embed_lock.locked():
        return {"ok": False, "busy": True, "embedded": 0}

    async with _embed_lock:
        batch_sz = limit or int(ecfg.get("batch_size") or 24)
        rows = get_items_pending_embedding(limit=batch_sz)
        if not rows:
            return {"ok": True, "embedded": 0, "message": "全部有效条目已完成向量化"}

        _embed_progress.update({"running": True, "batch_total": len(rows), "done_in_batch": 0, "last_error": ""})
        embedded = 0
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=45.0) as client:
                # Sub-batch in chunks of 12 to avoid oversized payloads on local embedding servers
                for i in range(0, len(rows), 12):
                    chunk = rows[i : i + 12]
                    texts = [build_item_embedding_text(r) for r in chunk]
                    vecs = await embed_texts(client, texts, base_url=base_url, api_key=api_key, model=model)
                    for row, vec in zip(chunk, vecs):
                        save_item_embedding(row["id"], vec, model)
                        embedded += 1
                    _embed_progress["done_in_batch"] = embedded
                    await asyncio.sleep(0.1)
            _embed_progress["last_summary"] = f"本批已向量化 {embedded} 条 ({model})"
            return {"ok": True, "embedded": embedded, "model": model}
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            _embed_progress["last_error"] = err[:180]
            return {"ok": False, "embedded": embedded, "error": err}
        finally:
            _embed_progress["running"] = False
            _embed_progress["last_finished_ts"] = int(time.time())


# =============================================================================
# 3-Stage Hybrid RAG Q&A (Query Plan -> Vector + SQL + Trend -> SSE Stream)
# =============================================================================

_PLANNER_PROMPT = f"""你是垃圾佬电子设备情报库的检索规划器。将用户的自然语言提问拆解为精准的 JSON 检索计划（仅输出合法 JSON，不要多余文字）：
{{
  "device_types": ["从以下20个规范品类中选0到3个最相关的：{' | '.join(DEVICE_TYPES)}"],
  "keywords": ["2到5个核心检索词，包含同义型号/英文缩写，如 内存, DDR4, DDR5, 内存条"],
  "max_price": null,
  "days_back": 60,
  "need_trend": true,
  "benchmark_product": "若用户明确在问某一款具体型号（如 LG V60、致态 TiPlus7100），填该商品名；否则留空"
}}
规则：
- 若问“内存价格/趋势”，device_types 选 ["内存"]，keywords 填 ["内存", "DDR4", "DDR5", "内存条"]，need_trend=true。
- 若问预算上限（如“200元以内”“百元”），max_price 填具体数字（如 200、100）。
- 若问“最近/近期”默认 days_back=60；问“本周/这几天”填 14；问“今年/长期”填 180。"""


def _rule_plan_query(question: str) -> dict[str, Any]:
    q = (question or "").strip()
    dtypes: list[str] = []
    dt = classify_device_type(q)
    if dt:
        dtypes.append(dt)
    # Multi-type hints
    ql = q.lower()
    extra_map = [
        ("小主机/瘦客户机", ("小主机", "迷你主机", "瘦客户机", "准系统", "n100", "j4125", "j6412")),
        ("NAS/矿渣", ("nas", "矿渣", "飞牛", "群晖", "玩客云", "蜗牛")),
        ("路由器/光猫", ("路由", "openwrt", "光猫", "wifi6", "wifi7")),
        ("内存", ("内存", "ddr4", "ddr5", "ddr3", "rdimm")),
        ("存储/SSD/硬盘", ("固态", "ssd", "nvme", "硬盘", "机械盘", "u盘")),
        ("显卡", ("显卡", "gpu", "rtx", "rx", "矿卡")),
        ("数据线/充电", ("数据线", "充电", "氮化镓", "充电宝")),
        ("手机/平板", ("手机", "洋垃圾手机", "平板", "ipad", "pixel", "lg v", "索尼")),
        ("笔记本", ("笔记本", "thinkpad", "macbook")),
        ("掌机/游戏机", ("掌机", "switch", "steam deck", "开源掌机")),
    ]
    for label, kws in extra_map:
        if any(k in ql for k in kws) and label not in dtypes:
            dtypes.append(label)

    # Extract budget ceiling
    max_price = None
    m_p = re.search(r"(\d{2,5})\s*(?:元|块|以内|以下|内|预算)", q)
    if m_p:
        max_price = float(m_p.group(1))
    elif "百元" in q:
        max_price = 120.0

    # Extract clean keywords (strip Chinese stop phrases)
    cleaned = re.sub(
        r"(最近|近期|现在|目前|怎么样|如何|价格|行情|趋势|走势|是上升还是下降|涨价|跌价|便宜|贵不贵|值得买|推荐|有哪些|什么|可以|比较|一下|吗|呢|的|了|和|与|还是|请问|帮我|看看|分析)",
        " ",
        q,
    )
    kws = [t.strip() for t in re.split(r"[\s,，。？！?!、/]+", cleaned) if len(t.strip()) >= 2][:5]
    if "内存" in q:
        for t in ("内存", "DDR4", "DDR5"):
            if t not in kws:
                kws.append(t)
    elif "固态" in q or "ssd" in ql:
        for t in ("固态", "SSD", "NVMe"):
            if t not in kws:
                kws.append(t)

    need_trend = any(w in q for w in ("价格", "行情", "趋势", "走势", "涨", "跌", "便宜", "贵", "多少钱", "降价"))
    days_back = 14 if any(w in q for w in ("这几天", "本周", "这两天")) else (180 if any(w in q for w in ("今年", "半年", "历史")) else 60)

    return {
        "device_types": dtypes[:3],
        "keywords": kws[:5],
        "max_price": max_price,
        "days_back": days_back,
        "need_trend": need_trend,
        "benchmark_product": "",
    }


async def plan_rag_query(
    client: httpx.AsyncClient,
    question: str,
    *,
    base_url: str,
    api_key: str,
    model: str,
) -> dict[str, Any]:
    rule_plan = _rule_plan_query(question)
    try:
        raw = await _call_chat_completion(
            client,
            base_url=base_url,
            api_key=api_key,
            model=model,
            messages=[
                {"role": "system", "content": _PLANNER_PROMPT},
                {"role": "user", "content": question},
            ],
            max_tokens=320,
            temperature=0.1,
            json_mode=True,
            disable_thinking=_is_qwen3_model(model),
        )
        obj = _extract_json_object(raw)
        dtypes = [str(x).strip() for x in (obj.get("device_types") or []) if str(x).strip() in DEVICE_TYPE_SET][:3]
        if not dtypes:
            dtypes = rule_plan["device_types"]
        kws = [str(x).strip() for x in (obj.get("keywords") or []) if len(str(x).strip()) >= 2][:5]
        if not kws:
            kws = rule_plan["keywords"]
        mp = obj.get("max_price")
        max_price = float(mp) if isinstance(mp, (int, float)) and mp > 0 else rule_plan["max_price"]
        db = obj.get("days_back")
        days_back = max(7, min(365, int(db))) if isinstance(db, (int, float)) else rule_plan["days_back"]
        return {
            "device_types": dtypes,
            "keywords": kws,
            "max_price": max_price,
            "days_back": days_back,
            "need_trend": bool(obj.get("need_trend", rule_plan["need_trend"])),
            "benchmark_product": str(obj.get("benchmark_product") or "").strip()[:30],
        }
    except Exception:
        return rule_plan


async def retrieve_rag_context(client: httpx.AsyncClient, question: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Hybrid retrieval combining pgvector cosine search, SQL/pg_trgm search, RRF fusion, and trend stats."""
    dtypes = plan.get("device_types") or None
    kws = plan.get("keywords") or []
    max_price = plan.get("max_price")
    days_back = plan.get("days_back") or 60

    vec_hits: list[dict[str, Any]] = []
    used_vector = False
    ebase, ekey, emodel, ecfg = _resolve_embedding_creds()
    emb_stats = get_embedding_stats()
    if ecfg.get("enabled") and ebase and emodel and emb_stats.get("embedded_count", 0) > 0:
        try:
            q_vecs = await embed_texts(client, [question], base_url=ebase, api_key=ekey, model=emodel)
            if q_vecs and q_vecs[0]:
                vec_hits = vector_search_items(
                    q_vecs[0],
                    device_types=dtypes,
                    max_price=max_price,
                    days_back=days_back,
                    limit=18,
                )
                # Broaden if strict device_type filter yields < 5 semantic hits
                if len(vec_hits) < 5 and dtypes:
                    vec_hits = vector_search_items(q_vecs[0], max_price=max_price, days_back=days_back, limit=18)
                used_vector = len(vec_hits) > 0
        except Exception:
            vec_hits = []

    kw_hits = keyword_search_items(
        kws,
        device_types=dtypes,
        max_price=max_price,
        days_back=days_back,
        limit=22,
    )
    # Fallback broaden: drop keywords if device_type alone has better coverage, or drop days_back if sparse
    if len(kw_hits) < 6 and dtypes:
        kw_hits = keyword_search_items([], device_types=dtypes, max_price=max_price, days_back=max(days_back, 180), limit=22)
    if len(kw_hits) < 4 and kws:
        kw_hits = keyword_search_items(kws, max_price=max_price, days_back=365, limit=22)

    # Reciprocal Rank Fusion (RRF) combining vector + keyword recall
    rrf_scores: dict[int, float] = {}
    by_id: dict[int, dict[str, Any]] = {}
    for rank, it in enumerate(vec_hits):
        iid = int(it["id"])
        by_id[iid] = it
        rrf_scores[iid] = rrf_scores.get(iid, 0.0) + 1.2 / (60.0 + rank + 1)
    for rank, it in enumerate(kw_hits):
        iid = int(it["id"])
        if iid not in by_id:
            by_id[iid] = it
        rrf_scores[iid] = rrf_scores.get(iid, 0.0) + 1.0 / (60.0 + rank + 1)

    ranked_ids = sorted(rrf_scores.keys(), key=lambda i: (rrf_scores[i], int(by_id[i].get("published_ts") or 0)), reverse=True)
    top_items = [by_id[i] for i in ranked_ids[:16]]

    # Historical price trend stats
    trend = get_price_trend_stats(
        device_types=dtypes,
        keywords=kws if not dtypes else None,
        days_back=max(days_back, 90),
    )
    if trend.get("total_priced", 0) < 3 and kws:
        trend = get_price_trend_stats(keywords=kws, days_back=180)

    # Optional external benchmark for a specific named product
    ext_bench = None
    bp = (plan.get("benchmark_product") or "").strip()
    if bp and len(bp) >= 2:
        try:
            b = await fetch_price_benchmark(bp)
            if b and b.get("sample_count", 0) > 0:
                ext_bench = b
        except Exception:
            ext_bench = None

    return {
        "items": top_items,
        "trend": trend,
        "ext_bench": ext_bench,
        "retrieval_mode": "pgvector 向量 + 关键词混合召回" if used_vector else "结构化品类 + 关键词召回",
        "vector_hits": len(vec_hits),
        "keyword_hits": len(kw_hits),
    }


def check_rag_rate_limit(ip_hash: str, *, is_admin: bool) -> Optional[str]:
    if is_admin:
        return None
    ecfg = get_embedding_config()
    per_min = int(ecfg.get("rag_rate_per_min") or 4)
    per_day = int(ecfg.get("rag_rate_per_day") or 30)
    now = time.time()

    m_hist = [t for t in _rag_ip_min[ip_hash] if now - t < 60.0]
    _rag_ip_min[ip_hash] = m_hist
    if len(m_hist) >= per_min:
        return f"提问太快啦，每分钟最多 {per_min} 次，请稍候片刻再试"

    d_hist = [t for t in _rag_ip_day[ip_hash] if now - t < 86400.0]
    _rag_ip_day[ip_hash] = d_hist
    if len(d_hist) >= per_day:
        return f"今日 AI 问答次数已达上限（{per_day} 次/天），明天再来吧"

    _rag_ip_min[ip_hash].append(now)
    _rag_ip_day[ip_hash].append(now)
    return None


def _build_rag_messages(question: str, ctx: dict[str, Any]) -> list[dict[str, str]]:
    today = datetime.now(_CN_TZ).strftime("%Y-%m-%d")
    trend = ctx.get("trend") or {}
    items = ctx.get("items") or []
    ext_bench = ctx.get("ext_bench")

    trend_block = "暂无足够历史带价统计样本。"
    if trend.get("total_priced", 0) > 0:
        series_txt = "；".join(
            f"{d['date']}(中位¥{d['median']}, {d['count']}条)" for d in (trend.get("daily_series") or [])[-10:]
        )
        trend_block = (
            f"- 历史带价样本总数：{trend['total_priced']} 条（时间跨度约 {trend['span_days']} 天）\n"
            f"- 价格区间：最低 ¥{trend['min_price']} / 中位 ¥{trend['median_price']} / 均价 ¥{trend['avg_price']} / 最高 ¥{trend['max_price']}\n"
            f"- 近7天样本：{trend.get('recent_7d_count', 0)} 条"
            + (f"（中位 ¥{trend['recent_7d_median']}）" if trend.get("recent_7d_median") else "")
            + f"；前期(8–30天)样本：{trend.get('prev_30d_count', 0)} 条"
            + (f"（中位 ¥{trend['prev_30d_median']}）" if trend.get("prev_30d_median") else "")
            + f"\n- 统计趋势结论：{trend.get('trend_label', '')}\n"
            + (f"- 按日走势：{series_txt}" if series_txt else "")
        )

    bench_block = ""
    if ext_bench:
        bench_block = (
            f"\n【站外实时比价参考（{ext_bench.get('query', '')}）】\n"
            f"样本 {ext_bench.get('sample_count', 0)} 条，参考区间 ¥{ext_bench.get('min_price')}–¥{ext_bench.get('max_price')}，中位 ¥{ext_bench.get('median_price')}。\n"
        )

    evidence_lines = []
    for it in items:
        dt_str = datetime.fromtimestamp(int(it.get("published_ts") or 0), tz=_CN_TZ).strftime("%m-%d")
        price_part = f"价格:{it['price_text']}" if it.get("price_text") else "无标价"
        lvl_part = f"({it['price_level']})" if it.get("price_level") else ""
        excerpt = (it.get("ai_summary") or it.get("summary") or "")[:160]
        body_bit = (it.get("content_excerpt") or "").replace("\n", " ")[:260]
        evidence_lines.append(
            f"[#{it['id']}] ({dt_str} · {it.get('source_name','')} · {it.get('device_type') or it.get('category','')} · {price_part}{lvl_part}) "
            f"{it.get('title','')}\n"
            f"  摘要：{excerpt}\n"
            + (f"  节选：{body_bit}" if body_bit and body_bit not in excerpt else "")
        )
    evidence_text = "\n".join(evidence_lines) if evidence_lines else "（站内暂未检索到直接匹配的条目）"

    sys_prompt = f"""你是「拾荒台 // BINLOG」的资深垃圾佬硬件行情分析师（今天是 {today}）。
请严格基于下方提供的【站内历史价格统计】与【检索到的真实情报证据】回答用户问题：
1. 结构清晰、说人话、直接给干货结论：
   - 若用户问价格与趋势：先明确指出**当前行情价位**以及**大致趋势（上升 / 下降 / 平稳）**，同时结合统计数据和评测/快讯原文里提到的涨跌信号说明原因；如果数据库目前积累的时间跨度较短，请如实说明样本天数，不要强行编造长期曲线。
   - 若用户问推荐/对比：给出具体的型号、参考价、优缺点与避坑点。
2. **强制引用溯源**：提到任何具体商品、价格、资讯或实测结论时，必须在句中用 `[#ID]` 标注对应证据编号（例如 `[#512]`），严禁编造不存在的编号或虚假价格。
3. 回答控制在 250–650 字之间，善用短分段和要点列表，方便垃圾佬一眼扫完。"""

    user_msg = (
        f"用户提问：{question}\n\n"
        f"【站内历史价格统计】\n{trend_block}\n"
        f"{bench_block}\n"
        f"【检索到的站内情报证据（共 {len(items)} 条）】\n{evidence_text}"
    )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_msg},
    ]


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def stream_rag_answer(
    question: str,
    *,
    ip_hash: str,
    is_admin: bool = False,
) -> AsyncGenerator[str, None]:
    """Stream Hybrid RAG response via Server-Sent Events (meta -> delta* -> done)."""
    q = (question or "").strip()
    if len(q) < 2:
        yield _sse("error", {"error": "请输入至少 2 个字的问题"})
        return
    if len(q) > 200:
        q = q[:200]

    ecfg = get_embedding_config()
    if not ecfg.get("rag_enabled", True) and not is_admin:
        yield _sse("error", {"error": "管理员暂未开启 AI 行情问答功能"})
        return
    if not ecfg.get("rag_public", True) and not is_admin:
        yield _sse("error", {"error": "当前 AI 问答仅对登录后的管理员开放"})
        return

    lcfg = get_llm_config()
    base_url = (lcfg.get("api_base_url") or "").strip()
    api_key = (lcfg.get("api_key") or "").strip()
    model = (lcfg.get("model") or "").strip()
    is_local = any(h in base_url for h in ("127.0.0.1", "localhost", "0.0.0.0"))
    if not base_url or not model or (not api_key and not is_local):
        yield _sse("error", {"error": "后台尚未配置大语言模型接口，请先在 /admin 完成 LLM 配置"})
        return

    # Check cache first (doesn't burn rate limit or LLM quota)
    cache_key = re.sub(r"\s+", " ", q.lower())
    now = time.time()
    cached = _rag_cache.get(cache_key)
    if cached and now - cached[0] < _RAG_CACHE_TTL:
        c_data = cached[1]
        yield _sse("meta", c_data["meta"])
        yield _sse("delta", {"text": c_data["answer"]})
        yield _sse("done", {"cached": True, "latency_ms": 0})
        return

    rate_err = check_rag_rate_limit(ip_hash, is_admin=is_admin)
    if rate_err:
        yield _sse("error", {"error": rate_err})
        return

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=120.0) as client:
            plan = await plan_rag_query(client, q, base_url=base_url, api_key=api_key, model=model)
            ctx = await retrieve_rag_context(client, q, plan)

            sources_view = [
                {
                    "id": it["id"],
                    "title": (it.get("title") or "")[:68],
                    "price_text": it.get("price_text") or "",
                    "price_level": it.get("price_level") or "",
                    "device_type": it.get("device_type") or "",
                    "source_name": it.get("source_name") or "",
                    "date": datetime.fromtimestamp(int(it.get("published_ts") or 0), tz=_CN_TZ).strftime("%m-%d"),
                }
                for it in ctx["items"][:12]
            ]
            meta_payload = {
                "plan": plan,
                "retrieval_mode": ctx["retrieval_mode"],
                "trend": {
                    "total_priced": ctx["trend"].get("total_priced", 0),
                    "span_days": ctx["trend"].get("span_days", 0),
                    "min_price": ctx["trend"].get("min_price"),
                    "median_price": ctx["trend"].get("median_price"),
                    "max_price": ctx["trend"].get("max_price"),
                    "trend_label": ctx["trend"].get("trend_label", ""),
                },
                "sources": sources_view,
                "model": model,
            }
            yield _sse("meta", meta_payload)

            messages = _build_rag_messages(q, ctx)
            url = _endpoint_url(base_url)
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            payload: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": 0.3,
                "max_tokens": 1400,
                "stream": True,
            }
            if _is_qwen3_model(model):
                payload["chat_template_kwargs"] = {"enable_thinking": False}

            full_parts: list[str] = []
            async with client.stream("POST", url, headers=headers, json=payload, timeout=120.0) as resp:
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:220]
                    yield _sse("error", {"error": f"模型接口返回 HTTP {resp.status_code}: {err_body}"})
                    return

                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    chunk_str = line[5:].strip()
                    if chunk_str == "[DONE]":
                        break
                    try:
                        chunk_obj = json.loads(chunk_str)
                        choices = chunk_obj.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content") or ""
                        if piece:
                            full_parts.append(piece)
                            yield _sse("delta", {"text": piece})
                    except Exception:
                        continue

            full_answer = "".join(full_parts).strip()
            full_answer = re.sub(r"(?is)<think>.*?</think>", "", full_answer).strip()
            if full_answer:
                _rag_cache[cache_key] = (time.time(), {"meta": meta_payload, "answer": full_answer})
                # Keep cache bounded
                if len(_rag_cache) > 80:
                    oldest_k = min(_rag_cache.keys(), key=lambda k: _rag_cache[k][0])
                    _rag_cache.pop(oldest_k, None)

            ms = int((time.perf_counter() - t0) * 1000)
            yield _sse("done", {"cached": False, "latency_ms": ms})
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}" if str(exc) else f"{type(exc).__name__}: 问答服务连接超时"
        yield _sse("error", {"error": err})
