from datetime import datetime, timedelta, timezone

from app.db import encode, now
from app.providers import TaskError
from app.viral_search import run_search


def test_viral_search_keeps_only_relevant_recent_videos_and_saves_explicitly(client, store, monkeypatch):
    stamp = int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp())

    def item(identity, title, likes, *, published=stamp, images=None):
        return {
            "aweme_id": identity, "desc": title, "create_time": published,
            "statistics": {"digg_count": likes}, "images": images,
        }

    best = item("700001", "Gemini4 Neon 实测", 21000)
    responses = {
        "Gemini": [
            best, item("700002", "Gemini 入门", 300),
            item("700003", "无关作品", 99000),
            item("700004", "Gemini 旧发布", 87654, published=stamp - 86400 * 8),
            item("700005", "Gemini 图文", 43800, images=[{}]),
            item("700006", "Gemini 未知赞数", None),
        ],
        "反重力": [best, item("700007", "反重力上手", 13000)],
    }
    pricing = store.settings()["pricing"]
    store.set("pricing", {**pricing, "confirmed": True})
    store.set("data_pricing_confirmed", True)
    monkeypatch.setattr("app.viral_search.get_secret", lambda *_: "fixture-key")
    monkeypatch.setattr("app.viral_search.DeepSeek.json", lambda *_args, **_kwargs: {
        "platform": "douyin", "days": 7, "min_likes": 10000,
        "keywords": ["Gemini", "gemini", "反重力", "Neon"],
        "match_terms": ["Gemini 4 Neon", "Gemini", "反重力"],
    })
    requested = []

    def search(_api, keyword, **kwargs):
        requested.append(keyword)
        assert kwargs == {"sort_type": "1", "publish_time": "7", "content_type": "1"}
        if keyword == "Neon":
            raise TaskError("provider_error", "Fixture query failed")
        return {"data": {"aweme_list": responses[keyword]}}

    monkeypatch.setattr("app.viral_search.TikHub.search", search)
    body = {"kind": "viral_search", "payload": {"prompt": "  最近一周 Gemini 和反重力的一万赞视频 "}}
    initial = client.post("/api/jobs", json=body)
    assert initial.status_code == 200
    job = initial.json()["job_id"]
    assert client.post("/api/jobs", json=body).json()["job_id"] == job

    result = run_search(store, body["payload"]["prompt"], lambda *_: None)
    assert requested == ["Gemini", "反重力", "Neon"]
    assert result["qualified_count"] == 2
    assert [row["id"] for row in result["items"]] == ["700001", "700007", "700002", "700006"]
    assert result["failed_keywords"] == [{"keyword": "Neon", "message": "Fixture query failed"}]
    assert store.one("SELECT COUNT(*) AS n FROM videos")["n"] == 0
    store.run("UPDATE jobs SET status='attention',result=?,updated_at=? WHERE id=?", (encode(result), now(), job))

    assert client.get("/api/viral-search/latest").json()["job"]["id"] == job
    save = f"/api/viral-search/{job}/videos/700001/save"
    assert client.post(save, json={}).json() == {"id": "700001", "saved": True}
    assert client.patch("/api/videos/700001", json={"title": "我的标题"}).status_code == 200
    assert client.post(save, json={}).status_code == 200
    assert store.one("SELECT title, state FROM videos WHERE id='700001'") == {"title": "我的标题", "state": "备选"}
    assert client.get(f"/api/jobs/{job}").json()["result"]["items"][0]["saved"]
    assert client.get("/api/discovery?mode=saved").json()["items"][0]["id"] == "700001"
    assert client.post(save.replace("700001", "700003"), json={}).status_code == 404
    store.run("UPDATE jobs SET status='succeeded' WHERE id=?", (job,))
    assert client.post("/api/jobs", json=body).json() == {"job_id": job, "cached": True}
