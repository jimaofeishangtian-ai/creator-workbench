"""Read the collector's SQLite database and publish a local daily JSON file."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from main import _select_diverse_items
from scorer import SCORING_VERSION, score_items
from storage import make_dedup_key
from timeline import effective_time, is_backfill, parse_time


SHANGHAI = ZoneInfo("Asia/Shanghai")


def public_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parts = urlsplit(value)
        sensitive = {"key", "token", "access_token", "api_key", "auth", "password", "signature"}
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and parts.username is None
            and not any(key.casefold() in sensitive for key, _ in parse_qsl(parts.query))
        ):
            return value
    except ValueError:
        pass
    return None


def build_digest(database: Path, as_of: datetime, *, min_score: float, limit: int) -> dict:
    end = as_of.astimezone(timezone.utc)
    start = end - timedelta(hours=24)
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        rows = db.execute(
            """SELECT first_seen_at, raw_json FROM items
            WHERE julianday(first_seen_at) <= julianday(?)
            ORDER BY score DESC, first_seen_at DESC, id""",
            (end.isoformat(),),
        ).fetchall()
        run = db.execute(
            """SELECT started_at, summary_json FROM scan_runs
            WHERE julianday(started_at) <= julianday(?)
            ORDER BY julianday(started_at) DESC, id DESC LIMIT 1""",
            (end.isoformat(),),
        ).fetchone()

    candidates = []
    seen = set()
    for first_seen_at, raw_json in rows:
        item = json.loads(raw_json)
        item["_first_seen_at"] = first_seen_at
        found_at = effective_time(item)
        if found_at is None or not start <= found_at <= end or is_backfill(item, now=end):
            continue
        raw = item.get("raw") or {}
        source_url = public_url(item.get("url"))
        url = public_url(raw.get("original_url")) or source_url
        if not url or not item.get("title"):
            continue
        identity = make_dedup_key({"url": url})
        if identity in seen:
            continue
        seen.add(identity)
        item["workbench_id"] = identity
        item["workbench_url"] = url
        item["workbench_source_url"] = source_url
        item["workbench_effective_at"] = found_at.isoformat()
        candidates.append(item)

    scored = score_items(candidates, now=end, preserve_novelty=True)
    selected = _select_diverse_items(
        [item for item in scored if item["score"] >= min_score], limit=limit
    )
    items = []
    for item in selected:
        raw = item.get("raw") or {}
        published = item.get("published_at")
        if item["source"] == "github" and raw.get("discovery_mode") != "github-search-created-7d":
            published = None
        if item["source"] == "aihot":
            published = raw.get("published_at")
        published_at = parse_time(published)
        items.append({
            "id": item["workbench_id"],
            "title": item["title"],
            "summary": str(item.get("description") or "")[:500],
            "creator_reason": item["creator_reason"],
            "url": item["workbench_url"],
            "source_url": item["workbench_source_url"],
            "source": item["source"],
            "published_at": published_at.isoformat() if published_at else None,
            "first_seen_at": item["_first_seen_at"],
            "effective_at": item["workbench_effective_at"],
            "score": item["score"],
        })

    latest_scan = parse_time(run[0]) if run else None
    scan = json.loads(run[1]) if run else {}
    source_counts = scan.get("source_counts", {})
    failed = sorted(scan.get("source_errors", {}))
    if not latest_scan or not (source_counts.keys() - set(failed)):
        status = "unavailable"
    elif end - latest_scan > timedelta(hours=6):
        status = "stale"
    elif failed or scan.get("aihot_partial_errors"):
        status = "partial"
    else:
        status = "ok"
    return {
        "schema_version": 1,
        "date": as_of.astimezone(SHANGHAI).date().isoformat(),
        "timezone": "Asia/Shanghai",
        "window_start": start.astimezone(SHANGHAI).isoformat(),
        "window_end": end.astimezone(SHANGHAI).isoformat(),
        "latest_scan_at": latest_scan.astimezone(SHANGHAI).isoformat() if latest_scan else None,
        "status": status,
        "source_counts": source_counts,
        "failed_sources": failed,
        "aihot_subqueries_failed": sorted(scan.get("aihot_partial_errors", {})),
        "scoring_version": SCORING_VERSION,
        "items": items,
    }


def write_digest(output_dir: Path, digest: dict) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{digest['date']}.json"
    with NamedTemporaryFile(dir=output_dir, suffix=".tmp", delete=False) as handle:
        pending = Path(handle.name)
    try:
        pending.write_text(json.dumps(digest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(output)
    finally:
        pending.unlink(missing_ok=True)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--at", type=datetime.fromisoformat, help="ISO 8601 timestamp with offset")
    parser.add_argument("--min-score", type=float, default=55)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    if args.at is not None and args.at.utcoffset() is None:
        parser.error("--at requires a timezone offset")
    if args.limit < 1 or not 0 <= args.min_score <= 100:
        parser.error("use a positive --limit and a --min-score between 0 and 100")
    digest = build_digest(
        args.database, args.at or datetime.now(SHANGHAI),
        min_score=args.min_score, limit=args.limit,
    )
    print(write_digest(args.output_dir, digest))


if __name__ == "__main__":
    main()
