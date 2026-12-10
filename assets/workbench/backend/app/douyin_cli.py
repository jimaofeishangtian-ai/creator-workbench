"""Access the installed Douyin CLI and normalize the responses used by the workbench."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .providers import TaskError


SCENES = {"format": "AI 聊天", "comment": "评论", "im_doppe_single_chat": "私聊"}
METRICS = {"likes": "DiggCountI64", "comments": "CommentCountI64",
           "shares": "ShareCountI64", "favorites": "CollectCount"}
VIDEO_ID = re.compile(r"[1-9][0-9]{5,19}\Z")


class DouyinError(TaskError):
    def __init__(self, code, message, *, reply=None, uncertain=False, api_retired=False):
        super().__init__(code, message)
        self.reply = reply or {}
        self.uncertain = uncertain
        self.api_retired = api_retired


def mapping(value):
    return value if isinstance(value, dict) else {}


def first(mapping_value, *keys):
    return next((mapping_value[k] for k in keys if mapping_value.get(k) is not None), None)


def first_text(source, *keys):
    return next((source[key] for key in keys if isinstance(source.get(key), str) and source[key].strip()), "")


def video_id(value):
    identifier = str(value or "")
    if not VIDEO_ID.fullmatch(identifier) or int(identifier) > 2**63 - 1:
        raise TaskError("invalid_input", "抖音作品或评论 ID 无效。")
    return identifier


def https_link(value, *, douyin_only=False):
    if not isinstance(value, str) or len(value) > 4000:
        return None
    try:
        url = urlparse(value)
        host = url.hostname or ""
        if url.scheme != "https" or not host or url.username or url.password:
            return None
        if douyin_only and not (host == "douyin.com" or host.endswith(".douyin.com")):
            return None
    except ValueError:
        return None
    return value


def iso_time(value):
    if type(value) is not int or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def as_count(value):
    return value if type(value) is int and value >= 0 else None


def payload(reply):
    data = mapping(reply.get("data"))
    wrapped = data.get("result")
    if isinstance(wrapped, dict):
        data = wrapped
    body = data.get("data")
    return body if isinstance(body, dict) else data


def find_field(value, *keys):
    if not isinstance(value, dict):
        return None
    match = first(value, *keys)
    if match is not None:
        return match
    for key in ("data", "result", "business_data"):
        match = find_field(value.get(key), *keys)
        if match is not None:
            return match
    return None


def normalize_comments(data, identity):
    comments = data.get("comments")
    if comments is None and data.get("total") == 0:
        comments = []
    if not isinstance(comments, list):
        raise DouyinError("douyin_invalid", "评论接口没有返回可读取的评论列表。")
    rows = []
    for comment in comments:
        row = mapping(comment)
        comment_id = str(row.get("cid") or "")
        origin = row.get("aweme_id")
        if origin not in (None, "", 0, "0") and str(origin) != identity:
            continue
        if VIDEO_ID.fullmatch(comment_id) and isinstance(row.get("text"), str) and row["text"].strip():
            rows.append({"id": comment_id, "text": row["text"][:500],
                         "likes": as_count(row.get("digg_count")),
                         "nickname": first_text(mapping(row.get("user")), "nickname")[:100],
                         "created_at": iso_time(row.get("create_time"))})
    return {"items": rows, "has_more": data.get("has_more") in (True, 1, "1"),
            "cursor": str(data.get("cursor") or "0"), "total": as_count(data.get("total"))}


class DouyinCLI:
    def __init__(self, executable=None):
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "douyin-open-cli" / "bin" / "douyin-open-cli.exe"
        self.executable = executable or (str(local) if local.is_file() else shutil.which("douyin-open-cli"))

    def command(self, *args, data=None, write=False, timeout=35):
        if not self.executable:
            raise DouyinError("douyin_unavailable", "这台电脑还没有安装抖音开放 CLI。")
        arguments = [self.executable, *args]
        if data is not None:
            arguments.extend(("--data", "-"))
        if write:
            arguments.append("--yes")
        try:
            result = subprocess.run(
                arguments, input=json.dumps(data, ensure_ascii=False) if data is not None else "",
                capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
                check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise DouyinError("douyin_timeout", "抖音接口响应超时。", uncertain=write) from exc
        except OSError as exc:
            raise DouyinError("douyin_unavailable", "无法启动本机抖音开放 CLI。") from exc
        try:
            reply = json.loads(result.stdout)
        except ValueError as exc:
            raise DouyinError("douyin_invalid", "抖音 CLI 返回了无法读取的结果。", uncertain=write) from exc
        if not isinstance(reply, dict):
            raise DouyinError("douyin_invalid", "抖音 CLI 返回了无法读取的结果。", uncertain=write)
        if result.returncode == 0 and reply.get("ok") is True:
            envelope = mapping(reply.get("data"))
            inner = mapping(envelope.get("result")) or envelope
            if inner.get("err_no", 0) in (0, "0", None):
                return reply
        error = mapping(reply.get("error"))
        code = str(error.get("code") or "API_ERROR")
        message = str(error.get("message") or "")[:1000]
        business_code = find_field(reply, "err_no")
        api_retired = str(business_code) == "28001056"
        if api_retired:
            display = "抖音已下线此操作使用的接口。"
        elif code in {"AUTH_REQUIRED", "SCOPE_INSUFFICIENT"}:
            display = "当前抖音登录缺少本次操作所需授权，请在抖音 CLI 中重新授权。"
        elif code == "AUTH_REFRESH_FAILED":
            display = "抖音登录续期暂时失败，请稍后重试。"
        elif code in {"REQUEST_TIMEOUT", "REQUEST_CANCELED"}:
            display = "抖音接口未在预期时间内返回。"
        else:
            display = "抖音接口暂时无法完成此操作。"
        details = mapping(error.get("details"))
        uncertain = write and (
            code in {"WRITE_OUTCOME_UNKNOWN", "REQUEST_TIMEOUT", "REQUEST_CANCELED", "INVALID_RESPONSE", "NETWORK_ERROR"}
            or bool(details.get("request_headers_sent")) and not details.get("response_complete")
        )
        raise DouyinError(code, display, reply={"response": reply, "message": message},
                          uncertain=uncertain, api_retired=api_retired)

    def auth_state(self):
        return payload(self.command("auth", "status"))

    @staticmethod
    def has_local_account(data):
        return data.get("logged_in") is True or (
            bool(first_text(data, "open_id")) and "token_expired" in (
                data.get("credential_status"), data.get("reauthorization_reason"),
            )
        )

    def status(self):
        if not self.executable:
            return {"installed": False, "logged_in": False}
        data = self.auth_state()
        return {"installed": True, "logged_in": self.has_local_account(data),
                "reauthorization_required": data.get("reauthorization_required") is True}

    def account(self):
        # OpenID from the current local authorization is the same key used for saved works.
        data = self.auth_state()
        if not self.has_local_account(data):
            raise DouyinError("AUTH_REQUIRED", "请先在本机使用抖音 CLI 完成扫码授权。")
        identifier = first_text(data, "open_id")
        if not identifier:
            raise DouyinError("douyin_account", "这份抖音授权记录缺少账号标识，请重新授权后再试。")
        return {"key": identifier, "name": f"已授权抖音账号（标识末六位 {identifier[-6:]}）", "followers": None}

    def works(self, count=10):
        data = payload(self.command("video", "list", "--count", str(count)))
        rows = data.get("AwemeList")
        if rows is None and data.get("ItemIds") == []:
            rows = []
        if not isinstance(rows, list):
            raise DouyinError("douyin_invalid", "抖音没有返回可读取的作品列表。")
        works = []
        for row in rows:
            item = mapping(mapping(row).get("ItemInfo"))
            base = mapping(item.get("BaseInfo"))
            identity = str(base.get("Id") or "")
            if not VIDEO_ID.fullmatch(identity):
                continue
            stats = mapping(item.get("StatisticsInfo"))
            works.append({
                "id": identity, "title": first_text(base, "ItemTitle", "Caption", "Desc") or "无标题作品",
                "caption": first_text(base, "Desc", "Caption"),
                "url": f"https://www.douyin.com/video/{identity}",
                "published_at": iso_time(base.get("CreateTime")),
                **{name: as_count(stats.get(key)) for name, key in METRICS.items()},
            })
        return works

    def comments(self, identity, count=30, cursor="0"):
        identity = video_id(identity)
        data = payload(self.command("comment", "list", "--video-id", identity,
                                    "--page-size", str(count), "--page-token", cursor))
        return normalize_comments(data, identity)

    def video_text(self, identity):
        result = self.command("video", "text", "--video-id", video_id(identity))
        text = find_field(payload(result), "high_quality_text")
        return text.strip() if isinstance(text, str) else ""

    def search(self, q, sort, days):
        data = payload(self.command("search", "video", "--keyword", q, "--count", "15",
                                    "--sort-type", str(sort), "--publish-time", str(days)))
        rows = data.get("video_list")
        if not isinstance(rows, list):
            raise DouyinError("douyin_invalid", "抖音没有返回可读取的搜索结果。")
        videos = []
        seen = set()
        for row in rows:
            raw = mapping(row)
            identity = str(raw.get("item_id") or "")
            if not VIDEO_ID.fullmatch(identity) or identity in seen:
                continue
            seen.add(identity)
            stats = mapping(raw.get("statistics"))
            videos.append({
                "id": identity, "title": str(raw.get("title") or "无标题作品")[:4000],
                "author": str(raw.get("nickname") or "")[:200],
                "url": f"https://www.douyin.com/video/{identity}",
                "cover": https_link(raw.get("cover")),
                "published_at": iso_time(raw.get("create_time")),
                "likes": as_count(stats.get("digg_count")), "comments": as_count(stats.get("comment_count")),
                "shares": as_count(stats.get("share_count")), "favorites": as_count(stats.get("collect_count")),
                "reference_text": str(raw.get("high_quality_text") or "")[:2500],
            })
        return {"items": videos, "has_more": bool(data.get("has_more"))}

    def avatar(self):
        biz = payload(self.command("avatar", "biz", "list"))
        active = biz.get("BizIdList")
        external = biz.get("ExternalBizIdList")
        if not isinstance(active, list):
            raise DouyinError("douyin_invalid", "无法核对分身场景列表。")
        try:
            profile = payload(self.command("avatar", "profile", "get"))
            state_known = "OnlineConfigKey" in profile or "OnlineProfile" in profile
        except DouyinError as exc:
            if exc.code != "API_ERROR" or "BizStatusMessage:[record not found]" not in exc.reply.get("message", ""):
                raise
            profile, state_known = {}, True
        online = profile.get("OnlineProfile")
        return {
            "exists": bool(active or profile.get("OnlineConfigKey") or online) if state_known or active else None,
            "profile": online if isinstance(online, str) else "",
            "scenes": [{"id": scene, "name": name, "active": scene in active,
                        "runtime": ("custom" if scene in external else "official")
                        if scene in active and isinstance(external, list) else None}
                       for scene, name in SCENES.items()],
        }

    def avatar_template(self):
        data = payload(self.command("high-code-avatar", "get"))
        address = https_link(data.get("TemplateCodeURL"))
        if not address:
            raise DouyinError("douyin_invalid", "抖音当前没有返回可下载的代码模板。")
        return {"url": address}

    def deployment(self):
        try:
            data = payload(self.command("high-code-avatar", "publish", "status"))
        except DouyinError as exc:
            if exc.code == "INVALID_RESPONSE" and mapping(exc.reply.get("response", {}).get("data")).get("data") == {}:
                return {"status": "尚无部署记录"}
            raise
        value = mapping(data.get("Publish")).get("Status")
        return {"status": value if isinstance(value, str) else "部署状态待确认"}

