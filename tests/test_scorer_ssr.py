import asyncio
import json
import shutil
import subprocess

import httpx
import pytest

from cmm.cache import FileCache
from cmm.config import ModelSettings, Settings, scoring_mode
from cmm.models import MaterialCandidate, Segment
from cmm.scorer import SSR_RUBRIC, DIRECT_RUBRIC, SemanticScorer
from cmm.ssr import summarize


class FakeSSR:
    def __init__(self, fail=False):
        self.fail = fail
        self.statements = []

    def signature(self):
        return {"anchors": "test", "temperature": 1.0, "epsilon": 0.0, "embedding": {"model": "fake", "base_url": "https://example.org"}}

    async def rate(self, statements):
        self.statements.extend(statements)
        if self.fail:
            raise httpx.ConnectError("embedding service down")
        return [summarize([0, 0, 0.1, 0.3, 0.6]) if "对得上" in text else summarize([0.6, 0.3, 0.1, 0, 0]) for text in statements]


def model_settings(**overrides):
    values = {"provider": "compatible", "model": "test", "api_key": "test-only", "base_url": "https://example.org/v1", "max_retries": 1}
    values.update(overrides)
    return ModelSettings(**values)


def candidate(identifier, **overrides):
    values = {"id": identifier, "source_type": "commons", "media_type": "image", "uri": "https://example.org/" + identifier + ".jpg"}
    values.update(overrides)
    return MaterialCandidate(**values)


def install(monkeypatch, handler):
    monkeypatch.setattr("cmm.scorer.build_async_client", lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def verdict(identifier, statement, rating=4, **extra):
    item = {"id": identifier, "visible_evidence": "", "missing": [], "conflicts": [], "fit_statement": statement, "rating": rating}
    item.update(extra)
    return item


def reply(*items):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"scores": list(items)}, ensure_ascii=False)}}]})


def test_ssr_scorer_writes_statement_first_and_maps_distribution(tmp_path, monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        text = json.dumps(body["messages"][1]["content"], ensure_ascii=False)
        identifier = "asset-a" if "asset-a" in text else "asset-b"
        statement = "画面和文案对得上，可以直接用。" if identifier == "asset-a" else "画面和文案无关。"
        return reply(verdict(identifier, statement, rating=5 if identifier == "asset-a" else 1))

    install(monkeypatch, handler)
    ssr = FakeSSR()
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), ssr=ssr)
    good, bad = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口装船"), [candidate("asset-a"), candidate("asset-b")]))

    # Independent scoring: one candidate per request, rubric in the system message.
    assert len(requests) == 2
    assert all(body["messages"][0]["content"] == SSR_RUBRIC for body in requests)
    assert scorer.scoring_mode == "ssr"

    signals = good.quality_signals
    assert signals["rating_source"] == "ssr"
    assert signals["score_method"] == "ssr_llm_judge"
    assert signals["fit_statement"] == "画面和文案对得上，可以直接用。"
    assert signals["p_usable"] == pytest.approx(0.9)
    assert len(signals["score_distribution"]) == 5
    assert signals["direct_score"] == 1.0
    assert good.relevance_score == pytest.approx(summarize([0, 0, 0.1, 0.3, 0.6]).score, abs=1e-3)
    assert bad.quality_signals["p_usable"] == 0.0
    assert bad.relevance_score < good.relevance_score
    assert sorted(ssr.statements) == sorted(["画面和文案对得上，可以直接用。", "画面和文案无关。"])


def test_ssr_scorer_asks_again_when_statement_missing(tmp_path, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return reply({"id": "asset-a", "score": 0.9, "reason": "good"})
        return reply(verdict("asset-a", "画面和文案对得上。"))

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(max_retries=1), FileCache(str(tmp_path)), ssr=FakeSSR())
    result = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [candidate("asset-a")]))
    assert len(calls) == 2
    assert result[0].quality_signals["rating_source"] == "ssr"


def test_ssr_failure_stops_without_fallback(tmp_path, monkeypatch):
    install(monkeypatch, lambda request: reply(verdict("asset-a", "画面和文案对得上。")))
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), ssr=FakeSSR(fail=True))
    with pytest.raises(httpx.ConnectError):
        asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [candidate("asset-a")]))


def test_ssr_failure_with_fallback_uses_direct_rating_and_skips_cache(tmp_path, monkeypatch):
    install(monkeypatch, lambda request: reply(verdict("asset-a", "画面和文案对得上。", rating=4)))
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), ssr=FakeSSR(fail=True), allow_fallback=True)
    result = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [candidate("asset-a")]))
    assert result[0].relevance_score == pytest.approx(0.75)
    assert result[0].quality_signals["score_method"].endswith("_direct")
    assert list((tmp_path / "judge").glob("*.json")) == []


