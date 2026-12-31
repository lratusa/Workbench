"""Only show models attested by CLI metadata, never match names inside a prompt or reply."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from .transcript import _private, clean


def label(model, source):
    if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,95}",model)
            or model.lower() in ("none","null","unknown","auto","default","synthetic") or clean(model)!=model):
        return {}
    return {"model":model, "model_source":source}


def obj(value):
    return value if isinstance(value,dict) else {}


def extract(agent, row, sid=None):
    if not isinstance(row, dict) or _private(row) or row.get("isSidechain") or row.get("isMeta"):
        return {}
    kind = row.get("type")
    payload = obj(row.get("payload"))
    if _private(payload):
        return {}
    if agent=="codex":
        if kind=="turn_context":
            return label(payload.get("model"), "turn")
        if kind=="event_msg" and payload.get("type")=="thread_settings_applied":
            if sid and payload.get("thread_id") not in (None, sid):
                return {}
            return label(obj(payload.get("thread_settings")).get("model"), "settings")
        if kind=="session_meta" and (not sid or payload.get("id") in (None,sid)):
            return label(payload.get("model"), "session")
        if kind=="turn.started":
            return label(row.get("model"), "turn")
    if agent=="claude":
        if kind=="assistant" and not _private(obj(row.get("message"))):
            return label(obj(row.get("message")).get("model"), "response")
        if kind=="system" and row.get("subtype")=="init":
            return label(row.get("model"), "session")
        if kind=="result" and len(obj(row.get("modelUsage")))==1:
            return label(next(iter(row["modelUsage"])), "response")
    if agent=="gemini":
        if kind=="gemini" or row.get("event")=="result":
            return label(row.get("model") or obj(row.get("result")).get("model"),"response")
        if row.get("event")=="init" or kind=="init":
            return label(row.get("model"),"session")
    if agent=="kimi":
        msg = obj(obj(row.get("message")).get("message")) if kind=="agent.message.appended" else row
        if msg.get("role")=="assistant" and not _private(msg):
            return label(msg.get("model"), "response")
        if kind in ("session.meta","session.start","session.created"):
            return label(row.get("model"),"session")
    return {}


def stamp(path):
    info=path.stat()
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns


def model_info(agent, path, sid=None):
    if not path:
        return {}
    try:
        path=Path(path)
        if path.is_symlink() or path.is_junction() or not path.is_file():
            return {}
        wal=path.with_name(path.name+"-wal")
        return dict(_cached(agent, path, sid, stamp(path), stamp(wal) if path.suffix==".db" and wal.exists() else ()))
    except (OSError, TypeError, ValueError, RecursionError, sqlite3.Error, IndexError, OverflowError):
        return {}


@lru_cache(maxsize=160)
def _cached(agent,path,sid,version,wal):
    if agent=="gemini" and path.suffix==".db":
        # Antigravity generation record's public model field, not a search of its message or tool data.
        from .gemini import _open, _field
        with closing(_open(path)) as db:
            for (raw,) in db.execute("SELECT data FROM gen_metadata WHERE length(data) BETWEEN 1 AND 262144 ORDER BY idx DESC LIMIT 4"):
                if isinstance(raw,bytes):
                    model = _field(_field(raw,1),19)
                    if re.fullmatch(rb"gemini-[A-Za-z0-9_.-]{1,64}",model):
                        return label(model.decode("ascii"),"response")
        return {}
    if agent=="gemini" and path.suffix==".json":
        if version[2]>16*1024*1024:
            return {}
        history=obj(json.loads(path.read_bytes())).get("messages",[])
        return next((value for msg in reversed(history) if (value:=extract(agent,msg))),{})
    with path.open("rb") as fp:
        end=fp.seek(0,2)
        start=max(0,end-768*1024)
        fp.seek(start)
        tail=fp.read(end-start).splitlines()
        if start:
            tail=tail[1:]
        for buf in reversed(tail):
            if b'"model' not in buf:
                continue
            try:
                found=extract(agent,json.loads(buf),sid)
            except (ValueError, RecursionError):
                continue
            if found:
                return found
        if start:
            # A session-wide metadata record is a fallback, never claim a first-turn model is current.
            fp.seek(0)
            for buf in fp.read(65536).splitlines()[:40]:
                if b'"model' in buf:
                    try:
                        found=extract(agent,json.loads(buf),sid)
                    except (ValueError, RecursionError):
                        continue
                    if found.get("model_source")=="session":
                        return found
    return {}


def fingerprint(text):
    return hashlib.sha256(text.replace("\r\n","\n").strip().encode("utf-8","replace")).digest()


@lru_cache(maxsize=12)
def _claude_answers(path,version,sid,project):
    """Index only public answer fingerprints, model and time for one already-known local CLI."""
    matches={}
    with path.open("rb") as fp:
        for raw in fp:
            if len(raw)>2<<20 or b'"assistant"' not in raw or b'"model"' not in raw:
                continue
            try:
                row=json.loads(raw)
                if (not isinstance(row,dict) or row.get("type")!="assistant" or row.get("sessionId")!=sid
                        or not row.get("cwd") or Path(row["cwd"])!=project):
                    continue
                info=extract("claude",row)
                msg=obj(row.get("message"))
                if not info or not isinstance(msg.get("content"),list):
                    continue
                text="\n".join(part["text"] for part in msg["content"] if isinstance(part,dict)
                               and part.get("type")=="text" and isinstance(part.get("text"),str) and not _private(part))
                if text:
                    at=datetime.fromisoformat(row["timestamp"]).timestamp()
                    matches.setdefault(fingerprint(text),[]).append((at,info["model"]))
            except (ValueError, TypeError, KeyError, OSError, RecursionError, OverflowError):
                continue
    return matches


def matching_claude(session_logs, sid, project, text, time):
    if not sid or not text:
        return {}
    path=session_logs.get(("claude",sid))
    try:
        path=Path(path) if path else None
        if not path or path.name!=sid+".jsonl" or path.is_symlink() or path.is_junction():
            return {}
        answers=_claude_answers(path,stamp(path),sid,project).get(fingerprint(text),[])
        candidates={model for at,model in answers if abs(time-at)<90}
        return label(next(iter(candidates)),"response") if len(candidates)==1 else {}
    except (OSError, ValueError, TypeError, RuntimeError):
        return {}
