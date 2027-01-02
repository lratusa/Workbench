import re

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import wait_for
from soft_passkey import SoftPasskey
from test_push import Phone
from workbench.app import STATIC, create_app
from workbench.auth import Auth
from workbench.jobs import Jobs
from workbench.push import Push
from workbench.router import Route
from workbench.teach import TeachError

HOST = "pc.example.ts.net"
ME = {"Tailscale-User-Login": "me@example.com", "X-Forwarded-For": "100.1.1.1", "X-Forwarded-Proto": "https"}


@pytest.fixture
def app(settings, fake_build):
    auth = Auth(settings.data_dir)
    auth.set_passcode("open sesame")
    jobs = Jobs(settings, route=lambda t, p: Route("Alpha", "claude", t, "T", 0.9, "r"), build=fake_build, poll=0.05)

    class FakeSessions:
        def list(self):
            return [{"id": "s1", "agent": "claude", "title": "N", "status": "working"}]

        def one(self, session_id):
            row = {**self.list()[0], "path": str(settings.root / "Beta"), "recent": [{"who": "assistant", "text": "hi"}]}
            return row if session_id == "s1" else None

    class FakeTeach:
        def state(self):
            return {"running": True, "repos": [{"id": "r1", "name": "Alpha"}]}

        def open(self, project):
            if project != "Alpha":
                raise TeachError("That project folder does not exist.")
            return "/r/r1"

    push = Push(settings.data_dir, post=lambda url, **kw: httpx.Response(201), pauses=(0,))
    return create_app(settings, auth=auth, jobs=jobs, sessions=FakeSessions(), teach=FakeTeach(), push=push)


@pytest.fixture
def client(app):
    with TestClient(app, base_url=f"https://{HOST}", headers=ME) as c:
        yield c


@pytest.fixture
def inside(client):
    assert client.post("/api/login", json={"passcode": "open sesame"}).status_code == 200
    return client


API = [("GET", "/api/jobs"), ("GET", "/api/jobs/x"), ("GET", "/api/projects"), ("GET", "/api/sessions"),
       ("GET", "/api/jobs/x/files/y"), ("POST", "/api/jobs"), ("POST", "/api/jobs/x/reply"),
       ("POST", "/api/jobs/x/cancel"), ("POST", "/api/jobs/x/choose"), ("POST", "/api/logout"),
       ("GET", "/api/teach"), ("POST", "/api/teach"), ("POST", "/api/uploads"),
       ("POST", "/api/passkeys"), ("POST", "/api/passkeys/options"),
       ("POST", "/api/jobs/x/again"), ("POST", "/api/jobs/x/send"), ("POST", "/api/jobs/x/withdraw"),
       ("POST", "/api/jobs/x/away"), ("GET", "/api/jobs/x/preview/y"),
       ("GET", "/api/sessions/x"), ("POST", "/api/sessions/x/continue"),
       ("GET", "/api/push"), ("POST", "/api/push"), ("POST", "/api/push/off"), ("POST", "/api/push/test"),
       ("GET", "/api/jobs/x/changes"), ("POST", "/api/link/jobs"), ("GET", "/api/link/jobs"), ("GET", "/api/link/jobs/x"),
       ("POST", "/api/link/jobs/x/reply"), ("POST", "/api/link/jobs/x/approve"), ("POST", "/api/link/jobs/x/cancel"),
       ("GET", "/api/link/jobs/x/changes"), ("GET", "/api/link/sessions"), ("GET", "/api/link/sessions/x"),
       ("GET", "/api/pc"), ("POST", "/api/pc"), ("GET", "/api/pc/x"), ("POST", "/api/pc/x"),
       ("GET", "/api/pc-status"), ("POST", "/api/pc/open-terminal"),
       ("POST", "/api/pc/x/close"), ("POST", "/api/pc/x/answer"), ("POST", "/api/pc/x/interrupt"),
       ("GET", "/api/pc/x/screen"), ("POST", "/api/pc/x/key"), ("POST", "/api/pc/x/files"),
       ("GET", "/api/pc/x/files/fid"), ("GET", "/api/pc/x/pictures/pid"), ("POST", "/api/terminal/x/answer"),
       ("POST", "/api/pc/receipts/lookup"), ("POST", "/api/pc/x/window"), ("POST", "/api/terminal/x/receipt"), ("GET", "/api/terminal/x"), ("POST", "/api/terminal/x")]
