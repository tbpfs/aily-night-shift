"""One shift: break, investigate with ADK, wait for a person, repair, verify."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from pathlib import Path

from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.models.base_llm import BaseLlm
from google.adk.runners import InMemoryRunner
from google.genai import types

from nightshift.agents import ACTIONS, MODES, Case, build_night_shift
from nightshift.history import History
from nightshift.meaning import search_name
from nightshift.models import ModelError, ScriptedLlm
from nightshift.runbooks import search as keyword_search
from nightshift.sandbox import FAULTS, Sandbox

MAX_LLM_CALLS = 20
log = logging.getLogger("nightshift")


class DeskError(RuntimeError):
    """The requested step is not valid right now."""


class Desk:
    def __init__(self, root: Path, model: BaseLlm, mode: str = "agents", history: Path | None = None,
                 search: Callable = keyword_search) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown mode: {mode}")
        self.mode = mode
        self.sandbox = Sandbox(root)
        self.history = History(history)
        self.model = model
        self.search = search
        self.busy = False
        self.fault: str | None = None
        self.run: dict | None = None

    @property
    def is_ai(self) -> bool:
        return not isinstance(self.model, ScriptedLlm)

    def state(self) -> dict:
        return {"busy": self.busy, "fault": self.fault, "run": self.run, "site": self.sandbox.probe(),
                "model": self.model.model, "is_ai": self.is_ai}

    def _idle(self) -> None:
        if self.busy:
            raise DeskError("艾莉正在調查，請等她完成。")

    def reset(self) -> None:
        self._idle()
        self.sandbox.reset()
        self.fault = self.run = None

    def break_site(self, fault_id: str) -> None:
        self._idle()
        if fault_id not in FAULTS:
            raise DeskError("沒有這種故障。")
        self.sandbox.break_with(fault_id)
        self.fault, self.run = fault_id, None

    async def investigate(self, lang: str = "zh") -> AsyncGenerator[dict, None]:
        self._idle()
        self.busy = True
        started = time.perf_counter()
        case = Case(mode=self.mode, lang=lang, search=self.search)
        run = {"id": uuid.uuid4().hex, "status": "investigating", "lang": lang, "events": []}
        run["search"] = search_name(self.search) if self.mode in ("search", "agents") else None
        self.run = run
        calls = tokens = peak = 0
        prompt_tokens = 0
        reported_tokens = False

        def emit(kind: str, **data: object) -> dict:
            event = {"kind": kind, "ms": round((time.perf_counter() - started) * 1000), **data}
            run["events"].append(event)
            return event

        try:
            # The agents are never told which fault was injected.
            runner = InMemoryRunner(agent=build_night_shift(self.sandbox, case, self.model), app_name="nightshift")
            session = await runner.session_service.create_session(app_name="nightshift", user_id="local")
            async for event in runner.run_async(
                user_id="local", session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text="Please check the site now.")]),
                run_config=RunConfig(max_llm_calls=MAX_LLM_CALLS, streaming_mode=StreamingMode.NONE),
            ):
                if event.author not in ("user", "safety_gate") and event.content and event.content.role == "model":
                    calls += 1
                if event.usage_metadata and event.usage_metadata.total_token_count is not None:
                    reported_tokens = True
                    tokens += event.usage_metadata.total_token_count
                    prompt_tokens += event.usage_metadata.prompt_token_count or 0
                    peak = max(peak, event.usage_metadata.total_token_count)
                for part in (event.content.parts if event.content else None) or []:
                    if part.function_call:
                        yield emit("call", agent=event.author, tool=part.function_call.name, args=part.function_call.args)
                    elif part.function_response:
                        yield emit("result", agent=event.author, tool=part.function_response.name,
                                   data=part.function_response.response)
                    elif part.text and not part.thought:
                        yield emit("text", agent=event.author, text=part.text)
            run["status"] = {"ready": "awaiting_approval", "no_action": "no_action", "handoff": "handoff"}.get(case.verdict, "blocked")
        except ModelError as exc:
            run["status"] = "error"
            yield emit("error", text=str(exc))
        except Exception as exc:  # Show the failure instead of pretending the shift finished.
            log.exception("Investigation failed")
            run["status"] = "error"
            yield emit("error", text=f"調查中斷：{type(exc).__name__}")
        finally:
            if run["status"] == "investigating":
                run["status"] = "error"
            run.update(
                proposal=case.proposal, checks=case.checks, warnings=case.warnings, evidence=case.evidence,
                remaining=case.remaining, related_log=case.related_log, attempts=case.attempts,
                action_labels=[ACTIONS.get(a, a) for a in (case.proposal or {}).get("actions", [])],
                revision=self.sandbox.revision, llm_calls=calls, tokens=tokens if reported_tokens else None,
                prompt_tokens=prompt_tokens if reported_tokens else None,
                peak_call_tokens=peak if reported_tokens else None,
                elapsed_ms=round((time.perf_counter() - started) * 1000), model=self.model.model, is_ai=self.is_ai,
            )
            self.busy = False
            try:
                self.history.add(run["id"], "investigated", drill=self.fault, lang=lang, **{k: run[k] for k in (
                    "status", "model", "is_ai", "search", "proposal", "remaining", "llm_calls", "tokens", "elapsed_ms")})
            except OSError:
                log.exception("The history file cannot be written")
        yield {"kind": "done", "run": run}

    def _pending(self, run_id: str) -> dict:
        self._idle()
        if not self.run or self.run["id"] != run_id or self.run["status"] != "awaiting_approval":
            raise DeskError("這個提案已經失效或處理過了。")
        return self.run

    def _note(self, run: dict, event: str, **data: object) -> None:
        try:
            self.history.add(run["id"], event, **data)
        except OSError as exc:
            raise DeskError("處理紀錄寫不進去，所以沒有執行。") from exc

    def reject(self, run_id: str) -> dict:
        run = self._pending(run_id)
        self._note(run, "rejected", status="rejected")
        run["status"] = "rejected"
        return run

    def approve(self, run_id: str) -> dict:
        run = self._pending(run_id)
        if run["revision"] != self.sandbox.revision:
            run["status"] = "stale"
            raise DeskError("網站在提案後有變動，請重新調查。")
        self._note(run, "approved", status="approved")  # No record, no change.
        run["results"] = [getattr(self.sandbox, name)() for name in run["proposal"]["actions"] if name in ACTIONS]
        run["verification"] = self.sandbox.verify_after_next_cleanup()
        run["status"] = "failed" if any(row["problem"] for row in run["verification"]) else "resolved"
        try:
            self.history.add(run["id"], "repaired", status=run["status"], results=run["results"],
                             still_broken=[row["path"] for row in run["verification"] if row["problem"]])
        except OSError:
            log.exception("The history file cannot be written")
        return run
