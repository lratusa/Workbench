import json
import os
from pathlib import Path

import pytest

from workbench import sessions
from workbench.sessions import Proc, Sessions

NOW = 1_800_000_000


def write_jsonl(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    os.utime(path, (NOW - 5, NOW - 5))


def codex_rollout(home, sid, cwd, *kinds, source="cli", age=5, message=None):
    rows = [{"type": "session_meta", "payload": {"id": sid, "cwd": cwd, "source": source, "timestamp": "2027-01-15T07:00:00Z"}}]
    if message:
        rows.append({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": message}]}})
    rows += [{"type": "event_msg", "payload": {"type": k}} for k in kinds]
    path = home / ".codex/sessions/2027/01/15" / f"rollout-{sid}.jsonl"
    write_jsonl(path, *rows)
    os.utime(path, (NOW - age, NOW - age))


def view(home, claude=(), procs=()):
    return Sessions(home, claude=lambda: json.dumps(list(claude)), procs=lambda: list(procs), now=lambda: NOW).list()


@pytest.mark.parametrize("raw,shown", [("busy", "working"), ("idle", "idle"), ("waiting", "needs you")])
def test_claude_status(tmp_path, raw, shown):
    [s] = view(tmp_path, [{"pid": 1, "cwd": "D:\\p\\X", "kind": "interactive", "startedAt": NOW * 1000, "sessionId": "a", "name": "N", "status": raw}])
    assert (s["agent"], s["title"], s["folder"], s["status"]) == ("claude", "N", "X", shown)


def test_blocked_background_claude_needs_you(tmp_path):
    [s] = view(tmp_path, [{"cwd": "D:\\p\\X", "kind": "background", "startedAt": NOW * 1000, "sessionId": "a", "name": "N", "state": "blocked"}])
    assert s["status"] == "needs you"


def test_claude_shows_what_it_last_said(tmp_path):
    write_jsonl(tmp_path / ".claude/projects/D--p-X/a.jsonl",
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "正在算"}]}},
                {"type": "user", "message": {"content": "ok"}})
    [s] = view(tmp_path, [{"pid": 1, "cwd": "D:\\p\\X", "startedAt": NOW * 1000, "sessionId": "a", "name": "N", "status": "busy"}])
    assert s["last"] == "正在算"


@pytest.mark.parametrize("kinds,shown", [(["task_started"], "working"), (["task_started", "task_complete"], "idle"),
                                         (["task_started", "turn_aborted"], "idle")])
def test_codex_terminal_status(tmp_path, kinds, shown):
    codex_rollout(tmp_path, "c1", "D:\\p\\Y", *kinds, message="hello")
    [s] = view(tmp_path, procs=[Proc(9, "codex", "D:\\p\\Y", [], NOW - 100)])
    assert (s["agent"], s["folder"], s["status"], s["last"]) == ("codex", "Y", shown, "hello")


def test_codex_resume_uses_the_session_named_on_its_command_line(tmp_path):
    codex_rollout(tmp_path, "newer", "D:\\p\\Y", "task_started", "task_complete")
    codex_rollout(tmp_path, "wanted", "D:\\p\\Y", "task_started", age=50)
    [s] = view(tmp_path, procs=[Proc(9, "codex", "D:\\p\\Y", ["resume", "wanted"], NOW - 100)])
    assert s["status"] == "working"


def test_codex_app_session_shows_only_while_working(tmp_path):
    codex_rollout(tmp_path, "busy", "D:\\p\\A", "task_started")
    codex_rollout(tmp_path, "done", "D:\\p\\B", "task_started", "task_complete")
    codex_rollout(tmp_path, "stale", "D:\\p\\C", "task_started", age=3 * 3600)
    assert [s["folder"] for s in view(tmp_path)] == ["A"]


def test_codex_internal_reviewers_are_hidden(tmp_path):
    codex_rollout(tmp_path, "g", "D:\\p\\A", "task_started", source={"subagent": {"other": "guardian"}})
    assert view(tmp_path) == []


@pytest.mark.parametrize("last,shown", [("agent.turn.started", "working"), ("agent.turn.ended", "idle")])
def test_kimi_status(tmp_path, last, shown):
    d = tmp_path / ".kimi-code/sessions/wd_z/session_1"
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({"id": "session_1", "cwd": "D:\\p\\Z", "updatedAt": NOW * 1000, "title": "Kimi work"}))
    said = {"message": {"role": "assistant", "content": [{"type": "think", "think": "hm"}, {"type": "text", "text": "看完了"}]}}
    write_jsonl(d / "agents/main/wire.jsonl", {"type": "agent.message.appended", "message": said}, {"type": last})
    [s] = view(tmp_path, procs=[Proc(7, "kimi", "D:\\p\\Z", [], NOW - 60)])
    assert (s["agent"], s["title"], s["folder"], s["status"]) == ("kimi", "Kimi work", "Z", shown)
    assert s["last"] == "看完了"


def test_kimi_sessions_path_follows_kimi_code_home(tmp_path, monkeypatch):
    monkeypatch.delenv("KIMI_CODE_HOME", raising=False)
    assert sessions.kimi_sessions_path(tmp_path) == tmp_path / ".kimi-code/sessions"
    assert sessions.kimi_sessions_path() == Path.home() / ".kimi-code/sessions"
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path / "kc"))
    assert sessions.kimi_sessions_path() == tmp_path / "kc/sessions"
    assert sessions.kimi_sessions_path(tmp_path) == tmp_path / ".kimi-code/sessions"
    monkeypatch.setenv("KIMI_CODE_HOME", "relative-kimi")
    assert sessions.kimi_sessions_path() == Path.home() / ".kimi-code/sessions"


