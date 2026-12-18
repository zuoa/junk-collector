"""Zero-loss automatic & CLI migration from legacy SQLite (binlog.db) to PostgreSQL (pgvector).

Preserves exact item IDs, comments, votes, credentials/cookies, proxy config, LLM config,
and price benchmarks, then resets PostgreSQL SERIAL sequences cleanly.
"""

import sqlite3
from pathlib import Path
from typing import Any

from app.config import DB_PATH, IS_POSTGRES
from app.db import get_conn, init_db


_ITEM_COLS = [
    "id", "url_hash", "title", "url", "source_id", "source_name", "category",
    "price_text", "price_cny", "mall", "summary", "content", "content_fetched",
    "tags_json", "image_url", "images_json", "device_type", "author", "replies",
    "junk_score", "published_ts", "fetched_ts", "llm_status", "llm_analyzed_ts",
    "deal_type", "hardware_json", "ai_summary", "ai_verdict", "price_note",
    "worth_stars", "llm_model", "llm_error", "worth_up", "worth_down",
    "comment_count", "product_name", "is_valid", "invalid_reason",
    "price_level", "market_ref", "price_diff_pct", "price_advice", "benchmark_json",
]


def _sqlite_tables(sconn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in sconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _sqlite_cols(sconn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in sconn.execute(f"PRAGMA table_info({table})").fetchall()}


def migrate_sqlite_to_postgres(sqlite_path: Path = DB_PATH, *, force: bool = False) -> dict[str, Any]:
    if not IS_POSTGRES:
        return {"skipped": True, "reason": "DATABASE_URL is not PostgreSQL"}
    if not sqlite_path.exists() or sqlite_path.stat().st_size == 0:
        return {"skipped": True, "reason": f"SQLite file not found: {sqlite_path}"}

    init_db()

    with get_conn() as pg:
        pg_items = pg.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        if pg_items > 0 and not force:
            return {"skipped": True, "reason": f"PostgreSQL already has {pg_items} items"}

    sconn = sqlite3.connect(str(sqlite_path))
    sconn.row_factory = sqlite3.Row
    stats: dict[str, int] = {}

    try:
        tables = _sqlite_tables(sconn)

        with get_conn() as pg:
            # 1. items
            if "items" in tables:
                scols = _sqlite_cols(sconn, "items")
                cols = [c for c in _ITEM_COLS if c in scols]
                col_list = ", ".join(cols)
                ph = ", ".join(["%s"] * len(cols))
                rows = sconn.execute(f"SELECT {col_list} FROM items ORDER BY id ASC").fetchall()
                cnt = 0
                for r in rows:
                    pg.execute(
                        f"INSERT INTO items ({col_list}) VALUES ({ph}) ON CONFLICT (url_hash) DO NOTHING",
                        [r[c] for c in cols],
                        raw=True,
                    )
                    cnt += 1
                stats["items"] = cnt
                pg.execute(
                    "SELECT setval(pg_get_serial_sequence('items', 'id'), COALESCE((SELECT MAX(id) FROM items), 1), true)",
                    raw=True,
                )

            # 2. source_runs
            if "source_runs" in tables:
                rows = sconn.execute(
                    "SELECT source_id, status, http_code, latency_ms, fetched_count, saved_count, error_msg, last_run_ts FROM source_runs"
                ).fetchall()
                for r in rows:
                    pg.execute(
                        """
                        INSERT INTO source_runs (source_id, status, http_code, latency_ms, fetched_count, saved_count, error_msg, last_run_ts)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (source_id) DO NOTHING
                        """,
                        tuple(r),
                        raw=True,
                    )
                stats["source_runs"] = len(rows)

            # 3. source_credentials (cookies & UAs)
            if "source_credentials" in tables:
                rows = sconn.execute(
                    "SELECT source_id, cookie, user_agent, extra_json, updated_ts FROM source_credentials"
                ).fetchall()
                for r in rows:
                    pg.execute(
                        """
                        INSERT INTO source_credentials (source_id, cookie, user_agent, extra_json, updated_ts)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (source_id) DO NOTHING
                        """,
                        tuple(r),
                        raw=True,
                    )
                stats["source_credentials"] = len(rows)

            # 4. app_settings (LLM config, proxy config, etc.)
            if "app_settings" in tables:
                rows = sconn.execute("SELECT key, value_json, updated_ts FROM app_settings").fetchall()
                for r in rows:
                    pg.execute(
                        """
                        INSERT INTO app_settings (key, value_json, updated_ts)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (key) DO NOTHING
                        """,
                        tuple(r),
                        raw=True,
                    )
                stats["app_settings"] = len(rows)

            # 5. price_benchmarks
            if "price_benchmarks" in tables:
                rows = sconn.execute(
                    "SELECT query_key, query_display, data_json, updated_ts FROM price_benchmarks"
                ).fetchall()
                for r in rows:
                    pg.execute(
                        """
                        INSERT INTO price_benchmarks (query_key, query_display, data_json, updated_ts)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (query_key) DO NOTHING
                        """,
                        tuple(r),
                        raw=True,
                    )
                stats["price_benchmarks"] = len(rows)

            # 6. item_votes
            if "item_votes" in tables:
                rows = sconn.execute("SELECT item_id, voter_key, vote, updated_ts FROM item_votes").fetchall()
                for r in rows:
                    pg.execute(
                        """
                        INSERT INTO item_votes (item_id, voter_key, vote, updated_ts)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (item_id, voter_key) DO NOTHING
                        """,
                        tuple(r),
                        raw=True,
                    )
                stats["item_votes"] = len(rows)

            # 7. item_comments
            if "item_comments" in tables:
                rows = sconn.execute(
                    "SELECT id, item_id, nickname, stance, body, ip_hash, created_ts FROM item_comments ORDER BY id ASC"
                ).fetchall()
                for r in rows:
                    pg.execute(
                        """
                        INSERT INTO item_comments (id, item_id, nickname, stance, body, ip_hash, created_ts)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        tuple(r),
                        raw=True,
                    )
                stats["item_comments"] = len(rows)
                pg.execute(
                    "SELECT setval(pg_get_serial_sequence('item_comments', 'id'), COALESCE((SELECT MAX(id) FROM item_comments), 1), true)",
                    raw=True,
                )
    finally:
        sconn.close()

    return {"migrated": True, "counts": stats}


if __name__ == "__main__":
    import json

    res = migrate_sqlite_to_postgres(force=False)
    print(json.dumps(res, ensure_ascii=False, indent=2))
