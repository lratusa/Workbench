"""Exercise every phone entry point against fake sessions and temporary project folders."""
import json
from pathlib import Path
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from workbench.service import build as create_service
from workbench.auth import Auth
from workbench.config import Settings
from workbench.sessions import Sessions

def make_settings(tmp):
    root = tmp/"projects"
    (root/"Example").mkdir(parents=True)
    return Settings(root=root, data_dir=tmp/"state", owner_login="test@example.invalid",
                    hostnames=("test.example.ts.net",))

CLAUDE = "10000001-0000-4000-8000-000000000001"
CODEX = "20000002-0000-4000-8000-000000000002"
SID = "claude-"+CLAUDE


def ticket():
    return uuid.uuid4().hex


@pytest.fixture
def phone(tmp_path):
    main = make_settings(tmp_path)
    sub = main.root/"Example"/"child"
    sub.mkdir()
    (main.root/"Other").mkdir()
    records = [{"cwd":str(sub), "kind":"interactive", "name":"Device connection", "sessionId":CLAUDE,
                "status":"busy", "startedAt":int(time.time()*1000)-5000}]
    logfile=tmp_path/".claude/projects/P"/(CLAUDE+".jsonl")
    logfile.parent.mkdir(parents=True)
    logfile.write_text(json.dumps({"type":"assistant","message":{"model":"claude-opus-5-6","content":"progress"}})+"\n",encoding="utf-8")
    src=Sessions(tmp_path,procs=lambda:[],claude=lambda:json.dumps(records),loaded=lambda:[])
    owner=Auth(main.data_dir)
    owner.set_passcode("fixture")
    auth=owner.login("fixture","sample")
    app=create_service(main, source=src, auth=owner)
    desk=app.state.desk
    desk.available=lambda:["claude","codex"]
    opened=[]
    desk.windows.open=lambda jid,*_:opened.append(jid) or "opening"
    # No branch of this test may run a real CLI, including on the pre-fix build.
    built=[]
    def build(agent,**kw):
        built.append((agent,kw.get("cwd"),kw.get("copy_of")))
        raise ValueError("isolated build marker")
    app.state.jobs._build=build
    app.state.jobs._poll=.03
    headers={"X-Forwarded-Proto":"https","X-Forwarded-For":"100.64.0.8","Tailscale-User-Login":main.owner_login}
    with TestClient(app,base_url="https://"+main.site,headers=headers) as client:
        client.cookies.set("workbench",auth)
        client.desk,client.records,client.built,client.opened,client.src=desk,records,built,opened,src
        client.jobs=app.state.jobs
        yield client


def test_stop_and_send_now_resumes_own_codex_without_waiting_for_log_expiry(phone, tmp_path):
    """Real phone API and session scanner. Neither build may start an actual CLI."""
    from workbench.agents import Progress

    phone.records.clear()
    jobs = phone.jobs
    built = []

    def capture(agent, **kw):
        built.append((agent, kw["session_id"], kw["prompt"]))
        raise ValueError("stop before spawning a CLI")

    jobs._build = capture
    jid = jobs.submit("original request", "Example", "codex", ticket=ticket())["id"]
    job = jobs._jobs[jid]
    turn = job["turns"][-1]
    # Model the running worker before the user taps Stop and send now.
    turn.update(started=time.time() - 5, ended=None, outcome=None, control=f"live-{ticket()}.sqlite")
    job.update(session_id=CODEX, state="running", error=None)
    log = tmp_path/".codex/sessions/2026/01/01"/f"rollout-demo-{CODEX}.jsonl"
    log.parent.mkdir(parents=True)
    meta = {"id": CODEX, "source": "vscode", "cwd": str(jobs.desktop.root/"Example")}
    log.write_text(json.dumps({"type":"session_meta","payload":meta}) + "\n" +
                   json.dumps({"type":"event_msg","payload":{"type":"task_started"}}) + "\n", encoding="utf8")
    assert any(r["binding"] == "thread" for r in phone.src.project_snapshot() if r["id"] == CODEX)
    url = "/api/jobs/" + jid
    correction = {"text": "use the revised version", "now": True, "ticket": ticket()}
    for _ in range(2):
        assert phone.post(url + "/reply", json=correction).status_code == 200
    assert job["redirect"] and len(job["waiting"]) == 1
    with jobs._lock:
        jobs._finish(job, turn, Progress(session_id=CODEX), "redirected", 1)
    assert turn["outcome"] == "redirected"
    assert len(built) == 2, job["error"]
    assert built[-1][:2] == ("codex", CODEX)
    assert built[-1][2].count(correction["text"]) == 1
    assert "original request" not in built[-1][2]
    assert not job["waiting"]
    # Simulate a second unsent correction and a manual retry after two start failures.
    assert phone.post(url + "/reply", json={"text":"second correction", "ticket":ticket()}).status_code == 200
    assert phone.post(url + "/again", json={"agent":"codex"}).status_code == 200
    assert len(built) == 4
    assert built[-1][:2] == ("codex", CODEX)
    assert built[-1][2].startswith("use the revised version\n\nsecond correction\n\n")
    assert built[-1][2].count(correction["text"]) == built[-1][2].count("second correction") == 1
    assert "original request" not in built[-1][2] and "Try again" not in built[-1][2]


