"""Small real owner/phone integration tests. No login or model needed."""
import json
from pathlib import Path
import socket
import pytest
from fastapi.testclient import TestClient

from workbench.__main__ import configure, build
from workbench.config import load
from workbench.auth import Auth
from workbench.service import LocalSessions


@pytest.fixture
def config(tmp_path):
    root = tmp_path / "projects"
    folder = root / "Scores"
    folder.mkdir(parents=True)
    (folder / "scores.py").write_text("score = 4\n", encoding="utf8")
    state = tmp_path / "state"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    configure(root, state, port=port)
    return load(state / "config.json")


@pytest.fixture
def phone(config):
    with TestClient(build(config), base_url=f"http://127.0.0.1:{config.port}") as client:
        yield client


def login(client, config):
    secret = (config.data_dir / "passcode.txt").read_text().strip()
    assert client.post("/api/login", json={"passcode": secret}).status_code == 200


def test_instance_reports_its_data_folder_without_login(phone, config):
    assert phone.get("/api/pc").status_code == 401
    answer = phone.get("/api/instance")
    assert answer.status_code == 200
    assert Path(answer.json()["data_dir"]) == config.data_dir.resolve()


def test_learning_uses_the_same_lock_and_signout(phone, config):
    assert phone.get("/api/pc").status_code == 401
    assert phone.get("/learn/api/repos").status_code == 401
    assert phone.get("/learn/web/app.js").status_code == 401
    assert phone.post("/learn/api/repos", json={"path": "outside"}).status_code == 401
    login(phone, config)
    assert phone.get("/api/pc").json()["projects"] == []
    assert phone.get("/learn/api/repos").json() == []
    path = phone.post("/api/teach", json={"project": "Scores"}).json()["path"]
    assert path.startswith("/r/")
    rid = path.split("/")[-1]
    assert "/learn/web/app.js" in phone.get("/learn" + path).text
    assert phone.get("/learn/web/app.js").status_code == 200
    assert phone.get("/api/teach").json()["repos"] == [{"name":"Scores", "id":rid}]
    assert phone.get("/learn/api/repos/" + rid + "/snippet",
                     params={"path":"scores.py","start":1,"end":1}).json()["text"] == "score = 4"
    assert phone.post("/api/logout").status_code == 200
    assert phone.get("/learn/api/repos/" + rid + "/state").status_code == 401


def test_host_and_origin_policy_also_covers_learning(phone, config):
    login(phone, config)
    for extra in ({"X-Forwarded-For":"100.64.0.1"}, {"Host":"not-mine.invalid"}):
        assert phone.get("/learn/api/repos", headers=extra).status_code == 403
    for origin in ("null", f"https://127.0.0.1:{config.port}", "https://not-mine.invalid"):
        assert phone.post("/api/teach", headers={"origin":origin}, json={"project":"Scores"}).status_code == 403
    for name in ("..", "(all projects)", "outside"):
        assert phone.post("/api/teach", json={"project":name}).status_code == 400
    assert phone.post("/learn/api/repos", json={"path":str(config.data_dir)}).status_code == 403
    assert phone.post("/learn/mcp/missing", json={}, headers={"Origin":f"http://127.0.0.1:{config.port}"}).status_code == 403


def test_remote_cookie_and_private_tool_boundary(config):
    config.owner_login = "owner@example.invalid"
    config.hostnames = ("pc.example.ts.net",)
    headers = {"Tailscale-User-Login":config.owner_login, "X-Forwarded-For":"100.64.0.25", "X-Forwarded-Proto":"https"}
    with TestClient(build(config), base_url="https://" + config.site, headers=headers) as client:
        login(client, config)
        assert client.get("/learn/api/repos").status_code == 200
        assert client.get("/learn/api/repos", headers={"Tailscale-User-Login":"elsewhere"}).status_code == 403
        assert client.post("/learn/mcp/missing", json={}).status_code == 403
        assert client.post("/api/teach",json={"project":"Scores"}).status_code == 200


