"""Local install layouts and transient Windows file locks, using temporary files only."""
from pathlib import Path
import os
import pytest
from workbench import agents
from workbench import auth
from workbench.sessions import ask_claude_sessions
from teach_me.config import Config


def test_logout_works_if_an_indexer_temporarily_holds_the_file(tmp_path, monkeypatch):
    owner = auth.Auth(tmp_path)
    owner.set_passcode("test123")
    token = owner.login("test123", "demo")
    real = os.replace
    calls = []
    def replace(src, dst):
        calls.append(src)
        if len(calls) < 3:
            raise PermissionError("file in use")
        return real(src, dst)
    monkeypatch.setattr(os, "replace", replace)
    owner.logout(token)
    assert len(calls) == 3 and not auth.Auth(tmp_path).check(token)


def test_config_retries_a_temporary_lock_but_reports_a_permanent_one(tmp_path, monkeypatch):
    from workbench.__main__ import configure
    from workbench.config import load
    import socket
    root = tmp_path / "projects"
    root.mkdir()
    state = tmp_path / "private"
    path = state / "config.json"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    configure(root, state, port=port)
    real = os.replace
    failures = 2
    def busy(src, dst):
        nonlocal failures
        if Path(dst) == path and failures:
            failures -= 1
            raise PermissionError("config in use")
        return real(src, dst)
    monkeypatch.setattr(os, "replace", busy)
    configure(None, state, desktop=True)
    assert load(path).scan_desktop
    before = path.read_bytes()
    failures = 1000
    with pytest.raises(PermissionError):
        configure(None, state, desktop=False)
    assert path.read_bytes() == before and failures > 900


def test_reader_and_jobs_use_node_for_npm_claude(tmp_path, monkeypatch):
    home = tmp_path / "empty"
    monkeypatch.setattr(Path, "home", lambda:home)
    shim = tmp_path / "npm" / "claude.cmd"
    script = shim.parent / "node_modules/@anthropic-ai/claude-code/cli.js"
    node = tmp_path / "node.exe"
    script.parent.mkdir(parents=True)
    for file in (shim, script, node):
        file.touch()
    monkeypatch.setenv("PATH", os.pathsep.join(map(str,[shim.parent, tmp_path])))
    assert agents._program("claude") == [str(node), str(script)]
    assert Config().claude_cmd == agents._program("claude")


def test_missing_optional_claude_does_not_disable_desktop(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda:tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr("psutil.process_iter", lambda *a: [])
    assert ask_claude_sessions() == "[]"


def test_npm_windows_claude_binary_can_start_the_reader(tmp_path, monkeypatch):
    from native_bridge import installed_programs
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "blank")
    prefix = tmp_path / "npm"
    native = prefix / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
    native.parent.mkdir(parents=True)
    native.touch()
    (prefix / "claude.cmd").touch()
    monkeypatch.setenv("PATH", str(prefix))
    assert agents._program("claude") == [str(native)]
    assert Config().claude_cmd == [str(native)]
    providers, _, _ = installed_programs(tmp_path, tmp_path / "Local", [prefix])
    assert providers["claude"] == native


def test_native_programs_work_with_roaming_npm_and_program_files(tmp_path):
    from native_bridge import installed_programs
    packages, node = tmp_path / "npm", tmp_path / "nodejs"
    kimi = packages / "node_modules/@moonshot-ai/kimi-code/dist/main.mjs"
    codex = packages / "node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
    for item in (kimi, codex, node / "node.exe"):
        item.parent.mkdir(parents=True, exist_ok=True)
        item.touch()
    providers, script, allowed = installed_programs(tmp_path, tmp_path / "Local", [packages, node])
    assert providers["kimi"] == node / "node.exe" and script == kimi
    assert providers["codex"] == codex and codex in allowed
    assert tmp_path / "codex.exe" not in allowed


