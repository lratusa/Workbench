"""Authenticated phone forms on disjoint receipts, with no real user sessions."""
import json
from pathlib import Path

from test_project_access import phone, ticket, CODEX
from test_controls import running_thread, TURN
from test_question_state import ask, answer, reply, notice
from workbench import codex_live


def append(row,event):
    event["payload"]["thread_id"]=CODEX
    with Path(row["path"]).open("a",encoding="utf8") as out:
        out.write(json.dumps(event)+"\n")


def first_request(phone,tmp_path,monkeypatch,key="aa"):
    row,url=running_thread(phone,tmp_path)
    accepted=[]
    def proxy(sid,cwd,**kw):
        assert sid==CODEX
        if not kw:
            return TURN
        accepted.append(kw)
        return "steered"
    monkeypatch.setattr(codex_live,"live_turn",proxy)
    append(row,ask(key))
    data=phone.get(url+"?mode=notice").json()
    marker=data["items"][0]["id"]
    body={"ticket":ticket(),"text":"选一个？ 只给对话看的答案","version":data["version"],
          "action":"steer","turn_token":data["turn_token"],"reply_to":data["reply_tokens"][marker]}
    return row,url,accepted,marker,body


def test_direct_form_is_idempotent_persists_and_does_not_revive_old_question(phone,tmp_path,monkeypatch):
    row,url,accepted,marker,body=first_request(phone,tmp_path,monkeypatch)
    phone.desk.queue_codex=lambda *_: (_ for _ in ()).throw(AssertionError("never auto-queue"))
    assert phone.post(url,json=dict(body,reply_to="0"*32)).status_code==409
    assert phone.post(url,json=dict(body,text="别的问题")).status_code==409
    for _ in range(2):
        assert phone.post(url,json=body).json()["status"]=="steered"
    assert len(accepted)==1 and accepted[0]["text"]==body["text"]
    assert phone.post(url,json=dict(body,ticket=ticket())).status_code==409
    assert len(accepted)==1
    phone.desk.activity.traces.clear()
    data=phone.get(url+"?mode=notice").json()
    assert data["items"][0]["question_state"]=="replied" and data["reply_states"][marker]=="replied"
    assert data["answered_notice_count"]==1 and data["pending_question_count"]==0 and not data["open_questions"]
    assert not data.get("last_notice") and not data["reply_tokens"]
    index=phone.get("/api/pc").json()
    summary=next(s for p in index["projects"] for s in p["items"] if s["key"]==url.rsplit("/",1)[1])
    assert not summary.get("last_notice") and summary["pending_question_count"]==0 and summary["answered_notice_count"]==1
    assert body["text"].encode() not in phone.desk.receipts.file.read_bytes()
    append(row,reply(answer("aa")))
    append(row,ask("bb"))
    data=phone.get(url+"?mode=notice").json()
    assert [item["question_state"] for item in data["items"]]==["answered","open"]
    assert data["pending_question_count"]==1 and data["answered_notice_count"]==1
    assert data["last_notice"]["id"]!=marker


def test_queue_is_not_a_confirmed_answer_and_failed_delivery_can_retry(phone,tmp_path,monkeypatch):
    row,url,accepted,marker,body=first_request(phone,tmp_path,monkeypatch)
    result=iter(("rejected","queued"))
    phone.desk.queue_codex=lambda *_:next(result)
    queue=dict(body,action="send",turn_token=None)
    assert phone.post(url,json=queue).json()["status"]=="rejected"
    assert phone.get(url).json()["pending_question_count"]==1
    assert phone.post(url,json=dict(queue,ticket=ticket())).json()["status"]=="queued"
    data=phone.get(url).json()
    assert data["items"][0]["question_state"]=="queued"
    assert not data["answered_notice_count"] and data["queued_notice_count"]==1
    assert not data["pending_question_count"] and not data.get("last_notice")
    assert phone.post(url,json=dict(queue,ticket=ticket())).status_code==409
    assert not accepted


