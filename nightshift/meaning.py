"""Search the runbooks by meaning, with a small embedding model on this computer.

Set NIGHTSHIFT_EMBED_MODEL to turn it on. Without it, the keyword search is used. When it
is on and the model cannot be reached, the shift stops with an error. It never falls back
to the keyword search without saying so.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from typing import Any

import httpx

from nightshift.models import ModelError, require_loopback
from nightshift.runbooks import RUNBOOKS, Runbook, search


def _unit(vector: list[float]) -> list[float]:
    size = math.sqrt(sum(x * x for x in vector))
    if not size:
        raise ValueError("empty vector")
    return [x / size for x in vector]


class MeaningSearch:
    def __init__(self, model: str, base_url: str = "http://127.0.0.1:1234/v1", transport: Any = None) -> None:
        self.model = model
        self.base_url = require_loopback(base_url)
        self._transport = transport  # Tests inject a mock transport here.
        self._books: dict[str, list[float]] | None = None

    def _embed(self, texts: list[str]) -> list[list[float]]:
        try:
            # trust_env=False ignores proxy settings, so traffic stays on this computer.
            with httpx.Client(timeout=15, trust_env=False, transport=self._transport) as client:
                res = client.post(f"{self.base_url}/embeddings", json={"model": self.model, "input": texts})
                res.raise_for_status()
                rows = sorted(res.json()["data"], key=lambda row: row["index"])
                vectors = [_unit(row["embedding"]) for row in rows]
                if len(vectors) != len(texts):
                    raise ValueError("missing vectors")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise ModelError("手冊的語意搜尋模型沒有回應，請確認它已載入。") from exc
        return vectors

    def __call__(self, query: str, top_k: int = 3) -> list[Runbook]:
        if not query.strip():
            return []
        if self._books is None:
            # The prefixes are the ones that the nomic-embed-text model was trained with.
            texts = [f"search_document: {b.title}\n{b.body}" for b in RUNBOOKS.values()]
            self._books = dict(zip(RUNBOOKS, self._embed(texts)))
        wanted = self._embed([f"search_query: {query}"])[0]
        score = {r: sum(a * b for a, b in zip(wanted, v)) for r, v in self._books.items()}
        return [RUNBOOKS[r] for r in sorted(score, key=score.get, reverse=True)[:top_k]]


def create_search() -> Callable[..., list[Runbook]]:
    name = os.getenv("NIGHTSHIFT_EMBED_MODEL", "").strip()
    return MeaningSearch(name, os.getenv("LMSTUDIO_URL", "http://127.0.0.1:1234/v1")) if name else search


def search_name(find: Callable) -> str:
    return f"meaning ({find.model})" if isinstance(find, MeaningSearch) else "keyword"
