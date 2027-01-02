"""Phone project view, job-scoped console and verified native CLI delivery."""
from __future__ import annotations

import hashlib
import json
import secrets
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

import psutil
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from . import agents, codex_live, live_worker, terminal_pad
from .access import through_tailscale
from .catalog import GENERAL, list_projects
from .errors import JobError
from .exchange import Exchange, checked_folder
from .jobs import MAX_TEXT, RESTING
from .transcript import clean, entry, matches, read_page
from .windows import Windows
from native_desk import NativeControl
from .activity import Activity
from .question_state import QuestionBook, outdated
from .cli_models import label, model_info
from .reviews import Reviews, ID as REVIEW_ID

THREAD_ID = codex_live.THREAD_ID
JOB_ID = re.compile(r"[a-f0-9]{12}")
Mode = Literal["all", "chat", "terminal", "review", "notice"]


class Stamp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=80)


class ReceiptQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,64}$")


UploadId=Annotated[str,Field(pattern=r"^[a-f0-9]{24}$")]


class Prompt(ReceiptQuery):
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    attachments:list[UploadId]=Field(default_factory=list,max_length=20)


class Transfer(ReceiptQuery,Stamp):
    attachments:list[UploadId]=Field(min_length=1,max_length=20)


class Launch(Prompt):
    project: str = Field(min_length=1, max_length=255)
    agent: str = Field(min_length=1, max_length=20)


class OpenTerminal(ReceiptQuery):
    project:str=Field(min_length=1,max_length=255)
    agent:Literal["codex","claude","kimi","gemini"]


class Send(Prompt, Stamp):
    action: Literal["send", "copy", "steer", "redirect"] = "send"
    turn_token: str | None = Field(default=None, min_length=1, max_length=80)
    bundle: str | None = Field(default=None,pattern=r"^[a-f0-9]{16}$")
    reply_to: str | None = Field(default=None,pattern=r"^[a-f0-9]{32}$")
    reply_slots: list[StrictInt] | None = Field(default=None,min_length=1,max_length=64)


class Close(ReceiptQuery, Stamp):
    confirm: str = Field(min_length=1,max_length=80)


class Answer(ReceiptQuery, Stamp):
    question:str=Field(pattern=r"^[a-f0-9]{32}$")
    answers:list[Annotated[str,Field(min_length=1,max_length=4096)]]=Field(min_length=1,max_length=12)


class KeyPress(ReceiptQuery,Stamp):
    key:str=Field(pattern=r"^[a-z_]{1,20}$")
    text:str=Field(default="",max_length=1500)
    frame:str=Field(pattern=r"^[a-f0-9]{48}$")


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class Receipts:
    """Reserve BEFORE dispatch. A crash after external delivery is ambiguous and must never auto-resend."""
    def __init__(self, data):
        self.file = data / "pc-receipts.sqlite"
        self.boot = secrets.token_hex(8)
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts (ticket TEXT PRIMARY KEY, fingerprint TEXT, result TEXT, at REAL, boot TEXT)")

    def lookup(self, ticket):
        """A read-only check, including when the original thread has disappeared."""
        with closing(sqlite3.connect(self.file, timeout=5)) as db:
            row = db.execute("SELECT result,at,boot FROM receipts WHERE ticket=?", (ticket,)).fetchone()
        if not row:
            return {"status": "missing"}
        result, at, boot = row
        if result:
            return json.loads(result)
        return {"status": "pending" if boot == self.boot and time.time() - at < 60 else "unknown"}

    def once(self, target, body, send):
        # Preserve the identity of normal sends across a mobile service upgrade.
        tagged=getattr(body,"reply_to",None)
        omitted={key for key in ("reply_to","reply_slots") if getattr(body,key,None) is None}
        fingerprint = digest([target, body.model_dump(exclude=omitted)])
        with closing(sqlite3.connect(self.file, timeout=5)) as db:
            with db:
                added = db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, NULL, ?, ?)",
                                   (body.ticket, fingerprint, time.time(), self.boot)).rowcount
                if not added:
                    old, result, at, boot = db.execute("SELECT fingerprint,result,at,boot FROM receipts WHERE ticket=?",
                                                  (body.ticket,)).fetchone()
                    if old != fingerprint:
                        raise HTTPException(409, "This ticket was already used for a different request.")
                    return json.loads(result) if result else {"key": target, "status": "pending" if boot == self.boot and time.time()-at < 60 else "unknown"}
            try:
                result = send()
            except (JobError, HTTPException, KeyError):
                # These are definitive rejections before delivery. A corrected request can be made.
                with db:
                    if tagged:
                        QuestionBook.release(db,body.ticket)
                    db.execute("DELETE FROM receipts WHERE ticket=?", (body.ticket,))
                raise
            except (OSError, subprocess.SubprocessError):
                result = {"key":target, "status":"unknown"}
            with db:
                db.execute("UPDATE receipts SET result=? WHERE ticket=?", (json.dumps(result), body.ticket))
                # "blocked" is a stored, unstarted turn. A manual retry
                # includes it. Releasing its questions could send them twice.
                if tagged and result.get("status")=="rejected":
                    QuestionBook.release(db,body.ticket)
            return result


