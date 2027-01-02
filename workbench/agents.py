"""How to start each coding agent without a window, and how to read what it prints.

Each agent keeps its own safety checks: Claude in auto mode, Codex with automatic approval review in its
workspace sandbox, Kimi in the mode set in its own config. Nothing here switches checks off.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from .programs import program as _program

AGENTS = ("claude", "codex", "kimi", "gemini")
GEMINI_MODEL = "gemini-4-neon-high"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_KEEP = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_OAUTH_TOKEN"}



@dataclass
class Command:
    args: list[str]
    stdin: str = ""
    control: str | None = None


@dataclass
class Progress:
    session_id: str | None = None
    answer: str = ""
    finished: bool = False
    error: str | None = None
    denied: int = 0
    said: str = ""  # its latest words, even if it never reached an answer
    activity: list[str] = field(default_factory=list)
    notice_count: int = 0
    last_notice: dict | None = None
    has_questions: bool = False


def child_env() -> dict[str, str]:
    """Without the markers a surrounding Claude Code session leaves behind."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE") or k.upper() in _KEEP}


def kill_tree(pid: int, started: float | None = None):
    """Ends a program and everything it started. `started` guards against a number that now belongs to another program."""
    try:
        top = psutil.Process(pid)
        if started is not None and abs(top.create_time() - started) > 1:
            return
        family = top.children(recursive=True) + [top]
    except psutil.Error:
        return
    for proc in family:
        try:
            proc.kill()
        except psutil.Error:
            pass


