"""Public GitHub activity and editorial recommendations for the daily digest."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import httpx

from .ai_hotspots import feed, timestamp
from .db import encode
from .github_reading import HAN, readme_text, repository
from .providers import DeepSeek, TaskError
from .security import get_secret
from .task_context import check_cancelled


JOB = "github_hotspot_insights"
API = "https://api.github.com"
SKILL_NAME = re.compile(r"(?:^|[\s/_.-])skills?(?:$|[\s/_.-])", re.I)
SKILL_CONTEXT = re.compile(
    r"\bskill\.md\b|\b(?:agent|claude(?: code)?|codex|cursor|openclaw)[ -]+skills?\b"
    r"|(?:内置|附带|包含|自带|提供|安装|集成|配套|兼容)\s*(?:(?:\w+[- ]){0,3}skills?\b|智能体技能)"
    r"|(?:Claude|Codex|智能体|Agent)\s*技能|\bSkills?\s*(?:接入|安装|集成)",
    re.I,
)
FORMATS = {"短视频实测", "社区讨论", "深度教程", "先观察"}


def github_time(value):
    return timestamp(value[:-1] + "+00:00" if isinstance(value, str) and value.endswith("Z") else value)


def number(value):
    return value if type(value) is int and value >= 0 else None


def skill_related(repo, description, reason, topics=(), readme=""):
    return bool(
        SKILL_NAME.search(repo)
        or any(isinstance(topic, str) and SKILL_NAME.search(topic) for topic in topics)
        or SKILL_CONTEXT.search(description + "\n" + readme)
        or re.search(r"(?:^|[：:、，,\s])Skill(?:$|[、，,\s])", reason, re.I)
    )


def weekly_activity(weeks, sampled, created):
    """Count the latest seven GitHub day buckets, including the current partial day."""
    if not isinstance(weeks, list):
        return None, None
    counts = {}
    for week in weeks:
        if not isinstance(week, dict) or type(week.get("week")) is not int:
            continue
        values = week.get("days")
        if not isinstance(values, list) or len(values) != 7 or any(number(value) is None for value in values):
            continue
        try:
            first = datetime.fromtimestamp(week["week"], timezone.utc).date()
        except (ValueError, OverflowError, OSError):
            continue
        for index, count in enumerate(values):
            counts[first + timedelta(days=index)] = count
    end = sampled.astimezone(timezone.utc).date()
    start = created.astimezone(timezone.utc).date() if created else None

    def total(offset):
        values = []
        for index in range(offset, offset + 7):
            day = end - timedelta(days=index)
            count = counts.get(day, 0 if start and day < start else None)
            if count is None:
                return None
            values.append(count)
        return sum(values)

    return total(0), total(7)


def collector_metrics(root, repos):
    database = root / "ai-monitor" / "collector.sqlite3"
    if not database.is_file() or not repos:
        return {}
    params = ",".join("?" for _ in repos)
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(
                f"SELECT lower(title),raw_json,last_seen_at FROM items WHERE source='github' AND lower(title) IN ({params})",
                tuple(repos),
            ).fetchall()
        return {repo: (json.loads(payload), last_seen) for repo, payload, last_seen in rows}
    except (sqlite3.Error, ValueError):
        return {}


def baseline(item, entry):
    raw_item, last_seen = entry or ({}, None)
    raw = raw_item.get("raw") or {}
    weekly = (raw.get("period_metrics") or {}).get("weekly") or {}
    count = number(weekly.get("stars_gained"))
    created = github_time(raw_item.get("repo_created_at") or raw.get("repo_created_at")) or timestamp(item["published_at"])
    return {
        "skill": skill_related(repository(item), item["summary"], item["creator_reason"], raw.get("topics") or ()),
        "created_at": created.isoformat() if created else None,
        "release_at": None,
        "release_tag": None,
        "releases_checked": False,
        "stars_total": number(raw_item.get("stars")),
        "stars_week": count,
        "stars_previous_week": None,
        "week_source": "trending" if count is not None else None,
        "sampled_at": raw.get("fetched_at") or last_seen,
    }


def add_insights(store, result):
    digest = result["digest"]
    if not digest:
        return result
    day = result["date"]
    repos = [(item, repo.lower()) for item in digest["items"] if (repo := repository(item))]
    saved = {row["repo"]: row for row in store.rows(
        "SELECT * FROM github_hotspot_insights WHERE report_date=?", (day,)
    )}
    fallback = collector_metrics(store.root, [repo for _, repo in repos if repo not in saved])
    for item, repo in repos:
        row = saved.get(repo)
        item["github_metrics"] = json.loads(row["metrics"]) if row else baseline(item, fallback.get(repo))
        item["github_recommendation"] = json.loads(row["recommendation"]) if row and row["recommendation"] else None
    return result


def github_get(client, path, **params):
    check_cancelled()
    try:
        response = client.get(API + path, params=params)
        return response if response.is_success else None
    except httpx.HTTPError:
        return None


def release_details(client, path):
    releases = []
    for page in range(1, 5):
        response = github_get(client, path + "/releases", per_page=100, page=page)
        if response is None:
            return None, None, False
        for entry in response.json():
            when = github_time(entry.get("published_at"))
            if when and not entry.get("draft"):
                releases.append((when, entry.get("tag_name") or ""))
        if "next" not in response.links:
            when, tag = min(releases, default=(None, None))
            return when.isoformat() if when else None, tag, True
    # A partial release list cannot establish the first publication.
    return None, None, False


def fetch_metrics(client, item, entry, readme, previous=None):
    metrics = baseline(item, entry)
    repo = repository(item)
    path = f"/repos/{repo}"
    if previous:
        created_at = previous["created_at"] or metrics["created_at"]
        metrics.update(previous, created_at=created_at)
        if created_at and metrics["week_source"] == "history":
            if metrics["skill"] and not metrics["releases_checked"]:
                metrics["release_at"], metrics["release_tag"], metrics["releases_checked"] = release_details(client, path)
            sampled, created = timestamp(metrics["sampled_at"]), timestamp(created_at)
            if sampled and created and sampled.date() - created.date() < timedelta(days=7):
                metrics["stars_previous_week"] = 0
            return metrics
    response = github_get(client, path)
    if response is None:
        metrics["skill"] |= skill_related(repo, item["summary"], item["creator_reason"], readme=readme)
        return metrics
    repo_data = response.json()
    created = github_time(repo_data.get("created_at"))
    metrics["skill"] |= skill_related(repo, repo_data.get("description") or item["summary"],
                                     item["creator_reason"], repo_data.get("topics") or (), readme)
    total = number(repo_data.get("stargazers_count"))
    if total is not None:
        metrics["stars_total"] = total
    if created:
        metrics["created_at"] = created.isoformat()
    sampled = datetime.now(timezone.utc)
    if history := github_get(client, path + "/stargazers/history", per_page=3):
        week, previous = weekly_activity(history.json(), sampled, created)
        if week is not None:
            metrics.update(stars_week=week, stars_previous_week=previous, week_source="history")
    metrics["sampled_at"] = sampled.isoformat()
    if metrics["skill"]:
        metrics["release_at"], metrics["release_tag"], metrics["releases_checked"] = release_details(client, path)
    return metrics


def rank_items(store, entries):
    result = DeepSeek(store).json(
        JOB, entries,
        '按这位创作者今天最值得跟进的 GitHub 选题给出有先后顺序的完整榜单，不是仓库热度榜。'
        '短视频考虑普通观众是否一眼看懂、能否真实演示并形成前后对比、能否解决观众的具体问题。'
        '社区讨论考虑真实的分歧、工作流变化、时效和增长；窄众项目可以因实用度、独特性排名靠前。'
        '总 Star 和近7日新增是热度信号。不可根据它编造社区评论、下载量、实测效果或保证传播。'
        '星级为1至5整数，随排名不递增。5星是现在就能拍或有明确讨论点的优先选题，最多两条；'
        '4星值得跟进，3星留作备选，2星适合观察，1星暂缓。允许没有5星。'
        '每条 format 从“短视频实测”“社区讨论”“深度教程”“先观察”中选一个。'
        'angle 用一句具体的简体中文，给出能实拍的任务或能讨论的问题，避免空泛推荐。'
        'reason 用1至2句中文解释为什么排这里，写明具体看点或限制；无实测内容用“可验证”。'
        '对于入侵、漏洞利用或自主攻击相关素材只给安全防护或高层讨论角度，不提供实操。'
        '输出 {"ranking":[{"id":"0","stars":5,"format":"短视频实测","angle":"具体选题","reason":"推荐依据"}]}。'
        '每个输入 id 恰好出现一次，榜单数组即排序。不要复述仓库介绍。',
        max_tokens=min(8000, 550 * len(entries)),
    ).get("ranking")
    expected = {item["id"] for item in entries}
    ranking = {}
    previous_stars = 5
    for rank, item in enumerate(result if isinstance(result, list) else [], 1):
        if not isinstance(item, dict):
            break
        identity, stars = item.get("id"), item.get("stars")
        angle, reason = item.get("angle"), item.get("reason")
        if (
            not isinstance(identity, str) or identity not in expected or identity in ranking
            or type(stars) is not int or not 1 <= stars <= previous_stars
            or not isinstance(item.get("format"), str) or item["format"] not in FORMATS
            or any(not isinstance(s, str) or not HAN.search(s) or len(s) > 450 for s in (angle, reason))
        ):
            break
        ranking[identity] = dict(rank=rank, stars=stars, format=item["format"], angle=angle, reason=reason)
        previous_stars = stars
    if set(ranking) != expected or sum(item["stars"] == 5 for item in ranking.values()) > 2:
        raise TaskError("invalid_response", "选题优先级还未生成完整，已保留 GitHub 指标。")
    return ranking


def prepare_insights(store, day, progress):
    result = add_insights(store, feed(store.root, day))
    digest = result["digest"]
    pairs = [(item, repo.lower()) for item in (digest["items"] if digest else []) if (repo := repository(item))]
    if not pairs:
        return {"repositories": 0, "ranked": 0}
    saved = {row["repo"]: row for row in store.rows(
        "SELECT * FROM github_hotspot_insights WHERE report_date=?", (day,)
    )}
    incomplete = {
        repo for _, repo in pairs if repo not in saved
        or not (metrics := json.loads(saved[repo]["metrics"]))["created_at"]
        or metrics["week_source"] != "history"
        or (metrics["skill"] and not metrics.get("releases_checked"))
    }
    entries = collector_metrics(store.root, incomplete)
    review = []
    with httpx.Client(timeout=9, trust_env=False, headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
    }) as public:
        for index, (item, repo) in enumerate(pairs):
            progress(10 + index * 65 // len(pairs), f"正在同步 GitHub 项目（{index + 1}/{len(pairs)}）")
            cached = store.one("SELECT preview,document FROM github_hotspot_reading WHERE repo=?", (repo,))
            preview = json.loads(cached["preview"]) if cached and cached["preview"] else {}
            readme = json.loads(cached["document"]) if cached and cached["document"] else {}
            prose = " ".join(readme_text(readme.get("nodes", [])))
            row = saved.get(repo)
            if repo in incomplete:
                previous = json.loads(row["metrics"]) if row else None
                metrics = fetch_metrics(public, item, entries.get(repo), prose, previous)
                store.run(
                    "INSERT INTO github_hotspot_insights VALUES (?,?,?,NULL) "
                    "ON CONFLICT(report_date,repo) DO UPDATE SET metrics=excluded.metrics",
                    (day, repo, encode(metrics)),
                )
            else:
                metrics = json.loads(row["metrics"])
            review.append({
                "id": str(index), "repository": repo, "description": preview.get("summary") or item["summary"],
                "reference": (prose[:1150] if not preview else preview.get("reason")) or item["creator_reason"],
                "created_at": metrics["created_at"], "first_release": metrics["release_at"],
                "skill": metrics["skill"], "stars": metrics["stars_total"], "recent_star_growth": metrics["stars_week"],
            })
    if not incomplete and all(repo in saved and saved[repo]["recommendation"] for _, repo in pairs):
        return {"repositories": len(pairs), "ranked": len(pairs)}
    if not get_secret(store, "deepseek") or not store.settings()["pricing"]["confirmed"]:
        return {"repositories": len(pairs), "ranked": 0}
    progress(81, "正在评估短视频选题与社区讨论价值")
    ranking = rank_items(store, review)
    with store.connect() as db:
        db.executemany(
            "UPDATE github_hotspot_insights SET recommendation=? WHERE report_date=? AND repo=?",
            [(encode(ranking[str(index)]), day, repo) for index, (_, repo) in enumerate(pairs)],
        )
    return {"repositories": len(pairs), "ranked": len(pairs)}

