"""Codex 会话 (~/.codex/sessions/**/rollout-*.jsonl) → Event。只看 event_msg：每件事完成后记一次，内容最全。"""
import json

from ..events import Event, parse_ts
from ..safety import WITHHELD, hide_sensitive_lines, is_sensitive, mentions_sensitive


def _texts(content) -> str:
    return "\n".join(c.get("text") or "" for c in content or [] if isinstance(c, dict)).strip()


def _diff(changes: dict) -> str:
    parts = []
    for path, c in changes.items():
        if is_sensitive(path):
            parts.append(f"--- {path}\n（敏感文件，不显示内容）")
            continue
        body = c.get("unified_diff")
        if body is None:
            sign = "-" if c.get("type") == "delete" else "+"
            body = "\n".join(sign + ln for ln in (c.get("content") or "").splitlines())
        parts.append(f"--- {path}\n{body}")
    return "\n".join(parts)


def parse(rec: dict, raw_file: str, offset: int, session_id: str) -> list[Event]:
    p = rec.get("payload")
    if rec.get("type") != "event_msg" or not isinstance(p, dict):
        return []

    def ev(k, **kw):
        return Event(parse_ts(rec.get("timestamp")), "codex", session_id, k, raw_file=raw_file, raw_offset=offset, **kw)

    if p.get("type") == "task_complete":
        return [ev("turn_end")]
    it = p.get("item")
    if p.get("type") != "item_completed" or not isinstance(it, dict):
        return []
    kind, cid = it.get("type"), it.get("id")
    if kind in ("UserMessage", "AgentMessage"):
        text = _texts(it.get("content"))
        return [ev("user_prompt" if kind == "UserMessage" else "assistant_text", text=text)] if text else []
    if kind == "Reasoning":
        text = "\n".join(it.get("summary_text") or []).strip()
        return [ev("reasoning", text=text)] if text else []
    if kind == "CommandExecution":
        cmd = it.get("command")
        cmd = " ".join(cmd) if isinstance(cmd, list) else str(cmd or "")
        code = it.get("exit_code")
        head = f"[退出码 {code}]\n" if code else ""
        secret = mentions_sensitive(cmd)
        output = WITHHELD if secret else hide_sensitive_lines(it.get("aggregated_output") or "")
        return [ev("tool_call", text=WITHHELD if secret else cmd, tool="命令", call_id=cid),
                ev("tool_result", text=head + output, call_id=cid)]
    if kind == "FileChange":
        changes = {k: v for k, v in (it.get("changes") or {}).items() if isinstance(v, dict)}
        return [ev("tool_call", text="\n".join(f"{c.get('type')} {f}" for f, c in changes.items()), tool="改文件",
                   files=list(changes), call_id=cid, diff=_diff(changes))]
    if kind == "McpToolCall":
        res = it.get("result")
        text = _texts(res.get("content")) if isinstance(res, dict) else ""
        return [ev("tool_call", text=json.dumps(it.get("arguments"), ensure_ascii=False),
                   tool=f"{it.get('server')}.{it.get('tool')}", call_id=cid),
                ev("tool_result", text=text or json.dumps(res or it.get("error"), ensure_ascii=False), call_id=cid)]
    return []
