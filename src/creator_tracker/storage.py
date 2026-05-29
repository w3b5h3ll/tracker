from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import TrackedItem


class Storage:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            create table if not exists items (
              id integer primary key autoincrement,
              source_id text not null,
              source_name text not null,
              title text not null,
              url text not null,
              author text,
              content text,
              published_at text,
              content_hash text not null,
              tags_json text not null,
              raw_json text not null,
              summary text,
              summary_version text,
              notified_at text,
              created_at text not null default current_timestamp,
              unique(source_id, url),
              unique(source_id, content_hash)
            )
            """
        )
        self._add_column_if_missing("items", "summary", "text")
        self._add_column_if_missing("items", "summary_version", "text")
        self._add_column_if_missing("items", "notified_at", "text")
        self.conn.commit()

    def _add_column_if_missing(self, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in self.conn.execute(f"pragma table_info({table})")}
        if column not in columns:
            self.conn.execute(f"alter table {table} add column {column} {definition}")

    def insert_new(self, item: TrackedItem) -> bool:
        content_hash = hash_item(item)
        try:
            self.conn.execute(
                """
                insert into items (
                  source_id, source_name, title, url, author, content, published_at,
                  content_hash, tags_json, raw_json
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.source_id,
                    item.source_name,
                    item.title,
                    item.url,
                    item.author,
                    item.content,
                    item.published_iso(),
                    content_hash,
                    json.dumps(item.tags, ensure_ascii=False),
                    json.dumps(item.raw, ensure_ascii=False, default=str),
                ),
            )
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def update_summary(self, item: TrackedItem, summary: str, version: str | None = None) -> None:
        self.conn.execute(
            """
            update items
            set summary = ?, summary_version = ?, notified_at = ?
            where source_id = ? and url = ?
            """,
            (
                summary,
                version,
                datetime.now(timezone.utc).isoformat(),
                item.source_id,
                item.url,
            ),
        )
        self.conn.commit()

    def update_content(self, item: TrackedItem) -> None:
        self.conn.execute(
            """
            update items
            set content = ?, raw_json = ?
            where source_id = ? and url = ?
            """,
            (
                item.content,
                json.dumps(item.raw, ensure_ascii=False, default=str),
                item.source_id,
                item.url,
            ),
        )
        self.conn.commit()

    def summary_for_item(self, item: TrackedItem) -> tuple[str | None, str | None]:
        row = self.conn.execute(
            """
            select summary, summary_version
            from items
            where source_id = ? and url = ?
            """,
            (item.source_id, item.url),
        ).fetchone()
        if not row:
            return None, None
        return normalize_summary(row["summary"]), row["summary_version"]

    def list_items(self, limit: int = 100, source_id: str | None = None) -> list[dict[str, Any]]:
        where = "where source_id = ?" if source_id else ""
        params: tuple[Any, ...]
        params = (source_id, limit) if source_id else (limit,)
        rows = self.conn.execute(
            f"""
            select id, source_id, source_name, title, url, author, content, published_at,
                   tags_json, summary, summary_version, created_at, notified_at
            from items
            {where}
            order by coalesce(published_at, created_at) desc, id desc
            limit ?
            """,
            params,
        ).fetchall()
        return [row_to_item(row) for row in rows]

    def stats(self) -> dict[str, Any]:
        total = self.conn.execute("select count(*) as count from items").fetchone()["count"]
        sources = self.conn.execute(
            "select count(distinct source_id) as count from items"
        ).fetchone()["count"]
        latest = self.conn.execute("select max(created_at) as value from items").fetchone()["value"]
        return {"total_items": total, "sources_with_items": sources, "latest_item_at": latest}

    def prune_source_items(self, source_id: str, keep: int) -> int:
        rows = self.conn.execute(
            """
            select id
            from items
            where source_id = ?
            order by coalesce(published_at, created_at) desc, id desc
            limit -1 offset ?
            """,
            (source_id, keep),
        ).fetchall()
        ids = [row["id"] for row in rows]
        if not ids:
            return 0

        placeholders = ",".join("?" for _ in ids)
        cursor = self.conn.execute(f"delete from items where id in ({placeholders})", ids)
        self.conn.commit()
        return cursor.rowcount


def row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "source_id": row["source_id"],
        "source_name": row["source_name"],
        "title": row["title"],
        "url": row["url"],
        "author": row["author"],
        "content": row["content"],
        "published_at": row["published_at"],
        "tags": json.loads(row["tags_json"] or "[]"),
        "summary": normalize_summary(row["summary"]),
        "summary_version": row["summary_version"],
        "created_at": row["created_at"],
        "notified_at": row["notified_at"],
    }


def normalize_summary(value: str | None) -> str | None:
    if not value:
        return None

    # Older versions stored the whole notification message in summary.
    # Hide that legacy shape so the UI only shows clean AI summaries.
    if value.startswith("[") and "\nhttp" in value:
        return None

    return value


def hash_item(item: TrackedItem) -> str:
    payload = "\n".join(
        [
            item.source_id,
            item.url,
            item.published_iso() or "",
            item.title,
            item.content[:2000],
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
