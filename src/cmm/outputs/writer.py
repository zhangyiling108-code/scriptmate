from __future__ import annotations

import csv
from pathlib import Path

from cmm.models import MatchResult, model_dump_compat
from cmm.outputs.labels import (
    asset_class,
    confidence_band,
    crop_risk,
    duration_fit,
    orientation_label,
    quality_tier,
    resolution_label,
    review_priority,
    review_rank,
    rhythm_tag,
    selection_tag,
    source_label,
    use_status,
)
from cmm.outputs.html_review import build_review_html
from cmm.outputs.report import build_report
from cmm.utils.files import ensure_dir, write_json


def write_match_outputs(result: MatchResult, output_dir: str) -> None:
    target = ensure_dir(output_dir)
    manifest = _build_manifest(result)
    write_json(str(Path(target) / "analysis.json"), model_dump_compat(result.analysis))
    write_json(str(Path(target) / "manifest.json"), manifest)
    Path(target, "summary.md").write_text(build_report(result), encoding="utf-8-sig")
    Path(target, "review.html").write_text(build_review_html(manifest, str(target)), encoding="utf-8")
    _write_attributions(result, Path(target) / "attributions.md")
    _write_segments_overview_csv(result, Path(target) / "segments_overview.csv")

    segments_dir = ensure_dir(str(Path(target) / "segments"))
    for item in result.segments:
        segment_dir = ensure_dir(str(Path(segments_dir) / "{0:03d}".format(item.segment.id)))
        write_json(str(Path(segment_dir) / "segment.json"), model_dump_compat(item))


