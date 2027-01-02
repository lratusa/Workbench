"""Jobs sent from the phone. Each has a folder under data/jobs with its state, logs and result files.

Agents write to log files rather than pipes, so a running job survives a restart of this service.
"""
from __future__ import annotations

import copy
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import psutil

from . import agents, router
from .agents import kill_tree
from .catalog import GENERAL, list_projects
from .changes import CantTrack, Tracker
from .config import Settings
from .errors import JobError
from .uploads import Uploads

MAX_TEXT = 20000
KEEP_ACTIVITY = 40
KEEP_TICKETS = 20
RESTING = ("done", "failed", "cancelled")
WATCHED = 10  # seconds since a page last asked about a job; it asks every 2.5 while the job is on screen


class Jobs:
    interactive_codex=False
    def __init__(self, settings: Settings, route=router.route, build=agents.build_command, poll=1.0,
                 tell=None, copy_session=agents.copy_kimi):
        """`tell(job, unread)` is called when a job comes to rest and nobody has seen it yet."""
        self._settings = settings
        self._route = route
        self._build = build
        self._poll = poll
        self._tell = tell
        self._copy_session = copy_session
        self._looked: dict[str, float] = {}
        self._unsaved: set[str] = set()
        self.uploads = Uploads(settings.data_dir)
        self._dir = settings.data_dir / "jobs"
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._stopping = threading.Event()
        self.on_withdraw=None

    # ---- life cycle

    def start(self):
        self._dir.mkdir(parents=True, exist_ok=True)
        self.uploads.clean()
        with self._lock:
            for path in self._dir.glob("*/job.json"):
                try:
                    job = json.loads(path.read_text(encoding="utf-8"))
                    self._jobs[job["id"]] = job
                except (ValueError, KeyError):
                    continue
            for job in self._jobs.values():
                # Versions before "picked" kept an unsure guess as if it had been chosen
                if "picked" not in job and not job["turns"] and job["state"] in RESTING + ("needs_choice",):
                    job["guess"] = bool(job["project"] and job["agent"])
                if job["state"] == "routing":
                    self._begin(job)
                elif job["state"] == "running" and job.get("lead") and not job["pid"] and not self._find_started(job):
                    job["state"] = "queued"  # its folder was still being looked through, so the agent never began
                elif job["state"] == "running":
                    self._thread(self._watch, job, None)
            self._pump()

    def stop(self):
        """Stops watching. Running agents carry on and are picked up at the next start."""
        self._stopping.set()

    # ---- what the phone can do

    def list(self, query: str = "") -> list[dict]:
        words = query.casefold().split()
        with self._lock:
            ordered = sorted((j for j in self._jobs.values() if self._matches(j, words)),
                             key=lambda j: j["updated"], reverse=True)
            keys = ("id", "title", "text", "state", "project", "agent", "created", "updated", "error")
            return [{**{k: j[k] for k in keys}, "now": (j["turns"][-1]["activity"] or [""])[-1] if j["turns"] else "",
                     "started": j["turns"][-1]["started"] if j["turns"] else None, "unread": self._unread(j),
                     "away": j.get("away", False), "waiting": len(j.get("waiting", [])),
                     "lead": j.get("lead"), "rounds": len(j["turns"]),
                     "approved": bool(j.get("approved"))} for j in ordered]

    @staticmethod
    def _prior_question_turns(job):
        if job["agent"]!="codex" or not job.get("session_id"):
            return []
        return [n for n,t in enumerate(job["turns"][:-1],1)
                if t.get("agent")=="codex" and t.get("notices") and t.get("has_questions",True)]

    @staticmethod
    def _reply_delivery(job):
        """Relate a queued phone receipt to the actual turn, even after restart."""
        delivery={w["ticket"]:"queued" for w in job.get("waiting",()) if w.get("ticket")}
        # _prompt carries every unstarted message into the next launch.
        # Resolve backwards so retrying, including after a restart or a
        # project conflict, updates the original tickets without copying them.
        carry=None
        for turn in reversed(job["turns"]):
            outcome=turn.get("outcome")
            latest=turn is job["turns"][-1]
            running=(latest and turn.get("started") and job.get("pid") and job["state"]=="running" and not outcome)
            if outcome=="done" or running:
                carry="replied"
            elif latest:
                carry="queued" if not outcome and job["state"] in ("running","queued") else "unconfirmed"
            elif turn.get("started") and not Jobs._lost_turn(turn,job.get("lead")):
                carry="unconfirmed"
            if turn.get("reply_tickets") and not turn.get("withdrawn"):
                # A later launch can explicitly include a lost turn's inputs.
                for ticket in turn["reply_tickets"]:
                    delivery.setdefault(ticket,carry)
        return delivery

    def pc_rows(self) -> list[dict]:
        """A lightweight snapshot for the project list. No result-file walk, no marking jobs as read."""
        with self._lock:
            return [{**j, "session_id": self._jobs[j["id"]].get("session_id"),
                     "cwd": self._jobs[j["id"]].get("cwd"),
                     "notices": (self._jobs[j["id"]]["turns"] or [{}])[-1].get("notices"),
                     "prior_question_turns":self._prior_question_turns(self._jobs[j["id"]]),
                     "reply_delivery":self._reply_delivery(self._jobs[j["id"]]),
                     "requested_model": (self._jobs[j["id"]]["turns"] or [{}])[-1].get("requested_model"),
                     "generation": self._jobs[j["id"]].get("generation", 0)} for j in self.list()]

    def owns_session(self, agent: str, session_id: str) -> bool:
        with self._lock:
            return any(j["agent"] == agent and j.get("session_id") == session_id for j in self._jobs.values())

    def pc_job(self, job_id: str) -> dict | None:
        """A stable display snapshot without a recursive file walk, diffs or upload metadata."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            fields = ("id", "agent", "project", "state", "title", "text", "updated", "lead", "approved",
                      "generation", "cwd", "session_id", "error", "cancel", "redirect")
            row = {k:job[k] for k in fields if k in job}
            row["prior_question_turns"]=self._prior_question_turns(job)
            row["reply_delivery"]=self._reply_delivery(job)
            row["waiting"] = [dict(w) for w in job.get("waiting", [])]
            row["turns"] = [{k:t[k] for k in ("text","agent","by","said","answer","started","ended","requested_model","control","notices") if k in t}
                            for t in job["turns"]]
            return row

    def pc_identity(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            return {k:job.get(k) for k in ("state","id","agent","project","cwd","generation")} if job else {}

    def pc_reply(self, expected: dict, text: str, ticket: str, attachments=(),images=()):
        # Recheck under the same lock as retry and reply. A different agent can take over a stopped job.
        with self._lock:
            job_id = expected["id"]
            job = self._need(job_id)
            if (any(job.get(k) != expected.get(k) for k in ("agent","project","cwd","generation"))
                    or (expected.get("session_id") and expected["session_id"]!=job.get("session_id"))):
                raise JobError("The agent has changed. Refresh before sending.")
            if job.get("cancel") and job["state"] not in RESTING:
                raise JobError("正在停止这个任务，未排队。")
            self.reply(job_id, text, ticket=ticket,attachments=attachments,images=images)

    def pc_control(self, expected, *, close=None, redirect=None, interrupt=False):
        """Recheck the displayed round under the same lock as process exit, retry and queue changes."""
        jid=expected["id"]
        with self._lock:
            job=self._need(jid)
            if (any(job.get(k)!=expected.get(k) for k in
                    ("agent","project","cwd","generation","session_id","state","cancel","redirect","waiting"))
                    or len(job["turns"])!=len(expected["turns"])
                    or (job["turns"] and job["turns"][-1]["started"]!=expected["turns"][-1]["started"])):
                raise JobError("任务已经变化，请刷新后再确认。")
            if interrupt:
                if job["state"]!="running" or job.get("cancel") or job.get("redirect"):
                    raise JobError("这一轮已经停止或正在切换。")
                self.cancel(jid)
                return "interrupting"
            if close is not None:
                if not close():
                    raise JobError("电脑窗口已更换，请核对后再关闭。")
                if job["state"] not in RESTING:
                    self.cancel(jid)
                    return "closing"
                return "closed"
            if (not redirect or job["state"]!="running" or job.get("cancel")
                    or job.get("redirect") or not job["session_id"]):
                raise JobError("当前步骤已经结束或正在切换，未中断任务。")
            text,ticket,attached=redirect
            self.reply(jid,text,now=True,ticket=ticket,attachments=attached)
            return "redirecting"

    def _matches(self, job: dict, words: list[str]) -> bool:
        if not words:
            return True
        said = [t for turn in job["turns"] for t in (turn["text"], turn["answer"])]
        names = [f["name"] for f in self._files(job["id"])]
        everything = " ".join(filter(None, [job["title"], job["text"], job["project"], job["agent"], *said, *names])).casefold()
        return all(w in everything for w in words)

    @staticmethod
    def _unread(job: dict) -> bool:
        return not job.get("seen", True)

    def unread(self) -> int:
        with self._lock:
            return sum(map(self._unread, self._jobs.values()))

    def open(self, job_id: str) -> dict | None:
        """For the page: like get, and the person has now seen the result."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                self._looked[job_id] = time.time()
                if self._unread(job):
                    job["seen"] = True
                    self._save(job, touch=False)
        return self.get(job_id)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = copy.deepcopy(self._jobs.get(job_id))
        if job:
            job.pop("_switch_from",None)
            for turn in [job, *job["turns"], *job.get("waiting", ())]:
                if batch := turn.pop("_pending_inputs", None):
                    turn["pending_count"] = len(batch)
                for item in turn.get("attachments", ()):
                    item.pop("_upload_version", None)
                turn.pop("reply_tickets", None)
                if images := turn.pop("pictures", None):
                    turn["picture_names"] = [Path(name).name for name, _ in images]
            job["files"] = self._files(job_id)
        return job

    def submit(self, text: str, project: str | None = None, agent: str | None = None, attachments=(), ticket=None) -> dict:
        """`ticket` names this one message. If the phone never got our answer and sends it again, it still counts once."""
        text = self._clean(text)
        self._check_choice(project, agent)
        return self._add(self._new(text, project, agent), attachments, ticket)

    def continue_session(self, session: dict, text: str, attachments=(), ticket=None) -> dict:
        """Carries on from an agent session open on the PC, in a copy, so the original is never touched.

        `session` must come from this PC's own list: its folder and id are used as they are.
        """
        text, cwd = self._clean(text), Path(session["path"] or "?")
        self._check_choice(None, session["agent"], required=False)
        if (not session.get("id") or not cwd.is_dir() or session.get("can_copy") is False
                or session.get("agent") == "gemini"):
            raise JobError("That session can't be continued from here.")
        job = self._new(text, self._project_of(cwd), session["agent"])
        job.update(copy_of=session["id"], cwd=str(cwd), source=session["title"])
        return self._add(job, attachments, ticket)

    def direct(self, text: str, *, title: str, lead: dict, cwd: Path | None = None, agent: str = "codex", session: dict | None = None,
               ticket: str | None = None) -> dict:
        """A job one agent gives another. `lead` says who directs: {"agent", "session", "job"}; `job` if it is a job here itself.

        With `session`, one from this PC's own list, the worker is a copy of that session.
        """
        text, folder = self._clean(text), Path(session["path"] if session else cwd or "?")
        agent = session["agent"] if session else agent
        self._check_choice(None, agent, required=False)
        if not folder.is_absolute() or not folder.is_dir():
            raise JobError(f"There is no folder {folder}")
        if session and (not session.get("id") or session.get("can_copy") is False or agent == "gemini"):
            raise JobError("That session can't be continued from here.")
        with self._lock:
            above = self._jobs.get(lead.get("job") or "")
            if above and above.get("lead"):
                raise JobError("An agent that is being directed can't direct another one.")
            job = self._new(text, self._project_of(folder), agent)
            job.update(title=" ".join(title.split())[:80] or job["title"], cwd=str(folder), approved=None, held=False, untracked=None, first=None,
                       lead={"agent": lead["agent"], "session": lead.get("session"), "job": above["id"] if above else None})
            if session:
                job.update(copy_of=session["id"], source=session["title"])
            return self._add(job, (), ticket)

    def approve(self, job_id: str, text: str, round: int):
        """The lead is satisfied with `round`. This, not the end of each round, is what the person hears about."""
        text = self._clean(text)
        with self._lock:
            job = self._need(job_id, "done")
            if not job.get("lead"):
                raise JobError("Nobody directs this job, so there is nothing to approve.")
            if job.get("waiting"):
                raise JobError("A message is still waiting to be sent to the worker.")
            if round != len(job["turns"]):
                raise JobError(f"You reviewed round {round}, but it is now at round {len(job['turns'])}. Read that one first.")
            job.update(approved={"text": text, "time": time.time()}, seen=bool(job["lead"]["job"]))  # its lead will tell instead
            self._save(job)
            if self._tell and not job["seen"]:
                self._thread(self._announce, job, job["updated"])

    def changes(self, job_id: str, round: int | None = None) -> list[dict] | None:
        """What the worker changed, with the lines: in one round, or since the start. None if that isn't known."""
        if job_id not in self._jobs:
            raise KeyError(job_id)
        try:
            return json.loads(self._changes_file(job_id, round).read_bytes())
        except (OSError, ValueError):
            return None

    def _changes_file(self, job_id: str, round: int | None) -> Path:
        return self._dir / job_id / f"changes-{int(round) if round else 'all'}.json"

    @staticmethod
    def _new(text: str, project: str | None, agent: str | None) -> dict:
        now = time.time()
        return {"id": secrets.token_hex(6), "text": text, "title": text[:60], "state": "routing",
                "project": project, "agent": agent, "prompt": text, "reason": "", "created": now, "updated": now,
                "error": None, "session_id": None, "pid": None, "pid_started": None, "cancel": False, "turns": [],
                "waiting": [], "seen": True, "picked": {"project": project, "agent": agent}, "guess": False}

    def _add(self, job: dict, attachments, ticket: str | None) -> dict:
        with self._lock:
            known = next((j for j in self._jobs.values() if ticket and ticket in j.get("tickets", [])
                          and bool(j.get("lead")) == bool(job.get("lead"))), None)
            if known:
                return self.get(known["id"])
            job["attachments"] = self._take_uploads(job, attachments)
            job["tickets"] = [ticket] if ticket else []
            self._jobs[job["id"]] = job
            self._outbox(job).mkdir(parents=True)
            self._begin(job)
        return self.get(job["id"])

    def _project_of(self, cwd: Path) -> str:
        """The name a folder goes by in the list. Jobs with the same name wait for each other."""
        try:
            inside = cwd.resolve().relative_to(self._settings.root.resolve()).parts
        except ValueError:
            return cwd.name or str(cwd)
        return inside[0] if inside else GENERAL

    def choose(self, job_id: str, project: str, agent: str):
        self._check_choice(project, agent, required=True)
        with self._lock:
            job = self._need(job_id, "needs_choice")
            job.update(project=project, agent=agent, guess=False)
            self._queue(job)

    def reply(self, job_id: str, text: str, attachments=(), now: bool = False, ticket: str | None = None, by: str = "person",
              review: bool = False, after_stop: bool = False,images=()):
        """Continues a job. While it is working the message waits for the current step, or with `now` cuts it short.

        In a directed job the message can also come from its lead. What the person stopped, the lead may only take up again
        with `after_stop`, which means it has asked.
        """
        text = self._clean(text)
        with self._lock:
            if ticket and ticket in (job := self._need(job_id)).get("tickets", []):
                if now and job["state"] == "running" and job.get("waiting"):
                    job["redirect"] = True
                    self._save(job)
                return
            job = self._need(job_id, "routing", "queued", "running", *RESTING)
            if by == "lead" and job.get("held") and not after_stop:
                raise JobError("The person stopped this on the Workbench page. Ask them before you carry on.")
            job["held"] = False
            pictures=[]
            if images:
                from .exchange import stamp
                try:
                    pictures=[(str(p),stamp(Path(p))[0]) for p in images]
                except OSError:
                    raise JobError("附件已变化，请重新选择。") from None
            taken = self._take_uploads(job, attachments)
            job["tickets"] = [*job.get("tickets", []), *([ticket] if ticket else [])][-KEEP_TICKETS:]
            job.setdefault("waiting", []).append({"id": secrets.token_hex(4), "text": text, "attachments": taken, "by": by,
                                                  "review": review,**({"ticket":ticket} if ticket else {}),
                                                  **({"pictures":pictures} if pictures else {})})
            if job["state"] in RESTING:
                self._send_waiting(job)
            else:
                job["redirect"] = job.get("redirect", False) or (now and job["state"] == "running")
                self._save(job)

    @staticmethod
    def _can_withdraw_input(job, index):
        # A retry may already have carried this input into a process, even
        # when its own failed turn has no start time or session ID.
        turns = job["turns"]
        return (not job.get("lead") and 0 <= index < len(turns)
                and turns[index].get("reply") and not turns[index].get("withdrawn")
                and all(t.get("started") is None for t in turns[index:]))

    def withdraw(self, job_id: str, waiting_id: str) -> dict:
        """Takes back a message the agent hasn't been given yet. Its text and files can be sent again."""
        with self._lock:
            job = self._need(job_id)
            # A bad image must not permanently block an existing conversation.
            # Withdraw the whole affected input, including any path in its text.
            latest = (job.get("turns") or [{}])[-1]
            bad = latest.get("invalid_input")
            if bad and bad["id"] == waiting_id and job["state"] == "failed":
                index = bad["turn"] - 1
                turns = job["turns"]
                if not self._can_withdraw_input(job, index):
                    raise JobError("消息已变化，请刷新后核对。")
                source = turns[index]
                removed = source
                batch = source.get("_pending_inputs")
                if batch:
                    part = bad.get("part")
                    if type(part) != int or not 0 <= part < len(batch) or len(batch) != bad.get("count"):
                        raise JobError("消息已变化，请刷新后核对。")
                    removed = batch.pop(part)
                    source.setdefault("withdrawn_parts", []).append(dict(text=removed["text"], names=bad["names"]))
                    source.update(self._combine(batch))
                    if len(batch) == 1:
                        source.pop("_pending_inputs")
                else:
                    source["withdrawn"] = True
                latest.pop("invalid_input")
                remaining = sum(not t.get("retry") for _, t in self._unsent_media(job))
                job["error"] = "已撤回这条追加。"
                if remaining:
                    job["error"] += f"另有 {remaining} 条记录未发送，重试或下次追加时会一起发送。"
                else:
                    latest["no_retry"] = True
                    job["error"] += "没有待发消息。可以重新输入或选择文件。"
                self._save(job)
                if self.on_withdraw:
                    for ticket in removed.get("reply_tickets", []):
                        self.on_withdraw(job_id, len(turns), ticket)
                return {"text": removed["text"], "attachments": []}
            message = next((w for w in job.get("waiting", []) if w["id"] == waiting_id), None)
            if not message:
                raise JobError("记录已变化，未执行撤回。请刷新后核对。")
            job["waiting"].remove(message)
            if not job["waiting"]:
                job["redirect"] = False
            self._save(job, touch=False)
            if self.on_withdraw and message.get("ticket"):
                self.on_withdraw(job_id,len(job["turns"]),message["ticket"])
        return {"text": message["text"], "attachments": self.uploads.give_back(self._inbox(job) / a["name"] for a in message["attachments"])}

    def send_waiting(self, job_id: str):
        """Sends messages that were still waiting when the job failed or was stopped."""
        with self._lock:
            job = self._need(job_id, *RESTING)
            if job.get("waiting"):
                self._send_waiting(job)

    def retry(self, job_id: str, agent: str | None = None):
        """Carries on after a failure or a stop. Another agent starts fresh, told what happened so far."""
        self._check_choice(None, agent)
        with self._lock:
            job = self._need(job_id, "failed", "cancelled")
            if job["turns"] and job["turns"][-1].get("no_retry"):
                raise JobError("这条追加已撤回，请输入新消息。")
            if agent and agent != job["agent"]:
                # A blocked handoff must not detach the original conversation.
                if job["turns"] and (job.get("session_id") or job.get("copy_of")) and not job.get("lead"):
                    job["_switch_from"] = {k:job.get(k) for k in ("agent","session_id","copy_of")}
                job.update(agent=agent, session_id=None, copy_of=None, generation=job.get("generation", 0) + 1)
                job.setdefault("picked", {})["agent"] = agent
            job["held"] = False
            if job["turns"]:
                self._queue(job, "Try again", retry=True)
            else:
                self._begin(job)

    def cancel(self, job_id: str, by: str = "person"):
        with self._lock:
            job = self._need(job_id, "routing", "needs_choice", "queued", "running")
            job["cancel"] = True
            job["held"] = bool(job.get("held") or (job.get("lead") and by == "person"))
            if job["state"] != "running":
                self._set(job, "cancelled")
            else:
                self._save(job, touch=False)  # so that a restart just now doesn't forget it

    def put_away(self, job_id: str, away: bool):
        with self._lock:
            job = self._need(job_id, *RESTING)
            job["away"] = away
            self._save(job, touch=False)

    def file(self, job_id: str, name: str) -> Path | None:
        if job_id not in self._jobs:
            return None
        outbox = (self._dir / job_id / "files").resolve()
        try:
            path = (outbox / name).resolve()
            return path if path.is_relative_to(outbox) and path.is_file() else None
        except (OSError, ValueError):
            return None

    # ---- checks

    @staticmethod
    def _clean(text: str) -> str:
        text = text.strip().replace("\0", "").encode("utf-8", "replace").decode("utf-8")  # JSON may bring half an emoji
        if not text:
            raise JobError("Write a message first.")
        if len(text) > MAX_TEXT:
            raise JobError(f"That message is too long (over {MAX_TEXT:,} characters).")
        return text

    def _projects(self) -> dict:
        return {p.name: p for p in list_projects(self._settings.root)}

    def _check_choice(self, project, agent, required=False):
        if (project or required) and project not in self._projects():
            raise JobError("That project folder does not exist.")
        if (agent or required) and agent not in agents.AGENTS:
            raise JobError("That agent is not available.")

    def _need(self, job_id: str, *states: str) -> dict:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError(job_id)
        if states and job["state"] not in states:
            raise JobError(f"This job is {job['state'].replace('_', ' ')}, so that isn't possible right now.")
        return job

    # ---- storage

    def _outbox(self, job: dict) -> Path:
        return self._dir / job["id"] / "files"

    def _inbox(self, job: dict) -> Path:
        return self._dir / job["id"] / "inbox"

    def _take_uploads(self, job, attachments):
        inbox = self._inbox(job)
        files = self.uploads.take(list(attachments), inbox)
        if files and self.interactive_codex:
            from .exchange import stamp
            # Bind it to this message. A later upload can reuse the same name.
            for item in files:
                try:
                    item["_upload_version"] = stamp(inbox / item["name"])[0]
                except OSError:
                    item["_upload_version"] = "unavailable"
        return files

    def _files(self, job_id: str) -> list[dict]:
        outbox = self._dir / job_id / "files"
        found = [p for p in sorted(outbox.rglob("*")) if p.is_file()][:200]
        listed = []
        for p in found:
            try:
                listed.append({"name": p.relative_to(outbox).as_posix(), "size": p.stat().st_size, "time": p.stat().st_mtime})
            except OSError:
                continue  # the agent removed it just now
        return listed

    def _save(self, job: dict, touch: bool = True):
        if touch:
            job["updated"] = time.time()
        try:
            self._write(job)
        except OSError:  # another program has the file open just now. That must not stop the job.
            if job["id"] not in self._unsaved:
                self._unsaved.add(job["id"])
                self._thread(self._save_later, job)

    def _write(self, job: dict):
        path = self._dir / job["id"] / "job.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(json.dumps(job, ensure_ascii=False, indent=1).encode("utf-8", "replace"))
        os.replace(tmp, path)

    def _save_later(self, job: dict):
        tries = 0
        while not self._stopping.wait(min(0.2 * 2 ** tries, 30)):
            with self._lock:
                try:
                    self._write(job)
                    self._unsaved.discard(job["id"])
                    return
                except OSError as exc:
                    tries += 1
                    if tries == 6:
                        print(f"Still can't save job {job['id']}: {exc}", file=sys.stderr)

    def _set(self, job: dict, state: str, error: str | None = None):
        if state in ("running","failed","cancelled") and (original := job.pop("_switch_from", None)):
            if state != "running" and not job["turns"][-1].get("started"):
                job.update(original, generation=job.get("generation",0)+1)
                job.setdefault("picked", {})["agent"] = original["agent"]
        # the end of a round is news for the lead, not for the person
        job.update(state=state, error=error, seen=bool(job.get("lead")) or state not in ("done", "failed", "needs_choice"))
        self._save(job)
        if self._tell and not job["seen"]:
            self._thread(self._announce, job, job["updated"])

    def _announce(self, job: dict, came_to_rest: float):
        # If the job is on screen, its page is about to show the result. Wait and see: the phone may just have been locked.
        if time.time() - self._looked.get(job["id"], 0) < WATCHED:
            time.sleep(min(WATCHED / 2, self._poll * 5))
        with self._lock:
            if self._stopping.is_set() or job["updated"] != came_to_rest or job["seen"]:
                return
            news, unread = copy.deepcopy(job), self.unread()
        self._tell(news, unread)

    @staticmethod
    def _thread(target, *args):
        threading.Thread(target=target, args=args, daemon=True).start()

    # ---- running

    def _begin(self, job: dict):
        """Gets a job its project, agent and, for a copy of a Kimi session, that copy. Then it can queue."""
        if job.get("guess"):  # it asked which project and never got an answer, so its guess doesn't count
            picked = job.get("picked", {})
            job.update(project=picked.get("project"), agent=picked.get("agent"), guess=False)
        copying = job.get("copy_of") and job["agent"] == "kimi" and not job["session_id"]
        if job["project"] and job["agent"] and not copying:
            return self._queue(job)
        job["cancel"] = False
        self._set(job, "routing")
        self._thread(self._copy_first if copying else self._choose_route, job)

    def _copy_first(self, job: dict):
        made, error = None, None
        try:
            made = self._copy_session(job["copy_of"], Path(job["cwd"]))
        except Exception as exc:
            error = f"Could not copy the session: {exc}"
        with self._lock:
            if job["state"] != "routing" or self._stopping.is_set():
                return
            if error:
                return self._set(job, "failed", error)
            job["session_id"] = made
            self._queue(job)

    def _choose_route(self, job: dict):
        chosen, error = None, None
        try:
            names = ", ".join(a["name"] for a in job.get("attachments", []))
            text = job["text"] + (f"\n\n(Attached files: {names})" if names else "")
            chosen = self._route(text, list(self._projects().values()))
        except router.RoutingError as exc:
            error = str(exc)
        except Exception as exc:  # never lose the message because routing broke
            error = f"Could not choose a project: {exc}"
        with self._lock:
            if job["state"] != "routing" or self._stopping.is_set():
                return
            picked_project = job["project"]
            if chosen:
                job.update(project=picked_project or chosen.project, agent=job["agent"] or chosen.agent,
                           prompt=chosen.prompt, title=chosen.title, reason=chosen.reason)
            if chosen and (chosen.sure or picked_project):
                self._queue(job)
            else:
                job["guess"] = True
                self._set(job, "needs_choice", error)

    def _queue(self, job: dict, reply: str | None = None, attached: list[dict] | None = None, retry: bool = False,
               following: str | None = None, by: str = "person", review: bool = False, pictures=(), reply_tickets=(), batch=None):
        job.update(cancel=False, redirect=False, away=False)
        if not job["turns"]:
            pictures = job.pop("pictures", pictures)
            reply_tickets = job.pop("reply_tickets", reply_tickets)
        if job.get("lead"):
            job["approved"] = None
            by = by if job["turns"] else "lead"
        job["turns"].append({"agent": job["agent"], "text": reply or job["text"], "reply": reply is not None, "retry": retry, "answer": "", "said": "",
                             "attachments": job.get("attachments", []) if reply is None else attached or [],
                             **({"pictures":pictures} if pictures else {}),
                             **({"reply_tickets":reply_tickets} if reply_tickets else {}),
                             "activity": [], "denied": 0, "started": None, "ended": None, "outcome": None,
                             **({"by": by, "review": review, "changes": None} if job.get("lead") else {})})
        if batch:
            job["turns"][-1]["_pending_inputs"] = batch
        # A project conflict can prevent validation altogether. Keep the
        # last invalid input actionable with a new id until it is rechecked.
        turns = job["turns"]
        if len(turns) > 1 and (previous := turns[-2].get("invalid_input")) and not turns[-2].get("started"):
            turns[-1]["invalid_input"] = dict(previous, id=secrets.token_hex(16))
        self._set(job, "queued")
        self._pump(following)

    @staticmethod
    def _combine(messages):
        return dict(text="\n\n".join(w["text"] for w in messages),
                    attachments=[a for w in messages for a in w["attachments"]],
                    pictures=[pic for w in messages for pic in w.get("pictures", ())],
                    reply_tickets=[key for w in messages for key in w.get("reply_tickets", ())])

    def _send_waiting(self, job: dict, following: str | None = None):
        first = job["waiting"][0]
        same = [w for w in job["waiting"] if not job.get("lead") or w.get("by") == first.get("by")]
        waiting = same if same == job["waiting"] else job["waiting"][:next(i for i, w in enumerate(job["waiting"]) if w not in same)]
        job["waiting"] = job["waiting"][len(waiting):]  # words of someone else go separately, after these
        text, attached = "\n\n".join(w["text"] for w in waiting), [a for w in waiting for a in w["attachments"]]
        pictures = [picture for w in waiting for picture in w.get("pictures", [])]
        tickets = [w["ticket"] for w in waiting if w.get("ticket")]
        if job["turns"]:
            # Preserve each original input only while a multi-message upload
            # has not started. Withdrawing one must leave other edits intact.
            batch = None
            if (attached or pictures) and len(waiting)>1 and not job.get("lead"):
                batch = [dict(text=w["text"], attachments=w["attachments"], pictures=w.get("pictures", []),
                              reply_tickets=[w["ticket"]] if w.get("ticket") else []) for w in waiting]
            self._queue(job, text, attached, following=following, by=first.get("by", "person"),
                        pictures=pictures, reply_tickets=tickets, batch=batch,
                        review=any(w.get("review") for w in waiting))
        else:  # stopped before it ever began, so this belongs to the first message
            job["text"] = job["prompt"] = f"{job['text']}\n\n{text}"
            job["attachments"] = job.get("attachments", []) + attached
            if pictures:
                job.setdefault("pictures", []).extend(pictures)
            if tickets:
                job.setdefault("reply_tickets", []).extend(tickets)
            self._begin(job)

    def _pump(self, following: str | None = None):
        """Starts what can start. `following` is a job that just ended a step and has more to do: it keeps its place."""
        with self._lock:
            if self._stopping.is_set():
                return
            for job in sorted(self._jobs.values(), key=lambda j: (j["id"] != following, j["updated"])):
                if job["state"] == "queued" and self._room_for(job):
                    self._launch(job)

    def _room_for(self, job: dict) -> bool:
        # A lead that is a job here waits for its worker, so it must not be in its worker's way: they share the folder and one place
        above = (job.get("lead") or {}).get("job")
        running = [j for j in self._jobs.values() if j["state"] == "running"]
        guest = any(j["id"] == above for j in running)
        # nor may any other lead that is only waiting for its own worker, or two leads in each other's folder wait for ever
        waiting = {above} | {(j.get("lead") or {}).get("job") for j in self._jobs.values() if j["state"] in ("queued", "running")}
        if any(j["project"] == job["project"] and not (job.get("lead") and j["id"] in waiting) for j in running):
            return False
        return guest or sum((j.get("lead") or {}).get("job") not in {r["id"] for r in running} for j in running) < self._settings.max_parallel

    def _log(self, job: dict, suffix: str) -> Path:
        return self._dir / job["id"] / f"turn-{len(job['turns'])}.{suffix}"

    def _launch(self, job: dict):
        if not job.get("lead"):
            return self._begin_step(job)
        job["turns"][-1]["started"] = time.time()
        job.update(pid=None, pid_started=None)
        self._set(job, "running")
        self._thread(self._look_then_begin, job, job["turns"][-1])

    def _find_started(self, job: dict) -> bool:
        """The agent may be at work although job.json, open elsewhere just then, never got its number."""
        try:
            job["pid"], job["pid_started"] = json.loads(self._log(job, "pid").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        return True

    # ---- directed jobs: what did the worker change?

    def _look(self, job: dict) -> str | None:
        if job.get("untracked"):
            return None
        try:
            return self._tracker(job).take()
        except Exception as exc:  # the work matters more than the list of changes
            job["untracked"] = str(exc) if isinstance(exc, CantTrack) else f"Changes could not be recorded: {exc}"
            return None

    def _tracker(self, job: dict) -> Tracker:
        return Tracker(self._dir / job["id"] / "store", Path(job["cwd"]))

    def _look_then_begin(self, job: dict, turn: dict):
        before = self._look(job)
        with self._lock:
            if self._stopping.is_set() or job["state"] != "running" or job["turns"][-1] is not turn:
                return
            if job["cancel"]:
                turn.update(started=None, outcome="cancelled")  # the worker never got this message, so it stays to be given
                self._set(job, "cancelled")
            else:
                turn["before"], job["first"] = before, job.get("first") or before
                self._begin_step(job)
            if job["state"] != "running":
                self._pump()

    def _note_changes(self, job: dict, turn: dict):
        after = self._look(job) if turn.get("before") else None
        if not after:
            return
        try:
            for base, round in ((job["first"], None), (turn["before"], len(job["turns"]))):
                found = self._tracker(job).compare(base, after)
                self._changes_file(job["id"], round).write_bytes(json.dumps(found, ensure_ascii=False).encode("utf-8", "replace"))
            with self._lock:
                turn.update(changes=[{k: v for k, v in c.items() if k != "patch"} for c in found[:300]], changed=len(found))
        except Exception as exc:
            job["untracked"] = str(exc) if isinstance(exc, CantTrack) else f"Changes could not be recorded: {exc}"

    # ---- one step of an agent

    @staticmethod
    def _input_parts(job):
        """Select text and pictures together. Preserve original turn numbers for withdrawal."""
        lead = (job.get("lead") or {}).get("agent")
        entries = [(n, t) for n, t in enumerate(job["turns"], 1) if not t.get("withdrawn")]
        given = [(n, t) for n, t in entries if n < len(job["turns"])
                 and t.get("started") and not Jobs._lost_turn(t, lead)]
        if not job.get("session_id") and (job.get("copy_of") or not any(
                t.get("answer") or t.get("said") for _, t in given)):
            given = []  # nothing it was told has survived
        last = given[-1][0] if given else 0
        return [t for _, t in entries], [t for _, t in given], [(n, t) for n, t in entries if n > last]

    @staticmethod
    def _unsent_media(job):
        if job.get("lead"):
            return [(len(job["turns"]), job["turns"][-1])]
        inputs = []
        for n,t in Jobs._input_parts(job)[2]:
            if parts := t.get("_pending_inputs"):
                inputs.extend((n,dict(part,_part=i)) for i,part in enumerate(parts))
            else:
                inputs.append((n,t))
        return inputs

    def _begin_step(self, job: dict):
        inbox = self._inbox(job)
        copy_of = None if job["session_id"] else job.get("copy_of")
        prompt = self._prompt(job, inbox, copy_of)
        try:
            cwd = Path(job["cwd"]) if job.get("cwd") else self._projects()[job["project"]].path
            command = self._build(job["agent"], cwd=cwd, outbox=self._outbox(job), prompt=prompt, session_id=job["session_id"],
                                  inbox=inbox if inbox.exists() else None, copy_of=copy_of)
            if "--model" in command.args[:-1]:
                job["turns"][-1]["requested_model"] = command.args[command.args.index("--model")+1]
            if getattr(command,"control",None) or job["turns"][-1].get("invalid_input"):
                if getattr(command,"control",None):
                    job["turns"][-1]["control"]=command.control
                from .live_worker import InvalidAttachment, prepared_input
                try:
                    job["turns"][-1].pop("invalid_input", None)
                    prepared = prepared_input(command.stdin, cwd, inbox, self._unsent_media(job))
                    if getattr(command,"control",None):
                        command.stdin = prepared
                except InvalidAttachment as error:
                    source = job["turns"][error.number - 1]
                    if self._can_withdraw_input(job, error.number - 1):
                        job["turns"][-1]["invalid_input"] = dict(
                            turn=error.number, name=error.name, id=secrets.token_hex(16))
                        if batch := source.get("_pending_inputs"):
                            part = batch[error.part]
                            names = [a["name"] for a in part["attachments"]] + [Path(p).name for p,_ in part["pictures"]]
                            job["turns"][-1]["invalid_input"].update(
                                part=error.part,count=len(batch),text=part["text"],names=names)
                    elif not job.get("lead"):
                        # Never offer to withdraw a launched turn or the original request.
                        job["turns"][-1]["recover_text"] = "\n\n".join(
                            t["text"] for _,t in self._unsent_media(job) if not t.get("retry"))
                        raise ValueError(f"{error}请恢复原文件后再试，或复制文字并新建任务，重新选择附件。") from error
                    raise
            self._log(job, "in").write_bytes(command.stdin.encode("utf-8", "replace"))
            with open(self._log(job, "in"), "rb") as fin, open(self._log(job, "out"), "wb") as out, \
                    open(self._log(job, "err"), "wb") as err:
                launched = time.time()  # a fast worker can write a rollout before Popen returns
                proc = subprocess.Popen(command.args, cwd=cwd, stdin=fin, stdout=out, stderr=err,
                                        env={**agents.child_env(), "WORKBENCH_JOB": job["id"], "WORKBENCH_AGENT": job["agent"]},
                                        creationflags=agents.NO_WINDOW)
        except (OSError, KeyError, ValueError) as exc:
            job["turns"][-1]["outcome"] = "failed"
            self._set(job, "failed", f"Could not start {job['agent']}: {exc}")
            return
        try:
            born = psutil.Process(proc.pid).create_time()
        except psutil.Error:
            born = time.time()
        if job.get("lead"):
            try:
                self._log(job, "pid").write_text(json.dumps([proc.pid, born]), encoding="utf-8")
            except OSError:
                pass  # job.json has it too
        if not job.get("lead"):
            selected = self._unsent_media(job)
            tickets = [key for _,t in selected for key in t.get("reply_tickets", ())]
            if tickets:
                job["turns"][-1]["reply_tickets"] = list(dict.fromkeys(tickets))
            for n,_ in selected:
                job["turns"][n-1].pop("_pending_inputs", None)
        job["turns"][-1]["started"] = launched
        job.update(pid=proc.pid, pid_started=born)
        self._set(job, "running")
        self._thread(self._watch, job, proc)

    @staticmethod
    def _lost_turn(turn,lead):
        return lead and turn.get("outcome")=="failed" and not turn.get("activity") and not turn.get("answer")

    def _prompt(self, job: dict, inbox: Path, copy_of: str | None) -> str:
        words = self._words(job, inbox, copy_of)
        if self.interactive_codex and job["agent"] == "gemini" and not job.get("lead"):
            words += agents.PERMISSION_NOTE
        return words

    def _words(self, job: dict, inbox: Path, copy_of: str | None) -> str:
        turns, given, selected = self._input_parts(job)
        fresh = [t for _, t in selected]
        outbox = self._outbox(job)
        lead = (job.get("lead") or {}).get("agent")
        words = "\n\n".join(agents.directed_words(t, lead) if lead else t["text"] for t in fresh if not t.get("retry"))
        attached = [inbox / a["name"] for t in fresh for a in t.get("attachments", [])]
        if lead and not given:
            return agents.directed_prompt(words, lead, outbox, attached, copied=bool(job.get("copy_of")))
        if lead and job["session_id"] and words:
            return words + agents.attached_files(attached)
        if job.get("copy_of") and not given:
            return agents.copy_prompt(words, outbox, attached)
        interactive=self.interactive_codex and job["agent"]=="codex"
        if not given:
            return agents.full_prompt(job["prompt"], words, outbox, attached,interactive=interactive)
        if job["session_id"]:
            return agents.reply_prompt(words, outbox, attached) if words else agents.retry_prompt(job.get("stopped_by"), outbox)
        # Another agent takes over, or the session was never recorded. Tell the whole story.
        source = f"It began as a copy of a session called \"{job['source']}\", which you can't see. " if job.get("source") else ""
        task = (f"{job['prompt']}\n\nAnother session already worked on this. {source}What was said so far:\n\n"
                f"{agents.history(given)}\n\nCheck what is already done, including the files in {outbox}, and carry on from there.")
        everything = [inbox / a["name"] for t in turns for a in t.get("attachments", [])]
        if lead:
            return agents.directed_prompt(f"{task}\n\n{words}".rstrip(), lead, outbox, everything)
        return agents.full_prompt(task, job["text"] + (f"\n\nAnd now:\n{words}" if words else ""), outbox, everything,interactive=interactive)

    @staticmethod
    def _alive(job: dict, proc) -> bool:
        if proc:
            return proc.poll() is None
        try:
            found = psutil.Process(job["pid"])
            return abs(found.create_time() - job["pid_started"]) <= 1 and found.is_running()
        except psutil.Error:
            return False

    def _watch(self, job: dict, proc):
        turn = job["turns"][-1]
        try:
            self._follow(job, proc)
        except Exception:  # never leave a job "Working" with nobody watching: it would block its folder for good
            traceback.print_exc()
            with self._lock:
                if job["state"] == "running" and job["turns"][-1] is turn:
                    if job["pid"]:
                        kill_tree(job["pid"], job["pid_started"])
                    turn.update(ended=time.time(), outcome="failed")
                    job.update(pid=None, pid_started=None, stopped_by=None)
                    self._set(job, "failed", "Workbench lost track of this job and stopped it. Try again carries on from there.")
                self._pump()

    def _follow(self, job: dict, proc):
        reader, turn, log = agents.Reader(job["agent"]), job["turns"][-1], self._log(job, "out")
        offset, rest, stopped = 0, b"", None
        told = self._open_requests(job) if turn.get("asked") else set()  # announced before a restart
        while True:
            alive = self._alive(job, proc)
            with open(log, "rb") as f:
                f.seek(offset)
                chunk = f.read()
            offset += len(chunk)
            *lines, rest = (rest + chunk).split(b"\n")
            if not alive:
                lines.append(rest)
            for line in lines:
                reader.feed(line.decode("utf-8", "replace"))
            seen = reader.progress
            if not alive and job.get("lead"):
                self._note_changes(job, turn)
            with self._lock:
                if self._stopping.is_set():
                    return
                if chunk:
                    turn.update(answer=seen.answer, said=seen.said, activity=seen.activity[-KEEP_ACTIVITY:], denied=seen.denied)
                    if seen.last_notice:
                        turn["has_questions"]=seen.has_questions
                        turn["notices"]={"last_notice":dict(seen.last_notice,id=str(len(job["turns"]))+":"+seen.last_notice["id"]),
                                         "notice_count":seen.notice_count}
                    if seen.session_id != job.get("copy_of"):  # the original is never continued, whatever a copy reports
                        job["session_id"] = seen.session_id or job["session_id"]
                    self._save(job)
                if not alive:
                    self._finish(job, turn, seen, stopped, proc.returncode if proc else None)
                    return
                if not stopped:
                    told = self._note_asking(job, turn, told)
                if not stopped and job["cancel"]:
                    stopped = "cancelled"
                elif not stopped and job.get("redirect"):
                    stopped = "redirected"
                elif not stopped and self._worked(turn) > self._settings.job_timeout:
                    stopped = "timeout"
            if stopped:
                kill_tree(job["pid"], job["pid_started"])
            self._stopping.wait(self._poll)

    # ---- a permission request in the middle of a step

    @staticmethod
    def _worked(turn: dict) -> float:
        """Seconds since the start, without the time it stood waiting for the person."""
        now = time.time()
        return now - turn["started"] - turn.get("waited", 0) - (now - turn["asked"] if turn.get("asked") else 0)

    def _open_requests(self, job: dict) -> set:
        if job["agent"] != "gemini" or not job["turns"][-1].get("control") or not job.get("session_id"):
            return set()
        from . import live_worker
        return {p["id"] for p in live_worker.pending_questions(live_worker.mailbox(self._dir, job), job["session_id"])
                if any(q.get("kind") == "permission" for q in p["questions"])}

    def _note_asking(self, job: dict, turn: dict, told: set) -> set:
        asking = self._open_requests(job)
        if asking and not turn.get("asked"):
            turn["asked"] = time.time()
            self._save(job)
        elif not asking and turn.get("asked"):
            turn["waited"] = turn.get("waited", 0) + time.time() - turn.pop("asked")
            self._save(job)
        for key in asking - told if self._tell else ():
            self._thread(self._announce_request, job, turn, key)
        return told | asking

    def _announce_request(self, job: dict, turn: dict, key: str):
        with self._lock:
            if (self._stopping.is_set() or job["state"] != "running" or job["cancel"] or job["turns"][-1] is not turn
                    or key not in self._open_requests(job)):
                return
            news, unread = dict(copy.deepcopy(job), asking=True), self.unread() + 1
        self._tell(news, unread)

    def _finish(self, job: dict, turn: dict, seen: agents.Progress, stopped: str | None, code: int | None):
        turn.pop("asked", None)
        turn["ended"] = time.time()
        job["pid"] = job["pid_started"] = None
        error = None
        if stopped and seen.finished and not seen.error:
            stopped = None  # it got there first
        if stopped:
            outcome = "failed" if stopped == "timeout" else stopped
            error = "Stopped because it ran too long." if stopped == "timeout" else None
        elif not seen.error and (seen.finished or (code == 0 and seen.answer)):
            outcome = "done"
        else:
            tail = self._log(job, "err").read_text(encoding="utf-8", errors="replace").strip()[-600:]
            outcome, error = "failed", seen.error or tail or f"{job['agent']} stopped before it finished."
        turn["outcome"], job["stopped_by"] = outcome, error
        if outcome == "cancelled":
            for worker in [j for j in self._jobs.values() if (j.get("lead") or {}).get("job") == job["id"]]:
                if worker["state"] in ("routing", "queued", "running"):
                    self.cancel(worker["id"])
        if job.get("waiting") and outcome in ("done", "redirected") and not job["cancel"]:
            self._send_waiting(job, following=job["id"])
        else:
            self._set(job, "cancelled" if outcome == "redirected" else outcome, error)
            self._pump()
