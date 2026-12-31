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
import unicodedata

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


# Account for activity animation, never discard arbitrary output or a changed
# prompt. Native cells use UTF-16 and may include double-width characters.
_ELAPSED = r"(?:\d+(?:\.\d+)?[hms]\s*){1,3}"
# Windows can leave old cells immediately after the clock, e.g. "(6s)t".
# Match the clock itself and retain every suffix cell, including warnings.
_PERSISTENT = re.compile(
    r"(?:(.*\? for shortcuts)\s+)?\s*Persistent \(" + _ELAPSED + r"(\).*)")
_WARNING_LINE = re.compile(r"\s*[|·•]?\s*⚠\s*\d+ warnings?\s*[·•]\s*f2 to view", re.I)
_BUSY = re.compile(
    r"\s*(?:[•◦∙·⋅✳✻✽∗*]\s+)?([^\s›❯].*?)\s+\(" + _ELAPSED
    + r"[·•⋅∙]\s*(esc to interrupt|esc to cancel|ctrl\+c to interrupt)\)(\s+.*)?", re.I)
_ACTIVITY = re.compile(
    # Claude starts with just a verb and rotating glyph, then adds a clock.
    # Repainting a wide ellipsis on Windows can leave "… 17s)".
    r"\s*[·✢✳✴✶✻✽✺✹✵✱∗*]\s*([^\W\d_][\w. '\-]{0,47})(?:…|\.{3})"
    + r"(?:(?:\s+\(?|\()" + _ELAPSED
    + r"(?:·\s*(?:[↓↑↕]\s*)?[\d,.]+[kKmM]?\s+tokens?\s*)?"
    + r"(?:·\s*(thinking|esc to interrupt|thought for " + _ELAPSED + r")\s*)?\))?")
_RUNNING = re.compile(r"(.+\S)\s+\(" + _ELAPSED + r"(?:·\s*(timeout [\d.hms ]+))?\)")
_ANSWER = re.compile(r"\benter to (?:submit|confirm) answers?\b", re.I)
_QUESTION_TIMER = re.compile(r"(\s*\?\s+\d+\s+questions?)(?:\s*[·•]\s*\d{1,4}s)?", re.I)
MAIN_PROMPT = re.compile(
    r"\benter\s+submit\s+ctrl\s*\+\s*\]\s+skip\s+shift\s*\+\s*(?:→|right)\s+main prompt\b", re.I)


def _fingerprint(mode, cols, cur, lines):
    return hashlib.sha256(json.dumps([mode, cols, cur, lines], ensure_ascii=False).encode()).hexdigest()


_CLAUDE_MODE = re.compile(
    r"(?:⏵⏵\s+(?:auto mode on|bypass permissions on|accept edits on)|⏸\s+(?:manual|plan) mode on)"
    r"(?:\s+\(shift\+tab to cycle\))?(?:\s*[·•]\s*\d+ background tasks?)?"
    r"(?:\s*[·•]\s*(esc to interrup))?(?:\s*[·•]\s*←\s*\d+ agents?)?"
    r"(?:\s*[·•]\s*↓ to manage)?")
_APPROVAL_ITEM = re.compile(
    r"^\s*❯\s*\d+[.)]\s*(?:allow|always allow|approve|deny|yes|no|accept|同意|允许|确认|拒绝)\b", re.I)


