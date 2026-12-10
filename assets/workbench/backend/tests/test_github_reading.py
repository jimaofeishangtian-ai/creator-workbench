import json

import pytest

from app import github_reading as gh
from app.providers import TaskError


DAY = "2026-12-10"
ITEM = {
    "id": "repo-1",
    "source": "github",
    "title": "owner/repo",
    "url": "https://github.com/owner/repo",
    "summary": "A local video editor",
    "creator_reason": "开源视频剪辑工具",
    "published_at": None,
    "first_seen_at": "2026-12-10T07:00:00+08:00",
}


@pytest.fixture
def digest(store):
    report = {
        "schema_version": 1, "date": DAY, "status": "ok",
        "window_start": "2026-12-09T08:10:00+08:00",
        "window_end": "2026-12-10T08:10:00+08:00",
        "items": [ITEM, {**ITEM, "id": "external", "source": "aihot", "url": "https://example.org/post"}],
    }
    folder = store.root / "ai-hotspots"
    folder.mkdir()
    (folder / f"{DAY}.json").write_text(json.dumps(report), encoding="utf-8")


def test_existing_report_uses_chinese_preview_and_queues_unique_reading(client, store, digest):
    gh.save_preview(store, "owner/repo", {"summary": "在电脑上剪辑视频", "reason": "可对比导入和导出流程"})
    items = client.get("/api/ai-hotspots").json()["digest"]["items"]
    assert items[0]["chinese_preview"]["summary"] == "在电脑上剪辑视频"
    assert items[0]["github_reading"]
    assert "github_reading" not in items[1]
    route = f"/api/ai-hotspots/github?date={DAY}&identity="
    assert client.get(route + "repo-1").json()["job"] is None
    assert client.post(route + "external").status_code == 404
    for _ in range(2):
        res = client.post(route + "repo-1")
        assert res.status_code == 200
        assert res.json()["job"]["status"] == "queued"
    assert store.one("SELECT COUNT(*) n FROM jobs WHERE kind=?", (gh.JOB,))["n"] == 1


def test_full_translation_resumes_successful_parts_and_preserves_code(client, store, digest, monkeypatch):
    def readme(_):
        parser = gh.ReadmeHTML()
        parser.feed('<article class="markdown-body"><h1>Getting started</h1>'
                    '<a href="javascript:example()">Guide</a><script>UNWANTED</script>'
                    '<pre><code>npm run example\n</code></pre>'
                    '<p>Full final paragraph here</p></article>')
        return parser.nodes

    monkeypatch.setattr(gh, "load_readme", readme)
    groups = gh.translation_groups
    monkeypatch.setattr(gh, "translation_groups", lambda units: (
        [entry] for batch in groups(units) for entry in batch
    ))
    expected = {"Getting started": "快速开始", "Guide": "指南", "Full final paragraph here": "这是结尾段落"}
    requests = []

    def fake_model(_self, _kind, source, _instructions, **_options):
        if "readme_excerpts" in source:
            requests.append("preview")
            return {"summary": "本地视频剪辑", "reason": "演示导出工作流", "operational_attack": False}
        original = source["lines"]["0"]
        requests.append(original)
        if original == "Full final paragraph here" and requests.count(original) == 1:
            return {"translations": {}}
        return {"translations": {"0": expected[original]}}

    monkeypatch.setattr(gh.DeepSeek, "json", fake_model)
    with pytest.raises(TaskError, match="部分段落"):
        gh.prepare_reading(store, DAY, ITEM["id"], lambda *_: None)
    gh.prepare_reading(store, DAY, ITEM["id"], lambda *_: None)
    gh.prepare_reading(store, DAY, ITEM["id"], lambda *_: None)
    assert requests == ["preview", "Getting started", "Guide", "Full final paragraph here", "Full final paragraph here"]
    result = client.get(f"/api/ai-hotspots/github?date={DAY}&identity=repo-1").json()
    assert result["document"]["status"] == "ready"
    assert list(gh.readme_text(result["document"]["nodes"])) == [
        "快速开始", "指南", "npm run example", "这是结尾段落"
    ]




def test_star_history_uses_rolling_day_buckets_and_does_not_invent_missing_data():
    from app import github_hotspot_insights as insights

    def week(day, counts):
        return {"week": int(insights.github_time(day).timestamp()), "days": counts}

    sampled = insights.github_time("2026-12-09T18:00:00Z")
    current = week("2026-12-06T00:00:00Z", [1, 2, 3, 4, 0, 0, 0])
    prev = week("2026-11-29T00:00:00Z", list(range(7)))
    older = week("2026-11-22T00:00:00Z", [10] * 7)
    assert insights.weekly_activity([current, prev, older], sampled, None) == (25, 36)
    assert insights.weekly_activity([current, prev], sampled, None) == (25, None)
    assert insights.weekly_activity([current], sampled, sampled) == (10, 0)


def test_github_skill_release_and_stats_rank_are_distinct(client, store, digest, monkeypatch):
    import httpx

    from app import github_hotspot_insights as insights

    def public_api(request):
        path = request.url.path
        assert request.url.host == "api.github.com"
        if path.endswith("/releases"):
            return httpx.Response(200, json=[
                {"draft": True, "published_at": "2026-11-01T00:04:00Z", "tag_name": "draft"},
                {"published_at": "2026-12-08T00:04:00Z", "tag_name": "v2"},
                {"published_at": "2026-12-07T12:02:00Z", "tag_name": "v1"},
            ])
        if path.endswith("/stargazers/history"):
            week = int(insights.github_time("2026-12-06T00:00:00Z").timestamp())
            return httpx.Response(200, json=[{"week": week, "days": [1, 9, 2, 0, 0, 0, 0]}])
        return httpx.Response(200, json={
            "created_at": "2026-12-06T10:01:00Z", "stargazers_count": 89, "topics": ["agent-skills"],
        })

    class TestClock(insights.datetime):
        @classmethod
        def now(cls, tz=None):
            return insights.github_time("2026-12-09T20:00:00Z")

    monkeypatch.setattr(insights, "datetime", TestClock)
    with httpx.Client(transport=httpx.MockTransport(public_api)) as public:
        metrics = insights.fetch_metrics(public, ITEM, None, "")
    assert metrics["skill"]
    assert metrics["release_tag"] == "v1"
    assert metrics["release_at"] == "2026-12-07T12:02:00+00:00"
    assert metrics["stars_total"] == 89
    assert metrics["stars_week"] == 12

    def model(_self, _kind, _entries, _instructions, **_options):
        return {"ranking":[{"id":"0", "stars":4, "format":"短视频实测", "angle":"实测剪辑流程", "reason":"有可展示的前后对比"}]}

    monkeypatch.setattr(insights.DeepSeek, "json", model)
    priority = insights.rank_items(store, [{"id": "0"}])["0"]
    store.run("INSERT INTO github_hotspot_insights VALUES (?,?,?,?)",
              (DAY, "owner/repo", json.dumps(metrics), json.dumps(priority)))
    report = client.get("/api/ai-hotspots").json()["digest"]["items"]
    assert report[0]["github_metrics"]["stars_total"] == 89
    assert report[0]["github_recommendation"]["stars"] == 4
    assert "github_metrics" not in report[1]

