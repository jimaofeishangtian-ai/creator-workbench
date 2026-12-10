"""Local creator analytics from first-party creator exports."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import warnings
from collections import Counter
from datetime import date, datetime, timedelta
from statistics import median
from zipfile import ZipFile

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .db import encode, now
from .providers import SHANGHAI, TaskError

PLATFORMS = {"douyin": "抖音", "xiaohongshu": "小红书", "bilibili": "B站", "wechat": "视频号"}
TYPES = ("AI教程", "AIGC", "AI评测", "AI资讯", "其他", "待确认")
LIMIT = 8 * 1024 * 1024
DAILY_FIELDS = {
    "followers": ("总粉丝量", "粉丝总数", "粉丝量", "followers"),
    "net": ("粉丝净增", "净增粉丝", "净增粉丝数", "net"),
    "gained": ("吸粉量", "新增关注", "gained"),
    "lost": ("脱粉量", "取消关注", "lost"),
    "views": ("总播放量", "播放量", "播放次数", "views"),
    "published": ("投稿量", "发布视频数", "发布作品数", "published"),
    "completion": ("完播率", "completion"),
    "five_seconds": ("5秒完播率", "5s完播率", "five_seconds"),
    "two_second_exit": ("2秒跳出率", "2s跳出率", "two_second_exit"),
}
WORK_FIELDS = {
    "views": ("播放量", "总播放量", "播放次数", "views"),
    "completion": ("完播率", "completion"),
    "five_seconds": ("5秒完播率", "5s完播率", "five_seconds"),
    "two_second_exit": ("2秒跳出率", "2s跳出率", "two_second_exit"),
    "likes": ("点赞量", "likes"),
    "favorites": ("收藏量", "favorites"),
    "fans": ("粉丝增量", "新增粉丝", "涨粉量", "fans"),
}
RATES = {"completion", "five_seconds", "two_second_exit"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS creator_analytics_daily (
    platform TEXT NOT NULL, day TEXT NOT NULL, payload TEXT NOT NULL,
    imported_at TEXT NOT NULL, PRIMARY KEY(platform, day)
);
CREATE TABLE IF NOT EXISTS creator_analytics_works (
    platform TEXT NOT NULL, id TEXT NOT NULL, published_at TEXT NOT NULL, payload TEXT NOT NULL,
    category TEXT, imported_at TEXT NOT NULL, PRIMARY KEY(platform, id)
);
CREATE INDEX IF NOT EXISTS creator_analytics_published ON creator_analytics_works(platform, published_at);
"""

DATE = ("日期", "统计日期", "date", "day")
TITLE = ("作品名称", "作品标题", "视频标题", "笔记标题", "标题", "title")
PUBLISHED = ("发布时间", "投稿时间", "published_at")


