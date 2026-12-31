"""Claude Code 转录 (~/.claude/projects/*/*.jsonl) → Event。"""
import json

from ..events import Event, parse_ts
from ..safety import WITHHELD, hide_sensitive_lines, is_sensitive, mentions_sensitive
from .human import is_human, message_text


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or f"[{b.get('type')}]" for b in content if isinstance(b, dict))
    return ""


def _touches_sensitive(inp: dict) -> bool:
    paths = (inp.get(k) for k in ("file_path", "notebook_path", "path", "glob"))
    return any(isinstance(p, str) and is_sensitive(p) for p in paths) or mentions_sensitive(str(inp.get("command") or ""))


def _result_is_sensitive(rec: dict) -> bool:
    """调用那一条可能在我们开始读之前，所以结果自己带的路径也要看。"""
    r = rec.get("toolUseResult")
    if not isinstance(r, dict):
        return False
    f = r.get("file") if isinstance(r.get("file"), dict) else r
    return is_sensitive(f.get("filePath") or "")


def _is_prompt(rec) -> bool:
    """给 agent 的要求。claude -p 发来的（sdk）也算，只要内容不是机器注入的。"""
    return is_human(rec) or (rec.get("promptSource") == "sdk" and is_human({**rec, "promptSource": None}))


def _call_text(inp: dict) -> str:
    if "command" in inp:
        head = f"# {inp['description']}\n" if inp.get("description") else ""
        return f"{head}{inp['command']}"
    return json.dumps(inp, ensure_ascii=False, indent=1)


def parse(rec: dict, raw_file: str, offset: int, hidden: set | None = None) -> list[Event]:
    """hidden 记着碰过敏感文件的调用，同一份日志的各条记录要共用一个。"""
    hidden = set() if hidden is None else hidden
    kind, msg = rec.get("type"), rec.get("message")
    if kind not in ("user", "assistant") or not isinstance(msg, dict) or rec.get("isSidechain"):
        return []

    def ev(k, **kw):
        return Event(parse_ts(rec.get("timestamp")), "claude", rec.get("sessionId") or "", k,
                     raw_file=raw_file, raw_offset=offset, **kw)

    content = msg.get("content")
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    out = []
    if kind == "user":
        for b in blocks:
            if b.get("type") == "tool_result":
                secret = b.get("tool_use_id") in hidden or _result_is_sensitive(rec)
                text = WITHHELD if secret else hide_sensitive_lines(_result_text(b.get("content")))
                out.append(ev("tool_result", text=text, call_id=b.get("tool_use_id")))
        if not out and _is_prompt(rec):
            out.append(ev("user_prompt", text=message_text(rec)))
        return out

    thinking = "\n".join(b.get("thinking") or "" for b in blocks if b.get("type") == "thinking").strip()
    if thinking:
        out.append(ev("reasoning", text=thinking))
    if message_text(rec).strip():
        out.append(ev("assistant_text", text=message_text(rec)))
    for b in blocks:
        if b.get("type") == "tool_use":
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            path = inp.get("file_path") or inp.get("notebook_path")
            secret = _touches_sensitive(inp)
            if secret:
                hidden.add(b.get("id"))
            out.append(ev("tool_call", text=WITHHELD if secret else _call_text(inp), tool=b.get("name"), call_id=b.get("id"),
                          files=[path] if path else []))
    if msg.get("stop_reason") == "end_turn" and out:
        out.append(ev("turn_end"))
    return out
