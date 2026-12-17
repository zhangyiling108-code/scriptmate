"""Regression tests for keyword rules that injected unrelated queries (dinosaur script, 2026-12)."""
import asyncio
import json

import pytest

from cmm.analyzer.llm_analyzer import LLMAnalyzer
from cmm.config import ModelSettings
from cmm.fetcher.query_planner import candidate_matches_avoid_terms, contains_hint, enrich_segment_plan
from cmm.models import Segment

UNRELATED = {"data center server racks", "electric vehicle battery production", "technology manufacturing",
             "greenhouse agriculture", "crop field irrigation", "modern farm machinery"}


@pytest.mark.parametrize("blob, hint, expected", [
    ("prehistoric sea level rise", "ev", False),
    ("food chain collapse", "ai", False),
    ("thin clay layer rock outcrop", "crop", False),
    ("an important report", "port", False),
    ("ev battery plant", "ev", True),
    ("new ai chip", "ai", True),
    ("cars at the port", "port", True),
    ("u.s. policy", "u.s.", True),
    ("新能源汽车出口", "新能源汽车", True),
])
def test_latin_hints_match_whole_words_only(blob, hint, expected):
    assert contains_hint(blob, hint) is expected


def test_dinosaur_segments_get_no_domain_rule_queries():
    for text, queries in [
        ("食物链从最底层开始崩塌", ["food chain collapse plants withering"]),
        ("阿尔瓦雷茨父子发现了铱异常", ["thin clay layer rock outcrop", "geologist examining rock strata"]),
        ("气温骤降，海平面上升", ["sea level change coastline"]),
    ]:
        segment = Segment(id=1, text=text, search_queries=list(queries), keywords_en=["dinosaur extinction"])
        enrich_segment_plan(segment)
        assert not UNRELATED & set(segment.search_queries)
        assert "server room technology" not in segment.provider_queries.get("pexels", [])


def test_domain_rules_still_fire_for_their_topics():
    segment = Segment(id=1, text="新能源汽车出口增长", search_queries=["electric vehicle export"])
    enrich_segment_plan(segment)
    assert "electric vehicle battery production" in segment.search_queries


def test_avoid_terms_match_whole_words():
    segment = Segment(id=1, text="汽车", avoid_terms=["toy"])
    assert not candidate_matches_avoid_terms(segment, "toyota factory line")
    assert candidate_matches_avoid_terms(segment, "plastic toy car")


def analyze(monkeypatch, segments, text):
    async def fake_request_completion(self, prompt):
        return json.dumps({"segments": segments, "overall_style": "documentary", "target_aspect": "9:16"}, ensure_ascii=False)

    monkeypatch.setattr(LLMAnalyzer, "_request_completion", fake_request_completion)
    analyzer = LLMAnalyzer(ModelSettings(provider="deepseek", model="m", api_key="x", base_url="https://example.com"))
    return asyncio.run(analyzer.analyze(text, "9:16")).segments


def stock(index, text, queries):
    return {"id": index, "text": text, "visual_type": "stock_video", "scene_type": "b_roll", "search_queries": queries,
            "keywords_en": queries[:1], "context_tags": ["paleontology"]}


def test_one_passing_place_name_does_not_tag_every_segment(monkeypatch):
    segments = [stock(1, "六千六百万年前，霸王龙在河边饮水。", ["tyrannosaurus river"]),
                stock(2, "一颗小行星冲向地球。", ["asteroid approaching earth"]),
                stock(3, "在美国北达科他州发现了鱼类化石。", ["fish fossil"])]
    result = analyze(monkeypatch, segments, "六千六百万年前，霸王龙在河边饮水。一颗小行星冲向地球。在美国北达科他州发现了鱼类化石。")
    for segment in result[:2]:
        assert "united states" not in [tag.lower() for tag in segment.context_tags]
        assert not any("united states" in query.lower() for query in segment.search_queries)


def test_data_card_without_queries_searches_with_planner_keywords(monkeypatch):
    card = {"id": 1, "text": "这场浩劫中，地球上大约四分之三的物种灭绝了。", "visual_type": "data_card",
            "scene_type": "infographic", "search_queries": [], "keywords_en": ["mass extinction", "species loss"],
            "card_text": "≈75%"}
    (segment,) = analyze(monkeypatch, [card], card["text"])
    assert segment.search_queries[:2] == ["mass extinction", "species loss"]
    assert "documentary footage" not in segment.search_queries


# The planner's plan is authoritative for every topic: no topic tables, default avoid terms
# or script-wide guesses are laid over it. These scripts are deliberately unrelated to each other.
@pytest.mark.parametrize("text, queries", [
    ("杭州灵隐寺的清晨，僧人在大殿前扫地。", ["monk sweeping temple courtyard morning"]),
    ("新人在海边举行婚礼，亲友抛撒花瓣。", ["beach wedding ceremony petals"]),
    ("这款 AI 芯片让手机拍照更清晰。", ["smartphone camera ai chip close up"]),
    ("孩子们在客厅里搭积木玩具。", ["children building toy blocks living room"]),
])
def test_planner_plans_are_not_overridden_for_any_topic(monkeypatch, text, queries):
    (segment,) = analyze(monkeypatch, [stock(1, text, queries)], text)
    assert segment.search_queries[0] == queries[0]
    assert not UNRELATED & set(segment.search_queries)
    # Default avoid terms (temple, wedding, toy...) would filter out the right footage for these scripts.
    assert segment.avoid_terms == []
    assert segment.provider_queries == {}


def test_media_preference_turns_planned_cards_into_searches(monkeypatch):
    card = {"id": 1, "text": "恐龙统治地球一亿六千多万年。", "visual_type": "data_card", "scene_type": "infographic",
            "search_queries": ["dinosaur 3d animation"], "keywords_en": ["dinosaur era"], "card_text": "1.6 亿年"}

    async def fake_request_completion(self, prompt):
        assert "video clips only" in prompt
        return json.dumps({"segments": [card]}, ensure_ascii=False)

    monkeypatch.setattr(LLMAnalyzer, "_request_completion", fake_request_completion)
    analyzer = LLMAnalyzer(ModelSettings(provider="deepseek", model="m", api_key="x", base_url="https://example.com"))
    (segment,) = asyncio.run(analyzer.analyze(card["text"], "9:16", "video")).segments
    assert segment.visual_type == "stock_video" and segment.scene_type == "b_roll" and segment.card_text == ""


def test_heuristic_fallback_keeps_topic_rules():
    analyzer = LLMAnalyzer(ModelSettings(provider="deepseek", model="m", api_key="", base_url=""))
    (segment,) = analyzer._heuristic_analyze("新能源汽车出口增长。", "9:16").segments
    assert "electric vehicle battery production" in segment.search_queries
