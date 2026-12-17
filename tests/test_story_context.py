import asyncio
import json

import httpx

from cmm.cache import FileCache
from cmm.config import ModelSettings, Settings
from cmm.models import AnalysisResult, MaterialCandidate, Segment
from cmm.pipeline import worth_showing
from cmm.scorer import SemanticScorer
from cmm.story_context import story_context_from_payload, with_story_context


def analysis(style="Prehistoric documentary; realistic CGI for dinosaurs"):
    segments = [Segment(id=index, text=text) for index, text in enumerate(["霸王龙在河边饮水。", "小行星冲向地球。", "撞击掀起海啸。"], start=1)]
    return AnalysisResult(segments=segments, overall_style=style)


def test_each_segment_gets_the_film_style_and_its_neighbours():
    result = with_story_context(analysis())
    first, middle, last = (segment.story_context for segment in result.segments)
    assert "全片风格与语境：Prehistoric documentary" in middle
    assert "上一段：霸王龙在河边饮水。" in middle and "下一段：撞击掀起海啸。" in middle
    assert "上一段" not in first and "下一段：小行星冲向地球。" in first
    assert "下一段" not in last


def test_story_context_does_not_mutate_the_input_and_skips_fallback_styles():
    source = analysis(style="heuristic fallback")
    result = with_story_context(source)
    assert all(segment.story_context == "" for segment in source.segments)
    assert "全片风格" not in result.segments[1].story_context


def test_saved_jobs_without_the_field_get_context_from_analysis_json():
    payload = analysis().model_dump()
    assert "上一段：小行星冲向地球。" in story_context_from_payload(payload, 3)
    assert story_context_from_payload(payload, 99) == ""


def test_judge_brief_carries_story_context_and_ideal_shot(tmp_path, monkeypatch):
    seen = []

    def handler(request):
        seen.append(json.dumps(json.loads(request.content)["messages"][1]["content"], ensure_ascii=False))
        item = {"id": "a", "visible_evidence": "", "missing": [], "conflicts": [], "fit_statement": "合适。", "distribution": [0, 0, 0.1, 0.4, 0.5]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"scores": [item]}, ensure_ascii=False)}}]})

    monkeypatch.setattr("cmm.scorer.build_async_client", lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    settings = ModelSettings(provider="compatible", model="test", api_key="test-only", base_url="https://example.org/v1", max_retries=1)
    segment = with_story_context(analysis()).segments[1].model_copy(update={"visual_brief": "asteroid approaching Earth, CGI"})
    candidate = MaterialCandidate(id="a", source_type="pexels", media_type="video", uri="https://example.org/a.mp4")
    asyncio.run(SemanticScorer(settings, FileCache(str(tmp_path)), rubric=True).score_candidates(segment, [candidate]))
    assert "本段理想画面：asteroid approaching Earth, CGI" in seen[0]
    assert "上一段：霸王龙在河边饮水。" in seen[0] and "全片风格与语境" in seen[0]


def test_clearly_unusable_alternatives_are_hidden():
    def candidate(p_usable):
        item = MaterialCandidate(id=str(p_usable), source_type="pexels", media_type="video", uri="https://example.org/x.mp4")
        if p_usable is not None:
            item.quality_signals["p_usable"] = p_usable
        return item
    assert not worth_showing(candidate(0.05))
    assert worth_showing(candidate(0.2)) and worth_showing(candidate(0.6))
    assert worth_showing(candidate(None))


def _write_config(tmp_path, prefilter_base_url):
    config = tmp_path / "config.toml"
    config.write_text(
        '[judge_model]\nprovider = "deepseek"\nmodel = "deepseek-flash"\napi_key = "judge-test-key"\nbase_url = "https://api.deepseek.com"\n\n'
        '[prefilter_model]\nprovider = "deepseek"\nmodel = "deepseek-v4-flash"\nbase_url = "' + prefilter_base_url + '"\n',
        encoding="utf-8",
    )
    return str(config)


def test_prefilter_on_the_judges_service_reuses_the_judge_key(tmp_path, monkeypatch):
    for name in ("PREFILTER_MODEL_API_KEY", "PREFILTER_MODEL_PROVIDER", "PREFILTER_MODEL_BASE_URL", "JUDGE_MODEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY", "JUDGE_MODEL_BASE_URL", "DEEPSEEK_BASE_URL", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    assert Settings.from_file(_write_config(tmp_path, "https://api.deepseek.com/")).prefilter_model.api_key == "judge-test-key"
    assert Settings.from_file(_write_config(tmp_path, "https://other.example.org/v1")).prefilter_model.api_key == ""


def _rubric_reply(identifier):
    item = {"id": identifier, "visible_evidence": "", "missing": [], "conflicts": [], "fit_statement": "合适。", "distribution": [0, 0, 0.1, 0.4, 0.5]}
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"scores": [item]}, ensure_ascii=False)}}]})