def test_retry_reuses_only_unsent_native_images_in_message_order(phone, monkeypatch):
    from test_exchange import picture, upload
    from types import SimpleNamespace
    from workbench import agents, jobs as module

    jobs = phone.jobs
    record = phone.records.pop()
    jid = jobs.submit("initial", "Example", "codex", ticket=ticket())["id"]
    job = jobs._jobs[jid]
    job.update(session_id=CODEX, state="done")
    job["turns"][0].update(started=1, ended=2, outcome="done", attachments=[{"name":"already-sent.png"}])
    phone.records.append(record)
    photo = jobs.desktop.root/"Example"/".wb-inbox"/("f"*16)/"first.png"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(picture())
    jobs.reply(jid, "with photo", images=[photo], ticket=ticket())
    jobs.reply(jid, "with attachment", attachments=[upload(phone, "second.png", picture())], ticket=ticket())
    jobs.retry(jid)
    assert len(phone.built) == 1 and "同一项目" in job["error"]
    phone.records.clear()

    captured = []
    def fake_start(args, **kw):
        captured.append(json.loads(kw["stdin"].read()))
        raise ValueError("stop before spawning")

    monkeypatch.setattr(module, "subprocess", SimpleNamespace(Popen=fake_start))
    jobs._build = lambda agent, **kw: agents.Command(["stand-in"], kw["prompt"], "live-"+ticket()+".sqlite")
    jobs.retry(jid)
    assert len(captured) == 1, job["error"]
    assert captured[0]["text"].startswith("with photo\n\nwith attachment")
    assert [Path(f).name for f in captured[0]["images"]] == ["first.png", "second.png"]
    photo.write_bytes(b"replaced")
    jobs.retry(jid)
    assert len(captured) == 1 and "图片" in job["error"]
    url = "/api/jobs/" + jid + "/withdraw"
    first = jobs.get(jid)["turns"][-1]["invalid_input"]
    assert first["name"] == photo.name and first["turn"] == 2
    photo.unlink()
    jobs.retry(jid)
    latest = jobs.get(jid)["turns"][-1]["invalid_input"]
    assert latest["id"] != first["id"] and len(captured) == 1
    assert phone.post(url, json={"id":first["id"]}).status_code in (400, 409)
    assert phone.post(url, json={"id":latest["id"]}).status_code == 200
    assert phone.post(url, json={"id":latest["id"]}).status_code in (400, 409)
    assert job["turns"][1]["withdrawn"] and len(captured) == 1
    assert "另有 1 条" in job["error"]
    assert job["session_id"] == CODEX
    jobs.retry(jid)
    assert len(captured) == 2
    assert "with photo" not in captured[1]["text"]
    assert "with attachment" in captured[1]["text"]
    assert [Path(f).name for f in captured[1]["images"]] == ["second.png"]


