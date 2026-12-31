import asyncio
import json
import sys
from pathlib import Path

import pytest

from teach_me.config import Config
from teach_me.engine import Busy, Engine, check_refs
from teach_me.events import Event
from teach_me.hub import Hub
from teach_me.store import Store

FAKE = [sys.executable, str(Path(__file__).with_name("fake_claude.py"))]


class World:
    def __init__(self, tmp, cmd=FAKE):
        self.repo = tmp / "repo"
        self.repo.mkdir()
        (self.repo / "a.py").write_text("1\n")
        self.store = Store(tmp / "t.db")
        self.rid = self.store.add_repo(self.repo)["id"]
        self.hub = Hub(self.store, tmp / "home", tmp / "data")
        self.engine = Engine(Config(claude_cmd=cmd), self.store, self.hub, tmp / "data")
        self.log = tmp / "fake.log"
        self.sent = []
        self.hub.publish = lambda rid, t, d: self.sent.append((t, d))

    async def ask(self, text, **kw):
        await self.engine.ask(self.rid, text, **kw)
        await self.engine.wait(self.rid)

    def calls(self):
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]

    def of(self, type_):
        return [d for t, d in self.sent if t == type_]


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    return World(tmp_path)


def arg(call, flag):
    return call["argv"][call["argv"].index(flag) + 1]


def test_deltas_then_done_and_saved(w):
    asyncio.run(w.ask("你好"))
    assert [d["text"] for d in w.of("delta")] == ["你", "好 a.py:1 ", "ghost.py:9"]
    [done] = w.of("done")
    assert done["text"] == "你好 a.py:1 ghost.py:9" and done["meta"]["bad_refs"] == ["ghost.py:9"]
    assert [(m["role"], m["text"]) for m in w.store.messages(w.rid)] == [("user", "你好"), ("assistant", done["text"])]


def test_read_only_command_line(w):
    asyncio.run(w.ask("你好"))
    [c] = w.calls()
    assert arg(c, "--tools") == "Read,Grep,Glob" and arg(c, "--permission-mode") == "dontAsk"
    assert "--restricted" in c["argv"] and "--strict-mcp-config" in c["argv"]
    assert arg(c, "--add-dir") == str(w.repo) and arg(c, "--model") == "sonnet"
    deny = json.loads(arg(c, "--settings"))["permissions"]["deny"]
    assert "Read(//**/.env*)" in deny and "Read(//**/*.pem)" in deny
    assert Path(c["cwd"]).parts[-3:] == ("repos", w.rid, "home")


def test_first_turn_starts_a_session_then_resumes_it(w):
    async def go():
        await w.ask("一")
        await w.ask("二")
    asyncio.run(go())
    a, b = w.calls()
    assert arg(a, "--session-id") == arg(b, "--resume") and "--resume" not in a["argv"]


def test_lost_session_starts_over(w):
    w.store.set_tutor_session(w.rid, "gone")
    asyncio.run(w.ask("LOST"))
    assert "--resume" in w.calls()[0]["argv"] and "--session-id" in w.calls()[1]["argv"]
    assert w.of("done") and not w.of("error")


def test_card_marker_lands_between_paragraphs(w):
    asyncio.run(w.ask("CARD"))
    assert w.of("done")[0]["text"] == "看图：\n\n[[card:7]]\n\n看完了。"
    assert w.of("tool")[0]["name"] == "draw"


@pytest.mark.parametrize("word,reason", [("QUOTA", "resets 3pm"), ("CRASH", "/login")])
def test_failure_shows_reason_and_next_question_works(w, word, reason):
    async def go():
        await w.ask(word)
        await w.ask("你好")
    asyncio.run(go())
    assert reason in w.of("error")[0]["text"] and len(w.of("done")) == 1
    assert w.store.messages(w.rid)[1]["meta"]["error"]


def test_missing_claude_reports(tmp_path, monkeypatch):
    w = World(tmp_path, ["no-such-claude-binary"])
    asyncio.run(w.ask("你好"))
    assert "claude" in w.of("error")[0]["text"]


