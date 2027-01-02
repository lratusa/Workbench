"""agy asks before some actions. On the phone that question must arrive, wait and be answered. No model is contacted."""
import json
import queue
import re
from pathlib import Path
import sys
import time

import pytest
from fastapi.testclient import TestClient

from test_controls import wait_for
from test_project_access import phone, ticket
from workbench import acp_worker, agents, live_worker
from workbench.service import build as create_service

SID = "5d1c0a52-7e11-4c0e-9a55-3f0000000001"

# What the installed agy 1.6.7 sends over "agy acp", reduced to the fields that matter.
FAKE = r'''
import json,os,sys,time
log=open(os.environ["FAKE_LOG"],"a",encoding="utf-8",buffering=1)
log.write(json.dumps({"argv":sys.argv[1:],"cwd":os.getcwd()})+"\n")
def send(**o): sys.stdout.write(json.dumps(dict(jsonrpc="2.0",**o),ensure_ascii=False)+"\n"); sys.stdout.flush()
def read():
    line=sys.stdin.readline()
    if not line: sys.exit(0)
    e=json.loads(line); log.write(json.dumps({"got":e},ensure_ascii=False)+"\n"); return e
SID="5d1c0a52-7e11-4c0e-9a55-3f0000000001"
def update(**u): send(method="session/update",params={"sessionId":SID,"update":u})
def say(text): update(sessionUpdate="agent_message_chunk",content={"type":"text","text":text},messageId="m")
n=0
def ask(name,raw,title,options=None,sid=SID):
    global n; n+=1
    call=dict(toolCallId="call_"+str(n),name=name,title=title,rawInput=raw,kind="execute" if name=="run_command" else "edit")
    update(sessionUpdate="tool_call",status="in_progress",**call)
    send(method="session/request_permission",id=str(n),params={"sessionId":sid,"toolCall":dict(call,status="pending"),
         "options":options or [{"optionId":"allow","name":"Allow","kind":"allow_once"},{"optionId":"deny","name":"Deny","kind":"reject_once"}]})
    while True:
        e=read()
        if e.get("id")==str(n) and "method" not in e:
            if "error" in e: return "error"
            o=e["result"]["outcome"]; return o.get("optionId") or o["outcome"]
def turn(text):
    if "SAFE" in text: say("inside:"+ask("run_command",{"CommandLine":"dir","BypassSandbox":False},"dir"))
    if "NOFLAG" in text: say("noflag:"+ask("run_command",{"CommandLine":"dir /b"},"dir /b"))
    if "FILE" in text: say("file:"+ask("write_file",{"Path":"C:/elsewhere/a.txt","BypassSandbox":False},"Write a.txt"))
    if "ALWAYS" in text:
        say("always:"+ask("run_command",{"CommandLine":"x","BypassSandbox":True},"x",[{"optionId":"forever","name":"Always allow","kind":"allow_always"},{"optionId":"deny","name":"Deny","kind":"reject_once"}]))
    if "OTHERSESSION" in text: say("foreign:"+ask("run_command",{"CommandLine":"y","BypassSandbox":False},"y",sid="00000000-0000-4000-8000-000000000000"))
    if "HUGE" in text: say("huge:"+ask("run_command",{"CommandLine":"z"*70000,"BypassSandbox":True},"z"))
    if "ASK" in text:
        got=ask("run_command",{"CommandLine":"python helper.py \u202eopen --token=abcdefghijklmnop1234567890","BypassSandbox":True,"toolSummary":"Open the page"},"python helper.py")
        if "QUIETLY" in text: ask("run_command",{"CommandLine":"second"},"second"); return "end_turn"
        if got!="allow": return "end_turn"   # the real one stops here without a word
        say("opened")
    if "ODD" in text:
        send(method="elicitation/create",id="odd",params={}); say("odd:"+str("error" in read()))
    if "DIE" in text: sys.exit(3)
    if "LIMIT" in text: say("half"); return "max_tokens"
    if "NOISE" in text: sys.stdout.write("a stray line\n"); sys.stdout.flush(); say("fine")
    if "HELLO" in text: say("hello")
    return "end_turn"
while True:
    e=read(); m=e.get("method"); p=e.get("params") or {}
    if m=="initialize": send(id=e["id"],result={"protocolVersion":1,"agentCapabilities":{}})
    elif m=="session/new": send(id=e["id"],result={"sessionId":SID})
    elif m=="session/resume":
        if p["sessionId"]==SID: send(id=e["id"],result={"sessionId":SID})
        else: send(id=e["id"],error={"code":-32603,"message":"Failed to read session"})
    elif m in("session/set_model","session/set_mode"): send(id=e["id"],result={})
    elif m=="session/prompt":
        stop=turn(p["prompt"][0]["text"]); send(id=e["id"],result={"stopReason":stop})
'''