def test_withdrawing_only_failed_input_prevents_empty_retry_and_survives_conflict(phone, monkeypatch):
    from test_exchange import picture, upload
    from types import SimpleNamespace
    from workbench import agents, jobs as module

    jobs = phone.jobs
    record = phone.records.pop()
    jid = jobs.submit("initial", "Example", "codex")["id"]
    job = jobs._jobs[jid]
    job.update(session_id=CODEX, state="done")
    job["turns"][0].update(started=1, ended=2, outcome="done")
    phone.records.append(record)
    jobs.reply(jid, "keep this with photo", attachments=[upload(phone, "photo.png", picture())], ticket=ticket())
    url = "/api/jobs/" + jid
    # Even a replacement with the same name and length must not be forwarded.
    image = jobs._inbox(job)/"photo.png"
    import os
    before = image.stat()
    image.write_bytes(b"x"*before.st_size)
    os.utime(image, ns=(before.st_atime_ns, before.st_mtime_ns+1000000000))
    started = []
    def fail_closed(*args, **kwargs):
        started.append(1)
        raise ValueError("stop before worker")
    monkeypatch.setattr(module, "subprocess", SimpleNamespace(Popen=fail_closed))
    jobs._build = lambda agent, **kw: agents.Command(["stand-in"], kw["prompt"], "live-"+ticket()+".sqlite")
    phone.records.clear()
    jobs.retry(jid)
    assert not started and job["state"] == "failed"
    invalid = jobs.get(jid)["turns"][-1]["invalid_input"]
    phone.records.append(record)
    jobs.retry(jid)
    current = jobs.get(jid)["turns"][-1]["invalid_input"]
    assert current["id"] != invalid["id"] and current["turn"] == 2
    stale = phone.post(url+"/withdraw", json={"id": invalid["id"]})
    assert stale.status_code in (400,409) and "已变化" in stale.text
    assert phone.post(url+"/withdraw", json={"id":current["id"]}).status_code == 200
    phone.records.clear()
    assert phone.post(url+"/again", json={"agent":"codex"}).status_code in (400,409)
    assert not started and jobs.get(jid)["turns"][-1]["no_retry"]
    assert "attachment_versions" not in jobs.get(jid)
    assert all("reply_tickets" not in t for t in jobs.get(jid)["turns"])
    assert image.exists()


def test_missing_upload_cannot_be_silently_replaced_by_later_message(phone):
    from test_exchange import picture, upload
    from workbench.live_worker import InvalidAttachment, prepared_input

    jobs = phone.jobs
    record = phone.records.pop()
    jid = jobs.submit("initial", "Example", "codex")["id"]
    job = jobs._jobs[jid]
    job.update(session_id=CODEX, state="done")
    job["turns"][0].update(started=1, ended=2, outcome="done")
    phone.records.append(record)
    inbox = jobs._inbox(job)
    for word in ("first", "second"):
        if word=="second":
            (inbox/"file.png").unlink()
            time.sleep(.03)
        jobs.reply(jid, word, attachments=[upload(phone, "file.png", picture())], ticket=ticket())
    with pytest.raises(InvalidAttachment) as bad:
        prepared_input("test", jobs.desktop.root/"Example", inbox, jobs._unsent_media(job))
    assert bad.value.number == 2
    assert "_upload_version" not in json.dumps(jobs.get(jid))


