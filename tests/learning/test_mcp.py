import pytest

from teach_me.events import Event
from teach_me.mcp import TurnContext, handle
from teach_me.store import Store


@pytest.fixture
def ctx(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src/a.py").write_text("".join(f"line{i}\n" for i in range(1, 201)), encoding="utf-8")
    (repo / ".env").write_text("X=1")
    store = Store(tmp_path / "t.db")
    rid = store.add_repo(repo)["id"]
    sent = []
    return TurnContext(rid, str(repo), 5, store, lambda t, d: sent.append((t, d))), store, rid, sent


def call(ctx, name, **args):
    r = handle(ctx, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
    return r["content"][0]["text"], bool(r.get("isError"))


def test_handshake(ctx):
    c = ctx[0]
    assert handle(c, {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})["result"]["protocolVersion"] == "2025-06-18"
    assert {t["name"] for t in handle(c, {"id": 2, "method": "tools/list"})["result"]["tools"]} == {"draw", "cite", "get_events", "set_learning_map", "ask_check", "grade_check", "record_signal", "save_sheet"}
    assert handle(c, {"method": "notifications/initialized"}) is None
    assert "error" in handle(c, {"id": 3, "method": "what/ever"})


def test_cite_returns_and_stores_lines(ctx):
    c, store, rid, sent = ctx
    text, err = call(c, "cite", path="src/a.py", start=3, end=4)
    [card] = store.cards(rid)
    assert not err and "3\tline3" in text and "4\tline4" in text and "line5" not in text
    assert card["payload"] == {"path": "src/a.py", "start": 3, "end": 4, "text": "line3\nline4"} and card["message_id"] == 5
    assert f"card #{card['id']}" in text and sent == [("card", card)]


@pytest.mark.parametrize("args", [
    dict(path="src/a.py", start=199, end=205), dict(path="src/a.py", start=0, end=2), dict(path="src/a.py", start=5, end=4),
    dict(path="src/a.py", start=1, end=150), dict(path="nope.py", start=1, end=1), dict(path=".env", start=1, end=1),
    dict(path="../t.db", start=1, end=1), dict(path="src", start=1, end=1), dict(path="src/a.py")])
def test_bad_cite_is_a_tool_error_and_stores_nothing(ctx, args):
    c, store, rid, _ = ctx
    assert call(c, "cite", **args)[1] and store.cards(rid) == []


def test_draw_drops_bad_node_refs_and_reports_them(ctx):
    c, store, rid, _ = ctx
    text, err = call(c, "draw", title="t", mermaid="flowchart TD\n A-->B", node_refs={"A": "src/a.py:3", "B": "src/zzz.py:1"})
    assert not err and "B" in text and "src/zzz.py:1" in text
    assert store.cards(rid)[0]["payload"] == {"title": "t", "mermaid": "flowchart TD\n A-->B", "node_refs": {"A": "src/a.py:3"}}


def test_draw_strips_code_fence(ctx):
    c, store, rid, _ = ctx
    call(c, "draw", title="t", mermaid="```mermaid\nflowchart TD\n A-->B\n```", node_refs={})
    assert store.cards(rid)[0]["payload"]["mermaid"] == "flowchart TD\n A-->B"


def test_get_events(ctx):
    c, store, rid, _ = ctx
    store.add_event(rid, Event(1, "codex", "s1", "tool_call", text="pytest -q", tool="命令", call_id="k"))
    row = store.add_event(rid, Event(2, "codex", "s1", "tool_result", text="3 failed " + "x" * 2000, call_id="k"))
    text, _ = call(c, "get_events")
    assert "pytest -q" in text and "codex" in text and len(text) < 1500
    assert "x" * 2000 in call(c, "get_events", event_id=row["id"])[0]
    assert "没有" in call(c, "get_events", text="zzz")[0]


def test_unknown_tool(ctx):
    assert call(ctx[0], "rm")[1]
