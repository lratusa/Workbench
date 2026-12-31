"""Who may use the pages. Shared by Workbench itself and the door in front of teach_me."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .auth import SESSION_SECONDS, Auth, Locked
from .config import Settings

COOKIE = "workbench"
LOCAL = ("127.0.0.1", "localhost")


def through_tailscale(request: Request) -> bool:
    return (request.url.hostname or "").lower() not in LOCAL or "x-forwarded-for" in request.headers


def https_address(request: Request, settings: Settings) -> str | None:
    """Where the browser should be instead, or None if it is already there. Only https pages get Face ID and sharing."""
    if not through_tailscale(request) or not settings.site:
        return None
    if request.headers.get("x-forwarded-proto") == "https" and request.url.hostname == settings.site:
        return None
    return str(request.url.replace(scheme="https", netloc=settings.site))


def refusal(request: Request, settings: Settings) -> str | None:
    host = (request.url.hostname or "").lower()
    if host not in LOCAL and host not in settings.hostnames:
        return "Unknown address"
    if through_tailscale(request) and (
            not settings.site or not settings.owner_login or
            request.headers.get("tailscale-user-login", "").lower() != settings.owner_login.lower()):
        return "This page belongs to another Tailscale account"
    origin = request.headers.get("origin")
    scheme = "https" if through_tailscale(request) else "http"
    if request.method not in ("GET", "HEAD") and origin is not None:
        # Browsers omit the default port in Origin even when a proxy preserves it in Host.
        default = ":443" if scheme == "https" else ":80"
        expected = scheme + "://" + request.headers.get("host", "").lower()
        if origin.lower().removesuffix(default) != expected.removesuffix(default):
            return "Request came from another site"
    return None


def signed_in(request: Request, auth: Auth) -> bool:
    return auth.check(request.cookies.get(COOKIE))


def sign_in(request: Request, auth: Auth, passcode: str) -> JSONResponse:
    # tailscale serve appends the real address last, so earlier entries can't be used to dodge the lock
    device = request.headers.get("x-forwarded-for", "local").split(",")[-1].strip()
    try:
        token = auth.login(passcode.strip(), device)
    except Locked:
        raise HTTPException(429, "Too many tries. Wait 15 minutes.") from None
    if not token:
        raise HTTPException(401, "That passcode is not right.")
    return with_session(request, token)


def with_session(request: Request, token: str) -> JSONResponse:
    response = JSONResponse({"ok": True})
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict", secure=through_tailscale(request))
    return response
