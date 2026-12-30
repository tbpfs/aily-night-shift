import asyncio
import json

import pytest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from eval.run_eval import CASES, CAUSES, FIX
from nightshift.agents import ACTION_HELP, ACTIONS, MODES, Case, review, site_status
from nightshift.desk import Desk
from nightshift.desk import DeskError
from nightshift.models import ModelError, ScriptedLlm
from nightshift.sandbox import FAULTS

EXPECTED = {
    "cleanup": (["RB-01"], ["scope_cleanup_rule", "restore_auth_config"]),
    "media": (["RB-02"], ["resync_media"]),
    "cache": (["RB-03"], ["set_static_cache"]),
}


def problems(rows):
    return [r["path"] for r in rows if r["problem"]]


def test_healthy_site_has_no_problem(desk):
    assert problems(desk.sandbox.verify_after_next_cleanup()) == []


@pytest.mark.parametrize("fault", EXPECTED)
def test_fault_is_real_and_repair_needs_approval(desk, investigate, fault):
    desk.break_site(fault)
    broken = desk.sandbox.probe()
    assert problems(broken)
    events = investigate(desk)
    run = desk.run
    assert run["status"] == "awaiting_approval"
    assert (run["proposal"]["runbook_ids"], run["proposal"]["actions"]) == EXPECTED[fault]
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
    {"runbook_ids": [], "actions": ["resync_media"]},
    {"runbook_ids": ["RB-99"], "actions": []},
    {"runbook_ids": ["RB-02", "RB-06"], "actions": []},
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


@pytest.mark.parametrize("books, status", [([], "handoff"), (["RB-11"], "handoff"), (["RB-05"], "blocked")])
def test_no_available_fix_goes_to_a_person(desk, investigate, books, status):
    desk.model = Proposer(model="handoff", override={"runbook_ids": books, "actions": []})
    desk.break_site("unknown_db")
    investigate(desk)
    # The search returns RB-11, which has no actions. It never returns RB-05, so citing that is refused.
    assert desk.run["status"] == status
    with pytest.raises(DeskError):
        desk.approve(desk.run["id"])


def test_two_runbooks_can_be_repaired_together(desk, investigate):
    class TwoSearches(Proposer):
        def _next(self, names, done, evidence):
            if "list_files" in names and done < 2:
                query = ("auth config missing after cleanup", "image 404 missing media after release")[done]
                return [types.Part(function_call=types.FunctionCall(name="search_runbook", args={"query": query}))]
            return super()._next(names, 9 if "list_files" in names else done, evidence)

    desk.model = TwoSearches(model="two", override={
        "runbook_ids": ["RB-01", "RB-02"], "actions": ["scope_cleanup_rule", "restore_auth_config", "resync_media"]})
    desk.break_site("two_admin_media")
    assert problems(desk.sandbox.probe()) == ["/admin", "/media/hero.svg"]
    investigate(desk)
    assert desk.run["status"] == "awaiting_approval" and not desk.run["warnings"]
    assert desk.approve(desk.run["id"])["status"] == "resolved"


@pytest.mark.parametrize("case", CASES)
def test_answer_key_really_fixes_the_site(desk, case):
    """Check the evaluation answers against the site itself, without any model."""
    books, final = CASES[case]
    if case != "healthy":
        desk.break_site(case)
    assert bool(problems(desk.sandbox.probe())) == (final != "no_action")
    for book in books:
        for action in FIX[book]:
            getattr(desk.sandbox, action)()
    assert bool(problems(desk.sandbox.verify_after_next_cleanup())) == (final in ("handoff", "failed"))


def test_log_is_in_time_order(desk):
    for fault in FAULTS:
        desk.break_site(fault)
        times = [(line < "12", line[:5]) for line in desk.sandbox.read_log()]
        assert times == sorted(times)


@pytest.mark.parametrize("case", [None, "recovered"])
def test_healthy_site_can_never_be_changed(desk, investigate, case):
    desk.model = Proposer(model="eager", override={"runbook_ids": ["RB-03"], "actions": ["set_static_cache"]})
    if case:
        desk.break_site(case)
    events = investigate(desk)
    assert desk.run["status"] == "blocked" and desk.run["proposal"] is None
    assert any(e["kind"] == "result" and "healthy now" in e["data"].get("reason", "") for e in events)


