"""Reply to a real server-request shape without issuing another model turn."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_project_access import CODEX, ticket, phone
from test_controls import TURN, OTHER, job
from workbench import live_worker


def event(**fields):
    data=dict(turnId=TURN,threadId=CODEX,itemId="item",isBlocking=True,questions=[
        dict(id="pick",header="模式",question="如何连接？",isOther=False,options=[
            dict(label="USB",description="数据线"),dict(label="Wi-Fi",description="局域网")]),
        dict(id="why",header="说明",question="补充",options=None)])
    return {"method":"item/tool/requestUserInput","id":"req.4","params":dict(data,**fields)}


@pytest.fixture
def session(tmp_path,monkeypatch):
    monkeypatch.setattr(live_worker.Turn,"read",lambda self:None)
    path=tmp_path/("live-"+"a"*32+".sqlite")
    with closing(sqlite3.connect(path)) as db:
        t=live_worker.Turn(None,db)
        t.sid=CODEX
        t.turn=TURN
        t.writes=[]
        t.write=t.writes.append
        t.publish()
        try:
            yield t,path
        finally:
            t.close()


def test_answers_are_scoped_to_server_request_and_acknowledged(session):
    t,path=session
    t.consume(event())
    assert not t.writes
    t.consume({"method":"thread/status/changed","params":{"threadId":CODEX,
               "status":{"type":"active","activeFlags":["waitingOnUserInput"]}}})
    p=live_worker.pending_questions(path,CODEX)[0]
    assert p["questions"][0]["options"][0]["label"]=="USB"
    assert not live_worker.pending_questions(path,OTHER)
    assert live_worker.reply_to_question(path,CODEX,p["id"],ticket(),["other","ok"])=="rejected"
    assert not t.writes
    with ThreadPoolExecutor(1) as pool:
        result=pool.submit(live_worker.reply_to_question,path,CODEX,p["id"],ticket(),["Wi-Fi","好"])
        for _ in range(100):
            t.drain()
            if t.writes:break
            time.sleep(.01)
        assert t.writes==[{"id":"req.4","result":{"answers":{"pick":{"answers":["Wi-Fi"]},"why":{"answers":["好"]}}}}]
        t.consume({"method":"serverRequest/resolved","params":{"threadId":CODEX,"requestId":"req.4"}})
        assert result.result()=="answered"
    assert not live_worker.pending_questions(path,CODEX)
    assert live_worker.reply_to_question(path,CODEX,p["id"],ticket(),["Wi-Fi","好"])=="rejected"
    assert len(t.writes)==1


def test_unknown_approval_or_password_never_becomes_regular_prompt(session):
    t,path=session
    t.consume(dict(event(),method="item/commandExecution/requestApproval"))
    t.consume(event(questions=[dict(id="k",question="password",isSecret=True)]))
    t.consume(event(turnId=OTHER))
    t.consume(event(threadId=OTHER))
    assert len(t.writes)==4 and all("error" in item for item in t.writes)
    assert not live_worker.pending_questions(path,CODEX)


def test_private_or_unpublished_messages_never_enter_managed_transcript(session,monkeypatch):
    t,_=session
    items=[]
    monkeypatch.setattr(live_worker,"output",lambda kind,**fields:items.append(fields))
    for meta in ({"phase":"analysis"},{"isMeta":True},{"thought":True},{"isSidechain":True}):
        item=dict(type="agentMessage",delivery="async",text="private",id="not-a-public-message",**meta)
        t.consume(dict(method="item/completed",params=dict(threadId=CODEX,turnId=TURN,item=item)))
    assert items==[]


def test_managed_async_notices_are_visible_in_list_and_filters_and_never_replace_answer(phone,session,monkeypatch):
    from workbench.agents import Command
    from test_controls import wait_for
    import sys
    t,_=session
    emitted=[]
    monkeypatch.setattr(live_worker,"output",lambda kind,**fields:emitted.append(dict(type=kind,**fields)))
    item=dict(type="agentMessage",delivery="async",phase="partial_answer",id="abc",text="请选择机型",
              questions=[dict(title="机型",options=["1000","2000"],internal="private")],internal="private")
    for _ in range(2):
        t.consume(dict(method="item/completed",params=dict(threadId=CODEX,turnId=TURN,item=item)))
    assert len(emitted)==1 and emitted[0]["item"]["type"]=="agent_notice"
    assert "private" not in str(emitted)
    prompts=[]
    def build(agent,**kw):
        prompts.append(kw["prompt"])
        log=[dict(type="thread.started",thread_id=CODEX),*emitted,
             dict(type="item.completed",item=dict(type="agent_message",text="完成")),dict(type="turn.completed")]
        cmd="print("+repr("\n".join(json.dumps(e) for e in log))+")"
        return Command([sys.executable,"-I","-B","-u","-c",cmd])
    phone.jobs._build=build
    body=dict(project="Other",agent="codex",text="验证提问",ticket=ticket())
    key=phone.post("/api/pc",json=body).json()["key"]
    url="/api/pc/"+key
    wait_for(lambda:phone.jobs.pc_job(key[4:])["state"] in ("done","failed"))
    assert prompts and "can't answer questions midway" not in prompts[0] and "answer questions" in prompts[0]
    listing=next(it for g in phone.get("/api/pc").json()["projects"] for it in g["items"] if it["key"]==key)
    assert listing["notice_count"]==1 and listing["last_notice"]["question"]
    for mode in ("all","chat","notice"):
        data=phone.get(url+"?mode="+mode).json()
        notices=[r for r in data["items"] if r.get("notice")]
        assert len(notices)==1 and notices[0]["text"]=="请选择机型"
        assert notices[0]["questions"]==[dict(title="机型",options=["1000","2000"])]
        assert notices[0]["id"]==listing["last_notice"]["id"]==data["last_notice"]["id"]
        assert data["notice_count"]==1 and notices[0]["time"]>0
        assert data["open_questions"]=={notices[0]["id"]:[0]}
        assert data["pending_question_count"]==1
        assert sum(r["text"]=="完成" for r in data["items"])==int(mode!="notice")
    assert phone.jobs.pc_job(key[4:])["turns"][0]["answer"]=="完成"
    replies=[]
    monkeypatch.setattr(phone.jobs,"pc_reply",lambda job,text,*a,**kw:replies.append(text))
    post=dict(text="机型 2000",version=data["version"],ticket=ticket(),reply_to=data["reply_tokens"][notices[0]["id"]])
    assert phone.post(url,json=post).json()["status"]=="accepted"
    assert phone.post(url,json=dict(post,ticket=ticket())).status_code==409
    assert replies==["机型 2000"]
    page=phone.get(url+"?mode=notice").json()
    # This mock returned success without a waiting entry or a real turn.
    assert page["reply_states"][notices[0]["id"]]=="unconfirmed" and page["pending_question_count"]==0
    assert not page.get("last_notice") and page["unconfirmed_notice_count"]==1
    listing=next(it for g in phone.get("/api/pc").json()["projects"] for it in g["items"] if it["key"]==key)
    assert not listing.get("last_notice") and not listing["pending_question_count"]


def test_unresolved_form_follows_only_the_same_managed_thread_and_can_be_redirected(phone,monkeypatch):
    import sys
    from test_controls import wait_for
    from workbench.agents import Command
    prompts=[]
    def build(agent,**kw):
        prompts.append(kw["prompt"])
        log=[dict(type="thread.started",thread_id=CODEX)]
        if len(prompts)==1:
            for ident,title in (("a","先核对什么？"),("b","导出格式？")):
                log.append(dict(type="item.completed",item=dict(type="agent_notice",id=ident*24,text=title,
                           questions=[dict(title=title,options=["甲","乙"])])))
        log.extend([dict(type="item.completed",item=dict(type="agent_message",text="本轮完成")),dict(type="turn.completed")])
        return Command([sys.executable,"-I","-B","-u","-c","print("+repr("\n".join(json.dumps(e) for e in log))+")"])
    phone.jobs._build=build
    key=phone.post("/api/pc",json=dict(project="Other",agent="codex",text="多轮测试",ticket=ticket())).json()["key"]
    url="/api/pc/"+key
    wait_for(lambda:phone.jobs.pc_job(key[4:])["state"]=="done")
    first=phone.get(url+"?mode=notice").json()
    a,b=first["reply_tokens"].values()
    assert phone.post(url,json=dict(text="先核对什么？ 甲",version=first["version"],ticket=ticket(),reply_to=a)).json()["status"]=="accepted"
    wait_for(lambda:len(prompts)==2 and phone.jobs.pc_job(key[4:])["state"]=="done")
    second=phone.get(url+"?mode=notice").json()
    assert second["turn"]==2 and second["pending_question_count"]==1
    assert list(second["reply_tokens"].values())==[b]
    assert len(second["items"])==1 and second["items"][0]["question_turn"]==1
    assert second["items"][0]["text"]=="导出格式？"
    listing=next(it for g in phone.get("/api/pc").json()["projects"] for it in g["items"] if it["key"]==key)
    assert listing["pending_question_count"]==1 and listing["last_notice"]["text"]=="导出格式？"
    assert not any(it.get("question_turn") for it in phone.get(url+"?mode=chat").json()["items"])
    job=phone.jobs.pc_job(key[4:])
    monkeypatch.setattr(phone.jobs,"pc_job",lambda jid:job)
    post=dict(text="导出格式？ 乙",version=second["version"],ticket=ticket(),reply_to=b)
    job["session_id"]="00000000-0000-4000-8000-000000000014"
    assert not phone.get(url+"?mode=notice").json().get("pending_question_count")
    archive=phone.get(url+"?mode=notice&turn=1").json()
    assert not archive.get("open_questions") and not archive.get("reply_tokens")
    assert not archive["pending_question_count"] and archive["items"][-1]["question_state"]=="history"
    assert phone.post(url,json=post).status_code==409
    job["session_id"]=CODEX
    job["state"]="running"
    job["turns"][-1].pop("control",None)
    redirects=[]
    def redirect_waiting(j,*,redirect):
        redirects.append(redirect[0])
        j["reply_delivery"][redirect[1]]="queued"
        return "redirecting"
    monkeypatch.setattr(phone.jobs,"pc_control",redirect_waiting)
    cap=phone.get(url).json()
    assert cap["can_redirect"]
    post.update(action="redirect",turn_token=cap["turn_token"])
    assert phone.post(url,json=dict(post,turn_token="0"*len(post["turn_token"]))).status_code==409
    assert not redirects
    for _ in range(2):
        assert phone.post(url,json=post).json()["status"]=="redirecting"
    assert redirects==["导出格式？ 乙"]
    assert phone.post(url,json=dict(post,ticket=ticket())).status_code==409
    assert not phone.get(url+"?mode=notice").json().get("pending_question_count")
    history=phone.get(url+"?mode=notice&turn=1").json()
    assert history["queued_notice_count"]==1 and not history["pending_question_count"]
    assert history["answered_notice_count"]==1
    assert [it["question_state"] for it in history["items"] if it.get("questions")]==["replied","queued"]


def test_withdrawn_queue_answer_can_be_replied_to_again_but_an_old_ticket_cannot_resend(job):
    from test_controls import wait_for
    phone,url,jid=job
    path=phone.desk.settings.data_dir/"jobs"/jid/"turn-1.out"
    with path.open("a",encoding="utf8") as f:
        for marker,title in [("a","甲题"),("b","乙题")]:
            f.write(json.dumps(dict(type="item.completed",item=dict(type="agent_notice",text=title,
                id=marker*24,questions=[dict(title=title,options=["文档","图片"])])))+"\n")
    wait_for(lambda:(phone.jobs.pc_job(jid)["turns"][0].get("notices") or {}).get("notice_count")==2)
    before=phone.get(url+"?mode=notice").json()
    a,b=before["reply_tokens"].values()
    post=dict(text="甲题 图片",version=before["version"],ticket=ticket(),reply_to=a)
    assert phone.post(url,json=post).json()["status"]=="accepted"
    assert phone.post(url,json=dict(post,text="乙题 文档",ticket=ticket(),reply_to=b)).json()["status"]=="accepted"
    waiting=phone.jobs.pc_job(jid)["waiting"]
    assert len(waiting)==2
    assert phone.get(url).json()["pending_question_count"]==0
    assert phone.post("/api/jobs/"+jid+"/withdraw",json={"id":waiting[0]["id"]}).json()["text"]=="甲题 图片"
    after=phone.get(url).json()
    assert after["pending_question_count"]==1 and list(after["reply_tokens"].values())==[a]
    assert after["queued_notice_count"]==1
    phone.post(url,json=post)
    assert len(phone.jobs.pc_job(jid)["waiting"])==1
    assert phone.post(url,json=dict(post,ticket=ticket())).json()["status"]=="accepted"
    assert phone.get(url).json()["pending_question_count"]==0


@pytest.mark.parametrize("stop",["cancel","block","launch-failure"])
def test_reply_carried_into_retry_is_included_and_acknowledged_once(phone,monkeypatch,stop):
    from workbench.agents import Command
    from workbench.errors import JobError
    from test_controls import wait_for
    import sys
    prompts=[]
    def build(agent,**kw):
        prompts.append(kw["prompt"])
        log=[dict(type="thread.started",thread_id=CODEX)]
        if len(prompts)==1:
            log.append(dict(type="item.completed",item=dict(type="agent_notice",id="a"*24,text="请核实",
                            questions=[dict(title="哪个版本",options=["初稿","修改稿"])])))
        log.extend([dict(type="item.completed",item=dict(type="agent_message",text="完成")),dict(type="turn.completed")])
        return Command([sys.executable,"-I","-B","-u","-c","print("+repr("\n".join(json.dumps(e) for e in log))+")"] )
    phone.jobs._build=build
    key=phone.post("/api/pc",json=dict(project="Other",agent="codex",text="测试重试",ticket=ticket())).json()["key"]
    url="/api/pc/"+key
    jid=key[4:]
    wait_for(lambda:phone.jobs.pc_job(jid)["state"]=="done")
    first=phone.get(url+"?mode=notice").json()
    marker,token=next(iter(first["reply_tokens"].items()))
    post=dict(text="哪个版本 修改稿",ticket=ticket(),version=first["version"],reply_to=token)
    def fail(*args,**kwargs):
        if stop=="block":
            raise JobError("测试项目占用")
        raise OSError("测试启动失败")
    with monkeypatch.context() as tmp:
        if stop=="cancel":
            tmp.setattr(phone.jobs,"_room_for",lambda j:False)
        elif stop=="block":
            tmp.setattr(phone.jobs.desktop,"check_launch",fail)
        else:
            tmp.setattr(phone.jobs,"_build",fail)
        assert phone.post(url,json=post).json()["status"]==("blocked" if stop=="block" else "accepted")
        if stop=="cancel":
            assert phone.jobs.pc_job(jid)["state"]=="queued"
            phone.jobs.cancel(jid)
    def status():
        data=phone.get(url+"?mode=notice&turn=1").json()
        return data["reply_states"][marker]
    assert status()=="unconfirmed"
    assert not phone.get(url+"?mode=notice").json().get("pending_question_count")
    assert len(prompts)==1
    phone.jobs.retry(jid)
    wait_for(lambda:phone.jobs.pc_job(jid)["state"]=="done")
    assert len(prompts)==2 and prompts[-1].count(post["text"])==1
    assert status()=="replied"
    assert phone.post(url,json=dict(post,ticket=ticket())).status_code==409


def test_withdraw_only_releases_the_part_that_was_removed(job):
    from test_controls import wait_for
    phone,url,jid=job
    path=phone.desk.settings.data_dir/"jobs"/jid/"turn-1.out"
    with path.open("a",encoding="utf8") as f:
        f.write(json.dumps(dict(type="item.completed",item=dict(type="agent_notice",text="选两项",
            id="a"*24,questions=[dict(title=t,options=["甲","乙"]) for t in ("题一","题二")])) )+"\n")
    wait_for(lambda:(phone.jobs.pc_job(jid)["turns"][0].get("notices") or {}).get("notice_count")==1)
    first=phone.get(url+"?mode=notice").json()
    marker,token=next(iter(first["reply_tokens"].items()))
    post=dict(text="题二 乙",version=first["version"],ticket=ticket(),reply_to=token,reply_slots=[1])
    assert phone.post(url,json=post).json()["status"]=="accepted"
    second=phone.get(url+"?mode=notice").json()
    assert second["open_questions"]=={marker:[0]} and second["reply_parts"][marker]=={"1":"queued"}
    last=dict(text="题一 甲",ticket=ticket(),version=second["version"],reply_to=second["reply_tokens"][marker])
    assert phone.post(url,json=last).json()["status"]=="accepted"
    assert not phone.get(url).json()["pending_question_count"]
    queued=phone.jobs.pc_job(jid)["waiting"]
    assert phone.post("/api/jobs/"+jid+"/withdraw",json={"id":queued[0]["id"]}).status_code==200
    page=phone.get(url).json()
    assert page["open_questions"]=={marker:[1]} and page["reply_parts"][marker]=={"0":"queued"}
    assert phone.post(url,json=post).json()["status"]=="accepted"
    assert len(phone.jobs.pc_job(jid)["waiting"])==1


def test_expired_questions_do_not_reappear_after_restart(session):
    t,path=session
    t.consume(event())
    p=live_worker.pending_questions(path,CODEX)[0]
    t.consume({"method":"serverRequest/resolved","params":{"threadId":CODEX,"requestId":"req.4"}})
    assert live_worker.reply_to_question(path,CODEX,p["id"],ticket(),["USB","好"])=="rejected"
    assert not t.writes and not live_worker.pending_questions(path,CODEX)


def test_phone_answer_never_enqueues_a_chat_turn(job,monkeypatch):
    client,url,jid=job
    key="1"*32
    pending=[dict(id=key,questions=[dict(id="x",options=[],question="继续吗")])]
    calls=[]
    monkeypatch.setattr(live_worker,"pending_questions",lambda p,s:pending)
    monkeypatch.setattr(live_worker,"mailbox",lambda folder,j:folder/"question.sqlite")
    monkeypatch.setattr(live_worker,"reply_to_question",lambda *args:calls.append(args) or "answered")
    detail=client.get(url).json()
    assert detail["prompts"]==pending
    groups=client.get("/api/pc").json()["projects"]
    listing=next(r for g in groups for r in g["items"] if r["key"]=="job-"+jid)
    assert listing.get("prompt_count")==1 and "prompts" not in listing and "继续吗" not in str(listing)
    body=dict(version=detail["version"],ticket=ticket(),question=key,answers=["继续"])
    assert client.post(url+"/answer",json=dict(body,version="changed")).status_code==409
    assert client.post(url+"/answer",json=body).json()["status"]=="answered"
    assert client.post(url+"/answer",json=body).json()["status"]=="answered"
    assert len(calls)==1 and calls[0][1:]==(CODEX,key,body["ticket"],["继续"])
    assert not client.jobs.pc_job(jid)["waiting"]
    pending.clear()
    groups=client.get("/api/pc").json()["projects"]
    assert not any(r.get("prompt_count") for g in groups for r in g["items"])
