"""What every coding agent on this PC is doing right now, including ones not started from the phone. Read-only."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

import psutil

from .agents import NO_WINDOW, child_env
from .programs import program
from .transcript import async_notice, clean, read_page
from . import codex_live, gemini

TAIL = 512 * 1024
FAR = 16 * 1024 * 1024  # how far back to look for a conversation between big tool outputs
QUIET = 30 * 60  # Codex writes to its log constantly; silence this long mid-task means stuck, waiting or closed
CACHE = 4
RECENT = 8  # messages shown when a session is opened on the phone
FORGOTTEN = 3 * 86400
REMEMBER = 120  # seconds the last good list of one agent stands in when asking it again fails
ORDER = {"needs you": 0, "gone quiet": 1, "working": 2, "idle": 3, "open": 4}
CLAUDE_STATUS = {"busy": "working", "running": "working", "working": "working", "idle": "idle", "done": "idle",
                 "waiting": "needs you", "blocked": "needs you", "needs_input": "needs you"}


@dataclass(frozen=True)
class Proc:
    pid: int
    agent: str
    cwd: str
    args: list[str]
    started: float


def desktop_app(exe) -> bool:
    """The Claude desktop app is also called claude.exe. An unreadable path counts as a session."""
    return bool(re.match(r"[a-z]:\\(?:program files\\windowsapps\\claude_|users\\[^\\]+\\appdata\\local\\anthropicclaude\\)", exe or "", re.I))


def ask_claude_sessions() -> str:
    exe = program("claude")
    if not Path(exe[0]).is_file():
        if any((p.info["name"] or "").lower() == "claude.exe" and not desktop_app(p.info["exe"])
               for p in psutil.process_iter(["name", "exe"])):
            raise OSError("An unlisted Claude session is running")
        return "[]"
    done = subprocess.run([*exe, "agents", "--json"], capture_output=True, timeout=30,
                          env=child_env(), creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    if done.returncode:
        raise OSError("Unable to refresh Claude sessions")
    # Only OS-sourced rows refer to processes on this machine. A custom session
    # provider may supply a replay or use PIDs from a separate namespace.
    records = json.loads(done.stdout.decode("utf-8", "replace"))
    living = []
    for row in records:
        pid = row.get("pid")
        if row.get("kind") == "interactive" and type(pid) is int and pid > 0:
            try:
                born = psutil.Process(pid).create_time()
                started = row.get("startedAt")
                if isinstance(started, (int, float)) and started > 0 and born > started / 1000 + 30:
                    continue  # another process reused this PID
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                pass  # lack of permission does not establish that the process exited
        living.append(row)
    return json.dumps(living, ensure_ascii=False)


def process_agent(name, argv):
    """Look at the executable or Node entry point, never at words in someone else's prompt."""
    name = name.lower()
    program = (argv[0] if argv else "").replace("\\", "/").lower()
    script = (argv[1] if len(argv) > 1 else "").replace("\\", "/").lower()
    if name == "codex.exe" and "/windowsapps/" not in program:
        if not any(a in argv[1:4] for a in ("app-server", "queue", "sandbox", "exec-server", "features", "doctor", "agents")):
            return "codex"
    if name == "kimi.exe" and "/programs/kimi/" not in program and not any(a.startswith("--type=") for a in argv):
        return "kimi"
    if name == "node.exe":
        if script.endswith("/kimi-code/dist/main.mjs"):
            return "kimi"
        if script.endswith(("/@google/gemini-cli/bundle/gemini.js","/@google/gemini-cli/dist/index.js")):
            return "gemini"
    if name == "agy.exe" and script not in ("server", "update", "login", "conversations", "models", "usage", "install"):
        return "gemini"


def find_procs() -> list[Proc]:
    """Claude reports its own sessions."""
    found = []
    for proc in psutil.process_iter(["name"]):
        name = (proc.info["name"] or "").lower()
        if name not in ("codex.exe", "kimi.exe", "node.exe", "agy.exe"):
            continue
        try:
            args = proc.cmdline()
            if agent := process_agent(name, args):
                found.append(Proc(proc.pid, agent, proc.cwd(), args[1:], proc.create_time()))
        except (psutil.Error, OSError):
            continue
    return found


