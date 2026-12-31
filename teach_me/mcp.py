"""讲解器的自定义工具，走 HTTP MCP（无状态 JSON-RPC）。每轮对话一个 TurnContext。"""
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from . import learn_tools
from .refs import ToolError, parse_ref, read_lines, ref_ok
from .safety import redact

MAX_CITE = 120
TOOLS = [
    {"name": "draw", "description": "在右栏显示一张 Mermaid 图。讲结构、调用顺序、状态变化、表关系时用。",
     "inputSchema": {"type": "object", "required": ["title", "mermaid", "node_refs"], "properties": {
         "title": {"type": "string", "description": "图的中文标题"},
         "mermaid": {"type": "string", "description": "Mermaid 源码，不带 ``` 围栏"},
         "node_refs": {"type": "object", "additionalProperties": {"type": "string"},
                       "description": "图中节点 id → 出处 'repo 内相对路径:行号'，用户可以点节点追问"}}}},
    {"name": "cite", "description": f"引用一段代码：显示给用户，并把带行号的原文返回给你核对。一次最多 {MAX_CITE} 行。",
     "inputSchema": {"type": "object", "required": ["path", "start", "end"], "properties": {
         "path": {"type": "string", "description": "repo 内相对路径"},
         "start": {"type": "integer"}, "end": {"type": "integer"}}}},
    {"name": "get_events", "description": "查这个 repo 里 coding agent（Claude Code / Codex）最近做了什么。给 event_id 看某一条的全文。",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "description": "默认 40，最多 100"},
         "session_id": {"type": "string"}, "text": {"type": "string", "description": "按内容或文件名过滤"},
         "event_id": {"type": "integer"}}}},
] + learn_tools.TOOLS


@dataclass
class TurnContext:
    repo_id: str
    repo_path: str
    message_id: int
    store: Any
    publish: Callable[[str, dict], None]
    user_text: str = ""             # 用户这一轮的原话
    probe_id: int | None = None     # 这一轮要判的题
    may_ask: bool = False           # 这一轮能不能出题
    may_map: bool = False           # 这一轮能不能重写学习地图
    warned: bool = False            # 已经提醒过「有学习记录的概念不见了」


def _cite(ctx, path, start, end):
    lines = read_lines(ctx.repo_path, path)
    if not 1 <= start <= end <= len(lines):
        raise ToolError(f"行号不对：{path} 共 {len(lines)} 行，你给的是 {start}-{end}")
    if end - start + 1 > MAX_CITE:
        raise ToolError(f"一次最多引用 {MAX_CITE} 行，请只引用关键的几行")
    text = redact("\n".join(lines[start - 1:end]))
    card = _card(ctx, "code", {"path": path.replace("\\", "/"), "start": start, "end": end, "text": text})
    return f"已显示 card #{card['id']}。\n" + "\n".join(f"{start + i}\t{ln}" for i, ln in enumerate(text.split("\n")))


def _draw(ctx, title, mermaid, node_refs=None):
    src = re.sub(r"^\s*```(?:mermaid)?\s*\n|\n\s*```\s*$", "", mermaid).strip()
    good, bad = {}, []
    for node, ref in (node_refs or {}).items():
        where = parse_ref(ref)
        ok = where and ref_ok(ctx.repo_path, *where)
        good.update({node: ref}) if ok else bad.append(f"{node} → {ref}")
    card = _card(ctx, "diagram", {"title": title, "mermaid": src, "node_refs": good})
    warn = f"\n这些节点的出处不存在，已去掉，请核对：{'；'.join(bad)}" if bad else ""
    return f"已显示 card #{card['id']}。{warn}"


def _card(ctx, kind, payload):
    card = ctx.store.add_card(ctx.repo_id, ctx.message_id, kind, payload)
    ctx.publish("card", card)
    return card


def format_event(e: dict, limit: int | None = 200) -> str:
    text = e["text"] if limit is None or len(e["text"]) <= limit else e["text"][:limit] + "…"
    when = time.strftime("%m-%d %H:%M:%S", time.localtime(e["ts"]))
    head = " ".join(x for x in (f"#{e['id']}", when, e["source"], e["session_id"][:8], e["kind"], e["tool"], " ".join(e["files"])) if x)
    diff = f"\n{e['diff']}" if e["diff"] and limit is None else ""
    return f"{head}\n{text}{diff}"


def _get_events(ctx, limit=40, session_id=None, text=None, event_id=None):
    if event_id is not None:
        e = ctx.store.event(ctx.repo_id, event_id)
        if not e:
            raise ToolError(f"没有事件 #{event_id}")
        return format_event(e, None)
    rows = ctx.store.events(ctx.repo_id, limit=max(1, min(limit, 100)), session_id=session_id, text=text)
    return "\n\n".join(format_event(e) for e in rows) or "没有符合条件的事件。"


HANDLERS = {"cite": _cite, "draw": _draw, "get_events": _get_events, **learn_tools.HANDLERS}


def handle(ctx: TurnContext, req: dict) -> dict | None:
    if "id" not in req:
        return None
    method, params = req.get("method"), req.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                  "serverInfo": {"name": "teach_me", "version": "0.1"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = _call(ctx, params.get("name"), params.get("arguments") or {})
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": req["id"], "result": result}


def _call(ctx, name, args) -> dict:
    try:
        if name not in HANDLERS:
            raise ToolError(f"没有工具 {name}")
        return {"content": [{"type": "text", "text": HANDLERS[name](ctx, **args)}]}
    except (ToolError, PermissionError, TypeError, ValueError, AttributeError, OSError) as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