def test_busy_then_cancel(w):
    async def go():
        await w.engine.ask(w.rid, "HANG")
        while not w.of("delta"):
            await asyncio.sleep(0.05)
        with pytest.raises(Busy):
            await w.engine.ask(w.rid, "你好")
        w.engine.cancel(w.rid)
        await asyncio.wait_for(w.engine.wait(w.rid), 5)
        await w.ask("你好")
    asyncio.run(go())
    assert w.store.messages(w.rid)[1]["text"].startswith("开始") and w.store.messages(w.rid)[1]["meta"]["stopped"]
    assert len(w.of("done")) == 2 and not w.engine.busy(w.rid)


def test_shutdown_reaps_the_running_tutor_and_revokes_its_local_tool(w):
    async def go():
        await w.engine.ask(w.rid, "HANG")
        async with asyncio.timeout(8):
            while not w.of("delta"):
                await asyncio.sleep(0.05)
        proc = w.engine._procs[w.rid]
        assert w.engine.turns
        await asyncio.wait_for(w.hub.close(), 5)
        assert not w.engine._procs and not w.engine.turns
        assert proc.returncode is not None and not w.engine.busy(w.rid)
        assert w.store.messages(w.rid)[-1]["meta"]["stopped"]
    asyncio.run(go())


def test_step_question_includes_step_and_result(w):
    row = w.store.add_event(w.rid, Event(1, "codex", "s", "tool_call", text="pytest -q", tool="命令", call_id="k"))
    w.store.add_event(w.rid, Event(2, "codex", "s", "tool_result", text="3 failed", call_id="k"))
    asyncio.run(w.ask("讲讲这一步", step_event_id=row["id"]))
    p = w.calls()[0]["prompt"]
    assert "pytest -q" in p and "3 failed" in p and p.rstrip().endswith("讲讲这一步")


def test_check_refs(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s/a.py").write_text("1\n2\n3")
    t = "s/a.py:1 s/a.py:2-3 `s/a.py:4` s\\a.py:2 b.py:1 http://localhost:8765 127.0.0.1:80 12:30 example.com:80 s/a.py:2-9"
    assert check_refs(tmp_path, t) == ["s/a.py:4", "b.py:1", "s/a.py:2-9"]


def test_reload_mid_answer_can_pick_up_where_it_was(w):
    async def go():
        await w.engine.ask(w.rid, "HANG")
        while not w.of("delta"):
            await asyncio.sleep(0.05)
        assert w.engine.partial(w.rid) == "开始"
        w.engine.cancel(w.rid)
        await w.engine.wait(w.rid)
    asyncio.run(go())
    assert w.engine.partial(w.rid) is None


def test_every_delta_says_where_it_belongs(w):
    asyncio.run(w.ask("CARD"))
    text = ""
    for d in w.of("delta"):
        assert d["at"] == len(text)
        text += d["text"]
    assert text.strip() == w.of("done")[0]["text"]


def test_offsets_count_like_the_browser_does(w):
    buf = []
    w.engine._emit(w.rid, 1, buf, "👉 看")
    w.engine._emit(w.rid, 1, buf, "这里")
    assert [d["at"] for d in w.of("delta")] == [0, 4]   # JS 的 "👉 看".length 是 4


def test_old_step_still_gets_what_came_before(w):
    w.store.add_event(w.rid, Event(1, "claude", "s", "user_prompt", text="最早的要求", raw_offset=1))
    row = w.store.add_event(w.rid, Event(2, "claude", "s", "tool_call", text="x", tool="Edit", call_id="k", raw_offset=2))
    for i in range(450):
        w.store.add_event(w.rid, Event(10 + i, "claude", "s", "assistant_text", text="后来", raw_offset=10 + i))
    asyncio.run(w.ask("讲讲", step_event_id=row["id"]))
    assert "最早的要求" in w.calls()[0]["prompt"]


def test_a_refused_read_does_not_end_the_answer(w):
    asyncio.run(w.ask("DENIED"))
    [done] = w.of("done")
    assert done["text"] == "你好 a.py:1 ghost.py:9" and not done["meta"].get("error")
