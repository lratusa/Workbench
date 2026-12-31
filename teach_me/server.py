"""HTTP 接口。只给本机浏览器用：校验 Host 和 Origin，别的网站打不进来。"""
import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import mcp, prompts
from .refs import TooLarge
from .config import WEB_DIR
from .digest import Digester
from .dsum import DsumError, add_card
from .engine import Busy, Engine
from .hub import Hub
from .learn import Learner
from .safety import redact
from .store import Store

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
HEARTBEAT_S = 15
PREDICT_S = 1800   # 猜完之后这么久内的改动才拿来对答案
WATCHING_S = 600   # 这么久没动静，就没有「下一步」可猜


class RepoIn(BaseModel):
    path: str


class AskIn(BaseModel):
    text: str
    canned: bool = False   # 按钮替用户发的，不算他的原话
    step_event_id: int | None = None


class FollowIn(BaseModel):
    session_id: str


class ConceptIn(BaseModel):
    concept: str | None = None


class SwitchIn(BaseModel):
    on: bool


class AnswerIn(BaseModel):
    text: str
    confidence: int = Field(ge=1, le=3)


class CardIn(BaseModel):
    q: str
    a: str


def create_app(cfg, data_dir, home, *, gateway=None) -> FastAPI:
    store = Store(Path(data_dir) / "teach_me.db")
    store.mark_interrupted()
    hub = Hub(store, home, exclude=data_dir)
    engine = Engine(cfg, store, hub, data_dir)
    if gateway is None:
        hub.on_turn_end = Digester(cfg, store, hub).on_turn_end

    @asynccontextmanager
    async def lifespan(_):
        yield
        await hub.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine, app.state.store, app.state.hub = engine, store, hub
    hosts = {f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}"}
    origins = {f"http://{h}" for h in hosts}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if gateway is not None:
            denied = gateway.guard(request)
            if denied is not None:
                return denied
        elif request.headers.get("host") not in hosts or (request.method != "GET" and origin is not None and origin not in origins):
            return JSONResponse({"detail": "只接受本机页面的请求"}, 403)
        # Never interpolate a client-supplied header into a prompt or share it
        # with the next browser. Background work inherits its own context.
        selected = "en" if request.headers.get("X-Workbench-Language") == "en" else "zh-CN"
        preference = prompts.language.set(selected)
        try:
            resp = await call_next(request)
        finally:
            prompts.language.reset(preference)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    def need(rid) -> dict:
        repo = store.repo(rid)
        if not repo or (gateway is not None and not gateway.allows(repo["path"])):
            raise HTTPException(404, "没有登记这个 repo")
        return repo

    @app.get("/")
    @app.get("/r/{rid}")
    def page(rid: str | None = None):
        if rid is not None:
            need(rid)
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/health")
    def health():
        return {"app": "teach_me"}

    @app.get("/api/repos")
    def repos():
        return [r for r in store.repos() if gateway is None or gateway.allows(r["path"])]

    @app.post("/api/repos")
    def add_repo(body: RepoIn):
        path = body.path.strip().strip("\"'").strip()
        if gateway is not None and not gateway.allows(path):
            raise HTTPException(403, "请选择工作台项目目录下的项目。")
        if not path or not Path(path).is_dir():
            raise HTTPException(400, f"找不到这个文件夹：{path or '（空）'}")
        return store.add_repo(path)

    @app.get("/api/repos/{rid}/state")
    def state(rid: str):
        repo = need(rid)
        return {"repo": repo, "messages": store.messages(rid), "cards": store.cards(rid), "events": store.events(rid),
                "learn": Learner(store, rid).overview(), "probes": [Learner.public(p) for p in Learner(store, rid).probes()],
                "sessions": hub.sessions(rid), "busy": engine.busy(rid), "partial": engine.partial(rid)}

    @app.get("/api/repos/{rid}/events")
    def older_events(rid: str, session_id: str | None = None, before_ts: float | None = None, before_id: int = 0):
        need(rid)
        return store.events(rid, session_id=session_id, before=None if before_ts is None else (before_ts, before_id))

    @app.get("/api/repos/{rid}/stream")
    async def stream(rid: str, language: str = "zh-CN"):
        need(rid)

        async def gen():
            q = hub.subscribe(rid, "en" if language == "en" else "zh-CN")
            try:
                yield "event: ready\ndata: {}\n\n"
                while True:
                    try:
                        m = await asyncio.wait_for(q.get(), HEARTBEAT_S)
                        yield f"event: {m['type']}\ndata: {json.dumps(m['data'], ensure_ascii=False)}\n\n"
                    except TimeoutError:
                        yield ": ping\n\n"
            finally:
                hub.unsubscribe(rid, q)
        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/api/repos/{rid}/ask")
    async def ask(rid: str, body: AskIn):
        need(rid)
        if not body.text.strip():
            raise HTTPException(400, "问题是空的")
        try:
            return {"message_id": await engine.ask(rid, body.text.strip(), body.step_event_id, said="" if body.canned else None)}
        except Busy:
            raise HTTPException(409, "上一个问题还在回答") from None

    # ---- 学习 ----
    def pick(rid, key) -> dict:
        """指定的概念；没指定就用下一个该学的。"""
        o = Learner(store, need(rid)["id"]).overview()
        if not o["has_map"]:
            raise HTTPException(409, "还没有学习地图，先在右栏「学习」里建一份")
        key = key or o["next"] or o["concepts"][0]["key"]
        found = next((c for c in o["concepts"] if c["key"] == key), None)
        if not found:
            raise HTTPException(404, f"没有概念 {key}")
        return found

    def need_probe(rid, probe_id) -> tuple[Learner, dict]:
        learner = Learner(store, need(rid)["id"])
        p = learner.probe(probe_id)
        if not p:
            raise HTTPException(404, "没有这道题")
        return learner, p

    def show(rid, p) -> dict:
        hub.publish(rid, "probe", Learner.public(p))
        return Learner.public(p)

    async def start(rid, text, **kw) -> dict:
        try:
            return {"message_id": await engine.ask(rid, text, **kw)}
        except Busy:
            raise HTTPException(409, "上一个问题还在回答") from None

    def nothing_pending(rid):
        if Learner(store, rid).pending():
            raise HTTPException(409, "上面还有一道题没答，先答完或者跳过它")

    def pose(rid, key, kind, question, mode) -> dict:
        """程序自己出的题，不用调模型。"""
        nothing_pending(rid)
        m = store.add_message(rid, "assistant", "", {"mode": mode})
        hub.publish(rid, "message", m)
        learner = Learner(store, rid)
        return show(rid, learner.open_probe(m["id"], key, kind, question, ""))

    async def judge(rid, learner, p, text) -> dict:
        events = store.writes_between(rid, p["answered"], p["answered"] + PREDICT_S) if p["kind"] == "predict" else []
        if p["kind"] == "predict" and not events:
            raise HTTPException(409, "还没看到 agent 改文件，等它动手再对答案。它要是已经停了，就放弃这道题")
        concept = learner.concept(p["key"]) if p["key"] else None
        return await start(rid, text, said=p["answer"], mode="answer", probe_id=p["id"], prompt=prompts.grade_prompt(p, concept, events))

    @app.get("/api/repos/{rid}/learn")
    def learn(rid: str):
        need(rid)
        return Learner(store, rid).overview()

    @app.get("/api/repos/{rid}/learn/sheet/{key}")
    def sheet(rid: str, key: str):
        need(rid)
        found = Learner(store, rid).sheet(key)
        if not found:
            raise HTTPException(404, "这个概念还没有速查表")
        return found

    @app.post("/api/repos/{rid}/learn/map")
    async def build_map(rid: str):
        need(rid)
        learner = Learner(store, rid)
        label = prompts.ui("Update the learning map", "更新学习地图") if store.concepts(rid) else prompts.ui("Build a learning map", "建学习地图")
        return await start(rid, label, said="", mode="map", prompt=prompts.map_prompt(learner))

    @app.post("/api/repos/{rid}/learn/quiz")
    async def quiz(rid: str, body: ConceptIn = ConceptIn()):
        c = pick(rid, body.concept)
        nothing_pending(rid)
        label = prompts.ui(f"Quiz me on {c['name']}", f"考考我：{c['name']}")
        return await start(rid, label, said="", mode="quiz", prompt=prompts.quiz_prompt(c))

    @app.post("/api/repos/{rid}/learn/teach")
    async def teach(rid: str, body: ConceptIn = ConceptIn()):
        c = pick(rid, body.concept)
        return pose(rid, c["key"], "teach", prompts.pick("TEACH_Q").format(name=c["name"]), "teach")

    @app.post("/api/repos/{rid}/learn/predict")
    async def predict(rid: str):
        need(rid)
        if time.time() - store.last_agent_event(rid) > WATCHING_S:
            raise HTTPException(409, "最近十分钟没有 agent 在这个 repo 里干活，没有下一步可猜")
        return pose(rid, None, "predict", prompts.pick("PREDICT_Q"), "predict")

    @app.post("/api/repos/{rid}/learn/sheet")
    async def make_sheet(rid: str, body: ConceptIn):
        c = pick(rid, body.concept)
        label = prompts.ui(f"Make a quick reference for “{c['name']}”", f"把「{c['name']}」压成一页速查表")
        return await start(rid, label, said="", mode="sheet", prompt=prompts.sheet_prompt(c))

    @app.post("/api/repos/{rid}/learn/probing")
    def probing(rid: str, body: SwitchIn):
        need(rid)
        Learner(store, rid).probing = body.on
        return {}

    @app.post("/api/repos/{rid}/learn/export")
    def export(rid: str, body: CardIn):
        project = need(rid)["name"]
        if not body.q.strip() or not body.a.strip():
            raise HTTPException(400, "问题和答案都不能空")
        try:
            return {"text": add_card(cfg.dsum_cmd, project, body.q.strip(), body.a.strip())}
        except DsumError as e:
            raise HTTPException(502, str(e)) from None

    @app.post("/api/repos/{rid}/probes/{probe_id}/answer")
    async def answer(rid: str, probe_id: int, body: AnswerIn):
        learner, p = need_probe(rid, probe_id)
        if not body.text.strip():
            raise HTTPException(400, "答案是空的。不知道就写「不知道」，或者跳过")
        if p["kind"] != "predict" and engine.busy(rid):
            raise HTTPException(409, "上一个问题还在回答，等它答完再交")
        try:
            p = learner.answer(probe_id, body.text.strip(), body.confidence)
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        if p["kind"] != "predict":
            await judge(rid, learner, p, p["answer"])
        return show(rid, p)

    @app.post("/api/repos/{rid}/probes/{probe_id}/regrade")
    async def regrade(rid: str, probe_id: int):
        learner, p = need_probe(rid, probe_id)
        if p["status"] != "answered":
            raise HTTPException(409, "这道题现在不用判")
        label = prompts.ui("Check answer", "对答案") if p["kind"] == "predict" else prompts.ui("Grade again", "再判一次")
        return await judge(rid, learner, p, label)

    @app.post("/api/repos/{rid}/probes/{probe_id}/void")
    async def void(rid: str, probe_id: int):
        learner, _ = need_probe(rid, probe_id)
        try:
            p = show(rid, learner.void(probe_id))
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        hub.publish(rid, "learn", {})
        return p

    @app.post("/api/repos/{rid}/probes/{probe_id}/skip")
    async def skip(rid: str, probe_id: int):
        learner, _ = need_probe(rid, probe_id)
        try:
            return show(rid, learner.skip(probe_id))
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/repos/{rid}/cancel")
    async def cancel(rid: str):
        need(rid)
        engine.cancel(rid)
        return {}

    @app.post("/api/repos/{rid}/follow")
    def follow(rid: str, body: FollowIn):
        need(rid)
        hub.follow(rid, body.session_id)
        return {}

    @app.get("/api/repos/{rid}/snippet")
    def snippet(rid: str, path: str, start: int, end: int):
        repo = need(rid)
        if not 1 <= start <= end < start + 500:
            raise HTTPException(400, "每次可预览 1 到 500 行代码。")
        try:
            lines = mcp.read_lines(repo["path"], path)
        except TooLarge as e:
            raise HTTPException(413, str(e)) from None
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except (mcp.ToolError, OSError, ValueError) as e:
            raise HTTPException(404, str(e)) from None
        text = "\n".join(lines[start - 1:end])
        if len(text) > 128 * 1024:
            raise HTTPException(413, "代码过长，请缩小预览范围。")
        return {"text": redact(text), "total": len(lines)}

    @app.post("/mcp/{token}")
    async def mcp_call(token: str, request: Request):
        ctx = engine.turns.get(token)
        if not ctx:
            raise HTTPException(404)
        reply = mcp.handle(ctx, await request.json())
        return Response(status_code=202) if reply is None else JSONResponse(reply)

    app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")
    return app
