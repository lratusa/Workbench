"""Public-only tests for the phone overlay. Do not use any actual account, project or log."""
import json
import os
from pathlib import Path
import time

import pytest

from workbench.activity import Activity
from workbench.cli_models import model_info
from workbench.sessions import Sessions

SID = "00000000-0000-4000-8000-000000000015"
REVIEWER = "00000000-0000-4000-8000-000000000016"


class Demo:
    def __init__(self, tmp):
        self.root = tmp / "projects"
        self.cwd = self.root / "MyProject"
        self.box = self.cwd / ".cache/codex_review_20261230"
        self.box.mkdir(parents=True)
        self.log = tmp / "events.jsonl"
        self.log.touch()
        self.home = tmp / "home"
        self.ss = Sessions(self.home, procs=lambda:[], claude=lambda:"[]", loaded=lambda:[])
        self.ss._logs["codex", SID] = self.log
        self.row = {"agent":"codex","id":SID,"path":str(self.cwd)}
        self.a = Activity(self.root, self.ss)
        self.now = time.time()

    def emit(self, obj):
        with self.log.open("ab") as f:
            f.write(json.dumps(obj,ensure_ascii=False).encode()+b"\n")

    def page(self, mode="all", **kw):
        return self.a.page(self.row, self.log, mode=mode, **kw)

    def context(self, model):
        self.emit({"type":"turn_context", "payload":{"model":model,"effort":"xhigh"}})

    def command(self, script, *, status="completed", code=0, output="", delay=0, call_id=None, cwd=None):
        self.emit({"type":"event_msg","timestamp":"2026-12-30T12:34:16Z","payload":{"type":"item_completed",
                   "started_at_ms":int((self.now+delay-60)*1000),"completed_at_ms":int((self.now+delay+2)*1000),
                   "item":{"type":"CommandExecution","id":call_id or "exec-"+str(self.log.stat().st_size),
                           "command":["pwsh.exe","-Command",script],"cwd":cwd or str(self.cwd),"status":status,
                           "aggregated_output":output,"exit_code":code}}})

    def probe(self, peer="claude", n=1):
        number=f"{n:02d}"
        header="$rv=Join-Path (Get-Location) '.cache/codex_review_20261230';\n"
        args=""
        if peer=="claude":
            req="codex_"+number+".md"
            dest="claude_"+number+"_核对.md"
            body = f"""rv=pathlib.Path('.cache/codex_review_20261230')
dest=rv/'{dest}'
prompt='only a preview'
with (rv/'{req}').open('x',encoding='utf8') as f: f.write(prompt+'\\n')
id='{REVIEWER}'
cli=shutil.which('claude.exe')
args=[cli,'--resume',id,'-p','--tools','','--output-format','json']
r=subprocess.run(args,input=prompt.encode(),capture_output=True,timeout=240)
reply=json.loads(r.stdout)['result']
with dest.open('x',encoding='utf8') as f:f.write(reply+'\\n')"""
        else:
            req="codex_neon_"+number+".md"
            dest="neon_"+number+"_review.md"
            header += '$agy="$HOME/AppData/Local/agy/bin/agy.exe"\n'
            args=' "$agy" "$rv" "$repo"'
            body = f"""rv=pathlib.Path(sys.argv[2]); agy=sys.argv[1]
prompt='only a preview'
dest=rv/'{dest}'
req=rv/'{req}'
req.write_text(prompt,encoding='utf8')
cmd=[agy,'--model','gemini-4-neon-high','--output-format','json','--print',prompt]
run=subprocess.run(cmd,capture_output=True,timeout=90)
answer=json.loads(run.stdout)['result']
with dest.open('x',encoding='utf8') as fp:fp.write(answer.rstrip()+'\\n')"""
        script=header+"@'\nimport subprocess,pathlib,shutil,sys,json\n"+body+"\n'@ | py -3.13 -B -X utf8 -"+args
        (self.box/req).write_text("交叉验证 "+str(n),encoding="utf8")
        (self.box/dest).write_text("这是完整的答复 "+str(n)+"\npassword=never-display",encoding="utf8")
        return script,self.box/req,self.box/dest

    def claude_record(self, answer):
        from datetime import datetime, timezone
        log=self.home/".claude"/"projects"/"project"/(REVIEWER+".jsonl")
        log.parent.mkdir(parents=True,exist_ok=True)
        self.ss._logs["claude", REVIEWER] = log
        rec={"type":"assistant","cwd":str(self.cwd),"sessionId":REVIEWER,
             "timestamp":datetime.fromtimestamp(self.now,timezone.utc).isoformat(),
             "message":{"model":"claude-opus-5-6","content":[{"type":"text","text":answer}]}}
        log.write_text(json.dumps(rec)+"\n",encoding="utf8")


