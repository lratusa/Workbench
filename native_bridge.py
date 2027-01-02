"""Bounded local transport for a newly owned interactive CLI. No arbitrary targets."""
from __future__ import annotations
import ctypes as ct
from ctypes import wintypes as win
import json
import os
from pathlib import Path
import re
import subprocess
import time

import psutil
if os.name=="nt":
    import _winapi as api

ID = re.compile(r"[0-9a-f]{32}")
VER = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
from workbench.config import DATA
from workbench import programs
HOST = DATA / "terminal" / "Workbench-Terminal.exe"

def installed_programs(home, local, prefixes):
    """Mirror the terminal's ordered roots. Do not authorize arbitrary programs from PATH."""
    def pick(items):
        return next((p for p in items if p.is_file()), items[0])

    base = "node_modules/@openai"
    suffix = "vendor/x86_64-pc-windows-msvc/bin/codex.exe"
    packages = ("codex/node_modules/@openai/codex-win32-x64", "codex-win32-x64", "codex")
    paths = [root / base / pkg / suffix for root in prefixes for pkg in packages]
    kimi = pick([root / "node_modules/@moonshot-ai/kimi-code/dist/main.mjs" for root in prefixes])
    host = next((p for p in prefixes if kimi.is_relative_to(p)), prefixes[0])
    providers = {
        "claude": pick([home / ".local/bin/claude.exe", *(
            root / "node_modules/@anthropic-ai/claude-code/bin/claude.exe" for root in prefixes
        )]),
        "codex": pick(paths),
        "kimi": pick([root / "node.exe" for root in [host, *prefixes]]),
        "gemini": local / "agy/bin/agy.exe",
    }
    return providers, kimi, frozenset(paths)


def kimi_standalone(home):
    """The self-contained Kimi CLI installed under KIMI_CODE_HOME/bin, beside the npm pair."""
    raw = os.environ.get("KIMI_CODE_HOME")
    if raw:
        root = Path(raw).expanduser()
        if not root.is_absolute():
            return None
    else:
        root = Path(home) / ".kimi-code"
    return root / "bin" / "kimi.exe"


_home = Path.home()
PROVIDERS, KIMI, _CODEX_PATHS = installed_programs(
    _home, Path(os.environ.get("LOCALAPPDATA") or _home/"AppData/Local"),
    [Path(os.environ.get("APPDATA") or _home/"AppData/Roaming")/"npm",
     Path(os.environ.get("ProgramFiles") or r"C:\Program Files")/"nodejs",
     _home/"anaconda3"],
)
KIMI_EXE = kimi_standalone(_home)


def kimi_standalone_ok():
    """Same choice as programs.program("kimi"): the standalone CLI only when its version matches."""
    return bool(KIMI_EXE) and KIMI_EXE.is_file() and programs.kimi_version(KIMI_EXE) == programs.KIMI_SUPPORTED


def _allowed_executable(agent, path):
    if agent == "codex":
        return path == PROVIDERS[agent] or path in _CODEX_PATHS
    if agent == "kimi":
        if kimi_standalone_ok():
            return path == KIMI_EXE
        return path == PROVIDERS["kimi"]
    return path == PROVIDERS[agent]


STATUSES = frozenset("wait ready version busy occupied draft unavailable closed".split())
RESULTS = frozenset("submitted draft duplicate invalid changed occupied busy unknown too_long".split())


def _kernel():
    k = ct.WinDLL("kernel32", use_last_error=True)
    H, D, P = win.HANDLE, win.DWORD, ct.POINTER(win.DWORD)
    for name, result, args in [
        ("CreateFileW", H, [win.LPCWSTR,D,D,win.LPVOID,D,D,H]),
        ("CloseHandle",win.BOOL,[H]),
        ("GetNamedPipeServerProcessId",win.BOOL,[H,P]),
        ("GetTickCount64",ct.c_ulonglong,[]),
        ("OpenProcess",H,[D,win.BOOL,D]),
        ("TerminateProcess",win.BOOL,[H,win.UINT]),
        ("WaitForSingleObject",D,[H,D]),
        ("GetProcessTimes",win.BOOL,[H]+[ct.POINTER(win.FILETIME)]*4),
        ("ProcessIdToSessionId",win.BOOL,[D,P]),
    ]:
        fn = getattr(k,name)
        fn.restype, fn.argtypes = result,args
    return k


K = _kernel() if os.name == "nt" else None