def test_kimi_standalone_cli_follows_kimi_code_home(tmp_path, monkeypatch):
    import native_bridge
    from workbench import programs
    exe = tmp_path / "kc" / "bin" / "kimi.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path / "kc"))
    assert native_bridge.kimi_standalone(tmp_path) == exe
    assert programs.kimi_standalone() == exe
    monkeypatch.setattr(programs, "kimi_version", lambda path: "2.12.0")
    assert programs.program("kimi") == [str(exe)]
    monkeypatch.setattr(native_bridge, "KIMI_EXE", exe)
    assert native_bridge._allowed_executable("kimi", exe)
    assert not native_bridge._allowed_executable("kimi", tmp_path / "other" / "kimi.exe")


def test_kimi_old_standalone_falls_back_to_npm_pair(tmp_path, monkeypatch):
    import native_bridge
    from workbench import programs
    exe = tmp_path / "kc" / "bin" / "kimi.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    npm = tmp_path / "npm"
    shim = npm / "kimi.cmd"
    script = npm / "node_modules/@moonshot-ai/kimi-code/dist/main.mjs"
    node = npm / "node.exe"
    script.parent.mkdir(parents=True)
    for item in (shim, script, node):
        item.touch()
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path / "kc"))
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [npm, tmp_path])))
    monkeypatch.setattr(programs, "kimi_version", lambda path: "0.42.0")
    monkeypatch.setattr(native_bridge, "KIMI_EXE", exe)
    monkeypatch.setattr(native_bridge, "PROVIDERS", dict(native_bridge.PROVIDERS, kimi=node))
    monkeypatch.setattr(native_bridge, "KIMI", script)
    assert programs.program("kimi") == [str(node), str(script)]
    assert native_bridge._allowed_executable("kimi", node)
    assert not native_bridge._allowed_executable("kimi", exe)
    monkeypatch.setattr(programs, "kimi_version", lambda path: "2.12.0")
    assert programs.program("kimi") == [str(exe)]
    assert native_bridge._allowed_executable("kimi", exe)
    assert not native_bridge._allowed_executable("kimi", node)


def test_kimi_version_retries_a_failed_check(tmp_path, monkeypatch):
    from workbench import programs
    exe = tmp_path / "kimi.exe"
    exe.touch()
    clock = [1000.0]
    calls = []

    def probe(path):
        calls.append(path)
        return "" if len(calls) == 1 else "2.12.0"

    monkeypatch.setattr(programs, "_probe_kimi", probe)
    monkeypatch.setattr(programs, "_kimi_clock", lambda: clock[0])
    assert programs.kimi_version(exe) == ""
    clock[0] += 30
    assert programs.kimi_version(exe) == "" and len(calls) == 1
    clock[0] += 31
    assert programs.kimi_version(exe) == "2.12.0" and len(calls) == 2
    clock[0] += 3600
    assert programs.kimi_version(exe) == "2.12.0" and len(calls) == 2


def test_relative_kimi_code_home_falls_back_to_npm_pair(tmp_path, monkeypatch):
    import native_bridge
    from workbench import programs, sessions
    npm = tmp_path / "npm"
    shim = npm / "kimi.cmd"
    script = npm / "node_modules/@moonshot-ai/kimi-code/dist/main.mjs"
    node = npm / "node.exe"
    script.parent.mkdir(parents=True)
    for item in (shim, script, node):
        item.touch()
    monkeypatch.setenv("KIMI_CODE_HOME", "relative-kimi")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [npm, tmp_path])))
    assert programs.kimi_home() is None
    assert programs.kimi_standalone() is None
    assert programs.kimi_standalone_supported() is False
    assert native_bridge.kimi_standalone(tmp_path) is None
    assert sessions.kimi_sessions_path() == Path.home() / ".kimi-code" / "sessions"
    assert programs.program("kimi") == [str(node), str(script)]
    monkeypatch.setattr(native_bridge, "KIMI_EXE", None)
    monkeypatch.setattr(native_bridge, "PROVIDERS", dict(native_bridge.PROVIDERS, kimi=node))
    assert native_bridge._allowed_executable("kimi", node)
    assert not native_bridge._allowed_executable("kimi", tmp_path / "relative-kimi" / "bin" / "kimi.exe")


def test_kimi_standalone_defaults_to_dot_kimi_code(tmp_path, monkeypatch):
    import native_bridge
    monkeypatch.delenv("KIMI_CODE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert native_bridge.kimi_standalone(tmp_path) == tmp_path / ".kimi-code" / "bin" / "kimi.exe"
