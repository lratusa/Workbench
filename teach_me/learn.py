"""学习者模型：用户懂到哪、卡在哪。规则都在这里，由代码算，不由模型说。"""
import time

MAX_RETRY = 2
AGAIN_S = 600          # 隔这么久又问，算「又问了一遍」；隔这么久又答对，才算记住了
SHOWN_EVIDENCE = 8


def mastery(evidence: list[dict]) -> tuple[str, str]:
    """从证据推出掌握程度和理由。补讲之后马上答对的（first=False）不算数：刚看过答案。"""
    if not evidence:
        return "untouched", ""
    evidence = sorted(evidence, key=lambda e: e["ts"])
    probes = [e for e in evidence if e["source"] == "probe" and e["first"]]
    signals = [e for e in evidence if e["source"] == "signal"]
    last = probes[-1] if probes else None
    if last and last["result"] == "wrong" and last["confidence"] == 3:
        return "shaky", "上次很有把握，却答错了。这种地方最值得先补。"
    if last and last["result"] != "right":
        return "shaky", "上次答错了。" if last["result"] == "wrong" else "上次只答对了一部分。"
    if any(e["result"] == "confused" and (not last or e["ts"] > last["ts"]) for e in signals):
        return "shaky", "你说过没听懂，之后还没答对过。"
    streak = []
    for e in reversed(probes):
        if e["result"] != "right":
            break
        streak.append(e["ts"])
    if len(streak) >= 2 and streak[0] - streak[-1] >= AGAIN_S:
        return "solid", "隔了一阵，两次都答对了。"
    if len(streak) >= 2:
        return "unknown", "刚连着答对了。隔十分钟以上再答对一次，才算牢固。"
    if len(probes) >= 2:
        return "shaky", "以前答错过，上次答对了，再对一次就算牢固。"
    if last:
        return "unknown", "答对过一次，隔十分钟以上再答对一次才算牢固。"
    asked = [e["ts"] for e in signals if e["result"] == "asked"]
    if asked and asked[-1] - asked[0] >= AGAIN_S:
        return "shaky", "隔了一阵又问了一遍。"
    return "unknown", "问起过，还没考过。" if asked else "补讲过，还没单独考过。"


