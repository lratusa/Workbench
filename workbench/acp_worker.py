"""One round of agy over its own stdio protocol (ACP). What it needs permission for goes to the phone.

Started plainly, agy works in its "auto" mode: it reviews every action itself, runs what it finds safe and, having
nobody to ask, refuses what needs a confirmation. Here it stays in that mode, so the same things run without asking,
and the rest is asked and waits. Nothing is ever allowed by this file: each request goes to the person.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import time
import unicodedata
import uuid
from contextlib import closing

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from workbench import agents, live_worker

SHOWN = 30000  # characters of an action that the phone displays. What is longer can't be allowed there.
ALLOW, DENY = "Allow", "Deny"
NAME = re.compile(r"[\w.-]{1,80}")


def command(**kw) -> agents.Command:
    outbox, inbox = Path(kw["outbox"]), kw.get("inbox")
    control = "live-" + secrets.token_hex(16) + ".sqlite"
    exe = Path(sys.executable).with_name("python.exe") if os.name == "nt" else Path(sys.executable)
    folders = ["--add-dir", str(outbox)] + (["--add-dir", str(inbox)] if inbox else [])
    args = [str(exe), "-I", "-B", "-u", "-X", "utf8", str(Path(__file__).resolve()), str(outbox.parent/control),
            kw.get("session_id") or "-", "--model", agents.GEMINI_MODEL, "--", *agents._program("gemini"), "acp", *folders]
    return agents.Command(args, kw["prompt"], control=control)


def readable(value) -> tuple[str, bool, bool]:
    """The action as text, whether a credential was masked, and whether the mask may hide more than that.
    Characters that are invisible or reorder a line become visible."""
    from workbench.transcript import _SECRET, clean
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
    text = "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") else f"\\u{ord(c):04x}"
                   for c in text.replace("\r\n", "\n"))
    hidden = [m[0][len(m[1] or m[2] or ""):].strip("\"'") for m in _SECRET.finditer(text)]
    return clean(text), bool(hidden), any(re.search(r"[\s;&|<>`$()]", h) for h in hidden)


def action(call: dict) -> dict:
    """What the person gets to see before deciding: all of it, or a mark that it is not all."""
    given, whole = call.get("rawInput"), True
    tool, note = str(call.get("name") or call.get("kind") or "action"), ""
    rest = {}
    if isinstance(given, dict):
        known = {"BypassSandbox": bool, "WaitMsBeforeAsync": int, "toolSummary": str}  # anything unexpected is shown as it is
        rest = {k: v for k, v in given.items() if not isinstance(v, known.get(k, ()))}
        note = given["toolSummary"] if isinstance(given.get("toolSummary"), str) else ""
    main = rest.pop("CommandLine") if isinstance(rest.get("CommandLine"), str) and rest["CommandLine"].strip() else None
    if main is None:
        main, rest = rest, {}
    if not main:  # only a title, or something that is no set of arguments: not enough to agree to
        main, whole = given or str(call.get("title") or ""), False
    text, masked, lost = readable(main)
    more, also, gone = readable(rest) if rest else ("", False, False)
    return {"tool": tool if NAME.fullmatch(tool) else "action", "text": text[:SHOWN], "more": more[:SHOWN],
            "note": readable(note)[0][:200], "outside": isinstance(given, dict) and given.get("BypassSandbox") is True,
            "masked": masked or also, "cut": not whole or lost or gone or not text or len(text) > SHOWN or len(more) > SHOWN}


def in_words(act: dict) -> str:
    """The same for a page that shows a question and its choices only, such as one still open from before an update."""
    return "\n\n".join(filter(None, ["Outside the sandbox · 在沙箱外运行" if act["outside"] else "", act["text"] or act["tool"], act["more"]]))


class Round(live_worker.Turn):
    agent = "agy"
    patience = 180  # taking up a long conversation on a busy computer

    def __init__(self, proc, db):
        self.said, self.denied = "", None  # where its words ended when the person last said no
        super().__init__(proc, db)

    def parse(self, raw):
        try:
            event = json.loads(raw)
        except ValueError:
            return {}  # a stray line of text is not the protocol
        return event if isinstance(event, dict) else {}

    def write(self, obj):
        super().write({"jsonrpc": "2.0", **obj})

    def publish(self):
        """agy takes no words in the middle of a round, so there is never an open channel for them."""

    def start(self, resume, text, model):
        self.ask("initialize", protocolVersion=1, clientInfo={"name": "workbench_mobile", "title": "Workbench", "version": "2.0"},
                 clientCapabilities={"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False})
        place = {"cwd": str(Path.cwd()), "mcpServers": []}
        if resume:
            self.ask("session/resume", sessionId=resume, **place)
            self.sid = resume
        else:
            self.sid = self.ask("session/new", **place)["sessionId"]
        if not isinstance(self.sid, str) or not NAME.fullmatch(self.sid):
            raise RuntimeError("agy 没有给出有效的会话编号。")
        self.ask("session/set_model", sessionId=self.sid, modelId=model)
        self.ask("session/set_mode", sessionId=self.sid, modeId="auto")
        output_event("init", conversation_id=self.sid, init={"model": model})
        if text.lstrip()[:1] in ("/", "!"):
            text = "My message:\n" + text  # words from the phone are never a command of agy itself
        self.turn = str(uuid.uuid4())
        self.round = self.request("session/prompt", sessionId=self.sid, prompt=[{"type": "text", "text": text}])

    def permission(self, key, params):
        call, options = params.get("toolCall"), params.get("options")
        if params.get("sessionId") != self.sid or not isinstance(call, dict) or not isinstance(options, list) or key in self.prompts:
            return False
        choice = {o.get("kind"): o.get("optionId") for o in reversed(options) if isinstance(o, dict) and isinstance(o.get("optionId"), str)}
        act = action(call)
        labels = {}
        if "allow_once" in choice and not act["cut"]:
            labels[ALLOW] = choice["allow_once"]
        labels[DENY] = choice.get("reject_once")
        question = dict(id="permission", kind="permission", header="", question=in_words(act), isOther=False,
                        options=[dict(label=name, description="") for name in labels], action=act)
        name = secrets.token_hex(16)
        self.prompts[key] = (name, [question], labels)
        with self.db:
            self.db.execute("INSERT INTO prompts(key,sid,turn,questions,state) VALUES (?,?,?,?,'open')",
                            (name, self.sid, self.turn, json.dumps([question])))
        return True

    def decide(self, key, option):
        outcome = {"outcome": "selected", "optionId": option} if option else {"outcome": "cancelled"}
        self.write({"id": key, "result": {"outcome": outcome}})

    def answer(self):
        for key, (name, questions, labels) in list(self.prompts.items()):
            with self.db:
                row = self.db.execute("""UPDATE prompts SET state='sending' WHERE key=? AND state='waiting'
                                         RETURNING reply,deadline""", (name,)).fetchone()
                if not row:
                    continue
                values = json.loads(row[0])
                if row[1] < time.time() or not live_worker._answer_payload(questions, values):
                    self.db.execute("UPDATE prompts SET state='open',ticket=NULL,reply=NULL WHERE key=?", (name,))
                    continue
            self.decide(key, labels[values[0]])
            del self.prompts[key]
            self.denied = len(self.said) if values[0] == DENY else None
            with self.db:
                self.db.execute("UPDATE prompts SET state='answered',reply=NULL,questions=NULL WHERE key=?", (name,))

    def drain(self):
        if self.prompts and not self.done:
            self.answer()

    def consume(self, event):
        method, key = event.get("method"), event.get("id")
        params = event.get("params") if isinstance(event.get("params"), dict) else {}
        if method and key is not None:
            if method != "session/request_permission" or not self.turn or not self.permission(key, params):
                self.write({"id": key, "error": {"code": -32601, "message": "Not supported by this client"}})
        elif method == "session/update" and self.turn and params.get("sessionId") == self.sid:
            self.update(params.get("update") or {})
        elif key is not None and self.turn and key == self.round:
            self.finish(event)

    def update(self, u):
        kind, content = u.get("sessionUpdate"), u.get("content")
        if kind == "agent_message_chunk" and isinstance(content, dict) and isinstance(content.get("text"), str):
            self.said += content["text"]
            output_event("step_update", step_update={"step_type": "agent_response", "text_delta": content["text"]})
        elif kind == "tool_call":
            act, given = action(u), u.get("rawInput")
            path = given.get("Path") if isinstance(given, dict) else None
            where = readable(path)[0] if isinstance(path, str) and path else act["text"]
            output_event("step_update", step_update={"step_type": "tool", "state": "ACTIVE", "tool_name": act["tool"],
                                                     "summary": act["note"] or " ".join(where.split())[:160]})

    def finish(self, event):
        self.done = True
        reason = (event.get("result") or {}).get("stopReason")
        words, error = self.said.strip(), None
        if "error" in event:
            error = str((event["error"] or {}).get("message") or "agy 返回了错误。")[:400]
        elif reason != "end_turn":
            error = "agy 提前停止了这一轮。可以重试，它会接着做。"
        elif self.denied is not None and not self.said[self.denied:].strip():
            # The page knows this sentence (feedback.js) and shows it in the person's language.
            words += "\n\n" * bool(words) + "你拒绝了这项操作，agy 已停在这里，没有执行。发消息告诉它接下来怎么做。"
        elif not words:
            error = "agy 结束了这一轮，但没有给出答复。可以重试，或发消息问它进展。"
        output_event("result", result={"conversation_id": self.sid, "status": "ERROR" if error else "SUCCESS", "response": words, "error": error})


def output_event(kind, **fields):
    """In the words of agy's own --output-format stream-json, which the rest of Workbench reads."""
    print(json.dumps({"event": kind, **fields}, ensure_ascii=False), flush=True)


def main(db_path, resume, model, program):
    text = json.loads(sys.stdin.buffer.read())["text"]
    with closing(sqlite3.connect(db_path, timeout=2)) as db:
        with subprocess.Popen(program, stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=agents.NO_WINDOW) as proc:
            try:
                worker = Round(proc, db)
                try:
                    worker.start(None if resume == "-" else resume, text, model)
                    worker.run()
                finally:
                    worker.close()
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass  # it has already gone
                try:
                    proc.wait(4)
                except subprocess.TimeoutExpired:
                    agents.kill_tree(proc.pid)
                    proc.wait()


if __name__ == "__main__":
    try:
        _, mailbox, conversation, _, chosen, _, *rest = sys.argv
        main(Path(mailbox), conversation, chosen, rest)
    except Exception as exc:
        output_event("result", result={"status": "ERROR", "error": str(exc)[:420] or type(exc).__name__})
        sys.exit(1)
