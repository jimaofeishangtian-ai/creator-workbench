"""少量工具实操源；只读取公开 RSS/Atom 摘要，不抓第三方全文。"""
from __future__ import annotations

import json
import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx
import requests
from bs4 import BeautifulSoup

from timeline import is_backfill, parse_time


def load_feeds(path: Path | None = None) -> list[dict[str, Any]]:
    return json.loads((path or Path(__file__).with_name("feeds.json")).read_text(encoding="utf-8"))["sources"]


def _text(element: ET.Element, name: str) -> str:
    for child in element:
        if child.tag.rsplit("}", 1)[-1] == name:
            return "".join(child.itertext()).strip()
    return ""


def parse_feed(body: bytes, source: dict[str, Any], *, limit: int = 12,
               now: datetime | None = None) -> list[dict[str, Any]]:
    if len(body) > 2_000_000:
        raise ValueError("RSS 超出大小限制或含不支持的 XML 实体")
    class SafeTreeBuilder(ET.TreeBuilder):
        def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
            raise ValueError("RSS 不支持 DTD 或 XML 实体声明")
    root = ET.fromstring(body, parser=ET.XMLParser(target=SafeTreeBuilder()))
    if root.tag.rsplit("}", 1)[-1] not in {"rss", "feed", "RDF"}:
        raise ValueError("响应不是 RSS/Atom")
    results = []
    for entry in root.iter():
        if entry.tag.rsplit("}", 1)[-1] not in {"item", "entry"}:
            continue
        url = _text(entry, "link")
        for child in entry:
            if child.tag.rsplit("}", 1)[-1] == "link" and child.get("href") and child.get("rel", "alternate") == "alternate":
                url = child.get("href", "")
                break
        url = urljoin(source["url"], url) if url else ""
        if urlsplit(url).scheme not in {"https", "http"}:
            continue
        title = _text(entry, "title")
        date_value = _text(entry, "pubDate") or _text(entry, "published") or _text(entry, "date") or _text(entry, "updated")
        published = parse_time(date_value)
        if not published and date_value:
            try:
                published = parsedate_to_datetime(date_value)
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                pass
        summary = _text(entry, "description") or _text(entry, "summary")
        # Atom 只有 content 时，仅保留截短的订阅摘要，不保存全文。
        summary = summary or _text(entry, "content")
        description = " ".join(BeautifulSoup(summary, "html.parser").get_text(" ", strip=True).split())[:3000]
        item = {
            "source": "rss", "title": title, "url": url, "description": description,
            "stars": 0, "stars_today": None, "language": None,
            "published_at": published.isoformat() if published else None,
            "raw": {"source_id": source["id"], "source_name": source["name"],
                    "source_tier": source["tier"], "first_party": source["first_party"],
                    "original_url": url, "feed_url": source["url"]},
        }
        if title and not is_backfill(item, now=now):
            results.append(item)
        if len(results) >= limit:
            break
    return results


class FeedClient:
    def __init__(self, *, proxy: str | None = None) -> None:
        self.proxy = proxy
        self.client = httpx.AsyncClient(timeout=20, follow_redirects=True,
            headers={"User-Agent": "ai-monitor/2026-09-29", "Accept": "application/atom+xml,application/rss+xml,application/xml"})
        self.proxy_client = httpx.AsyncClient(proxy=proxy, timeout=20, follow_redirects=True,
            headers=dict(self.client.headers)) if proxy else None
        self.etags: dict[str, str] = {}
        self.cache: dict[str, bytes] = {}

    async def close(self) -> None:
        await self.client.aclose()
        if self.proxy_client:
            await self.proxy_client.aclose()

    async def fetch(self, source: dict[str, Any], *, limit: int = 12) -> list[dict[str, Any]]:
        for attempt in range(2):
            try:
                return await self._fetch(source, limit=limit)
            except (httpx.NetworkError, httpx.TimeoutException):
                if attempt:
                    # Windows 上异步网络栈偶发连接失败；用现有 requests 做一次有界回退。
                    return await asyncio.to_thread(self._fetch_sync, source, limit=limit)
                await asyncio.sleep(1)
        return []

    def _fetch_sync(self, source: dict[str, Any], *, limit: int) -> list[dict[str, Any]]:
        url = source["url"]
        headers = {"User-Agent": "ai-monitor/2026-09-29"}
        if url in self.etags:
            headers["If-None-Match"] = self.etags[url]
        proxies = {"http": self.proxy, "https": self.proxy} if source.get("use_proxy") and self.proxy else None
        with requests.get(url, headers=headers, timeout=(5, 15), stream=True, proxies=proxies) as response:
            if response.status_code == 304:
                return parse_feed(self.cache[url], source, limit=limit)
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_content(65536):
                body.extend(chunk)
                if len(body) > 2_000_000:
                    raise ValueError("RSS 超出 2 MB 限制")
            items = parse_feed(bytes(body), source, limit=limit)
            self.cache[url] = bytes(body)
            if response.headers.get("ETag"):
                self.etags[url] = response.headers["ETag"]
            else:
                self.etags.pop(url, None)
            return items

    async def _fetch(self, source: dict[str, Any], *, limit: int = 12) -> list[dict[str, Any]]:
        url = source["url"]
        headers = {"If-None-Match": self.etags[url]} if url in self.etags else {}
        client = self.proxy_client if source.get("use_proxy") and self.proxy_client else self.client
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code == 304:
                body = self.cache[url]
            else:
                response.raise_for_status()
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > 2_000_000:
                        raise ValueError("RSS 超出 2 MB 限制")
                body = bytes(chunks)
                # 先校验，错误响应不能进入条件请求缓存。
                items = parse_feed(body, source, limit=limit)
                self.cache[url] = body
                if response.headers.get("ETag"):
                    self.etags[url] = response.headers["ETag"]
                else:
                    self.etags.pop(url, None)
                return items
        return parse_feed(body, source, limit=limit)
