import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nightshift.app import create_app
from nightshift.runbooks import RUNBOOKS, search
from nightshift.agents import ACTIONS
from nightshift.sandbox import FAULTS


@pytest.fixture
def client(desk):
    return TestClient(create_app(desk))


def test_visitor_sees_the_break_and_the_repair(client):
    assert client.get("/sandbox/admin").status_code == 200
    client.post("/api/break", json={"fault": "cleanup"})
    assert client.get("/sandbox/admin").status_code == 503
    lines = client.post("/api/investigate", json={}).text.splitlines()
    run = json.loads(lines[-1])["run"]
    state = client.post("/api/approve", json={"run_id": run["id"]}).json()
    assert state["run"]["status"] == "resolved"
    assert client.get("/sandbox/admin").status_code == 200


def test_cache_fault_changes_the_real_header(client):
    assert "max-age" in client.get("/sandbox/static/site.css").headers["cache-control"]
    client.post("/api/break", json={"fault": "cache"})
    assert client.get("/sandbox/static/site.css").headers["cache-control"] == "no-store"


def test_other_sites_cannot_press_approve(client):
    assert client.post("/api/approve", content="run_id=x", headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.get("/api/state", headers={"Host": "evil.test"}).status_code == 400


@pytest.mark.parametrize("path", ["/sandbox/vault/auth_config.json", "/sandbox/media/..%2Fvault%2Fauth_config.json", "/nightshift/app.py", "/docs"])
def test_private_files_are_not_served(client, path):
    assert client.get(path).status_code == 404


def test_test_double_is_never_labelled_as_ai(client):
    assert client.get("/api/state").json()["is_ai"] is False


def test_runbooks_only_reference_known_actions():
    assert all(a in ACTIONS for b in RUNBOOKS.values() for a in b.actions)
    assert search("image 404 missing media after release")[0].id == "RB-02"
    assert search("") == []


def test_english_page_has_no_missing_text(client):
    english = json.loads(client.get("/en.js").text.split("const EN = ", 1)[1].rstrip().rstrip(";"))
    root = Path(__file__).resolve().parent.parent
    chinese = re.compile("[\u4e00-\u9fff]")
    # Every Chinese string in the page script, apart from comments and patterns, must have a translation.
    script = re.sub(r"^\s*//.*$|/\^.*?\$/", "", (root / "web/app.js").read_text(encoding="utf-8"), flags=re.M)
    wanted = {s for s in re.findall(r'"([^"\n]*)"', script) if chinese.search(s)} - {"繁體中文"}
    wanted |= set(re.findall(r"data-t>([^<]+)<", client.get("/").text)) | set(ACTIONS.values())
    wanted |= {text for f in client.get("/api/state").json()["faults"] for text in (f["label"], f["visitor_sees"])}
    source = "".join((root / "nightshift" / name).read_text(encoding="utf-8") for name in ("agents.py", "desk.py"))
    wanted |= set(re.findall(r'"label": "([^"]+)"|DeskError\("([^"]+)"', source) and
                  [a or b for a, b in re.findall(r'"label": "([^"]+)"|DeskError\("([^"]+)"', source)])
    assert len(wanted) > 120 and not [s for s in wanted if s not in english]
    assert not [v for v in english.values() if chinese.search(v)]


def test_english_shop_page_changes_only_the_words(client):
    client.post("/api/break", json={"fault": "real_lifecycle"})
    for path in ("/", "/admin", "/media/hero.svg", "/static/site.css"):
        zh, en = client.get(f"/sandbox{path}"), client.get(f"/sandbox{path}?lang=en")
        assert (zh.status_code, zh.headers["cache-control"]) == (en.status_code, en.headers["cache-control"])
        assert path == "/static/site.css" or not re.search("[\u4e00-\u9fff]", en.text)


def test_unknown_language_is_refused(client):
    assert client.post("/api/investigate", json={"lang": "xx"}).status_code == 422


def test_english_shift_answers_in_english(client):
    client.post("/api/break", json={"fault": "media"})
    run = json.loads(client.post("/api/investigate", json={"lang": "en"}).text.splitlines()[-1])["run"]
    assert run["lang"] == "en" and not re.search("[\u4e00-\u9fff]", run["proposal"]["diagnosis"])


def test_browser_cannot_show_a_stored_copy_of_a_missing_image(client):
    def image():
        return re.search(r'src="([^"]*hero[^"]*)"', client.get("/sandbox/?lang=en").text)[1]

    before = image()
    assert client.get(before).status_code == 200 and "lang=en" in before
    client.post("/api/break", json={"fault": "media"})
    assert image() != before and client.get(image()).status_code == 404
