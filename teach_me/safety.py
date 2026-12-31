"""路径归一、越界检查、敏感文件与脱敏。所有读文件和发给模型的路径都要经过这里。"""
import hashlib
import re
from fnmatch import fnmatch
from pathlib import Path

SENSITIVE = (".env*", "*credentials*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", "secrets.toml", ".npmrc", ".netrc", "*.pfx", "*.p12")
HIDDEN = "[已隐藏]"
WITHHELD = "（涉及敏感文件，不显示内容）"

# 长度要有上限，且只从词首开始：agent 会打印很长的 base64，无上限的写法在那上面是平方级的
_KEY = (r"(?<![\w-])[\w-]{0,40}?(?:api[_-]?key|private[_-]?key|access[_-]?key|secret|token|passwd|password|credential"
        r"|(?<![a-z])pass(?![a-z]))[\w-]{0,40}")
_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:gh[pousr]_|github_pat_|xox[abprs]-|AKIA|AIza)[A-Za-z0-9_-]{12,}"),
    re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]+"),
    re.compile(r"(?i)(\bbearer\s+)[\w.~+/=-]{12,}"),
    re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{1,20}://[^\s:/@]{0,80}:)[^\s@/]{3,200}(?=@)"),   # 连接串里的密码
    # 带引号的字面值
    re.compile(rf"(?i)({_KEY}[\"']?\s*[:=]\s*[\"'])[^\"'\s]{{8,}}(?=[\"'])"),
    # 不带引号：要含数字，且后面不是调用/属性，避免误伤代码
    re.compile(rf"(?i)({_KEY}\s*[:=]\s*)(?=[\w+/=-]*\d)[\w+/=-]{{8,}}+(?![(\[.])"),
]


_HIT = re.compile(r"^((?:[A-Za-z]:)?[^\n:]{1,300}?)([:-]\d+[:-]).+$", re.M)


def norm(path) -> str:
    return str(Path(path).resolve()).replace("\\", "/").rstrip("/").lower()


def repo_id(path) -> str:
    n = norm(path)
    slug = re.sub(r"[^a-z0-9]+", "-", n.rsplit("/", 1)[-1]).strip("-") or "repo"
    return f"{slug}-{hashlib.sha1(n.encode()).hexdigest()[:6]}"


def inside(child, parent) -> bool:
    return norm_inside(norm(child), norm(parent))


def norm_inside(c: str, p: str) -> bool:
    """两边都已经 norm 过。norm 要访问磁盘，大量比较时先各算一次再用这个。"""
    return c == p or c.startswith(p + "/")


def is_sensitive(path) -> bool:
    name = str(path).replace("\\", "/").rsplit("/", 1)[-1].lower()
    return any(fnmatch(name, pat) for pat in SENSITIVE)


def mentions_sensitive(command: str) -> bool:
    """命令里有没有提到敏感文件，例如 cat .env。"""
    return any(is_sensitive(t) for t in re.split(r"[\s\"'`;|&<>()=,]+", command) if t)


def hide_sensitive_lines(output: str) -> str:
    """grep 类输出里，来自敏感文件的行（.env:3:KEY=…）只留文件名和行号。"""
    return _HIT.sub(lambda m: f"{m[1]}{m[2]}{HIDDEN}" if is_sensitive(m[1]) else m[0], output)


def resolve_in_repo(repo, rel) -> Path:
    full = (Path(repo) / rel).resolve()
    if not inside(full, repo):
        raise PermissionError(f"不在这个 repo 里：{rel}")
    if is_sensitive(rel) or is_sensitive(full):
        raise PermissionError(f"敏感文件，不读取：{rel}")
    return full


def redact(text: str) -> str:
    for p in _PATTERNS:
        text = p.sub(lambda m: (m.group(1) if p.groups else "") + HIDDEN, text)
    return text
