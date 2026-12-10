from datetime import datetime, timedelta, timezone

import pytest

from app import doubao_topics as doubao, services
from app.db import encode
from app.providers import TaskError


def clip(identity, likes, *, title=doubao.KEYWORD, age=2, tags=None, images=None):
    return {"data": {"aweme_info": {
        "aweme_id": identity, "desc": title,
        "create_time": int((datetime.now(timezone.utc) - timedelta(days=age)).timestamp()),
        "text_extra": [{"hashtag_name": name} for name in tags or ()],
        "statistics": {"digg_count": likes}, "images": images or [],
        "video": {"duration": 22000},
    }}}


def page(items, cursor=None, trace=""):
    config = {"has_more": int(cursor is not None), "backtrace": trace}
    if cursor is not None:
        config["next_page"] = {"cursor": cursor, "search_id": "server-search-id"}
    return {"data": {"business_data": items, "business_config": config}}


def test_double_tag_rank_refreshes_live_and_uses_real_paging(client, app, store, monkeypatch):
    calls = []
    responses = iter((page([
        clip("777000001", 160000, title="#自从我开始用豆包工作 #豆包工作台"),
        clip("777000002", 100000, age=31),
        clip("777000003", 60234),
        clip("777000004", 88000, tags=[doubao.TAGS[1]]),
    ], cursor=8, trace="opaque-token"), page([
        clip("777000003", 60234),
        clip("777000005", 123456, title="#豆包工作#自从我开始用豆包工作"),
        clip("777000006", 1000000, images=[{}]),
        clip("777000007", None),
    ])))

    def search(self, keyword, **kwargs):
        calls.append((keyword, kwargs))
        return next(responses)

    monkeypatch.setattr(doubao.TikHub, "search", search)
    request = {"kind": "doubao_rank", "payload": {"days": 30}}
    first = client.post("/api/jobs", json=request).json()["job_id"]
    assert client.post("/api/jobs", json=request).json()["job_id"] == first
    assert client.post("/api/jobs", json={"kind": "doubao_rank", "payload": {"keyword": "别的标签"}}).status_code == 400
    result = app.state.engine.execute("doubao_rank", request["payload"], lambda *_: None, job_id=first)
    store.run("UPDATE jobs SET status='succeeded',result=? WHERE id=?", (encode(result), first))
    rank = client.get("/api/doubao/ranking?days=30").json()["ranking"]
    assert rank["source"] == "live" and rank["sampled_at"] and rank["pages"] == 2 and not rank["has_more"]
    assert [item["id"] for item in rank["items"]] == ["777000005", "777000003"]
    assert all(kw == doubao.KEYWORD and args["sort_type"] == "1" and args["publish_time"] == "180" for kw, args in calls)
    assert [args["cursor"] for _, args in calls] == [0, 8]
    assert calls[1][1]["search_id"] == "server-search-id" and calls[1][1]["backtrace"] == "opaque-token"
    assert store.one("SELECT COUNT(*) AS n FROM snapshots")['n'] == 2
    second = client.post("/api/jobs", json=request).json()["job_id"]
    assert second != first
    store.run("UPDATE jobs SET status='attention',message='余额不足' WHERE id=?", (second,))
    after_failure = client.get("/api/doubao/ranking?days=30").json()
    assert after_failure["ranking"] == rank and after_failure["latest_job"]["id"] == second


@pytest.mark.parametrize(("days", "provider_days"), [(1, "1"), (3, "7"), (7, "7"), (30, "180")])
def test_rank_refresh_uses_selected_window_and_exact_cutoff(client, app, store, monkeypatch, days, provider_days):
    def search(self, keyword, **kwargs):
        assert kwargs["publish_time"] == provider_days
        assert kwargs["sort_type"] == "1"
        return page([
            clip("777000030", 7000, age=days - 1 / 24),
            clip("777000031", 9000, age=days + 1 / 24),
            clip("777000032", 8000, age=0.25),
            clip("777000033", 10000, age=-0.25),
        ])

    monkeypatch.setattr(doubao.TikHub, "search", search)
    request = {"kind": "doubao_rank", "payload": {"days": days}}
    job = client.post("/api/jobs", json=request).json()["job_id"]
    result = app.state.engine.execute("doubao_rank", request["payload"], lambda *_: None, job_id=job)
    store.run("UPDATE jobs SET status='succeeded',result=? WHERE id=?", (encode(result), job))
    response = client.get(f"/api/doubao/ranking?days={days}").json()
    assert response["days"] == days and response["ranking"]["source"] == "live"
    assert [item["id"] for item in response["ranking"]["items"]] == ["777000032", "777000030"]


