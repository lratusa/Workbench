"""One local server for the phone UI, desktop control and code reader."""
from pathlib import Path
import time

from native_bridge import Registry
from project_access import DesktopSessions, NO_FORK

from .app import create_app
from .auth import Auth
from .catalog import is_project
from .errors import JobError
from .jobs import Jobs
from .live_worker import mobile_command
from .push import Push
from .sessions import Sessions
from .teach import TeachMe


class LocalSessions(Sessions):
    """Keep both index and direct lookup inside the configured project tree."""
    def __init__(self, settings):
        super().__init__()
        self.root = settings.root.resolve()
        self.enabled = settings.scan_desktop

    def _visible(self, row):
        try:
            folder = Path(row["path"]).resolve()
            project = self.root / folder.relative_to(self.root).parts[0]
            return is_project(project)
        except (KeyError, IndexError, TypeError, ValueError, RuntimeError, OSError):
            return False

    def list(self):
        return [r for r in super().list() if self._visible(r)] if self.enabled else []


class PhoneJobs(Jobs):
    interactive_codex = True

    def __init__(self, *args, desktop, **kwargs):
        self.desktop = desktop
        super().__init__(*args, **kwargs)

    def continue_session(self, session, text, attachments=(), ticket=None):
        raise JobError(NO_FORK)

    def _add(self, job, attachments, ticket):
        with self._lock:
            # A ticket replay must return its original receipt, even if the project is now busy.
            replay = ticket and any(ticket in row.get("tickets", []) and
                                     bool(row.get("lead")) == bool(job.get("lead"))
                                     for row in self._jobs.values())
            if not replay:
                self.desktop.check_launch(job)
            return super()._add(job, attachments, ticket)

    def _begin_step(self, job):
        # Routing, retries, follow-ups and queued starts may outlive the initial check.
        try:
            self.desktop.check_launch(job)
        except JobError as err:
            job["turns"][-1].update(outcome="failed", ended=time.time())
            self._set(job, "failed", "项目保护 · " + str(err))
            return
        super()._begin_step(job)


def build(settings, *, source=None, auth=None):
    settings.data_dir.mkdir(exist_ok=True, parents=True)
    auth = Auth(settings.data_dir) if auth is None else auth
    push = Push(settings.data_dir)
    sessions = LocalSessions(settings) if source is None else source
    native = Registry(settings.data_dir, settings.root) if settings.scan_desktop and settings.port == 18473 else None
    desktop = DesktopSessions(sessions, settings.root, native)
    jobs = PhoneJobs(settings, desktop=desktop, build=mobile_command, tell=push.tell)
    return create_app(settings, auth, jobs, desktop, TeachMe(settings, auth), push)
