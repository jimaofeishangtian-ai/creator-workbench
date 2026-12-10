"""将最终入选的热点标题和摘要翻译成中文，并用 SQLite 缓存结果。

翻译发生在推送前，不改变用于去重和评分的原始标题。GitHub 仓库名、URL 以及
常见 AI 产品/模型名称会保留原文。远端翻译临时失败时使用中文兜底摘要，避免
飞书卡片被整段英文简介占满。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from pathlib import Path
from typing import Any

import aiosqlite
import httpx

LOGGER = logging.getLogger(__name__)

GOOGLE_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
MYMEMORY_TRANSLATE_URL = "https://api.mymemory.translated.net/get"
CHINESE_RE = re.compile(r"[\u3400-\u9fff]")
KANA_OR_HANGUL_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
VISIBLE_LETTER_RE = re.compile(r"[A-Za-z\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
PROTECTED_TERMS = (
    "ChatGPT",
    "Anthropic",
    "OpenAI",
    "Claude",
    "Codex",
    "Gemini",
    "Llama",
    "DeepSeek",
    "Qwen",
    "GPT",
    "LLM",
    "RAG",
    "AI",
)

GITHUB_USE_CASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"transcrib|dictat|speech[- ]to[- ]text|字幕|转录|语音输入", re.I), "语音转文字、字幕或输入效率提升"),
    (re.compile(r"video|视频", re.I), "AI 视频生成、处理或剪辑"),
    (re.compile(r"image|photo|background removal|图像|图片|抠图", re.I), "AI 图像生成、处理或编辑"),
    (re.compile(r"presentation|slides?|ppt|演示文稿", re.I), "自动生成或处理演示文稿"),
    (re.compile(r"diagram|flowchart|whiteboard|图表|流程图|白板", re.I), "生成图表、流程图或可视化内容"),
    (re.compile(r"memory|knowledge base|rag|记忆|知识库", re.I), "为 AI 智能体提供记忆或知识库能力"),
    (re.compile(r"code review|coding|developer|代码审查|编程|开发", re.I), "辅助编程和开发工作"),
    (re.compile(r"search|crawl|research|搜索|爬取|研究", re.I), "搜索、采集或研究信息"),
    (re.compile(r"workflow|automation|工作流|自动化", re.I), "搭建 AI 自动化工作流"),
    (re.compile(r"local[- ]first|self[- ]host|offline|on[- ]device|本地部署|离线", re.I), "在本地或自托管环境中运行 AI 能力"),
    (re.compile(r"\bskills?\b|技能包", re.I), "给 AI 智能体增加可复用技能"),
    (re.compile(r"\bmcp\b|model context protocol", re.I), "把外部工具或数据接入 AI 智能体"),
    (re.compile(r"\bcli\b|command[- ]line|terminal|命令行|终端", re.I), "在命令行中完成自动化任务"),
    (re.compile(r"\bplugins?\b|\bextensions?\b|插件|扩展", re.I), "扩展现有 AI 工具的能力"),
)


def _predominantly_chinese(text: str) -> bool:
    """判断文本是否已经以中文为主。"""

    if KANA_OR_HANGUL_RE.search(text):
        return False
    letters = VISIBLE_LETTER_RE.findall(text)
    if not letters:
        return True
    chinese_count = len(CHINESE_RE.findall(text))
    return chinese_count >= 4 and chinese_count / len(letters) >= 0.35


def _protect_terms(text: str) -> tuple[str, dict[str, str]]:
    """用不易被翻译的占位符保护常见产品与模型名称。"""

    protected = text
    replacements: dict[str, str] = {}
    for index, term in enumerate(PROTECTED_TERMS):
        marker = f"ZXQTERM{index}QXZ"
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", re.I)
        if pattern.search(protected):
            replacements[marker] = term
            protected = pattern.sub(marker, protected)
    return protected, replacements


def _restore_terms(text: str, replacements: dict[str, str]) -> str:
    restored = text
    for marker, term in replacements.items():
        restored = re.sub(re.escape(marker), term, restored, flags=re.I)
    return restored


def _normalize_chinese_translation(text: str) -> str:
    """把机器翻译中常见但不符合国内 AI 语境的词改成自然中文。"""

    normalized = text
    replacements = (
        (re.compile(r"AI\s*代理", re.I), "AI 智能体"),
        (re.compile(r"AI\s*编码代理", re.I), "AI 编程智能体"),
        (re.compile(r"人工智能代理"), "AI 智能体"),
        (re.compile(r"每个代理"), "每个智能体"),
        (re.compile(r"本地第一"), "本地优先"),
        (re.compile(r"存储库"), "仓库"),
    )
    for pattern, replacement in replacements:
        normalized = pattern.sub(replacement, normalized)
    return normalized


def _github_fallback_summary(item: dict[str, Any]) -> str:
    """远端翻译都失败时，从项目特征生成可直接阅读的中文简介。"""

    text = " ".join(
        str(item.get(field) or "")
        for field in ("title", "description", "creator_reason")
    )
    use_cases = [label for pattern, label in GITHUB_USE_CASES if pattern.search(text)]
    if use_cases:
        joined = "，并可用于".join(use_cases[:2])
        return f"这是一个开源 AI 工具，主要用于{joined}。"

    content_type = str(item.get("content_type") or "开源项目")
    return f"这是一个与 AI 实操相关的{content_type}，卡片已保留项目名，可按需查看源码和使用说明。"


class ChineseTranslator:
    """异步中文翻译器，带并发限制、重试和持久化缓存。"""

    def __init__(
        self,
        cache_path: str | Path,
        *,
        enabled: bool = True,
        proxy: str | None = None,
        timeout_seconds: float = 20.0,
        concurrency: int = 3,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.enabled = enabled
        self.proxy = proxy
        self.timeout_seconds = timeout_seconds
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._client: httpx.AsyncClient | None = None
        self._initialized = False

    async def initialize(self) -> None:
        """创建翻译缓存表。"""

        if self._initialized:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.cache_path) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS translations (
                    text_hash TEXT PRIMARY KEY,
                    source_text TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            await db.commit()
        self._initialized = True

    async def close(self) -> None:
        """关闭 HTTP 客户端。"""

        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                follow_redirects=True,
                proxy=self.proxy,
                headers={"User-Agent": "AI-Monitor/1.0"},
            )
        return self._client

    async def _cache_get(self, text_hash: str) -> str | None:
        await self.initialize()
        async with aiosqlite.connect(self.cache_path) as db:
            async with db.execute(
                "SELECT translated_text FROM translations WHERE text_hash = ?",
                (text_hash,),
            ) as cursor:
                row = await cursor.fetchone()
        if not row:
            return None
        cached = str(row[0])
        # 旧版本可能把翻译失败后的英文结果写入缓存；不再复用这类结果。
        return (
            _normalize_chinese_translation(cached)
            if _predominantly_chinese(cached)
            else None
        )

    async def _cache_put(
        self,
        text_hash: str,
        source_text: str,
        translated_text: str,
    ) -> None:
        async with aiosqlite.connect(self.cache_path) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO translations
                    (text_hash, source_text, translated_text)
                VALUES (?, ?, ?)
                """,
                (text_hash, source_text, translated_text),
            )
            await db.commit()

    async def translate_text(self, text: str) -> str:
        """翻译单段文字；已有中文或失败时安全返回原文。"""

        compact = " ".join(text.split())
        if not self.enabled or not compact or _predominantly_chinese(compact):
            return compact

        text_hash = hashlib.sha256(compact.encode("utf-8")).hexdigest()
        cached = await self._cache_get(text_hash)
        if cached:
            return cached

        protected, replacements = _protect_terms(compact)
        async with self._semaphore:
            for attempt in range(3):
                try:
                    response = await self._get_client().get(
                        GOOGLE_TRANSLATE_URL,
                        params={
                            "client": "gtx",
                            "sl": "auto",
                            "tl": "zh-CN",
                            "dt": "t",
                            "q": protected,
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
                    translated = "".join(
                        str(segment[0])
                        for segment in payload[0]
                        if segment and segment[0]
                    ).strip()
                    translated = _normalize_chinese_translation(
                        _restore_terms(translated, replacements)
                    )
                    if translated and _predominantly_chinese(translated):
                        await self._cache_put(
                            text_hash,
                            compact,
                            translated,
                        )
                        return translated
                except (httpx.HTTPError, ValueError, TypeError, IndexError) as exc:
                    if (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code == 429
                    ):
                        LOGGER.warning("Google 中文翻译触发限流，切换备用翻译源")
                        break
                    if attempt == 2:
                        LOGGER.warning("Google 中文翻译失败：%s", type(exc).__name__)
                        break
                    await asyncio.sleep(0.5 * (2**attempt))

            # Google 的匿名接口容易出现 429；MyMemory 作为第二翻译源，成功后
            # 同样写入本地缓存，后续推送不再重复请求。
            try:
                response = await self._get_client().get(
                    MYMEMORY_TRANSLATE_URL,
                    params={
                        "q": protected,
                        "langpair": "en|zh-CN",
                    },
                )
                response.raise_for_status()
                payload = response.json()
                translated = str(
                    payload.get("responseData", {}).get("translatedText") or ""
                ).strip()
                translated = _normalize_chinese_translation(
                    _restore_terms(translated, replacements)
                )
                if translated and _predominantly_chinese(translated):
                    await self._cache_put(text_hash, compact, translated)
                    return translated
            except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                LOGGER.warning("备用中文翻译失败：%s", type(exc).__name__)
        return compact

    async def translate_item(self, item: dict[str, Any]) -> dict[str, Any]:
        """复制热点并添加供通知器使用的中文字段。"""

        translated = dict(item)
        source = str(item.get("source") or "")
        title = str(item.get("title") or "")
        description = str(item.get("description") or "")

        # 仓库名属于稳定标识，不做翻译；其说明仍翻译成中文。
        translated["title_zh"] = (
            title if source == "github" else await self.translate_text(title)
        )
        description_zh = await self.translate_text(description)
        if description and not _predominantly_chinese(description_zh):
            description_zh = (
                _github_fallback_summary(item)
                if source == "github"
                else "这是一条与 AI 工具或实操方法相关的最新信息。"
            )
        translated["description_zh"] = description_zh or "暂无中文摘要"
        return translated

    async def translate_items(
        self,
        items: list[dict[str, Any]],
        *,
        max_items: int,
    ) -> list[dict[str, Any]]:
        """只翻译最终会出现在消息中的条目。"""

        selected = items[:max_items]
        if not self.enabled:
            return [dict(item) for item in selected]
        return list(await asyncio.gather(*(self.translate_item(item) for item in selected)))