def test_invalid_file_in_a_batch_only_withdraws_its_own_message(phone,monkeypatch):
    from test_exchange import picture
    from workbench import agents, jobs as module
    from types import SimpleNamespace

    phone.records.clear()
    jobs = phone.jobs
    jid = jobs.submit("initial", "Example", "codex")["id"]
    job = jobs._jobs[jid]
    job.update(session_id=CODEX,state="running")
    job["turns"][0].update(started=1,ended=2,outcome="done")
    photo = jobs.desktop.root/"Example"/".wb-inbox"/("e"*16)/"gone.png"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(picture())
    stamps = [ticket() for _ in range(3)]
    jobs.reply(jid,"keep first",ticket=stamps[0])
    jobs.reply(jid,"bad photo",ticket=stamps[1],images=[photo])
    jobs.reply(jid,"keep last",ticket=stamps[2])
    photo.unlink()
    captured = []
    def record(args, **kw):
        captured.append(json.loads(kw["stdin"].read()))
        raise ValueError("stand-in did not launch")
    monkeypatch.setattr(module,"subprocess",SimpleNamespace(Popen=record))
    jobs._build=lambda agent,**kw:agents.Command(["stand-in"],kw["prompt"],"live-"+ticket()+".sqlite")
    job["state"]="done"
    jobs.send_waiting(jid)
    page=jobs.get(jid)
    assert not captured and page["state"]=="failed"
    bad=page["turns"][-1]["invalid_input"]
    assert bad["part"]==1 and bad["text"]=="bad photo" and bad["count"]==3
    assert not any(stamp in json.dumps(page["turns"]) for stamp in stamps) and str(photo) not in str(page)
    withdrawn=[]
    jobs.on_withdraw=lambda jid,n,stamp:withdrawn.append(stamp)
    jobs.withdraw(jid,bad["id"])
    assert withdrawn==[stamps[1]] and not captured
    assert job["turns"][-1]["reply_tickets"]==[stamps[0],stamps[2]]
    assert not job["turns"][-1].get("no_retry")
    assert "bad photo" in str(jobs.get(jid)["turns"][-1]["withdrawn_parts"])
    jobs.retry(jid)
    assert len(captured)==1 and not captured[0]["images"]
    words=captured[0]["text"]
    assert words.startswith("keep first\n\nkeep last") and "bad photo" not in words
    assert job["session_id"]==CODEX


def test_blocked_change_of_tool_keeps_original_thread(phone):
    jobs=phone.jobs
    record=phone.records.pop()
    jid=jobs.submit("initial","Example","codex")["id"]
    job=jobs._jobs[jid]
    job.update(session_id=CODEX, state="failed")
    job["turns"][0].update(started=1,ended=2,outcome="failed")
    phone.records.append(record)
    jobs.retry(jid,agent="claude")
    assert job["state"]=="failed" and "同一项目" in job["error"]
    assert job["session_id"]==CODEX and job["agent"]=="codex"
    assert "_switch_from" not in jobs.get(jid)


def test_blocked_switch_keeps_copy_before_first_launch(phone):
    jobs=phone.jobs
    phone.records.clear()
    jid=jobs.submit("initial","Example","codex")["id"]
    job=jobs._jobs[jid]
    assert job["state"]=="failed" and not job.get("session_id") and not job["turns"][0].get("started")
    job.update(copy_of=CODEX)
    jobs.retry(jid,agent="claude")
    assert job["state"]=="failed" and not job.get("session_id")
    assert job.get("copy_of")==CODEX and job["agent"]=="codex"
    # Restoring provenance must not enable starting copies on a phone.
    from project_access import NO_FORK
    count=len(phone.built)
    jobs.retry(jid)
    assert job["state"]=="failed" and NO_FORK in job["error"]
    assert len(phone.built)==count and job["copy_of"]==CODEX