def test_changed_slots_and_external_answers_invalidate_prepared_reply(phone,tmp_path,monkeypatch):
    row,url,accepted,marker,body=first_request(phone,tmp_path,monkeypatch)
    append(row,reply(answer("aa")))
    assert phone.post(url,json=body).status_code==409
    append(row,notice("multi","",questions=[{"title":"第一题"},{"title":"第二题"}]))
    page=phone.get(url).json()
    old=next(iter(page["reply_tokens"].values()))
    append(row,reply(answer("multi",0,"第一题")))
    changed=phone.get(url).json()
    new=next(iter(changed["reply_tokens"].values()))
    assert changed["last_notice"]["text"]=="第二题"
    assert page["last_notice"]["text"].startswith("第一题")
    assert new!=old
    assert phone.post(url,json=dict(body,reply_to=old,text="第一题 回答\n第二题 回答")).status_code==409
    assert not accepted
    assert phone.post(url,json=dict(body,reply_to=new,text="第二题 回答")).json()["status"]=="steered"
    assert [m["text"] for m in accepted]==["第二题 回答"]


def test_phone_sends_some_slots_then_accepts_only_the_remaining_ones(phone,tmp_path,monkeypatch):
    row,url,sent,_,body=first_request(phone,tmp_path,monkeypatch)
    append(row,reply(answer("aa")))
    append(row,notice("multi","",questions=[{"title":q} for q in ("文件类型","语言","月份")]))
    before=phone.get(url+"?mode=notice").json()
    marker,token=next(iter(before["reply_tokens"].items()))
    post=dict(body,reply_to=token,text="文件类型 PDF\n月份 四月",reply_slots=[0,2])
    for invalid in ([1],[2,0],[0,0],[0,4],[],[True]):
        assert phone.post(url,json=dict(post,reply_slots=invalid)).status_code in (409,422)
    assert not sent
    for _ in range(2):
        assert phone.post(url,json=post).json()["status"]=="steered"
    assert len(sent)==1 and sent[0]["text"]==post["text"]
    phone.desk.activity.traces.clear()
    page=phone.get(url+"?mode=notice").json()
    assert page["pending_question_count"]==1 and page["open_questions"]=={marker:[1]}
    assert page["last_notice"]["text"]=="语言" and page["question_titles"][marker]=="语言"
    assert page["items"][-1]["question_state"]=="partial"
    assert page["reply_parts"][marker]=={"0":"replied","2":"replied"}
    assert marker not in page["reply_states"]
    fresh=page["reply_tokens"][marker]
    assert fresh!=token
    assert phone.post(url,json=dict(post,ticket=ticket())).status_code==409
    assert phone.post(url,json=dict(post,ticket=ticket(),reply_to=fresh)).status_code==409
    tail=dict(body,ticket=ticket(),text="语言 中文",reply_to=fresh)
    assert phone.post(url,json=tail).json()["status"]=="steered"
    assert len(sent)==2
    after=phone.get(url).json()
    assert after["reply_states"][marker]=="replied" and not after["open_questions"]
    assert after["pending_question_count"]==0 and not after.get("last_notice")
    assert "四月".encode() not in phone.desk.receipts.file.read_bytes()


def test_partial_send_and_external_answer_do_not_reopen_a_closed_question(phone,tmp_path,monkeypatch):
    row,url,sent,_,body=first_request(phone,tmp_path,monkeypatch)
    append(row,reply(answer("aa")))
    append(row,notice("duo","",questions=[{"title":"同名"},{"title":"同名"}]))
    marker,token=next(iter(phone.get(url).json()["reply_tokens"].items()))
    post=dict(body,reply_to=token,reply_slots=[1],text="同名 乙")
    assert phone.post(url,json=post).json()["status"]=="steered"
    assert phone.get(url).json()["open_questions"]=={marker:[0]}
    append(row,reply(answer("duo",0,"同名")))
    after=phone.get(url).json()
    assert not after["open_questions"] and not after["reply_tokens"]
    assert len(sent)==1


def test_upgrade_keeps_legacy_group_and_ticket_and_rejects_untagged_slots(phone,tmp_path,monkeypatch):
    import sqlite3
    from contextlib import closing
    from workbench.desk import Send,digest
    from workbench.question_state import QuestionBook
    _,url,sent,marker,body=first_request(phone,tmp_path,monkeypatch)
    invalid={k:v for k,v in body.items() if k!="reply_to"}
    assert phone.post(url,json=dict(invalid,reply_slots=[0])).status_code==409
    trace=next(iter(phone.desk.activity.traces.values()))
    receipts=phone.desk.receipts
    legacy=digest([url.rsplit("/",1)[1],Send(**body).model_dump(exclude={"reply_slots"})])
    with closing(sqlite3.connect(receipts.file)) as db,db:
        db.execute("DROP TABLE question_parts")
        db.execute("INSERT INTO receipts VALUES (?,?,?,0,'old')",
                   (body["ticket"],legacy,json.dumps(dict(status="steered"))))
        db.execute("INSERT INTO question_replies VALUES (?,?,?)",
                   (trace.scope,trace.question_groups[marker][0],body["ticket"]))
    QuestionBook(receipts)
    assert phone.post(url,json=body).json()["status"]=="steered"
    assert phone.post(url,json=dict(body,ticket=ticket())).status_code==409
    assert phone.get(url).json()["reply_states"]=={marker:"replied"}
    assert not sent