def available():
    return [a for a in agents.AGENTS if shutil.which(agents._program(a)[0])]


def queue_args(sid, text):
    if not THREAD_ID.fullmatch(sid):
        raise ValueError("A thread UUID is required")
    return [*codex_live.program(), "queue", "--thread", sid, "--message=" + text]


def queue_codex(sid, text):
    # No --resume: don't start another writer. A queued message isn't an acknowledgement by the agent.
    proc = subprocess.Popen(queue_args(sid, text), env=agents.child_env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=agents.NO_WINDOW)
    try:
        out, _ = proc.communicate(timeout=45)
    except subprocess.TimeoutExpired:
        agents.kill_tree(proc.pid)
        return "unknown"
    if not proc.returncode and sid.encode() in out:
        return "queued"
    return "unknown" if not proc.returncode else "rejected"


def _version(row):
    if "state" in row:  # job sessions live across multiple short-lived CLI processes
        return digest([row["id"], row["agent"], row["project"], row.get("cwd"), row.get("generation") or 0])[:24]
    return digest([row.get(k) for k in ("id", "agent", "path", "pid", "started", "binding")])[:24]


def _check(row, version):
    if _version(row) != version:
        raise HTTPException(409, "会话已变更。请刷新后核对项目和接收方。")


def _target(key):
    kind, _, sid = key.partition("-")
    if kind in ("native","tty") and re.fullmatch(r"[a-f0-9]{32}",sid):
        return kind,sid
    if kind == "archive" and REVIEW_ID.fullmatch(sid):
        return kind, sid
    if kind == "job" and JOB_ID.fullmatch(sid):
        return kind, sid
    if kind in agents.AGENTS and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}", sid):
        return kind, sid
    raise HTTPException(404, "Unknown session.")


