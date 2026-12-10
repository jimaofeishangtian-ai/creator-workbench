"""使用单个已授权 X 账号监控最近 24 小时的 AI 热门帖子。

本模块基于 ``twscrape``，支持两种采集模式：

1. 监控指定账号发布的帖子；
2. 搜索 AI、LLM、Claude、Codex、ChatGPT Agent 等关键词。

两种模式可以单独运行或合并运行。结果按 ``点赞数 + 转发数`` 降序排列，
并转换为与 ``github_trending`` 相同的顶层字段。字段映射如下：

* ``stars``：点赞数；
* ``stars_today``：转发数；
* ``language``：X 返回的帖子语言；
* ``published_at``：帖子真实发布时间；
* ``raw``：完整 twscrape 解析结果和监控元数据。

安全与频率：

* 使用一个专用 SQLite 文件保存一个 X 登录会话，不建立多账号池；
* Cookie 只在交互式初始化时录入，不写入源码或日志；
* twscrape 会记录端点限流；单账号不可用时本轮立即结束，不循环撞限流；
* 持续运行模式强制至少间隔一小时，推荐两小时。

快速示例::

    # 首次初始化，会安全地提示粘贴 auth_token 与 ct0
    python sources/x_monitor.py --setup-cookie

    # 关键词模式，执行一次
    python sources/x_monitor.py --mode keywords --once

    # 监控指定账号并合并关键词结果，每两小时运行
    python sources/x_monitor.py --mode both --handles OpenAI AnthropicAI --interval-hours 2
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import random
import re
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import aclosing
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

try:
    from relevance import is_ai_tech_relevant
except ModuleNotFoundError:  # 支持直接执行 python sources/x_monitor.py
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from relevance import is_ai_tech_relevant

try:
    from twscrape import API, NoAccountError
except ImportError:  # pragma: no cover - 用于给未安装依赖的用户提供清晰错误
    API = None  # type: ignore[assignment,misc]

    class NoAccountError(Exception):  # type: ignore[no-redef]
        """twscrape 未安装时的占位异常。"""


LOGGER = logging.getLogger(__name__)

DEFAULT_KEYWORDS: tuple[str, ...] = (
    "AI",
    "AI工具",
    "LLM",
    "Claude",
    "Codex",
    "ChatGPT",
    "AI agent",
    "GPT",
    "OpenAI",
    "Anthropic",
    "RAG",
    "multimodal",
)

VALID_MODES = frozenset({"accounts", "keywords", "both"})
MIN_INTERVAL_HOURS = 1.0
DEFAULT_INTERVAL_HOURS = 2.0
MAX_QUERY_LENGTH = 450
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,15}$")


class XMonitorError(RuntimeError):
    """X 监控模块的基础异常。"""


class XMonitorConfigurationError(XMonitorError):
    """表示依赖、账号或查询配置不可用。"""


class XMonitorRateLimitError(XMonitorError):
    """表示单账号当前被限流或没有可用会话。"""


class TweetLike(Protocol):
    """本模块使用的 twscrape Tweet 最小接口。"""

    id: int
    url: str
    date: datetime
    lang: str
    rawContent: str
    replyCount: int
    retweetCount: int
    likeCount: int
    quoteCount: int
    bookmarkedCount: int
    viewCount: int | None
    user: Any

    def dict(self) -> dict[str, Any]:
        """返回 twscrape 的完整解析数据。"""


@dataclass(slots=True)
class XMonitorConfig:
    """单账号 X 监控配置。"""

    db_path: Path = Path("data/x-account.db")
    account_name: str = "current_x"
    proxy: str | None = None
    mode: str = "both"
    handles: tuple[str, ...] = ()
    keywords: tuple[str, ...] = DEFAULT_KEYWORDS
    lookback_hours: float = 24.0
    min_engagement: int = 10
    result_limit: int = 30
    per_query_limit: int = 100
    query_delay_range: tuple[float, float] = (2.0, 5.0)
    account_wait_seconds: float = 30.0

    def __post_init__(self) -> None:
        """规范化并验证配置。"""

        self.db_path = Path(self.db_path)
        self.proxy = self.proxy.strip() if self.proxy else None
        self.mode = self.mode.lower().strip()
        if self.mode not in VALID_MODES:
            raise XMonitorConfigurationError(
                f"mode 必须是 {sorted(VALID_MODES)} 之一"
            )

        self.handles = tuple(
            dict.fromkeys(_normalize_handle(handle) for handle in self.handles)
        )
        self.keywords = tuple(
            dict.fromkeys(keyword.strip() for keyword in self.keywords if keyword.strip())
        )

        if self.mode == "accounts" and not self.handles:
            raise XMonitorConfigurationError("accounts 模式至少需要一个账号")
        if self.mode == "keywords" and not self.keywords:
            raise XMonitorConfigurationError("keywords 模式至少需要一个关键词")
        if self.mode == "both" and not self.handles and not self.keywords:
            raise XMonitorConfigurationError("both 模式至少需要账号或关键词")
        if self.lookback_hours <= 0 or self.lookback_hours > 168:
            raise XMonitorConfigurationError("lookback_hours 必须在 0 到 168 之间")
        if self.min_engagement < 0:
            raise XMonitorConfigurationError("min_engagement 不能小于 0")
        if self.result_limit <= 0 or self.per_query_limit <= 0:
            raise XMonitorConfigurationError("result_limit 和 per_query_limit 必须大于 0")
        if (
            len(self.query_delay_range) != 2
            or self.query_delay_range[0] < 0
            or self.query_delay_range[1] < self.query_delay_range[0]
        ):
            raise XMonitorConfigurationError(
                "query_delay_range 必须是递增的非负二元组"
            )
        if self.account_wait_seconds < 0:
            raise XMonitorConfigurationError("account_wait_seconds 不能小于 0")

    @classmethod
    def from_env(cls) -> XMonitorConfig:
        """从环境变量构建配置。

        支持：

        * ``X_MONITOR_DB``
        * ``X_MONITOR_ACCOUNT_NAME``
        * ``X_MONITOR_PROXY``
        * ``X_MONITOR_MODE``
        * ``X_MONITOR_HANDLES``（英文逗号分隔）
        * ``X_MONITOR_KEYWORDS``（英文逗号分隔）
        * ``X_MONITOR_MIN_ENGAGEMENT``
        * ``X_MONITOR_RESULT_LIMIT``
        """

        handles = _split_env_list(os.getenv("X_MONITOR_HANDLES", ""))
        keywords_env = os.getenv("X_MONITOR_KEYWORDS")
        keywords = (
            _split_env_list(keywords_env)
            if keywords_env is not None
            else DEFAULT_KEYWORDS
        )
        return cls(
            db_path=Path(os.getenv("X_MONITOR_DB", "data/x-account.db")),
            account_name=os.getenv("X_MONITOR_ACCOUNT_NAME", "current_x"),
            proxy=os.getenv("X_MONITOR_PROXY"),
            mode=os.getenv("X_MONITOR_MODE", "both"),
            handles=handles,
            keywords=keywords,
            min_engagement=int(os.getenv("X_MONITOR_MIN_ENGAGEMENT", "10")),
            result_limit=int(os.getenv("X_MONITOR_RESULT_LIMIT", "30")),
        )


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """一条准备提交给 X 搜索的查询。"""

    mode: str
    text: str


def _require_twscrape() -> Any:
    """返回 twscrape API 类，缺少依赖时给出安装指引。"""

    if API is None:
        raise XMonitorConfigurationError(
            "缺少 twscrape；请先运行 pip install -r requirements.txt"
        )
    return API


def _split_env_list(value: str) -> tuple[str, ...]:
    """解析英文逗号分隔的环境变量列表。"""

    return tuple(part.strip() for part in value.split(",") if part.strip())


def _normalize_handle(handle: str) -> str:
    """移除 ``@`` 并验证 X 用户名。"""

    normalized = handle.strip().lstrip("@")
    if not USERNAME_PATTERN.fullmatch(normalized):
        raise XMonitorConfigurationError(f"无效的 X 用户名：{handle!r}")
    return normalized


def _quote_keyword(keyword: str) -> str:
    """把关键词转换为安全的 X 搜索词。"""

    escaped = keyword.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _chunk_tokens(
    tokens: Sequence[str],
    *,
    suffix: str,
    max_length: int = MAX_QUERY_LENGTH,
) -> list[str]:
    """把 OR 查询按长度拆分，减少超长查询失败。"""

    chunks: list[str] = []
    current: list[str] = []

    for token in tokens:
        candidate_tokens = [*current, token]
        candidate = f"({' OR '.join(candidate_tokens)}) {suffix}".strip()
        if current and len(candidate) > max_length:
            chunks.append(f"({' OR '.join(current)}) {suffix}".strip())
            current = [token]
        else:
            current = candidate_tokens

    if current:
        chunks.append(f"({' OR '.join(current)}) {suffix}".strip())
    return chunks


def build_search_queries(
    config: XMonitorConfig,
    cutoff: datetime,
) -> list[SearchQuery]:
    """根据账号和关键词配置生成尽量少的 X 搜索查询。"""

    # X 的 since 只有日期粒度，后面仍会按 tweet.date 精确过滤 24 小时。
    suffix = (
        f"since:{cutoff.astimezone(timezone.utc).date().isoformat()} "
        "-filter:replies -filter:retweets"
    )
    queries: list[SearchQuery] = []

    if config.mode in {"accounts", "both"} and config.handles:
        account_tokens = [f"from:{handle}" for handle in config.handles]
        queries.extend(
            SearchQuery("accounts", query)
            for query in _chunk_tokens(account_tokens, suffix=suffix)
        )

    if config.mode in {"keywords", "both"} and config.keywords:
        keyword_tokens = [_quote_keyword(keyword) for keyword in config.keywords]
        queries.extend(
            SearchQuery("keywords", query)
            for query in _chunk_tokens(keyword_tokens, suffix=suffix)
        )

    return queries


def _as_utc(value: datetime) -> datetime:
    """把 datetime 规范为 UTC；无时区值按 UTC 解释。"""

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _json_safe(value: Any) -> Any:
    """递归转换为可以直接 JSON 序列化的数据。"""

    if isinstance(value, datetime):
        return _as_utc(value).isoformat()
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _make_title(username: str, content: str, max_length: int = 120) -> str:
    """为帖子生成紧凑标题。"""

    compact = " ".join(content.split())
    if len(compact) > max_length:
        compact = f"{compact[: max_length - 1].rstrip()}…"
    return f"@{username}: {compact or 'X 帖子'}"


def tweet_to_item(
    tweet: TweetLike,
    *,
    query: SearchQuery,
    collected_at: datetime,
) -> dict[str, Any]:
    """把 twscrape Tweet 转成统一监控字典。"""

    username = str(getattr(tweet.user, "username", "unknown"))
    content = str(tweet.rawContent or "")
    likes = int(tweet.likeCount or 0)
    retweets = int(tweet.retweetCount or 0)
    interaction_score = likes + retweets
    published_at = _as_utc(tweet.date).isoformat()
    collected_at_text = _as_utc(collected_at).isoformat()

    raw_tweet = tweet.dict()
    return {
        "source": "x",
        "title": _make_title(username, content),
        "url": str(tweet.url),
        "description": content,
        "stars": likes,
        "stars_today": retweets,
        "language": str(tweet.lang) if tweet.lang else None,
        "published_at": published_at,
        "raw": {
            "tweet": _json_safe(raw_tweet),
            "monitor": {
                "tweet_id": str(tweet.id),
                "username": username,
                "like_count": likes,
                "retweet_count": retweets,
                "quote_count": int(tweet.quoteCount or 0),
                "reply_count": int(tweet.replyCount or 0),
                "bookmark_count": int(tweet.bookmarkedCount or 0),
                "view_count": (
                    int(tweet.viewCount) if tweet.viewCount is not None else None
                ),
                "interaction_score": interaction_score,
                "matched_modes": [query.mode],
                "queries": [query.text],
                "collected_at": collected_at_text,
            },
        },
    }


def _merge_item(
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> None:
    """合并不同查询命中的同一帖子。"""

    existing["stars"] = max(int(existing["stars"]), int(incoming["stars"]))
    existing["stars_today"] = max(
        int(existing["stars_today"]),
        int(incoming["stars_today"]),
    )
    existing_monitor = existing["raw"]["monitor"]
    incoming_monitor = incoming["raw"]["monitor"]
    existing_monitor["interaction_score"] = (
        int(existing["stars"]) + int(existing["stars_today"])
    )
    existing_monitor["matched_modes"] = list(
        dict.fromkeys(
            [
                *existing_monitor["matched_modes"],
                *incoming_monitor["matched_modes"],
            ]
        )
    )
    existing_monitor["queries"] = list(
        dict.fromkeys(
            [
                *existing_monitor["queries"],
                *incoming_monitor["queries"],
            ]
        )
    )


async def setup_single_account(
    db_path: Path | str,
    account_name: str,
    cookies: str,
    *,
    replace: bool = False,
) -> None:
    """把一个 Cookie 会话写入专用 twscrape 数据库。

    Cookie 字符串至少应包含 ``auth_token`` 和 ``ct0``。若账号已存在，只有
    显式传入 ``replace=True`` 才会替换，避免误删有效会话。
    """

    if "auth_token=" not in cookies or "ct0=" not in cookies:
        raise XMonitorConfigurationError(
            "Cookie 必须同时包含 auth_token 和 ct0"
        )

    api_class = _require_twscrape()
    database = Path(db_path)
    database.parent.mkdir(parents=True, exist_ok=True)
    api = api_class(str(database), raise_when_no_account=True)
    existing = await api.pool.accounts_info()
    existing_names = {account["username"] for account in existing}

    if account_name in existing_names:
        if not replace:
            raise XMonitorConfigurationError(
                f"账号 {account_name!r} 已存在；如需更新请使用 --replace-cookie"
            )
        await api.pool.delete_accounts(account_name)

    remaining = await api.pool.accounts_info()
    if remaining:
        raise XMonitorConfigurationError(
            "该数据库含有其他账号。请使用专用于当前 X 账号的新数据库文件"
        )

    await api.pool.add_account_cookies(account_name, cookies)
    status = await api.pool.accounts_info()
    if len(status) != 1 or not status[0]["active"]:
        raise XMonitorConfigurationError(
            "Cookie 已保存但账号未激活，请确认 auth_token 与 ct0 仍然有效"
        )


class XMonitor:
    """使用单个 twscrape 会话执行低频 X 监控。"""

    def __init__(
        self,
        config: XMonitorConfig,
        *,
        api: Any | None = None,
    ) -> None:
        self.config = config
        self._api = api

    def _get_api(self) -> Any:
        """延迟创建 twscrape API，便于测试注入。"""

        if self._api is None:
            api_class = _require_twscrape()
            self.config.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._api = api_class(
                str(self.config.db_path),
                proxy=self.config.proxy,
                raise_when_no_account=True,
                wait_timeout=self.config.account_wait_seconds,
                wait_interval=1,
            )
        return self._api

    async def _verify_single_account(self) -> None:
        """确保专用数据库中恰好有一个激活账号。"""

        accounts = await self._get_api().pool.accounts_info()
        if not accounts:
            raise XMonitorConfigurationError(
                "尚未配置 X 会话，请先运行 python sources/x_monitor.py --setup-cookie"
            )
        if len(accounts) != 1:
            raise XMonitorConfigurationError(
                "当前实现只允许一个账号；请改用只包含当前账号的专用数据库"
            )
        account = accounts[0]
        if account["username"] != self.config.account_name:
            raise XMonitorConfigurationError(
                f"数据库账号为 {account['username']!r}，"
                f"配置期望 {self.config.account_name!r}"
            )
        if not account["active"]:
            raise XMonitorConfigurationError(
                "当前 X 会话已失效，请重新执行 --setup-cookie --replace-cookie"
            )

    async def fetch(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """抓取并返回最近时间窗内的高互动帖子。

        查询按顺序低频执行。若单账号在部分查询后被限流，返回已取得的部分
        结果；若首条查询就无可用账号，则抛出 ``XMonitorRateLimitError``。
        """

        await self._verify_single_account()
        current_time = _as_utc(now or datetime.now(timezone.utc))
        cutoff = current_time - timedelta(hours=self.config.lookback_hours)
        queries = build_search_queries(self.config, cutoff)
        if not queries:
            return []

        api = self._get_api()
        items_by_id: dict[str, dict[str, Any]] = {}
        completed_queries = 0

        for index, query in enumerate(queries):
            LOGGER.info("执行 X %s 查询 %d/%d", query.mode, index + 1, len(queries))
            try:
                generator = api.search(query.text, limit=self.config.per_query_limit)
                async with aclosing(generator) as tweets:
                    async for tweet in tweets:
                        tweet_date = _as_utc(tweet.date)
                        engagement = int(tweet.likeCount or 0) + int(
                            tweet.retweetCount or 0
                        )
                        if tweet_date < cutoff or tweet_date > current_time:
                            continue
                        if engagement < self.config.min_engagement:
                            continue

                        item = tweet_to_item(
                            tweet,
                            query=query,
                            collected_at=current_time,
                        )
                        if not is_ai_tech_relevant(item):
                            continue
                        tweet_id = item["raw"]["monitor"]["tweet_id"]
                        if tweet_id in items_by_id:
                            _merge_item(items_by_id[tweet_id], item)
                        else:
                            items_by_id[tweet_id] = item
                completed_queries += 1
            except NoAccountError as exc:
                message = (
                    "当前单账号不可用或该搜索端点正被限流；"
                    "本轮停止，等待下一小时/两小时周期"
                )
                if completed_queries == 0:
                    raise XMonitorRateLimitError(message) from exc
                LOGGER.warning("%s；返回已完成查询的部分结果", message)
                break

            if index < len(queries) - 1:
                delay = random.uniform(*self.config.query_delay_range)
                if delay:
                    await asyncio.sleep(delay)

        results = list(items_by_id.values())
        results.sort(
            key=lambda item: (
                int(item["raw"]["monitor"]["interaction_score"]),
                item["published_at"],
            ),
            reverse=True,
        )
        return results[: self.config.result_limit]

    async def batches(
        self,
        *,
        interval_hours: float = DEFAULT_INTERVAL_HOURS,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """按低频间隔持续产出监控批次。

        为保护当前账号，间隔小于一小时会被拒绝。主项目已有调度器时应直接
        调用 ``fetch()``，不要同时启动本循环。
        """

        if interval_hours < MIN_INTERVAL_HOURS:
            raise XMonitorConfigurationError("持续监控间隔不得小于 1 小时")

        interval_seconds = interval_hours * 3600
        while True:
            try:
                yield await self.fetch()
            except XMonitorRateLimitError as exc:
                LOGGER.warning("%s", exc)
                yield []
            await asyncio.sleep(interval_seconds)


async def monitor_x(
    *,
    handles: Sequence[str] = (),
    keywords: Sequence[str] = DEFAULT_KEYWORDS,
    mode: str = "both",
    db_path: Path | str = Path("data/x-account.db"),
    account_name: str = "current_x",
    proxy: str | None = None,
    lookback_hours: float = 24.0,
    min_engagement: int = 10,
    result_limit: int = 30,
) -> list[dict[str, Any]]:
    """便捷入口：构建配置并执行一次 X 监控。"""

    config = XMonitorConfig(
        db_path=Path(db_path),
        account_name=account_name,
        proxy=proxy,
        mode=mode,
        handles=tuple(handles),
        keywords=tuple(keywords),
        lookback_hours=lookback_hours,
        min_engagement=min_engagement,
        result_limit=result_limit,
    )
    return await XMonitor(config).fetch()


def _build_argument_parser() -> argparse.ArgumentParser:
    """构建命令行参数。"""

    defaults = XMonitorConfig.from_env()
    parser = argparse.ArgumentParser(
        description="使用一个当前 X 账号监控最近 24 小时的 AI 热门帖子",
    )
    parser.add_argument("--db", type=Path, default=defaults.db_path)
    parser.add_argument("--account-name", default=defaults.account_name)
    parser.add_argument(
        "--proxy",
        default=defaults.proxy,
        help="X 网络代理，例如 http://127.0.0.1:7890",
    )
    parser.add_argument(
        "--setup-cookie",
        action="store_true",
        help="交互式录入当前账号的 auth_token 和 ct0",
    )
    parser.add_argument(
        "--replace-cookie",
        action="store_true",
        help="配合 --setup-cookie 替换已失效会话",
    )
    parser.add_argument("--mode", choices=sorted(VALID_MODES), default=defaults.mode)
    parser.add_argument(
        "--handles",
        nargs="*",
        default=list(defaults.handles),
        help="要监控的 X 用户名，不带或带 @ 均可",
    )
    parser.add_argument(
        "--keywords",
        nargs="*",
        default=list(defaults.keywords),
        help="关键词列表",
    )
    parser.add_argument("--lookback-hours", type=float, default=24.0)
    parser.add_argument(
        "--min-engagement",
        type=int,
        default=defaults.min_engagement,
        help="最小点赞数加转发数",
    )
    parser.add_argument("--limit", type=int, default=defaults.result_limit)
    parser.add_argument(
        "--once",
        action="store_true",
        help="只执行一次（没有设置 interval-hours 时也是一次）",
    )
    parser.add_argument(
        "--interval-hours",
        type=float,
        default=0.0,
        help="持续运行间隔；推荐 2，且不得小于 1",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="显示运行与限流日志",
    )
    return parser


def _config_from_args(args: argparse.Namespace) -> XMonitorConfig:
    """把命令行参数转换成配置。"""

    return XMonitorConfig(
        db_path=args.db,
        account_name=args.account_name,
        proxy=args.proxy,
        mode=args.mode,
        handles=tuple(args.handles),
        keywords=tuple(args.keywords),
        lookback_hours=args.lookback_hours,
        min_engagement=args.min_engagement,
        result_limit=args.limit,
    )


def _print_items(items: Iterable[dict[str, Any]]) -> None:
    """以 UTF-8 JSON 输出一批结果。"""

    print(json.dumps(list(items), ensure_ascii=False, indent=2))


async def _async_main(args: argparse.Namespace) -> None:
    """执行命令行入口。"""

    if args.setup_cookie:
        cookie = os.getenv("X_MONITOR_COOKIE") or getpass.getpass(
            "请粘贴仅包含 auth_token 与 ct0 的 Cookie 字符串（输入不回显）："
        )
        await setup_single_account(
            args.db,
            args.account_name,
            cookie.strip(),
            replace=args.replace_cookie,
        )
        print(f"单账号会话已保存到 {args.db}")
        return

    config = _config_from_args(args)
    monitor = XMonitor(config)

    if args.once or args.interval_hours == 0:
        _print_items(await monitor.fetch())
        return
    if args.interval_hours < MIN_INTERVAL_HOURS:
        raise XMonitorConfigurationError("interval-hours 不得小于 1")

    async for items in monitor.batches(interval_hours=args.interval_hours):
        _print_items(items)


def main() -> None:
    """运行完整命令行示例。"""

    args = _build_argument_parser().parse_args()
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(_async_main(args))
    except XMonitorError as exc:
        raise SystemExit(f"X 监控失败：{exc}") from exc


if __name__ == "__main__":
    main()
