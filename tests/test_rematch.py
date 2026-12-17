import asyncio
import json
import os
import re

import pytest

from cmm import rematch
from cmm.config import ModelSettings, Settings, SourcesSettings
from cmm.models import MaterialCandidate, Segment
from cmm.rematch import RematchError, clean_hint, parse_refined, rematch_segment, rematch_segment_plan

JOB_ID = "0123456789abcdef0123456789abcdef"
ENV_PATTERN = re.compile(r"(_API_KEY|_BASE_URL)$|^(PLANNER_MODEL|JUDGE_MODEL|PREFILTER_MODEL|EMBEDDING_MODEL|SCRIPTMATE_|PEXELS|PIXABAY|COVERR)")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in list(os.environ):
        if ENV_PATTERN.search(name):
            monkeypatch.delenv(name, raising=False)


def write_job(root):
    folder = root / JOB_ID
    folder.mkdir(parents=True)
    segment = {"id": 1, "text": "冰川融化和海平面上升", "visual_type": "data_card", "scene_type": "infographic",
               "narrative_subject": "glacier melt", "context_statement": "气候观测",
               "search_queries": ["server room technology"], "provider_queries": {"pexels": ["electric car charging station"]}}
    (folder / "analysis.json").write_text(json.dumps({"segments": [segment], "target_aspect": "9:16"}), encoding="utf-8")
    manifest = {"segments": [{
        "id": 1, "text": segment["text"], "chosen": None,
        "alternatives": [{"id": "old-1", "score": 0.1, "uri": "https://example.org/old.mp4"}],
    }]}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "input.json").write_text(json.dumps({"aspect": "9:16", "resolution": "1080", "top": 3, "media_type": "video"}), encoding="utf-8")
    (folder / "job.json").write_text(json.dumps({"job_id": JOB_ID, "status": "completed", "output_dir": str(folder)}), encoding="utf-8")
    return folder


def video(identifier, p_usable):
    candidate = MaterialCandidate(id=identifier, source_type="pexels", media_type="video",
                                  uri="https://example.org/" + identifier + ".mp4", width=1080, height=1920)
    candidate.relevance_score = p_usable
    candidate.quality_signals.update({"p_usable": p_usable, "rating_source": "rubric", "fit_statement": "冰川画面"})
    return candidate


def settings():
    model = ModelSettings(provider="compatible", model="test", api_key="test-only", base_url="https://example.org/v1")
    return Settings(planner_model=model, judge_model=model, sources=SourcesSettings(enabled=["pexels"]))


@pytest.fixture
def fakes(monkeypatch):
    calls = {"prompts": [], "searched": [], "scored": []}

    async def complete_json(self, prompt):
        calls["prompts"].append(prompt)
        return {"search_queries": ["glacier calving aerial", "冰川", "", 3, "sea level coastline"],
                "keywords_en": ["glacier"], "avoid_terms": ["server"], "visual_brief": "冰川崩塌航拍"}

    async def search(self, segment):
        calls["searched"].append(segment)
        return [video("old-1", 0.9), video("new-a", 0.4), video("new-b", 0.95),
                MaterialCandidate(id="img", source_type="pexels", media_type="image", uri="https://example.org/i.jpg")]

    class FakeScorer:
        async def score_candidates(self, segment, candidates):
            calls["scored"].append((segment, [item.id for item in candidates]))
            return candidates

    monkeypatch.setattr(rematch.LLMAnalyzer, "complete_json", complete_json)
    monkeypatch.setattr(rematch.StockSearchService, "search", search)
    monkeypatch.setattr(rematch, "build_scorer", lambda settings, cache: FakeScorer())
    return calls


def test_clean_hint_and_parse_refined():
    assert clean_hint("  冰川\n崩塌  航拍 ") == "冰川 崩塌 航拍"
    with pytest.raises(RematchError):
        clean_hint("长" * 201)
    refined = parse_refined({"search_queries": ["glacier aerial", "冰川", None, "Glacier Aerial", "x" * 90], "avoid_terms": ["服务器", "server"]})
    assert refined["search_queries"] == ["glacier aerial"]
    assert refined["avoid_terms"] == ["服务器", "server"]
    with pytest.raises(RematchError):
        parse_refined({"search_queries": ["只有中文"]})


