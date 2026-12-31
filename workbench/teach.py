"""Serve the code reader in process, under the same origin and owner session."""
from pathlib import Path
import re

from fastapi.responses import JSONResponse, RedirectResponse

from teach_me import config as lesson_config
from teach_me.server import create_app

from .access import signed_in, through_tailscale
from .catalog import is_project


class TeachError(Exception):
    pass


class TeachMe:
    def __init__(self, settings, auth):
        self.auth = auth
        self.root = settings.root.resolve()
        data = settings.data_dir / "learning"
        data.mkdir(exist_ok=True, parents=True)
        cfg = lesson_config.load(data / "config.json")
        cfg.port = settings.port
        cfg.prefix = "/learn"
        home = Path.home() if settings.scan_desktop else data / "no-discovery"
        self.web = create_app(cfg, data, home, gateway=self)
        self.store = self.web.state.store

    def guard(self, request):
        # The owner check on the parent application precedes this check.
        path = request.url.path
        if path.startswith("/learn/mcp/"):
            if (through_tailscale(request) or request.headers.get("origin") is not None
                    or request.method != "POST" or not re.fullmatch(r"/learn/mcp/[A-Za-z0-9_-]{32}", path)):
                return JSONResponse({"detail": "Local tool only"}, 403)
            # The child handler also requires an active, random per-turn capability.
            return None
        if not signed_in(request, self.auth):
            if request.method == "GET" and (path == "/learn/" or path.startswith("/learn/r/")):
                return RedirectResponse("/#/learn")
            return JSONResponse({"detail":"请先登录工作台。"}, 401)
        return None

    def allows(self, path):
        try:
            folder = Path(path)
            return (folder.is_absolute() and folder.parent == self.root and is_project(folder)
                    and folder.name == folder.name.rstrip(" .")
                    and folder.resolve(strict=True) == folder)
        except (OSError, RuntimeError, TypeError, ValueError):
            return False

    def state(self):
        return {"running": True, "repos": [{"id": r["id"], "name": r["name"]}
                for r in self.store.repos() if self.allows(r["path"])]}

    def open(self, project):
        folder = self.root / project
        if folder.name != project or not self.allows(folder):
            raise TeachError("未找到这个项目，请刷新后重新选择。")
        return "/r/" + self.store.add_repo(str(folder))["id"]