def _claude_editor(rows, colors, cur, cols, mode):
    """Only between Claude's prompt rules, with its busy footer. No menu shortcuts."""
    y = cur[1]
    if not 0 < y < len(rows)-1:
        return None
    rules = [i for i, line in enumerate(rows) if re.fullmatch(r"\s*─{10,}", line)]
    if len(rules) < 2:
        return None
    top, bottom = rules[-2:]
    if not top < y < bottom or not re.match(r"^\s*❯(?:\s|$)", rows[top+1]):
        return None
    if _APPROVAL_ITEM.match(rows[top+1]):
        return None
    footer = " ".join(rows[bottom+1:]).casefold()
    flags = footer.replace("bypass permissions on", "")
    if re.search(r"confirm|approve|permission|esc to cancel", flags):
        return None
    if "esc to interrupt" not in flags:
        # Claude hides the shortcut for a draft. Windows may also clip its
        # last cell. Both cases require a known mode and adjacent busy line.
        status = _CLAUDE_MODE.fullmatch(footer.strip())
        if (not status or not (status[1] or rows[top+1].lstrip()[1:].strip())
                or not any(_ACTIVITY.fullmatch(line) for line in rows[max(0,top-4):top])):
            return None

    stable = []
    for i, line in enumerate(rows):
        style = colors[i].hex()
        if i < top:
            task = _ACTIVITY.fullmatch(line)
            hint = rows[i+1].strip().removeprefix("⎿").strip()
            tool = _RUNNING.fullmatch(line) if hint == "(ctrl+b to run in background)" else None
            if task or tool:
                # Keep the verb / actual command and all selection backgrounds.
                # Foreground brightness pulses on these two status rows.
                line = ("activity", *task.groups()) if task else ("running", *tool.groups())
                style = bytes(c & 0xf0 for c in colors[i]).hex()
            elif (i == top-1 and i > 0 and _ACTIVITY.fullmatch(rows[i-1])
                  and line.strip() in ("", "◐ medium · /effort")):
                # The default effort hint times out while the user is typing.
                line = ""
                style = bytes(c & 0xf0 for c in colors[i]).hex()
        elif i == bottom+1 and "esc to interrup" in line.casefold():
            # The startup shortcut expires too. Keep any actual task/agent
            # count, footer mode and selection background in the comparison.
            line = re.sub(r"esc to interrup(?:t(?:\s*·\s*← for agents)?)?$", "esc to interrupt", line)
            style = bytes(c & 0xf0 for c in colors[i]).hex()
        stable.append((line, style))
    return _fingerprint(mode, cols, cur, stable)


def _claude_queue(rows, cur, editor):
    """Require both native queue indicators and an untouched Claude editor."""
    y = cur[1]
    if not editor or not re.fullmatch(r"\s*❯\s+Press up to edit queued messages", rows[y]):
        return None
    if not any(re.fullmatch(r"\s*⎿\s+Queued\s*[·•]\s*ctrl\+x ctrl\+s to send now", line)
               for line in rows[:y]):
        return None
    return editor


def _queue_cursor(rows, selected, cur, cols, last):
    """Codex repaints the numbered choice menu with the caret parked off the choices."""
    controls = last
    if controls >= 0 and _WARNING_LINE.fullmatch(rows[controls]):
        controls -= 1
    on_clock = False
    if controls >= 0 and (clock := _PERSISTENT.fullmatch(rows[controls])):
        # Only the elapsed digits and units, never the shortcut or warning.
        end = clock.start(2)
        start = rows[controls].rfind("(", 0, end) + 1
        on_clock = cur[1] == controls and start <= cur[0] < end
        controls -= 1
    if controls < 0 or not MAIN_PROMPT.fullmatch(rows[controls].strip()):
        return False
    header = next((i for i in range(controls - 1, -1, -1)
                   if rows[i].strip() in ("• Queued follow-up inputs", "Queued follow-up inputs")), -1)
    if header < 0:
        return False
    marks = [i for i in range(header + 1, controls) if re.match(r"\s*›\s+\d+\.\s+\S", rows[i])]
    if len(marks) != 1 or marks[0] not in selected:
        return False
    x, y = cur
    return (on_clock or (y == len(rows) - 1 and x == cols - 1)
            or (0 <= y < header and bool(_BUSY.fullmatch(rows[y]))))


def _matches(frame, command):
    if command.get("key") == "claude_send_now":
        return bool(frame.get("queued") and frame["queued"] == command.get("queued"))
    if frame["signature"] == command["signature"]:
        return True
    # These extra proofs are single-use and scoped to the action and agent.
    if command.get("key") in ("up", "down", "enter", "shift_right") and frame.get("menu"):
        return frame["menu"] == command.get("menu")
    return bool(command.get("key") in ("type", "enter") and frame.get("editor")
                and frame["editor"] == command.get("editor"))


