import asyncio
import time

import pytest

from teach_me.config import Config
from teach_me.digest import Digester
from teach_me.events import Event
from teach_me.store import Store


class FakeHub:
    def __init__(self, viewers=True, language="zh-CN"):
        self.viewers, self.language, self.sent = viewers, language, []

    def viewer_language(self, rid):
        return self.language

    def has_viewers(self, rid):
        return self.viewers

    def publish(self, rid, t, d):
        self.sent.append((t, d))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    s.rid = s.add_repo(tmp_path)["id"]
    return s


def turn(store, n, sid="s1", tool=True):
    base = time.time() - 100 + n * 10
    rows = [Event(base, "claude", sid, "user_prompt", text=f"任务{n}", raw_offset=n * 10)]
    if tool:
        rows.append(Event(base + 1, "claude", sid, "tool_call", text=f"改文件{n}", tool="Edit", call_id=f"c{n}", raw_offset=n * 10 + 1))
    rows.append(Event(base + 2, "claude", sid, "turn_end", raw_offset=n * 10 + 2))
    for e in rows:
        store.add_event(store.rid, e)


def digester(store, hub, cap=40, reply="改了登录"):
    d = Digester(Config(digest_daily_cap=cap), store, hub)
    d.prompts = []

    async def fake(prompt):
        d.prompts.append(prompt)
        if isinstance(reply, Exception):
            raise reply
        return reply
    d.summarize = fake
    return d


def run(d, store, sid="s1"):
    asyncio.run(d.on_turn_end(store.rid, sid))


def digests(store):
    return [e for e in store.events(store.rid) if e["kind"] == "digest"]


def test_digest_covers_only_the_last_turn(store):
    turn(store, 1)
    turn(store, 2)
    hub = FakeHub()
    d = digester(store, hub)
    run(d, store)
    assert "改文件2" in d.prompts[0] and "改文件1" not in d.prompts[0]
    [row] = digests(store)
    assert (row["text"], row["session_id"], row["source"]) == ("改了登录", "s1", "teach") and hub.sent == [("event", row)]


def test_same_turn_summarised_once(store):
    turn(store, 1)
    d = digester(store, FakeHub())
    run(d, store)
    run(d, store)
    assert len(d.prompts) == 1


def test_no_digest_without_viewers_or_without_work(store):
    turn(store, 1, tool=False)
    d = digester(store, FakeHub())
    run(d, store)
    turn(store, 2)
    d2 = digester(store, FakeHub(viewers=False))
    run(d2, store)
    assert d.prompts == d2.prompts == []


def test_daily_cap(store):
    d = digester(store, FakeHub(), cap=1)
    turn(store, 1)
    run(d, store)
    turn(store, 2)
    run(d, store)
    assert len(d.prompts) == 1


def test_failure_is_shown_not_raised(store):
    turn(store, 1)
    hub = FakeHub()
    run(digester(store, hub, reply=RuntimeError("limit")), store)
    assert digests(store) == [] and hub.sent[0][0] == "watch_error" and "limit" in hub.sent[0][1]["text"]


def test_digest_sees_whole_edits(store):
    base = time.time() - 50
    for i, e in enumerate([Event(base, "claude", "s1", "tool_call", text="x" * 900 + "关键改动", tool="Edit", files=["a.py"], call_id="c"),
                           Event(base + 1, "claude", "s1", "turn_end")]):
        e.raw_offset = i
        store.add_event(store.rid, e)
    d = digester(store, FakeHub())
    run(d, store)
    assert "关键改动" in d.prompts[0]


def test_digest_follows_the_reader_and_keeps_the_log_verbatim(store):
    asked = []
    for n, tag in enumerate(("en", "zh-CN"), 1):
        turn(store, n)
        d = digester(store, FakeHub(language=tag))
        run(d, store)
        asked += d.prompts
    assert "in English" in asked[0] and "用中文写" not in asked[0] and "改文件1" in asked[0]
    assert "用中文写" in asked[1] and "改文件2" in asked[1]
