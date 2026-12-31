"""Desktop CLI metadata and a bounded, append-aware index of public Codex events.

The index uses source byte offsets. It stores no script bodies or raw command output.
An entry can only be reached through an already resolved Workbench session.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, OrderedDict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import json
import math
import re
import threading

from .cli_models import extract, model_info, obj
from .peer_files import Pair, wrapped, FileMail, added_mail, command_mail
from .question_state import signature, reply_token, require_reply, outdated
from .transcript import (MODES, _events, _private, _PRIVATE_PATH, _peer, _command,
                         _call, _result, clean, entry, public_questions, public_reply, read_page)

_NOT_PUBLIC=re.compile(br'^\s*\{(?:"timestamp":"[^"]{0,45}",)?"type":"(?:response_item|event_msg)","payload":\{"type":"(?:custom_tool_call(?:_output)?|reasoning|token_count)"')
_MAX_LINE=8*1024*1024
_MAX_REFS=80000
_SENSITIVE=re.compile(r"""(?ix)(?:(?:authorization|cookie|password|passwd|passcode|api[_-]?key|access[_-]?token|client_secret)["']?\s*[:=]|
    --(?:api-key|token|password|passcode)\s+|\bbearer\s+\S+|\bsk-[\w-]{16,}|
    (?:get-childitem|dir)\s+env:|\b(?:set|env|printenv)\s*$|(?:console\.log|print)\s*\(\s*(?:os\.environ|process\.env)|
    \b(?:secret|auth|login|credential)s?\.(?:json|txt)\b|\.codex[/\\]sessions[/\\]|\.claude[/\\]projects[/\\])""")
_PRIVATE_OUTPUT=re.compile(r"""(?ix)(?:<(?:analysis|thinking|reasoning)\b|
    "(?:encrypted_content|thinking|reasoning)"\s*:|"(?:type|phase|channel|role)"\s*:\s*"(?:analysis|reasoning|thinking|system|developer)")""")
_WRAPPER_HINT=re.compile(r"(?i)(?:claude\.exe|agy\.exe|codex_review_\d{8})")


def _time(v):
    if type(v) in (float,int) and 0 < v < 1e14 and math.isfinite(v):
        return v/1000 if v>1e11 else v
    if isinstance(v,str) and len(v)<50:
        try:
            return datetime.fromisoformat(v).timestamp()
        except (ValueError,OSError,OverflowError):
            pass
    return 0


def _body(item):
    raw=item.get("command")
    if (isinstance(raw,list) and len(raw)>=3 and isinstance(raw[-2],str) and isinstance(raw[-1],str)
            and raw[-2].casefold()=="-command" and isinstance(raw[0],str)
            and Path(raw[0]).name.casefold() in ("pwsh","pwsh.exe","powershell","powershell.exe")):
        return raw[-1]
    return _command(item)


def _same_project(raw, expected):
    if not isinstance(raw,str) or not expected or not expected.is_absolute():
        return False
    if raw.lower().startswith("file:"):
        from urllib.parse import unquote, urlsplit
        target=urlsplit(raw)
        if target.netloc or target.query or target.fragment:
            return False
        return unquote(target.path).rstrip("/").casefold()==unquote(urlsplit(expected.as_uri()).path).rstrip("/").casefold()
    return Path(raw)==expected


def _visible(row):
    return (not _private(row) and not row.get("isMeta") and not row.get("isSidechain"))


def _question_replies(message,part_type):
    """Extract only explicit references to answered questions. Do not retain answer text."""
    start,end="<send_user_message_question_reply>","</send_user_message_question_reply>"
    if message.get("isSecret") or not isinstance(message.get("content"),list):
        return
    for part in message["content"]:
        if (not isinstance(part,dict) or part.get("type")!=part_type or not _visible(part)
                or part.get("isSecret") or not isinstance(part.get("text"),str)):
            continue
        text=part["text"].strip()
        if not text.startswith(start) or not text.endswith(end):
            continue
        try:
            answers=json.loads(text[len(start):-len(end)])
        except (ValueError,RecursionError):
            continue
        if not isinstance(answers,list) or len(answers)>12:
            continue
        for a in answers:
            if (not isinstance(a,dict) or not _visible(a) or a.get("isSecret")
                    or not isinstance(a.get("answer"),str) or not a["answer"].strip()
                    or not isinstance(a.get("question"),str) or not a["question"].strip()
                    or not isinstance(a.get("questionItemId"),str) or len(a["questionItemId"])>1500):
                continue
            try:
                ref=json.loads(a["questionItemId"])
            except (ValueError,RecursionError):
                continue
            if (isinstance(ref,list) and len(ref)==3 and ref[0]=="request_user_input_async"
                    and isinstance(ref[1],str) and 0<len(ref[1])<=200 and type(ref[2]) is int and 0<=ref[2]<12):
                yield (ref[1],ref[2]),clean(a["question"])[:1024]


def _terminal(item):
    command=_body(item)
    output=item.get("aggregated_output","")
    if not isinstance(output,str):
        output=""
    if _WRAPPER_HINT.search(command) and ("subprocess.run" in command or "dest=" in command):
        ok=item.get("exit_code")==0 and item.get("status")=="completed"
        return ("运行本地审查脚本", "脚本已结束，请在「互审」中查看已核对的往来。" if ok else "审查脚本未正常完成。")
    if _PRIVATE_PATH.search(command) or _SENSITIVE.search(command):
        return ("[敏感命令已隐藏]", "[相关输出已隐藏]")
    if _PRIVATE_OUTPUT.search(output) or _SENSITIVE.search(output):
        output="[包含非公开字段的输出已隐藏]"
    else:
        output=public_reply(output[:64000],False)
    return command[:64000], output


@dataclass(slots=True)
class Ref:
    offset: int
    slot: int
    kind: str
    at: float
    model: dict
    event: dict | None = None
    pair: Pair | None = None
    only_terminal: bool = False
    mail: FileMail | None = None


class ThreadLog:
    def __init__(self, path, sid, project, root, sessions,book=None,managed_turn=None):
        self.path=path
        self.sid=sid
        self.project=Path(project) if project else None
        self.root=Path(root)
        self.sessions=sessions
        self.book=book
        self.managed_turn=managed_turn
        self.scope=signature("codex",sid)
        self.lock=threading.RLock()
        self._reset()

    def _reset(self):
        self.managed_sid=None
        self.refs=[]
        self.counts=Counter()
        self.last_review=None
        self.last_notice=None
        self.notice_count=0
        self.answered_notice_count=0
        self.pending={}
        self.open_questions={}
        self.question_previews={}
        self.question_groups={}
        self.model={}
        self.turn_model=None
        self.calls={}
        self.done=set()
        self.seen_files=set()
        self.notes={}
        self.anchor=b""
        self.next=0
        self.file_id=None
        self.version=None
        self.older=False

    def _add(self,ref):
        self.refs.append(ref)
        if ref.kind=="review":
            peer="file" if ref.mail else ref.pair.peer if ref.pair else ref.event.get("peer","agent")
            self.counts[peer]+=1
            self.last_review={"peer":peer,"time":ref.at}
        if len(self.refs)>_MAX_REFS:
            for r in self.refs[:8192]:
                if r.event and r.event.get("notice"):
                    self.notice_count-=1
                    key=self._notice_key(r.event,r.offset,r.slot)
                    if r.event.get("questions"):
                        if self.open_questions.pop(key,None):
                            self.question_previews.pop(key,None)
                            self.question_groups.pop(key,None)
                        else:
                            self.answered_notice_count-=1
                    if self.last_notice and self.last_notice["id"]==key:
                        self.last_notice=None
                if r.kind=="review":
                    self.counts["file" if r.mail else r.pair.peer if r.pair else r.event.get("peer","agent")]-=1
            del self.refs[:8192]
            self.pending={k:v for k,v in self.pending.items() if v[0] in self.open_questions}
            self.older=True

    def _answers(self,message,part_type):
        if not self.pending:
            return
        for ref,title in _question_replies(message,part_type):
            found=self.pending.get(ref)
            if not found or found[2]!=title:
                continue
            key,slot,_=self.pending.pop(ref)
            self.open_questions[key].remove(slot)
            if self.open_questions[key]:
                # Keep the banner and the picker on the first still-open question.
                index=self.open_questions[key][0]
                title=self.question_groups[key][1][index]["title"]
                preview={**self.question_previews[key],"text":title[:400]}
                self.question_previews[key]=preview
                if self.last_notice and self.last_notice["id"]==key:
                    self.last_notice=preview
                continue
            del self.open_questions[key],self.question_previews[key],self.question_groups[key]
            self.answered_notice_count+=1
            if self.last_notice and self.last_notice["id"]==key:
                # Do not revive a previously read informational alert.
                self.last_notice=next(reversed(self.question_previews.values()),None)

    def _notice_key(self,event,offset,n):
        if self.managed_turn:
            return f"{self.managed_turn}:"+event["id"]
        return f"{offset}.{n}"

    def _add_public(self,events,offset,at,notice_item=None):
        for n,e in enumerate(events):
            if not e:
                continue
            kind=e.get("kind")
            if kind not in ("command","output","chat","review","error"):
                continue
            speaker=e.get("who")=="assistant" or (kind=="review" and e.get("direction")=="out")
            if e.get("notice"):
                self.notice_count+=1
                key=self._notice_key(e,offset,n)
                self.last_notice={"id":key,"time":at,"text":e["text"][:400],
                                  "question":bool(e.get("questions"))}
                if e.get("questions") and notice_item:
                    self.question_groups[key]=(signature(self.scope,notice_item["id"]),e["questions"])
                    self.question_previews[key]=self.last_notice
                    self.open_questions[key]=list(range(len(e["questions"])))
                    for slot,(index,q) in enumerate(public_questions(notice_item)):
                        self.pending[notice_item["id"],index]=(key,slot,q["title"])
            self._add(Ref(offset,n,kind,at,(self.turn_model if self.turn_model is not None else self.model) if speaker else {},event=e))

    def _mail(self,candidates,offset):
        added=False
        for slot,mail in enumerate(candidates,start=4):
            name=(mail.folder,mail.name)
            if name in self.seen_files or name in self.notes:
                continue
            model={} if mail.incoming else self.turn_model if self.turn_model is not None else self.model
            ref=Ref(offset,slot,"review",mail.at,model,mail=mail)
            self.notes[name]=ref
            self._add(ref)
            added=True
        return added

    def _record(self,row,offset):
        if not isinstance(row,dict) or not _visible(row):
            return
        kind=row.get("type")
        if self.managed_turn:
            # Managed transcripts have their own public event IDs and pagination.
            # Index only published notices, never tool bodies or user inputs.
            if kind=="thread.started":
                sid=row.get("thread_id")
                self.managed_sid=sid if self.managed_sid in (None,sid) else False
                return
            item=obj(row.get("item"))
            if kind=="item.completed" and item.get("type")=="agent_notice":
                self._add_public(_events(row,"codex",self.calls,offset),offset,_time(row.get("timestamp")),item)
            return
        p=obj(row.get("payload"))
        if not _visible(p):
            return
        action=p.get("type")
        if kind in ("turn_context","session_meta","turn.started") or (kind=="event_msg" and action=="thread_settings_applied"):
            info=extract("codex",row,self.sid)
            if kind=="turn_context" or (kind=="turn.started" and info):
                self.turn_model=info
                self.model=info
            elif info:
                self.model=(self.turn_model if self.turn_model and self.turn_model.get("model")==info["model"] else info)
            return
        at=_time(row.get("timestamp") or row.get("at"))
        if kind=="response_item" and action in ("message","function_call","function_call_output"):
            if (action=="message" and p.get("role")=="user" and not row.get("isSecret")
                    and row.get("thread_id") in (None,self.sid) and p.get("thread_id") in (None,self.sid)):
                self._answers(p,"input_text")
            if action=="function_call" and isinstance(p.get("call_id"),str):
                self.done.add(p["call_id"])
            self._add_public(_events(row,"codex",self.calls,offset),offset,at)
            return
        if kind=="item.completed":
            self._add_public(_events(row,"codex",self.calls,offset),offset,at,obj(row.get("item")))
            return
        if kind!="event_msg" or action!="item_completed":
            return
        item=obj(p.get("item"))
        if not _visible(item):
            return
        if item.get("type")=="UserMessage" or item.get("type")=="AgentMessage" and item.get("delivery")=="async":
            if all(v.get("thread_id") in (None,self.sid) and not v.get("isSecret") for v in (row,p,item)):
                if item["type"]=="UserMessage":
                    self._answers(item,"text")
                else:
                    self._add_public(_events(row,"codex",self.calls,offset),offset,at,item)
            return
        if item.get("type")=="FileChange":
            self._mail(added_mail(self.root,self.project,item,_time(p.get("completed_at_ms")) or at),offset)
            return
        if item.get("type")!="CommandExecution":
            return
        raw_id=item.get("id")
        call_id=raw_id if isinstance(raw_id,str) and 0<len(raw_id)<=200 else "cmd-"+str(offset)
        if call_id in self.done:
            return
        self.done.add(call_id)
        command=_body(item)
        if not command:
            return
        ended=_time(p.get("completed_at_ms")) or at
        began=_time(p.get("started_at_ms")) or ended
        output=item.get("aggregated_output")
        pair=None
        successful=(item.get("status")=="completed" and type(item.get("exit_code"))==int and item.get("exit_code")==0
                    and _same_project(item.get("cwd"),self.project))
        if successful:
            pair=wrapped(command,output,began,ended)
        if pair:
            identity=(pair.folder,pair.answer)
            if identity not in self.seen_files:
                for name in (identity,(pair.folder,pair.ask)):
                    self.seen_files.add(name)
                    note=self.notes.pop(name,None)
                    if note and note in self.refs:
                        self.refs.remove(note)
                        self.counts["file"]-=1
                pair=pair.bind(self.root,self.project)
                self._add(Ref(offset,0,"review",began,self.model if self.turn_model is None else self.turn_model,pair=pair))
                self._add(Ref(offset,1,"review",ended,{},pair=pair))
        elif (len(command)<65536 and _peer(command) and not _PRIVATE_PATH.search(command) and not _SENSITIVE.search(command)
                and not ("subprocess.run" in command and _WRAPPER_HINT.search(command))):
            calls={}
            ask=list(_call(calls,"shell",{"command":command},call_id))
            if any(e and e["kind"]=="review" for e in ask):
                ans=list(_result(calls,call_id,output)) if item.get("exit_code")==0 else []
                self._add_public(ask+ans,offset,ended)
                return
        mails=list(command_mail(self.root,self.project,command,output,ended)) if successful and not pair else []
        self._add(Ref(offset,2,"command",began,{},only_terminal=bool(pair or mails)))
        if isinstance(output,str) and output.strip():
            self._add(Ref(offset,3,"output",ended,{},only_terminal=bool(pair or mails)))
        if mails:
            self._mail(mails,offset)

    def sync(self,fp):
        import os
        meta=os.fstat(fp.fileno())
        ident=meta.st_dev,meta.st_ino
        version=ident,meta.st_size,meta.st_mtime_ns
        if version==self.version:
            return
        if self.next:
            fp.seek(max(0,self.next-len(self.anchor)))
            replaced=(ident!=self.file_id or meta.st_size<=self.next or fp.read(len(self.anchor))!=self.anchor)
            if replaced:
                self._reset()
        fp.seek(self.next)
        while self.next<meta.st_size:
            offset=self.next
            line=fp.readline(min(_MAX_LINE+1,meta.st_size-offset))
            if not line:
                break
            huge=len(line)>_MAX_LINE
            while huge and not line.endswith(b"\n") and fp.tell()<meta.st_size:
                line=fp.readline(min(_MAX_LINE,meta.st_size-fp.tell()))
                if not line:
                    break
            partial=not line.endswith(b"\n")
            if huge and partial:
                break
            if not huge:
                if partial and not line.rstrip().endswith(b"}"):
                    break
                # Avoid parsing large embedded images, tool scaffolding or internal records.
                if partial or not _NOT_PUBLIC.match(line):
                    try:
                        record=json.loads(line)
                    except (ValueError,RecursionError,OverflowError):
                        if partial:
                            break
                    else:
                        try:
                            self._record(record,offset)
                        except (TypeError,ValueError,KeyError,IndexError,RecursionError,AttributeError,OverflowError,OSError):
                            pass
            self.next=fp.tell()
        fp.seek(max(0,self.next-128))
        self.anchor=fp.read(min(self.next,128))
        self.version=version
        self.file_id=ident

    def _responses(self,delivery=None):
        # The Codex log determines which slots are still open on the PC.
        # Overlay per-slot receipts without modifying the parsed log or its cache.
        sent=self.book.states(self.scope,delivery) if self.book and self.open_questions else {}
        pending,closed,parts={},{},{}
        for key,opened in self.open_questions.items():
            states=sent.get(self.question_groups[key][0],{})
            claimed={i:states.get(i,states.get(-1)) for i in opened if i in states or -1 in states}
            if claimed:
                parts[key]=claimed
            if len(claimed)<len(opened):
                pending[key]=[i for i in opened if i not in claimed]
            else:
                closed[key]=next(status for status in ("unconfirmed","draft","sending","queued","replied")
                                 if status in claimed.values())
        return pending,closed,parts

    def _token(self,key,slots):
        group,questions=self.question_groups[key]
        return reply_token(group,questions,slots)

    def _preview(self,key,slots):
        preview=self.question_previews[key]
        if slots!=self.open_questions[key]:
            return {**preview,"text":self.question_groups[key][1][slots[0]]["title"][:400]}
        return preview

    def try_claim(self,token,text,ticket,*,slots=None,native=False,thread=None):
        with self.lock,self.path.open("rb") as fp:
            self.sync(fp)
            if thread is not None and thread!=self.managed_sid:
                return False
            pending,_,_=self._responses()
            for key,available in pending.items():
                if self._token(key,available)!=token:
                    continue
                selected=available if slots is None else slots
                if not selected or selected!=[i for i in available if i in selected]:
                    raise outdated()
                group,questions=self.question_groups[key]
                require_reply(text,questions,selected,native=native)
                self.book.claim(self.scope,group,ticket,self.open_questions[key],available,selected)
                return True
        return False

    def _notices(self,detail=False,*,history=False,delivery=None):
        pending,closed,parts=self._responses(delivery)
        if history:
            # Only the current desk can answer after checking thread identity.
            closed.update(dict.fromkeys(pending,"history"))
            pending={}
        last=self.last_notice
        if last and last.get("question"):
            key=next(reversed(pending),None)
            last=self._preview(key,pending[key]) if key else None
        counts=Counter(closed.values())
        result={"pending_question_count":sum(map(len,pending.values())),
                "answered_notice_count":self.answered_notice_count+counts["replied"],
                "queued_notice_count":counts["queued"],"unconfirmed_notice_count":counts["unconfirmed"]+counts["draft"],
                "notice_count":self.notice_count, **({"last_notice":last} if last else {})}
        if detail:
            result["open_questions"]=pending
            result["question_titles"]={k:self.question_groups[k][1][slots[0]]["title"][:160]
                                       for k,slots in pending.items()}
            result["reply_states"]=closed
            if self.book:
                result["reply_tokens"]={k:self._token(k,v) for k,v in pending.items()}
                result["reply_parts"]=parts
        return result

    def _summary(self,detail=False):
        peers={key:n for key,n in self.counts.items() if n>0}
        return {**self.model,"review_count":sum(peers.values()),"review_peers":peers,"last_review":self.last_review,
                **self._notices(detail)}

    def prior_questions(self,data,thread,detail,include_items,delivery=None):
        """Only unanswered, public, nonblocking questions from this same thread."""
        with self.lock,self.path.open("rb") as fp:
            self.sync(fp)
            if not thread or thread!=self.managed_sid or not self.open_questions:
                return
            pending,_,parts=self._responses(delivery)
            if not pending:
                return
            data["pending_question_count"]=data.get("pending_question_count",0)+sum(map(len,pending.values()))
            data["notice_count"]=data.get("notice_count",0)+len(pending)
            latest=next(reversed(pending))
            data.setdefault("last_notice",self._preview(latest,pending[latest]))
            if not detail:
                return
            titles={k:f"第 {self.managed_turn} 轮 · "+self.question_groups[k][1][slots[0]]["title"][:160]
                    for k,slots in pending.items()}
            for field,values in (("open_questions",pending),("question_titles",titles),
                                 ("reply_tokens",{k:self._token(k,v) for k,v in pending.items()}),
                                 ("reply_parts",{k:parts[k] for k in pending if k in parts})):
                data[field]={**values,**data.get(field,{})}
            if include_items:
                earlier=[]
                for ref in self.refs:
                    if ref.event and ref.event.get("questions"):
                        key=self._notice_key(ref.event,ref.offset,ref.slot)
                        if key in pending:
                            state="partial" if len(pending[key])<len(ref.event["questions"]) else "open"
                            earlier.append(dict(ref.event,id=key,time=ref.at,question_turn=self.managed_turn,
                                                question_state=state))
                data["items"][:0]=earlier

    @staticmethod
    def _apply_reply(data,event):
        if not event.get("questions") or not event.get("notice"):
            return
        key=event["id"]
        if key in data["reply_states"]:
            event["question_state"]=data["reply_states"][key]
        elif key in data["open_questions"]:
            event["question_state"]="partial" if len(data["open_questions"][key])<len(event["questions"]) else "open"

    def managed_notices(self,data,detail=False,*,history=False,delivery=None):
        with self.lock,self.path.open("rb") as fp:
            self.sync(fp)
            if not self.notice_count:
                return
            data.pop("last_notice",None)
            data.update(self._notices(detail,history=history,delivery=delivery))
            if detail:
                for event in data.get("items",()):
                    self._apply_reply(data,event)

    def summary(self):
        with self.lock,self.path.open("rb") as fp:
            self.sync(fp)
            return self._summary()

    def _render(self,r,fp,cache):
        if r.mail:
            text=r.mail.text(self.root,self.project)
            peer="claude" if r.mail.name.startswith("claude_") else "gemini" if r.mail.incoming else "file"
            evt=entry("review",text or "互审文件已更改或不可用。",source="file",peer=peer,
                      direction="in" if r.mail.incoming else "out",filename=clean(r.mail.name),
                      unavailable=not bool(text),**r.model)
            if text and evt.get("truncated"):
                evt["text"]=clean(text)[:65536]
                evt["truncated"]=len(text)>65536
        elif r.pair:
            if r.offset not in cache:
                cache[r.offset]=r.pair.messages(self.root,self.project,getattr(self.sessions,"_logs",{}))
            ask,answer,info=cache[r.offset]
            text=ask if r.slot==0 else answer
            evt=entry("review",text or "文件缺失、已变更或无法核对，内容已隐藏。",
                      peer=r.pair.peer,direction="out" if r.slot==0 else "in",call=f"review-{r.offset}",
                      **(info if r.slot else r.model))
            if not text:
                evt["unavailable"]=True
            elif evt.get("truncated"):
                evt["text"]=clean(text)[:65536]
                evt["truncated"]=len(text)>65536
        elif r.event:
            evt={**r.event,**r.model}
        else:
            if r.offset not in cache:
                fp.seek(r.offset)
                try:
                    row=json.loads(fp.readline(_MAX_LINE))
                    p=obj(obj(row).get("payload"))
                    item=obj(p.get("item"))
                    if item.get("type")!="CommandExecution" or not all(_visible(v) for v in (row,p,item)):
                        return None
                    cache[r.offset]=_terminal(item)
                except (ValueError,RecursionError,OverflowError,TypeError):
                    return None
            val=cache[r.offset][int(r.kind=="output")]
            evt=entry(r.kind,val,call=f"cmd-{r.offset}")
        if evt:
            evt["id"]=f"{r.offset}.{r.slot}"
            if evt.get("questions") and evt.get("notice"):
                left=len(self.open_questions.get(evt["id"],()))
                evt["question_state"]="answered" if not left else "open" if left==len(evt["questions"]) else "partial"
            if r.at:
                evt["time"]=r.at
        return evt

    def _timeline(self,mode,bound):
        end=bisect_left(self.refs,bound,key=lambda x:(x.offset,x.slot)) if bound else len(self.refs)
        def terminal(ref):
            return (ref.kind in ("command","output") and ref.event is None and not ref.only_terminal)
        while end:
            r=self.refs[end-1]
            if mode=="all" and terminal(r):
                start=end-1
                while start and terminal(self.refs[start-1]):
                    start-=1
                # Anchor chunks at the beginning of a run so appends do not renumber older batches.
                while end>start:
                    base=start+(end-start-1)//32*32
                    block=self.refs[base:end]
                    if len(block)<5:
                        yield from reversed(block)
                    else:
                        ids=[f"{x.offset}.{x.slot}" for x in block]
                        yield {"kind":"terminal_batch","id":ids[0],"ids":ids,
                               "count":sum(x.kind=="command" for x in block),
                               "until":f"{block[-1].offset}.{block[-1].slot+1}","time":block[-1].at}
                    end=base
                continue
            end-=1
            if (mode=="all" and not r.only_terminal or mode=="terminal" and r.kind in ("command","output")
                    or r.kind==mode or mode=="notice" and r.event and r.event.get("notice")):
                yield r

    def page(self,mode="all",before=None,limit=36):
        if mode not in MODES or not 1<=limit<=80 or (before and not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,9})?",before)):
            raise ValueError("Invalid cursor or mode")
        bound=None
        if before:
            off,_,seq=before.partition(".")
            bound=(int(off),int(seq or "0"))
        with self.lock,self.path.open("rb") as fp:
            self.sync(fp)
            result=self._summary(True)
            cache={}
            chosen=[]
            cursor=None
            for ref in self._timeline(mode,bound):
                if len(chosen)==limit:
                    cursor=chosen[-1]["id"]
                    break
                evt=ref if isinstance(ref,dict) else self._render(ref,fp,cache)
                if evt:
                    self._apply_reply(result,evt)
                    chosen.append(evt)
            result.update(items=chosen[::-1],before=cursor)
            if self.older:
                result["history_limited"]=True
            return result


class Activity:
    def __init__(self,root,sessions,book=None):
        self.root=Path(root)
        self.sessions=sessions
        self.book=book
        self.traces=OrderedDict()
        # Managed turn indexes contain only public notices, never the full
        # timeline. Looking up old forms must not evict large desktop logs.
        self.managed_traces=OrderedDict()
        self.lock=threading.Lock()

    def _trace(self,row,path,managed_turn=None):
        key=(row["id"],str(path),row.get("path"))
        with self.lock:
            pool=self.managed_traces if managed_turn else self.traces
            trace=pool.get(key)
            if trace is None:
                trace=ThreadLog(Path(path),row["id"],row.get("path"),self.root,self.sessions,self.book,managed_turn)
                pool[key]=trace
                if len(pool)>(512 if managed_turn else 48):
                    pool.popitem(last=False)
            pool.move_to_end(key)
            return trace

    def managed(self,folder,jid,n):
        path=folder/"jobs"/jid/f"turn-{n}.out"
        return self._trace({"id":f"job-{jid}:{n}"},path,n)

    def claim(self,row,log,body,*,native=False):
        if row.get("agent")!="codex" or not self.book:
            raise outdated()
        try:
            if not self._trace(row,log).try_claim(body.reply_to,body.text,body.ticket,
                                                       slots=body.reply_slots,native=native):
                raise outdated()
        except OSError:
            raise outdated() from None

    def summary(self,row):
        agent,sid=row.get("agent"),row.get("id")
        path=getattr(self.sessions,"_logs",{}).get((agent,sid))
        if not path:
            return {}
        try:
            if agent=="codex":
                return self._trace(row,path).summary()
            return model_info(agent,path,sid)
        except (OSError,ValueError,TypeError,RuntimeError):
            return {}

    def page(self,row,path,mode="all",before=None,limit=36):
        if row["agent"]=="codex":
            try:
                return self._trace(row,path).page(mode,before,limit)
            except OSError:
                return {"items":[],"before":None,"unavailable":True}
        result=read_page(path,row["agent"],mode=mode,before=before,limit=limit)
        result.update(model_info(row["agent"],path,row.get("id")))
        return result
