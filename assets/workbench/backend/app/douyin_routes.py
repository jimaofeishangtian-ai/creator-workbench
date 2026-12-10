"""Authenticated workbench routes for the Douyin CLI."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .douyin_actions import action_history, check_post, execute_action, prepare_action, preview_file
from .douyin_cli import DouyinCLI, video_id
from .douyin_comments import read_comments
from .douyin_store import (
    CATEGORIES,
    digest,
    link_work,
    import_comments,
    put_batch,
    question_library,
    read_batch,
    remember_comments,
    save_idea,
    save_search_hit,
    save_topic,
    saved_works,
    select_work,
    search_comparison,
    topic_suggestions,
    upsert_works,
)
from .providers import TaskError
from .reference_compare import comparison_ids


class SearchBody(BaseModel):
    keyword: str = Field(min_length=1, max_length=100)
    days: Literal[0, 1, 7, 180] = 7
    sort: Literal[0, 1, 2] = 1


class TopicBody(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=3)
    use_tikhub: bool = False


class PastedCommentsBody(BaseModel):
    work_id: str = Field(min_length=6, max_length=19)
    text: str = Field(min_length=1, max_length=30060)


class ComparisonBody(BaseModel):
    ids: list[str] = Field(min_length=2, max_length=5)
    fetch_missing: bool = True
    use_ai: bool = False
    use_tikhub: bool = False


class WorkBody(BaseModel):
    project_id: str | None = Field(default=None, max_length=64)
    category: str = Field(default="", max_length=40)


class PostBody(BaseModel):
    video_path: str = Field(min_length=1, max_length=1024)
    cover_path: str = Field(default="", max_length=1024)
    caption: str = Field(min_length=1, max_length=1000)
    visibility: Literal["self", "friends", "public"] = "self"
    project_id: str | None = Field(default=None, max_length=64)
    ai_label: bool = False


class ReplyBody(BaseModel):
    batch_id: str = Field(min_length=32, max_length=32)
    comment_id: str = Field(min_length=6, max_length=19)
    text: str = Field(min_length=1, max_length=500)


class ProfileBody(BaseModel):
    profile: str = Field(min_length=1, max_length=2000)


class SceneBody(BaseModel):
    scene: Literal["format", "comment", "im_doppe_single_chat"]
    mode: Literal["official", "custom", "close"]


class DeployBody(BaseModel):
    package_path: str = Field(min_length=1, max_length=1024)


class AgreementBody(BaseModel):
    prior_id: str = Field(min_length=32, max_length=32)


class ConfirmBody(BaseModel):
    accepted: Literal[True]
    duplicate_confirmed: bool = False


class SaveTopicBody(BaseModel):
    create_project: bool = False


def computer_only(request: Request):
    expected = {"localhost", "127.0.0.1", "::1", "testserver"}
    client = request.client.host if request.client else None
    if (request.url.hostname not in expected or client not in expected | {"testclient"}
            or getattr(request.state, "public_phone", False)):
        raise HTTPException(403, "请在电脑本机打开抖音工作台。")


def router(store, require_auth, engine):
    def session_key(session=Depends(require_auth)):
        return digest(session["csrf"])

    route = APIRouter(prefix="/api/douyin", dependencies=[Depends(computer_only), Depends(require_auth)])
    cli = DouyinCLI()

    def account_key():
        account = cli.account()
        return digest(account.pop("key")), account

    @route.get("/status")
    def status():
        return cli.status()

    @route.get("/works")
    def works():
        key, account = account_key()
        return {"account": account, "items": saved_works(store, key), "categories": CATEGORIES}

    @route.post("/works/sync")
    def sync_works():
        key, account = account_key()
        items = upsert_works(store, key, cli.works(10))
        return {"account": account, "items": items, "categories": CATEGORIES}

    @route.patch("/works/{identity}")
    def save_work(identity: str, body: WorkBody):
        key, _ = account_key()
        link_work(store, key, identity, body.project_id, body.category)
        return {"ok": True}

    def comment_batch(identity, *, use_tikhub=False):
        key, _ = account_key()
        work = select_work(store, key, identity)
        content = read_comments(store, cli, identity, use_tikhub=use_tikhub)
        remember_comments(store, key, work, content["items"])
        batch_id = put_batch(store, "comments", {"work_id": identity, "key": key, "items": content["items"]})
        return {**content, "batch_id": batch_id, "work": work}

    @route.get("/works/{identity}/comments")
    def comments(identity: str):
        return comment_batch(identity)

    @route.post("/works/{identity}/comments")
    def public_comments(identity: str):
        return comment_batch(identity, use_tikhub=True)

    @route.post("/topics")
    def topics(body: TopicBody):
        key, _ = account_key()
        comment_groups, failures = [], []
        for identity in dict.fromkeys(body.ids):
            work = select_work(store, key, identity)
            try:
                items = read_comments(store, cli, identity, use_tikhub=body.use_tikhub)["items"]
                remember_comments(store, key, work, items)
                comment_groups.append((work, items))
            except TaskError as exc:
                failures.append({"id": identity, "title": work["title"], "message": exc.message})
        items, count = topic_suggestions(comment_groups)
        return {"items": items, "scanned": count, "work_count": len(comment_groups), "failed": failures,
                "batch_id": put_batch(store, "topics", {"items": items})}

    @route.post("/pasted-comments")
    def pasted_comments(body: PastedCommentsBody):
        key, _ = account_key()
        work = select_work(store, key, body.work_id)
        comments = import_comments(store, key, work, body.text)
        items, count = topic_suggestions([(work, comments)])
        return {"items": items, "scanned": count, "work_count": 1, "failed": [], "source": "手动录入",
                "batch_id": put_batch(store, "topics", {"items": items})}

    @route.post("/topics/{batch_id}/{identity}")
    def stage_topic(batch_id: str, identity: str, body: SaveTopicBody):
        return save_topic(store, batch_id, identity, create=body.create_project)

    @route.get("/questions")
    def questions():
        key, _ = account_key()
        return question_library(store, key)

    @route.post("/questions/{identity}")
    def stage_question(identity: str, body: SaveTopicBody):
        key, _ = account_key()
        idea = next((item for item in question_library(store, key)["items"] if item["id"] == identity), None)
        if idea is None:
            raise TaskError("not_found", "这条问题已不在当前问题库，请重新打开。")
        return save_idea(store, idea, create=body.create_project, namespace=key[:12] + "-")

    @route.get("/comparisons")
    def comparisons():
        rows = store.rows(
            "SELECT id,status,payload,updated_at FROM jobs WHERE kind='reference_compare' "
            "AND status IN ('queued','running','succeeded') ORDER BY created_at DESC LIMIT 12"
        )
        return [{"id": r["id"], "status": r["status"], "updated_at": r["updated_at"],
                 "size": len(json.loads(r["payload"])["ids"])} for r in rows]

    @route.post("/comparisons")
    def start_comparison(body: ComparisonBody):
        ids = comparison_ids(store, body.ids)
        args = {"ids": ids, "fetch_missing": body.fetch_missing, "use_ai": body.use_ai, "use_tikhub": body.use_tikhub}
        key = digest(json.dumps([sorted(ids), body.fetch_missing, body.use_ai, body.use_tikhub]))
        return {"id": engine.enqueue("reference_compare", args, dedup_key="reference_compare:" + key)}

    @route.post("/comparisons/{job_id}/{idea_id}")
    def stage_comparison(job_id: str, idea_id: str, body: SaveTopicBody):
        row = store.one("SELECT result FROM jobs WHERE id=? AND kind='reference_compare' AND status='succeeded'", (job_id,))
        report = json.loads(row["result"]) if row else {}
        ideas = report.get("ideas", []) + (report.get("ai") or {}).get("angles", [])
        idea = next((item for item in ideas if item["id"] == idea_id), None)
        if idea is None:
            raise TaskError("not_found", "这条对照选题已不存在。")
        return save_idea(store, idea, create=body.create_project, source="reference_compare", namespace="compare-")

    @route.post("/search")
    def search(body: SearchBody):
        keyword = body.keyword.strip()
        if not keyword:
            raise TaskError("invalid_input", "请输入要找的选题关键词。")
        result = cli.search(keyword, body.sort, body.days)
        result["batch_id"] = put_batch(store, "search", {"keyword": keyword, "items": result["items"]})
        result["comparison"] = search_comparison(store, keyword, result["items"], body.days)
        return result

    @route.post("/search/{batch_id}/{identity}")
    def stage_search(batch_id: str, identity: str):
        return save_search_hit(store, batch_id, identity)

    @route.get("/avatar")
    def avatar():
        return cli.avatar()

    @route.get("/avatar/template")
    def avatar_template():
        return cli.avatar_template()

    @route.get("/avatar/deployment")
    def deployment():
        return cli.deployment()

    @route.get("/actions")
    def actions():
        return action_history(store)

    @route.post("/actions/publish")
    def prepare_publish(body: PostBody, session=Depends(session_key)):
        return prepare_action(store, cli, session, "publish", body.model_dump())

    @route.post("/actions/reply")
    def prepare_reply(body: ReplyBody, session=Depends(session_key)):
        batch = read_batch(store, "comments", body.batch_id)
        key, _ = account_key()
        selected = next((r for r in batch["items"] if r["id"] == video_id(body.comment_id)), None)
        if batch["key"] != key or selected is None:
            raise TaskError("not_found", "请重新读取当前抖音账号的原评论。")
        return prepare_action(store, cli, session, "reply", {
            "video_id": batch["work_id"], "comment_id": selected["id"],
            "comment": selected["text"], "text": body.text,
        })

    @route.post("/actions/avatar-create")
    def prepare_avatar_create(body: ProfileBody, session=Depends(session_key)):
        return prepare_action(store, cli, session, "avatar_create", body.model_dump())

    @route.post("/actions/avatar-profile")
    def prepare_avatar_profile(body: ProfileBody, session=Depends(session_key)):
        return prepare_action(store, cli, session, "avatar_profile", body.model_dump())

    @route.post("/actions/avatar-scene")
    def prepare_avatar_scene(body: SceneBody, session=Depends(session_key)):
        return prepare_action(store, cli, session, "avatar_scene", body.model_dump())

    @route.post("/actions/avatar-deploy")
    def prepare_avatar_deploy(body: DeployBody, session=Depends(session_key)):
        return prepare_action(store, cli, session, "avatar_deploy", body.model_dump())

    @route.post("/actions/avatar-agreement")
    def prepare_avatar_agreement(body: AgreementBody, session=Depends(session_key)):
        return prepare_action(store, cli, session, "avatar_agreement", body.model_dump())

    @route.get("/actions/{identity}/file/{media}")
    def get_preview_file(identity: str, media: Literal["cover", "video"], session=Depends(session_key)):
        return FileResponse(preview_file(store, identity, session, media))

    @route.post("/actions/{identity}/confirm")
    def confirm(identity: str, body: ConfirmBody, session=Depends(session_key)):
        return execute_action(store, cli, identity, session, body.duplicate_confirmed)

    @route.post("/actions/{identity}/check")
    def check(identity: str):
        return check_post(store, cli, identity)

    from .douyin_creator_publish import register_routes

    # The file bridge uses a short-lived capability instead of a browser session cookie.
    creator = APIRouter(dependencies=[Depends(computer_only)])
    register_routes(creator, store, require_auth)
    public = APIRouter()
    public.include_router(creator, prefix="/api/douyin")
    public.include_router(route)
    return public