OPEN = {("POST", "/api/login"), ("POST", "/api/login/passkey"), ("POST", "/api/login/passkey/options"), ("GET", "/api/instance")}


@pytest.mark.parametrize("method,path", API)
def test_everything_needs_the_passcode(client, method, path):
    assert client.request(method, path, json={}).status_code == 401


def test_the_list_above_covers_every_api_route(app):
    real = {(m, r.path) for r in app.routes if getattr(r, "path", "").startswith("/api/") for m in r.methods}
    listed = {(m, p.replace("sessions/x", "sessions/{session_id}").replace("/pc/x", "/pc/{target}").replace("/x", "/{job_id}").replace("/y", "/{name:path}").replace("/fid", "/{file_id}").replace("/pid", "/{identifier}")) for m, p in API}
    assert real - OPEN == listed


def test_wrong_passcode(client):
    assert client.post("/api/login", json={"passcode": "no"}).status_code == 401


def test_too_many_tries(client):
    for _ in range(5):
        client.post("/api/login", json={"passcode": "no"})
    assert client.post("/api/login", json={"passcode": "open sesame"}).status_code == 429


@pytest.mark.parametrize("headers", [{"Tailscale-User-Login": "other@example.com"}, {"Tailscale-User-Login": ""}])
def test_other_tailscale_accounts_are_refused_even_the_page(client, headers):
    assert client.get("/", headers=headers).status_code == 403


def test_forwarded_request_cannot_pose_as_local(app):
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-Forwarded-For": "100.9.9.9"}) as c:
        assert c.get("/").status_code == 403


def test_unknown_host_names_are_refused(app):
    with TestClient(app, base_url="http://evil.example", headers=ME) as c:
        assert c.get("/").status_code == 403


