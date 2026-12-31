import json
from datetime import datetime, timezone
from pathlib import Path

from teach_me.sources import claude, codex
from teach_me.sources.human import is_human

TS = "2026-12-22T10:00:00.000Z"


def cl(rec):
    return claude.parse({"timestamp": TS, "sessionId": "s1", **rec}, "f.jsonl", 7)


def user(content, **kw):
    return {"type": "user", "message": {"role": "user", "content": content}, **kw}


def asst(blocks, stop="tool_use", **kw):
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks, "stop_reason": stop}, **kw}


def test_claude_typed_prompt():
    [e] = cl(user("修一下登录", promptSource="typed"))
    assert (e.kind, e.text, e.source, e.session_id, e.raw_file, e.raw_offset) == ("user_prompt", "修一下登录", "claude", "s1", "f.jsonl", 7)
    assert e.ts == datetime(2026, 12, 22, 10, tzinfo=timezone.utc).timestamp()


def test_claude_machine_text_is_not_a_user_prompt():
    assert cl(user("Base directory for this skill: x")) == []
    assert cl(user("<task-notification>x</task-notification>")) == []
    assert cl(user("hello", isMeta=True)) == []


def test_claude_tool_call_and_result_share_call_id():
    [c] = cl(asst([{"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": "D:\\r\\a.py", "old_string": "x", "new_string": "y"}}]))
    [r] = cl(user([{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "ok"}]}]))
    assert (c.kind, c.tool, c.files, c.call_id) == ("tool_call", "Edit", ["D:\\r\\a.py"], "t1")
    assert (r.kind, r.text, r.call_id) == ("tool_result", "ok", "t1")


