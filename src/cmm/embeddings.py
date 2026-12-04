"""OpenAI-compatible text embeddings with a per-text file cache."""
from __future__ import annotations

import json
import math
from typing import Dict, List, Optional, Sequence

from cmm.cache import FileCache
from cmm.config import EmbeddingSettings
from cmm.utils.http import build_async_client
from cmm.utils.retry import with_retry


class EmbeddingClient:
    def __init__(self, settings: EmbeddingSettings, cache: Optional[FileCache] = None):
        if not settings.configured():
            raise ValueError("Embedding model requires model and base_url.")
        self.settings = settings
        self.cache = cache

    def signature(self) -> Dict[str, str]:
        return {"model": self.settings.model, "base_url": self.settings.base_url.rstrip("/")}

    def _cache_key(self, text: str) -> str:
        return json.dumps({"version": 1, **self.signature(), "text": text}, ensure_ascii=False, sort_keys=True)

    async def embed(self, texts: Sequence[str]) -> List[List[float]]:
        results: Dict[int, List[float]] = {}
        pending: List[int] = []
        for index, text in enumerate(texts):
            cached = self.cache.load_json("embedding", self._cache_key(text)) if self.cache else None
            if isinstance(cached, list) and cached:
                results[index] = cached
            else:
                pending.append(index)
        size = self.settings.batch_size
        for offset in range(0, len(pending), size):
            chunk = pending[offset:offset + size]
            vectors = await self._request([texts[index] for index in chunk])
            for index, vector in zip(chunk, vectors):
                results[index] = vector
                if self.cache:
                    self.cache.save_json("embedding", self._cache_key(texts[index]), vector)
        return [results[index] for index in range(len(texts))]

    async def _request(self, inputs: List[str]) -> List[List[float]]:
        headers = {}
        if self.settings.api_key:
            headers["Authorization"] = "Bearer " + self.settings.api_key
        payload = {"model": self.settings.model, "input": inputs}

        async def request():
            async with build_async_client(timeout=max(float(self.settings.timeout_seconds), 5.0)) as client:
                response = await client.post(self.settings.base_url.rstrip("/") + "/embeddings", headers=headers, json=payload)
                response.raise_for_status()
                return response.json()

        data = await with_retry(request, retries=self.settings.max_retries)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list) or len(items) != len(inputs):
            raise ValueError("Embedding response must contain one vector per input.")
        ordered = sorted(items, key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0)
        vectors = []
        for item in ordered:
            vector = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(vector, list) or not vector or not all(isinstance(value, (int, float)) for value in vector):
                raise ValueError("Embedding response contains an invalid vector.")
            if not all(math.isfinite(float(value)) for value in vector):
                raise ValueError("Embedding response contains a non-finite value.")
            vectors.append([float(value) for value in vector])
        return vectors
