"""The web page and its API. Listens on localhost; `tailscale serve` passes tailnet requests to it."""
from __future__ import annotations

import json
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from .access import COOKIE, https_address, refusal, sign_in, signed_in, with_session
from .auth import Auth
from .catalog import list_projects
from .config import Settings
from .errors import JobError
from .desk import add_desk
from .machine_status import MachineStatus
from .jobs import Jobs
from .link import add_routes, known_changes
from .passkeys import PasskeyError, Passkeys
from .previews import Previews, find_office
from .push import Push
from .teach import TeachError
from .uploads import TooBig

STATIC = Path(__file__).with_name("static")
VIEWABLE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".md", ".csv", ".log", ".json", ".mp4", ".mp3"}
# Windows has its own ideas about these, or none, and iOS picks the apps in its share sheet by type
for ending, kind in {".csv": "text/csv", ".zip": "application/zip", ".log": "text/plain", ".webp": "image/webp"}.items():
    mimetypes.add_type(kind, ending)
AS_TEXT = {".txt", ".md", ".csv", ".log", ".json"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; media-src 'self'; "
       "manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Answer(JSONResponse):
    """JSON from an agent can carry half an emoji, which can't be sent. One of those must not take the whole list down."""

    def render(self, content) -> bytes:
        return json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


class Login(BaseModel):
    passcode: str


class Passkey(BaseModel):
    credential: dict


class Message(BaseModel):
    text: str
    attachments: list[str] = []
    ticket: str | None = Field(None, max_length=64)


class NewJob(Message):
    project: str | None = None
    agent: str | None = None


class Choice(BaseModel):
    project: str
    agent: str


class Reply(Message):
    now: bool = False


class Again(BaseModel):
    agent: str | None = None


class Waiting(BaseModel):
    id: str


class Away(BaseModel):
    away: bool


class Subscription(BaseModel):
    subscription: dict


class Device(BaseModel):
    endpoint: str


class Lesson(BaseModel):
    project: str


def page_version() -> str:
    """Changes when the page's own files do, so that a page left open can reload itself."""
    return str(max(p.stat().st_mtime_ns for p in STATIC.iterdir()))


def create_app(settings: Settings, auth: Auth, jobs: Jobs, sessions, teach, push: Push | None = None,
               previews: Previews | None = None) -> FastAPI:
    push, previews = push or Push(settings.data_dir), previews or Previews(settings.data_dir, office=find_office())

    @asynccontextmanager
    async def lifespan(_):
        previews.clean()
        jobs.start()
        try:
            yield
        finally:
            jobs.stop()
            if getattr(teach, "web", None) is not None:
                await teach.web.state.hub.close()

    app = FastAPI(lifespan=lifespan, default_response_class=Answer, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.uploads, app.state.jobs = jobs.uploads, jobs
    passkeys = Passkeys(auth, settings.site)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        reason, better = refusal(request, settings), https_address(request, settings)
        if reason:
            response = JSONResponse({"detail": reason}, 403)
        elif better and request.url.path.startswith("/api/"):
            response = JSONResponse({"detail": f"Workbench has moved. Open https://{settings.site}/"}, 403)
        elif better:
            response = RedirectResponse(better)
        else:
            response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["X-Workbench"] = page_version()
        if request.url.path == "/api/pc":
            response.headers["X-Workbench-Questions"] = "1"
        response.headers["Cache-Control"] = "no-store" if request.url.path.startswith(("/api/", "/learn/")) else "no-cache"
        return response

    @app.exception_handler(TeachError)
    @app.exception_handler(JobError)
    @app.exception_handler(PasskeyError)
    async def explain(_, exc: Exception):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(KeyError)
    async def missing(_, __):
        return JSONResponse({"detail": "That job does not exist."}, 404)

    def need_passcode(request: Request, response: Response):
        if not signed_in(request, auth):
            raise HTTPException(401, "Enter the passcode.")
        response.headers["X-Unread"] = str(jobs.unread())

    locked = [Depends(need_passcode)]

    host_status = MachineStatus(settings.root)

    @app.get("/api/pc-status", dependencies=locked)
    def pc_status(full: bool=False):
        return host_status.read(full)

    @app.get("/api/instance")
    def instance():
        """The data folder this process serves; the control panel compares it before acting."""
        return {"data_dir": str(settings.data_dir.resolve())}

    @app.post("/api/login")
    def login(body: Login, request: Request):
        return sign_in(request, auth, body.passcode)

    @app.post("/api/login/passkey/options")
    def unlock_options():
        return passkeys.unlock_options()

    @app.post("/api/login/passkey")
    def unlock(body: Passkey, request: Request):
        try:
            return with_session(request, passkeys.unlock(body.credential))
        except PasskeyError:
            raise HTTPException(401, "That didn't work. Try again, or use the passcode.") from None

    @app.post("/api/passkeys/options", dependencies=locked)
    def setup_options():
        return passkeys.setup_options()

    @app.post("/api/passkeys", dependencies=locked)
    def add_passkey(body: Passkey):
        passkeys.add(body.credential)
        return {"ok": True}

    @app.post("/api/logout", dependencies=locked)
    def logout(request: Request):
        auth.logout(request.cookies[COOKIE])
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    @app.get("/api/projects", dependencies=locked)
    def projects():
        return [{"name": p.name, "about": p.about} for p in list_projects(settings.root)]

    @app.get("/api/sessions", dependencies=locked)
    def live_sessions():
        return sessions.list()

    def open_session(session_id: str) -> dict:
        session = sessions.one(session_id)
        if not session:
            raise HTTPException(404, "That session is no longer open on the PC.")
        return session

    @app.get("/api/sessions/{session_id}", dependencies=locked)
    def one_session(session_id: str):
        return open_session(session_id)

    @app.post("/api/sessions/{session_id}/continue", dependencies=locked)
    def continue_session(session_id: str, body: Message):
        return jobs.continue_session(open_session(session_id), body.text, body.attachments, body.ticket)

    @app.get("/api/push", dependencies=locked)
    def push_key():
        return {"key": push.key()}

    @app.post("/api/push", dependencies=locked)
    def push_on(body: Subscription):
        push.add(body.subscription)
        return {"ok": True}

    @app.post("/api/push/off", dependencies=locked)
    def push_off(body: Device):
        push.remove(body.endpoint)
        return {"ok": True}

    @app.post("/api/push/test", dependencies=locked)
    def push_test(body: Device):
        push.test(body.endpoint)
        return {"ok": True}

    @app.get("/api/teach", dependencies=locked)
    def lessons():
        return {**teach.state(), "port": settings.port}

    @app.post("/api/teach", dependencies=locked)
    def open_lesson(body: Lesson):
        return {"path": teach.open(body.project), "port": settings.port}

    @app.post("/api/uploads", dependencies=locked)
    async def upload(name: str, request: Request):
        try:
            return await jobs.uploads.save(name, request.stream())
        except TooBig:
            raise HTTPException(413, f"That file is too big (over {jobs.uploads.max_bytes // 1048576} MB).") from None
        except ClientDisconnect:
            raise HTTPException(400, "The upload was cut off.") from None

    @app.get("/api/jobs", dependencies=locked)
    def all_jobs(q: str = ""):
        return jobs.list(q[:200])

    @app.post("/api/jobs", dependencies=locked)
    def new_job(body: NewJob):
        return jobs.submit(body.text, body.project or None, body.agent or None, body.attachments, body.ticket)

    def shown(job_id: str) -> dict:
        job = jobs.open(job_id)
        if not job:
            raise KeyError(job_id)
        for f in job["files"]:
            f["view"] = previews.kind(f["name"])
        return job

    @app.get("/api/jobs/{job_id}", dependencies=locked)
    def one_job(job_id: str):
        return shown(job_id)

    @app.post("/api/jobs/{job_id}/choose", dependencies=locked)
    def choose(job_id: str, body: Choice):
        jobs.choose(job_id, body.project, body.agent)
        return shown(job_id)

    @app.post("/api/jobs/{job_id}/reply", dependencies=locked)
    def reply(job_id: str, body: Reply):
        jobs.reply(job_id, body.text, body.attachments, body.now, body.ticket)
        return shown(job_id)

    @app.post("/api/jobs/{job_id}/again", dependencies=locked)
    def again(job_id: str, body: Again):
        jobs.retry(job_id, body.agent or None)
        return shown(job_id)

    @app.post("/api/jobs/{job_id}/send", dependencies=locked)
    def send_waiting(job_id: str):
        jobs.send_waiting(job_id)
        return shown(job_id)

    @app.post("/api/jobs/{job_id}/withdraw", dependencies=locked)
    def withdraw(job_id: str, body: Waiting):
        return jobs.withdraw(job_id, body.id)

    @app.post("/api/jobs/{job_id}/away", dependencies=locked)
    def put_away(job_id: str, body: Away):
        jobs.put_away(job_id, body.away)
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/cancel", dependencies=locked)
    def cancel(job_id: str):
        jobs.cancel(job_id)
        return shown(job_id)

    def result(job_id: str, name: str) -> Path:
        path = jobs.file(job_id, name)
        if not path:
            raise HTTPException(404, "That file does not exist.")
        return path

    @app.get("/api/jobs/{job_id}/preview/{name:path}", dependencies=locked)
    def preview(job_id: str, name: str, page: int = 0, thumb: bool = False):
        """How many pages a file has, or with `page` a picture of one, or with `thumb` a small picture of an image."""
        path = result(job_id, name)
        if not page and not thumb:
            return {"pages": previews.count(path)}
        picture = previews.thumb(path) if thumb else previews.page(path, page)
        if not picture:
            raise HTTPException(404, "There is no such page.")
        return FileResponse(picture, media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/files/{name:path}", dependencies=locked)
    def download(job_id: str, name: str, view: bool = False):
        path = result(job_id, name)
        kind = path.suffix.lower()
        # HTML and SVG could run scripts with this page's powers, so they only ever download
        inline = view and kind in VIEWABLE
        media = "text/plain; charset=utf-8" if inline and kind in AS_TEXT else mimetypes.guess_type(path.name)[0]
        return FileResponse(path, filename=path.name, media_type=media or "application/octet-stream",
                            content_disposition_type="inline" if inline else "attachment")

    @app.get("/api/jobs/{job_id}/changes", dependencies=locked)
    def changes(job_id: str, round: int | None = None):
        return known_changes(jobs, job_id, round)

    add_routes(app, settings, jobs, open_session, sessions)
    add_desk(app, settings, jobs, sessions, locked)
    if getattr(teach, "web", None) is not None:
        app.mount("/learn", teach.web)
    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
