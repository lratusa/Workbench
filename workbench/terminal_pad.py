"""Authenticated manual keys for a single, verified, interactive AI terminal.

No caller-supplied process handles, raw escape sequences, or desktop focus operations.
The read helper also compares the displayed frame inside the console before writing.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

import psutil
from fastapi import HTTPException

import native_bridge as bridge
from .exchange import checked_folder
from .transcript import clean
from . import win_screen

SHELLS={"pwsh.exe","powershell.exe","cmd.exe"}
EXCLUDED={"exec","exec-server","app-server","queue","-p","--print","--headless",
          "--prompt","--background","--bg","--remote","--version","--help","update",
          "login","server","--output-format","--input-format","--sdk-url","--resume-session"}
SENSITIVE=re.compile(r"(?im)(?:^|\s)(?:enter (?:your )?(?:password|api key|token|passphrase)|paste (?:your )?(?:auth|token|api key|code)|请输入(?:密码|口令|密钥|验证码)|输入登录码|password:\s*$|one.time code:\s*$)")


def desktop_peer(row,root):
    """Use the current local process table, never a path from a request or a project file."""
    pid,agent=row.get("pid"),row.get("agent")
    if (not bridge.K or type(pid)!=int or pid<=0 or agent not in bridge.PROVIDERS
            or row.get("stale") or row.get("background") or not checked_folder(root,row.get("path"))):
        return None
    try:
        me,proc=psutil.Process(),psutil.Process(pid)
        born,login=bridge._identity(pid)
        if (login!=bridge._identity(me.pid)[1] or me.username()!=proc.username()
                or Path(proc.cwd())!=Path(row["path"]) or not bridge._allowed_executable(agent,Path(proc.exe()))):
            return None
        if row.get("started") and proc.create_time()>float(row["started"])+30:
            return None
        args=proc.cmdline()[1:]
        if agent=="kimi":
            if Path(proc.exe())==bridge.KIMI_EXE:
                pass
            elif not args or Path(args[0])!=bridge.KIMI:
                return None
            else:
                args=args[1:]
        if any(x.casefold().partition("=")[0] in EXCLUDED for x in args):
            return None
        # The registered host owns its own PTY. It must never be reached by
        # this code path, even when session metadata also lists its child.
        parent=proc.parent()
        owners=[]
        if parent and parent.name().lower()=="node.exe" and agent=="codex":
            if not any(x.replace("\\","/").lower().endswith("/@openai/codex/bin/codex.js")
                       for x in parent.cmdline()[1:3]):
                return None
            owners.append(parent.pid)
            parent=parent.parent()
        if not parent or parent.name().lower() not in SHELLS:
            return None
        owners.append(parent.pid)
        if bridge._identity(pid)!=(born,login):
            return None
        return dict(child=pid,child_born=born,agent=agent,registered=False,cwd=row["path"],owners=owners)
    except (psutil.Error,OSError,ValueError,TypeError):
        return None


def operate(peer,request=None):
    """One short-lived console attachment. Its input is private stdin, never argv."""
    data={k:peer[k] for k in ("child","child_born","agent")}
    data["owners"]=peer.get("owners",[])
    data["request"]=request
    exe=Path(sys.executable).with_name("python.exe")
    try:
        p=subprocess.run([str(exe),"-I","-B","-X","utf8",str(Path(win_screen.__file__).resolve())],
                         input=json.dumps(data).encode(),capture_output=True,
                         timeout=3,creationflags=subprocess.CREATE_NO_WINDOW)
        if not p.returncode and len(p.stdout)<=1_000_000:
            result=json.loads(p.stdout)
            if isinstance(result,dict):
                return result
    except (OSError,ValueError,subprocess.SubprocessError):
        pass
    return {"status":"unknown" if request else "unavailable"}


def _mask(lines):
    # Retain the indentation of a character grid without retaining ANSI escapes.
    return [" "*(len(x)-len(x.lstrip()))+clean(x) if x.strip() else "" for x in lines]


def _question_info(lines):
    # A tall window may have many blank lines below the prompt. A reply that
    # merely mentions "1 question" must not suggest sending a shortcut.
    footer="\n".join([line.strip() for line in lines if line.strip()][-18:]).casefold()
    if (re.search(r"\bquestion\s+\d+\s*/\s*\d+\s+\(\d+\s+unanswered\)",footer)
            or win_screen._ANSWER.search(footer) or win_screen.MAIN_PROMPT.search(footer)):
        switch = bool(win_screen.MAIN_PROMPT.search(footer))
        return False, True, switch or bool(win_screen._ANSWER.search(footer)), switch
    queued=bool(re.search(r"shift\s*\+\s*(?:←|left)\s+to answer|个问题待",footer)
                or ("queued follow-up inputs" in footer and re.search(r"\b\d+\s+questions?\b",footer)))
    return queued, False, False, False


def _question_state(lines):
    return _question_info(lines)[:2]


def _id(target,version,peer):
    return (target,version,peer["agent"],peer["child"],peer["child_born"])


def _valid(key,text):
    return ((key in win_screen.KEYS or key=="claude_send_now") and text=="") or (
        key=="type" and win_screen.valid_text(text))


class Pad:
    def __init__(self,desk):
        self.desk=desk
        self.lock=threading.RLock()
        self.frames=OrderedDict()
        self.last={}

    def resolve(self,target):
        from .desk import _target,_version
        from native_desk import _version as native_version
        agent,sid=_target(target)
        if agent=="native":
            reg=self.desk.native._current(sid)
            if reg["supported"]:
                return reg,native_version(reg)
        elif agent in bridge.PROVIDERS:
            row,_=self.desk._known(agent,sid)
            peer=desktop_peer(row,self.desk.settings.root)
            if peer and not self.desk.jobs.owns_session(agent,sid):
                return peer,_version(row)
        elif agent=="tty":
            row,peer=self.desk._tty(sid)
            return peer,_version(row)
        raise HTTPException(409,"此会话没有可核对的前台终端。")

    def screen(self,target):
        peer,version=self.resolve(target)
        began=time.monotonic_ns()
        frame=operate(peer)
        lines=frame.get("rows")
        if not lines or not frame.get("signature"):
            raise HTTPException(409,"当前无法读取此 CLI。请确认它仍在前台，且没有切到其他程序。")
        if SENSITIVE.search("\n".join(lines)):
            raise HTTPException(409,"当前终端可能正在输入凭据，请在电脑处理。")
        address=_id(target,version,peer)
        token=secrets.token_hex(24)
        with self.lock:
            proofs={name:frame.get(name) for name in ("editor","menu","queued")}
            self.frames[token]=(time.monotonic()+30,address,frame["signature"],began,proofs)
            while len(self.frames)>512:
                self.frames.popitem(last=False)
        lines=_mask(lines)
        hint,answering,ready,switch=_question_info(lines) if peer["agent"]=="codex" else (False,)*4
        return dict(version=version,frame=token,rows=lines,cursor=frame["cursor"],columns=frame["columns"],
                    highlights=frame.get("highlights",[]),pending=bool(frame.get("pending")),
                    question=hint,answering=answering,answer_ready=ready,can_return_to_prompt=switch,
                    can_send_queued=bool(peer["agent"]=="claude" and proofs["queued"]))

    def key(self,target,body):
        def go():
            if not _valid(body.key,body.text):
                raise HTTPException(409,"只能输入可见文字或选择面板上的按键。提交请单独按回车。")
            peer,version=self.resolve(target)
            identity=_id(target,version,peer)
            with self.lock:
                record=self.frames.get(body.frame)
                if (body.version!=version or not record or record[1]!=identity
                        or record[3]<=self.last.get(identity,-1)):
                    raise HTTPException(409,"此画面已更新，请核对后再按一次。")
                del self.frames[body.frame]
                if record[0] < time.monotonic():
                    raise HTTPException(409, "画面已过期，未发送。请核对最新画面后再按一次。")
                if body.key=="claude_send_now" and (peer["agent"]!="claude" or not record[4].get("queued")):
                    raise HTTPException(409, "当前未显示 Claude 的立即发送提示，未按键。请核对队列。")
                result=operate(peer,dict(key=body.key,text=body.text,signature=record[2],**record[4]))
                status=result.get("status")
                if status == "changed":
                    raise HTTPException(409, "终端内容有变化，未发送。请核对最新画面后再按一次。")
                if status == "occupied":
                    raise HTTPException(409, "电脑正在输入或选中文字，未发送。请稍后刷新。")
                if status in ("unavailable","rejected"):
                    raise HTTPException(409, "暂时无法核对原终端，未发送。请刷新后重试。")
                now=time.monotonic_ns()
                self.last={k:v for k,v in self.last.items() if v>now-32_000_000_000}
                self.last[identity]=now
                return {"key":target,"status":status if status in ("typed","pressed") else "unknown"}
        return self.desk.receipts.once("key:"+target,body,go)

    def close_token(self,target,version,peer,slot=None):
        from .desk import digest
        return digest([self.desk._nonce,"cli-close",_id(target,version,peer),slot or int(time.time()//60)])

    def close(self,target,body):
        peer,version=self.resolve(target)
        slot=int(time.time()//60)
        if body.version!=version or body.confirm not in [self.close_token(target,version,peer,s) for s in (slot,slot-1)]:
            raise HTTPException(409,"该终端已切换或确认过期。")
        if not operate(peer).get("signature"):
            raise HTTPException(409,"无法核对此终端，未结束进程。")
        return {"key":target,"status":bridge.close_exact(peer,lambda:self.resolve(target)==(peer,version))}
