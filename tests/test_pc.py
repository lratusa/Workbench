"""Phone and desktop must operate on the same known session, including across retries."""
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import wait_for
from test_app import ME, HOST
from test_sessions import codex_rollout, write_jsonl, NOW
from workbench.app import create_app
from workbench.auth import Auth
from workbench.jobs import Jobs
from workbench.sessions import Proc, Sessions

SID = "00000000-0000-4000-8000-000000000018"


def ticket():
    return uuid.uuid4().hex


@pytest.fixture
def pc(settings, fake_build, tmp_path):
    auth = Auth(settings.data_dir)
    auth.set_passcode("unlock")
    jobs = Jobs(settings, build=fake_build, poll=.04)
    cwd = str(settings.root/"Alpha")
    codex_rollout(tmp_path, SID, cwd, "task_started", message="working")
    log = tmp_path/".claude/projects/P/c1.jsonl"
    write_jsonl(log, {"type":"user", "message":{"content":"Hi"}}, {"type":"assistant","message":{"content":"okay"}})
    procs = [Proc(17,"codex",cwd,["resume",SID],NOW-100)]
    native = [{"cwd":cwd,"kind":"interactive","name":"standalone","sessionId":"c1","status":"busy","startedAt":(NOW-75)*1000}]
    sessions = Sessions(tmp_path, claude=lambda:json.dumps(native), procs=lambda:procs, now=lambda:NOW)
    app = create_app(settings, auth, jobs, sessions, None)
    assert hasattr(app.state,"desk")
    desk=app.state.desk
    sent, opened = [], []
    desk.available = lambda : ["codex","claude","kimi","gemini"]
    desk.queue_codex = lambda sid,text: sent.append((sid,text)) or "queued"
    desk.windows.open = lambda job_id, version: opened.append(job_id) or "opening"
    with TestClient(app,base_url=f"https://{HOST}",headers=ME) as c:
        assert c.post("/api/login",json={"passcode":"unlock"}).status_code==200
        c.jobs,c.desk,c.procs,c.native,c.sent,c.opened,c.settings = jobs,desk,procs,native,sent,opened,settings
        yield c


def new(pc, **more):
    return pc.post("/api/pc",json={"project":"Alpha","agent":"codex","ticket":ticket(),"text":"TALK hello",**more})


def detail(pc,key,**params):
    r=pc.get("/api/pc/"+key,params=params)
    assert r.status_code==200,r.text
    return r.json()


def send(pc,key,**more):
    body={"text":"Hi","ticket":ticket(),"action":"send","version":detail(pc,key)["version"],**more}
    return pc.post("/api/pc/"+key,json=body)


def test_pc_groups_every_known_source_and_exposes_only_a_summary(pc):
    h=pc.get("/api/pc")
    assert h.status_code==200 and h.headers["cache-control"]=="no-store"
    page=h.json()
    group=next(g for g in page["projects"] if g["name"]=="Alpha")
    assert {item["key"] for item in group["items"]}=={"codex-"+SID,"claude-c1"}
    assert "args" not in h.text and "pid" not in h.text and "session_id" not in h.text
    assert set(page["agents"])=={"codex","claude","gemini","kimi"}
    d=detail(pc,"claude-c1")
    assert [r["text"] for r in d["items"]]==["Hi","okay"]
    assert d["can_copy"] and not d["can_send"]
    assert "version" in d
    assert pc.get("/api/pc/claude-unknown").status_code==404
    assert pc.get("/api/pc/kimi-c1").status_code==404
    assert pc.get("/api/pc/claude-c1?before=bogus").status_code in (400,422)


