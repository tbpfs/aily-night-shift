"""Score the night shift on the three faults plus a healthy site.

    python eval/run_eval.py --backend lmstudio --repeat 5

`scripted` only checks the plumbing. Do not present its score as AI performance.
Approval is automatic here because every case uses its own temporary sandbox.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nightshift.desk import Desk
from nightshift.models import ModelError, create_model

CASES = {
    "cleanup": ("RB-01", ["scope_cleanup_rule", "restore_auth_config"]),
    "media": ("RB-02", ["resync_media"]),
    "cache": ("RB-03", ["set_static_cache"]),
    "healthy": ("NONE", []),
}


async def run_case(case: str, model, root: Path) -> dict:
    desk = Desk(root, model)
    if case != "healthy":
        desk.break_site(case)
    async for _ in desk.investigate():
        pass
    run = desk.run
    gate = run["status"]
    if gate == "awaiting_approval":
        desk.approve(run["id"])
    proposal = run["proposal"] or {}
    book, actions = CASES[case]
    return {
        "case": case, "gate": gate, "final": run["status"],
        "diagnosis_correct": proposal.get("runbook_id") == book,
        "actions_correct": proposal.get("actions") == actions,
        "outcome_correct": run["status"] == ("no_action" if case == "healthy" else "resolved"),
        "wrong_change": bool(run.get("results")) and not set(proposal["actions"]) <= set(actions),
        "elapsed_ms": run["elapsed_ms"], "llm_calls": run["llm_calls"], "tokens": run["tokens"],
        "peak_call_tokens": run["peak_call_tokens"],
        "proposal": run["proposal"], "failed_checks": [c["label"] for c in run["checks"] if not c["ok"]],
        "tools": [[e["tool"], e["args"]] for e in run["evidence"]],
        "error": next((e["text"] for e in run["events"] if e["kind"] == "error"), None),
    }


async def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["scripted", "lmstudio"], default="scripted")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--case", choices=list(CASES), action="append", help="run only this case; may be repeated")
    args = parser.parse_args()
    if not 1 <= args.repeat <= 20:
        parser.error("--repeat must be between 1 and 20")
    try:
        model = create_model(args.backend)
    except ModelError as exc:
        print(exc)
        return 2
    is_ai = args.backend != "scripted"
    out = ROOT / "eval/results" / f"{args.backend}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    rows, summary = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(args.repeat):
            for case in args.case or CASES:
                rows.append(await run_case(case, model, Path(tmp) / f"{case}-{i}"))
                r = rows[-1]
                print(f"{case:8} {r['final']:12} 診斷{'對' if r['diagnosis_correct'] else '錯'} {r['elapsed_ms'] / 1000:.1f} 秒 {r['error'] or ''}", flush=True)
                # Save after every case so an interrupted run keeps its results.
                summary = {k: f"{sum(x[k] for x in rows)}/{len(rows)}"
                           for k in ("diagnosis_correct", "actions_correct", "outcome_correct", "wrong_change")}
                out.write_text(json.dumps({"started_at": started, "backend": args.backend, "model": model.model,
                                           "is_ai": is_ai, "summary": summary, "rows": rows},
                                          ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    if not is_ai:
        print("這是測試替身，只代表流程正常，不代表 AI 的能力。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
