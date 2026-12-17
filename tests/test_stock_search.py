from pathlib import Path

from cmm.cache import FileCache
from cmm.config import MatchingSettings, SourcesSettings
from cmm.fetcher.fallback import FallbackManager
from cmm.fetcher.stock_search import StockSearchService
from cmm.models import MaterialCandidate, Segment, ShotPlan


def test_stock_search_dedupes_and_filters_low_resolution(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=1080, video_orientation="vertical"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )

    async def fake_provider_search(provider: str, query: str, segment: Segment):
        return [
            MaterialCandidate(
                id="{0}-1".format(provider),
                source_type=provider,  # type: ignore[arg-type]
                media_type="video",
                uri="https://example.com/shared.mp4",
                thumbnail_url="https://example.com/shared.jpg",
                height=1920,
                width=1080,
            ),
            MaterialCandidate(
                id="{0}-2".format(provider),
                source_type=provider,  # type: ignore[arg-type]
                media_type="video",
                uri="https://example.com/low.mp4",
                thumbnail_url="https://example.com/low.jpg",
                height=720,
                width=1280,
            ),
        ]

    service._cached_provider_search = fake_provider_search  # type: ignore[method-assign]
    segment = Segment(id=1, text="经济增长", search_queries=["economic growth"], keywords_en=["economic growth"])
    results = __import__("asyncio").run(service.search(segment))

    assert len(results) == 1
    assert results[0].uri == "https://example.com/shared.mp4"


def test_stock_search_expands_china_context_queries(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=1080, video_orientation="vertical"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )

    segment = Segment(
        id=1,
        text="中国高铁和基础设施快速发展",
        search_queries=["high speed rail", "bridge infrastructure"],
        keywords_en=["china", "high speed rail", "infrastructure"],
    )

    expanded = service._expand_queries(segment.search_queries, segment)

    assert "china high speed rail" in expanded or "high speed rail china" in expanded
    assert "china infrastructure" in expanded


def test_stock_search_uses_segment_context_layers_and_subject(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=1080, video_orientation="vertical"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )

    segment = Segment(
        id=1,
        text="芯片禁令与AI监管框架正在重塑美国AI竞争。",
        narrative_subject="united states artificial intelligence competition story",
        context_statement="united states artificial intelligence competition story: policy and compute competition",
        context_tags=["united states", "artificial intelligence", "competition story"],
        search_queries=["ai regulation"],
        search_query_layers={
            "l1": ["ai regulation"],
            "l2": ["chip export controls"],
            "l3": ["us ai policy"],
            "l4": ["washington technology regulation"],
            "context": ["united states artificial intelligence competition story"],
        },
        keywords_en=["united states", "artificial intelligence"],
    )

    queries = service._segment_queries(segment)

    assert "ai regulation" in queries
    assert "united states artificial intelligence competition story" in queries
    assert "united states artificial intelligence competition story real footage" in queries
    assert "us ai policy" in queries


def test_stock_search_filters_chinese_queries_and_uses_english_fallback(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=720, video_orientation="horizontal"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )

    segment = Segment(
        id=1,
        text="从工厂生产，到港口装船，再到全球市场。",
        visual_type="stock_video",
        scene_type="b_roll",
        search_queries=["新能源汽车港口装船"],
        search_query_layers={"l1": ["汽车出口物流"], "l2": [], "l3": [], "l4": []},
        keywords_cn=["工厂生产", "港口装船", "全球市场"],
        visual_brief="港口装船",
    )

    queries = service._segment_queries(segment)

    assert "cars at shipping port" in queries
    assert "automobile factory production line" in queries
    assert all("港口" not in query and "汽车" not in query for query in queries)


def test_stock_search_uses_provider_specific_and_shot_queries(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=720, video_orientation="horizontal"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )
    segment = Segment(
        id=1,
        text="汽车出口",
        visual_type="stock_video",
        scene_type="b_roll",
        search_queries=["vehicle export port"],
        provider_queries={"pexels": ["cars at shipping port"], "pixabay": ["container, port, logistics"]},
        shots=[ShotPlan(intent="port loading", queries=["cargo ship loading port"])],
    )

    queries = service._segment_queries(segment)
    assert "cargo ship loading port" in queries
    assert "cars at shipping port" in __import__("cmm.fetcher.query_planner", fromlist=["provider_queries_for"]).provider_queries_for(segment, "pexels")