def test_native_pair_separate_from_late_terminal_and_private_records(tmp_path):
    x=Demo(tmp_path)
    x.context("gpt-6.3-astra")
    cmd,ask,reply=x.probe()
    x.claude_record(reply.read_text("utf8"))
    x.command(cmd,output="REPLY SAME SESSION True\n这是...",call_id="x1",cwd=x.cwd.as_uri())
    x.command(cmd,output="a duplicate of the same record",call_id="x1")
    x.emit({"type":"response_item","payload":{"type":"reasoning","text":"private"}})
    x.emit({"type":"event_msg","payload":{"type":"item_completed","item":{"type":"Reasoning","text":"private"}}})
    x.emit({"type":"response_item","payload":{"type":"custom_tool_call","name":"exec","input":"private raw tool code"}})
    x.emit({"type":"event_msg","payload":{"type":"token_count","junk":"x"*2400000}})
    x.command("Get-Date",output="12:34:56")
    result=x.page("review")
    assert result["model"]=="gpt-6.3-astra"
    assert result["review_count"]==2
    assert result["before"] is None
    out,answer=result["items"]
    assert out["text"]=="交叉验证 1" and out["direction"]=="out" and out["peer"]=="claude"
    assert "这是完整的答复 1" in answer["text"] and "never-display" not in answer["text"]
    assert answer["model"]=="claude-opus-5-6" and answer["model_source"]=="response"
    assert out["model"]=="gpt-6.3-astra" and out["model_source"]=="turn"
    assert [(item["kind"],item["text"]) for item in x.page("terminal")["items"]][-2:]==[("command","Get-Date"),("output","12:34:56")]
    assert len([e for e in x.page()["items"] if e["kind"]=="review"])==2
    assert all(w not in str(x.page()) for w in ("private","never-display","only a preview","shutil.which"))


def test_gemini_selection_and_model_switch_are_not_retroactive(tmp_path):
    x=Demo(tmp_path)
    x.context("gpt-5.4")
    script,_,_=x.probe("gemini")
    x.command(script, output="status SUCCESS\nmodel []")
    x.emit({"type":"event_msg","payload":{"type":"thread_settings_applied","thread_id":SID,
                                         "thread_settings":{"model":"gpt-6.3-astra"}}})
    result=x.page("review")
    assert result["model"]=="gpt-6.3-astra" and result["model_source"]=="settings"
    question,answer=result["items"]
    assert question["model"]=="gpt-5.4"
    assert answer["model"]=="gemini-4-neon-high" and answer["model_source"]=="requested"
    assert answer["peer"]=="gemini" and answer["direction"]=="in"
    assert "status SUCCESS" not in str(result)


def test_invalid_lookalikes_and_untrusted_files_are_excluded(tmp_path):
    x=Demo(tmp_path)
    script,_,reply=x.probe()
    x.command("Write-Output 'look for claude.exe -p, .cache/codex_review_20261230 and claude_01_核对.md'")
    x.command("rg --files .cache/codex_review_20261230")
    x.command(script, code=1,status="failed")
    x.command(script, cwd=x.root.as_uri()+"/other")
    x.command(script, cwd="file://outside/share")
    x.command(script.replace("'@ | py","'@ | Write-Output"))
    x.command(script.replace("rv/'claude_","rv/'../claude_"))
    x.command(script.replace("subprocess.run(args","print(args"))
    assert x.page("review")["items"]==[]
    x.command(script)
    assert len(x.page("review")["items"])==2
    os.utime(reply,(x.now+7200, x.now+7200))
    assert "这是完整的答复" not in str(x.page("review"))
    reply.unlink()
    unrelated=tmp_path/"private.txt"
    unrelated.write_text("forbidden",encoding="utf8")
    os.link(unrelated,reply)
    assert "forbidden" not in str(x.page())
    assert "forbidden" not in str(x.page("review"))


