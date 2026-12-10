"""AI HOT 公开 v1 API 的异步数据源适配器。

只访问 ``https://aihot.news/api/v1/*`` 匿名只读端点。适配器合并
过去 24 小时精选与当前热点：相同 URL 只返回一条，并把热点的独立信源数
写入 ``raw.sourceCount``，供评分器计算热度。
"""

from __future__ import annotations

import asyncio
import logging
import time
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

LOGGER = logging.getLogger(__name__)

BASE_URL = "https://aihot.news"
USER_AGENT = "aihot-skill/2.0.0 (+https://aihot.news/aihot-skill/)"


class AIHotError(RuntimeError):
    """AI HOT 请求或响应不符合预期。"""


def _retry_after_seconds(response: httpx.Response, default: float = 60.0) -> float:
    """解析 Retry-After 的秒数或 HTTP 日期。"""

    value = response.headers.get("Retry-After")
    if not value:
        return default
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(
                0.0,
                (retry_at - datetime.now(timezone.utc)).total_seconds(),
            )
        except (TypeError, ValueError):
            return default


def _source_name(item: dict[str, Any]) -> str:
    source = item.get("source")
    return str(source.get("name", "")) if isinstance(source, dict) else ""


def _item_url(item: dict[str, Any]) -> str:
    links = item.get("links")
    return str(links.get("aihot", "")) if isinstance(links, dict) else ""


def _selected_to_unified(item: dict[str, Any]) -> dict[str, Any]:
    """把精选 item 转成项目统一字段。"""

    published_at = item.get("publishedAt") or item.get("discoveredAt")
    return {
        "source": "aihot",
        "title": str(item.get("title") or ""),
        "url": _item_url(item),
        "description": str(item.get("summary") or ""),
        "stars": int(item.get("score") or 0),
        "stars_today": None,
        "language": "zh",
        "published_at": str(published_at or ""),
        "raw": {
            "aihot_id": str(item.get("id") or ""),
            "selected": bool(item.get("selected")),
            "hot_topic": False,
            "aihot_score": item.get("score"),
            "category": item.get("category"),
            "source_name": _source_name(item),
            "original_title": item.get("originalTitle"),
            "selection_reason": item.get("reason"),
            "attribution": item.get("attribution"),
            "published_at": item.get("publishedAt"),
            "discovered_at": item.get("discoveredAt"),
            "original_url": (
                item.get("links", {}).get("original")
                if isinstance(item.get("links"), dict)
                else None
            ),
            "api_item": item,
        },
    }


def _hot_topic_to_unified(item: dict[str, Any]) -> dict[str, Any]:
    """把热点 item 转成项目统一字段，不伪造摘要。"""

    source_count = int(item.get("sourceCount") or 0)
    description = (
        f"AI HOT 当前热点，已有 {source_count} 个独立信源共同关注。"
        if source_count
        else "AI HOT 当前热点。"
    )
    return {
        "source": "aihot",
        "title": str(item.get("title") or ""),
        "url": _item_url(item),
        "description": description,
        "stars": 0,
        "stars_today": None,
        "language": "zh",
        "published_at": str(item.get("latestAt") or ""),
        "raw": {
            "aihot_id": str(item.get("id") or ""),
            "selected": False,
            "hot_topic": True,
            "sourceCount": source_count,
            "signalCount": int(item.get("signalCount") or 0),
            "sourceNames": item.get("sourceNames") or [],
            "source_name": _source_name(item),
            "original_url": (
                item.get("links", {}).get("original")
                if isinstance(item.get("links"), dict)
                else None
            ),
            "latest_at": item.get("latestAt"),
            "api_item": item,
        },
    }


