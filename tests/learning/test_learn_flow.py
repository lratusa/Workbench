import json
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from teach_me import mcp, prompts
from teach_me.config import Config
from teach_me.events import Event
from teach_me.learn import Learner
from teach_me.server import create_app
from test_learn_tools import GOOD

FAKE = [sys.executable, str(Path(__file__).with_name("fake_claude.py"))]


class World:
    def __init__(self, client, app, rid, log):
        self.c, self.app, self.rid, self.log = client, app, rid, log
        self.learner = Learner(app.state.store, rid)

    def post(self, path, **body):
        return self.c.post(f"/api/repos/{self.rid}{path}", json=body)

    def get(self, path):
        return self.c.get(f"/api/repos/{self.rid}{path}").json()

    def idle(self):
        end = time.time() + 30
        while self.app.state.engine.busy(self.rid):
            assert time.time() < end
            time.sleep(0.02)

    def ask(self, text="你好"):
        assert self.post("/ask", text=text).status_code == 200
        self.idle()

    def prompts(self):
        return [json.loads(x)["prompt"] for x in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def map(self):
        self.learner.set_map(GOOD["levels"], GOOD["reading"], GOOD["concepts"])


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    app = create_app(Config(claude_cmd=FAKE), data_dir=tmp_path / "data", home=tmp_path / "home")
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo/a.py").write_text("1\n")
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield World(c, app, c.post("/api/repos", json={"path": str(tmp_path / "repo")}).json()["id"], tmp_path / "fake.log")


def test_workbench_language_is_per_turn_and_never_rewrites_user_input(w):
    original = "打开待答问题 / Send"
    for pref in ("en", "zh-CN", "en injected text"):
        w.c.headers.update({"X-Workbench-Language": pref})
        w.ask(original)
    runs = [json.loads(line) for line in w.log.read_text(encoding="utf8").splitlines()]
    systems = [r["argv"][r["argv"].index("--system-prompt") + 1] for r in runs]
    assert "in English" in systems[0] and "用中文给" not in systems[0]
    assert "用中文给" in systems[1] and systems[2] == systems[1]
    assert all("injected text" not in t for t in systems)
    assert [m["text"] for m in w.get("/state")["messages"] if m["role"] == "user"] == [original] * 3
    assert all(p.endswith(original) for p in w.prompts())
    # --resume keeps the first system prompt, so every turn has to carry the choice itself.
    assert ["will see this turn in English" in p for p in w.prompts()] == [True, False, False]
    assert ["给用户看的内容都用中文" in p for p in w.prompts()] == [False, True, True]


def test_workbench_localizes_learning_actions_and_probes(w):
    w.c.headers["X-Workbench-Language"] = "en"
    assert w.post("/learn/map").status_code == 200
    w.idle()
    assert "名称用中文" not in w.prompts()[-1]
    assert w.get("/state")["messages"][0]["text"] == "Build a learning map"
    w.map()
    assert w.post("/learn/teach", concept="c1").status_code == 200
    assert "in your own words" in w.learner.probes()[-1]["question"]


def test_english_prompts_have_no_chinese_instructions(w):
    """A Chinese user prompt under an English system prompt makes the tutor drift back to Chinese."""
    han = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")
    concept = {"key": "c1", "name": "Queue", "state": "shaky",
               "evidence": [{"result": "wrong", "note": "Why?", "quote": "Because"}]}
    probe = {"question": "Why?", "expected": "", "confidence": 3, "answer": "No idea", "kind": "teach"}
    event = {"id": 1, "ts": 1.0, "source": "claude", "session_id": "s1", "kind": "tool_call", "tool": "Edit",
             "files": [], "text": "edit", "diff": "", "call_id": None}

    class Known:
        rid = "r"
        store = SimpleNamespace(concepts=lambda rid: [concept], shared_concepts=lambda rid: [concept],
                                events=lambda *a, **k: [event])

    overview = {"has_map": True, "level": 2, "concepts": [{**concept, "state": state} for state in prompts.STATES]}

    def everything():
        yield prompts.pick("TUTOR").format(repo="demo")
        yield prompts.pick("REPLY_IN")
        yield prompts.map_prompt(Known)
        yield prompts.sheet_prompt(concept)
        yield prompts.sheet_prompt({**concept, "evidence": []})
        yield prompts.step_prompt(Known.store, "r", event, "What is this?")
        yield prompts.digest_prompt("edit")
        yield prompts.pick("DIGEST_SYSTEM")
        yield prompts.pick("TEACH_Q").format(name="Queue")
        yield prompts.pick("PREDICT_Q")
        for state in prompts.STATES:
            yield prompts.quiz_prompt({**concept, "state": state})
        for sure in prompts.SURE:
            for events in ([], [event]):
                yield prompts.grade_prompt({**probe, "confidence": sure}, concept if events else None, events)
        for mode in ("chat", "answer", "quiz"):
            for may_ask in (True, False):
                yield prompts.learning_block(overview, mode, may_ask, {"question": "Why?"})

    chinese = list(everything())
    token = prompts.language.set("en")
    try:
        english = list(everything())
    finally:
        prompts.language.reset(token)
    assert all(han.search(text) for text in chinese)
    assert [text for text in english if han.search(text)] == []
    assert not any(re.search(r"\{\w+\}", text) for text in chinese + english)
    # The answer has not been judged yet when this goes out.
    assert not any("were very sure but wrong" in text for text in english)
    # Tool names are part of the protocol in both languages.
    for a, b in zip(chinese, english, strict=True):
        names = r"\b(?:set_learning_map|ask_check|grade_check|record_signal|save_sheet)\b"
        assert set(re.findall(names, a)) == set(re.findall(names, b)), b


def test_cadence(w):
    w.map()
    for _ in range(4):
        w.ask()
    assert [prompts.ASK_NOW in p for p in w.prompts()] == [False, False, False, True]
    w.learner.open_probe(1, "c1", "check", "q", "e")
    w.learner.skip(w.learner.probes()[-1]["id"])
    w.ask()
    assert prompts.ASK_NOW not in w.prompts()[-1]


def test_open_probe_holds_back_the_next_one(w):
    w.map()
    w.learner.open_probe(1, "c1", "check", "q", "e")
    for _ in range(5):
        w.ask()
    assert not any(prompts.ASK_NOW in p for p in w.prompts())


def test_no_probe_when_switched_off(w):
    w.map()
    assert w.post("/learn/probing", on=False).status_code == 200
    for _ in range(5):
        w.ask()
    assert not any(prompts.ASK_NOW in p for p in w.prompts()) and w.get("/learn")["probing"] is False


def test_no_learning_talk_before_there_is_a_map(w):
    for _ in range(5):
        w.ask()
    assert all(p == prompts.REPLY_IN + "你好" for p in w.prompts())
    for path in ("/learn/quiz", "/learn/teach"):
        assert w.post(path).status_code == 409


def test_learning_rules_reach_a_resumed_session(w):
    w.ask()
    w.map()
    w.ask()
    assert "c1" in w.prompts()[1] and "record_signal" in w.prompts()[1] and w.prompts()[1].endswith("你好")


def test_map_turn_offers_old_keys(w):
    w.map()
    w.post("/learn/map")
    w.idle()
    assert "c9" in w.prompts()[-1] and "set_learning_map" in w.prompts()[-1]


def test_quiz_picks_the_next_concept_or_the_given_one(w):
    w.map()
    w.post("/learn/quiz")
    w.idle()
    w.post("/learn/quiz", concept="c3")
    w.idle()
    a, b = w.prompts()
    assert "概念1" in a and "概念3" in b and "ask_check" in a
    assert w.post("/learn/quiz", concept="zz").status_code == 404
    assert [m["text"] for m in w.get("/state")["messages"] if m["role"] == "user"] == ["考考我：概念1", "考考我：概念3"]


def test_teach_back_needs_no_model_call(w):
    w.map()
    p = w.post("/learn/teach", concept="c2").json()
    assert "概念2" in p["question"] and p["status"] == "open" and w.prompts() == []
    assert w.get("/state")["messages"][-1]["id"] == p["message_id"]


def test_answer_turn_carries_question_expected_and_confidence(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "入口在哪？", "在 a.py")
    assert w.post(f"/probes/{p['id']}/answer", text="在 b.py", confidence=3).status_code == 200
    w.idle()
    [sent] = w.prompts()
    assert all(x in sent for x in ("入口在哪？", "在 a.py", "在 b.py", "很有把握", "grade_check"))
    m = [m for m in w.get("/state")["messages"] if m["role"] == "user"][-1]
    assert m["text"] == "在 b.py" and m["meta"]["probe"] == p["id"]


def test_ungraded_answer_can_be_judged_again(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    w.post(f"/probes/{p['id']}/answer", text="QUOTA", confidence=1)
    w.idle()
    [seen] = w.get("/state")["probes"]
    assert seen["status"] == "answered" and seen["answer"] == "QUOTA" and "expected" not in seen
    assert w.post(f"/probes/{p['id']}/regrade").status_code == 200
    w.idle()
    assert len(w.prompts()) == 2


def test_answer_while_busy_409_keeps_probe_open(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    w.post("/ask", text="HANG")
    assert w.post(f"/probes/{p['id']}/answer", text="x", confidence=1).status_code == 409
    assert w.learner.probe(p["id"])["status"] == "open"
    w.post("/cancel")
    w.idle()


@pytest.mark.parametrize("body,code", [({"text": "x"}, 422), ({"text": "x", "confidence": 4}, 422), ({"text": " ", "confidence": 1}, 400)])
def test_answer_needs_text_and_confidence(w, body, code):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    assert w.post(f"/probes/{p['id']}/answer", **body).status_code == code


def test_skip_then_answer_409_and_unknown_404(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    assert w.post(f"/probes/{p['id']}/skip").json()["expected"] == "e"
    assert w.post(f"/probes/{p['id']}/answer", text="x", confidence=1).status_code == 409
    assert w.post("/probes/999/skip").status_code == 404


def test_prediction_waits_for_the_agent(w):
    assert w.post("/learn/predict").status_code == 409   # 没有 agent 在干活
    store, now = w.app.state.store, time.time()
    store.add_event(w.rid, Event(now - 5, "claude", "s", "tool_call", tool="Edit", text="old", files=["a.py"], call_id="1", raw_offset=1))
    p = w.post("/learn/predict").json()
    assert w.post(f"/probes/{p['id']}/answer", text="会改 a.py", confidence=2).status_code == 200
    assert w.prompts() == [] and w.post(f"/probes/{p['id']}/regrade").status_code == 409
    store.add_event(w.rid, Event(time.time() + 1, "claude", "s", "tool_call", tool="Read", text="reading", files=["z.py"], call_id="2", raw_offset=2))
    assert w.post(f"/probes/{p['id']}/regrade").status_code == 409
    store.add_event(w.rid, Event(time.time() + 2, "claude", "s", "tool_call", tool="Edit", text="new", files=["b.py"], call_id="3", raw_offset=3))
    assert w.post(f"/probes/{p['id']}/regrade").status_code == 200
    w.idle()
    assert "b.py" in w.prompts()[0] and "会改 a.py" in w.prompts()[0] and "old" not in w.prompts()[0]


def test_open_probe_state_hides_expected(w):
    w.map()
    w.learner.open_probe(1, "c1", "check", "q", "秘密答案")
    assert "秘密答案" not in w.c.get(f"/api/repos/{w.rid}/state").text


def test_sheet_turn_and_read_back(w):
    w.map()
    w.post("/learn/sheet", concept="c1")
    w.idle()
    assert "save_sheet" in w.prompts()[0]
    assert w.c.get(f"/api/repos/{w.rid}/learn/sheet/c1").status_code == 404
    w.learner.save_sheet("c1", {"one_line": "一"})
    assert w.get("/learn/sheet/c1")["one_line"] == "一"


def test_turn_context_matches_the_mode(w, monkeypatch):
    seen, real = [], mcp.TurnContext

    def spy(*a, **k):
        seen.append(real(*a, **k))
        return seen[-1]
    monkeypatch.setattr("teach_me.engine.TurnContext", spy)
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    w.post(f"/probes/{p['id']}/answer", text="答", confidence=1)
    w.idle()
    w.post("/learn/map")
    w.idle()
    w.post("/learn/quiz")
    w.idle()
    assert [(c.probe_id, c.may_ask, c.may_map) for c in seen] == [(p["id"], False, False), (None, False, True), (None, True, False)]
    assert seen[0].user_text == "答"


def test_export_goes_through_dsum(w, monkeypatch):
    got = []
    monkeypatch.setattr("teach_me.server.add_card", lambda cmd, project, q, a: got.append((project, q, a)) or "已加入回考队列：abc")
    assert w.post("/learn/export", q="问", a="答").json() == {"text": "已加入回考队列：abc"}
    assert got == [("repo", "问", "答")]


def test_first_turn_after_building_a_map_has_no_question(w):
    for _ in range(4):
        w.ask()
    time.sleep(0.01)
    w.map()
    w.ask()
    assert prompts.ASK_NOW not in w.prompts()[-1]


def test_open_question_blocks_new_ones_and_tells_the_tutor(w):
    w.map()
    w.learner.open_probe(1, "c1", "check", "入口在哪？", "秘密答案")
    for path in ("/learn/quiz", "/learn/teach"):
        r = w.post(path)
        assert r.status_code == 409 and "没答" in r.json()["detail"]
    w.ask("入口是不是 main？")
    assert "入口在哪？" in w.prompts()[-1] and "不要透露" in w.prompts()[-1]


def test_answer_turn_does_not_forbid_the_retry(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    w.post(f"/probes/{p['id']}/answer", text="x", confidence=1)
    w.idle()
    assert prompts.DONT_ASK not in w.prompts()[-1]


def test_button_text_is_not_the_users_words(w, monkeypatch):
    seen, real = [], mcp.TurnContext
    monkeypatch.setattr("teach_me.engine.TurnContext", lambda *a, **k: seen.append(real(*a, **k)) or seen[-1])
    w.map()
    w.post("/ask", text="给我讲讲「概念1」", canned=True)
    w.idle()
    w.ask("我自己问的")
    w.post("/learn/quiz")
    w.idle()
    assert [c.user_text for c in seen] == ["", "我自己问的", ""]


def test_prediction_sees_edits_made_by_commands_but_not_much_later_ones(w):
    store, now = w.app.state.store, time.time()
    store.add_event(w.rid, Event(now, "codex", "s", "tool_call", tool="命令", text="x", call_id="1", raw_offset=1))
    p = w.post("/learn/predict").json()
    w.post(f"/probes/{p['id']}/answer", text="会改 a.py", confidence=2)
    store.add_event(w.rid, Event(now + 7200, "git", "", "file_change", text="修改 z.py", files=["z.py"], raw_offset=2))
    assert w.post(f"/probes/{p['id']}/regrade").status_code == 409
    store.add_event(w.rid, Event(time.time() + 3, "git", "", "file_change", text="修改 a.py", files=["a.py"], raw_offset=3))
    assert w.post(f"/probes/{p['id']}/regrade").status_code == 200
    w.idle()
    assert "修改 a.py" in w.prompts()[0] and "z.py" not in w.prompts()[0]


def test_judging_again_does_not_repeat_the_answer_in_chat(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    w.post(f"/probes/{p['id']}/answer", text="我的答案", confidence=1)
    w.idle()
    w.post(f"/probes/{p['id']}/regrade")
    w.idle()
    assert [m["text"] for m in w.get("/state")["messages"] if m["role"] == "user"] == ["我的答案", "再判一次"]
    assert "我的答案" in w.prompts()[-1]


def test_void_route(w):
    w.map()
    p = w.learner.open_probe(1, "c1", "check", "q", "e")
    w.learner.answer(p["id"], "x", 3)
    assert w.post(f"/probes/{p['id']}/void").status_code == 409
    w.learner.grade(p["id"], "wrong")
    assert w.post(f"/probes/{p['id']}/void").status_code == 200 and w.get("/learn")["gaps"] == []


def test_question_routes_stay_on_the_event_loop(w):
    """推送用的是 asyncio 队列，不能从线程池里放。"""
    import inspect
    paths = {f"/api/repos/{{rid}}{p}" for p in ("/learn/teach", "/learn/predict", "/probes/{probe_id}/skip", "/probes/{probe_id}/void")}
    found = [r for r in w.app.routes if getattr(r, "path", "") in paths]
    assert len(found) == 4 and all(inspect.iscoroutinefunction(r.endpoint) for r in found)