def test_appends_pagination_and_thread_replacement(tmp_path):
    x=Demo(tmp_path)
    x.context("gpt-5")
    for n in range(3):
        x.command(x.probe("gemini",n)[0])
    old=x.page("review",limit=3)
    assert old["before"] and len(old["items"])==3
    x.command(x.probe("gemini",4)[0])
    older=x.page("review",before=old["before"],limit=3)
    assert len({z["id"] for z in old["items"]+older["items"]})==6 and older["before"] is None
    suffix=json.dumps({"type":"turn_context","payload":{"model":"gpt-6.3-astra","note":"你好"}},ensure_ascii=False).encode()
    with x.log.open("ab") as f:f.write(suffix[:-4])
    assert x.page()["model"]=="gpt-5"
    with x.log.open("ab") as f:f.write(suffix[-4:]+b"\n")
    assert x.page()["model"]=="gpt-6.3-astra" and x.page()["review_count"]==8
    with pytest.raises(ValueError):x.page("review",before="../data")
    x.log.write_text("",encoding="utf8")
    x.context("gpt-4.1")
    assert x.page("review")["items"]==[] and x.page()["model"]=="gpt-4.1"


def test_only_real_model_fields_are_used(tmp_path):
    f=tmp_path/"abc.jsonl"
    f.write_text(json.dumps({"type":"assistant","message":{"model":"claude-opus-5-6","content":[]}})+"\n"+
                 json.dumps({"type":"user","message":{"model":"fake","content":"model gpt-test"}})+"\n",encoding="utf8")
    assert model_info("claude", f)["model"]=="claude-opus-5-6"
    f.write_text(json.dumps({"type":"user","model":"gpt-fake"})+"\n",encoding="utf8")
    assert not model_info("claude", f).get("model")
    f.write_text(json.dumps({"type":"turn_context","payload":{"model":"x\nAuthorization: Bearer BAD"}})+"\n",encoding="utf8")
    assert not model_info("codex", f).get("model")


def test_desk_index_and_model_only_update_keep_recipient_identity(tmp_path):
    from workbench.config import Settings
    from workbench.desk import Desk
    from workbench.jobs import Jobs
    x=Demo(tmp_path)
    x.context("gpt-6.3-astra")
    x.command(x.probe("gemini")[0])
    row={**x.row,"title":"Review and forward feedback","updated":time.time(),"binding":"loaded",
         "started":time.time()-20, "status":"working","pid":777,"last":"","can_copy":True}
    x.ss.list=lambda:[row]
    cfg=Settings(root=x.root,data_dir=tmp_path/"data",owner_login="offline")
    desk=Desk(cfg,Jobs(cfg),x.ss)
    key="codex-"+SID
    summary=desk.index()["projects"][0]["items"][0]
    detail=desk.detail(key,mode="review")
    assert summary["review_count"]==2 and len(detail["items"])==2
    assert summary["model"]==detail["model"]=="gpt-6.3-astra"
    assert detail["can_send"] and detail["can_copy"]
    x.context("gpt-5.4")
    new=desk.detail(key,mode="all")
    assert new["model"]=="gpt-5.4" and new["version"]==detail["version"]
    assert new["items"][0]["model"]=="gpt-6.3-astra"


def test_project_archive_keeps_recorded_provider_models(tmp_path):
    from workbench.reviews import Reviews
    from workbench.config import Settings
    cfg=Settings(root=tmp_path,data_dir=tmp_path/"state",owner_login="offline")
    f=cfg.data_dir/"peer-reviews/fake.json"
    f.parent.mkdir(parents=True)
    record={"title":"Review", "agent":"codex","project":"MyProject",
            "rounds":[{"peer":"gemini","model":"gemini-4-neon-high","question":"outgoing","answer":"received"}]}
    f.write_text(json.dumps(record),encoding="utf8")
    out,reply=Reviews(cfg).detail("fake","review",None)["items"]
    assert not out.get("model")
    assert reply["model"]=="gemini-4-neon-high" and reply["model_source"]=="requested"


def test_ui_has_review_count_model_name_and_review_deep_link():
    import workbench
    d=Path(workbench.__file__).parent/"static"
    pc=(d/"pc.js").read_text("utf8")
    assert "review_count" in pc
    assert "modelTag" in pc
    assert "desk-review-count" in (d/"index.html").read_text("utf8")
    assert "review" in (d/"app.js").read_text("utf8")


