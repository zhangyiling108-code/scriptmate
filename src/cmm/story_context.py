"""Whole-script context for judging one segment: the film's style and the segments around it.

A segment judged on its own text accepts footage that fits the words but not the story
(modern scenes in a prehistoric film, a clip that breaks the line of the narration).
"""
from __future__ import annotations

from typing import Dict, List, Sequence

from cmm.models import AnalysisResult, Segment

NEIGHBOR_TEXT_LIMIT = 120


def _clip(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= NEIGHBOR_TEXT_LIMIT else text[:NEIGHBOR_TEXT_LIMIT] + "…"


def story_context_for(texts: Sequence[str], index: int, overall_style: str) -> str:
    lines: List[str] = []
    style = " ".join(str(overall_style or "").split())
    if style and not style.startswith("heuristic fallback"):
        lines.append("全片风格与语境：" + style)
    if index > 0:
        lines.append("上一段：" + _clip(texts[index - 1]))
    if index + 1 < len(texts):
        lines.append("下一段：" + _clip(texts[index + 1]))
    return "\n".join(lines)


def with_story_context(analysis: AnalysisResult) -> AnalysisResult:
    """Return a copy of the analysis whose segments carry their story context."""
    texts = [segment.text for segment in analysis.segments]
    segments = [
        segment.model_copy(update={"story_context": story_context_for(texts, index, analysis.overall_style)})
        for index, segment in enumerate(analysis.segments)
    ]
    return analysis.model_copy(update={"segments": segments})


def story_context_from_payload(analysis: Dict, segment_id: int) -> str:
    """Story context for a segment of a saved analysis.json (jobs written before the field existed)."""
    segments = analysis.get("segments", []) or []
    texts = [str(item.get("text", "")) for item in segments]
    for index, item in enumerate(segments):
        if item.get("id") == segment_id:
            return story_context_for(texts, index, str(analysis.get("overall_style", "")))
    return ""
