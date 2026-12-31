"""One-shot Win32 console I/O for the target previously verified by terminal_pad.

No global input, no focus changes, and no history capture. Only a visible
character grid, only while the foreground CLI still owns a raw-mode console.
"""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
import re
import sys

# virtual key, UTF-16 unit, Win32 modifier mask
KEYS={
    "up":(38,0,0),"down":(40,0,0),"left":(37,0,0),"right":(39,0,0),
    "shift_left":(37,0,16),"shift_right":(39,0,16),"shift_tab":(9,9,16),
    "escape":(27,27,0),"enter":(13,13,0),"shift_enter":(13,13,16),
    "tab":(9,9,0),"backspace":(8,8,0),"delete":(46,0,0),"space":(32,32,0),
    "home":(36,0,0),"end":(35,0,0),"page_up":(33,0,0),"page_down":(34,0,0),
    **{"ctrl_"+x:(ord(x.upper()),ord(x)-96,8) for x in "acdeghijklnoprtuwxy"},
}


class Coord(c.Structure):
    _fields_=[("x",c.c_short),("y",c.c_short)]


class Rect(c.Structure):
    _fields_=[(v,c.c_short) for v in ("left","top","right","bottom")]


class Info(c.Structure):
    _fields_=[("size",Coord),("cursor",Coord),("attrs",w.WORD),("rect",Rect),("max",Coord)]


class Char(c.Structure):
    _fields_=[("u",w.WORD),("attr",w.WORD)]


class Input(c.Structure):
    _fields_=[("event",w.WORD),("down",w.BOOL),("repeat",w.WORD),("vk",w.WORD),
              ("scan",w.WORD),("char",w.WORD),("flags",w.DWORD)]


def kernel():
    k=c.WinDLL("kernel32",use_last_error=True)
    H,D,B,P=w.HANDLE,w.DWORD,w.BOOL,c.c_void_p
    for name,out,args in [
        ("OpenProcess",H,[D,B,D]),("GetProcessTimes",B,[H,P,P,P,P]),("WaitForSingleObject",D,[H,D]),
        ("AttachConsole",B,[D]),("FreeConsole",B,[]),("GetConsoleProcessList",D,[P,D]),
        ("CreateFileW",H,[w.LPCWSTR,D,D,P,D,D,H]),("CloseHandle",B,[H]),
        ("GetConsoleMode",B,[H,P]),("GetConsoleScreenBufferInfo",B,[H,P]),
        ("ReadConsoleOutputW",B,[H,P,Coord,Coord,P]),("PeekConsoleInputW",B,[H,P,D,P]),
        ("WriteConsoleInputW",B,[H,P,D,P]),("GetConsoleSelectionInfo",B,[P])]:
        fn=getattr(k,name)
        fn.restype,fn.argtypes=out,args
    return k


def describe(grid,cols,height):
    rows=[]
    colors=[]
    for y in range(height):
        row=grid[y*cols:(y+1)*cols]
        encoded=b"".join((ch.u or 32).to_bytes(2,"little") for ch in row if not ch.attr&0x200)
        rows.append(encoded.decode("utf-16-le","replace").rstrip())
        colors.append(bytes(ch.attr&0xff for ch in row))
    selected=[i for i,x in enumerate(colors) if any(c&0x70 for c in x) and rows[i].strip()]
    if len(selected)>height//2:
        selected=[]
    return rows,colors,selected


def snapshot(k,inp,out,mode):
    s=Info()
    if not k.GetConsoleScreenBufferInfo(out,c.byref(s)):
        raise OSError()
    rect=s.rect
    cols,height=rect.right-rect.left+1,rect.bottom-rect.top+1
    cur=[s.cursor.x-rect.left,s.cursor.y-rect.top]
    if not (10<=cols<=600 and 3<=height<=300 and cols*height<=120000):
        raise OSError()
    chars=(Char*(cols*height))()
    if (not k.ReadConsoleOutputW(out,chars,Coord(cols,height),Coord(),c.byref(rect))
            or rect.right-rect.left+1!=cols or rect.bottom-rect.top+1!=height):
        raise OSError()
    rows,colors,selected=describe(chars,cols,height)
    # Navigation, cursor, selected row, or actual text changes invalidate Enter.
    # A spinner and the elapsed seconds on an activity line may advance harmlessly.
    stable=[]
    for n,row in enumerate(rows):
        if re.search(r"(?i)(?:esc to (?:interrupt|cancel)|ctrl\+c to interrupt)",row):
            row=re.sub(r"\b\d+(?:\.\d+)?(?:s|m|h)\b","~",row)
            row=re.sub(r"^[^\w]+","",row)
            stable.append((row,""))
        else:
            stable.append((row,colors[n].hex()))
    token=hashlib.sha256(json.dumps([mode,cols,cur,stable],ensure_ascii=False).encode()).hexdigest()
    return dict(signature=token,rows=rows,columns=cols,cursor=cur,highlights=selected,
                pending=not (0<=cur[0]<cols and 0<=cur[1]<height))