@pytest.fixture
def agy(phone, tmp_path, monkeypatch):
    script, log = tmp_path/"fake_agy.py", tmp_path/"agy.log"
    script.write_text(FAKE, "utf8")
    real = agents._program
    monkeypatch.setattr(agents, "_program", lambda a: [sys.executable, str(script)] if a == "gemini" else real(a))
    env = agents.child_env
    monkeypatch.setattr(agents, "child_env", lambda: {**env(), "FAKE_LOG": str(log), "PYTHONIOENCODING": "utf-8"})
    phone.jobs._build = live_worker.mobile_command
    phone.desk.available = lambda: ["claude", "codex", "gemini"]
    phone.told = []
    phone.jobs._tell = lambda job, unread: phone.told.append(job)

    def start(text, project="Other"):
        key = phone.post("/api/pc", json=dict(text=text, agent="gemini", ticket=ticket(), project=project, attachments=[])).json()["key"]
        phone.url, phone.jid = "/api/pc/"+key, key[4:]
        return phone.url
    phone.start = start
    phone.page = lambda: phone.get(phone.url).json()
    phone.job = lambda: phone.jobs.pc_job(phone.jid)
    phone.seen = lambda: [json.loads(x) for x in log.read_text("utf8").splitlines()]
    phone.ended = lambda: wait_for(lambda: phone.job()["state"] in ("done", "failed"), 20)

    def answer(value, **change):
        page = phone.page()
        body = dict(version=page["version"], ticket=ticket(), question=page["prompts"][0]["id"], answers=[value])
        return phone.post(phone.url+"/answer", json={**body, **change})
    phone.answer = answer
    yield phone
    if getattr(phone, "jid", None) and phone.job()["state"] == "running":
        phone.jobs.cancel(phone.jid)
        wait_for(lambda: phone.job()["state"] != "running", 15)


def test_a_permission_request_waits_on_the_phone_and_runs_once_allowed(agy):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    page = agy.page()
    [question] = page["prompts"][0]["questions"]
    assert page["status"] == "running" and question["kind"] == "permission" and not question["isOther"]
    assert [o["label"] for o in question["options"]] == ["Allow", "Deny"]
    act = question["action"]
    assert act["tool"] == "run_command" and act["outside"] is True
    assert act["text"].startswith("python helper.py") and "\\u202e" in act["text"] and "\u202e" not in act["text"]
    assert "abcdefghijklmnop" not in json.dumps(page) and act["masked"] is True
    time.sleep(.5)
    assert agy.job()["state"] == "running" and not any("result" in r.get("got", {}) for r in agy.seen())
    assert agy.answer("Maybe").json()["status"] == "rejected"
    assert agy.answer("Allow").json()["status"] == "answered"
    agy.ended()
    turn = agy.job()["turns"][-1]
    assert agy.job()["state"] == "done" and turn["answer"] == "opened" and turn["requested_model"] == "gemini-4-neon-high"
    replies = [r["got"]["result"] for r in agy.seen() if "result" in r.get("got", {})]
    assert replies == [{"outcome": {"outcome": "selected", "optionId": "allow"}}]


