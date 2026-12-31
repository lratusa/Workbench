"""讲解器写学习数据的工具。模型负责出题和判断，能由代码核对的都在这里核对。"""
import re

from .learn import Learner
from .refs import ToolError, parse_ref, read_lines, ref_ok

LAYERS = ("L0", "L1", "L2")
MAX_QUESTION = 160   # 题目长了，用户就懒得答。按汉字算，半角字母算半个
_S = {"type": "string"}
_LIST = {"type": "array", "items": _S}


def _obj(required, **props):
    return {"type": "object", "required": required, "properties": props}


TOOLS = [
    {"name": "set_learning_map", "description": "保存这个 repo 的学习地图：五级路径、值得读的文件、概念清单。会检查格式，不对就按提示改完再提交。",
     "inputSchema": _obj(["levels", "reading", "concepts"],
        levels={"type": "array", "description": "正好 5 级，顺序固定：说得出它干什么 / 画得出模块和数据流 / 跟得完一条主线 / 讲得出关键决定和踩过的坑 / 能预判改一处影响哪里",
                "items": _obj(["goal", "mistakes", "practice", "pass"], goal=_S, mistakes=_S, practice=_S, **{"pass": _S})},
        reading={"type": "array", "description": "最多 5 个最值得读的文件，按阅读顺序",
                 "items": _obj(["path", "why", "focus", "skip"], path=_S, why=_S, focus={**_S, "description": "只看哪几段"}, skip={**_S, "description": "哪些可以跳过"})},
        concepts={"type": "array", "description": "8 到 40 个概念",
                  "items": _obj(["key", "name", "about", "layer", "level", "core", "prereqs"],
                    key={**_S, "description": "稳定的英文短名，如 sqlite-wal；重建地图时沿用旧的"}, name={**_S, "description": "名称，使用本轮讲解的语言"}, about={**_S, "description": "一句话说明，使用本轮讲解的语言"},
                    layer={"type": "string", "enum": list(LAYERS), "description": "L0 通用知识，L1 本项目结构，L2 本项目的决定"},
                    level={"type": "integer", "description": "属于第几级，1-5"}, core={"type": "boolean", "description": "是否属于最该先懂的 5-8 个；每级至少一个"},
                    prereqs={**_LIST, "description": "前置概念的 key"})})},
    {"name": "ask_check", "description": "出一道检查题，显示成答题卡。只在提示允许时用，放在讲解最后，一轮一题。题目和正文里都不要透露答案。",
     "inputSchema": _obj(["concept", "question", "expected"], concept={**_S, "description": "概念 key"}, question={**_S, "description": f"只问一个问题，最多 {MAX_QUESTION} 个汉字或 {2 * MAX_QUESTION} 个英文字符"},
                         expected={**_S, "description": "参考答案要点。用户答完才会看到"})},
    {"name": "grade_check", "description": "判用户对这道题的回答。对照代码判断，不凭印象。",
     "inputSchema": _obj(["result"], result={"type": "string", "enum": ["right", "partial", "wrong"]},
                         concept={**_S, "description": "题目没有指定概念时必填"}, right={**_LIST, "description": "讲对的"}, missing={**_LIST, "description": "漏掉的关键步骤"},
                         vague={**_LIST, "description": "用术语带过、没说清的"},
                         retry=_obj(["question", "expected"], question={**_S, "description": "没全对时，换个问法只问没懂的那一小块"}, expected=_S))},
    {"name": "record_signal", "description": "从用户这句话里看出他卡在哪个概念时记一笔。quote 必须是他这次说的原话。",
     "inputSchema": _obj(["concept", "signal", "quote"], concept=_S,
                         signal={"type": "string", "enum": ["asked", "confused"], "description": "asked 问它是什么或怎么回事；confused 说没听懂"}, quote=_S)},
    {"name": "save_sheet", "description": "把一个概念压成一页速查表。",
     "inputSchema": _obj(["concept", "one_line", "ideas", "example", "ref", "mistakes", "checklist", "tests"], concept=_S, one_line=_S,
                         ideas={**_LIST, "description": "3 到 5 个要点"}, example={**_S, "description": "这个 repo 里的真实例子"}, ref={**_S, "description": "例子的出处，路径:行号"},
                         mistakes={**_LIST, "description": "1 到 3 个常见误解"}, checklist={**_LIST, "description": "动手改之前检查什么"},
                         tests={"type": "array", "description": "1 到 5 道自测题", "items": _obj(["q", "a"], q=_S, a=_S)})},
]