def _tail(path: Path, length: int = TAIL) -> list[dict]:
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - length))
            raw = f.read().split(b"\n")
    except OSError:
        return []
    rows = []
    for line in raw[1:] if size > length else raw:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _text(content, kind: str) -> str:
    if not isinstance(content, list):
        return ""
    return "\n".join(c["text"] for c in content if isinstance(c, dict) and not c.get("thought") and c.get("type") == kind
                     and isinstance(c.get("text"), str))


def _said(agent: str, row: dict) -> tuple[str, str] | None:
    """Who said what in one line of an agent's log, or None if it is something else."""
    if row.get("channel") == "analysis" or row.get("isMeta") or row.get("isSidechain"):
        return None
    try:
        if agent == "claude":
            who, content = row["type"], row["message"]["content"]
            if row.get("isMeta") or row.get("isSidechain"):
                return None
            text = content if isinstance(content, str) else _text(content, "text")
        elif agent == "codex":
            if notice:=async_notice(row):
                return "assistant",notice["text"]
            if (row["type"] != "response_item" or row["payload"].get("channel") == "analysis"
                    or row["payload"].get("phase") in ("analysis", "reasoning")):
                return None
            who = row["payload"]["role"]
            text = _text(row["payload"]["content"], "output_text" if who == "assistant" else "input_text")
        else:
            if row["type"] != "agent.message.appended":
                return None
            message = row["message"]["message"]
            who, text = message["role"], _text(message["content"], "text")
    except (KeyError, TypeError, AttributeError):
        return None
    if not isinstance(text, str):
        return None
    text = text.strip()
    # agents file their own notes and settings as messages from the person; those start with a tag or a heading
    if who not in ("user", "assistant") or not text or (who == "user" and text.startswith(("<", "# AGENTS.md", "[Request"))):
        return None
    return who, clean(text)


def _last(agent: str, rows: list[dict]) -> str:
    said = (_said(agent, row) for row in reversed(rows))
    return next((s[1][-1500:] for s in said if s and s[0] == "assistant"), "")


def _same(a: str, b: str) -> bool:
    return PureWindowsPath(a or "?") == PureWindowsPath(b or "??")


def kimi_sessions_path(home: Path | None = None) -> Path:
    """Kimi Code's data root follows KIMI_CODE_HOME; an explicit home stays a sandbox with ~/.kimi-code."""
    override = Path(os.environ["KIMI_CODE_HOME"]).expanduser() if home is None and os.environ.get("KIMI_CODE_HOME") else None
    if override and not override.is_absolute():
        override = None
    return (override or (home or Path.home()) / ".kimi-code") / "sessions"


