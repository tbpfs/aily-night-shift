import json

import pytest
from fastapi.testclient import TestClient

from nightshift.app import create_app
from nightshift.runbooks import RUNBOOKS, search
from nightshift.agents import ACTIONS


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
