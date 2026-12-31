import pytest

from teach_me import learn
from teach_me.learn import Learner, mastery
from teach_me.store import Store

MIN = 60


def probe(result, ts=0, conf=2, first=True):
    return {"source": "probe", "result": result, "confidence": conf, "ts": ts, "first": first}


def signal(kind, ts=0):
    return {"source": "signal", "result": kind, "confidence": None, "ts": ts, "first": True}


@pytest.mark.parametrize("evidence,state,why", [
    ([], "untouched", ""),
    ([probe("right", 1), probe("wrong", 2, conf=3)], "shaky", "很有把握"),
    ([probe("right", 1), probe("right", 2), probe("partial", 3)], "shaky", ""),
    ([probe("right", 1), probe("right", 2), signal("confused", 3)], "shaky", "没听懂"),
    ([signal("confused", 1), probe("right", 2), probe("right", 11 * MIN)], "solid", "两次"),
    ([probe("wrong", 0, conf=3), probe("right", 1 * MIN), probe("right", 2 * MIN)], "unknown", "隔"),   # 刚看过答案，连着对不算牢
    ([probe("wrong", 0, conf=3), probe("right", 1 * MIN), probe("right", 2 * MIN), probe("right", 12 * MIN)], "solid", ""),
    ([probe("wrong", 1), probe("right", 2)], "shaky", "再对一次"),
    ([probe("right", 1)], "unknown", "再答对一次"),
    ([signal("asked", 0)], "unknown", ""),
    ([signal("asked", 0), signal("asked", 5 * MIN)], "unknown", ""),
    ([signal("asked", 0), signal("asked", 11 * MIN)], "shaky", "又问"),
    ([signal("confused", 0)], "shaky", ""),
    ([probe("wrong", 1), probe("right", 2, first=False), probe("right", 3, first=False)], "shaky", ""),   # 刚看过答案，不算数
])
def test_mastery(evidence, state, why):
    got, reason = mastery(evidence)
    assert got == state and why in reason and (reason or state == "untouched")


def concept(key, level=1, core=False, prereqs=(), layer="L1"):
    return {"key": key, "name": key.upper(), "about": "", "layer": layer, "level": level, "core": core, "prereqs": list(prereqs)}


LEVELS = [{"goal": f"g{i}", "mistakes": "m", "practice": "p", "pass": "ok"} for i in range(1, 6)]
MAP = [concept("async", 1, layer="L0"), concept("entry", 1, True), concept("flow", 2, True, ["entry"]),
       concept("line", 3, True, ["flow", "async"]), concept("why", 4, True, layer="L2"), concept("impact", 5, True, ["line"])]


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "t.db")


def learner(store, tmp_path, name="r", concepts=MAP):
    (tmp_path / name).mkdir(exist_ok=True)
    ln = Learner(store, store.add_repo(tmp_path / name)["id"])
    ln.set_map(LEVELS, [], concepts)
    return ln


def answer(ln, key, result, conf=2, **kw):
    p = ln.open_probe(1, key, "check", "问", "答")
    ln.answer(p["id"], "我的回答", conf)
    return ln.grade(p["id"], result, **kw)


def states(ln):
    return {c["key"]: c["state"] for c in ln.overview()["concepts"]}


def test_no_map_yet(store, tmp_path):
    (tmp_path / "r").mkdir()
    o = Learner(store, store.add_repo(tmp_path / "r")["id"]).overview()
    assert o["has_map"] is False and o["concepts"] == o["gaps"] == [] and o["next"] is None and o["probing"] is True


def test_shared_concept_counts_across_repos(store, tmp_path):
    a, b = learner(store, tmp_path, "a"), learner(store, tmp_path, "b")
    answer(a, "async", "wrong")
    assert states(b)["async"] == "shaky"
    [c] = [c for c in b.overview()["concepts"] if c["key"] == "async"]
    assert c["evidence"][0]["repo"] == "a"


def test_l1_concept_does_not_leak_between_repos(store, tmp_path):
    a, b = learner(store, tmp_path, "a"), learner(store, tmp_path, "b")
    answer(a, "entry", "wrong")
    assert states(b)["entry"] == "untouched"


def test_level_follows_core_concepts(store, tmp_path, monkeypatch):
    monkeypatch.setattr(learn, "AGAIN_S", 0)
    ln = learner(store, tmp_path)
    assert ln.overview()["level"] == 1 and ln.overview()["next"] == "entry"
    answer(ln, "entry", "right")
    assert ln.overview()["level"] == 1
    answer(ln, "entry", "right")
    assert ln.overview()["level"] == 2 and ln.overview()["next"] == "flow"
    for k in ("flow", "line", "why", "impact"):
        answer(ln, k, "right")
        answer(ln, k, "right")
    assert ln.overview()["level"] == 5 and ln.overview()["finished"] is True


