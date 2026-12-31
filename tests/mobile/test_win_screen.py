"""Hidden disposable console process. No real AI process receives input."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

import native_bridge
from workbench import terminal_pad as pad


@pytest.mark.skipif(os.environ.get("WORKBENCH_TEST_CONSOLE")!="1" or os.name!="nt",reason="Win32 console")
def test_one_hidden_cli_gets_only_the_explicit_keys(tmp_path):
    log=tmp_path/"result.log"
    stub=r"""
import ctypes as c,time,sys,json,os
from ctypes import wintypes as w
from pathlib import Path
path=Path(sys.argv[1])
k=c.WinDLL("kernel32")
inp=k.GetStdHandle(-10)
assert k.SetConsoleMode(inp,0x208)
print("Codex   shift+← to answer\n> Ask Codex",flush=True)
with path.open("w",encoding="utf8") as f:
    f.write('ready\n')
    f.flush()
    end=time.monotonic()+20
    while time.monotonic()<end:
        if k.WaitForSingleObject(inp,50)!=0:continue
        n=w.DWORD()
        raw=(c.c_ubyte*20)()
        if k.ReadConsoleInputW(inp,raw,1,c.byref(n)) and n.value and raw[0]==1 and raw[4]:
            import struct
            code,ch,flags=struct.unpack_from('<H2xHI',raw,10)
            f.write(str((code,ch,flags))+'\n');f.flush()
            if ch==0x00d7:print("screen changed",flush=True)
            if code==13 or ch==13:break
"""
    si=subprocess.STARTUPINFO()
    si.dwFlags|=subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow=subprocess.SW_HIDE
    p=subprocess.Popen([sys._base_executable,"-I","-X","utf8","-c",stub,str(log)],
                        creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=si)
    try:
        for i in range(40):
            if log.exists() and log.stat().st_size:break
            time.sleep(.05)
        assert log.exists()
        peer=dict(child=p.pid,child_born=native_bridge._identity(p.pid)[0],agent="codex",owners=[])
        frame=pad.operate(peer)
        assert frame.get("signature"),frame.get("status")
        assert "Ask Codex" in "".join(frame["rows"])
        def send(key,text="",signature=None):
            return pad.operate(peer,dict(key=key,text=text,signature=signature or frame["signature"]))["status"]
        assert send("shift_left")=="pressed"
        assert send("type","核对×")=="typed"
        time.sleep(.08)
        assert send("enter")=="changed"
        assert send("enter",signature=pad.operate(peer)["signature"])=="pressed"
        try:
            assert p.wait(3)==0
        except subprocess.TimeoutExpired:
            pytest.fail(log.read_text("utf8"))
        rows=log.read_text("utf8").splitlines()
        # ENABLE_VIRTUAL_TERMINAL_INPUT turns Shift+Left into the xterm
        # modified cursor sequence, as received by a real TUI.
        import ast
        assert "".join(chr(ast.literal_eval(x)[1]) for x in rows[1:])=="\x1b[1;2D核对×\r"
        assert pad.operate(peer)["status"]=="unavailable"
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(5)
