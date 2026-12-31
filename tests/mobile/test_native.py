"""Contract tests for new full-screen sessions. All registries and messages are isolated."""
from __future__ import annotations
from pathlib import Path
import time

import pytest

from test_project_access import phone, ticket


class FakeRegistry:
    def __init__(self, root):
        self.rows={}
        self.states={}
        self.events=[]
        self.result="submitted"
        self.epoch=0
        self.add("claude","Example",root,"a")
        self.add("gemini","Other",root,"b")
        self.add("kimi","Other",root,"c")
        self.states["b"*32]="busy"
        self.states["c"*32]="version"

    def add(self,agent,project,root,char):
        pid=10000+ord(char)
        uid=char*32
        self.rows[uid]=dict(id=uid,key="SECRET-MUST-NOT-LEAK",pid=pid,born=111122223333,
                  child=pid+2000,child_born=111122224444,agent=agent,supported=char!="c",
                  cli_version="2.1.358" if agent=="claude" else "1.6.6" if agent=="gemini" else "3.0.0",
                  started=time.time()-30,cwd=str(Path(root)/project))
        self.states[uid]="ready"
        return self.rows[uid]

    def list(self):
        return list(self.rows.values())

    def current(self,uid):
        return self.rows.get(uid)

    def check(self,reg):
        return {"state":self.states[reg["id"]],"capacity":96,"epoch":self.epoch}

    def send(self,reg,text,ticket,epoch):
        self.events.append((reg["agent"],reg["id"],text,epoch))
        return self.result


def use(desk):
    f=FakeRegistry(desk.settings.root)
    desk.sessions.native=desk.native.registry=f
    return f


@pytest.fixture
def phone_cli(phone):
    phone.fixture=use(phone.desk)
    return phone


def url(letter="a"):
    return "/api/pc/native-"+letter*32


def message(phone,letter="a",**values):
    return dict(dict(version=phone.get(url(letter)).json().get("input_token","unusable"),
                ticket=ticket(),action="send",text="核对测试"),**values)


def test_native_addresses_window_without_log_and_no_secrets(phone_cli):
    c=phone_cli
    reply=c.get("/api/pc")
    rows=[r for p in reply.json()["projects"] for r in p["items"] if r.get("native")]
    assert len(rows)==3 and not any(r["can_send"] for r in rows)
    assert "SECRET-MUST-NOT-LEAK" not in reply.text and "111122223333" not in reply.text
    data=c.get(url())
    assert "SECRET-MUST-NOT-LEAK" not in data.text and "child_born" not in data.text
    assert data.json()["can_send"] and data.json()["capacity"]==96
    body=message(c)
    for _ in range(2):
        assert c.post(url(),json=body).json()=={"status":"submitted","key":"native-"+"a"*32}
    assert c.fixture.events==[("claude","a"*32,"核对测试",0)]
    assert c.post(url(),json=dict(body,text="different")).status_code==409
    assert not c.opened and not c.built
    assert c.post(url(),json=message(c,action="copy")).status_code==409


def test_native_strict_same_window_and_local_input_wins(phone_cli):
    c=phone_cli
    body=message(c)
    c.fixture.epoch+=1
    assert c.post(url(),json=body).status_code==409
    c.fixture.states['b'*32]="ready"
    assert c.post(url("b"),json=message(c)).status_code==409
    body=message(c)
    c.fixture.rows["a"*32]["child_born"]+=1
    assert c.post(url(),json=body).status_code==409
    body=message(c)
    del c.fixture.rows["a"*32]
    assert c.post(url(),json=body).status_code==404
    assert c.get("/api/pc/native-123").status_code==404
    assert not c.fixture.events


@pytest.mark.parametrize("state",["occupied","draft","wait","busy","unavailable","closed","version"])
def test_native_no_approval_or_unverified_input(phone_cli,state):
    c=phone_cli
    body=message(c)
    c.fixture.states['a'*32]=state
    q=c.get(url()).json()
    assert not q["can_send"] and "input_token" not in q
    assert c.post(url(),json=body).status_code==409
    assert not c.fixture.events


@pytest.mark.parametrize("state",["draft","unknown","duplicate"])
def test_uncertain_receipt_never_replays(phone_cli,state):
    c=phone_cli
    c.fixture.result=state
    body=message(c)
    for _ in range(2):
        r=c.post(url(),json=body)
        assert r.json()["status"]==("draft" if state=="draft" else "unknown")
    assert len(c.fixture.events)==1


def test_no_untyped_inputs_and_no_session_metadata_chosen_by_phone(phone_cli):
    c=phone_cli
    for v in ["first\nsecond","\x1b[3~hi","x\ty","a"*620,"/exit","\u2028x","YES","确认","!dir","a\u200fb"]:
        assert c.post(url(),json=message(c,text=v)).status_code==409
    for v in ['pid','child','id','port','key','cwd','agent','epoch']:
        assert c.post(url(),json=message(c,**{v:1243})).status_code==422
    for code in ["occupied","invalid","too_long","busy","changed"]:
        c.fixture.result=code
        assert c.post(url(),json=message(c)).status_code==409
    assert len(c.fixture.events)==5
    c.cookies.clear()
    assert c.get(url()).status_code==401


