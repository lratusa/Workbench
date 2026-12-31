"""Files sent from the phone. They wait under data/uploads until a message uses them, then move into its job."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import time
from pathlib import Path

from .errors import JobError

MAX_BYTES = 500 * 1024 * 1024
MAX_FILES = 20
KEEP_SECONDS = 86400
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.I)


class TooBig(Exception):
    pass


def safe_name(name: str) -> str:
    name = re.split(r"[/\\]", name)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*]', "_", name).strip().rstrip(". ") or "file"
    if _RESERVED.match(name):
        name = "_" + name
    stem, ending = os.path.splitext(name)
    ending = ending[:20]
    return stem[:120 - len(ending)] + ending


def _free(folder: Path, name: str) -> Path:
    stem, ending = os.path.splitext(name)
    path, n = folder / name, 1
    while path.exists():
        n += 1
        path = folder / f"{stem}-{n}{ending}"
    return path


class Uploads:
    def __init__(self, data_dir: Path, max_bytes: int = MAX_BYTES):
        self._dir = Path(data_dir) / "uploads"
        self.max_bytes = max_bytes

    def clean(self):
        """Forgets files that were picked on the phone but never sent."""
        for folder in self._dir.glob("*"):
            if time.time() - folder.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)

    def give_back(self, paths) -> list[dict]:
        """The opposite of take: files wait here again until a message uses them."""
        back = []
        for path in paths:
            if not path.is_file():
                continue
            upload_id = secrets.token_hex(12)
            (self._dir / upload_id).mkdir(parents=True)
            os.replace(path, self._dir / upload_id / path.name)
            back.append({"id": upload_id, "name": path.name, "size": (self._dir / upload_id / path.name).stat().st_size})
        return back

    async def save(self, name: str, chunks) -> dict:
        upload_id, name, size = secrets.token_hex(12), safe_name(name), 0
        folder = self._dir / upload_id
        folder.mkdir(parents=True)
        try:
            with open(folder / name, "wb") as f:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise TooBig
                    f.write(chunk)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return {"id": upload_id, "name": name, "size": size}

    def take(self, ids: list[str], folder: Path) -> list[dict]:
        """Moves uploads into a job's folder. Nothing moves unless all of them are there."""
        ids = list(dict.fromkeys(ids))
        if len(ids) > MAX_FILES:
            raise JobError(f"That's too many files. Send up to {MAX_FILES} at a time.")
        found = []
        for upload_id in ids:
            files = list((self._dir / upload_id).glob("*")) if re.fullmatch(r"[0-9a-f]{24}", upload_id) else []
            if len(files) != 1:
                raise JobError("An attachment is no longer on the PC. Remove it and add it again.")
            found.append(files[0])
        taken = []
        for path in found:
            folder.mkdir(parents=True, exist_ok=True)
            target = _free(folder, path.name)
            os.replace(path, target)
            path.parent.rmdir()
            taken.append({"name": target.name, "size": target.stat().st_size})
        return taken