class Learner:
    def __init__(self, store, rid):
        self.store, self.rid = store, rid

    # 地图
    def set_map(self, levels, reading, concepts):
        self.store.replace_concepts(self.rid, concepts)
        self.store.set_setting(self.rid, "map", {"levels": levels, "reading": reading, "ts": time.time()})

    def concept(self, key) -> dict | None:
        return next((c for c in self.store.concepts(self.rid) if c["key"] == key), None)

    @property
    def probing(self) -> bool:
        return self.store.setting(self.rid, "probing", True)

    @probing.setter
    def probing(self, on: bool):
        self.store.set_setting(self.rid, "probing", bool(on))

    def overview(self) -> dict:
        saved = self.store.setting(self.rid, "map")
        concepts = []
        for c in self.store.concepts(self.rid):
            found = self.store.evidence(self.rid, c["key"], c["layer"] == "L0")
            state, reason = mastery(found)
            concepts.append({**c, "core": bool(c["core"]), "state": state, "reason": reason, "evidence": found[::-1]})
        gaps = self._gaps(concepts)
        for c in concepts:   # 排完序再截短
            c["evidence"] = c["evidence"][:SHOWN_EVIDENCE]
        weak = [c["level"] for c in concepts if c["core"] and c["state"] != "solid"]
        level = min(weak, default=5)
        return {"has_map": bool(saved), "levels": (saved or {}).get("levels", []), "reading": (saved or {}).get("reading", []),
                "concepts": concepts, "level": level, "finished": bool(concepts) and not weak, "gaps": gaps,
                "next": gaps[0]["key"] if gaps else self._next(concepts, level),
                "sheets": list(self.store.sheets(self.rid)), "probing": self.probing}

    @staticmethod
    def _gaps(concepts) -> list[dict]:
        by_key = {c["key"]: c for c in concepts}

        def rank(c):
            last = next((e for e in c["evidence"] if e["source"] == "probe" and e["first"]), None)
            overconfident = bool(last and last["result"] == "wrong" and last["confidence"] == 3)
            return not overconfident, -sum(c["key"] in d["prereqs"] for d in concepts), -c["evidence"][0]["ts"]

        def start(c):
            weak = [by_key[k] for k in c["prereqs"] if k in by_key and by_key[k]["state"] != "solid"]
            return next((w["key"] for w in sorted(weak, key=lambda w: w["state"] != "shaky")), None)
        return [{"key": c["key"], "name": c["name"], "reason": c["reason"], "start": start(c)}
                for c in sorted((c for c in concepts if c["state"] == "shaky"), key=rank)[:3]]

    @staticmethod
    def _next(concepts, level) -> str | None:
        untouched = {c["key"] for c in concepts if c["state"] == "untouched"}
        todo = [c for c in concepts if c["level"] == level and c["state"] != "solid"]
        todo.sort(key=lambda c: (not c["core"], bool(untouched & set(c["prereqs"]))))
        return todo[0]["key"] if todo else None

    # 证据和提问
    def signal(self, key, kind, quote):
        self.store.add_evidence(self.rid, key=key, layer=self._layer(key), source="signal", result=kind, quote=quote, first=1)

    def _layer(self, key):
        return (self.concept(key) or {}).get("layer")

    def open_probe(self, message_id, key, kind, question, expected, after: dict | None = None) -> dict:
        turn = after["round"] + 1 if after else 0
        if turn > MAX_RETRY:
            raise ValueError(f"已经补问了 {MAX_RETRY} 次，先到这里")
        if self.pending():
            raise ValueError("用户还有一道题没答")
        return self.store.add_probe(self.rid, message_id=message_id, key=key, kind=kind, question=question, expected=expected, round=turn)

    def pending(self) -> dict | None:
        """正等用户作答的题。同一时间只有一道，只有用户自己能结束它，免得丢掉他正在写的答案。"""
        return next((p for p in self.probes() if p["status"] == "open"), None)

    def probe(self, probe_id) -> dict | None:
        return self.store.probe(self.rid, probe_id)

    def probes(self) -> list[dict]:
        return self.store.probes(self.rid)

    def _change(self, probe_id, was, **vals) -> dict:
        p = self.store.update_probe(probe_id, was, **vals)
        if not p:
            now = (self.probe(probe_id) or {}).get("status")
            raise ValueError("这道题已经结束了" if now in ("graded", "skipped") else "这道题现在不能这样操作")
        return p

    def answer(self, probe_id, text, confidence) -> dict:
        return self._change(probe_id, "open", status="answered", answer=text, confidence=confidence, answered=time.time())

    def skip(self, probe_id) -> dict:
        """没答的可以跳过；交了但一直没判出来的，也可以放弃。"""
        was = "answered" if (self.probe(probe_id) or {}).get("status") == "answered" else "open"
        return self._change(probe_id, was, status="skipped")

    def void(self, probe_id) -> dict:
        """用户觉得判得不对：这道题不计入。"""
        p = self._change(probe_id, "graded", status="skipped", result=None)
        self.store.drop_evidence(probe_id)
        return p

    def grade(self, probe_id, result, key=None, right=(), missing=(), vague=()) -> dict:
        key = (self.probe(probe_id) or {}).get("key") or key
        p = self._change(probe_id, "answered", status="graded", result=result, key=key,
                         feedback={"right": list(right), "missing": list(missing), "vague": list(vague)})
        if key:
            self.store.add_evidence(self.rid, key=key, layer=self._layer(key), ts=p["answered"], source="probe", result=result,
                                    confidence=p["confidence"], quote=p["answer"], note=p["question"], first=int(p["round"] == 0), probe_id=probe_id)
        return p

    @staticmethod
    def public(p: dict) -> dict:
        """给页面看的样子：没判完之前不带参考答案。"""
        return p if p["status"] in ("graded", "skipped") else {k: v for k, v in p.items() if k != "expected"}

    # 速查表
    def save_sheet(self, key, payload: dict):
        self.store.put_sheet(self.rid, key, payload)

    def sheet(self, key) -> dict | None:
        return self.store.sheets(self.rid).get(key)
