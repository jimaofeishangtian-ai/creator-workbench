from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import douyin_routes
from app.douyin_cli import DouyinError
from app.main import create_app

VIDEO = "7715348379545018361"
OTHER = "7715348379545018362"
FIRST_COMMENT = "7715348379545018390"
SECOND_COMMENT = "7715348379545018391"


class FakeDouyin:
    def __init__(self):
        self.account_key = "accountA"
        self.writes = []
        self.fail_publish = False
        self.avatar_exists = False
        self.mode = None
        self.posted = []
        self.package_deployed = False

    def status(self):
        return {"installed": True, "logged_in": True}

    def account(self):
        return {"key": self.account_key, "name": "测试抖音号", "followers": 63}

    def works(self, count):
        return [self.work(VIDEO, "Codex 剪辑教程"), self.work(OTHER, "AI 工作流演示"), *self.posted][:count]

    @staticmethod
    def work(identity, title):
        return {"id": identity, "title": title, "caption": title,
                "url": "https://www.douyin.com/video/" + identity,
                "published_at": datetime.now(timezone.utc).isoformat(),
                "likes": 32, "comments": 2, "favorites": 1, "shares": 0}

    def comments(self, identity, count):
        comments = {
            VIDEO: [{"id": FIRST_COMMENT, "text": "请问 Codex 怎么安装？", "likes": 2},
                    {"id": SECOND_COMMENT, "text": "Codex 的 Windows 安装怎么配置？", "likes": 1}],
            OTHER: [],
        }
        return {"items": comments[identity][:count], "has_more": False, "cursor": "0", "total": len(comments[identity])}

    def search(self, q, sort, days):
        return {"items": [dict(self.work(OTHER, q), author="测试创作者", reference_text="参考作品文本")],
                "has_more": False}

    def avatar(self):
        return {"exists": self.avatar_exists, "profile": "",
                "scenes": [{"id": "format", "name": "AI 聊天", "active": bool(self.mode), "runtime": self.mode}]}

    def deployment(self):
        return {"status": "DEPLOYED" if self.package_deployed else "尚无部署记录"}

    def avatar_template(self):
        return {"url": "https://example.test/template.zip"}

    def command(self, *args, **kwargs):
        assert kwargs.get("write") is True
        self.writes.append((args, kwargs))
        if args[:2] == ("video", "upload"):
            return {"ok": True, "data": {"result": {"data": {"video_id": "sample-media"}}}}
        if args[:2] == ("video", "upload-image"):
            return {"ok": True, "data": {"image_id": "sample-image"}}
        if args[:2] == ("video", "publish"):
            if self.fail_publish:
                raise DouyinError("WRITE_OUTCOME_UNKNOWN", "超时", uncertain=True)
            work_id = "7715348379545018369"
            self.posted.append(self.work(work_id, kwargs["data"]["text"]))
            return {"ok": True, "data": {"data": {"item_id": work_id}}}
        if args[:2] == ("avatar", "create"):
            self.avatar_exists = True
        if args[:3] == ("avatar", "biz", "activate"):
            self.mode = "official"
        if args[:3] == ("high-code-avatar", "code", "upload"):
            return {"ok": True, "data": {"data": {"CodeArtifactURL": "https://example.test/package.zip"}}}
        if args[:3] == ("high-code-avatar", "publish", "start"):
            self.package_deployed = True
        return {"ok": True, "data": {}}


@pytest.fixture
def connector(monkeypatch, tmp_path):
    cli = FakeDouyin()
    monkeypatch.setattr(douyin_routes, "DouyinCLI", lambda: cli)
    application = create_app(tmp_path / "app", run_jobs=False)
    with TestClient(application) as client:
        token = (application.state.store.root / "initial-setup-code.txt").read_text()
        settled = client.post("/api/auth/setup", json={"password": "test-password-12345", "setup_token": token})
        assert settled.status_code == 200
        client.headers["X-CSRF-Token"] = settled.json()["csrf"]
        yield client, cli