def test_retried_attachment_may_have_been_delivered_before_session_is_known(phone,monkeypatch):
    from test_exchange import picture,upload
    from workbench import agents, jobs as module
    from types import SimpleNamespace
    jobs=phone.jobs
    record=phone.records.pop()
    jid=jobs.submit("initial","Example","codex")["id"]
    job=jobs._jobs[jid]
    job.update(state="cancelled",session_id=None)
    job["turns"][0].update(started=1,ended=2,outcome="cancelled",said="",answer="")
    phone.records.append(record)
    jobs.reply(jid,"with photo",attachments=[upload(phone,"retry.png",picture())])
    assert job["state"]=="failed" and not job["turns"][-1].get("started")
    phone.records.clear()
    jobs._build=lambda agent,**kw:agents.Command(["stand-in"],kw["prompt"],"live-"+ticket()+".sqlite")
    monkeypatch.setattr(jobs,"_thread",lambda *args:None)
    monkeypatch.setattr(module,"subprocess",SimpleNamespace(Popen=lambda *a,**kw:SimpleNamespace(pid=999999)))
    jobs.retry(jid)
    assert job["turns"][-1].get("started")
    job.update(state="cancelled",pid=None,session_id=None)
    job["turns"][-1].update(ended=time.time(),outcome="cancelled",said="",answer="")
    (jobs._inbox(job)/"retry.png").unlink()
    jobs.reply(jid,"later")
    assert job["state"]=="failed" and "retry.png" in job["error"]
    assert not job["turns"][-1].get("invalid_input")
    assert job["turns"][-1].get("recover_text")=="initial\n\nwith photo\n\nlater"


def test_broken_initial_attachment_offers_recovery_instead_of_fake_withdrawal(phone):
    from test_exchange import picture,upload
    from workbench import agents
    phone.records.clear()
    jobs=phone.jobs
    jid=jobs.submit("initial","Example","codex",attachments=[upload(phone,"input.png",picture())])["id"]
    job=jobs._jobs[jid]
    job.update(state="cancelled",session_id=None)
    job["turns"][0].update(started=1,ended=2,outcome="cancelled",said="",answer="")
    (jobs._inbox(job)/"input.png").unlink()
    jobs._build=lambda agent,**kw:agents.Command(["stand-in"],kw["prompt"],"live-"+ticket()+".sqlite")
    jobs.reply(jid,"later")
    assert job["state"]=="failed" and not job["turns"][-1].get("started")
    assert not job["turns"][-1].get("invalid_input")
    assert "input.png" in job["error"] and "新建任务" in job["error"]
    assert job["turns"][-1].get("recover_text")=="initial\n\nlater"


def test_successful_relaunch_updates_receipts_for_a_lost_initial_turn(phone,monkeypatch):
    from workbench import agents, jobs as module
    from types import SimpleNamespace
    phone.records.clear()
    jobs=phone.jobs
    jid=jobs.submit("initial","Example","codex")["id"]
    job=jobs._jobs[jid]
    job.update(state="cancelled",session_id=None)
    stamp=ticket()
    job["turns"][0].update(started=1,ended=2,outcome="cancelled",said="",answer="",reply_tickets=[stamp])
    assert jobs._reply_delivery(job)[stamp]=="unconfirmed"
    jobs._build=lambda agent,**kw:agents.Command(["stand-in"],kw["prompt"],"live-"+ticket()+".sqlite")
    monkeypatch.setattr(jobs,"_thread",lambda *args:None)
    monkeypatch.setattr(module,"subprocess",SimpleNamespace(Popen=lambda *a,**kw:SimpleNamespace(pid=999999)))
    jobs.retry(jid)
    assert job["turns"][-1]["started"]
    job.update(state="done",pid=None,session_id=CODEX)
    job["turns"][-1].update(outcome="done",answer="received")
    assert jobs._reply_delivery(job)[stamp]=="replied"


def test_unstarted_tool_switch_does_not_split_words_from_images():
    from workbench.jobs import Jobs
    turns = [{"agent":"codex", "started":1}, {"agent":"codex", "pictures":["queued"]},
             {"agent":"claude", "retry":True}, {"agent":"codex", "retry":True}]
    job = dict(agent="codex", turns=turns, session_id=CODEX)
    assert [n for n, t in Jobs._unsent_media(job)] == [2, 3, 4]
    turns[2]["started"] = 2
    assert [n for n, t in Jobs._unsent_media(job)] == [4]


