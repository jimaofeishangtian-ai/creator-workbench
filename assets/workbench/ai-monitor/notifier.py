"""通过飞书 Webhook 或 OpenClaw 微信通道发送 AI 热点通知。

飞书通知器使用异步 HTTP 客户端；微信通知器只调用本机 OpenClaw CLI。
两种通道均支持 dry-run 端到端验证而不实际发送。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import httpx

from translator import ChineseTranslator

LOGGER = logging.getLogger(__name__)

SOURCE_LABELS = {
    "aihot": "AI HOT",
    "github": "GitHub",
    "x": "X",
    "producthunt": "Product Hunt",
    "rss": "RSS",
}


class NotificationError(RuntimeError):
    """通知通道配置或调用失败。"""


@dataclass(frozen=True, slots=True)
class NotificationResult:
    """一次消息发送结果。"""

    success: bool
    dry_run: bool
    output: str = ""
    error: str = ""


def _truncate(text: str, limit: int) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 1].rstrip()}…"


def _source_label(item: dict[str, Any]) -> str:
    source = str(item.get("source") or "unknown")
    if source == "rss":
        return str((item.get("raw") or {}).get("source_name") or "RSS")
    return SOURCE_LABELS.get(source, source)


def format_realtime_message(
    items: list[dict[str, Any]],
    *,
    max_items: int = 8,
    heading: str = "⚡ AI 热点监控",
    intro: str | None = None,
) -> str:
    """格式化定时热点推送。"""

    selected = items[:max_items]
    lines = [
        heading,
        intro or f"发现 {len(selected)} 条达到推送阈值的新热点：",
        "",
    ]
    for index, item in enumerate(selected, start=1):
        title = _truncate(
            str(item.get("title_zh") or item.get("title") or "未命名热点"),
            90,
        )
        score = float(item.get("score") or 0)
        lines.append(f"{index}. [{_source_label(item)}｜{score:.1f}分] {title}")
        description = _truncate(
            str(item.get("description_zh") or item.get("description") or ""),
            120,
        )
        if description:
            lines.append(f"   {description}")
        if item.get("url"):
            lines.append(f"   {item['url']}")
        lines.append("")
    lines.append("已优先筛选 AI 工具、开源仓库及高价值技术动态。")
    return "\n".join(lines).strip()


def _topic_words(items: Iterable[dict[str, Any]], limit: int = 5) -> list[str]:
    """从标题中提取简单的英文/数字热点词。"""

    stopwords = {
        "the",
        "and",
        "for",
        "with",
        "from",
        "this",
        "that",
        "发布",
        "推出",
        "最新",
    }
    words: list[str] = []
    for item in items:
        title = str(item.get("title_zh") or item.get("title") or "")
        for token in title.replace("/", " ").replace("：", " ").split():
            cleaned = token.strip("，。！？,:;()[]{}").casefold()
            if len(cleaned) >= 2 and cleaned not in stopwords:
                words.append(cleaned)
    return [word for word, _ in Counter(words).most_common(limit)]


def format_daily_report(
    items: list[dict[str, Any]],
    *,
    report_date: str,
    max_items: int = 10,
) -> str:
    """生成确定性的「AI 热点日报」文本。"""

    source_counts = Counter(_source_label(item) for item in items)
    source_summary = "、".join(
        f"{source} {count}条" for source, count in source_counts.most_common()
    )
    topics = _topic_words(items)

    lines = [
        f"☀️ AI 热点日报｜{report_date}",
        f"过去24小时共收录 {len(items)} 条有效热点。",
    ]
    if source_summary:
        lines.append(f"来源分布：{source_summary}。")
    if topics:
        lines.append(f"高频焦点：{'、'.join(topics)}。")
    lines.extend(["", "今日重点："])

    if not items:
        lines.append("当前没有可用热点记录。")
    else:
        for index, item in enumerate(items[:max_items], start=1):
            title = _truncate(
                str(item.get("title_zh") or item.get("title") or "未命名热点"),
                90,
            )
            score = float(item.get("score") or 0)
            lines.append(
                f"{index}. [{_source_label(item)}｜{score:.1f}分] {title}"
            )
            if item.get("url"):
                lines.append(f"   {item['url']}")

    lines.extend(
        [
            "",
            "观察：榜单按综合分排序，已同时考虑时效、互动、新颖度与 AI HOT 精选信号。",
        ]
    )
    return "\n".join(lines).strip()


def _utf8_size(text: str) -> int:
    """返回文本在线路上传输时的 UTF-8 字节数。"""

    return len(text.encode("utf-8"))


def _split_block(
    block: str,
    *,
    max_chars: int,
    max_bytes: int,
) -> list[str]:
    """同时按字符数和 UTF-8 字节数拆分单个超长文本块。"""

    chunks: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for character in block:
        character_bytes = _utf8_size(character)
        if current and (
            len(current) + 1 > max_chars
            or current_bytes + character_bytes > max_bytes
        ):
            chunks.append("".join(current))
            current = []
            current_bytes = 0
        current.append(character)
        current_bytes += character_bytes
    if current:
        chunks.append("".join(current))
    return chunks


def split_message(
    message: str,
    *,
    max_chars: int = 3500,
    max_bytes: int = 9000,
) -> list[str]:
    """按空行安全拆分，同时尽量减少微信会话额度消耗。

    腾讯微信插件声明的文本分块上限为 4000 字符，因此保留 500 字符余量；
    同时设置较宽松的 UTF-8 字节保护线。常规 8 条热点应合并为一条消息。
    """

    if max_chars < 256:
        raise ValueError("max_chars 不能小于 256")
    if max_bytes < 256:
        raise ValueError("max_bytes 不能小于 256")
    if len(message) <= max_chars and _utf8_size(message) <= max_bytes:
        return [message]

    chunks: list[str] = []
    current = ""
    for block in message.split("\n\n"):
        candidate = block if not current else f"{current}\n\n{block}"
        if len(candidate) <= max_chars and _utf8_size(candidate) <= max_bytes:
            current = candidate
            continue
        if current:
            chunks.append(current)
        block_chunks = _split_block(
            block,
            max_chars=max_chars,
            max_bytes=max_bytes,
        )
        chunks.extend(block_chunks[:-1])
        current = block_chunks[-1] if block_chunks else ""
    if current:
        chunks.append(current)
    return chunks


class FeishuNotifier:
    """使用飞书群自定义机器人 Webhook 发送消息卡片。"""

    def __init__(
        self,
        *,
        webhook_url: str,
        secret: str | None = None,
        timeout_seconds: int = 30,
        dry_run: bool = False,
        translator: ChineseTranslator | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.secret = secret.strip() if secret else None
        self.dry_run = dry_run
        self.translator = translator
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds)
        )

    @property
    def configured(self) -> bool:
        """Webhook 是否已配置。"""

        return bool(self.webhook_url)

    def _signature(self, timestamp: str) -> str:
        """按飞书规范生成自定义机器人签名。"""

        if not self.secret:
            return ""
        string_to_sign = f"{timestamp}\n{self.secret}"
        digest = hmac.new(
            string_to_sign.encode("utf-8"),
            digestmod=hashlib.sha256,
        ).digest()
        return base64.b64encode(digest).decode("ascii")

    @staticmethod
    def _response_succeeded(payload: Any) -> bool:
        """兼容飞书新旧两种成功响应字段。"""

        if not isinstance(payload, dict):
            return False
        return payload.get("code") == 0 or payload.get("StatusCode") == 0

    async def _post_payload(
        self,
        payload: dict[str, Any],
    ) -> NotificationResult:
        """发送消息；遇到飞书系统级限流时自动退避重试。"""

        if not self.configured:
            raise NotificationError("缺少 FEISHU_WEBHOOK_URL")
        if self.dry_run:
            return NotificationResult(
                success=True,
                dry_run=True,
                output="Feishu dry-run",
            )

        retry_delays = (0, 10, 30)
        last_error = ""
        for attempt, delay in enumerate(retry_delays, start=1):
            if delay:
                LOGGER.warning(
                    "飞书触发系统限流，%d 秒后进行第 %d 次投递",
                    delay,
                    attempt,
                )
                await asyncio.sleep(delay)

            if self.secret:
                timestamp = str(int(time.time()))
                payload["timestamp"] = timestamp
                payload["sign"] = self._signature(timestamp)

            try:
                response = await self._client.post(
                    self.webhook_url,
                    json=payload,
                )
                response.raise_for_status()
                response_payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                last_error = f"飞书 Webhook 请求失败：{exc}"
                if attempt < len(retry_delays):
                    continue
                return NotificationResult(
                    success=False,
                    dry_run=False,
                    error=last_error,
                )

            success = self._response_succeeded(response_payload)
            output = json.dumps(
                response_payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if success:
                return NotificationResult(
                    success=True,
                    dry_run=False,
                    output=output[-4000:],
                )

            code = response_payload.get("code")
            last_error = f"飞书拒绝消息：{output[-2000:]}"
            if code != 11232 or attempt >= len(retry_delays):
                return NotificationResult(
                    success=False,
                    dry_run=False,
                    output=output[-4000:],
                    error=last_error,
                )

        return NotificationResult(
            success=False,
            dry_run=False,
            error=last_error or "飞书投递失败",
        )

    async def send_text(self, message: str) -> NotificationResult:
        """发送一条纯文本消息，主要用于测试和降级。"""

        return await self._post_payload(
            {
                "msg_type": "text",
                "content": {"text": message},
            }
        )

    async def send_message(self, message: str) -> list[NotificationResult]:
        """按飞书消息大小限制拆分并依次发送纯文本。"""

        results: list[NotificationResult] = []
        for chunk in split_message(
            message,
            max_chars=6000,
            max_bytes=18000,
        ):
            result = await self.send_text(chunk)
            results.append(result)
            if not result.success:
                break
        return results

    @staticmethod
    def _item_markdown(item: dict[str, Any], index: int) -> str:
        """把一个热点渲染为适合手机阅读的卡片区块。"""

        title = _truncate(
            str(item.get("title_zh") or item.get("title") or "未命名热点"),
            90,
        )
        description = _truncate(
            str(
                item.get("description_zh")
                or item.get("description")
                or "暂无摘要"
            ),
            220,
        )
        score = float(item.get("score") or 0)
        source = _source_label(item)
        content_type = str(item.get("content_type") or "AI 工具")
        creator_reason = _truncate(str(item.get("creator_reason") or ""), 70)
        breakdown = item.get("score_breakdown")
        breakdown = breakdown if isinstance(breakdown, dict) else {}
        recent_repo = float(breakdown.get("github_recent_creation") or 0) > 0
        url = str(item.get("url") or "").strip()
        link = f"\n[查看原文]({url})" if url else ""
        angle = f"\n💡 {creator_reason}" if creator_reason else ""
        recent_label = "　`🆕 7天内新建`" if recent_repo else ""
        return (
            f"**{index}. {title}**\n"
            f"**中文简介：** {description}\n"
            f"`{content_type}`　`{source}`{recent_label}　价值评分 **{score:.1f}**"
            f"{angle}{link}"
        )

    def _card_payload(
        self,
        items: list[dict[str, Any]],
        *,
        heading: str,
        intro: str,
    ) -> dict[str, Any]:
        """构造飞书交互式消息卡片。"""

        elements: list[dict[str, Any]] = [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": intro},
            },
            {"tag": "hr"},
        ]
        for index, item in enumerate(items, start=1):
            elements.append(
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": self._item_markdown(item, index),
                    },
                }
            )
            if index < len(items):
                elements.append({"tag": "hr"})
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": "仅保留 AI 工具、开源项目和高价值技术动态",
                    }
                ],
            }
        )
        return {
            "msg_type": "interactive",
            "card": {
                "config": {
                    "wide_screen_mode": True,
                    "enable_forward": True,
                },
                "header": {
                    "template": "blue",
                    "title": {
                        "tag": "plain_text",
                        "content": heading,
                    },
                },
                "elements": elements,
            },
        }

    async def _send_card_items(
        self,
        items: list[dict[str, Any]],
        *,
        heading: str,
        intro: str,
    ) -> list[NotificationResult]:
        """每张卡片最多四条，保证中文简介在手机端无需展开即可看到。"""

        if not items:
            return [await self.send_text(f"{heading}\n{intro}\n暂无可用热点。")]

        results: list[NotificationResult] = []
        batch_size = 4
        for offset in range(0, len(items), batch_size):
            if offset:
                await asyncio.sleep(3)
            batch = items[offset : offset + batch_size]
            part = offset // batch_size + 1
            total_parts = (len(items) + batch_size - 1) // batch_size
            batch_heading = (
                heading
                if total_parts == 1
                else f"{heading}（{part}/{total_parts}）"
            )
            result = await self._post_payload(
                self._card_payload(
                    batch,
                    heading=batch_heading,
                    intro=intro,
                )
            )
            results.append(result)
            if not result.success:
                break
        return results

    async def send_realtime(
        self,
        items: list[dict[str, Any]],
        *,
        max_items: int = 8,
        heading: str = "⚡ AI 热点监控",
        intro: str | None = None,
    ) -> list[NotificationResult]:
        """翻译并以飞书卡片发送定时热点。"""

        prepared = (
            await self.translator.translate_items(items, max_items=max_items)
            if self.translator
            else items[:max_items]
        )
        return await self._send_card_items(
            prepared,
            heading=heading,
            intro=intro or f"本轮筛选出 {len(prepared)} 条高价值 AI 信息",
        )

    async def send_daily(
        self,
        items: list[dict[str, Any]],
        *,
        report_date: str,
        max_items: int = 10,
    ) -> list[NotificationResult]:
        """翻译并以飞书卡片发送每日热点报告。"""

        prepared = (
            await self.translator.translate_items(items, max_items=max_items)
            if self.translator
            else items[:max_items]
        )
        return await self._send_card_items(
            prepared,
            heading=f"☀️ AI 热点日报｜{report_date}",
            intro=f"过去 24 小时精选 {len(prepared)} 条，按综合评分排序",
        )

    async def close(self) -> None:
        """关闭内部 HTTP 客户端。"""

        if self._owns_client:
            await self._client.aclose()


class OpenClawNotifier:
    """OpenClaw 微信通道通知器。"""

    def __init__(
        self,
        *,
        cli: str = "openclaw",
        channel: str = "openclaw-weixin",
        account: str,
        target: str,
        timeout_seconds: int = 60,
        dry_run: bool = False,
        state_dir: str | Path | None = None,
        translator: ChineseTranslator | None = None,
    ) -> None:
        self.cli = cli
        self.channel = channel
        self.account = account
        self.target = target
        self.timeout_seconds = timeout_seconds
        self.dry_run = dry_run
        self.translator = translator
        configured_state_dir = state_dir or os.getenv("OPENCLAW_STATE_DIR")
        self.state_dir = (
            Path(configured_state_dir).expanduser()
            if configured_state_dir
            else Path.home() / ".openclaw"
        )

    @property
    def configured(self) -> bool:
        """发送所需参数是否完整。"""

        return bool(self.account and self.target)

    def _resolve_command_prefix(self) -> list[str]:
        """解析 CLI；Windows 下绕过 npm 的 cmd 包装器以便可靠超时。"""

        path = Path(self.cli)
        if path.is_file():
            resolved = str(path.resolve())
        else:
            resolved = shutil.which(self.cli)
        if not resolved:
            raise NotificationError(f"找不到 OpenClaw CLI：{self.cli}")

        resolved_path = Path(resolved)
        if resolved_path.suffix.casefold() in {".cmd", ".ps1"}:
            npm_root = resolved_path.parent
            entrypoint = npm_root / "node_modules" / "openclaw" / "openclaw.mjs"
            node = shutil.which("node")
            if entrypoint.is_file() and node:
                return [node, str(entrypoint)]
        return [resolved]

    def _context_token_file(self) -> Path:
        """返回腾讯微信插件持久化当前账号会话令牌的文件。"""

        return (
            self.state_dir
            / "openclaw-weixin"
            / "accounts"
            / f"{self.account}.context-tokens.json"
        )

    def _has_context_token(self) -> bool:
        """检查目标用户是否已经与当前 ClawBot 建立可回复会话。"""

        token_file = self._context_token_file()
        try:
            payload = json.loads(token_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return False
        return bool(
            isinstance(payload, dict)
            and isinstance(payload.get(self.target), str)
            and payload[self.target]
        )

    async def send_text(self, message: str) -> NotificationResult:
        """发送一条文本或执行 dry-run。"""

        if not self.configured:
            raise NotificationError(
                "缺少 OPENCLAW_WEIXIN_ACCOUNT 或 OPENCLAW_WEIXIN_TARGET"
            )
        if not self.dry_run and not self._has_context_token():
            return NotificationResult(
                success=False,
                dry_run=False,
                error=(
                    "微信通道没有当前目标的会话上下文。请先在微信中给 ClawBot "
                    "发送任意一条消息，等待 OpenClaw 收到后再重试。"
                ),
            )

        if self.dry_run:
            command = [
                *self._resolve_command_prefix(),
                "message",
                "send",
                "--channel",
                self.channel,
                "--account",
                self.account,
                "--target",
                self.target,
                "--message",
                message,
                "--json",
                "--dry-run",
            ]
        else:
            params = json.dumps(
                {
                    "channel": self.channel,
                    "accountId": self.account,
                    "to": self.target,
                    "message": message,
                    "idempotencyKey": str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            "\0".join(
                                (
                                    self.channel,
                                    self.account,
                                    self.target,
                                    message,
                                )
                            ),
                        )
                    ),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            command = [
                *self._resolve_command_prefix(),
                "gateway",
                "call",
                "send",
                "--params",
                params,
                "--json",
                "--timeout",
                str(self.timeout_seconds * 1000),
            ]

        try:
            completed = await asyncio.to_thread(
                subprocess.run,
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return NotificationResult(
                success=False,
                dry_run=self.dry_run,
                error=f"OpenClaw 发送超过 {self.timeout_seconds} 秒",
            )

        output = completed.stdout.strip()
        error = completed.stderr.strip()
        success = completed.returncode == 0
        if not success and not error:
            error = output or f"OpenClaw CLI 退出码 {completed.returncode}"
        if success and not self.dry_run:
            try:
                payload = json.loads(output)
                success = bool(
                    isinstance(payload, dict)
                    and payload.get("runId")
                    and payload.get("messageId")
                    and payload.get("channel") == self.channel
                )
            except json.JSONDecodeError:
                success = False
            if not success and not error:
                error = "OpenClaw Gateway 未返回有效的微信投递回执"
        return NotificationResult(
            success=success,
            dry_run=self.dry_run,
            output=output[-4000:],
            error=error[-4000:] if not success else "",
        )

    async def send_message(self, message: str) -> list[NotificationResult]:
        """必要时拆分并依次发送。"""

        results: list[NotificationResult] = []
        for chunk in split_message(message):
            result = await self.send_text(chunk)
            results.append(result)
            if not result.success:
                break
        return results

    async def send_realtime(
        self,
        items: list[dict[str, Any]],
        *,
        max_items: int = 8,
        heading: str = "⚡ AI 热点监控",
        intro: str | None = None,
    ) -> list[NotificationResult]:
        """发送定时热点。"""

        prepared = (
            await self.translator.translate_items(items, max_items=max_items)
            if self.translator
            else items[:max_items]
        )
        return await self.send_message(
            format_realtime_message(
                prepared,
                max_items=max_items,
                heading=heading,
                intro=intro,
            )
        )

    async def send_daily(
        self,
        items: list[dict[str, Any]],
        *,
        report_date: str,
        max_items: int = 10,
    ) -> list[NotificationResult]:
        """发送每日早报。"""

        prepared = (
            await self.translator.translate_items(items, max_items=max_items)
            if self.translator
            else items[:max_items]
        )
        return await self.send_message(
            format_daily_report(
                prepared,
                report_date=report_date,
                max_items=max_items,
            )
        )

    async def close(self) -> None:
        """保持与飞书通知器一致的异步生命周期接口。"""

        return None
