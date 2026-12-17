"""Multi-source real-time market price benchmark engine for 垃圾佬 bargain verification.

Combines 3 real price layers with 24h local SQLite caching:
1. 慢慢买历史好价搜索 (s.manmanbuy.com) — real JD/Tmall/PDD historical deal prices
2. Sov2ex V2EX 二手交易 API (sov2ex.com) — real community secondhand asking prices
3. Local SQLite 站内历史价库 — accumulated deals & secondhand posts on this instance
"""

import asyncio
import re
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from app.classifier import extract_price
from app.config import HTTP_HEADERS
from app.db import find_local_price_peers, get_cached_benchmark, get_proxy_config, save_cached_benchmark

PRICE_LEVELS = ("神价闭眼冲", "好价值得买", "行情平价", "偏贵不值")

# Accessory/noise words to exclude when benchmarking a main hardware item
_ACCESSORY_NOISE = ("保护壳", "保护套", "钢化膜", "贴膜", "防尘塞", "支架", "挂架", "底座", "电源线", "贴纸", "防尘网", "收纳包")


def _normalize_query(product_name: str) -> str:
    s = re.sub(r"\s+", " ", (product_name or "").strip().lower())
    return s[:48]


def _extract_core_tokens(product_name: str) -> list[str]:
    """Extract informative brand/model tokens for relevance matching."""
    raw = re.split(r"[\s/·\-+,，]+", (product_name or "").strip())
    tokens = []
    for t in raw:
        t = t.strip()
        if len(t) >= 2 and t.lower() not in ("路由器", "小主机", "电脑", "手机", "显卡", "硬盘", "固态", "内存", "主板", "电源", "耳机", "鼠标", "键盘", "显示器"):
            tokens.append(t)
    if not tokens:
        tokens = [t.strip() for t in raw if len(t.strip()) >= 2]
    return tokens[:3]


def _is_matching_candidate(title: str, query_name: str, core_tokens: list[str]) -> bool:
    t_low = (title or "").lower()
    q_low = (query_name or "").lower()
    # Reject cheap accessories unless user is actually searching for an accessory
    if not any(ak in q_low for ak in _ACCESSORY_NOISE):
        if any(ak in t_low for ak in _ACCESSORY_NOISE):
            return False
    if not core_tokens:
        return True
    # Prefer matching the alphanumeric model token (e.g. AX3000T, CZ880, 3070Ti, N100) if present
    model_tokens = [tok for tok in core_tokens if re.search(r"[A-Za-z]\d|\d[A-Za-z]", tok)]
    if model_tokens:
        return any(mt.lower() in t_low for mt in model_tokens)
    hits = sum(1 for tok in core_tokens if tok.lower() in t_low)
    return hits >= max(1, min(2, len(core_tokens)))


def _filter_outliers(samples: list[dict[str, Any]], anchor_price: Optional[float] = None) -> list[dict[str, Any]]:
    """Drop extreme price outliers (e.g. 9.9元 cable mixed into a 200元 router query)."""
    priced = [s for s in samples if s.get("price_cny") and s["price_cny"] > 0]
    if len(priced) <= 2:
        if anchor_price and anchor_price > 0:
            return [s for s in priced if 0.25 * anchor_price <= s["price_cny"] <= 3.5 * anchor_price]
        return priced
    med = statistics.median(s["price_cny"] for s in priced)
    # If anchor_price is wildly different from polluted median, check both
    ref = med
    if anchor_price and anchor_price > 0 and not (0.25 * med <= anchor_price <= 3.5 * med):
        near_anchor = [s for s in priced if 0.3 * anchor_price <= s["price_cny"] <= 3.0 * anchor_price]
        if near_anchor:
            return near_anchor
    return [s for s in priced if 0.35 * ref <= s["price_cny"] <= 2.8 * ref]


async def _query_manmanbuy_discounts(
    client: httpx.AsyncClient,
    product_name: str,
    core_tokens: list[str],
) -> list[dict[str, Any]]:
    url = f"https://s.manmanbuy.com/pc/search/result?c=discount&keyword={quote(product_name)}"
    try:
        r = await client.get(url, headers={**HTTP_HEADERS, "Referer": "https://s.manmanbuy.com/"}, timeout=10.0)
        if r.status_code != 200 or len(r.text) < 2000:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        cards = soup.select("div[class*='DiscountItemPC_itemInfo']")
        out: list[dict[str, Any]] = []
        for card in cards[:20]:
            title_a = card.select_one("a[class*='itemTitle'], h2 a, a")
            sub_el = card.select_one("div[class*='DiscountItemPC_itemSubTitle'], a[class*='itemSubTitle']")
            if not title_a:
                continue
            title = title_a.get_text(" ", strip=True)
            price_hint = sub_el.get_text(" ", strip=True) if sub_el else ""
            if not _is_matching_candidate(title, product_name, core_tokens):
                continue
            pt, pc = extract_price(title, price_hint=price_hint)
            if pc is None:
                continue
            href = title_a.get("href") or ""
            if href.startswith("//"):
                href = "https:" + href
            elif href.startswith("/"):
                href = "https://s.manmanbuy.com" + href
            out.append(
                {
                    "source": "慢慢买好价",
                    "kind": "retail",
                    "title": title[:80],
                    "price_text": pt,
                    "price_cny": pc,
                    "date": "",
                    "url": href,
                }
            )
            if len(out) >= 10:
                break
        return out
    except Exception:
        return []