def typing(k,inp):
    events=(Input*64)()
    amount=w.DWORD()
    selected=(w.DWORD*8)()
    if k.GetConsoleSelectionInfo(selected) and selected[0]&2:
        return True
    if not k.PeekConsoleInputW(inp,events,len(events),c.byref(amount)):
        return True
    return amount.value==len(events) or any(e.event==1 and e.down for e in events[:amount.value])


def records(command):
    key=command.get("key")
    if key=="type":
        text=command["text"]
        if not 1<=len(text)<=1500 or not text.isprintable():
            raise ValueError()
        encoded=text.encode("utf-16-le")
        pairs=[]
        for i in range(0,len(encoded),2):
            u=int.from_bytes(encoded[i:i+2],"little")
            vk=ord(chr(u).upper()) if u<128 and chr(u).isalnum() else 32 if u==32 else 0xe7
            pairs.append((vk,u,16 if 65<=u<=90 else 0))
    else:
        pairs=[KEYS[key]]
    return (Input*(2*len(pairs)))(*(Input(1,down,1,vk,0,ch,flags) for vk,ch,flags in pairs for down in (1,0)))


def operate(peer):
    k=kernel()
    pid=peer["child"]
    proc=k.OpenProcess(0x1000|0x100000,False,pid)
    if not proc:
        return {"status":"unavailable"}
    handles=[proc]
    try:
        stamps=(c.c_uint64*4)()
        if (not k.GetProcessTimes(proc,*(c.byref(stamps,n*8) for n in range(4))) or
                stamps[0]!=peer["child_born"] or k.WaitForSingleObject(proc,0)!=258):
            raise OSError()
        k.FreeConsole()
        if not k.AttachConsole(pid):
            raise OSError()
        def opened(name,access):
            h=k.CreateFileW(name,access,3,None,3,0,None)
            if h==w.HANDLE(-1).value:
                raise OSError()
            handles.append(h)
            return h
        command=peer.get("request")
        inp=opened("CONIN$",0xc0000000 if command else 0x80000000)
        out=opened("CONOUT$",0x80000000)
        def verify():
            members=(w.DWORD*32)()
            n=k.GetConsoleProcessList(members,len(members))
            valid={os.getpid(),pid,*peer["owners"]}
            mode=w.DWORD()
            if (not 2<=n<=len(members) or pid not in members[:n] or set(members[:n])-valid
                    or k.WaitForSingleObject(proc,0)!=258 or not k.GetConsoleMode(inp,c.byref(mode))
                    or mode.value&6 or not mode.value&0x200):
                raise OSError()
            return mode.value
        mode=verify()
        frame=snapshot(k,inp,out,mode)
        if typing(k,inp):
            frame["pending"]=True
        if command is None:
            verify()
            return frame
        if frame["pending"]:
            return {"status":"occupied"}
        if frame["signature"]!=command["signature"]:
            return {"status":"changed"}
        events=records(command)
        size=w.DWORD()
        if typing(k,inp) or verify()!=mode:
            return {"status":"occupied"}
        ok=k.WriteConsoleInputW(inp,events,len(events),c.byref(size))
        if not ok or size.value!=len(events):
            return {"status":"unknown"}
        return {"status":"typed" if command["key"]=="type" else "pressed"}
    finally:
        for h in handles:
            k.CloseHandle(h)
        k.FreeConsole()


if __name__=="__main__":
    try:
        data=json.load(sys.stdin)
        reply=operate(data)
    except (OSError,ValueError,KeyError,TypeError,OverflowError):
        reply={"status":"unavailable"}
    print(json.dumps(reply,ensure_ascii=True))
