import asyncio
import math

import pytest

from cmm.ssr import ANCHOR_SETS, LEVELS, SSRMapper, rate_from_vectors, similarity_pmf, summarize


def test_similarity_pmf_subtracts_minimum_and_normalizes():
    pmf = similarity_pmf([0.1, 0.2, 0.3, 0.4, 0.5])
    assert pmf[0] == 0.0
    assert math.isclose(sum(pmf), 1.0)
    assert pmf == sorted(pmf)
    assert math.isclose(pmf[4], 0.4 / 1.0)


def test_similarity_pmf_epsilon_keeps_lowest_level_possible():
    pmf = similarity_pmf([0.1, 0.2, 0.3, 0.4, 0.5], epsilon=0.1)
    assert pmf[0] > 0
    assert math.isclose(sum(pmf), 1.0)


def test_similarity_pmf_temperature_sharpens_and_flattens():
    base = similarity_pmf([0.0, 0.1, 0.2, 0.3, 0.6])
    sharp = similarity_pmf([0.0, 0.1, 0.2, 0.3, 0.6], temperature=0.5)
    flat = similarity_pmf([0.0, 0.1, 0.2, 0.3, 0.6], temperature=2.0)
    assert sharp[4] > base[4] > flat[4]
    for pmf in (sharp, flat):
        assert math.isclose(sum(pmf), 1.0)


def test_similarity_pmf_equal_similarities_are_uniform():
    assert similarity_pmf([0.3] * LEVELS) == [0.2] * LEVELS


@pytest.mark.parametrize("values, kwargs", [([0.1, 0.2], {}), ([0.1] * 5, {"temperature": 0})])
def test_similarity_pmf_rejects_bad_input(values, kwargs):
    with pytest.raises(ValueError):
        similarity_pmf(values, **kwargs)


def test_summarize_reports_expectation_usable_probability_and_confidence():
    certain = summarize([0, 0, 0, 0, 1])
    assert certain.expected == 5.0
    assert certain.score == 1.0
    assert certain.p_usable == 1.0
    assert certain.spread == 0.0
    assert certain.confidence == 1.0

    split = summarize([1, 0, 0, 0, 1])
    assert split.expected == 3.0
    assert split.score == 0.5
    assert math.isclose(split.spread, 2.0)
    assert split.confidence == 0.0

    middle = summarize([0, 1, 2, 1, 0])
    assert middle.expected == 3.0
    assert math.isclose(middle.p_usable, 0.25)
    assert 0 < middle.confidence < 1


def test_summarize_rejects_negative_or_empty_distributions():
    with pytest.raises(ValueError):
        summarize([0, 0, 0, 0, 0])
    with pytest.raises(ValueError):
        summarize([1, -1, 0, 0, 1])


def test_rate_from_vectors_averages_anchor_sets():
    # Two orthogonal-ish anchor sets; the statement sits on level 5 of the first set.
    levels = [[1.0 if index == level else 0.0 for index in range(LEVELS)] for level in range(LEVELS)]
    statement = [0.0, 0.0, 0.0, 0.2, 1.0]
    summary = rate_from_vectors(statement, [levels, levels])
    assert summary.distribution.index(max(summary.distribution)) == 4
    assert summary.expected > 4.0
    assert len(summary.per_set_expected) == 2


class FakeEmbedder:
    """Maps each text to a vector by which level phrase it most resembles."""

    def __init__(self):
        self.calls = []
        lookup = {}
        for anchors in ANCHOR_SETS:
            for level, text in enumerate(anchors):
                lookup[text] = level
        self.lookup = lookup

    def signature(self):
        return {"model": "fake", "base_url": "https://example.org/v1"}

    async def embed(self, texts):
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            if text in self.lookup:
                level = self.lookup[text]
            else:
                level = 4 if "完全" in text else 0
            vector = [0.05] * LEVELS
            vector[level] = 1.0
            vectors.append(vector)
        return vectors


def test_ssr_mapper_embeds_anchors_once_and_rates_statements():
    embedder = FakeEmbedder()
    mapper = SSRMapper(embedder)
    good, bad = asyncio.run(mapper.rate(["画面完全对得上文案。", "和文案无关。"]))
    assert good.expected > 4.0
    assert good.p_usable > 0.8
    assert bad.expected < 2.0
    asyncio.run(mapper.rate(["画面完全对得上文案。"]))
    anchor_calls = [call for call in embedder.calls if len(call) == len(ANCHOR_SETS) * LEVELS]
    assert len(anchor_calls) == 1
    assert asyncio.run(mapper.rate([])) == []


def test_ssr_mapper_signature_tracks_settings():
    embedder = FakeEmbedder()
    signature = SSRMapper(embedder, temperature=0.7, epsilon=0.01).signature()
    assert signature["temperature"] == 0.7
    assert signature["epsilon"] == 0.01
    assert signature["embedding"]["model"] == "fake"
    assert signature != SSRMapper(embedder).signature()


def test_ssr_mapper_rejects_incomplete_anchor_sets():
    with pytest.raises(ValueError):
        SSRMapper(FakeEmbedder(), anchor_sets=[["a", "b"]])
