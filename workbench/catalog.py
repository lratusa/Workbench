"""The folders a job may run in, with a line about each so the router can tell them apart."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

GENERAL = "(all projects)"
_HIDDEN = re.compile(r"^\.|^secrets$|backup|gitbak|^_wt_|^_venvs$", re.I)


@dataclass(frozen=True)
class Project:
    name: str
    path: Path
    about: str


def _about(folder: Path) -> str:
    for doc in ("CLAUDE.md", "README.md", "AGENTS.md"):
        try:
            with open(folder / doc, encoding="utf-8", errors="replace") as f:
                lines = [ln.strip(" #>*\t\r\n") for ln in f.read(3000).splitlines()]
        except OSError:
            continue
        return " | ".join([ln for ln in lines if len(ln) > 3][:3])[:220]
    return ""


def is_project(folder: Path) -> bool:
    return (not _HIDDEN.search(folder.name) and folder.is_dir()
            and not folder.is_symlink() and not folder.is_junction())


def list_projects(root: Path) -> list[Project]:
    found = [Project(GENERAL, root, "Work that spans projects, or finding a file when the project is unknown")]
    for folder in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if is_project(folder):
            found.append(Project(folder.name, folder, _about(folder)))
    return found