def test_rank_windows_isolate_jobs_and_keep_legacy_results(client, store):
    request = {"kind": "doubao_rank"}
    today = client.post("/api/jobs", json=request).json()["job_id"]
    week = client.post("/api/jobs", json={**request, "payload": {"days": 7}}).json()["job_id"]
    assert today != week
    assert client.post("/api/jobs", json={**request, "payload": {"days": 1}}).json()["job_id"] == today
    for invalid in (True, "3", 2, None):
        assert client.post("/api/jobs", json={**request, "payload": {"days": invalid}}).status_code == 400
    assert client.get("/api/doubao/ranking?days=2").status_code == 400

    def stored_result(age):
        item = doubao.normalize_video(clip("777000039", 34000, age=age)["data"]["aweme_info"])
        return encode({"source": "live", "items": [item]})

    store.run("UPDATE jobs SET payload='{}',status='succeeded',result=? WHERE id=?", (stored_result(5), week))
    store.run("UPDATE jobs SET status='succeeded',result=? WHERE id=?", (stored_result(1.25), today))
    day_rank = client.get("/api/doubao/ranking").json()
    assert day_rank["days"] == 1 and day_rank["latest_job"]["id"] == today and day_rank["ranking"]["items"] == []
    week_rank = client.get("/api/doubao/ranking?days=7").json()
    assert week_rank["latest_job"] is None and week_rank["ranking"]["source"] == "local"
    month_rank = client.get("/api/doubao/ranking?days=30").json()
    assert month_rank["latest_job"]["id"] == week and len(month_rank["ranking"]["items"]) == 1


def test_partial_failure_and_local_fallback_keep_their_source(client, store, monkeypatch):
    sample = doubao.normalize_video(clip("777000010", 98024)["data"]["aweme_info"])
    services.ingest(store, sample, "manual")
    local = client.get("/api/doubao/ranking?days=3").json()["ranking"]
    assert local["source"] == "local" and local["sampled_at"] is None
    assert local["items"][0]["metrics_at"] and local["items"][0]["id"] == "777000010"

    def search(self, keyword, *, cursor, **kwargs):
        if cursor:
            raise TaskError("budget_exceeded", "本月预算不足")
        return page([clip("777000011", 7840)], cursor=10)

    monkeypatch.setattr(doubao.TikHub, "search", search)
    result = doubao.refresh_rank(store, lambda *_: None, days=3)
    assert result["pages"] == 1 and result["has_more"] and "预算不足" in result["warning"]
    assert [item["id"] for item in result["items"]] == ["777000011"]


def test_topic_can_reuse_a_reference_or_start_from_an_original_idea(client, store):
    video_id = "777000020"
    services.ingest(store, {"id": video_id, "title": doubao.KEYWORD}, "manual")
    regular = services.create_project(store, video_id)
    created = client.post("/api/doubao/topics", json={"video_id": video_id, "title": "本机实测不同的结果"}).json()
    identity = created["project_id"]
    assert identity != regular and services.create_project(store, video_id) == regular
    assert client.post("/api/doubao/topics", json={"video_id": video_id}).json()["project_id"] == identity
    assert client.post("/api/doubao/topics", json={"title": "不安全链接", "source_url": "javascript:alert(1)"}).status_code == 400
    manual = client.post("/api/doubao/topics", json={"title": "自己的剪辑交接任务"}).json()
    assert manual["video_id"] is None and manual["project_id"] != identity
    path = "/api/doubao/topics/" + manual["project_id"]
    changes = {"originality": "用自己的文件跑出检查结果", "test_result": "第二个文件夹缺封面", "shooting_plan": "先录结果", "filmed": True,
               "published_url": "抖音作品 https://www.douyin.com/video/777000030?from=test", "reported": True,
               "minutes": 40, "plays": 1600, "new_users": 0, "amount": 0, "cost": 0}
    assert client.patch(path, json={"revision": 1, "details": {"reported": True}}).status_code == 400
    assert client.patch(path, json={"revision": 1, "details": {"published_url": "https://example.org/video/777", "reported": True}}).status_code == 400
    reply = client.patch(path, json={"revision": 1, "details": changes})
    assert reply.status_code == 200
    saved = reply.json()
    assert saved["revision"] == 2 and saved["reported_at"]
    assert saved["details"]["new_users"] == 0 and saved["details"]["amount"] == 0
    assert saved["details"]["published_url"] == "https://www.douyin.com/video/777000030"
    assert client.patch(path, json={"revision": 1, "details": changes}).status_code == 409
    assert any(row == saved for row in client.get("/api/doubao/topics").json())
    project = services.project(store, manual["project_id"])
    assert project["duration"] == 30 and project["revision"] == 1
    export = client.get(f"/api/projects/{manual['project_id']}/export").text
    assert "30 秒" in export and "前3秒" in export and "先录结果" in export


def test_rank_page_limit_and_first_page_error(store, monkeypatch):
    cursors = []

    def search(self, keyword, *, cursor, **kwargs):
        cursors.append(cursor)
        return page([clip(str(777000050 + cursor), 890)], cursor=cursor + 8)

    monkeypatch.setattr(doubao.TikHub, "search", search)
    result = doubao.refresh_rank(store, lambda *_: None, days=1)
    assert cursors == [0, 8, 16] and result["pages"] == 3 and result["has_more"]

    def malformed(self, keyword, **kwargs):
        return {"data": {"unexpected": []}}

    monkeypatch.setattr(doubao.TikHub, "search", malformed)
    with pytest.raises(TaskError, match="没有返回可读取的视频列表"):
        doubao.refresh_rank(store, lambda *_: None, days=1)