def source_rows(blob):
    if blob.startswith(b"PK\x03\x04"):
        from openpyxl import load_workbook
        with ZipFile(io.BytesIO(blob)) as archive:
            entries = archive.infolist()
            if len(entries) > 300 or sum(entry.file_size for entry in entries) > 30 * 1024 * 1024:
                raise ValueError("表格解压后过大")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Workbook contains no default style")
            book = load_workbook(io.BytesIO(blob), read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in book:
                rows = iter(sheet.iter_rows(min_row=1, max_col=65, max_row=6002, values_only=True))
                if header := next(rows, None):
                    yield header, rows
        finally:
            book.close()
    else:
        try:
            value = blob.decode("utf-8-sig")
        except UnicodeDecodeError:
            value = blob.decode("gb18030")
        rows = csv.reader(io.StringIO(value))
        if header := next(rows, None):
            yield header, rows


def cell(row, names):
    return next((row[name] for name in names if row.get(name) not in (None, "", "-", "—", "--")), None)


def numeric(raw, key):
    if raw is None:
        return None
    value = str(raw).strip().replace(",", "").replace("，", "").replace("％", "%")
    percent = value.endswith("%")
    result = float(value.rstrip("%"))
    if percent:
        result /= 100
    if not math.isfinite(result) or abs(result) > 1e15:
        raise ValueError("数值超出范围")
    if key in RATES:
        if not 0 <= result <= 1:
            raise ValueError("比率请使用百分号或 0–1 小数")
        return result
    if percent or result != int(result) or (result < 0 and key not in {"net", "fans"}):
        raise ValueError("计数格式无效")
    return int(result)


def parsed_date(value, *, work=False):
    stamp = str(value).strip().replace("/", "-")
    stamp = re.sub(r"^(\d{4})年(\d{1,2})月(\d{1,2})日", lambda m: f"{m[1]}-{int(m[2]):02}-{int(m[3]):02}", stamp)
    if len(stamp) < 10:
        raise ValueError("日期须包含年份、月份和日期")
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo:
        parsed = parsed.astimezone(SHANGHAI)
    if work:
        if not re.search(r"[T ]\d\d:\d\d", stamp):
            raise ValueError("作品发布时间须精确到分钟")
        return parsed.replace(tzinfo=SHANGHAI).isoformat(timespec="seconds")
    return parsed.date().isoformat()


def classify(title):
    headline = title.splitlines()[0][:160]
    if re.search(r"评测|优缺点|实测对比|横评|模型对比", headline, re.I):
        return "AI评测"
    if re.search(r"教程|教学|怎么|如何|保姆|手把手|零基础|工作台\s*skill|AI学习方式", headline, re.I):
        return "AI教程"
    if re.search(r"ai.{0,8}(短剧|广告|动画|成片|生图|视频)|aigc|套图|带货视频|ai帮.{0,8}做", headline, re.I):
        return "AIGC"
    if re.search(r"发布了|重磅|正式上线|新闻", headline, re.I):
        return "AI资讯"
    return "待确认"


def parse_export(blob, *, cutoff=None):
    daily, works = {}, {}
    for header, rows in source_rows(blob):
        keys = [str(v).strip() if v else "" for v in header]
        is_work = bool(set(keys).intersection(TITLE) and set(keys).intersection(PUBLISHED))
        is_daily = bool(set(keys).intersection(DATE) and any(set(keys).intersection(v) for v in DAILY_FIELDS.values()))
        if not is_work and not is_daily:
            continue
        for line, values in enumerate(rows, 2):
            if not any(value not in (None, "") for value in values):
                continue
            if line > 6001:
                raise ValueError("单页最多导入 6000 行")
            row = dict(zip(keys, values))
            try:
                if is_work:
                    title = str(cell(row, TITLE) or "").strip()
                    stamp = parsed_date(cell(row, PUBLISHED), work=True)
                    if not title or cutoff and stamp[:10] < cutoff:
                        continue
                    form = str(cell(row, ("体裁", "作品形式", "form")) or "")
                    if re.search(r"图文|直播|文章|图片|直播回放", form):
                        continue
                    metrics = {key: numeric(cell(row, names), key) for key, names in WORK_FIELDS.items()}
                    display = str(cell(row, ("审核状态", "可见状态", "visibility")) or "")
                    identity = hashlib.sha256(f"{stamp}\n{title}".encode()).hexdigest()[:24]
                    works[identity] = {"title": title[:4000], "published_at": stamp, "form": form,
                                       "visibility": display, **{k: v for k, v in metrics.items() if v is not None}}
                else:
                    stamp = parsed_date(cell(row, DATE))
                    metrics = {key: numeric(cell(row, names), key) for key, names in DAILY_FIELDS.items()}
                    normalized = {k: v for k, v in metrics.items() if v is not None}
                    if normalized:
                        daily.setdefault(stamp, {}).update(normalized)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError(f"第 {line} 行：{exc}") from exc
    if not daily and not works:
        raise ValueError("没有读到可导入的日期指标或作品明细")
    return daily, works


def import_export(store, platform, blob, *, cutoff=None):
    if platform not in PLATFORMS:
        raise TaskError("invalid_input", "请选择要导入的平台")
    if not 0 < len(blob) <= LIMIT:
        raise TaskError("invalid_input", "请选择不超过 8 MB 的表格")
    try:
        daily, works = parse_export(blob, cutoff=cutoff)
    except Exception as exc:
        safe_message = str(exc) if isinstance(exc, ValueError) else "请选择可读取的 XLSX 或 CSV"
        raise TaskError("invalid_import", "导入失败。"+safe_message) from exc
    stamp = now()
    with store.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        for day, values in daily.items():
            before = c.execute("SELECT payload FROM creator_analytics_daily WHERE platform=? AND day=?", (platform, day)).fetchone()
            merged = {**(json.loads(before[0]) if before else {}), **values}
            c.execute("INSERT INTO creator_analytics_daily VALUES (?,?,?,?) ON CONFLICT(platform,day) "
                      "DO UPDATE SET payload=excluded.payload,imported_at=excluded.imported_at",
                      (platform, day, encode(merged), stamp))
        for identity, values in works.items():
            before = c.execute("SELECT payload FROM creator_analytics_works WHERE platform=? AND id=?", (platform, identity)).fetchone()
            stored = json.loads(before[0]) if before else {}
            merged = {**stored, **{k: v for k, v in values.items() if v != ""}}
            merged.setdefault("visibility", "")
            merged.setdefault("form", "")
            c.execute("INSERT INTO creator_analytics_works(platform,id,published_at,payload,imported_at) VALUES (?,?,?,?,?) "
                      "ON CONFLICT(platform,id) DO UPDATE SET payload=excluded.payload,imported_at=excluded.imported_at",
                      (platform, identity, values["published_at"], encode(merged), stamp))
    return {"days": len(daily), "works": len(works)}


def total(series, field):
    values = [row.get(field) for row in series]
    return sum(values) if values and all(v is not None for v in values) else None


def relative(current, base):
    return (current - base) / base if current is not None and base is not None and base > 0 else None


def summary(series, works):
    last, first = series[-1], series[0]
    net = total(series, "net")
    base = first["followers"] - first["net"] if first.get("followers") is not None and first.get("net") is not None else None
    views = total(series, "views")
    recent, prior = total(series[-7:], "net"), total(series[-14:-7], "net")
    recent_views, prior_views = total(series[-7:], "views"), total(series[-14:-7], "views")
    peak_day = max((r for r in series if r.get("views") is not None), key=lambda r: r["views"], default=None)
    usable = [w for w in works if w.get("visibility") in {"", "公开"} and (w.get("views") or 0) > 0]
    completed = [w for w in usable if w.get("completion") is not None]
    account_completion = [r for r in series if (r.get("views") or 0) > 0 and r.get("completion") is not None]
    account_completion_coverage = all(r.get("views") is not None and (r["views"] == 0 or r.get("completion") is not None) for r in series)
    completion = (sum(r["views"] * r["completion"] for r in account_completion) / views
                  if views and account_completion_coverage else None)
    detail_completion = (sum(w["views"] * w["completion"] for w in completed) / sum(w["views"] for w in completed)
                         if completed else None)
    coverage = {k: sum(r.get(k) is not None for r in series) for k in DAILY_FIELDS}
    count = Counter(w["category"] for w in works)
    groups = []
    for category, n in sorted(count.items(), key=lambda item: (-item[1], item[0])):
        sample = [w for w in usable if w["category"] == category]
        rates = [w["completion"] for w in sample if w.get("completion") is not None]
        groups.append({"category": category, "count": n, "samples": len(sample),
                       "median_views": median(w["views"] for w in sample) if sample else None,
                       "median_completion": median(rates) if rates else None, "completion_samples": len(rates)})
    return {
        "followers": last.get("followers"), "opening_followers": base, "net": net,
        "growth": net / base if net is not None and base is not None and base > 0 else None,
        "net_recent": recent, "net_prior": prior, "net_week_change": relative(recent, prior),
        "views": views, "views_recent": recent_views, "views_prior": prior_views,
        "views_week_change": relative(recent_views, prior_views),
        "published": total(series, "published"), "coverage": coverage, "peak": peak_day,
        "completion": completion, "detail_completion": detail_completion, "completion_samples": len(completed),
        "top_work": max(usable, key=lambda w: w["views"], default=None), "groups": groups,
        "gained": total(series, "gained"), "lost": total(series, "lost"),
    }


def dashboard(store, ending=None):
    newest = store.one("SELECT MAX(day) AS day FROM creator_analytics_daily")["day"]
    newest_work = store.one("SELECT MAX(substr(published_at,1,10)) AS day FROM creator_analytics_works")["day"]
    default_end = newest or newest_work or (datetime.now(SHANGHAI).date() - timedelta(days=1)).isoformat()
    end = date.fromisoformat(ending or default_end)
    days = [(end - timedelta(days=29-i)).isoformat() for i in range(30)]
    records = store.rows("SELECT * FROM creator_analytics_daily WHERE day BETWEEN ? AND ? ORDER BY day", (days[0], days[-1]))
    work_rows = store.rows("SELECT * FROM creator_analytics_works WHERE published_at >= ? AND published_at <= ? ORDER BY published_at DESC",
                          (days[0], days[-1] + "T23:59:59+08:00"))
    out = []
    for key, label in PLATFORMS.items():
        by_day = {r["day"]: r for r in records if r["platform"] == key}
        series = [{"day": day, **json.loads(by_day[day]["payload"])} if day in by_day else {"day": day} for day in days]
        works = []
        for row in work_rows:
            if row["platform"] != key:
                continue
            work = json.loads(row["payload"])
            works.append({**work, "id": row["id"], "imported_at": row["imported_at"],
                          "category": row["category"] or classify(work["title"]), "manual": bool(row["category"])})
        out.append({"id": key, "label": label, "series": series, "works": works,
                    "updated_at": max([r["imported_at"] for r in by_day.values()] + [w["imported_at"] for w in works], default=None),
                    "summary": summary(series, works)})
    return {"start": days[0], "end": days[-1], "default_end": default_end, "platforms": out, "categories": TYPES}


class CategoryEdit(BaseModel):
    category: str


def router(store, require_auth):
    from .douyin_routes import computer_only
    route = APIRouter(prefix="/api/account-review", dependencies=[Depends(require_auth), Depends(computer_only)])

    @route.get("")
    def overview(end: date | None = None):
        return dashboard(store, end.isoformat() if end else None)

    @route.post("/{platform}/import")
    async def upload(platform: str, request: Request):
        binary = bytearray()
        async for chunk in request.stream():
            binary.extend(chunk)
            if len(binary) > LIMIT:
                raise HTTPException(413, "单个表格最多 8 MB")
        return await run_in_threadpool(import_export, store, platform, bytes(binary))

    @route.patch("/{platform}/works/{identity}")
    def edit(platform: str, identity: str, body: CategoryEdit):
        if body.category not in (*TYPES, ""):
            raise TaskError("invalid_input", "请选择已有类型")
        if not store.run("UPDATE creator_analytics_works SET category=? WHERE platform=? AND id=?",
                         (body.category or None, platform, identity)):
            raise TaskError("not_found", "这条作品已不存在")
        return {"ok": True}

    return route