def test_stock_search_routes_coverr_and_nasa_sources(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(enabled=["coverr", "nasa"]),
        MatchingSettings(video_min_resolution=720, video_orientation="horizontal"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )
    calls = []

    async def fake_provider_search(provider: str, query: str, segment: Segment):
        calls.append(provider)
        return [
            MaterialCandidate(
                id="{0}:1".format(provider),
                source_type=provider,
                media_type="video",
                uri="https://example.com/{0}.mp4".format(provider),
                width=1280,
                height=720,
            )
        ]

    service._cached_provider_search = fake_provider_search  # type: ignore[method-assign]

    results = __import__("asyncio").run(service.search_query("space shuttle", source="all", top_k=5))

    assert set(calls) == {"coverr", "nasa"}
    assert {candidate.source_type for candidate in results.candidates} == {"coverr", "nasa"}


def test_stock_search_filters_avoid_terms_and_adds_visual_caption(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=720, video_orientation="horizontal"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )
    segment = Segment(id=1, text="AI产业", avoid_terms=["temple"])
    candidates = [
        MaterialCandidate(
            id="bad",
            source_type="pixabay",
            media_type="video",
            uri="https://example.com/bad.mp4",
            width=1280,
            height=720,
            provider_meta={"title": "buddhist temple sunset"},
        ),
        MaterialCandidate(
            id="good",
            source_type="pixabay",
            media_type="video",
            uri="https://example.com/good.mp4",
            width=1280,
            height=720,
            provider_meta={"title": "server room technology"},
        ),
    ]

    filtered = service._apply_candidate_filters(candidates, segment)

    assert [candidate.id for candidate in filtered] == ["good"]
    assert "server" in filtered[0].provider_meta["visual_caption"]


def test_stock_search_keeps_off_aspect_footage_as_crop_candidates(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=720, target_aspect="4:3", video_orientation="horizontal"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )
    candidates = [
        MaterialCandidate(
            id="wide",
            source_type="pexels",
            media_type="video",
            uri="https://example.com/wide.mp4",
            width=1920,
            height=1080,
        ),
        MaterialCandidate(
            id="classic",
            source_type="pexels",
            media_type="video",
            uri="https://example.com/classic.mp4",
            width=1440,
            height=1080,
        ),
    ]

    filtered = service._apply_quality_filters(candidates)

    assert [candidate.id for candidate in filtered] == ["wide", "classic"]
    wide, classic = filtered
    assert wide.quality_signals["needs_crop"] is True
    assert "1440×1080" in wide.quality_signals["crop_note"]
    assert "needs_crop" not in classic.quality_signals


def test_vertical_target_keeps_landscape_hd_but_drops_crops_that_get_too_small(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=720, target_aspect="9:16", video_orientation="vertical"),
        FallbackManager(str(mapping), str(tmp_path)),
        FileCache(str(tmp_path / "cache")),
    )
    def video(identifier, width, height):
        return MaterialCandidate(id=identifier, source_type="nasa", media_type="video", uri="https://example.com/" + identifier + ".mp4", width=width, height=height)

    filtered = service._apply_quality_filters([video("hd", 1920, 1080), video("small", 1280, 720), video("vertical", 1080, 1920)])

    assert [candidate.id for candidate in filtered] == ["hd", "vertical"]
    assert "约 32% 的宽度" in filtered[0].quality_signals["crop_note"]
    assert "608×1080" in filtered[0].quality_signals["crop_note"]


def test_stock_search_expands_multiple_geo_modifiers_for_compare_context(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()

    service = StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=1080, video_orientation="vertical"),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )

    segment = Segment(
        id=1,
        text="中美AI竞争进入生态战争阶段。",
        narrative_subject="united states artificial intelligence competition story",
        context_tags=["china", "united states", "artificial intelligence", "competition story"],
        search_queries=["ai competition"],
        keywords_en=["china", "united states", "ai", "competition"],
    )

    expanded = service._expand_queries(segment.search_queries, segment)

    assert "china ai competition" in expanded
    assert "united states ai competition" in expanded


def test_stock_search_cache_key_changes_with_orientation_and_resolution(tmp_path: Path):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()
    cache = FileCache(str(tmp_path / "cache"))
    segment = Segment(id=1, text="heart monitor", search_queries=["heart monitor"], keywords_en=["heart", "monitor"])
    calls = {"count": 0}

    async def fake_search(self, segment: Segment, query: str):
        calls["count"] += 1
        return [
            MaterialCandidate(
                id="pexels:1",
                source_type="pexels",
                media_type="video",
                uri="https://example.com/one.mp4",
                width=1080,
                height=1920,
            )
        ]

    original = __import__("cmm.fetcher.pexels", fromlist=["PexelsProvider"]).PexelsProvider.search
    __import__("cmm.fetcher.pexels", fromlist=["PexelsProvider"]).PexelsProvider.search = fake_search
    try:
        service_vertical = StockSearchService(
            SourcesSettings(enabled=["pexels"]),
            MatchingSettings(video_min_resolution=1080, video_orientation="vertical", search_pool_size=8),
            FallbackManager(str(mapping), str(generic_dir)),
            cache,
        )
        service_horizontal = StockSearchService(
            SourcesSettings(enabled=["pexels"]),
            MatchingSettings(video_min_resolution=2160, video_orientation="horizontal", search_pool_size=10),
            FallbackManager(str(mapping), str(generic_dir)),
            cache,
        )

        __import__("asyncio").run(service_vertical._cached_provider_search("pexels", "heart monitor", segment))
        __import__("asyncio").run(service_vertical._cached_provider_search("pexels", "heart monitor", segment))
        __import__("asyncio").run(service_horizontal._cached_provider_search("pexels", "heart monitor", segment))
    finally:
        __import__("cmm.fetcher.pexels", fromlist=["PexelsProvider"]).PexelsProvider.search = original

    assert calls["count"] == 2