def _learner(ctx) -> Learner:
    return Learner(ctx.store, ctx.repo_id)


def _known(ln, key):
    if not ln.concept(key):
        raise ToolError(f"没有概念 {key}。现有的：{'、'.join(c['key'] for c in ln.store.concepts(ln.rid)) or '（还没有学习地图）'}")


def _text(value, what) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolError(f"{what} 要是一段非空的文字")
    return value.strip()


def _texts(value, what, low=0, high=20) -> list[str]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ToolError(f"{what} 要有 {low} 到 {high} 条")
    return [_text(v, what) for v in value]


def _rows(value, what, fields, low, high) -> list[dict]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ToolError(f"{what} 要有 {low if low == high else f'{low} 到 {high}'} 项")
    for i, v in enumerate(value, 1):
        if not isinstance(v, dict):
            raise ToolError(f"{what} 第 {i} 项要是对象")
    return [{f: _text(v.get(f), f"{what} 第 {i} 项的 {f}") for f in fields} for i, v in enumerate(value, 1)]


def _probe(ctx, p):
    ctx.publish("probe", Learner.public(p))


def _set_map(ctx, levels, reading, concepts):
    if not ctx.may_map:
        raise ToolError("这一轮不要改学习地图。用户想改时，请他点「更新地图」")
    levels = _rows(levels, "levels", ("goal", "mistakes", "practice", "pass"), 5, 5)
    reading = _rows(reading, "reading", ("path", "why", "focus", "skip"), 0, 5)
    for r in reading:
        read_lines(ctx.repo_path, r["path"])
    base = _rows(concepts, "concepts", ("key", "name", "about", "layer"), 8, 40)
    out = []
    for c, raw in zip(base, concepts):
        if c["layer"] not in LAYERS:
            raise ToolError(f"{c['key']} 的 layer 不能是 {c['layer']}，只能是 {'/'.join(LAYERS)}")
        if raw.get("level") not in (1, 2, 3, 4, 5):
            raise ToolError(f"{c['key']} 的 level 要是 1 到 5")
        out.append({**c, "level": raw["level"], "core": bool(raw.get("core")), "prereqs": _texts(raw.get("prereqs") or [], "prereqs")})
    prereqs = {c["key"]: c["prereqs"] for c in out}
    if len(prereqs) != len(out):
        raise ToolError("概念的 key 有重复")
    if missing := {p for ps in prereqs.values() for p in ps} - set(prereqs):
        raise ToolError(f"前置概念不在清单里：{'、'.join(sorted(missing))}")
    left = dict(prereqs)
    while ready := [k for k, ps in left.items() if not set(ps) & set(left)]:
        for k in ready:
            del left[k]
    if left:
        raise ToolError(f"前置关系成了循环：{'、'.join(left)}")
    core = [c["level"] for c in out if c["core"]]
    for n in range(1, 6):
        if n not in core:
            raise ToolError(f"第 {n} 级没有核心概念（core），每级至少要一个")
    if not 5 <= len(core) <= 8:
        raise ToolError(f"核心概念要 5 到 8 个，现在有 {len(core)} 个")
    ln = _learner(ctx)
    lost = [f"{c['key']}（{c['name']}）" for c in ln.store.concepts(ctx.repo_id) if c["key"] in ln.store.keys_with_evidence(ctx.repo_id) - set(prereqs)]
    if lost and not ctx.warned:
        ctx.warned = True
        raise ToolError(f"这些概念已有学习记录，新清单里却没有：{'、'.join(lost)}。意思没变的请沿用原来的 key；确实不需要了，就原样再提交一次")
    ln.set_map(levels, reading, out)
    ctx.publish("learn", {"map": True})
    return f"学习地图已保存：{len(out)} 个概念，其中 {len(core)} 个核心。"


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def _question(value, expected) -> str:
    q = _text(value, "question")
    if sum(1 if ch < "\u2e80" else 2 for ch in q) > 2 * MAX_QUESTION:
        raise ToolError(f"题目太长了。只问一个问题，压到 {MAX_QUESTION} 个汉字或 {2 * MAX_QUESTION} 个英文字符以内")
    if _squash(expected) in _squash(q):
        raise ToolError("题目里带着答案了，请改写")
    return q