def snapshot(k,inp,out,mode,agent=None):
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
    stable = []
    last = next((i for i in reversed(range(height)) if rows[i].strip()), -1)
    # In the queued-answer UI Codex can park the hidden cursor on its
    # spinner above the question. Require both the queue and its controls.
    parked = False
    if agent == "codex" and 0 <= cur[1] < last:
        below = "\n".join(rows[cur[1]+1:]).casefold()
        parked = "queued follow-up inputs" in below and bool(MAIN_PROMPT.search(below))
    for n, row in enumerate(rows):
        if (agent == "codex" and (n == last or (n == last-1 and _WARNING_LINE.fullmatch(rows[last])))
                and (clock := _PERSISTENT.fullmatch(row))):
            # Codex can park the cursor on the footer during a question. Only
            # recognize that case with a shortcut strip or answer instruction.
            question = any(_ANSWER.search(x) or MAIN_PROMPT.fullmatch(x.strip()) for x in rows[max(0,n-8):n])
            if n > cur[1] or (n == cur[1] and clock[1]) or question:
                stable.append((("clock", clock[1], clock[2]), bytes(x & 0xf0 for x in colors[n]).hex()))
                continue
        # The queue countdown appears only near its deadline. Retain the
        # question count and require the actual queue shortcut on the next row.
        if (agent == "codex" and 0 < n < last and n != cur[1]
                and (queued := _QUESTION_TIMER.fullmatch(row))
                and rows[n-1].strip() in ("• Queued follow-up inputs", "Queued follow-up inputs")
                and rows[n+1].strip() == "shift+← to answer"):
            stable.append((("queued", queued[1]), bytes(x & 0xf0 for x in colors[n]).hex()))
        elif (n != cur[1] or parked) and (busy := _BUSY.fullmatch(row)):
            # Keep commands and duration arguments such as "sleep 10s".
            stable.append((("busy", *busy.groups()), bytes(x & 0xf0 for x in colors[n]).hex()))
        else:
            stable.append((row, colors[n].hex()))
    token = _fingerprint(mode, cols, cur, stable)
    editor = _claude_editor(rows, colors, cur, cols, mode) if agent == "claude" else None
    menu = (_fingerprint(mode, cols, "queued-choice", stable)
            if agent == "codex" and _queue_cursor(rows, selected, cur, cols, last) else None)
    return dict(signature=token,editor=editor,menu=menu,queued=_claude_queue(rows,cur,editor),
                rows=rows,columns=cols,cursor=cur,highlights=selected,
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


def valid_text(text):
    # Accept printable text, including full-width and non-breaking spaces,
    # while rejecting control, format and line separator characters.
    return 0 < len(text) <= 1500 and all(
        ch.isprintable() or unicodedata.category(ch) == "Zs" for ch in text)


def records(command):
    key=command.get("key")
    if key=="type":
        text=command["text"]
        if not valid_text(text):
            raise ValueError()
        encoded=text.encode("utf-16-le")
        pairs=[]
        for i in range(0,len(encoded),2):
            u=int.from_bytes(encoded[i:i+2],"little")
            vk=ord(chr(u).upper()) if u<128 and chr(u).isalnum() else 32 if u==32 else 0xe7
            pairs.append((vk,u,16 if 65<=u<=90 else 0))
    elif key=="claude_send_now":
        # A single, user-confirmed chord. No delay, replay, or general Ctrl+S key.
        pairs=[KEYS["ctrl_x"],(ord("S"),19,8)]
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
        frame=snapshot(k,inp,out,mode,peer.get("agent"))
        if typing(k,inp):
            frame["pending"]=True
        if command is None:
            verify()
            return frame
        if frame["pending"]:
            return {"status":"occupied"}
        if not _matches(frame,command):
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
