"""The mobile display shows public conversation and tool events, never private model fields."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from workbench import agents, codex_live, sessions


def save(path, *xs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(json.dumps(x, ensure_ascii=False).encode() + b"\n" for x in xs))
    return path


def page(log, agent="claude", **kw):
    from workbench.transcript import read_page
    return read_page(log, agent, **kw)


def texts(p):
    return [r["text"] for r in p["items"]]


def message(t):
    return {"type": "user", "message": {"content": t}}


def test_gemini_uses_agy_ndjson_round_trip_and_explicit_session(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", "C:/Users/A/AppData/Local")
    assert "gemini" in agents.AGENTS
    prompt = '复核\n" && whoami 🌲'
    c = agents.build_command("gemini", cwd=Path("X"), outbox=Path("out"), prompt=prompt, session_id="s-1")
    assert c.args[0].lower().endswith(("agy.exe", "agy"))
    assert json.loads(c.stdin) == {"event": "user", "message": {"content": prompt}}
    assert c.stdin.endswith("\n") and prompt not in c.args
    assert c.args[c.args.index("--conversation") + 1] == "s-1"
    assert c.args[c.args.index("--input-format") + 1] == c.args[c.args.index("--output-format") + 1] == "stream-json"
    assert "--disable-slash-commands" in c.args
    assert not any("dangerous" in a or "bypass" in a or "yolo" in a for a in c.args)
    with pytest.raises(ValueError):
        agents.build_command("gemini", cwd=Path("."), outbox=Path("out"), prompt="x", copy_of="other")


def test_gemini_progress_ignores_non_public_steps():
    rows = [
        {"event": "init", "conversation_id": "g-123"},
        {"event": "step_update", "step_update": {"step_type": "thinking", "text_delta": "PRIVATE"}},
        {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "完成"}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "完成了"}},
    ]
    p = agents.read_progress("gemini", map(json.dumps, rows))
    assert (p.session_id, p.said, p.answer, p.finished, p.error) == ("g-123", "完成", "完成了", True, None)
    assert "PRIVATE" not in str(p)
    bad = agents.read_progress("gemini", [json.dumps({"event": "result", "result": {"status": "ERROR", "error": "bad"}})])
    assert bad.error and not bad.answer


def test_codex_public_messages_and_peer_tools_only(tmp_path):
    def item(kind, **kw):
        return {"type": "response_item", "payload": {"type": kind, **kw}}
    def talk(role, words, **kw):
        return item("message", role=role, content=[{"type": "input_text" if role == "user" else "output_text", "text": words}], **kw)
    log = save(tmp_path/"log", talk("system", "SECRET"), talk("developer", "SECRET"), talk("user", "# AGENTS.md SECRET"),
               item("reasoning", text="SECRET"), talk("assistant", "SECRET", channel="analysis"),
               talk("user", "请互审"), talk("assistant", "给你结果", phase="final_answer"),
               item("function_call", name="exec_command", arguments=json.dumps({"cmd": "git status", "env": "SECRET"}), call_id="a"),
               item("function_call_output", call_id="a", output="clean"),
               item("function_call", name="exec_command", arguments=json.dumps({"cmd": "claude -p 'review this'"}), call_id="b"),
               item("function_call_output", call_id="b", output="review result"),
               item("function_call", name="send_message", arguments=json.dumps({"target": "peer", "message": "please verify"}), call_id="c"),
               item("function_call_output", call_id="c", output="delivered"),
               item("function_call", name="not_a_visible_tool", arguments="SECRET", call_id="d"),
               item("function_call_output", call_id="d", output="SECRET"),
               {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "SECRET"}})
    p = page(log, "codex")
    assert "SECRET" not in str(p)
    assert texts(p)[:2] == ["请互审", "给你结果"]
    assert "git status" in texts(p) and "clean" in texts(p)
    assert [t["text"] for t in p["items"] if t["kind"] == "review"] == ["claude -p 'review this'", "review result", "please verify"]
    assert "delivered" not in texts(p)
    assert p["items"][4]["peer"] == "claude" and p["items"][5]["direction"] == "in"


def test_claude_hidden_review_pair_is_matched_by_call_id(tmp_path):
    def call(i, name, args):
        return {"type": "tool_use", "id": i, "name": name, "input": args}
    def result(i, s):
        return {"type": "tool_result", "tool_use_id": i, "content": [{"type": "text", "text": s}]}
    a = {"type": "assistant", "message": {"content": [
        {"type": "thinking", "thinking": "PRIVATE"}, {"type": "text", "text": "starting"},
        call("1", "Agent", {"prompt": "inspect changes", "description": "reviewer", "internal": "PRIVATE"}),
        call("2", "Bash", {"command": 'agy --print "复核"'}),
        call("3", "Bash", {"command": "pytest"}), call("4", "Read", {"file_path": ".env"})]}}
    log = save(tmp_path/"log", {"type": "user", "isMeta": True, "message": {"content": "PRIVATE"}}, a,
               message([result("3","27 passed"), result("2","revise"), result("4","PRIVATE"), result("1","approved")]),
               {"type": "assistant", "isSidechain": True, "message": {"content": "PRIVATE"}})
    p = page(log)
    assert "PRIVATE" not in str(p)
    assert "27 passed" in texts(p)
    review = page(log, mode="review")
    assert texts(review) == ["inspect changes", 'agy --print "复核"', "revise", "approved"]
    assert review["items"][1]["peer"] == "gemini"
    assert [r["direction"] for r in review["items"]] == ["out", "out", "in", "in"]
    assert review["items"][1]["call"] == review["items"][2]["call"]


def test_kimi_and_job_logs(tmp_path):
    a = {"type": "agent.message.appended", "message": {"message": {"role": "assistant", "content": [
         {"type": "think", "think": "PRIVATE"}, {"type": "text", "text": "ok"}]}}}
    assert texts(page(save(tmp_path/"k", a), "kimi")) == ["ok"]
    log = save(tmp_path/"c", {"type":"item.completed","item":{"type":"command_execution",
               "command": "codex exec 'audit'", "aggregated_output": "check this", "exit_code": 0}},
               {"type":"item.completed","item":{"type":"agent_message","text":"finished"}})
    assert texts(page(log, "codex", mode="review")) == ["codex exec 'audit'", "check this"]
    assert texts(page(log, "codex", mode="chat")) == ["finished"]


def test_pagination_stays_stable_when_log_grows(tmp_path):
    log = save(tmp_path/"a", *[message(f"问题{i}") for i in range(82)])
    p = page(log, limit=7)
    assert texts(p) == [f"问题{i}" for i in range(75,82)]
    assert p["before"]
    with open(log, "ab") as f:
        f.write(json.dumps(message("new")).encode() + b"\n")
    p2 = page(log, limit=7, before=p["before"])
    assert texts(p2) == [f"问题{i}" for i in range(68,75)]
    assert not set(r["id"] for r in p["items"]).intersection(r["id"] for r in p2["items"])
    assert texts(page(log, limit=7))[-1] == "new"


def test_one_line_many_events_page_without_skipping(tmp_path):
    log = save(tmp_path/"a", {"type": "assistant", "message": {"content":
               [{"type":"text","text":str(i)} for i in range(20)]}})
    p = page(log, limit=4)
    found = texts(p)
    for _ in range(8):
        if not p["before"]:
            break
        p = page(log, limit=4, before=p["before"])
        found = texts(p) + found
    assert found == [str(i) for i in range(20)]


def test_broken_and_half_written_lines_and_bounded_deep_history(tmp_path):
    log = save(tmp_path/"a", message("start"), message("x"*40000))
    with open(log, "ab") as f:
        f.write(b'invalid\n{"type":"assistant","message":{"content":')
    p = page(log)
    assert "start" in texts(p) and p["items"][-1]["truncated"] and len(texts(p)[-1]) < 40000
    assert page(tmp_path/"missing")["items"] == []
    with pytest.raises(ValueError):
        page(log, before="../../file")
    assert len(str(page(log))) < 100000


def test_secrets_and_control_codes_not_returned(tmp_path):
    log = save(tmp_path/"l", message("hello \x1b[31mcolored\x1b[0m\nAuthorization: Bearer EXAMPLE_TOKEN_876AAA"),
               message("api_key=EXAMPLESECRETABCD --password password123456  test"),
               message("https://test.net/x?token=PRIVATE123456&test=x"), message("OPENAI_API_KEY=sk-proj-" + "ABCDEF1234567890"))
    p = page(log)
    assert "colored" in str(p)
    assert all(word not in str(p) for word in ["EXAMPLE", "password123", "PRIVATE", "ABCDEF", "\\x1b"])


def test_gemini_cli_detection_and_unknown_cli_stays_visible(tmp_path):
    assert sessions.process_agent("node.exe", [r"C:\node.exe",r"C:\pkg\node_modules\@google\gemini-cli\bundle\gemini.js"]) == "gemini"
    assert sessions.process_agent("agy.exe", [r"C:\tools\agy.exe"]) == "gemini"
    assert sessions.process_agent("agy.exe", ["agy.exe","server","run"]) is None
    assert sessions.process_agent("Kimi.exe", [r"C:\Users\A\AppData\Local\Programs\Kimi\Kimi.exe", "--type=renderer"]) is None
    assert sessions.process_agent("codex.exe", [r"C:\Program Files\WindowsApps\Codex\codex.exe","sandbox"]) is None
    assert sessions.process_agent("codex.exe", ["codex.exe", "queue", "--thread", "id"]) is None
    assert sessions.process_agent("node.exe", ["node.exe","system.js","@google/gemini-cli/bundle/gemini.js"]) is None
    procs = [sessions.Proc(7, "gemini", str(tmp_path), [], 42)]
    rows = sessions.Sessions(tmp_path, claude=lambda:"[]", procs=lambda:procs).list()
    assert len(rows)==1 and rows[0]["agent"] == "gemini" and rows[0]["id"] is None


def test_agy_shows_exact_visible_text_only_and_matches_conversation(tmp_path):
    def field(tag, raw):
        assert len(raw) < 128
        key = (tag << 3) | 2
        return (bytes([key]) if key < 128 else bytes([key % 128 + 128, key >> 7])) + bytes([len(raw)]) + raw
    sid = "00000000-0000-4000-8000-000000000017"
    root = tmp_path / ".gemini/antigravity-cli"
    (root/"conversations").mkdir(parents=True)
    work = tmp_path/"proj"
    work.mkdir()
    with sqlite3.connect(root/"conversation_summaries.db") as d:
        d.execute("CREATE TABLE conversation_summaries (conversation_id,title,workspace_uris,last_modified_time,status,not_fully_idle,has_waiting_steps)")
        d.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?)",
                  (sid,"A",json.dumps([work.as_uri()]),"2026-12-30 08:00:00+00:00","CASCADE_RUN_STATUS_IDLE",0,0))
    with sqlite3.connect(root/f"conversations/{sid}.db") as d:
        d.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY,step_type INTEGER,step_payload BLOB,step_format INTEGER)")
        d.executemany("INSERT INTO steps VALUES (?,?,?,?)", [
            (0,14,field(19,field(2,b"hi")+field(7,b"PRIVATE")),0),
            (1,21,field(20,field(1,b"PRIVATE")),0),
            (2,15,field(20,field(1,b"done")+field(2,b"PRIVATE")),0),
            (3,15,b"malformed data",0)])
    p = sessions.Proc(9, "gemini", str(work), ["--conversation", sid], 10)
    s = sessions.Sessions(tmp_path, claude=lambda:"[]", procs=lambda:[p])
    assert s.list()[0]["id"] == sid
    assert [r["text"] for r in s.one(sid)["recent"]] == ["hi","done"]
    assert texts(s.transcript("gemini",sid)) == ["hi","done"]
    assert not s.transcript("gemini","../../x")
    assert not s.transcript("codex",sid)


def test_native_claude_background_with_no_full_log(tmp_path):
    save(tmp_path/".claude/jobs/abcd1234/timeline.jsonl", {"at":1400,"state":"blocked","text":"waiting","detail":"PRIVATE"})
    native = [{"kind":"background", "id":"abcd1234","sessionId":"c-1","cwd":str(tmp_path),"state":"blocked"}]
    s=sessions.Sessions(tmp_path,claude=lambda:json.dumps(native),procs=lambda:[])
    assert s.list()[0]["id"] == "c-1"
    assert not s.list()[0]["can_copy"]
    assert texts(s.transcript("claude","c-1")) == ["waiting"]


def test_external_peer_text_not_internal_user_notes(tmp_path):
    log = save(tmp_path/"a",message('<teammate-message teammate_id="reviewer" color="blue">\nchecked\n</teammate-message>'),
               message('<system-reminder>PRIVATE</system-reminder>'),
               message('<local-command-stdout>PRIVATE</local-command-stdout>'))
    assert texts(page(log,mode="review")) == ["checked"]


def test_codex_messages_after_slice_boundary(tmp_path):
    log=save(tmp_path/"a",{"type":"response_item","payload":{"type":"function_call","name":"exec_command",
             "arguments":json.dumps({"cmd":"gemini -p review"}),"call_id":"x"}},
             {"type":"response_item","payload":{"type":"function_call_output","call_id":"x","output":"critique"}})
    p=page(log,"codex",limit=1,mode="review")
    assert texts(p)==["critique"]
    assert texts(page(log,"codex",limit=1,mode="review",before=p["before"]))==["gemini -p review"]


def test_legacy_gemini_ndjson_visible_content_only(tmp_path):
    work = tmp_path/"proj"
    work.mkdir()
    folder = tmp_path/".gemini/tmp/proj"
    log=save(folder/"chats/session-old.jsonl",{"sessionId":"legacy-id","kind":"main"},
             {"type":"user","content":[{"text":"hello"}]},
             {"type":"gemini","content":"answer","thoughts":["PRIVATE"]})
    (folder/".project_root").write_text(str(work),encoding="utf-8")
    p = sessions.Proc(9, "gemini", str(work), [], 12)
    s = sessions.Sessions(tmp_path, claude=lambda:"[]", procs=lambda:[p])
    assert s.list()[0]["id"] == "legacy-id"
    result=s.transcript("gemini","legacy-id")
    assert texts(result)==["hello","answer"] and "PRIVATE" not in str(result)


def test_session_without_path_and_same_id_cannot_select_wrong_log(tmp_path):
    from test_sessions import codex_rollout, NOW
    codex_rollout(tmp_path, "shared", "D:/p", "task_started", message="Codex only")
    save(tmp_path/".claude/projects/project/shared.jsonl",message("Claude only"))
    s = sessions.Sessions(tmp_path, claude=lambda:json.dumps([{"sessionId":"shared","cwd":"D:/p"}]),
                          procs=lambda:[],now=lambda:NOW)
    assert s.one("shared") is None
    assert texts(s.transcript("codex","shared"))==["Codex only"]
    assert texts(s.transcript("claude","shared"))==["Claude only"]


def test_live_sessions_strip_credential_and_private_fields(tmp_path):
    save(tmp_path/".claude/projects/project/test.jsonl",
         {"type":"assistant","message":{"content":"api_key=EXAMPLESECRET"}},
         {"type":"assistant","channel":"analysis","message":{"content":"PRIVATE"}})
    s=sessions.Sessions(tmp_path,claude=lambda:json.dumps([{"sessionId":"test","cwd":"D:/p"}]),procs=lambda:[])
    output = str(s.list()) + str(s.one("test"))
    assert "PRIVATE" not in output and "EXAMPLESECRET" not in output


def test_no_raw_envelope_leak_even_with_banner_prefix(tmp_path):
    def row(k, **data):
        return {"type":"response_item","payload":{"type":k,"call_id":"a",**data}}
    def paired(cmd,out):
        return [row("function_call",name="exec_command",arguments=json.dumps({"cmd":cmd})),
                row("function_call_output",output=out)]
    stream = "Process exited with code 0\nOutput:\n" + "\n".join(json.dumps(r) for r in [
        {"type":"item.completed","item":{"type":"reasoning","text":"NOT_PUBLIC"}},
        {"type":"item.completed","item":{"type":"agent_message","text":"safe"}},
        {"type":"item.completed","item":{"type":"command_execution","aggregated_output":"NOT_PUBLIC"}}])
    log=save(tmp_path/"a", *paired("codex --profile standard exec --json review",stream),
             *paired("claude --verbose -p review --output-format stream-json",
                     '{"type":"assistant","message":{"content":[{"type":"thinking","thinking":"NOT_PUBLIC"},{"type":"text","text":"hello"}]}}\n{"type":"result","result":"reviewed"}'),
             *paired("gemini --model x -p review --output-format json", '{"broken":"NOT_PUBLIC"'),
             *paired('git commit -m "claude -p example"', "sample"))
    data=page(log,"codex",mode="review")
    assert "NOT_PUBLIC" not in str(data)
    assert "safe" in texts(data) and "reviewed" in texts(data)
    assert all("sample" not in s for s in texts(data))


@pytest.mark.parametrize("cmd", ["cat .env|grep TOKEN","type .env; echo foo","cat .env.local && pwd",
                                 'Get-Content "data/link.json"', "type .ssh/id_rsa>out", "cat .agent-security/.state/turn-session_xyz.json"])
def test_secret_file_commands_drop_both_command_and_result(tmp_path,cmd):
    log=save(tmp_path/"a",{"type":"item.completed","item":{"type":"command_execution","command":cmd,
             "aggregated_output":"SENSITIVEVALUE"}})
    assert "SENSITIVEVALUE" not in str(page(log,"codex"))


def test_masks_more_credential_patterns(tmp_path):
    log=save(tmp_path/"a",message("DB_PASS=HIDEme curl -u user:HIDEme https://user:HIDEme@server.com"),
             message("postgresql://user:HIDEme@server:42/x"))
    assert "HIDEme" not in str(page(log))


def test_reserved_rollout_match_outranks_guessed(tmp_path):
    from test_sessions import codex_rollout, NOW
    codex_rollout(tmp_path,"reserved","D:/p","task_complete",age=1)
    codex_rollout(tmp_path,"other","D:/p","task_complete",age=2)
    ps=[sessions.Proc(3,"codex","D:/p",[],NOW-60),sessions.Proc(4,"codex","D:/p",["resume","reserved"],NOW-100)]
    s=sessions.Sessions(tmp_path,claude=lambda:"[]",procs=lambda:ps,now=lambda:NOW)
    assert s.one("reserved")["started"] == NOW-100
    assert s.one("reserved")["binding"]=="explicit"
    assert s.one("other")["binding"]=="inferred"


def test_replaced_same_mtime_is_seen_and_cache_is_per_source(tmp_path):
    log=save(tmp_path/"a",message("one"))
    s=sessions.Sessions(tmp_path)
    stamp=log.stat().st_mtime_ns
    assert s._recent("claude",log)[0]["text"]=="one"
    save(log,message("two, with more text"))
    import os
    os.utime(log,ns=(stamp,stamp))
    assert s._recent("claude",log)[0]["text"]=="two, with more text"
    assert s._recent("codex",log)==[]


def test_skip_blank_gemini_steps_and_no_empty_last_page(tmp_path):
    path=tmp_path/"record.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE steps(idx INTEGER PRIMARY KEY,step_type,step_payload,step_format)")
        db.executemany("insert into steps values (?,15,?,0)",[(1,b"\xa2\x01\x04\x0a\x02ok"),(2,b""),(3,b""),(4,b"")])
    p=page(path,"gemini",limit=1)
    assert texts(p)==["ok"] and p["before"] is None


def test_explicit_gemini_does_not_bind_another_chat_when_cwd_changed(tmp_path,monkeypatch):
    from workbench import gemini
    monkeypatch.setattr(gemini,"_paths",lambda h:[("named","n","D:/p",None,20,"idle"),("free","f","D:/p",None,15,"idle")])
    procs=[sessions.Proc(1,"gemini","D:/p",[],10),sessions.Proc(2,"gemini","D:/other",["--conversation=named"],1)]
    assert {p.pid:s[0] for p,s in gemini.discover(tmp_path,procs) if s}=={2:"named",1:"free"}


def test_many_ambiguous_legacy_rows_and_bad_inputs_are_harmless(tmp_path):
    log=save(tmp_path/"test",{"type":"assistant","message":{"content":[{"type":"text","text":"ok"}]}},
             {"type":"assistant","message":{"content":[{"type":"text","text":{}}]}})
    assert texts(page(log))==["ok"]
    assert sessions._last("claude",sessions._tail(log)) == "ok"


@pytest.mark.parametrize("message, code, nobody", [
    ("Error: failed to connect to socket at C:\\x\\app-server-control.sock\n\nCaused by:\n    off (os error 10050)", 1, True),
    ("Error: failed to connect to socket at C:\\x\\app-server-control.sock\n\nCaused by:\n    denied (os error 10013)", 1, False),
    ("Error: failed to connect to socket at C:\\x\\app-server-control.sock\n\nCaused by:\n    busy (os error 10060)", 1, False),
    ("error: unrecognized subcommand 'proxy'", 2, True), ("Error: something else went wrong", 1, False)])
def test_codex_without_its_background_service_has_no_loaded_threads(tmp_path, monkeypatch, message, code, nobody):
    """Codex is often installed while its service is off. That must not count as an unreadable PC, which blocks every task."""
    fake = tmp_path / "codex.py"
    fake.write_text(f"import sys\nprint({message!r}, file=sys.stderr)\nsys.exit({code})\n", "utf-8")
    monkeypatch.setattr(codex_live, "program", lambda: [sys.executable, str(fake)])
    s = sessions.Sessions(tmp_path, claude=lambda: "[]", procs=lambda: [], loaded=codex_live.loaded)
    if nobody:
        assert codex_live.loaded() == [] and s.project_snapshot() == []
    else:
        with pytest.raises(RuntimeError, match="incomplete"):
            s.project_snapshot()


@pytest.mark.parametrize("exe, blocks", [
    (r"C:\Program Files\WindowsApps\Claude_1.9.0.0_x64__pzs8sxrjxfjjc\app\Claude.exe", False),
    (r"C:\Users\me\AppData\Local\AnthropicClaude\app-1.9.0\claude.exe", False),
    (r"C:\tools\claude.exe", True), (r"D:\x\AnthropicClaude\claude.exe", True), (None, True)])
def test_claude_desktop_app_is_not_an_unlisted_session(tmp_path, monkeypatch, exe, blocks):
    from types import SimpleNamespace
    monkeypatch.setattr(sessions, "program", lambda agent: [str(tmp_path / "missing.exe")])
    monkeypatch.setattr(sessions.psutil, "process_iter", lambda fields: [SimpleNamespace(info={"name": "claude.exe", "exe": exe})])
    if blocks:
        with pytest.raises(OSError, match="unlisted"):
            sessions.ask_claude_sessions()
    else:
        assert sessions.ask_claude_sessions() == "[]"


def test_native_loaded_codex_wins_over_directory_guess_and_filters_internal_and_outside(tmp_path):
    from test_sessions import NOW, codex_rollout
    ids = ["b9000000-0000-4000-8000-00000000000"+str(i) for i in range(4)]
    cwd=str(tmp_path/"work")
    def native(i):
        sid=ids[i]
        codex_rollout(tmp_path,sid,cwd,"task_complete",age=10_000)
        path=tmp_path/f".codex/sessions/2027/01/15/rollout-{sid}.jsonl"
        return {"id":sid,"path":str(path),"source":"cli","createdAt":NOW-200,
                "name":f"named {i}", "cwd":cwd,"status":{"type":"active"},"canAcceptDirectInput":True}
    rows=[native(0),dict(native(1),source={"subagent":"internal"}),dict(native(2),path=str(tmp_path/"secret.jsonl")),
          dict(native(3),canAcceptDirectInput=False,status={"type":"idle"})]
    s=sessions.Sessions(tmp_path,claude=lambda:"[]", procs=lambda:[], now=lambda:NOW, loaded=lambda:rows)
    assert {r["id"] for r in s.list()}=={ids[0],ids[3]}
    assert s.one(ids[0])["status"]=="working" and s.one(ids[0])["binding"]=="loaded"
    assert s.one(ids[3])["binding"]=="readonly"
    assert s.one(ids[0])["title"]=="named 0"


@pytest.mark.parametrize("command",['codex -C /p exec --json "review"', 'claude --model "my model" -p "verify"',
                                      '"C:\\Users\\Test Me\\agy.exe" --model gemini --print review'])
def test_wrapped_peer_commands(command,tmp_path):
    log=save(tmp_path/"a",{"type":"item.completed","item":{"type":"command_execution","command":command,
             "aggregated_output":'{"type":"item.completed","item":{"type":"reasoning","text":"HIDEme"}}'}})
    p=page(log,"codex")
    assert p["items"][0]["kind"]=="review" and "HIDEme" not in str(p)


def test_unknown_wrapper_still_filters_hidden_results(tmp_path):
    cmd="python my_review.py"
    log=save(tmp_path/"a",{"type":"item.completed","item":{"type":"command_execution","command":cmd,
             "aggregated_output":'{"type":"item.completed","item":{"type":"reasoning","text":"HIDEme"}}'}})
    assert "HIDEme" not in str(page(log,"codex"))
    from workbench.transcript import public_reply
    assert public_reply('{"bugs":3}',False)=='{"bugs":3}'
    assert public_reply('{\n "type":"result",\n "result":"good"\n}',True)=="good"


def test_other_token_formats(tmp_path):
    log=save(tmp_path/"a",message('SECRET_ACCESS_KEY=HIDEme curl --user=s:HiHIDEme https://x.ru'),
             message('{"secret":"HIDEme","api_key":"HIDEme"}'),message("AIzaSy" + "HIDEme3210123456789012345678901234567"))
    assert "HIDEme" not in str(page(log))


def test_transcript_strips_non_encodable_surrogates_and_hidden_content_in_summaries(tmp_path):
    from workbench.sessions import _said
    from workbench.transcript import clean
    assert clean("好\ud800").encode("utf-8").startswith("好".encode("utf-8"))
    record = {"type":"assistant", "message":{"content":[{"type":"text", "text":"HIDDEN", "thought":True},
                                                     {"type":"text", "text":"visible"}]}}
    assert _said("claude", record) == ("assistant", "visible")


def test_team_messages_are_distinct_from_acknowledgements(tmp_path):
    log = save(tmp_path/"claude",
        {"type":"assistant","message":{"content":[{"type":"tool_use","id":"s","name":"SendMessage",
                                                   "input":{"recipient":"claude-reviewer","content":"复查模型适配"}}]}},
        message([{"type":"tool_result","tool_use_id":"s","content":'{"success":true,"message":"delivered"}'}]),
        message('<teammate-message teammate_id="claude-reviewer">测试边界没覆盖</teammate-message>'))
    got = page(log, "claude", mode="review")
    assert texts(got) == ["复查模型适配","测试边界没覆盖"]
    assert [m["direction"] for m in got["items"]] == ["out","in"]
    assert all(m["peer"] == "claude-reviewer" for m in got["items"])


def test_only_public_completed_agent_messages_become_wait_replies(tmp_path):
    def call(k, **parts):
        return {"type":"response_item", "payload":{"type":k, "call_id":"handoff", **parts}}
    def send(name,args,answer):
        return [call("function_call",name=name,arguments=json.dumps(args)),
                call("function_call_output",output=json.dumps(answer))]
    log = save(tmp_path/"codex", *send("spawn_agent",{"task_name":"audit","message":"检查服务恢复"},
                                       {"agent_id":"agent-1","nickname":"check"}),
               *send("wait_agent",{"ids":["agent-1"]},{"status":{"agent-1":{"completed":"发现启动竞态"},
                            "agent-2":{"running":True,"reasoning":"PRIVATE"}}}),
               *send("exec_command",{"cmd":"claude --print check"},
                     {"type":"result","result":"PRIVATE","channel":"analysis"}))
    got=page(log,"codex",mode="review")
    assert [i["text"] for i in got["items"][:2]] == ["检查服务恢复", "发现启动竞态"]
    assert "PRIVATE" not in str(got) and "nickname" not in str(got)
    assert got["items"][1]["peer"] == "audit"
