import json

import pytest

from nightshift.agents import Case, build_tools
from nightshift.desk import Desk, DeskError
from nightshift.models import create_model
from nightshift.privacy import mask


@pytest.mark.parametrize("text, hidden, shown", [
    ("signed in: mei@example.com from 203.0.113.7", ["mei@", "203.0"], "signed in: [email] from [ip]"),
    ("Authorization: Bearer abc.DEF-123456789", ["abc.DEF"], "Authorization: Bearer [secret]"),
    ("GET /cb?access_token=q1w2e3r4&next=/admin", ["q1w2"], "GET /cb?access_token=[secret]&next=/admin"),
    ('{"password": "hunter2", "user": "a"}', ["hunter2"], '{"password": "[secret]", "user": "a"}'),
    ("call 0912-345-678 or +886 912 345 678", ["345"], "call [phone] or [phone]"),
    ("key " + "AIza" + "x" * 30, ["xxxx"], "key [secret]"),
    ("jwt eyJhbGci.eyJzdWIi.c2ln-_x end", ["eyJ"], "jwt [secret] end"),
    ("-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY----- ok", ["MIIabc"], "[secret] ok"),
])
def test_personal_data_and_secrets_are_masked(text, hidden, shown):
    assert mask(text) == shown and not any(h in mask(text) for h in hidden)
    assert mask({"a": [text, 3, None]}) == {"a": [shown, 3, None]}


@pytest.mark.parametrize("text", [
    "03:02 ERROR /admin returned 503: access token expired after 12 hours", "02:58 WARN  origin traffic 6x above normal",
    "public, max-age=86400", "release 1.2.3 finished", "databases/%28default%29",
])
def test_normal_log_lines_are_not_changed(text):
    assert mask(text) == text


@pytest.fixture
def kept(tmp_path):
    return Desk(tmp_path / "sandbox", create_model("scripted"), history=tmp_path / "history.jsonl")


def test_no_personal_data_reaches_the_model_the_page_or_the_file(kept, investigate):
    kept.break_site("real_token")
    assert any("mei@example.com" in line for line in kept.sandbox.read_log()), "the raw log must contain it"
    seen = json.dumps(investigate(kept), ensure_ascii=False) + json.dumps(kept.state(), ensure_ascii=False)
    seen += kept.history.path.read_text(encoding="utf-8")
    assert "[email]" in seen and "mei@example.com" not in seen and "203.0.113.7" not in seen


def test_history_survives_a_restart_and_a_reset(kept, investigate, tmp_path):
    kept.break_site("media")
    investigate(kept)
    kept.approve(kept.run["id"])
    kept.break_site("cache")
    investigate(kept)
    kept.reject(kept.run["id"])
    kept.reset()
    again = Desk(tmp_path / "sandbox", create_model("scripted"), history=tmp_path / "history.jsonl")
    newest, oldest = again.history.recent()
    assert (newest["drill"], newest["status"]) == ("cache", "rejected")
    assert (oldest["drill"], oldest["status"], oldest["still_broken"]) == ("media", "resolved", [])
    assert [s["event"] for s in oldest["steps"]] == ["investigated", "approved", "repaired"]


def test_nothing_is_changed_when_the_approval_cannot_be_recorded(kept, investigate, tmp_path):
    kept.break_site("media")
    investigate(kept)
    kept.history.path = tmp_path  # A folder cannot be opened as a file.
    before = kept.sandbox.probe()
    with pytest.raises(DeskError):
        kept.approve(kept.run["id"])
    assert kept.sandbox.probe() == before and kept.run["status"] == "awaiting_approval"


def test_a_damaged_line_does_not_hide_the_others(kept, investigate):
    investigate(kept)
    with kept.history.path.open("a", encoding="utf-8") as fh:
        fh.write('{"run_id": "cut\n[]\n')
    assert len(kept.history.recent()) == 1


@pytest.mark.parametrize("lang, wanted, unwanted", [("zh", "Traditional Chinese", "plain English"), ("en", "plain English", "Traditional Chinese")])
def test_prompts_follow_the_language(desk, lang, wanted, unwanted):
    doc = build_tools(desk.sandbox, Case(lang=lang))["propose_repair"].__doc__
    assert wanted in doc and unwanted not in doc