def _ask_check(ctx, concept, question, expected):
    if not ctx.may_ask:
        raise ToolError("这一轮不要出题")
    ln = _learner(ctx)
    _known(ln, concept)
    expected = _text(expected, "expected")
    question = _question(question, expected)
    if ln.pending():
        raise ToolError("用户还有一道题没答，这一轮不要出题")
    _probe(ctx, ln.open_probe(ctx.message_id, concept, "check", question, expected))
    ctx.may_ask = False
    return "答题卡已显示。到此结束这一轮：不要重复题目，也不要提示答案。"


def _grade_check(ctx, result, concept=None, right=(), missing=(), vague=(), retry=None):
    ln = _learner(ctx)
    p = ln.probe(ctx.probe_id) if ctx.probe_id else None
    if not p:
        raise ToolError("这一轮没有要判的题")
    if result not in ("right", "partial", "wrong"):
        raise ToolError("result 只能是 right / partial / wrong")
    if not p["key"] and (concept or ln.store.concepts(ln.rid)):   # 没有地图时，猜下一步也能判，只是不留证据
        if not concept:
            raise ToolError("这道题没有指定概念，请用 concept 说明它考的是哪一个")
        _known(ln, concept)
    lists = {"right": _texts(list(right), "right"), "missing": _texts(list(missing), "missing"), "vague": _texts(list(vague), "vague")}
    if retry and result != "right":
        [retry] = _rows([retry], "retry", ("question", "expected"), 1, 1)
        _question(retry["question"], retry["expected"])
    p = ln.grade(p["id"], result, key=concept, **lists)
    _probe(ctx, p)
    ctx.publish("learn", {})
    if not retry or result == "right":
        return "已记录。"
    try:
        _probe(ctx, ln.open_probe(ctx.message_id, p["key"], p["kind"], retry["question"], retry["expected"], after=p))
    except ValueError as e:
        return f"已记录，没有补问：{e}。把没懂的那一块讲清楚就结束。"
    return "已记录，补问的答题卡已显示。正文里只讲没懂的那一小块，不要透露补问的答案。"


def _record_signal(ctx, concept, signal, quote):
    ln = _learner(ctx)
    _known(ln, concept)
    if signal not in ("asked", "confused"):
        raise ToolError("signal 只能是 asked 或 confused")
    said = _squash(_text(quote, "quote"))
    if len(said) < 2 or said not in _squash(ctx.user_text):
        raise ToolError("quote 不是用户这次说的原话（按钮替他发的话不算）")
    ln.signal(concept, signal, quote.strip())
    ctx.publish("learn", {})
    return "已记录。不用告诉用户。"


def _save_sheet(ctx, concept, one_line, ideas, example, ref, mistakes, checklist, tests):
    ln = _learner(ctx)
    _known(ln, concept)
    where = parse_ref(ref)
    if not where or not ref_ok(ctx.repo_path, *where):
        raise ToolError(f"出处对不上：{ref}")
    ln.save_sheet(concept, {"one_line": _text(one_line, "one_line"), "ideas": _texts(ideas, "ideas", 3, 5), "example": _text(example, "example"), "ref": ref,
                            "mistakes": _texts(mistakes, "mistakes", 1, 3), "checklist": _texts(checklist, "checklist"),
                            "tests": _rows(tests, "tests", ("q", "a"), 1, 5)})
    ctx.publish("learn", {"sheet": concept})
    return "速查表已保存，会显示在右栏。"


HANDLERS = {"set_learning_map": _set_map, "ask_check": _ask_check, "grade_check": _grade_check, "record_signal": _record_signal, "save_sheet": _save_sheet}
