"""A local display for a phone-launched Workbench task. It owns no AI process."""
from __future__ import annotations

from pathlib import Path
import json
import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import font, messagebox
import uuid

from . import console

BG="#12191f"
TOP="#192329"
EDGE="#2c3b45"
TEXT="#e5edf1"
DIM="#a2b2bc"
MINT="#75dec4"
DARK="#10332e"
BLUE="#9cbfff"
GOLD="#f3c681"
RED="#ffaaa2"
STATE={"running":"运行中","queued":"排队中","done":"已完成","failed":"失败","cancelled":"已停止",
       "stopped":"已停止","routing":"准备中","needs_choice":"等待选择","blocked":"已拦截"}
NAME={"codex":"Codex","claude":"Claude","gemini":"agy","kimi":"Kimi"}


def sections(data):
    block=[]
    for item in data.get("items",()):
        kind=item.get("kind")
        if kind in {"command","output","terminal_batch"}:
            block.append(item)
            continue
        if block:
            yield "commands",block
            block=[]
        role=("queued" if item.get("pending") else "notice" if item.get("notice") else
              item.get("who") if kind=="chat" else kind)
        yield role or "info",item
    if block:
        yield "commands",block


def summary(group):
    commands=sum(x.get("kind")=="command" for x in group)
    lines=sum(max(1,len(str(x.get("text") or "").splitlines())) for x in group if x.get("kind")=="output")
    return "   ·   ".join([t for t in [f"{commands} 条命令" if commands else "",f"{lines} 行输出" if lines else ""] if t]) or "执行记录"


def same(data,jid,version):
    return data.get("key")=="job-"+jid and bool(data.get("version")) and (not version or version==data.get("version"))


def button(parent,label,cmd,*,solid=False):
    return tk.Button(parent,text=label,command=cmd,font=("Microsoft YaHei UI",10,"bold"),fg=DARK if solid else TEXT,
                     bg=MINT if solid else EDGE,relief="flat",bd=0,padx=14,pady=6,activeforeground=DARK,
                     activebackground="#b1eedd",disabledforeground="#6c7a81",highlightthickness=0,cursor="hand2")


