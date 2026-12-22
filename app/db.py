import hashlib
import json
import math
import re
import sqlite3
import statistics
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlparse, urlunparse

from app.config import DATABASE_URL, DB_PATH, IS_POSTGRES

_CN_TZ = timezone(timedelta(hours=8))
_pg_pool = None
_TWO_ARG_MAX_RE = re.compile(r"\bMAX\s*\(\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*,", re.I)


class _DualRow(dict):
    """Dict row that also supports positional indexing (row[0]) like sqlite3.Row."""

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def _adapt_pg_sql(sql: str) -> str:
    """Translate SQLite-style placeholders and 2-arg MAX(a,b) to PostgreSQL syntax."""
    s = sql.replace("%", "%%").replace("?", "%s")
    s = _TWO_ARG_MAX_RE.sub(r"GREATEST(\1,", s)
    s = re.sub(r"\bLIKE\b", "ILIKE", s)
    return s


class _PGCursorWrapper:
    def __init__(self, cur: Any):
        self._cur = cur

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def fetchone(self) -> Optional[_DualRow]:
        r = self._cur.fetchone()
        return _DualRow(r) if r is not None else None

    def fetchall(self) -> list[_DualRow]:
        return [_DualRow(r) for r in self._cur.fetchall()]


class _PGConnWrapper:
    def __init__(self, conn: Any):
        self._conn = conn

    def execute(self, sql: str, params: Any = None, *, raw: bool = False) -> _PGCursorWrapper:
        cur = self._conn.cursor()
        q = sql if raw else _adapt_pg_sql(sql)
        if params is None:
            cur.execute(q)
        else:
            cur.execute(q, tuple(params) if isinstance(params, list) else params)
        return _PGCursorWrapper(cur)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()


def _get_pg_pool():
    global _pg_pool
    if _pg_pool is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        _pg_pool = ConnectionPool(
            conninfo=DATABASE_URL,
            min_size=1,
            max_size=12,
            kwargs={"row_factory": dict_row},
        )
    return _pg_pool


def canonical_url(url: str) -> str:
    """Normalize URL for stable deduplication."""
    u = (url or "").strip()
    if not u:
        return ""
    parsed = urlparse(u)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    # Drop tracking fragments, keep query only for forum/search endpoints that need it
    query = parsed.query if any(k in parsed.query for k in ("id=", "tid=", "p=", "node=", "threads/")) else ""
    return urlunparse((scheme, netloc, path, "", query, ""))


def url_hash(url: str) -> str:
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()


@contextmanager
def get_conn():
    if IS_POSTGRES:
        pool = _get_pg_pool()
        with pool.connection() as raw_conn:
            w = _PGConnWrapper(raw_conn)
            try:
                yield w
                w.commit()
            except Exception:
                w.rollback()
                raise
    else:
        conn = sqlite3.connect(DB_PATH, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _init_postgres_db() -> None:
    with get_conn() as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector;", raw=True)
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;", raw=True)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                id SERIAL PRIMARY KEY,
                url_hash TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_name TEXT NOT NULL,
                category TEXT NOT NULL,
                price_text TEXT DEFAULT '',
                price_cny DOUBLE PRECISION,
                mall TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                content TEXT DEFAULT '',
                content_fetched INTEGER DEFAULT 0,
                tags_json TEXT DEFAULT '[]',
                image_url TEXT DEFAULT '',
                images_json TEXT DEFAULT '[]',
                device_type TEXT DEFAULT '',
                author TEXT DEFAULT '',
                replies INTEGER DEFAULT 0,
                junk_score INTEGER DEFAULT 50,
                published_ts BIGINT NOT NULL,
                fetched_ts BIGINT NOT NULL,
                llm_status TEXT DEFAULT 'pending',
                llm_analyzed_ts BIGINT DEFAULT 0,
                deal_type TEXT DEFAULT '',
                hardware_json TEXT DEFAULT '[]',
                ai_summary TEXT DEFAULT '',
                ai_verdict TEXT DEFAULT '',
                price_note TEXT DEFAULT '',
                worth_stars INTEGER DEFAULT 0,
                llm_model TEXT DEFAULT '',
                llm_error TEXT DEFAULT '',
                worth_up INTEGER DEFAULT 0,
                worth_down INTEGER DEFAULT 0,
                comment_count INTEGER DEFAULT 0,
                product_name TEXT DEFAULT '',
                is_valid INTEGER DEFAULT 1,
                invalid_reason TEXT DEFAULT '',
                price_level TEXT DEFAULT '',
                market_ref TEXT DEFAULT '',
                price_diff_pct INTEGER,
                price_advice TEXT DEFAULT '',
                benchmark_json TEXT DEFAULT '{}',
                embedding vector,
                embedding_dim INTEGER DEFAULT 0,
                embedding_model TEXT DEFAULT '',
                embedded_ts BIGINT DEFAULT 0
            );
            """,
            raw=True,
        )

        # Forward-safe column checks for existing PG instances
        pg_migrations = [
            ("images_json", "TEXT DEFAULT '[]'"),
            ("device_type", "TEXT DEFAULT ''"),
            ("embedding", "vector"),
            ("embedding_dim", "INTEGER DEFAULT 0"),
            ("embedding_model", "TEXT DEFAULT ''"),
            ("embedded_ts", "BIGINT DEFAULT 0"),
        ]
        for col_name, col_def in pg_migrations:
            conn.execute(f"ALTER TABLE items ADD COLUMN IF NOT EXISTS {col_name} {col_def};", raw=True)

        for idx_sql in (
            "CREATE INDEX IF NOT EXISTS idx_items_pub ON items(published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_cat_pub ON items(category, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_src_pub ON items(source_id, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_price ON items(price_cny);",
            "CREATE INDEX IF NOT EXISTS idx_items_score ON items(junk_score DESC, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_llm_status ON items(llm_status, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_deal_type ON items(deal_type, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_device_type ON items(device_type, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_content_fetched ON items(content_fetched, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_valid_pub ON items(is_valid, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_price_level ON items(price_level, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_emb_dim ON items(embedding_dim, published_ts DESC);",
            "CREATE INDEX IF NOT EXISTS idx_items_title_trgm ON items USING gin (title gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS idx_items_pname_trgm ON items USING gin (product_name gin_trgm_ops);",
            "CREATE INDEX IF NOT EXISTS idx_items_aisum_trgm ON items USING gin (ai_summary gin_trgm_ops);",
        ):
            conn.execute(idx_sql, raw=True)

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_runs (
                source_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                http_code INTEGER DEFAULT 0,
                latency_ms INTEGER DEFAULT 0,
                fetched_count INTEGER DEFAULT 0,
                saved_count INTEGER DEFAULT 0,
                error_msg TEXT DEFAULT '',
                last_run_ts BIGINT NOT NULL
            );
            """,
            raw=True,
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_credentials (
                source_id TEXT PRIMARY KEY,
                cookie TEXT DEFAULT '',
                user_agent TEXT DEFAULT '',
                extra_json TEXT DEFAULT '{}',
                updated_ts BIGINT NOT NULL
            );
            """,
            raw=True,
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_ts BIGINT NOT NULL
            );
            """,
            raw=True,
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS price_benchmarks (
                query_key TEXT PRIMARY KEY,
                query_display TEXT DEFAULT '',
                data_json TEXT NOT NULL,
                updated_ts BIGINT NOT NULL
            );
            """,
            raw=True,
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS item_votes (
                item_id INTEGER NOT NULL,
                voter_key TEXT NOT NULL,
                vote INTEGER NOT NULL CHECK(vote IN (1, -1)),
                updated_ts BIGINT NOT NULL,
                PRIMARY KEY (item_id, voter_key)
            );
            """,
            raw=True,
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS item_comments (
                id SERIAL PRIMARY KEY,
                item_id INTEGER NOT NULL,
                nickname TEXT NOT NULL,
                stance TEXT DEFAULT '',
                body TEXT NOT NULL,
                ip_hash TEXT DEFAULT '',
                created_ts BIGINT NOT NULL
            );
            """,
            raw=True,
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_comments_item ON item_comments(item_id, created_ts DESC);", raw=True)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS price_snapshots (
                snap_date TEXT NOT NULL,
                device_type TEXT NOT NULL,
                sample_count INTEGER DEFAULT 0,
                min_price DOUBLE PRECISION,
                median_price DOUBLE PRECISION,
                avg_price DOUBLE PRECISION,
                max_price DOUBLE PRECISION,
                updated_ts BIGINT NOT NULL,
                PRIMARY KEY (snap_date, device_type)
            );
            """,
            raw=True,
        )


