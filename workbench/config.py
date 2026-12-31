from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("WORKBENCH_DATA") or
            Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Workbench").expanduser().resolve()


@dataclass
class Settings:
    root: Path
    data_dir: Path
    owner_login: str
    hostnames: tuple[str, ...] = field(default=())
    port: int = 18473
    scan_desktop: bool = False
    max_parallel: int = 3
    job_timeout: float = 3 * 3600

    @property
    def site(self) -> str:
        """The PC's full tailnet name: the one its https certificate and its passkeys belong to."""
        return self.hostnames[0] if self.hostnames else ""


def load(path: Path = DATA / "config.json") -> Settings:
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["root"] = Path(raw["root"])
    raw["data_dir"] = Path(raw.get("data_dir", path.parent))
    raw["hostnames"] = tuple(raw.get("hostnames", ()))
    return Settings(**raw)


def write_private(path: Path, content: str) -> None:
    """Keep the previous file intact until the replacement can be committed."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.stem + "-", suffix=".tmp",
                                         delete=False, mode="w", encoding="utf-8") as file:
            temp = Path(file.name)
            file.write(content)
        # On Windows an indexer may briefly open either file without delete sharing.
        for delay in (0.01, 0.03, 0.08, 0.2, 0.4, 0):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if not delay:
                    raise
                time.sleep(delay)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
