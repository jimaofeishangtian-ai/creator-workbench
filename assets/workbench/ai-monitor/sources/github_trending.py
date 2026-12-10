"""抓取 GitHub Trending 中与 AI 相关的热门仓库。

模块使用 ``requests`` 和 ``BeautifulSoup`` 抓取 daily、weekly 两个榜单，
通过仓库名与描述中的关键词筛选 AI 项目，并输出监控系统约定的统一字典。
GitHub Trending 不提供仓库的真实发布时间，因此 ``published_at`` 使用抓取
时间作为近似发现时间，原始周期信息会保留在 ``raw`` 中。

同步示例::

    items = fetch_github_trending()
    for item in items:
        print(item["title"], item["stars_today"])

异步项目可调用 ``await fetch_github_trending_async()``，它会在线程中运行
基于 requests 的同步抓取，避免阻塞 asyncio 事件循环。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import re
import time
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

LOGGER = logging.getLogger(__name__)

TRENDING_URL = "https://github.com/trending"
REPOSITORY_API_URL = "https://api.github.com/repos/{repo_path}"
SEARCH_REPOSITORIES_URL = "https://api.github.com/search/repositories"
GITHUB_API_VERSION = "2022-11-28"
VALID_PERIODS = frozenset({"daily", "weekly"})
RECENT_SEARCH_TERMS = ("ai", "llm", "mcp", "agent")
_REPO_CREATED_AT_CACHE: dict[str, str] = {}

USER_AGENTS: tuple[str, ...] = (
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.5 Safari/605.1.15"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64; rv:127.0) "
        "Gecko/20100101 Firefox/127.0"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) "
        "Gecko/20100101 Firefox/128.0"
    ),
)

# 使用边界匹配，避免把 ``AI`` 误匹配到 maintain、email 等普通单词中。
AI_KEYWORD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AI", re.compile(r"(?<![a-z0-9])ai(?![a-z0-9])", re.IGNORECASE)),
    (
        "artificial intelligence",
        re.compile(r"\bartificial[\s-]+intelligence\b", re.IGNORECASE),
    ),
    ("LLM", re.compile(r"\bllms?\b", re.IGNORECASE)),
    (
        "large language model",
        re.compile(r"\blarge[\s-]+language[\s-]+models?\b", re.IGNORECASE),
    ),
    ("agent", re.compile(r"\bagents?\b|\bagentic\b", re.IGNORECASE)),
    ("GPT", re.compile(r"\bgpt(?:-\d[\w.-]*)?\b", re.IGNORECASE)),
    ("Claude", re.compile(r"\bclaude\b", re.IGNORECASE)),
    ("diffusion", re.compile(r"\bdiffusion\b", re.IGNORECASE)),
    ("transformer", re.compile(r"\btransformers?\b", re.IGNORECASE)),
    ("RAG", re.compile(r"\brag\b", re.IGNORECASE)),
    (
        "retrieval augmented generation",
        re.compile(
            r"\bretrieval[\s-]+augmented[\s-]+generation\b",
            re.IGNORECASE,
        ),
    ),
    ("multimodal", re.compile(r"\bmulti[\s-]?modal\b", re.IGNORECASE)),
    ("VLM", re.compile(r"\bvlms?\b", re.IGNORECASE)),
    (
        "vision language model",
        re.compile(r"\bvision[\s-]+language[\s-]+models?\b", re.IGNORECASE),
    ),
    ("machine learning", re.compile(r"\bmachine[\s-]+learning\b", re.IGNORECASE)),
    ("deep learning", re.compile(r"\bdeep[\s-]+learning\b", re.IGNORECASE)),
    ("generative AI", re.compile(r"\bgenerative[\s-]+ai\b", re.IGNORECASE)),
    ("text to image", re.compile(r"\btext[\s-]+to[\s-]+image\b", re.IGNORECASE)),
    ("embedding", re.compile(r"\bembeddings?\b", re.IGNORECASE)),
    ("vector database", re.compile(r"\bvector[\s-]+databases?\b", re.IGNORECASE)),
    ("copilot", re.compile(r"\bcopilots?\b", re.IGNORECASE)),
    ("chatbot", re.compile(r"\bchatbots?\b", re.IGNORECASE)),
    ("prompt", re.compile(r"\bprompt(?:ing|s)?\b", re.IGNORECASE)),
    ("MCP", re.compile(r"\bmcp\b|\bmodel context protocol\b", re.IGNORECASE)),
)


class GitHubTrendingError(RuntimeError):
    """表示 GitHub Trending 请求或页面解析失败。"""


def _clean_text(value: str | None) -> str:
    """压缩 HTML 文本中的多余空白。"""

    return " ".join((value or "").split())


def _parse_count(value: str | None) -> int | None:
    """从 ``1,234 stars today`` 一类文本中提取整数。"""

    match = re.search(r"\d[\d,]*", value or "")
    return int(match.group(0).replace(",", "")) if match else None


def _matched_ai_keywords(repo_name: str, description: str) -> list[str]:
    """返回仓库名或描述中命中的 AI 关键词。"""

    haystack = f"{repo_name} {description}"
    return [
        label
        for label, pattern in AI_KEYWORD_PATTERNS
        if pattern.search(haystack)
    ]


def _utc_now() -> datetime:
    """返回带时区的 UTC 时间，单独封装以方便测试替换。"""

    return datetime.now(timezone.utc)


def _repository_search_item(
    repository: dict[str, Any],
    *,
    fetched_at: datetime,
) -> dict[str, Any] | None:
    """把 GitHub Search 的仓库对象转换成监控系统统一格式。"""

    repo_path = str(repository.get("full_name") or "").strip()
    description = _clean_text(str(repository.get("description") or ""))
    if not repo_path or "/" not in repo_path or not description:
        return None
    if repository.get("fork") or repository.get("archived") or repository.get("disabled"):
        return None
    matched_keywords = _matched_ai_keywords(repo_path, description)
    if not matched_keywords:
        return None

    created_at = str(repository.get("created_at") or "").strip()
    fetched_at_text = fetched_at.astimezone(timezone.utc).isoformat()
    return {
        "source": "github",
        "title": repo_path,
        "url": str(repository.get("html_url") or f"https://github.com/{repo_path}"),
        "description": description,
        "stars": int(repository.get("stargazers_count") or 0),
        "stars_today": None,
        "language": repository.get("language"),
        "published_at": created_at or fetched_at_text,
        "repo_created_at": created_at or None,
        "raw": {
            "repo_path": repo_path,
            "trending_periods": ["recent-7d"],
            "period_metrics": {
                "recent-7d": {
                    "stars_gained": None,
                    "label": "最近 7 天新建",
                }
            },
            "matched_keywords": matched_keywords,
            "repo_created_at": created_at or None,
            "fetched_at": fetched_at_text,
            "discovery_mode": "github-search-created-7d",
            "topics": list(repository.get("topics") or []),
        },
    }


def parse_trending_html(
    html: str | bytes,
    period: str,
    *,
    fetched_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """解析一个 GitHub Trending 页面并返回 AI 相关仓库。

    Args:
        html: GitHub Trending 页面的 HTML 文本或原始字节。
        period: ``daily`` 或 ``weekly``。
        fetched_at: 可选抓取时间；默认使用当前 UTC 时间。

    Raises:
        ValueError: ``period`` 不是受支持的周期。
        GitHubTrendingError: 页面中没有找到仓库卡片，通常表示页面结构变化、
            临时反爬页面或未预期的响应。
    """

    if period not in VALID_PERIODS:
        raise ValueError(f"不支持的 Trending 周期：{period!r}")

    observed_at = fetched_at or _utc_now()
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    observed_at_text = observed_at.astimezone(timezone.utc).isoformat()

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("article.Box-row")
    if not cards:
        raise GitHubTrendingError(
            "GitHub Trending 页面未包含仓库卡片，可能触发了限制或页面结构已变化"
        )

    results: list[dict[str, Any]] = []
    for card in cards:
        repo_link = card.select_one("h2 a[href]")
        if repo_link is None:
            continue

        href = str(repo_link.get("href", "")).strip()
        repo_path = href.strip("/")
        if not repo_path or "/" not in repo_path:
            continue

        description_node = card.select_one("p.col-9") or card.select_one("p")
        description = _clean_text(
            description_node.get_text(" ", strip=True)
            if description_node is not None
            else ""
        )
        matched_keywords = _matched_ai_keywords(repo_path, description)
        if not matched_keywords:
            continue

        stars_node = card.select_one('a[href$="/stargazers"]')
        stars = _parse_count(
            stars_node.get_text(" ", strip=True)
            if stars_node is not None
            else None
        )
        period_stars_node = card.select_one(
            "span.d-inline-block.float-sm-right"
        )
        period_stars_text = _clean_text(
            period_stars_node.get_text(" ", strip=True)
            if period_stars_node is not None
            else ""
        )
        period_stars = _parse_count(period_stars_text)
        language_node = card.select_one('[itemprop="programmingLanguage"]')
        language = (
            _clean_text(language_node.get_text(" ", strip=True))
            if language_node is not None
            else None
        )

        results.append(
            {
                "source": "github",
                "title": repo_path,
                "url": urljoin("https://github.com/", href),
                "description": description,
                "stars": stars or 0,
                "stars_today": period_stars if period == "daily" else None,
                "language": language,
                # Trending 不公开创建/发布时间，用抓取时间作为近似发现时间。
                "published_at": observed_at_text,
                "raw": {
                    "repo_path": repo_path,
                    "trending_periods": [period],
                    "period_metrics": {
                        period: {
                            "stars_gained": period_stars,
                            "label": period_stars_text or None,
                        }
                    },
                    "matched_keywords": matched_keywords,
                    "fetched_at": observed_at_text,
                    "card_text": _clean_text(card.get_text(" ", strip=True)),
                },
            }
        )

    return results


def _merge_period_results(
    period_results: Iterable[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """按仓库 URL 合并 daily 与 weekly 结果，并保持首次出现顺序。"""

    merged: dict[str, dict[str, Any]] = {}
    for items in period_results:
        for item in items:
            url = str(item["url"])
            if url not in merged:
                merged[url] = item
                continue

            current = merged[url]
            current["stars"] = max(
                int(current.get("stars") or 0),
                int(item.get("stars") or 0),
            )
            if current.get("stars_today") is None and item.get("stars_today") is not None:
                current["stars_today"] = item["stars_today"]
            if not current.get("description") and item.get("description"):
                current["description"] = item["description"]
            if not current.get("language") and item.get("language"):
                current["language"] = item["language"]

            current_raw = current["raw"]
            item_raw = item["raw"]
            for period in item_raw["trending_periods"]:
                if period not in current_raw["trending_periods"]:
                    current_raw["trending_periods"].append(period)
            current_raw["period_metrics"].update(item_raw["period_metrics"])
            current_raw["matched_keywords"] = list(
                dict.fromkeys(
                    [
                        *current_raw["matched_keywords"],
                        *item_raw["matched_keywords"],
                    ]
                )
            )

    return list(merged.values())


class GitHubTrendingClient:
    """带随机 User-Agent、延迟和重试的 GitHub Trending 客户端。"""

    def __init__(
        self,
        *,
        timeout: tuple[float, float] = (5.0, 20.0),
        max_retries: int = 3,
        delay_range: tuple[float, float] = (0.4, 1.2),
        session: requests.Session | None = None,
        token: str | None = None,
    ) -> None:
        """初始化客户端。

        ``max_retries`` 表示首次请求失败后最多重试次数。``delay_range`` 会在
        每次请求前加入随机延迟；测试时可传 ``(0, 0)``。
        """

        if max_retries < 0:
            raise ValueError("max_retries 不能小于 0")
        if (
            len(delay_range) != 2
            or delay_range[0] < 0
            or delay_range[1] < delay_range[0]
        ):
            raise ValueError("delay_range 必须是递增的非负二元组")

        self.timeout = timeout
        self.max_retries = max_retries
        self.delay_range = delay_range
        self.session = session or requests.Session()
        self._owns_session = session is None
        self.token = token or os.getenv("GITHUB_TOKEN") or None
        self._metadata_rate_limited = False

    def close(self) -> None:
        """关闭由客户端自己创建的 requests Session。"""

        if self._owns_session:
            self.session.close()

    def __enter__(self) -> GitHubTrendingClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request_and_parse(self, period: str) -> list[dict[str, Any]]:
        """请求并解析单个周期，在可恢复错误后退避重试。"""

        if period not in VALID_PERIODS:
            raise ValueError(f"不支持的 Trending 周期：{period!r}")

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                retry_delay = min(30.0, (2 ** (attempt - 1)) + random.random())
                LOGGER.warning(
                    "GitHub Trending %s 第 %d 次重试，等待 %.1f 秒",
                    period,
                    attempt,
                    retry_delay,
                )
                time.sleep(retry_delay)

            request_delay = random.uniform(*self.delay_range)
            if request_delay:
                time.sleep(request_delay)

            headers = {
                "User-Agent": random.choice(USER_AGENTS),
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Cache-Control": "no-cache",
            }

            try:
                response = self.session.get(
                    TRENDING_URL,
                    params={"since": period},
                    headers=headers,
                    timeout=self.timeout,
                    allow_redirects=True,
                )
                if response.status_code in {403, 429} or response.status_code >= 500:
                    raise requests.HTTPError(
                        f"GitHub 返回可重试状态码 {response.status_code}",
                        response=response,
                    )
                response.raise_for_status()
                return parse_trending_html(
                    # GitHub 响应可能不在 Content-Type 中声明字符集。直接把
                    # 原始字节交给 BeautifulSoup，按 HTML meta 正确识别 UTF-8。
                    response.content,
                    period,
                    fetched_at=_utc_now(),
                )
            except (requests.RequestException, GitHubTrendingError) as exc:
                last_error = exc
                LOGGER.warning(
                    "GitHub Trending %s 抓取失败（尝试 %d/%d）：%s",
                    period,
                    attempt + 1,
                    self.max_retries + 1,
                    exc,
                )

        raise GitHubTrendingError(
            f"GitHub Trending {period} 在重试后仍抓取失败"
        ) from last_error

    def fetch_period(self, period: str) -> list[dict[str, Any]]:
        """抓取 daily 或 weekly 中的 AI 相关仓库。"""

        return self._request_and_parse(period)

    def _fetch_repo_created_at(self, repo_path: str) -> str | None:
        """通过 GitHub 官方仓库接口读取真实创建时间，并在进程内缓存。"""

        cache_key = repo_path.casefold()
        if cache_key in _REPO_CREATED_AT_CACHE:
            return _REPO_CREATED_AT_CACHE[cache_key]
        if self._metadata_rate_limited:
            return None

        headers = {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        try:
            response = self.session.get(
                REPOSITORY_API_URL.format(repo_path=repo_path),
                headers=headers,
                timeout=self.timeout,
                allow_redirects=True,
            )
            if response.status_code in {403, 429}:
                self._metadata_rate_limited = True
                LOGGER.warning("GitHub 仓库元数据接口限流，本轮停止补充创建时间")
                return None
            response.raise_for_status()
            payload = response.json()
            created_at = str(payload.get("created_at") or "").strip()
            if created_at:
                _REPO_CREATED_AT_CACHE[cache_key] = created_at
                return created_at
        except (requests.RequestException, ValueError, TypeError) as exc:
            LOGGER.warning("读取 GitHub 仓库 %s 创建时间失败：%s", repo_path, exc)
        return None

    def _enrich_repo_created_at(
        self,
        items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """为 Trending 项目补充真实创建时间，失败不影响原始采集。"""

        for item in items:
            raw = item.get("raw")
            raw = raw if isinstance(raw, dict) else {}
            repo_path = str(raw.get("repo_path") or item.get("title") or "")
            if not repo_path or "/" not in repo_path:
                continue
            created_at = self._fetch_repo_created_at(repo_path)
            if not created_at:
                continue
            item["repo_created_at"] = created_at
            raw["repo_created_at"] = created_at
            item["raw"] = raw
        return items

    def search_recent_repositories(
        self,
        *,
        days: int = 7,
        per_query: int = 10,
    ) -> list[dict[str, Any]]:
        """搜索最近 N 天新建的 AI/LLM/MCP/Agent 仓库。"""

        fetched_at = _utc_now()
        since = (fetched_at - timedelta(days=days)).date().isoformat()
        headers = {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        collected: list[dict[str, Any]] = []
        for term in RECENT_SEARCH_TERMS:
            query = (
                f"{term} in:name,description created:>={since} stars:>=5"
            )
            try:
                response = self.session.get(
                    SEARCH_REPOSITORIES_URL,
                    params={
                        "q": query,
                        "sort": "stars",
                        "order": "desc",
                        "per_page": per_query,
                    },
                    headers=headers,
                    timeout=self.timeout,
                    allow_redirects=True,
                )
                if response.status_code in {403, 429}:
                    LOGGER.warning("GitHub 最近 7 天仓库搜索触发限流")
                    break
                response.raise_for_status()
                payload = response.json()
                repositories = payload.get("items") or []
                for repository in repositories:
                    if not isinstance(repository, dict):
                        continue
                    item = _repository_search_item(
                        repository,
                        fetched_at=fetched_at,
                    )
                    if item:
                        collected.append(item)
            except (requests.RequestException, ValueError, TypeError) as exc:
                LOGGER.warning("GitHub 最近 7 天仓库搜索失败（%s）：%s", term, exc)

        return _merge_period_results([collected])

    def fetch(
        self,
        periods: Sequence[str] = ("daily", "weekly"),
        *,
        recent_days: int = 7,
        recent_per_query: int = 10,
    ) -> list[dict[str, Any]]:
        """合并 Trending 与最近 7 天新建仓库，并按 URL 去重。"""

        normalized_periods = tuple(dict.fromkeys(periods))
        if not normalized_periods:
            return []
        invalid = [period for period in normalized_periods if period not in VALID_PERIODS]
        if invalid:
            raise ValueError(f"不支持的 Trending 周期：{', '.join(invalid)}")

        period_results = []
        errors = []
        for period in normalized_periods:
            try:
                period_results.append(self.fetch_period(period))
            except GitHubTrendingError as exc:
                errors.append(str(exc))
                LOGGER.warning("GitHub %s 榜单失败，继续其它入口：%s", period, exc)
        trending = _merge_period_results(period_results)
        recent = self.search_recent_repositories(
            days=recent_days,
            per_query=recent_per_query,
        )
        if errors and not period_results and not recent:
            raise GitHubTrendingError("GitHub 榜单及新仓库搜索均未取得可用结果")
        return self._enrich_repo_created_at(
            _merge_period_results([trending, recent])
        )


def fetch_github_trending(
    periods: Sequence[str] = ("daily", "weekly"),
    *,
    timeout: tuple[float, float] = (5.0, 20.0),
    max_retries: int = 3,
    delay_range: tuple[float, float] = (0.4, 1.2),
    token: str | None = None,
    recent_days: int = 7,
    recent_per_query: int = 10,
) -> list[dict[str, Any]]:
    """抓取 daily 和 weekly 榜单，返回合并去重后的 AI 仓库列表。"""

    with GitHubTrendingClient(
        timeout=timeout,
        max_retries=max_retries,
        delay_range=delay_range,
        token=token,
    ) as client:
        return client.fetch(
            periods,
            recent_days=recent_days,
            recent_per_query=recent_per_query,
        )


async def fetch_github_trending_async(
    periods: Sequence[str] = ("daily", "weekly"),
    *,
    timeout: tuple[float, float] = (5.0, 20.0),
    max_retries: int = 3,
    delay_range: tuple[float, float] = (0.4, 1.2),
    token: str | None = None,
    recent_days: int = 7,
    recent_per_query: int = 10,
) -> list[dict[str, Any]]:
    """在线程中异步运行 requests 抓取，避免阻塞主事件循环。"""

    return await asyncio.to_thread(
        fetch_github_trending,
        periods,
        timeout=timeout,
        max_retries=max_retries,
        delay_range=delay_range,
        token=token,
        recent_days=recent_days,
        recent_per_query=recent_per_query,
    )


def _build_argument_parser() -> argparse.ArgumentParser:
    """构建示例命令行参数解析器。"""

    parser = argparse.ArgumentParser(
        description="抓取 GitHub Trending 中的 AI 相关仓库",
    )
    parser.add_argument(
        "--period",
        choices=("daily", "weekly", "both"),
        default="both",
        help="抓取周期，默认同时抓取 daily 和 weekly",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="示例输出的最大条数，0 表示全部",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="显示请求失败和重试日志",
    )
    return parser


def main() -> None:
    """运行可直接执行的抓取示例并以 JSON 输出。"""

    args = _build_argument_parser().parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    periods = (
        ("daily", "weekly")
        if args.period == "both"
        else (args.period,)
    )
    items = fetch_github_trending(periods)
    if args.limit > 0:
        items = items[: args.limit]
    print(json.dumps(items, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
