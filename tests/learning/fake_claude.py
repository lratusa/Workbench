"""测试用的假 claude：按 stdin 里的关键词演一段 stream-json。"""
import json
import os
import sys
import time

argv, prompt = sys.argv[1:], sys.stdin.buffer.read().decode("utf-8")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "prompt": prompt, "cwd": os.getcwd()}, ensure_ascii=False) + "\n")


def out(**d):
    sys.stdout.buffer.write((json.dumps(d, ensure_ascii=False) + "\n").encode())
    sys.stdout.flush()


def text(*parts):
    out(type="stream_event", event={"type": "content_block_start", "content_block": {"type": "text", "text": ""}})
    for p in parts:
        out(type="stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": p}})


if "LOST" in prompt and "--resume" in argv:
    sys.stderr.write("No conversation found with session ID: x")
    sys.exit(1)
out(type="system", subtype="init", tools=[])
if "HANG" in prompt:
    text("开始")
    time.sleep(60)
if "QUOTA" in prompt:
    out(type="result", is_error=True, result="You've hit your limit · resets 3pm")
    sys.exit(1)
if "CRASH" in prompt:
    sys.stderr.write("Invalid API key · Please run /login")
    sys.exit(1)
if "DENIED" in prompt:   # 真实的拒绝消息里，message 是一段文字
    out(type="system", subtype="permission_denied", tool_name="Read", message="x is outside the working directory")
if "CARD" in prompt:
    text("看图：")
    out(type="assistant", message={"content": [{"type": "tool_use", "id": "u1", "name": "mcp__tm__draw", "input": {"title": "结构"}}]})
    out(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "u1", "content": [{"type": "text", "text": "已显示 card #7。"}]}]})
    text("看完了。")
else:
    text("你", "好 a.py:1 ", "ghost.py:9")
out(type="result", is_error=False, result="ignored")
