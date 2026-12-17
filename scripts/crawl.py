#!/usr/bin/env python3
"""Standalone CLI runner for crawling all configured 垃圾佬 hardware deal sources."""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.crawlers import crawl_all_sources  # noqa: E402
from app.db import get_stats, init_db  # noqa: E402


async def main() -> None:
    init_db()
    sources = sys.argv[1:] if len(sys.argv) > 1 else None
    print("开始采集垃圾佬信源...")
    results = await crawl_all_sources(sources)
    total_fetched = 0
    total_saved = 0
    for r in results:
        total_fetched += r["fetched"]
        total_saved += r["saved"]
        err = f" | err={r['error']}" if r.get("error") else ""
        print(
            f"  [{r['status'].upper():5s}] {r['source_id']:16s} "
            f"HTTP {r['http_code']:3d} | {r['latency_ms']:4d}ms | "
            f"清洗命中 {r['fetched']:3d} | 新增入库 {r['saved']:3d}{err}"
        )
    stats = get_stats()
    print(f"\n采集完成：本次命中 {total_fetched} 条，新增入库 {total_saved} 条，库内总计 {stats['total']} 条（≤¥100 白菜 {stats['under_100']} 条）")
    print("分类统计：", stats["category_counts"])


if __name__ == "__main__":
    asyncio.run(main())