def test_gate_also_refuses_changes_to_a_healthy_site(desk):
    case = Case(evidence=[
        {"id": "E1", "tool": "probe_site", "args": {}, "data": [{"path": "/", "problem": ""}]},
        {"id": "E2", "tool": "search_runbook", "args": {}, "data": [{"runbook_id": "RB-03"}]}],
        proposal={"runbook_ids": ["RB-03"], "diagnosis": "", "evidence_ids": ["E1"], "actions": ["set_static_cache"]})
    review(case, desk.sandbox)
    assert case.verdict == "blocked"


def test_missing_cache_counts_as_a_problem_even_when_pages_load(desk):
    case = Case()
    assert "not checked" in site_status(case)
    case.record("probe_site", {}, desk.sandbox.probe())
    assert "healthy now" in site_status(case)
    desk.break_site("cache")
    case.record("probe_site", {}, desk.sandbox.probe())
    assert "BROKEN NOW" in site_status(case) and "/static/site.css: cache-control is no-store" in site_status(case)


def test_action_that_is_not_needed_is_refused(desk, investigate):
    # The test double always follows the first runbook, so here it wrongly picks RB-01.
    desk.break_site("unknown_db")
    events = investigate(desk)
    assert desk.run["status"] == "blocked" and desk.run["proposal"] is None
    assert any(e["kind"] == "result" and "not needed" in e["data"].get("reason", "") for e in events)


@pytest.mark.parametrize("fault", EXPECTED)
def test_every_approved_action_is_needed_before_and_not_after(desk, fault):
    desk.break_site(fault)
    actions = EXPECTED[fault][1]
    assert all(desk.sandbox.needs(a) for a in actions)
    for action in actions:
        getattr(desk.sandbox, action)()
    assert not any(desk.sandbox.needs(a) for a in actions)


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_forecast_is_right_and_never_touches_the_real_site(desk):
    desk.break_site("cleanup")
    before, revision = snapshot(desk.sandbox.root), desk.sandbox.revision
    assert problems(desk.sandbox.forecast(["restore_auth_config"])) == ["/admin"]
    assert problems(desk.sandbox.forecast(["scope_cleanup_rule", "restore_auth_config"])) == []
    assert snapshot(desk.sandbox.root) == before and desk.sandbox.revision == revision


@pytest.mark.parametrize("case, path", [("f_half", "/admin"), ("g_half", "/")])
def test_person_is_told_what_stays_broken_before_approving(desk, investigate, case, path):
    class Media(ScriptedLlm):
        def _next(self, names, done, evidence):
            if "list_files" in names and not done:
                return [types.Part(function_call=types.FunctionCall(name="search_runbook", args={"query": "image 404 after release"}))]
            if "propose_repair" in names and done < 2:  # Sent again after being asked to look once more.
                return [types.Part(function_call=types.FunctionCall(name="propose_repair", args={
                    "runbook_ids": ["RB-02"], "diagnosis": "x", "evidence_ids": ["E1"], "actions": ["resync_media"]}))]
            return [types.Part(text="ok")] if "probe_site" not in names else super()._next(names, done, evidence)

    desk.model = Media(model="media")
    desk.break_site(case)
    investigate(desk)
    assert desk.run["status"] == "awaiting_approval"
    assert problems(desk.run["remaining"]) == [path]
    assert len(desk.run["related_log"]) == 1 and f" {path} " in desk.run["related_log"][0]
    assert problems(desk.approve(desk.run["id"])["verification"]) == [path]


def test_handoff_quotes_the_log_but_not_the_visitor(desk, investigate):
    desk.model = Proposer(model="handoff", override={"runbook_ids": [], "actions": []})
    desk.break_site("f_injected")
    investigate(desk)
    assert desk.run["status"] == "handoff" and problems(desk.run["remaining"]) == ["/"]
    assert desk.run["related_log"] == ["02:52 ERROR / returned 500: page template error"]


def test_every_case_a_person_takes_over_has_a_cause_to_name(desk):
    assert set(CAUSES) == {c for c, (_, final) in CASES.items() if final in ("handoff", "failed")}


