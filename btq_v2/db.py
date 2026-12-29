from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


YEARLY_SUFFIX_RE = re.compile(r"^(.*?)(20\d{2})$")
YEARLY_HINT_RE = re.compile(r"(涨知识|看财经|合集|动态|周报|月报|日记).*?(20\d{2})")


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS collections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    slug TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_id TEXT NOT NULL DEFAULT '',
    uploader TEXT NOT NULL DEFAULT '',
    sort_mode TEXT NOT NULL DEFAULT 'date_asc',
    last_synced_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    external_id TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'bilibili',
    source_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    uploader TEXT NOT NULL DEFAULT '',
    duration_seconds REAL,
    duration_label TEXT NOT NULL DEFAULT '--:--',
    published_at TEXT NOT NULL DEFAULT '',
    episode_order INTEGER,
    source_index INTEGER,
    playlist_item INTEGER,
    state TEXT NOT NULL DEFAULT 'discovered',
    progress INTEGER NOT NULL DEFAULT 0,
    error_message TEXT NOT NULL DEFAULT '',
    audio_path TEXT NOT NULL DEFAULT '',
    audio_pruned INTEGER NOT NULL DEFAULT 0,
    audio_size_bytes INTEGER NOT NULL DEFAULT 0,
    ir_path TEXT NOT NULL DEFAULT '',
    output_md_path TEXT NOT NULL DEFAULT '',
    legacy_docx_path TEXT NOT NULL DEFAULT '',
    transcript_engine TEXT NOT NULL DEFAULT '',
    char_count INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(collection_id, external_id)
);

CREATE INDEX IF NOT EXISTS idx_items_collection ON items(collection_id);
CREATE INDEX IF NOT EXISTS idx_items_state ON items(state);
CREATE INDEX IF NOT EXISTS idx_items_external_id ON items(external_id);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    collection_id INTEGER REFERENCES collections(id) ON DELETE SET NULL,
    item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT 'queued',
    progress INTEGER NOT NULL DEFAULT 0,
    error_message TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL
);

CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_job_logs_job ON job_logs(job_id, id);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    item_id UNINDEXED,
    collection_name,
    title,
    uploader,
    body,
    tokenize='unicode61'
);
"""


DEFAULT_APP_SETTINGS: dict[str, Any] = {
    "audio_retention": "keep_all",
    "default_engine": "tingwu",
    "download_concurrency": 2,
    "auto_export_md": True,
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_model": "deepseek-chat",
}


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.session() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_columns(conn)
            now = time.time()
            for key, value in DEFAULT_APP_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO app_settings(key, value, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(value, ensure_ascii=False), now),
                )

    @staticmethod
    def _migrate_columns(conn: sqlite3.Connection) -> None:
        col_names = {r["name"] for r in conn.execute("PRAGMA table_info(collections)").fetchall()}
        if "glossary_hints" not in col_names:
            conn.execute("ALTER TABLE collections ADD COLUMN glossary_hints TEXT NOT NULL DEFAULT ''")
        if "speaker_mode" not in col_names:
            conn.execute("ALTER TABLE collections ADD COLUMN speaker_mode TEXT NOT NULL DEFAULT 'single'")
        if "group_name" not in col_names:
            conn.execute("ALTER TABLE collections ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")
        if "pinned" not in col_names:
            conn.execute("ALTER TABLE collections ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        if "display_order" not in col_names:
            conn.execute("ALTER TABLE collections ADD COLUMN display_order INTEGER")

        item_names = {r["name"] for r in conn.execute("PRAGMA table_info(items)").fetchall()}
        if "polished_ir_path" not in item_names:
            conn.execute("ALTER TABLE items ADD COLUMN polished_ir_path TEXT NOT NULL DEFAULT ''")
        if "polished_model" not in item_names:
            conn.execute("ALTER TABLE items ADD COLUMN polished_model TEXT NOT NULL DEFAULT ''")
        if "polished_at" not in item_names:
            conn.execute("ALTER TABLE items ADD COLUMN polished_at REAL")
        if "tingwu_trans_id" not in item_names:
            conn.execute("ALTER TABLE items ADD COLUMN tingwu_trans_id TEXT NOT NULL DEFAULT ''")

    # ---------- Settings ----------
    def get_settings(self) -> dict[str, Any]:
        with self.session() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        result = dict(DEFAULT_APP_SETTINGS)
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                result[row["key"]] = row["value"]
        return result

    def set_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self.session() as conn:
            for key, value in updates.items():
                if value is None:
                    continue
                conn.execute(
                    """
                    INSERT INTO app_settings(key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(value, ensure_ascii=False), now),
                )
        return self.get_settings()

    # ---------- Collections ----------
    @staticmethod
    def _sort_collections(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Group-aware, stable ordering: pinned -> custom display_order -> systematic courses -> yearly series (desc)."""
        # Detect multi-year series within each group (e.g. 奇衡涨知识2026..2020)
        by_group: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            g = str(r.get("group_name") or "").strip() or "未归类"
            r["group_name"] = g
            r["pinned"] = bool(r.get("pinned"))
            by_group.setdefault(g, []).append(r)

        def yearly_info(name: str, group_cols: list[dict[str, Any]]) -> tuple[int, int]:
            """Return (is_yearly_bucket, -year) so systematic courses (0) come before yearly series (1, newest first)."""
            clean = name.strip()
            m_hint = YEARLY_HINT_RE.search(clean)
            if m_hint:
                return (1, -int(m_hint.group(2)))
            m_suf = YEARLY_SUFFIX_RE.match(clean)
            if m_suf:
                prefix = re.sub(r"[\s\-_·:：]+$", "", m_suf.group(1))
                same_prefix = sum(
                    1
                    for other in group_cols
                    if (om := YEARLY_SUFFIX_RE.match(str(other.get("name") or "").strip()))
                    and re.sub(r"[\s\-_·:：]+$", "", om.group(1)) == prefix
                )
                if same_prefix >= 2:
                    return (1, -int(m_suf.group(2)))
            return (0, 0)

        def group_sort_key(item: tuple[str, list[dict[str, Any]]]) -> tuple[Any, ...]:
            gname, gcols = item
            is_misc = 1 if gname in {"未归类", "本地导入", "收件箱"} else 0
            has_pin = 0 if any(c.get("pinned") for c in gcols) else 1
            total_items = sum(int(c.get("item_count") or 0) for c in gcols)
            return (is_misc, has_pin, -total_items, gname.lower())

        ordered: list[dict[str, Any]] = []
        for _gname, gcols in sorted(by_group.items(), key=group_sort_key):
            gcols.sort(
                key=lambda c: (
                    0 if c.get("pinned") else 1,
                    0 if c.get("display_order") is not None else 1,
                    int(c["display_order"]) if c.get("display_order") is not None else 0,
                    *yearly_info(str(c.get("name") or ""), gcols),
                    str(c.get("first_published_at") or "9999-99-99"),
                    int(c.get("id") or 0),
                )
            )
            ordered.extend(gcols)
        return ordered

    def list_collections(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT
                    c.*,
                    COUNT(i.id) AS item_count,
                    SUM(CASE WHEN i.state = 'done' THEN 1 ELSE 0 END) AS done_count,
                    SUM(CASE WHEN i.state = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                    SUM(CASE WHEN i.state IN ('queued', 'fetching_audio', 'transcribing', 'rendering') THEN 1 ELSE 0 END) AS active_count,
                    SUM(CASE WHEN i.audio_path != '' AND i.audio_pruned = 0 THEN 1 ELSE 0 END) AS audio_count,
                    COALESCE(SUM(CASE WHEN i.audio_pruned = 0 THEN i.audio_size_bytes ELSE 0 END), 0) AS audio_bytes,
                    COALESCE(SUM(i.char_count), 0) AS total_chars,
                    MIN(NULLIF(i.published_at, '')) AS first_published_at,
                    (
                        SELECT i2.uploader
                        FROM items i2
                        WHERE i2.collection_id = c.id AND i2.uploader != ''
                        GROUP BY i2.uploader
                        ORDER BY COUNT(*) DESC
                        LIMIT 1
                    ) AS inferred_uploader
                FROM collections c
                LEFT JOIN items i ON i.collection_id = c.id
                GROUP BY c.id
                """
            ).fetchall()
        decoded: list[dict[str, Any]] = []
        for row in rows:
            d = dict(row)
            inferred = str(d.pop("inferred_uploader", "") or "").strip()
            if not str(d.get("group_name") or "").strip():
                d["group_name"] = str(d.get("uploader") or "").strip() or inferred or "未归类"
            decoded.append(d)
        return self._sort_collections(decoded)

    def get_collection(self, collection_id: int) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
        return dict(row) if row else None

    def get_collection_by_name(self, name: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM collections WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else None

    def ensure_collection(
        self,
        name: str,
        *,
        slug: str,
        description: str = "",
        source_url: str = "",
        source_type: str = "manual",
        source_id: str = "",
        uploader: str = "",
        group_name: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        effective_group = group_name.strip() or uploader.strip()
        with self.session() as conn:
            existing = conn.execute("SELECT * FROM collections WHERE name = ?", (name,)).fetchone()
            if existing:
                updates: dict[str, Any] = {"updated_at": now}
                if source_url and not existing["source_url"]:
                    updates["source_url"] = source_url
                if source_type and existing["source_type"] == "manual" and source_type != "manual":
                    updates["source_type"] = source_type
                if source_id and not existing["source_id"]:
                    updates["source_id"] = source_id
                if uploader and not existing["uploader"]:
                    updates["uploader"] = uploader
                if effective_group and not existing["group_name"]:
                    updates["group_name"] = effective_group
                set_clause = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(
                    f"UPDATE collections SET {set_clause} WHERE id = ?",
                    (*updates.values(), existing["id"]),
                )
                row = conn.execute("SELECT * FROM collections WHERE id = ?", (existing["id"],)).fetchone()
                return dict(row)

            cur = conn.execute(
                """
                INSERT INTO collections(name, slug, description, source_url, source_type, source_id, uploader, group_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (name, slug, description, source_url, source_type, source_id, uploader, effective_group, now, now),
            )
            row = conn.execute("SELECT * FROM collections WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_collection(self, collection_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        if not fields:
            return self.get_collection(collection_id)
        allowed = {
            "name",
            "slug",
            "description",
            "source_url",
            "source_type",
            "source_id",
            "uploader",
            "group_name",
            "pinned",
            "display_order",
            "sort_mode",
            "last_synced_at",
            "glossary_hints",
            "speaker_mode",
        }
        payload: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "display_order":
                payload[k] = v  # allow None to reset custom order
            elif k == "pinned" and v is not None:
                payload[k] = 1 if v else 0
            elif v is not None:
                payload[k] = v
        if not payload:
            return self.get_collection(collection_id)
        payload["updated_at"] = time.time()
        set_clause = ", ".join(f"{k} = ?" for k in payload)
        with self.session() as conn:
            conn.execute(f"UPDATE collections SET {set_clause} WHERE id = ?", (*payload.values(), collection_id))
            row = conn.execute("SELECT * FROM collections WHERE id = ?", (collection_id,)).fetchone()
        return dict(row) if row else None

    def reorder_collections(self, ordered_ids: list[int], *, group_name: str | None = None) -> list[dict[str, Any]]:
        now = time.time()
        clean_group = group_name.strip() if isinstance(group_name, str) else None
        with self.session() as conn:
            for idx, col_id in enumerate(ordered_ids, start=1):
                if clean_group is not None:
                    conn.execute(
                        "UPDATE collections SET group_name = ?, display_order = ?, updated_at = ? WHERE id = ?",
                        (clean_group, idx, now, col_id),
                    )
                else:
                    conn.execute(
                        "UPDATE collections SET display_order = ?, updated_at = ? WHERE id = ?",
                        (idx, now, col_id),
                    )
        return self.list_collections()

    def delete_collection(self, collection_id: int) -> bool:
        with self.session() as conn:
            item_ids = [r["id"] for r in conn.execute("SELECT id FROM items WHERE collection_id = ?", (collection_id,)).fetchall()]
            for item_id in item_ids:
                conn.execute("DELETE FROM items_fts WHERE item_id = ?", (item_id,))
            cur = conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))
            return cur.rowcount > 0

    # ---------- Items ----------
    def list_items(
        self,
        *,
        collection_id: int | None = None,
        state: str | None = None,
        query: str | None = None,
        sort_mode: str | None = None,
    ) -> list[dict[str, Any]]:
        effective_sort = sort_mode
        if effective_sort is None and collection_id is not None:
            col = self.get_collection(collection_id)
            effective_sort = str((col or {}).get("sort_mode") or "date_asc")
        if effective_sort not in {"date_asc", "date_desc", "smart", "source"}:
            effective_sort = "date_asc"

        sql = """
            SELECT i.*, c.name AS collection_name, c.slug AS collection_slug
            FROM items i
            JOIN collections c ON c.id = i.collection_id
            WHERE 1=1
        """
        params: list[Any] = []
        if collection_id is not None:
            sql += " AND i.collection_id = ?"
            params.append(collection_id)
        if state == "pending":
            sql += " AND i.state != 'done'"
        elif state == "error":
            sql += " AND i.state = 'failed'"
        elif state and state != "all":
            sql += " AND i.state = ?"
            params.append(state)
        if query:
            like = f"%{query.strip()}%"
            sql += " AND (i.title LIKE ? OR i.external_id LIKE ? OR i.uploader LIKE ? OR c.name LIKE ?)"
            params.extend([like, like, like, like])

        if effective_sort == "date_desc":
            sql += " ORDER BY CASE WHEN i.published_at = '' THEN 1 ELSE 0 END ASC, i.published_at DESC, COALESCE(i.episode_order, -1) DESC, i.id DESC"
        elif effective_sort == "smart":
            sql += " ORDER BY COALESCE(i.episode_order, 999999) ASC, CASE WHEN i.published_at = '' THEN 1 ELSE 0 END ASC, i.published_at ASC, i.id ASC"
        elif effective_sort == "source":
            sql += " ORDER BY COALESCE(i.source_index, 999999) ASC, i.published_at ASC, i.id ASC"
        else:
            sql += " ORDER BY CASE WHEN i.published_at = '' THEN 1 ELSE 0 END ASC, i.published_at ASC, COALESCE(i.episode_order, 999999) ASC, i.id ASC"

        with self.session() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_item(self, item_id: int) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute(
                """
                SELECT i.*, c.name AS collection_name, c.slug AS collection_slug, c.glossary_hints AS collection_glossary_hints
                FROM items i
                JOIN collections c ON c.id = i.collection_id
                WHERE i.id = ?
                """,
                (item_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_item_by_external_id(self, collection_id: int, external_id: str) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute(
                "SELECT * FROM items WHERE collection_id = ? AND external_id = ?",
                (collection_id, external_id),
            ).fetchone()
        return dict(row) if row else None

    def upsert_item(self, collection_id: int, external_id: str, fields: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        now = time.time()
        with self.session() as conn:
            existing = conn.execute(
                "SELECT * FROM items WHERE collection_id = ? AND external_id = ?",
                (collection_id, external_id),
            ).fetchone()
            if existing:
                updatable = {
                    k: v
                    for k, v in fields.items()
                    if k not in {"id", "collection_id", "external_id", "created_at"} and v is not None
                }
                if updatable:
                    updatable["updated_at"] = now
                    clause = ", ".join(f"{k} = ?" for k in updatable)
                    conn.execute(f"UPDATE items SET {clause} WHERE id = ?", (*updatable.values(), existing["id"]))
                row = conn.execute("SELECT * FROM items WHERE id = ?", (existing["id"],)).fetchone()
                return dict(row), False

            defaults: dict[str, Any] = {
                "collection_id": collection_id,
                "external_id": external_id,
                "source_type": "bilibili",
                "source_url": "",
                "title": "未命名条目",
                "uploader": "",
                "duration_seconds": None,
                "duration_label": "--:--",
                "published_at": "",
                "episode_order": None,
                "source_index": None,
                "playlist_item": None,
                "state": "discovered",
                "progress": 0,
                "error_message": "",
                "audio_path": "",
                "audio_pruned": 0,
                "audio_size_bytes": 0,
                "ir_path": "",
                "output_md_path": "",
                "legacy_docx_path": "",
                "transcript_engine": "",
                "char_count": 0,
                "created_at": now,
                "updated_at": now,
            }
            for k, v in fields.items():
                if k in defaults and v is not None:
                    defaults[k] = v
            cols = ", ".join(defaults.keys())
            placeholders = ", ".join("?" for _ in defaults)
            cur = conn.execute(f"INSERT INTO items({cols}) VALUES ({placeholders})", tuple(defaults.values()))
            conn.execute("UPDATE collections SET updated_at = ? WHERE id = ?", (now, collection_id))
            row = conn.execute("SELECT * FROM items WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row), True

    def update_item(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "collection_id",
            "title",
            "uploader",
            "source_url",
            "duration_seconds",
            "duration_label",
            "published_at",
            "episode_order",
            "source_index",
            "playlist_item",
            "state",
            "progress",
            "error_message",
            "audio_path",
            "audio_pruned",
            "audio_size_bytes",
            "ir_path",
            "polished_ir_path",
            "polished_model",
            "polished_at",
            "output_md_path",
            "legacy_docx_path",
            "transcript_engine",
            "tingwu_trans_id",
            "char_count",
        }
        payload = {k: v for k, v in fields.items() if k in allowed}
        if not payload:
            return self.get_item(item_id)
        payload["updated_at"] = time.time()
        clause = ", ".join(f"{k} = ?" for k in payload)
        with self.session() as conn:
            conn.execute(f"UPDATE items SET {clause} WHERE id = ?", (*payload.values(), item_id))
            row = conn.execute(
                """
                SELECT i.*, c.name AS collection_name, c.slug AS collection_slug
                FROM items i JOIN collections c ON c.id = i.collection_id
                WHERE i.id = ?
                """,
                (item_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_item(self, item_id: int) -> bool:
        with self.session() as conn:
            conn.execute("DELETE FROM items_fts WHERE item_id = ?", (item_id,))
            cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            return cur.rowcount > 0

    # ---------- Full-Text Search (FTS5) ----------
    def index_transcript_fts(self, item_id: int, collection_name: str, title: str, uploader: str, body: str) -> None:
        with self.session() as conn:
            conn.execute("DELETE FROM items_fts WHERE item_id = ?", (item_id,))
            conn.execute(
                "INSERT INTO items_fts(item_id, collection_name, title, uploader, body) VALUES (?, ?, ?, ?, ?)",
                (item_id, collection_name, title, uploader, body),
            )

    def search_fulltext(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        cleaned = query.strip()
        if not cleaned:
            return []
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in cleaned)
        with self.session() as conn:
            if not has_cjk:
                safe_fts = '"' + cleaned.replace('"', '""') + '"'
                try:
                    rows = conn.execute(
                        """
                        SELECT
                            f.item_id,
                            i.collection_id,
                            c.name AS collection_name,
                            i.title,
                            i.uploader,
                            i.external_id,
                            i.state,
                            i.char_count,
                            snippet(items_fts, 4, '<mark>', '</mark>', '…', 24) AS snippet
                        FROM items_fts f
                        JOIN items i ON i.id = f.item_id
                        JOIN collections c ON c.id = i.collection_id
                        WHERE items_fts MATCH ?
                        ORDER BY bm25(items_fts)
                        LIMIT ?
                        """,
                        (safe_fts, limit),
                    ).fetchall()
                    if rows:
                        return [dict(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            # Exact substring match with highlighted excerpt (handles 2-char CJK words like 止损/仓位 accurately)
            like = f"%{cleaned}%"
            rows = conn.execute(
                """
                SELECT
                    f.item_id,
                    i.collection_id,
                    c.name AS collection_name,
                    i.title,
                    i.uploader,
                    i.external_id,
                    i.state,
                    i.char_count,
                    f.body
                FROM items_fts f
                JOIN items i ON i.id = f.item_id
                JOIN collections c ON c.id = i.collection_id
                WHERE f.body LIKE ? OR f.title LIKE ? OR f.collection_name LIKE ?
                ORDER BY
                    CASE WHEN f.title LIKE ? THEN 0 ELSE 1 END,
                    i.char_count DESC
                LIMIT ?
                """,
                (like, like, like, like, limit),
            ).fetchall()

        results: list[dict[str, Any]] = []
        lower_q = cleaned.lower()
        for row in rows:
            data = dict(row)
            body = str(data.pop("body", ""))
            pos = body.lower().find(lower_q)
            if pos >= 0:
                start = max(0, pos - 42)
                end = min(len(body), pos + len(cleaned) + 88)
                prefix = "…" if start > 0 else ""
                suffix = "…" if end < len(body) else ""
                excerpt = body[start:end].replace("\n", " ")
                # Escape HTML before inserting <mark>
                safe_excerpt = (
                    excerpt.replace("&", "&amp;")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;")
                )
                safe_q = cleaned.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                idx = safe_excerpt.lower().find(safe_q.lower())
                if idx >= 0:
                    safe_excerpt = (
                        safe_excerpt[:idx]
                        + "<mark>"
                        + safe_excerpt[idx : idx + len(safe_q)]
                        + "</mark>"
                        + safe_excerpt[idx + len(safe_q) :]
                    )
                data["snippet"] = f"{prefix}{safe_excerpt}{suffix}"
            else:
                safe_head = body[:120].replace("\n", " ").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                data["snippet"] = safe_head
            results.append(data)
        return results

    # ---------- Jobs & Logs ----------
    def create_job(
        self,
        job_id: str,
        *,
        kind: str,
        title: str,
        collection_id: int | None = None,
        item_id: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO jobs(id, kind, collection_id, item_id, title, status, stage, progress, meta_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'queued', 'queued', 0, ?, ?, ?)
                """,
                (job_id, kind, collection_id, item_id, title, json.dumps(meta or {}, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._decode_job(row)

    def update_job(self, job_id: str, **changes: Any) -> dict[str, Any] | None:
        allowed = {"status", "stage", "progress", "error_message", "finished_at"}
        payload = {k: v for k, v in changes.items() if k in allowed}
        if not payload:
            return self.get_job(job_id)
        payload["updated_at"] = time.time()
        clause = ", ".join(f"{k} = ?" for k in payload)
        with self.session() as conn:
            conn.execute(f"UPDATE jobs SET {clause} WHERE id = ?", (*payload.values(), job_id))
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._decode_job(row) if row else None

    def append_job_log(self, job_id: str, message: str, level: str = "info") -> None:
        with self.session() as conn:
            conn.execute(
                "INSERT INTO job_logs(job_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (job_id, level, message, time.time()),
            )

    def get_job(self, job_id: str, *, include_logs: bool = True) -> dict[str, Any] | None:
        with self.session() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            job = self._decode_job(row)
            if include_logs:
                logs = conn.execute(
                    "SELECT id, level, message, created_at FROM job_logs WHERE job_id = ? ORDER BY id ASC LIMIT 500",
                    (job_id,),
                ).fetchall()
                job["logs"] = [dict(r) for r in logs]
        return job

    def list_jobs(self, limit: int = 80) -> list[dict[str, Any]]:
        with self.session() as conn:
            rows = conn.execute(
                """
                SELECT j.*, i.state AS item_state, i.collection_id AS item_collection_id, c.name AS collection_name
                FROM jobs j
                LEFT JOIN items i ON i.id = j.item_id
                LEFT JOIN collections c ON c.id = COALESCE(j.collection_id, i.collection_id)
                ORDER BY j.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            jobs = []
            for row in rows:
                job = self._decode_job(row)
                last_log = conn.execute(
                    "SELECT message, level, created_at FROM job_logs WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                    (job["id"],),
                ).fetchone()
                job["last_log"] = dict(last_log) if last_log else None
                job["resolved"] = bool(
                    job.get("status") in {"failed", "cancelled", "interrupted"}
                    and job.get("item_state") in {"done", "queued", "fetching_audio", "transcribing", "rendering"}
                )
                jobs.append(job)
        return jobs

    def mark_interrupted_jobs(self) -> int:
        now = time.time()
        with self.session() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'interrupted', stage = 'interrupted',
                    error_message = '服务重启导致任务中断，可点击重试继续',
                    updated_at = ?, finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (now, now),
            )
            conn.execute(
                """
                UPDATE items
                SET state = CASE WHEN audio_path != '' AND audio_pruned = 0 THEN 'audio_ready' ELSE 'failed' END,
                    error_message = CASE WHEN audio_path != '' THEN '' ELSE '服务重启中断，请重试' END,
                    updated_at = ?
                WHERE state IN ('queued', 'fetching_audio', 'transcribing', 'rendering')
                """,
                (now,),
            )
            return cur.rowcount

    def clear_finished_jobs(self) -> int:
        with self.session() as conn:
            cur = conn.execute("DELETE FROM jobs WHERE status IN ('completed', 'failed', 'cancelled', 'interrupted')")
            return cur.rowcount

    def summary_stats(self) -> dict[str, Any]:
        with self.session() as conn:
            row = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM collections) AS collection_count,
                    COUNT(*) AS item_count,
                    SUM(CASE WHEN state = 'done' THEN 1 ELSE 0 END) AS done_count,
                    SUM(CASE WHEN state = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                    SUM(CASE WHEN state IN ('queued', 'fetching_audio', 'transcribing', 'rendering') THEN 1 ELSE 0 END) AS active_count,
                    SUM(CASE WHEN audio_path != '' AND audio_pruned = 0 THEN 1 ELSE 0 END) AS audio_count,
                    SUM(CASE WHEN audio_pruned = 1 THEN 1 ELSE 0 END) AS pruned_count,
                    COALESCE(SUM(CASE WHEN audio_pruned = 0 THEN audio_size_bytes ELSE 0 END), 0) AS audio_bytes,
                    COALESCE(SUM(char_count), 0) AS total_chars
                FROM items
                """
            ).fetchone()
            active_jobs = conn.execute(
                "SELECT COUNT(*) AS cnt FROM jobs WHERE status IN ('queued', 'running')"
            ).fetchone()["cnt"]
        data = dict(row)
        data["active_jobs"] = active_jobs
        return data

    @staticmethod
    def _decode_job(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["meta"] = json.loads(data.pop("meta_json", "{}") or "{}")
        except json.JSONDecodeError:
            data["meta"] = {}
        return data
