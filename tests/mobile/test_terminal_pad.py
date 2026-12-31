"""Bound to authenticated sessions, never to an address or process provided by the phone."""
import pytest
import json
import time
from test_controls import running_thread
from test_project_access import CODEX
from workbench.sessions import Proc
from test_project_access import SID, phone, ticket
from test_native import use
from workbench import terminal_pad as pad


def simulate(target,events):
    def run(peer,request=None):
        assert peer["agent"]==target["agent"] and peer["child"]==target["child"]
        if request is None:
            return dict(rows=[" Codex"," 1 question"," shift+← to answer"],cursor=[1,2],columns=80,
                        signature="a"*64,pending=False)
        events.append(request)
        return dict(status="typed" if request["key"]=="type" else "pressed")
    return run


@pytest.mark.parametrize("agent",["codex","claude","kimi","gemini"])
def test_all_four_control_the_exact_original_terminal_once(phone,agent,monkeypatch):
    reg=use(phone.desk)
    peer=reg.add(agent,"Other",phone.desk.settings.root,"d")
    url="/api/pc/native-"+peer["id"]
    reg.states[peer["id"]]="busy"
    seen=[]
    monkeypatch.setattr(pad,"operate",simulate(peer,seen))
    data=phone.get(url).json()
    assert data["can_terminal"] and not data["can_send"]
    frame=phone.get(url+"/screen").json()
    assert "question" in " ".join(frame["rows"])
    assert frame["question"] is (agent=="codex") and not frame["answering"]
    assert "child" not in str(frame) and "SECRET" not in str(frame) and frame["version"]==data["version"]
    msg=dict(ticket=ticket(),version=data["version"],frame=frame["frame"],key="shift_left")
    assert phone.post(url+"/key",json=msg).json()["status"]=="pressed"
    assert phone.post(url+"/key",json=msg).json()["status"]=="pressed" and len(seen)==1
    assert seen[0]["key"]=="shift_left"
    assert phone.post(url+"/key",json=dict(msg,ticket=ticket())).status_code==409
    msg["frame"]=phone.get(url+"/screen").json()["frame"]
    assert phone.post(url+"/key",json=dict(msg,ticket=ticket(),key="type",text="核对×和○")).json()["status"]=="typed"
    assert len(seen)==2 and seen[1]["text"]=="核对×和○"
    assert not phone.built and not reg.events and not phone.opened
    phone.cookies.clear()
    assert phone.get(url+"/screen").status_code==401
    assert phone.post(url+"/key",json=msg).status_code==401


def test_codex_open_question_and_closed_or_quoted_question_are_distinct(phone,monkeypatch):
    reg=use(phone.desk)
    peer=reg.add("codex","Other",phone.desk.settings.root,"d")
    url="/api/pc/native-"+peer["id"]+"/screen"
    rows=["Queued follow-up inputs","? 1 question","shift+← to answer","› Ask Codex to do anything"]
    monkeypatch.setattr(pad,"operate",lambda p:dict(rows=rows,cursor=[1,3],columns=80,signature="a"*64))
    def status():
        frame=phone.get(url).json()
        return frame["question"],frame["answering"]
    assert status()==(True,False)
    rows.extend(["Question 1/1 (1 unanswered)","Which connection?","› 1. Wi-Fi","  2. USB",
                 "tab to add notes | enter to submit answer | esc to interrupt"])
    assert status()==(False,True)
    rows[:] = ["• Queued follow-up inputs", "Which connection?", "  › 1. Wi-Fi", "    2. USB",
               "  enter submit   ctrl+] skip   shift+→ main prompt"]
    assert status() == (False, True)
    frame = phone.get(url).json()
    assert frame["answer_ready"] and frame["can_return_to_prompt"]
    rows[:] = ["Queued follow-up inputs", "enter submit", "› Ask Codex to do anything"]
    assert status() == (False, False)
    rows[:]=["Questions 1/1 answered","  answer: USB","• You answered 1 question","› Ask Codex to do anything"]
    assert status()==(False,False)
    rows[:]=["We have 1 question about the report.","› Ask Codex to do anything"]
    assert status()==(False,False)
    rows[:]=["Queued follow-up inputs","? 2 questions","shift+left to answer","› "]+[""]*28
    assert status()==(True,False)
    rows[:]=["Enter your password",""]+[""]*28
    assert phone.get(url).status_code==409


