"""Exercise the authenticated mobile API with disposable projects and private receipts."""
from pathlib import Path
import json
import os
import sys
import time

import pytest

from test_project_access import phone, ticket, CODEX
from test_native import use
from workbench import codex_live
from workbench.agents import Command

TURN = "00000000-0000-4000-8000-000000000011"
OTHER = "00000000-0000-4000-8000-000000000012"


def running_thread(phone, tmp_path):
    log = tmp_path/".codex"/"sessions"/("rollout-"+CODEX+".jsonl")
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"type":"session_meta","payload":{"id":CODEX,"source":"cli"}})+"\n","utf8")
    row = dict(id=CODEX, cwd=str(phone.desk.settings.root/"Other"), path=str(log),
               source="cli", status={"type":"active","activeFlags":[]},
               canAcceptDirectInput=True, createdAt=20)
    phone.src._loaded = lambda:[row]
    phone.src._cached = None
    return row, "/api/pc/codex-"+CODEX


def test_direct_is_not_a_queue_or_a_new_turn(phone, tmp_path, monkeypatch):
    row, url = running_thread(phone, tmp_path)
    accepted = []
    state = [TURN]
    def proxy(sid, cwd, **kw):
        assert sid==CODEX and Path(cwd)==Path(row["cwd"])
        if not kw:
            return state[0]
        if kw["turn"]!=state[0]:
            return "rejected"
        accepted.append(kw)
        return "steered"
    monkeypatch.setattr(codex_live, "live_turn", proxy, raising=False)
    phone.desk.queue_codex = lambda *_:pytest.fail("never downgrade immediate input to queue")
    detail = phone.get(url).json()
    assert detail.get("can_steer") and detail["can_send"]
    msg = {"ticket":ticket(),"text":"先看这一条","version":detail["version"],
           "action":"steer","turn_token":detail["turn_token"]}
    assert phone.post(url,json=msg).json()["status"]=="steered"
    assert phone.post(url,json=msg).json()["status"]=="steered"
    assert len(accepted)==1 and accepted[0]["turn"]==TURN and accepted[0]["text"]=="先看这一条"
    state[0] = OTHER
    assert phone.post(url,json=dict(msg,ticket=ticket())).status_code==409
    assert phone.post(url,json=dict(msg,action="send")).status_code in (409,422)
    assert len(accepted)==1
    row["status"]["activeFlags"] = ["waitingOnApproval"]
    phone.src._cached=None
    assert not phone.get(url).json().get("can_steer")
    assert phone.post(url,json=dict(msg,ticket=ticket())).status_code==409
    assert not phone.get(url).json().get("can_close")


def test_shared_server_requires_ack_for_exact_turn_and_refuses_a_race():
    assert hasattr(codex_live,"steer_request"), "no turn/steer protocol implemented"
    calls=[]
    def issue(method,**params):
        calls.append((method,params))
        return {"turnId":OTHER}
    assert codex_live.steer_request(issue,CODEX,TURN,"原线程\n补充","z"*32)=="unknown"
    method,kw=calls.pop()
    assert method=="turn/steer" and kw["threadId"]==CODEX and kw["expectedTurnId"]==TURN
    assert kw["input"]==[{"type":"text","text":"原线程\n补充","text_elements":[]}]
    assert kw["clientUserMessageId"]=="z"*32
    assert not calls


def wait_for(test, timeout=6):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if test():
            return
        time.sleep(.04)
    raise AssertionError("Timed out waiting for disposable worker")


@pytest.fixture
def job(phone):
    def build(agent, **kw):
        return Command([sys.executable,"-I","-B","-u","-c",
            "import time;print("+repr(json.dumps({"type":"thread.started","thread_id":CODEX}))+");time.sleep(12)"])
    phone.jobs._build=build
    body={"project":"Other","agent":"codex","text":"原任务","ticket":ticket()}
    data=phone.post("/api/pc",json=body).json()
    url="/api/pc/"+data["key"]
    jid=data["key"][4:]
    try:
        wait_for(lambda:phone.jobs.pc_job(jid)["session_id"]==CODEX)
        yield phone,url,jid
    finally:
        if phone.jobs.pc_job(jid)["state"] in ("queued","running"):
            phone.jobs.cancel(jid)
            wait_for(lambda:phone.jobs.pc_job(jid)["state"]!="running")


