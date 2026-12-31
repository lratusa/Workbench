"""每轮对话起一个 claude -p 子进程，解析它的 stream-json，推给页面。"""
import asyncio
import json
import re
import secrets
import uuid
from pathlib import Path

from . import mcp
from .learn import Learner
from .mcp import TurnContext
from .prompts import learning_block, pick, step_prompt
from .refs import ref_ok
from .safety import SENSITIVE

TIMEOUT_S = 900
LINE_LIMIT = 64 * 1024 * 1024   # stream-json 一行可能带着整个文件
TOOLS = "Read,Grep,Glob"
MCP_TOOLS = ",".join(f"mcp__tm__{t['name']}" for t in mcp.TOOLS)
PROBE_EVERY = 3   # 每讲完几轮，下一轮带一道题
_REF = re.compile(r"(?<![\w./\\-])((?:[\w.-]+[/\\])*[\w.-]+\.([A-Za-z]\w*)):(\d+)(?:-(\d+))?")
_HOSTS = {"com", "cn", "org", "net", "io", "ai", "dev", "local"}


class Busy(Exception):
    pass


class TurnFailed(Exception):
    pass


def check_refs(repo, text) -> list[str]:
    bad = []
    for m in _REF.finditer(text):
        path, ext, a, b = m.groups()
        if ext.lower() not in _HOSTS and not ref_ok(repo, path, int(a), int(b or a)) and m[0] not in bad:
            bad.append(m[0])
    return bad


