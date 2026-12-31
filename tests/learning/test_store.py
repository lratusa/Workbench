import pytest

from teach_me.events import Event
from teach_me.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "t.db")


@pytest.fixture
def rid(store, tmp_path):
    return store.add_repo(tmp_path)["id"]


def ev(ts=1.0, kind="tool_call", offset=0, call_id="c", files=(), **kw):
    kw.setdefault("tool", "Edit")
    return Event(ts, "claude", "s", kind, files=list(files), call_id=call_id, raw_file="f", raw_offset=offset, **kw)


def test_repo_added_once(store, tmp_path):
    a, b = store.add_repo(tmp_path), store.add_repo(str(tmp_path) + "\\")
    assert a["id"] == b["id"] and len(store.repos()) == 1
    assert store.repo("nope") is None


def test_event_not_stored_twice(store, rid):
    row = store.add_event(rid, ev(files=["a.py"], tool="Edit"))
    assert row["files"] == ["a.py"] and row["id"]
    assert store.add_event(rid, ev(files=["a.py"], tool="Edit")) is None
    assert store.add_event(rid, ev(kind="turn_end", call_id=None)) and store.add_event(rid, ev(kind="turn_end", call_id=None)) is None


def test_events_are_latest_by_time_in_order(store, rid):
    for i, ts in enumerate([5, 1, 9, 3]):
        store.add_event(rid, ev(ts=ts, offset=i))
    assert [e["ts"] for e in store.events(rid, limit=3)] == [3, 5, 9]


def test_events_filter_by_session_and_text(store, rid):
    store.add_event(rid, ev(text="run pytest", offset=1))
    store.add_event(rid, ev(text="100% done", offset=2))
    assert len(store.events(rid, text="pytest")) == 1
    assert len(store.events(rid, text="%")) == 1
    assert store.events(rid, session_id="other") == []


def test_state_survives_reopen(tmp_path):
    s = Store(tmp_path / "t.db")
    rid = s.add_repo(tmp_path)["id"]
    m = s.add_message(rid, "user", "你好", meta={"step": 3})
    s.add_card(rid, m["id"], "diagram", {"mermaid": "graph TD"})
    s.set_tutor_session(rid, "sid")
    s = Store(tmp_path / "t.db")
    assert s.messages(rid)[0]["text"] == "你好" and s.messages(rid)[0]["meta"] == {"step": 3}
    assert s.cards(rid)[0]["payload"] == {"mermaid": "graph TD"}
    assert s.tutor_session(rid) == "sid"


@pytest.mark.parametrize("order", ["call first", "change first"])
def test_file_change_linked_to_the_step_that_made_it(store, rid, tmp_path, order):
    path = str(tmp_path / "a.py")
    call = ev(ts=100, call_id="t1", files=[path.replace("\\", "/").upper()])
    change = Event(103, "git", "", "file_change", files=[path], raw_file=path, raw_offset=9)
    for e in (call, change) if order == "call first" else (change, call):
        store.add_event(rid, e)
    [row] = store.link_file_changes(rid, since=0)
    assert (row["kind"], row["step_call_id"]) == ("file_change", "t1")
    assert store.link_file_changes(rid, since=0) == []


def test_unrelated_or_late_change_not_linked(store, rid, tmp_path):
    store.add_event(rid, ev(ts=100, files=[str(tmp_path / "a.py")]))
    store.add_event(rid, Event(150, "git", "", "file_change", files=[str(tmp_path / "a.py")], raw_offset=1))
    store.add_event(rid, Event(101, "git", "", "file_change", files=[str(tmp_path / "b.py")], raw_offset=2))
    assert store.link_file_changes(rid, since=0) == []


def test_answers_cut_off_by_a_restart_are_marked(tmp_path):
    s = Store(tmp_path / "t.db")
    rid = s.add_repo(tmp_path)["id"]
    s.add_message(rid, "assistant", "", {"running": True})
    s.add_message(rid, "assistant", "ok", {"bad_refs": []})
    s.mark_interrupted()
    a, b = s.messages(rid)
    assert a["meta"] == {"stopped": True} and b["meta"] == {"bad_refs": []}


def test_change_goes_to_the_agent_that_wrote_not_the_one_that_read(store, rid, tmp_path):
    p = str(tmp_path / "a.py")
    store.add_event(rid, ev(ts=94, call_id="edit", offset=1, files=[p]))
    store.add_event(rid, ev(ts=101, call_id="read", offset=2, files=[p], tool="Read"))
    store.add_event(rid, Event(100, "git", "", "file_change", files=[p], raw_offset=3))
    assert store.link_file_changes(rid, since=0)[0]["step_call_id"] == "edit"


def test_linking_stays_fast_with_a_long_history(store, rid, tmp_path):
    import time
    rows = [(rid, i, "claude", "s", "tool_call", "", '["x.py"]', f"c{i}", "Edit", "f", i) for i in range(60_000)]
    with store._lock, store._db:
        store._db.executemany("INSERT INTO events(repo_id,ts,source,session_id,kind,text,files,call_id,tool,raw_file,raw_offset) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
    for i in range(50):
        store.add_event(rid, Event(59_000 + i, "git", "", "file_change", files=[str(tmp_path / "y.py")], raw_offset=i))
    t = time.process_time()
    store.link_file_changes(rid, since=0)
    assert time.process_time() - t < 0.8


def test_paging_back_through_events(store, rid):
    for i in range(10):
        store.add_event(rid, ev(ts=i // 2, offset=i))   # 时间两两相同
    page, seen = store.events(rid, limit=3), []
    while page:
        seen = [e["id"] for e in page] + seen
        page = store.events(rid, limit=3, before=(page[0]["ts"], page[0]["id"]))
    assert seen == list(range(1, 11))
