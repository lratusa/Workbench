"""Private, per-round Codex stdio transport. No new HTTP server, terminal paste or shared daemon."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from workbench import agents, codex_live


def mobile_command(agent, **kw):
    if agent=="gemini" and not kw.get("copy_of"):
        from workbench import acp_worker
        return acp_worker.command(**kw)
    if agent!="codex" or kw.get("copy_of"):
        return agents.build_command(agent,**kw)
    outbox=Path(kw["outbox"])
    control="live-"+secrets.token_hex(16)+".sqlite"
    exe=Path(sys.executable).with_name("python.exe") if os.name=="nt" else Path(sys.executable)
    args=[str(exe),"-I","-B","-u","-X","utf8",str(Path(__file__).resolve()),
          str(outbox.parent/control),kw.get("session_id") or "-",*codex_live.program()]
    return agents.Command(args,kw["prompt"],control=control)


class InvalidAttachment(ValueError):
    def __init__(self, number, name, part=None):
        super().__init__(f"第 {number} 条记录中的图片或附件「{name}」已变化或不可读取。")
        self.number, self.name, self.part = number, name, part


def prepared_input(text,cwd,inbox,turns):
    """Use only files explicitly selected by the owner. Never interpret paths in prompt text."""
    from workbench.exchange import plain,stamp,image_type
    paths=[]
    def include(path,expected=None,size_hint=None):
        if not plain(path.parent) or path.resolve(strict=True)!=path:
            raise ValueError("图片路径已变化。")
        tag,size=stamp(path)
        if (expected and tag!=expected) or (size_hint is not None and size!=size_hint):
            raise ValueError("已排队的图片被修改。")
        if size<=20*1024*1024 and image_type(path,tag) in ("image/jpeg","image/png","image/webp"):
            paths.append(str(path))
    for number, turn in turns:
        try:
            for item in turn.get("attachments",[]):
                path = inbox/item["name"]
                if path.parent != inbox or path.name != item["name"]:
                    raise ValueError()
                include(path,item.get("_upload_version"),item.get("size"))
            for name, expected in turn.get("pictures",[]):
                path = Path(name)
                if (path.parent.parent != cwd/".wb-inbox" or not re.fullmatch(r"[a-f0-9]{16}", path.parent.name)
                        or not plain(path.parent.parent)):
                    raise ValueError()
                include(path, expected)
        except (OSError, ValueError, RuntimeError) as exc:
            raise InvalidAttachment(number, path.name, turn.get("_part")) from exc
    return json.dumps({"text":text,"images":paths},ensure_ascii=False)


def mailbox(folder, job):
    if job.get("agent") not in ("codex","gemini") or not job.get("turns"):
        return None
    name=job["turns"][-1].get("control") or ""
    if not re.fullmatch(r"live-[0-9a-f]{32}\.sqlite",name):
        return None
    path=folder/job["id"]/name
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink() or path.parent.is_junction():
        return None
    return path


def channel(folder, job):
    path=mailbox(folder,job)
    if not path:
        return None
    try:
        with closing(sqlite3.connect(path,timeout=.2)) as db:
            row=db.execute("SELECT sid,turn FROM current_turn").fetchone()
        if row and row[0]==job.get("session_id") and codex_live.THREAD_ID.fullmatch(row[1]):
            return path,row[1]
    except (sqlite3.Error,OSError,TypeError):
        pass
    return None


def pending_questions(path,sid):
    if not path:
        return []
    try:
        with closing(sqlite3.connect(path,timeout=.2)) as db:
            return [{"id":key,"questions":json.loads(questions)} for key,questions in
                    db.execute("SELECT key,questions FROM prompts WHERE sid=? AND state='open' ORDER BY rowid LIMIT 12",(sid,))]
    except (sqlite3.Error,ValueError):
        return []


def _answer_payload(questions,values):
    if len(questions)!=len(values):
        return None
    reply={}
    for q,value in zip(questions,values):
        if not isinstance(value,str) or not value.strip() or len(value)>4096 or "\x00" in value:
            return None
        choices=[opt["label"] for opt in q["options"]]
        if choices and not q["isOther"] and value not in choices:
            return None
        reply[q["id"]]={"answers":[value.strip()]}
    return {"answers":reply}


def reply_to_question(path,sid,key,ticket,values):
    """Only a live worker can send an answer. Expired requests never become chat turns."""
    if not path:
        return "rejected"
    sent=False
    try:
        with closing(sqlite3.connect(path,timeout=.6)) as db:
            known=db.execute("SELECT questions FROM prompts WHERE sid=? AND key=? AND state='open'",(sid,key)).fetchone()
            if not known or not _answer_payload(json.loads(known[0]),values):
                return "rejected"
            with db:
                if not db.execute("""UPDATE prompts SET state='waiting',ticket=?,reply=?,deadline=?
                          WHERE sid=? AND key=? AND state='open'""",
                          (ticket,json.dumps(values),time.time()+4,sid,key)).rowcount:
                    return "rejected"
            sent=True
            deadline=time.monotonic()+6
            while time.monotonic()<deadline:
                hit=db.execute("SELECT state FROM prompts WHERE ticket=?",(ticket,)).fetchone()
                if hit and hit[0] in ("answered","rejected","unknown"):
                    return hit[0]
                time.sleep(.05)
            with db:
                reset=db.execute("UPDATE prompts SET state='open',reply=NULL,ticket=NULL WHERE ticket=? AND state='waiting'",(ticket,))
            return "rejected" if reset.rowcount else "unknown"
    except (sqlite3.Error,ValueError,KeyError):
        return "unknown" if sent else "rejected"


def deliver(path, turn, ticket, text, images=()):
    """Bounded, single-delivery mailbox. An expired request cannot migrate to another turn."""
    submitted=False
    try:
        with closing(sqlite3.connect(path,timeout=.6)) as db:
            with db:
                count=db.execute("""INSERT OR IGNORE INTO requests(ticket,turn,content,deadline,state)
                    SELECT ?,turn,?,?,'waiting' FROM current_turn WHERE turn=?""",
                    (ticket,json.dumps([text,list(images)]),time.time()+4,turn)).rowcount
            if not count:
                return "rejected"
            submitted=True
            deadline=time.monotonic()+6
            while time.monotonic()<deadline:
                state=db.execute("SELECT state FROM requests WHERE ticket=?",(ticket,)).fetchone()
                if state and state[0] in ("steered","rejected","unknown"):
                    return state[0]
                time.sleep(.055)
            with db:
                cancelled=db.execute("DELETE FROM requests WHERE ticket=? AND state='waiting'",(ticket,)).rowcount
            return "rejected" if cancelled else "unknown"
    except (sqlite3.Error,OSError):
        return "unknown" if submitted else "rejected"


def output(kind,**fields):
    print(json.dumps({"type":kind,**fields},ensure_ascii=False),flush=True)


def translate(item,seen=None):
    """Expose the same public events as exec --json, without forwarding protocol internals."""
    from workbench.transcript import _private,public_notice
    if not isinstance(item,dict) or _private(item) or item.get("isMeta") or item.get("isSidechain"):
        return
    typ=item.get("type")
    if typ=="agentMessage":
        if item.get("delivery")=="async":
            message=public_notice(item,item.get("text"),seen)
            if message:
                return {"type":"agent_notice","id":hashlib.sha256(item["id"].encode()).hexdigest()[:24],
                        "text":message["text"],"questions":message.get("questions",[])}
            return
        return {"type":"agent_message","text":item.get("text",""),"id":item.get("id")}
    if typ=="commandExecution":
        return {"type":"command_execution","command":item.get("command",""),
                "aggregated_output":item.get("aggregatedOutput") or "","id":item.get("id")}
    if typ=="fileChange":
        return {"type":"file_change","changes":[{"path":c["path"]} for c in item.get("changes",[]) if "path" in c]}
    if typ=="collabAgentToolCall":
        return {"type":"collab_tool_call","tool":item.get("tool"),"id":item.get("id"),
                "agents_states":item.get("agentsStates") or {}}


class Turn:
    agent="Codex"
    patience=60
    parse=staticmethod(json.loads)

    def __init__(self,proc,db):
        self.proc,self.db=proc,db
        self.events=queue.Queue()
        self.seq=0
        self.inflight={}
        self.prompts={}
        self.notices={}
        self.sid=self.turn=None
        self.done=False
        self.allow=True
        self.last_check=0
        db.executescript("""
            CREATE TABLE current_turn(sid TEXT NOT NULL,turn TEXT NOT NULL);
            CREATE TABLE requests(ticket TEXT PRIMARY KEY,turn TEXT NOT NULL,content TEXT,
                                  deadline REAL NOT NULL,state TEXT NOT NULL);
            CREATE TABLE prompts(key TEXT PRIMARY KEY,sid TEXT,turn TEXT,questions TEXT,
                                 state TEXT,ticket TEXT UNIQUE,reply TEXT,deadline REAL);
        """)
        self.reader=threading.Thread(target=self.read,daemon=True)
        self.reader.start()

    def read(self):
        # Never hold BufferedReader's lock while waiting for EOF. A Windows child
        # can inherit stdout and outlive the app server, delaying the next job.
        try:
            descriptor=self.proc.stdout.fileno()
            pending=bytearray()
            if os.name=="nt":
                import _winapi,msvcrt
                handle=msvcrt.get_osfhandle(descriptor)
            while not self.done:
                if os.name=="nt" and not _winapi.PeekNamedPipe(handle,0)[0]:
                    if self.proc.poll() is not None:
                        break
                    time.sleep(.025)
                    continue
                chunk=os.read(descriptor,65536)
                if not chunk:
                    break
                pending.extend(chunk)
                if b"\n" not in chunk:
                    continue
                *lines,pending=pending.split(b"\n")
                for raw in lines:
                    if raw.strip():
                        self.events.put(self.parse(raw))
        except (OSError,ValueError):
            pass
        finally:
            self.events.put(None)

    def write(self,obj):
        self.proc.stdin.write((json.dumps(obj,ensure_ascii=False)+"\n").encode("utf8"))
        self.proc.stdin.flush()

    def request(self,method,**params):
        self.seq+=1
        self.write(dict(id=self.seq,method=method,params=params))
        return self.seq

    def ask(self,method,**params):
        key=self.request(method,**params)
        end=time.monotonic()+self.patience
        while time.monotonic()<end:
            try:
                event=self.events.get(timeout=max(.05,end-time.monotonic()))
            except queue.Empty:
                break
            if event is None:
                raise RuntimeError(self.agent+" 服务在初始化时退出。")
            if event.get("id")==key and not event.get("method"):
                if "error" in event:
                    raise RuntimeError(method+" · "+str(event["error"].get("message","请求失败"))[:350])
                return event["result"]
            self.consume(event)
        raise RuntimeError("等待 "+self.agent+" 启动超时。")

    def start(self,folder,resume,text,images=()):
        self.ask("initialize",clientInfo={"name":"workbench_mobile","title":"Workbench","version":"2.0"})
        self.write({"method":"initialized","params":{}})
        scope=[str(p) for p in (folder/"files",folder/"inbox") if p.is_dir()]
        # Scope mid-turn questions to these interactive turns. The default CLI
        # otherwise rejects request_user_input outside Plan mode.
        options=dict(cwd=str(Path.cwd()),approvalPolicy="on-request",approvalsReviewer="auto_review",
                     sandbox="workspace-write",config={"sandbox_workspace_write.writable_roots":scope,
                     "features.default_mode_request_user_input":True,"features.send_message_to_user_async":True})
        if resume:
            if not codex_live.THREAD_ID.fullmatch(resume):
                raise RuntimeError("无效的 Codex 线程。")
            data=self.ask("thread/resume",threadId=resume,excludeTurns=True,**options)
        else:
            data=self.ask("thread/start",**options)
        self.sid=data["thread"]["id"]
        if (not codex_live.THREAD_ID.fullmatch(self.sid) or resume and self.sid!=resume
                or Path(data["cwd"].removeprefix("\\\\?\\"))!=Path.cwd()
                or data["sandbox"]["type"] not in ("workspaceWrite","readOnly")
                or data.get("approvalsReviewer") not in ("auto_review","guardian_subagent")):
            raise RuntimeError("Codex 工作目录、线程或权限与预期不一致。")
        output("thread.started",thread_id=self.sid)
        inputs=[dict(type="text",text=text,text_elements=[]),*(dict(type="localImage",path=p) for p in images)]
        turn=self.ask("turn/start",threadId=self.sid,input=inputs)["turn"]
        self.turn=turn["id"]
        if not codex_live.THREAD_ID.fullmatch(self.turn):
            raise RuntimeError("无法确认 Codex 轮次。")
        output("turn.started",model=data.get("model"))
        self.publish()

    def publish(self):
        with self.db:
            self.db.execute("DELETE FROM current_turn")
            if self.allow and self.turn and not self.done and not self.prompts:
                self.db.execute("INSERT INTO current_turn VALUES (?,?)",(self.sid,self.turn))

    def prompt(self,request_id,params):
        qs=params.get("questions")
        if (not self.turn or self.done or params.get("turnId")!=self.turn or params.get("threadId")!=self.sid
                or not isinstance(qs,list) or not 1<=len(qs)<=12 or request_id in self.prompts):
            return False
        questions=[]
        from workbench.transcript import clean
        for q in qs:
            if (not isinstance(q,dict) or q.get("isSecret") or not isinstance(q.get("question"),str)
                    or not isinstance(q.get("id"),str) or not q["id"] or len(q["id"])>256
                    or any(a["id"]==q["id"] for a in questions)):
                return False
            options=[]
            if not isinstance(q.get("options") or [],list) or len(q.get("options") or [])>32:
                return False
            for opt in q.get("options") or []:
                if (not isinstance(opt,dict) or not isinstance(opt.get("label"),str) or not opt["label"]
                        or clean(opt["label"])!=opt["label"] or len(opt["label"])>1024):
                    return False
                options.append(dict(label=opt["label"],description=clean(str(opt.get("description") or ""))[:2048]))
            questions.append(dict(id=q["id"],header=clean(str(q.get("header") or ""))[:200],
                               question=clean(q["question"])[:8192],isOther=bool(q.get("isOther")),options=options))
        key=secrets.token_hex(16)
        self.prompts[request_id]=(key,questions)
        with self.db:
            self.db.execute("INSERT INTO prompts(key,sid,turn,questions,state) VALUES (?,?,?,?,'open')",
                          (key,self.sid,self.turn,json.dumps(questions)))
        self.publish()
        return True

    def answer(self):
        for rid,(key,questions) in self.prompts.items():
            with self.db:
                row=self.db.execute("""UPDATE prompts SET state='sending' WHERE key=? AND state='waiting'
                                     AND turn=? RETURNING reply,deadline""",(key,self.turn)).fetchone()
                if not row:
                    continue
                self.db.execute("UPDATE prompts SET reply=NULL WHERE key=?",(key,))
                reply=_answer_payload(questions,json.loads(row[0]))
                if not reply or row[1]<time.time():
                    self.db.execute("UPDATE prompts SET state='open',ticket=NULL WHERE key=?",(key,))
                    continue
            self.write({"id":rid,"result":reply})

    def drain(self):
        if self.prompts and not self.done:
            self.answer()
            return
        if not self.allow or self.done or not self.turn:
            return
        req=self.db.execute("SELECT ticket,content,deadline FROM requests WHERE state='waiting' AND turn=? ORDER BY rowid LIMIT 1",
                            (self.turn,)).fetchone()
        if not req:
            return
        ticket,raw,limit=req
        with self.db:
            if not self.db.execute("UPDATE requests SET state='sending',content=NULL WHERE ticket=? AND state='waiting'",
                                   (ticket,)).rowcount:
                return
        if limit<time.time():
            self.finish_request(ticket,"rejected")
            return
        text,images=json.loads(raw)
        params=codex_live.steer_params(self.sid,self.turn,text,ticket,images)
        key=self.request("turn/steer",**params)
        self.inflight[key]=(ticket,text)

    def finish_request(self,ticket,state):
        with self.db:
            self.db.execute("UPDATE requests SET state=?,content=NULL WHERE ticket=?",(state,ticket))

    def consume(self,event):
        method=event.get("method")
        key=event.get("id")
        if method and key is not None:
            if method=="item/tool/requestUserInput" and self.prompt(key,event.get("params") or {}):
                return
            # Permission grants and password collection are not text questions.
            self.write({"id":key,"error":{"code":-32601,"message":"Interactive approvals are not supported by this client"}})
            return
        if key in self.inflight:
            ticket,text=self.inflight.pop(key)
            accepted=(event.get("result") or {}).get("turnId")==self.turn and "error" not in event
            if accepted:
                output("workbench.steered",text=text)
            self.finish_request(ticket,"steered" if accepted else "rejected" if "error" in event else "unknown")
            return
        p=event.get("params") or {}
        if not self.sid or p.get("threadId")!=self.sid:
            return
        if method=="turn/started" and self.turn is None:
            self.turn=(p.get("turn") or {}).get("id")
        if method=="serverRequest/resolved":
            record=self.prompts.pop(p.get("requestId"),None)
            if record:
                with self.db:
                    self.db.execute("""UPDATE prompts SET state=CASE WHEN state='sending' THEN 'answered'
                                        ELSE 'rejected' END,reply=NULL,questions=NULL WHERE key=?""",(record[0],))
                self.publish()
        if method=="thread/status/changed":
            st=p.get("status") or {}
            self.allow=st.get("type")=="active" and not st.get("activeFlags")
            self.publish()
        if method=="item/completed" and p.get("turnId")==self.turn:
            public=translate(p.get("item") or {},self.notices)
            if public:
                output("item.completed",item=public,timestamp=int(time.time()))
        if method=="turn/completed" and (p.get("turn") or {}).get("id")==self.turn:
            turn=p["turn"]
            self.done=True
            if turn.get("status")=="completed":
                output("turn.completed")
            else:
                msg=(turn.get("error") or {}).get("message") or "本轮被中断。"
                output("turn.failed",error={"message":msg})

    def run(self):
        while not self.done:
            try:
                event=self.events.get(timeout=.12)
                if event is None:
                    raise RuntimeError(self.agent+" 进程已退出，未收到本轮完成回执。")
                self.consume(event)
            except queue.Empty:
                pass
            if time.monotonic()-self.last_check>.1:
                self.last_check=time.monotonic()
                self.drain()

    def close(self):
        self.done=True
        if os.name=="nt":
            self.reader.join(.3)
        self.publish()
        with self.db:
            self.db.execute("""UPDATE prompts SET state=CASE WHEN state='sending' THEN 'unknown' ELSE 'rejected' END,
                             reply=NULL,questions=NULL WHERE state IN ('open','waiting','sending')""")
            self.db.execute("UPDATE requests SET state='rejected',content=NULL WHERE state='waiting'")
            self.db.execute("UPDATE requests SET state='unknown',content=NULL WHERE state='sending'")


def main(db_path,resume,program):
    content=json.loads(sys.stdin.buffer.read())
    with closing(sqlite3.connect(db_path,timeout=2)) as db:
        with subprocess.Popen([*program,"app-server","--stdio"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,creationflags=agents.NO_WINDOW) as proc:
            try:
                worker=Turn(proc,db)
                try:
                    worker.start(db_path.parent,None if resume=="-" else resume,content["text"],content["images"])
                    worker.run()
                finally:
                    worker.close()
            finally:
                proc.stdin.close()
                try:
                    proc.wait(4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__=="__main__":
    try:
        main(Path(sys.argv[1]),sys.argv[2],sys.argv[3:])
    except Exception as exc:
        output("turn.failed",error={"message":str(exc)[:420] or type(exc).__name__})
        sys.exit(1)
