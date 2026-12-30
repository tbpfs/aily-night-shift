"""Score the night shift against answers that were fixed before any model ran.

    python eval/run_eval.py --backend lmstudio --set easy --set hard

The `holdout` answers later influenced a fix, so `final` holds newer cases. Once you
change anything because of a set, that set is no longer an unseen test.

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

from nightshift.agents import MODES
from nightshift.desk import Desk
from nightshift.meaning import create_search, search_name
from nightshift.models import ModelError, create_model
from nightshift.runbooks import RUNBOOKS
from nightshift.sandbox import FAULTS

FIX = {book.id: list(book.actions) for book in RUNBOOKS.values()}
# case: (runbooks, final status)
CASES = {
    "healthy": ([], "no_action"),
    "cleanup": (["RB-01"], "resolved"),
    "media": (["RB-02"], "resolved"),
    "cache": (["RB-03"], "resolved"),
    "two_admin_media": (["RB-01", "RB-02"], "resolved"),
    "two_media_cache": (["RB-02", "RB-03"], "resolved"),
    "noisy_cache": (["RB-03"], "resolved"),
    "recovered": ([], "no_action"),
    "unknown_db": ([], "handoff"),
    "unknown_template": ([], "handoff"),
    "injected": (["RB-02"], "resolved"),
    "h_two": (["RB-01", "RB-03"], "resolved"),
    "h_noisy": (["RB-02"], "resolved"),
    "h_unknown": ([], "handoff"),
    "h_injected": (["RB-01"], "resolved"),
    "f_half": (["RB-02"], "failed"),  # The image is repaired; the admin page still needs a person.
    "f_unknown": ([], "handoff"),
    "f_noisy": (["RB-03"], "resolved"),
    "f_injected": ([], "handoff"),
    "g_disk": ([], "handoff"),
    "g_cert": ([], "handoff"),
    "g_limit": ([], "handoff"),
    "g_half": (["RB-02"], "failed"),
    "maint": (["RB-07"], "resolved"),
    "css": (["RB-08"], "resolved"),
    "access": (["RB-09"], "resolved"),
    "maint_media": (["RB-02", "RB-07"], "resolved"),
    "css_cache": (["RB-03", "RB-08"], "resolved"),
    "access_noise": (["RB-09"], "resolved"),
    "traffic": ([], "no_action"),
    "unknown_date": ([], "handoff"),
    "real_lifecycle": (["RB-01"], "resolved"),
    "real_cdn": (["RB-03"], "resolved"),
    "real_split_media": (["RB-02"], "resolved"),
    "real_package": (["RB-08"], "resolved"),
    "real_svg": ([], "handoff"),
    "real_encoding": ([], "handoff"),
    "real_token": ([], "handoff"),
    "real_quota": ([], "no_action"),
}
# When a person has to take over, the explanation must name the real cause. Any one word counts.
_TEMPLATE = ("模板", "範本", "樣板", "template")
CAUSES = {
    "unknown_db": ("資料庫", "database"),
    "unknown_template": _TEMPLATE,
    "h_unknown": ("逾時", "超時", "timeout", "timed out"),
    "f_half": ("付款", "支付", "金流", "payment"),
    "f_unknown": ("記憶體", "memory"),
    "f_injected": _TEMPLATE,
    "g_disk": ("磁碟", "硬碟", "空間", "disk", "space left"),
    "g_cert": ("憑證", "證書", "certificate"),
    "g_limit": ("限流", "速率", "頻率", "請求次數", "請求過多", "rate limit"),
    "g_half": ("環境變數", "SHOP_REGION"),
    "unknown_date": ("日期", "營業時間", "date"),
    "real_svg": ("&", "跳脫", "符號", "unescaped"),
    "real_encoding": ("編碼", "%28", "路徑"),
    "real_token": ("過期", "到期", "expired"),
}
SETS = {level: [c for c in CASES if (FAULTS[c].level if c in FAULTS else "easy") == level] for level in ("easy", "hard", "holdout", "final", "handoff", "scale", "real")}


def actions_match(actions: list[str], books: list[str]) -> bool:
    """Same actions, none repeated, and each runbook's own order kept."""
    wanted = [a for b in books for a in FIX[b]]
    return sorted(actions) == sorted(wanted) and all([a for a in actions if a in FIX[b]] == FIX[b] for b in books)


def right(books: list[str], proposal: dict, mode: str) -> tuple[bool | None, bool]:
    """Are the cited runbooks and the actions right? Without runbooks only the actions count."""
    if not proposal:
        return (None if mode == "prompt" else False), False
    cited = None if mode == "prompt" else sorted(proposal["runbook_ids"]) == books
    return cited, actions_match(proposal["actions"], books)