def _broken_reply():
    return httpx.Response(200, json={"choices": [{"message": {"content": '{"scores": [{"id": "a" "fit_statement": "坏的"}]}'}}]})


def _judge(tmp_path, monkeypatch, handler):
    monkeypatch.setattr("cmm.scorer.build_async_client", lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    settings = ModelSettings(provider="compatible", model="test", api_key="test-only", base_url="https://example.org/v1", max_retries=1)
    return SemanticScorer(settings, FileCache(str(tmp_path)), rubric=True, batch_size=1)


def _clip(identifier):
    return MaterialCandidate(id=identifier, source_type="pexels", media_type="video", uri="https://example.org/" + identifier + ".mp4")


def test_malformed_judge_json_is_asked_again(tmp_path, monkeypatch):
    calls = []
    def handler(request):
        calls.append(1)
        return _broken_reply() if len(calls) == 1 else _rubric_reply("a")
    scored = asyncio.run(_judge(tmp_path, monkeypatch, handler).score_candidates(Segment(id=1, text="小行星"), [_clip("a")]))
    assert [candidate.id for candidate in scored] == ["a"] and len(calls) == 2


def test_a_candidate_the_judge_keeps_breaking_is_skipped_not_fatal(tmp_path, monkeypatch):
    def handler(request):
        return _broken_reply() if '"bad"' in request.content.decode("utf-8") or "id=bad" in request.content.decode("utf-8") else _rubric_reply("good")
    scorer = _judge(tmp_path, monkeypatch, handler)
    scored = asyncio.run(scorer.score_candidates(Segment(id=1, text="小行星"), [_clip("good"), _clip("bad")]))
    assert [candidate.id for candidate in scored] == ["good"]
    assert scorer.warnings == ["评分模型对 1 个候选没有返回可用结果（ValueError），已跳过"]


def test_judge_failing_on_everything_still_fails_the_run(tmp_path, monkeypatch):
    import pytest
    def handler(request):
        return httpx.Response(401, request=request)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(_judge(tmp_path, monkeypatch, handler).score_candidates(Segment(id=1, text="小行星"), [_clip("a"), _clip("b")]))


def test_styled_queries_are_also_searched_without_style_words():
    from cmm.fetcher.query_planner import plain_variant, with_plain_variants
    assert plain_variant("asteroid impact ocean CGI") == "asteroid impact ocean"
    assert plain_variant("asteroid approaching Earth 3D render") == "asteroid approaching Earth"
    assert plain_variant("dinosaur CGI") == ""
    assert plain_variant("geologist examining rock layers") == ""
    assert with_plain_variants(["asteroid impact ocean CGI", "sparrow on windowsill"]) == [
        "asteroid impact ocean CGI", "asteroid impact ocean", "sparrow on windowsill",
    ]


def test_a_hanging_video_download_falls_back_to_the_cover(tmp_path, monkeypatch):
    import cmm.scorer as scorer_module
    monkeypatch.setattr(scorer_module, "FRAME_SAMPLING_SECONDS", 0.05)
    seen = []

    def handler(request):
        seen.append(json.dumps(json.loads(request.content)["messages"][1]["content"], ensure_ascii=False))
        item = {"id": "a", "visible_evidence": "封面：小行星", "missing": [], "conflicts": [], "fit_statement": "合适。", "distribution": [0, 0, 0.1, 0.4, 0.5]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"scores": [item]}, ensure_ascii=False)}}]})

    monkeypatch.setattr("cmm.scorer.build_async_client", lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    settings = ModelSettings(provider="compatible", model="vision", api_key="test-only", base_url="https://example.org/v1",
                             supports_vision=True, image_transport="url", max_retries=0)
    scorer = SemanticScorer(settings, FileCache(str(tmp_path)), rubric=True, allow_vision=True, video_frames=4, batch_size=1)

    async def hang(candidate):
        await asyncio.Event().wait()
    monkeypatch.setattr(scorer, "_video_frame_grid", hang)
    clip = MaterialCandidate(id="a", source_type="pixabay", media_type="video", uri="https://example.org/a.mp4", thumbnail_url="https://example.org/a.jpg")
    scored = asyncio.run(asyncio.wait_for(scorer.score_candidates(Segment(id=1, text="小行星"), [clip]), 5))
    assert scored[0].quality_signals["evidence_scope"] == "video_thumbnail"
    assert "https://example.org/a.jpg" in seen[0]
