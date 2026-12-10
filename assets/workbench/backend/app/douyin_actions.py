"""Preview and execute explicit Douyin writes. Preserve receipts for uncertain outcomes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from .db import encode, now
from .douyin_cli import DouyinError, SCENES, find_field, https_link, mapping, payload, video_id
from .douyin_store import digest, select_work
from .providers import TaskError


MEDIA = {".mp4", ".mov", ".webm", ".m4v"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp"}
ACTION_NAMES = {
    "publish": "投稿", "reply": "回复评论", "avatar_create": "创建分身",
    "avatar_profile": "更新分身人设", "avatar_scene": "修改分身场景",
    "avatar_deploy": "提交自建分身代码", "avatar_agreement": "同意分身创建协议",
}
WRITE_FAILURES = {"AUTH_REQUIRED", "AUTH_REFRESH_FAILED", "SCOPE_INSUFFICIENT",
                  "API_ERROR", "INVALID_ARGUMENT", "INVALID_INPUT", "PERMISSION_DENIED", "douyin_unavailable"}


def local_file(value, extensions, limit):
    path = Path(str(value or "").strip().strip('"'))
    if (not path.is_absolute() or path.drive.startswith("\\\\") or path.suffix.lower() not in extensions
            or os.name == "nt" and ":" in str(path)[2:]):
        raise TaskError("invalid_input", "请填写电脑上有效的本地文件完整路径。")
    try:
        path = path.resolve(strict=True)
        if path.drive.startswith("\\\\"):
            raise OSError("Not a local path")
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
                raise OSError("Invalid file")
            if path.suffix.lower() not in extensions:
                raise OSError("Unexpected file type")
            fingerprint = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                fingerprint.update(chunk)
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError("File changed while being read")
    except (OSError, ValueError) as exc:
        raise TaskError("invalid_input", "文件无法读取、为空、超出大小限制或正在被修改。") from exc
    return {"path": str(path), "name": path.name, "size": before.st_size,
            "modified_ns": before.st_mtime_ns, "sha256": fingerprint.hexdigest()}


def duration(path):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
             "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=8, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        seconds = float(result.stdout.strip())
        return round(seconds, 1) if 0 < seconds < 86400 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def has_matching_title(works, caption):
    normalize = lambda text: " ".join(text.split()).casefold()
    target = normalize(caption)
    return any(target == normalize(row[field]) for row in works for field in ("title", "caption"))


def agreement_url(exc):
    response = exc.reply.get("response")

    def find(node, depth=0):
        if depth > 8 or not isinstance(node, dict):
            return None
        for name, value in node.items():
            if "agreement" in name.lower() and isinstance(value, str):
                link = https_link(value)
                if link:
                    host = urlparse(link).hostname or ""
                    if any(host == suffix or host.endswith("." + suffix)
                           for suffix in ("douyin.com", "douyinpic.com", "bytedance.com",
                                          "bytednsdoc.com", "draftstatic.com", "amemv.com")):
                        return link
            if name not in {"http_responses", "details"} and (link := find(value, depth + 1)):
                return link
        return None

    link = find(response)
    if link:
        return link
    message = exc.reply.get("message", "")
    if re.search(r"协议|agreement", message, re.I):
        for value in re.findall(r'https://[^\s<>"\u3002\uff09]+', message):
            link = find({"agreement_url": value.rstrip(")];,")})
            if link:
                return link
    return None


def check_avatar(cli, kind, plan):
    state = cli.avatar()
    if kind == "avatar_create":
        if state["exists"] is not False:
            raise TaskError("invalid_input", "当前账号已有分身，或暂时无法确认是否已创建。")
        return
    if state["exists"] is not True:
        raise TaskError("invalid_input", "请先完成分身创建。")
    if kind == "avatar_scene":
        scene = next(row for row in state["scenes"] if row["id"] == plan["scene"])
        mode = plan["mode"]
        if mode == "custom" and cli.deployment()["status"] != "DEPLOYED":
            raise TaskError("invalid_input", "自建代码部署完成后才能启用该运行方式。")
        if (mode == "close" and not scene["active"]) or (scene["active"] and scene["runtime"] == mode):
            raise TaskError("invalid_input", "这个场景已经是目标状态。")
        return scene


def prepare_action(store, cli, session_key, kind, draft):
    if kind not in ACTION_NAMES:
        raise TaskError("invalid_input", "抖音操作类型无效。")
    account = cli.account()
    key = digest(account["key"])
    plan = {"account": account["name"]}
    if kind == "publish":
        if draft.get("ai_label"):
            raise TaskError("invalid_input", "需要在抖音勾选 AI 生成声明的作品，请在抖音发布页确认声明后投稿。")
        plan.update(
            video=local_file(draft.get("video_path"), MEDIA, 4 * 1024**3),
            caption=clean_text(draft.get("caption"), "请填写最终投稿文案。", 1000),
            visibility=draft.get("visibility", "self"),
            project_id=draft.get("project_id") or None,
        )
        if plan["visibility"] not in {"self", "friends", "public"}:
            raise TaskError("invalid_input", "请选择投稿可见范围。")
        if plan["project_id"]:
            project = store.one("SELECT title FROM projects WHERE id=?", (plan["project_id"],))
            if not project:
                raise TaskError("not_found", "选择的创作项目不存在。")
            plan["project_title"] = project["title"]
        if draft.get("cover_path"):
            plan["cover"] = local_file(draft["cover_path"], IMAGES, 100 * 1024**2)
        plan["duration"] = duration(plan["video"]["path"])
        if plan["duration"] is not None and plan["duration"] > 900:
            raise TaskError("invalid_input", "视频超过 15 分钟。")
        plan["duplicate"] = has_matching_title(cli.works(30), plan["caption"])
        fingerprint = plan["video"]["sha256"]
    elif kind == "reply":
        identity = video_id(draft.get("video_id"))
        work = select_work(store, key, identity)
        plan.update(video_id=identity, work_title=work["title"],
                    comment_id=video_id(draft.get("comment_id")),
                    comment=clean_text(draft.get("comment"), "缺少要回复的原评论。", 500),
                    text=clean_text(draft.get("text"), "请先填写回复。", 500))
        fingerprint = digest(encode([plan["video_id"], plan["comment_id"], plan["text"]]))
    elif kind in {"avatar_create", "avatar_profile"}:
        plan["profile"] = clean_text(draft.get("profile"), "请先写好分身人设。", 2000)
        check_avatar(cli, kind, plan)
        fingerprint = digest(plan["profile"]) if kind == "avatar_profile" else "create"
    elif kind == "avatar_scene":
        scene, mode = draft.get("scene"), draft.get("mode")
        if scene not in SCENES or mode not in {"official", "custom", "close"}:
            raise TaskError("invalid_input", "请选择分身场景和运行方式。")
        plan.update(scene=scene, scene_name=SCENES[scene], mode=mode)
        check_avatar(cli, kind, plan)
        fingerprint = digest(encode([scene, mode]))
    elif kind == "avatar_deploy":
        check_avatar(cli, kind, plan)
        plan["package"] = local_file(draft.get("package_path"), {".zip"}, 100 * 1024**2)
        fingerprint = plan["package"]["sha256"]
    else:
        previous = store.one("SELECT * FROM douyin_actions WHERE id=? AND kind='avatar_create' AND state='agreement'",
                             (draft.get("prior_id"),))
        if not previous or previous["account_key"] != key:
            raise TaskError("invalid_input", "请打开当前账号的分身创建请求以查看协议。")
        plan["agreement_url"] = json.loads(previous["result"]).get("agreement_url")
        if not plan["agreement_url"]:
            raise TaskError("invalid_input", "抖音暂未返回可核对的协议地址。")
        plan["prior_id"] = previous["id"]
        fingerprint = digest(plan["agreement_url"])
    if kind == "publish":
        duplicate = store.one(
            "SELECT id FROM douyin_actions WHERE account_key=? AND kind=? AND fingerprint=? "
            "AND state IN ('running','submitted','unknown','needs_review') ORDER BY created_at DESC LIMIT 1",
            (key, kind, fingerprint),
        )
        if duplicate:
            raise TaskError("duplicate", "同一成片已有投稿记录，请先核对下面的投稿记录。")
    identity, stamp = uuid.uuid4().hex, now()
    store.run(
        "INSERT INTO douyin_actions(id,kind,account_key,fingerprint,session_key,state,stage,plan,created_at,updated_at,expires_at) "
        "VALUES(?,?,?,?,?,'preview','ready',?,?,?,?)",
        (identity, kind, key, fingerprint, session_key, encode(plan), stamp, stamp, time.time() + 900),
    )
    return {"id": identity, "kind": kind, "plan": plan}


def clean_text(value, message, limit):
    text = value.strip() if isinstance(value, str) else ""
    if not 0 < len(text) <= limit:
        raise TaskError("invalid_input", message)
    return text


def confirmed_row(store, identity, session_key):
    row = store.one("SELECT * FROM douyin_actions WHERE id=? AND session_key=?", (identity, session_key))
    if not row:
        raise TaskError("not_found", "找不到这份确认单。")
    if row["state"] != "preview":
        return row
    if row["expires_at"] < time.time():
        raise TaskError("invalid_input", "确认单已过期，请重新生成预览。")
    return row


def preview_file(store, identity, session_key, media):
    row = confirmed_row(store, identity, session_key)
    file = json.loads(row["plan"]).get(media)
    if row["state"] != "preview" or row["kind"] != "publish" or not file:
        raise TaskError("not_found", "该文件不在当前投稿预览中。")
    path = Path(file["path"])
    try:
        current = path.stat()
        if current.st_size != file["size"] or current.st_mtime_ns != file["modified_ns"]:
            raise FileNotFoundError
    except OSError as exc:
        raise TaskError("not_found", "预览文件已更改，请重新生成预览。") from exc
    return path


def display_action(row):
    result = json.loads(row["result"])
    plan = json.loads(row["plan"])
    return {"id": row["id"], "kind": row["kind"], "name": ACTION_NAMES[row["kind"]],
            "account": plan["account"], "title": plan.get("caption") or plan.get("work_title") or plan.get("scene_name"),
            "state": row["state"], "stage": row["stage"], "updated_at": row["updated_at"],
            **{k: result[k] for k in ("message", "work_id", "agreement_url", "confirmed_work") if k in result}}


def action_history(store):
    rows = store.rows("SELECT * FROM douyin_actions WHERE state!='preview' ORDER BY created_at DESC LIMIT 20")
    return [display_action(row) for row in rows]


def check_file(expected, extensions, limit):
    if local_file(expected["path"], extensions, limit) != expected:
        raise TaskError("invalid_input", "预览后文件发生了变化，请重新确认当前版本。")


def execute_action(store, cli, identity, session_key, duplicate_confirmed=False):
    row = confirmed_row(store, identity, session_key)
    if row["state"] != "preview":
        return display_action(row)
    plan, kind = json.loads(row["plan"]), row["kind"]
    if digest(cli.account()["key"]) != row["account_key"]:
        raise TaskError("invalid_input", "抖音登录账号已变更，请重新生成确认单。")
    if kind == "publish":
        if plan["duplicate"] and not duplicate_confirmed:
            raise TaskError("duplicate", "近期作品已有相同文案，请核对后明确确认投稿。")
        check_file(plan["video"], MEDIA, 4 * 1024**3)
        if "cover" in plan:
            check_file(plan["cover"], IMAGES, 100 * 1024**2)
    elif kind == "avatar_deploy":
        check_file(plan["package"], {".zip"}, 100 * 1024**2)
    result = {}
    current_stage = "confirmed"
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if kind == "publish" and conn.execute(
            "SELECT 1 FROM douyin_actions WHERE account_key=? AND kind=? AND fingerprint=? "
            "AND state IN ('running','submitted','unknown','needs_review') AND id!=?",
            (row["account_key"], kind, row["fingerprint"], identity),
        ).fetchone():
            raise TaskError("duplicate", "同一成片已有投稿记录，请先核对。")
        claimed = conn.execute(
            "UPDATE douyin_actions SET state='running',stage=?,updated_at=? WHERE id=? AND state='preview'",
            (current_stage, now(), identity),
        ).rowcount
    if not claimed:
        return display_action(confirmed_row(store, identity, session_key))

    def step(name):
        nonlocal current_stage
        current_stage = name
        store.run("UPDATE douyin_actions SET stage=?,result=?,updated_at=? WHERE id=?",
                  (name, encode(result), now(), identity))

    try:
        state = "submitted"
        if kind == "publish":
            step("upload_video")
            upload = cli.command("video", "upload", "--file", plan["video"]["path"], "--retries", "0",
                                 timeout=900, write=True)
            result["media_id"] = required_id(payload(upload), "video_id", "VideoId")
            if plan.get("cover"):
                step("upload_cover")
                upload = cli.command("video", "upload-image", "--file", plan["cover"]["path"], timeout=180, write=True)
                result["image_id"] = required_id(payload(upload), "image_id", "ImageId")
            data = {"video_id": result["media_id"], "text": plan["caption"], "publish_way": 0,
                    "private_status": {"public": 0, "self": 1, "friends": 2}[plan["visibility"]]}
            if result.get("image_id"):
                data["custom_cover_image_url"] = result["image_id"]
            step("publish")
            posted = cli.command("video", "publish", data=data, timeout=90, write=True)
            identifier = find_field(payload(posted), "item_id", "ItemId", "aweme_id", "AwemeId")
            if identifier is not None and re.fullmatch(r"[1-9][0-9]{5,19}", str(identifier)):
                result["work_id"] = str(identifier)
            result["message"] = "投稿已提交。可以核对作品列表或在抖音查看审核状态。"
        elif kind == "reply":
            step("reply")
            cli.command("comment", "reply", "--video-id", plan["video_id"], "--comment-id", plan["comment_id"],
                        "--text=" + plan["text"], write=True)
            result["message"] = "回复已提交。"
        elif kind == "avatar_create":
            check_avatar(cli, kind, plan)
            step("avatar_create")
            cli.command("avatar", "create", "--async-generate-profile=false", "--profile=" + plan["profile"],
                        "--ignore-auth-check=false", write=True, timeout=180)
            result["message"] = "创建请求已提交，可以刷新分身状态。"
        elif kind == "avatar_profile":
            check_avatar(cli, kind, plan)
            step("avatar_profile")
            cli.command("avatar", "profile", "update", "--profile=" + plan["profile"], write=True)
            result["message"] = "人设已提交，可以刷新查看生效状态。"
        elif kind == "avatar_scene":
            scene = check_avatar(cli, kind, plan)
            args = ["avatar", "biz"]
            if plan["mode"] == "close":
                args += ["close"]
            elif scene["active"]:
                args += ["runtime", "update"]
            else:
                args += ["activate"]
            args += ["--biz-id", plan["scene"]]
            if plan["mode"] != "close":
                args += ["--is-douyin-cli-external-biz-id=" + str(plan["mode"] == "custom").lower()]
            step("avatar_scene")
            cli.command(*args, write=True)
            result["scene_sent"] = True
            step("verify_scene")
            updated = next(row for row in cli.avatar()["scenes"] if row["id"] == plan["scene"])
            verified = not updated["active"] if plan["mode"] == "close" else updated["active"] and updated["runtime"] == plan["mode"]
            state = "submitted" if verified else "needs_review"
            result["message"] = "已核对场景状态。" if verified else "变更已提交，请刷新核对场景状态。"
        elif kind == "avatar_deploy":
            check_avatar(cli, kind, plan)
            step("upload_package")
            upload = cli.command("high-code-avatar", "code", "upload", "--file", plan["package"]["path"],
                                 write=True, timeout=300)
            result["artifact_url"] = required_id(payload(upload), "CodeArtifactURL")
            step("deploy")
            cli.command("high-code-avatar", "publish", "start", "--code-artifact-url", result["artifact_url"],
                        write=True, timeout=90)
            result["message"] = "部署已受理，可以刷新查看进度。"
        else:
            step("agreement")
            completed = cli.command("avatar", "agreement", "confirm", "--agreed", write=True)
            if find_field(payload(completed), "agreed") is not True:
                raise DouyinError("douyin_invalid", "暂时无法确认协议保存结果。", uncertain=True)
            result["message"] = "协议已确认。请重新预览并提交创建分身。"
    except DouyinError as exc:
        link = agreement_url(exc) if kind == "avatar_create" else None
        if link:
            state = "agreement"
            result.update(agreement_url=link, message="抖音要求先确认创建分身协议。")
        elif result.get("scene_sent"):
            state = "needs_review"
            result["message"] = "场景变更已提交，等待重新读取抖音场景核对。"
        elif exc.uncertain or exc.code not in WRITE_FAILURES:
            state = "unknown"
            result["message"] = "本次操作结果待核对。先查看抖音端状态，避免重复提交。"
        elif result.get("media_id") or result.get("artifact_url"):
            state = "needs_review"
            result["message"] = "已保留前一步回执。请先核对抖音端的实际状态。"
        else:
            state = "failed"
            result["message"] = exc.message
    except TaskError as exc:
        state = "failed"
        result["message"] = exc.message
    store.run("UPDATE douyin_actions SET state=?,result=?,updated_at=? WHERE id=?",
              (state, encode(result), now(), identity))
    return display_action(confirmed_row(store, identity, session_key))


def required_id(data, *keys):
    value = find_field(data, *keys)
    if not isinstance(value, str) or not value:
        raise DouyinError("douyin_invalid", "暂时无法核对抖音返回的上传凭据。", uncertain=True)
    return value


def check_post(store, cli, identity):
    row = store.one("SELECT * FROM douyin_actions WHERE id=?", (identity,))
    if not row or row["kind"] != "publish" or row["state"] not in {"running", "submitted", "unknown", "needs_review"}:
        raise TaskError("invalid_input", "该记录还没有可核对的投稿状态。")
    if digest(cli.account()["key"]) != row["account_key"]:
        raise TaskError("invalid_input", "请切换到本次投稿使用的抖音账号。")
    plan, result = json.loads(row["plan"]), json.loads(row["result"])
    response = display_action(row)
    recent = cli.works(30)
    match = next((work for work in recent if work["id"] == result.get("work_id")), None)
    if match:
        result.update(confirmed_work=match["url"], message="已在授权账号的作品列表中找到这条作品。")
        if plan.get("project_id"):
            from .douyin_store import upsert_works
            upsert_works(store, row["account_key"], [match])
            store.run("UPDATE douyin_own_works SET project_id=? WHERE account_key=? AND video_id=?",
                      (plan["project_id"], row["account_key"], match["id"]))
        store.run("UPDATE douyin_actions SET state='submitted',result=?,updated_at=? WHERE id=?",
                  (encode(result), now(), identity))
        return display_action(store.one("SELECT * FROM douyin_actions WHERE id=?", (identity,)))
    after = datetime.fromisoformat(row["created_at"])
    matching = [work for work in recent if work["published_at"]
                and datetime.fromisoformat(work["published_at"]) >= after
                and has_matching_title([work], plan["caption"])]
    if matching:
        response["message"] = "近期作品中有相同文案。请到抖音创作者后台核对这次是否已提交。"
    else:
        response["message"] = "最近作品列表还未按作品 ID 核对成功，请在抖音创作者后台查询。"
    return response

