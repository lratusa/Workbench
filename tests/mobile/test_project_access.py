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