class Desk:
    def __init__(self, settings, jobs, sessions):
        self.settings, self.jobs, self.sessions = settings, jobs, sessions
        self.windows = Windows(settings)
        self.reviews = Reviews(settings)
        self.receipts = Receipts(settings.data_dir)
        self.book = QuestionBook(self.receipts)
        jobs.on_withdraw=self.book.withdraw
        self.activity = Activity(settings.root, sessions,self.book)
        self.native = NativeControl(self)
        self.pad=terminal_pad.Pad(self)
        self._open_lock=threading.Lock()
        self.exchange = Exchange(settings.data_dir,jobs.uploads)
        self.available = available
        self.queue_codex = queue_codex
        self._nonce = secrets.token_hex(32)

    def _window(self, job_id):
        try:
            return self.windows.open(job_id, _version(self.jobs.pc_identity(job_id)))
        except (OSError, ValueError, psutil.Error, subprocess.SubprocessError):
            return "failed"

    def _project(self, path):
        if not path:
            return "未识别目录", ""
        folder = Path(path)
        try:
            parts = folder.relative_to(self.settings.root).parts
            if not parts:
                return GENERAL, str(folder)
            return parts[0], str(self.settings.root / parts[0])
        except ValueError:
            return folder.name or path, str(folder)

    def _job_model(self,job,turn=None):
        n = len(job["turns"]) if isinstance(job.get("turns"),list) else job.get("rounds",0)
        active = turn if turn is not None else n
        if not isinstance(active,int) or active<1 or active>n:
            return {}
        row = job["turns"][active-1] if "turns" in job else {}
        agent = row.get("agent") or job["agent"]
        try:
            path = (self.jobs.history.log(job["id"],active) if job.get("primary") else
                    self.settings.data_dir/"jobs"/job["id"]/f"turn-{active}.out")
            meta = model_info(agent,path)
        except (HTTPException, OSError, TypeError, ValueError):
            return {}
        if not meta and active==n and job.get("session_id"):
            log = getattr(self.sessions,"_logs",{}).get((agent,job["session_id"]))
            if log:
                meta = model_info(agent,log,job["session_id"])
        return meta or label(row.get("requested_model") or (job.get("requested_model") if active==n else None), "requested")

    def _job(self, job):
        project = job["project"] or "未选项目"
        blocked = job.get("state") == "failed" and (job.get("error") or "").startswith("项目保护 · ")
        folder = self._project(job["cwd"])[1] if job.get("cwd") else str(self.settings.root / project)
        window = self.windows.status(job["id"], _version(job))
        last = (job.get("now") or job["text"]) if "now" in job else job["text"]
        lead = (job.get("lead") or {}).get("agent")
        return {**self._job_model(job), **(job.get("notices") or {}), "primary": bool(job.get("primary")), "key": "job-" + job["id"], "job_id": job["id"], "type": "job", "project": project,
                "path": folder, "agent": job["agent"], "title": clean(job["title"])[:160], "status": "blocked" if blocked else job["state"],
                "active": job["state"] not in RESTING or window != "closed", "window": window,
                "can_send": bool(not blocked and not job.get("primary") and job["agent"] and job["state"] != "needs_choice"), "can_copy": False, "lead": lead,
                "updated": job["updated"], "summary": clean(last)[:220], "version": _version(job),
                "waiting": len(job["waiting"]) if isinstance(job.get("waiting"), list) else job.get("waiting", 0)}

    def _session(self, s):
        agent, sid = s["agent"], s.get("id")
        project, folder = self._project(s.get("path"))
        direct = (agent == "codex" and bool(THREAD_ID.fullmatch(sid or "")) and s.get("binding") in ("explicit", "loaded")
                  and not s.get("stale") and not s.get("background"))
        return {"key": f"{agent}-{sid}" if sid else None, "type": "session", "agent": agent,
                "title": clean(s.get("title") or project)[:160], "status": s["status"], "project": project, "path": folder,
                "updated": s.get("updated") or 0, "summary": clean(s.get("last") or "")[:220], "active": True,
                "can_send": direct, "can_copy": bool(sid and s.get("can_copy") and not s.get("stale")),
                "live_project": s.get("live_project"), "background": s.get("background", False), "version": _version(s), "binding": s.get("binding"),
                "stale": bool(s.get("stale"))}

    @staticmethod
    def _tty_id(peer):
        return digest(["terminal",peer["agent"],peer["child"],peer["child_born"],peer["cwd"]])[:32]

    def _tty(self,sid):
        for row in self.sessions.list():
            if row.get("id"):
                continue
            peer=terminal_pad.desktop_peer(row,self.settings.root)
            if peer and self._tty_id(peer)==sid:
                return row,peer
        raise HTTPException(404,"这个终端已切换或已建立会话，请返回项目列表。")

    def _terminal_controls(self,data,peer):
        if peer:
            data.update(can_terminal=True,can_close=True,
                        close_token=self.pad.close_token(data["key"],data["version"],peer))

    def _prior_questions(self,job,data,detail=False,include_items=False):
        if job.get("primary") or job.get("agent")!="codex" or not job.get("session_id"):
            return
        for n in reversed(job.get("prior_question_turns",())):
            try:
                self.activity.managed(self.settings.data_dir,job["id"],n).prior_questions(
                    data,job["session_id"],detail,include_items,job.get("reply_delivery"))
            except OSError:
                continue

    def index(self):
        rows = self.jobs.pc_rows()
        visible = [j for j in rows if not j["away"] or j["state"] not in RESTING]
        managed = {(j["agent"], j["session_id"]) for j in visible if j["session_id"]}
        items = [self._job(j) for j in visible]
        for item,j in zip(items,visible):
            if item["agent"]=="codex" and not item["primary"] and item.get("notice_count") and j.get("rounds"):
                try:
                    self.activity.managed(self.settings.data_dir,j["id"],j["rounds"]).managed_notices(
                        item,delivery=j.get("reply_delivery"))
                except OSError:
                    pass
            self._prior_questions(j,item)
        for item in items:
            if item["agent"] not in ("codex","gemini") or item["primary"] or item["status"]!="running":
                continue
            job=self.jobs.pc_job(item["job_id"])
            if not job or not job.get("session_id") or job.get("cancel") or job.get("redirect"):
                continue
            path=live_worker.mailbox(self.settings.data_dir/"jobs",job)
            pending=live_worker.pending_questions(path,job["session_id"])
            if pending:
                item["prompt_count"]=sum(len(p["questions"]) for p in pending)
                if any(q.get("kind")=="permission" for p in pending for q in p["questions"]):
                    item["prompt_kind"]="permission"
        archives, invalid = self.reviews.index()
        items.extend(archives)
        native,external=self.native.index(self.sessions.list())
        items.extend(native)
        for s in external:
            if (s["agent"], s["id"]) not in managed:
                item={**self._session(s), **self.activity.summary(s)}
                peer=terminal_pad.desktop_peer(s,self.settings.root)
                if peer:
                    item["can_terminal"]=True
                    if not item.get("key"):
                        item["key"]="tty-"+self._tty_id(peer)
                items.append(item)
        groups = {}
        for item in sorted(items, key=lambda x: (not x["active"], -x["updated"])):
            key = (item["path"].casefold(), item["project"].casefold())
            group = groups.setdefault(key, {"name": item["project"], "path": item["path"], "items": []})
            group["items"].append(item)
        return {"projects": list(groups.values()), "agents": self.available(), "invalid_archives": invalid,
                "interactive":getattr(self.native.registry,"available",lambda:[])()}

    def _related(self, target, session_id=None, agent=None):
        related = []
        for job in self.jobs.pc_rows():
            lead = job.get("lead") or {}
            if (lead.get("job") and "job-" + lead["job"] == target or
                    (session_id and lead.get("session") == session_id and lead.get("agent") == agent)):
                related.append(self._job(job))
        if session_id:
            related.extend(self.reviews.index(session=session_id, agent=agent)[0])
        return related

    def _known(self, agent, sid, fresh=False):
        row, log = self.sessions.locate(sid, agent, fresh=fresh)
        if not row or not log:
            raise HTTPException(404, "该会话已关闭或记录不可用。")
        return row, log

    def _receiver(self,target,*,fresh=True):
        kind,sid=_target(target)
        if kind=="native":
            reg=self.native._current(sid)
            from native_desk import _version as native_version
            folder=reg["cwd"]
            version=native_version(reg)
        elif kind=="tty":
            row,peer=self._tty(sid)
            folder=peer["cwd"]
            version=_version(row)
        elif kind=="job":
            job=self.jobs.pc_job(sid)
            if not job or job.get("primary") or not job.get("project"):
                raise HTTPException(409,"没有可用的接收任务。")
            folder=job.get("cwd") or self.settings.root/job["project"]
            version=_version(job)
        elif kind in agents.AGENTS:
            row,log=self._known(kind,sid,fresh=fresh)
            if row.get("stale") or not log.is_file() or self.jobs.owns_session(kind,sid):
                raise HTTPException(409,"请从实际运行的会话发送文件。")
            folder=row.get("path")
            version=_version(row)
        else:
            raise HTTPException(409,"归档记录不能收发文件。")
        verified=checked_folder(self.settings.root,folder)
        if not verified:
            raise HTTPException(409,"无法确认正在使用的项目目录。")
        return version,verified

    def transfer(self,target,body):
        def go():
            version,folder=self._receiver(target)
            if version!=body.version:
                raise HTTPException(409,"接收窗口已改变，文件未投递。")
            return self.exchange.store(target,version,folder,body.attachments)
        return self.receipts.once("files:"+target,body,go)

    def _attachments(self,data,folder):
        if data.get("primary") or data.get("stale"):
            return
        location=checked_folder(self.settings.root,folder)
        if location:
            data.update(can_files=True,shared_files=self.exchange.list(data["key"],data["version"],location))
            if data.get("items"):
                data["pictures"]=self.exchange.pictures(data["key"],data["version"],location,data["items"])

    def _bundle(self,target,body,version,text):
        if not body.bundle:
            return text,[]
        key,folder=self._receiver(target)
        if key!=version:
            raise HTTPException(409,"接收窗口已改变，未发送附件。")
        return self.exchange.message(target,key,folder,body.bundle,text,native=target.startswith("native-"))

    def _job_controls(self, job):
        if job.get("primary"):
            return {}
        version=_version(job)
        window=self.windows.instance(job["id"],version)
        active=job["state"] not in RESTING
        turns=job.get("turns") or []
        identity=[self._nonce,version,len(turns),turns[-1].get("started") if turns else None,
                  job["state"],job.get("session_id"),job.get("cancel"),job.get("redirect"),
                  [w["id"] for w in job.get("waiting",[])]]
        result={"can_close":bool(active or window), "can_steer":False, "can_redirect":False,
                "closing":bool(active and job.get("cancel")), "control_version":1}
        if result["can_close"]:
            result["close_token"]=digest(["close",identity,window])
        if job["state"]=="running" and turns and not job.get("cancel") and not job.get("redirect"):
            result.update(can_interrupt=True,interrupt_token=digest(["interrupt-round",identity]))
        if (job["state"]=="running" and job.get("session_id") and not job.get("cancel")
                and not job.get("redirect") and turns):
            prompts=live_worker.pending_questions(live_worker.mailbox(self.settings.data_dir/"jobs",job),job["session_id"])
            if prompts:
                result.update(prompts=prompts)
                return result
            if turns[-1].get("control") and job["agent"]=="codex":
                channel=live_worker.channel(self.settings.data_dir/"jobs",job)
                if channel:
                    result.update(can_steer=True,turn_token=digest(["inflight",identity[:-1],channel[1]]))
            else:
                result.update(can_redirect=True,turn_token=digest(["redirect",identity]))
        return result

    def answer(self,target,body):
        def go():
            kind,sid=_target(target)
            job=self.jobs.pc_job(sid) if kind=="job" else None
            if (not job or job.get("primary") or job.get("state")!="running" or job.get("cancel")
                    or job.get("redirect") or job.get("agent") not in ("codex","gemini") or not job.get("session_id")):
                raise HTTPException(409,"问题已结束，请刷新。")
            _check(job,body.version)
            path=live_worker.mailbox(self.settings.data_dir/"jobs",job)
            state=live_worker.reply_to_question(path,job["session_id"],body.question,body.ticket,body.answers)
            return {"key":target,"status":state}
        return self.receipts.once("answer:"+target,body,go)

    def _thread_controls(self,row):
        if (row.get("agent")!="codex" or row.get("binding") not in ("loaded","explicit")
                or row.get("status")!="working" or not self._session(row)["can_send"]):
            return {}
        turn=codex_live.live_turn(row["id"],row["path"])
        if not turn:
            return {}
        return {"turn_token":digest([self._nonce,"steer",_version(row),turn]),"can_steer":True,
                "can_interrupt":True,"interrupt_token":digest([self._nonce,"interrupt",_version(row),turn]),
                "_turn":turn}

    def close(self,target,body,*,interrupt=False):
        def go():
            kind,sid=_target(target)
            if kind=="native" and not interrupt:
                return self.native.close(sid,body)
            if (kind in agents.AGENTS or kind=="tty") and not interrupt:
                return self.pad.close(target,body)
            if kind=="codex" and interrupt:
                row,log=self._known(kind,sid,fresh=True)
                _check(row,body.version)
                if self.jobs.owns_session(kind,sid) or not log.is_file():
                    raise HTTPException(409,"请回到对应任务操作。")
                cap=self._thread_controls(row)
                if body.confirm!=cap.get("interrupt_token"):
                    raise HTTPException(409,"本轮已结束或已切换，未中断其他轮次。")
                result=codex_live.live_turn(sid,row["path"],turn=cap["_turn"],interrupt=True)
                return {"key":target,"status":result}
            if kind!="job":
                raise HTTPException(409,"无法安全地关闭这个窗口。")
            job=self.jobs.pc_job(sid)
            if not job or job.get("primary"):
                raise HTTPException(409,"请回到原工作台管理任务。")
            _check(job,body.version)
            instance=self.windows.instance(sid,body.version)
            controls=self._job_controls(job)
            if interrupt:
                if not controls.get("can_interrupt") or body.confirm!=controls.get("interrupt_token"):
                    raise HTTPException(409,"这一轮或队列已变化，请重新确认。")
                return {"key":target,"status":self.jobs.pc_control(job,interrupt=True)}
            if body.confirm!=controls.get("close_token"):
                raise HTTPException(409,"任务、窗口或排队消息已变化，请重新确认。")
            state=self.jobs.pc_control(job,close=lambda:self.windows.close(sid,body.version,instance))
            return {"key":target,"status":state}
        return self.receipts.once(("interrupt:" if interrupt else "close:")+target,body,go)

    def detail(self, target, *, mode="all", before=None, turn=None, console=False):
        kind, sid = _target(target)
        try:
            if kind == "native":
                data=self.native.detail(sid,mode,before)
                self._attachments(data,data.get("cwd"))
                return data
            if kind=="tty":
                row,peer=self._tty(sid)
                data={**self._session(row),"key":target,"cwd":peer["cwd"],"items":[],"related":[],"before":None}
                self._terminal_controls(data,peer)
                self._attachments(data,peer["cwd"])
                return data
            if kind == "archive":
                return self.reviews.detail(sid, mode, turn)
            if kind == "job":
                job = self.jobs.pc_job(sid)
                if not job:
                    raise KeyError(sid)
                data = self._job(job)
                data.update(self._job_controls(job))
                data.update(self._job_page(job, mode, before, turn))
                if ((data.get("turn_agent") or job["agent"])=="codex" and not job.get("primary")
                        and data.get("turn") and (data.get("notice_count") or any(it.get("notice") for it in data["items"]))):
                    try:
                        self.activity.managed(self.settings.data_dir,sid,data["turn"]).managed_notices(
                            data,True,history=turn is not None,delivery=job.get("reply_delivery"))
                    except OSError:
                        pass
                if turn is None:
                    self._prior_questions(job,data,True,mode=="notice" and not before)
                if data.get("prompts"):
                    # The interactive prompt takes priority. No submission token while blocked.
                    data.pop("reply_tokens",None)
                if turn is not None:
                    data.pop("model",None)
                    data.pop("model_source",None)
                    data.update(self._job_model(job,turn))
                for it in data.get("items",[]):
                    if it.get("direction")=="out" or it.get("who")=="assistant":
                        it.update({k:data[k] for k in ("model","model_source") if k in data})
                if not console:
                    data["related"] = self._related(target, job.get("session_id"), job.get("agent"))
                    if not job.get("primary") and job.get("project"):
                        self._attachments(data,job.get("cwd") or self.settings.root/job["project"])
            else:
                row, log = self._known(kind, sid)
                data = self._session(row)
                if self.jobs.owns_session(kind, sid):
                    data["can_send"] = False
                elif data["can_send"]:
                    controls=self._thread_controls(row)
                    controls.pop("_turn",None)
                    data.update(controls)
                data.update(self.activity.page(row, log, before=before, mode=mode))
                data.update(related=self._related(target, sid, kind), cwd=row.get("path"))
                if not self.jobs.owns_session(kind,sid):
                    self._attachments(data,row.get("path"))
                    self._terminal_controls(data,terminal_pad.desktop_peer(row,self.settings.root))
        except ValueError:
            raise HTTPException(400, "记录页码无效。") from None
        return data

    def _job_page(self, j, mode, before, turn):
        total = len(j["turns"])
        n = total if turn is None else turn
        if turn is not None and not 1 <= turn <= total:
            raise HTTPException(404, "Unknown round.")
        if not n:
            first = entry("chat", j["text"], who="user", id="q")
            return {"turn":0, "turns":0, "items":[first] if first and matches(first, mode) else [], "before":None}
        t = j["turns"][n-1]
        agent = t.get("agent") or j["agent"]
        path = (self.jobs.history.log(j["id"], n) if j.get("primary") else
                self.settings.data_dir / "jobs" / j["id"] / f"turn-{n}.out")
        page = read_page(path, agent, mode=mode, before=before, managed=True)
        items = page["items"]
        lead = (j.get("lead") or {}).get("agent")
        def add(code, text, *, at_start=False, kind="chat", **kwargs):
            item = entry(kind, text, id=code, **kwargs)
            if item and matches(item, mode):
                items.insert(0 if at_start else len(items), item)
        if not page["before"]:
            if lead and t.get("by") == "lead":
                add("q", t["text"], at_start=True, kind="review", peer=lead, direction="in")
            else:
                add("q", t["text"], at_start=True, who="user")
        if not before:
            words = t["answer"] or t["said"]
            if words and mode in ("all", "chat"):
                # Claude and Gemini can emit both an assistant message and an identical final result.
                final = clean(words)[:16000]
                repeated = [i for i, item in enumerate(items) if item.get("who") == "assistant" and item["text"] == final]
                for i in reversed(repeated if (lead and mode=="all") else repeated[:-1]):
                    items.pop(i)
            if lead:
                add("a", words, kind="review", peer=lead, direction="out", time=t.get("ended"))
            elif words and not any(i["kind"] == "chat" and i["text"] == clean(words)[:16000] for i in items):
                add("a", words, who="assistant")
            if n == total:
                if lead and j.get("approved"):
                    add("ok", j["approved"]["text"], kind="review", peer=lead, direction="in", approved=True)
                if j.get("error"):
                    add("error", j["error"], kind="error")
                for w in j.get("waiting", []):
                    add("pending-" + w["id"], w["text"], who="user", pending=True)
        for e in items:
            e["id"] = f"{n}:" + e["id"]
        return {**page, **(t.get("notices") or {}), "turn": n, "turns": total, "turn_agent": agent}

    def interactive(self,body):
        def go():
            with self._open_lock:
                reg=self.native.registry
                project=next((p for p in list_projects(self.settings.root) if p.name==body.project),None)
                if (not project or project.name==GENERAL or project.path.resolve().parent!=self.settings.root.resolve()
                        or project.path.is_symlink() or project.path.is_junction()):
                    raise JobError("请选择当前电脑上的项目。")
                if body.agent not in getattr(reg,"available",lambda:[])():
                    raise JobError("没有找到这个 CLI 的原生入口。")
                if any((j.get("project") or "").casefold()==body.project.casefold() and j.get("state") not in RESTING
                       for j in self.jobs.pc_rows()):
                    raise JobError("这个项目已有任务在运行。")
                self.sessions.check_launch({"project":body.project,"agent":body.agent})
                record=reg.launch(project.path,body.agent)
                if not record:
                    return {"status":"unknown","key":""}
                return {"status":"accepted","key":"native-"+record["id"]}
        return self.receipts.once("open-terminal",body,go)

    def new(self, body):
        def go():
            project = next((p for p in list_projects(self.settings.root) if p.name == body.project), None)
            if (not project or project.name == GENERAL or project.path.resolve().parent != self.settings.root.resolve()
                    or project.path.is_symlink() or project.path.is_junction()):
                raise JobError("请选择现有项目目录。")
            if body.agent not in self.available():
                raise JobError("电脑上找不到此 CLI。")
            job = self.jobs.submit(body.text, body.project, body.agent,attachments=body.attachments,
                                   ticket="pc-" + digest(["new",body.ticket])[:40])
            return self._created(job)
        return self.receipts.once("new", body, go)

    def _created(self, job):
        if job.get("state") == "failed" and (job.get("error") or "").startswith("项目保护 · "):
            return {"key":"job-"+job["id"], "status":"blocked"}
        return {"key":"job-"+job["id"], "status":"accepted", "window":self._window(job["id"])}

    def send(self, target, body):
        def go():
            kind, sid = _target(target)
            if body.reply_slots is not None and not body.reply_to:
                raise outdated()
            if body.reply_to and (kind not in ("codex","native","job") or
                    (body.action not in ("send","steer") and not (kind=="job" and body.action=="redirect"))):
                raise outdated()
            if (body.action in ("steer","redirect")) != bool(body.turn_token):
                raise HTTPException(409,"请重新确认发送模式及轮次。")
            if body.attachments and (kind!="job" or body.action not in ("send","redirect") or body.bundle):
                raise HTTPException(409,"请先把附件传到目标会话。")
            if kind == "native":
                if body.reply_to:
                    self.native.claim(sid,body)
                if body.bundle:
                    reg=self.native._current(sid)
                    from native_desk import _version as native_version
                    words,_=self._bundle(target,body,native_version(reg),body.text)
                    return self.native.send(sid,body.model_copy(update={"text":words}))
                return self.native.send(sid,body)
            if kind in ("archive","tty"):
                raise HTTPException(409, "归档记录仅供查看。")
            text = self.jobs._clean(body.text)
            if kind == "job":
                job = self.jobs.pc_job(sid)
                if not job:
                    raise KeyError(sid)
                _check(job, body.version)
                if job.get("primary"):
                    raise HTTPException(409, "请回到原工作台回复这条任务。")
                if body.reply_to:
                    if (job["agent"]!="codex" or not job.get("turns") or self._job_controls(job).get("prompts")):
                        raise outdated()
                    latest=len(job["turns"])
                    for n in (latest,*reversed(job.get("prior_question_turns",()))):
                        if n!=latest and not job.get("session_id"):
                            continue
                        try:
                            trace=self.activity.managed(self.settings.data_dir,sid,n)
                            if trace.try_claim(body.reply_to,text,body.ticket,slots=body.reply_slots,
                                               thread=job["session_id"] if n!=latest else None):
                                break
                        except OSError:
                            continue
                    else:
                        raise outdated()
                text,images=self._bundle(target,body,body.version,text)
                if body.action=="steer":
                    cap=self._job_controls(job)
                    channel=live_worker.channel(self.settings.data_dir/"jobs",job)
                    if not channel or not cap.get("can_steer") or body.turn_token!=cap["turn_token"]:
                        raise HTTPException(409,"这一轮已结束或正在等待确认。没有发送，也没有排队。")
                    result=live_worker.deliver(*channel,body.ticket,text,images)
                    return {"key":target,"status":result}
                if body.action=="redirect":
                    cap=self._job_controls(job)
                    if not cap.get("can_redirect") or body.turn_token!=cap.get("turn_token"):
                        raise HTTPException(409,"任务已切换，未中断新步骤。")
                    return {"key":target,"status":self.jobs.pc_control(job,redirect=(text,body.ticket,body.attachments))}
                if body.action != "send" or not self._job(job)["can_send"]:
                    raise HTTPException(409, "请先在任务页选择项目和代理。")
                self.jobs.pc_reply(job, text, body.ticket,attachments=body.attachments,images=images if job["agent"]=="codex" else ())
                after = self.jobs.pc_job(sid)
                if after and after.get("state") == "failed" and (after.get("error") or "").startswith("项目保护 · "):
                    return {"key":target, "status":"blocked"}
                return {"key":target, "status":"accepted"}
            row, log = self._known(kind, sid, fresh=True)
            _check(row, body.version)
            cap = self._session(row)
            if body.action == "copy" and not cap["can_copy"]:
                raise HTTPException(409, "此会话不允许新开副本，未发送指令。")
            if body.action == "copy" and cap["can_copy"]:
                return self._created(self.jobs.continue_session(row, text, ticket="pc-" + digest([target,body.ticket])[:40]))
            if body.action not in ("send","steer") or not cap["can_send"] or not log.is_file():
                raise HTTPException(409, "此终端没有可验证的原会话发送通道。")
            if self.jobs.owns_session(kind, sid):
                raise HTTPException(409, "此会话由 Workbench 管理，请回到对应任务发送。")
            if body.reply_to:
                self.activity.claim(row,log,body)
            text,images=self._bundle(target,body,body.version,text)
            if body.action=="steer":
                controls=self._thread_controls(row)
                if not controls.get("can_steer") or body.turn_token!=controls["turn_token"]:
                    raise HTTPException(409,"这一轮已经结束或状态已变化。未发送，也没有排队。")
                return {"key":target,"status":codex_live.live_turn(sid,row["path"],turn=controls["_turn"],
                                                                  text=text,ticket=body.ticket,images=images)}
            return {"key":target, "status":self.queue_codex(sid, text)}
        return self.receipts.once(target, body, go)