def _identity(pid):
    """Read exact process creation FILETIME, avoiding float rounding and PID reuse."""
    process = K.OpenProcess(0x1000,False,pid)
    if not process:
        raise OSError("process unavailable")
    try:
        born,exit_time,kernel,user = (win.FILETIME() for _ in range(4))
        sid = win.DWORD()
        if not K.GetProcessTimes(process,born,exit_time,kernel,user) or not K.ProcessIdToSessionId(pid,sid):
            raise OSError("process unavailable")
        return (born.dwHighDateTime << 32) | born.dwLowDateTime, sid.value
    finally:
        K.CloseHandle(process)


def _complete(pair, until):
    ov,code=pair
    if code==api.ERROR_IO_PENDING:
        wait=max(0,int((until-time.monotonic())*1000))
        if api.WaitForSingleObject(ov.event,wait)!=api.WAIT_OBJECT_0:
            ov.cancel()
            ov.GetOverlappedResult(True)
            raise TimeoutError("Terminal request timed out")
    n,code=ov.GetOverlappedResult(True)
    if code:
        raise OSError("Terminal transfer failed")
    return n


def _request(reg, op, **payload):
    """One small message to a verified, local server. No reconnect after writing."""
    key = reg["id"]
    if not ID.fullmatch(key) or op not in ("check","send"):
        raise ValueError("Unknown target")
    name = "\\\\.\\pipe\\WorkbenchMobile-" + key
    budget = time.monotonic() + .48
    while True:
        # OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
        h = K.CreateFileW(name,0xc0000000,0,None,3,0x110000|api.FILE_FLAG_OVERLAPPED,None)
        if h != win.HANDLE(-1).value:
            break
        if ct.get_last_error() != 231 or time.monotonic() >= budget:
            raise OSError("Terminal unavailable")
        time.sleep(.025)
    try:
        n = win.DWORD()
        if not K.GetNamedPipeServerProcessId(h,n) or n.value != reg["pid"]:
            raise OSError("Terminal changed")
        if _identity(n.value)[0] != reg["born"]:
            raise OSError("Terminal changed")
        if op == "send":
            payload["expires"] = K.GetTickCount64()+5400
        data = json.dumps(dict(payload, v=1, op=op, id=key, key=reg["key"]), ensure_ascii=False).encode()
        if len(data)>8192 or _complete(api.WriteFile(h,data,overlapped=True),time.monotonic()+.8)!=len(data):
            raise OSError("Terminal unavailable")
        limit = time.monotonic() + (6.2 if op=="send" else 2.1)
        # The host sends one length-bounded JSON object then waits for disconnect.
        buf=bytearray()
        while len(buf)<1024 and time.monotonic()<limit:
            pair=api.ReadFile(h,1024-len(buf),overlapped=True)
            count=_complete(pair,limit)
            if not count:
                break
            buf.extend(pair[0].getbuffer()[:count])
            try:
                reply=json.loads(buf)
            except (ValueError,UnicodeDecodeError):
                continue
            if isinstance(reply,dict):
                return reply
            break
        raise OSError("Terminal reply unavailable")
    finally:
        K.CloseHandle(h)


def _plain(path):
    return not (path.is_symlink() or path.is_junction())


