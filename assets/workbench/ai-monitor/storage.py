"""SQLite 去重、历史存储和推送状态管理。

去重同时使用规范化 URL 与规范化标题；任一字段命中历史记录即视为同一
热点。所有数据库操作均通过 ``aiosqlite`` 执行，并由进程内异步锁串行化。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiosqlite

TRACKING_QUERY_PREFIXES = ("utm_",)
TRACKING_QUERY_KEYS = {"ref", "source", "spm", "fbclid", "gclid"}


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_url(url: str | None) -> str:
    """移除追踪参数、片段和多余斜杠后规范化 URL。"""

    value = (url or "").strip()
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if not parts.scheme or not parts.netloc:
            return value.casefold().rstrip("/")
        query = [
            (key, val)
            for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if key.casefold() not in TRACKING_QUERY_KEYS
            and not key.casefold().startswith(TRACKING_QUERY_PREFIXES)
        ]
        path = parts.path.rstrip("/") or "/"
        host = parts.netloc.casefold()
        if host == "github.com":
            path = path.casefold()
        if host in {"aihot.news", "aihot.virxact.com"}:
            host = "aihot.news"
        return urlunsplit(
            (
                parts.scheme.casefold(),
                host,
                path,
                urlencode(query),
                "",
            )
        )
    except ValueError:
        return value.casefold().rstrip("/")


def normalize_title(title: str | None) -> str:
    """保留中英文与数字，去除标点和空白差异。"""

    value = (title or "").casefold().strip()
    return "".join(re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", value))


def make_dedup_key(item: dict[str, Any]) -> str:
    """生成稳定内容指纹，URL 优先。"""

    url_key = normalize_url(str(item.get("url") or ""))
    title_key = normalize_title(str(item.get("title") or ""))
    material = f"url:{url_key}" if url_key else f"title:{title_key}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def item_url_keys(item: dict[str, Any]) -> list[str]:
    """只合并明确的原文链接；正文中的任意仓库链接不视为同一事件。"""
    raw = item.get("raw") or {}
    candidates = [item.get("url"), raw.get("original_url"), *item.get("_url_aliases", [])]
    return list(dict.fromkeys(key for value in candidates if (key := normalize_url(str(value or "")))))


def deduplicate_batch(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """在写库前按 URL 或标题去重，并合并来源列表。"""

    results: list[dict[str, Any]] = []
    by_url: dict[str, dict[str, Any]] = {}
    by_title: dict[str, dict[str, Any]] = {}

    for item in items:
        url_keys = item_url_keys(item)
        url_key = url_keys[0] if url_keys else ""
        title_key = normalize_title(str(item.get("title") or ""))
        existing = next((by_url[key] for key in url_keys if key in by_url), None) or (
            by_title.get(title_key) if title_key else None
        )
        if existing is None:
            copied = dict(item)
            copied.setdefault("raw", {})
            copied["_observed_sources"] = [str(item.get("source") or "unknown")]
            copied["_url_aliases"] = url_keys
            results.append(copied)
            for key in url_keys:
                by_url[key] = copied
            if title_key:
                by_title[title_key] = copied
            continue

        sources = existing.setdefault("_observed_sources", [])
        source = str(item.get("source") or "unknown")
        if source not in sources:
            sources.append(source)
        for key in url_keys:
            by_url[key] = existing
            if key not in existing["_url_aliases"]:
                existing["_url_aliases"].append(key)
        if title_key:
            by_title[title_key] = existing
        # 不同平台的评分和星数不能相互混加。
        if existing.get("source") != item.get("source"):
            continue
        existing["stars"] = max(
            int(existing.get("stars") or 0),
            int(item.get("stars") or 0),
        )
        current_today = existing.get("stars_today")
        incoming_today = item.get("stars_today")
        if incoming_today is not None and (
            current_today is None or int(incoming_today) > int(current_today)
        ):
            existing["stars_today"] = incoming_today
        if not existing.get("description") and item.get("description"):
            existing["description"] = item["description"]

    return results


class Storage:
    """AI Monitor 的异步 SQLite 仓库。"""

    def __init__(self, database_path: Path | str) -> None:
        self.database_path = Path(database_path)
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        """创建数据库及索引。"""

        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;

                CREATE TABLE IF NOT EXISTS items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_key TEXT NOT NULL,
                    url_key TEXT NOT NULL DEFAULT '',
                    title_key TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    language TEXT,
                    published_at TEXT,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    score REAL NOT NULL DEFAULT 0,
                    raw_json TEXT NOT NULL,
                    pushed_at TEXT,
                    push_attempts INTEGER NOT NULL DEFAULT 0,
                    last_push_attempt_at TEXT,
                    push_error TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS ux_items_url_key
                ON items(url_key) WHERE url_key <> '';

                CREATE UNIQUE INDEX IF NOT EXISTS ux_items_title_key
                ON items(title_key) WHERE title_key <> '';

                CREATE INDEX IF NOT EXISTS ix_items_first_seen
                ON items(first_seen_at DESC);

                CREATE INDEX IF NOT EXISTS ix_items_score
                ON items(score DESC);

                CREATE TABLE IF NOT EXISTS daily_reports (
                    report_date TEXT PRIMARY KEY,
                    item_count INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    sent_at TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS url_aliases (
                    url_key TEXT PRIMARY KEY,
                    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS ix_url_aliases_item ON url_aliases(item_id);
                CREATE TABLE IF NOT EXISTS scan_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    summary_json TEXT NOT NULL
                );
                """
            )
            cursor = await db.execute("SELECT id, raw_json FROM items")
            for item_id, payload in await cursor.fetchall():
                for key in item_url_keys(json.loads(payload)):
                    await db.execute("INSERT OR IGNORE INTO url_aliases VALUES (?, ?)", (key, item_id))
            await db.commit()

    async def attach_first_seen(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """评分前附加首次发现时间，避免重复抓取重置新鲜度。"""
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            cursor = await db.execute("SELECT a.url_key, i.first_seen_at FROM url_aliases a JOIN items i ON i.id=a.item_id")
            times = dict(await cursor.fetchall())
        now = _utc_now_text()
        for item in items:
            item["_first_seen_at"] = next((times[key] for key in item_url_keys(item) if key in times), now)
        return items

    async def record_scan(self, summary: dict[str, Any]) -> None:
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.execute("INSERT INTO scan_runs(started_at, summary_json) VALUES (?, ?)",
                (summary["started_at"], json.dumps(summary, ensure_ascii=False)))
            await db.execute("DELETE FROM scan_runs WHERE id NOT IN (SELECT id FROM scan_runs ORDER BY id DESC LIMIT 540)")
            await db.commit()

    async def recent_titles(
        self,
        *,
        hours: int = 168,
        limit: int = 1000,
    ) -> list[str]:
        """返回历史标题，用于新颖度评分。"""

        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            cursor = await db.execute(
                """
                SELECT title FROM items
                WHERE first_seen_at >= ?
                ORDER BY first_seen_at DESC
                LIMIT ?
                """,
                (cutoff, limit),
            )
            rows = await cursor.fetchall()
        return [str(row[0]) for row in rows]

    async def upsert_items(
        self,
        items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """写入热点并返回本轮首次出现的条目。"""

        now = _utc_now_text()
        new_items: list[dict[str, Any]] = []

        async with self._lock, aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            try:
                for item in items:
                    url_key = normalize_url(str(item.get("url") or ""))
                    title_key = normalize_title(str(item.get("title") or ""))
                    if not url_key and not title_key:
                        continue

                    conditions: list[str] = []
                    params: list[Any] = []
                    if url_key:
                        conditions.append("url_key = ?")
                        params.append(url_key)
                    if title_key:
                        conditions.append("title_key = ?")
                        params.append(title_key)
                    aliases = item_url_keys(item)
                    if aliases:
                        conditions.append("id IN (SELECT item_id FROM url_aliases WHERE url_key IN (" + ",".join("?" for _ in aliases) + "))")
                        params.extend(aliases)
                    cursor = await db.execute(
                        f"""
                        SELECT id, score FROM items
                        WHERE {" OR ".join(conditions)}
                        LIMIT 1
                        """,
                        params,
                    )
                    existing = await cursor.fetchone()
                    payload = json.dumps(
                        item,
                        ensure_ascii=False,
                        default=str,
                        separators=(",", ":"),
                    )
                    score = float(item.get("score") or 0)

                    if existing is not None:
                        for key in aliases:
                            await db.execute("INSERT OR IGNORE INTO url_aliases VALUES (?, ?)", (key, existing["id"]))
                        await db.execute(
                            """
                            UPDATE items
                            SET last_seen_at = ?,
                                score = CASE
                                    WHEN pushed_at IS NULL THEN ?
                                    ELSE score
                                END,
                                raw_json = CASE
                                    WHEN pushed_at IS NULL THEN ?
                                    ELSE raw_json
                                END,
                                description = CASE
                                    WHEN description = '' THEN ?
                                    ELSE description
                                END
                            WHERE id = ?
                            """,
                            (
                                now,
                                score,
                                payload,
                                str(item.get("description") or ""),
                                int(existing["id"]),
                            ),
                        )
                        continue

                    cursor = await db.execute(
                        """
                        INSERT INTO items (
                            dedup_key, url_key, title_key, source, title, url,
                            description, language, published_at,
                            first_seen_at, last_seen_at, score, raw_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            make_dedup_key(item),
                            url_key,
                            title_key,
                            str(item.get("source") or "unknown"),
                            str(item.get("title") or ""),
                            str(item.get("url") or ""),
                            str(item.get("description") or ""),
                            (
                                str(item["language"])
                                if item.get("language") is not None
                                else None
                            ),
                            str(item.get("published_at") or "") or None,
                            now,
                            now,
                            score,
                            payload,
                        ),
                    )
                    copied = dict(item)
                    copied["_storage_id"] = int(cursor.lastrowid)
                    for key in aliases:
                        await db.execute("INSERT OR IGNORE INTO url_aliases VALUES (?, ?)", (key, copied["_storage_id"]))
                    new_items.append(copied)
                await db.commit()
            except Exception:
                await db.rollback()
                raise

        return new_items

    async def pending_items(
        self,
        *,
        min_score: float,
        limit: int,
        retry_after_minutes: int = 30,
        max_attempts: int = 3,
    ) -> list[dict[str, Any]]:
        """返回尚未推送、达到阈值且允许重试的条目。"""

        retry_before = (
            datetime.now(timezone.utc) - timedelta(minutes=retry_after_minutes)
        ).isoformat()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT id, raw_json, score, first_seen_at, push_attempts,
                       push_error
                FROM items
                WHERE pushed_at IS NULL
                  AND score >= ?
                  AND push_attempts < ?
                  AND (
                      last_push_attempt_at IS NULL
                      OR last_push_attempt_at <= ?
                  )
                ORDER BY score DESC, first_seen_at DESC
                LIMIT ?
                """,
                (min_score, max_attempts, retry_before, limit),
            )
            rows = await cursor.fetchall()
            delivered = await db.execute("SELECT raw_json FROM items WHERE pushed_at IS NOT NULL")
            delivered_keys = {key for (payload,) in await delivered.fetchall()
                              for key in item_url_keys(json.loads(payload))}

        results: list[dict[str, Any]] = []
        seen_keys = set(delivered_keys)
        for row in rows:
            item = json.loads(str(row["raw_json"]))
            keys = item_url_keys(item)
            if seen_keys.intersection(keys):
                continue
            seen_keys.update(keys)
            item["score"] = float(row["score"])
            item["_storage_id"] = int(row["id"])
            item["_first_seen_at"] = str(row["first_seen_at"])
            item["_push_attempts"] = int(row["push_attempts"])
            item["_push_error"] = str(row["push_error"] or "")
            results.append(item)
        return results

    async def mark_pushed(self, item_ids: list[int]) -> None:
        """标记实际发送成功。"""

        if not item_ids:
            return
        placeholders = ",".join("?" for _ in item_ids)
        now = _utc_now_text()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.execute(
                f"""
                UPDATE items
                SET pushed_at = ?,
                    push_attempts = push_attempts + 1,
                    last_push_attempt_at = ?,
                    push_error = NULL
                WHERE id IN ({placeholders})
                """,
                (now, now, *item_ids),
            )
            await db.commit()

    async def mark_push_failed(
        self,
        item_ids: list[int],
        error: str,
    ) -> None:
        """记录发送失败，保留后续有限重试机会。"""

        if not item_ids:
            return
        placeholders = ",".join("?" for _ in item_ids)
        now = _utc_now_text()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.execute(
                f"""
                UPDATE items
                SET push_attempts = push_attempts + 1,
                    last_push_attempt_at = ?,
                    push_error = ?
                WHERE id IN ({placeholders})
                """,
                (now, error[:1000], *item_ids),
            )
            await db.commit()

    async def defer_push(
        self,
        item_ids: list[int],
        error: str,
    ) -> None:
        """记录微信会话暂不可用，但不消耗内容的有限重试次数。"""

        if not item_ids:
            return
        placeholders = ",".join("?" for _ in item_ids)
        now = _utc_now_text()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.execute(
                f"""
                UPDATE items
                SET last_push_attempt_at = ?,
                    push_error = ?
                WHERE id IN ({placeholders})
                """,
                (now, error[:1000], *item_ids),
            )
            await db.commit()

    async def daily_items(
        self,
        *,
        hours: int = 24,
        limit: int = 50,
        min_score: float = 0.0,
    ) -> list[dict[str, Any]]:
        """按分数返回过去指定时间内达到门槛的历史条目。"""

        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                SELECT id, raw_json, score FROM items
                WHERE first_seen_at >= ?
                  AND score >= ?
                ORDER BY score DESC, first_seen_at DESC
                LIMIT ?
                """,
                (cutoff, min_score, limit),
            )
            rows = await cursor.fetchall()

        items: list[dict[str, Any]] = []
        for row in rows:
            item = json.loads(str(row["raw_json"]))
            item["score"] = float(row["score"])
            item["_storage_id"] = int(row["id"])
            items.append(item)
        return items

    async def report_was_sent(self, report_date: str) -> bool:
        """检查某日早报是否已经实际发送。"""

        async with self._lock, aiosqlite.connect(self.database_path) as db:
            cursor = await db.execute(
                """
                SELECT 1 FROM daily_reports
                WHERE report_date = ? AND status = 'sent'
                """,
                (report_date,),
            )
            return await cursor.fetchone() is not None

    async def record_daily_report(
        self,
        report_date: str,
        *,
        item_count: int,
        status: str,
        error: str | None = None,
    ) -> None:
        """写入日报发送状态。"""

        sent_at = _utc_now_text() if status == "sent" else None
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.execute(
                """
                INSERT INTO daily_reports (
                    report_date, item_count, status, sent_at, error
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(report_date) DO UPDATE SET
                    item_count = excluded.item_count,
                    status = excluded.status,
                    sent_at = excluded.sent_at,
                    error = excluded.error
                """,
                (report_date, item_count, status, sent_at, error),
            )
            await db.commit()

    async def prune(self, retention_days: int) -> int:
        """删除超过保留期的历史数据，返回删除条数。"""

        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=retention_days)
        ).isoformat()
        async with self._lock, aiosqlite.connect(self.database_path) as db:
            await db.execute("PRAGMA foreign_keys=ON")
            cursor = await db.execute(
                "DELETE FROM items WHERE first_seen_at < ?",
                (cutoff,),
            )
            await db.commit()
            return max(0, int(cursor.rowcount))
