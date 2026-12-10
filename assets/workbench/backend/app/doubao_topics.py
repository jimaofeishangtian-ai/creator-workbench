from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import services
from .db import encode, now
from .providers import TaskError, TikHub, extract_videos, normalize_video
from .task_context import check_cancelled


TAGS = ("自从我开始用豆包工作", "豆包工作")
KEYWORD = " ".join(f"#{tag}" for tag in TAGS)
TAG_PATTERNS = tuple(re.compile(r"[#＃]" + tag + r"(?!\w)") for tag in TAGS)
DEFAULT_RANK_DAYS = 1
LEGACY_RANK_DAYS = 30
RANK_PUBLISH_FILTERS = {1: "1", 3: "7", 7: "7", 30: "180"}
MAX_PAGES = 3
RANK_KIND = "doubao_rank"
RANK_FIELDS = ("id", "title", "url", "cover", "author", "published_at", "likes", "comments",
               "favorites", "shares", "metrics_at", "duration")
TOPIC_QUERY = """SELECT d.*,p.title,p.video_id FROM doubao_topics d
                 JOIN projects p ON d.project_id=p.id"""


def has_both_tags(title, raw=None):
    extra = (raw or {}).get("text_extra")
    named = {item["hashtag_name"] for item in extra if isinstance(item, dict)
             and isinstance(item.get("hashtag_name"), str)} if isinstance(extra, list) else set()
    if named:
        return set(TAGS) <= named
    return all(pattern.search(title) for pattern in TAG_PATTERNS)


def rank_order(item):
    return (-item["likes"], item["id"])


def validate_rank_days(days):
    if type(days) is not int or days not in RANK_PUBLISH_FILTERS:
        raise TaskError("invalid_input", "请选择最近 24 小时、3 天、7 天或 30 天")
    return days


def refresh_rank(store, progress, *, days):
    start = datetime.now(timezone.utc)
    cutoff = start - timedelta(days=days)
    provider = TikHub(store)
    ranked = {}
    cursor, search_id, backtrace = 0, "", ""
    scanned = pages = 0
    more = False
    warning = ""
    for index in range(MAX_PAGES):
        check_cancelled()
        progress(12 + index * 25, f"正在查询双标签视频，第 {index + 1} 页")
        try:
            reply = provider.search(KEYWORD, sort_type="1", publish_time=RANK_PUBLISH_FILTERS[days], content_type="1",
                                    cursor=cursor, search_id=search_id, backtrace=backtrace)
            data = reply.get("data")
            if not isinstance(data, dict) or not any(isinstance(data.get(k), list) for k in ("business_data", "data", "aweme_list")):
                raise TaskError("invalid_response", "搜索服务没有返回可读取的视频列表")
        except TaskError as exc:
            if not pages or exc.code == "cancelled":
                raise
            warning = f"第 {index + 1} 页查询未完成。{exc.message}"
            break
        pages += 1
        rows = extract_videos(reply)
        scanned += len(rows)
        sampled_at = now()
        for raw in rows:
            try:
                item = normalize_video(raw)
            except TaskError:
                continue
            published = item["published_at"]
            identity = item["id"]
            if (identity in ranked or item["media_kind"] != "video" or item["likes"] is None
                    or not published or not cutoff <= datetime.fromisoformat(published) <= start
                    or not has_both_tags(item["title"], raw)):
                continue
            check_cancelled()
            existing = store.one("SELECT id FROM videos WHERE id=?", (identity,))
            # Keep the titles and commentary a user may have edited in the material library.
            stored = {**item, "title": ""} if existing else item
            services.ingest(store, stored, "doubao_search", KEYWORD, observed_at=sampled_at)
            ranked[identity] = {**{key: item.get(key) for key in RANK_FIELDS}, "metrics_at": sampled_at}
        config = data.get("business_config") or {}
        config = config if isinstance(config, dict) else {}
        more = config.get("has_more", data.get("has_more")) in (True, 1, "1")
        if not more or pages == MAX_PAGES:
            break
        next_page = config.get("next_page") or {}
        next_page = next_page if isinstance(next_page, dict) else {}
        log = data.get("log") if isinstance(data.get("log"), dict) else {}
        new_cursor = next_page.get("cursor", data.get("cursor"))
        new_search_id = next_page.get("search_id") or data.get("search_id") or log.get("search_id")
        if isinstance(new_cursor, str) and re.fullmatch(r"\d{1,12}", new_cursor):
            new_cursor = int(new_cursor)
        if type(new_cursor) is not int or new_cursor <= cursor or not isinstance(new_search_id, str) or not new_search_id:
            warning = "搜索服务未提供可用的后续游标，已展示本次取得的数据。"
            break
        cursor, search_id = new_cursor, new_search_id
        backtrace = config.get("backtrace") if isinstance(config.get("backtrace"), str) else ""

    return {"source": "live", "sampled_at": now(), "items": sorted(ranked.values(), key=rank_order),
            "pages": pages, "scanned": scanned, "has_more": more, "warning": warning}