def test_plan_uses_new_queries_media_and_hint():
    segment = Segment(id=1, text="冰川", visual_type="data_card", scene_type="infographic", context_statement="气候",
                      provider_queries={"pexels": ["server room technology"]}, avoid_terms=["cartoon"])
    refined = {"search_queries": ["glacier aerial"], "keywords_en": [], "avoid_terms": ["server"], "visual_brief": ""}
    plan = rematch_segment_plan(segment, refined, "要航拍", "video")
    assert plan.visual_type == "stock_video"
    assert plan.search_queries == ["glacier aerial"] and plan.provider_queries == {} and plan.shots == []
    assert plan.avoid_terms == ["cartoon", "server"]
    assert plan.context_statement == "气候；剪辑师补充要求：要航拍"
    assert rematch_segment_plan(segment, refined, "", "auto").visual_type == "stock_image"


def test_rematch_prepends_new_candidates_and_records_history(tmp_path, fakes):
    folder = write_job(tmp_path)
    result = asyncio.run(rematch_segment(folder, 1, settings(), str(tmp_path), hint="冰川崩塌的航拍"))

    assert result["added"] == ["new-b", "new-a"]
    assert result["queries"] == ["glacier calving aerial", "sea level coastline"]
    prompt = fakes["prompts"][0]
    assert "冰川崩塌的航拍" in prompt and "server room technology" in prompt and "只要视频" in prompt
    searched = fakes["searched"][0]
    assert searched.visual_type == "stock_video" and "剪辑师补充要求：冰川崩塌的航拍" in searched.context_statement
    # Already shown candidates and other media are not judged again.
    assert fakes["scored"][0][1] == ["new-a", "new-b"]

    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    alternatives = manifest["segments"][0]["alternatives"]
    assert [item["id"] for item in alternatives] == ["new-b", "new-a", "old-1"]
    assert alternatives[0]["rematch_round"] == 1 and alternatives[0]["p_usable"] == 0.95
    history = manifest["segments"][0]["rematches"]
    assert history[0]["hint"] == "冰川崩塌的航拍" and history[0]["added"] == ["new-b", "new-a"]
    assert "new-b" in (folder / "review.html").read_text(encoding="utf-8")

    asyncio.run(rematch_segment(folder, 1, settings(), str(tmp_path), media_type="video"))
    assert "glacier calving aerial" in fakes["prompts"][1]
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["segments"][0]["rematches"]) == 2


def test_rematch_rejects_unknown_segment_and_unfinished_job(tmp_path, fakes):
    folder = write_job(tmp_path)
    with pytest.raises(RematchError):
        asyncio.run(rematch_segment(folder, 9, settings(), str(tmp_path)))
    (folder / "manifest.json").unlink()
    with pytest.raises(RematchError):
        asyncio.run(rematch_segment(folder, 1, settings(), str(tmp_path)))


def test_rematch_endpoint(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from cmm.web.server import create_app

    config = tmp_path / "config.toml"
    config.write_text('[planner_model]\nprovider = "deepseek"\nmodel = "m"\napi_key = "k"\nbase_url = "https://example.org"\n'
                      '[judge_model]\nprovider = "deepseek"\nmodel = "m"\napi_key = "k"\nbase_url = "https://example.org"\n'
                      '[sources]\nenabled = ["nasa"]\n', encoding="utf-8")
    write_job(tmp_path / "out")
    calls = []

    async def fake_rematch(folder, segment_id, settings, data_dir, hint="", media_type=""):
        calls.append((segment_id, hint, media_type))
        return {"segment": {"id": segment_id}, "added": [], "queries": [], "warnings": []}

    monkeypatch.setattr("cmm.web.server.rematch_segment", fake_rematch)
    with TestClient(create_app(config, tmp_path / "out")) as client:
        url = "/api/jobs/" + JOB_ID + "/segments/1/rematch"
        assert client.post(url, json={"hint": "航拍", "media_type": "image"}).status_code == 200
        assert calls == [(1, "航拍", "image")]
        assert client.post(url, json={"hint": "长" * 201}).status_code == 422
        assert client.post(url, json={"media_type": "gif"}).status_code == 422
        assert client.post("/api/jobs/not-a-job/segments/1/rematch", json={}).status_code == 404
