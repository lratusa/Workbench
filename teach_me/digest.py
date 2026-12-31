"""agent 一轮结束时写两三行小结。用便宜的模型，有每日上限，没人看就不写。"""
import asyncio
import json
import logging
import tempfile
import time

from . import prompts
from .events import Event
from .mcp import format_event

log = logging.getLogger(__name__)
MAX_PROMPT = 30_000
TIMEOUT_S = 180


class Digester:
    def __init__(self, cfg, store, hub):
        self.cfg, self.store, self.hub = cfg, store, hub
        self._one = asyncio.Lock()

    async def on_turn_end(self, rid, session_id):
        async with self._one:
            if not self.hub.has_viewers(rid) or self._used_today() >= self.cfg.digest_daily_cap:
                return
            events = [e for e in self.store.events(rid, limit=2000, session_id=session_id) if e["kind"] != "digest"]
            ends = [i for i, e in enumerate(events) if e["kind"] == "turn_end"]
            if not ends:
                return
            end = events[ends[-1]]
            turn = events[ends[-2] + 1 if len(ends) > 1 else 0:ends[-1]]
            if not any(e["kind"] == "tool_call" for e in turn) or self.store.digest_exists(rid, session_id, end["id"]):
                return
            preference = prompts.language.set(self.hub.viewer_language(rid))
            try:
                text = await self.summarize(prompts.digest_prompt(self._material(turn)))
            except Exception as e:
                log.warning("digest: %s", e)
                self.hub.publish(rid, "watch_error", {"text": f"这一轮的小结没写成：{e}"})
                return
            finally:
                prompts.language.reset(preference)
            row = self.store.add_event(rid, Event(end["ts"] + 0.001, "teach", session_id, "digest", text=text,
                                                  raw_file=f"digest:{session_id}", raw_offset=end["id"]))
            if row:
                self.hub.publish(rid, "event", row)

    def _used_today(self) -> int:
        d = time.localtime()
        return self.store.count_digests(time.mktime((d.tm_year, d.tm_mon, d.tm_mday, 0, 0, 0, 0, 0, -1)))

    @staticmethod
    def _material(turn) -> str:
        """先保用户要求和 agent 自己的话，再按篇幅塞命令和输出。"""
        text = "\n\n".join(format_event(e, 1500 if e["files"] or e["kind"] in ("user_prompt", "assistant_text", "reasoning") else 300) for e in turn)
        if len(text) > MAX_PROMPT:
            text = text[:MAX_PROMPT // 3] + "\n\n…（中间省略）…\n\n" + text[-MAX_PROMPT * 2 // 3:]
        return text

    async def summarize(self, prompt: str) -> str:
        cmd = [*self.cfg.claude_cmd, "-p", "--restricted", "--strict-mcp-config", "--no-session-persistence", "--tools", "",
               "--system-prompt", prompts.pick("DIGEST_SYSTEM"), "--model", self.cfg.digest_model, "--output-format", "json"]
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=tempfile.gettempdir(), stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), TIMEOUT_S)
        except TimeoutError:
            raise RuntimeError("超时") from None
        finally:
            if proc.returncode is None:
                proc.kill()
        try:
            res = json.loads(out.decode("utf-8", "replace"))
        except ValueError:
            raise RuntimeError(err.decode("utf-8", "replace").strip()[:300] or "claude 没有返回结果") from None
        if res.get("is_error") or not str(res.get("result") or "").strip():
            raise RuntimeError(str(res.get("result") or "空结果")[:300])
        return res["result"].strip()
