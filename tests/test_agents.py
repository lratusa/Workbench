import json
from pathlib import Path

import pytest

from workbench import agents

OUT = Path("C:/data/jobs/1/files")


def lines(*events):
    return [json.dumps(e, ensure_ascii=False) for e in events]


def build(agent, session_id=None, prompt='说 "hi" & del *\nline 2'):
    return agents.build_command(agent, cwd=Path("C:/p"), outbox=OUT, prompt=prompt, session_id=session_id)


@pytest.mark.parametrize("agent", ["claude", "codex", "kimi"])
def test_never_runs_through_cmd_or_with_checks_switched_off(agent):
    args = build(agent).args
    assert not args[0].lower().endswith((".cmd", ".bat"))
    assert not any("bypass" in a or "danger" in a for a in args)


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_prompt_goes_through_stdin(agent):
    cmd = build(agent)
    assert cmd.stdin == '说 "hi" & del *\nline 2'
    assert not any("del *" in a for a in cmd.args)


def test_kimi_takes_the_prompt_as_one_argument():
    args = build("kimi").args
    assert args[args.index("-p") + 1] == '说 "hi" & del *\nline 2'


@pytest.mark.parametrize("agent", ["claude", "codex", "kimi"])
def test_can_write_to_outbox(agent):
    args = build(agent).args
    assert args[args.index("--add-dir") + 1] == str(OUT)


@pytest.mark.parametrize("agent", ["claude", "codex", "kimi"])
def test_reply_resumes_the_session(agent):
    assert "abc" in build(agent, session_id="abc").args
    assert "abc" not in build(agent).args


def test_unknown_agent_is_refused():
    with pytest.raises(ValueError):
        build("bash")


def test_reads_claude_output():
    p = agents.read_progress("claude", lines(
        {"type": "system", "subtype": "init", "session_id": "s1"},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"description": "List files"}}]}},
        {"type": "result", "is_error": False, "result": "done 完成", "session_id": "s1",
         "permission_denials": [{"tool_name": "Bash"}]}))
    assert (p.session_id, p.answer, p.finished, p.error) == ("s1", "done 完成", True, None)
    assert "List files" in p.activity[0]
    assert p.denied == 1


def test_claude_error_result_is_an_error():
    p = agents.read_progress("claude", lines({"type": "result", "is_error": True, "result": "limit reached"}))
    assert p.finished and p.error == "limit reached"


def test_reads_codex_output_and_ignores_warnings():
    p = agents.read_progress("codex", lines(
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "item.completed", "item": {"type": "error", "message": "deprecated", "severity": "warning"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Looking", "phase": "commentary"}},
        {"type": "item.completed", "item": {"type": "command_execution", "command": "git status"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "done", "phase": "final_answer"}},
        {"type": "turn.completed"}))
    assert (p.session_id, p.answer, p.finished, p.error) == ("t1", "done", True, None)
    assert any("git status" in a for a in p.activity)


def test_codex_failed_turn_is_an_error():
    p = agents.read_progress("codex", lines({"type": "turn.failed", "error": {"message": "quota"}}))
    assert p.finished and p.error == "quota"


def test_reads_kimi_output():
    p = agents.read_progress("kimi", lines(
        {"role": "assistant", "content": "Let me look", "tool_calls": [{"function": {"name": "Bash", "arguments": "{\"command\":\"dir\"}"}}]},
        {"role": "assistant", "content": "done"},
        {"role": "meta", "type": "session.resume_hint", "session_id": "k1"}))
    assert (p.session_id, p.answer, p.finished) == ("k1", "done", True)
    assert any("dir" in a for a in p.activity)


@pytest.mark.parametrize("agent", ["claude", "codex", "kimi"])
def test_half_written_or_odd_lines_do_not_break_reading(agent):
    p = agents.read_progress(agent, ['{"type":"res', "", "42", "null", "[]", '{"type":"assistant","message":null}'])
    assert not p.finished


def test_full_prompt_keeps_original_words_and_names_the_outbox():
    text = agents.full_prompt("Improved", "my original words", OUT)
    assert "Improved" in text and "my original words" in text and str(OUT) in text


def test_child_environment_drops_parent_session_markers(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "x")
    monkeypatch.setenv("KEEP_ME", "y")
    env = agents.child_env()
    assert "CLAUDECODE" not in env and "CLAUDE_CODE_SESSION_ID" not in env and env["KEEP_ME"] == "y"


@pytest.mark.parametrize("agent", ["claude", "codex", "kimi"])
def test_may_read_attachments_folder(agent):
    inbox = Path("C:/data/jobs/1/inbox")
    args = agents.build_command(agent, cwd=Path("C:/p"), outbox=OUT, prompt="x", inbox=inbox).args
    assert [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"] == [str(OUT), str(inbox)]