def test_gap_order_and_where_to_start(store, tmp_path):
    ln = learner(store, tmp_path)
    answer(ln, "why", "partial")
    answer(ln, "flow", "wrong", conf=1)
    answer(ln, "line", "wrong", conf=3)
    answer(ln, "impact", "wrong", conf=1)
    gaps = ln.overview()["gaps"]
    assert [g["key"] for g in gaps] == ["line", "flow", "impact"]
    assert gaps[0]["start"] == "flow" and gaps[1]["start"] == "entry"   # line 的前置里 flow 不牢
    assert ln.overview()["next"] == "line"


def test_rebuilt_map_keeps_evidence(store, tmp_path):
    ln = learner(store, tmp_path)
    answer(ln, "entry", "wrong")
    ln.set_map(LEVELS, [], [concept("entry", 1, True), concept("new", 2, True)])
    assert states(ln) == {"entry": "shaky", "new": "untouched"}


def test_probe_life_cycle(store, tmp_path):
    ln = learner(store, tmp_path)
    p = ln.open_probe(1, "entry", "check", "入口在哪？", "main.py")
    assert p["status"] == "open" and "expected" not in ln.public(p)
    with pytest.raises(ValueError):
        ln.open_probe(2, "flow", "check", "流向？", "a→b")   # 不能把他正在答的题顶掉
    assert ln.probe(p["id"])["status"] == "open"
    assert ln.public(ln.skip(p["id"]))["expected"] == "main.py"
    q = ln.open_probe(2, "flow", "check", "流向？", "a→b")
    a = ln.answer(q["id"], "不知道", 1)
    assert a["status"] == "answered" and "expected" not in ln.public(a)
    g = ln.grade(q["id"], "wrong", missing=["b"])
    assert g["status"] == "graded" and ln.public(g)["expected"] == "a→b" and g["feedback"]["missing"] == ["b"]
    [e] = store.evidence(ln.rid, "flow", False)
    assert (e["result"], e["confidence"], e["quote"], e["note"]) == ("wrong", 1, "不知道", "流向？")
    assert states(ln)["entry"] == "untouched"   # 跳过不算证据


@pytest.mark.parametrize("do", [lambda ln, i: ln.answer(i, "x", 2), lambda ln, i: ln.skip(i), lambda ln, i: ln.grade(i, "right")])
def test_finished_probe_cannot_change(store, tmp_path, do):
    ln = learner(store, tmp_path)
    p = answer(ln, "entry", "right")
    with pytest.raises(ValueError):
        do(ln, p["id"])


def test_only_two_retries(store, tmp_path):
    ln = learner(store, tmp_path)
    p = answer(ln, "entry", "wrong")
    for n in (1, 2):
        p = ln.open_probe(1, "entry", "check", "再说一遍", "x", after=p)
        assert p["round"] == n
        ln.answer(p["id"], "嗯", 2)
        p = ln.grade(p["id"], "partial")
    with pytest.raises(ValueError):
        ln.open_probe(1, "entry", "check", "再说一遍", "x", after=p)
    assert [e["first"] for e in store.evidence(ln.rid, "entry", False)] == [True, False, False]


def test_switch_and_sheet_are_remembered(store, tmp_path):
    ln = learner(store, tmp_path)
    ln.probing = False
    ln.save_sheet("entry", {"one_line": "一"})
    ln.save_sheet("entry", {"one_line": "二"})
    again = Learner(store, ln.rid)
    assert again.probing is False and again.sheet("entry")["one_line"] == "二" and again.overview()["sheets"] == ["entry"]


def test_confident_mistake_stays_on_top_after_many_questions(store, tmp_path):
    ln = learner(store, tmp_path)
    answer(ln, "why", "wrong", conf=3)
    for _ in range(12):
        ln.signal("why", "asked", "为什么")
    for k in ("entry", "flow", "line"):
        answer(ln, k, "partial")
    assert ln.overview()["gaps"][0]["key"] == "why" and len(ln.overview()["concepts"][0]["evidence"]) <= 8


def test_answered_question_can_be_dropped(store, tmp_path):
    ln = learner(store, tmp_path)
    p = ln.open_probe(1, "entry", "check", "q", "e")
    ln.answer(p["id"], "x", 1)
    assert ln.skip(p["id"])["status"] == "skipped" and states(ln)["entry"] == "untouched"


def test_wrong_grade_can_be_voided(store, tmp_path):
    ln = learner(store, tmp_path)
    p = answer(ln, "entry", "wrong", conf=3)
    v = ln.void(p["id"])
    assert (v["status"], v["result"]) == ("skipped", None) and states(ln)["entry"] == "untouched"
    with pytest.raises(ValueError):
        ln.void(p["id"])


def test_stale_change_loses(store, tmp_path):
    ln = learner(store, tmp_path)
    p = ln.open_probe(1, "entry", "check", "q", "e")
    assert store.update_probe(p["id"], "answered", status="graded") is None
    assert ln.probe(p["id"])["status"] == "open"