def test_create_has_one_visible_dual_control_job_per_ticket(pc):
    t=ticket()
    first=new(pc,ticket=t).json()
    assert first["key"].startswith("job-") and first["window"]=="opening"
    job_id=first["key"][4:]
    assert pc.opened==[job_id]
    assert new(pc,ticket=t).json()==first
    assert new(pc,ticket=t,project="Beta").status_code==409
    assert new(pc,ticket=t,agent="claude").status_code==409
    assert len(pc.jobs.list())==1 and pc.opened==[job_id]
    wait_for(lambda:pc.jobs.get(job_id)["state"]=="done")
    d=detail(pc,first["key"])
    assert d["job_id"]==job_id and d["can_send"] and not d["can_copy"]
    assert "TALK hello" in str(d["items"]) and "完成" in str(d["items"])
    assert d["project"]=="Alpha"
    reply=ticket()
    assert send(pc,first["key"],ticket=reply,text="second").status_code==200
    assert send(pc,first["key"],ticket=reply,text="second").status_code==200
    wait_for(lambda:pc.jobs.get(job_id)["state"]=="done")
    assert len(pc.jobs.get(job_id)["turns"])==2
    assert "resumed" in str(detail(pc,first["key"])["items"])
    assert "TALK hello" in str(detail(pc,first["key"],turn=1)["items"])
    assert pc.post("/api/pc/"+first["key"]+"/window",json={"version":d["version"]}).status_code==200


def test_unavailable_pc_window_reports_failure_without_resubmitting_job(pc):
    def fail(job_id, version):
        raise OSError("no interactive desktop")
    pc.desk.windows.open=fail
    t=ticket()
    result=new(pc,ticket=t,agent="claude").json()
    assert result["window"]=="failed" and result["key"]
    assert new(pc,ticket=t,agent="claude").json()==result
    assert len(pc.jobs.list())==1
    wait_for(lambda:pc.jobs.list()[0]["state"]=="done")


@pytest.mark.parametrize("bad",[
    {"agent":"powershell"},{"project":"../other"},{"project":"(all projects)"},{"project":""},
    {"project":"Missing"},{"agent":""},{"text":"\n"},{"text":"x"*20001},{"ticket":""},
    {"cwd":"D:/private"},{"args":["--bad"]},{"session_id":"another"},
])
def test_phone_cannot_supply_a_directory_a_subcommand_or_an_empty_request(pc,bad):
    assert new(pc,**bad).status_code in (400,422)
    assert pc.jobs.list()==[] and pc.opened==[]


def test_native_codex_routes_by_exact_id_and_replays_receipt_even_after_exit(pc):
    key="codex-"+SID
    d=detail(pc,key)
    assert d["can_send"] and d["can_copy"]
    msg={"action":"send","text":"one\n--other", "ticket":ticket(), "version":d["version"]}
    r=pc.post("/api/pc/"+key,json=msg)
    assert r.status_code==200 and r.json()["status"]=="queued"
    pc.procs.clear()
    assert pc.post("/api/pc/"+key,json=msg).json()==r.json()
    assert pc.post("/api/pc/"+key,json={**msg,"text":"other"}).status_code==409
    assert pc.post("/api/pc/"+key,json={**msg,"ticket":ticket()}).status_code in (404,409)
    assert pc.sent==[(SID,msg["text"])] and not pc.jobs.list()


def test_stale_and_explicit_copy_do_not_silently_send(pc):
    assert send(pc,"codex-"+SID,version="stale").status_code==409
    assert send(pc,"claude-c1").status_code==409
    assert pc.jobs.list()==[] and pc.sent==[]
    resp=send(pc,"claude-c1",action="copy")
    assert resp.status_code==200
    j=resp.json()["key"][4:]
    assert pc.jobs.get(j)["copy_of"]=="c1" and pc.opened==[j]
    wait_for(lambda:pc.jobs.get(j)["state"]=="done")


def test_changed_terminal_or_inferred_binding_is_not_usable_for_native_send(pc):
    target="codex-"+SID
    ver=detail(pc,target)["version"]
    p=pc.procs[0]
    pc.procs[0]=Proc(41,p.agent,p.cwd,p.args,p.started+5)
    body={"action":"send","ticket":ticket(),"text":"hello","version":ver}
    assert pc.post("/api/pc/"+target,json=body).status_code==409
    pc.procs[0]=Proc(41,p.agent,p.cwd,[],p.started+5)
    assert pc.post("/api/pc/"+target,json={**body,"ticket":ticket()}).status_code==409
    assert not detail(pc,target)["can_send"] and not pc.sent


