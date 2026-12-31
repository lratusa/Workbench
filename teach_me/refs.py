"""讲解里的「路径:行号」对不对得上。"""
import re

from .safety import resolve_in_repo


class ToolError(Exception):
    """说给模型听的错误，它可以照着改。"""


class TooLarge(ToolError):
    pass


def read_lines(repo, path) -> list[str]:
    full = resolve_in_repo(repo, path)
    if not full.is_file():
        raise ToolError(f"没有这个文件：{path}")
    limit = 4 * 1024 * 1024
    with full.open("rb") as src:
        data = src.read(limit + 1)
    if len(data) > limit:
        raise TooLarge("代码预览只支持 4 MB 以内的文件。")
    return data.decode("utf-8", errors="replace").splitlines()


def ref_ok(repo, path, start, end) -> bool:
    try:
        return 1 <= start <= end <= len(read_lines(repo, path))
    except (ToolError, OSError, ValueError):
        return False


def parse_ref(ref) -> tuple[str, int, int] | None:
    m = re.fullmatch(r"(.+?):(\d+)(?:-(\d+))?", str(ref))
    return (m[1], int(m[2]), int(m[3] or m[2])) if m else None
