"""Second-round matching ("二次匹配") for one segment of a finished material package.

The planner writes a fresh set of search queries for the segment, steered by the
editor's optional hint and told which queries were already tried. The new
candidates are searched, scored by the configured judge (with the hint added to
the segment context), and prepended to that segment's alternatives in
manifest.json, so selection, ratings and exports work on them unchanged.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Dict, List, Optional

from cmm.analyzer import LLMAnalyzer
from cmm.cache import FileCache
from cmm.config import Settings
from cmm.fetcher import FallbackManager, StockSearchService
from cmm.models import MaterialCandidate, Segment
from cmm.outputs.html_review import build_review_html
from cmm.outputs.writer import _candidate_payload
from cmm.pipeline import _matching_for_run, _matching_media_preference, worth_showing
from cmm.scorer import build_scorer
from cmm.story_context import story_context_from_payload

MAX_HINT_CHARS = 200
MAX_QUERIES = 6
MAX_QUERY_CHARS = 80
MEDIA_PREFERENCES = ("auto", "video", "image")
MEDIA_LABELS = {"auto": "视频或图片都可以", "video": "只要视频", "image": "只要图片"}
STOCK_VISUAL_TYPES = {"stock_video", "stock_image"}
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_CJK = re.compile(r"[㐀-鿿]")


class RematchError(ValueError):
    """A re-match request that cannot run; the message is safe to show to the user."""


def clean_hint(hint: str) -> str:
    text = " ".join(_CONTROL_CHARS.sub(" ", str(hint or "")).split())
    if len(text) > MAX_HINT_CHARS:
        raise RematchError("补充要求最多 {0} 个字。".format(MAX_HINT_CHARS))
    return text


def build_refine_prompt(segment: Segment, hint: str, media_type: str, tried: List[str]) -> str:
    return "\n".join([
        "你在帮短视频剪辑师给一段文案重新找素材。上一轮搜到的素材不理想，请换一组搜索词。",
        "文案段落：" + segment.text,
        "叙事主体：" + (segment.narrative_subject or "（未标注）"),
        "语境：" + (segment.context_statement or "（未标注）"),
        "剪辑师的补充要求：" + (hint or "（没有补充，换一批不同角度、不同景别的画面）"),
        "需要的素材类型：" + MEDIA_LABELS[media_type],
        "上一轮已经用过的搜索词（不要重复，也不要只换个说法）：" + ("; ".join(tried[:20]) or "（无）"),
        "",
        "只输出 JSON，字段：",
        '- search_queries：3 到 6 个英文素材库搜索词，每个 2 到 5 个词，描述能拍到的具体画面',
        "- keywords_en：英文关键词数组",
        "- avoid_terms：需要排除的英文词数组，可为空",
        "- visual_brief：一句中文，描述想要的画面",
        '示例：{"search_queries": ["glacier calving aerial"], "keywords_en": ["glacier"], "avoid_terms": [], "visual_brief": "冰川崩塌的航拍"}',
    ])


def parse_refined(payload: Dict[str, object]) -> Dict[str, object]:
    queries = _clean_terms(payload.get("search_queries"), english_only=True)[:MAX_QUERIES]
    if not queries:
        raise RematchError("文案分析模型没有给出可用的英文搜索词，请换个说法再试。")
    return {
        "search_queries": queries,
        "keywords_en": _clean_terms(payload.get("keywords_en"), english_only=True)[:12],
        "avoid_terms": _clean_terms(payload.get("avoid_terms"), english_only=False)[:12],
        "visual_brief": str(payload.get("visual_brief") or "").strip()[:200],
    }


def _clean_terms(value: object, english_only: bool) -> List[str]:
    if not isinstance(value, list):
        return []
    terms: List[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        term = " ".join(item.split())
        if not term or len(term) > MAX_QUERY_CHARS or (english_only and _CJK.search(term)):
            continue
        if term.lower() not in {existing.lower() for existing in terms}:
            terms.append(term)
    return terms


def rematch_segment_plan(segment: Segment, refined: Dict[str, object], hint: str, media_type: str) -> Segment:
    """The segment as searched and judged this round: new queries, and the hint in its context."""
    visual_type = segment.visual_type
    if media_type in {"video", "image"}:
        visual_type = "stock_" + media_type
    elif visual_type not in STOCK_VISUAL_TYPES:
        visual_type = "stock_image" if segment.scene_type == "infographic" else "stock_video"
    context = segment.context_statement
    if hint:
        context = "{0}；剪辑师补充要求：{1}".format(context, hint) if context else "剪辑师补充要求：" + hint
    return segment.model_copy(update={
        "visual_type": visual_type,
        "scene_type": "b_roll" if segment.scene_type in {"talking_head", "text_card"} else segment.scene_type,
        "search_queries": refined["search_queries"],
        "keywords_en": refined["keywords_en"] or segment.keywords_en,
        "avoid_terms": list(dict.fromkeys([*segment.avoid_terms, *refined["avoid_terms"]])),
        "visual_brief": refined["visual_brief"] or segment.visual_brief,
        "context_statement": context,
        # Drop the first round's provider/shot queries so this round searches the new plan.
        "search_query_layers": {},
        "provider_queries": {},
        "shots": [],
    })


def _usable(candidate: MaterialCandidate) -> float:
    p_usable = candidate.quality_signals.get("p_usable")
    return float(p_usable) if p_usable is not None else candidate.relevance_score


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_json_atomic(path: Path, payload: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _load_job(folder: Path, segment_id: int):
    analysis = _read_json(folder / "analysis.json")
    manifest = _read_json(folder / "manifest.json")
    if not analysis or not manifest:
        raise RematchError("任务完成后才能二次匹配。")
    segment_data = next((item for item in analysis.get("segments", []) if item.get("id") == segment_id), None)
    manifest_segment = next((item for item in manifest.get("segments", []) if item.get("id") == segment_id), None)
    if segment_data is None or manifest_segment is None:
        raise RematchError("找不到这个段落。")
    job_input = _read_json(folder / "input.json") or {}
    segment = Segment(**segment_data)
    if not segment.story_context:
        segment = segment.model_copy(update={"story_context": story_context_from_payload(analysis, segment_id)})
    return segment, manifest, manifest_segment, job_input, analysis


async def rematch_segment(folder: Path, segment_id: int, settings: Settings, data_dir: str,
                          hint: str = "", media_type: str = "") -> dict:
    folder = Path(folder)
    hint = clean_hint(hint)
    segment, manifest, manifest_segment, job_input, analysis = _load_job(folder, segment_id)
    media = media_type or job_input.get("media_type") or "auto"
    if media not in MEDIA_PREFERENCES:
        raise RematchError("素材类型必须是 auto、video 或 image。")
    history = manifest_segment.get("rematches") or []
    tried = list(segment.search_queries) + [query for item in history for query in item.get("queries", [])]

    refined = parse_refined(await LLMAnalyzer(settings.planner_model).complete_json(
        build_refine_prompt(segment, hint, media, tried)))
    plan = rematch_segment_plan(segment, refined, hint, media)

    aspect = job_input.get("aspect") or analysis.get("target_aspect") or settings.matching.target_aspect
    matching = _matching_for_run(settings.matching, aspect, job_input.get("resolution") or "1080", media)
    cache = FileCache(settings.output.cache_dir or str(folder / "cache"))
    fallback = FallbackManager(mapping_path=str(Path(data_dir) / "keyword_mapping.json"),
                               generic_dir=str(Path(data_dir) / "generic_footage"))
    search = StockSearchService(settings.sources, matching, fallback, cache)
    existing = {item["id"] for item in [manifest_segment.get("chosen"), *(manifest_segment.get("alternatives") or [])]
                if item and item.get("id")}
    raw = [item for item in await search.search(plan) if item.id not in existing]
    raw = _matching_media_preference(raw, matching.media_type)

    scorer = build_scorer(settings, cache)
    scored = await scorer.score_candidates(plan, raw) if raw else []
    top = max(int(job_input.get("top") or settings.matching.top_results), 3)
    added = [candidate for candidate in sorted(scored, key=_usable, reverse=True) if worth_showing(candidate)][:top]

    round_number = len(history) + 1
    payloads = []
    for candidate in added:
        payload = _candidate_payload(candidate, role="alternative")
        payload["rematch_round"] = round_number
        payload["rematch_hint"] = hint
        payloads.append(payload)
    manifest_segment["alternatives"] = payloads + list(manifest_segment.get("alternatives") or [])
    manifest_segment["rematches"] = history + [{
        "round": round_number, "hint": hint, "media_type": media, "queries": refined["search_queries"],
        "added": [item["id"] for item in payloads], "searched": len(raw),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }]
    _write_json_atomic(folder / "manifest.json", manifest)
    (folder / "review.html").write_text(build_review_html(manifest, str(folder)), encoding="utf-8")
    return {"segment": manifest_segment, "added": [item["id"] for item in payloads],
            "queries": refined["search_queries"], "warnings": list(search.warnings) + list(getattr(scorer, "warnings", []))}
