import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from teach_me.config import Config
from teach_me.mcp import TurnContext
from teach_me.server import create_app

FAKE = [sys.executable, str(Path(__file__).with_name("fake_claude.py"))]


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    return create_app(Config(claude_cmd=FAKE), data_dir=tmp_path / "data", home=tmp_path / "home")


@pytest.fixture
def client(app):
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture
def rid(client, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("one\ntwo\npassword = 'abcdefgh1234'\n")
    (repo / ".env").write_text("K=v")
    return client.post("/api/repos", json={"path": f'"{repo}"'}).json()["id"]


def test_foreign_host_rejected(client):
    assert client.get("/api/repos", headers={"host": "evil.com:8765"}).status_code == 403
    assert client.get("/api/repos", headers={"host": "localhost:8765"}).status_code == 200


def test_foreign_origin_post_rejected(client, rid):
    for origin, code in (("http://evil.com", 403), ("null", 403), ("http://127.0.0.1:8765", 200)):
        assert client.post(f"/api/repos/{rid}/cancel", headers={"origin": origin}).status_code == code


def test_register_missing_folder_400(client):
    r = client.post("/api/repos", json={"path": "Z:/nope"})
    assert r.status_code == 400 and "Z:/nope" in r.json()["detail"]
    assert client.post("/api/repos", json={"path": "  "}).status_code == 400


def test_unknown_repo_404(client):
    assert client.get("/api/repos/nope/state").status_code == 404
    assert client.get("/r/nope").status_code == 404


def test_state(client, rid):
    s = client.get(f"/api/repos/{rid}/state").json()
    assert s["repo"]["id"] == rid and s["busy"] is False
    assert s["messages"] == s["cards"] == s["events"] == s["sessions"] == []


def test_ask_then_state_has_answer_and_busy_is_409(client, rid):
    assert client.post(f"/api/repos/{rid}/ask", json={"text": "HANG"}).status_code == 200
    assert client.post(f"/api/repos/{rid}/ask", json={"text": "x"}).status_code == 409
    assert client.post(f"/api/repos/{rid}/ask", json={"text": "  "}).status_code == 400
    client.post(f"/api/repos/{rid}/cancel")


def test_snippet(client, rid):
    get = lambda **p: client.get(f"/api/repos/{rid}/snippet", params=p)
    assert get(path="a.py", start=1, end=2).json() == {"text": "one\ntwo", "total": 3}
    assert "abcdefgh" not in get(path="a.py", start=3, end=3).json()["text"]
    assert get(path=".env", start=1, end=1).status_code == 403
    assert get(path="../data/teach_me.db", start=1, end=1).status_code == 403
    assert get(path="gone.py", start=1, end=1).status_code == 404


def test_mcp_needs_a_live_token(client, app, rid):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert client.post("/mcp/guess", json=body).status_code == 404
    app.state.engine.turns["tok"] = TurnContext(rid, "x", 1, None, None)
    assert client.post("/mcp/tok", json=body).json()["result"]["tools"]
    assert client.post("/mcp/tok", json={"method": "notifications/initialized"}).status_code == 202
    assert client.get("/mcp/tok").status_code == 405


def test_pages_forbid_inline_script(client, rid):
    csp = client.get(f"/r/{rid}").headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]


def test_health(client):
    assert client.get("/api/health").json()["app"] == "teach_me"


def test_older_events_can_be_loaded(client, app, rid):
    from teach_me.events import Event
    for i in range(400):
        app.state.store.add_event(rid, Event(i, "claude", "new" if i > 9 else "old", "assistant_text", text=str(i), raw_offset=i))
    first = client.get(f"/api/repos/{rid}/state").json()["events"][0]
    page = client.get(f"/api/repos/{rid}/events", params={"before_ts": first["ts"], "before_id": first["id"]}).json()
    assert [e["text"] for e in page][-1] == "99" and len(page) == 100
    assert len(client.get(f"/api/repos/{rid}/events", params={"session_id": "old"}).json()) == 10
