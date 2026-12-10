"""AI/科技相关性硬过滤。

评分之前先判断内容是否真正属于 AI、开发者工具或 AI 开源项目。政治、
体育、明星娱乐等内容即使互动量很高也会被直接淘汰，避免热度掩盖主题偏差。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class RelevanceResult:
    """一条内容的相关性判定结果。"""

    relevant: bool
    score: float
    ai_terms: tuple[str, ...]
    tool_terms: tuple[str, ...]
    offtopic_terms: tuple[str, ...]
    reason: str


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


AI_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("LLM", _rx(r"\bllms?\b")),
    ("OpenAI", _rx(r"\bopenai\b")),
    ("ChatGPT", _rx(r"\bchatgpt\b")),
    ("GPT", _rx(r"\bgpt(?:-\d+(?:\.\d+)?)?\b")),
    ("Claude", _rx(r"\bclaude\b")),
    ("Codex", _rx(r"\bcodex\b")),
    ("Anthropic", _rx(r"\banthropic\b")),
    ("Gemini", _rx(r"\bgemini\b")),
    ("DeepSeek", _rx(r"\bdeepseek\b")),
    ("Qwen", _rx(r"\bqwen(?:\d+(?:\.\d+)?)?\b")),
    ("Kimi", _rx(r"\bkimi\b")),
    ("Llama", _rx(r"\bllama\b")),
    ("Mistral", _rx(r"\bmistral\b")),
    ("Grok", _rx(r"\bgrok\b")),
    ("Hugging Face", _rx(r"\bhugging\s*face\b")),
    ("Ollama", _rx(r"\bollama\b")),
    ("Perplexity", _rx(r"\bperplexity\b")),
    ("Midjourney", _rx(r"\bmidjourney\b")),
    ("Sora", _rx(r"\bsora\b")),
    ("Manus", _rx(r"\bmanus\b")),
    ("LangChain", _rx(r"\blangchain\b")),
    ("LlamaIndex", _rx(r"\bllamaindex\b")),
    ("RAG", _rx(r"\brag\b|retrieval[- ]augmented")),
    ("MCP", _rx(r"\bmcp\b|model context protocol")),
    ("transformer", _rx(r"\btransformers?\b")),
    ("diffusion", _rx(r"\bdiffusion\b")),
    ("multimodal", _rx(r"\bmultimodal\b|多模态")),
    ("generative AI", _rx(r"\bgenerative ai\b|生成式\s*ai")),
    ("machine learning", _rx(r"\bmachine learning\b|机器学习")),
    ("deep learning", _rx(r"\bdeep learning\b|深度学习")),
    ("neural network", _rx(r"\bneural networks?\b|神经网络")),
    ("AI coding", _rx(r"\bai[- ](?:coding|coder|programming)\b|AI\s*编程")),
    ("AI coding assistant", _rx(r"\b(?:cursor|copilot|cline|opencode)\b")),
    ("AI agent", _rx(r"\bai[- ]agents?\b|智能体")),
    ("大模型", _rx(r"大模型|语言模型")),
    ("人工智能", _rx(r"人工智能")),
)

# 裸词 AI 容易命中人名、缩写和无关内容，所以只作为弱信号。
BARE_AI_PATTERN = _rx(r"(?<![a-z0-9])ai(?![a-z0-9])")
BARE_AGENT_PATTERN = _rx(r"\bagents?\b")

TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GitHub", _rx(r"\bgithub\b|github\.com")),
    ("开源", _rx(r"\bopen[- ]source\b|开源")),
    ("仓库", _rx(r"\brepositor(?:y|ies)\b|\brepo\b|仓库")),
    ("框架", _rx(r"\bframework\b|框架")),
    ("SDK", _rx(r"\bsdk\b")),
    ("API", _rx(r"\bapi\b")),
    ("CLI", _rx(r"\bcli\b|command[- ]line")),
    ("库", _rx(r"\blibrar(?:y|ies)\b|开发库")),
    ("工具", _rx(r"\btools?\b|工具")),
    ("模型", _rx(r"\bmodels?\b|模型")),
    ("基准", _rx(r"\bbenchmarks?\b|基准测试")),
    ("推理", _rx(r"\binference\b|推理")),
    ("训练", _rx(r"\btraining\b|\bfine[- ]tun(?:e|ing)\b|训练|微调")),
    ("开发", _rx(r"\bdevelopers?\b|\bcoding\b|\bsoftware\b|开发者|编程")),
    ("发布", _rx(r"\breleas(?:e|ed)\b|\blaunch(?:ed)?\b|发布|上线")),
    (
        "产品更新",
        _rx(r"\bupdates?\b|\bupgrades?\b|\bfeatures?\b|\bcapabilit(?:y|ies)\b|更新|新功能"),
    ),
    ("研究", _rx(r"\bresearch\b|\bpapers?\b|\barxiv\b|研究|论文")),
    (
        "采用数据",
        _rx(r"\bactive users?\b|\bdownloads?\b|\badoption\b|\busage\b|用户数|下载量|采用率"),
    ),
)

OFFTOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "政治",
        _rx(
            r"\b(?:prime minister|president|government|parliament|election|"
            r"legislation|congress|senate|minister|modi|trump|biden|putin)\b|"
            r"\b(?:presidente|governo|gobierno|elei[cç][aã]o|elecciones|"
            r"ministro|parlamento|pol[ií]tica)\b|"
            r"政治|政府|总统|总理|首相|议会|国会|选举|外交|战争"
            r"|地缘政治|geopolitical"
        ),
    ),
    (
        "体育",
        _rx(
            r"\b(?:nba|nfl|fifa|uefa|football|basketball|soccer|olympic|"
            r"world cup|vnl|volleyball|cricket|tennis|formula ?1|futebol|"
            r"f[uú]tbol|basquete|v[oô]lei|campeonato|copa)\b|"
            r"体育|比赛|赛事|足球|篮球|排球|网球|奥运|世界杯"
        ),
    ),
    (
        "明星娱乐",
        _rx(
            r"\b(?:celebrity|actor|actress|idol|concert|album|song|singer|"
            r"songs|music|movies?|k-?drama|nct|netflix series|box office|"
            r"s[eé]rie|novela|filme|m[uú]sica|cantor|atriz|ator|[aá]lbum)\b|"
            r"明星|娱乐|演员|偶像|演唱会|专辑|歌曲|歌手|电视剧|综艺|电影票房"
        ),
    ),
)


def _matches(
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
) -> tuple[str, ...]:
    return tuple(name for name, pattern in patterns if pattern.search(text))


def assess_relevance(item: dict[str, Any]) -> RelevanceResult:
    """判定内容是否属于 AI 科技，并返回可解释的相关性信号。"""

    text = " ".join(
        str(item.get(field) or "")
        for field in ("title", "description", "url")
    )
    source = str(item.get("source") or "").casefold()
    ai_terms = _matches(text, AI_PATTERNS)
    tool_terms = _matches(text, TOOL_PATTERNS)
    offtopic_terms = _matches(text, OFFTOPIC_PATTERNS)
    bare_ai = bool(BARE_AI_PATTERN.search(text))
    bare_agent = bool(BARE_AGENT_PATTERN.search(text))

    # 用户明确不需要这些类别；冲突时负面主题拥有最高优先级。
    if offtopic_terms:
        return RelevanceResult(
            relevant=False,
            score=0.0,
            ai_terms=ai_terms,
            tool_terms=tool_terms,
            offtopic_terms=offtopic_terms,
            reason=f"命中非目标主题：{', '.join(offtopic_terms)}",
        )

    strong_ai = bool(ai_terms)
    tool_context = bool(tool_terms)
    if source == "x":
        # X 噪声最大：品牌名、裸 AI/agent 还必须具备工具、产品或研究语境。
        relevant = tool_context and (strong_ai or bare_ai or bare_agent)
    elif source == "github":
        # GitHub 来源本身提供仓库语境；coding agent/agent skill 也属于 AI 工具。
        relevant = strong_ai or bare_ai or (bare_agent and tool_context)
    elif source == "aihot":
        # AI HOT 是人工精选层；明确 AI 或开发工具内容可以进入评分。
        relevant = strong_ai or ((bare_ai or bare_agent) and tool_context)
    else:
        relevant = strong_ai or ((bare_ai or bare_agent) and tool_context)

    if not relevant:
        return RelevanceResult(
            relevant=False,
            score=0.0,
            ai_terms=ai_terms,
            tool_terms=tool_terms,
            offtopic_terms=(),
            reason="缺少明确的 AI/开发工具信号",
        )

    signal_score = min(
        25.0,
        len(ai_terms) * 4.0
        + len(tool_terms) * 3.0
        + (2.0 if bare_ai else 0.0),
    )
    return RelevanceResult(
        relevant=True,
        score=signal_score,
        ai_terms=ai_terms,
        tool_terms=tool_terms,
        offtopic_terms=(),
        reason="AI/科技相关",
    )


def is_ai_tech_relevant(item: dict[str, Any]) -> bool:
    """便捷布尔接口，供采集层提前丢弃噪声。"""

    return assess_relevance(item).relevant