def test_no_surviving_session_keeps_initial_image_with_initial_text():
    from workbench.jobs import Jobs
    initial = {"agent":"codex", "started":1, "attachments":[{"name":"draft.png"}]}
    first = {"agent":"codex", "reply":True, "text":"revised"}
    job = dict(agent="codex", session_id=None, turns=[initial, first])
    assert [n for n, _ in Jobs._unsent_media(job)] == [1, 2]
    initial["said"] = "already acknowledged"
    assert [n for n, _ in Jobs._unsent_media(job)] == [2]
    initial["said"] = ""
    job["session_id"] = CODEX
    assert [n for n, _ in Jobs._unsent_media(job)] == [2]


def test_stopped_before_first_turn_keeps_attached_image_and_ticket(phone):
    from test_exchange import picture
    jobs=phone.jobs
    phone.records.clear()
    jid=jobs.submit("initial","Example","codex")["id"]
    job=jobs._jobs[jid]
    job.update(turns=[], state="cancelled")
    path=jobs.desktop.root/"Example"/".wb-inbox"/("f"*16)/"first.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(picture())
    stamp=ticket()
    jobs.reply(jid,"see attached",images=[path],ticket=stamp)
    assert job["turns"][0]["pictures"][0][0] == str(path)
    assert job["turns"][0]["reply_tickets"] == [stamp]
    assert "reply_tickets" not in jobs.get(jid)["turns"][0]


def test_stopped_log_never_weakens_other_project_locks(tmp_path):
    from types import SimpleNamespace
    from project_access import DesktopSessions
    from workbench.errors import JobError

    project = tmp_path/"Example"
    project.mkdir()
    (project/"child").mkdir()
    log = dict(id=CODEX, agent="codex", binding="thread", path=str(project), status="working",
               started=None, updated=101.)
    past = dict(agent="codex", control=f"live-{ticket()}.sqlite", started=100., ended=102., outcome="redirected")
    job = dict(agent="codex", project="Example", session_id=CODEX, turns=[past, dict(started=None)])
    rows = [log]
    native = []
    guard = DesktopSessions(SimpleNamespace(project_snapshot=lambda: rows), tmp_path,
                            SimpleNamespace(list=lambda: native))
    guard.check_launch(job)
    guard.check_launch(dict(job, turns=[dict(past, outcome="cancelled")]))
    # A real window with the same ID, a newer write or a different folder must still block.
    for change in (dict(binding="explicit"), dict(binding="inferred"), dict(binding="readonly"),
                   dict(binding="loaded"), dict(pid=42), dict(started=101), dict(updated=103),
                   dict(updated=99), dict(updated=None), dict(updated=float("nan")), dict(stale=True),
                   dict(status="needs you"), dict(path=str(project/"child")), dict(agent="claude"),
                   dict(id="ffffffff"+CODEX[8:]), dict(binding=None)):
        rows[:] = [dict(log, **change)]
        with pytest.raises(JobError, match="同一项目"):
            guard.check_launch(job)
    rows[:] = [log]
    for change in (dict(agent="claude"), dict(pid=42), dict(session_id=None), dict(turns=[]),
                   dict(turns=[dict(past, control=None)]), dict(turns=[dict(past, ended=None)]),
                   dict(turns=[dict(past, outcome="done")]), dict(turns=[dict(past, agent="claude")]),
                   dict(turns=[past, dict(past, started=110, ended=112, outcome="done")])):
        with pytest.raises(JobError, match="同一项目"):
            guard.check_launch(dict(job, **change))
    with pytest.raises(JobError, match="同一项目"):
        guard.check_launch(dict(project="Example", agent="codex"))
    # A second correction can interrupt a worker before it writes its own log.
    second = dict(past, started=110, ended=112, control=f"live-{ticket()}.sqlite")
    chain = dict(job, turns=[past, dict(started=None), second, dict(started=None)])
    guard.check_launch(chain)
    for gap in (99, 105, 113):
        rows[:] = [dict(log, updated=gap)]
        with pytest.raises(JobError, match="同一项目"):
            guard.check_launch(chain)
    rows[:] = [log]
    for change in (dict(outcome="done"), dict(outcome=None), dict(outcome="failed"),
                   dict(control=None), dict(agent="claude"), dict(started=101), dict(ended=None)):
        with pytest.raises(JobError, match="同一项目"):
            guard.check_launch(dict(job, turns=[past, dict(second, **change)]))
    rows.append(dict(log, id=CLAUDE, agent="claude", path=str(project/"child")))
    with pytest.raises(JobError, match=CLAUDE[-6:]):
        guard.check_launch(job)
    rows.pop()
    native.append(dict(id=CODEX, agent="codex", cwd=str(project)))
    with pytest.raises(JobError, match="同一项目"):
        guard.check_launch(job)