def test_concurrent_tabs_cannot_consume_different_slots_of_the_same_revision(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    from workbench.desk import Receipts
    from workbench.question_state import QuestionBook
    books=[QuestionBook(Receipts(tmp_path)) for _ in range(2)]
    gate=Barrier(2)
    def submit(index):
        gate.wait(timeout=5)
        try:
            books[index].claim("scope","group",ticket(),[0,1],[0,1],[index])
            return 200
        except HTTPException as exc:
            return exc.status_code
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit,range(2)))==[200,409]


def test_queued_turn_is_not_marked_delivered_before_process_launch():
    from workbench.jobs import Jobs
    turn=dict(started=123,reply_tickets=["a","b"])
    job=dict(state="running",turns=[turn],pid=None)
    assert Jobs._reply_delivery(job)=={"a":"queued","b":"queued"}
    job["pid"]=12
    assert Jobs._reply_delivery(job)=={"a":"replied","b":"replied"}
    for status in ("cancelled","redirected","failed"):
        turn["outcome"]=status
        assert Jobs._reply_delivery(job)=={"a":"unconfirmed","b":"unconfirmed"}
    turn["outcome"]="done"
    job["turns"].append({})
    assert Jobs._reply_delivery(job)=={"a":"replied","b":"replied"}


def test_unknown_legacy_managed_turn_never_implies_a_queue_that_no_longer_exists(tmp_path):
    import sqlite3
    from contextlib import closing
    from workbench.desk import Receipts
    from workbench.jobs import Jobs
    from workbench.question_state import QuestionBook
    receipts=Receipts(tmp_path)
    book=QuestionBook(receipts)
    with closing(sqlite3.connect(receipts.file)) as db,db:
        db.execute("INSERT INTO receipts VALUES ('old-ticket','old',?,0,'old')",(json.dumps({"status":"accepted"}),))
        db.execute("INSERT INTO question_replies VALUES ('scope','ref','old-ticket')")
    job=dict(state="done",turns=[dict(outcome="done")],waiting=[dict(ticket="old-ticket")])
    assert book.states("scope",Jobs._reply_delivery(job))["ref"][-1]=="queued"
    job["waiting"].clear()
    assert book.states("scope",Jobs._reply_delivery(job))["ref"][-1]=="unconfirmed"


def test_two_submissions_during_dispatch_only_forward_once(phone,tmp_path,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    _,url,accepted,_,body=first_request(phone,tmp_path,monkeypatch)
    ready,release=Event(),Event()
    def dispatch(sid,cwd,**kw):
        if not kw:
            return TURN
        accepted.append(kw)
        ready.set()
        assert release.wait(12)
        return "steered"
    monkeypatch.setattr(codex_live,"live_turn",dispatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(phone.post,url,json=body)
        try:
            assert ready.wait(6)
            second=pool.submit(phone.post,url,json=dict(body,ticket=ticket()))
            assert second.result(6).status_code==409
        finally:
            release.set()
        assert first.result(6).json()["status"]=="steered"
    assert len(accepted)==1
    assert phone.get(url).json()["pending_question_count"]==0


def test_ambiguous_receipt_is_neither_success_nor_a_second_send(phone,tmp_path,monkeypatch):
    row,url,accepted,marker,body=first_request(phone,tmp_path,monkeypatch)
    phone.desk.queue_codex=lambda *_:"unknown"
    queue=dict(body,action="send",turn_token=None)
    assert phone.post(url,json=queue).json()["status"]=="unknown"
    data=phone.get(url).json()
    assert data["items"][0]["question_state"]=="unconfirmed"
    assert not data["answered_notice_count"]
    assert phone.post(url,json=dict(body,ticket=ticket())).status_code==409
    assert not accepted