def test_legacy_worker_can_redirect_without_silent_queue(job):
    phone,url,jid=job
    d=phone.get(url).json()
    assert d.get("can_redirect") and not d.get("can_steer")
    msg=dict(action="redirect",version=d["version"],ticket=ticket(),turn_token=d["turn_token"],text="改为验证")
    result=phone.post(url,json=msg)
    assert result.json()["status"]=="redirecting"
    assert phone.post(url,json=msg).json()==result.json()
    wait_for(lambda:len(phone.jobs.pc_job(jid)["turns"])==2)
    saved=phone.jobs.pc_job(jid)
    assert saved["turns"][-1]["text"]=="改为验证" and not saved["waiting"]
    assert phone.post(url,json=dict(msg,ticket=ticket())).status_code==409
    assert len(phone.built)==0


def test_managed_close_stops_only_selected_turn_keeps_pending_and_requires_login(job):
    phone,url,jid=job
    d=phone.get(url).json()
    assert d.get("can_close")
    close=dict(version=d["version"],ticket=ticket(),confirm=d["close_token"])
    assert phone.post(url+"/close",json=dict(close,pid=os.getpid())).status_code==422
    assert phone.post(url+"/close",json=dict(close,confirm="stale")).status_code==409
    assert phone.post(url,json={"version":d["version"],"ticket":ticket(),"text":"以后再做"}).status_code==200
    assert phone.post(url+"/close",json=close).status_code==409
    close.update(confirm=phone.get(url).json()["close_token"],ticket=ticket())
    result=phone.post(url+"/close",json=close)
    assert result.json()["status"]=="closing"
    wait_for(lambda:phone.jobs.pc_job(jid)["state"]=="cancelled")
    assert phone.jobs.pc_job(jid)["waiting"][0]["text"]=="以后再做"
    assert phone.post(url+"/close",json=close).json()==result.json()
    assert not phone.get(url).json()["can_close"]
    phone.cookies.clear()
    assert phone.post(url+"/close",json=close).status_code==401


def test_interrupt_running_round_keeps_window_and_waiting_messages(job, monkeypatch):
    phone,url,jid=job
    monkeypatch.setattr(phone.desk.windows,"close",lambda *a:pytest.fail("interrupt must not close the window"))
    d=phone.get(url).json()
    assert d.get("can_interrupt") and d["interrupt_token"]!=d["close_token"]
    msg={"version":d["version"],"ticket":ticket(),"confirm":d["interrupt_token"]}
    assert phone.post(url+"/close",json=msg).status_code==409
    assert phone.post(url,json={"text":"稍后调试","version":d["version"],"ticket":ticket()}).status_code==200
    assert phone.post(url+"/interrupt",json=dict(msg,ticket=ticket())).status_code==409
    d=phone.get(url).json()
    latest=dict(msg,ticket=ticket(),confirm=d["interrupt_token"])
    assert phone.post(url+"/interrupt",json=latest).json()=={"key":d["key"],"status":"interrupting"}
    wait_for(lambda:phone.jobs.pc_job(jid)["state"]=="cancelled")
    assert phone.jobs.pc_job(jid)["waiting"][0]["text"]=="稍后调试"
    assert phone.post(url+"/interrupt",json=latest).json()["status"]=="interrupting"
    assert not phone.get(url).json().get("can_interrupt")
    assert phone.post(url+"/interrupt",json=dict(latest,ticket=ticket())).status_code==409


def test_native_close_cannot_cross_instances_or_take_a_pid(phone):
    fixture=use(phone.desk)
    url="/api/pc/native-"+"a"*32
    acted=[]
    def close(reg):
        acted.append(reg["child"])
        fixture.rows.pop(reg["id"])
        return "closed"
    fixture.close=close
    d=phone.get(url).json()
    assert d.get("can_close") and d["close_token"]!=d.get("input_token")
    msg=dict(version=d["version"],ticket=ticket(),confirm=d["close_token"])
    assert phone.post(url+"/close",json=dict(msg,child=123)).status_code==422
    assert phone.post(url.replace("a"*32,"b"*32)+"/close",json=msg).status_code==409
    reg=fixture.rows["a"*32]
    reg["child_born"]+=1
    assert phone.post(url+"/close",json=msg).status_code==409
    assert not acted
    d=phone.get(url).json()
    msg=dict(version=d["version"],ticket=ticket(),confirm=d["close_token"])
    assert phone.post(url+"/close",json=msg).json()["status"]=="closed"
    assert phone.post(url+"/close",json=msg).json()["status"]=="closed"
    assert acted==[reg["child"]]
    assert "b"*32 in fixture.rows