def test_project_list_is_scoped_before_lookup(config, monkeypatch):
    from workbench.sessions import Sessions
    rows = [{"id":str(i),"path":str(folder),"agent":"codex"} for i,folder in
            enumerate([config.root/"Scores", config.data_dir, config.root/".hidden",config.root])]
    monkeypatch.setattr(Sessions, "_collect", lambda self:rows)
    assert LocalSessions(config).list() == []
    config.scan_desktop = True
    src = LocalSessions(config)
    assert [r["id"] for r in src.list()] == ["0"]
    assert src.locate("1") == (None, None)


def test_setup_preserves_passcode_and_keeps_state_outside_projects(config):
    path = config.data_dir/"passcode.txt"
    before = path.read_bytes()
    configure(config.root, config.data_dir, port=config.port)
    assert path.read_bytes() == before
    with pytest.raises(SystemExit):
        configure(config.root, config.root/"private", port=config.port)
    with pytest.raises(SystemExit):
        configure(config.data_dir, config.data_dir, port=config.port)


def test_setup_only_changes_explicit_switches(config, monkeypatch):
    state = config.data_dir
    path = state / "config.json"
    key = state / "passcode.txt"
    original = key.read_bytes()
    monkeypatch.setattr("workbench.__main__.tailscale", lambda: ("user@example.invalid", ["pc.example.ts.net"]))
    configure(None, state, remote=True, desktop=True)
    second = key.read_bytes()
    assert second != original
    configure(None, state)
    assert key.read_bytes() == second
    saved = load(path)
    assert saved.root == config.root and saved.port == config.port and saved.scan_desktop
    assert saved.site == "pc.example.ts.net" and saved.owner_login == "user@example.invalid"
    configure(None, state, desktop=False)
    assert not load(path).scan_desktop and load(path).site
    configure(None, state, remote=False)
    assert not load(path).site and not load(path).owner_login and key.read_bytes() != second


def test_setup_keeps_settings_it_has_no_switch_for(config):
    state = config.data_dir
    path = state / "config.json"
    assert "max_parallel" not in json.loads(path.read_text("utf-8"))  # unset ones keep following the defaults
    raw = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps(dict(raw, max_parallel=6, job_timeout=12 * 3600)), "utf-8")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    configure(None, state, port=port, desktop=True)
    saved = load(path)
    assert (saved.max_parallel, saved.job_timeout) == (6, 12 * 3600)
    assert saved.port == port and saved.scan_desktop and saved.root == config.root


def test_parent_and_reader_share_one_port_and_reject_aliases(phone, config):
    login(phone, config)
    assert phone.get("/api/teach").json()["port"] == config.port
    for name in ("Scores.", "Scores ", ".private", "secrets"):
        assert phone.post("/api/teach", json={"project": name}).status_code == 400
    assert phone.post("/learn/mcp/missing", json={}).status_code == 403
    assert phone.post("/learn/mcp/" + "x" * 32, json={}).status_code == 404


def test_learning_bounds_phone_previews(phone, config):
    login(phone, config)
    rid = phone.post("/api/teach", json={"project":"Scores"}).json()["path"].split("/")[-1]
    url = "/learn/api/repos/" + rid + "/snippet"
    for start, end in [(0, 8), (1, 501), (3, 2)]:
        assert phone.get(url, params=dict(path="scores.py", start=start, end=end)).status_code == 400
    for name, size in [("minified.js", 500_000), ("large.py", 4_194_305)]:
        (config.root / "Scores" / name).write_bytes(b"x" * size)
        assert phone.get(url, params=dict(path=name, start=1, end=2)).status_code == 413


def test_standard_https_port_in_owner_header(config):
    config.owner_login = "owner@example.invalid"
    config.hostnames = ("pc.example.ts.net",)
    headers = {"Tailscale-User-Login":config.owner_login, "X-Forwarded-Proto":"https",
               "Host":config.site + ":443", "Origin":"https://" + config.site}
    with TestClient(build(config), base_url=headers["Origin"], headers=headers) as client:
        login(client, config)
        for wrong in (headers["Origin"] + ":444", headers["Origin"] + "/fake", "null"):
            assert client.post("/api/teach", headers={"origin":wrong}, json={"project":"Scores"}).status_code == 403
