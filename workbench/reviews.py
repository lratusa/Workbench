"""Optional, local-only public review records for agent runs outside the Workbench link.

No raw logs, code, commands, paths or imports from the browser. Each document is an ordered
list of acknowledged questions and public answers. Rejected records stay out of the index.
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from .agents import AGENTS
from .cli_models import label
from .transcript import clean, entry

ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
LIMIT = 1024 * 1024


def _stamp(value):
    if type(value) in (int, float) and 0 <= value < 1e14 and math.isfinite(value):
        return value / 1000 if value >= 1e11 else value
    return 0


class Reviews:
    def __init__(self, settings):
        self.folder = settings.data_dir / "peer-reviews"
        self.root = settings.root

    def _safe_folder(self):
        return not self.folder.is_symlink() and not self.folder.is_junction() and self.folder.is_dir()

    def read(self, name):
        if not isinstance(name, str) or not ID.fullmatch(name):
            return None
        path = self.folder / (name + ".json")
        try:
            if not self._safe_folder() or path.is_symlink() or path.is_junction() or not path.is_file():
                return None
            info = path.stat()
            if info.st_size > LIMIT or info.st_nlink != 1:
                return None
            with path.open("rb") as f:
                raw = f.read(LIMIT + 1)
            if len(raw) > LIMIT:
                return None
            record = json.loads(raw.decode("utf-8-sig"))
            project, lead = record["project"], record["agent"]
            if (lead not in AGENTS or not isinstance(project, str) or project in ("..", ".") or clean(project) != project
                    or not re.fullmatch(r'[^/\\:"*?<>|\x00-\x1f]{1,255}', project)):
                return None
            title = clean(record["title"])[:160]
            rounds = record["rounds"]
            if not title or not isinstance(rounds, list) or not 1 <= len(rounds) <= 128:
                return None
            for row in rounds:
                if row["peer"] not in AGENTS or any(not isinstance(row.get(k), str) or not clean(row[k])
                                                    for k in ("question", "answer")):
                    return None
            peers = "、".join(dict.fromkeys(r["peer"].title() for r in rounds))
            summary = {"key": "archive-" + name, "type": "archive", "project": project,
                       "path": str(self.root / project), "agent": lead, "status": "archived", "title": title,
                       "updated": _stamp(rounds[-1].get("ended")) or info.st_mtime, "active": False,
                       "summary": f"{len(rounds)} 轮 · {peers} · " + clean(rounds[-1]["answer"])[:140],
                       "version": hashlib.sha256(raw).hexdigest()[:24], "can_send": False, "can_copy": False}
            return summary, record.get("session"), rounds
        except (KeyError, ValueError, RecursionError, OSError, TypeError, AttributeError, OverflowError):
            return None

    def index(self, *, session=None, agent=None):
        rows, skipped = [], 0
        try:
            if self._safe_folder():
                for path in self.folder.glob("*.json"):
                    doc = self.read(path.stem)
                    if not doc:
                        skipped += 1
                    elif (session is None or session == doc[1]) and (agent is None or agent == doc[0]["agent"]):
                        rows.append(doc[0])
        except OSError:
            skipped += 1
        return rows, skipped

    def detail(self, name, mode, turn):
        doc = self.read(name)
        if not doc:
            raise KeyError(name)
        summary, _, rounds = doc
        n = len(rounds) if turn is None else turn
        if type(n) is not int or not 1 <= n <= len(rounds):
            raise KeyError(name)
        row = rounds[n - 1]
        items = []
        if mode in ("all", "review"):
            for k, direction, moment in (("question", "out", "started"), ("answer", "in", "ended")):
                item = entry("review", row[k], id=f"{n}:{k}", direction=direction, peer=row["peer"],
                             time=_stamp(row.get(moment)) or None)
                if item:
                    if direction=="in":
                        item.update(label(row.get("model"),"requested"))
                    items.append(item)
        return {**summary, "items": items, "turn": n, "turns": len(rounds), "before": None, "related": []}