def test_no_mobile_fork_via_old_or_new_screen(phone):
    data=phone.get("/api/pc/"+SID).json()
    assert not data["can_send"] and not data["can_copy"]
    assert data["model"]=="claude-opus-5-6"
    assert not phone.get("/api/sessions/"+CLAUDE).json()["can_copy"]
    listed=phone.get("/api/pc").json()["projects"]
    assert listed[0]["items"][0]["live_project"]=="Example"
    for action in ("copy","send"):
        r=phone.post("/api/pc/"+SID,json={"action":action,"text":"test","ticket":ticket(),"version":data["version"]})
        assert r.status_code==409
    r=phone.post("/api/sessions/"+CLAUDE+"/continue",json={"text":"test","ticket":ticket()})
    assert r.status_code in (400,409) and "副本" in r.json()["detail"]
    assert not phone.opened and not phone.built and not phone.jobs.list()


@pytest.mark.parametrize("route",["/api/pc","/api/jobs"])
@pytest.mark.parametrize("state",["busy","idle","waiting"])
def test_project_conflict_including_child_directory_and_other_agent(phone,route,state):
    phone.records[0]["status"]=state
    msg={"agent":"codex","project":"Example","ticket":ticket(),"text":"test"}
    r=phone.post(route,json=msg)
    assert r.status_code in (400,409),r.status_code
    assert "同一项目" in r.json()["detail"] and "#000001" in r.json()["detail"]
    assert not phone.opened and not phone.built and not phone.jobs.list()


def test_live_project_is_checked_fresh_then_released_without_restarting_workbench(phone):
    record=phone.records.pop()
    assert not phone.get("/api/pc").json()["projects"]
    phone.records.append(record)
    msg={"agent":"claude","project":"Example","ticket":ticket(),"text":"check"}
    assert phone.post("/api/pc",json=msg).status_code in (400,409)
    assert not phone.built
    phone.records.clear()
    assert phone.post("/api/pc",json=msg).status_code==200
    assert len(phone.built)==len(phone.opened)==1
    assert phone.post("/api/pc",json=msg).status_code==200
    assert len(phone.built)==len(phone.opened)==1


def test_other_folders_keep_working(phone):
    r=phone.post("/api/pc",json={"agent":"codex","project":"Other","ticket":ticket(),"text":"test"})
    assert r.status_code==200
    assert len(phone.built)==1 and len(phone.opened)==1
    assert phone.built[0][1].name=="Other" and phone.built[0][2] is None


def test_queued_launch_rechecks_desktop_before_build(phone,monkeypatch):
    rec=phone.records.pop()
    with monkeypatch.context() as tmp:
        tmp.setattr(phone.jobs,"_room_for",lambda j:False)
        j=phone.jobs.submit("delayed","Example","claude",ticket=ticket())
        assert j["state"]=="queued"
        phone.records.append(rec)
    phone.jobs._pump()
    after=phone.jobs.get(j["id"])
    assert after["state"]=="failed" and "同一项目" in after["error"]
    assert not phone.built


