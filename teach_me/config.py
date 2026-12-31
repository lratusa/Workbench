"""路径与默认设置；data/config.json 可覆盖。"""
import json
from workbench.programs import program
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
WEB_DIR = Path(__file__).resolve().parent / "web"


@dataclass
class Config:
    port: int = 8765
    prefix: str = ""
    tutor_model: str = "sonnet"
    digest_model: str = "sonnet"
    digest_daily_cap: int = 40
    dsum_cmd: list[str] = field(default_factory=list)
    claude_cmd: list[str] = field(default_factory=lambda: program("claude"))


def load(path: Path | None = None) -> Config:
    path = path or DATA_DIR / "config.json"
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    known = {f.name for f in fields(Config)}
    return Config(**{k: v for k, v in raw.items() if k in known})