def test_same_ticket_across_threads_dispatches_only_once_and_survives_restart(pc):
    from workbench.desk import Receipts
    key="codex-"+SID
    body={"action":"send","ticket":ticket(),"text":"hello","version":detail(pc,key)["version"]}
    def submit(_):
        return pc.post("/api/pc/"+key,json=body)
    with ThreadPoolExecutor(4) as pool:
        rs=list(pool.map(submit,range(4)))
    assert all(r.status_code==200 for r in rs)
    assert pc.sent==[(SID,"hello")]
    pc.desk.receipts=Receipts(pc.settings.data_dir)
    assert submit(0).json()["status"]=="queued"
    assert len(pc.sent)==1


def test_unknown_result_never_dispatches_twice(pc):
    def fails(sid,text):
        pc.sent.append((sid,text))
        raise TimeoutError()
    pc.desk.queue_codex=fails
    t=ticket()
    for _ in range(2):
        r=send(pc,"codex-"+SID,ticket=t)
        assert r.status_code==200 and r.json()["status"]=="unknown"
    assert len(pc.sent)==1


def test_directed_rounds_and_linked_session_have_the_same_review(pc):
    j = pc.jobs.direct("Review tide parser", title="check",lead={"agent":"claude","session":"c1"},
                        cwd=pc.settings.root/"Alpha",agent="codex")
    wait_for(lambda:pc.jobs.get(j["id"])["state"]=="done")
    pc.jobs.reply(j["id"],"fix issue",by="lead",review=True)
    wait_for(lambda:pc.jobs.get(j["id"])["state"]=="done")
    pc.jobs.approve(j["id"],"checked, good",2)
    key="job-"+j["id"]
    result=detail(pc,key,mode="review")
    words=[e["text"] for e in result["items"]]
    assert "fix issue" in words and "checked, good" in words and "resumed 完成" in words
    linked=detail(pc,"claude-c1",mode="review")
    assert key in {r["key"] for r in linked["related"]}
    assert "Review tide parser" in str(detail(pc,key,mode="review",turn=1)["items"])
    assert pc.jobs.get(j["id"])["seen"] is False


def test_disallowed_post_origin_and_link_key_cannot_open_terminal(pc):
    assert pc.post("/api/pc",json={},headers={"Origin":"https://bad.com"}).status_code==403
    link=json.loads((pc.settings.data_dir/"link.json").read_bytes())
    pc.cookies.clear()
    for url in ["/api/pc","/api/pc/claude-c1","/api/terminal/test"]:
        assert pc.get(url,headers={"Authorization":"Bearer "+link["key"]}).status_code==401


