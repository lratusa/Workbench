import sys
import time
from pathlib import Path

import pytest

from workbench.config import Settings

FAKE = Path(__file__).with_name("fake_agent.py")


@pytest.fixture
def settings(tmp_path):
    root = tmp_path / "root"
    for name in ("Alpha", "Beta"):
        (root / name).mkdir(parents=True)
    (root / "Alpha" / "CLAUDE.md").write_text("# Alpha fish counter\n\nCounts fish.\n", encoding="utf-8")
    return Settings(
        root=root,
        data_dir=tmp_path / "data",
        owner_login="me@example.com",
        hostnames=("pc.example.ts.net",),
    )


@pytest.fixture
def fake_build():
    """Stand-in for agents.build_command that runs a tiny real process speaking Claude's output format."""
    from workbench.agents import Command

    def build(agent, *, cwd, outbox, prompt, session_id=None, inbox=None, copy_of=None):
        args = [sys.executable, str(FAKE), str(outbox)]
        if session_id or copy_of:
            args += ["--resume" if session_id else "--copy", session_id or copy_of]
        if agent in ("codex", "gemini"):
            args.append(agent)
        return Command(args=args, stdin=prompt)

    return build


def wait_for(check, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out waiting")