def test_command_secrets_wrong_cwd_and_replaced_content_are_not_reused(tmp_path):
    x=Demo(tmp_path)
    script,ask,answer=x.probe()
    x.command("Set-Location -LiteralPath 'subproject'\n"+script)
    x.command(script.replace("pathlib.Path('.cache","pathlib.Path('../.cache"))
    assert not x.page("review")["items"]
    x.command(script)
    assert len(x.page("review")["items"])==2
    ask.write_text("other thread's unrelated request",encoding="utf8")
    answer.write_text("someone else's unrelated answer",encoding="utf8")
    assert "unrelated" not in str(x.page("review"))
    x.command("$env:DB_PASSWORD='bad-secret-1'",output="should-not-print-1")
    x.command("pwsh --api-key bad-secret-2",output="should-not-print-2")
    x.command("Write-Output data",output='{"OPENAI_API_KEY":"bad-secret-3"}')
    x.command("Get-Content .env | Out-String",output="should-not-print-3")
    for item in x.page("terminal")["items"]:
        assert "should-not-print" not in item["text"] and "bad-secret" not in item["text"]


def test_model_is_reset_on_next_turn_without_a_model(tmp_path):
    x=Demo(tmp_path)
    x.context("gpt-5.4")
    x.context("auto")
    assert not x.page().get("model")
    x.context("gpt-5.4")
    x.emit({"type":"event_msg","payload":{"type":"thread_settings_applied","thread_id":SID,
                                         "thread_settings":{"model":"gpt-6.3-astra"}}})
    x.emit({"type":"response_item","payload":{"type":"message","role":"assistant",
                "content":[{"type":"output_text","text":"previous active turn"}]}})
    assert x.page()["items"][-1]["model"]=="gpt-5.4"


def test_long_terminal_run_keeps_the_pair_in_all_and_expands_without_omissions(tmp_path):
    x=Demo(tmp_path)
    x.command(x.probe("gemini")[0])
    for i in range(25):
        x.command("Echo test"+str(i),output="result"+str(i))
    snap=x.page()
    assert len([e for e in snap["items"] if e["kind"]=="review"])==2
    batches=[e for e in snap["items"] if e["kind"]=="terminal_batch"]
    assert sum(e["count"] for e in batches)==25
    expanded=[]
    for batch in batches:
        result=x.page("terminal",before=batch["until"])
        expanded.extend(e for e in result["items"] if e["id"] in batch["ids"])
    assert len(expanded)==50 and len(set(e["id"] for e in expanded))==50
    assert expanded[0]["text"]=="Echo test0" and expanded[-1]["text"]=="result24"


def test_verified_file_mail_is_separate_from_cli_pairs_and_requires_full_text(tmp_path):
    x=Demo(tmp_path)
    x.context("gpt-6.3-astra")
    note=x.box/"codex_01.md"
    note.write_text("请复核这次的提取结果和各项数字。",encoding="utf8")
    reply=x.box/"claude_01_复核.md"
    reply.write_text("这是一条明确的审查回信，所有引用和数字都已经过检查。",encoding="utf8")
    unrelated=x.box/"claude_03.md"
    unrelated.write_text("This is not a review in the current Codex session.",encoding="utf8")
    x.emit({"type":"event_msg","payload":{"type":"item_completed","completed_at_ms":int(time.time()*1000),
            "item":{"type":"FileChange","status":"completed","id":"add1","changes":{
                str(note):{"type":"add","content":note.read_text("utf8")},
                str(unrelated):{"type":"add","content":"this is a partial mismatch"}}}}})
    script="$rv=Join-Path (Get-Location) '.cache/codex_review_20261230'; Get-Content -LiteralPath \"$rv/claude_01_复核.md\""
    x.command(script,output="这是一条明确的审查回信")
    x.command(script.replace("claude_01_复核","claude_03"),output="only a filename")
    assert len(x.page("review")["items"])==1
    script += "\n# a separate action using subprocess.run from this utility"
    x.command(script,output=reply.read_text("utf8"))
    x.command(script,output=reply.read_text("utf8"))
    got=x.page("review")
    assert got["review_count"]==2 and got["review_peers"]=={"file":2}
    a,b=got["items"]
    assert a["source"]==b["source"]=="file"
    assert a["direction"]=="out" and b["direction"]=="in"
    assert a["text"]==note.read_text("utf8") and b["text"]==reply.read_text("utf8")
    assert "model" not in b and not a.get("call") and not b.get("call")
    assert "unrelated" not in str(got)
    reply.write_text("new content shouldn't be displayed",encoding="utf8")
    assert "shouldn't" not in str(x.page("review"))