def init_db() -> None:
    if IS_POSTGRES:
        _init_postgres_db()
        return
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url_hash TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_name TEXT NOT NULL,
                category TEXT NOT NULL,
                price_text TEXT DEFAULT '',
                price_cny REAL,
                mall TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                tags_json TEXT DEFAULT '[]',
                image_url TEXT DEFAULT '',
                author TEXT DEFAULT '',
                replies INTEGER DEFAULT 0,
                junk_score INTEGER DEFAULT 50,
                published_ts INTEGER NOT NULL,
                fetched_ts INTEGER NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_pub ON items(published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_cat_pub ON items(category, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_src_pub ON items(source_id, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_price ON items(price_cny);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_score ON items(junk_score DESC, published_ts DESC);")

        # FTS5 full-text index (unicode61 works smoothly for mixed CJK/ASCII tokens, combined with LIKE fallback for short Chinese substrings)
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
                title,
                summary,
                tags_text,
                mall,
                content='items',
                content_rowid='id',
                tokenize='unicode61'
            );
            """
        )

        # Source telemetry table
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_runs (
                source_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                http_code INTEGER DEFAULT 0,
                latency_ms INTEGER DEFAULT 0,
                fetched_count INTEGER DEFAULT 0,
                saved_count INTEGER DEFAULT 0,
                error_msg TEXT DEFAULT '',
                last_run_ts INTEGER NOT NULL
            );
            """
        )

        # Local user-supplied credentials/cookies per source (stored locally only)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_credentials (
                source_id TEXT PRIMARY KEY,
                cookie TEXT DEFAULT '',
                user_agent TEXT DEFAULT '',
                extra_json TEXT DEFAULT '{}',
                updated_ts INTEGER NOT NULL
            );
            """
        )

        # Generic app settings (e.g. LLM provider config, stored locally only)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_ts INTEGER NOT NULL
            );
            """
        )

        # Non-destructive column migrations for full content & LLM structured analysis
        existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(items)").fetchall()}
        migrations = [
            ("content", "TEXT DEFAULT ''"),
            ("content_fetched", "INTEGER DEFAULT 0"),
            ("llm_status", "TEXT DEFAULT 'pending'"),
            ("llm_analyzed_ts", "INTEGER DEFAULT 0"),
            ("deal_type", "TEXT DEFAULT ''"),
            ("hardware_json", "TEXT DEFAULT '[]'"),
            ("ai_summary", "TEXT DEFAULT ''"),
            ("ai_verdict", "TEXT DEFAULT ''"),
            ("price_note", "TEXT DEFAULT ''"),
            ("worth_stars", "INTEGER DEFAULT 0"),
            ("llm_model", "TEXT DEFAULT ''"),
            ("llm_error", "TEXT DEFAULT ''"),
            ("worth_up", "INTEGER DEFAULT 0"),
            ("worth_down", "INTEGER DEFAULT 0"),
            ("comment_count", "INTEGER DEFAULT 0"),
            ("product_name", "TEXT DEFAULT ''"),
            ("is_valid", "INTEGER DEFAULT 1"),
            ("invalid_reason", "TEXT DEFAULT ''"),
            ("price_level", "TEXT DEFAULT ''"),
            ("market_ref", "TEXT DEFAULT ''"),
            ("price_diff_pct", "INTEGER"),
            ("price_advice", "TEXT DEFAULT ''"),
            ("benchmark_json", "TEXT DEFAULT '{}'"),
            ("images_json", "TEXT DEFAULT '[]'"),
            ("device_type", "TEXT DEFAULT ''"),
            ("embedding_json", "TEXT DEFAULT ''"),
            ("embedding_dim", "INTEGER DEFAULT 0"),
            ("embedding_model", "TEXT DEFAULT ''"),
            ("embedded_ts", "INTEGER DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE items ADD COLUMN {col_name} {col_def};")

        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_llm_status ON items(llm_status, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_deal_type ON items(deal_type, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_device_type ON items(device_type, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_content_fetched ON items(content_fetched, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_valid_pub ON items(is_valid, published_ts DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_price_level ON items(price_level, published_ts DESC);")

        # 24h cached market price benchmarks keyed by normalized product name
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS price_benchmarks (
                query_key TEXT PRIMARY KEY,
                query_display TEXT DEFAULT '',
                data_json TEXT NOT NULL,
                updated_ts INTEGER NOT NULL
            );
            """
        )

        # Community votes ("值" = 1 / "不值" = -1) with per-visitor uniqueness
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS item_votes (
                item_id INTEGER NOT NULL,
                voter_key TEXT NOT NULL,
                vote INTEGER NOT NULL CHECK(vote IN (1, -1)),
                updated_ts INTEGER NOT NULL,
                PRIMARY KEY (item_id, voter_key)
            );
            """
        )

        # Community comments per item
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS item_comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL,
                nickname TEXT NOT NULL,
                stance TEXT DEFAULT '',
                body TEXT NOT NULL,
                ip_hash TEXT DEFAULT '',
                created_ts INTEGER NOT NULL
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_comments_item ON item_comments(item_id, created_ts DESC);")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS price_snapshots (
                snap_date TEXT NOT NULL,
                device_type TEXT NOT NULL,
                sample_count INTEGER DEFAULT 0,
                min_price REAL,
                median_price REAL,
                avg_price REAL,
                max_price REAL,
                updated_ts INTEGER NOT NULL,
                PRIMARY KEY (snap_date, device_type)
            );
            """
        )


def _merge_images(existing_json: str, new_imgs: Optional[list[str]], fallback_url: str = "", limit: int = 12) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    try:
        prev = json.loads(existing_json or "[]")
        if not isinstance(prev, list):
            prev = []
    except Exception:
        prev = []
    for raw in [*(prev or []), *(new_imgs or []), fallback_url]:
        u = str(raw or "").strip()
        if not u:
            continue
        if u.startswith("//"):
            u = "https:" + u
        if not u.startswith(("http://", "https://")):
            continue
        if u not in seen:
            seen.add(u)
            out.append(u)
        if len(out) >= limit:
            break
    return out


def upsert_items(rows: list[dict[str, Any]]) -> int:
    """Insert or update crawled items and keep FTS5 synchronized. Returns newly inserted count."""
    if not rows:
        return 0
    inserted = 0
    now = int(time.time())
    with get_conn() as conn:
        for item in rows:
            uh = url_hash(item["url"])
            tags_list = item.get("tags") or []
            tags_json = json.dumps(tags_list, ensure_ascii=False)
            tags_text = " ".join(tags_list)
            pub_ts = int(item.get("published_ts") or now)
            # Clamp unreasonable future timestamps
            if pub_ts > now + 3600:
                pub_ts = now

            existing = conn.execute(
                "SELECT id, replies, price_text, content, content_fetched, image_url, COALESCE(images_json, '[]') AS images_json, COALESCE(device_type, '') AS device_type FROM items WHERE url_hash = ?",
                (uh,),
            ).fetchone()
            item_content = (item.get("content") or "")[:16000]
            item_content_fetched = 1 if item.get("content_fetched") else 0
            incoming_imgs = _merge_images("[]", item.get("images"), item.get("image_url") or "")
            primary_img = (item.get("image_url") or "").strip() or (incoming_imgs[0] if incoming_imgs else "")
            item_dtype = (item.get("device_type") or "").strip()[:24]
            if existing:
                merged_imgs = _merge_images(existing["images_json"], incoming_imgs, existing["image_url"] or primary_img)
                merged_primary = existing["image_url"] or primary_img or (merged_imgs[0] if merged_imgs else "")
                merged_dtype = existing["device_type"] or item_dtype
                # Refresh dynamic fields; backfill content & multi-images if newly available
                conn.execute(
                    """
                    UPDATE items
                    SET replies = MAX(replies, ?),
                        price_text = CASE WHEN price_text = '' THEN ? ELSE price_text END,
                        price_cny = COALESCE(price_cny, ?),
                        junk_score = MAX(junk_score, ?),
                        content = CASE WHEN LENGTH(COALESCE(content, '')) < LENGTH(?) THEN ? ELSE content END,
                        content_fetched = CASE WHEN content_fetched = 0 AND ? = 1 THEN 1 ELSE content_fetched END,
                        image_url = ?,
                        images_json = ?,
                        device_type = ?,
                        fetched_ts = ?
                    WHERE id = ?
                    """,
                    (
                        int(item.get("replies") or 0),
                        item.get("price_text") or "",
                        item.get("price_cny"),
                        int(item.get("junk_score") or 50),
                        item_content,
                        item_content,
                        item_content_fetched,
                        merged_primary,
                        json.dumps(merged_imgs, ensure_ascii=False),
                        merged_dtype,
                        now,
                        existing["id"],
                    ),
                )
            else:
                insert_sql = """
                    INSERT INTO items (
                        url_hash, title, url, source_id, source_name, category,
                        price_text, price_cny, mall, summary, content, content_fetched,
                        tags_json, image_url, images_json, device_type, author, replies, junk_score, published_ts, fetched_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """
                insert_params = (
                    uh,
                    item["title"].strip(),
                    item["url"].strip(),
                    item["source_id"],
                    item["source_name"],
                    item["category"],
                    item.get("price_text") or "",
                    item.get("price_cny"),
                    item.get("mall") or "",
                    (item.get("summary") or "")[:360],
                    item_content,
                    item_content_fetched,
                    tags_json,
                    primary_img,
                    json.dumps(incoming_imgs, ensure_ascii=False),
                    item_dtype,
                    item.get("author") or "",
                    int(item.get("replies") or 0),
                    int(item.get("junk_score") or 50),
                    pub_ts,
                    now,
                )
                if IS_POSTGRES:
                    conn.execute(insert_sql + " RETURNING id", insert_params).fetchone()
                else:
                    cur = conn.execute(insert_sql, insert_params)
                    row_id = cur.lastrowid
                    conn.execute(
                        "INSERT INTO items_fts(rowid, title, summary, tags_text, mall) VALUES (?, ?, ?, ?, ?)",
                        (
                            row_id,
                            item["title"].strip(),
                            (item.get("summary") or "")[:360],
                            tags_text,
                            item.get("mall") or "",
                        ),
                    )
                inserted += 1

        # Permanent history retention: NEVER prune or delete historical items!
    return inserted


def record_source_run(
    source_id: str,
    status: str,
    http_code: int,
    latency_ms: int,
    fetched_count: int,
    saved_count: int,
    error_msg: str = "",
) -> None:
    now = int(time.time())
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO source_runs (
                source_id, status, http_code, latency_ms,
                fetched_count, saved_count, error_msg, last_run_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                status=excluded.status,
                http_code=excluded.http_code,
                latency_ms=excluded.latency_ms,
                fetched_count=excluded.fetched_count,
                saved_count=excluded.saved_count,
                error_msg=excluded.error_msg,
                last_run_ts=excluded.last_run_ts
            """,
            (source_id, status, http_code, latency_ms, fetched_count, saved_count, error_msg[:200], now),
        )


def _format_row(row: sqlite3.Row, include_content: bool = False) -> dict[str, Any]:
    d = dict(row)
    try:
        d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
    except Exception:
        d["tags"] = []
    try:
        d["hardware"] = json.loads(d.pop("hardware_json", "[]") or "[]")
    except Exception:
        d["hardware"] = []
    if "benchmark_json" in d:
        try:
            d["benchmark"] = json.loads(d.pop("benchmark_json", "{}") or "{}")
        except Exception:
            d["benchmark"] = {}
    if "images_json" in d:
        d["images"] = _merge_images(d.pop("images_json", "[]") or "[]", [], d.get("image_url") or "")
    elif d.get("image_url"):
        d["images"] = [d["image_url"]]
    else:
        d["images"] = []
    if not include_content:
        d.pop("content", None)
    return d


def backfill_missing_device_types() -> int:
    """Fast startup backfill classifying existing items that have no device_type yet."""
    from app.classifier import classify_device_type

    updated = 0
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, title, product_name, hardware_json, summary FROM items WHERE COALESCE(device_type, '') = ''"
        ).fetchall()
        for r in rows:
            try:
                hw = json.loads(r["hardware_json"] or "[]")
            except Exception:
                hw = []
            dtype = classify_device_type(
                r["title"] or "",
                product_name=r["product_name"] or "",
                hardware=hw,
                summary=r["summary"] or "",
            )
            if dtype:
                conn.execute("UPDATE items SET device_type = ? WHERE id = ?", (dtype, r["id"]))
                updated += 1
    return updated


def query_items(
    category: str = "all",
    source_id: str = "",
    deal_type: str = "",
    device_type: str = "",
    q: str = "",
    max_price: Optional[float] = None,
    has_price_only: bool = False,
    ai_only: bool = False,
    worth_buy_only: bool = False,
    include_invalid: bool = False,
    include_unreviewed: bool = False,
    sort: str = "latest",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    where = []
    params: list[Any] = []

    if not include_invalid:
        where.append("COALESCE(is_valid, 1) = 1")

    if not include_unreviewed:
        req_review, min_stars = get_public_review_gate()
        if req_review:
            where.append("llm_status = 'done'")
            where.append("COALESCE(worth_stars, 0) >= ?")
            params.append(min_stars)

    if category and category != "all":
        where.append("category = ?")
        params.append(category)

    if source_id:
        where.append("source_id = ?")
        params.append(source_id)

    if deal_type:
        where.append("deal_type = ?")
        params.append(deal_type)

    if device_type:
        dtypes = [d.strip() for d in device_type.split(",") if d.strip()]
        if len(dtypes) == 1:
            where.append("device_type = ?")
            params.append(dtypes[0])
        elif len(dtypes) > 1:
            ph = ",".join("?" for _ in dtypes)
            where.append(f"device_type IN ({ph})")
            params.extend(dtypes)

    if ai_only:
        where.append("llm_status = 'done'")

    if worth_buy_only:
        where.append("price_level IN ('神价闭眼冲', '好价值得买')")

    if max_price is not None and max_price > 0:
        where.append("price_cny IS NOT NULL AND price_cny <= ?")
        params.append(max_price)
    elif has_price_only:
        where.append("price_cny IS NOT NULL")

    q_clean = (q or "").strip()
    if q_clean:
        tokens = [t for t in q_clean.split() if t][:5]
        for tok in tokens:
            like = f"%{tok}%"
            where.append(
                "(title LIKE ? OR summary LIKE ? OR content LIKE ? OR tags_json LIKE ? "
                "OR hardware_json LIKE ? OR product_name LIKE ? OR ai_summary LIKE ? OR deal_type LIKE ? OR device_type LIKE ? OR mall LIKE ? OR source_name LIKE ?)"
            )
            params.extend([like] * 11)

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    if sort == "score":
        order_sql = "ORDER BY junk_score DESC, worth_stars DESC, published_ts DESC"
    elif sort == "price_asc":
        order_sql = "ORDER BY CASE WHEN price_cny IS NULL THEN 1 ELSE 0 END, price_cny ASC, published_ts DESC"
    else:
        order_sql = "ORDER BY published_ts DESC, id DESC"

    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM items {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT id, url_hash, title, url, source_id, source_name, category,
                   price_text, price_cny, price_note, mall, summary, tags_json,
                   hardware_json, product_name, deal_type, COALESCE(device_type, '') AS device_type,
                   ai_summary, ai_verdict, worth_stars,
                   COALESCE(price_level, '') AS price_level,
                   COALESCE(market_ref, '') AS market_ref,
                   price_diff_pct,
                   COALESCE(price_advice, '') AS price_advice,
                   llm_status, llm_model,
                   COALESCE(worth_up, 0) AS worth_up,
                   COALESCE(worth_down, 0) AS worth_down,
                   COALESCE(comment_count, 0) AS comment_count,
                   CASE WHEN LENGTH(COALESCE(content, '')) > 20 THEN 1 ELSE 0 END AS has_content,
                   image_url, author, replies, junk_score, published_ts, fetched_ts
            FROM items
            {where_sql}
            {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [_format_row(r, include_content=False) for r in rows],
    }


def get_item_by_id(item_id: int) -> Optional[dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, url_hash, title, url, source_id, source_name, category,
                   price_text, price_cny, price_note, mall, summary, content, content_fetched,
                   tags_json, hardware_json, product_name, deal_type, COALESCE(device_type, '') AS device_type,
                   ai_summary, ai_verdict, worth_stars,
                   COALESCE(price_level, '') AS price_level,
                   COALESCE(market_ref, '') AS market_ref,
                   price_diff_pct,
                   COALESCE(price_advice, '') AS price_advice,
                   COALESCE(benchmark_json, '{}') AS benchmark_json,
                   llm_status, llm_model, llm_analyzed_ts,
                   COALESCE(is_valid, 1) AS is_valid,
                   COALESCE(invalid_reason, '') AS invalid_reason,
                   COALESCE(worth_up, 0) AS worth_up,
                   COALESCE(worth_down, 0) AS worth_down,
                   COALESCE(comment_count, 0) AS comment_count,
                   image_url, COALESCE(images_json, '[]') AS images_json,
                   author, replies, junk_score, published_ts, fetched_ts
            FROM items
            WHERE id = ?
            """,
            (item_id,),
        ).fetchone()
    if not row:
        return None
    d = _format_row(row, include_content=True)
    d["has_content"] = bool(len(d.get("content") or "") > 20)
    return d


def get_related_items(category: str, exclude_id: int, limit: int = 6) -> list[dict[str, Any]]:
    req_review, min_stars = get_public_review_gate()
    extra_sql = "AND llm_status = 'done' AND COALESCE(worth_stars, 0) >= ?" if req_review else ""
    params: list[Any] = [category, exclude_id]
    if req_review:
        params.append(min_stars)
    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT id, title, source_name, category, price_text, price_cny,
                   deal_type, worth_stars, published_ts
            FROM items
            WHERE category = ? AND id != ? AND COALESCE(is_valid, 1) = 1 {extra_sql}
            ORDER BY published_ts DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_daily_picks(limit: int = 6) -> dict[str, Any]:
    """Return top-N highest-value verified 垃圾佬 picks for today (falling back gracefully to 24h/48h in early morning)."""
    now_ts = int(time.time())
    now_cn = datetime.fromtimestamp(now_ts, _CN_TZ)
    start_of_today = int(now_cn.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    cutoff_24h = now_ts - 86400
    cutoff_48h = now_ts - 48 * 3600
    date_label = f"{now_cn.month}月{now_cn.day}日"

    req_review, min_stars = get_public_review_gate()
    review_sql = "AND llm_status = 'done' AND COALESCE(worth_stars, 0) >= ?" if req_review else ""

    select_cols = """
        SELECT id, url_hash, title, url, source_id, source_name, category,
               price_text, price_cny, price_note, mall, summary,
               LENGTH(COALESCE(content, '')) > 20 AS has_content,
               tags_json, hardware_json, product_name, deal_type, COALESCE(device_type, '') AS device_type,
               ai_summary, ai_verdict, worth_stars,
               COALESCE(price_level, '') AS price_level,
               COALESCE(market_ref, '') AS market_ref,
               price_diff_pct,
               COALESCE(price_advice, '') AS price_advice,
               COALESCE(benchmark_json, '{}') AS benchmark_json,
               llm_status, llm_model, llm_analyzed_ts,
               COALESCE(is_valid, 1) AS is_valid,
               COALESCE(invalid_reason, '') AS invalid_reason,
               COALESCE(worth_up, 0) AS worth_up,
               COALESCE(worth_down, 0) AS worth_down,
               COALESCE(comment_count, 0) AS comment_count,
               image_url, author, replies, junk_score, published_ts, fetched_ts
        FROM items
    """

    with get_conn() as conn:
        params: list[Any] = [cutoff_48h]
        if req_review:
            params.append(min_stars)
        rows = conn.execute(
            f"""
            {select_cols}
            WHERE COALESCE(is_valid, 1) = 1
              AND published_ts >= ?
              {review_sql}
            ORDER BY COALESCE(worth_stars, 0) DESC, junk_score DESC, published_ts DESC
            LIMIT 160
            """,
            params,
        ).fetchall()

        all_recent = [_format_row(r, include_content=False) for r in rows]
        today_items = [it for it in all_recent if int(it.get("published_ts") or 0) >= start_of_today]
        items_24h = [it for it in all_recent if int(it.get("published_ts") or 0) >= cutoff_24h]
        today_count = len(today_items)

        if today_count >= limit:
            pool = today_items
            scope_label = "今日精选"
        elif len(items_24h) >= min(limit, 3):
            pool = items_24h
            scope_label = "今日 · 近24h精选"
        elif all_recent:
            pool = all_recent
            scope_label = "近48h精选"
        else:
            fb_params: list[Any] = []
            if req_review:
                fb_params.append(min_stars)
            fb_rows = conn.execute(
                f"""
                {select_cols}
                WHERE COALESCE(is_valid, 1) = 1
                  {review_sql}
                ORDER BY COALESCE(worth_stars, 0) DESC, junk_score DESC, published_ts DESC
                LIMIT 40
                """,
                fb_params,
            ).fetchall()
            pool = [_format_row(r, include_content=False) for r in fb_rows]
            scope_label = "近期精选"

    plvl_bonus_map = {
        "神价闭眼冲": 24,
        "好价值得买": 14,
        "行情平价": 2,
        "偏贵不值": -18,
    }

    scored: list[tuple[int, dict[str, Any]]] = []
    for it in pool:
        stars = int(it.get("worth_stars") or 0)
        junk = int(it.get("junk_score") or 0)
        plvl_bonus = plvl_bonus_map.get(it.get("price_level") or "", 0)
        is_today = int(it.get("published_ts") or 0) >= start_of_today
        today_bonus = 12 if is_today else 0
        p = it.get("price_cny")
        bargain_bonus = 0
        if p is not None:
            try:
                pf = float(p)
                if 0 < pf <= 150:
                    bargain_bonus = 6
                elif 0 < pf <= 400:
                    bargain_bonus = 3
            except (TypeError, ValueError):
                pass
        vote_delta = max(-12, min(20, (int(it.get("worth_up") or 0) - int(it.get("worth_down") or 0)) * 4))
        summary_bonus = 4 if (it.get("ai_summary") or "").strip() else 0
        base_score = stars * 20 + junk + plvl_bonus + today_bonus + bargain_bonus + vote_delta + summary_bonus
        it["is_today"] = is_today
        it["pick_score"] = int(base_score)
        scored.append((base_score, it))

    # Greedy selection with source cap (max 2 per source) & device-type diversity bonus
    remaining = list(scored)
    picked: list[dict[str, Any]] = []
    src_counts: dict[str, int] = {}
    seen_devs: set[str] = set()
    seen_cats: set[str] = set()
    seen_prods: set[str] = set()

    def _pick_one(enforce_src_cap: bool) -> bool:
        best_idx = -1
        best_val = -10**9
        for idx, (bscore, cand) in enumerate(remaining):
            sid = cand.get("source_id") or ""
            if enforce_src_cap and src_counts.get(sid, 0) >= 2:
                continue
            dev = (cand.get("device_type") or "").strip()
            cat = (cand.get("category") or "").strip()
            prod = (cand.get("product_name") or "").strip().lower()
            val = bscore
            if dev and dev not in seen_devs:
                val += 6
            if cat and cat not in seen_cats:
                val += 3
            if prod and prod in seen_prods:
                val -= 25
            # Deterministic tie-break: newer first
            if val > best_val or (
                val == best_val
                and best_idx >= 0
                and int(cand.get("published_ts") or 0) > int(remaining[best_idx][1].get("published_ts") or 0)
            ):
                best_val = val
                best_idx = idx
        if best_idx < 0:
            return False
        _, chosen = remaining.pop(best_idx)
        picked.append(chosen)
        sid = chosen.get("source_id") or ""
        src_counts[sid] = src_counts.get(sid, 0) + 1
        dev = (chosen.get("device_type") or "").strip()
        if dev:
            seen_devs.add(dev)
        cat = (chosen.get("category") or "").strip()
        if cat:
            seen_cats.add(cat)
        prod = (chosen.get("product_name") or "").strip().lower()
        if prod:
            seen_prods.add(prod)
        return True

    while len(picked) < limit and remaining:
        if not _pick_one(enforce_src_cap=True):
            break
    while len(picked) < limit and remaining:
        if not _pick_one(enforce_src_cap=False):
            break

    return {
        "date_label": date_label,
        "scope_label": scope_label,
        "today_count": today_count,
        "items": picked,
    }


def get_user_vote(item_id: int, voter_key: str) -> int:
    if not voter_key:
        return 0
    with get_conn() as conn:
        row = conn.execute(
            "SELECT vote FROM item_votes WHERE item_id = ? AND voter_key = ?",
            (item_id, voter_key),
        ).fetchone()
    return int(row["vote"]) if row else 0


def cast_item_vote(item_id: int, voter_key: str, vote: int) -> dict[str, Any]:
    """Toggle or set a visitor's vote (1 = 值, -1 = 不值). Clicking same vote cancels it."""
    if vote not in (1, -1, 0):
        raise ValueError("vote must be 1, -1, or 0")
    now = int(time.time())
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM items WHERE id = ?", (item_id,)).fetchone()
        if not exists:
            raise LookupError("条目不存在")

        prev = conn.execute(
            "SELECT vote FROM item_votes WHERE item_id = ? AND voter_key = ?",
            (item_id, voter_key),
        ).fetchone()
        prev_val = int(prev["vote"]) if prev else 0

        new_vote = 0 if (vote == 0 or vote == prev_val) else vote
        if new_vote == 0:
            conn.execute("DELETE FROM item_votes WHERE item_id = ? AND voter_key = ?", (item_id, voter_key))
        else:
            conn.execute(
                """
                INSERT INTO item_votes (item_id, voter_key, vote, updated_ts)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(item_id, voter_key) DO UPDATE SET
                    vote = excluded.vote,
                    updated_ts = excluded.updated_ts
                """,
                (item_id, voter_key, new_vote, now),
            )

        up_cnt = conn.execute("SELECT COUNT(*) FROM item_votes WHERE item_id = ? AND vote = 1", (item_id,)).fetchone()[0]
        dn_cnt = conn.execute("SELECT COUNT(*) FROM item_votes WHERE item_id = ? AND vote = -1", (item_id,)).fetchone()[0]
        conn.execute(
            "UPDATE items SET worth_up = ?, worth_down = ? WHERE id = ?",
            (up_cnt, dn_cnt, item_id),
        )

    total = up_cnt + dn_cnt
    pct = round(up_cnt * 100 / total) if total > 0 else 0
    return {
        "item_id": item_id,
        "worth_up": up_cnt,
        "worth_down": dn_cnt,
        "total_votes": total,
        "worth_pct": pct,
        "my_vote": new_vote,
    }


def list_item_comments(item_id: int, limit: int = 100) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, item_id, nickname, stance, body, created_ts
            FROM item_comments
            WHERE item_id = ?
            ORDER BY created_ts DESC, id DESC
            LIMIT ?
            """,
            (item_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def add_item_comment(
    item_id: int,
    nickname: str,
    body: str,
    stance: str = "",
    ip_hash: str = "",
) -> dict[str, Any]:
    clean_nick = (nickname or "").strip()[:24] or "热心垃圾佬"
    clean_body = (body or "").strip()[:500]
    if len(clean_body) < 2:
        raise ValueError("评论内容至少 2 个字")
    valid_stances = {"", "值！冲", "不值/避坑", "已上车", "围观"}
    clean_stance = stance if stance in valid_stances else ""
    now = int(time.time())

    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM items WHERE id = ?", (item_id,)).fetchone()
        if not exists:
            raise LookupError("条目不存在")
        cmt_sql = """
            INSERT INTO item_comments (item_id, nickname, stance, body, ip_hash, created_ts)
            VALUES (?, ?, ?, ?, ?, ?)
        """
        cmt_params = (item_id, clean_nick, clean_stance, clean_body, ip_hash, now)
        if IS_POSTGRES:
            cid = int(conn.execute(cmt_sql + " RETURNING id", cmt_params).fetchone()[0])
        else:
            cur = conn.execute(cmt_sql, cmt_params)
            cid = cur.lastrowid
        cnt = conn.execute("SELECT COUNT(*) FROM item_comments WHERE item_id = ?", (item_id,)).fetchone()[0]
        conn.execute("UPDATE items SET comment_count = ? WHERE id = ?", (cnt, item_id))

    return {
        "id": cid,
        "item_id": item_id,
        "nickname": clean_nick,
        "stance": clean_stance,
        "body": clean_body,
        "created_ts": now,
        "comment_count": cnt,
    }


def delete_item_comment(comment_id: int) -> Optional[int]:
    with get_conn() as conn:
        row = conn.execute("SELECT item_id FROM item_comments WHERE id = ?", (comment_id,)).fetchone()
        if not row:
            return None
        item_id = row["item_id"]
        conn.execute("DELETE FROM item_comments WHERE id = ?", (comment_id,))
        cnt = conn.execute("SELECT COUNT(*) FROM item_comments WHERE item_id = ?", (item_id,)).fetchone()[0]
        conn.execute("UPDATE items SET comment_count = ? WHERE id = ?", (cnt, item_id))
    return cnt


def reset_source_content_flag(source_id: str, missing_marker: str = "") -> int:
    """Reset content_fetched=0 for a source (e.g. when Bilibili SESSDATA cookie is added so subtitles get fetched)."""
    with get_conn() as conn:
        if missing_marker:
            cur = conn.execute(
                """
                UPDATE items
                SET content_fetched = 0,
                    llm_status = CASE WHEN llm_status = 'done' THEN 'pending' ELSE llm_status END
                WHERE source_id = ? AND COALESCE(content, '') NOT LIKE ?
                """,
                (source_id, f"%{missing_marker}%"),
            )
        else:
            cur = conn.execute("UPDATE items SET content_fetched = 0 WHERE source_id = ?", (source_id,))
    return cur.rowcount


def get_items_needing_content(limit: int = 20, source_id: Optional[str] = None) -> list[dict[str, Any]]:
    where = ["content_fetched = 0"]
    params: list[Any] = []
    if source_id:
        where.append("source_id = ?")
        params.append(source_id)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT id, title, url, source_id, summary, price_text, price_cny, mall, replies
            FROM items
            WHERE {' AND '.join(where)}
            ORDER BY published_ts DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()
    return [dict(r) for r in rows]


def update_item_content(
    item_id: int,
    content: str,
    *,
    price_text: str = "",
    price_cny: Optional[float] = None,
    tags: Optional[list[str]] = None,
    junk_score: Optional[int] = None,
    images: Optional[list[str]] = None,
) -> None:
    clean_content = (content or "").strip()[:16000]
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT summary, price_text, price_cny, image_url, COALESCE(images_json, '[]') AS images_json FROM items WHERE id = ?",
            (item_id,),
        ).fetchone()
        if not existing:
            return
        new_summary = existing["summary"]
        if len(new_summary or "") < 40 and clean_content:
            new_summary = clean_content.replace("\n", " ")[:240]
        new_pt = existing["price_text"] or price_text
        new_pc = existing["price_cny"] if existing["price_cny"] is not None else price_cny
        merged_imgs = _merge_images(existing["images_json"], images, existing["image_url"] or "")
        new_primary_img = existing["image_url"] or (merged_imgs[0] if merged_imgs else "")
        imgs_json = json.dumps(merged_imgs, ensure_ascii=False)
        if tags is not None:
            conn.execute(
                """
                UPDATE items
                SET content = ?, content_fetched = 1, summary = ?,
                    price_text = ?, price_cny = ?,
                    image_url = ?, images_json = ?,
                    tags_json = ?, junk_score = MAX(junk_score, COALESCE(?, junk_score))
                WHERE id = ?
                """,
                (clean_content, new_summary, new_pt, new_pc, new_primary_img, imgs_json, json.dumps(tags, ensure_ascii=False), junk_score, item_id),
            )
        else:
            conn.execute(
                """
                UPDATE items
                SET content = ?, content_fetched = 1, summary = ?,
                    price_text = ?, price_cny = ?,
                    image_url = ?, images_json = ?
                WHERE id = ?
                """,
                (clean_content, new_summary, new_pt, new_pc, new_primary_img, imgs_json, item_id),
            )


def get_items_pending_llm(
    limit: int = 15,
    include_errors: bool = False,
    item_ids: Optional[list[int]] = None,
) -> list[dict[str, Any]]:
    with get_conn() as conn:
        if item_ids:
            placeholders = ",".join("?" for _ in item_ids)
            rows = conn.execute(
                f"""
                SELECT id, title, url, source_id, source_name, category,
                       price_text, price_cny, mall, summary, content, content_fetched, replies
                FROM items
                WHERE id IN ({placeholders})
                ORDER BY published_ts DESC
                """,
                item_ids,
            ).fetchall()
        else:
            statuses = ("pending", "error") if include_errors else ("pending",)
            placeholders = ",".join("?" for _ in statuses)
            rows = conn.execute(
                f"""
                SELECT id, title, url, source_id, source_name, category,
                       price_text, price_cny, mall, summary, content, content_fetched, replies
                FROM items
                WHERE llm_status IN ({placeholders})
                ORDER BY published_ts DESC
                LIMIT ?
                """,
                [*statuses, limit],
            ).fetchall()
    return [dict(r) for r in rows]


def save_item_llm_analysis(item_id: int, analysis: dict[str, Any], model_name: str) -> None:
    now = int(time.time())
    hardware = analysis.get("hardware") or []
    tags = analysis.get("tags") or []
    product_name = (analysis.get("product_name") or "").strip()[:32]
    deal_type = (analysis.get("deal_type") or "").strip()[:16]
    device_type = (analysis.get("device_type") or "").strip()[:24]
    ai_summary = (analysis.get("one_liner") or "").strip()[:160]
    ai_verdict = (analysis.get("verdict") or "").strip()[:200]
    price_note = (analysis.get("price_note") or "").strip()[:80]
    worth_stars = max(1, min(5, int(analysis.get("worth_stars") or 3)))
    junk_score = max(1, min(100, int(analysis.get("junk_score") or (worth_stars * 18))))
    is_valid = 1 if analysis.get("is_valid", True) else 0
    invalid_reason = (analysis.get("invalid_reason") or "").strip()[:80] if not is_valid else ""
    ai_price_text = (analysis.get("price_text") or "").strip()[:24]
    ai_price_cny = analysis.get("price_cny")
    if isinstance(ai_price_cny, (int, float)) and 0.1 <= float(ai_price_cny) <= 99999:
        ai_price_cny = round(float(ai_price_cny), 2)
    else:
        ai_price_cny = None
    ai_category = analysis.get("category") or ""

    with get_conn() as conn:
        row = conn.execute("SELECT category, price_text, price_cny FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return
        valid_cats = {"deals", "secondhand", "minipc_nas", "diy_parts", "tinker", "overseas"}
        final_cat = ai_category if ai_category in valid_cats else row["category"]
        final_pt = ai_price_text or row["price_text"]
        final_pc = ai_price_cny if ai_price_cny is not None else row["price_cny"]
        conn.execute(
            """
            UPDATE items
            SET llm_status = 'done',
                llm_analyzed_ts = ?,
                llm_model = ?,
                llm_error = '',
                is_valid = ?,
                invalid_reason = ?,
                product_name = ?,
                deal_type = ?,
                device_type = CASE WHEN ? != '' THEN ? ELSE device_type END,
                hardware_json = ?,
                ai_summary = ?,
                ai_verdict = ?,
                price_note = ?,
                worth_stars = ?,
                junk_score = ?,
                category = ?,
                price_text = ?,
                price_cny = ?,
                tags_json = CASE WHEN ? != '[]' THEN ? ELSE tags_json END
            WHERE id = ?
            """,
            (
                now,
                model_name[:80],
                is_valid,
                invalid_reason,
                product_name,
                deal_type,
                device_type,
                device_type,
                json.dumps(hardware[:5], ensure_ascii=False),
                ai_summary,
                ai_verdict,
                price_note,
                worth_stars,
                junk_score,
                final_cat,
                final_pt,
                final_pc,
                json.dumps(tags[:4], ensure_ascii=False),
                json.dumps(tags[:4], ensure_ascii=False),
                item_id,
            ),
        )


def save_item_price_verdict(
    item_id: int,
    *,
    price_level: str,
    market_ref: str,
    price_diff_pct: Optional[int],
    price_advice: str,
    benchmark: dict[str, Any],
) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE items
            SET price_level = ?,
                market_ref = ?,
                price_diff_pct = ?,
                price_advice = ?,
                benchmark_json = ?
            WHERE id = ?
            """,
            (
                (price_level or "")[:20],
                (market_ref or "")[:120],
                price_diff_pct,
                (price_advice or "")[:220],
                json.dumps(benchmark or {}, ensure_ascii=False),
                item_id,
            ),
        )


def get_cached_benchmark(query_key: str, max_age_seconds: int = 86400) -> Optional[dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT data_json, updated_ts FROM price_benchmarks WHERE query_key = ?",
            (query_key,),
        ).fetchone()
    if not row:
        return None
    if int(time.time()) - int(row["updated_ts"] or 0) > max_age_seconds:
        return None
    try:
        return json.loads(row["data_json"])
    except Exception:
        return None


def save_cached_benchmark(query_key: str, query_display: str, data: dict[str, Any]) -> None:
    now = int(time.time())
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO price_benchmarks (query_key, query_display, data_json, updated_ts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(query_key) DO UPDATE SET
                query_display = excluded.query_display,
                data_json = excluded.data_json,
                updated_ts = excluded.updated_ts
            """,
            (query_key, query_display[:60], json.dumps(data, ensure_ascii=False), now),
        )


def find_local_price_peers(tokens: list[str], exclude_id: int = 0, limit: int = 12) -> list[dict[str, Any]]:
    clean_tokens = [t.strip() for t in tokens if len(t.strip()) >= 2][:3]
    if not clean_tokens:
        return []
    where = ["COALESCE(is_valid, 1) = 1", "price_cny IS NOT NULL", "price_cny > 0"]
    params: list[Any] = []
    if exclude_id:
        where.append("id != ?")
        params.append(exclude_id)
    for tok in clean_tokens:
        like = f"%{tok}%"
        where.append("(title LIKE ? OR product_name LIKE ? OR hardware_json LIKE ?)")
        params.extend([like, like, like])
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT id, title, url, source_name, category, price_text, price_cny, published_ts
            FROM items
            WHERE {' AND '.join(where)}
            ORDER BY published_ts DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()
    return [dict(r) for r in rows]


def get_items_needing_price_verdict(limit: int = 12) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, title, product_name, hardware_json, price_text, price_cny, price_note,
                   category, deal_type, ai_summary, summary
            FROM items
            WHERE COALESCE(is_valid, 1) = 1
              AND llm_status = 'done'
              AND price_cny IS NOT NULL
              AND price_cny > 0
              AND COALESCE(price_level, '') = ''
              AND (COALESCE(product_name, '') != '' OR COALESCE(hardware_json, '[]') != '[]')
            ORDER BY published_ts DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [_format_row(r, include_content=False) for r in rows]


def mark_item_llm_error(item_id: int, error_msg: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE items SET llm_status = 'error', llm_error = ? WHERE id = ?",
            ((error_msg or "")[:240], item_id),
        )


def get_public_review_gate() -> tuple[bool, int]:
    """Return (require_review, min_worth_stars) controlling public homepage visibility."""
    cfg = get_llm_config()
    req_review = bool(cfg.get("require_review", True))
    try:
        min_stars = max(1, min(5, int(cfg.get("min_worth_stars", 3))))
    except Exception:
        min_stars = 3
    return req_review, min_stars


def is_item_publicly_visible(item: dict[str, Any]) -> bool:
    """Check whether an item passes the public '先审后发' visibility gate."""
    if int(item.get("is_valid", 1) or 0) != 1:
        return False
    req_review, min_stars = get_public_review_gate()
    if not req_review:
        return True
    if item.get("llm_status") != "done":
        return False
    return int(item.get("worth_stars") or 0) >= min_stars


def get_stats() -> dict[str, Any]:
    req_review, min_stars = get_public_review_gate()
    pub_where = "COALESCE(is_valid, 1) = 1 AND llm_status = 'done' AND COALESCE(worth_stars, 0) >= ?" if req_review else "COALESCE(is_valid, 1) = 1"
    pub_params: tuple[Any, ...] = (min_stars,) if req_review else ()

    with get_conn() as conn:
        raw_total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        total = conn.execute(f"SELECT COUNT(*) FROM items WHERE {pub_where}", pub_params).fetchone()[0]
        invalid_count = conn.execute("SELECT COUNT(*) FROM items WHERE COALESCE(is_valid, 1) = 0").fetchone()[0]
        low_star_count = conn.execute(
            "SELECT COUNT(*) FROM items WHERE COALESCE(is_valid, 1) = 1 AND llm_status = 'done' AND COALESCE(worth_stars, 0) < ?",
            (min_stars,),
        ).fetchone()[0]
        under_100 = conn.execute(
            f"SELECT COUNT(*) FROM items WHERE {pub_where} AND price_cny IS NOT NULL AND price_cny <= 100",
            pub_params,
        ).fetchone()[0]
        with_content = conn.execute(
            "SELECT COUNT(*) FROM items WHERE LENGTH(COALESCE(content, '')) > 20"
        ).fetchone()[0]
        ai_done = conn.execute("SELECT COUNT(*) FROM items WHERE llm_status = 'done'").fetchone()[0]
        ai_pending = conn.execute("SELECT COUNT(*) FROM items WHERE llm_status = 'pending'").fetchone()[0]
        ai_error = conn.execute("SELECT COUNT(*) FROM items WHERE llm_status = 'error'").fetchone()[0]
        cat_rows = conn.execute(
            f"SELECT category, COUNT(*) AS cnt FROM items WHERE {pub_where} GROUP BY category",
            pub_params,
        ).fetchall()
        src_rows = conn.execute(
            "SELECT source_id, COUNT(*) AS cnt FROM items GROUP BY source_id"
        ).fetchall()
        dt_rows = conn.execute(
            f"SELECT deal_type, COUNT(*) AS cnt FROM items WHERE {pub_where} AND deal_type != '' GROUP BY deal_type",
            pub_params,
        ).fetchall()
        dev_rows = conn.execute(
            f"SELECT device_type, COUNT(*) AS cnt FROM items WHERE {pub_where} AND COALESCE(device_type, '') != '' GROUP BY device_type ORDER BY cnt DESC",
            pub_params,
        ).fetchall()
        run_rows = conn.execute("SELECT * FROM source_runs ORDER BY last_run_ts DESC").fetchall()
        last_update = conn.execute("SELECT MAX(last_run_ts) FROM source_runs").fetchone()[0] or 0

    cat_counts = {r["category"]: r["cnt"] for r in cat_rows}
    cat_counts["all"] = total
    src_counts = {r["source_id"]: r["cnt"] for r in src_rows}
    deal_type_counts = {r["deal_type"]: r["cnt"] for r in dt_rows}
    device_type_counts = {r["device_type"]: r["cnt"] for r in dev_rows}
    runs = {r["source_id"]: dict(r) for r in run_rows}

    return {
        "total": total,
        "raw_total": raw_total,
        "invalid_count": invalid_count,
        "low_star_count": low_star_count,
        "require_review": req_review,
        "min_worth_stars": min_stars,
        "under_100": under_100,
        "with_content": with_content,
        "ai_done": ai_done,
        "ai_pending": ai_pending,
        "ai_error": ai_error,
        "category_counts": cat_counts,
        "source_counts": src_counts,
        "deal_type_counts": deal_type_counts,
        "device_type_counts": device_type_counts,
        "source_runs": runs,
        "last_update_ts": last_update,
    }


DEFAULT_LLM_CONFIG: dict[str, Any] = {
    "enabled": False,
    "require_review": True,
    "min_worth_stars": 3,
    "api_base_url": "https://api.openai.com/v1",
    "api_key": "",
    "model": "gpt-4o-mini",
    "batch_size": 12,
    "concurrency": 3,
}


def get_llm_config() -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT value_json, updated_ts FROM app_settings WHERE key = 'llm_config'").fetchone()
    cfg = dict(DEFAULT_LLM_CONFIG)
    updated_ts = 0
    if row:
        try:
            saved = json.loads(row["value_json"] or "{}")
            if isinstance(saved, dict):
                cfg.update(saved)
            updated_ts = row["updated_ts"] or 0
        except Exception:
            pass
    cfg["updated_ts"] = updated_ts
    return cfg


def save_llm_config(
    *,
    enabled: Optional[bool] = None,
    require_review: Optional[bool] = None,
    min_worth_stars: Optional[int] = None,
    api_base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    clear_api_key: bool = False,
    model: Optional[str] = None,
    batch_size: Optional[int] = None,
    concurrency: Optional[int] = None,
) -> dict[str, Any]:
    cfg = get_llm_config()
    cfg.pop("updated_ts", None)
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    if require_review is not None:
        cfg["require_review"] = bool(require_review)
    if min_worth_stars is not None:
        cfg["min_worth_stars"] = max(1, min(5, int(min_worth_stars)))
    if api_base_url is not None and api_base_url.strip():
        cfg["api_base_url"] = api_base_url.strip().rstrip("/")
    if clear_api_key:
        cfg["api_key"] = ""
    elif api_key is not None and api_key.strip():
        cfg["api_key"] = api_key.strip()
    if model is not None and model.strip():
        cfg["model"] = model.strip()
    if batch_size is not None:
        cfg["batch_size"] = max(1, min(50, int(batch_size)))
    if concurrency is not None:
        cfg["concurrency"] = max(1, min(6, int(concurrency)))

    now = int(time.time())
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_ts)
            VALUES ('llm_config', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_ts = excluded.updated_ts
            """,
            (json.dumps(cfg, ensure_ascii=False), now),
        )
    return get_llm_config()


DEFAULT_PROXY_MODES: dict[str, str] = {
    "v2ex_all4all": "default",
    "v2ex_deals": "default",
    "v2ex_hardware": "default",
    "nodeseek": "default",
}


def get_proxy_config() -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT value_json, updated_ts FROM app_settings WHERE key = 'proxy_config'").fetchone()
    cfg: dict[str, Any] = {
        "default_proxy": "",
        "source_modes": dict(DEFAULT_PROXY_MODES),
        "source_custom": {},
        "updated_ts": 0,
    }
    if row:
        try:
            saved = json.loads(row["value_json"] or "{}")
            if isinstance(saved, dict):
                cfg["default_proxy"] = str(saved.get("default_proxy") or "").strip()
                modes = dict(DEFAULT_PROXY_MODES)
                if isinstance(saved.get("source_modes"), dict):
                    modes.update(saved["source_modes"])
                cfg["source_modes"] = modes
                if isinstance(saved.get("source_custom"), dict):
                    cfg["source_custom"] = saved["source_custom"]
            cfg["updated_ts"] = row["updated_ts"] or 0
        except Exception:
            pass
    return cfg


def save_proxy_config(
    *,
    default_proxy: Optional[str] = None,
    source_id: Optional[str] = None,
    mode: Optional[str] = None,
    custom_proxy: Optional[str] = None,
) -> dict[str, Any]:
    cfg = get_proxy_config()
    cfg.pop("updated_ts", None)
    if default_proxy is not None:
        cfg["default_proxy"] = default_proxy.strip()
    if source_id:
        if mode in ("direct", "default", "custom"):
            cfg["source_modes"][source_id] = mode
        if custom_proxy is not None:
            cfg["source_custom"][source_id] = custom_proxy.strip()

    now = int(time.time())
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_ts)
            VALUES ('proxy_config', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_ts = excluded.updated_ts
            """,
            (json.dumps(cfg, ensure_ascii=False), now),
        )
    return get_proxy_config()


def resolve_source_proxy(source_id: str) -> Optional[str]:
    """Return effective proxy URL for a given source_id, or None for direct connection."""
    cfg = get_proxy_config()
    mode = cfg["source_modes"].get(source_id, "direct")
    if mode == "direct":
        return None
    if mode == "custom":
        url = (cfg["source_custom"].get(source_id) or "").strip()
        return url or None
    # mode == "default"
    url = (cfg.get("default_proxy") or "").strip()
    return url or None


def get_credential(source_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT source_id, cookie, user_agent, extra_json, updated_ts FROM source_credentials WHERE source_id = ?",
            (source_id,),
        ).fetchone()
    if not row:
        return {"source_id": source_id, "cookie": "", "user_agent": "", "extra": {}, "updated_ts": 0}
    try:
        extra = json.loads(row["extra_json"] or "{}")
    except Exception:
        extra = {}
    return {
        "source_id": row["source_id"],
        "cookie": row["cookie"] or "",
        "user_agent": row["user_agent"] or "",
        "extra": extra if isinstance(extra, dict) else {},
        "updated_ts": row["updated_ts"] or 0,
    }


def list_credentials() -> dict[str, dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT source_id, cookie, user_agent, extra_json, updated_ts FROM source_credentials"
        ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            extra = json.loads(row["extra_json"] or "{}")
        except Exception:
            extra = {}
        out[row["source_id"]] = {
            "source_id": row["source_id"],
            "cookie": row["cookie"] or "",
            "user_agent": row["user_agent"] or "",
            "extra": extra if isinstance(extra, dict) else {},
            "updated_ts": row["updated_ts"] or 0,
        }
    return out


def save_credential(
    source_id: str,
    cookie: Optional[str] = None,
    user_agent: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    clear_cookie: bool = False,
) -> dict[str, Any]:
    existing = get_credential(source_id)
    if clear_cookie:
        final_cookie = ""
    elif cookie is not None:
        # Clean stray leading "Cookie:" prefix or newlines if user copied full header
        cleaned = cookie.strip()
        if cleaned.lower().startswith("cookie:"):
            cleaned = cleaned[7:].strip()
        cleaned = cleaned.replace("\r", "").replace("\n", "")
        final_cookie = cleaned
    else:
        final_cookie = existing["cookie"]

    final_ua = user_agent.strip() if user_agent is not None else existing["user_agent"]
    final_extra = extra if extra is not None else existing["extra"]
    now = int(time.time())

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO source_credentials (source_id, cookie, user_agent, extra_json, updated_ts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET
                cookie=excluded.cookie,
                user_agent=excluded.user_agent,
                extra_json=excluded.extra_json,
                updated_ts=excluded.updated_ts
            """,
            (source_id, final_cookie, final_ua, json.dumps(final_extra, ensure_ascii=False), now),
        )
    return get_credential(source_id)


# =============================================================================
# Embedding Config, Vector Storage (pgvector / SQLite) & Price Trend Analytics
# =============================================================================

DEFAULT_EMBEDDING_CONFIG: dict[str, Any] = {
    "enabled": False,
    "api_base_url": "",
    "api_key": "",
    "model": "text-embedding-3-small",
    "batch_size": 24,
    "rag_enabled": True,
    "rag_public": True,
    "rag_rate_per_min": 4,
    "rag_rate_per_day": 30,
}


def get_embedding_config() -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT value_json, updated_ts FROM app_settings WHERE key = 'embedding_config'"
        ).fetchone()
    cfg = dict(DEFAULT_EMBEDDING_CONFIG)
    updated_ts = 0
    if row:
        try:
            saved = json.loads(row["value_json"] or "{}")
            if isinstance(saved, dict):
                cfg.update(saved)
            updated_ts = row["updated_ts"] or 0
        except Exception:
            pass
    cfg["updated_ts"] = updated_ts
    return cfg


def save_embedding_config(
    *,
    enabled: Optional[bool] = None,
    api_base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    clear_api_key: bool = False,
    model: Optional[str] = None,
    batch_size: Optional[int] = None,
    rag_enabled: Optional[bool] = None,
    rag_public: Optional[bool] = None,
    rag_rate_per_min: Optional[int] = None,
    rag_rate_per_day: Optional[int] = None,
) -> dict[str, Any]:
    cfg = get_embedding_config()
    cfg.pop("updated_ts", None)
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    if api_base_url is not None:
        cfg["api_base_url"] = api_base_url.strip().rstrip("/")
    if clear_api_key:
        cfg["api_key"] = ""
    elif api_key is not None and api_key.strip():
        cfg["api_key"] = api_key.strip()
    if model is not None and model.strip():
        cfg["model"] = model.strip()
    if batch_size is not None:
        cfg["batch_size"] = max(1, min(64, int(batch_size)))
    if rag_enabled is not None:
        cfg["rag_enabled"] = bool(rag_enabled)
    if rag_public is not None:
        cfg["rag_public"] = bool(rag_public)
    if rag_rate_per_min is not None:
        cfg["rag_rate_per_min"] = max(1, min(60, int(rag_rate_per_min)))
    if rag_rate_per_day is not None:
        cfg["rag_rate_per_day"] = max(1, min(500, int(rag_rate_per_day)))

    now = int(time.time())
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_ts)
            VALUES ('embedding_config', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_ts = excluded.updated_ts
            """,
            (json.dumps(cfg, ensure_ascii=False), now),
        )
    return get_embedding_config()


def _format_vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def get_items_pending_embedding(limit: int = 24) -> list[dict[str, Any]]:
    """Fetch valid items that have not been embedded yet (prefer AI-reviewed items first)."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, title, source_name, category, COALESCE(device_type, '') AS device_type,
                   product_name, deal_type, price_text, price_cny, price_note,
                   hardware_json, tags_json, ai_summary, ai_verdict, summary, content, published_ts
            FROM items
            WHERE COALESCE(is_valid, 1) = 1
              AND COALESCE(embedding_dim, 0) = 0
              AND (llm_status = 'done' OR LENGTH(COALESCE(content, '')) > 30)
            ORDER BY CASE WHEN llm_status = 'done' THEN 0 ELSE 1 END, published_ts DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def save_item_embedding(item_id: int, vec: list[float], model_name: str) -> None:
    if not vec:
        return
    dim = len(vec)
    now = int(time.time())
    with get_conn() as conn:
        if IS_POSTGRES:
            lit = _format_vec_literal(vec)
            conn.execute(
                """
                UPDATE items
                SET embedding = %s::vector,
                    embedding_dim = %s,
                    embedding_model = %s,
                    embedded_ts = %s
                WHERE id = %s
                """,
                (lit, dim, model_name[:80], now, item_id),
                raw=True,
            )
        else:
            conn.execute(
                """
                UPDATE items
                SET embedding_json = ?,
                    embedding_dim = ?,
                    embedding_model = ?,
                    embedded_ts = ?
                WHERE id = ?
                """,
                (json.dumps([round(float(x), 6) for x in vec]), dim, model_name[:80], now, item_id),
            )


def reset_all_embeddings() -> int:
    with get_conn() as conn:
        if IS_POSTGRES:
            cur = conn.execute(
                "UPDATE items SET embedding = NULL, embedding_dim = 0, embedding_model = '', embedded_ts = 0 WHERE embedding_dim > 0",
                raw=True,
            )
        else:
            cur = conn.execute(
                "UPDATE items SET embedding_json = '', embedding_dim = 0, embedding_model = '', embedded_ts = 0 WHERE embedding_dim > 0"
            )
        return cur.rowcount


def get_embedding_stats() -> dict[str, Any]:
    with get_conn() as conn:
        embedded = conn.execute(
            "SELECT COUNT(*) FROM items WHERE COALESCE(is_valid, 1) = 1 AND COALESCE(embedding_dim, 0) > 0"
        ).fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM items WHERE COALESCE(is_valid, 1) = 1 AND COALESCE(embedding_dim, 0) = 0 AND (llm_status = 'done' OR LENGTH(COALESCE(content, '')) > 30)"
        ).fetchone()[0]
        dim_row = conn.execute(
            "SELECT embedding_dim, embedding_model FROM items WHERE COALESCE(embedding_dim, 0) > 0 ORDER BY embedded_ts DESC LIMIT 1"
        ).fetchone()
    return {
        "db_backend": "PostgreSQL (pgvector)" if IS_POSTGRES else "SQLite",
        "embedded_count": int(embedded or 0),
        "pending_embed_count": int(pending or 0),
        "active_dim": int(dim_row["embedding_dim"]) if dim_row else 0,
        "active_model": (dim_row["embedding_model"] or "") if dim_row else "",
    }


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return (dot / (na * nb)) if (na > 0 and nb > 0) else 0.0


def vector_search_items(
    query_vec: list[float],
    *,
    device_types: Optional[list[str]] = None,
    max_price: Optional[float] = None,
    days_back: Optional[int] = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Semantic vector search via native pgvector (<=>) on PostgreSQL, or cosine fallback on SQLite."""
    if not query_vec:
        return []
    dim = len(query_vec)
    where = ["COALESCE(is_valid, 1) = 1", "embedding_dim = ?"]
    params: list[Any] = [dim]

    if device_types:
        ph = ",".join("?" for _ in device_types)
        where.append(f"device_type IN ({ph})")
        params.extend(device_types)
    if max_price is not None and max_price > 0:
        where.append("price_cny IS NOT NULL AND price_cny <= ?")
        params.append(float(max_price))
    if days_back is not None and days_back > 0:
        since_ts = int(time.time()) - int(days_back) * 86400
        where.append("published_ts >= ?")
        params.append(since_ts)

    if IS_POSTGRES:
        lit = _format_vec_literal(query_vec)
        where_pg = _adapt_pg_sql(" AND ".join(where))
        sql = f"""
            SELECT id, title, url, source_name, category, COALESCE(device_type, '') AS device_type,
                   product_name, deal_type, price_text, price_cny, price_note, price_level, market_ref,
                   hardware_json, ai_summary, ai_verdict, worth_stars, summary,
                   LEFT(COALESCE(content, ''), 900) AS content_excerpt,
                   published_ts,
                   (1.0 - (embedding <=> %s::vector)) AS vec_sim
            FROM items
            WHERE embedding IS NOT NULL AND {where_pg}
            ORDER BY embedding <=> %s::vector ASC
            LIMIT %s
        """
        with get_conn() as conn:
            rows = conn.execute(sql, [lit, *params, lit, limit], raw=True).fetchall()
        out = []
        for r in rows:
            d = _format_row(r, include_content=True)
            d["vec_sim"] = round(float(d.get("vec_sim") or 0.0), 4)
            out.append(d)
        return out

    # SQLite fallback: compute cosine similarity in Python over recent embedded rows
    sql = f"""
        SELECT id, title, url, source_name, category, COALESCE(device_type, '') AS device_type,
               product_name, deal_type, price_text, price_cny, price_note, price_level, market_ref,
               hardware_json, ai_summary, ai_verdict, worth_stars, summary,
               SUBSTR(COALESCE(content, ''), 1, 900) AS content_excerpt,
               published_ts, embedding_json
        FROM items
        WHERE COALESCE(embedding_json, '') != '' AND {' AND '.join(where)}
        ORDER BY published_ts DESC
        LIMIT 800
    """
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    scored = []
    for r in rows:
        d = _format_row(r, include_content=True)
        raw_ej = d.pop("embedding_json", "")
        try:
            vec = json.loads(raw_ej)
        except Exception:
            continue
        sim = _cosine_sim(query_vec, vec)
        d["vec_sim"] = round(sim, 4)
        scored.append(d)
    scored.sort(key=lambda x: x["vec_sim"], reverse=True)
    return scored[:limit]


def keyword_search_items(
    keywords: Optional[list[str]] = None,
    *,
    device_types: Optional[list[str]] = None,
    max_price: Optional[float] = None,
    days_back: Optional[int] = None,
    limit: int = 24,
) -> list[dict[str, Any]]:
    """Structured SQL + pg_trgm/LIKE keyword retrieval for Hybrid RAG."""
    where = ["COALESCE(is_valid, 1) = 1"]
    params: list[Any] = []

    if device_types:
        ph = ",".join("?" for _ in device_types)
        where.append(f"device_type IN ({ph})")
        params.extend(device_types)
    if max_price is not None and max_price > 0:
        where.append("price_cny IS NOT NULL AND price_cny <= ?")
        params.append(float(max_price))
    if days_back is not None and days_back > 0:
        since_ts = int(time.time()) - int(days_back) * 86400
        where.append("published_ts >= ?")
        params.append(since_ts)

    clean_kws = [k.strip() for k in (keywords or []) if k and len(k.strip()) >= 1][:6]
    if clean_kws:
        or_clauses = []
        for kw in clean_kws:
            like = f"%{kw}%"
            or_clauses.append(
                "(title LIKE ? OR product_name LIKE ? OR hardware_json LIKE ? OR ai_summary LIKE ? OR summary LIKE ? OR device_type LIKE ?)"
            )
            params.extend([like] * 6)
        where.append("(" + " OR ".join(or_clauses) + ")")

    excerpt_expr = "LEFT(COALESCE(content, ''), 900)" if IS_POSTGRES else "SUBSTR(COALESCE(content, ''), 1, 900)"
    sql = f"""
        SELECT id, title, url, source_name, category, COALESCE(device_type, '') AS device_type,
               product_name, deal_type, price_text, price_cny, price_note, price_level, market_ref,
               hardware_json, ai_summary, ai_verdict, worth_stars, summary,
               {excerpt_expr} AS content_excerpt,
               published_ts
        FROM items
        WHERE {' AND '.join(where)}
        ORDER BY CASE WHEN llm_status = 'done' THEN 0 ELSE 1 END, published_ts DESC
        LIMIT ?
    """
    with get_conn() as conn:
        rows = conn.execute(sql, [*params, limit]).fetchall()
    return [_format_row(r, include_content=True) for r in rows]


def refresh_price_snapshots() -> int:
    """Aggregate daily price snapshots per device_type into price_snapshots for fast long-term trend curves."""
    now = int(time.time())
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT device_type, price_cny, published_ts
            FROM items
            WHERE COALESCE(is_valid, 1) = 1
              AND COALESCE(device_type, '') != ''
              AND price_cny IS NOT NULL AND price_cny > 0
            """
        ).fetchall()

        buckets: dict[tuple[str, str], list[float]] = {}
        for r in rows:
            day = datetime.fromtimestamp(int(r["published_ts"]), tz=_CN_TZ).strftime("%Y-%m-%d")
            key = (day, str(r["device_type"]))
            buckets.setdefault(key, []).append(float(r["price_cny"]))

        for (day, dtype), prices in buckets.items():
            prices.sort()
            cnt = len(prices)
            med = round(statistics.median(prices), 2)
            avg = round(sum(prices) / cnt, 2)
            conn.execute(
                """
                INSERT INTO price_snapshots (snap_date, device_type, sample_count, min_price, median_price, avg_price, max_price, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snap_date, device_type) DO UPDATE SET
                    sample_count = excluded.sample_count,
                    min_price = excluded.min_price,
                    median_price = excluded.median_price,
                    avg_price = excluded.avg_price,
                    max_price = excluded.max_price,
                    updated_ts = excluded.updated_ts
                """,
                (day, dtype, cnt, round(prices[0], 2), med, avg, round(prices[-1], 2), now),
            )
    return len(buckets)


def get_price_trend_stats(
    *,
    device_types: Optional[list[str]] = None,
    keywords: Optional[list[str]] = None,
    days_back: int = 90,
) -> dict[str, Any]:
    """Compute real historical price distribution and recent vs earlier trend direction."""
    now = int(time.time())
    since_ts = now - max(7, days_back) * 86400
    where = ["COALESCE(is_valid, 1) = 1", "price_cny IS NOT NULL", "price_cny > 0", "published_ts >= ?"]
    params: list[Any] = [since_ts]

    if device_types:
        ph = ",".join("?" for _ in device_types)
        where.append(f"device_type IN ({ph})")
        params.extend(device_types)
    clean_kws = [k.strip() for k in (keywords or []) if k and len(k.strip()) >= 1][:5]
    if clean_kws:
        or_clauses = []
        for kw in clean_kws:
            like = f"%{kw}%"
            or_clauses.append("(title LIKE ? OR product_name LIKE ? OR hardware_json LIKE ? OR ai_summary LIKE ?)")
            params.extend([like] * 4)
        where.append("(" + " OR ".join(or_clauses) + ")")

    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT price_cny, published_ts
            FROM items
            WHERE {' AND '.join(where)}
            ORDER BY published_ts DESC
            LIMIT 1000
            """,
            params,
        ).fetchall()

    if not rows:
        return {"total_priced": 0, "span_days": 0, "trend_label": "暂无足够带价样本", "buckets": []}

    prices_all = sorted(float(r["price_cny"]) for r in rows)
    ts_list = [int(r["published_ts"]) for r in rows]
    span_days = max(1, round((max(ts_list) - min(ts_list)) / 86400.0, 1))

    # Group into daily/weekly buckets
    by_day: dict[str, list[float]] = {}
    recent_7d: list[float] = []
    prev_8_30d: list[float] = []
    earlier_31_90d: list[float] = []
    for r in rows:
        p = float(r["price_cny"])
        ts = int(r["published_ts"])
        age_d = (now - ts) / 86400.0
        day = datetime.fromtimestamp(ts, tz=_CN_TZ).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append(p)
        if age_d <= 7:
            recent_7d.append(p)
        elif age_d <= 30:
            prev_8_30d.append(p)
        else:
            earlier_31_90d.append(p)

    # Compare recent vs earlier median when both windows have >= 3 samples
    trend_label = "历史时间跨度较短，以近期行情水平为主"
    diff_pct = None
    compare_base = prev_8_30d if len(prev_8_30d) >= 3 else (earlier_31_90d if len(earlier_31_90d) >= 3 else [])
    if len(recent_7d) >= 3 and len(compare_base) >= 3:
        m_now = statistics.median(recent_7d)
        m_prev = statistics.median(compare_base)
        if m_prev > 0:
            diff_pct = round((m_now - m_prev) * 100.0 / m_prev, 1)
            if diff_pct >= 8:
                trend_label = f"近期呈上涨趋势（近7天中位价较前期 +{diff_pct}%）"
            elif diff_pct <= -8:
                trend_label = f"近期呈下降趋势（近7天中位价较前期 {diff_pct}%）"
            else:
                trend_label = f"近期价格基本平稳（波动 {diff_pct:+.1f}%）"

    day_series = []
    for day in sorted(by_day.keys())[-14:]:
        vals = sorted(by_day[day])
        day_series.append(
            {
                "date": day,
                "count": len(vals),
                "min": round(vals[0], 1),
                "median": round(statistics.median(vals), 1),
                "max": round(vals[-1], 1),
            }
        )

    return {
        "total_priced": len(prices_all),
        "span_days": span_days,
        "min_price": round(prices_all[0], 1),
        "median_price": round(statistics.median(prices_all), 1),
        "avg_price": round(sum(prices_all) / len(prices_all), 1),
        "max_price": round(prices_all[-1], 1),
        "recent_7d_count": len(recent_7d),
        "recent_7d_median": round(statistics.median(recent_7d), 1) if recent_7d else None,
        "prev_30d_count": len(prev_8_30d),
        "prev_30d_median": round(statistics.median(prev_8_30d), 1) if prev_8_30d else None,
        "diff_pct": diff_pct,
        "trend_label": trend_label,
        "daily_series": day_series,
    }