def saved_rank(store, cutoff, end):
    rows = store.rows(
        f"SELECT {','.join(RANK_FIELDS)} FROM videos WHERE media_kind='video' AND likes IS NOT NULL "
        "AND published_at>=? AND published_at<=? AND metrics_at IS NOT NULL AND instr(title,?)>0 AND instr(title,?)>0",
        (cutoff, end, *TAGS),
    )
    items = sorted((row for row in rows if has_both_tags(row["title"])), key=rank_order)
    return {"source": "local", "sampled_at": None, "items": items, "pages": 0, "scanned": len(items),
            "has_more": False, "warning": ""}


class TopicCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(default="", max_length=220)
    video_id: str | None = Field(default=None, pattern=r"^\d{6,30}$")
    source_url: str = Field(default="", max_length=1600)


class TopicDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    originality: str = Field(default="", max_length=3000)
    test_result: str = Field(default="", max_length=5000)
    shooting_plan: str = Field(default="", max_length=5000)
    filmed: bool = Field(default=False, strict=True)
    published_url: str = Field(default="", max_length=2000)
    reported: bool = Field(default=False, strict=True)
    minutes: int | None = Field(default=None, ge=1, le=100000, strict=True)
    plays: int | None = Field(default=None, ge=0, le=10**12, strict=True)
    new_users: int | None = Field(default=None, ge=0, le=10**9, strict=True)
    amount: float | None = Field(default=None, ge=0, le=10**9, allow_inf_nan=False, strict=True)
    cost: float | None = Field(default=None, ge=0, le=10**9, allow_inf_nan=False, strict=True)


class TopicSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)
    details: TopicDetails


def validate_link(value, *, published=False):
    if not value:
        return ""
    if published:
        match = re.search(r"https://[^\s<>\"，。]+", value)
        value = match.group(0) if match else ""
    try:
        url = urlsplit(value)
        usable = (url.scheme == "https" and url.hostname and not url.username and not url.password
                  and url.port in (None, 443) and not re.search(r"[\s\\\x00-\x1f]", value))
    except ValueError:
        usable = False
    if not usable:
        raise TaskError("invalid_url", "请填写有效的 HTTPS 链接")
    if not published:
        return value
    if url.hostname in ("douyin.com", "www.douyin.com", "iesdouyin.com", "www.iesdouyin.com"):
        direct = re.fullmatch(r"/(?:share/)?video/(\d{6,30})/?", url.path)
        if direct:
            return f"https://www.douyin.com/video/{direct[1]}"
    if url.hostname == "v.douyin.com" and re.fullmatch(r"/[A-Za-z0-9_-]+/?", url.path):
        return f"https://v.douyin.com{url.path.rstrip('/')}/"
    raise TaskError("invalid_url", "请填写抖音视频链接或粘贴抖音视频分享文案")


def topic_row(row):
    topic = dict(row)
    payload = json.loads(topic.pop("payload"))
    topic["reported_at"] = payload.pop("reported_at", None)
    topic["details"] = TopicDetails.model_validate(payload).model_dump()
    return topic


