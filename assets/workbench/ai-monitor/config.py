"""AI 热点监控服务的集中配置。

配置优先从项目根目录的 ``.env`` 加载，再读取进程环境变量。任何 Cookie、
OpenClaw 目标 ID 或账号 ID 都不应硬编码进源码。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool) -> bool:
    """读取常见真假字符串。"""

    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    """读取整数并执行下限验证。"""

    value = int(os.getenv(name, str(default)))
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 不能小于 {minimum}")
    return value


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    """读取浮点数并执行下限验证。"""

    value = float(os.getenv(name, str(default)))
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 不能小于 {minimum}")
    return value


def _env_path(name: str, default: str) -> Path:
    """读取路径；相对路径统一相对于项目根目录。"""

    path = Path(os.getenv(name, default)).expanduser()
    return path if path.is_absolute() else BASE_DIR / path


def _env_list(name: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    """读取英文逗号分隔列表。"""

    raw = os.getenv(name)
    if raw is None:
        return default
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True, slots=True)
class Settings:
    """应用运行配置。"""

    timezone_name: str
    scan_interval_hours: int
    daily_report_hour: int
    score_threshold: float
    realtime_push_limit: int
    daily_report_limit: int
    database_path: Path
    retention_days: int
    log_level: str

    aihot_enabled: bool
    aihot_limit: int
    github_enabled: bool
    x_enabled: bool
    x_database_path: Path
    x_account_name: str
    x_proxy: str | None
    x_mode: str
    x_handles: tuple[str, ...]
    x_keywords: tuple[str, ...]
    x_min_engagement: int
    x_result_limit: int

    translation_enabled: bool
    translation_cache_path: Path
    translation_proxy: str | None
    translation_timeout_seconds: int

    notifications_enabled: bool
    notification_provider: str
    feishu_webhook_url: str
    feishu_webhook_secret: str | None
    feishu_timeout_seconds: int
    openclaw_cli: str
    openclaw_channel: str
    openclaw_account: str
    openclaw_target: str
    openclaw_timeout_seconds: int
    dry_run: bool
    aihot_max_pages: int = 3
    aihot_keywords: tuple[str, ...] = ("Skill", "CLI", "MCP")
    rss_enabled: bool = True
    rss_limit: int = 12
    rss_proxy: str | None = None

    @property
    def timezone(self) -> ZoneInfo:
        """返回调度器使用的时区。"""

        return ZoneInfo(self.timezone_name)

    @property
    def openclaw_configured(self) -> bool:
        """微信通知所需的账号和目标是否齐全。"""

        return bool(self.openclaw_account and self.openclaw_target)

    @property
    def notification_configured(self) -> bool:
        """当前选中的通知通道是否已配置完整。"""

        if self.notification_provider == "feishu":
            return bool(self.feishu_webhook_url)
        return self.openclaw_configured

    @classmethod
    def from_env(cls) -> Settings:
        """从环境变量创建配置。"""

        daily_hour = _env_int("AI_MONITOR_DAILY_HOUR", 8, minimum=0)
        x_proxy = os.getenv("X_MONITOR_PROXY") or None
        if daily_hour > 23:
            raise ValueError("AI_MONITOR_DAILY_HOUR 不能大于 23")
        notification_provider = os.getenv(
            "AI_MONITOR_NOTIFICATION_PROVIDER",
            "openclaw-weixin",
        ).strip().casefold()
        if notification_provider not in {"feishu", "openclaw-weixin"}:
            raise ValueError(
                "AI_MONITOR_NOTIFICATION_PROVIDER 必须是 "
                "feishu 或 openclaw-weixin"
            )

        return cls(
            timezone_name=os.getenv("AI_MONITOR_TIMEZONE", "Asia/Shanghai"),
            scan_interval_hours=_env_int(
                "AI_MONITOR_INTERVAL_HOURS", 4, minimum=1
            ),
            daily_report_hour=daily_hour,
            score_threshold=_env_float(
                "AI_MONITOR_SCORE_THRESHOLD", 55.0, minimum=0
            ),
            realtime_push_limit=_env_int(
                "AI_MONITOR_PUSH_LIMIT", 4, minimum=1
            ),
            daily_report_limit=_env_int(
                "AI_MONITOR_DAILY_LIMIT", 10, minimum=1
            ),
            database_path=_env_path(
                "AI_MONITOR_DB", "data/ai-monitor.db"
            ),
            retention_days=_env_int(
                "AI_MONITOR_RETENTION_DAYS", 7, minimum=1
            ),
            log_level=os.getenv("AI_MONITOR_LOG_LEVEL", "INFO").upper(),
            aihot_enabled=_env_bool("AI_MONITOR_ENABLE_AIHOT", True),
            aihot_limit=_env_int("AI_MONITOR_AIHOT_LIMIT", 60, minimum=1),
            github_enabled=_env_bool("AI_MONITOR_ENABLE_GITHUB", True),
            x_enabled=_env_bool("AI_MONITOR_ENABLE_X", True),
            x_database_path=_env_path(
                "X_MONITOR_DB", "data/x-account.db"
            ),
            x_account_name=os.getenv(
                "X_MONITOR_ACCOUNT_NAME", "current_x"
            ),
            x_proxy=x_proxy,
            x_mode=os.getenv("X_MONITOR_MODE", "keywords"),
            x_handles=_env_list("X_MONITOR_HANDLES"),
            x_keywords=_env_list(
                "X_MONITOR_KEYWORDS",
                (
                    "AI",
                    "AI工具",
                    "LLM",
                    "Claude",
                    "Codex",
                    "ChatGPT",
                    "AI agent",
                    "OpenAI",
                    "Anthropic",
                    "RAG",
                    "multimodal",
                ),
            ),
            x_min_engagement=_env_int(
                "X_MONITOR_MIN_ENGAGEMENT", 10, minimum=0
            ),
            x_result_limit=_env_int(
                "X_MONITOR_RESULT_LIMIT", 30, minimum=1
            ),
            translation_enabled=_env_bool(
                "AI_MONITOR_TRANSLATE_TO_CHINESE", True
            ),
            translation_cache_path=_env_path(
                "AI_MONITOR_TRANSLATION_CACHE",
                "data/translation-cache.db",
            ),
            translation_proxy=(
                os.getenv("AI_MONITOR_TRANSLATION_PROXY") or x_proxy
            ),
            translation_timeout_seconds=_env_int(
                "AI_MONITOR_TRANSLATION_TIMEOUT_SECONDS",
                20,
                minimum=5,
            ),
            notifications_enabled=_env_bool(
                "AI_MONITOR_NOTIFICATIONS", True
            ),
            notification_provider=notification_provider,
            feishu_webhook_url=os.getenv(
                "FEISHU_WEBHOOK_URL", ""
            ).strip(),
            feishu_webhook_secret=(
                os.getenv("FEISHU_WEBHOOK_SECRET") or None
            ),
            feishu_timeout_seconds=_env_int(
                "FEISHU_TIMEOUT_SECONDS", 30, minimum=5
            ),
            openclaw_cli=os.getenv("OPENCLAW_CLI", "openclaw"),
            openclaw_channel=os.getenv(
                "OPENCLAW_WEIXIN_CHANNEL", "openclaw-weixin"
            ),
            openclaw_account=os.getenv(
                "OPENCLAW_WEIXIN_ACCOUNT", ""
            ).strip(),
            openclaw_target=os.getenv(
                "OPENCLAW_WEIXIN_TARGET", ""
            ).strip(),
            openclaw_timeout_seconds=_env_int(
                "OPENCLAW_TIMEOUT_SECONDS", 120, minimum=10
            ),
            dry_run=_env_bool("AI_MONITOR_DRY_RUN", False),
            aihot_max_pages=_env_int("AI_MONITOR_AIHOT_MAX_PAGES", 3, minimum=1),
            aihot_keywords=_env_list("AI_MONITOR_AIHOT_KEYWORDS", ("Skill", "CLI", "MCP")),
            rss_enabled=_env_bool("AI_MONITOR_ENABLE_RSS", True),
            rss_limit=_env_int("AI_MONITOR_RSS_LIMIT", 12, minimum=1),
            rss_proxy=os.getenv("AI_MONITOR_RSS_PROXY") or x_proxy,
        )
