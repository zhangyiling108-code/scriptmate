# Configuration

ScriptMate CLI reads `config.toml` from the project root, or a custom file passed by `--config`.

## Required sections

- `[planner_model]`
  - Used for script analysis
  - Requires `provider`, `model`, `api_key`, `base_url`

- `[judge_model]`
  - Used for final candidate scoring; image input is opt-in
  - Requires `provider`, `model`, `api_key`, `base_url`
  - `supports_vision=true` explicitly declares image support; `image_transport="inline"` reads and encodes previews instead of asking the model to fetch their URLs

- `[prefilter_model]` (optional)
  - Ranks metadata before final scoring; its score cannot override observed visual content
  - TypeSafe JEV uses `provider="typesafe"`, `model="jev-latest"` and its own credentials

- `[judge]`
  - `vision = false` by default
  - Set `vision = true` only when `judge_model` supports image input
  - Vision judging sends candidate thumbnails to the model and can improve visual accuracy, but it usually consumes more tokens
  - `require_visual_evidence=true` permits only observed images to become automatic primaries; metadata and video covers remain for manual review
  - `prefilter_limit=12` bounds each prefilter shortlist, while retaining at least the requested candidate count
  - `scoring = "auto" | "rubric" | "ssr" | "direct"` chooses how the final judge scores. `auto` (default) uses SSR when `[embedding_model]` is configured, otherwise rubric scoring. `ssr` without an embedding model is a configuration error.
  - Rubric scoring: the judge writes the same Chinese verdict (`fit_statement`) and then states a probability for each of the five levels, given their definitions. It yields the same distribution signals as SSR (`p_usable`, expected level, spread) with only the judge model; verbalized probabilities are less calibrated than SSR's similarity mapping. An unusable distribution is requested again, then fails unless judge fallback is allowed.
  - SSR (semantic-similarity rating, after [arXiv:2510.08338](https://arxiv.org/abs/2510.08338)): the judge writes a one-sentence Chinese verdict (`fit_statement`) before its own 1–5 rating; the verdict is embedded and compared with five sets of five reference sentences, giving a probability over levels 1–5. The candidate score is `(E − 1) / 4`; `p_usable = P(4) + P(5)` drives the primary gate.
  - `ssr_temperature = 1.0` sharpens (<1) or flattens (>1) the distribution; `ssr_epsilon = 0.0` keeps a small mass on the least similar level
  - `review_spread = 1.25`: candidates whose rating spread (standard deviation in levels) reaches this value are marked `needs_review`
  - `independent`: omitted means one candidate per request under SSR and four per request for rubric and direct scores; `true` / `false` forces one / four
  - `concurrency = 4` parallel judge requests
  - `video_frames = true`, `video_frame_count = 4`, `video_preview_max_mb = 25`: with `vision = true` and `ffmpeg` on PATH, videos are judged from frames sampled across their preview clip (provider preview, local file or `.mp4` link) and tiled into one image; failures fall back to the cover
  - `SCRIPTMATE_JUDGE_SCORING` overrides `scoring`

- `[embedding_model]` (optional; enables SSR)
  - OpenAI-compatible `/embeddings` endpoint: `model`, `base_url`, `api_key`, plus `timeout_seconds`, `max_retries`, `batch_size`
  - Recommended: Alibaba Cloud Model Studio (百炼) `text-embedding-v4`, `base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"`, `batch_size = 10`. `DASHSCOPE_API_KEY` is used when `api_key` is empty and the `base_url` is a DashScope address; it is never sent to other hosts.
  - Alternatives: SiliconFlow `BAAI/bge-m3`, OpenAI `text-embedding-3-small`, or a local Ollama `bge-m3` (`http://localhost:11434/v1`, no key)
  - `EMBEDDING_MODEL_NAME`, `EMBEDDING_MODEL_BASE_URL`, `EMBEDDING_MODEL_API_KEY` override the section
  - Embeddings are cached per text; changing the model, anchors, temperature or epsilon re-scores candidates

- `[sources.pexels]`
  - `api_key` for Pexels search

- `[sources.pixabay]`
  - `api_key` for Pixabay search

- `[sources.coverr]`
  - `api_key` for Coverr video search

- `[sources.nasa]`
  - `base_url` for NASA Images search; no API key is required for the built-in integration

- `[[sources.extra]]`
  - Optional declarations for paid or future material libraries
  - Lets you register provider metadata, search URL templates, priority, and env-backed API keys
  - V1 records these providers in config, but does not query them automatically unless an integration is added

## Optional sections

- `[matching]`
  - Thresholds and quality filters
  - Also controls raw provider search depth via `search_pool_size`
  - `target_aspect` records the default material aspect, while `match --aspect` and `search --aspect` require users to choose the actual run aspect
  - `min_score` / `strong_score` gate direct scores. SSR- and rubric-scored candidates are gated on `min_usable_probability = 0.5` (`infographic_usable_probability = 0.6` for infographic segments) instead.

- `[generation]`
  - Chart fallback settings

- `[library]`
  - Local material library path and metadata

- `[cards]`
  - Card size and visual theme

- `[output]`
  - Cache directory and output preferences

## Notes

- Current V1 no longer supports a `mock` provider in runtime behavior.
- The default configuration is optimized for DeepSeek's OpenAI-compatible API.
- Recommended default split:
  - `planner_model = deepseek-v4-flash`
  - `judge_model = deepseek-v4-flash`
- The default `base_url` is `https://api.deepseek.com`; the app appends `/chat/completions` internally.
- If `PLANNER_MODEL_API_KEY` / `JUDGE_MODEL_API_KEY` are not set, the loader will also accept `DEEPSEEK_API_KEY`, then `OPENAI_API_KEY`.
- If `PLANNER_MODEL_BASE_URL` / `JUDGE_MODEL_BASE_URL` are not set, the loader will also accept `DEEPSEEK_BASE_URL`, then `OPENAI_BASE_URL`.
- To enable a vision-capable judge, set `[judge].vision = true`, use `SCRIPTMATE_JUDGE_VISION=true`, or pass `--judge-vision` to `scriptmate match`. This is opt-in because thumbnail image input usually costs more tokens.
- Built-in V1 search providers are `pexels`, `pixabay`, `coverr`, and `nasa`.
- Additional image providers: `openverse` and `commons`. See [open media configuration](open-media.md) for licenses, credentials, vision capabilities, and concurrency settings.
- TypeSafe JEV uses its native `/v1/systemone` score protocol for metadata prefiltering. Use `config.typesafe.example.toml` and securely inject `TYPESAFE_API_KEY` and `DEEPSEEK_API_KEY` for the two roles. JEV does not read images; DeepSeek `deepseek-flash` has been validated with image input. See [setup](open-media.md#typesafe-jev) for scores, confidence, and cache behavior.
- `PREFILTER_MODEL_API_KEY` and `PREFILTER_MODEL_*` override the optional prefilter independently; its loader never borrows planner or final judge credentials.
- `match` and `search` require `--aspect` so the material package does not mix incompatible ratios. Supported values: `9:16`, `16:9`, `4:3`, `3:4`, `1:1`.
- `matching.search_pool_size` controls how many raw candidates each provider fetches before AI scoring and ranking. The shortlist can stay at 3 while the search pool is larger.
- `matching.crop_candidate_limit` (default 6) keeps footage whose aspect ratio does not match the target, such as landscape clips for a 9:16 cut, as crop candidates: up to this many per segment, taken round-robin across sources, marked “需裁切” with a note telling the judge how much of the frame survives a centre crop. Crops whose short edge would fall below 540 px are still dropped. Set it to 0 to drop off-aspect footage entirely.
- Use `[[sources.extra]]` to declare additional domestic or paid libraries you want to route or integrate later.
- This is useful for:
  - domestic freemium libraries such as VJ师网/光厂 and 潮点视频
  - paid international libraries such as Pond5, Adobe Stock, Shutterstock, iStock, Artgrid, Storyblocks, or Envato Elements
- Declared extra sources will be available as per-segment search links in output packages once enabled in config.
- Use `scriptmate init --config config.toml` to generate a shareable config interactively.
- Use `scriptmate doctor --config config.toml` to verify Python, config, keys, and matching defaults after setup.
- `scriptmate web` edits the same file from a settings page; see [web workflow](web.md).