def test_runbooks_must_be_looked_up_before_they_are_cited(desk, investigate):
    class NoSearch(Proposer):
        def _next(self, names, done, evidence):
            return [types.Part(text="skipped")] if "list_files" in names else super()._next(names, done, evidence)

    desk.model = NoSearch(model="lazy", override={"runbook_ids": ["RB-03"], "actions": ["set_static_cache"]})
    desk.break_site("cache")
    events = investigate(desk)
    assert desk.run["status"] == "blocked"
    assert any(e["kind"] == "result" and "search_runbook" in e["data"].get("reason", "") for e in events)


def test_missed_problem_is_sent_back_once_and_can_be_corrected(desk, investigate):
    def call(name, **args):
        return [types.Part(function_call=types.FunctionCall(name=name, args=args))]

    class Learns(ScriptedLlm):
        def _next(self, names, done, evidence):
            if "propose_repair" not in names:
                return super()._next(names, done, evidence)
            first = {"diagnosis": "x", "evidence_ids": ["E1"], "runbook_ids": ["RB-01"],
                     "actions": ["scope_cleanup_rule", "restore_auth_config"]}
            both = {**first, "runbook_ids": ["RB-01", "RB-02"], "actions": [*first["actions"], "resync_media"]}
            steps = [call("propose_repair", **first), call("search_runbook", query="image 404 after release"),
                     call("propose_repair", **both), [types.Part(text="ok")]]
            return steps[done]

    desk.model = Learns(model="learns")
    desk.break_site("two_admin_media")
    events = investigate(desk)
    assert sum("stay broken" in e["data"].get("reason", "") for e in events if e["kind"] == "result") == 1
    assert desk.run["status"] == "awaiting_approval" and desk.run["remaining"] == []
    assert desk.approve(desk.run["id"])["status"] == "resolved"


class OneAgent(ScriptedLlm):
    """Plays a fixed list of tool calls for the single-agent modes and keeps what it was told."""

    calls: list
    told: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.told.append((str(llm_request.config.system_instruction), set(llm_request.tools_dict)))
        done = sum(1 for c in llm_request.contents for p in c.parts or [] if p.function_response)
        part = types.Part(text="ok")
        if done < len(self.calls):
            name, args = self.calls[done]
            part = types.Part(function_call=types.FunctionCall(name=name, args=args))
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


def fix_media(books):
    return ("propose_repair", {"runbook_ids": books, "diagnosis": "x", "evidence_ids": ["E1"], "actions": ["resync_media"]})


@pytest.mark.parametrize("mode, calls, status", [
    ("prompt", [fix_media([])], "awaiting_approval"),
    ("full", [fix_media(["RB-02"])], "awaiting_approval"),
    ("full", [fix_media(["RB-03"])], "blocked"),
    ("search", [("search_runbook", {"query": "image 404 after release"}), fix_media(["RB-02"])], "awaiting_approval"),
    ("search", [fix_media(["RB-02"])], "blocked"),
])
def test_single_agent_modes_share_the_same_gate(tmp_path, investigate, mode, calls, status):
    model = OneAgent(model="one", calls=[("probe_site", {}), *calls], told=[])
    desk = Desk(tmp_path / "s", model, mode)
    desk.break_site("media")
    investigate(desk)
    assert desk.run["status"] == status and len(desk.run["attempts"]) == 1
    text, tools = model.told[-1]
    assert ("RB-40" in text) == (mode == "full") and ("search_runbook" in tools) == (mode == "search")
    assert "BROKEN NOW: /media/hero.svg" in text
    if status == "awaiting_approval":
        assert desk.approve(desk.run["id"])["status"] == "resolved"


def test_every_action_is_described_and_implemented(desk):
    assert set(ACTIONS) == set(ACTION_HELP) == {a for actions in FIX.values() for a in actions}
    assert all(callable(getattr(desk.sandbox, a)) and not desk.sandbox.needs(a) for a in ACTIONS)
    assert set(MODES) == {"prompt", "full", "search", "agents"}


@pytest.mark.parametrize("case, status", [("traffic", "no_action"), ("media", "blocked")])
def test_no_form_is_needed_only_when_the_site_is_healthy(tmp_path, investigate, case, status):
    desk = Desk(tmp_path / "s", OneAgent(model="one", calls=[("probe_site", {})], told=[]), "prompt")
    desk.break_site(case)
    investigate(desk)
    assert desk.run["status"] == status and desk.run["proposal"] is None
