"""SQLite 存储。一个连接加一把锁：写入量很小，不值得上连接池。"""
import json
import sqlite3
import threading
import time
from pathlib import Path

from .events import Event
from .safety import norm, repo_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos(id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL, added REAL NOT NULL, tutor_session TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id TEXT NOT NULL, ts REAL NOT NULL, source TEXT, session_id TEXT, kind TEXT, text TEXT,
  files TEXT NOT NULL, call_id TEXT NOT NULL, tool TEXT, raw_file TEXT, raw_offset INTEGER, diff TEXT, step_call_id TEXT,
  UNIQUE(repo_id, raw_file, raw_offset, kind, call_id));
CREATE INDEX IF NOT EXISTS events_ts ON events(repo_id, ts);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id TEXT NOT NULL, ts REAL NOT NULL, role TEXT, text TEXT, meta TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cards(id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id TEXT NOT NULL, message_id INTEGER, ts REAL NOT NULL, kind TEXT, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS concepts(repo_id TEXT NOT NULL, key TEXT NOT NULL, pos INTEGER, name TEXT, about TEXT, layer TEXT, level INTEGER, core INTEGER,
  prereqs TEXT NOT NULL, PRIMARY KEY(repo_id, key));
CREATE TABLE IF NOT EXISTS evidence(id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id TEXT NOT NULL, key TEXT NOT NULL, layer TEXT, ts REAL NOT NULL,
  source TEXT, result TEXT, confidence INTEGER, quote TEXT, note TEXT, first INTEGER, probe_id INTEGER);
CREATE TABLE IF NOT EXISTS probes(id INTEGER PRIMARY KEY AUTOINCREMENT, repo_id TEXT NOT NULL, message_id INTEGER, key TEXT, kind TEXT, question TEXT,
  expected TEXT, ts REAL NOT NULL, round INTEGER, status TEXT, answer TEXT, confidence INTEGER, answered REAL, result TEXT, feedback TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sheets(repo_id TEXT NOT NULL, key TEXT NOT NULL, ts REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(repo_id, key));
CREATE TABLE IF NOT EXISTS settings(repo_id TEXT NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(repo_id, name));
"""
JSON_COLS = ("files", "meta", "payload", "prereqs", "feedback")
LINK_WINDOW_S = 10
WRITERS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "改文件")   # 读过这个文件的步骤不算


def _basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1].lower()


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;" + SCHEMA)

    def _q(self, sql, args=()) -> list[dict]:
        with self._lock, self._db:
            rows = [dict(r) for r in self._db.execute(sql, args)]
        for r in rows:
            for c in JSON_COLS:
                if c in r:
                    r[c] = json.loads(r[c])
        return rows

    def _insert(self, table, **vals) -> dict | None:
        vals = {k: json.dumps(v, ensure_ascii=False) if k in JSON_COLS else v for k, v in vals.items()}
        cols = ",".join(vals)
        rows = self._q(f"INSERT OR IGNORE INTO {table}({cols}) VALUES({','.join('?' * len(vals))}) RETURNING *", tuple(vals.values()))
        return rows[0] if rows else None

    # repos
    def add_repo(self, path) -> dict:
        full, rid = Path(path).resolve(), repo_id(path)
        self._insert("repos", id=rid, path=str(full), name=full.name or str(full), added=time.time())
        return self.repo(rid)

    def repos(self) -> list[dict]:
        return self._q("SELECT * FROM repos ORDER BY added DESC")

    def repo(self, rid) -> dict | None:
        rows = self._q("SELECT * FROM repos WHERE id=?", (rid,))
        return rows[0] if rows else None

    def tutor_session(self, rid) -> str | None:
        return self.repo(rid)["tutor_session"]

    def set_tutor_session(self, rid, sid):
        self._q("UPDATE repos SET tutor_session=? WHERE id=?", (sid, rid))

    # events
    def add_event(self, rid, e: Event) -> dict | None:
        return self._insert("events", repo_id=rid, **{**e.dict(), "call_id": e.call_id or ""})

    def event(self, rid, event_id) -> dict | None:
        rows = self._q("SELECT * FROM events WHERE repo_id=? AND id=?", (rid, event_id))
        return rows[0] if rows else None

    def events(self, rid, limit=300, session_id=None, text=None, before=None) -> list[dict]:
        """最近的若干条，按时间正序。before=(ts, id) 往更早翻页。"""
        sql, args = "SELECT * FROM events WHERE repo_id=?", [rid]
        if before:
            sql, args = sql + " AND (ts<? OR (ts=? AND id<?))", args + [before[0], before[0], before[1]]
        if session_id:
            sql, args = sql + " AND session_id=?", args + [session_id]
        if text:
            sql, args = sql + " AND (instr(lower(text),lower(?)) OR instr(lower(files),lower(?)))", args + [text, text]
        return self._q(sql + " ORDER BY ts DESC, id DESC LIMIT ?", (*args, limit))[::-1]

    def step(self, rid, call_id) -> list[dict]:
        """一次工具调用、它的结果，以及它造成的文件变化。"""
        return self._q("SELECT * FROM events WHERE repo_id=? AND (call_id=? OR step_call_id=?) ORDER BY ts, id", (rid, call_id, call_id))

    def writes_between(self, rid, since, until, limit=10) -> list[dict]:
        """改文件的步骤，以及磁盘上的变化（agent 用命令改文件时只有后者）。"""
        return self._q(f"SELECT * FROM events WHERE repo_id=? AND ts>? AND ts<? AND (kind='file_change' OR (kind='tool_call' AND tool IN "
                       f"({','.join('?' * len(WRITERS))}))) ORDER BY ts, id LIMIT ?", (rid, since, until, *WRITERS, limit))

    def last_agent_event(self, rid) -> float:
        return self._q("SELECT max(ts) t FROM events WHERE repo_id=? AND source IN ('claude','codex')", (rid,))[0]["t"] or 0

    def digest_exists(self, rid, session_id, turn_end_id) -> bool:
        return bool(self._q("SELECT id FROM events WHERE repo_id=? AND kind='digest' AND session_id=? AND raw_offset=?", (rid, session_id, turn_end_id)))

    def count_digests(self, since) -> int:
        return self._q("SELECT count(*) n FROM events WHERE kind='digest' AND ts>=?", (since,))[0]["n"]

    def link_file_changes(self, rid, since) -> list[dict]:
        """把文件变化挂到造成它的那一步。日志和磁盘谁先到都行。"""
        changes = self._q("SELECT * FROM events WHERE repo_id=? AND kind='file_change' AND step_call_id IS NULL AND ts>=? ORDER BY ts DESC LIMIT 50", (rid, since))
        out = []
        for c in changes:
            calls = self._q(f"SELECT call_id, files FROM events WHERE repo_id=? AND ts BETWEEN ? AND ? AND kind='tool_call' AND files!='[]' "
                            f"AND call_id!='' AND tool IN ({','.join('?' * len(WRITERS))}) ORDER BY abs(ts-?)",
                            (rid, c["ts"] - LINK_WINDOW_S, c["ts"] + LINK_WINDOW_S, *WRITERS, c["ts"]))
            name, target = _basename(c["files"][0]), norm(c["files"][0])
            # 先比文件名：norm 要访问磁盘
            hit = next((x["call_id"] for x in calls if any(_basename(f) == name and norm(f) == target for f in x["files"])), None)
            if hit:
                out += self._q("UPDATE events SET step_call_id=? WHERE id=? RETURNING *", (hit, c["id"]))
        return out

    # chat
    def add_message(self, rid, role, text, meta=None) -> dict:
        return self._insert("messages", repo_id=rid, ts=time.time(), role=role, text=text, meta=meta or {})

    def chat_answers_since(self, rid, ts) -> int:
        """上次出题之后，正常讲完的普通回答有几个。"""
        rows = self._q("SELECT meta FROM messages WHERE repo_id=? AND role='assistant' AND ts>?", (rid, ts))
        return sum(r["meta"].get("mode", "chat") == "chat" and not any(r["meta"].get(k) for k in ("error", "stopped", "running")) for r in rows)

    def update_message(self, message_id, text, meta) -> dict:
        return self._q("UPDATE messages SET text=?, meta=? WHERE id=? RETURNING *",
                       (text, json.dumps(meta, ensure_ascii=False), message_id))[0]

    def mark_interrupted(self):
        """上次退出时还没答完的回答，不要永远显示「正在回答」。"""
        self._q("UPDATE messages SET meta=? WHERE meta LIKE '%\"running\": true%'", (json.dumps({"stopped": True}),))

    def messages(self, rid, limit=200) -> list[dict]:
        return self._q("SELECT * FROM messages WHERE repo_id=? ORDER BY id DESC LIMIT ?", (rid, limit))[::-1]

    def add_card(self, rid, message_id, kind, payload: dict) -> dict:
        return self._insert("cards", repo_id=rid, message_id=message_id, ts=time.time(), kind=kind, payload=payload)

    def cards(self, rid, limit=200) -> list[dict]:
        return self._q("SELECT * FROM cards WHERE repo_id=? ORDER BY id DESC LIMIT ?", (rid, limit))[::-1]

    # learning
    def replace_concepts(self, rid, concepts: list[dict]):
        with self._lock:
            self._q("DELETE FROM concepts WHERE repo_id=?", (rid,))
            for i, c in enumerate(concepts):
                self._insert("concepts", repo_id=rid, pos=i, **c)

    def concepts(self, rid) -> list[dict]:
        return self._q("SELECT * FROM concepts WHERE repo_id=? ORDER BY level, pos", (rid,))

    def shared_concepts(self, but) -> list[dict]:
        """别的 repo 里已有的 L0 概念，建新地图时沿用它们的 key。"""
        return self._q("SELECT key, max(name) name FROM concepts WHERE layer='L0' AND repo_id!=? GROUP BY key ORDER BY key", (but,))

    def add_evidence(self, rid, **vals) -> dict:
        return self._insert("evidence", repo_id=rid, **{"ts": time.time(), **vals})

    def evidence(self, rid, key, shared: bool) -> list[dict]:
        rows = self._q("SELECT e.*, r.name repo FROM evidence e JOIN repos r ON r.id=e.repo_id WHERE key=? AND (repo_id=? OR (? AND layer='L0')) ORDER BY ts, e.id",
                       (key, rid, shared))
        return [{**r, "first": bool(r["first"])} for r in rows]

    def add_probe(self, rid, **vals) -> dict:
        return self._insert("probes", repo_id=rid, ts=time.time(), status="open", feedback={}, **vals)

    def update_probe(self, probe_id, was, **vals) -> dict | None:
        """只有状态还是 was 时才改，否则返回 None。"""
        vals = {k: json.dumps(v, ensure_ascii=False) if k in JSON_COLS else v for k, v in vals.items()}
        rows = self._q(f"UPDATE probes SET {','.join(f'{k}=?' for k in vals)} WHERE id=? AND status=? RETURNING *", (*vals.values(), probe_id, was))
        return rows[0] if rows else None

    def drop_evidence(self, probe_id):
        self._q("DELETE FROM evidence WHERE probe_id=?", (probe_id,))

    def keys_with_evidence(self, rid) -> set[str]:
        return {r["key"] for r in self._q("SELECT DISTINCT key FROM evidence WHERE repo_id=?", (rid,))}

    def probe(self, rid, probe_id) -> dict | None:
        rows = self._q("SELECT * FROM probes WHERE repo_id=? AND id=?", (rid, probe_id))
        return rows[0] if rows else None

    def probes(self, rid, limit=200) -> list[dict]:
        return self._q("SELECT * FROM probes WHERE repo_id=? ORDER BY id DESC LIMIT ?", (rid, limit))[::-1]

    def put_sheet(self, rid, key, payload: dict):
        self._q("REPLACE INTO sheets VALUES(?,?,?,?)", (rid, key, time.time(), json.dumps(payload, ensure_ascii=False)))

    def sheets(self, rid) -> dict[str, dict]:
        return {r["key"]: r["payload"] for r in self._q("SELECT * FROM sheets WHERE repo_id=? ORDER BY ts", (rid,))}

    def setting(self, rid, name, default=None):
        rows = self._q("SELECT payload FROM settings WHERE repo_id=? AND name=?", (rid, name))
        return rows[0]["payload"] if rows else default

    def set_setting(self, rid, name, value):
        self._q("REPLACE INTO settings VALUES(?,?,?)", (rid, name, json.dumps(value, ensure_ascii=False)))
