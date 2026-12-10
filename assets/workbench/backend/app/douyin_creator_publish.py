"""Local creator-center publishing drafts and expiring browser handoffs."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .db import encode, now
from .douyin_actions import MEDIA, check_file, duration, local_file
from .douyin_publish_media import Copy, generate_copy, make_covers
from .providers import TaskError

SCHEMA = """
CREATE TABLE IF NOT EXISTS creator_publish_accounts (
  handle TEXT PRIMARY KEY, name TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS creator_publish_drafts (
  id TEXT PRIMARY KEY, handle TEXT NOT NULL REFERENCES creator_publish_accounts(handle),
  video TEXT NOT NULL, copy TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS creator_publish_runs (
  id TEXT PRIMARY KEY, draft_id TEXT NOT NULL REFERENCES creator_publish_drafts(id),
  handle TEXT NOT NULL, fingerprint TEXT NOT NULL, copy TEXT NOT NULL,
  token_hash TEXT NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL,
  expires REAL NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS creator_publish_one_active
  ON creator_publish_runs(handle) WHERE state IN ('running','sending');
CREATE UNIQUE INDEX IF NOT EXISTS creator_publish_no_duplicate
  ON creator_publish_runs(handle,fingerprint) WHERE state IN ('running','sending','submitted','drafted','unknown');
"""
LIMIT = 4 * 1024**3
PART = 4 * 1024**2
TTL = 30 * 60


class Account(BaseModel):
    handle: str = Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")


class DraftInput(BaseModel):
    handle: str = Field(min_length=1, max_length=64)
    path: str = Field(min_length=1, max_length=1024)
    transcript: str = Field(default="", max_length=16000)


class Confirm(Copy):
    visibility: Literal["公开", "好友可见", "仅自己可见"]
    ai_label: bool = False
    mode: Literal["publish", "draft"] = "publish"


class Stage(BaseModel):
    state: Literal["running", "sending", "submitted", "drafted", "failed", "unknown"]
    message: str = Field(max_length=180)


def media_folder(store, identity):
    return store.root / "creator-publish" / identity


def get_draft(store, identity):
    row = store.one("SELECT * FROM creator_publish_drafts WHERE id=?", (identity,))
    if not row:
        raise TaskError("not_found", "未找到投稿预览", http_status=404)
    return {**row, "video": json.loads(row["video"]), "copy": json.loads(row["copy"])}


def expire(store):
    store.run(
        """UPDATE creator_publish_runs
           SET state=CASE WHEN state='sending' THEN 'unknown' ELSE 'failed' END,
               message=CASE WHEN state='sending' THEN '提交结果待核对，请先查看创作者中心作品列表'
                   ELSE '浏览器未完成上传，请检查投稿页后重试' END,
               updated_at=?
           WHERE expires<? AND state IN ('running','sending')""",
        (now(), time.time()),
    )


def register_routes(route: APIRouter, store, require_auth):
    @route.get("/creator")
    def dashboard(_=Depends(require_auth)):
        expire(store)
        accounts = store.rows("SELECT handle,name FROM creator_publish_accounts ORDER BY updated_at DESC")
        runs = store.rows(
            """SELECT r.id,r.handle,r.state,r.message,r.updated_at,
                      json_extract(r.copy,'$.title') title
               FROM creator_publish_runs r ORDER BY r.rowid DESC LIMIT 20"""
        )
        return {"accounts": accounts, "runs": runs}

    @route.post("/creator/accounts")
    def remember(body: Account, _=Depends(require_auth)):
        handle = body.handle.casefold()
        store.run(
            """INSERT INTO creator_publish_accounts VALUES (?,?,?)
               ON CONFLICT(handle) DO UPDATE SET name=excluded.name, updated_at=excluded.updated_at""",
            (handle, body.name.strip(), now()),
        )
        return {"handle": handle, "name": body.name.strip()}

    @route.post("/creator/drafts")
    def prepare(body: DraftInput, _=Depends(require_auth)):
        account = store.one("SELECT * FROM creator_publish_accounts WHERE handle=?", (body.handle,))
        if not account:
            raise TaskError("account_required", "请先识别并选择目标抖音账号")
        video = local_file(body.path, MEDIA, LIMIT)
        video["duration"] = duration(video["path"])
        if not video["duration"]:
            raise TaskError("invalid_input", "无法读取视频时长")
        copy, title = generate_copy(store, video, account, body.transcript.strip())
        identity = secrets.token_hex(16)
        make_covers(video["path"], media_folder(store, identity), title, min(0.7, video["duration"] / 3))
        store.run("INSERT INTO creator_publish_drafts VALUES (?,?,?,?,?)",
                  (identity, body.handle, encode(video), copy.model_dump_json(), now()))
        return {"id": identity, "handle": body.handle, "video": video, "copy": copy}

    @route.get("/creator/drafts/{identity}/{cover}")
    def cover_preview(identity: str, cover: Literal["landscape", "portrait"], _=Depends(require_auth)):
        draft = get_draft(store, identity)
        path = media_folder(store, draft["id"]) / f"{cover}.jpg"
        if not path.is_file():
            raise TaskError("not_found", "封面不存在，请重新生成", http_status=404)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @route.post("/creator/drafts/{identity}/confirm")
    def confirm(identity: str, body: Confirm, _=Depends(require_auth)):
        expire(store)
        draft = get_draft(store, identity)
        media = {key: value for key, value in draft["video"].items() if key != "duration"}
        check_file(media, MEDIA, LIMIT)
        key = secrets.token_urlsafe(32)
        run = secrets.token_hex(16)
        try:
            store.run(
                """INSERT INTO creator_publish_runs VALUES (?,?,?,?,?,?,'running',?,?,?)""",
                (run, draft["id"], draft["handle"], draft["video"]["sha256"], body.model_dump_json(),
                 hashlib.sha256(key.encode()).hexdigest(), "等待浏览器核对抖音账号",
                 time.time() + TTL, now()),
            )
        except sqlite3.IntegrityError as error:
            raise TaskError("duplicate", "账号正在投稿，或这份视频已有待核对／已提交的记录") from error
        return {"id": run, "token": key, "handle": draft["handle"]}

    def get_run(identity, authorization):
        expire(store)
        row = store.one("SELECT * FROM creator_publish_runs WHERE id=?", (identity,))
        key = authorization.removeprefix("Bearer ")
        if not row or len(key) > 64 or not secrets.compare_digest(
            row["token_hash"], hashlib.sha256(key.encode()).hexdigest()
        ):
            raise HTTPException(403, "投稿会话无效或已结束")
        return row

    @route.get("/creator/bridge/{identity}/plan")
    def plan(identity: str, authorization: str = Header(default="")):
        row = get_run(identity, authorization)
        if row["state"] != "running":
            raise HTTPException(409, "该投稿已结束")
        video = get_draft(store, row["draft_id"])["video"]
        folder = media_folder(store, row["draft_id"])
        return {"handle": row["handle"], "copy": json.loads(row["copy"]), "video": {
            "size": video["size"], "name": video["name"],
        }, "covers": {key: (folder / f"{key}.jpg").stat().st_size for key in ("landscape", "portrait")}}

    @route.get("/creator/bridge/{identity}/media/{kind}")
    def media(identity: str, kind: Literal["video", "landscape", "portrait"], offset: int = 0,
              authorization: str = Header(default="")):
        row = get_run(identity, authorization)
        if row["state"] != "running" or offset < 0:
            raise HTTPException(409, "投稿文件读取已结束")
        draft = get_draft(store, row["draft_id"])
        path = Path(draft["video"]["path"]) if kind == "video" else media_folder(store, draft["id"]) / f"{kind}.jpg"
        try:
            with path.open("rb") as file:
                stat = os.fstat(file.fileno())
                if kind == "video" and (stat.st_size != draft["video"]["size"]
                                        or stat.st_mtime_ns != draft["video"]["modified_ns"]):
                    raise OSError()
                file.seek(offset)
                content = file.read(PART)
                if not content:
                    raise OSError()
        except OSError as error:
            raise HTTPException(409, "成片或封面已更改，需重新生成预览") from error
        return Response(content, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})

    @route.post("/creator/bridge/{identity}/stage")
    def stage(identity: str, body: Stage, authorization: str = Header(default="")):
        row = get_run(identity, authorization)
        transitions = {"running": {"running", "sending", "failed"}, "sending": {"submitted", "drafted", "unknown"}}
        if body.state not in transitions.get(row["state"], ()):
            raise HTTPException(409, "投稿状态已更新")
        changed = store.run(
            "UPDATE creator_publish_runs SET state=?,message=?,updated_at=? WHERE id=? AND state=?",
            (body.state, body.message, now(), identity, row["state"]),
        )
        if not changed:
            raise HTTPException(409, "投稿状态已更新")
        return {"ok": True}
