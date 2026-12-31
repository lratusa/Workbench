"""Pictures of result files, so the page can show them itself.

In a Home Screen app a PDF opened directly has no way back and no way to share it, so the page never opens files directly.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

import psutil

from .agents import NO_WINDOW
from .config import PROJECT
from .errors import JobError
from .jobs import kill_tree

OFFICE = {".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp", ".rtf"}
KINDS = {**dict.fromkeys((".png", ".jpg", ".jpeg", ".gif", ".webp"), "image"), ".pdf": "pages",
         **dict.fromkeys((".txt", ".md", ".csv", ".log", ".json"), "text"), ".mp4": "video", ".mp3": "audio"}
THUMBS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
BATCH = 4  # pages drawn at a time
KEEP_SECONDS = 14 * 86400
CANT = "This file can't be shown here. Use Share or Save to open it in another app."


def find_office() -> str | None:
    places = [shutil.which("soffice"), r"C:\Program Files\LibreOffice\program\soffice.exe"]
    return next((p for p in places if p and Path(p).exists()), None)


# Documents can link to pictures elsewhere. This stops LibreOffice from fetching them: nobody outside should learn that a
# file was looked at, and a file from outside should not reach into this network.
OFFICE_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""


def _run(args: list[str], limit: float) -> bool:
    proc = subprocess.Popen(args, cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        born = psutil.Process(proc.pid).create_time()
    except psutil.Error:
        born = time.time()
    try:
        return proc.wait(limit) == 0
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid, born)
        return False


class Previews:
    def __init__(self, data_dir: Path, office: str | None = None, limit: float = 60, office_limit: float = 150):
        self._dir = Path(data_dir) / "previews"
        self._office = office
        self._limit, self._office_limit = limit, office_limit
        self._busy = threading.Semaphore(2)
        self._office_busy = threading.Lock()  # LibreOffice allows one run per profile
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._guard = threading.Lock()

    def clean(self):
        for folder in self._dir.glob("*"):
            if folder.name != "office" and time.time() - folder.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)

    def kind(self, name: str) -> str | None:
        """How the page can show a file: pages, image, text, video, audio, or None if it can't."""
        ending = Path(name).suffix.lower()
        return "pages" if ending in OFFICE and self._office else KINDS.get(ending)

    def _place(self, path: Path):
        """A folder for this version of the file, and a lock so that it's only drawn once."""
        stat = path.stat()
        key = hashlib.sha256(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:24]
        folder = self._dir / key
        folder.mkdir(parents=True, exist_ok=True)
        with self._guard:
            return folder, self._locks[key]

    def _render(self, what: str, source: Path, folder: Path, *numbers: int) -> bool:
        with self._busy:
            return _run([sys.executable, "-X", "utf8", "-m", "workbench.render", what, str(source), str(folder),
                         *map(str, numbers)], self._limit)

    def _pdf(self, path: Path, folder: Path) -> Path:
        if path.suffix.lower() == ".pdf":
            return path
        made = folder / "source.pdf"
        if not made.exists():
            # a copy, because LibreOffice puts lock files next to what it opens
            source = folder / f"source{path.suffix.lower()}"
            shutil.copyfile(path, source)
            with self._office_busy:
                self._keep_office_offline()
                _run([self._office, "--headless", "--norestore", f"-env:UserInstallation={(self._dir / 'office').as_uri()}",
                      "--convert-to", "pdf", "--outdir", str(folder), str(source)], self._office_limit)
            source.unlink(missing_ok=True)
            if not made.exists():
                raise JobError(CANT)
        return made

    def _keep_office_offline(self):
        path = self._dir / "office/user/registrymodifications.xcu"
        if not path.exists() or "BlockUntrustedRefererLinks" not in path.read_text(encoding="utf-8", errors="replace"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(OFFICE_SETTINGS, encoding="utf-8")

    def _draw(self, path: Path, number: int) -> Path:
        if self.kind(path.name) != "pages":
            raise JobError(CANT)
        folder, lock = self._place(path)
        with lock:
            if (folder / "broken").exists():
                raise JobError(CANT)
            wanted = folder / f"{number}.jpg"
            if not wanted.exists() and not (number > 1 and number > self._counted(folder)):
                first = (number - 1) // BATCH * BATCH + 1
                try:
                    if not self._render("pages", self._pdf(path, folder), folder, first, BATCH) or not wanted.exists():
                        raise JobError(CANT)
                except JobError:
                    (folder / "broken").touch()
                    raise
        return wanted

    @staticmethod
    def _counted(folder: Path) -> int:
        return int((folder / "count").read_text())

    def count(self, path: Path) -> int:
        return self._counted(self._draw(path, 1).parent)

    def page(self, path: Path, number: int) -> Path | None:
        self._draw(path, 1)
        drawn = self._draw(path, number) if number > 0 else None
        return drawn if drawn and drawn.exists() else None

    def thumb(self, path: Path) -> Path | None:
        if path.suffix.lower() not in THUMBS:
            return None
        folder, lock = self._place(path)
        with lock:
            made, broken = folder / "thumb.jpg", folder / "broken"
            if not made.exists() and not broken.exists() and not self._render("thumb", path, folder):
                broken.touch()
            return made if made.exists() else None