def _media_service(tmp_path: Path, media_type: str) -> StockSearchService:
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    generic_dir = tmp_path / "generic"
    generic_dir.mkdir()
    return StockSearchService(
        SourcesSettings(enabled=["pexels", "openverse"]),
        MatchingSettings(video_orientation="vertical", target_aspect="9:16", media_type=media_type),
        FallbackManager(str(mapping), str(generic_dir)),
        FileCache(str(tmp_path / "cache")),
    )


def _mixed_results(provider: str):
    return [
        MaterialCandidate(id=provider + "-video", source_type=provider, media_type="video",
                          uri="https://example.com/" + provider + ".mp4", width=1080, height=1920),
        MaterialCandidate(id=provider + "-image", source_type=provider, media_type="image",
                          uri="https://example.com/" + provider + ".jpg", width=1080, height=1920),
    ]


def test_image_preference_searches_image_sources_and_keeps_only_images(tmp_path: Path):
    service = _media_service(tmp_path, "image")
    seen = []

    async def fake_provider_search(provider: str, query: str, segment: Segment):
        seen.append((provider, segment.visual_type))
        return _mixed_results(provider)

    service._cached_provider_search = fake_provider_search  # type: ignore[method-assign]
    segment = Segment(id=1, text="冰川融化", visual_type="stock_video", search_queries=["glacier"], keywords_en=["glacier"])
    results = __import__("asyncio").run(service.search(segment))

    assert {provider for provider, _ in seen} == {"pexels", "openverse"}
    assert {visual_type for _, visual_type in seen} == {"stock_image"}
    assert results and all(item.media_type == "image" for item in results)


def test_video_preference_skips_image_only_sources_and_drops_images(tmp_path: Path):
    service = _media_service(tmp_path, "video")
    seen = []

    async def fake_provider_search(provider: str, query: str, segment: Segment):
        seen.append(provider)
        return _mixed_results(provider)

    service._cached_provider_search = fake_provider_search  # type: ignore[method-assign]
    segment = Segment(id=1, text="冰川融化", visual_type="stock_image", search_queries=["glacier"], keywords_en=["glacier"])
    results = __import__("asyncio").run(service.search(segment))

    assert set(seen) == {"pexels"}
    assert results and all(item.media_type == "video" for item in results)


def test_media_preference_warns_when_no_enabled_source_supports_it(tmp_path: Path):
    service = _media_service(tmp_path, "video")
    service.sources.enabled = ["openverse"]

    async def fake_provider_search(provider: str, query: str, segment: Segment):
        return []

    service._cached_provider_search = fake_provider_search  # type: ignore[method-assign]
    segment = Segment(id=1, text="冰川", visual_type="stock_video", search_queries=["glacier"], keywords_en=["glacier"])
    assert __import__("asyncio").run(service.search(segment)) == []
    assert "media_type=video: no enabled source supports it" in service.warnings


def _crop_service(tmp_path: Path, **matching):
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    return StockSearchService(
        SourcesSettings(),
        MatchingSettings(video_min_resolution=720, target_aspect="9:16", video_orientation="vertical", **matching),
        FallbackManager(str(mapping), str(tmp_path)),
        FileCache(str(tmp_path / "cache")),
    )


def _video(identifier: str, source: str, width: int, height: int) -> MaterialCandidate:
    return MaterialCandidate(id=identifier, source_type=source, media_type="video", uri="https://example.com/" + identifier + ".mp4", width=width, height=height)


def test_crop_candidates_are_capped_round_robin_across_sources(tmp_path: Path):
    service = _crop_service(tmp_path, crop_candidate_limit=4)
    candidates = [_video("native", "pexels", 1080, 1920)]
    candidates += [_video("pexels-" + str(i), "pexels", 1920, 1080) for i in range(5)]
    candidates += [_video("nasa-" + str(i), "nasa", 1920, 1080) for i in range(3)]
    kept = service._limit_crop_candidates(service._apply_quality_filters(candidates))
    assert [candidate.id for candidate in kept] == ["native", "pexels-0", "nasa-0", "pexels-1", "nasa-1"]


def test_crop_candidate_limit_zero_drops_off_aspect_footage(tmp_path: Path):
    service = _crop_service(tmp_path, crop_candidate_limit=0)
    kept = service._apply_quality_filters([_video("native", "pexels", 1080, 1920), _video("wide", "nasa", 1920, 1080)])
    assert [candidate.id for candidate in kept] == ["native"]