class Engine:
    def __init__(self, cfg, store, hub, data_dir):
        self.cfg, self.store, self.hub, self.data_dir = cfg, store, hub, Path(data_dir)
        self.turns: dict[str, TurnContext] = {}      # MCP token → 本轮上下文
        self._tasks: dict[str, asyncio.Task] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._stopped: set[str] = set()
        self._bufs: dict[str, list[str]] = {}

    def busy(self, rid) -> bool:
        return rid in self._tasks and not self._tasks[rid].done()

    def _probe_due(self, rid, learner) -> bool:
        mapped = self.store.setting(rid, "map")
        if not mapped or not learner.probing or learner.pending():
            return False
        last = max([mapped["ts"], *(p["ts"] for p in learner.probes()[-1:])])
        return self.store.chat_answers_since(rid, last) >= PROBE_EVERY

    async def ask(self, rid, text, step_event_id=None, mode="chat", prompt=None, probe_id=None, said=None) -> int:
        """text 显示在对话里；prompt 真正发给模型，默认就是 text；said 是用户自己的话，按钮替他发的要传空。"""
        if self.busy(rid):
            raise Busy
        event = self.store.event(rid, step_event_id) if step_event_id else None
        prompt = prompt or (step_prompt(self.store, rid, event, text) if event else text)
        learner = Learner(self.store, rid)
        may_ask = mode == "quiz" or (mode == "chat" and self._probe_due(rid, learner))
        if mode != "map":
            prompt = learning_block(learner.overview(), mode, may_ask, learner.pending()) + prompt
        prompt = pick("REPLY_IN") + prompt
        meta = {k: v for k, v in (("step", step_event_id if event else None), ("probe", probe_id)) if v}
        self.hub.publish(rid, "message", self.store.add_message(rid, "user", text, meta))
        answer = self.store.add_message(rid, "assistant", "", {"running": True, "mode": mode})
        self.hub.publish(rid, "message", answer)
        self._stopped.discard(rid)
        self._tasks[rid] = self.hub.spawn(self._turn(rid, answer["id"], prompt, mode, {"user_text": text if said is None else said, "probe_id": probe_id, "may_ask": may_ask, "may_map": mode == "map"}))
        return answer["id"]

    def partial(self, rid) -> str | None:
        """正在写的回答；页面中途刷新时用它接上。"""
        return "".join(self._bufs[rid]) if rid in self._bufs else None

    async def wait(self, rid):
        await self._tasks[rid]

    def cancel(self, rid):
        if self.busy(rid):
            self._stopped.add(rid)
            self._kill(rid)

    def _kill(self, rid):
        proc = self._procs.get(rid)
        if proc and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    async def _turn(self, rid, mid, prompt, mode, turn):
        repo = self.store.repo(rid)["path"]
        buf, meta, failure = [], {"mode": mode}, None
        self._bufs[rid] = buf
        try:
            for attempt in range(2):
                try:
                    await asyncio.wait_for(self._run(rid, mid, repo, prompt, buf, turn), TIMEOUT_S)
                    break
                except TurnFailed as e:
                    if "No conversation found" in str(e) and attempt == 0:
                        self.store.set_tutor_session(rid, None)
                        continue
                    raise
        except TurnFailed as e:
            failure = str(e)
        except TimeoutError:
            failure = f"超过 {TIMEOUT_S // 60} 分钟没答完，已停止。"
        except asyncio.CancelledError:
            meta["stopped"] = True
            raise
        except Exception as e:
            failure = f"出错了：{e}"
        finally:
            self._kill(rid)
            self._bufs.pop(rid, None)
            text = "".join(buf).strip()
            if rid in self._stopped:
                meta["stopped"], failure = True, None
            if failure:
                meta["error"] = failure
            else:
                meta["bad_refs"] = check_refs(repo, text)
            row = self.store.update_message(mid, text, meta)
            self.hub.publish(rid, "error" if failure else "done", {**row, **({"text": failure, "partial": text} if failure else {})})

    async def _run(self, rid, mid, repo, prompt, buf, turn):
        home = self.data_dir / "repos" / rid / "home"
        home.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(24)
        self.turns[token] = TurnContext(rid, repo, mid, self.store, lambda t, d: self.hub.publish(rid, t, d), **turn)
        old = self.store.tutor_session(rid)
        sid = old or str(uuid.uuid4())
        servers = {"mcpServers": {"tm": {"type": "http", "url": f"http://127.0.0.1:{self.cfg.port}{self.cfg.prefix}/mcp/{token}"}}}
        deny = [f"Read({root}**/{pat})" for pat in SENSITIVE for root in ("", "//")]
        cmd = [*self.cfg.claude_cmd, "-p", "--restricted", "--strict-mcp-config", "--mcp-config", json.dumps(servers),
               "--tools", TOOLS, "--allowedTools", f"{TOOLS},{MCP_TOOLS}", "--permission-mode", "dontAsk",
               "--settings", json.dumps({"permissions": {"deny": deny}}), "--add-dir", repo,
               "--model", self.cfg.tutor_model, "--system-prompt", pick("TUTOR").format(repo=repo),
               "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--resume" if old else "--session-id", sid]
        proc = stderr = None
        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, cwd=home, limit=LINE_LIMIT, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            except OSError as e:
                raise TurnFailed(f"启动不了 claude 命令（{cmd[0]}）：{e}") from e
            self._procs[rid] = proc
            if rid in self._stopped:
                proc.kill()
            stderr = asyncio.create_task(proc.stderr.read())
            try:
                proc.stdin.write(prompt.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass
            result = None
            async for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("type") == "system" and msg.get("subtype") == "init":
                    self.store.set_tutor_session(rid, sid)
                elif msg.get("type") == "result":
                    result = msg
                else:
                    self._on_message(rid, mid, msg, buf)
            await proc.wait()
            err = (await stderr).decode("utf-8", "replace").strip()
            if rid in self._stopped:
                return
            if result is None or result.get("is_error"):
                raise TurnFailed(str((result or {}).get("result") or err or f"claude 意外退出（{proc.returncode}）")[:1000])
        finally:
            self.turns.pop(token, None)
            # A timeout or server shutdown can cancel the read loop mid-response.
            # Revoke the tool first, then drain the pipes while the event loop is alive.
            if proc is not None:
                self._kill(rid)
                self._procs.pop(rid, None)
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
                drains = [proc.wait(), proc.stdout.read()]
                if stderr is not None:
                    drains.append(stderr)
                try:
                    async with asyncio.timeout(3):
                        await asyncio.gather(*drains, return_exceptions=True)
                except TimeoutError:
                    # An exiting grandchild may still have an inherited pipe open.
                    # The directly launched process was already stopped above.
                    pass

    def _on_message(self, rid, mid, msg, buf):
        kind = msg.get("type")
        if kind == "stream_event":
            ev = msg.get("event") or {}
            if ev.get("type") == "content_block_start" and (ev.get("content_block") or {}).get("type") == "text":
                self._break(rid, mid, buf)
            delta = ev.get("delta") or {}
            if ev.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                self._emit(rid, mid, buf, delta["text"])
            return
        if kind not in ("assistant", "user"):
            return   # 其他类型的 message 可能是一段文字，例如 permission_denied
        content = (msg.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if kind == "assistant" and b.get("type") == "tool_use":
                inp = b.get("input") or {}
                detail = inp.get("title") or inp.get("file_path") or inp.get("path") or inp.get("pattern") or ""
                self.hub.publish(rid, "tool", {"message_id": mid, "name": b["name"].removeprefix("mcp__tm__"), "detail": str(detail)})
            if kind == "user" and b.get("type") == "tool_result":
                m = re.match(r"已显示 card #(\d+)", _text(b.get("content")))
                if m:
                    self._break(rid, mid, buf)
                    self._emit(rid, mid, buf, f"[[card:{m[1]}]]")

    def _emit(self, rid, mid, buf, text):
        self.hub.publish(rid, "delta", {"message_id": mid, "at": sum(map(_js_len, buf)), "text": text})
        buf.append(text)

    def _break(self, rid, mid, buf):
        if buf:
            self._emit(rid, mid, buf, "\n\n")


def _js_len(s: str) -> int:
    """浏览器按 UTF-16 数长度，一个 emoji 算 2。"""
    return len(s.encode("utf-16-le", "replace")) // 2


def _text(content) -> str:
    if isinstance(content, list):
        return "".join(c.get("text") or "" for c in content if isinstance(c, dict))
    return content if isinstance(content, str) else ""
