import asyncio
import json

import httpx
import pytest

from cmm.cache import FileCache
from cmm.config import MatchingSettings, ModelSettings, Settings
from cmm.models import MaterialCandidate, Segment
from cmm.outputs.labels import _score_tier
from cmm.pipeline import _passes_score_gate
from cmm.rubric import RUBRIC_PROMPT, parse_distribution, rate_item
from cmm.scorer import SSR_RUBRIC, SemanticScorer, build_scorer


def model_settings():
    return ModelSettings(provider="compatible", model="test", api_key="test-only", base_url="https://example.org/v1", max_retries=1)


def candidate(identifier):
    return MaterialCandidate(id=identifier, source_type="commons", media_type="image", uri="https://example.org/" + identifier + ".jpg")


def install(monkeypatch, handler):
    monkeypatch.setattr("cmm.scorer.build_async_client", lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def reply(*items):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"scores": list(items)}, ensure_ascii=False)}}]})


def verdict(identifier, distribution, statement="画面和文案对得上。"):
    return {"id": identifier, "visible_evidence": "", "missing": [], "conflicts": [], "fit_statement": statement, "distribution": distribution}


@pytest.mark.parametrize("value, expected", [
    ([0, 0, 1, 2, 1], [0.0, 0.0, 1.0, 2.0, 1.0]),
    ({"1": 0, "2": 0, "3": 0.2, "4": 0.5, "5": 0.3}, [0.0, 0.0, 0.2, 0.5, 0.3]),
    ([0, 0, 0, 0], None),
    ([0, 0, 0, 0, 0], None),
    ([0, -0.1, 0.5, 0.3, 0.3], None),
    ([0, 0, "0.5", 0.3, 0.2], None),
    ([0, 0, True, 0, 0], None),
    ([0, 0, float("nan"), 0.5, 0.5], None),
    ("0.2,0.8", None),
])
def test_parse_distribution(value, expected):
    assert parse_distribution(value) == expected


def test_rate_item_normalizes_and_summarizes():
    item = {"distribution": [0, 0, 1, 2, 1]}
    assert rate_item(item)
    assert item["rating_source"] == "rubric"
    assert item["rating"]["distribution"] == [0.0, 0.0, 0.25, 0.5, 0.25]
    assert item["rating"]["p_usable"] == 0.75
    assert item["score"] == pytest.approx(0.75)
    assert "distribution" not in item
    assert not rate_item({"distribution": [1, 2]})


def test_rubric_prompt_shares_ssr_principles_and_defines_levels():
    shared = SSR_RUBRIC[:SSR_RUBRIC.index("对每个候选按顺序输出")]
    assert RUBRIC_PROMPT.startswith(shared)
    assert "5 档：" in RUBRIC_PROMPT and "distribution" in RUBRIC_PROMPT


def test_auto_scoring_without_embedding_builds_rubric_judge(tmp_path, monkeypatch):
    for name in ("EMBEDDING_MODEL_NAME", "EMBEDDING_MODEL_BASE_URL", "EMBEDDING_MODEL_API_KEY", "JUDGE_MODEL_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    scorer = build_scorer(Settings(judge_model=model_settings()), FileCache(str(tmp_path)))
    assert scorer.scoring_mode == "rubric"


def test_rubric_scorer_records_distribution(tmp_path, monkeypatch):
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        return reply(verdict("good", [0, 0, 0.1, 0.3, 0.6]), verdict("weak", [0.5, 0.3, 0.2, 0, 0], "画面和文案无关。"))

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), rubric=True)
    good, weak = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口装船"), [candidate("good"), candidate("weak")]))

    assert len(requests) == 1
    assert requests[0]["messages"][0]["content"] == RUBRIC_PROMPT
    assert scorer.scoring_mode == "rubric"
    assert good.quality_signals["rating_source"] == "rubric"
    assert good.quality_signals["score_method"] == "rubric_llm_judge"
    assert good.quality_signals["p_usable"] == pytest.approx(0.9)
    assert good.quality_signals["fit_statement"] == "画面和文案对得上。"
    assert good.match_level == "exact"
    assert weak.match_level == "generic"
    assert _score_tier(good) == "high"

    matching = MatchingSettings()
    segment = Segment(id=1, text="港口装船")
    assert _passes_score_gate(segment, good, matching)
    assert not _passes_score_gate(segment, weak, matching)


def test_rubric_scorer_retries_an_unusable_distribution(tmp_path, monkeypatch):
    replies = [reply(verdict("a", [0.5, 0.5])), reply(verdict("a", [0, 0, 0, 0.5, 0.5]))]

    def handler(request):
        return replies.pop(0)

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), rubric=True)
    (result,) = asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [candidate("a")]))
    assert not replies
    assert result.quality_signals["p_usable"] == pytest.approx(1.0)


def test_rubric_scorer_fails_without_fallback_when_distribution_never_arrives(tmp_path, monkeypatch):
    def handler(request):
        return reply({"id": "a", "fit_statement": "还行", "score": 0.8})

    install(monkeypatch, handler)
    scorer = SemanticScorer(model_settings(), FileCache(str(tmp_path)), rubric=True)
    with pytest.raises(ValueError):
        asyncio.run(scorer.score_candidates(Segment(id=1, text="港口"), [candidate("a")]))
