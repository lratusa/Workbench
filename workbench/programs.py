"""Resolve installed tools before switching to the project directory. Never pass a prompt to cmd.exe."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

SCRIPTS = {
    "claude": "@anthropic-ai/claude-code/cli.js",
    "codex": "@openai/codex/bin/codex.js",
    "kimi": "@moonshot-ai/kimi-code/dist/main.mjs",
}
KIMI_SUPPORTED = "2.12.0"
KIMI_FAILED_TTL = 60
_kimi_versions: dict[tuple[str, int, int], tuple[str, float]] = {}


def _on_path(name: str) -> Path | None:
    for item in os.get_exec_path():
        folder = Path(item.strip('"'))
        if not folder.is_absolute():
            continue
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def kimi_home() -> Path | None:
    """KIMI_CODE_HOME, or ~/.kimi-code when it is unset; a relative value is ignored like by the terminal."""
    raw = os.environ.get("KIMI_CODE_HOME")
    if raw:
        path = Path(raw).expanduser()
        return path if path.is_absolute() else None
    return Path.home() / ".kimi-code"


def kimi_standalone() -> Path | None:
    home = kimi_home()
    return home / "bin" / "kimi.exe" if home else None


def _kimi_clock() -> float:
    return time.monotonic()


def _probe_kimi(exe: Path) -> str:
    try:
        done = subprocess.run([str(exe), "--version"], capture_output=True, timeout=10,
                              stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def kimi_version(exe: Path) -> str:
    """Version reported by a Kimi Code CLI, checked once per file identity.

    A successful answer is kept; a failed or timed-out check only for KIMI_FAILED_TTL
    seconds, so one slow start cannot hide the CLI for the rest of the process lifetime.
    """
    try:
        info = exe.stat()
    except OSError:
        return ""
    key = (str(exe), info.st_mtime_ns, info.st_size)
    cached = _kimi_versions.get(key)
    if cached is not None and (cached[0] or _kimi_clock() < cached[1]):
        return cached[0]
    seen = _probe_kimi(exe)
    _kimi_versions[key] = (seen, 0.0 if seen else _kimi_clock() + KIMI_FAILED_TTL)
    return seen


def kimi_standalone_supported() -> bool:
    """The standalone CLI replaces the npm pair only when it lives at an absolute path and its version matches."""
    exe = kimi_standalone()
    return bool(exe) and exe.is_file() and kimi_version(exe) == KIMI_SUPPORTED


def program(agent: str) -> list[str]:
    if agent == "gemini":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        agy = local / "agy/bin/agy.exe"
        return [str(agy if agy.is_file() else _on_path("agy.exe") or agy)]
    if agent not in SCRIPTS:
        raise ValueError("Unknown agent")
    # Use absolute paths, including the fallback path for a missing installation.
    # This also avoids implicit executable discovery inside the selected project.
    native = Path.home() / ".local/bin" / (agent + ".exe")
    exe = _on_path(agent + ".exe")
    if agent == "claude" and (exe or native.is_file()):
        return [str(exe or native)]
    if agent == "kimi" and kimi_standalone_supported():
        return [str(kimi_standalone())]
    shim = _on_path(agent + ".cmd")
    if shim:
        if agent == "claude":
            # Current Windows builds link the native package here at postinstall.
            binary = shim.parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
            if binary.is_file():
                return [str(binary)]
        script = shim.parent / "node_modules" / SCRIPTS[agent]
        node = shim.parent / "node.exe"
        if not node.is_file():
            node = _on_path("node.exe")
        if node and script.is_file():
            return [str(node), str(script)]
    return [str(exe or native)]
