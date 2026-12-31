"""The channel between two agents on this PC. One of them directs, the other works; no window, no clipboard.

The lead (Claude, in a terminal or in a job here) runs skills/directing-codex/link.py, which talks to these routes. They take a
key of their own that lies in data/link.json, where only programs of this Windows user can read it. The key is refused for
anything that came through Tailscale, and it opens nothing but these routes: only directed jobs can be reached with it.
"""
from __future__ import annotations

import hmac
import json
import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from .access import through_tailscale
from .config import Settings, write_private
from .jobs import Jobs


class Lead(BaseModel):
    agent: str = Field("claude", max_length=20)
    session: str | None = Field(None, max_length=100)
    job: str | None = Field(None, max_length=40)


class Brief(BaseModel):
    text: str
    title: str
    lead: Lead
    cwd: str | None = None
    agent: str = "codex"
    session: str | None = None  # an agent session open on this PC to copy
    ticket: str | None = Field(None, max_length=64)


class Word(BaseModel):
    text: str
    review: bool = False
    now: bool = False
    after_stop: bool = False
    ticket: str | None = Field(None, max_length=64)


class Verdict(BaseModel):
    text: str
    round: int


def link_key(settings: Settings) -> str:
    """The key, made once. The file also tells the command where Workbench listens."""
    path = settings.data_dir / "link.json"
    try:
        key = json.loads(path.read_text(encoding="utf-8"))["key"]
    except (OSError, ValueError, KeyError, TypeError):
        key = secrets.token_urlsafe(32)
    write_private(path, json.dumps({"url": f"http://127.0.0.1:{settings.port}", "key": key}))
    return key


def add_routes(app: FastAPI, settings: Settings, jobs: Jobs, open_session, sessions):
    key = link_key(settings)

    def need_key(request: Request):
        given = request.headers.get("authorization", "").removeprefix("Bearer ").encode()
        if through_tailscale(request) or not hmac.compare_digest(given, key.encode()):
            raise HTTPException(401, "Only the link command on this PC can do that.")

    lead_only = [Depends(need_key)]

    def directed(job_id: str) -> dict:
        job = jobs.get(job_id)
        if not job or not job.get("lead"):
            raise KeyError(job_id)
        return job

    @app.post("/api/link/jobs", dependencies=lead_only)
    def start(body: Brief):
        session = open_session(body.session) if body.session else None
        return jobs.direct(body.text, title=body.title, lead=body.lead.model_dump(), cwd=Path(body.cwd) if body.cwd else None,
                           agent=body.agent, session=session, ticket=body.ticket)

    @app.get("/api/link/jobs", dependencies=lead_only)
    def directed_jobs():
        return [row for row in jobs.list() if row["lead"]]

    @app.get("/api/link/jobs/{job_id}", dependencies=lead_only)
    def one(job_id: str):
        return directed(job_id)

    @app.post("/api/link/jobs/{job_id}/reply", dependencies=lead_only)
    def reply(job_id: str, body: Word):
        directed(job_id)
        jobs.reply(job_id, body.text, now=body.now, ticket=body.ticket, by="lead", review=body.review, after_stop=body.after_stop)
        return directed(job_id)

    @app.post("/api/link/jobs/{job_id}/approve", dependencies=lead_only)
    def approve(job_id: str, body: Verdict):
        directed(job_id)
        jobs.approve(job_id, body.text, body.round)
        return directed(job_id)

    @app.post("/api/link/jobs/{job_id}/cancel", dependencies=lead_only)
    def cancel(job_id: str):
        directed(job_id)
        jobs.cancel(job_id, by="lead")
        return directed(job_id)

    @app.get("/api/link/jobs/{job_id}/changes", dependencies=lead_only)
    def changes(job_id: str, round: int | None = None):
        directed(job_id)
        return known_changes(jobs, job_id, round)

    @app.get("/api/link/sessions", dependencies=lead_only)
    def open_sessions():
        return sessions.list()

    @app.get("/api/link/sessions/{session_id}", dependencies=lead_only)
    def one_session(session_id: str):
        return open_session(session_id)


def known_changes(jobs: Jobs, job_id: str, round: int | None) -> list[dict]:
    found = jobs.changes(job_id, round)
    if found is None:
        raise HTTPException(404, "No changes were recorded for that.")
    return found