def test_comment_topics_save_into_existing_candidate_and_project_flows(connector):
    client, cli = connector
    assert client.post("/api/douyin/works/sync").json()["items"][0]["likes"] == 32
    request = client.post("/api/douyin/topics", json={"ids": [VIDEO, OTHER]})
    assert request.status_code == 200
    batch = request.json()
    assert batch["scanned"] == 2
    assert batch["items"][0]["count"] == 2
    path = "/api/douyin/topics/" + batch["batch_id"] + "/" + batch["items"][0]["id"]
    saved = client.post(path, json={}).json()
    assert client.get("/api/discovery?mode=saved").json()["items"][0]["id"] == saved["id"]
    project_id = client.post(path, json={"create_project": True}).json()["project_id"]
    assert client.post(path, json={"create_project": True}).json()["project_id"] == project_id
    project = client.get("/api/projects/" + project_id).json()
    assert "Codex" in project["video"]["transcript"]["text"]
    assert client.patch("/api/douyin/works/" + VIDEO,
                        json={"project_id": project_id, "category": "工具教程"}).status_code == 200
    assert next(row for row in client.get("/api/douyin/works").json()["items"] if row["id"] == VIDEO)["category"] == "工具教程"
    assert not cli.writes


def test_search_and_write_boundary(connector):
    client, _ = connector
    assert client.get("/api/douyin/status", headers={"Host": "elsewhere.example"}).status_code == 403
    assert client.post("/api/douyin/search", headers={"X-CSRF-Token": "bad"},
                       json={"keyword": "Codex"}).status_code == 403
    result = client.post("/api/douyin/search", json={"keyword": "Codex", "sort": 1, "days": 7}).json()
    assert result["items"][0]["id"] == OTHER
    assert result["comparison"]["local_count"] == 0
    result_path = "/api/douyin/search/" + result["batch_id"] + "/" + OTHER
    assert client.post(result_path).json()["id"] == OTHER
    saved = client.get("/api/discovery?mode=saved").json()["items"]
    assert saved[0]["id"] == OTHER
    assert "douyin_cli" in [row["kind"] for row in saved[0]["sources"]]


def test_post_requires_confirmation_and_matching_file_and_account(connector, tmp_path):
    client, cli = connector
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"example")
    image = tmp_path / "cover.png"
    image.write_bytes(b"cover")
    data = {"video_path": str(video), "cover_path": str(image), "caption": "新教程 #AI"}
    preview = client.post("/api/douyin/actions/publish", json=data).json()
    action = "/api/douyin/actions/" + preview["id"]
    assert preview["plan"]["visibility"] == "self"
    assert client.get(action + "/file/cover").content == b"cover"
    assert client.post(action + "/confirm", json={"accepted": False}).status_code == 422
    cli.account_key = "different"
    assert client.post(action + "/confirm", json={"accepted": True}).status_code == 400
    cli.account_key = "accountA"
    video.write_bytes(b"different version")
    assert client.post(action + "/confirm", json={"accepted": True}).status_code == 400
    assert not cli.writes
    preview = client.post("/api/douyin/actions/publish", json=data).json()
    action = "/api/douyin/actions/" + preview["id"]
    submission = client.post(action + "/confirm", json={"accepted": True}).json()
    assert submission["state"] == "submitted"
    assert cli.writes[-1][1]["data"]["custom_cover_image_url"] == "sample-image"
    assert client.post(action + "/confirm", json={"accepted": True}).json()["id"] == submission["id"]
    assert len(cli.writes) == 3
    assert client.post(action + "/check").json()["confirmed_work"].startswith("https://www.douyin.com/video/")


def test_uncertain_post_cannot_resend_same_file(connector, tmp_path):
    client, cli = connector
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"example")
    cli.fail_publish = True
    data = {"video_path": str(video), "caption": "新教程"}
    preview = client.post("/api/douyin/actions/publish", json=data).json()
    result = client.post("/api/douyin/actions/" + preview["id"] + "/confirm", json={"accepted": True}).json()
    assert result["state"] == "unknown"
    assert client.post("/api/douyin/actions/publish", json=data).status_code == 400
    assert len(cli.writes) == 2