def test_keyboard_rejects_cross_target_raw_input_expired_or_closed_window(phone,monkeypatch):
    reg=use(phone.desk)
    peer=reg.rows["a"*32]
    url="/api/pc/native-"+peer["id"]
    events=[]
    monkeypatch.setattr(pad,"operate",simulate(peer,events))
    frame=phone.get(url+"/screen").json()
    body=dict(ticket=ticket(),version=frame["version"],frame=frame["frame"],key="enter")
    for edit in [dict(pid=1234),dict(key="shell"),dict(text="yes"),dict(key="type",text="u\nx"),
          dict(key="type",text="\x1b[A"),dict(key="type",text="\u202ex"),dict(frame="0"*64),dict(version="x")]:
        assert phone.post(url+"/key",json=dict(body,**edit)).status_code in (409,422)
    b="/api/pc/native-"+"b"*32
    assert phone.post(b+"/key",json=dict(body,version=phone.get(b).json()["version"])).status_code==409
    reg.rows.clear()
    assert phone.post(url+"/key",json=body).status_code==404
    assert not events


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_send_queued_requires_both_verified_claude_and_native_shortcut(phone,agent,monkeypatch):
    reg = use(phone.desk)
    peer = reg.add(agent, "Other", phone.desk.settings.root, "d")
    reg.states[peer["id"]] = "busy"
    url = "/api/pc/native-" + peer["id"]
    seen = []
    stub = simulate(peer,seen)
    state = {}
    def run(peer,request=None):
        if request:
            return stub(peer,request)
        return dict(stub(peer),**state)
    monkeypatch.setattr(pad,"operate",run)
    for proof in (None, "private-queued-proof"):
        state["queued"] = proof
        frame = phone.get(url+"/screen").json()
        allowed = agent=="claude" and bool(proof)
        assert frame["can_send_queued"] is allowed and "private-queued-proof" not in str(frame)
        data=dict(ticket=ticket(),version=frame["version"],frame=frame["frame"],key="claude_send_now")
        if allowed:
            for _ in range(2):
                assert phone.post(url+"/key",json=data).json()["status"]=="pressed"
            assert len(seen)==1 and seen[0]["key"]=="claude_send_now" and seen[0]["queued"]==proof
        else:
            assert phone.post(url+"/key",json=data).status_code==409 and not seen


def test_paused_frame_has_clear_expiry_and_cannot_write(phone,monkeypatch):
    peer = use(phone.desk).rows["a"*32]
    url = "/api/pc/native-" + peer["id"]
    presses = []
    monkeypatch.setattr(pad, "operate", simulate(peer, presses))
    frame = phone.get(url + "/screen").json()
    token = frame["frame"]
    frames = phone.desk.pad.frames
    frames[token] = (0, *frames[token][1:])
    request = dict(ticket=ticket(), version=frame["version"], frame=token, key="type", text="保留")
    expired = phone.post(url + "/key", json=request)
    assert expired.status_code == 409 and "过期" in expired.json()["detail"]
    assert token not in frames and not presses
    fresh = phone.get(url + "/screen").json()
    accepted = phone.post(url + "/key", json=dict(request, ticket=ticket(), frame=fresh["frame"]))
    assert accepted.status_code == 200 and len(presses) == 1


def test_existing_claude_manual_terminal_is_available_even_when_no_chat_channel(phone,monkeypatch):
    phone.records[0]["pid"]=999001
    phone.src._cached=None
    url="/api/pc/"+SID
    peer=dict(agent="claude",child=999001,child_born=867999,registered=False,cwd=phone.records[0]["cwd"])
    monkeypatch.setattr(pad,"desktop_peer",lambda row,root:peer if row.get("pid")==999001 else None)
    events=[]
    monkeypatch.setattr(pad,"operate",simulate(peer,events))
    info=phone.get(url).json()
    assert info["can_terminal"] and not info["can_send"] and info["can_close"]
    frame=phone.get(url+"/screen").json()
    body=dict(ticket=ticket(),key="down",version=info["version"],frame=frame["frame"])
    assert phone.post(url+"/key",json=body).json()["status"]=="pressed"
    phone.records[0]["pid"]=999002
    phone.src._cached=None
    assert phone.post(url+"/key",json=dict(body,ticket=ticket())).status_code in (404,409)
    assert not phone.get(url).json().get("can_terminal")
    assert len(events)==1


def test_loaded_codex_keeps_its_console_when_the_server_waits_for_an_answer(phone,tmp_path):
    base,url=running_thread(phone,tmp_path)
    base["status"]["activeFlags"]=["waitingOnUserInput"]
    from pathlib import Path
    path=Path(base["path"]).parent/"2026/12/31"/("rollout-"+CODEX+".jsonl")
    path.parent.mkdir(parents=True)
    base["path"]=str(path)
    path.write_text(json.dumps({"type":"session_meta","payload":{"id":CODEX,"source":"vscode",
            "originator":"codex-tui","cwd":base["cwd"]}})+"\n","utf8")
    started=time.time()-5
    proc=Proc(902341,"codex",base["cwd"],[],started)
    [session]=phone.src._codex([proc])
    assert session["status"]=="needs you" and session.get("pid")==proc.pid and session["id"]==CODEX
    other=Proc(914242,"codex",base["cwd"],[],started)
    rows=phone.src._codex([proc,other])
    assert not next(s for s in rows if s["id"]==CODEX).get("pid")
    assert {s["pid"] for s in rows if s.get("pid")}=={proc.pid,other.pid}


def test_open_native_is_explicit_single_target_no_command_string(phone,monkeypatch):
    reg=use(phone.desk)
    reg.rows.clear()
    reg.available=lambda:["codex","claude"]
    calls=[]
    def launch(folder,agent):
        calls.append((folder,agent))
        return reg.add(agent,"Other",phone.desk.settings.root,"d")
    reg.launch=launch
    url="/api/pc/open-terminal"
    body={"project":"Other","agent":"codex","ticket":ticket()}
    assert set(phone.get("/api/pc").json()["interactive"])=={"codex","claude"}
    assert phone.post(url,json=dict(body,text="/login")).status_code==422
    assert phone.post(url,json=dict(body,project="..")).status_code in (400,409)
    assert phone.post(url,json=dict(body,project="Example")).status_code in (400,409)
    one=phone.post(url,json=body)
    assert one.json()=={"status":"accepted","key":"native-"+"d"*32}
    assert phone.post(url,json=body).json()==one.json()
    assert calls==[(phone.desk.settings.root/"Other","codex")]
    assert not phone.built and not phone.opened
