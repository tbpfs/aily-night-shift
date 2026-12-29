import asyncio
import json

import pytest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from nightshift.desk import DeskError
from nightshift.models import ModelError, ScriptedLlm
from nightshift.sandbox import FAULTS

EXPECTED = {
    "cleanup": ("RB-01", ["scope_cleanup_rule", "restore_auth_config"]),
    "media": ("RB-02", ["resync_media"]),
    "cache": ("RB-03", ["set_static_cache"]),
}


def problems(rows):
    return [r["path"] for r in rows if r["problem"]]


def test_healthy_site_has_no_problem(desk):
    assert problems(desk.sandbox.verify_after_next_cleanup()) == []


@pytest.mark.parametrize("fault", FAULTS)
def test_fault_is_real_and_repair_needs_approval(desk, investigate, fault):
    desk.break_site(fault)
    broken = desk.sandbox.probe()
    assert problems(broken)
    events = investigate(desk)
    run = desk.run
    assert run["status"] == "awaiting_approval"
    assert (run["proposal"]["runbook_id"], run["proposal"]["actions"]) == EXPECTED[fault]
    assert desk.sandbox.probe() == broken, "investigation must not change the site"
    agents = list(dict.fromkeys(e["agent"] for e in events if "agent" in e))
    assert agents == ["triage", "investigator", "repair_planner", "safety_gate"]
    assert desk.approve(run["id"])["status"] == "resolved"
    assert problems(desk.sandbox.probe()) == []


def test_healthy_site_gets_no_repair(desk, investigate):
    investigate(desk)
    assert desk.run["status"] == "no_action"
    with pytest.raises(DeskError):
        desk.approve(desk.run["id"])


def test_fault_id_is_never_sent_to_the_model(desk, investigate):
    seen = []

    class Spy(ScriptedLlm):
        async def generate_content_async(self, llm_request, stream=False):
            seen.append(str(llm_request.config.system_instruction) + str(llm_request.contents))
            async for r in super().generate_content_async(llm_request, stream):
                yield r

    desk.model = Spy(model="spy")
    desk.break_site("cleanup")
    investigate(desk)
    text = "".join(seen)
    assert FAULTS["cleanup"].label not in text and "fault" not in text.lower()


def test_restoring_without_fixing_the_cause_fails_verification(desk):
    desk.break_site("cleanup")
    desk.sandbox.restore_auth_config()
    assert problems(desk.sandbox.probe()) == []
    assert problems(desk.sandbox.verify_after_next_cleanup()) == ["/admin"]


def test_reject_leaves_site_broken_and_ends_proposal(desk, investigate):
    desk.break_site("media")
    investigate(desk)
    desk.reject(desk.run["id"])
    assert problems(desk.sandbox.probe())
    with pytest.raises(DeskError):
        desk.approve(desk.run["id"])


def test_approval_is_single_use_and_bound_to_the_run(desk, investigate):
    desk.break_site("cache")
    investigate(desk)
    with pytest.raises(DeskError):
        desk.approve("someone-elses-run")
    desk.approve(desk.run["id"])
    with pytest.raises(DeskError):
        desk.approve(desk.run["id"])


def test_stale_proposal_is_refused(desk, investigate):
    desk.break_site("media")
    investigate(desk)
    desk.sandbox.break_with("cache")
    with pytest.raises(DeskError):
        desk.approve(desk.run["id"])
    assert desk.run["status"] == "stale"


class Proposer(ScriptedLlm):
    """Behaves normally until the final proposal, then sends the given arguments."""

    override: dict

    def _next(self, names, done, evidence):
        parts = super()._next(names, done, evidence)
        call = parts[0].function_call
        if call and call.name == "propose_repair":
            call.args = {**call.args, **self.override}
        return parts


@pytest.mark.parametrize("override", [
    {"actions": ["delete_everything"]},
    {"actions": ["set_static_cache"]},
    {"actions": []},
    {"actions": ["resync_media", "resync_media"]},
    {"runbook_id": "NONE", "actions": ["resync_media"]},
    {"runbook_id": "RB-06", "actions": []},
    {"evidence_ids": ["E99"]},
    {"evidence_ids": ["E5"]},
])
def test_unsafe_proposals_are_blocked(desk, investigate, override):
    desk.model = Proposer(model="bad", override=override)
    desk.break_site("media")
    investigate(desk)
    assert desk.run["status"] == "blocked"
    with pytest.raises(DeskError):
        desk.approve(desk.run["id"])
    assert problems(desk.sandbox.probe())


def test_incomplete_repair_warns_and_is_not_called_fixed(desk, investigate):
    desk.model = Proposer(model="partial", override={"actions": ["restore_auth_config"]})
    desk.break_site("cleanup")
    investigate(desk)
    assert desk.run["warnings"]
    assert desk.approve(desk.run["id"])["status"] == "failed"


def test_model_failure_is_shown_without_fallback(desk, investigate):
    class Down(ScriptedLlm):
        async def generate_content_async(self, llm_request, stream=False):
            raise ModelError("連不上本機模型")
            yield

    desk.model = Down(model="down")
    desk.break_site("media")
    events = investigate(desk)
    assert desk.run["status"] == "error" and not desk.busy
    assert any(e["kind"] == "error" and "連不上" in e["text"] for e in events)


def test_endless_tool_loop_is_stopped(desk, investigate):
    class Loop(ScriptedLlm):
        async def generate_content_async(self, llm_request, stream=False):
            yield LlmResponse(content=types.Content(role="model", parts=[
                types.Part(function_call=types.FunctionCall(name="probe_site", args={}))]))

    desk.model = Loop(model="loop")
    investigate(desk)
    assert desk.run["status"] == "error" and desk.run["llm_calls"] <= 20


def test_closing_the_stream_releases_the_desk(desk):
    async def leave_early():
        events = desk.investigate()
        await events.__anext__()
        await events.aclose()
    asyncio.run(leave_early())
    assert not desk.busy and desk.run["status"] == "error"
    json.dumps(desk.state())
