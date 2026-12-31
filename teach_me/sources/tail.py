"""增量读 JSONL：只读打开，只返回已经写完整的行。"""
import json
from pathlib import Path


class Tail:
    def __init__(self, path, start: int = 0):
        self.path = Path(path)
        self.pos = max(start - 1, 0)   # 退一个字节：start 恰好在行首时不丢这一行
        self._skip_partial = start > 0

    def read(self) -> list[tuple[int, dict]]:
        try:
            size = self.path.stat().st_size
            if size < self.pos:
                self.pos, self._skip_partial = 0, False
            if size == self.pos:
                return []
            with self.path.open("rb") as f:
                f.seek(self.pos)
                data = f.read()
        except OSError:
            return []
        end = data.rfind(b"\n") + 1
        if not end:
            return []
        offset, out = self.pos, []
        for line in data[:end].split(b"\n")[:-1]:
            if self._skip_partial:
                self._skip_partial = False
            else:
                try:
                    rec = json.loads(line)
                    if isinstance(rec, dict):
                        out.append((offset, rec))
                except ValueError:
                    pass
            offset += len(line) + 1
        self.pos += end
        return out
