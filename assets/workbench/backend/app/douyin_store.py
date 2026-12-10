"""Local workbench storage and topic selection for the Douyin integration."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import services
from .db import encode, now
from .douyin_cli import video_id
from .providers import TaskError


SCHEMA = """
CREATE TABLE IF NOT EXISTS douyin_own_works (
    account_key TEXT NOT NULL, video_id TEXT NOT NULL, payload TEXT NOT NULL,
    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL, category TEXT NOT NULL DEFAULT '',
    sampled_at TEXT NOT NULL, PRIMARY KEY(account_key,video_id)
);
CREATE TABLE IF NOT EXISTS douyin_batches (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS douyin_actions (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, account_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
    session_key TEXT NOT NULL, state TEXT NOT NULL, stage TEXT NOT NULL, plan TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS douyin_actions_duplicate ON douyin_actions(account_key,kind,fingerprint,state);
CREATE TABLE IF NOT EXISTS douyin_question_samples (
    account_key TEXT NOT NULL, video_id TEXT NOT NULL, comment_id TEXT NOT NULL,
    text TEXT NOT NULL, likes INTEGER, sampled_at TEXT NOT NULL,
    PRIMARY KEY(account_key,video_id,comment_id),
    FOREIGN KEY(account_key,video_id) REFERENCES douyin_own_works(account_key,video_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS douyin_reference_samples (
    video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, payload TEXT NOT NULL, sampled_at TEXT NOT NULL,
    PRIMARY KEY(video_id,kind)
);
"""

CATEGORIES = ("工具教程", "工作流实战", "案例复盘", "AI 动态", "其他")
TOOL = re.compile(r"claude\s*code|codex|chatgpt|剪映|deepseek|comfyui|remotion|obsidian|gemini|sora|可灵|即梦|飞书", re.I)
QUESTIONS = [
    ("安装配置", re.compile(r"怎么装|如何装|打不开|装不上|怎么配|配置|报错|登录|连不上|安装|环境")),
    ("价格用量", re.compile(r"收费|免费|多少钱|价格|额度|套餐|订阅|限额|贵不贵")),
    ("案例演示", re.compile(r"案例|演示|效果|实测|能不能.*做|想看|复现|从头")),
    ("工具选择", re.compile(r"哪个好|哪个好用|怎么选|如何选|哪个好些|区别|对比|替代|推荐哪个")),
    ("流程步骤", re.compile(r"怎么剪|怎么用|步骤|工作流|教程|操作|提示词|怎么做|如何做|怎么接")),
]
QUESTION_MARKERS = re.compile(r"[?？]|请问|求.{0,8}(教程|方法)|能否|可否|为什[么麽]|怎么|如何|能不能|可以.{0,15}吗|有没有|吗[呀啊呢]?$|想看|报错")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def upsert_works(store, account_key, rows):
    sampled_at = now()
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO douyin_own_works(account_key,video_id,payload,sampled_at) VALUES(?,?,?,?) "
            "ON CONFLICT(account_key,video_id) DO UPDATE SET payload=excluded.payload,sampled_at=excluded.sampled_at",
            [(account_key, row["id"], encode(row), sampled_at) for row in rows],
        )
    return saved_works(store, account_key)


def saved_works(store, account_key):
    rows = store.rows(
        "SELECT w.*,p.title AS project_title FROM douyin_own_works w LEFT JOIN projects p ON p.id=w.project_id "
        "WHERE account_key=? ORDER BY json_extract(payload,'$.published_at') DESC, video_id DESC LIMIT 120",
        (account_key,),
    )
    return [{**json.loads(r["payload"]), "project_id": r["project_id"], "project_title": r["project_title"],
             "category": r["category"], "sampled_at": r["sampled_at"]} for r in rows]


def select_work(store, key, identity):
    row = store.one("SELECT payload FROM douyin_own_works WHERE account_key=? AND video_id=?", (key, video_id(identity)))
    if not row:
        raise TaskError("not_found", "请先读取这条本账号作品。")
    return json.loads(row["payload"])


def link_work(store, key, identity, project, category):
    select_work(store, key, identity)
    if category and category not in CATEGORIES:
        raise TaskError("invalid_input", "请选择工作台提供的内容分类。")
    try:
        store.run("UPDATE douyin_own_works SET project_id=?,category=? WHERE account_key=? AND video_id=?",
                  (project or None, category, key, identity))
    except sqlite3.IntegrityError as exc:
        raise TaskError("not_found", "创作项目不存在。") from exc


def put_batch(store, kind, value):
    identity = uuid.uuid4().hex
    with store.connect() as conn:
        conn.execute("DELETE FROM douyin_batches WHERE expires_at<?", (time.time(),))
        conn.execute("INSERT INTO douyin_batches VALUES(?,?,?,?)",
                     (identity, kind, encode(value), time.time() + 86400))
    return identity


def read_batch(store, kind, identity):
    row = store.one("SELECT payload FROM douyin_batches WHERE kind=? AND id=? AND expires_at>?",
                    (kind, identity, time.time()))
    if not row:
        raise TaskError("not_found", "这批结果已过期，请重新查询。")
    return json.loads(row["payload"])


def topic_suggestions(comment_groups, *, library=False):
    """Count distinct comments in the selected sample and retain verifiable source quotes."""
    groups = defaultdict(list)
    observed = set()
    for work, items in comment_groups:
        for row in items:
            if row["id"] in observed:
                continue
            observed.add(row["id"])
            question = " ".join(row["text"].split()).strip()
            if not 5 <= len(question) <= 400 or not QUESTION_MARKERS.search(question):
                continue
            normalized = unicodedata.normalize("NFKC", question).casefold()
            category = next((name for name, pattern in QUESTIONS if pattern.search(normalized)), "")
            tool = TOOL.search(normalized)
            if not tool:
                tool = TOOL.search(work["title"].casefold())
            subject = (tool.group().replace(" ", "").casefold() if tool else work["id"])
            exact = re.sub(r"[\W_]+", "", normalized)
            if library:
                # Group matching questions across works. Broad themes alone can conflate distinct requests.
                stem = re.sub(r"^(?:请问|想问一下|问一下|求问|博主你好)[\s，,:：]*", "", normalized)
                stem = re.sub(r"如何|怎样|咋", "怎么", stem)
                stem = re.sub(r"[吗呢呀啊][?？！。]*$", "", stem)
                key = ("原问题", re.sub(r"[\W_]+", "", stem))
            else:
                key = (category, subject) if category else ("原问题", exact)
            groups[key].append({"id": row["id"], "question": question, "work_id": work["id"],
                                "work_title": work["title"], "work_url": work["url"], "likes": row["likes"],
                                "sampled_at": row.get("sampled_at"), "replied": row.get("replied", False),
                                "source": "手动录入" if row["id"].startswith("pasted-") else None})
    suggestions = []
    ordered = sorted(groups.items(), key=lambda pair: (len(pair[1]), max(r["likes"] or 0 for r in pair[1])),
                     reverse=True)
    if library:
        ordered.sort(key=lambda pair: (len({r["work_id"] for r in pair[1]}), len(pair[1])), reverse=True)
    for (category, subject), records in ordered[:(80 if library else 3)]:
        records.sort(key=lambda r: (-(r["likes"] or 0), r["id"]))
        per_work = {}
        for record in records:
            per_work.setdefault(record["work_id"], []).append(record)
        evidence = records[:3]
        if library:
            first = {group[0]["id"] for group in per_work.values()}
            evidence = ([r for r in records if r["id"] in first] + [r for r in records if r["id"] not in first])[:8]
        question = records[0]["question"].strip(" \t？?。")
        display_category = next((name for name, pattern in QUESTIONS if pattern.search(question)), category) if library else category
        if not question:
            continue
        suggestions.append({
            "id": digest(encode([category, subject]) if library else "|".join(sorted(r["id"] for r in records)))[:24],
            "title": question[:80], "category": display_category, "count": len(records),
            "hook": f"有人问「{question[:64]}」。我用一个实际例子给你演示。",
            "evidence": evidence,
            "works": [{"id": group[0]["work_id"], "title": group[0]["work_title"], "url": group[0]["work_url"],
                       "count": len(group), "replied": sum(r["replied"] for r in group)}
                      for group in per_work.values()] if library else [],
            "replied_count": sum(r["replied"] for r in records),
        })
    return suggestions, len(observed)


def remember_comments(store, account_key, work, items):
    stamp = now()
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO douyin_question_samples VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(account_key,video_id,comment_id) DO UPDATE SET "
            "text=excluded.text,likes=excluded.likes,sampled_at=excluded.sampled_at",
            [(account_key, work["id"], row["id"], row["text"], row.get("likes"), stamp) for row in items],
        )


def comment_text_key(text):
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def import_comments(store, account_key, work, text):
    by_text = {}
    for line in text.splitlines():
        line = line.strip()
        if line:
            if len(line) > 500:
                raise TaskError("invalid_input", "每条评论最多 500 字，请精简后再导入。")
            by_text.setdefault(comment_text_key(line), line)
    if not 1 <= len(by_text) <= 60:
        raise TaskError("invalid_input", "请粘贴 1 至 60 条评论，每行一条。")
    items = [{"id": "pasted-" + digest(work["id"] + ":" + normalized)[:24], "text": line, "likes": None}
             for normalized, line in by_text.items()]
    remember_comments(store, account_key, work, items)
    return items


def question_library(store, account_key):
    rows = store.rows(
        "SELECT q.*,json_extract(w.payload,'$.title') AS title,json_extract(w.payload,'$.url') AS url "
        "FROM douyin_question_samples q JOIN douyin_own_works w USING(account_key,video_id) "
        "WHERE q.account_key=? ORDER BY q.sampled_at DESC,q.comment_id", (account_key,),
    )
    replies = {(r["video_id"], r["comment_id"]) for r in store.rows(
        "SELECT json_extract(plan,'$.video_id') AS video_id,json_extract(plan,'$.comment_id') AS comment_id "
        "FROM douyin_actions WHERE account_key=? AND kind='reply' AND state IN ('submitted','succeeded')",
        (account_key,),
    )}
    live_text = {(r["video_id"], comment_text_key(r["text"])) for r in rows if not r["comment_id"].startswith("pasted-")}
    grouped = {}
    for row in rows:
        work_id = row["video_id"]
        if row["comment_id"].startswith("pasted-") and (work_id, comment_text_key(row["text"])) in live_text:
            continue
        group = grouped.setdefault(work_id, ({"id": work_id, "title": row["title"], "url": row["url"]}, []))
        group[1].append({"id": row["comment_id"], "text": row["text"], "likes": row["likes"],
                         "sampled_at": row["sampled_at"], "replied": (work_id, row["comment_id"]) in replies})
    items, scanned = topic_suggestions(grouped.values(), library=True)
    return {"items": items, "scanned": scanned, "work_count": len(grouped),
            "latest_sampled_at": rows[0]["sampled_at"] if rows else None}


def search_comparison(store, keyword, rows, days):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat() if days else ""
    previous = store.rows(
        "SELECT v.id,s.observed_at FROM sources s JOIN videos v ON v.id=s.video_id "
        "WHERE s.kind='search' AND s.source_key=? AND (?='' OR v.published_at>=?) "
        "ORDER BY s.observed_at DESC LIMIT 150",
        (keyword, cutoff, cutoff),
    )
    overlap = {row["id"] for row in previous} & {row["id"] for row in rows}
    return {"local_count": len(previous), "overlap_count": len(overlap),
            "last_observed_at": previous[0]["observed_at"] if previous else None}


def save_search_hit(store, batch_id, identity):
    batch = read_batch(store, "search", batch_id)
    hit = next((r for r in batch["items"] if r["id"] == video_id(identity)), None)
    if hit is None:
        raise TaskError("not_found", "这条作品不在本次搜索结果中。")
    item = {k: v for k, v in hit.items() if k != "reference_text"}
    # Existing material and authoritative metrics keep their previous source and timestamp.
    if not store.one("SELECT id FROM videos WHERE id=?", (identity,)):
        try:
            services.ingest(store, item, "douyin_cli", batch["keyword"], touch_source=False)
        except sqlite3.IntegrityError:
            if not store.one("SELECT id FROM videos WHERE id=?", (identity,)):
                raise
    stamp = now()
    with store.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO sources VALUES (?,'douyin_cli',?,?)", (identity, batch["keyword"], stamp))
        save_candidate(conn, identity, stamp)
    return {"id": identity}


def save_candidate(conn, identity, stamp):
    changed = conn.execute(
        "UPDATE videos SET state='备选' WHERE id=? AND state NOT IN ('备选','已选题','已用过','已归档')", (identity,)
    )
    if changed.rowcount:
        conn.execute(
            "INSERT INTO candidate_saves VALUES (?,?) ON CONFLICT(video_id) DO UPDATE SET saved_at=excluded.saved_at",
            (identity, stamp),
        )


def save_topic(store, batch_id, identity, *, create=False):
    batch = read_batch(store, "topics", batch_id)
    idea = next((r for r in batch["items"] if r["id"] == identity), None)
    if not idea:
        raise TaskError("not_found", "这条评论选题已不存在。")
    return save_idea(store, idea, create=create)


def save_idea(store, idea, *, create=False, source="douyin_comments", namespace=""):
    local_id = "idea-" + namespace + idea["id"]
    rows = idea["evidence"]
    evidence = "\n".join(f"- 「{row['question']}」｜{row['work_title']}｜{row['work_url']}"
                         for row in rows)
    scope = f"评论证据 {idea['count']} 条。"
    if idea.get("works"):
        scope += f" 覆盖 {len(idea['works'])} 条作品。"
    note = "\n\n".join(part for part in (scope, idea.get("hook"), evidence) if part)
    context = f"选题：{idea['title']}\n\n{note}"
    source_label = "多条视频对照" if source == "reference_compare" else "抖音评论选题"
    stamp = now()
    with store.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO videos (id,title,url,author,discovered_at,notes,category,is_ai,content_tracks,media_kind) "
            "VALUES (?,?,?,?,?,?,?,1,?,'image')",
            (local_id, idea["title"], rows[0]["work_url"], source_label, stamp,
             note, "AI教程", encode(["AI教程"])),
        )
        conn.execute("INSERT OR IGNORE INTO sources VALUES (?,?,?,?)", (local_id, source, "", stamp))
        conn.execute(
            "INSERT OR IGNORE INTO transcripts(video_id,text,source,content_hash,updated_at) VALUES(?,?,?,?,?)",
            (local_id, context, source_label, digest(context), stamp),
        )
        save_candidate(conn, local_id, stamp)
    project_id = None
    if create:
        existing = store.one("SELECT id FROM projects WHERE video_id=? AND creation_mode='tutorial' ORDER BY updated_at DESC LIMIT 1",
                             (local_id,))
        project_id = existing["id"] if existing else services.create_project(store, local_id, "tutorial", idea["title"])
    return {"id": local_id, "project_id": project_id}

