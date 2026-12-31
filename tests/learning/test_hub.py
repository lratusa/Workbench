import asyncio
import json
import time
from datetime import datetime, timezone

import pytest

from teach_me.hub import Hub
from teach_me.store import Store


@pytest.fixture
def world(tmp_path):
    repo, home = tmp_path / "repo", tmp_path / "home"
    repo.mkdir()
    (repo / "a.py").write_text("1\n")
    store = Store(tmp_path / "t.db")
    hub = Hub(store, home, exclude=tmp_path / "data")
    return hub, store, store.add_repo(repo)["id"], repo, home


def line(cwd, text, sid, **kw):
    return json.dumps({"type": "assistant", "cwd": str(cwd), "sessionId": sid,
                       "timestamp": datetime.now(timezone.utc).isoformat(),
                       "message": {"role": "assistant", "content": [{"type": "text", "text": text}], **kw}}) + "\n"


def log(home, sid):
    p = home / f".claude/projects/x/{sid}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def texts(rows):
    return [r["text"] for r in rows if r["kind"] == "assistant_text"]


def test_backlog_then_new_lines(world):
    hub, _, rid, repo, home = world
    f = log(home, "s1")
    f.write_text(line(repo, "旧的", "s1"), encoding="utf-8")
    assert texts(hub.poll_logs(rid)) == ["旧的"]
    with f.open("a", encoding="utf-8") as h:
        h.write(line(repo, "新的", "s1"))
    assert texts(hub.poll_logs(rid)) == ["新的"]
    assert hub.poll_logs(rid) == []


def test_two_sessions_interleave_and_are_labelled(world):
    hub, _, rid, repo, home = world
    log(home, "s1").write_text(line(repo, "A", "s1"), encoding="utf-8")
    log(home, "s2").write_text(line(repo, "B", "s2"), encoding="utf-8")
    assert {(r["session_id"], r["text"]) for r in hub.poll_logs(rid)} == {("s1", "A"), ("s2", "B")}


def test_session_started_later_is_found(world):
    hub, _, rid, repo, home = world
    hub.poll_logs(rid)
    log(home, "s9").write_text(line(repo, "来了", "s9"), encoding="utf-8")
    hub._watch[rid].next_discovery = 0
    assert texts(hub.poll_logs(rid)) == ["来了"]


def test_old_session_only_when_nothing_recent_or_followed(world):
    import os
    hub, _, rid, repo, home = world
    for sid, age in (("new", 0), ("old", 86400)):
        log(home, sid).write_text(line(repo, sid, sid), encoding="utf-8")
        os.utime(log(home, sid), (time.time() - age,) * 2)
    assert texts(hub.poll_logs(rid)) == ["new"]
    assert [s["session_id"] for s in hub.sessions(rid)] == ["new", "old"]
    hub.follow(rid, "old")
    assert texts(hub.poll_logs(rid)) == ["old"]


def test_file_change_attached_to_step(world):
    hub, store, rid, repo, home = world
    hub.poll_files(rid)
    rec = json.loads(line(repo, "", "s1"))
    rec["message"]["content"] = [{"type": "tool_use", "id": "t1", "name": "Edit", "input": {"file_path": str(repo / "a.py")}}]
    log(home, "s1").write_text(json.dumps(rec) + "\n", encoding="utf-8")
    (repo / "a.py").write_text("2\n")
    hub.poll_logs(rid)
    hub.poll_files(rid)
    [change] = [e for e in store.events(rid) if e["kind"] == "file_change"]
    assert change["step_call_id"] == "t1" and "+2" in change["diff"]


def test_slow_file_scan_does_not_hold_up_the_log(world, monkeypatch):
    hub, _, rid, repo, home = world
    monkeypatch.setattr(hub, "poll_files", lambda r: time.sleep(4) or [])

    async def go():
        q = hub.subscribe(rid)
        log(home, "s1").write_text(line(repo, "快", "s1"), encoding="utf-8")
        t = time.monotonic()
        while (await asyncio.wait_for(q.get(), 8))["type"] != "event":
            pass
        assert time.monotonic() - t < 3
        await hub.close()
    asyncio.run(go())


def test_one_bad_record_does_not_lose_the_rest(world, monkeypatch):
    from teach_me.sources import claude
    hub, _, rid, repo, home = world
    real = claude.parse

    def picky(rec, *a):
        if "坏" in json.dumps(rec, ensure_ascii=False):
            raise ValueError("bad")
        return real(rec, *a)
    monkeypatch.setattr(claude, "parse", picky)
    log(home, "s1").write_text("".join(line(repo, t, "s1") for t in ("一", "坏", "三")), encoding="utf-8")
    assert texts(hub.poll_logs(rid)) == ["一", "三"]


def test_unstorable_text_does_not_lose_the_rest(world):
    hub, _, rid, repo, home = world
    log(home, "s1").write_text("".join(line(repo, t, "s1") for t in ("一", "\ud83d", "三")), encoding="utf-8")
    got = texts(hub.poll_logs(rid))
    assert got[0] == "一" and got[-1] == "三"


def test_new_line_reaches_subscriber_and_viewers_are_counted(world):
    hub, _, rid, repo, home = world

    async def go():
        assert not hub.has_viewers(rid)
        q = hub.subscribe(rid)
        assert hub.has_viewers(rid)
        log(home, "s1").write_text(line(repo, "实时", "s1"), encoding="utf-8")
        while True:
            m = await asyncio.wait_for(q.get(), 8)
            if m["type"] == "event" and m["data"]["text"] == "实时":
                break
        hub.unsubscribe(rid, q)
        assert not hub.has_viewers(rid)
        await hub.close()
    asyncio.run(go())


def test_one_failing_poll_does_not_stop_the_loop(world, monkeypatch):
    hub, _, rid, repo, home = world
    real, calls = hub.poll_logs, []

    def flaky(r):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(r)
    monkeypatch.setattr(hub, "poll_logs", flaky)

    async def go():
        q = hub.subscribe(rid)
        assert (await asyncio.wait_for(q.get(), 5))["type"] == "watch_error"
        log(home, "s1").write_text(line(repo, "还活着", "s1"), encoding="utf-8")
        while (await asyncio.wait_for(q.get(), 8))["type"] != "event":
            pass
        await hub.close()
    asyncio.run(go())


def test_turn_end_callback_only_for_fresh_turns(world):
    hub, _, rid, repo, home = world
    seen = []

    async def cb(repo_id, session_id):
        seen.append(session_id)
    hub.on_turn_end = cb
    old = json.loads(line(repo, "x", "s1", stop_reason="end_turn"))
    old["timestamp"] = "2020-01-01T00:00:00Z"
    log(home, "s1").write_text(json.dumps(old) + "\n", encoding="utf-8")
    log(home, "s2").write_text(line(repo, "y", "s2", stop_reason="end_turn"), encoding="utf-8")

    async def go():
        q = hub.subscribe(rid)
        for _ in range(4):
            await asyncio.wait_for(q.get(), 8)
        await asyncio.sleep(0.1)
        await hub.close()
    asyncio.run(go())
    assert seen == ["s2"]
