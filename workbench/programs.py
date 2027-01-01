"""Resolve installed tools before switching to the project directory. Never pass a prompt to cmd.exe."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPTS = {
    "claude": "@anthropic-ai/claude-code/cli.js",
    "codex": "@openai/codex/bin/codex.js",
    "kimi": "@moonshot-ai/kimi-code/dist/main.mjs",
}
KIMI_SUPPORTED = "2.12.0"
_kimi_versions: dict[tuple[str, int, int], str] = {}


def _on_path(name: str) -> Path | None:
    for item in os.get_exec_path():
        folder = Path(item.strip('"'))
        if not folder.is_absolute():
            continue
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def kimi_home() -> Path:
    return Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code").expanduser()


def kimi_standalone() -> Path:
    return kimi_home() / "bin" / "kimi.exe"


def kimi_version(exe: Path) -> str:
    """Version reported by a Kimi Code CLI (cached per file identity)."""
    try:
        info = exe.stat()
    except OSError:
        return ""
    key = (str(exe), info.st_mtime_ns, info.st_size)
    if key not in _kimi_versions:
        try:
            done = subprocess.run([str(exe), "--version"], capture_output=True, timeout=10,
                                  stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            seen = done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            seen = ""
        _kimi_versions.clear()
        _kimi_versions[key] = seen
    return _kimi_versions[key]


def kimi_standalone_supported() -> bool:
    """The standalone CLI replaces the npm pair only when its version is the one the adapter supports."""
    exe = kimi_standalone()
    return exe.is_file() and kimi_version(exe) == KIMI_SUPPORTED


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
