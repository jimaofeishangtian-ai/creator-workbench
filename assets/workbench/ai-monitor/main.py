"""AI 热点监控服务主入口。

默认启动 APScheduler：

* 北京时间每 4 小时并发采集 AI HOT、GitHub Trending 和 X；
* 00:00、04:00 只静默采集，凌晨不发送通知；
* 08:00 推送夜间评分最高 4 条，12:00、16:00、20:00 推送各时段热点。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import Settings
from notifier import (
    FeishuNotifier,
    NotificationResult,
    OpenClawNotifier,
    format_daily_report,
)
from scorer import SCORING_VERSION, score_items
from sources.aihot import AIHotClient
from sources.github_trending import fetch_github_trending_async
from sources.rss import FeedClient, load_feeds
from sources.x_monitor import XMonitor, XMonitorConfig
from storage import Storage, deduplicate_batch
from translator import ChineseTranslator
from timeline import effective_time, is_backfill

LOGGER = logging.getLogger(__name__)
QUIET_END_HOUR = 8
SCHEDULED_SCAN_HOURS = (0, 4, 8, 12, 16, 20)
SCHEDULED_SCAN_MINUTE = 10

TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("求职", re.compile(r"job search|job application|career|\bjobs?\b|\bapply\b|求职|招聘", re.I)),
    ("安全", re.compile(r"security|cyber|penetration|red team|漏洞|安全|渗透|红队", re.I)),
    ("图像设计", re.compile(r"image|photo|diagram|flowchart|design|图像|图片|抠图|设计|流程图", re.I)),
    ("视频音频", re.compile(r"video|audio|speech|transcrib|dictat|视频|音频|语音|字幕|转录", re.I)),
    ("MCP接入", re.compile(r"\bmcp\b|model context protocol|api gateway|api proxy|中转|网关", re.I)),
    ("知识记忆", re.compile(r"agent memory|long[- ]term memory|knowledge base|\brag\b|second brain|obsidian|智能体记忆|长期记忆|知识库|第二大脑", re.I)),
    ("本地模型", re.compile(r"fine[- ]?tun|inference|quantiz|local gpu|微调|推理|量化|本地显卡", re.I)),
    ("开发编程", re.compile(r"coding|code review|developer|terminal|cli|编程|代码|开发|终端", re.I)),
    ("Skill插件", re.compile(r"\bskills?\b|\bplugins?\b|\bextensions?\b|技能|插件|扩展", re.I)),
    ("工作流", re.compile(r"workflow|automation|工作流|自动化", re.I)),
    ("搜索研究", re.compile(r"search|crawl|research|搜索|爬取|研究", re.I)),
)


@dataclass(frozen=True, slots=True)
class SourceResult:
    """单一数据源的采集结果。"""

    name: str
    items: list[dict[str, Any]]
    error: str | None = None


def _all_succeeded(results: list[NotificationResult]) -> bool:
    return bool(results) and all(result.success for result in results)


def _result_error(results: list[NotificationResult]) -> str:
    errors = [result.error for result in results if result.error]
    return "; ".join(errors) or "OpenClaw 返回未知错误"


def _is_weixin_context_error(error: str) -> bool:
    """识别必须由新的微信入站消息恢复的会话上下文错误。"""

    normalized = error.casefold()
    return any(
        marker in normalized
        for marker in (
            "prepare failed",
            "missing context token",
            "ret=-2",
        )
    )


def is_quiet_time(local_time: datetime) -> bool:
    """北京时间 00:00–07:59 为强制静默时段。"""

    return 0 <= local_time.hour < QUIET_END_HOUR


def _topic_bucket(item: dict[str, Any]) -> str:
    """为候选分配实用主题，避免同一轮被同类项目刷屏。"""

    text = " ".join(
        str(item.get(field) or "")
        for field in ("title", "description", "creator_reason")
    )
    for topic, pattern in TOPIC_PATTERNS:
        if pattern.search(text):
            return topic
    return f"其他:{item.get('url') or item.get('title') or id(item)}"


def _select_diverse_items(
    items: list[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """优先选择不同实用主题；不足时再允许同主题最多两条。"""

    selected: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    topic_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}

    def categories(item: dict[str, Any]) -> list[str]:
        text = " ".join(str(item.get(field) or "") for field in ("title", "description"))
        result = []
        if item.get("source") == "github" and float(item.get("stars") or 0) >= 75_000:
            result.append("mature")
        if re.search(r"awesome[- /]|资源合集|精选合集", text, re.I):
            result.append("collection")
        if re.search(r"agent.{0,20}(?:framework|platform)|智能体(?:框架|平台)", text, re.I):
            result.append("framework")
        return result

    def within_quota(item: dict[str, Any]) -> bool:
        return all(category_counts.get(category, 0) < 1 for category in categories(item))

    def accept(item: dict[str, Any], topic: str) -> None:
        selected.append(item)
        topic_counts[topic] = topic_counts.get(topic, 0) + 1
        for category in categories(item):
            category_counts[category] = category_counts.get(category, 0) + 1

    for item in items:
        if not within_quota(item):
            continue
        topic = _topic_bucket(item)
        preferred_limit = 2 if topic == "Skill插件" else 1
        if topic_counts.get(topic, 0) >= preferred_limit:
            deferred.append(item)
            continue
        accept(item, topic)
        if len(selected) >= limit:
            return selected

    for item in deferred:
        topic = _topic_bucket(item)
        if topic_counts.get(topic, 0) >= 2 or not within_quota(item):
            continue
        accept(item, topic)
        if len(selected) >= limit:
            break
    return selected


def _parse_item_time(value: Any, target_timezone: Any) -> datetime | None:
    """解析条目时间并转换到配置时区。"""

    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(target_timezone)


def _effective_item_time(
    item: dict[str, Any],
    target_timezone: Any,
) -> datetime | None:
    """原文发布时间与收录时间采用相同的历史回填口径。"""
    value = effective_time(item)
    return value.astimezone(target_timezone) if value else None


def _in_delivery_window(
    item: dict[str, Any],
    *,
    start: datetime,
    end: datetime,
) -> bool:
    """判断条目是否属于本次时间窗口；失败重试项不受窗口限制。"""

    if (
        int(item.get("_push_attempts") or 0) > 0
        or _is_weixin_context_error(str(item.get("_push_error") or ""))
    ):
        return True
    effective_time = _effective_item_time(item, start.tzinfo)
    return bool(effective_time and start <= effective_time < end)


class AIMonitorApplication:
    """组装采集、存储、评分与通知的应用服务。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.storage = Storage(settings.database_path)
        self.aihot = AIHotClient()
        self.feeds = FeedClient(proxy=settings.rss_proxy)
        self.translator = ChineseTranslator(
            settings.translation_cache_path,
            enabled=settings.translation_enabled,
            proxy=settings.translation_proxy,
            timeout_seconds=settings.translation_timeout_seconds,
        )
        if settings.notification_provider == "feishu":
            self.notifier = FeishuNotifier(
                webhook_url=settings.feishu_webhook_url,
                secret=settings.feishu_webhook_secret,
                timeout_seconds=settings.feishu_timeout_seconds,
                dry_run=settings.dry_run,
                translator=self.translator,
            )
        else:
            self.notifier = OpenClawNotifier(
                cli=settings.openclaw_cli,
                channel=settings.openclaw_channel,
                account=settings.openclaw_account,
                target=settings.openclaw_target,
                timeout_seconds=settings.openclaw_timeout_seconds,
                dry_run=settings.dry_run,
                translator=self.translator,
            )
        self._scan_lock = asyncio.Lock()
        self._daily_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """初始化数据库。"""

        await self.storage.initialize()
        await self.translator.initialize()

    async def close(self) -> None:
        """释放 HTTP 客户端。"""

        await self.aihot.close()
        await self.feeds.close()
        await self.notifier.close()
        await self.translator.close()

    async def _safe_collect(
        self,
        name: str,
        awaitable: Awaitable[list[dict[str, Any]]],
    ) -> SourceResult:
        """隔离单一来源故障，不让其阻断其他来源。"""

        try:
            items = await awaitable
            LOGGER.info("%s 收集到 %d 条", name, len(items))
            return SourceResult(name=name, items=items)
        except Exception as exc:
            LOGGER.warning("%s 采集失败：%s", name, exc)
            return SourceResult(name=name, items=[], error=str(exc))

    def _build_x_monitor(self) -> XMonitor:
        config = XMonitorConfig(
            db_path=self.settings.x_database_path,
            account_name=self.settings.x_account_name,
            proxy=self.settings.x_proxy,
            mode=self.settings.x_mode,
            handles=self.settings.x_handles,
            keywords=self.settings.x_keywords,
            min_engagement=self.settings.x_min_engagement,
            result_limit=self.settings.x_result_limit,
        )
        return XMonitor(config)

    async def collect_all(self) -> list[SourceResult]:
        """并发收集启用的数据源。"""

        jobs: list[tuple[str, Awaitable[list[dict[str, Any]]]]] = []
        if self.settings.aihot_enabled:
            jobs.append(
                (
                    "aihot",
                    self.aihot.fetch(limit=self.settings.aihot_limit,
                        max_pages=self.settings.aihot_max_pages,
                        keywords=self.settings.aihot_keywords),
                )
            )
        if self.settings.github_enabled:
            jobs.append(
                (
                    "github",
                    fetch_github_trending_async(),
                )
            )
        if self.settings.x_enabled:
            jobs.append(("x", self._build_x_monitor().fetch()))
        if self.settings.rss_enabled:
            for source in load_feeds():
                jobs.append((source["id"], self.feeds.fetch(source, limit=self.settings.rss_limit)))

        return list(
            await asyncio.gather(
                *(self._safe_collect(name, job) for name, job in jobs)
            )
        )

    async def _push_pending(
        self,
        *,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        heading: str = "⚡ AI 热点监控",
        intro: str | None = None,
    ) -> int:
        """按时间窗口推送达到阈值的条目，凌晨始终静默。"""

        local_now = datetime.now(self.settings.timezone)
        if is_quiet_time(local_now):
            LOGGER.info("北京时间 00:00–07:59 为静默期，本轮只采集不推送")
            return 0

        if not self.settings.notifications_enabled:
            LOGGER.info("通知已通过 AI_MONITOR_NOTIFICATIONS 关闭")
            return 0
        if not self.notifier.configured:
            LOGGER.warning(
                "%s 通知未配置，请检查对应环境变量",
                self.settings.notification_provider,
            )
            return 0

        query_limit = max(5000, self.settings.realtime_push_limit)
        pending = await self.storage.pending_items(
            min_score=0,
            limit=query_limit,
        )
        # 数据库中可能保留旧版评分；发送前按当前“工具教学价值”规则复核，
        # 防止模型新闻、观点或漏洞动态沿用历史高分进入推送。
        pending = score_items(pending, historical_titles=(), preserve_novelty=True)
        pending = [
            item
            for item in pending
            if float(item.get("score") or 0)
            >= self.settings.score_threshold
            and not is_backfill(item)
        ]
        if window_start is not None:
            end = window_end or local_now
            pending = [
                item
                for item in pending
                if _in_delivery_window(item, start=window_start, end=end)
            ]
        pending = _select_diverse_items(
            pending,
            limit=self.settings.realtime_push_limit,
        )
        if not pending:
            LOGGER.info(
                "当前时间窗口没有达到 %.1f 分的待推送热点",
                self.settings.score_threshold,
            )
            return 0

        results = await self.notifier.send_realtime(
            pending,
            max_items=self.settings.realtime_push_limit,
            heading=heading,
            intro=intro,
        )
        item_ids = [int(item["_storage_id"]) for item in pending]
        if _all_succeeded(results):
            if self.settings.dry_run:
                LOGGER.info("OpenClaw dry-run 成功，未标记为已推送")
                return 0
            await self.storage.mark_pushed(item_ids)
            LOGGER.info(
                "已通过 %s 推送 %d 条热点",
                self.settings.notification_provider,
                len(pending),
            )
            return len(pending)

        error = _result_error(results)
        if not self.settings.dry_run:
            if _is_weixin_context_error(error):
                await self.storage.defer_push(item_ids, error)
                LOGGER.warning(
                    "微信会话上下文失效，候选已保留且不消耗重试次数"
                )
            else:
                await self.storage.mark_push_failed(item_ids, error)
        LOGGER.error(
            "%s 热点推送失败：%s",
            self.settings.notification_provider,
            error,
        )
        return 0

    async def run_scan(
        self,
        *,
        push_window_start: datetime | None = None,
        push_heading: str = "⚡ AI 热点监控",
        push_intro: str | None = None,
    ) -> dict[str, Any]:
        """执行一次采集、去重、评分、入库和推送。"""

        if self._scan_lock.locked():
            LOGGER.warning("上一轮扫描仍在运行，本轮跳过")
            return {"skipped": True}

        async with self._scan_lock:
            started = datetime.now(self.settings.timezone)
            LOGGER.info("开始 AI 热点扫描：%s", started.isoformat())
            results = await self.collect_all()
            collected = [
                item
                for result in results
                for item in result.items
            ]
            unique = deduplicate_batch(collected)
            unique = await self.storage.attach_first_seen(unique)
            historical_titles = await self.storage.recent_titles()
            decisions: list[dict[str, Any]] = []
            scored = score_items(
                unique,
                historical_titles=historical_titles,
                decisions=decisions,
            )
            filtered_out = len(unique) - len(scored)
            new_items = await self.storage.upsert_items(scored)
            pushed = await self._push_pending(
                window_start=push_window_start,
                heading=push_heading,
                intro=push_intro,
            )
            pruned = await self.storage.prune(self.settings.retention_days)

            summary = {
                "started_at": started.isoformat(),
                "source_counts": {
                    result.name: len(result.items) for result in results
                },
                "source_errors": {
                    result.name: result.error
                    for result in results
                    if result.error
                },
                "collected": len(collected),
                "batch_unique": len(unique),
                "filtered_non_ai": filtered_out,
                "eligible_ai_tech": len(scored),
                "new_items": len(new_items),
                "pushed": pushed,
                "pruned": pruned,
                "aihot_partial_errors": dict(self.aihot.last_errors),
                "above_threshold": sum(float(item.get("score") or 0) >= self.settings.score_threshold and not is_backfill(item) for item in scored),
                "scoring_version": SCORING_VERSION,
            }
            await self.storage.record_scan({**summary, "rejected_candidates": decisions})
            LOGGER.info("扫描完成：%s", summary)
            return summary

    async def run_scheduled_scan(self) -> dict[str, Any]:
        """执行 4 小时周期任务，并为 08:00 使用夜间八小时窗口。"""

        local_now = datetime.now(self.settings.timezone)
        if local_now.hour < QUIET_END_HOUR:
            return await self.run_scan()

        if local_now.hour < 12:
            window_start = local_now.replace(
                hour=0,
                minute=0,
                second=0,
                microsecond=0,
            )
            return await self.run_scan(
                push_window_start=window_start,
                push_heading="🌅 AI 夜间热点精选",
                push_intro=(
                    "凌晨 00:00–07:59 期间评分最高、最适合实操的 AI 热点"
                    f"（最多 {self.settings.realtime_push_limit} 条）："
                ),
            )

        window_start = local_now.replace(
            hour=local_now.hour - 4,
            minute=0,
            second=0,
            microsecond=0,
        )
        return await self.run_scan(
            push_window_start=window_start,
            push_intro="过去约 4 小时评分最高的 AI 技术热点：",
        )

    async def run_daily_report(
        self,
        *,
        refresh: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """生成并发送北京时间当日早报。"""

        if self._daily_lock.locked():
            LOGGER.warning("日报任务仍在运行，本轮跳过")
            return {"skipped": True}

        async with self._daily_lock:
            if refresh:
                await self.run_scan()

            local_now = datetime.now(self.settings.timezone)
            report_date = local_now.date().isoformat()
            if not force and await self.storage.report_was_sent(report_date):
                LOGGER.info("%s 日报已经发送，跳过", report_date)
                return {"already_sent": True, "date": report_date}

            items = await self.storage.daily_items(
                hours=24,
                limit=max(50, self.settings.daily_report_limit),
                min_score=0,
            )
            items = [item for item in score_items(items, historical_titles=(), preserve_novelty=True)
                     if float(item.get("score") or 0) >= self.settings.score_threshold and not is_backfill(item)]
            items = _select_diverse_items(items, limit=self.settings.daily_report_limit)
            preview = format_daily_report(
                items,
                report_date=report_date,
                max_items=self.settings.daily_report_limit,
            )

            if (
                not self.settings.notifications_enabled
                or not self.notifier.configured
            ):
                LOGGER.warning("日报未发送，通知通道尚未配置")
                LOGGER.info("日报预览：\n%s", preview)
                return {
                    "date": report_date,
                    "item_count": len(items),
                    "sent": False,
                    "reason": "notifier_not_configured",
                }

            if is_quiet_time(local_now):
                LOGGER.info("日报处于凌晨静默期，仅生成预览、不发送")
                return {
                    "date": report_date,
                    "item_count": len(items),
                    "sent": False,
                    "reason": "quiet_hours",
                }

            results = await self.notifier.send_daily(
                items,
                report_date=report_date,
                max_items=self.settings.daily_report_limit,
            )
            if _all_succeeded(results):
                if not self.settings.dry_run:
                    await self.storage.record_daily_report(
                        report_date,
                        item_count=len(items),
                        status="sent",
                    )
                LOGGER.info("%s AI 热点日报%s完成", report_date, " dry-run " if self.settings.dry_run else "")
                return {
                    "date": report_date,
                    "item_count": len(items),
                    "sent": not self.settings.dry_run,
                    "dry_run": self.settings.dry_run,
                }

            error = _result_error(results)
            if not self.settings.dry_run:
                await self.storage.record_daily_report(
                    report_date,
                    item_count=len(items),
                    status="failed",
                    error=error,
                )
            LOGGER.error("日报发送失败：%s", error)
            return {
                "date": report_date,
                "item_count": len(items),
                "sent": False,
                "error": error,
            }


async def run_scheduler(settings: Settings) -> None:
    """启动 APScheduler 并持续运行。"""

    app = AIMonitorApplication(settings)
    await app.initialize()
    scheduler = AsyncIOScheduler(timezone=settings.timezone)
    scheduler.add_job(
        app.run_scheduled_scan,
        trigger=CronTrigger(
            hour=",".join(str(hour) for hour in SCHEDULED_SCAN_HOURS),
            minute=SCHEDULED_SCAN_MINUTE,
            timezone=settings.timezone,
        ),
        id="ai-hotspot-scan",
        name="AI 热点四小时扫描",
        coalesce=True,
        max_instances=1,
        misfire_grace_time=30 * 60,
        replace_existing=True,
    )
    scheduler.start()
    LOGGER.info(
        "调度器已启动：00:10/04:10 静默采集；08:10 夜间 Top %d；"
        "12:10/16:10/20:10 推送（%s）",
        settings.realtime_push_limit,
        settings.timezone_name,
    )

    try:
        await asyncio.Event().wait()
    finally:
        scheduler.shutdown(wait=False)
        await app.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="低成本 AI 热点监控服务")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="执行一次完整扫描")
    mode.add_argument(
        "--daily-once",
        action="store_true",
        help="立即刷新并生成一次日报",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="验证 OpenClaw 发送参数但不实际发微信",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="配合 --daily-once 忽略当日已发送记录",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="覆盖日志级别",
    )
    return parser


async def _run_cli(args: argparse.Namespace, settings: Settings) -> None:
    if not args.once and not args.daily_once:
        await run_scheduler(settings)
        return

    app = AIMonitorApplication(settings)
    await app.initialize()
    try:
        if args.daily_once:
            result = await app.run_daily_report(force=args.force)
        else:
            result = await app.run_scan()
        print(result)
    finally:
        await app.close()


def main() -> None:
    """命令行入口。"""

    args = _build_parser().parse_args()
    settings = Settings.from_env()
    if args.dry_run:
        settings = replace(settings, dry_run=True)
    log_level = args.log_level or settings.log_level
    logging.basicConfig(
        level=getattr(logging, log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(_run_cli(args, settings))
    except KeyboardInterrupt:
        LOGGER.info("已停止 AI Monitor")


if __name__ == "__main__":
    main()
