"""Score only the runbook search. No language model is needed.

    python eval/search_eval.py

It uses the same setting as the app: NIGHTSHIFT_EMBED_MODEL turns on the search by meaning.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nightshift.meaning import create_search, search_name
from nightshift.models import ModelError


def score(find) -> dict[str, dict]:
    queries = json.loads((ROOT / "eval/search_queries.json").read_text(encoding="utf-8"))["queries"]
    parts: dict[str, dict] = {name: {"total": 0, "first": 0, "top3": 0, "missed": []} for name in ("tuning", "final")}
    for book, query in queries.items():
        part = parts["tuning" if int(book[3:]) % 2 else "final"]
        hits = [b.id for b in find(query, 3)]
        part["total"] += 1
        part["first"] += hits[:1] == [book]
        part["top3"] += book in hits
        if book not in hits:
            part["missed"].append(book)
    return parts


if __name__ == "__main__":
    try:
        find = create_search()
        result = score(find)
    except ModelError as exc:
        sys.stderr.reconfigure(encoding="utf-8")
        raise SystemExit(str(exc))
    print(json.dumps({"search": search_name(find), **result}, ensure_ascii=False, indent=2))
