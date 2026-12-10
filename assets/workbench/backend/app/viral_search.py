"""Find high-engagement Douyin videos for an ad hoc search prompt."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata

from .db import encode, now
from .hotspots import FATAL_DATA_ERRORS, clean_word
from .providers import DeepSeek, TaskError, TikHub, extract_videos, normalize_video
from .security import get_secret
from .services import age_hours, preliminary

MAX_QUERIES = 5
MAX_RESULTS = 30
RESULT_FIELDS = (
    "id", "title", "author", "author_id", "url", "cover", "duration",
    "published_at", "media_kind", "likes", "comments", "favorites", "shares",
)

INSTRUCTIONS = """
任务仅为解析抖音爆款视频检索，不创作文案，不杜撰作品。source.prompt 是用户的检索描述，
账号画像不影响检索。输出 JSON 对象：
{"platform":"douyin","days":7,"min_likes":10000,"keywords":["关键词"],"match_terms":["标题匹配词"]}
用户仅要求其他平台时，输出 {"platform":"unsupported"}。没有有效主题时，输出 {"platform":"douyin","keywords":[]}。
提取用户明确指定的过去天数（1到180天）和最低点赞整数；没有指定时使用 source.default_min_likes 和7天。
24小时为1天，一周为7天，一个月为30天；“1万赞”填10000，超过10000赞填10001。
keywords 按优先级给1到5个独立的抖音检索短词或名称，保留专名，兼顾用户提出的各主题及常用中英文别名。
match_terms 给1到12个标题或话题标签可出现的明确主题词或别名，任一匹配即可。
避免把爆款、AI、教程、视频、最近、数字或普通形容词当作主题词。
"""


def clean_prompt(value):
    prompt = " ".join(value.split()) if isinstance(value, str) else ""
    if not 2 <= len(prompt) <= 300 or not prompt.isprintable():
        raise TaskError("invalid_input", "请输入2到300字的检索需求")
    return prompt


def search_key(prompt):
    digest = hashlib.sha256(prompt.casefold().encode()).hexdigest()
    return f"viral_search:{digest}"


def recent_search(store, key):
    row = store.one(
        "SELECT id,updated_at FROM jobs WHERE dedup_key=? AND status='succeeded' "
        "ORDER BY updated_at DESC LIMIT 1",
        (key,),
    )
    age = age_hours(row["updated_at"]) if row else None
    return row["id"] if age is not None and 0 <= age < 1 / 6 else None


def clean_terms(values, maximum):
    if not isinstance(values, list):
        return []
    terms = {}
    for value in values:
        term = clean_word(value)
        if term:
            terms.setdefault(term.casefold(), term)
    return list(terms.values())[:maximum]


def compact(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def rank_videos(videos, minimum, *, days, keywords, failures, sampled_at):
    ranked = sorted(videos, key=lambda video: (
        video["likes"] if video["likes"] is not None else -1,
        video["comments"] if video["comments"] is not None else -1,
        video["published_at"],
    ), reverse=True)
    hits = sum(video["likes"] is not None and video["likes"] >= minimum for video in ranked)
    return {
        "days": days,
        "min_likes": minimum,
        "keywords": keywords,
        "failed_keywords": failures,
        "sampled_at": sampled_at,
        "matched_count": len(ranked),
        "qualified_count": hits,
        "items": [{key: video.get(key) for key in RESULT_FIELDS} for video in ranked[:MAX_RESULTS]],
    }


def run_search(store, prompt, progress):
    if not get_secret(store, "tikhub"):
        raise TaskError("configuration_required", "请先在「我的 → API与预算」配置 TikHub")
    settings = store.settings()
    if not settings["data_pricing_confirmed"] or not settings["pricing"]["confirmed"]:
        raise TaskError("pricing_required", "请先在「我的 → API与预算」核对并确认接口单价")
    progress(5, "正在解析主题、时间和点赞门槛")
    plan = DeepSeek(store).json(
        "viral_search_plan",
        {"prompt": prompt, "default_min_likes": settings["hotspots"]["min_likes"]},
        INSTRUCTIONS,
        max_tokens=650,
    )
    if plan.get("platform") == "unsupported":
        raise TaskError("invalid_input", "当前入口支持抖音，请输入抖音检索需求")
    terms = clean_terms(plan.get("keywords"), MAX_QUERIES)
    if not terms:
        raise TaskError("invalid_input", "请在句子里写明一个要找的主题")
    match_terms = tuple(filter(None, map(compact, clean_terms(plan.get("match_terms"), 12) or terms)))
    days, minimum = plan.get("days"), plan.get("min_likes")
    if type(days) is not int or not 1 <= days <= 180 or type(minimum) is not int or not 1 <= minimum <= 10_000_000:
        raise TaskError("invalid_input", "时间支持最近1到180天，点赞门槛支持1到1000万")

    api = TikHub(store)
    start = datetime.now(timezone.utc)
    cutoff = start - timedelta(days=days)
    publish_time = "1" if days == 1 else "7" if days <= 7 else "180"
    results, failures = {}, []
    for index, term in enumerate(terms):
        progress(15 + 80 * index // len(terms), f"正在搜索 {term}（{index + 1}/{len(terms)}）")
        try:
            rows = extract_videos(api.search(term, sort_type="1", publish_time=publish_time, content_type="1"))
        except TaskError as error:
            if error.code == "cancelled":
                raise
            failures.append({"keyword": term, "message": error.message})
            if error.code in FATAL_DATA_ERRORS:
                if index == 0:
                    raise
                failures.extend({"keyword": word, "message": "已停止后续请求"} for word in terms[index + 1:])
                break
            continue
        for raw in rows:
            try:
                video = normalize_video(raw)
            except TaskError:
                continue
            published = video["published_at"]
            title = compact(video["title"])
            if video["media_kind"] != "video" or not published or not cutoff <= datetime.fromisoformat(published) <= start:
                continue
            if any(match in title for match in match_terms):
                previous = results.get(video["id"])
                if not previous or video["likes"] is not None:
                    results[video["id"]] = video

    return rank_videos(results.values(), minimum, days=days, keywords=terms, failures=failures, sampled_at=now())


def save_hit(store, job_id, identity):
    with store.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        job = connection.execute(
            "SELECT result FROM jobs WHERE id=? AND kind='viral_search' AND status IN ('succeeded','attention')",
            (job_id,),
        ).fetchone()
        result = json.loads(job["result"]) if job and job["result"] else {}
        video = next((item for item in result.get("items", []) if item["id"] == identity), None)
        if not video:
            raise TaskError("not_found", "这条作品不在本次搜索结果中")

        stamp = now()
        record = {key: video.get(key) for key in RESULT_FIELDS}
        record.update(preliminary(video["title"]), discovered_at=stamp, metrics_at=result["sampled_at"])
        columns = ",".join(record)
        values = ",".join("?" for _ in record)
        connection.execute(
            f"INSERT INTO videos ({columns}) VALUES ({values}) ON CONFLICT(id) DO NOTHING",
            tuple(record.values()),
        )
        connection.execute(
            "INSERT INTO sources VALUES (?,'viral_search','',?) ON CONFLICT DO NOTHING",
            (identity, stamp),
        )
        changed = connection.execute("UPDATE videos SET state='备选' WHERE id=? AND state!='备选'", (identity,))
        if changed.rowcount:
            connection.execute(
                "INSERT INTO candidate_saves VALUES (?,?) ON CONFLICT(video_id) DO UPDATE SET saved_at=excluded.saved_at",
                (identity, stamp),
            )
    return {"id": identity, "saved": True}


def add_saved_status(store, result):
    identities = [video["id"] for video in result["items"]]
    saved = {
        row["id"] for row in store.rows(
            "SELECT id FROM videos WHERE state='备选' AND id IN (SELECT value FROM json_each(?))",
            (encode(identities),),
        )
    }
    for video in result["items"]:
        video["saved"] = video["id"] in saved