def test_queued_followup_is_not_dispatched_if_a_second_window_was_opened(phone):
    rec=phone.records.pop()
    j=phone.jobs.submit("first","Example","claude",ticket=ticket())
    assert len(phone.built)==1
    phone.records.append(rec)
    phone.jobs.retry(j["id"])
    after=phone.jobs.get(j["id"])
    assert after["state"]=="failed" and "同一项目" in after["error"]
    assert len(phone.built)==1


def test_scan_failure_never_means_safe_to_start(phone):
    phone.records.clear()
    phone.src._claude_json=lambda: (_ for _ in ()).throw(TimeoutError())
    assert phone.get("/api/pc").status_code==200
    msg={"agent":"claude","project":"Other","ticket":ticket(),"text":"test"}
    r=phone.post("/api/pc",json=msg)
    assert r.status_code in (400,409) and "无法核对" in r.json()["detail"]
    assert not phone.built and not phone.opened
    phone.src._claude_json=lambda:"[]"
    assert phone.post("/api/pc",json=msg).status_code==200
    assert len(phone.built)==1


def test_stale_interactive_pid_does_not_lock_an_empty_project(phone,monkeypatch):
    import psutil, subprocess
    from workbench.sessions import ask_claude_sessions
    run=subprocess.run
    def fake_registry(args,*pos,**kw):
        if args[-2:]==["agents","--json"]:
            return subprocess.CompletedProcess(args,0,json.dumps(phone.records).encode())
        return run(args,*pos,**kw)
    phone.src._claude_json=ask_claude_sessions
    monkeypatch.setattr(subprocess,"run",fake_registry)
    real=psutil.Process
    def process(pid=None):
        if pid==41414141:
            raise psutil.NoSuchProcess(pid)
        return real(pid)
    phone.records[0]["pid"]=41414141
    monkeypatch.setattr(psutil,"Process",process)
    result=phone.post("/api/pc",json={"agent":"claude","project":"Example","ticket":ticket(),"text":"test"})
    assert result.status_code==200
    assert len(phone.built)==1


def test_common_prefix_is_a_different_directory_and_root_does_not_block_everything(phone):
    project=Path(phone.records[0]["cwd"]).parent
    peer=project.with_name("Example-archive")
    peer.mkdir()
    phone.records.append(dict(phone.records[0],cwd=str(project.parent),sessionId=str(uuid.uuid4())))
    data=phone.post("/api/pc",json={"agent":"codex","project":peer.name,"ticket":ticket(),"text":"test"})
    assert data.status_code==200 and len(phone.built)==1


def test_previously_queued_conflict_is_visible_and_requires_manual_retry(phone,monkeypatch):
    rec=phone.records.pop()
    with monkeypatch.context() as tmp:
        tmp.setattr(phone.jobs,"_room_for",lambda j:False)
        j=phone.jobs.submit("keep this prompt","Example","claude",ticket=ticket())
        phone.records.append(rec)
    phone.jobs._pump()
    data=phone.get("/api/pc/job-"+j["id"]).json()
    assert data["status"]=="blocked" and not data["can_send"]
    assert any(i["kind"]=="error" and "同一项目" in i["text"] for i in data["items"])
    assert any(i["text"]=="keep this prompt" for i in data["items"])
    phone.records.clear()
    phone.jobs._pump()
    assert not phone.built
    phone.jobs.retry(j["id"])
    assert len(phone.built)==1


def test_conflict_on_immediate_recheck_does_not_report_delivery(phone,monkeypatch):
    rec=phone.records.pop()
    original=phone.src.project_snapshot
    def change():
        rows=original()
        if not phone.records: phone.records.append(rec)
        return rows
    monkeypatch.setattr(phone.src,"project_snapshot",change)
    msg={"agent":"claude","project":"Example","ticket":ticket(),"text":"test"}
    r=phone.post("/api/pc",json=msg)
    assert r.status_code==200 and r.json()["status"]=="blocked"
    assert phone.post("/api/pc/receipts/lookup",json={"ticket":msg["ticket"]}).json()==r.json()
    assert not phone.opened and not phone.built