def copy_kimi(session_id: str, cwd: Path) -> str:
    """Kimi copies a session in a step of its own. Returns the copy's id."""
    done = subprocess.run([*_program("kimi"), "fork", session_id, "-y"], capture_output=True, timeout=120, cwd=cwd,
                          env=child_env(), creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    made = re.search(r"Forked to (session_[\w-]+)", text)
    if not made:
        raise OSError(text.strip()[-300:] or "kimi could not copy the session")
    return made[1]


def build_command(agent: str, *, cwd: Path, outbox: Path, prompt: str, session_id: str | None = None,
                  inbox: Path | None = None, copy_of: str | None = None) -> Command:
    """`session_id` continues that session. `copy_of` starts a new one that knows all the other knew (not for Kimi)."""
    if agent == "gemini" and copy_of:
        raise ValueError("Antigravity does not support a non-interactive fork.")
    if agent == "kimi" and copy_of and not session_id:
        raise ValueError("kimi copies a session with copy_kimi")
    folders = ["--add-dir", str(outbox)] + (["--add-dir", str(inbox)] if inbox else [])
    if agent == "gemini":
        args = ["--model", GEMINI_MODEL, "--input-format", "stream-json", "--output-format", "stream-json",
                "--disable-slash-commands", *folders]
        if session_id:
            args += ["--conversation", session_id]
        data = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
        return Command(_program(agent) + args, data + "\n")
    if agent == "claude":
        args = ["-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "auto", *folders]
        args += ["--resume", session_id] if session_id else ["--resume", copy_of, "--fork-session"] if copy_of else []
        return Command(_program(agent) + args, prompt)
    if agent == "codex":
        args = ["exec", "--approve-for-me", *folders]
        args += ["resume"] if session_id else ["fork"] if copy_of else []
        args += ["--json", "--skip-git-repo-check"]
        old = session_id or copy_of
        return Command(_program(agent) + args + ([old] if old else []) + ["-"], prompt)
    if agent == "kimi":
        args = ["-p", prompt, "--output-format", "stream-json", *folders]
        return Command(_program(agent) + args + (["--session", session_id] if session_id else []))
    raise ValueError(f"Unknown agent: {agent}")


PERMISSION_NOTE = ("\n\n(If an action needs my permission, just try it: the request now reaches me on my phone, and I can allow or "
                   "deny it there. Don't skip a step because you expect that nobody can confirm it.)")


def attached_files(paths) -> str:
    return "\n\nFiles I attached to this message:\n" + "\n".join(f"- {p}" for p in paths) if paths else ""


def full_prompt(prompt: str, original: str, outbox: Path, attached=(), *, interactive=False) -> str:
    connection=("I sent this from my phone and can answer questions in Workbench. For small ambiguities, make a sensible "
                "choice and tell me. If a decision needs my input, ask a concise question. Wait for my explicit answer "
                "before doing anything hard to undo that I did not request." if interactive else
                "I sent this from my phone and can't answer questions midway. For small ambiguities, make a sensible choice "
                "and tell me. If something would be hard to undo and I didn't ask for it, stop and ask me in your final reply.")
    return f"""{prompt}

---
My original message, word for word. If anything above conflicts with it, this wins:
{original}{attached_files(attached)}

How to work on this:
- {connection}
- If there is a file I should receive, put a copy in this folder and I'll get it on my phone: {outbox}
- Other agents may be working in this project. Leave changes you didn't make alone.
- Finish with a short reply that reads well on a phone, in the language of my message. Lead with the result.
"""


def directed_prompt(text: str, lead: str, outbox: Path, attached=(), copied: bool = False) -> str:
    """The first words to an agent that works under another one (see link.py)."""
    lead = lead.capitalize()
    copy = """- You are a copy of the session above, made just now. The original is still open in a terminal, so don't redo or \
continue its unfinished work unless you are asked to above.
""" if copied else ""
    return f"""{text}{attached_files(attached)}

---
How this works:
{copy}- This comes from {lead}, who directs and reviews your work for the person who owns this PC. {lead} reads your final reply and \
the exact diff of what you changed, then answers with corrections or approves it.
- Work in this folder. Others may be working here too: leave changes you didn't make alone.
- Don't commit, push, deploy or publish anything unless you are told to above.
- Nobody can answer midway. For small ambiguities make a sensible choice and say so. If something would be hard to undo, or an \
important question is open, stop and ask in your final reply.
- When {lead} says something is wrong, check it yourself before you change anything. Fix it if {lead} is right. If not, say so and \
show the evidence. Don't agree just to be agreeable.
- Words marked as coming from the person themselves outrank {lead}.
- Put copies of files the person should receive (reports, pictures) in {outbox}
- End with a short, factual reply: what you changed, the commands you ran to check it and what they printed, and anything you \
left out or aren't sure about.
"""


def directed_words(turn: dict, lead: str) -> str:
    """A later message, marked with who it comes from."""
    if turn.get("by") == "person":
        return f"From the person themselves (this outranks {lead.capitalize()}):\n\n{turn['text']}"
    if turn.get("review"):
        return (f"{lead.capitalize()}'s review of your work:\n\n{turn['text']}\n\n(Check each point yourself before you change "
                f"anything. If one is wrong, leave the code as it is and show why.)")
    return turn["text"]


def reply_prompt(text: str, outbox: Path, attached=()) -> str:
    return f"{text}{attached_files(attached)}\n\n(Sent from my phone. Copies of files I should receive go in {outbox})"


def copy_prompt(text: str, outbox: Path, attached=()) -> str:
    return f"""{text}{attached_files(attached)}

---
I sent this from my phone. You are a copy of the session above, made just now so I can carry on from here. The original \
is still open on my PC and may still be working, so don't redo or continue its unfinished work unless I ask for that above. \
Leave changes you didn't make alone.
- I can't answer questions midway. If something would be hard to undo and I didn't ask for it, stop and ask me in your final reply.
- Copies of files I should receive go in {outbox}
- Finish with a short reply that reads well on a phone, in the language of my message. Lead with the result.
"""


def retry_prompt(error: str | None, outbox: Path) -> str:
    why = f" ({_short(error)})" if error else ""
    return (f"You were stopped before you finished{why}. Check what is already done, then carry on from there and finish "
            f"what I asked.\n\n(Sent from my phone. Copies of files I should receive go in {outbox})")


def history(turns: list[dict]) -> str:
    """What was said so far, for an agent that starts without the earlier session."""
    lines = []
    for turn in turns:
        if not turn.get("retry"):
            lines.append(f"I wrote: {turn['text']}")
        if words := turn.get("answer") or turn.get("said"):
            lines.append(f"The agent {'answered' if turn.get('answer') else 'was stopped after saying'}: {words}")
    return "\n\n".join(lines)[-8000:]


def _short(value) -> str:
    return " ".join(str(value).split())[:160]


class Reader:
    """Collects progress from an agent's JSON lines, one line at a time."""

    def __init__(self, agent: str):
        self.progress = Progress()
        self._handle = getattr(self, f"_{agent}")

    def feed(self, line: str):
        try:
            event = json.loads(line)
            if isinstance(event, dict):
                self._handle(event, self.progress)
        except (ValueError, KeyError, TypeError, AttributeError):
            pass  # half-written line or an event shape we don't know

    @staticmethod
    def _did(p: Progress, what):
        if what := _short(what):
            p.activity.append(what)

    def _says(self, p: Progress, words: str):
        if words.strip():
            p.said = words.strip()[-4000:]
            self._did(p, words)

    def _claude(self, e: dict, p: Progress):
        p.session_id = e.get("session_id") or p.session_id
        if e.get("type") == "result":
            p.finished = True
            p.denied = len(e.get("permission_denials") or [])
            text = e.get("result") or ""
            if e.get("is_error"):
                p.error = text or e.get("subtype") or "failed"
            else:
                p.answer, p.error = text, None
        elif e.get("type") == "assistant" and not e.get("parent_tool_use_id"):
            for part in e["message"]["content"]:
                if part["type"] == "text":
                    self._says(p, part["text"])
                elif part["type"] == "tool_use":
                    given = part.get("input") or {}
                    detail = given.get("description") or given.get("file_path") or given.get("pattern") or ""
                    self._did(p, f"{part['name']}: {detail}" if detail else part["name"])

    def _codex(self, e: dict, p: Progress):
        kind = e.get("type")
        if kind == "thread.started":
            p.session_id = e["thread_id"]
        elif kind == "turn.completed":
            p.finished = True
        elif kind == "turn.failed":
            p.finished, p.error = True, e["error"]["message"]
        elif kind == "item.completed":
            item = e["item"]
            if item["type"]=="agent_notice":
                from .transcript import public_notice
                if note:=public_notice(item,item.get("text")):
                    p.notice_count+=1
                    p.has_questions |= bool(note.get("questions"))
                    p.last_notice=dict(id="notice-"+item["id"],text=note["text"][:400],
                                       question=bool(note.get("questions")),time=e.get("timestamp"))
                    self._did(p,note["text"])
            elif item["type"] == "agent_message":
                p.answer = item["text"]
                self._says(p, item["text"])
            elif item["type"] == "command_execution":
                self._did(p, f"Run: {item['command'].split(' -Command ', 1)[-1]}")
            elif item["type"] == "file_change":
                self._did(p, "Edit: " + ", ".join(Path(c["path"]).name for c in item["changes"]))

    def _gemini(self, e: dict, p: Progress):
        if e.get("event") == "init":
            p.session_id = e["conversation_id"]
        elif e.get("event") == "step_update":
            step = e["step_update"]
            if step["step_type"] == "agent_response" and step.get("text_delta"):
                self._says(p, p.said + step["text_delta"])
            elif step["step_type"] in ("run_command", "write_to_file", "view_file", "ask_permission"):
                self._did(p, step["step_type"].replace("_", " "))
            elif step["step_type"] == "tool" and step.get("state") == "ACTIVE":
                self._did(p, ": ".join(filter(None, (str(step.get("tool_name") or "").replace("_", " "), step.get("summary")))))
        elif e.get("event") == "result":
            result = e["result"]
            p.finished = True
            p.denied = len(result.get("denied_actions") or [])
            if result.get("status") == "SUCCESS":
                p.answer = result.get("response") or p.said
                if not p.answer.strip():  # it says "SUCCESS" even when it stopped at a refusal
                    p.error = ("agy 有一项操作需要确认，但这次无法询问，已被拒绝，没有执行。" if p.denied else
                               "agy 结束了这一轮，但没有给出答复。可以重试，或发消息问它进展。")
            else:
                p.error = str(result.get("error") or result.get("status") or "Gemini stopped.")

    def _kimi(self, e: dict, p: Progress):
        if e.get("type") == "session.resume_hint":
            p.session_id, p.finished = e["session_id"], True
        elif e.get("role") == "assistant":
            calls = e.get("tool_calls") or []
            if e.get("content"):
                self._says(p, e["content"])
                if not calls:
                    p.answer = e["content"]
            for call in calls:
                given = json.loads(call["function"].get("arguments") or "{}")
                detail = given.get("command") or given.get("path") or given.get("description") or ""
                self._did(p, f"{call['function']['name']}: {detail}" if detail else call["function"]["name"])


def read_progress(agent: str, lines) -> Progress:
    reader = Reader(agent)
    for line in lines:
        reader.feed(line)
    return reader.progress