def test_reply_binds_to_loaded_comment(connector):
    client, cli = connector
    client.post("/api/douyin/works/sync")
    batch = client.get("/api/douyin/works/" + VIDEO + "/comments").json()
    payload = {"batch_id": batch["batch_id"], "comment_id": FIRST_COMMENT, "text": "可以看下期实操。"}
    plan = client.post("/api/douyin/actions/reply", json=payload).json()
    assert plan["plan"]["comment"] == "请问 Codex 怎么安装？"
    assert not cli.writes
    result = client.post("/api/douyin/actions/" + plan["id"] + "/confirm", json={"accepted": True}).json()
    assert result["state"] == "submitted"
    assert cli.writes[0][0][:2] == ("comment", "reply")


def test_avatar_confirm_and_switch_require_prerequisites(connector, tmp_path):
    client, cli = connector
    assert client.get("/api/douyin/avatar/template").json()["url"].endswith(".zip")
    assert client.get("/api/douyin/avatar").json()["exists"] is False
    prepared = client.post("/api/douyin/actions/avatar-create", json={"profile": "回答教程和课程问题。"}).json()
    assert not cli.avatar_exists
    assert client.post("/api/douyin/actions/" + prepared["id"] + "/confirm",
                       json={"accepted": True}).json()["state"] == "submitted"
    assert client.get("/api/douyin/avatar").json()["exists"] is True
    payload = {"scene": "format", "mode": "custom"}
    assert client.post("/api/douyin/actions/avatar-scene", json=payload).status_code == 400
    payload["mode"] = "official"
    preview = client.post("/api/douyin/actions/avatar-scene", json=payload).json()
    assert client.post("/api/douyin/actions/" + preview["id"] + "/confirm",
                       json={"accepted": True}).json()["state"] == "submitted"
    assert cli.mode == "official"
    archive = tmp_path / "agent.zip"
    archive.write_bytes(b"example-code-package")
    preview = client.post("/api/douyin/actions/avatar-deploy", json={"package_path": str(archive)}).json()
    assert client.post("/api/douyin/actions/" + preview["id"] + "/confirm",
                       json={"accepted": True}).json()["state"] == "submitted"
    assert client.get("/api/douyin/avatar/deployment").json()["status"] == "DEPLOYED"




def test_question_library_accumulates_across_reads_by_account(connector, monkeypatch):
    client, cli = connector
    client.post("/api/douyin/works/sync")

    def comments(identity, count):
        return {"items": [{
            "id": FIRST_COMMENT if identity == VIDEO else SECOND_COMMENT,
            "text": "请问 Codex 怎么安装？" if identity == VIDEO else "Codex 如何安装？",
            "likes": 6 if identity == VIDEO else 2,
        }], "has_more": False, "cursor": "0", "total": 1}

    monkeypatch.setattr(cli, "comments", comments)
    read_path = f"/api/douyin/works/{VIDEO}/comments"
    batch = client.get(read_path).json()
    client.post("/api/douyin/topics", json={"ids": [VIDEO, OTHER]})
    before = client.get("/api/douyin/questions").json()
    assert before["scanned"] == 2
    assert before["work_count"] == 2
    assert len(before["items"]) == 1
    item = before["items"][0]
    assert item["count"] == 2
    assert {w["id"]: w["count"] for w in item["works"]} == {VIDEO: 1, OTHER: 1}
    preview = client.post("/api/douyin/actions/reply", json={
        "batch_id": batch["batch_id"], "comment_id": FIRST_COMMENT, "text": "稍后补一条教程。",
    }).json()
    assert client.post("/api/douyin/actions/" + preview["id"] + "/confirm",
                       json={"accepted": True}).json()["state"] == "submitted"
    updated = client.get("/api/douyin/questions").json()["items"][0]
    assert updated["replied_count"] == 1
    assert updated["evidence"][0]["replied"] is True
    assert updated["id"] == item["id"]
    staged = client.post("/api/douyin/questions/" + item["id"], json={"create_project": True}).json()
    project = client.get("/api/projects/" + staged["project_id"]).json()
    assert "Codex 如何安装" in project["video"]["transcript"]["text"]
    cli.account_key = "other-user"
    assert client.get("/api/douyin/questions").json()["scanned"] == 0
    assert client.post("/api/douyin/questions/" + item["id"], json={"create_project": False}).status_code == 404


