"""A bounded, public view of local CLI transcripts. Paths always come from the server's session/job index."""
from __future__ import annotations

import json
import re
from collections import deque
from pathlib import Path

PAGE_BYTES = 2 << 20
CONTEXT_BYTES = 1 << 20       # look behind a page for calls whose results are on the page
TEXT_LIMIT = 16_000
MODES = ("all", "chat", "review", "terminal", "notice")
_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?)|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SECRET = re.compile(
    r"""(?ix)(\b(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key)\s*:\s*)[^\r\n]+"""
    r"""|((?:\b[\w-]*(?:api[_-]?key|access[_-]?token|token|secret|password|passwd|passcode|_pass|secret[_-]?access[_-]?key|private[_-]?key)\b"""
    r"""["']?\s*[:=]\s*|--(?:token|key|password|passcode|api-key)\s+|bearer\s+)"""
    r""")(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s&;,]+)"""
    r"""|(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^\s:@/]+:[^\s/@]+@"""
    r"""|(?:^|\s)(?:-u|--user)(?:=|\s+)[^\s]+:[^\s]+"""
    r"""|\b(?:sk-(?:proj-|ant-)?|gh[pousr]_|github_pat_|AIza|xox[baprs]-)[\w-]{12,}"""
    r"""|-----BEGIN [\w ]*PRIVATE KEY-----[\s\S]*?(?:-----END [\w ]*PRIVATE KEY-----|\Z)""")
_PRIVATE_PATH = re.compile(r"(?i)(?:^|[/\\\s'\x22;|&()<>,=])(?:\.agent-security[\\/]\.state(?:[\\/][^\s'\x22;|&()<>]*)?|\.env(?:\.\w+)?|(?:passcode|auth|link|push|oauth_creds|\.?credentials)"
                           r"\.(?:json|txt)|id_(?:rsa|ed25519|ecdsa|dsa)|[\w.-]+\.(?:pem|key))(?=$|[\s'\x22;|&()<>,])")
_PEER = re.compile(r"""(?ix)(?:^|[;&|\r\n]|-(?:command|c)\s+)[ \t]*(?:[\x22']?[ \t]*&?[ \t]*)"""
                   r"""(?:(?:[A-Z]:)?[\\/][^'"\x60;&|\r\n]*?[\\/])?"""
                   r"""(claude|gemini|agy|codex|kimi)(?:\.exe|\.cmd|\.js)?["']?[ \t]+""")
_INVOKE = re.compile(r"""(?i)(?:^|\s)(?:exec|review|-p|--print|--prompt|--input-format)(?:$|\s|=)""")


def _peer(command):
    for match in _PEER.finditer(command):
        args = re.split(r"[;&|\r\n]", command[match.end():match.end()+1024], maxsplit=1)[0]
        if _INVOKE.search(args):
            return match[1].lower()
    return ""


_JSON_FLAG = re.compile(r"--json\b|--output-format[= ]+(?:stream-)?json\b")

_TEAM = re.compile(r'<teammate-message\b[^>]*\bteammate_id="([^"]{1,100})"[^>]*>(.*?)</teammate-message>', re.S)
_COMMANDS = {"bash", "powershell", "shell", "exec_command", "shell_command", "run_command", "execute_bash"}
_PEER_TOOLS = {"agent", "task", "sendmessage", "send_message", "spawn_agent", "followup_task", "send_message_to_thread"}
_PUBLIC = {"user", "assistant"}
_ASYNC = {"sendmessage","send_message","spawn_agent","followup_task","send_message_to_thread"}
_WAIT = {"wait_agent","wait_for_agent","wait"}


def _private(obj):
    return (obj.get("channel") in ("analysis","reasoning","thinking")
            or obj.get("phase") in ("analysis","reasoning","thinking") or bool(obj.get("thought")))


def clean(value: str) -> str:
    """Best effort credential masking, including removing terminal escape/control sequences."""
    value = re.sub(r"[\ud800-\udfff]", "\ufffd", value)
    value = _CONTROL.sub("", value.replace("\r\n", "\n"))
    return _SECRET.sub(lambda m: (m[1] or m[2] or "") + "[redacted]", value).strip()


