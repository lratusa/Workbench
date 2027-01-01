"""Read the existing Codex daemon and address only a confirmed in-flight turn."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from . import agents

THREAD_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)


def program():
    argv = agents._program("codex")
    if os.name == "nt" and len(argv) == 2:
        # A direct binary lets us stop only this short-lived proxy if it stalls.
        vendor = Path(argv[1]).parent.parent / "node_modules/@openai/codex-win32-x64/vendor"
        binary = vendor / "x86_64-pc-windows-msvc/bin/codex.exe"
        if binary.is_file():
            return [str(binary)]
    return argv


class _Pipes:
    """websocket-client socket interface for 'codex app-server proxy' over standard I/O."""
    def __init__(self, proc):
        self.proc = proc

    def send(self, data):
        n = self.proc.stdin.write(data)
        self.proc.stdin.flush()
        return n

    def recv(self, n):
        return self.proc.stdout.read1(n)

    def close(self):
        self.proc.stdin.close()

    def settimeout(self, _):
        pass  # enforced by a timer on the proxy, including the handshake

    def gettimeout(self):
        return 4


class Refused(Exception):
    pass


class NotRunning(Exception):
    """Codex's background service is off, so it holds no threads. Any other failure stays an error."""


def _rpc(ws):
    seq = 0

    def ask(method, **params):
        nonlocal seq
        seq += 1
        ws.send(json.dumps({"id":seq, "method":method, "params":params}))
        for _ in range(100):
            message = json.loads(ws.recv())
            if message.get("id") == seq and "method" not in message:
                if "error" in message:
                    raise Refused(method)
                return message.get("result") or {}
        raise ValueError("No response")

    ask("initialize", clientInfo={"name":"workbench", "title":"Workbench", "version":"1.0"})
    ws.send(json.dumps({"method":"initialized", "params":{}}))
    return ask


def _read(ws):
    ask = _rpc(ws)
    cursor = None
    for _ in range(10):
        res = ask("thread/loaded/list", limit=100, **({"cursor":cursor} if cursor else {}))
        for sid in res.get("data", []):
            if not isinstance(sid, str) or not THREAD_ID.fullmatch(sid):
                continue
            # No turns: we only want the identity, state and path. History uses the same allowlist as normal logs.
            t = ask("thread/read", threadId=sid, includeTurns=False).get("thread") or {}
            if (t.get("id") == sid and not t.get("parentThreadId") and not t.get("ephemeral")
                    and t.get("source") in ("cli","vscode","appServer","desktop","ide")):
                yield t
        cursor = res.get("nextCursor")
        if not cursor:
            break


def _nobody_there(proc, said):
    """True only if Codex itself says so. A service that is there but fails to answer may still hold threads."""
    try:
        code = proc.wait(2)
    except subprocess.TimeoutExpired:
        return False
    said.seek(0)
    words = said.read(16384)
    if code == 2:
        return b"unrecognized subcommand" in words  # an older Codex, without this service
    # No socket file (2, or 10050 on Windows), or one left behind with nobody listening (111, or 10061 on Windows).
    return code == 1 and bool(re.search(rb"failed to connect to socket.*os error (2|111|10050|10061)\)", words, re.S))


def _proxy(operation):
    """The proxy connects to the existing local control socket. The Host is only the HTTP upgrade label."""
    import websocket
    args = [*program(), "app-server", "proxy"]
    with (tempfile.TemporaryFile() as said,
          subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=said,
                           env=agents.child_env(), creationflags=agents.NO_WINDOW) as proc):
        def expire():
            if proc.poll() is None:
                agents.kill_tree(proc.pid)

        timer = threading.Timer(4, expire)
        timer.daemon = True
        timer.start()
        try:
            try:
                socket = websocket.create_connection("ws://localhost/", socket=_Pipes(proc), suppress_origin=True, timeout=4)
            except (websocket.WebSocketException, OSError) as error:
                if _nobody_there(proc, said):
                    raise NotRunning from error
                raise
            return operation(socket)
        finally:
            timer.cancel()
            expire()


def loaded():
    if not Path(program()[0]).is_file():
        return []
    try:
        return _proxy(lambda ws: list(_read(ws)))
    except NotRunning:
        return []


def steer_params(sid,turn,text,ticket,images=()):
    return dict(threadId=sid,expectedTurnId=turn,clientUserMessageId=ticket,
                input=[{"type":"text","text":text,"text_elements":[]},
                       *({"type":"localImage","path":str(p)} for p in images)])


def steer_request(ask, sid, turn, text, ticket, images=()):
    """Only an acknowledgement of the same turn counts. Never enqueue or resume here."""
    try:
        ack = ask("turn/steer", **steer_params(sid,turn,text,ticket,images))
        return "steered" if ack.get("turnId")==turn else "unknown"
    except Refused:
        return "rejected"


def active_turn(ask, sid, cwd):
    info = ask("thread/read",threadId=sid,includeTurns=False).get("thread") or {}
    status = info.get("status") or {}
    if (info.get("id")!=sid or info.get("ephemeral") or info.get("parentThreadId")
            or info.get("source") not in ("cli","vscode","appServer","desktop","ide")
            or info.get("canAcceptDirectInput") is False or status.get("type")!="active"
            or status.get("activeFlags") or not cwd or not info.get("cwd")
            or Path(info["cwd"].removeprefix("\\\\?\\"))!=Path(cwd)):
        return None
    turns = ask("thread/turns/list",threadId=sid,limit=1,sortDirection="desc",itemsView="notLoaded").get("data")
    if not turns or len(turns)!=1 or turns[0].get("status")!="inProgress":
        return None
    value=turns[0].get("id")
    return value if isinstance(value,str) and THREAD_ID.fullmatch(value) else None


def live_turn(sid, cwd, *, turn=None, text=None, ticket=None, interrupt=False, images=()):
    """No user content leaves this process until both the thread and its active turn match."""
    if not isinstance(sid,str) or not THREAD_ID.fullmatch(sid):
        return "rejected" if turn else None
    sent = False
    def visit(ws):
        nonlocal sent
        ask = _rpc(ws)
        current = active_turn(ask,sid,cwd)
        if turn is None:
            return current
        if not current or current!=turn:
            return "rejected"
        sent = True
        if interrupt:
            ask("turn/interrupt",threadId=sid,turnId=turn)
            return "interrupting"
        return steer_request(ask,sid,turn,text,ticket,images)
    try:
        return _proxy(visit)
    except Refused:
        return "rejected" if turn else None
    except Exception:
        # Proxy disconnects and malformed replies can happen after acceptance.
        return ("unknown" if sent else "rejected") if turn else None
