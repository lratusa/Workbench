"""What an agent changed in a folder, between two moments. Works with and without git.

Each job has a small git store of its own under data/jobs. It borrows the person's repository read-only (its objects and a
copy of its index, so unchanged files needn't be read again) and never writes to it. Work that was already there before
the agent started is part of the first snapshot, so it never shows up as the agent's. Bulky files are listed, not copied.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .agents import NO_WINDOW, kill_tree

LEFT_OUT = """.env
.env.*
!.env.example
*.pem
*.key
**/.agent-security/.state/
node_modules/
.venv/
venv/
__pycache__/
.pytest_cache/
.mypy_cache/
.ruff_cache/
"""
SECRET = re.compile(r"(^|/)(\.env(\.(?!example$)[^/]*)?|[^/]*\.(pem|key)|\.agent-security/\.state/.*)$", re.I)  # the same, for files the repository tracks


class CantTrack(Exception):
    """Why this folder's changes can't be shown; the words are shown to the person and to the lead."""


class Tracker:
    def __init__(self, store: Path, cwd: Path, max_file=5_000_000, max_files=4_000, max_total=50_000_000,
                 max_patch=200_000, max_patches=3_000_000, patience: float = 40):
        self._store, self._cwd = Path(store).resolve(), Path(cwd).resolve()
        self._max_file, self._max_files, self._max_total = max_file, max_files, max_total
        self._max_patch, self._max_patches = max_patch, max_patches
        self._patience = patience
        self._deadline = 0.0
        self._top = self._cwd

    # ---- git

    def _run(self, args: list[str], given: bytes = b"", env: dict | None = None, cwd: Path | None = None) -> bytes:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise CantTrack("Looking through this folder took too long.")
        clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        try:
            with tempfile.TemporaryFile() as message:  # not a pipe: Python would wait there for ever if git didn't read it
                message.write(given)
                message.seek(0)
                proc = subprocess.Popen(["git", *args], stdin=message, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        cwd=cwd or self._top, env={**clean, "GIT_OPTIONAL_LOCKS": "0", **(env or {})},
                                        creationflags=NO_WINDOW)
        except OSError as exc:
            raise CantTrack(f"Git could not be started: {exc}") from None
        try:
            out, err = proc.communicate(timeout=left)
        except subprocess.TimeoutExpired:
            # git.exe is often only a starter for the real one, which would live on and keep us waiting
            kill_tree(proc.pid)
            proc.communicate()
            raise CantTrack("Looking through this folder took too long.") from None
        if proc.returncode:
            raise CantTrack(f"Git could not read this folder: {err.decode('utf-8', 'replace').strip()[-300:]}")
        return out

    def _ask(self, *args: str) -> list[str] | None:
        """A question to the person's repository. None if the answer is no, or there is no repository."""
        try:
            return self._run(["-C", str(self._cwd), *args], cwd=self._cwd).decode("utf-8", "replace").splitlines()
        except CantTrack:
            return None

    def _own(self, *args: str, given: bytes = b"") -> bytes:
        return self._run(["-c", "core.quotepath=false", *args], given,
                         {"GIT_DIR": str(self._store), "GIT_WORK_TREE": str(self._top)})

    def _prepare(self):
        found = self._ask("rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", "--git-path", "index",
                          "--show-object-format")
        # a folder the repository ignores is on its own: the repository would never report anything in it
        if found and len(found) == 4 and self._ask("check-ignore", "-q", str(self._cwd)) is None:
            self._top, common, index, kind = Path(found[0]), Path(found[1]), Path(found[2]), found[3]
        else:
            found, common, index, kind = None, None, None, "sha1"
        if not (self._store / "HEAD").exists():
            self._store.mkdir(parents=True, exist_ok=True)
            self._own("init", "-q", "--template=", f"--object-format={kind}")
            settings = {"core.hooksPath": str(self._store / "no-hooks"), "core.longpaths": "true", "core.safecrlf": "false",
                        "core.fsmonitor": "false", "gc.auto": "0"}
            for key in ("core.autocrlf", "core.eol"):  # or every line would look changed
                if value := self._ask("config", "--get", key):
                    settings[key] = value[0]
            for key, value in settings.items():
                self._own("config", key, value)
            theirs = common / "info/exclude" if found else None
            (self._store / "info").mkdir(exist_ok=True)
            (self._store / "info/exclude").write_bytes(
                (theirs.read_bytes() + b"\n" if theirs and theirs.exists() else b"") + LEFT_OUT.encode())
            if found:
                (self._store / "objects/info").mkdir(parents=True, exist_ok=True)
                (self._store / "objects/info/alternates").write_bytes((common / "objects").as_posix().encode() + b"\n")
                if index.exists():
                    shutil.copyfile(index, self._store / "index")
        (self._store / "index.lock").unlink(missing_ok=True)  # left behind if git was cut short

    # ---- the two things it does

    def take(self) -> str:
        """Remembers how the folder looks now. Returns a name for that."""
        self._deadline = time.monotonic() + self._patience
        self._prepare()
        self._own("add", "-u")
        found, bulky = [], self._bulky()
        noted: dict[str, list] = {}
        for raw in self._own("ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
            if not raw or raw.endswith(b"/"):  # a repository inside this one
                continue
            if time.monotonic() > self._deadline:
                raise CantTrack("Looking through this folder took too long.")
            name = os.fsdecode(raw)
            try:
                stat = (self._top / name).stat()
            except OSError:
                continue
            if name in bulky or stat.st_size > self._max_file:
                noted[name] = [stat.st_size, stat.st_mtime_ns]
            else:
                found.append((stat.st_size, stat.st_mtime_ns, name))
        found.sort()  # room for as many as possible
        new, total = [], 0
        for size, when, name in found:
            total += size
            if total > self._max_total or len(new) >= self._max_files:
                noted[name] = [size, when]
            else:
                new.append(os.fsencode(name))
        if new:
            self._own("update-index", "--add", "-z", "--stdin", given=b"\0".join(new) + b"\0")
        tree, sheet = self._own("write-tree").decode().strip(), json.dumps(noted, sort_keys=True).encode()
        mark = hashlib.sha256(sheet).hexdigest()[:16]
        (self._store / f"noted-{mark}.json").write_bytes(sheet)
        (self._store / "noted-latest").write_text(mark)
        return f"{tree}-{mark}"

    def _noted(self, mark: str) -> dict[str, list]:
        """Files past the limits: only their size and time are kept."""
        return json.loads((self._store / f"noted-{mark}.json").read_bytes())

    def _bulky(self) -> set[str]:
        """Once past the limits, always past the limits. Or a file would look new just because there is room now."""
        try:
            return set(self._noted((self._store / "noted-latest").read_text()))
        except OSError:
            return set()

    def compare(self, before: str, after: str) -> list[dict]:
        if before == after:
            return []
        self._deadline = time.monotonic() + self._patience
        (before, was_noted), (after, now_noted) = (token.split("-") for token in (before, after))
        changes = self._lines(before, after) if before != after else []
        was, now = self._noted(was_noted), self._noted(now_noted)
        for name in sorted(was.keys() | now.keys()):
            if was.get(name) != now.get(name):
                changes.append({"path": name, "was": None, "added": 0, "removed": 0, "binary": False, "patch": "", "cut": True, "secret": False,
                                "status": "new" if name not in was else "removed" if name not in now else "changed"})
        return changes

    def _lines(self, before: str, after: str) -> list[dict]:
        how = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short", "-M"]
        counts = self._own(*how, "--numstat", "-z", before, after).split(b"\0")
        patches = (b"\n" + self._own(*how, "--src-prefix=a/", "--dst-prefix=b/", "-p", before, after)).split(b"\ndiff --git ")[1:]
        changes, room = [], self._max_patches
        for patch in patches:
            added, removed, name = counts.pop(0).split(b"\t", 2)
            was = None
            if not name:  # renamed: the two names follow on their own
                was, name = counts.pop(0), counts.pop(0)
            head = patch.split(b"\n@@", 1)[0]
            limit = min(self._max_patch, room)
            text, path = (b"diff --git " + patch)[:limit].decode("utf-8", "replace"), name.decode("utf-8", "replace")
            secret = bool(SECRET.search(path) or (was and SECRET.search(was.decode("utf-8","replace"))))
            room -= 0 if secret else min(len(patch), limit)
            changes.append({
                "path": path, "was": was.decode("utf-8", "replace") if was else None,
                "status": "renamed" if was else "new" if b"\nnew file mode" in head else "removed" if b"\ndeleted file mode" in head
                else "changed",
                "added": 0 if added == b"-" else int(added), "removed": 0 if removed == b"-" else int(removed),
                "binary": added == b"-", "patch": "" if secret else text, "cut": secret or len(patch) + 11 > limit, "secret": secret})
        return changes
