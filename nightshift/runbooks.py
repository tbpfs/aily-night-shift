"""Runbook loading and local BM25 search. No network, no embeddings."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

RUNBOOK_DIR = Path(__file__).resolve().parent.parent / "runbooks"


@dataclass(frozen=True)
class Runbook:
    id: str
    title: str
    actions: tuple[str, ...]
    body: str


def _load() -> dict[str, Runbook]:
    books = {}
    for path in sorted(RUNBOOK_DIR.glob("RB-*.md")):
        title, actions, body = path.read_text(encoding="utf-8").split("\n", 2)
        names = tuple(a.strip() for a in actions.removeprefix("actions:").split(",") if a.strip())
        books[path.stem] = Runbook(path.stem, title.removeprefix("title:").strip(), names, body.strip())
    return books


RUNBOOKS = _load()


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


_DOCS = {rid: Counter(_tokens(f"{b.title} {b.title} {b.body}")) for rid, b in RUNBOOKS.items()}
_AVG = sum(sum(d.values()) for d in _DOCS.values()) / len(_DOCS)


def search(query: str, top_k: int = 3) -> list[Runbook]:
    scores: dict[str, float] = {}
    for rid, doc in _DOCS.items():
        length = sum(doc.values())
        for term in set(_tokens(query)):
            tf = doc.get(term, 0)
            if tf:
                df = sum(1 for d in _DOCS.values() if term in d)
                idf = math.log(1 + (len(_DOCS) - df + 0.5) / (df + 0.5))
                scores[rid] = scores.get(rid, 0.0) + idf * tf * 2.5 / (tf + 1.5 * (0.25 + 0.75 * length / _AVG))
    return [RUNBOOKS[r] for r in sorted(scores, key=scores.get, reverse=True)[:top_k]]
