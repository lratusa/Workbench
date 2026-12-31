"""The local channel: only programs on this PC that can read its key get in, and only to directed jobs."""
import json

import pytest
from fastapi.testclient import TestClient

from conftest import wait_for
from test_app import HOST, ME, app, client, inside  # noqa: F401

LINK = [("POST", "/api/link/jobs"), ("GET", "/api/link/jobs"), ("GET", "/api/link/jobs/x"), ("POST", "/api/link/jobs/x/reply"),
        ("POST", "/api/link/jobs/x/approve"), ("POST", "/api/link/jobs/x/cancel"), ("GET", "/api/link/jobs/x/changes"),
        ("GET", "/api/link/sessions"), ("GET", "/api/link/sessions/x")]


@pytest.fixture
def key(app, settings):  # noqa: F811
    return {"Authorization": "Bearer " + json.loads((settings.data_dir / "link.json").read_text())["key"]}


@pytest.fixture
def local(app, key):  # noqa: F811
    with TestClient(app, base_url="http://127.0.0.1:8790", headers=key) as c:
        yield c


def brief(local, settings, text="do it", **more):
    res = local.post("/api/link/jobs", json={"text": text, "title": "T", "cwd": str(settings.root / "Alpha"),
                                             "lead": {"agent": "claude", "session": "s1"}, **more})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def rested(local, job_id):
    return wait_for(lambda: (j := local.get(f"/api/link/jobs/{job_id}").json())["state"] == "done" and j)


@pytest.mark.parametrize("method,path", LINK)
def test_the_channel_needs_its_key(app, client, inside, method, path):  # noqa: F811
    assert inside.request(method, path, json={}).status_code == 401  # signing in on the page is not enough
    for wrong in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer "}):
        with TestClient(app, base_url="http://127.0.0.1:8790", headers=wrong) as c:
            assert c.request(method, path, json={}).status_code == 401


@pytest.mark.parametrize("method,path", LINK)
def test_the_key_is_worthless_from_the_tailnet(app, key, method, path):  # noqa: F811
    with TestClient(app, base_url=f"https://{HOST}", headers={**ME, **key}) as c:
        assert c.request(method, path, json={}).status_code == 401


def test_the_key_opens_nothing_else(local):
    assert local.get("/api/jobs").status_code == 401 and local.get("/api/projects").status_code == 401


def test_a_whole_exchange(local, settings):
    job_id = brief(local, settings, "EDIT one")
    job = rested(local, job_id)
    assert job["turns"][0]["changes"][0]["path"] == "made.txt"
    assert "+line for one" in local.get(f"/api/link/jobs/{job_id}/changes?round=1").json()[0]["patch"]
    local.post(f"/api/link/jobs/{job_id}/reply", json={"text": "EDIT two", "review": True})
    wait_for(lambda: len(local.get(f"/api/link/jobs/{job_id}").json()["turns"]) == 2)
    assert rested(local, job_id)["turns"][1]["review"]
    assert local.get(f"/api/link/jobs/{job_id}/changes").json()[0]["added"] == 2
    assert local.post(f"/api/link/jobs/{job_id}/approve", json={"text": "good", "round": 2}).json()["approved"]["text"] == "good"
    assert [j["id"] for j in local.get("/api/link/jobs").json()] == [job_id]


def test_only_directed_jobs_can_be_reached(local, inside, settings):  # noqa: F811
    other = inside.post("/api/jobs", json={"text": "x"}).json()["id"]
    assert local.get(f"/api/link/jobs/{other}").status_code == 404
    assert local.post(f"/api/link/jobs/{other}/reply", json={"text": "x"}).status_code == 404
    assert local.post(f"/api/link/jobs/{other}/cancel", json={}).status_code == 404
    assert local.get("/api/link/jobs").json() == []


def test_mistakes_come_back_in_words(local, settings):
    res = local.post("/api/link/jobs", json={"text": "x", "title": "T", "cwd": "Z:/nope", "lead": {"agent": "claude"}})
    assert res.status_code == 400 and "no folder" in res.json()["detail"]
    res = local.post("/api/link/jobs", json={"text": "x", "title": "T", "session": "gone", "lead": {"agent": "claude"}})
    assert res.status_code == 404


def test_looking_in_as_the_lead_does_not_count_as_the_person_having_seen_it(local, settings, app):  # noqa: F811
    job_id = brief(local, settings)
    rested(local, job_id)
    local.post(f"/api/link/jobs/{job_id}/approve", json={"text": "good", "round": 1})
    assert local.get(f"/api/link/jobs/{job_id}").json()["seen"] is False


def test_the_page_can_show_the_lines(local, inside, settings):  # noqa: F811
    job_id = brief(local, settings, "EDIT one")
    rested(local, job_id)
    assert "+line for one" in inside.get(f"/api/jobs/{job_id}/changes?round=1").json()[0]["patch"]
    assert inside.get(f"/api/jobs/{job_id}/changes?round=7").status_code == 404
    assert inside.get("/api/jobs/x/changes").status_code == 404


def test_the_key_stays_the_same_across_restarts(app, settings, fake_build):  # noqa: F811
    from workbench.link import link_key
    first = json.loads((settings.data_dir / "link.json").read_text())
    assert link_key(settings) == first["key"] and len(first["key"]) > 30 and first["url"] == f"http://127.0.0.1:{settings.port}"
