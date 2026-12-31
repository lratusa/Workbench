"""Behaves like `claude -p --output-format stream-json`, or with `codex` as last word like `codex exec --json`.

Words in the prompt steer it."""
import json
import os
import sys
import time
from pathlib import Path

outbox = Path(sys.argv[1])
resumed = sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--resume" else None
copied = sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--copy" else None
session = resumed or (f"copy-of-{copied}" if copied else "sess-1")
prompt = sys.stdin.buffer.read().decode("utf-8")
if "SAMEID" in prompt:  # a copy that reports the original's id
    session = copied or session


codex = sys.argv[-1] == "codex"


def say(**event):
    if sys.argv[-1] == "gemini":
        if event["type"] == "system":
            write(event="init", conversation_id=session)
        elif event["type"] == "result":
            write(event="result", result={"status": "SUCCESS", "response": event["result"]})
        else:
            for block in event["message"]["content"]:
                write(event="step_update", step_update={"step_type":"agent_response", "text_delta":block["text"]})
    elif codex:
        words = event.get("result") or "".join(c["text"] for c in event.get("message", {}).get("content", []))
        if event["type"] == "system":
            write(type="thread.started", thread_id=session)
        else:
            write(type="item.completed", item={"type": "agent_message", "text": words})
        if event["type"] == "result":
            write(type="turn.completed", usage={})
    else:
        write(**event)


def write(**event):
    sys.stdout.buffer.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


if "MUTE" in prompt:
    time.sleep(60)
say(type="system", subtype="init", session_id=session)
if "TALK" in prompt:
    say(type="assistant", session_id=session, message={"content": [{"type": "text", "text": "Looking **into** it"}]})
if "CRASH" in prompt:
    print("boom: no credit left", file=sys.stderr)
    sys.exit(3)
if "SLOW" in prompt:
    time.sleep(60)
if "BRIEF" in prompt:
    time.sleep(1.5)
if "FILE" in prompt:
    (outbox / "报告.txt").write_text("result", encoding="utf-8")
if "EDIT" in prompt:  # changes the project itself
    with open("made.txt", "a", encoding="utf-8") as f:
        f.write(f"line for {prompt.split('EDIT ', 1)[-1].split()[0]}\n")
if "WHOAMI" in prompt:
    say(type="result", is_error=False, session_id=session, result=os.environ.get("WORKBENCH_JOB", "nobody"))
    sys.exit()
if "HALF" in prompt:  # half an emoji, which JSON allows and UTF-8 does not
    print(json.dumps({"type": "result", "is_error": False, "session_id": session, "result": "half \ud83d"}))
    sys.exit()
if "ECHO" in prompt:
    say(type="result", is_error=False, session_id=session, result=prompt)
    sys.exit()
if "核对潮位转换函数" in prompt or "第二轮再查一次" in prompt:
    say(type="result", subtype="success", is_error=False, session_id=session,
        result="复核完成。两条跨天样例和原有测试均已通过。" if resumed else "已补充 23:59 和零点两条边界测试。")
    sys.exit()
say(type="result", subtype="success", is_error=False, session_id=session,
    result=("resumed " if resumed else "copied " if copied else "") + "完成")
