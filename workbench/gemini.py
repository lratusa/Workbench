"""Read the public user and reply fields of Antigravity CLI and legacy Gemini chats.

The Antigravity on-disk format is version-specific. Never dump a blob or try unknown fields.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .transcript import entry

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}")


def _open(path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.25)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _number(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        b = data[offset]
        offset += 1
        value |= (b & 127) << shift
        if b < 128:
            return value, offset
    raise ValueError("invalid field")


def _field(data, tag):
    """Return one length-delimited protobuf field, with strict bounds. No arbitrary nested traversal."""
    offset = 0
    while offset < len(data):
        key, offset = _number(data, offset)
        wire = key & 7
        if key < 8:
            break
        if wire == 2:
            size, offset = _number(data, offset)
            if size > len(data) - offset:
                break
            if key >> 3 == tag:
                return data[offset:offset + size]
            offset += size
        elif wire == 0:
            _, offset = _number(data, offset)
        elif wire in (1, 5):
            offset += 8 if wire == 1 else 4
        else:
            break
    return b""


def database_page(path, before, limit, mode):
    items = []
    if mode not in ("chat", "all"):
        return {"items": [], "before": None}
    end = min(int(before.split(".")[0]), 2**63-1) if before else 2**63-1
    try:
        with closing(_open(path)) as db:
            rows = db.execute("""SELECT idx,step_type,step_payload FROM steps WHERE idx < ?
                                 AND step_type IN (14,15) AND step_format=0 AND length(step_payload)<=2097152
                                 ORDER BY idx DESC LIMIT 1024""", (end,))
            for index, kind, data in rows:
                if len(items) >= limit:
                    return {"items": items[::-1], "before": str(index + 1)}
                try:
                    # USER_INPUT.user_response and AGENT_RESPONSE.response text only.
                    outer, inner, who = (19, 2, "user") if kind == 14 else (20, 1, "assistant")
                    words = _field(_field(data, outer), inner).decode("utf-8")
                    if row := entry("chat", words, who=who, id=str(index)):
                        items.append(row)
                except (IndexError, ValueError, TypeError, OverflowError):
                    continue
    except (OSError, sqlite3.Error):
        return {"items": [], "before": None, "unavailable": True}
    return {"items": items[::-1], "before": None}


def legacy_page(path, before, limit, mode):
    from .transcript import _events, matches
    try:
        if path.stat().st_size > 16 << 20:
            return {"items": [], "before": None, "unavailable": True}
        rows = json.loads(path.read_bytes())["messages"]
        end = min(int(before.split(".")[0]), len(rows)) if before else len(rows)
        items = []
        for i in range(end - 1, -1, -1):
            for item in _events(rows[i], "gemini", {}, i):
                if item and matches(item, mode):
                    items.insert(0, {**item, "id": str(i)})
            if len(items) >= limit:
                return {"items": items, "before": str(i) if i else None}
        return {"items": items, "before": None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"items": [], "before": None, "unavailable": True}


def _paths(home):
    root = home / ".gemini/antigravity-cli"
    try:
        with closing(_open(root / "conversation_summaries.db")) as db:
            for sid, title, uris, stamp, active, waiting in db.execute(
                """SELECT conversation_id,title,workspace_uris,last_modified_time,not_fully_idle,has_waiting_steps
                   FROM conversation_summaries ORDER BY last_modified_time DESC LIMIT 1000"""
            ):
                try:
                    if not ID.fullmatch(sid):
                        continue
                    uri = urlsplit(json.loads(uris)[0])
                    if uri.scheme != "file" or uri.netloc:
                        continue
                    cwd = url2pathname(uri.path)
                    log = root / "conversations" / (sid + ".db")
                    status = "needs you" if waiting else "working" if active else "idle"
                    if log.is_file():
                        yield sid, title, cwd, log, datetime.fromisoformat(stamp).timestamp(), status
                except (OSError, TypeError, ValueError, IndexError, KeyError, OverflowError):
                    continue
    except (OSError, sqlite3.Error):
        pass
    for folder in (home / ".gemini/tmp").glob("*/chats"):
        try:
            cwd = (folder.parent / ".project_root").read_text("utf-8").strip()
        except OSError:
            continue
        for log in folder.glob("session-*.json*"):
            try:
                with log.open("rb") as f:
                    if log.suffix == ".jsonl":
                        sid = json.loads(f.readline(65536)).get("sessionId")
                    elif log.suffix == ".json" and log.stat().st_size < 16 << 20:
                        sid = json.load(f).get("sessionId")
                    else:
                        continue
                if ID.fullmatch(sid):
                    yield sid, None, cwd, log, log.stat().st_mtime, "open"
            except (OSError, ValueError, TypeError, AttributeError):
                continue


def discover(home, procs):
    if not procs:
        return
    candidates = sorted(_paths(home), key=lambda row: row[4], reverse=True)
    used = set()
    def explicit(proc):
        flags = ("--conversation", "--resume", "-r", "--session-id")
        for i, arg in enumerate(proc.args):
            key, sep, value = arg.partition("=")
            if key in flags:
                return value if sep else next(iter(proc.args[i+1:i+2]), None)
        return None

    for proc in sorted(procs, key=lambda p: (not explicit(p), -p.started)):
        named = explicit(proc)
        free = [r for r in candidates if r[0] not in used]
        selected = next((r for r in free if r[0] == named), None) if named else next(
            (r for r in free if r[4] >= proc.started - 2 and PureWindowsPath(r[2]) == PureWindowsPath(proc.cwd)), None)

        if selected:
            used.add(selected[0])
        yield proc, selected
