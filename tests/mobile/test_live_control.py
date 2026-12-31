"""Run the real Codex protocol against a scripted loopback Responses endpoint. Never contact a model."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Event, Thread
import time
import pytest

from test_controls import wait_for
from test_project_access import phone, ticket
from workbench import agents, codex_live
from workbench import live_worker


@contextmanager
def local_responses(root,first_item=None,*,ignore_titles=False):
    calls, waiting, continue_reply = [],Event(),Event()
    class Stub(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_GET(self):
            self.send_error(404)

        def do_POST(self):
            if self.path!="/v1/responses" or self.headers.get("Authorization"):
                self.send_error(400)
                return
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            # The interactive CLI can request a short title concurrently with the
            # first turn. That auxiliary request must never consume a scripted tool.
            if ignore_titles and not body.get("tools"):
                n=0
            else:
                calls.append(body)
                n=len(calls)
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            def emit(kind, **payload):
                self.wfile.write(("event: "+kind+"\ndata: "+json.dumps(dict(type=kind,**payload))+"\n\n").encode())
                self.wfile.flush()
            try:
                emit("response.created",response={"id":"resp_"+str(n),"status":"in_progress"})
                if n==1:
                    waiting.set()
                    continue_reply.wait(16)
                reply={"type":"message","role":"assistant","id":"msg_"+str(n),
                       "content":[{"type":"output_text","text":"测试回复 "+str(n)}]}
                emit("response.output_item.done",item=first_item if n==1 and first_item else reply)
                emit("response.completed",response={"id":"resp_"+str(n),"status":"completed","output":[],
                     "usage":{"input_tokens":50,"output_tokens":4,"total_tokens":54}})
            except ConnectionError:
                pass # a real steer may interrupt the current streaming request
    home=root/"demo-home"
    home.mkdir()
    server=ThreadingHTTPServer(("127.0.0.1",0),Stub)
    (home/"config.toml").write_text(f'''model="gpt-5.4"
model_provider="workbench_test"
[model_providers.workbench_test]
name="Local scripted responses"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
request_max_retries=0
stream_max_retries=0
[analytics]
enabled=false
''',"utf8")
    Thread(target=server.serve_forever,daemon=True).start()
    env={k:v for k,v in os.environ.items() if k.upper() in {
        "PATH","SYSTEMROOT","WINDIR","TEMP","TMP","USERPROFILE","APPDATA","LOCALAPPDATA","PROGRAMDATA",
        "PROGRAMFILES","PATHEXT","COMSPEC","OS","SYSTEMDRIVE"}}
    env["CODEX_HOME"]=str(home)
    try:
        yield env,calls,waiting,continue_reply
    finally:
        continue_reply.set()
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not Path(codex_live.program()[0]).is_file(), reason="Codex CLI is optional")
def test_phone_job_steers_current_real_cli_with_loopback_answers(phone,tmp_path,monkeypatch):
    from test_exchange import upload,picture,transfer
    assert hasattr(live_worker,"mobile_command"), "mobile tasks only have a batch command"
    assert Path(codex_live.program()[0]).is_file()
    with local_responses(tmp_path) as (env,calls,waiting,allow):
        monkeypatch.setattr(agents,"child_env",lambda:dict(env))
        phone.jobs._build=live_worker.mobile_command
        launch=dict(text="手机启动测试",agent="codex",ticket=ticket(),project="Other",
                    attachments=[upload(phone,"photo.png",picture())])
        key=phone.post("/api/pc",json=launch).json()["key"]
        jid=key[4:]
        url="/api/pc/"+key
        get=lambda:phone.get(url).json()
        try:
            wait_for(lambda:waiting.is_set() or get()["status"]=="failed",18)
            assert waiting.is_set(),phone.jobs.pc_job(jid).get("error")
            wait_for(lambda:get().get("can_steer"))
            page=get()
            assert not page["can_redirect"] and page["turn"]==1
            original=phone.jobs.pc_job(jid)["session_id"]
            pack=transfer(phone,url,upload(phone,"next.png",picture()))
            q=dict(version=page["version"],action="send",text="等本轮结束再做",ticket=ticket(),bundle=pack["bundle"])
            assert phone.post(url,json=q).json()["status"]=="accepted"
            message=dict(action="steer",text="先做这个补充",turn_token=page["turn_token"],
                         version=page["version"],ticket=ticket())
            assert phone.post(url,json=message).json()["status"]=="steered"
            assert phone.post(url,json=message).json()["status"]=="steered"
            allow.set()
            try:
                wait_for(lambda:get()["status"] in ("done","failed"),13)
            except AssertionError:
                import psutil
                j=phone.jobs._jobs[jid]
                print(phone.jobs._log(j,"err").read_text(encoding="utf8",errors="replace"))
                print("worker",j["state"],len(j["turns"]),j["pid"],j["turns"][-1]["outcome"])
                if j["pid"] and psutil.pid_exists(j["pid"]):
                    worker=psutil.Process(j["pid"])
                    print("tree",[(p.name(),p.status(),p.num_threads()) for p in [worker]+worker.children(recursive=True)])
                raise
            job=phone.jobs.pc_job(jid)
            assert job["state"]=="done",job.get("error")
            assert job["session_id"]==original and len(job["turns"])==2
            assert job["turns"][1]["text"].startswith("等本轮结束再做") and pack["bundle"] in job["turns"][1]["text"]
            assert job["turns"][0]["answer"]=="测试回复 2"
            assert job["turns"][1]["answer"]=="测试回复 3"
            received=[json.dumps(c["input"],ensure_ascii=False) for c in calls]
            assert len(calls)==3 and "先做这个补充" not in received[0]
            assert received[1].count("先做这个补充")==1 and "等本轮结束再做" not in received[1]
            assert "等本轮结束再做" in received[2]
            assert "input_image" in received[0] and received[2].count("input_image")>received[1].count("input_image")
            history=phone.get(url+"?turn=1").json()
            assert [e["text"] for e in history["items"] if e.get("steered")]==["先做这个补充"]
            assert phone.post(url,json=dict(message,ticket=ticket())).status_code==409
        finally:
            allow.set()
            if phone.jobs.pc_job(jid)["state"] in ("queued","running"):
                phone.jobs.cancel(jid)
                wait_for(lambda:phone.jobs.pc_job(jid)["state"]!="running")


def test_active_turn_does_not_steer_pending_approvals_or_foreign_cwd(tmp_path):
    from test_controls import CODEX, TURN
    thread=dict(id=CODEX,cwd=str(tmp_path),status={"type":"active","activeFlags":[]},source="cli",canAcceptDirectInput=True)
    def ask(method,**params):
        if method=="thread/read":
            return {"thread":thread}
        assert method=="thread/turns/list" and params==dict(threadId=CODEX,limit=1,sortDirection="desc",itemsView="notLoaded")
        return {"data":[{"id":TURN,"status":"inProgress"}]}
    assert codex_live.active_turn(ask,CODEX,tmp_path)==TURN
    assert codex_live.active_turn(ask,CODEX,tmp_path.parent) is None
    thread["status"]["activeFlags"]=["waitingOnApproval"]
    assert codex_live.active_turn(ask,CODEX,tmp_path) is None
    thread["status"]["activeFlags"]=[]
    thread["canAcceptDirectInput"]=False
    assert codex_live.active_turn(ask,CODEX,tmp_path) is None


@pytest.mark.parametrize("blocking",[True,False],ids=["reply","notice"])
@pytest.mark.skipif(not Path(codex_live.program()[0]).is_file(), reason="Codex CLI is optional")
def test_installed_codex_asks_from_normal_mobile_turn(phone,tmp_path,monkeypatch,blocking):
    # Real app-server and real tool dispatch. Only the model response is a loopback fixture.
    call=dict(type="function_call",id="fc_1",call_id="wb_question_1")
    if blocking:
        question=dict(id="method",header="连接",question="如何连接？",options=[
            dict(label="USB",description="数据线"),dict(label="Wi-Fi",description="局域网")])
        call.update(namespace="message_user",name="request_user_input",arguments=json.dumps(dict(questions=[question])))
    else:
        call.update(name="send_message_to_user_async",arguments=json.dumps(dict(message="请按一下 × 和 ○。")))
    with local_responses(tmp_path,call) as (env,calls,waiting,allow):
        initial=(Path(env["CODEX_HOME"])/"config.toml").read_bytes()
        monkeypatch.setattr(agents,"child_env",lambda:dict(env))
        phone.jobs._build=live_worker.mobile_command
        allow.set()
        launch=dict(text="测试提问",agent="codex",ticket=ticket(),project="Other")
        key=phone.post("/api/pc",json=launch).json()["key"]
        url="/api/pc/"+key
        get=lambda:phone.get(url).json()
        try:
            wait_for(lambda:waiting.is_set() or get()["status"]=="failed",15)
            wait_for(lambda:get().get("prompts") or get()["status"] in ("done","failed"),14)
            if blocking:
                page=get()
                assert page.get("prompts"),"No question was delivered in default mode"
                assert not page["can_steer"]
                prompt=page["prompts"][0]
                assert prompt["questions"][0]["question"]=="如何连接？"
                answer=dict(version=page["version"],ticket=ticket(),question=prompt["id"],answers=["Wi-Fi"])
                assert phone.post(url+"/answer",json=answer).json()["status"]=="answered"
                assert phone.post(url+"/answer",json=answer).json()["status"]=="answered"
                wait_for(lambda:get()["status"] in ("done","failed"),12)
                assert not get().get("prompts")
            else:
                notes=phone.get(url+"?mode=notice").json()
                assert [n["text"] for n in notes["items"]]==["请按一下 × 和 ○。"]
                assert notes["notice_count"]==1 and notes["items"][0]["id"]==notes["last_notice"]["id"]
                assert sum(r.get("notice",False) for r in get()["items"])==1
            job=phone.jobs.pc_job(key[4:])
            assert job["state"]=="done" and len(job["turns"])==1 and not job["waiting"]
            assert job["turns"][0]["answer"]=="测试回复 2"
            assert len(calls)==2
            replies=[m for m in calls[1]["input"] if m.get("type")=="function_call_output"]
            assert len(replies)==1 and replies[0]["call_id"]==call["call_id"]
            result=json.loads(replies[0]["output"])
            assert result==({"answers":{"method":{"answers":["Wi-Fi"]}}} if blocking else {"accepted":True})
            assert (Path(env["CODEX_HOME"])/"config.toml").read_bytes()==initial
        finally:
            if phone.jobs.pc_job(key[4:])["state"] in ("queued","running"):
                phone.jobs.cancel(key[4:])
                wait_for(lambda:phone.jobs.pc_job(key[4:])["state"]!="running")
