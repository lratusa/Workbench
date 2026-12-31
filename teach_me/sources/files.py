"""文件变化监视：比较快照，不碰 git 索引。任何 agent 改了文件都能看到。"""
import difflib
import os
import subprocess
import time
from pathlib import Path

from ..events import Event
from ..safety import inside, is_sensitive

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".pytest_cache", ".dart_tool"}
MAX_TEXT_BYTES = 200_000
MAX_CACHE_BYTES = 100_000_000
MAX_WALK = 200_000
HOT = 4000     # 最近动过的文件每次都查
SLICE = 4000   # 其余的轮流查，大 repo 里几次扫描内轮完


class FileWatcher:
    def __init__(self, repo, exclude=None, warm_budget_s: float = 0.5):
        self.repo, self.warm_budget_s = Path(repo), warm_budget_s
        self._exclude_prefix = None   # 只算一次：resolve 要碰磁盘，不能每个文件都来
        if exclude is not None and inside(exclude, repo):
            self._exclude_prefix = Path(exclude).resolve().relative_to(self.repo.resolve()).as_posix() + "/"
        try:
            self.is_git = self._git_files() is not None
        except subprocess.TimeoutExpired:
            self.is_git = True
        self._turn = 0
        self._stat: dict[str, tuple] | None = None
        self._text: dict[str, str | None] = {}
        self._cached = 0
        self._cold: list[str] = []   # 还没读内容的文件，最新的在末尾

    def scan(self) -> list[Event]:
        try:
            names = self._list()
        except (subprocess.TimeoutExpired, OSError):
            return []   # 这次没列成，不能当成文件都没了
        now = self._check(names)
        if self._stat is None:
            self._stat = now
            self._cold = sorted(now, key=lambda r: now[r][0])
            self.warm(self.warm_budget_s)
            return []
        old, self._stat, out = self._stat, now, []
        for rel in sorted(old.keys() - now.keys()):
            out.append(self._event(rel, "删除", time.time_ns(), self._text.get(rel), ""))
            self._remember(rel, None)
        for rel, (mtime, size) in now.items():
            if old.get(rel) == (mtime, size):
                continue
            before, after = self._text.get(rel), self._read(rel, size)
            self._remember(rel, after)
            if rel not in old:
                out.append(self._event(rel, "新建", mtime, "", after))
            elif before is None or before != after:
                out.append(self._event(rel, "修改", mtime, before, after))
        self.warm(self.warm_budget_s)
        return out

    def warm(self, budget_s: float):
        """每次扫描只花一点时间预读内容。冷盘上 2 万个文件一次读完要 4 分钟。"""
        deadline = time.monotonic() + budget_s
        while self._cold and time.monotonic() < deadline and self._cached < MAX_CACHE_BYTES:
            rel = self._cold.pop()
            if rel in self._text or rel not in self._stat:
                continue
            text = self._read(rel, self._stat[rel][1])
            try:
                st = os.stat(self.repo / rel)
            except OSError:
                continue
            # 读的时候文件已经变了：不存，否则下次扫描会以为没变化
            if (st.st_mtime_ns, st.st_size) == self._stat[rel]:
                self._remember(rel, text)

    def _event(self, rel, verb, ns, before, after) -> Event:
        diff = None
        if before is not None and after is not None:
            diff = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), rel, rel, lineterm="", n=3))
        full = str(self.repo / rel)
        return Event(ns / 1e9, "git", "", "file_change", text=f"{verb} {rel}", tool=verb, files=[full],
                     raw_file=full, raw_offset=ns, diff=diff)

    def _remember(self, rel, text):
        self._cached -= len(self._text.pop(rel, None) or "")
        if text is not None and self._cached + len(text) <= MAX_CACHE_BYTES:
            self._text[rel] = text
            self._cached += len(text)

    def _read(self, rel, size) -> str | None:
        if size > MAX_TEXT_BYTES:
            return None
        try:
            data = (self.repo / rel).read_bytes()
            return None if b"\0" in data else data.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def _list(self) -> list[str]:
        files = self._git_files() if self.is_git else self._walk()
        if files is None:
            raise OSError("git ls-files 失败")
        return [f for f in files if not is_sensitive(f) and not self._skipped(f)]

    def _check(self, names) -> dict[str, tuple]:
        """返回每个文件的（修改时间，大小）。文件太多时，只查新的、最近动过的和轮到的那一批，其余沿用上次的。"""
        old = self._stat or {}
        known = [n for n in names if n in old]
        check = set(names)
        if len(known) > HOT + SLICE:
            known.sort(key=lambda n: -old[n][0])
            rest = sorted(known[HOT:])
            start = self._turn % len(rest)
            self._turn = start + SLICE
            check -= set(rest) - set((rest + rest)[start:start + SLICE])
            if self._turn >= len(rest):
                self._turn = 0
        now = {}
        for rel in names:
            if rel not in check:
                now[rel] = old[rel]
                continue
            try:
                st = os.stat(self.repo / rel)
            except OSError:
                continue
            now[rel] = (st.st_mtime_ns, st.st_size)
        return now

    def _skipped(self, rel) -> bool:
        if SKIP_DIRS.intersection(rel.split("/")[:-1]):
            return True
        return self._exclude_prefix is not None and (rel + "/").startswith(self._exclude_prefix)

    def _git_files(self) -> list[str] | None:
        """不是 git 仓库返回 None；超时往外抛。"""
        try:
            p = subprocess.run(["git", "--no-optional-locks", "-C", str(self.repo), "ls-files", "-co", "--exclude-standard", "-z"],
                               capture_output=True, timeout=30)
        except OSError:   # 没装 git
            return None
        return [f for f in p.stdout.decode("utf-8", "replace").split("\0") if f] if p.returncode == 0 else None

    def _walk(self) -> list[str]:
        out = []
        for root, dirs, files in os.walk(self.repo):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            base = Path(root).relative_to(self.repo)
            out += [(base / f).as_posix() for f in files]
            if len(out) > MAX_WALK:
                break
        return out