def test_desktop_window_uses_one_local_token_never_exposed_on_phone(pc, monkeypatch):
    import subprocess
    import psutil
    from workbench.windows import Windows
    capture=[]
    class Dummy:
        pid=os.getpid()
    def spawn(args, **kwargs):
        capture.append((args,kwargs))
        return Dummy()
    w=Windows(pc.settings, spawn=spawn)
    pc.desk.windows=w
    made=new(pc,text="TALK 作业中文").json()
    assert made["window"]=="opening"
    job_id=made["key"][4:]
    key=made["key"]
    wait_for(lambda:pc.jobs.get(job_id)["state"]=="done")
    args,kwargs=capture[0]
    assert all("作业中文" not in part for part in args)
    assert not kwargs.get("shell")
    assert kwargs["creationflags"]==getattr(subprocess,"CREATE_NEW_CONSOLE",16)
    token=kwargs["env"]["WORKBENCH_WINDOW_TOKEN"]
    assert token not in str(args) and token not in str(pc.jobs.get(job_id))
    assert token not in str(detail(pc,key)) and token not in str(pc.get("/api/pc").json())
    path="/api/terminal/"+job_id
    headers={"X-Workbench-Window":token}
    assert pc.get(path,headers=headers).status_code==401
    # A desktop console talks only to the existing loopback service, never through Tailscale.
    pc.desk.windows=Windows(pc.settings,spawn=spawn)
    local=TestClient(pc.app,base_url="http://127.0.0.1")
    assert local.get(path).status_code==401
    assert local.get(path,headers={**headers,"Origin":"http://127.0.0.1"}).status_code in (401,403)
    assert local.get("/api/terminal/other",headers=headers).status_code==401
    assert local.get("/api/pc",headers=headers).status_code==401
    snapshot=local.get(path,headers=headers)
    assert snapshot.status_code==200 and "完成" in snapshot.text
    assert detail(pc,key)["window"]=="open"
    obj={"text":"from PC","ticket":ticket(),"version":snapshot.json()["version"]}
    for _ in range(2):
        assert local.post(path,headers=headers,json=obj).status_code==200
    wait_for(lambda:pc.jobs.get(job_id)["state"]=="done")
    assert len(pc.jobs.get(job_id)["turns"])==2
    assert "from PC" in str(detail(pc,key)["items"])
    query = path + "/receipt"
    q = {"ticket": obj["ticket"]}
    assert local.post(query, headers=headers, json=q).json() == {"status": "accepted", "key": key}
    assert local.post(query, headers=headers, json=obj).status_code == 422
    assert local.post(query, json=q).status_code == 401
    assert pc.post(query, headers=headers, json=q).status_code == 401
    other = ticket()
    new(pc, project="Beta", ticket=other)
    assert local.post(query, headers=headers, json={"ticket":other}).json() == {"status":"missing"}
    assert len(pc.jobs.get(job_id)["turns"]) == 2
    assert pc.desk.windows.open(job_id, snapshot.json()["version"])=="open" and len(capture)==2
    assert psutil.pid_exists(os.getpid())
    assert "CODEX_THREAD_ID" not in kwargs["env"]
    with pc.jobs._lock:
        pc.jobs._jobs[job_id]["generation"]=3
    assert local.get(path,headers=headers).status_code==401


def test_native_command_never_uses_shell_or_resume(monkeypatch):
    from workbench import desk
    argv=desk.queue_args(SID,'--flag\n" & whoami')
    assert not argv[0].lower().endswith((".cmd",".bat"))
    assert argv[-4:]==["queue","--thread",SID,'--message=--flag\n" & whoami']
    assert "--resume" not in argv
    for bad in ("other","--help","../../a",""):
        with pytest.raises(ValueError):
            desk.queue_args(bad,"test")


def test_cli_copy_rejects_missing_folder_and_no_copy_sources(pc):
    from workbench.errors import JobError
    with pytest.raises(JobError):
        pc.jobs.continue_session({"id":"1","path":str(pc.settings.root),"title":"x","agent":"claude","can_copy":False},"x")
    with pytest.raises(JobError):
        pc.jobs.continue_session({"id":"1","path":str(pc.settings.root),"title":"x","agent":"gemini"},"x")


def test_managed_session_between_rounds_not_a_second_writer(pc):
    key = new(pc).json()["key"]
    jobid=key[4:]
    wait_for(lambda:pc.jobs.get(jobid)["state"]=="done")
    old=detail(pc,"codex-"+SID)
    with pc.jobs._lock:
        pc.jobs._jobs[jobid]["session_id"]=SID
    rows=pc.get("/api/pc").json()["projects"]
    assert "codex-"+SID not in {j["key"] for r in rows for j in r["items"]}
    response=pc.post("/api/pc/codex-"+SID, json={"version":old["version"],"ticket":ticket(),"text":"check"})
    assert response.status_code==409 and not pc.sent


def test_cli_target_does_not_change_when_agent_switches(pc):
    key=new(pc,text="CRASH").json()["key"]
    jid=key[4:]
    first=detail(pc,key)
    wait_for(lambda:pc.jobs.get(jid)["state"]=="failed")
    pc.jobs.retry(jid,"claude")
    assert pc.post("/api/pc/"+key,json={"text":"check","ticket":ticket(),"version":first["version"]}).status_code==409
    assert detail(pc,key,turn=1)["turn_agent"]=="codex"
    wait_for(lambda:pc.jobs.get(jid)["state"] in ("failed","done"))