def test_process_without_records_is_still_listed(tmp_path):
    [s] = view(tmp_path, procs=[Proc(7, "kimi", "D:\\p\\Z", [], NOW - 60)])
    assert s["status"] == "open"


def test_one_broken_source_does_not_hide_the_others(tmp_path):
    codex_rollout(tmp_path, "c1", "D:\\p\\Y", "task_started")

    def boom():
        raise OSError("claude missing")
    out = Sessions(tmp_path, claude=boom, procs=lambda: [], now=lambda: NOW).list()
    assert [s["agent"] for s in out] == ["codex"]


def test_needs_you_then_working_come_first(tmp_path):
    row = lambda i, st: {"pid": i, "cwd": "D:\\p\\X", "startedAt": NOW * 1000, "sessionId": str(i), "name": st, "status": st}
    assert [s["title"] for s in view(tmp_path, [row(1, "idle"), row(2, "busy"), row(3, "waiting")])] == ["waiting", "busy", "idle"]


def test_codex_silent_mid_task_is_shown_as_stuck_not_working(tmp_path):
    codex_rollout(tmp_path, "c1", "D:\\p\\Y", "task_started", age=3 * 3600)
    [s] = view(tmp_path, procs=[Proc(9, "codex", "D:\\p\\Y", ["resume", "c1"], NOW - 100)])
    assert s["status"] == "gone quiet"


def test_sessions_forgotten_for_days_go_last(tmp_path):
    row = lambda i, st, days: {"pid": i, "cwd": "D:\\p\\X", "startedAt": (NOW - days * 86400) * 1000, "sessionId": str(i), "name": f"{st}{days}", "status": st}
    out = view(tmp_path, [row(1, "waiting", 77), row(2, "idle", 0), row(3, "waiting", 0)])
    assert [s["title"] for s in out] == ["waiting0", "idle0", "waiting77"]


def test_a_session_shows_its_recent_conversation(tmp_path):
    write_jsonl(tmp_path / ".claude/projects/D--p-X/a.jsonl",
                {"type": "user", "message": {"content": "数一下鱼"}},
                {"type": "user", "isMeta": True, "message": {"content": "hidden"}},
                {"type": "user", "message": {"content": "<command-name>/clear</command-name>"}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "raw"}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "42"}]}})
    claude = [{"cwd": "D:\\p\\X", "startedAt": NOW * 1000, "sessionId": "a", "name": "N", "status": "idle"}]
    sessions = Sessions(tmp_path, claude=lambda: json.dumps(claude), procs=lambda: [], now=lambda: NOW)
    assert sessions.one("a")["recent"] == [{"who": "user", "text": "数一下鱼"}, {"who": "assistant", "text": "42"}]
    assert sessions.one("b") is None and sessions.one("../a") is None


def test_codex_sessions_can_be_opened_by_id(tmp_path):
    codex_rollout(tmp_path, "c1", "D:\\p\\Y", "task_started", "task_complete", message="hello")
    sessions = Sessions(tmp_path, claude=lambda: "[]", procs=lambda: [Proc(9, "codex", "D:\\p\\Y", [], NOW - 100)], now=lambda: NOW)
    assert sessions.one("c1")["recent"] == [{"who": "assistant", "text": "hello"}]


def test_a_terminal_without_a_known_session_has_no_id(tmp_path):
    [s] = view(tmp_path, procs=[Proc(9, "codex", "D:\\p\\Y", [], NOW - 100)])
    assert s["id"] is None


def test_the_conversation_is_found_behind_big_tool_output(tmp_path):
    log = tmp_path / ".claude/projects/D--p-X/a.jsonl"
    big = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * 900_000}]}}
    write_jsonl(log, {"type": "user", "message": {"content": "go"}}, big, big)
    claude = [{"cwd": "D:\\p\\X", "startedAt": NOW * 1000, "sessionId": "a", "name": "N", "status": "busy"}]
    sessions = Sessions(tmp_path, claude=lambda: json.dumps(claude), procs=lambda: [], now=lambda: NOW)
    assert sessions.one("a")["recent"] == [{"who": "user", "text": "go"}]
    write_jsonl(log, {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}})
    os.utime(log, (NOW, NOW))
    assert sessions.one("a")["recent"] == [{"who": "assistant", "text": "done"}]


def test_a_claude_session_without_a_saved_conversation_cannot_be_opened(tmp_path):
    [s] = view(tmp_path, [{"cwd": "D:\\p\\X", "kind": "background", "startedAt": NOW * 1000, "sessionId": "a", "name": "N", "state": "blocked"}])
    assert s["id"] is None and s["status"] == "needs you"


def test_a_list_that_fails_once_does_not_close_an_open_session(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "CACHE", -1)
    write_jsonl(tmp_path / ".claude/projects/D--p-X/a.jsonl", {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}})
    codex_rollout(tmp_path, "c1", "D:\\p\\Y", "task_started")
    listing, clock = [json.dumps([{"cwd": "D:\\p\\X", "sessionId": "a", "name": "N", "status": "idle"}])], [NOW]
    terminals = [[Proc(1, "codex", "D:\\p\\Y", [], NOW - 60)]]
    seen = Sessions(tmp_path, claude=lambda: listing[0], procs=lambda: terminals[0].copy(), now=lambda: clock[0])
    assert seen.one("a") and seen.one("c1")
    listing[0], terminals[0] = "", None  # both fail
    assert seen.one("a") and seen.one("c1")
    clock[0] += 600  # it keeps failing, so what we knew is out of date
    assert seen.list() == []
