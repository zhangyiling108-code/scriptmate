from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from urllib.parse import urlsplit, urlunsplit
import httpx
from typing import Dict, Iterable, List

from cmm.aspect import MIN_CROPPED_SHORT_EDGE, crop_note, crop_to_aspect
from cmm.cache import FileCache
from cmm.config import MatchingSettings, SourcesSettings
from cmm.fetcher.fallback import FallbackManager
from cmm.fetcher.query_planner import (
    all_shot_queries,
    candidate_matches_avoid_terms,
    contains_any_hint,
    provider_queries_for,
    with_plain_variants,
    visual_caption_for_candidate,
)
from cmm.fetcher.registry import build_providers
from cmm.models import MaterialCandidate, SearchResult, Segment


class StockSearchService:
    def __init__(self, sources: SourcesSettings, matching: MatchingSettings, fallback_manager: FallbackManager, cache: FileCache):
        self.sources = sources
        self.matching = matching
        self.fallback_manager = fallback_manager
        self.cache = cache
        self.providers = build_providers(sources, matching)
        self._limits_loop = None
        self._search_limit = None
        self._provider_limits = {}
        self._notices: List[str] = []
        self._search_attempts: Counter = Counter()
        self._search_failures: Dict[str, Counter] = {}

    @property
    def warnings(self) -> List[str]:
        return list(self._notices) + [self._failure_warning(name) for name in self._search_failures]

    def _add_notice(self, message: str) -> None:
        if message not in self._notices:
            self._notices.append(message)

    def _failure_warning(self, provider: str) -> str:
        reasons = self._search_failures[provider]
        failed = sum(reasons.values())
        total = max(self._search_attempts[provider], failed)
        detail = ", ".join(reasons)
        if failed >= total:
            return "{0}: search failed ({1})".format(provider, detail)
        # Partial failures: the provider still returned results for the other queries.
        return "{0}: {1} of {2} searches failed ({3})".format(provider, failed, total, detail)

    async def search(self, segment: Segment) -> List[MaterialCandidate]:
        if segment.visual_type in {"skip", "data_card", "text_card"}:
            return []
        preferred = self.matching.media_type
        if preferred in {"video", "image"}:
            segment = segment.model_copy(update={"visual_type": "stock_" + preferred})
            if not any(preferred in self.providers[name].media_types for name in self.sources.enabled):
                warning = "media_type=" + preferred + ": no enabled source supports it"
                self._add_notice(warning)
        queries = self._segment_queries(segment)
        raw = await self._search_queries(queries, segment)
        deduped = self._dedupe(raw)
        filtered = self._apply_candidate_filters(deduped, segment)
        if preferred in {"video", "image"}:
            filtered = [candidate for candidate in filtered if candidate.media_type == preferred]
        return self._limit_crop_candidates(filtered)

    def _limit_crop_candidates(self, candidates: List[MaterialCandidate]) -> List[MaterialCandidate]:
        """Keep every native-aspect candidate, plus a few crop candidates taken round-robin across sources."""
        native = [candidate for candidate in candidates if not candidate.quality_signals.get("needs_crop")]
        by_source: Dict[str, List[MaterialCandidate]] = {}
        for candidate in candidates:
            if candidate.quality_signals.get("needs_crop"):
                by_source.setdefault(candidate.source_type, []).append(candidate)
        crops: List[MaterialCandidate] = []
        queues = list(by_source.values())
        while queues and len(crops) < self.matching.crop_candidate_limit:
            crops.extend(queue.pop(0) for queue in queues[: self.matching.crop_candidate_limit - len(crops)])
            queues = [queue for queue in queues if queue]
        return native + crops

    async def search_query(self, query: str, source: str = "all", top_k: int = 5, media_type: str = "video") -> SearchResult:
        if source != "all" and source not in self.providers:
            raise ValueError("Unknown source: " + source)
        if source != "all" and source not in self.sources.enabled:
            self._add_notice(source + ": source is disabled; add it to sources.enabled")
        if media_type not in {"image", "video"}:
            raise ValueError("media_type must be image or video")
        if source != "all" and media_type not in self.providers[source].media_types:
            self._add_notice(source + ": does not support " + media_type + " search")
        segment = Segment(id=1, text=query, visual_type="stock_" + media_type, search_queries=[query], keywords_en=[query])
        candidates = await self._search_queries([query], segment, source=source)
        return SearchResult(query=query, source=source, candidates=self._apply_quality_filters(self._dedupe(candidates))[:top_k], warnings=list(self.warnings))

    def mapped_queries(self, segment: Segment) -> List[str]:
        return self.fallback_manager.mapped_queries(segment)

    def generic_candidates(self, segment: Segment, top_k: int = 3) -> List[MaterialCandidate]:
        return self.fallback_manager.generic_candidates(segment, top_k=top_k)

    async def _search_queries(self, queries: Iterable[str], segment: Segment, source: str = "all") -> List[MaterialCandidate]:
        loop = asyncio.get_running_loop()
        if self._limits_loop is not loop:
            # Python 3.9 binds semaphores to the event loop at construction.
            self._search_limit = asyncio.Semaphore(self.matching.search_concurrency)
            self._provider_limits = {name: asyncio.Semaphore(self.matching.provider_concurrency) for name in self.providers}
            self._limits_loop = loop
        tasks = []
        media_type = "image" if segment.visual_type == "stock_image" else "video"
        for name in self.sources.enabled:
            provider = self.providers[name]
            if source not in {"all", name} or media_type not in provider.media_types:
                continue
            base_queries = self._expand_queries(list(queries), segment)
            if provider.supports_cjk:
                base_queries = self._original_queries(segment) + base_queries
            provider_queries = self._normalize_queries(
                with_plain_variants(provider_queries_for(segment, name) + base_queries), allow_cjk=provider.supports_cjk,
            )
            for query in provider_queries:
                tasks.append(self._guarded_search(name, query, segment))
        if not tasks:
            return []
        results = await asyncio.gather(*tasks, return_exceptions=True)
        merged: List[MaterialCandidate] = []
        for result in results:
            if isinstance(result, Exception):
                continue
            merged.extend(result)
        return merged

    async def _guarded_search(self, provider, query, segment):
        self._search_attempts[provider] += 1
        try:
            async with self._provider_limits[provider], self._search_limit:
                return await asyncio.wait_for(
                    self._cached_provider_search(provider, query, segment), timeout=self.matching.search_timeout_seconds,
                )
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError):
                reason = "HTTP " + str(exc.response.status_code)
            elif isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
                reason = "request timed out"
            else:
                reason = type(exc).__name__
            # Do not log exception URLs: query strings may contain provider credentials.
            self._search_failures.setdefault(provider, Counter())[reason] += 1
            return []

    @staticmethod
    def _original_queries(segment):
        return list(segment.search_queries) + list(segment.keywords_cn) + [segment.narrative_subject]

    async def _cached_provider_search(self, provider: str, query: str, segment: Segment) -> List[MaterialCandidate]:
        cache_key = json.dumps(
            {
                "provider": provider,
                "query": query,
                "visual_type": segment.visual_type,
                "scene_type": segment.scene_type,
                "target_aspect": self.matching.target_aspect,
                "video_orientation": self.matching.video_orientation,
                "video_min_resolution": self.matching.video_min_resolution,
                "search_pool_size": self.matching.search_pool_size,
                "version": 2,
                "base_url": getattr(self.sources, provider).base_url,
                "allowed_licenses": getattr(getattr(self.sources, provider), "allowed_licenses", []),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        cached = self.cache.load_json("search", cache_key, max_age_seconds=self.matching.search_cache_ttl_seconds)
        if cached is not None:
            return [MaterialCandidate(**item) for item in cached]
        implementation = self.providers[provider]
        if hasattr(implementation, "api_key") and not implementation.api_key:
            warning = provider + ": API key is not configured"
            self._add_notice(warning)
        result = await implementation.search(segment, query)
        if not result and hasattr(implementation, "api_key") and not implementation.api_key:
            return []
        self.cache.save_json("search", cache_key, [item.model_dump() for item in result])
        return result

    def _normalize_queries(self, queries: List[str], allow_cjk: bool = False) -> List[str]:
        deduped: List[str] = []
        seen = set()
        for query in queries:
            normalized = " ".join(str(query).split()).strip()
            if not normalized:
                continue
            if not allow_cjk and (_contains_cjk(normalized) or not re.search(r"[A-Za-z]", normalized)):
                continue
            lowered = normalized.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            deduped.append(normalized)
        return deduped[:8]

    def _segment_queries(self, segment: Segment) -> List[str]:
        layers = segment.search_query_layers or {}
        prioritized = (
            list(segment.search_queries)
            + layers.get("l1", [])
            + layers.get("l2", [])
            + layers.get("context", [])
            + layers.get("l3", [])
            + layers.get("l4", [])
            + all_shot_queries(segment)
        )
        context_variants = self._context_variants(segment)
        queries = self._normalize_queries(prioritized + context_variants)
        if queries:
            return queries
        return self._normalize_queries(self._english_fallback_queries(segment))

    def _context_variants(self, segment: Segment) -> List[str]:
        variants: List[str] = []
        subject = " ".join(str(segment.narrative_subject or "").split()).strip()
        if subject:
            variants.append(subject)
            if segment.visual_type == "stock_video":
                variants.append("{0} real footage".format(subject))
            elif segment.visual_type == "stock_image":
                variants.append("{0} documentary image".format(subject))
        for tag in segment.context_tags[:4]:
            if not _contains_cjk(tag):
                variants.append(tag)
        if segment.context_statement:
            variants.append(segment.context_statement)
        return variants

    def _english_fallback_queries(self, segment: Segment) -> List[str]:
        blob = " ".join(
            [
                segment.text,
                segment.visual_brief,
                segment.narrative_subject,
                segment.context_statement,
                " ".join(segment.keywords_cn),
                " ".join(segment.keywords_en),
            ]
        ).lower()
        queries: List[str] = []
        if contains_any_hint(blob, ("新能源", "电动汽车", "electric vehicle", "ev", "nev")):
            queries.extend(["electric vehicle factory assembly line", "electric car charging station"])
        if contains_any_hint(blob, ("出口", "export", "全球", "global")):
            queries.extend(["vehicle export port", "global logistics network"])
        if contains_any_hint(blob, ("港口", "装船", "port", "ship")):
            queries.extend(["cars at shipping port", "container port logistics"])
        if contains_any_hint(blob, ("工厂", "生产", "factory", "production")):
            queries.extend(["automobile factory production line", "factory assembly line"])
        if contains_any_hint(blob, ("产业", "能力", "supply chain", "industrial")):
            queries.extend(["industrial supply chain", "advanced manufacturing technology"])
        if not queries:
            queries.append("documentary footage")
        return queries

    def _expand_queries(self, queries: List[str], segment: Segment) -> List[str]:
        expanded = list(queries)
        text = "{0} {1} {2} {3}".format(
            segment.text,
            " ".join(segment.keywords_en),
            segment.narrative_subject,
            " ".join(segment.context_tags),
        ).lower()
        geo_modifiers = self._geo_modifiers(text)
        if geo_modifiers:
            geo_expansions = []
            for query in queries:
                normalized = " ".join(str(query).split()).strip()
                if not normalized:
                    continue
                lowered = normalized.lower()
                for geo in geo_modifiers:
                    if geo not in lowered:
                        geo_expansions.append("{0} {1}".format(geo, normalized))
                        geo_expansions.append("{0} {1}".format(normalized, geo))
            if "china" in geo_modifiers and contains_any_hint(
                text, ("高铁", "rail", "train", "bridge", "基建", "infrastructure", "highway", "expressway", "5g")
            ):
                geo_expansions.extend(
                    [
                        "china infrastructure",
                        "china urban development",
                        "china city skyline",
                    ]
                )
            expanded.extend(geo_expansions)
        return expanded

    def _geo_modifiers(self, text: str) -> List[str]:
        modifiers: List[str] = []
        geo_map = [
            ("china", ("中国", "china", "我国", "港珠澳", "高铁", "改革开放")),
            ("united states", ("美国", "united states", "usa", "openai", "anthropic", "google deepmind", "meta ai", "xai")),
            ("japan", ("日本", "japan", "tokyo", "fuji")),
            ("south korea", ("韩国", "south korea", "korea", "seoul")),
            ("europe", ("欧洲", "europe", "eu")),
        ]
        lowered = text.lower()
        for label, hints in geo_map:
            if contains_any_hint(lowered, hints):
                modifiers.append(label)
        deduped: List[str] = []
        seen = set()
        for item in modifiers:
            if item in seen:
                continue
            seen.add(item)
            deduped.append(item)
        return deduped

    def _dedupe(self, candidates: List[MaterialCandidate]) -> List[MaterialCandidate]:
        seen = set()
        deduped = []
        for candidate in candidates:
            parts = urlsplit(candidate.source_page or candidate.uri)
            # Original landing pages collapse cross-provider aggregations of the same work.
            key = urlunsplit(("https", parts.netloc.lower(), parts.path.rstrip("/"), parts.query, "")) if parts.netloc else candidate.uri
            uri_key = candidate.uri
            if key in seen or uri_key in seen:
                continue
            seen.add(key)
            seen.add(uri_key)
            deduped.append(candidate)
        return deduped

    def _apply_quality_filters(self, candidates: List[MaterialCandidate]) -> List[MaterialCandidate]:
        filtered: List[MaterialCandidate] = []
        for candidate in candidates:
            if candidate.media_type in {"video", "image"} and not _meets_min_resolution(
                candidate.width or 0,
                candidate.height or 0,
                self.matching.video_min_resolution,
            ):
                continue
            if candidate.media_type in {"video", "image"} and not self._mark_crop(candidate):
                continue
            filtered.append(candidate)
        return filtered

    def _mark_crop(self, candidate: MaterialCandidate) -> bool:
        """Keep off-aspect footage as a crop candidate; False when the crop would be too small."""
        width, height = candidate.width or 0, candidate.height or 0
        note = crop_note(width, height, self.matching.target_aspect)
        if not note:
            return True
        if self.matching.crop_candidate_limit <= 0:
            return False
        if min(crop_to_aspect(width, height, self.matching.target_aspect)) < MIN_CROPPED_SHORT_EDGE:
            return False
        candidate.quality_signals["needs_crop"] = True
        candidate.quality_signals["crop_note"] = note
        return True

    def _apply_candidate_filters(self, candidates: List[MaterialCandidate], segment: Segment) -> List[MaterialCandidate]:
        filtered: List[MaterialCandidate] = []
        for candidate in self._apply_quality_filters(candidates):
            evidence = " ".join(
                [
                    candidate.source_page,
                    candidate.reason,
                    " ".join(candidate.tags),
                    str(candidate.provider_meta.get("title", "")),
                    str(candidate.provider_meta.get("description", "")),
                ]
            )
            candidate.provider_meta["visual_caption"] = visual_caption_for_candidate(
                [
                    evidence,
                    candidate.thumbnail_url,
                    candidate.preview_uri,
                ]
            )
            if candidate_matches_avoid_terms(segment, evidence):
                candidate.provider_meta["filtered_reason"] = "avoid_terms"
                continue
            filtered.append(candidate)
        return filtered


def _meets_min_resolution(width: int, height: int, minimum: int) -> bool:
    if width <= 0 or height <= 0:
        return True
    return min(width, height) >= 720


def _contains_cjk(value: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", value or ""))