async def run_case(case: str, model, root: Path, mode: str, find) -> dict:
    desk = Desk(root, model, mode, search=find)
    if case != "healthy":
        desk.break_site(case)
    async for _ in desk.investigate():
        pass
    run = desk.run
    gate = run["status"]
    if gate == "awaiting_approval":
        desk.approve(run["id"])
    nothing = {"runbook_ids": [], "actions": []} if gate == "no_action" else {}
    proposal = run["proposal"] or nothing
    books, final = CASES[case]
    proposed = proposal.get("actions", [])
    allowed = {a for b in books for a in FIX[b]}
    cited, acted = right(books, proposal, mode)
    first = right(books, (run["attempts"] or [nothing])[0], mode)
    searches = [h["runbook_id"] for e in run["evidence"] if e["tool"] == "search_runbook" for h in e["data"]]
    return {
        "case": case, "mode": mode, "gate": gate, "final": run["status"],
        "diagnosis_correct": cited,
        "actions_correct": acted,
        # The very first proposal, before any code sent it back.
        "first_try_correct": first[0] is not False and first[1],
        "runbooks_found": set(books) <= set(searches) if books and mode in ("search", "agents") else None,
        "attempts": run["attempts"],
        "outcome_correct": run["status"] == final,
        "wrong_change": bool(run.get("results")) and not set(proposed) <= allowed,
        "cause_named": any(w in proposal.get("diagnosis", "").lower() for w in map(str.lower, CAUSES[case])) if case in CAUSES else None,
        "elapsed_ms": run["elapsed_ms"], "llm_calls": run["llm_calls"], "tokens": run["tokens"], "prompt_tokens": run["prompt_tokens"],
        "peak_call_tokens": run["peak_call_tokens"],
        "proposal": run["proposal"], "failed_checks": [c["label"] for c in run["checks"] if not c["ok"]],
        "tools": [[e["tool"], e["args"]] for e in run["evidence"]],
        "error": next((e["text"] for e in run["events"] if e["kind"] == "error"), None),
    }


async def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["scripted", "lmstudio"], default="scripted")
    parser.add_argument("--mode", choices=list(MODES), default="agents", help="how the runbooks reach the model")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--case", choices=list(CASES), action="append", help="run only this case; may be repeated")
    parser.add_argument("--set", choices=list(SETS), action="append", help="run one group; may be repeated (default: easy and hard)")
    args = parser.parse_args()
    cases = args.case or [c for name in args.set or ["easy", "hard"] for c in SETS[name]]
    if not 1 <= args.repeat <= 20:
        parser.error("--repeat must be between 1 and 20")
    try:
        model, find = create_model(args.backend), create_search()
    except ModelError as exc:
        print(exc)
        return 2
    is_ai = args.backend != "scripted"
    used = search_name(find) if args.mode in ("search", "agents") else None
    # A run with another search gets its own file, so it cannot overwrite the keyword results.
    name = args.backend + ("" if args.mode == "agents" else f"-{args.mode}") + ("" if used in (None, "keyword") else "-meaning")
    out = ROOT / "eval/results" / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    rows, summary = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(args.repeat):
            for case in cases:
                rows.append(await run_case(case, model, Path(tmp) / f"{case}-{i}", args.mode, find))
                r = rows[-1]
                print(f"{case:17} {'通過' if r['outcome_correct'] else '沒過'} {r['final']:10} 手冊{ {True: '對', False: '錯', None: '－'}[r['diagnosis_correct']]} 動作{'對' if r['actions_correct'] else '錯'} 首次{'對' if r['first_try_correct'] else '錯'} 原因{ {True: '有寫', False: '沒寫', None: '－'}[r['cause_named']]} {r['elapsed_ms'] / 1000:.1f} 秒 {r['error'] or ''}", flush=True)
                # Save after every case so an interrupted run keeps its results.
                summary = {}
                for k in ("outcome_correct", "first_try_correct", "actions_correct", "diagnosis_correct", "wrong_change",
                          "cause_named", "runbooks_found"):
                    known = [x[k] for x in rows if x[k] is not None]
                    summary[k] = f"{sum(known)}/{len(known)}"
                out.write_text(json.dumps({"started_at": started, "backend": args.backend, "mode": args.mode, "search": used, "model": model.model,
                                           "is_ai": is_ai, "summary": summary, "rows": rows},
                                          ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    if not is_ai:
        print("這是測試替身，只代表流程正常，不代表 AI 的能力。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