def router(store, require_auth):
    route = APIRouter(prefix="/api/doubao", dependencies=[Depends(require_auth)])

    @route.get("/ranking")
    def ranking(days: int = DEFAULT_RANK_DAYS):
        validate_rank_days(days)
        settings = store.settings()
        matches_window = "kind=? AND COALESCE(json_extract(payload,'$.days'),?)=?"
        params = (RANK_KIND, LEGACY_RANK_DAYS, days)
        status = store.one(f"SELECT id,status,message FROM jobs WHERE {matches_window} ORDER BY rowid DESC LIMIT 1", params)
        last = store.one(
            f"SELECT result FROM jobs WHERE {matches_window} AND status IN ('succeeded','attention') "
            "AND result IS NOT NULL ORDER BY rowid DESC LIMIT 1", params,
        )
        end = datetime.now(timezone.utc).replace(microsecond=0)
        cutoff = (end - timedelta(days=days)).isoformat()
        end_at = end.isoformat()
        if last:
            data = json.loads(last["result"])
            data["items"] = [item for item in data["items"] if cutoff <= item["published_at"] <= end_at]
        else:
            data = saved_rank(store, cutoff, end_at)
        return {"ranking": data, "latest_job": status, "tags": TAGS, "days": days, "max_pages": MAX_PAGES,
                "price_per_page": settings["pricing"]["search_request_usd"] * settings["usd_cny"]}

    @route.get("/topics")
    def list_topics():
        return [topic_row(row) for row in store.rows(TOPIC_QUERY + " ORDER BY d.updated_at DESC,d.project_id")]

    @route.post("/topics")
    def create_topic(body: TopicCreate):
        source_url = validate_link(body.source_url)
        with store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            title = body.title
            if body.video_id:
                video = connection.execute("SELECT title,url FROM videos WHERE id=?", (body.video_id,)).fetchone()
                if not video:
                    raise TaskError("not_found", "这条参考作品已不可用")
                previous = connection.execute(TOPIC_QUERY + " WHERE p.video_id=? LIMIT 1", (body.video_id,)).fetchone()
                title = title or video["title"][:220]
                source_url = validate_link(video["url"])
            else:
                if not title:
                    raise TaskError("invalid_input", "请输入你准备拍的选题")
                previous = connection.execute(TOPIC_QUERY + " WHERE p.video_id IS NULL AND p.title=? AND d.source_url=? "
                                              "AND COALESCE(json_extract(d.payload,'$.published_url'),'')='' LIMIT 1",
                                              (title, source_url)).fetchone()
            if previous:
                return topic_row(previous)
            project_id = services.insert_project(connection, video_id=body.video_id, title=title, duration=30)
            connection.execute("INSERT INTO doubao_topics (project_id,source_url,updated_at) VALUES (?,?,?)",
                               (project_id, source_url, now()))
            return topic_row(connection.execute(TOPIC_QUERY + " WHERE d.project_id=?", (project_id,)).fetchone())

    @route.patch("/topics/{project_id}")
    def save_topic(project_id: str, body: TopicSave):
        details = body.details.model_dump()
        details["published_url"] = validate_link(details["published_url"], published=True)
        if details["reported"] and not details["published_url"]:
            raise TaskError("invalid_input", "请先填写已发布的抖音作品链接")
        with store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            old = connection.execute(TOPIC_QUERY + " WHERE d.project_id=?", (project_id,)).fetchone()
            if not old:
                raise TaskError("not_found", "选题不存在")
            if old["revision"] != body.revision:
                raise TaskError("revision_conflict", "这个选题已在别处保存。当前输入仍在页面里，请重新打开选题后合并。")
            prior = topic_row(old)
            same_link = details["published_url"] == prior["details"]["published_url"]
            details["reported_at"] = ((prior["reported_at"] if same_link else None) or now()) if details["reported"] else None
            connection.execute("UPDATE doubao_topics SET payload=?,revision=revision+1,updated_at=? WHERE project_id=?",
                               (encode(details), now(), project_id))
            return topic_row(connection.execute(TOPIC_QUERY + " WHERE d.project_id=?", (project_id,)).fetchone())

    return route
