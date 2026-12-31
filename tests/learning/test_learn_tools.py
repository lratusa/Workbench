import copy
import json

import pytest

from teach_me.learn import Learner
from teach_me.mcp import TurnContext, handle
from teach_me.store import Store


def concept(i, **kw):
    return {"key": f"c{i}", "name": f"概念{i}", "about": "说明", "layer": "L1", "level": min(i, 5), "core": i <= 5, "prereqs": [], **kw}


GOOD = {"levels": [{"goal": "g", "mistakes": "m", "practice": "p", "pass": "ok"}] * 5,
        "reading": [{"path": "a.py", "why": "入口", "focus": "1-2", "skip": "其余"}],
        "concepts": [concept(i) for i in range(1, 10)]}
SHEET = {"concept": "c1", "one_line": "一句话", "ideas": ["1", "2", "3"], "example": "例子", "ref": "a.py:1", "mistakes": ["x"],
         "checklist": ["y"], "tests": [{"q": "问", "a": "答"}]}


@pytest.fixture
def w(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo/a.py").write_text("one\ntwo\n")
    store, sent = Store(tmp_path / "t.db"), []
    rid = store.add_repo(tmp_path / "repo")["id"]
    ctx = TurnContext(rid, str(tmp_path / "repo"), 5, store, lambda t, d: sent.append((t, d)), user_text="入口 是什么？我没看懂", may_ask=True, may_map=True)
    ctx.sent, ctx.learner = sent, Learner(store, rid)
    return ctx


@pytest.fixture
def mapped(w):
    assert not call(w, "set_learning_map", **GOOD)[1]
    return w


def call(ctx, name, **args):
    r = handle(ctx, {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
    return r["content"][0]["text"], bool(r.get("isError"))


def test_map_is_saved_and_announced(mapped):
    o = mapped.learner.overview()
    assert len(o["concepts"]) == 9 and o["levels"][0]["goal"] == "g" and o["reading"][0]["path"] == "a.py"
    assert ("learn", {"map": True}) in mapped.sent


@pytest.mark.parametrize("change,word", [
    (lambda m: m.update(levels=m["levels"][:4]), "5"),
    (lambda m: m["concepts"].clear(), "8"),
    (lambda m: m["concepts"][2].update(core=False), "第 3 级"),
    (lambda m: [c.update(core=True) for c in m["concepts"]], "5 到 8"),
    (lambda m: m["concepts"][0].update(prereqs=["nope"]), "nope"),
    (lambda m: (m["concepts"][0].update(prereqs=["c2"]), m["concepts"][1].update(prereqs=["c1"])), "循环"),
    (lambda m: m["concepts"][1].update(key="c1"), "重复"),
    (lambda m: m["concepts"][0].update(layer="L9"), "L9"),
    (lambda m: m["concepts"][0].update(level=6), "level"),
    (lambda m: m["concepts"][0].pop("name"), "name"),
    (lambda m: m["reading"][0].update(path="ghost.py"), "ghost.py"),
    (lambda m: m["reading"][0].update(path="../x.py"), "x.py"),
])
def test_bad_map_rejected_with_reason(w, change, word):
    m = copy.deepcopy(GOOD)
    change(m)
    text, err = call(w, "set_learning_map", **m)
    assert err and word in text and not w.learner.overview()["has_map"]


def test_expected_answer_is_not_published(mapped):
    text, err = call(mapped, "ask_check", concept="c1", question="入口在哪？", expected="在 a.py 第一行")
    assert not err
    assert "a.py 第一行" not in json.dumps(mapped.sent, ensure_ascii=False)
    [p] = [d for t, d in mapped.sent if t == "probe"]
    assert p["question"] == "入口在哪？" and p["message_id"] == 5


def test_ask_check_rejections(mapped):
    assert "c99" in call(mapped, "ask_check", concept="c99", question="q", expected="答案在此")[0]
    assert call(mapped, "ask_check", concept="c1", question="是不是 答案在此？", expected="答案在此")[1]
    assert not call(mapped, "ask_check", concept="c1", question="q", expected="e")[1]
    assert call(mapped, "ask_check", concept="c1", question="q2", expected="e")[1]   # 一轮只出一题
    mapped.may_ask = False
    assert call(mapped, "ask_check", concept="c1", question="q", expected="e")[1]


def answered(ctx, key="c1", conf=2):
    p = ctx.learner.open_probe(5, key, "check", "q", "e")
    ctx.learner.answer(p["id"], "回答", conf)
    ctx.probe_id = p["id"]
    return p


def test_grade_records_and_retries(mapped):
    answered(mapped)
    text, err = call(mapped, "grade_check", result="partial", right=["a"], missing=["b"], vague=["c"], retry={"question": "再说 b", "expected": "b 是…"})
    assert not err
    probes = [d for t, d in mapped.sent if t == "probe"]
    assert [p["status"] for p in probes] == ["graded", "open"] and probes[1]["round"] == 1 and probes[1]["message_id"] == 5
    assert probes[0]["feedback"] == {"right": ["a"], "missing": ["b"], "vague": ["c"]}


def test_grade_rejections(mapped):
    assert call(mapped, "grade_check", result="right")[1]                 # 这一轮没有题
    answered(mapped)
    assert call(mapped, "grade_check", result="great")[1]
    assert not call(mapped, "grade_check", result="right", retry={"question": "q", "expected": "e"})[1]
    assert not [p for p in mapped.learner.probes() if p["status"] == "open"]    # 答对了就不再补问
    assert call(mapped, "grade_check", result="wrong")[1]                 # 只能判一次


def test_third_retry_is_dropped_but_grade_kept(mapped):
    p = answered(mapped)
    for _ in range(2):
        call(mapped, "grade_check", result="wrong", retry={"question": "再来", "expected": "e"})
        p = mapped.learner.probes()[-1]
        mapped.learner.answer(p["id"], "嗯", 2)
        mapped.probe_id = p["id"]
    text, err = call(mapped, "grade_check", result="wrong", retry={"question": "再来", "expected": "e"})
    assert not err and "2 次" in text and mapped.learner.probes()[-1]["status"] == "graded"


def test_prediction_needs_a_concept_when_graded(mapped):
    answered(mapped, key=None)
    assert call(mapped, "grade_check", result="right")[1]
    assert not call(mapped, "grade_check", result="right", concept="c2")[1]
    assert mapped.store.evidence(mapped.repo_id, "c2", False)


def test_signal_needs_the_users_own_words(mapped):
    assert call(mapped, "record_signal", concept="c1", signal="confused", quote="完全不懂")[1]
    assert call(mapped, "record_signal", concept="c1", signal="bored", quote="没看懂")[1]
    assert call(mapped, "record_signal", concept="c1", signal="asked", quote=" ")[1]
    assert not call(mapped, "record_signal", concept="c1", signal="asked", quote="入口是什么")[1]
    [e] = mapped.store.evidence(mapped.repo_id, "c1", False)
    assert (e["source"], e["result"], e["quote"]) == ("signal", "asked", "入口是什么")


def test_sheet(mapped):
    assert not call(mapped, "save_sheet", **SHEET)[1]
    assert mapped.learner.sheet("c1")["tests"] == [{"q": "问", "a": "答"}]
    for bad in ({"concept": "zz"}, {"ref": "a.py:99"}, {"ideas": ["1"]}, {"tests": []}, {"tests": [{"q": "问"}]}):
        assert call(mapped, "save_sheet", **{**SHEET, **bad})[1]


def test_wrong_shapes_are_reported_not_raised(mapped):
    for name, args in (("set_learning_map", {"levels": 1, "reading": "x", "concepts": ["a"]}), ("ask_check", {}),
                       ("save_sheet", {**SHEET, "tests": ["x"]}), ("record_signal", {"concept": "c1", "signal": "asked", "quote": 3})):
        assert call(mapped, name, **args)[1]


def test_map_only_in_a_map_turn(w):
    w.may_map = False
    assert call(w, "set_learning_map", **GOOD)[1]


def test_prediction_without_a_map_can_still_be_graded(w):
    answered(w, key=None)
    assert not call(w, "grade_check", result="right")[1]
    assert w.learner.probes()[0]["status"] == "graded"


def test_tutor_cannot_push_away_a_question_being_answered(mapped):
    old = mapped.learner.open_probe(5, "c1", "check", "旧题", "旧答案")
    text, err = call(mapped, "ask_check", concept="c2", question="新题", expected="e")
    assert err and "没答" in text and [p["id"] for p in mapped.learner.probes()] == [old["id"]]


def test_retry_gives_way_to_a_question_being_answered(mapped):
    p = answered(mapped)
    other = mapped.learner.open_probe(5, "c2", "teach", "讲一遍", "")
    text, err = call(mapped, "grade_check", result="wrong", retry={"question": "再来", "expected": "e"})
    assert not err and "没答" in text
    assert [(x["id"], x["status"]) for x in mapped.learner.probes()] == [(p["id"], "graded"), (other["id"], "open")]


def test_retry_question_must_not_hold_its_answer(mapped):
    answered(mapped)
    assert call(mapped, "grade_check", result="wrong", retry={"question": "是不是书签？", "expected": "书签"})[1]


def test_quotes_need_two_characters_and_a_person(mapped):
    assert call(mapped, "record_signal", concept="c1", signal="asked", quote="我")[1]
    mapped.user_text = ""   # 按钮替他说的话
    assert call(mapped, "record_signal", concept="c1", signal="asked", quote="入口是什么")[1]


def test_renamed_key_with_history_is_questioned_once(mapped):
    answered(mapped)
    call(mapped, "grade_check", result="wrong")
    m = copy.deepcopy(GOOD)
    m["concepts"][0]["key"] = "renamed"
    text, err = call(mapped, "set_learning_map", **m)
    assert err and "c1" in text and mapped.learner.concept("c1")
    text, err = call(mapped, "set_learning_map", **m)
    assert not err and mapped.learner.concept("renamed")


def test_question_limit_leaves_room_for_an_english_sentence(mapped):
    text, err = call(mapped, "ask_check", concept="c1", question="w" * 321, expected="e")
    assert err and "320" in text and not mapped.learner.probes()
    assert not call(mapped, "ask_check", concept="c1", question="w" * 320, expected="e")[1]


def test_long_questions_are_sent_back(mapped):
    text, err = call(mapped, "ask_check", concept="c1", question="长" * 161, expected="e")
    assert err and "160" in text and not mapped.learner.probes()
    answered(mapped)
    assert call(mapped, "grade_check", result="wrong", retry={"question": "长" * 161, "expected": "e"})[1]
    assert mapped.learner.probes()[0]["status"] == "answered"   # 退回时还没判，可以改完再交