class Registry:
    """Private registrations are revalidated on every detail read and again before dispatch."""
    def __init__(self, store, root, *, host=HOST):
        self.folder = Path(store)/"native"
        self.root = Path(root).resolve()
        self.host = Path(host)
        self.login = _identity(os.getpid())[1] if K else None

    def current(self, key):
        if not K or not isinstance(key,str) or not ID.fullmatch(key):
            return None
        path = self.folder/(key+".json")
        try:
            if not _plain(self.folder) or not _plain(path) or not path.is_file():
                return None
            st=path.stat()
            if not 0<st.st_size<=8192 or st.st_nlink!=1:
                return None
            reg=json.loads(path.read_bytes())
            if not isinstance(reg,dict) or reg["v"]!=1 or reg["id"]!=key or not ID.fullmatch(reg["key"]):
                return None
            if any(type(reg[k]) is not int or reg[k]<1 for k in ("pid","child","born","child_born")):
                return None
            if reg["agent"] not in PROVIDERS or type(reg["supported"]) is not bool:
                return None
            ver=reg["cli_version"]
            if ver!="" and (not VER.fullmatch(ver) or len(ver)>40):
                return None
            folder=Path(reg["cwd"])
            if not folder.is_absolute() or folder.drive.casefold()!=self.root.drive.casefold():
                return None
            if not folder.resolve(strict=True).relative_to(self.root).parts or not folder.is_dir():
                return None
            if (_identity(reg["pid"])!=(reg["born"],self.login) or
                _identity(reg["child"])!=(reg["child_born"],self.login)):
                return None
            proc,child=psutil.Process(reg["pid"]),psutil.Process(reg["child"])
            if (child.ppid()!=proc.pid or Path(proc.exe())!=self.host or
                not _allowed_executable(reg["agent"],Path(child.exe())) or Path(reg["exe"])!=Path(child.exe()) or
                Path(proc.cwd())!=folder or Path(child.cwd())!=folder):
                return None
            if reg["agent"]=="kimi":
                line=child.cmdline()[1:]
                if Path(child.exe())==KIMI_EXE:
                    if line:
                        return None
                elif not line or Path(line[0])!=KIMI:
                    return None
            reg["started"]=reg["child_born"]/1e7-11644473600
            return reg
        except (ValueError,TypeError,KeyError,IndexError,OverflowError,psutil.Error,OSError,RuntimeError):
            return None

    def list(self):
        if not self.folder.is_dir() or not _plain(self.folder):
            return []
        return [r for path in self.folder.glob("*.json") if (r:=self.current(path.stem))]

    def available(self):
        if not K or self.host!=HOST or self.folder.parent!=HOST.parent.parent:
            return []
        try:
            if not self.host.is_file() or not _plain(self.host) or not _plain(self.host.parent):
                return []
            return [agent for agent,program in PROVIDERS.items()
                    if ((any(p.is_file() for p in _CODEX_PATHS) if agent=="codex" else
                         (kimi_standalone_ok() or (program.is_file() and KIMI.is_file())) if agent=="kimi" else
                         program.is_file()))]
        except OSError:
            return []

    def launch(self,folder,agent):
        """Start only the installed interactive host. No command line or prompt is accepted."""
        if agent not in self.available() or folder.resolve(strict=True).parent!=self.root:
            raise ValueError("Unknown program or project")
        from workbench.agents import child_env
        process=subprocess.Popen([str(self.host),agent],cwd=folder,env=child_env(),close_fds=True,
                                  creationflags=subprocess.CREATE_NEW_CONSOLE)
        born=_identity(process.pid)[0]
        until=time.monotonic()+14
        while time.monotonic()<until and process.poll() is None:
            for reg in self.list():
                if (reg["pid"]==process.pid and reg["born"]==born and reg["agent"]==agent and Path(reg["cwd"])==folder):
                    return reg
            time.sleep(.18)
        # A late registration can appear in the list. A second launch could start two writers.
        return None

    def check(self, reg):
        if not reg["supported"]:
            return {"state":"version"}
        try:
            r=_request(reg,"check")
            if (r["state"] in STATUSES and type(r["epoch"]) is int and r["epoch"]>=0 and
                    type(r["capacity"]) is int and 0<=r["capacity"]<=600):
                return {k:r[k] for k in ("state","epoch","capacity")}
        except (OSError,TypeError,ValueError,KeyError):
            pass
        return {"state":"unavailable"}

    def send(self, reg, text, ticket, epoch):
        fresh=self.current(reg["id"])
        if not fresh or fresh!=reg or not fresh["supported"]:
            return "changed"
        try:
            state=_request(fresh,"send",text=text,ticket=ticket,epoch=epoch).get("state")
            return state if state in RESULTS else "unknown"
        except (OSError,TypeError,ValueError,KeyError):
            return "unknown"

    def close(self, reg):
        """Hold the exact child handle while rechecking the trusted host, process and creation time."""
        return close_exact(reg,lambda:self.current(reg["id"])==reg)


def close_exact(reg,valid):
    if not K or not reg or not valid():
        return "rejected"
    handle=K.OpenProcess(0x1000 | 0x100000 | 0x0001,False,reg["child"])
    if not handle:
        return "rejected"
    try:
        born,exited,kernel,user=(win.FILETIME() for _ in range(4))
        if not K.GetProcessTimes(handle,born,exited,kernel,user):
            return "rejected"
        stamp=(born.dwHighDateTime<<32) | born.dwLowDateTime
        if stamp!=reg["child_born"] or not valid():
            return "rejected"
        if not K.TerminateProcess(handle,1):
            return "rejected"
        return "closed" if K.WaitForSingleObject(handle,1500)==0 else "closing"
    finally:
        K.CloseHandle(handle)