def test_multiline_pc_prompt_is_one_request():
    import queue
    from workbench import console
    q = queue.Queue()
    console.read_input(q, [":paste\n", "first\n","second\n",":send\n","next\n"])
    assert [q.get_nowait(),q.get_nowait(),q.get_nowait()]==["first\nsecond","next",":exit"]
    q=queue.Queue()
    console.read_input(q, [":paste\n","partial\n"])
    assert q.get_nowait()==":exit"


def test_console_filters_escape_sequences_and_skips_duplicate_frames():
    from workbench.console import lines
    s={"agent":"codex","status":"running","turn":1,"items":[{"id":"x","kind":"output","text":"\x1b]0;bad\x07hi"}]}
    state={}
    assert "\x1b" not in str(list(lines(s,state)))
    assert list(lines(s,state))==[]


def test_crash_after_reservation_is_unknown_on_next_server(settings):
    from workbench.desk import Receipts, Send
    settings.data_dir.mkdir(exist_ok=True)
    r=Receipts(settings.data_dir)
    msg=Send(text="a",version="v",ticket=ticket())
    def crash():
        raise RuntimeError("process gone")
    with pytest.raises(RuntimeError):
        r.once("target",msg,crash)
    assert Receipts(settings.data_dir).once("target",msg,crash)["status"]=="unknown"


def test_window_can_be_reopened_when_no_heartbeat(pc):
    from workbench.windows import Windows
    class Existing:
        pid=os.getpid()
    calls=[]
    w=Windows(pc.settings,spawn=lambda *a,**k:calls.append(k) or Existing())
    j="0123456789af"
    assert w.open(j,"v")=="opening"
    old=calls[0]["env"]["WORKBENCH_WINDOW_TOKEN"]
    assert w.verify(j,old,"v")
    assert not w.verify(j,old,"v2")
    assert w.open(j,"v2")=="opening" and len(calls)==2
    assert not w.verify(j,old,"v")


def test_lookup_only_reads_an_authenticated_ticket_and_never_dispatches(pc):
    path = "/api/pc/receipts/lookup"
    t = ticket()
    assert pc.post(path, json={"ticket": t}).json() == {"status": "missing"}
    assert pc.post(path, json={"ticket": t, "text": "must never dispatch"}).status_code == 422
    assert pc.sent == [] and pc.opened == []
    created = new(pc, ticket=t).json()
    assert pc.post(path, json={"ticket": t}).json() == created
    assert pc.opened == [created["key"][4:]]
    key = "codex-" + SID
    t = ticket()
    result = send(pc, key, ticket=t, text="only once").json()
    pc.procs.clear()
    assert pc.post(path, json={"ticket": t}).json() == result
    assert pc.sent == [(SID, "only once")]
    pc.cookies.clear()
    assert pc.post(path, json={"ticket": t}).status_code == 401


def _archive(pc):
    folder = pc.settings.data_dir / "peer-reviews"
    folder.mkdir()
    archive = folder / "mounted-1.json"
    archive.write_text(json.dumps({"agent": "codex", "project": "Alpha", "title": "可追溯的设计复审", "session": SID,
                                  "rounds": [{"peer": "claude", "question": "复核第一版", "answer": "第一轮反馈", "ended": 999},
                                             {"peer": "gemini", "question": "请交叉审查", "answer": "改动后再测 token=UNSAFE",
                                              "reasoning": "HIDDEN", "ended": 1000}]}), encoding="utf-8")
    return archive