def test_comparison_reuses_samples_checks_ai_evidence_and_saves_idea(connector, monkeypatch):
    from app import reference_compare
    from app.db import encode

    client, cli = connector
    store = client.app.state.store
    engine = client.app.state.engine
    for identity, title in [(VIDEO, "Codex 安装演示"), (OTHER, "Codex Windows 教程")]:
        store.run("INSERT INTO videos(id,title,url,discovered_at,likes) VALUES(?,?,?,?,?)",
                  (identity, title, f"https://www.douyin.com/video/{identity}", "2026-12-05", 4000))
    store.run(
        "INSERT INTO transcripts(video_id,text,source,content_hash,updated_at) VALUES(?,?,?,?,?)",
        (VIDEO, "用一遍实操来演示安装。", "手工稿", "source", "2026-12-05"),
    )
    calls = []

    def remote_comments(identity, count):
        calls.append(("comment", identity))
        return {"items": [{
            "id": FIRST_COMMENT if identity == VIDEO else SECOND_COMMENT,
            "text": "请问 Codex 怎么安装？ @观众姓名",
            "likes": 3, "nickname": "评论者",
        }]}

    def remote_text(identity):
        calls.append(("text", identity))
        return "这是 Windows 安装演示的开头。"

    def model(_self, purpose, source, _instruction, _tokens):
        assert purpose == "reference_compare"
        assert "观众姓名" not in str(source) and "评论者" not in str(source)
        return {
            "videos": [{"number": 1, "hook": "先给结果", "structure": "再演示"}, {"number": 99, "hook": "无依据"}],
            "shared": [{"text": "都在讲安装", "numbers": [1, 2, 99]}, {"text": "虚构角度", "numbers": [99]}],
            "angles": [
                {"title": "用实例讲安装", "reason": "两条评论都在问", "refs": ["1-1", "2-1", "9-1"]},
                {"title": "无证据选题", "reason": "", "refs": ["9-9"]},
            ],
        }

    monkeypatch.setattr(reference_compare, "DouyinCLI", lambda: cli)
    monkeypatch.setattr(cli, "comments", remote_comments)
    monkeypatch.setattr(cli, "video_text", remote_text, raising=False)
    monkeypatch.setattr(reference_compare.DeepSeek, "json", model)
    path = "/api/douyin/comparisons"
    body = {"ids": [VIDEO, OTHER], "use_ai": True}
    assert client.post(path, json=body, headers={"Host": "remote.example"}).status_code == 403
    assert client.post(path, json={"ids": [VIDEO, VIDEO]}).status_code == 400
    identity = client.post(path, json=body).json()["id"]
    assert client.post(path, json={**body, "ids": [OTHER, VIDEO]}).json()["id"] == identity
    report = engine.execute("reference_compare", {**body, "fetch_missing": True}, lambda *_: None, job_id=identity)
    assert [row["text_source"] for row in report["videos"]] == ["手工稿", "抖音开放 CLI 文稿"]
    assert calls == [("comment", VIDEO), ("text", OTHER), ("comment", OTHER)]
    assert report["sample_count"] == 2
    assert set(report["ai"]["videos"]) == {1}
    assert report["ai"]["shared"] == [{"text": "都在讲安装", "numbers": [1, 2]}]
    assert len(report["ai"]["angles"]) == 1
    assert len(report["ai"]["angles"][0]["evidence"]) == 2
    store.run("UPDATE jobs SET status='succeeded',result=? WHERE id=?", (encode(report), identity))
    assert client.get(path).json()[0]["size"] == 2
    idea_path = path + "/" + identity + "/" + report["ai"]["angles"][0]["id"]
    saved = client.post(idea_path, json={}).json()
    assert any(row["id"] == saved["id"] for row in client.get("/api/discovery?mode=saved").json()["items"])
    project_id = client.post(idea_path, json={"create_project": True}).json()["project_id"]
    assert client.post(idea_path, json={"create_project": True}).json()["project_id"] == project_id
    reference_compare.run_comparison(store, [VIDEO, OTHER], True, False, lambda *_: None)
    assert len(calls) == 3




