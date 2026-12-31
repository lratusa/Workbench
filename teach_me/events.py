"""所有来源共用的事件。"""
from dataclasses import asdict, dataclass, field
from datetime import datetime

from .safety import redact

MAX_TEXT = 4000
MAX_DIFF = 20000


def clip(text: str, limit: int = MAX_TEXT) -> str:
    """先脱敏再截断，免得密钥被截成半截后认不出来。"""
    text = redact((text or "").encode("utf-8", "replace").decode("utf-8"))   # 落单的代理字符存不进库
    return text if len(text) <= limit else text[:limit] + f"\n…（共 {len(text)} 字，已截断）"


def parse_ts(value) -> float:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0.0


@dataclass
class Event:
    ts: float
    source: str       # claude | codex | git | teach
    session_id: str
    kind: str         # user_prompt | assistant_text | reasoning | tool_call | tool_result | file_change | turn_end | digest
    text: str = ""
    files: list[str] = field(default_factory=list)
    call_id: str | None = None
    tool: str | None = None
    raw_file: str = ""
    raw_offset: int = 0
    diff: str | None = None

    def __post_init__(self):
        self.text = clip(self.text)
        if self.diff:
            self.diff = clip(self.diff, MAX_DIFF)

    def dict(self) -> dict:
        return asdict(self)