def _write_attributions(result: MatchResult, path: Path) -> None:
    lines = ["# 素材署名与许可", "", "包含主选与备选；最终只保留实际使用素材的署名。", ""]
    seen = set()
    for item in result.segments:
        for candidate in [item.chosen, *item.alternatives]:
            if candidate is None or candidate.uri in seen:
                continue
            seen.add(candidate.uri)
            lines.extend([
                "## " + candidate.id, "",
                "- 来源：" + (candidate.source_page or candidate.uri),
                "- 作者：" + (candidate.creator or "未提供"),
                "- 许可：" + (candidate.license_type or "unknown") + " " + candidate.license_version,
                "- 许可链接：" + (candidate.license_url or "未提供"),
                "- 署名要求：" + ("需要" if candidate.attribution_required else "未要求／请核对许可"),
                "- 署名文本：" + (candidate.attribution or "未提供"), "",
            ])
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_segments_overview_csv(result: MatchResult, path: Path) -> None:
    fieldnames = [
        "id",
        "segment_role",
        "text",
        "narrative_subject",
        "context_statement",
        "context_tags",
        "visual_type",
        "scene_type",
        "asset_class",
        "rhythm_tag",
        "use_status",
        "confidence_band",
        "review_priority",
        "review_rank",
        "recommended_duration",
        "duration_fit",
        "resolution",
        "orientation",
        "quality_tier",
        "crop_risk",
        "source_label",
        "direct_url",
        "source_page",
        "external_search_links",
        "selection_tag",
        "score",
        "semantic_score",
        "technical_score",
        "local_match_score",
        "aspect_fit",
        "score_method",
        "score_notes",
        "candidate_bucket",
        "fallback_used",
        "shots",
        "avoid_terms",
        "strategy",
        "edit_suggestion",
        "metadata_score",
        "visual_score",
        "evidence_scope",
        "visual_observation",
        "p_usable",
        "score_expected",
        "score_confidence",
        "needs_review",
        "fit_statement",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for item in result.segments:
            chosen = item.chosen
            writer.writerow(
                {
                    "id": item.segment.id,
                    "segment_role": item.segment.segment_role,
                    "text": item.segment.text,
                    "narrative_subject": item.segment.narrative_subject,
                    "context_statement": item.segment.context_statement,
                    "context_tags": "|".join(item.segment.context_tags),
                    "visual_type": item.segment.visual_type,
                    "scene_type": item.segment.scene_type,
                    "asset_class": asset_class(item),
                    "rhythm_tag": rhythm_tag(item),
                    "use_status": use_status(item),
                    "confidence_band": confidence_band(item),
                    "review_priority": review_priority(item),
                    "review_rank": review_rank(item),
                    "recommended_duration": item.segment.duration_hint,
                    "duration_fit": duration_fit(chosen),
                    "resolution": resolution_label(chosen),
                    "orientation": orientation_label(chosen),
                    "quality_tier": quality_tier(chosen),
                    "crop_risk": crop_risk(chosen),
                    "source_label": source_label(chosen) if chosen else "",
                    "direct_url": chosen.uri if chosen else "",
                    "source_page": chosen.source_page if chosen else "",
                    "external_search_links": " | ".join(link["url"] for link in item.external_search_links),
                    "selection_tag": selection_tag(chosen, role="chosen") if chosen else "",
                    "score": chosen.relevance_score if chosen else "",
                    "semantic_score": _quality(chosen, "semantic_score"),
                    "metadata_score": _quality(chosen, "metadata_score"),
                    "visual_score": _quality(chosen, "visual_score"),
                    "evidence_scope": _quality(chosen, "evidence_scope"),
                    "visual_observation": _quality(chosen, "visual_observation"),
                    "p_usable": _quality(chosen, "p_usable"),
                    "score_expected": _quality(chosen, "score_expected"),
                    "score_confidence": _quality(chosen, "score_confidence"),
                    "needs_review": _quality(chosen, "needs_review"),
                    "fit_statement": _quality(chosen, "fit_statement"),
                    "technical_score": _quality(chosen, "technical_score"),
                    "local_match_score": _quality(chosen, "local_match_score"),
                    "aspect_fit": _quality(chosen, "aspect_fit"),
                    "score_method": _score_method(chosen),
                    "score_notes": " | ".join(_score_notes(chosen)),
                    "candidate_bucket": chosen.provider_meta.get("candidate_bucket", "") if chosen else "",
                    "fallback_used": item.fallback_used,
                    "shots": " | ".join(shot.intent for shot in item.segment.shots),
                    "avoid_terms": "|".join(item.segment.avoid_terms),
                    "strategy": item.notes[0] if item.notes else "",
                    "edit_suggestion": _edit_suggestion(item),
                }
            )


def _build_manifest(result: MatchResult):
    return {
        "script_file": result.script_file,
        "created_at": result.created_at,
        "total_segments": result.total_segments,
        "match_summary": model_dump_compat(result.match_summary),
        "warnings": result.warnings,
        "errors": result.errors,
        "segments": [
            {
                "id": item.segment.id,
                "text": item.segment.text,
                "segment_role": item.segment.segment_role,
                "narrative_subject": item.segment.narrative_subject,
                "context_statement": item.segment.context_statement,
                "context_tags": item.segment.context_tags,
                "type": item.segment.visual_type,
                "scene_type": item.segment.scene_type,
                "visual_brief": item.segment.visual_brief,
                "provider_queries": item.segment.provider_queries,
                "avoid_terms": item.segment.avoid_terms,
                "shots": [model_dump_compat(shot) for shot in item.segment.shots],
                "recommended_duration": item.segment.duration_hint,
                "asset_class": asset_class(item),
                "rhythm_tag": rhythm_tag(item),
                "use_status": use_status(item),
                "confidence_band": confidence_band(item),
                "review_priority": review_priority(item),
                "review_rank": review_rank(item),
                "action": item.action,
                "strategy": item.notes[0] if item.notes else "",
                "edit_suggestion": _edit_suggestion(item),
                "chosen": _candidate_payload(item.chosen),
                "alternatives": [_candidate_payload(candidate, primary=item.chosen, role="alternative") for candidate in item.alternatives],
                "external_search_links": item.external_search_links,
                "fallback_used": item.fallback_used,
                "notes": item.notes,
            }
            for item in result.segments
        ],
    }


def _candidate_payload(candidate, primary=None, role="chosen"):
    if not candidate:
        return None
    signals = candidate.quality_signals
    return {
        "id": candidate.id,
        "media_type": candidate.media_type,
        "uri": candidate.uri,
        "thumbnail_url": candidate.thumbnail_url or (candidate.preview_uri if candidate.media_type == "image" else ""),
        "title": candidate.provider_meta.get("title", ""),
        "width": candidate.width,
        "height": candidate.height,
        "duration": candidate.duration,
        "score_distribution": signals.get("score_distribution"),
        "score_expected": signals.get("score_expected"),
        "p_usable": signals.get("p_usable"),
        "score_spread": signals.get("score_spread"),
        "score_confidence": signals.get("score_confidence"),
        "needs_review": bool(signals.get("needs_review", False)),
        "rating_source": signals.get("rating_source", ""),
        "fit_statement": signals.get("fit_statement", ""),
        "missing_concepts": signals.get("missing_concepts", []),
        "conflicts": signals.get("conflicts", []),
        "direct_score": signals.get("direct_score"),
        "source": candidate.source_type,
        "source_label": source_label(candidate),
        "selection_tag": selection_tag(candidate, primary=primary, role=role),
        "score": candidate.relevance_score,
        "score_breakdown": candidate.quality_signals.get("score_breakdown", {}),
        "score_notes": _score_notes(candidate),
        "score_method": _score_method(candidate),
        "score_before_adjustments": candidate.quality_signals.get("score_before_adjustments"),
        "score_after_adjustments": candidate.quality_signals.get("score_after_adjustments"),
        "semantic_score": candidate.quality_signals.get("semantic_score"),
        "technical_score": candidate.quality_signals.get("technical_score"),
        "local_match_score": candidate.quality_signals.get("local_match_score"),
        "judge_details": candidate.quality_signals.get("judge_details"),
        "metadata_score": candidate.quality_signals.get("metadata_score"),
        "metadata_judge_details": candidate.quality_signals.get("metadata_judge_details"),
        "visual_score": candidate.quality_signals.get("visual_score"),
        "evidence_scope": candidate.quality_signals.get("evidence_scope", "metadata"),
        "visual_observation": candidate.quality_signals.get("visual_observation", ""),
        "visual_input_error": candidate.quality_signals.get("visual_input_error", ""),
        "aspect_fit": candidate.quality_signals.get("aspect_fit"),
        "candidate_bucket": candidate.provider_meta.get("candidate_bucket"),
        "level": candidate.match_level,
        "duration_fit": candidate.quality_signals.get("duration_fit"),
        "resolution": resolution_label(candidate),
        "orientation": orientation_label(candidate),
        "quality_tier": quality_tier(candidate),
        "crop_risk": crop_risk(candidate),
        "needs_crop": bool(candidate.quality_signals.get("needs_crop", False)),
        "crop_note": candidate.quality_signals.get("crop_note", ""),
        "file": candidate.provider_meta.get("downloaded_path") or candidate.uri,
        "reason": candidate.reason,
        "chart_topic": candidate.provider_meta.get("chart_topic"),
        "chart_kind": candidate.provider_meta.get("chart_kind"),
        "license_type": candidate.license_type,
        "attribution_required": candidate.attribution_required,
        "license_url": candidate.license_url,
        "license_version": candidate.license_version,
        "creator": candidate.creator,
        "creator_url": candidate.creator_url,
        "attribution": candidate.attribution,
        "source_page": candidate.source_page,
    }


def _quality(candidate, key: str):
    if not candidate:
        return ""
    return candidate.quality_signals.get(key, "")


def _score_method(candidate) -> str:
    if not candidate:
        return ""
    return str(candidate.quality_signals.get("score_method") or candidate.provider_meta.get("score_method", ""))


def _score_notes(candidate):
    if not candidate:
        return []
    notes = candidate.quality_signals.get("score_notes", [])
    if isinstance(notes, list):
        return [str(note) for note in notes if str(note).strip()]
    if notes:
        return [str(notes)]
    return []


def _edit_suggestion(item):
    segment = item.segment
    chosen = item.chosen
    if segment.visual_type == "skip":
        return "保留真人口播或开场镜头，不自动插入素材。"
    if segment.visual_type == "text_card":
        return "文字卡生成已禁用；用真实素材承接总结，并在剪辑软件里按需叠加字幕。"
    if chosen and chosen.source_type == "data_card":
        topic = chosen.provider_meta.get("chart_topic")
        if topic == "health":
            return "把这张解释卡放在讲机制或作用时，建议停留 3-4 秒，便于观众读流程。"
        if topic == "economy":
            return "把这张经济解释卡放在因果说明句上，建议停留 3 秒左右，并搭配关键词字幕。"
        return "作为解释卡停留 3 秒左右，强调关系和结论。"
    if segment.visual_type == "stock_image":
        return "建议做轻微推拉或局部放大，避免静态画面过平。"
    if chosen and chosen.media_type == "video":
        return "建议裁出 2-4 秒核心镜头，避免长时间同一段素材。"
    return "建议按段落重点做轻量裁切，保持节奏紧凑。"
