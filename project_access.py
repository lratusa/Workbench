"""Mobile controls for independent desktop CLI sessions. Never write to their transcripts."""
import math
from pathlib import Path
import re

from workbench.codex_live import THREAD_ID
from workbench.errors import JobError

NO_FORK = "手机端已关闭会话副本，避免两个窗口同时改动同一项目。"
AGENT = {"claude":"Claude","codex":"Codex","gemini":"Gemini","kimi":"Kimi"}


class DesktopSessions:
    """Keep desktop metadata readable without advertising the legacy fork API."""
    def __init__(self, source, root, native=None):
        self.native = native
        self.source = source
        self.root = Path(root).resolve()

    def __getattr__(self, attr):
        return getattr(self.source, attr)

    def project_key(self, path):
        # Use Workbench's top-level project boundary. A terminal in repo/src owns repo.
        if not path:
            return ""
        try:
            folder = Path(path)
            if not folder.is_absolute() or folder.drive.casefold() != self.root.drive.casefold():
                return ""
            parts = folder.resolve().relative_to(self.root).parts
            return parts[0] if parts else ""
        except (OSError, RuntimeError, ValueError, TypeError):
            return ""

    def protected(self, row):
        if row is None:
            return None
        return dict(row, can_copy=False, live_project=self.project_key(row.get("path")))

    def list(self):
        return [self.protected(r) for r in self.source.list()]

    def locate(self, sid, agent=None, fresh=False):
        row, log = self.source.locate(sid, agent, fresh=fresh)
        return self.protected(row), log

    def one(self, sid):
        return self.protected(self.source.one(sid))

    def _stopped_codex_log(self, job, row):
        """A killed phone worker can leave its last task_started visible for 30 minutes."""
        sid = job.get("session_id")
        if (job.get("agent") != "codex" or row.get("agent") != "codex"
                or not isinstance(sid, str) or not THREAD_ID.fullmatch(sid) or row.get("id") != sid
                or job.get("pid") is not None or job.get("pid_started") is not None or job.get("copy_of")
                or row.get("binding") != "thread" or row.get("status") != "working"
                or row.get("pid") is not None or row.get("started") is not None or row.get("stale")):
            return False

        try:
            cwd = Path(job.get("cwd") or self.root / job["project"])
            if not cwd.is_absolute() or Path(row["path"]).resolve() != cwd.resolve():
                return False
        except (OSError, RuntimeError, ValueError, TypeError):
            return False

        # A second interruption can occur before the next worker writes its
        # first event. Only cross consecutive stopped workers. A write in a
        # gap, another kind of worker, or uncertain timing is still a conflict.
        write = row.get("updated")
        if type(write) not in (int, float) or not 0 < write < math.inf:
            return False
        before = math.inf
        workers = (t for t in reversed(job.get("turns") or []) if t.get("started") is not None)
        for turn in workers:
            start, end = turn["started"], turn.get("ended")
            if (turn.get("agent") != "codex" or turn.get("outcome") not in ("redirected", "cancelled")
                    or not re.fullmatch(r"live-[0-9a-f]{32}\.sqlite", str(turn.get("control")))
                    or type(start) not in (int, float) or type(end) not in (int, float)
                    or not 0 < start <= end <= before or end == math.inf or write > end):
                return False
            if start <= write:
                previous = next(workers, None)
                if previous is None:
                    return True
                prior_end = previous.get("ended")
                return type(prior_end) in (int, float) and 0 < prior_end <= start
            before = start
        return False

    def check_launch(self, job):
        if job.get("copy_of") and not job.get("session_id"):
            raise JobError(NO_FORK)
        project = job.get("project")
        if not project:
            return
        # A supervised peer review is an existing PC collaboration, not a phone-launched CLI.
        if job.get("lead"):
            return
        try:
            rows = list(self.source.project_snapshot())
            if self.native is not None:
                rows.extend({"agent":r["agent"], "id":r["id"], "path":r["cwd"]} for r in self.native.list())
        except Exception as error:
            raise JobError("暂时无法核对电脑会话，未启动任务。请稍后重试。") from error
        target = project.casefold()
        for row in rows:
            if self.project_key(row.get("path")).casefold() != target:
                continue
            if self._stopped_codex_log(job, row):
                continue  # every other session in this project must still be checked
            agent = AGENT.get(row.get("agent"), "CLI")
            sid = row.get("id")
            label = f" #{sid[-6:]}" if sid else ""
            if row.get("agent") == "codex" and row.get("binding") == "thread":
                raise JobError(f"同一项目有未结束的 Codex 记录{label}。请核对电脑上的进度，确认后再重试。")
            raise JobError(f"同一项目已有电脑会话 {agent}{label}。为避免同时改文件，未启动新任务。请回到原会话，或先关闭它。")