def entry(kind: str, text, **fields):
    if not isinstance(text, str) or not text.strip():
        return None
    safe = clean(text)
    if not safe:
        return None
    return {"kind": kind, "text": safe[:TEXT_LIMIT], "truncated": len(safe) > TEXT_LIMIT, **fields}


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _content(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(p["text"] for p in value if isinstance(p, dict) and p.get("type") in ("text", "output_text")
                         and not p.get("thought") and isinstance(p.get("text"), str))
    return ""


def _say(role, text):
    if role not in _PUBLIC or not isinstance(text, str):
        return
    if role == "user" and text.lstrip().startswith("<send_user_message_question_reply>"):
        # A structured answer can itself contain examples of teammate messages.
        # Only the question index may inspect the envelope. Never render its body.
        return
    if role == "user" and text.lstrip().startswith(("<", "# AGENTS.md", "[Request")):
        for m in _TEAM.finditer(text):
            yield entry("review", m[2], peer=clean(m[1]), direction="in")
        return
    yield entry("chat", text, who=role)


def _command(args):
    cmd = args.get("cmd") or args.get("command") or args.get("CommandLine")
    if isinstance(cmd, list) and all(isinstance(x, str) for x in cmd):
        cmd = " ".join(cmd)
    return cmd if isinstance(cmd, str) else ""


def _call(calls, name, args, key):
    if not isinstance(name, str):
        return
    name = name.rsplit(".", 1)[-1].lower()
    if not isinstance(key, str) or not key or len(key) > 200:
        return
    calls.pop(key, None)
    args = _object(args)
    if name in _WAIT:
        calls[key] = ("agent", False, name)
        return
    if name in _PEER_TOOLS:
        words = args.get("message") or args.get("prompt") or _content(args.get("content")) or args.get("description")
        other = (args.get("to") or args.get("target") or args.get("recipient") or args.get("task_name")
                 or args.get("subagent_type") or args.get("name") or "agent")
        peer = clean(other[:100]) if isinstance(other, str) else "agent"
        peer = calls.get(("peer",peer), peer)
    elif name in _COMMANDS:
        words = _command(args)
        if _PRIVATE_PATH.search(words):
            yield entry("command", "[sensitive command and output hidden]")
            return
        peer = _peer(words)
        if peer == "agy":
            peer = "gemini"
    else:
        return
    if isinstance(words, str) and words.strip():
        calls[key] = (peer, bool(_JSON_FLAG.search(words)), name)
        yield (entry("review", words, peer=peer, direction="out", call=key) if peer
               else entry("command", words, call=key))


def public_reply(text, structured):
    """Don't treat a stream of tool events as a peer's answer, even if it has a terminal banner."""
    chunks = []
    if "{" not in text and not structured:
        return text
    whole = _object(text)
    if whole:
        objects = (whole,)
    else:
        objects = (_object(line) for line in text.splitlines() if line.lstrip().startswith("{"))
    for obj in objects:
        if not obj:
            continue
        tag = obj.get("type")
        if _private(obj) or tag in ("analysis","reasoning","thinking"):
            structured = True
            continue
        if (tag in ("response_item","event_msg","assistant","user","system","developer","reasoning","thinking",
                    "item.started","item.completed","thread.started","turn.completed","result")
                or obj.get("event") in ("init","result","step_update") or obj.get("role") in ("assistant","system","tool")
                or "response" in obj or any(k in obj for k in ("thinking","reasoning","thoughts","encrypted_content"))):
            structured = True
        if tag == "item.completed" and _object(obj.get("item")).get("type") == "agent_message":
            part = obj["item"]
            if part.get("phase") not in ("analysis", "reasoning"):
                chunks.append(part.get("text"))
        elif obj.get("event") == "result":
            chunks.append(_object(obj.get("result")).get("response"))
        elif tag in ("result", None) and "event" not in obj:
            chunks.append(obj.get("result") or obj.get("response"))
        elif tag == "assistant" and obj.get("channel") != "analysis":
            chunks.append(_content(_object(obj.get("message")).get("content")))
    if re.search(r'(?i)"(?:reasoning|thinking|thoughts|encrypted_content)"\s*[:,}]', text):
        structured = True

    if structured:
        return next((s for s in reversed(chunks) if isinstance(s, str) and s.strip()), "[no public reply recorded]")
    return text


def _result(calls, key, value):
    if not isinstance(key, str) or key not in calls:
        return
    peer, structured, name = calls.pop(key)
    words = _content(value)
    if name in _ASYNC:
        # This is a delivery receipt, not an agent's review. A real response arrives as a separate event.
        if name == "spawn_agent":
            agent_id = _object(words).get("agent_id")
            if isinstance(agent_id, str) and 0 < len(agent_id) <= 100:
                calls["peer",agent_id] = peer
        return
    if name in _WAIT:
        status = _object(_object(words).get("status"))
        for sender, result in status.items():
            if isinstance(result, dict) and not _private(result) and isinstance(result.get("completed"), str):
                author = calls.get(("peer",sender), clean(sender[:100]) or "agent")
                yield entry("review", result["completed"], peer=author, direction="in", call=key)
        return
    words = public_reply(words, structured and bool(peer))
    yield (entry("review", words, peer=peer, direction="in", call=key) if peer else entry("output", words, call=key))


def async_notice(row, seen=None):
    """The published notice, never the arguments of an attempted or failed tool call."""
    if row.get("type")!="event_msg":
        return None
    p=_object(row.get("payload"))
    item=_object(p.get("item"))
    if (p.get("type")!="item_completed" or item.get("type")!="AgentMessage"
            or item.get("delivery")!="async"
            or any(_private(x) or x.get("isMeta") or x.get("isSidechain") for x in (row,p,item))):
        return None
    if not isinstance(item.get("content"),list):
        return None
    text="\n".join(x["text"] for x in item["content"] if isinstance(x,dict) and x.get("type")=="Text"
                   and isinstance(x.get("text"),str) and not _private(x) and not x.get("isMeta") and not x.get("isSidechain"))
    return public_notice(item,text,seen)


def public_questions(item):
    """Keep original indices privately so filtering one question cannot shift the next answer."""
    if isinstance(item.get("questions"),list):
        for i,q in enumerate(item["questions"][:12]):
            if (not isinstance(q,dict) or _private(q) or q.get("isSecret") or q.get("isMeta")
                    or q.get("isSidechain") or not isinstance(q.get("title"),str)):
                continue
            options=q.get("options")
            yield i,{"title":clean(q["title"])[:1024],"options":
                [clean(x)[:512] for x in options[:16] if isinstance(x,str)] if isinstance(options,list) else []}


def public_notice(item,text,seen=None):
    """Shared public fields of Codex rollout and app-server notices."""
    key=item.get("id")
    if (not isinstance(key,str) or not 0<len(key)<=200 or _private(item)
            or item.get("isMeta") or item.get("isSidechain")
            or item.get("phase") not in (None,"commentary","partial_answer","final_answer")):
        return None
    slot=("public_notice",key)
    if seen is not None and slot in seen:
        return None
    questions=[q for _,q in public_questions(item)]
    if questions and not (isinstance(text,str) and text.strip()):
        text="\n\n".join("\n".join([q["title"],*("- "+o for o in q["options"])]) for q in questions)
    result=entry("chat",text,who="assistant",notice=True)
    if not result:
        return None
    if seen is not None:
        seen[slot]=True
    if questions:
        result["questions"]=questions
    return result


def _events(row, agent, calls, offset):
    """Parse only recognized public fields. Unknown events (incl. reasoning) never become a raw fallback."""
    if _private(row) or row.get("isMeta") or row.get("isSidechain"):
        return
    kind = row.get("type")
    if agent == "codex":
        if kind == "event_msg":
            if msg:=async_notice(row,calls):
                yield msg
        elif kind == "workbench.steered":
            yield entry("chat",row.get("text"),who="user",steered=True)
        elif kind == "response_item":
            p = _object(row.get("payload"))
            if _private(p):
                return
            if p.get("type") == "message" and p.get("role") in _PUBLIC:
                role = p["role"]
                for part in p.get("content") or []:
                    if (isinstance(part, dict) and not part.get("thought")
                            and part.get("type") == ("input_text" if role == "user" else "output_text")):
                        yield from _say(role, part.get("text"))
            elif p.get("type") == "function_call":
                yield from _call(calls, p.get("name"), p.get("arguments"), p.get("call_id"))
            elif p.get("type") == "function_call_output":
                yield from _result(calls, p.get("call_id"), p.get("output"))
        elif kind == "item.completed":
            item = _object(row.get("item"))
            if _private(item) or item.get("isMeta") or item.get("isSidechain"):
                return
            if item.get("type") == "agent_notice":
                if msg:=public_notice(item,item.get("text"),calls):
                    msg["id"]="notice-"+item["id"]
                    yield msg
            elif item.get("type") == "agent_message":
                yield from _say("assistant", item.get("text"))
            elif item.get("type") == "command_execution":
                key = item.get("id") or str(offset)
                yield from _call(calls, "shell", item, key)
                yield from _result(calls, key, item.get("aggregated_output"))
            elif item.get("type") == "file_change":
                for change in item.get("changes", []):
                    yield entry("command", change.get("path"))
            elif item.get("type") == "collab_tool_call":
                yield from _call(calls, item.get("tool"), item, item.get("id"))
                for author, response in (item.get("agents_states") or {}).items():
                    if isinstance(response, dict) and not _private(response) and response.get("status") in (None,"completed"):
                        yield entry("review", response.get("message"), peer=clean(author[:100]) or "agent", direction="in")
        return
    if agent == "claude":
        if kind in _PUBLIC:
            content = _object(row.get("message")).get("content")
            if isinstance(content, str):
                yield from _say(kind, content)
            elif isinstance(content, list):
                for p in content:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "text" and not p.get("thought"):
                        yield from _say(kind, p.get("text"))
                    elif kind == "assistant" and p.get("type") == "tool_use":
                        yield from _call(calls, p.get("name"), p.get("input"), p.get("id"))
                    elif kind == "user" and p.get("type") == "tool_result":
                        yield from _result(calls, p.get("tool_use_id"), p.get("content"))
        elif kind == "result":
            yield from _say("assistant", row.get("result"))
        elif kind is None and "at" in row and "state" in row:
            yield entry("output", row.get("text"))
        return
    if agent == "kimi":
        obj = row["message"]["message"] if kind == "agent.message.appended" else row
        if obj.get("role") == "tool":
            yield from _result(calls, obj.get("tool_call_id"), obj.get("content"))
        elif obj.get("role") in _PUBLIC:
            yield from _say(obj["role"], _content(obj.get("content")))
            for tool in obj.get("tool_calls") or []:
                func = tool.get("function", {})
                yield from _call(calls, func.get("name"), func.get("arguments"), tool.get("id"))
        return
    if agent == "gemini":
        if row.get("event") == "result":
            yield from _say("assistant", row["result"].get("response"))
        elif row.get("event") == "step_update":
            step = row["step_update"]
            if step.get("step_type") == "agent_response":
                yield from _say("assistant", step.get("text_delta"))
            elif step.get("step_type") in ("run_command", "write_to_file", "view_file", "ask_permission"):
                yield entry("command", step["step_type"])
            elif step.get("step_type") == "tool" and step.get("state") == "ACTIVE" and step.get("summary"):
                yield entry("command", str(step.get("tool_name") or "").replace("_", " ") + ": " + step["summary"])
        elif kind in ("user", "gemini"):
            content = row.get("content")
            if isinstance(content, list):
                content = "\n".join(p["text"] for p in content if isinstance(p, dict) and isinstance(p.get("text"), str)
                                    and p.get("type", "text") == "text" and not p.get("thought"))
            yield from _say("user" if kind == "user" else "assistant", content)


def matches(event, mode):
    return (mode == "all" or event["kind"] == mode or (mode == "terminal" and event["kind"] in ("command", "output"))
            or (mode == "notice" and event.get("notice") is True))


def read_page(path: Path, agent: str, *, before=None, limit=36, mode="all", managed=False):
    """A cursor is the end of a record plus an optional intra-record slot. Appending doesn't shift older pages."""
    if not 1 <= limit <= 80 or mode not in MODES or (before and not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,9})?", before)):
        raise ValueError("Invalid log cursor or filter.")
    if agent == "gemini" and path.suffix == ".db":
        from .gemini import database_page
        return database_page(path, before, limit, mode)
    if agent == "gemini" and path.suffix == ".json":
        from .gemini import legacy_page
        return legacy_page(path, before, limit, mode)
    end, _, slot = (before or "").partition(".")
    try:
        with path.open("rb") as f:
            length = f.seek(0, 2)
            end = min(length, int(end)) if end else length
            boundary = max(0, end - PAGE_BYTES)
            start = max(0, boundary - CONTEXT_BYTES)
            f.seek(start)
            raw = f.read(end - start)
    except OSError:
        return {"items": [], "before": None, "unavailable": True}
    calls, events = {}, deque(maxlen=limit + 1)
    pos, previous = start, boundary
    for line in raw.splitlines(keepends=True):
        offset, pos = pos, pos + len(line)
        if pos <= boundary:
            previous = pos
        if offset == start and start or not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            for index, e in enumerate(_events(row, agent, calls, offset)):
                if pos <= boundary or (pos == end and slot and index >= int(slot)) or not e or not matches(e, mode):
                    continue
                if managed and agent == "gemini" and row.get("event") == "step_update" and e["kind"] == "chat":
                    # Jobs already assembles these deltas and provides the full current response.
                    continue
                e.setdefault("id",f"{offset}.{index}")
                stamp = row.get("timestamp") or row.get("at")
                if isinstance(stamp, (str, int)) and len(str(stamp)) < 50:
                    e["time"] = stamp
                events.append((pos, index, e))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            continue
    cursor = str(previous) if previous else None
    if len(events) > limit:
        events.popleft()
        pos, index, _ = events[0]
        cursor = f"{pos}.{index}"
    return {"items": [e for _, _, e in events], "before": cursor}