def test_posts_from_other_sites_are_refused(inside):
    r = inside.post("/api/jobs", json={"text": "x"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_cookie_is_hidden_from_scripts_and_other_sites(client):
    cookie = client.post("/api/login", json={"passcode": "open sesame"}).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie


def test_page_has_a_strict_content_policy(client):
    r = client.get("/")
    assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"]


def test_send_run_and_download(inside):
    job_id = inside.post("/api/jobs", json={"text": "make a FILE"}).json()["id"]
    job = wait_for(lambda: (j := inside.get(f"/api/jobs/{job_id}").json())["state"] == "done" and j)
    r = inside.get(f"/api/jobs/{job_id}/files/{job['files'][0]['name']}")
    assert r.content == b"result" and r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"


def test_html_results_are_never_shown_inside_the_page(inside, settings):
    job_id = inside.post("/api/jobs", json={"text": "hi"}).json()["id"]
    wait_for(lambda: inside.get(f"/api/jobs/{job_id}").json()["state"] == "done")
    out = settings.data_dir / "jobs" / job_id / "files"
    (out / "a.html").write_text("<script>1</script>")
    (out / "a.svg").write_text("<svg/>")
    (out / "a.png").write_bytes(b"x")
    disp = lambda n: inside.get(f"/api/jobs/{job_id}/files/{n}?view=1").headers["content-disposition"].split(";")[0]
    assert (disp("a.html"), disp("a.svg"), disp("a.png")) == ("attachment", "attachment", "inline")


def test_bad_input_is_a_clear_400(inside):
    r = inside.post("/api/jobs", json={"text": " "})
    assert r.status_code == 400 and r.json()["detail"]


def test_missing_job_is_404(inside):
    assert inside.get("/api/jobs/zzz").status_code == 404
    assert inside.post("/api/jobs/zzz/cancel").status_code == 404


def test_sessions_and_projects(inside):
    assert inside.get("/api/sessions").json()[0]["title"] == "N"
    assert "Alpha" in [p["name"] for p in inside.get("/api/projects").json()]


def test_api_answers_are_not_cached(inside):
    assert inside.get("/api/jobs").headers["cache-control"] == "no-store"


def test_logout(inside):
    inside.post("/api/logout")
    assert inside.get("/api/jobs").status_code == 401


def test_teach_me_can_be_opened_from_the_page(inside, settings):
    assert inside.get("/api/teach").json() == {"running": True, "repos": [{"id": "r1", "name": "Alpha"}], "port": settings.port}
    assert inside.post("/api/teach", json={"project": "Alpha"}).json() == {"path": "/r/r1", "port": settings.port}
    r = inside.post("/api/teach", json={"project": "x"})
    assert r.status_code == 400 and "does not exist" in r.json()["detail"]


def test_upload_and_send(inside):
    up = inside.post("/api/uploads", params={"name": "照片.jpg"}, content=b"pic").json()
    assert (up["name"], up["size"]) == ("照片.jpg", 3)
    job = inside.post("/api/jobs", json={"text": "look", "attachments": [up["id"]]}).json()
    assert job["attachments"] == [{"name": "照片.jpg", "size": 3}]


def test_upload_over_the_limit_says_so(inside, app):
    app.state.uploads.max_bytes = 10
    r = inside.post("/api/uploads", params={"name": "a"}, content=b"x" * 11)
    assert r.status_code == 413 and "too big" in r.json()["detail"]


def test_refused_upload_stores_nothing(client, settings):
    assert client.post("/api/uploads", params={"name": "a"}, content=b"x").status_code == 401
    assert not list((settings.data_dir / "uploads").glob("*"))


@pytest.mark.parametrize("host,proto", [(HOST, "http"), ("pc", "http"), ("pc", "https")])
def test_pages_move_to_the_full_https_address(app, settings, host, proto):
    settings.hostnames = (HOST, "pc")
    with TestClient(app, base_url=f"http://{host}", headers={**ME, "X-Forwarded-Proto": proto}, follow_redirects=False) as c:
        r = c.get("/app.js?v=1")
        assert (r.status_code, r.headers["location"]) == (307, f"https://{HOST}/app.js?v=1")


def test_the_redirect_never_leaves_this_site(app):
    headers = {k: v for k, v in ME.items() if k != "X-Forwarded-Proto"}
    with TestClient(app, base_url=f"http://{HOST}", headers=headers, follow_redirects=False) as c:
        assert c.get(f"http://{HOST}//evil.example/x").headers["location"].startswith(f"https://{HOST}/")
        assert c.get("/", headers={"Host": "evil.example"}).status_code == 403


def test_the_passcode_is_not_taken_over_plain_http(app):
    with TestClient(app, base_url=f"http://{HOST}", headers={**ME, "X-Forwarded-Proto": "http"}, follow_redirects=False) as c:
        r = c.post("/api/login", json={"passcode": "open sesame"})
        assert r.status_code == 403 and f"https://{HOST}" in r.json()["detail"] and "set-cookie" not in r.headers


def test_this_pcs_own_browser_still_works_over_http(app):
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get("/").status_code == 200
        assert c.post("/api/login", json={"passcode": "open sesame"}).status_code == 200
        assert c.get("/api/jobs").status_code == 200


def test_face_id_from_setup_to_unlock(inside):
    phone = SoftPasskey(HOST)
    assert inside.post("/api/login/passkey/options").json() is None
    options = inside.post("/api/passkeys/options").json()
    assert inside.post("/api/passkeys", json={"credential": phone.create(options)}).status_code == 200
    inside.post("/api/logout")
    assert inside.get("/api/jobs").status_code == 401
    answer = phone.get(inside.post("/api/login/passkey/options").json())
    cookie = inside.post("/api/login/passkey", json={"credential": answer}).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert inside.get("/api/jobs").status_code == 200


def test_a_bad_passkey_gets_nobody_in(client):
    r = client.post("/api/login/passkey", json={"credential": {"id": "x"}})
    assert r.status_code == 401 and "passcode" in r.json()["detail"] and "set-cookie" not in r.headers


def test_a_bad_setup_answer_is_a_clear_400(inside):
    r = inside.post("/api/passkeys", json={"credential": {}})
    assert r.status_code == 400 and r.json()["detail"]


def done(inside, text="FILE", **kw):
    job_id = inside.post("/api/jobs", json={"text": text, **kw}).json()["id"]
    return wait_for(lambda: (j := inside.get(f"/api/jobs/{job_id}").json())["state"] in ("done", "failed") and j)


def test_the_page_is_told_how_each_file_can_be_shown(inside, settings):
    job = done(inside)
    out = settings.data_dir / "jobs" / job["id"] / "files"
    for name in ("a.html", "b.pdf", "c.png", "d.zip"):
        (out / name).write_bytes(b"x")
    views = {f["name"]: f["view"] for f in inside.get(f"/api/jobs/{job['id']}").json()["files"]}
    assert views == {"报告.txt": "text", "a.html": None, "b.pdf": "pages", "c.png": "image", "d.zip": None}


def test_pdf_pages_come_as_pictures(inside, settings):
    job = done(inside)
    out = settings.data_dir / "jobs" / job["id"] / "files"
    Image.new("RGB", (200, 300), "red").save(out / "图 1.pdf")
    (out / "bad.pdf").write_bytes(b"nope")
    base = f"/api/jobs/{job['id']}/preview"
    assert inside.get(f"{base}/图 1.pdf").json() == {"pages": 1}
    r = inside.get(f"{base}/图 1.pdf?page=1")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert inside.get(f"{base}/图 1.pdf?page=2").status_code == 404
    assert inside.get(f"{base}/报告.txt?thumb=1").status_code == 404
    broken = inside.get(f"{base}/bad.pdf")
    assert broken.status_code == 400 and "can't be shown" in broken.json()["detail"]
    for outside in ("..%2Fjob.json", "%2e%2e/%2e%2e/auth.json", "nope.pdf"):
        assert inside.get(f"{base}/{outside}?page=1").status_code == 404


@pytest.mark.parametrize("name,kind", [("a.csv", "text/csv"), ("a.zip", "application/zip"), ("a.pdf", "application/pdf"), ("a.md", "text/markdown"),
                                       ("a.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")])
def test_files_carry_the_type_that_phones_expect(inside, settings, name, kind):
    job = done(inside)
    (settings.data_dir / "jobs" / job["id"] / "files" / name).write_bytes(b"x")
    assert inside.get(f"/api/jobs/{job['id']}/files/{name}").headers["content-type"].split(";")[0] == kind


def test_follow_up_routes(inside):
    job = inside.post("/api/jobs", json={"text": "SLOW", "project": "Beta", "agent": "claude"}).json()
    path = f"/api/jobs/{job['id']}"
    wait_for(lambda: inside.get(path).json()["session_id"])
    waiting = inside.post(f"{path}/reply", json={"text": "one"}).json()["waiting"]
    assert inside.post(f"{path}/withdraw", json={"id": waiting[0]["id"]}).json() == {"text": "one", "attachments": []}
    inside.post(f"{path}/reply", json={"text": "SLOW two", "now": True})
    wait_for(lambda: len(inside.get(path).json()["turns"]) == 2)
    inside.post(f"{path}/reply", json={"text": "three"})
    inside.post(f"{path}/cancel")
    wait_for(lambda: inside.get(path).json()["state"] == "cancelled")
    assert inside.post(f"{path}/send").status_code == 200
    wait_for(lambda: inside.get(path).json()["state"] == "done")
    assert inside.post(f"{path}/again", json={}).status_code == 400
    assert inside.post(f"{path}/away", json={"away": True}).status_code == 200
    assert inside.get("/api/jobs").json()[0]["away"] and inside.get("/api/jobs?q=nothing").json() == []


def test_a_session_on_the_pc_can_be_read_and_continued(inside):
    assert inside.get("/api/sessions/s1").json()["recent"] == [{"who": "assistant", "text": "hi"}]
    job = inside.post("/api/sessions/s1/continue", json={"text": "how far?"}).json()
    assert (job["project"], job["copy_of"], job["source"]) == ("Beta", "s1", "N")
    assert inside.get("/api/sessions/zz").status_code == 404
    assert inside.post("/api/sessions/zz/continue", json={"text": "x"}).status_code == 404


def test_every_page_knows_how_many_results_are_unread(inside):
    job_id = inside.post("/api/jobs", json={"text": "x"}).json()["id"]
    wait_for(lambda: inside.get("/api/sessions").headers["x-unread"] == "1")
    inside.get(f"/api/jobs/{job_id}")
    assert inside.get("/api/sessions").headers["x-unread"] == "0"
    inside.post("/api/logout")
    assert "x-unread" not in inside.get("/api/sessions").headers


def test_turning_notifications_on_and_off(inside):
    phone = Phone()
    assert len(inside.get("/api/push").json()["key"]) == 87
    assert inside.post("/api/push/test", json={"endpoint": phone.subscription["endpoint"]}).status_code == 400
    assert inside.post("/api/push", json={"subscription": phone.subscription}).status_code == 200
    assert inside.post("/api/push/test", json={"endpoint": phone.subscription["endpoint"]}).status_code == 200
    inside.post("/api/push/off", json={"endpoint": phone.subscription["endpoint"]})
    assert inside.post("/api/push/test", json={"endpoint": phone.subscription["endpoint"]}).status_code == 400
    assert inside.post("/api/push", json={"subscription": {"endpoint": "https://evil.example/x"}}).status_code == 400


def test_the_page_learns_about_its_new_version(inside):
    first = inside.get("/api/jobs").headers["x-workbench"]
    assert first and inside.get("/api/projects").headers["x-workbench"] == first and "x-workbench" not in inside.get("/").headers


def test_every_file_the_page_uses_exists(client):
    page = client.get("/").text
    scripts = {p.name: p.read_text(encoding="utf-8") for p in STATIC.glob("*.js")}
    wanted = set(re.findall(r'(?:src|href)="/?([\w.-]+\.\w+)"', page)) | {m for s in scripts.values() for m in re.findall(r'from "\./([\w.-]+)"', s)}
    wanted |= set(re.findall(r'"([\w-]+\.(?:html|js|css|png))"', scripts["sw.js"])) | {"sw.js"}
    assert {"app.js", "viewer.js", "offline.html"} <= wanted
    assert all(client.get(f"/{name}").status_code == 200 for name in wanted)


def test_every_element_the_script_looks_up_is_on_the_page(client):
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([\w-]+)"', client.get("/").text))
    assert set(re.findall(r'\$\("([\w-]+)"\)', script)) <= ids


def test_half_an_emoji_breaks_nothing(inside, settings):
    """JSON can carry one, UTF-8 can't. It must not block the list, and a restart must be able to read the job."""
    for body in (r'{"text": "HALF", "project": "Alpha", "agent": "claude"}', r'{"text": "ECHO cut \ud83d", "project": "Beta", "agent": "claude"}'):
        res = inside.post("/api/jobs", content=body, headers={"Content-Type": "application/json"})
        assert res.status_code == 200
        path = f"/api/jobs/{res.json()['id']}"
        assert wait_for(lambda: (j := inside.get(path).json())["state"] == "done" and j)["turns"][0]["answer"]
        assert '"done"' in (settings.data_dir / "jobs" / res.json()["id"] / "job.json").read_text(encoding="utf-8")
    assert inside.get("/api/jobs").status_code == 200


def test_sending_the_same_message_twice_over_a_bad_connection(inside):
    body = {"text": "x", "project": "Alpha", "agent": "claude", "ticket": "abc"}
    first, again = inside.post("/api/jobs", json=body).json(), inside.post("/api/jobs", json=body).json()
    assert first["id"] == again["id"] and len(inside.get("/api/jobs").json()) == 1
    for path in (f"/api/jobs/{first['id']}/reply", "/api/sessions/s1/continue"):
        ids = {inside.post(path, json={"text": "more", "ticket": "def" + path[-3:]}).json()["id"] for _ in range(2)}
        assert len(ids) == 1
    assert len(inside.get("/api/jobs").json()) == 2


def test_the_beginning_of_a_big_text_file(inside, settings):
    job_id = inside.post("/api/jobs", json={"text": "x", "project": "Alpha", "agent": "claude"}).json()["id"]
    (settings.data_dir / "jobs" / job_id / "files" / "big.log").write_bytes(b"0123456789" * 1000)
    part = inside.get(f"/api/jobs/{job_id}/files/big.log?view=1", headers={"Range": "bytes=0-14"})
    assert part.status_code == 206 and part.text == "012345678901234"


@pytest.mark.parametrize("name,kind", [("a.webp", "image/webp"), ("a.log", "text/plain")])
def test_files_are_sent_with_a_type_the_share_sheet_knows(inside, settings, name, kind):
    job_id = inside.post("/api/jobs", json={"text": "x", "project": "Alpha", "agent": "claude"}).json()["id"]
    (settings.data_dir / "jobs" / job_id / "files" / name).write_bytes(b"x")
    assert inside.get(f"/api/jobs/{job_id}/files/{name}").headers["content-type"].startswith(kind)