@pytest.mark.parametrize("auth", [
    {"logged_in": True, "credential_status": "valid"},
    {"logged_in": False, "credential_status": "token_expired"},
    {"logged_in": False, "reauthorization_reason": "token_expired"},
])
def test_account_uses_open_id_from_local_authorization(monkeypatch, auth):
    from app.douyin_cli import DouyinCLI

    cli = DouyinCLI(executable="test-only")
    calls = []

    def command(*args):
        calls.append(args)
        return {"ok": True, "data": {**auth, "open_id": "test-open-id-123456"}}

    monkeypatch.setattr(cli, "command", command)
    assert cli.account() == {
        "key": "test-open-id-123456", "name": "已授权抖音账号（标识末六位 123456）", "followers": None,
    }
    assert cli.status()["logged_in"] is True
    assert calls == [("auth", "status"), ("auth", "status")]


@pytest.mark.parametrize("auth, expected", [
    ({"logged_in": False, "credential_status": "credentials_missing", "open_id": "obsolete-id"}, "AUTH_REQUIRED"),
    ({"logged_in": True, "credential_status": "valid"}, "douyin_account"),
])
def test_unverified_local_account_cannot_access_account_scoped_data(monkeypatch, auth, expected):
    from app.douyin_cli import DouyinCLI

    cli = DouyinCLI(executable="test-only")
    monkeypatch.setattr(cli, "command", lambda *_: {"ok": True, "data": auth})
    with pytest.raises(DouyinError) as error:
        cli.account()
    assert error.value.code == expected


def test_retired_douyin_api_has_a_specific_error(monkeypatch):
    import json
    import subprocess

    from app.douyin_cli import DouyinCLI

    cli = DouyinCLI(executable="test-only")
    retired = {"ok": False, "data": {"err_no": 28001056, "err_msg": "该能力API已下线，不再支持调用"},
               "error": {"code": "API_ERROR"}}
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs:
                        subprocess.CompletedProcess([], 1, stdout=json.dumps(retired), stderr=""))
    with pytest.raises(DouyinError, match="抖音已下线此操作使用的接口"):
        cli.command("user", "profile")




def test_comment_provider_requires_explicit_tikhub_selection(connector, monkeypatch):
    from app import douyin_comments

    client, cli = connector
    client.post("/api/douyin/works/sync")
    requested = []

    def retired(identity, count):
        raise DouyinError("API_ERROR", "retired", api_retired=True)

    def paid(_self, identity):
        requested.append(identity)
        return {"data": {"comments": [{"cid": FIRST_COMMENT, "text": "Codex 怎么装？",
                   "aweme_id": identity, "digg_count": 1}], "has_more": 0, "total": 1}}

    monkeypatch.setattr(cli, "comments", retired)
    monkeypatch.setattr(douyin_comments.TikHub, "public_comments", paid)
    path = "/api/douyin/works/" + VIDEO + "/comments"
    assert client.get(path).json()["code"] == "douyin_comments_retired"
    assert client.post("/api/douyin/topics", json={"ids": [VIDEO]}).json()["work_count"] == 0
    assert not requested
    assert client.post(path, headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert not requested
    assert client.post(path).json()["source"] == "TikHub · 公开评论"
    selected = client.post("/api/douyin/topics", json={"ids": [VIDEO], "use_tikhub": True}).json()
    assert selected["scanned"] == 1 and selected["items"]
    assert requested == [VIDEO, VIDEO]


def test_manually_imported_comments_create_topics_and_do_not_duplicate_samples(connector):
    client, cli = connector
    client.post("/api/douyin/works/sync")
    manual = {"work_id": VIDEO, "text": "请问 Codex 怎么安装？\n请问 Codex 怎么安装？"}
    first = client.post("/api/douyin/pasted-comments", json=manual).json()
    assert first["source"] == "手动录入" and first["scanned"] == 1
    assert first["items"][0]["evidence"][0]["source"] == "手动录入"
    second = client.post("/api/douyin/pasted-comments", json=manual).json()
    assert second["items"][0]["id"] == first["items"][0]["id"]
    assert client.get("/api/douyin/questions").json()["scanned"] == 1
    path = f"/api/douyin/topics/{first['batch_id']}/{first['items'][0]['id']}"
    assert client.post(path, json={"create_project": True}).json()["project_id"]
    assert client.get("/api/douyin/works/" + VIDEO + "/comments").status_code == 200
    assert client.get("/api/douyin/questions").json()["scanned"] == 2
    assert not cli.writes

