"""Compare model scores with human review feedback.

Mirrors the evaluation idea of the SSR paper on a small scale: agreement in
ranking (Spearman correlation), agreement in rating distributions
(Kolmogorov-Smirnov similarity) and, for material selection, whether the
automatic primary is the one a person kept.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from cmm.feedback import FEEDBACK_FILE, load_feedback

LEVELS = 5


@dataclass
class Sample:
    job_id: str
    segment_id: int
    candidate_id: str
    rating: int
    score: float
    distribution: Optional[List[float]] = None
    rating_source: str = ""
    direct_score: Optional[float] = None
    score_method: str = ""


@dataclass
class Selection:
    job_id: str
    segment_id: int
    selected_id: str
    auto_id: Optional[str]


@dataclass
class Dataset:
    samples: List[Sample] = field(default_factory=list)
    selections: List[Selection] = field(default_factory=list)
    jobs: int = 0


def collect(output_root: Path) -> Dataset:
    dataset = Dataset()
    root = Path(output_root)
    if not root.is_dir():
        return dataset
    for folder in sorted(path for path in root.iterdir() if path.is_dir()):
        manifest_path = folder / "manifest.json"
        if not (folder / FEEDBACK_FILE).is_file() or not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        feedback = load_feedback(folder)
        candidates: Dict[str, Dict[str, dict]] = {}
        auto: Dict[str, Optional[str]] = {}
        for segment in manifest.get("segments", []):
            key = str(segment.get("id"))
            chosen = segment.get("chosen")
            auto[key] = chosen.get("id") if chosen else None
            for candidate in [chosen, *(segment.get("alternatives") or [])]:
                if candidate and candidate.get("id"):
                    candidates.setdefault(key, {})[candidate["id"]] = candidate
        used = False
        for segment_key, ratings in feedback.get("ratings", {}).items():
            for candidate_id, entry in ratings.items():
                payload = candidates.get(segment_key, {}).get(candidate_id)
                if payload is None or not isinstance(entry, dict):
                    continue
                try:
                    rating = int(entry.get("rating"))
                    score = float(payload.get("score"))
                except (TypeError, ValueError):
                    continue
                if not 1 <= rating <= LEVELS or not math.isfinite(score):
                    continue
                distribution = payload.get("score_distribution")
                dataset.samples.append(Sample(
                    job_id=folder.name, segment_id=int(segment_key), candidate_id=candidate_id, rating=rating,
                    score=score, distribution=_normalized(distribution) if _valid_distribution(distribution) else None,
                    rating_source=str(payload.get("rating_source") or ""),
                    direct_score=_unit_or_none(payload.get("direct_score")),
                    score_method=str(payload.get("score_method") or ""),
                ))
                used = True
        for segment_key, entry in feedback.get("selections", {}).items():
            if isinstance(entry, dict) and entry.get("candidate_id") and segment_key in auto:
                dataset.selections.append(Selection(folder.name, int(segment_key), entry["candidate_id"], auto[segment_key]))
                used = True
        dataset.jobs += int(used)
    return dataset


def evaluate(dataset: Dataset) -> dict:
    samples = dataset.samples
    ratings = [sample.rating for sample in samples]
    report = {
        "jobs": dataset.jobs,
        "rated_candidates": len(samples),
        "selections": len(dataset.selections),
        "spearman": spearman([sample.score for sample in samples], ratings),
        "ks_similarity": ks_similarity(ratings, [_predicted(sample) for sample in samples]),
        "mean_abs_error_levels": _mean([abs(1 + 4 * sample.score - sample.rating) for sample in samples]),
        "ndcg_at_3": _mean(ndcg_by_segment(samples, k=3)),
        "top1_agreement": _mean([1.0 if item.selected_id == item.auto_id else 0.0 for item in dataset.selections]),
        "by_method": {},
        "ssr_vs_direct": None,
        "calibration": calibration(samples),
    }
    methods: Dict[str, List[Sample]] = {}
    for sample in samples:
        methods.setdefault(sample.score_method or "unknown", []).append(sample)
    for method, group in sorted(methods.items()):
        report["by_method"][method] = {
            "n": len(group),
            "spearman": spearman([sample.score for sample in group], [sample.rating for sample in group]),
            "ks_similarity": ks_similarity([sample.rating for sample in group], [_predicted(sample) for sample in group]),
        }
    paired = [sample for sample in samples if sample.rating_source == "ssr" and sample.direct_score is not None]
    if paired:
        paired_ratings = [sample.rating for sample in paired]
        report["ssr_vs_direct"] = {
            "n": len(paired),
            "ssr_spearman": spearman([sample.score for sample in paired], paired_ratings),
            "direct_spearman": spearman([sample.direct_score for sample in paired], paired_ratings),
            "ssr_ks_similarity": ks_similarity(paired_ratings, [sample.distribution for sample in paired]),
            "direct_ks_similarity": ks_similarity(paired_ratings, [_one_hot(sample.direct_score) for sample in paired]),
        }
    return report


def evaluate_root(output_root: Path) -> dict:
    return evaluate(collect(output_root))


def spearman(left: Sequence[float], right: Sequence[float]) -> Optional[float]:
    if len(left) != len(right) or len(left) < 3:
        return None
    return _pearson(_ranks(left), _ranks(right))


def ks_similarity(ratings: Sequence[int], predicted: Sequence[Sequence[float]]) -> Optional[float]:
    if not ratings or len(ratings) != len(predicted):
        return None
    human = [0.0] * LEVELS
    for rating in ratings:
        human[rating - 1] += 1.0 / len(ratings)
    model = [sum(pmf[level] for pmf in predicted) / len(predicted) for level in range(LEVELS)]
    distance = 0.0
    human_cdf = model_cdf = 0.0
    for level in range(LEVELS):
        human_cdf += human[level]
        model_cdf += model[level]
        distance = max(distance, abs(human_cdf - model_cdf))
    return round(1.0 - distance, 4)


def ndcg_by_segment(samples: Iterable[Sample], k: int = 3) -> List[float]:
    groups: Dict[tuple, List[Sample]] = {}
    for sample in samples:
        groups.setdefault((sample.job_id, sample.segment_id), []).append(sample)
    values = []
    for group in groups.values():
        if len(group) < 2:
            continue
        by_model = sorted(group, key=lambda sample: sample.score, reverse=True)[:k]
        ideal = sorted(group, key=lambda sample: sample.rating, reverse=True)[:k]
        ideal_gain = _dcg([sample.rating for sample in ideal])
        if ideal_gain > 0:
            values.append(_dcg([sample.rating for sample in by_model]) / ideal_gain)
    return values


def calibration(samples: Sequence[Sample]) -> List[dict]:
    """Mean human rating per predicted level (1 + 4 * score, rounded)."""
    buckets: Dict[int, List[int]] = {}
    for sample in samples:
        buckets.setdefault(_level(sample.score), []).append(sample.rating)
    return [
        {"predicted_level": level, "n": len(values), "mean_human_rating": round(sum(values) / len(values), 3)}
        for level, values in sorted(buckets.items())
    ]


def _predicted(sample: Sample) -> List[float]:
    return sample.distribution if sample.distribution else _one_hot(sample.score)


def _one_hot(score: float) -> List[float]:
    pmf = [0.0] * LEVELS
    pmf[_level(score) - 1] = 1.0
    return pmf


def _level(score: float) -> int:
    return min(LEVELS, max(1, int(round(1 + 4 * float(score)))))


def _dcg(gains: Sequence[int]) -> float:
    return sum((2 ** gain - 1) / math.log2(position + 2) for position, gain in enumerate(gains))


def _ranks(values: Sequence[float]) -> List[float]:
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and values[order[end + 1]] == values[order[position]]:
            end += 1
        average = (position + end) / 2.0 + 1.0
        for index in order[position:end + 1]:
            ranks[index] = average
        position = end + 1
    return ranks


def _pearson(left: Sequence[float], right: Sequence[float]) -> Optional[float]:
    mean_left = sum(left) / len(left)
    mean_right = sum(right) / len(right)
    covariance = sum((a - mean_left) * (b - mean_right) for a, b in zip(left, right))
    spread = math.sqrt(sum((a - mean_left) ** 2 for a in left) * sum((b - mean_right) ** 2 for b in right))
    if spread == 0:
        return None
    return round(covariance / spread, 4)


def _mean(values: Sequence[float]) -> Optional[float]:
    return round(sum(values) / len(values), 4) if values else None


def _valid_distribution(value) -> bool:
    return (isinstance(value, list) and len(value) == LEVELS
            and all(isinstance(item, (int, float)) and item >= 0 for item in value) and sum(value) > 0)


def _normalized(values: List[float]) -> List[float]:
    total = float(sum(values))
    return [float(value) / total for value in values]


def _unit_or_none(value) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and 0 <= float(value) <= 1:
        return float(value)
    return None