def test_local_archive_is_read_only_sanitized_and_links_by_exact_lead(pc):
    _archive(pc)
    key = "archive-mounted-1"
    doc = pc.get("/api/pc").json()
    row = next(s for g in doc["projects"] for s in g["items"] if s["key"] == key)
    assert row["project"] == "Alpha" and not row["active"]
    assert row["type"] == "archive" and not row["can_send"] and not row["can_copy"]
    assert "UNSAFE" not in str(row)
    data = detail(pc, key, mode="review")
    assert data["turns"] == 2 and data["turn"] == 2
    assert [(m["peer"], m["direction"]) for m in data["items"]] == [("gemini", "out"), ("gemini", "in")]
    assert "UNSAFE" not in str(data) and "HIDDEN" not in str(data)
    assert "第一轮反馈" in str(detail(pc, key, turn=1))
    assert detail(pc, key, mode="terminal")["items"] == []
    assert detail(pc, "codex-" + SID)["related"][0]["key"] == key
    assert not detail(pc, "claude-c1")["related"]
    assert send(pc, key).status_code in (404, 409)
    assert pc.post("/api/pc/" + key + "/window", json={"version": row["version"]}).status_code == 404
    assert not pc.sent and not pc.opened
    assert pc.get("/api/pc/" + key + "?turn=3").status_code == 404


@pytest.mark.parametrize("bad", ["{}", "[]", "bad json", '{"project":"../outside","agent":"codex","rounds":[]}', "x"*1050000])
def test_archive_is_bounded_and_never_uses_a_client_file_path(pc, bad):
    path = _archive(pc)
    path.write_text(bad, encoding="utf-8")
    assert pc.get("/api/pc/archive-mounted-1").status_code == 404
    assert pc.get("/api/pc/archive-..%5Cauth").status_code == 404
    assert "archive-mounted-1" not in pc.get("/api/pc").text


def test_bad_utf16_in_one_public_review_cannot_break_all_projects(pc):
    path = _archive(pc)
    data = json.loads(path.read_text("utf-8"))
    data["rounds"][1]["answer"] = "好\ud800"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert pc.get("/api/pc").status_code == 200
    assert "好" in detail(pc, "archive-mounted-1")["items"][-1]["text"]
    assert "第一轮反馈" in str(detail(pc, "archive-mounted-1", turn=1))
    data["rounds"][0]["answer"] = "\u001b[32m\u0003"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert pc.get("/api/pc/archive-mounted-1").status_code == 404
    assert pc.get("/api/pc").json()["invalid_archives"] == 1


def test_archive_session_and_agent_can_filter_independently_and_accept_ms(pc):
    path = _archive(pc)
    record = json.loads(path.read_text("utf-8"))
    record.update(agent="kimi", session="other")
    record["rounds"][-1]["ended"] = 1798635600000
    path.with_name("second.json").write_text(json.dumps(record), encoding="utf-8")
    store = pc.desk.reviews
    assert [x["key"] for x in store.index(agent="codex")[0]] == ["archive-mounted-1"]
    assert [x["agent"] for x in store.index(session=SID)[0]] == ["codex"]
    assert store.index(agent="codex", session="other")[0] == []
    assert store.index(session="other")[0][0]["updated"] == 1798635600
    assert store.read(None) is None
    for n in ("x", False, 1.0):
        with pytest.raises(KeyError):
            store.detail("second", "review", n)


def test_live_polling_avoids_crawling_files_and_duplicate_review_answer(pc,monkeypatch):
    job = pc.jobs.direct("请复审", title="交叉检查", lead={"agent":"codex","session":SID},
                         cwd=pc.settings.root/"Alpha", agent="gemini")
    wait_for(lambda:pc.jobs.get(job["id"])["state"]=="done")
    capture = pc.settings.data_dir/"jobs"/job["id"]/"turn-1.out"
    write_jsonl(capture, {"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"完"}},
                {"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"成"}},
                {"event":"result","result":{"status":"SUCCESS","response":"完成"}})
    monkeypatch.setattr(pc.jobs, "_files", lambda *_: pytest.fail("Polling must not walk result folders"))
    page=detail(pc, "job-"+job["id"])
    assert [x["text"] for x in page["items"]] == ["请复审","完成"]
    assert all(x["kind"]=="review" for x in page["items"])
