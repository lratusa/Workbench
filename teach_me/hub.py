"""每个 repo 一个监视循环：读日志和文件变化 → 入库 → 推给打开着的页面。没人看就停。"""
import asyncio
import logging
import threading
import time
from pathlib import Path

from .sources import claude, codex
from .sources.discover import Discoverer, Session
from .sources.files import FileWatcher
from .sources.tail import Tail

log = logging.getLogger(__name__)

POLL_S, DISCOVER_S, FILES_S = 1, 5, 2
LINK_BACK_S = 60
BACKLOG_BYTES = 2_000_000
RECENT_S = 2 * 3600        # 打开页面时自动跟这段时间内动过的会话
LISTED_S = 30 * 86400
MAX_FOLLOWED = 8
FRESH_TURN_S = 120


class _Watch:
    def __init__(self, repo_path, exclude):
        self.files = FileWatcher(repo_path, exclude)
        self.tails: dict[str, tuple[Session, Tail, set]] = {}   # 最后一项：碰过敏感文件的调用
        self.pinned: set[str] = set()
        self.next_discovery = 0.0


class Hub:
    def __init__(self, store, home, exclude):
        self.store, self.exclude = store, exclude
        self.finder = Discoverer(Path(home), exclude)
        self.on_turn_end = None   # async (repo_id, session_id)
        self._watch: dict[str, _Watch] = {}
        self._subs: dict[str, dict[asyncio.Queue, str]] = {}   # 页面 → 它的界面语言
        self._loops: dict[tuple, asyncio.Task] = {}
        self._lock = threading.Lock()
        self._bg: set[asyncio.Task] = set()

    # 订阅
    def subscribe(self, rid, language="zh-CN") -> asyncio.Queue:
        q = asyncio.Queue()
        self._subs.setdefault(rid, {})[q] = language
        # 文件扫描在大 repo 上要好几秒，单独一个循环，不拖住日志
        for name, interval in (("poll_logs", POLL_S), ("poll_files", FILES_S)):
            task = self._loops.get((rid, name))
            if task is None or task.done():
                self._loops[rid, name] = asyncio.create_task(self._loop(rid, name, interval))
        return q

    def unsubscribe(self, rid, q):
        self._subs.get(rid, {}).pop(q, None)

    def has_viewers(self, rid) -> bool:
        return bool(self._subs.get(rid))

    def viewer_language(self, rid) -> str:
        """后台写的小结没有请求头，用最近打开的那个页面的语言。"""
        return next(reversed(self._subs.get(rid, {}).values()), "zh-CN")

    def publish(self, rid, type_, data):
        for q in self._subs.get(rid, ()):
            q.put_nowait({"type": type_, "data": data})

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    async def close(self):
        tasks = [*self._loops.values(), *self._bg]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _loop(self, rid, name, interval):
        while self.has_viewers(rid):
            started = time.monotonic()
            try:
                rows = await asyncio.to_thread(getattr(self, name), rid)
            except Exception as e:  # 一次失败不能让旁观停掉
                log.exception("%s %s", name, rid)
                self.publish(rid, "watch_error", {"text": f"旁观出错，会继续重试：{e}"})
                rows = []
            ended = set()
            for r in rows:
                self.publish(rid, "event", r)
                if r["kind"] == "turn_end" and time.time() - r["ts"] < FRESH_TURN_S:
                    ended.add(r["session_id"])
            if self.on_turn_end:
                for sid in ended:
                    self.spawn(self.on_turn_end(rid, sid))
            await asyncio.sleep(max(interval, 3 * (time.monotonic() - started)))   # 扫得慢就少扫

    # 监视（同步，跑在线程里）
    def _get(self, rid) -> _Watch:
        with self._lock:
            if rid not in self._watch:
                self._watch[rid] = _Watch(self.store.repo(rid)["path"], self.exclude)
            return self._watch[rid]

    def _find(self, rid) -> list[Session]:
        return self.finder.find(self.store.repo(rid)["path"], time.time() - LISTED_S)

    def sessions(self, rid) -> list[dict]:
        w = self._get(rid)
        return [{"source": s.source, "session_id": s.session_id, "mtime": s.mtime, "followed": s.session_id in w.tails}
                for s in self._find(rid)[:40]]

    def follow(self, rid, session_id):
        w = self._get(rid)
        w.pinned.add(session_id)
        w.next_discovery = 0

    def poll_logs(self, rid) -> list[dict]:
        w, now, events = self._get(rid), time.time(), []
        if now >= w.next_discovery:
            w.next_discovery = now + DISCOVER_S
            found = self._find(rid)
            recent = [s for s in found if s.mtime > now - RECENT_S][:MAX_FOLLOWED] or ([] if w.tails else found[:1])
            for s in [*recent, *(s for s in found if s.session_id in w.pinned)]:
                if s.session_id not in w.tails:
                    w.tails[s.session_id] = (s, Tail(s.path, max(s.path.stat().st_size - BACKLOG_BYTES, 0)), set())
        for s, tail, hidden in list(w.tails.values()):
            for offset, rec in tail.read():
                try:
                    events += (claude.parse(rec, str(s.path), offset, hidden) if s.source == "claude"
                               else codex.parse(rec, str(s.path), offset, s.session_id))
                except Exception:   # 读过的行不会再读，坏一条不能连累后面的
                    log.exception("parse %s @%s", s.path, offset)
        return self._save(rid, events)

    def poll_files(self, rid) -> list[dict]:
        return self._save(rid, self._get(rid).files.scan())

    def _save(self, rid, events) -> list[dict]:
        rows = []
        for e in sorted(events, key=lambda e: e.ts):
            try:
                row = self.store.add_event(rid, e)
            except Exception:
                log.exception("save %s @%s", e.raw_file, e.raw_offset)
                continue
            if row:
                rows.append(row)
        if any(r["files"] for r in rows):
            linked = {r["id"]: r for r in self.store.link_file_changes(rid, time.time() - LINK_BACK_S)}
            rows = [linked.pop(r["id"], r) for r in rows] + list(linked.values())
        return rows
