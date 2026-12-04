import json
from types import SimpleNamespace

import pytest

from cmm.config import MatchingSettings
from cmm.evaluation import Sample, calibration, evaluate_root, ks_similarity, ndcg_by_segment, spearman
from cmm.feedback import load_feedback, record_feedback
from cmm.models import MaterialCandidate
from cmm.pipeline import _passes_score_gate


def test_spearman_handles_ties_and_short_input():
    assert spearman([0.1, 0.2, 0.3, 0.4], [1, 2, 3, 4]) == pytest.approx(1.0)
    assert spearman([0.4, 0.3, 0.2, 0.1], [1, 2, 3, 4]) == pytest.approx(-1.0)
    assert spearman([0.1, 0.1, 0.3, 0.4], [1, 2, 3, 4]) == pytest.approx(0.9487, abs=1e-3)
    assert spearman([0.1, 0.2], [1, 2]) is None
    assert spearman([0.5, 0.5, 0.5], [1, 2, 3]) is None


def test_ks_similarity_compares_histograms():
    assert ks_similarity([5, 5], [[0, 0, 0, 0, 1], [0, 0, 0, 0, 1]]) == pytest.approx(1.0)
    assert ks_similarity([1, 1], [[0, 0, 0, 0, 1], [0, 0, 0, 0, 1]]) == pytest.approx(0.0)
    assert 0 < ks_similarity([2, 4], [[0, 0.5, 0, 0.5, 0], [0, 0, 1, 0, 0]]) < 1
    assert ks_similarity([], []) is None


def sample(segment, candidate, rating, score, job="job"):
    return Sample(job_id=job, segment_id=segment, candidate_id=candidate, rating=rating, score=score)


def test_ndcg_rewards_putting_best_rated_first():
    perfect = ndcg_by_segment([sample(1, "a", 5, 0.9), sample(1, "b", 3, 0.5), sample(1, "c", 1, 0.1)])
    reversed_order = ndcg_by_segment([sample(1, "a", 1, 0.9), sample(1, "b", 3, 0.5), sample(1, "c", 5, 0.1)])
    assert perfect == [pytest.approx(1.0)]
    assert reversed_order[0] < 0.8


def test_calibration_groups_by_predicted_level():
    rows = calibration([sample(1, "a", 4, 0.75), sample(1, "b", 2, 0.75), sample(1, "c", 1, 0.0)])
    by_level = {row["predicted_level"]: row for row in rows}
    assert by_level[4]["n"] == 2
    assert by_level[4]["mean_human_rating"] == pytest.approx(3.0)
    assert by_level[1]["n"] == 1


def test_feedback_store_records_ratings_and_selections(tmp_path):
    record_feedback(tmp_path, 2, "cand-a", rating=4)
    record_feedback(tmp_path, 2, "cand-b", rating=2)
    record_feedback(tmp_path, 2, "cand-b", select=True)
    data = load_feedback(tmp_path)
    assert data["ratings"]["2"]["cand-a"]["rating"] == 4
    assert data["selections"]["2"]["candidate_id"] == "cand-b"
    record_feedback(tmp_path, 2, "cand-a", clear_rating=True)
    record_feedback(tmp_path, 2, "cand-b", select=False)
    data = load_feedback(tmp_path)
    assert "cand-a" not in data["ratings"].get("2", {})
    assert "2" not in data["selections"]
    with pytest.raises(ValueError):
        record_feedback(tmp_path, 2, "cand-a", rating=6)


def test_load_feedback_tolerates_missing_or_broken_files(tmp_path):
    assert load_feedback(tmp_path)["ratings"] == {}
    (tmp_path / "feedback.json").write_text("{broken", encoding="utf-8")
    assert load_feedback(tmp_path)["ratings"] == {}


def candidate_payload(identifier, score, distribution=None, direct=None):
    payload = {"id": identifier, "score": score, "score_method": "ssr_vision_judge" if distribution else "vision_judge"}
    if distribution:
        payload.update({"score_distribution": distribution, "rating_source": "ssr", "direct_score": direct})
    return payload


def test_evaluate_root_joins_manifest_and_feedback(tmp_path):
    job = tmp_path / "job-1"
    job.mkdir()
    manifest = {"segments": [
        {"id": 1, "chosen": candidate_payload("a", 0.9, [0, 0, 0.1, 0.3, 0.6], 1.0),
         "alternatives": [candidate_payload("b", 0.5, [0.1, 0.2, 0.4, 0.2, 0.1], 0.75), candidate_payload("c", 0.1, [0.7, 0.2, 0.1, 0, 0], 0.5)]},
        {"id": 2, "chosen": candidate_payload("d", 0.8), "alternatives": [candidate_payload("e", 0.3)]},
    ]}
    (job / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for segment, identifier, rating in [(1, "a", 5), (1, "b", 3), (1, "c", 1), (2, "d", 2), (2, "e", 4), (2, "missing", 3)]:
        record_feedback(job, segment, identifier, rating=rating)
    record_feedback(job, 2, "e", select=True)
    (tmp_path / "job-without-feedback").mkdir()

    report = evaluate_root(tmp_path)
    assert report["jobs"] == 1
    assert report["rated_candidates"] == 5
    assert report["selections"] == 1
    assert report["top1_agreement"] == 0.0
    assert report["ssr_vs_direct"]["n"] == 3
    assert report["ssr_vs_direct"]["ssr_spearman"] == pytest.approx(1.0)
    assert set(report["by_method"]) == {"ssr_vision_judge", "vision_judge"}
    assert 0 <= report["ks_similarity"] <= 1
    assert report["ndcg_at_3"] is not None


def test_evaluate_root_on_empty_folder(tmp_path):
    report = evaluate_root(tmp_path / "missing")
    assert report["rated_candidates"] == 0
    assert report["spearman"] is None


def gate_candidate(score, **signals):
    return MaterialCandidate(id="x", source_type="commons", media_type="image", uri="https://example.org/x.jpg",
                             relevance_score=score, quality_signals=signals)


def test_score_gate_uses_usable_probability_for_ssr():
    matching = MatchingSettings()
    shot = SimpleNamespace(scene_type="real_shot")
    chart = SimpleNamespace(scene_type="infographic")
    assert _passes_score_gate(shot, gate_candidate(0.4, rating_source="ssr", p_usable=0.55), matching)
    assert not _passes_score_gate(shot, gate_candidate(0.9, rating_source="ssr", p_usable=0.3), matching)
    assert not _passes_score_gate(chart, gate_candidate(0.6, rating_source="ssr", p_usable=0.55), matching)
    assert _passes_score_gate(chart, gate_candidate(0.6, rating_source="ssr", p_usable=0.65), matching)
    # Direct scores keep the old thresholds.
    assert _passes_score_gate(shot, gate_candidate(matching.min_score), matching)
    assert not _passes_score_gate(shot, gate_candidate(matching.min_score - 0.01), matching)
