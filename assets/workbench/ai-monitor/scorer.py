"""面向 AI 工具教学博主的候选过滤与综合评分。

先淘汰非 AI 内容以及缺少实操价值的行业新闻，再按可用性、教程潜力、
新鲜度、适度热度和新颖度排序。总分上限 100。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any, Iterable

from relevance import RelevanceResult, assess_relevance
from timeline import effective_time

SCORING_VERSION = "tool-radar-2026-09-29"


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


CONCRETE_ACCESS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Hugging Face 可用",
        _rx(r"huggingface\.co/|\bon hugging\s*face\b|在\s*hugging\s*face"),
    ),
    ("安装命令", _rx(r"\b(?:pip|npm|npx|uv|brew)\s+(?:install|add)\b|安装命令")),
    ("容器部署", _rx(r"\bdocker(?:file| compose)?\b|容器部署")),
)

ACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("开源项目", _rx(r"\bopen[- ]source\b|开源")),
    ("Skill", _rx(r"\bskills?\b|技能包")),
    ("插件", _rx(r"\bplugins?\b|\bextensions?\b|插件|扩展")),
    ("CLI", _rx(r"\bcli\b|command[- ]line|命令行")),
    ("SDK", _rx(r"\bsdk\b")),
    ("API", _rx(r"\bapi\b")),
    ("MCP", _rx(r"\bmcp\b|model context protocol")),
    ("框架/库", _rx(r"\bframework\b|\blibrar(?:y|ies)\b|\btoolkits?\b|框架|开发库|训练库|代码库|工具包")),
    ("自托管", _rx(r"\bself[- ]host(?:ed)?\b|\blocal[- ]first\b|自托管|本地部署")),
    ("工作流", _rx(r"\bworkflows?\b|\bautomation\b|工作流|自动化")),
    ("模板", _rx(r"\btemplates?\b|\bstarters?\b|模板")),
    ("开发工具", _rx(r"\bdeveloper tools?\b|\bcoding agents?\b|AI\s*工具|开发工具|编程智能体")),
)

TUTORIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("教程", _rx(r"\bhow to\b|\btutorial\b|\bstep[- ]by[- ]step\b|如何|教程|手把手")),
    ("指南", _rx(r"\bguide\b|\bplaybook\b|指南|攻略")),
    ("学习资源", _rx(r"\blearn\b|\bcourse\b|\bbook\b|from scratch|学习|课程|开源书|从零")),
    ("实战案例", _rx(r"\bexamples?\b|\buse cases?\b|\bpractical\b|实战|案例|用法")),
    ("搭建实操", _rx(r"from scratch|从零搭建|搭建教程|部署指南|部署实战|安装配置")),
    ("评测对比", _rx(r"\bevaluat(?:e|ion)\b|\bcompar(?:e|ison)\b|评估|测评|对比")),
)

DISTRACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("法律政策", _rx(r"\bcourt\b|\blawsuit\b|\bcopyright\b|\bregulation\b|\blobby(?:ing)?\b|法院|裁定|诉讼|版权|监管|政策")),
    ("资本公司", _rx(r"\bfunding\b|\bvaluation\b|\bacquisition\b|\brevenue\b|融资|估值|收购|营收")),
    ("漏洞事故", _rx(r"\bvulnerabilit(?:y|ies)\b|\bdata breach\b|\bleak(?:ed)?\b|\bexploit\b|漏洞|数据泄露|安全事故")),
    ("传闻观点", _rx(r"\brumou?r\b|\binternal document\b|\bi think\b|\bsaving it for\b|传闻|爆料|内部文件|据称")),
    ("组织倡议", _rx(r"\balliance\b|\bcoalition\b|\bconsortium\b|\bindustry initiative\b|联盟|行业倡议")),
)

MODEL_NEWS_PATTERN = _rx(
    r"\b(?:model )?(?:launch|release|announce|upgrade|update)(?:d|s)?\b|"
    r"\bparameters?\b|\bcontext window\b|\bbenchmark record\b|"
    r"模型(?:发布|更新|升级|权重)|发布.{0,12}模型|参数量|上下文窗口|刷新.{0,10}(?:纪录|基准)"
    r"|(?:Claude|GPT|Gemini|Kimi|Qwen|DeepSeek|Grok).{0,8}(?:发布|更新|升级|上线)"
)

SPECIFIC_USE_PATTERN = _rx(
    r"background removal|transcrib|video|image|audio|presentation|ppt|"
    r"dictat|speech[- ]to[- ]text|diagram|flowchart|whiteboard|memory|"
    r"terminal|desktop|menu bar|browser extension|job search|research|"
    r"fine[- ]?tun|train(?:ing)?|inference|quantiz|local gpu|"
    r"token (?:sav|reduc|compress)|context compress|second brain|obsidian|"
    r"knowledge graph|code intelligence|penetration test|red team|security scan|"
    r"api proxy|api gateway|multi[- ]provider|browser automation|agent harness|"
    r"search|crawl|code review|coding|cad|robotics|routing|gateway|"
    r"背景去除|抠图|视频|图像|音频|字幕|语音输入|演示文稿|图表|流程图|"
    r"白板|记忆|终端|桌面应用|浏览器扩展|求职|研究|微调|训练|推理|量化|"
    r"本地显卡|节省令牌|压缩上下文|第二大脑|知识图谱|代码智能|渗透测试|红队|"
    r"安全扫描|接口中转|多模型接入|浏览器自动化|智能体框架|搜索|爬取|代码审查|编程|设计|路由"
)

UNCONVENTIONAL_TOOL_PATTERN = _rx(
    r"\blightweight\b|\bminimal\b|\btiny\b|\bone[- ]click\b|"
    r"\bsingle[- ]purpose\b|\blocal[- ]first\b|\boffline\b|"
    r"\bon[- ]device\b|\bself[- ]contained\b|\bportable\b|"
    r"\bone yaml\b|\bone file\b|\bfew tokens?\b|\bhack(?:y)?\b|"
    r"轻量|极简|小工具|一键|单一用途|单文件|本地优先|离线|端侧|便携|"
    r"省令牌|邪修|奇技淫巧"
)

MEANINGFUL_TOOL_TERMS = {
    "GitHub",
    "开源",
    "仓库",
    "框架",
    "SDK",
    "API",
    "CLI",
    "库",
    "工具",
    "开发",
}

STRONG_CREATOR_ACTIONS = {
    "Skill",
    "插件",
    "CLI",
    "SDK",
    "API",
    "MCP",
    "自托管",
    "模板",
}

GITHUB_PRACTICAL_ACTIONS = {
    "Skill",
    "插件",
    "CLI",
    "MCP",
    "自托管",
    "工作流",
    "模板",
}

GITHUB_RECENT_CREATION_DAYS = 7

GATEWAY_PATTERN = _rx(r"api (?:gateway|proxy)|openai[- ]compatible gateway|api\s*中转|中转站")
GATEWAY_AD_PATTERN = _rx(r"gateway pricing|minimum top[- ]?up|\btop[- ]?up\b|充值|起充|(?:input|output|cached_input)\s*\$\d|tokens from\s*\$")


@dataclass(frozen=True, slots=True)
class CreatorFitResult:
    """内容是否适合工具教学博主，以及可解释的价值信号。"""

    suitable: bool
    score: float
    content_type: str
    reason: str
    action_terms: tuple[str, ...]
    tutorial_terms: tuple[str, ...]


def _parse_datetime(value: Any, fallback: datetime) -> datetime:
    """解析 ISO 时间；缺失或损坏时使用 fallback。"""

    if not value:
        return fallback
    try:
        text = str(value).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return fallback


def _tokens(text: str) -> set[str]:
    """提取英文词、数字和中文双字片段。"""

    lowered = text.casefold()
    tokens = set(re.findall(r"[a-z0-9]+", lowered))
    chinese_chunks = re.findall(r"[\u4e00-\u9fff]+", lowered)
    for chunk in chinese_chunks:
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            tokens.update(chunk[index : index + 2] for index in range(len(chunk) - 1))
    return tokens


def title_similarity(left: str, right: str) -> float:
    """组合字符序列相似度和关键词 Jaccard 相似度。"""

    left_norm = " ".join(left.casefold().split())
    right_norm = " ".join(right.casefold().split())
    if not left_norm or not right_norm:
        return 0.0
    sequence = SequenceMatcher(None, left_norm, right_norm).ratio()
    left_tokens, right_tokens = _tokens(left_norm), _tokens(right_norm)
    union = left_tokens | right_tokens
    jaccard = len(left_tokens & right_tokens) / len(union) if union else 0.0
    return max(sequence, jaccard)


def _freshness_score(item: dict[str, Any], now: datetime) -> float:
    """18 小时半衰期的新鲜度，最高 15 分。"""

    published = effective_time(item)
    if published is None or published > now:
        return 0.0
    age_hours = max(0.0, (now - published).total_seconds() / 3600)
    return 15.0 * math.exp(-math.log(2) * age_hours / 18.0)


def _raw_number(raw: dict[str, Any], *keys: str) -> float:
    """从 raw 顶层读取第一个可用数字。"""

    for key in keys:
        value = raw.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return 0.0


def _heat_score(item: dict[str, Any]) -> float:
    """按来源把互动量映射到最高 25 分的对数刻度。"""

    source = str(item.get("source") or "").casefold()
    raw = item.get("raw")
    raw = raw if isinstance(raw, dict) else {}

    if source == "x":
        likes = max(0.0, float(item.get("stars") or 0))
        retweets = max(0.0, float(item.get("stars_today") or 0))
        engagement = likes + retweets
        return min(25.0, 25.0 * math.log1p(engagement) / math.log1p(5000))

    if source == "github":
        today = max(0.0, float(item.get("stars_today") or 0))
        total = max(0.0, float(item.get("stars") or 0))
        daily_part = 21.0 * math.log1p(today) / math.log1p(2000)
        total_part = 5.0 * math.log1p(total) / math.log1p(100000)
        return min(25.0, daily_part + total_part)

    if source == "aihot":
        source_count = _raw_number(raw, "sourceCount", "source_count")
        aihot_score = _raw_number(raw, "aihot_score", "score")
        sources_part = (
            18.0 * math.log1p(source_count) / math.log1p(25)
            if source_count
            else 0.0
        )
        editorial_part = min(7.0, max(0.0, aihot_score) / 14.0)
        return min(25.0, sources_part + editorial_part)

    generic = max(
        0.0,
        float(item.get("stars_today") or item.get("stars") or 0),
        _raw_number(raw, "sourceCount", "source_count"),
    )
    return min(25.0, 25.0 * math.log1p(generic) / math.log1p(2000))


def _novelty_score(title: str, reference_titles: Iterable[str]) -> tuple[float, float]:
    """根据与历史标题的最高相似度返回新颖度（最高 10）和相似度。"""

    maximum = 0.0
    for reference in reference_titles:
        maximum = max(maximum, title_similarity(title, reference))
        if maximum >= 0.98:
            break
    return 10.0 * (1.0 - maximum), maximum


def _aihot_bonus(item: dict[str, Any]) -> float:
    """AI HOT 只保留很小的编辑精选加分，避免压过实操价值。"""

    if str(item.get("source") or "").casefold() != "aihot":
        return 0.0
    raw = item.get("raw")
    return 3.0 if isinstance(raw, dict) and raw.get("selected") else 0.0


def _matched_terms(
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
) -> tuple[str, ...]:
    return tuple(name for name, pattern in patterns if pattern.search(text))


def _github_focus_adjustment(
    item: dict[str, Any],
    action_terms: tuple[str, ...],
    *,
    unconventional: bool,
) -> float:
    """奖励小而实用、增速快的仓库，压低大而泛的成熟平台。"""

    stars = max(0.0, float(item.get("stars") or 0))
    stars_today = max(0.0, float(item.get("stars_today") or 0))
    if not stars:
        adjustment = 2.0
    elif stars <= 2_000:
        adjustment = 10.0
    elif stars <= 10_000:
        adjustment = 7.0
    elif stars <= 50_000:
        adjustment = 2.0
    elif stars < 75_000:
        adjustment = -4.0
    elif stars < 150_000:
        adjustment = -8.0
    else:
        adjustment = -12.0

    niche_action = bool(set(action_terms) & {"Skill", "插件", "CLI", "MCP", "模板"})
    if niche_action and adjustment < 0:
        adjustment /= 2.0
    if stars and stars <= 10_000 and stars_today >= 50:
        adjustment += 4.0
    if unconventional:
        adjustment += 4.0
    return min(14.0, max(-12.0, adjustment))


def _github_recent_creation_bonus(
    item: dict[str, Any],
    now: datetime,
) -> float:
    """7 天内新建仓库给予强加权；更早的项目不享受“新项目”加分。"""

    raw = item.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    created_value = item.get("repo_created_at") or raw.get("repo_created_at")
    if not created_value:
        return 0.0
    created_at = _parse_datetime(created_value, now)
    age_hours = max(0.0, (now - created_at).total_seconds() / 3600)
    if age_hours <= 48:
        return 24.0
    if age_hours <= GITHUB_RECENT_CREATION_DAYS * 24:
        return 20.0
    return 0.0


def assess_creator_fit(
    item: dict[str, Any],
    relevance: RelevanceResult,
) -> CreatorFitResult:
    """执行“能否做成工具教学内容”的第二层准入与评分。"""

    source = str(item.get("source") or "").casefold()
    content_text = " ".join(
        str(item.get(field) or "")
        for field in ("title", "description")
    )
    text = f"{content_text} {item.get('url') or ''}"
    title = str(item.get("title") or "")
    concrete_terms = _matched_terms(text, CONCRETE_ACCESS_PATTERNS)
    action_terms = _matched_terms(text, ACTION_PATTERNS)
    tutorial_terms = _matched_terms(content_text, TUTORIAL_PATTERNS)
    distraction_terms = _matched_terms(content_text, DISTRACTION_PATTERNS)
    model_news = bool(MODEL_NEWS_PATTERN.search(title))
    specific_use = bool(SPECIFIC_USE_PATTERN.search(content_text))
    unconventional = bool(UNCONVENTIONAL_TOOL_PATTERN.search(content_text))

    if (GATEWAY_PATTERN.search(content_text) and GATEWAY_AD_PATTERN.search(content_text)
            and not concrete_terms and not (set(action_terms) & {"Skill", "插件", "CLI", "自托管"})):
        return CreatorFitResult(False, 0.0, "付费接口营销",
            "内容主要是接口定价和充值导流，缺少可独立运行的工具或部署入口",
            action_terms, tutorial_terms)

    if source == "github":
        practical_action = bool(set(action_terms) & GITHUB_PRACTICAL_ACTIONS)
        if not (concrete_terms or tutorial_terms or practical_action or specific_use):
            return CreatorFitResult(
                False,
                0.0,
                "泛技术项目",
                "GitHub 项目缺少明确用途、安装入口、Skill/插件/CLI/MCP 或实操步骤",
                action_terms,
                tutorial_terms,
            )
        stars = max(0.0, float(item.get("stars") or 0))
        niche_action = bool(
            set(action_terms) & {"Skill", "插件", "CLI", "MCP", "模板"}
        )
        if stars >= 75_000 and not (
            niche_action
            or specific_use
            or unconventional
            or tutorial_terms
            or concrete_terms
        ):
            return CreatorFitResult(
                False,
                0.0,
                "成熟大平台",
                "成熟大仓库缺少新的具体用途或可立即复用的 Skill/插件/CLI/MCP",
                action_terms,
                tutorial_terms,
            )

    if source != "github":
        if distraction_terms and not concrete_terms:
            return CreatorFitResult(
                False,
                0.0,
                "行业新闻",
                f"只有新闻讨论价值：{', '.join(distraction_terms)}",
                action_terms,
                tutorial_terms,
            )
        if model_news and not tutorial_terms and not (
            concrete_terms and specific_use
        ):
            return CreatorFitResult(
                False,
                0.0,
                "模型新闻",
                "属于通用模型发布/性能更新，缺少独立实操入口",
                action_terms,
                tutorial_terms,
            )
        strong_action = bool(set(action_terms) & STRONG_CREATOR_ACTIONS)
        if not (
            concrete_terms
            or tutorial_terms
            or strong_action
            or len(action_terms) >= 2
        ):
            return CreatorFitResult(
                False,
                0.0,
                "行业新闻",
                "缺少仓库、安装入口、工具形态或可教学步骤",
                action_terms,
                tutorial_terms,
            )
        if source == "x" and not (
            concrete_terms
            or tutorial_terms
            or strong_action
            or len(action_terms) >= 2
        ):
            return CreatorFitResult(
                False,
                0.0,
                "观点动态",
                "X 内容缺少可验证、可使用的项目信号",
                action_terms,
                tutorial_terms,
            )

    meaningful_tools = tuple(
        term for term in relevance.tool_terms if term in MEANINGFUL_TOOL_TERMS
    )
    base = {"github": 12.0, "aihot": 10.0, "x": 6.0, "rss": 10.0}.get(source, 5.0)
    value = base
    value += 12.0 if concrete_terms else 0.0
    strong_actions = set(action_terms) & STRONG_CREATOR_ACTIONS
    ordinary_actions = set(action_terms) - strong_actions
    value += min(16.0, len(strong_actions) * 8.0)
    value += min(8.0, len(ordinary_actions) * 4.0)
    value += min(24.0, len(tutorial_terms) * 12.0)
    value += min(8.0, len(meaningful_tools) * 2.0)
    value += 10.0 if specific_use else 0.0
    if model_news:
        value -= 12.0
    value = min(58.0, max(0.0, value))

    if tutorial_terms:
        content_type = "教程选题"
    elif source == "github" or concrete_terms:
        content_type = "开源项目"
    else:
        content_type = "AI 工具"
    signals = concrete_terms + action_terms + tutorial_terms
    reason = "、".join(signals[:4]) or "AI 开发项目"
    return CreatorFitResult(
        True,
        value,
        content_type,
        f"可转化为{content_type}：{reason}",
        action_terms,
        tutorial_terms,
    )


def score_items(
    items: list[dict[str, Any]],
    *,
    historical_titles: Iterable[str] = (),
    now: datetime | None = None,
    preserve_novelty: bool = False,
    decisions: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """给热点打分，并将本批前序标题纳入后续条目的新颖度比较。"""

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    current_time = current_time.astimezone(timezone.utc)

    references = [title for title in historical_titles if title]
    scored: list[dict[str, Any]] = []

    for item in items:
        copied = dict(item)
        relevance = assess_relevance(copied)
        if not relevance.relevant:
            if decisions is not None:
                decisions.append({"title": copied.get("title"), "url": copied.get("url"), "source": copied.get("source"), "stage": "relevance", "reason": relevance.reason})
            continue
        creator_fit = assess_creator_fit(copied, relevance)
        if not creator_fit.suitable:
            if decisions is not None:
                decisions.append({"title": copied.get("title"), "url": copied.get("url"), "source": copied.get("source"), "stage": "creator_fit", "reason": creator_fit.reason})
            continue
        title = str(copied.get("title") or "")
        freshness = _freshness_score(copied, current_time)
        heat = _heat_score(copied) * 12.0 / 25.0
        novelty, similarity = _novelty_score(title, references)
        if preserve_novelty:
            previous = copied.get("score_breakdown") or {}
            if "novelty" in previous:
                novelty = min(novelty, max(0.0, float(previous["novelty"])))
        bonus = _aihot_bonus(copied)
        creator_value = creator_fit.score
        github_focus = (
            _github_focus_adjustment(
                copied,
                creator_fit.action_terms,
                unconventional=bool(
                    UNCONVENTIONAL_TOOL_PATTERN.search(
                        " ".join(
                            str(copied.get(field) or "")
                            for field in ("title", "description")
                        )
                    )
                ),
            )
            if str(copied.get("source") or "").casefold() == "github"
            else 0.0
        )
        github_recent_creation = (
            _github_recent_creation_bonus(copied, current_time)
            if str(copied.get("source") or "").casefold() == "github"
            else 0.0
        )
        total = min(
            100.0,
            freshness
            + heat
            + novelty
            + creator_value
            + github_focus
            + github_recent_creation
            + bonus,
        )

        copied["score"] = round(total, 2)
        copied["scoring_version"] = SCORING_VERSION
        copied["content_type"] = creator_fit.content_type
        copied["creator_reason"] = creator_fit.reason
        copied["relevance"] = {
            "reason": relevance.reason,
            "ai_terms": list(relevance.ai_terms),
            "tool_terms": list(relevance.tool_terms),
        }
        copied["score_breakdown"] = {
            "freshness": round(freshness, 2),
            "heat": round(heat, 2),
            "novelty": round(novelty, 2),
            "source_utility": round(creator_value, 2),
            "creator_value": round(creator_value, 2),
            "github_focus": round(github_focus, 2),
            "github_recent_creation": round(github_recent_creation, 2),
            "aihot_bonus": round(bonus, 2),
            "max_title_similarity": round(similarity, 4),
        }
        scored.append(copied)
        if title:
            references.append(title)

    scored.sort(key=lambda item: float(item.get("score") or 0), reverse=True)
    return scored