def test_native_history_is_the_same_claude_window(phone_cli):
    c=phone_cli
    row=c.fixture.rows["a"*32]
    row["cwd"]=c.records[0]["cwd"]
    c.records[0]["pid"]=row["child"]
    c.src._cached=None
    data=c.get(url()).json()
    assert data["history_matched"] and data["model"]=="claude-opus-5-6"
    assert any(i["text"]=="progress" for i in data["items"])
    rows=[i for b in c.get("/api/pc").json()["projects"] for i in b["items"]]
    assert sum(i["agent"]=="claude" for i in rows)==1
    c.records[0]["pid"]+=1
    c.src._cached=None
    assert not c.get(url()).json()["history_matched"]


def test_native_prevents_second_writer_before_first_turn(phone_cli):
    from workbench.errors import JobError
    with pytest.raises(JobError,match="同一项目"):
        phone_cli.desk.sessions.check_launch({"project":"Other"})


def test_same_session_new_window_is_not_an_alias(phone_cli):
    c=phone_cli
    before=message(c)
    c.fixture.add("claude","Example",c.desk.settings.root,"d")
    assert c.post(url('d'),json=before).status_code==409
    assert not c.fixture.events


def test_pasted_answer_needs_confirmation_instead_of_offering_another_send(phone_cli):
    import json
    from test_question_state import ask
    from workbench.sessions import Proc
    c=phone_cli
    c.fixture.result="draft"
    reg=c.fixture.add("codex","Other",c.desk.settings.root,"d")
    c.src._procs=lambda:[Proc(reg["child"],"codex",reg["cwd"],[],reg["started"])]
    c.src._cached=None
    sid="00000000-0000-4000-8000-000000000013"
    log=c.src._home/".codex/sessions/2026/12/31"/("rollout-example-"+sid+".jsonl")
    log.parent.mkdir(parents=True)
    records=[{"type":"session_meta","payload":{"id":sid,"source":"cli","cwd":reg["cwd"]}},
             ask("abc","长问题\n"+"说明"*50),{"type":"event_msg","payload":{"type":"task_complete"}}]
    records[1]["payload"]["thread_id"]=sid
    log.write_text("".join(json.dumps(r)+"\n" for r in records),encoding="utf8")
    page=c.get(url("d")).json()
    key,token=next(iter(page["reply_tokens"].items()))
    body=message(c,"d",text="第1题 甲",reply_to=token)
    assert c.post(url("d"),json=body).json()["status"]=="draft"
    assert c.post(url("d"),json=dict(body,ticket=ticket())).status_code==409
    assert len(c.fixture.events)==1
    page=c.get(url("d")).json()
    assert page["reply_states"][key]=="draft" and page["unconfirmed_notice_count"]==1
    assert not page["answered_notice_count"] and not page["pending_question_count"]


def test_codex_first_reply_adds_history_to_same_card(phone_cli):
    import json
    from workbench.sessions import Proc
    c=phone_cli
    reg=c.fixture.add("codex","Other",c.desk.settings.root,"d")
    c.src._procs=lambda:[Proc(reg["child"],"codex",reg["cwd"],[],reg["started"])]
    c.src._cached=None
    initial=c.get(url("d")).json()
    assert initial["can_send"] and not initial["history_matched"] and initial["items"]==[]
    sid="00000000-0000-4000-8000-000000000013"
    log=c.src._home/".codex/sessions/2026/12/31"/("rollout-example-"+sid+".jsonl")
    log.parent.mkdir(parents=True)
    records=[
        {"type":"session_meta","payload":{"id":sid,"source":"cli","cwd":reg["cwd"]}},
        {"type":"turn_context","payload":{"model":"gpt-6.3-astra"}},
        {"type":"response_item","payload":{"type":"message","role":"assistant",
            "content":[{"type":"output_text","text":"first reply"}]}},
        {"type":"event_msg","payload":{"type":"task_complete"}}
    ]
    log.write_text("".join(json.dumps(r)+"\n" for r in records),encoding="utf8")
    c.src._cached=None
    after=c.get(url("d")).json()
    assert after["history_matched"] and after["version"]==initial["version"]
    assert after["key"]==initial["key"] and after["model"]=="gpt-6.3-astra"
    assert any(i["text"]=="first reply" for i in after["items"])
    cards=[r for group in c.get("/api/pc").json()["projects"] for r in group["items"] if r["agent"]=="codex"]
    assert len(cards)==1 and cards[0]["key"]==initial["key"] and not cards[0]["can_copy"]
