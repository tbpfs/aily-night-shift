"""An append-only record of what was found, who decided, and what changed. One JSON object per line."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from nightshift.privacy import mask


class History:
    def __init__(self, path: Path | None) -> None:
        self.path = path

    def add(self, run_id: str, event: str, **data: object) -> None:
        """Raises OSError when the record cannot be written, so callers can refuse to act without one."""
        if self.path is None:
            return
        line = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run_id": run_id, "event": event, **mask(data)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def recent(self, limit: int = 20) -> list[dict]:
        """The newest runs first. Later events of a run update its earlier ones."""
        if self.path is None or not self.path.is_file():
            return []
        runs: dict[str, dict] = {}
        for text in self.path.read_text(encoding="utf-8").splitlines():
            try:
                line = json.loads(text)
                run = runs.setdefault(line["run_id"], {"started": line["time"], "steps": []})
            except (json.JSONDecodeError, KeyError, TypeError):
                continue  # A line cut short by a crash must not hide the others.
            run["steps"].append({"time": line["time"], "event": line["event"]})
            run.update({k: v for k, v in line.items() if k not in ("time", "event")})
        return list(runs.values())[::-1][:limit]