async def _query_sov2ex_secondhand(
    client: httpx.AsyncClient,
    product_name: str,
    core_tokens: list[str],
) -> list[dict[str, Any]]:
    # Use concise model tokens for better Sov2ex recall
    search_q = " ".join(core_tokens[:2]) if core_tokens else product_name
    url = f"https://www.sov2ex.com/api/search?q={quote(search_q)}&node=all4all&size=8&sort=created"
    try:
        r = await client.get(url, headers=HTTP_HEADERS, timeout=10.0)
        if r.status_code != 200:
            return []
        hits = (r.json().get("hits")) or []
        out: list[dict[str, Any]] = []
        for h in hits:
            src = h.get("_source") or {}
            title = (src.get("title") or "").strip()
            body = (src.get("content") or "").strip()
            if not title or not _is_matching_candidate(title, product_name, core_tokens):
                continue
            pt, pc = extract_price(title, summary=body[:300])
            if pc is None:
                continue
            tid = src.get("id")
            created = str(src.get("created") or "")[:10]
            out.append(
                {
                    "source": "V2EX二手",
                    "kind": "secondhand",
                    "title": title[:80],
                    "price_text": pt,
                    "price_cny": pc,
                    "date": created,
                    "url": f"https://www.v2ex.com/t/{tid}" if tid else "",
                }
            )
            if len(out) >= 6:
                break
        return out
    except Exception:
        return []


def _query_local_peers(product_name: str, core_tokens: list[str], exclude_item_id: int) -> list[dict[str, Any]]:
    rows = find_local_price_peers(core_tokens or [product_name], exclude_id=exclude_item_id, limit=10)
    out: list[dict[str, Any]] = []
    for r in rows:
        if not _is_matching_candidate(r["title"], product_name, core_tokens):
            continue
        dt_str = datetime.fromtimestamp(int(r["published_ts"]), tz=timezone.utc).strftime("%Y-%m-%d")
        out.append(
            {
                "source": f"站内·{r['source_name']}",
                "kind": "secondhand" if r["category"] == "secondhand" else "retail",
                "title": r["title"][:80],
                "price_text": r["price_text"],
                "price_cny": float(r["price_cny"]),
                "date": dt_str,
                "url": f"/item/{r['id']}",
            }
        )
    return out


def _summarize_group(samples: list[dict[str, Any]]) -> dict[str, Any]:
    vals = sorted(s["price_cny"] for s in samples if s.get("price_cny"))
    if not vals:
        return {"count": 0, "min": None, "median": None, "max": None}
    return {
        "count": len(vals),
        "min": round(vals[0], 1),
        "median": round(statistics.median(vals), 1),
        "max": round(vals[-1], 1),
    }


def _fmt_cny(val: Optional[float]) -> str:
    if val is None:
        return ""
    return f"¥{int(val)}" if float(val).is_integer() else f"¥{val:.1f}".rstrip("0").rstrip(".")


def build_market_ref_summary(bench: dict[str, Any]) -> str:
    parts = []
    ret = bench.get("retail_stats") or {}
    sec = bench.get("secondhand_stats") or {}
    if ret.get("count"):
        if ret["min"] == ret["max"]:
            parts.append(f"电商好价约 {_fmt_cny(ret['median'])}")
        else:
            parts.append(f"电商好价 {_fmt_cny(ret['min'])}–{_fmt_cny(ret['max'])}（中位 {_fmt_cny(ret['median'])}）")
    if sec.get("count"):
        if sec["min"] == sec["max"]:
            parts.append(f"社区二手约 {_fmt_cny(sec['median'])}")
        else:
            parts.append(f"社区二手 {_fmt_cny(sec['min'])}–{_fmt_cny(sec['max'])}（中位 {_fmt_cny(sec['median'])}）")
    return " · ".join(parts)


