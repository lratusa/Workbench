"""找出正在（或最近）在某个 repo 里工作的 agent 会话。"""
import json
from dataclasses import dataclass
from pathlib import Path

from ..safety import norm, norm_inside

HEAD_LINES = 60


@dataclass(frozen=True)
class Session:
    source: str
    session_id: str
    path: Path
    cwd: str
    mtime: float


class Discoverer:
    def __init__(self, home, exclude):
        self.home, self._exclude = Path(home), norm(exclude)
        self._cwd: dict[Path, tuple[str, str]] = {}   # 文件 → (cwd, norm(cwd))

    def find(self, repo, since: float) -> list[Session]:
        out, target = [], norm(repo)
        for source, path in self._files():
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime < since:
                continue
            known = self._cwd.get(path) or self._read_cwd(path)
            if known and norm_inside(known[1], target) and not norm_inside(known[1], self._exclude):
                sid = path.stem if source == "claude" else path.stem[28:]  # rollout-<19 位时间>-<uuid>
                out.append(Session(source, sid, path, known[0], mtime))
        return sorted(out, key=lambda s: -s.mtime)

    def _files(self):
        yield from (("claude", p) for p in self.home.glob(".claude/projects/*/*.jsonl"))
        yield from (("codex", p) for p in self.home.glob(".codex/sessions/*/*/*/rollout-*.jsonl"))

    def _read_cwd(self, path: Path) -> tuple[str, str] | None:
        try:
            with path.open("rb") as f:
                for _, line in zip(range(HEAD_LINES), f):
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    payload = rec.get("payload")
                    cwd = rec.get("cwd") or (payload.get("cwd") if isinstance(payload, dict) else None)
                    if cwd:
                        self._cwd[path] = (cwd, norm(cwd))
                        return self._cwd[path]
        except OSError:
            pass
        return None
