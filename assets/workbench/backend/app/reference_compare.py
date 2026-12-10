"""Compare a small, explicit sample of locally selected videos."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from .db import encode, now
from .douyin_cli import DouyinCLI, video_id
from .douyin_comments import read_comments
from .douyin_store import QUESTION_MARKERS, digest, topic_suggestions
from .providers import DeepSeek, TaskError
from .task_context import check_cancelled

PAGE_SIZE = 30
REFERENCE_TTL = timedelta(days=3)
MENTION = re.compile(r"@[^@\s，。！？：,;；、“”<>]{1,40}")
CONTACT = re.compile(r"https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)")


def comparison_ids(store, values):
    ids = list(dict.fromkeys(video_id(value) for value in values))
    if not 2 <= len(ids) <= 5:
        raise TaskError("invalid_input", "请选择 2 至 5 条不同的抖音视频。")
    for identity in ids:
        if not store.one("SELECT 1 FROM videos WHERE id=? AND media_kind!='image'", (identity,)):
            raise TaskError("not_found", "有一条素材已经移除，或不是视频。请重新选择。")
    return ids


def reference_sample(store, identity, kind, load, errors):
    saved = store.one(
        "SELECT payload,sampled_at FROM douyin_reference_samples WHERE video_id=? AND kind=?", (identity, kind),
    )
    if saved and (
        load is None or datetime.now(timezone.utc) - datetime.fromisoformat(saved["sampled_at"]) < REFERENCE_TTL
    ):
        return json.loads(saved["payload"]), saved["sampled_at"]
    if load:
        check_cancelled()
        try:
            value = load()
        except TaskError as exc:
            if exc.code == "cancelled":
                raise
            label = "文稿" if kind == "text" else "评论"
            errors.append(f"{label}补取失败：{exc.message}" + (" 使用上次样本。" if saved else ""))
        else:
            stamp = now()
            store.run(
                "INSERT INTO douyin_reference_samples VALUES (?,?,?,?) ON CONFLICT(video_id,kind) "
                "DO UPDATE SET payload=excluded.payload,sampled_at=excluded.sampled_at",
                (identity, kind, encode(value), stamp),
            )
            return value, stamp
    return (json.loads(saved["payload"]), saved["sampled_at"]) if saved else (None, None)


def compact_text(text, limit):
    return " ".join(text.split())[:limit]


def for_model(text):
    return MENTION.sub("【提及已隐藏】", CONTACT.sub("【联系信息已隐藏】", text))


def summarize(store, videos, evidence):
    samples = [{
        "number": row["number"], "title": for_model(row["title"]), "opening": for_model(row["opening"]),
        "transcript_excerpt": for_model(row["transcript"]), "available_text": row["text_source"],
        "comments": [{"ref": ref, "text": for_model(evidence[ref]["question"])} for ref in row["comment_refs"]],
    } for row in videos]
    response = DeepSeek(store).json(
        "reference_compare", {"samples": samples},
        '对照选中的抖音作品。输出 {"videos":[{"number":1,"hook":"开头的表达方法",'
        '"structure":"从文稿片段能确定的结构"}],"shared":[{"text":"重复出现的角度","numbers":[1,2]}],'
        '"angles":[{"title":"可以拍的选题","reason":"为何值得验证","refs":["1-1"]}]}。'
        '按提供编号，不编造引用。没有文稿就省略该视频的拆解。共同角度至少有两条作品支撑。'
        '选题需引用给定的评论编号，只写在当前样本中观察到的线索，不声称全站都缺少这个角度。'
        '文字是片段，禁止声称看过画面、听过音轨或推断出真实完播率。每项简洁，最多5条选题。',
        3200,
    )
    numbers = {row["number"] for row in videos}
    text_numbers = {row["number"] for row in videos if row["transcript"]}
    result = {"videos": {}, "shared": [], "angles": []}
    if not isinstance(response, dict):
        raise TaskError("invalid_response", "AI 未返回可用的对照结果。")
    for row in object_rows(response.get("videos")):
        n = row.get("number")
        if type(n) is int and n in text_numbers:
            result["videos"][n] = {key: field(row, key, 360) for key in ("hook", "structure")}
    for row in object_rows(response.get("shared")):
        listed = row.get("numbers")
        refs = sorted({n for n in listed if type(n) is int and n in numbers}) if isinstance(listed, list) else []
        if len(refs) >= 2 and field(row, "text", 240):
            result["shared"].append({"text": field(row, "text", 240), "numbers": refs})
    seen = set()
    for row in object_rows(response.get("angles")):
        listed = row.get("refs")
        refs = sorted({ref for ref in listed if isinstance(ref, str) and ref in evidence}) if isinstance(listed, list) else []
        title = field(row, "title", 100)
        if not refs or not title or title in seen:
            continue
        seen.add(title)
        result["angles"].append({
            "id": digest(encode([title, *(evidence[ref]["id"] for ref in refs)]))[:24],
            "title": title, "hook": field(row, "reason", 360), "count": len(refs),
            "evidence": [evidence[ref] for ref in refs[:8]], "source": "AI 归纳",
        })
    if not any(result.values()):
        raise TaskError("invalid_response", "AI 未返回可核对的对照结果。")
    return result


def object_rows(value):
    return [row for row in value[:8] if isinstance(row, dict)] if isinstance(value, list) else []


def field(value, key, limit):
    return compact_text(value[key], limit) if isinstance(value.get(key), str) else ""


def run_comparison(store, values, fetch_missing, use_ai, progress, *, use_tikhub=False):
    ids = comparison_ids(store, values)
    cli = DouyinCLI() if fetch_missing else None
    videos, comment_groups, evidence = [], [], {}
    for index, identity in enumerate(ids, 1):
        progress(5 + 65 * (index - 1) // len(ids), f"整理第 {index}/{len(ids)} 条作品")
        video = store.one(
            "SELECT id,title,author,url,likes,comments,metrics_at FROM videos WHERE id=?", (identity,),
        )
        issues = []
        transcript = store.one("SELECT text,source,updated_at FROM transcripts WHERE video_id=?", (identity,))
        source = transcript["source"] if transcript else ""
        text = transcript["text"].strip() if transcript else ""
        if not text:
            text, _ = reference_sample(store, identity, "text", (lambda: cli.video_text(identity)) if cli else None, issues)
            source = "抖音开放 CLI 文稿" if text else ""
        load_comments = None
        if cli or use_tikhub:
            load_comments = lambda: fetch_comments(store, cli, identity, use_tikhub=use_tikhub)
        comments, sampled_at = reference_sample(store, identity, "comments", load_comments, issues)
        rows = (comments or {}).get("items", [])
        comment_groups.append((video, rows))
        rows = sorted(rows, key=lambda row: (not bool(QUESTION_MARKERS.search(row["text"])), -(row["likes"] or 0)))
        refs = []
        for comment in rows[:6]:
            ref = f"{index}-{len(refs)+1}"
            refs.append(ref)
            evidence[ref] = {"id": comment["id"], "question": comment["text"], "work_id": identity,
                             "work_title": video["title"], "work_url": video["url"], "likes": comment["likes"]}
        videos.append({
            **video, "number": index, "opening": compact_text(text or "", 240), "text_source": source,
            "transcript": compact_text(text or "", 2600), "comment_refs": refs, "comment_count": len(rows),
            "comment_sampled_at": sampled_at, "comment_source": (comments or {}).get("source"), "issues": issues,
        })
    ideas, scanned = topic_suggestions(comment_groups, library=True)
    ideas = [{**idea, "source": "评论样本"} for idea in ideas[:8]]
    ai, ai_issue = None, None
    if use_ai:
        progress(82, "根据已有文稿和评论生成 AI 对照")
        try:
            ai = summarize(store, videos, evidence) if evidence or any(video["transcript"] for video in videos) else None
            if ai is None:
                ai_issue = "需要至少一条文稿或评论样本才能生成 AI 对照。"
        except TaskError as exc:
            if exc.code == "cancelled":
                raise
            ai_issue = exc.message
    for row in videos:
        del row["transcript"]
    return {"videos": videos, "evidence": evidence, "sample_count": scanned, "ideas": ideas, "ai": ai,
            "ai_issue": ai_issue, "created_at": now()}


def fetch_comments(store, cli, identity, *, use_tikhub):
    page = read_comments(store, cli, identity, use_tikhub=use_tikhub)
    unique = {}
    for row in page["items"][:PAGE_SIZE]:
        unique.setdefault(row["id"], {key: row[key] for key in ("id", "text", "likes")})
    return {"items": list(unique.values()), "source": page["source"]}

