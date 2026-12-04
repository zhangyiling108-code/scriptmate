"""Semantic-similarity rating (SSR) for material fit.

Follows the elicitation idea of Maier et al., "LLMs Reproduce Human Purchase
Intent via Semantic Similarity Elicitation of Likert Ratings" (arXiv:2510.08338):
instead of asking the judge for a number, the judge writes a short free-text
verdict, which is embedded and compared with reference statements for each
level of a 5-point rubric. Similarities become a probability distribution over
the levels; several reference sets are averaged to reduce wording sensitivity.

Per reference set, with cosine similarities s_r and the least similar level l:

    p(r) ∝ s_r - s_l + epsilon * [r == l]

optionally sharpened (temperature < 1) or flattened (> 1) as p(r)^(1/T).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

LEVELS = 5
ANCHOR_VERSION = "zh-material-fit-v1"

# Each set describes levels 1 (unusable) to 5 (ideal) from a different angle.
# The judge is asked to write its verdict in the same register: a short
# Chinese editorial conclusion, without numbers.
ANCHOR_SETS: List[List[str]] = [
    [
        "这个素材和这段文案对不上，放上去会误导观众，完全不能用。",
        "素材和文案只有很弱的关联，基本是泛泛的装饰画面，观众要靠大量联想，不太能用。",
        "素材和主题有关，但缺少文案里的关键概念或动作，只能勉强凑合用。",
        "素材清楚地表现了文案的主体和大部分要点，放在这里很合适，可以直接用。",
        "素材精准地呈现了文案说的主体、动作和场景，画面一看就懂，是这段的理想素材。",
    ],
    [
        "完全不合适：画面内容与文案无关，甚至地点或对象是错的。",
        "不太合适：画面太笼统，只是沾边，撑不起这句文案。",
        "一般：方向对，但画面不够具体，表达不出文案的重点。",
        "合适：画面具体，能支撑这句文案的意思，剪辑时可以选它。",
        "非常合适：画面和文案高度一致，信息清楚，强烈推荐使用。",
    ],
    [
        "观众看到这个画面会误解文案在说什么。",
        "观众很难把这个画面和文案联系起来。",
        "观众能大致猜到画面和文案的关系，但需要自己脑补。",
        "观众能自然地把画面和文案对应起来。",
        "观众一看画面就立刻明白文案在讲什么。",
    ],
    [
        "画面里看到的内容与文案的要求相冲突。",
        "画面里几乎没有文案要求的内容。",
        "画面里有文案要求的一部分内容，但缺了重要的部分。",
        "画面里有文案要求的主要内容，只缺少次要细节。",
        "画面里完整出现了文案要求的主体、动作和场景。",
    ],
    [
        "这个素材不能用，必须换一条别的素材。",
        "这个素材勉强沾边，最好换一条更贴切的。",
        "这个素材可以作为备选，但不是理想选择。",
        "这个素材可以作为这段的主选素材。",
        "这个素材是这段的最佳选择，几乎不用再找了。",
    ],
]


@dataclass
class RatingSummary:
    distribution: List[float]
    expected: float
    score: float
    p_usable: float
    spread: float
    confidence: float
    per_set_expected: List[float] = field(default_factory=list)

    def as_dict(self) -> Dict[str, object]:
        return {
            "distribution": [round(value, 4) for value in self.distribution],
            "expected": round(self.expected, 3),
            "score": round(self.score, 4),
            "p_usable": round(self.p_usable, 4),
            "spread": round(self.spread, 3),
            "confidence": round(self.confidence, 3),
            "per_set_expected": [round(value, 3) for value in self.per_set_expected],
        }


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        raise ValueError("Embedding dimensions differ.")
    dot = sum(a * b for a, b in zip(left, right))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    if norm == 0:
        raise ValueError("Cannot compare a zero-length embedding.")
    return dot / norm


def similarity_pmf(similarities: Sequence[float], epsilon: float = 0.0, temperature: float = 1.0) -> List[float]:
    if len(similarities) != LEVELS:
        raise ValueError("Expected one similarity per rubric level.")
    if temperature <= 0:
        raise ValueError("Temperature must be positive.")
    lowest_value = min(similarities)
    lowest = list(similarities).index(lowest_value)
    weights = [value - lowest_value for value in similarities]
    weights[lowest] += epsilon
    total = sum(weights)
    if total <= 0:
        return [1.0 / LEVELS] * LEVELS
    pmf = [weight / total for weight in weights]
    if temperature != 1.0:
        pmf = [value ** (1.0 / temperature) for value in pmf]
        total = sum(pmf)
        pmf = [value / total for value in pmf]
    return pmf


def summarize(distribution: Sequence[float], per_set_expected: Optional[Sequence[float]] = None) -> RatingSummary:
    """Summarize a distribution over levels 1..5."""
    if len(distribution) != LEVELS:
        raise ValueError("Expected a 5-level distribution.")
    total = sum(distribution)
    if total <= 0 or any(value < 0 or not math.isfinite(value) for value in distribution):
        raise ValueError("Distribution must be non-negative and finite.")
    pmf = [value / total for value in distribution]
    expected = sum((level + 1) * probability for level, probability in enumerate(pmf))
    variance = sum(probability * ((level + 1) - expected) ** 2 for level, probability in enumerate(pmf))
    spread = math.sqrt(max(variance, 0.0))
    return RatingSummary(
        distribution=pmf,
        expected=expected,
        score=(expected - 1.0) / (LEVELS - 1),
        p_usable=pmf[3] + pmf[4],
        spread=spread,
        # The widest possible 5-level distribution (half at 1, half at 5) has spread 2.
        confidence=max(0.0, 1.0 - spread / 2.0),
        per_set_expected=list(per_set_expected or []),
    )


def rate_from_vectors(statement: Sequence[float], anchor_vectors: Sequence[Sequence[Sequence[float]]],
                      epsilon: float = 0.0, temperature: float = 1.0) -> RatingSummary:
    per_set = []
    for anchors in anchor_vectors:
        per_set.append(similarity_pmf([cosine(statement, anchor) for anchor in anchors], epsilon, temperature))
    averaged = [sum(pmf[level] for pmf in per_set) / len(per_set) for level in range(LEVELS)]
    set_means = [sum((level + 1) * pmf[level] for level in range(LEVELS)) for pmf in per_set]
    return summarize(averaged, set_means)


class SSRMapper:
    def __init__(self, embedder, temperature: float = 1.0, epsilon: float = 0.0,
                 anchor_sets: Optional[List[List[str]]] = None):
        self.embedder = embedder
        self.temperature = temperature
        self.epsilon = epsilon
        self.anchor_sets = anchor_sets or ANCHOR_SETS
        if any(len(anchors) != LEVELS for anchors in self.anchor_sets):
            raise ValueError("Each anchor set needs one statement per rubric level.")
        self._anchor_vectors: Optional[List[List[List[float]]]] = None

    def signature(self) -> Dict[str, object]:
        return {
            "anchors": ANCHOR_VERSION if self.anchor_sets is ANCHOR_SETS else self.anchor_sets,
            "temperature": self.temperature,
            "epsilon": self.epsilon,
            "embedding": self.embedder.signature(),
        }

    async def _anchors(self) -> List[List[List[float]]]:
        if self._anchor_vectors is None:
            flat = [statement for anchors in self.anchor_sets for statement in anchors]
            vectors = await self.embedder.embed(flat)
            self._anchor_vectors = [vectors[index * LEVELS:(index + 1) * LEVELS] for index in range(len(self.anchor_sets))]
        return self._anchor_vectors

    async def rate(self, statements: Sequence[str]) -> List[RatingSummary]:
        if not statements:
            return []
        anchors = await self._anchors()
        vectors = await self.embedder.embed(list(statements))
        return [rate_from_vectors(vector, anchors, self.epsilon, self.temperature) for vector in vectors]