def test_an_answer_counts_once_and_only_for_its_own_request(agy):
    agy.start("FILE then ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    page = agy.page()
    body = dict(version=page["version"], ticket=ticket(), question=page["prompts"][0]["id"], answers=["Allow"])
    assert agy.post(agy.url+"/answer", json=dict(body, version="old")).status_code == 409
    assert agy.post(agy.url+"/answer", json=body).json()["status"] == "answered"
    wait_for(lambda: (agy.page().get("prompts") or [body])[0].get("id") not in (None, body["question"]), 10)
    assert agy.post(agy.url+"/answer", json=body).json()["status"] == "answered"                         # the same tap, replayed
    assert agy.post(agy.url+"/answer", json=dict(body, ticket=ticket())).json()["status"] == "rejected"  # a late one
    assert agy.page()["prompts"][0]["id"] != body["question"] and agy.job()["state"] == "running"
    assert agy.answer("Deny").json()["status"] == "answered"
    agy.ended()
    answer = agy.job()["turns"][-1]["answer"]
    assert answer.startswith("file:allow") and "拒绝" in answer   # earlier words alone would hide that it stopped here


def test_denying_stops_the_action_and_says_so(agy):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    assert agy.answer("Deny").json()["status"] == "answered"
    agy.ended()
    turn = agy.job()["turns"][-1]
    assert agy.job()["state"] == "done" and "拒绝" in turn["answer"] and "opened" not in turn["answer"]
    assert agy.jobs.get(agy.jid)["turns"][-1]["denied"] == 0   # shown as "blocked by the safety check", which it was not


@pytest.mark.parametrize("word", ["SAFE", "NOFLAG", "FILE"])
def test_agy_decides_what_needs_a_confirmation_and_nothing_else_does(agy, word):
    """Started plainly agy is in its "auto" mode: it reviews each action, runs most and refuses what it would have asked
    about. Here it stays in that mode, and whatever it asks goes to the person. Workbench never agrees by itself."""
    agy.start(word)
    wait_for(lambda: agy.page().get("prompts"), 20)
    assert agy.answer("Deny").json()["status"] == "answered"
    agy.ended()
    replies = [r["got"]["result"]["outcome"] for r in agy.seen() if "result" in r.get("got", {})]
    assert [r["optionId"] for r in replies] == ["deny"]
    start = agy.seen()[0]["argv"]
    assert start[0] == "acp" and "--dangerously-skip-permissions" not in start and "--sandbox" not in start
    modes = [r["got"]["params"]["modeId"] for r in agy.seen() if r.get("got", {}).get("method") == "session/set_mode"]
    assert modes == ["auto"]


def test_a_lasting_permission_is_never_offered(agy):
    agy.start("ALWAYS")
    wait_for(lambda: agy.page().get("prompts"), 20)
    assert [o["label"] for o in agy.page()["prompts"][0]["questions"][0]["options"]] == ["Deny"]
    assert agy.answer("Allow").json()["status"] == "rejected"


def test_what_cannot_be_shown_whole_cannot_be_allowed(agy):
    agy.start("HUGE")
    wait_for(lambda: agy.page().get("prompts"), 20)
    [question] = agy.page()["prompts"][0]["questions"]
    assert [o["label"] for o in question["options"]] == ["Deny"] and question["action"]["cut"] is True


@pytest.mark.parametrize("call,allowed,shown", [
    ({"name": "run_command", "rawInput": {"CommandLine": "tool --token=abcdefghijklmnop1234567890 && del b", "BypassSandbox": True}}, True, "&& del b"),
    # Masking a header hides the rest of its line, and with it whatever else the line does.
    ({"name": "run_command", "rawInput": {"CommandLine": 'curl -H "Authorization: Bearer abcdefghijkl1234" http://a; del b', "BypassSandbox": True}}, False, "[redacted]"),
    ({"name": "run_command", "rawInput": {"CommandLine": "tool --password=$(del b)"}}, False, "[redacted]"),
    ({"name": "run_command", "title": "Only a title"}, False, "Only a title"),
    ({"name": "run_command", "title": "t", "rawInput": "del b"}, False, "del b"),
    ({"name": "run_command", "title": "t", "rawInput": {"toolSummary": "Tidy up"}}, False, "t"),
    ({"name": "run_command", "title": "t", "rawInput": {"CommandLine": ["del", "b"]}}, True, '"del"'),
    ({"name": "write_file", "rawInput": {"Path": "C:/a.txt", "Content": "one", "toolAction": "odd"}}, True, '"toolAction": "odd"'),
    ({"name": "run_command", "rawInput": {"CommandLine": "x" * 400 + " && del b"}}, True, "&& del b")])
def test_only_what_is_shown_whole_can_be_allowed(call, allowed, shown):
    act = acp_worker.action(call)
    assert act["cut"] is not allowed and shown in act["text"]+act["more"] and "abcdefgh" not in str(act)
    # An older page that is still open knows nothing of "action". It shows the question, so that has to be the whole as well.
    assert act["text"] in acp_worker.in_words(act) and act["more"] in acp_worker.in_words(act)


def test_nothing_disappears_from_what_is_shown():
    odd = "a\x1b[31mb\x1b]0;t\x07c\x9bd\u200be\ud800f\x08g"
    assert acp_worker.readable(odd) == ("a\\u001b[31mb\\u001b]0;t\\u0007c\\u009bd\\u200be\\ud800f\\u0008g", False, False)


def test_a_permission_after_a_denial_is_not_reported_as_denied(agy):
    agy.start("ASK then QUIETLY")
    wait_for(lambda: agy.page().get("prompts"), 20)
    first = agy.page()["prompts"][0]["id"]
    assert agy.answer("Deny").json()["status"] == "answered"
    wait_for(lambda: (agy.page().get("prompts") or [{"id": first}])[0]["id"] != first, 10)
    assert agy.answer("Allow").json()["status"] == "answered"
    agy.ended()
    assert "拒绝" not in str(agy.job()["turns"][-1]["answer"]) and "没有给出答复" in agy.job()["error"]


def test_the_page_knows_the_sentence_about_a_denial():
    here = Path(acp_worker.__file__).parent
    sentence = re.search(r'"(你拒绝了这项操作[^"]+)"', Path(acp_worker.__file__).read_text("utf8"))[1]
    assert sentence in (here/"static/feedback.js").read_text("utf8")


def test_an_agent_that_never_starts_is_named():
    class Silent(acp_worker.Round):
        patience = .1
        def __init__(self): self.events, self.id = queue.Queue(), 0
        def request(self, method, **params): return 1
    with pytest.raises(RuntimeError, match="等待 agy 启动超时"):
        Silent().ask("initialize")


def test_a_request_of_another_conversation_is_refused(agy):
    agy.start("OTHERSESSION")
    agy.ended()
    assert agy.job()["turns"][-1]["answer"] == "foreign:error"


@pytest.mark.parametrize("word,state,words", [
    ("SILENT", "failed", "没有给出答复"), ("DIE", "failed", "退出"), ("LIMIT", "failed", "提前停止"),
    ("ODD", "done", "odd:True"), ("NOISE", "done", "fine")])
def test_a_round_never_ends_without_a_word(agy, word, state, words):
    agy.start(word)
    agy.ended()
    job = agy.job()
    assert job["state"] == state and words in (job["error"] or "") + job["turns"][-1]["answer"]


def test_the_same_conversation_goes_on(agy):
    agy.start("HELLO")
    agy.ended()
    page = agy.page()
    assert agy.job()["session_id"] == SID
    assert agy.post(agy.url, json=dict(version=page["version"], action="send", text="/HELLO again", ticket=ticket())).json()["status"] == "accepted"
    wait_for(lambda: len(agy.job()["turns"]) == 2 and agy.job()["state"] in ("done", "failed"), 20)
    assert agy.job()["state"] == "done", agy.job()["error"]
    calls = [r["got"] for r in agy.seen() if r.get("got", {}).get("method") in ("session/new", "session/resume", "session/prompt")]
    assert [c["method"] for c in calls] == ["session/new", "session/prompt", "session/resume", "session/prompt"]
    assert calls[2]["params"]["sessionId"] == SID
    first, second = (c["params"]["prompt"][0]["text"] for c in calls if c["method"] == "session/prompt")
    assert not second.startswith("/") and "/HELLO again" in second       # never taken for a command of agy
    assert all("permission" in t and "phone" in t for t in (first, second))


def test_waiting_for_the_person_is_announced_and_listed_and_not_counted_as_work(agy, monkeypatch):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    wait_for(lambda: agy.told, 10)
    assert [t.get("asking") for t in agy.told] == [True]
    listed = next(r for g in agy.get("/api/pc").json()["projects"] for r in g["items"] if r["key"] == "job-"+agy.jid)
    assert listed["prompt_count"] == 1 and listed["prompt_kind"] == "permission" and "helper.py" not in str(listed)
    job = agy.jobs._jobs[agy.jid]
    job["turns"][-1]["asked"] -= 9*3600
    job["turns"][-1]["started"] -= 9*3600     # nobody looked for nine hours
    time.sleep(.3)
    assert agy.job()["state"] == "running"
    assert agy.answer("Allow").json()["status"] == "answered"
    agy.ended()
    assert agy.job()["state"] == "done" and len([t for t in agy.told if t.get("asking")]) == 1


def test_a_waiting_request_outlives_a_restart_of_the_service(agy, tmp_path):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    wait_for(lambda: agy.told, 10)
    agy.jobs.stop()                                       # agents carry on while the service is replaced
    time.sleep(.3)
    again = create_service(agy.desk.settings, source=agy.src)
    told = []
    again.state.jobs._tell, again.state.jobs._poll = lambda job, unread: told.append(job), .03
    with TestClient(again, base_url=agy.base_url, headers=dict(agy.headers)) as client:
        client.cookies.update(agy.cookies)
        [prompt] = client.get(agy.url).json()["prompts"]
        body = dict(version=client.get(agy.url).json()["version"], ticket=ticket(), question=prompt["id"], answers=["Allow"])
        assert client.post(agy.url+"/answer", json=body).json()["status"] == "answered"
        job = lambda: again.state.jobs.pc_job(agy.jid)
        wait_for(lambda: job()["state"] in ("done", "failed"), 20)
        assert job()["state"] == "done" and job()["turns"][-1]["answer"] == "opened"
        assert not [j for j in told if j.get("asking")]   # it was announced before the restart
    agy.jid = None


def test_stopping_while_it_waits_ends_everything(agy):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    page = agy.page()
    pid = agy.jobs._jobs[agy.jid]["pid"]
    assert page["can_interrupt"] and not page.get("can_steer")
    assert agy.post(agy.url+"/interrupt", json=dict(version=page["version"], ticket=ticket(), confirm=page["interrupt_token"])).status_code == 200
    wait_for(lambda: agy.job()["state"] == "cancelled", 15)
    import psutil
    assert not psutil.pid_exists(pid) and not agy.page().get("prompts")
    assert agy.post(agy.url+"/answer", json=dict(version=page["version"], ticket=ticket(), question=page["prompts"][0]["id"],
                                                 answers=["Allow"])).status_code == 409


def test_the_page_shows_what_agy_is_doing(agy):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    shown = [i["text"] for i in agy.page()["items"] if i["kind"] == "command"]
    assert shown == ["run command: Open the page"]
    assert agy.jobs.get(agy.jid)["turns"][-1]["activity"] == shown
    agy.answer("Deny"); agy.ended()
    agy.start("FILE")
    wait_for(lambda: agy.page().get("prompts"), 20)
    assert [i["text"] for i in agy.page()["items"] if i["kind"] == "command"] == ["write file: C:/elsewhere/a.txt"]


def test_a_message_can_still_cut_a_running_step_short(agy):
    agy.start("please ASK")
    wait_for(lambda: agy.page().get("prompts"), 20)
    agy.jobs._jobs[agy.jid]["turns"][-1].pop("asked", None)
    original, live_worker.pending_questions = live_worker.pending_questions, lambda *a: []
    try:
        page = agy.page()
        assert page["can_redirect"] and page["turn_token"] and not page.get("can_steer")
    finally:
        live_worker.pending_questions = original


def test_the_plain_command_also_reports_what_was_denied():
    """agy without the phone connection: it ends "SUCCESS" with no answer. That was shown as done."""
    def read(**result):
        return agents.read_progress("gemini", [json.dumps({"event": "init", "conversation_id": SID}),
                                               json.dumps({"event": "result", "result": {"status": "SUCCESS", **result}})])
    quiet = read(response="", denied_actions=[{"action": "command", "display_name": "Bash"}])
    assert quiet.finished and quiet.denied == 1 and "确认" in quiet.error
    assert read(response="").error and not read(response="ok").error
    partly = read(response="ok", denied_actions=[{"action": "command"}])
    assert partly.denied == 1 and partly.answer == "ok" and not partly.error


def test_notification_says_that_something_waits_without_details(tmp_path, monkeypatch):
    from workbench.push import Push
    push, sent = Push(tmp_path), []
    push._state["devices"] = [{"endpoint": "x"}]
    monkeypatch.setattr(push, "_deliver", lambda device, message: sent.append(message))
    push.tell({"id": "a"*12, "asking": True, "title": "secret title"}, 0)
    push.tell({"id": "a"*12, "title": "secret title"}, 1)
    assert "确认" in sent[0]["body"] and sent[0]["url"] == "#/desk/job-"+"a"*12 and "secret" not in str(sent)
    assert sent[1]["url"] == "#/job/"+"a"*12 and "确认" not in sent[1]["body"]
