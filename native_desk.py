"""Join the phone's existing signed-in Desk to private per-window channels.

Log discovery only supplies display metadata. A log path, provider session ID or a
similar project name can never select the destination of native terminal input.
"""
from __future__ import annotations
from hashlib import sha256
import hmac
import json
from pathlib import Path
import time
import unicodedata

from fastapi import HTTPException

from native_bridge import ID
from project_access import AGENT

REJECTIONS = {
    "changed":"窗口或电脑输入已变化，未发送。请核对后再发。",
    "occupied":"电脑正在输入或等待操作，未发送。",
    "invalid":"只支持一行普通消息。审批、斜杠命令和快捷键请在电脑操作。",
    "busy":"电脑界面正在变化，未发送。",
    "too_long":"消息超出电脑当前输入框宽度，请缩短或在电脑上加宽窗口。",
}


def _hash(values):
    return sha256(json.dumps(values,ensure_ascii=True).encode()).hexdigest()[:32]


def _matches(row,reg):
    return (row.get("agent")==reg["agent"] and not row.get("background") and not row.get("stale")
            and Path(row.get("path") or "")==Path(reg["cwd"]))


def _history(sessions,reg,rows):
    """Prefer OS process identity. Never merge histories of two ambiguous desktop windows."""
    same=[s for s in rows if _matches(s,reg)]
    mine=[s for s in same if s.get("pid")==reg["child"]]
    if len(mine)!=1:
        return None,None
    row=mine[0]
    if not row.get("id"):
        return row,None
    log=getattr(sessions,"_logs",{}).get((reg["agent"],row["id"]))
    if not log:
        return None,None
    if reg["agent"]!="claude":
        # For CLIs without a session->pid API, retain a separate read-only log
        # whenever concurrent processes or a previously existing file make it ambiguous.
        if any(x.get("pid") and x.get("pid")!=reg["child"] for x in same):
            return None,None
        try:
            stat=log.stat()
            if getattr(stat,"st_birthtime",stat.st_ctime) < reg["started"]-1:
                return None,None
        except OSError:
            return None,None
    return row,log


def _version(reg):
    return _hash([reg[k] for k in ("id","pid","born","child","child_born","agent","cwd","cli_version")])


def _token(reg,check,slot):
    # Never return the message key or OS process identifiers in an API response.
    return _hash([reg["key"],_version(reg),check.get("epoch"),check.get("capacity"),slot])


def _close_token(reg,slot):
    return _hash(["close",reg["key"],_version(reg),slot])


class NativeControl:
    def __init__(self,desk):
        self.desk=desk
        self.registry=getattr(desk.sessions,"native",None)

    def _show(self,reg,source):
        project,folder=self.desk._project(reg["cwd"])
        if source:
            item={**self.desk._session(source),**self.desk.activity.summary(source)}
        else:
            item=dict(agent=reg["agent"],title=AGENT[reg["agent"]]+" · "+project,
                      status="open",summary="",updated=reg["started"])
        return {**item,"key":"native-"+reg["id"],"type":"session","native":True,"active":True,
                "path":folder,"project":project,"live_project":project,"cli_version":reg["cli_version"],
                "input_state":"check" if reg["supported"] else "version","can_terminal":reg["supported"],
                "version":_version(reg),"can_send":False,"can_copy":False,"binding":"terminal",
                "history_matched":bool(source and source.get("id"))}

    def index(self,rows):
        if self.registry is None:
            return [],rows
        added,used=[],set()
        for reg in self.registry.list():
            row,log=_history(self.desk.sessions,reg,rows)
            if row is not None:
                used.add(id(row))
            added.append(self._show(reg,row))
        return added,[s for s in rows if id(s) not in used]

    def _current(self,uid):
        reg=self.registry.current(uid) if self.registry is not None and ID.fullmatch(uid) else None
        if not reg:
            raise HTTPException(404,"这个电脑窗口已关闭或已切换会话，请返回项目列表。")
        return reg

    def detail(self,uid,mode,before):
        reg=self._current(uid)
        row,log=_history(self.desk.sessions,reg,self.desk.sessions.list())
        result=self._show(reg,row)
        result.update(cwd=reg["cwd"],items=[],before=None,related=[])
        if log:
            result.update(self.desk.activity.page(row,log,before=before,mode=mode))
            result["related"]=self.desk._related(result["key"],row["id"],reg["agent"])
        q=self.registry.check(reg)
        result.update(input_state=q["state"],capacity=q.get("capacity",0))
        if q["state"] not in ("closed","unavailable"):
            result.update(can_close=True,close_token=_close_token(reg,int(time.time()//60)))
        if q["state"]=="ready" and q.get("capacity",0)>0 and reg["supported"]:
            result.update(can_send=True,input_token=_token(reg,q,int(time.time()//45)))
            if not log:
                result["status"]="idle"
        return result

    def close(self,uid,body):
        reg=self._current(uid)
        slot=int(time.time()//60)
        if (body.version!=_version(reg) or not body.confirm.isascii() or not any(
                hmac.compare_digest(body.confirm,_close_token(reg,t)) for t in (slot,slot-1))):
            raise HTTPException(409,"电脑窗口已变化或确认过期，请重新核对。")
        result=self.registry.close(reg)
        if result=="rejected":
            raise HTTPException(409,"未能核对这个 CLI，未关闭其他窗口。")
        return {"key":"native-"+uid,"status":result}

    def send(self,uid,body):
        if body.action!="send":
            raise HTTPException(409,"双控窗口不允许创建副本。")
        reg=self._current(uid)
        if not reg["supported"]:
            raise HTTPException(409,"当前 CLI 版本尚未验证，请在电脑上操作。")
        raw=body.text
        if (len(raw)>600 or any(unicodedata.category(c) in ("Cc","Cf","Zl","Zp","Cs") for c in raw)
                or raw.lstrip()[:1] in "/!@#?\\:>\x60-+&$<|"
                or raw.strip().casefold() in ("y","n","yes","no","ok","1","2","3","4","确认","同意","批准","允许","拒绝")):
            raise HTTPException(409,REJECTIONS["invalid"])
        text=self.desk.jobs._clean(raw)
        if text!=raw.strip() or not text:
            raise HTTPException(409,REJECTIONS["invalid"])
        q=self.registry.check(reg)
        now=int(time.time()//45)
        if (q["state"]!="ready" or not body.version.isascii() or
                not any(hmac.compare_digest(body.version,_token(reg,q,slot)) for slot in (now,now-1))):
            raise HTTPException(409,REJECTIONS["changed"])
        status=self.registry.send(reg,text,body.ticket,q["epoch"])
        if status in REJECTIONS:
            raise HTTPException(409,REJECTIONS[status])
        # Once paste might have started, there is no automatic retry, even on a dropped pipe.
        return {"key":"native-"+uid,"status":status if status in ("submitted","draft") else "unknown"}

    def claim(self,uid,body):
        reg=self._current(uid)
        row,log=_history(self.desk.sessions,reg,self.desk.sessions.list())
        if not row or not log:
            raise HTTPException(409,"当前无法核对此终端的原问题，请刷新。")
        self.desk.activity.claim(row,log,body,native=True)