class Sessions:
    def __init__(self, home: Path | None = None, claude=ask_claude_sessions, procs=find_procs, now=time.time, loaded=None):
        self._home = home or Path.home()
        self._kimi_sessions = kimi_sessions_path(home)
        self._loaded = loaded or (codex_live.loaded if home is None else lambda: [])
        self._claude_json = claude
        self._procs = procs
        self._now = now
        self._lock = threading.RLock()
        self._incomplete = set()
        self._cached: tuple[float, list[dict]] | None = None
        self._logs: dict[tuple[str, str], Path] = {}
        self._read: dict[tuple, list[dict]] = {}
        self._good: dict[str, tuple[float, list[dict]]] = {}

    def list(self) -> list[dict]:
        with self._lock:
            if not self._cached or time.monotonic() - self._cached[0] > CACHE:
                self._cached = (time.monotonic(), self._collect())
            return self._cached[1]

    def project_snapshot(self):
        """A launch must not rely on the last 4-second display cache."""
        with self._lock:
            self._cached = None
            self._incomplete = set()
            rows = self.list()
            if self._incomplete:
                raise RuntimeError("A desktop session scan was incomplete")
            return rows

    def locate(self, session_id, agent=None, fresh=False):
        """Only resolve a unique known session. Never construct a log path from a request."""
        with self._lock:
            if fresh:
                self._cached = None
            hits = [s for s in self.list() if session_id and s["id"] == session_id and (not agent or s["agent"] == agent)]
            if len(hits) != 1:
                return None, None
            row = hits[0]
            return row, self._logs.get((row["agent"], session_id))

    def one(self, session_id: str) -> dict | None:
        row, log = self.locate(session_id)
        if not row:
            return None
        if row["agent"] == "gemini" and log:
            recent = [{"who": e["who"], "text": e["text"][-4000:]} for e in
                      read_page(log, "gemini", mode="chat", limit=RECENT)["items"]]
        else:
            recent = self._recent(row["agent"], log) if log else []
        return {**row, "recent": recent}

    def transcript(self, agent: str, session_id: str, **options):
        row, log = self.locate(session_id, agent)
        if row and log:
            return read_page(log, agent, **options)


    def _recent(self, agent: str, log: Path) -> list[dict]:
        try:
            stat = log.stat()
        except OSError:
            return []
        state = (agent, log, stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._read.get(state)
            if cached is not None:
                return cached
        for length in (TAIL, FAR):
            said = [s for s in (_said(agent, r) for r in _tail(log, length)) if s]
            if len(said) >= RECENT:
                break
        result = [{"who": who, "text": text[-4000:]} for who, text in said[-RECENT:]]
        with self._lock:
            if len(self._read) >= 12:
                self._read.pop(next(iter(self._read)))
            self._read[state] = result
        return result


    def _collect(self) -> list[dict]:
        try:
            procs = self._procs()
        except Exception:
            procs = None
        rows = []
        for agent, source in {"claude": lambda: self._claude(), "codex": lambda: self._codex([p for p in procs if p.agent == "codex"]),
                              "gemini": lambda: self._gemini([p for p in procs if p.agent == "gemini"]),
                              "kimi": lambda: self._kimi([p for p in procs if p.agent == "kimi"])}.items():
            stale = False
            try:
                self._good[agent] = self._now(), source()
            except Exception:
                self._incomplete.add(agent)
                stale = True  # one agent's unreadable records must not hide the others, nor close a session open on the phone
            when, known = self._good.get(agent, (0, []))
            if self._now() - when <= REMEMBER:
                rows += [{**s, "stale": True, "can_copy": False} for s in known] if stale else known
        return sorted(rows, key=lambda r: (self._now() - (r["updated"] or 0) > FORGOTTEN, ORDER.get(r["status"], 9),
                                           -(r["updated"] or 0)))

    def _row(self, agent, title, cwd, status, started, updated, last, background=False, sid=None, log=None) -> dict:
        folder = PureWindowsPath(cwd or "").name or cwd or ""
        if sid and log:
            self._logs[agent, sid] = log
        return {"id": sid, "agent": agent, "title": clean(title or folder), "folder": folder, "path": cwd, "status": status,
                "started": started, "updated": updated, "last": clean(last), "background": background,
                "can_copy": bool(sid and log and agent != "gemini" and log.name != "timeline.jsonl")}

    def _claude(self) -> list[dict]:
        rows = []
        for s in json.loads(self._claude_json()):
            sid = s.get("sessionId") or ""
            if not gemini.ID.fullmatch(sid):
                continue
            log = next((self._home / ".claude/projects").glob(f"*/{sid}.jsonl"), None)
            if not log and s.get("kind") == "background" and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", s.get("id") or ""):
                timeline = self._home / ".claude/jobs" / s["id"] / "timeline.jsonl"
                if timeline.is_file():
                    log = timeline
            said = _last("claude", _tail(log)) if log else ""
            raw = s.get("status") or s.get("state") or ""
            started = (s.get("startedAt") or 0) / 1000
            rows.append(self._row("claude", s.get("name"), s.get("cwd"), CLAUDE_STATUS.get(raw, raw or "open"), started,
                                  log.stat().st_mtime if log else started, said, s.get("kind") == "background",
                                  s.get("sessionId") if log else None, log))  # no log, nothing to continue
            if s.get("kind")=="interactive" and type(s.get("pid")) is int:
                rows[-1]["pid"]=s["pid"]
        return rows

    # ---- Codex

    def _rollouts(self, wanted: set[str]) -> list[dict]:
        base = self._home / ".codex/sessions"
        days = sorted(base.glob("*/*/*"), reverse=True)[:14]
        paths = {p for day in days for p in day.glob("rollout-*.jsonl")}
        for sid in wanted:
            paths |= set(base.glob(f"*/*/*/rollout-*{sid}.jsonl"))
        found = []
        for path in paths:
            try:
                with open(path, encoding="utf-8") as f:
                    meta = json.loads(f.readline())["payload"]
                if not isinstance(meta.get("source"), dict):  # dict = an internal helper of another session
                    found.append({"id": meta["id"], "cwd": meta["cwd"], "path": path, "mtime": path.stat().st_mtime,
                                  "tui":meta.get("originator")=="codex-tui" or meta.get("source")=="cli",
                                  "exec":meta.get("source")=="exec" or meta.get("originator")=="codex_exec"})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return sorted(found, key=lambda r: r["mtime"], reverse=True)

    def _codex_row(self, rollout: dict, started: float | None) -> dict:
        rows = _tail(rollout["path"])
        marks = [r["payload"]["type"] for r in rows if r.get("type") == "event_msg" and isinstance(r.get("payload"), dict)
                 and r["payload"].get("type") in ("task_started", "task_complete", "turn_aborted")]
        fresh = self._now() - rollout["mtime"] < QUIET
        unfinished = not marks or marks[-1] == "task_started"
        status = "working" if unfinished and fresh else "gone quiet" if marks and unfinished else "idle"
        return self._row("codex", None, rollout["cwd"], status, started, rollout["mtime"], _last("codex", rows),
                         sid=rollout["id"], log=rollout["path"])

    def _native(self):
        """Exact loaded ids outrank loose process guesses. The server must name a log under the Codex log root."""
        try:
            threads = self._loaded()
        except Exception:
            self._incomplete.add("codex")
            return []  # read-only view remains available
        base = (self._home / ".codex/sessions").resolve()
        result = []
        for t in threads:
            try:
                if (t.get("source") not in ("cli", "vscode", "appServer", "desktop", "ide") or t.get("parentThreadId")
                        or t.get("ephemeral") or not codex_live.THREAD_ID.fullmatch(t["id"])):
                    continue
                path = Path(t["path"].removeprefix("\\\\?\\")).resolve()
                if not path.is_relative_to(base) or not path.name.endswith(t["id"] + ".jsonl"):
                    continue
                with path.open("rb") as stream:
                    meta = json.loads(stream.readline(1048576))["payload"]
                if meta["id"] != t["id"] or isinstance(meta.get("source"), dict):
                    continue
                status = t["status"]
                state = {"active":"working", "idle":"idle","systemError":"gone quiet"}.get(status["type"],"open")
                if any(x in ("waitingOnApproval","waitingOnUserInput") for x in status.get("activeFlags",[])):
                    state = "needs you"
                row = self._row("codex", t.get("name"), t["cwd"].removeprefix("\\\\?\\"), state, t.get("createdAt"),
                                path.stat().st_mtime, _last("codex", _tail(path)), sid=t["id"], log=path)
                row["binding"] = "loaded" if t.get("canAcceptDirectInput") is True else "readonly"
                result.append(row)
            except (ValueError, OSError, KeyError, TypeError, AttributeError):
                continue
        return result

    def _codex(self, procs: list[Proc]) -> list[dict]:
        wanted = {a for p in procs for a in p.args if a and " " not in a and not a.startswith("-") and len(a) < 60
                  and all(c.isalnum() or c in "-_" for c in a) and a not in ("resume", "exec")}
        rows = self._native()
        native = {r["id"] for r in rows}
        rollouts, used = self._rollouts(wanted), set()
        def named(p):
            return next((b for a,b in zip(p.args, p.args[1:]) if a in ("resume", "fork") and b in wanted), None)

        # Reserve explicit resume IDs before a newer terminal in the same directory is considered.
        for p in sorted(procs, key=lambda p: (not named(p), -p.started)):
            free = [r for r in rollouts if r["id"] not in used]
            if sid := named(p):
                mine = next((r for r in free if r["id"] == sid and "fork" not in p.args), None)
            else:
                # A phone job or an IDE in the same directory isn't this TUI.
                candidates=[r for r in free if _same(r["cwd"],p.cwd) and r["mtime"]>=p.started
                            and (bool(r.get("exec"))==("exec" in p.args))]
                tui=[r for r in candidates if r.get("tui")]
                if tui:
                    candidates=tui
                same=[other for other in procs if _same(other.cwd,p.cwd) and not named(other)
                      and ("exec" in other.args)==("exec" in p.args)]
                mine=candidates[0] if len(candidates)==1 and len(same)==1 else None
            if mine:
                used.add(mine["id"])
                if mine["id"] in native:
                    existing=next(r for r in rows if r["id"]==mine["id"])
                    if (sid or mine.get("tui")) and _same(existing.get("path"),p.cwd):
                        existing["pid"]=p.pid
                    else:
                        rows.append({**self._row("codex",None,p.cwd,"open",p.started,p.started,""),"pid":p.pid})
                    continue
                rows.append({**self._codex_row(mine, p.started), "binding": "explicit" if sid else "inferred",
                             "pid": p.pid})
            else:
                rows.append({**self._row("codex", None, p.cwd, "open", p.started, p.started, ""), "pid":p.pid})
        for r in rollouts:  # sessions living in the Codex app have no terminal of their own
            if r["id"] not in used and r["id"] not in native and self._now() - r["mtime"] < QUIET:
                row = self._codex_row(r, None)
                if row["status"] == "working":
                    rows.append({**row, "binding": "thread"})
        return rows

    def _gemini(self, procs):
        rows = []
        for proc, found in gemini.discover(self._home, procs):
            if not found:
                rows.append({**self._row("gemini", None, proc.cwd, "open", proc.started, proc.started, ""), "pid":proc.pid})
                continue
            sid, title, cwd, log, updated, status = found
            recent = read_page(log, "gemini", mode="chat", limit=4)["items"]
            said = next((r["text"][-1500:] for r in reversed(recent) if r["who"] == "assistant"), "")
            rows.append({**self._row("gemini", title, cwd, status, proc.started, updated, said, sid=sid, log=log), "pid":proc.pid})
        return rows

    # ---- Kimi

    def _kimi(self, procs: list[Proc]) -> list[dict]:
        if not procs:
            return []
        states = []
        for path in self._kimi_sessions.glob("*/session_*/state.json"):
            try:
                mtime = max(path.stat().st_mtime, (path.parent / "agents/main/wire.jsonl").stat().st_mtime)
                states.append((mtime, path))
            except OSError:
                continue
        states.sort(reverse=True)
        rows, used = [], set()
        for p in sorted(procs, key=lambda p: -p.started):
            row = None
            for mtime, path in states:
                if path in used or mtime < p.started:
                    continue
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if _same(state.get("cwd", ""), p.cwd):
                    used.add(path)
                    row = self._kimi_row(state, path, mtime, p)
                    break
            rows.append({**(row or self._row("kimi", None, p.cwd, "open", p.started, p.started, "")), "pid":p.pid})
        return rows

    def _kimi_row(self, state: dict, path: Path, mtime: float, p: Proc) -> dict:
        log = path.parent / "agents/main/wire.jsonl"
        wire = _tail(log)
        marks = [r["type"] for r in wire if r.get("type") in ("agent.turn.started", "agent.turn.ended")]
        working = bool(marks) and marks[-1] == "agent.turn.started"
        return self._row("kimi", state.get("title"), p.cwd, "working" if working else "idle", p.started, mtime,
                         _last("kimi", wire), sid=path.parent.name, log=log)