def compute_rule_price_verdict(
    current_price_cny: float,
    bench: dict[str, Any],
    is_secondhand: bool = False,
) -> dict[str, Any]:
    """Deterministic grounded fallback verdict if LLM price judge isn't invoked."""
    ret = bench.get("retail_stats") or {}
    sec = bench.get("secondhand_stats") or {}
    ref_median = None
    ref_label = ""
    if is_secondhand and sec.get("median"):
        ref_median = sec["median"]
        ref_label = "二手行情中位价"
    elif ret.get("median"):
        ref_median = ret["median"]
        ref_label = "全网好价中位价"
    elif sec.get("median"):
        ref_median = sec["median"]
        ref_label = "二手行情中位价"

    market_ref = build_market_ref_summary(bench)
    if not ref_median or ref_median <= 0:
        return {
            "price_level": "",
            "market_ref": market_ref,
            "price_diff_pct": None,
            "price_advice": "",
        }

    diff_pct = round((current_price_cny - ref_median) * 100 / ref_median)
    if diff_pct <= -18:
        level = "神价闭眼冲"
        advice = f"比{ref_label}（{_fmt_cny(ref_median)}）低 {abs(diff_pct)}%，属于明显漏价，核实成色与渠道无坑可直接冲。"
    elif diff_pct <= -6:
        level = "好价值得买"
        advice = f"比{ref_label}（{_fmt_cny(ref_median)}）便宜 {abs(diff_pct)}%，价格有诚意，刚需可直接入手。"
    elif diff_pct <= 8:
        level = "行情平价"
        advice = f"接近{ref_label}（{_fmt_cny(ref_median)}，差幅 {diff_pct:+d}%），属于正常市场价，不急用可继续蹲更低价。"
    else:
        level = "偏贵不值"
        advice = f"高出{ref_label}（{_fmt_cny(ref_median)}）约 {diff_pct}%，性价比偏低，建议绕道或去闲鱼压价。"

    return {
        "price_level": level,
        "market_ref": market_ref,
        "price_diff_pct": diff_pct,
        "price_advice": advice,
    }


async def fetch_price_benchmark(
    product_name: str,
    *,
    current_price_cny: Optional[float] = None,
    exclude_item_id: int = 0,
) -> dict[str, Any]:
    """Fetch (or read 24h-cached) multi-source real price benchmark for a product."""
    clean_name = (product_name or "").strip()
    if len(clean_name) < 2:
        return {"query": "", "sample_count": 0, "samples": [], "retail_stats": {"count": 0}, "secondhand_stats": {"count": 0}}

    qkey = _normalize_query(clean_name)
    core_tokens = _extract_core_tokens(clean_name)

    cached = get_cached_benchmark(qkey, max_age_seconds=86400)
    if cached is not None:
        ext_retail = cached.get("ext_retail") or []
        ext_secondhand = cached.get("ext_secondhand") or []
    else:
        default_proxy = (get_proxy_config().get("default_proxy") or "").strip() or None
        direct_kwargs: dict[str, Any] = {"headers": HTTP_HEADERS, "follow_redirects": True, "timeout": 12.0, "trust_env": False}
        sov_kwargs = dict(direct_kwargs)
        if default_proxy:
            sov_kwargs["proxy"] = default_proxy

        async with httpx.AsyncClient(**direct_kwargs) as c_direct, httpx.AsyncClient(**sov_kwargs) as c_sov:
            ext_retail, ext_secondhand = await asyncio.gather(
                _query_manmanbuy_discounts(c_direct, clean_name, core_tokens),
                _query_sov2ex_secondhand(c_sov, clean_name, core_tokens),
            )
            model_tokens = [tok for tok in core_tokens if re.search(r"[A-Za-z]\d|\d[A-Za-z]", tok)]
            if model_tokens and (not ext_retail or not ext_secondhand):
                mt = model_tokens[0]
                if mt.lower() != clean_name.lower():
                    f_ret, f_sec = await asyncio.gather(
                        _query_manmanbuy_discounts(c_direct, mt, [mt]) if not ext_retail else asyncio.sleep(0, result=[]),
                        _query_sov2ex_secondhand(c_sov, mt, [mt]) if not ext_secondhand else asyncio.sleep(0, result=[]),
                    )
                    if not ext_retail:
                        ext_retail = f_ret
                    if not ext_secondhand:
                        ext_secondhand = f_sec
        save_cached_benchmark(
            qkey,
            clean_name,
            {"ext_retail": ext_retail, "ext_secondhand": ext_secondhand, "fetched_ts": int(time.time())},
        )

    local_peers = _query_local_peers(clean_name, core_tokens, exclude_item_id=exclude_item_id)
    all_retail = _filter_outliers(
        [*ext_retail, *(p for p in local_peers if p["kind"] == "retail")],
        anchor_price=current_price_cny,
    )
    all_secondhand = _filter_outliers(
        [*ext_secondhand, *(p for p in local_peers if p["kind"] == "secondhand")],
        anchor_price=current_price_cny,
    )

    # Deduplicate evidence samples by (source, price_cny, title[:20])
    seen: set[tuple] = set()
    evidence: list[dict[str, Any]] = []
    for s in [*all_retail[:4], *all_secondhand[:4]]:
        k = (s["source"], s["price_cny"], s["title"][:18])
        if k not in seen:
            seen.add(k)
            evidence.append(s)

    bench = {
        "query": clean_name,
        "sample_count": len(all_retail) + len(all_secondhand),
        "retail_stats": _summarize_group(all_retail),
        "secondhand_stats": _summarize_group(all_secondhand),
        "samples": evidence[:6],
    }
    bench["market_ref"] = build_market_ref_summary(bench)
    return bench