def add_desk(app, settings, jobs, sessions, locked):
    desk = app.state.desk = Desk(settings, jobs, sessions)

    @app.get("/api/pc", dependencies=locked)
    def index():
        return desk.index()

    @app.post("/api/pc", dependencies=locked)
    def start(body: Launch):
        return desk.new(body)

    @app.post("/api/pc/receipts/lookup", dependencies=locked)
    def receipt(body: ReceiptQuery):
        return desk.receipts.lookup(body.ticket)

    @app.post("/api/pc/open-terminal",dependencies=locked)
    def interactive(body:OpenTerminal):
        return desk.interactive(body)

    @app.get("/api/pc/{target}", dependencies=locked)
    def detail(target: str, mode: Mode = "all", before: str | None = None, turn: int | None = None):
        return desk.detail(target, mode=mode, before=before, turn=turn)

    @app.post("/api/pc/{target}", dependencies=locked)
    def send(target: str, body: Send):
        return desk.send(target, body)

    @app.post("/api/pc/{target}/close", dependencies=locked)
    def close(target: str, body: Close):
        return desk.close(target,body)

    @app.post("/api/pc/{target}/answer",dependencies=locked)
    def answer(target:str,body:Answer):
        return desk.answer(target,body)

    @app.get("/api/pc/{target}/screen",dependencies=locked)
    def screen(target:str):
        return desk.pad.screen(target)

    @app.post("/api/pc/{target}/key",dependencies=locked)
    def key(target:str,body:KeyPress):
        return desk.pad.key(target,body)

    @app.post("/api/pc/{target}/files",dependencies=locked)
    def transfer(target:str,body:Transfer):
        return desk.transfer(target,body)

    @app.get("/api/pc/{target}/files/{file_id}",dependencies=locked)
    def attachment(target:str,file_id:str,view:bool=False,thumb:bool=False):
        version,folder=desk._receiver(target,fresh=False)
        return desk.exchange.download(target,version,folder,file_id,view,thumb)

    @app.post("/api/pc/{target}/interrupt", dependencies=locked)
    def interrupt(target: str, body: Close):
        return desk.close(target,body,interrupt=True)

    @app.get("/api/pc/{target}/pictures/{identifier}",dependencies=locked)
    def picture(target:str,identifier:str,view:bool=False,thumb:bool=False):
        version,folder=desk._receiver(target,fresh=False)
        return desk.exchange.picture(target,version,folder,identifier,view,thumb)

    @app.post("/api/pc/{target}/window", dependencies=locked)
    def reopen(target: str, body: Stamp):
        kind, sid = _target(target)
        job = jobs.pc_job(sid) if kind == "job" else None
        if not job or job.get("primary"):
            raise HTTPException(404, "No managed terminal.")
        _check(job, body.version)
        return {"window":desk._window(sid)}

    def local(request: Request, job_id: str):
        identity = jobs.pc_identity(job_id)
        if (through_tailscale(request) or request.headers.get("origin") or not identity or
                not desk.windows.verify(job_id, request.headers.get("x-workbench-window"), _version(identity))):
            raise HTTPException(401, "Only this job's local console can use this endpoint.")

    @app.get("/api/terminal/{job_id}", dependencies=[Depends(local)])
    def snapshot(job_id: str):
        return desk.detail("job-" + job_id, console=True)

    @app.post("/api/terminal/{job_id}/receipt", dependencies=[Depends(local)])
    def console_receipt(job_id: str, body: ReceiptQuery):
        saved = desk.receipts.lookup(body.ticket)
        return saved if saved.get("key") == "job-" + job_id else {"status":"missing"}

    @app.post("/api/terminal/{job_id}", dependencies=[Depends(local)])
    def tell(job_id: str, body: Send):
        return desk.send("job-" + job_id, body)

    @app.post("/api/terminal/{job_id}/answer",dependencies=[Depends(local)])
    def answer_local(job_id:str, body:Answer):
        return desk.answer("job-"+job_id,body)