def _merge_selected_and_hot(
    selected: list[dict[str, Any]],
    hot_topics: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 URL 合并两类数据，保持精选顺序。"""

    merged = {str(item["url"]): item for item in selected if item.get("url")}
    ordered_urls = list(merged)

    for hot in hot_topics:
        url = str(hot.get("url") or "")
        if not url:
            continue
        if url not in merged:
            merged[url] = hot
            ordered_urls.append(url)
            continue

        current = merged[url]
        current_raw = current["raw"]
        hot_raw = hot["raw"]
        current_raw["hot_topic"] = True
        current_raw["sourceCount"] = hot_raw.get("sourceCount", 0)
        current_raw["signalCount"] = hot_raw.get("signalCount", 0)
        current_raw["sourceNames"] = hot_raw.get("sourceNames", [])
        if not current.get("description"):
            current["description"] = hot["description"]

    return [merged[url] for url in ordered_urls]


class AIHotClient:
    """带 ETag 缓存和有限重试的 AI HOT 异步客户端。"""

    def __init__(
        self,
        *,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout_seconds,
            follow_redirects=True,
        )
        self._etags: dict[str, str] = {}
        self._cache: dict[str, dict[str, Any]] = {}
        self._requested_at: dict[str, float] = {}
        self.last_errors: dict[str, str] = {}

    async def close(self) -> None:
        """关闭内部创建的 HTTP 客户端。"""

        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> AIHotClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """执行匿名 GET；429 遵守 Retry-After，5xx/超时最多重试两次。"""

        request = self._client.build_request("GET", path, params=params)
        cache_key = str(request.url)
        previous = self._requested_at.get(cache_key)
        if previous is not None and time.monotonic() - previous < 60:
            if cache_key in self._cache:
                return deepcopy(self._cache[cache_key])
            raise AIHotError("AI HOT 同一请求处于 60 秒冷却期")
        if etag := self._etags.get(cache_key):
            request.headers["If-None-Match"] = etag

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                self._requested_at[cache_key] = time.monotonic()
                response = await self._client.send(request)
                if response.status_code == 304:
                    cached = self._cache.get(cache_key)
                    if cached is None:
                        raise AIHotError("收到 304 但本地没有可复用缓存")
                    return deepcopy(cached)

                if response.status_code == 429:
                    # 保存服务端冷却时间，下轮再试，不占住整个采集任务。
                    self._requested_at[cache_key] = time.monotonic() + max(0, _retry_after_seconds(response) - 60)
                    response.raise_for_status()

                if response.status_code in {566, 567}:
                    if attempt >= 1:
                        response.raise_for_status()
                    await asyncio.sleep(2.0)
                    continue

                if response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise AIHotError("AI HOT 响应外层不是 JSON 对象")

                if etag := response.headers.get("ETag"):
                    self._etags[cache_key] = etag
                else:
                    self._etags.pop(cache_key, None)
                self._cache[cache_key] = deepcopy(data)
                return data
            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.HTTPStatusError,
            ) as exc:
                last_error = exc
                retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                    exc.response.status_code >= 500
                )
                if attempt >= 2 or not retryable:
                    break
                await asyncio.sleep(2**attempt)

        raise AIHotError(
            "AI HOT 暂不可用；可通过 https://aihot.news/feedback 反馈"
        ) from last_error

    async def fetch_selected(self, *, limit: int = 60, q: str | None = None,
                             mode: str = "selected", max_pages: int = 3) -> list[dict[str, Any]]:
        """有界分页；游标只能在同一查询中原样回传。"""
        params: dict[str, Any] = {"mode": mode, "window": "24h", "by": "timeline", "limit": max(1, min(limit, 100))}
        if q:
            params["q"] = q
        results: list[dict[str, Any]] = []
        cursors: set[str] = set()
        for _ in range(max_pages):
            data = await self._get_json("/api/v1/items", params=params)
            items = data.get("items")
            if not isinstance(items, list):
                raise AIHotError("AI HOT items 字段缺失或类型错误")
            for item in items:
                if isinstance(item, dict):
                    unified = _selected_to_unified(item)
                    unified["raw"]["response_attribution"] = data.get("attribution")
                    results.append(unified)
            page = data.get("page") or {}
            if not page.get("hasMore"):
                break
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise AIHotError("AI HOT 分页游标缺失或重复")
            cursors.add(cursor)
            params["cursor"] = cursor
        else:
            LOGGER.warning("AI HOT %s 查询达到 %d 页上限，后续条目尚未采集", q or mode, max_pages)
        return results

    async def fetch_keyword(self, q: str) -> list[dict[str, Any]]:
        items = await self.fetch_selected(limit=10, q=q, max_pages=1)
        if not items:
            items = await self.fetch_selected(limit=10, q=q, mode="all", max_pages=1)
        return items

    async def fetch_hot_topics(self) -> list[dict[str, Any]]:
        """获取当前热点，保持 API 热度顺序。"""

        data = await self._get_json("/api/v1/hot-topics")
        items = data.get("items")
        if not isinstance(items, list):
            raise AIHotError("AI HOT hot-topics items 字段缺失或类型错误")
        return [
            _hot_topic_to_unified(item)
            for item in items
            if isinstance(item, dict)
        ]

    async def fetch(self, *, limit: int = 60, max_pages: int = 3,
                    keywords: tuple[str, ...] = ("Skill", "CLI", "MCP")) -> list[dict[str, Any]]:
        """独立获取精选、热点及定向补漏；局部失败保留其它结果。"""
        names = ["selected", "hot-topics", *keywords]
        jobs = [self.fetch_selected(limit=limit, max_pages=max_pages),
                self.fetch_hot_topics(), *(self.fetch_keyword(q) for q in keywords)]
        responses = await asyncio.gather(*jobs, return_exceptions=True)
        self.last_errors = {}
        selected: list[dict[str, Any]] = []
        hot_topics: list[dict[str, Any]] = []
        succeeded = 0
        for name, result in zip(names, responses):
            if isinstance(result, BaseException):
                self.last_errors[name] = str(result)
                LOGGER.warning("AI HOT %s 子查询失败：%s", name, result)
                continue
            succeeded += 1
            (hot_topics if name == "hot-topics" else selected).extend(result)
        if not succeeded:
            raise AIHotError("AI HOT 所有子查询均失败")
        return _merge_selected_and_hot(selected, hot_topics)


async def fetch_aihot(limit: int = 20) -> list[dict[str, Any]]:
    """一次性便捷调用。长期调度请复用 ``AIHotClient`` 以保留 ETag。"""

    async with AIHotClient() as client:
        return await client.fetch(limit=limit)
