"""区分原文发布时间、收录时间和历史回填，供评分与推送共用。"""
from datetime import datetime, timedelta, timezone
from typing import Any


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def effective_time(item: dict[str, Any]) -> datetime | None:
    raw = item.get("raw") or {}
    published = parse_time(item.get("published_at"))
    if item.get("source") == "aihot":
        original = parse_time(raw.get("published_at")) or published
        discovered = parse_time(raw.get("discovered_at"))
        if discovered and original and discovered - original > timedelta(hours=72):
            return original
        return discovered or original
    if item.get("source") == "github":
        # Trending 无原文发布时间，沿用首次发现时间，不能每轮刷新成刚发布。
        if raw.get("discovery_mode") == "github-search-created-7d":
            return published
        return parse_time(item.get("_first_seen_at")) or published
    return published


def is_backfill(item: dict[str, Any], *, now: datetime | None = None) -> bool:
    if item.get("source") == "github":
        return False  # 榜单发现是发现项目，不是声称刚刚发布。
    timestamp = effective_time(item)
    current = now or datetime.now(timezone.utc)
    return timestamp is None or current - timestamp > timedelta(hours=48) or timestamp > current + timedelta(minutes=10)