class Display:
    def __init__(self,root,jid,pending):
        self.root,self.jid,self.pending=root,jid,pending
        self.data={};self.version=None
        self.outgoing=queue.Queue()
        self.events=queue.Queue()
        self.stop=threading.Event()
        self.working=False
        self.show_all=False
        self.expanded=set()
        self.content=None
        self.started=time.monotonic()
        self.fields=None
        self.online=False
        self.sent_text=None
        self.last_action=""
        try:
            record=json.loads(pending.read_bytes())
            self.ticket=record["ticket"] if re.fullmatch("[0-9a-f]{32}",record["ticket"]) else None
        except (KeyError,TypeError,ValueError,OSError):
            self.ticket=None
        root.title("Workbench")
        root.configure(bg=BG)
        root.minsize(520,465)
        root.geometry(f"{min(890,round(root.winfo_screenwidth()*.82))}x{min(770,round(root.winfo_screenheight()*.81))}")
        root.protocol("WM_DELETE_WINDOW",self.close)
        available=set(font.families(root))
        self.family=next((face for face in ("Microsoft YaHei UI","Microsoft YaHei","Noto Sans CJK SC","Segoe UI") if face in available),"TkDefaultFont")
        self.plain=(self.family,11)
        self.small=(self.family,9)
        def label(parent,text="",fg=DIM,f=None):
            return tk.Label(parent,text=text,font=f or self.small,fg=fg,bg=parent.cget("bg"),anchor="w")
        header=tk.Frame(root,bg=TOP,padx=22,pady=16)
        header.pack(fill="x")
        self.logo=tk.Label(header,text="›_",bg=DARK,fg=MINT,font=("Consolas",16,"bold"),width=3,pady=6)
        self.logo.pack(side="left",padx=(0,14))
        self.status=label(header,"连接中",MINT,(self.family,10,"bold"))
        self.status.pack(side="right",padx=(10,0))
        self.project=label(header,"Workbench",TEXT,(self.family,14,"bold"))
        self.project.pack(fill="x")
        self.subtitle=label(header)
        self.subtitle.pack(fill="x")
        tk.Frame(root,height=1,bg=EDGE).pack(fill="x")
        controls=tk.Frame(root,bg=BG)
        controls.pack(fill="x",padx=24,pady=(12,0))
        self.round=label(controls,fg=TEXT,f=(self.family,10,"bold"))
        self.round.pack(side="left")
        self.all_toggle=label(controls,"展开全部命令",MINT)
        self.all_toggle.pack(side="right")
        self.all_toggle.configure(cursor="hand2")
        self.all_toggle.bind("<Button-1>",lambda e:self.expand())
        self.latest=label(controls,"回到底部   ↓",BLUE)
        self.latest.pack(side="right",padx=20)
        self.latest.configure(cursor="hand2")
        self.latest.bind("<Button-1>",lambda e:self.log.see("end"))
        self.footer=tk.Frame(root,bg=BG)
        self.footer.pack(side="bottom",fill="x",padx=22,pady=(0,14))
        self.note=label(self.footer,"正在连接电脑上的会话…")
        self.note.pack(fill="x",pady=(3,7))
        surface=tk.Frame(self.footer,bg=TOP,highlightbackground=EDGE,highlightthickness=1)
        surface.pack(fill="x")
        self.entry=tk.Text(surface,height=3,wrap="word",font=self.plain,undo=True,insertbackground=MINT,
                             fg=TEXT,bg=TOP,padx=12,pady=10,relief="flat",bd=0,highlightthickness=0,selectbackground="#305164")
        self.entry.pack(fill="x")
        self.entry.bind("<Return>",self.return_key)
        self.entry.bind("<Shift-Return>",lambda e:None)
        self.entry.bind("<Control-Return>",self.now_key)
        self.entry.bind("<FocusIn>",lambda e:surface.configure(highlightbackground=MINT))
        self.entry.bind("<FocusOut>",lambda e:surface.configure(highlightbackground=EDGE))
        row=tk.Frame(surface,bg=TOP)
        row.pack(fill="x",padx=10,pady=(0,9))
        self.now=button(row,"立即插话",self.immediate,solid=True)
        self.submit=button(row,"发送",lambda:self.send("send"))
        self.check=button(row,"查回执",self.verify,solid=True)
        self.forget=button(row,"放弃查询",self.abandon)
        self.hint=label(row,"Enter 发送   ·   Shift + Enter 换行")
        self.hint.pack(side="left",padx=(3,8))
        frame=tk.Frame(root,bg=BG)
        frame.pack(fill="both",expand=True,padx=(8,13),pady=(4,0))
        self.log=tk.Text(frame,wrap="word",font=self.plain,padx=16,pady=6,bg=BG,fg=TEXT,
                         relief="flat",highlightthickness=0,selectbackground="#375669",selectforeground="white",
                         cursor="arrow",spacing2=4,state="disabled",height=5)
        self.log.pack(fill="both",expand=True)
        for name,color in {"user":BLUE,"assistant":MINT,"notice":GOLD,"queued":GOLD,"error":RED,
                           "review":"#c9adff","info":DIM}.items():
            self.log.tag_configure("by-"+name,foreground=color,font=(self.family,10,"bold"),spacing1=14,spacing3=4)
        self.log.tag_configure("cmd",foreground=DIM,font=self.small,spacing1=9,spacing3=4,lmargin1=8)
        self.log.tag_configure("raw",foreground="#b0c1cb",font=("Consolas",10),background="#0e151b",lmargin1=10,lmargin2=10)
        self.log.tag_configure("copy",foreground=TEXT,spacing3=5)
        self.log.tag_configure("bold",foreground="#fcf6e6",font=(self.family,11,"bold"))
        self.log.tag_configure("mono",foreground=MINT,font=("Consolas",11),background=TOP)
        self.log.tag_bind("cmd","<Enter>",lambda e:self.log.configure(cursor="hand2"))
        self.log.tag_bind("cmd","<Leave>",lambda e:self.log.configure(cursor="arrow"))
        self.log.bind("<Control-a>",self.select_all)
        self.buttons()

    def select_all(self,event):
        self.log.tag_add("sel","1.0","end-1c")
        return "break"

    def return_key(self,event):
        if event.state&1:
            return None
        self.send("send")
        return "break"

    def now_key(self,event):
        if self.data.get("can_steer"):
            self.immediate()
        return "break"

    def say(self,text,tone=DIM):
        self.note.config(text=text,fg=tone)

    def buttons(self):
        s=self.data
        for b in (self.now,self.submit,self.check,self.forget):
            b.pack_forget()
        allowed=self.online and not self.working and not self.ticket and s.get("can_send") and not s.get("closing")
        if self.ticket and not self.working:
            self.check.pack(side="right")
            self.forget.pack(side="right",padx=7)
            self.hint.config(text="查询不会重复发送")
        else:
            immediate=s.get("can_steer") or s.get("can_redirect")
            if immediate:
                self.now.config(text="立即插话" if s.get("can_steer") else "中断续发",state="normal" if allowed else "disabled")
                self.now.pack(side="right",padx=(7,0))
            queued=s.get("status") in ("running","queued","routing")
            self.submit.config(text="排队" if queued else "发送",state="normal" if allowed else "disabled",
                               bg=EDGE if immediate else MINT,fg=TEXT if immediate else DARK)
            self.submit.pack(side="right")
            self.hint.config(text=("Enter 排队" if queued else "Enter 发送")+"   ·   Shift + Enter 换行")
        self.entry.configure(state="disabled" if self.working else "normal")

    def expand(self,group=None):
        if group is None:
            self.show_all=not self.show_all
            self.expanded.clear()
        elif group in self.expanded:
            self.expanded.remove(group)
        else:
            self.expanded.add(group)
        self.all_toggle.config(text="收起全部命令" if self.show_all else "展开全部命令")
        self.render(keep=True)

    def render(self,keep=False):
        s=self.data
        first,last=self.log.yview()
        self.log.configure(state="normal")
        self.log.delete("1.0","end")
        for tag in self.log.tag_names():
            if tag.startswith("group-"):
                self.log.tag_delete(tag)
        labels={"user":"你","notice":"需要你操作","queued":"你   ·   排队中","assistant":NAME.get(s.get("agent"),"AI"),
                "info":"消息","review":"互审","error":"执行提示"}
        for num,(role,block) in enumerate(sections(s)):
            if role=="commands":
                key=(s.get("turn"),block[0]["id"])
                opened=self.show_all != (key in self.expanded)
                link=f"group-{num}"
                self.log.insert("end",("▾   " if opened else "▸   ")+summary(block)+("    收起" if opened else "    查看详情")+"\n",("cmd",link))
                self.log.tag_bind(link,"<Button-1>",lambda e,k=key:self.expand(k))
                if opened:
                    for x in block:
                        self.log.insert("end",("›  " if x["kind"]=="command" else "")+x.get("text","").rstrip()+"\n","raw")
                continue
            if role not in labels:
                role="info"
            self.log.insert("end",labels[role]+("   ·   插话" if block.get("steered") else "")+"\n","by-"+role)
            text=block.get("text","").rstrip()
            for i,part in enumerate(re.split(r"(\*\*[^*\n]+\*\*|\x60[^\x60\n]+\x60)",text)):
                if i%2:
                    self.log.insert("end",part[2:-2] if part.startswith("**") else part[1:-1],
                                    "bold" if part.startswith("**") else "mono")
                else:
                    self.log.insert("end",part,"copy")
            self.log.insert("end","\n","copy")
        if not s.get("items"):
            self.log.insert("end","\n等待第一条消息…\n","by-info")
        self.log.configure(state="disabled")
        if keep or last<.98:
            self.log.yview_moveto(first)
        else:
            self.log.see("end")

    def paint(self,data):
        if not same(data,self.jid,self.version):
            self.close()
            return
        first=not self.version
        resumed=not self.online
        self.online=True;self.version=data["version"];self.data=data
        self.root.title(console.banner(data))
        agent=NAME.get(data.get("agent"),data.get("agent",""))
        self.logo.configure(text={"Codex":"›_","Claude":"✳","Kimi":"K","agy":"✦"}.get(agent,"W"))
        self.project.configure(text=str(data["project"])[:48])
        self.subtitle.configure(text="    /    ".join(x for x in [agent,data.get("model"),"#"+self.jid[-6:]] if x))
        status=data["status"]
        self.status.configure(text="●  "+("等待回答" if data.get("prompts") else STATE.get(status,status)),
            fg=GOLD if data.get("prompts") or status=="queued" else RED if status in ("failed","blocked") else MINT)
        self.round.configure(text=f"第 {data.get('turn') or 1} 轮"+(f"    ·    {data['waiting']} 条排队中" if data.get("waiting") else ""))
        next_content=(data.get("turn"),data.get("items"))
        if next_content!=self.content:
            self.render();self.content=next_content
        if first or resumed:
            self.say("有一次发送未确认。请先查询回执。" if self.ticket else "与手机同步   ·   关闭窗口后，任务仍会继续。")
        if data.get("prompts"):
            self.say("Codex 正在提问。请在手机的「待答」中查看选项并提交回答。",GOLD)
        self.buttons()

    def immediate(self):
        if self.data.get("can_steer"):
            self.send("steer")
        elif self.data.get("can_redirect") and self.entry.get("1.0","end-1c").strip():
            if messagebox.askokcancel("中断续发","停止当前步骤，在原会话继续这条消息？",parent=self.root):
                self.send("redirect")

    def send(self,action):
        if self.ticket or self.working or not self.online or not self.data.get("can_send"):
            return
        text=self.entry.get("1.0","end-1c").strip()
        if not text:
            return
        if action!="send" and not self.data.get("can_"+action):
            return
        ticket=uuid.uuid4().hex
        try:
            self.pending.write_text(json.dumps({"ticket":ticket}),encoding="ascii")
        except OSError:
            self.say("无法保存回执编号，尚未发送。",RED)
            return
        self.ticket=ticket;self.sent_text=text;self.last_action=action
        body={"version":self.version,"text":text,"ticket":ticket}
        if action!="send":
            body.update(action=action,turn_token=self.data["turn_token"])
        self.enqueue("send",body)

    def enqueue(self,operation,payload):
        self.working=True;self.buttons()
        self.say("正在核对回执…" if operation=="lookup" else "正在发送…")
        self.outgoing.put((operation,payload))

    def verify(self):
        if self.ticket and not self.working:
            self.enqueue("lookup",{"ticket":self.ticket})

    def abandon(self):
        if self.ticket and not self.working and messagebox.askokcancel("放弃回执","不会撤回已送达的指令。再次发送可能重复执行。",parent=self.root):
            self.reset_ticket()
            self.buttons()

    def reset_ticket(self):
        self.pending.unlink(missing_ok=True)
        self.ticket=None;self.sent_text=None

    def accept(self,reply):
        self.working=False
        status=reply.get("status")
        if reply.get("key")=="job-"+self.jid and status in ("accepted","steered","redirecting"):
            self.entry.configure(state="normal")
            if self.entry.get("1.0","end-1c").strip()==self.sent_text:
                self.entry.delete("1.0","end")
            self.reset_ticket()
            self.say({"steered":"已插入当前这一轮。","redirecting":"正在停止当前步骤，随后继续。","accepted":"已收到消息。"}[status],MINT)
        elif status in ("rejected","blocked"):
            self.reset_ticket()
            self.say("消息未发送，当前轮次或权限已变化。",RED)
        else:
            self.say("结果未确认，请核对记录或查询回执。",GOLD)
        self.buttons()

    def poll(self):
        while not self.events.empty():
            kind,payload=self.events.get()
            if kind=="expired":
                self.close();return
            if kind=="offline":
                self.online=False;self.working=False
                self.say("连接中断，正在重连。"+("发送未确认，请先查回执。" if self.ticket else ""),GOLD)
                self.buttons()
            elif kind=="answer":
                self.accept(payload)
            elif kind=="frame":
                if not same(payload,self.jid,self.version):
                    self.close();return
                self.paint(payload)
        if not self.stop.is_set():
            self.root.after(90,self.poll)

    def connect(self,port,token):
        # All networking runs off the UI thread. Never retry a mutation.
        seen=False
        while not self.stop.is_set():
            try:
                frame=console.request(port,self.jid,token)
                self.events.put(("frame",frame));seen=True
            except console.WindowClosed:
                if seen or time.monotonic()-self.started>8:
                    self.events.put(("expired",None));return
                self.stop.wait(.25);continue
            except (OSError,ValueError,console.Rejected,console.http.client.HTTPException):
                self.events.put(("offline",None));self.stop.wait(2);continue
            try:
                action,body=self.outgoing.get(timeout=1.2)
            except queue.Empty:
                continue
            if self.stop.is_set():
                return
            try:
                reply=console.request(port,self.jid,token,body,receipt=action=="lookup")
            except console.WindowClosed:
                self.events.put(("expired",None));return
            except console.Rejected:
                reply={"status":"rejected" if action!="lookup" else "unknown"}
            except (OSError,ValueError,console.http.client.HTTPException):
                reply={"status":"unknown"}
            self.events.put(("answer",reply))

    def close(self):
        self.stop.set()
        self.root.destroy()


def run(jid,port,token):
    if os.name=="nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except OSError:
            pass
    root=tk.Tk()
    root.withdraw()
    app=Display(root,jid,Path(jid+".pending"))
    icon=Path(__file__).with_name("static")/"icon.png"
    try:
        root.iconphoto(True,tk.PhotoImage(file=str(icon)))
    except tk.TclError:
        pass
    root.deiconify()
    app.entry.focus_set()
    threading.Thread(target=app.connect,args=(port,token),daemon=True).start()
    app.poll()
    root.mainloop()