def test_ssr_results_are_cached(tmp_path, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return reply(verdict("asset-a", "画面和文案对得上。"))

    install(monkeypatch, handler)
    cache = FileCache(str(tmp_path))
    segment = Segment(id=1, text="港口")
    asyncio.run(SemanticScorer(model_settings(), cache, ssr=FakeSSR()).score_candidates(segment, [candidate("asset-a")]))
    again = asyncio.run(SemanticScorer(model_settings(), cache, ssr=FakeSSR()).score_candidates(segment, [candidate("asset-a")]))
    assert len(calls) == 1
    assert again[0].quality_signals["rating_source"] == "ssr"


def test_direct_scorer_keeps_rubric_and_batches(tmp_path, monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        return reply(*({"id": "asset-" + letter, "score": 0.7, "reason": "ok"} for letter in "abc"))

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)))
    result = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [candidate("asset-" + letter) for letter in "abc"]))
    assert len(requests) == 1
    assert requests[0]["messages"][0]["content"] == DIRECT_RUBRIC
    assert scorer.scoring_mode == "direct"
    assert all(item.quality_signals.get("rating_source") is None for item in result)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_video_candidates_are_judged_from_a_frame_grid(tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x180:rate=10", "-pix_fmt", "yuv420p", str(clip)], check=True)
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return reply(verdict("clip", "画面和文案对得上。", visible_evidence="四帧都是彩色测试图案"))

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(supports_vision=True, image_transport="inline"), FileCache(str(tmp_path / "cache")),
                            allow_vision=True, ssr=FakeSSR(), video_frames=4)
    video = candidate("clip", media_type="video", uri=str(clip))
    result = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [video]))
    content = requests[0]["messages"][1]["content"]
    images = [part["image_url"]["url"] for part in content if part.get("type") == "image_url"]
    assert len(images) == 1 and images[0].startswith("data:image/jpeg;base64,")
    assert any("4 frames" in part.get("text", "") for part in content)
    assert result[0].quality_signals["evidence_scope"] == "video_frames"
    assert result[0].quality_signals["score_method"] == "ssr_vision_judge"


def test_scoring_mode_resolution(tmp_path, monkeypatch):
    for name in ("EMBEDDING_MODEL_NAME", "EMBEDDING_MODEL_BASE_URL", "EMBEDDING_MODEL_API_KEY", "SCRIPTMATE_JUDGE_SCORING", "JUDGE_MODEL_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    assert scoring_mode(Settings()) == "rubric"
    config = tmp_path / "config.toml"
    config.write_text('[embedding_model]\nmodel = "text-embedding-v4"\nbase_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"\n', encoding="utf-8")
    assert scoring_mode(Settings.from_file(str(config))) == "ssr"
    config.write_text(config.read_text(encoding="utf-8") + '\n[judge]\nscoring = "direct"\n', encoding="utf-8")
    assert scoring_mode(Settings.from_file(str(config))) == "direct"
    config.write_text('[judge]\nscoring = "rubric"\n', encoding="utf-8")
    assert scoring_mode(Settings.from_file(str(config))) == "rubric"
    config.write_text('[judge]\nscoring = "ssr"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        scoring_mode(Settings.from_file(str(config)))


def test_dashscope_key_is_only_borrowed_for_dashscope_urls(tmp_path, monkeypatch):
    for name in ("EMBEDDING_MODEL_NAME", "EMBEDDING_MODEL_BASE_URL", "EMBEDDING_MODEL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dashscope-test-key")
    config = tmp_path / "config.toml"
    config.write_text('[embedding_model]\nmodel = "bge-m3"\nbase_url = "https://api.siliconflow.cn/v1"\n', encoding="utf-8")
    assert Settings.from_file(str(config)).embedding_model.api_key == ""
    config.write_text('[embedding_model]\nmodel = "text-embedding-v4"\nbase_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"\n', encoding="utf-8")
    assert Settings.from_file(str(config)).embedding_model.api_key == "dashscope-test-key"


def test_judge_is_told_when_a_candidate_needs_cropping(tmp_path, monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(json.dumps(body["messages"][1]["content"], ensure_ascii=False))
        identifier = "wide" if "wide" in requests[-1] else "tall"
        return reply(verdict(identifier, "画面和文案对得上，可以直接用。"))

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), ssr=FakeSSR())
    wide = candidate("wide", media_type="video", width=1920, height=1080)
    wide.quality_signals.update({"needs_crop": True, "crop_note": "原片 1920×1080，成片 9:16 需居中裁切"})
    asyncio.run(scorer.score_candidates(Segment(id=1, text="小行星"), [wide, candidate("tall", media_type="video", width=1080, height=1920)]))

    wide_request = next(text for text in requests if "wide" in text)
    tall_request = next(text for text in requests if "tall" in text)
    assert "framing=原片 1920×1080，成片 9:16 需居中裁切" in wide_request
    assert "framing=" not in tall_request