def test_claude_bash_shows_the_command():
    [c] = cl(asst([{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q", "description": "Run tests"}}]))
    assert "pytest -q" in c.text and "Run tests" in c.text


def test_claude_text_and_end_of_turn():
    es = cl(asst([{"type": "text", "text": "改好了"}], stop="end_turn"))
    assert [e.kind for e in es] == ["assistant_text", "turn_end"]


def test_claude_thinking_only_when_readable():
    assert cl(asst([{"type": "thinking", "thinking": "", "signature": "x"}])) == []
    assert cl(asst([{"type": "thinking", "thinking": "先看测试", "signature": "x"}]))[0].kind == "reasoning"


def test_claude_ignores_sidechain_and_bookkeeping():
    assert cl(asst([{"type": "text", "text": "x"}], isSidechain=True)) == []
    assert cl({"type": "api-request-blob", "message": {"role": "user", "content": "x"}}) == []


def cx(payload, type="event_msg"):
    return codex.parse({"timestamp": TS, "type": type, "payload": payload}, "r.jsonl", 3, "c1")


def item(**it):
    return cx({"type": "item_completed", "item": it})


def test_codex_messages():
    [u] = item(type="UserMessage", id="1", content=[{"type": "text", "text": "加日志"}])
    [a] = item(type="AgentMessage", id="2", content=[{"type": "Text", "text": "好的"}])
    assert (u.kind, u.text, u.session_id, u.source) == ("user_prompt", "加日志", "c1", "codex")
    assert (a.kind, a.text) == ("assistant_text", "好的")


def test_codex_command_gives_call_and_result():
    c, r = item(type="CommandExecution", id="3", command=["bash", "-lc", "ls"], aggregated_output="a.py", exit_code=0, status="completed")
    assert (c.kind, c.call_id, r.kind, r.call_id) == ("tool_call", "3", "tool_result", "3")
    assert "ls" in c.text and "a.py" in r.text


def test_codex_failed_command_says_so():
    _, r = item(type="CommandExecution", id="3", command=["x"], aggregated_output="boom", exit_code=2, status="failed")
    assert "2" in r.text and "boom" in r.text


def test_codex_file_change_has_files_and_diff():
    [e] = item(type="FileChange", id="4", changes={"D:\\r\\a.py": {"type": "update", "unified_diff": "@@ -1 +1 @@\n-a\n+b\n"}})
    assert (e.kind, e.files) == ("tool_call", ["D:\\r\\a.py"])
    assert "+b" in e.diff


def test_codex_sensitive_file_diff_is_withheld():
    [e] = item(type="FileChange", id="4", changes={"D:\\r\\.env": {"type": "add", "content": "FOO=supersecretvalue"}})
    assert "supersecret" not in (e.diff or "") + e.text


def test_codex_mcp_call():
    c, r = item(type="McpToolCall", id="5", server="docs", tool="search", arguments={"q": "x"}, result={"content": [{"type": "text", "text": "hit"}]})
    assert "docs" in c.tool and "search" in c.tool and "hit" in r.text


def test_codex_reasoning_only_with_summary():
    assert item(type="Reasoning", id="6", summary_text=[], raw_content=[]) == []
    assert item(type="Reasoning", id="6", summary_text=["先查调用方"])[0].kind == "reasoning"


def test_codex_turn_end_and_noise():
    assert cx({"type": "task_complete"})[0].kind == "turn_end"
    assert cx({"type": "token_count"}) == []
    assert cx({"type": "message", "role": "user", "content": []}, type="response_item") == []


def test_secret_in_tool_result_is_redacted_even_across_the_cut():
    secret = "sk-ant-api03-" + "q" * 60
    [r] = cl(user([{"type": "tool_result", "tool_use_id": "t", "content": "x" * 3980 + " " + secret}]))
    assert "qqqq" not in r.text and len(r.text) < 4100


def test_malformed_records_do_not_raise():
    for rec in ({}, {"type": "user"}, {"type": "assistant", "message": {"content": [None, 3]}}, {"type": "user", "message": None}):
        claude.parse(rec, "f", 0)
    for rec in ({}, {"type": "event_msg"}, {"type": "event_msg", "payload": {"type": "item_completed", "item": None}}):
        codex.parse(rec, "f", 0, "c")


def test_claude_headless_prompt_is_shown_but_injected_text_is_not():
    assert cl(user("加个函数", promptSource="sdk"))[0].kind == "user_prompt"
    assert cl(user("<task-notification>x</task-notification>", promptSource="sdk")) == []
    assert cl(user("x", promptSource="system")) == []


SECRET_TEXT = "DATABASE_URL=postgres://admin:Sup3rPw@h/db\nSMTP_PASS=correcthorse"


def session(*recs):
    hidden = set()
    return [e for r in recs for e in claude.parse({"timestamp": TS, "sessionId": "s1", **r}, "f", 0, hidden)]


def tool(name, **inp):
    return asst([{"type": "tool_use", "id": "t1", "name": name, "input": inp}])


def result(text, **kw):
    return user([{"type": "tool_result", "tool_use_id": "t1", "content": text}], **kw)


def test_env_file_contents_never_reach_the_timeline():
    cases = [(tool("Write", file_path="D:\\r\\.env", content=SECRET_TEXT), result("ok")),
             (tool("Read", file_path="D:\\r\\.env"), result(SECRET_TEXT)),
             (tool("Bash", command="cat ./.env"), result(SECRET_TEXT)),
             (tool("PowerShell", command='Get-Content "D:\\r\\.env.local"'), result(SECRET_TEXT)),
             (tool("Bash", command=f"cat > .env <<'E'\n{SECRET_TEXT}\nE"), result(""))]
    for recs in cases:
        es = session(*recs)
        assert [e.kind for e in es] == ["tool_call", "tool_result"]
        assert not any("Sup3r" in e.text or "correcthorse" in e.text for e in es)


def test_env_result_hidden_even_when_the_call_was_before_our_window():
    [e] = session(result(SECRET_TEXT, toolUseResult={"file": {"filePath": "D:\\r\\.env"}}))
    assert "Sup3r" not in e.text


def test_grep_hits_inside_env_are_hidden():
    [_, e] = session(tool("Grep", pattern="PASS"), result("src/a.py:3:PASS = 1\n.env:2:SMTP_PASS=correcthorse\nD:\\r\\.env:9:X=zzzzzz"))
    assert "src/a.py:3:PASS = 1" in e.text and "correcthorse" not in e.text and "zzzzzz" not in e.text


def test_ordinary_command_is_untouched():
    es = session(tool("Bash", command="python -m venv .venv && echo env"), result("done"))
    assert "venv .venv" in es[0].text and es[1].text == "done"


def test_codex_command_on_env_is_hidden():
    es = item(type="CommandExecution", id="3", command=["bash", "-lc", "cat .env"], aggregated_output=SECRET_TEXT, exit_code=0)
    assert not any("Sup3r" in e.text for e in es)
