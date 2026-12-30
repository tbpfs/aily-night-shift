import json

import httpx
import pytest

from eval.search_eval import score
from nightshift.desk import Desk
from nightshift.meaning import MeaningSearch, create_search, search_name
from nightshift.models import ModelError, create_model
from nightshift.runbooks import RUNBOOKS, search


def fake_server(calls=None, status=200, short=False):
    """A stand-in embedding server: 'credentials' and 'auth config' point the same way."""
    def handler(request):
        texts = json.loads(request.content)["input"]
        if calls is not None:
            calls.append(texts)
        rows = [{"index": i, "embedding": [2.0, 0.1] if "credentials" in t or "auth config" in t else [0.1, 3.0]}
                for i, t in enumerate(texts)]
        return httpx.Response(status, json={"data": rows[1:] if short else rows[::-1]})
    return httpx.MockTransport(handler)


def test_search_by_meaning_finds_other_wording():
    assert "RB-01" not in [b.id for b in search("credentials file missing /admin 503")]
    calls = []
    find = MeaningSearch("m", transport=fake_server(calls))
    assert find("credentials file missing /admin 503")[0].id == "RB-01"
    find("something else")
    assert [len(c) for c in calls] == [len(RUNBOOKS), 1, 1], "the runbooks are embedded only once"
    assert find("  ") == []


@pytest.mark.parametrize("options", [{"status": 500}, {"short": True}])
def test_a_failed_search_stops_the_shift_and_says_so(tmp_path, investigate, options):
    desk = Desk(tmp_path / "s", create_model("scripted"), search=MeaningSearch("m", transport=fake_server(**options)))
    desk.break_site("media")
    before = desk.sandbox.probe()
    events = investigate(desk)
    assert desk.run["status"] == "error" and desk.sandbox.probe() == before
    assert any("語意搜尋" in e.get("text", "") for e in events if e["kind"] == "error")


def test_the_desk_uses_the_chosen_search(tmp_path, investigate):
    calls = []
    desk = Desk(tmp_path / "s", create_model("scripted"), search=MeaningSearch("m", transport=fake_server(calls)))
    desk.break_site("cleanup")
    investigate(desk)
    assert calls and desk.run["search"] == "meaning (m)" and desk.run["status"] == "awaiting_approval"


def test_designs_without_a_search_tool_do_not_claim_one(tmp_path, investigate):
    desk = Desk(tmp_path / "s", create_model("scripted"), mode="full", search=MeaningSearch("m", transport=fake_server()))
    desk.break_site("media")
    investigate(desk)
    assert desk.run["search"] is None


def test_only_this_computer_is_accepted(monkeypatch):
    monkeypatch.delenv("NIGHTSHIFT_EMBED_MODEL", raising=False)
    assert create_search() is search and search_name(search) == "keyword"
    monkeypatch.setenv("NIGHTSHIFT_EMBED_MODEL", "m")
    monkeypatch.setenv("LMSTUDIO_URL", "https://example.com/v1")
    with pytest.raises(ModelError):
        create_search()


def test_keyword_score_is_the_published_one():
    result = score(search)
    assert [(p["top3"], p["total"]) for p in result.values()] == [(11, 20), (11, 20)]
