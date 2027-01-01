"""The PC side of a phone-launched CLI. Standalone, standard library, no shell or profile."""
from __future__ import annotations

import ctypes
import http.client
import json
import os
import queue
import re
from pathlib import Path
import sys
import threading
import time
import uuid


class WindowLanguage:
    """PC preference beside the window receipts, independent of any browser."""

    def __init__(self, folder=None):
        self.path = folder / "workbench-ui.language" if folder else None
        self.tag = "en"
        if self.path:
            try:
                if not self.path.is_symlink() and self.path.read_bytes() == b"zh-CN":
                    self.tag = "zh-CN"
            except OSError:
                pass

    def select(self, tag):
        if tag not in ("en", "zh-CN"):
            return
        self.tag = tag
        if self.path:
            temp = self.path.with_name(f".workbench-lang-{uuid.uuid4().hex}")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with temp.open("xb") as f:
                    f.write(tag.encode("ascii"))
                os.replace(temp, self.path)
            except OSError:
                # Read-only folders can still switch for the current window.
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def __call__(self, english, chinese):
        return chinese if self.tag == "zh-CN" else english

    def status(self, code):
        states = {
            "running": ("Running", "运行中"), "queued": ("Queued", "排队中"),
            "done": ("Done", "已完成"), "failed": ("Failed", "失败"),
            "cancelled": ("Stopped", "已停止"), "stopped": ("Stopped", "已停止"),
            "routing": ("Preparing", "准备中"), "needs_choice": ("Needs you", "等待选择"),
            "blocked": ("Blocked", "已拦截"),
        }
        return self(*states[code]) if code in states else code

    def turn(self, number):
        return self(f"Turn {number}", f"第 {number} 轮")


class Rejected(Exception):
    pass


class WindowClosed(Exception):
    pass


def request(port, job_id, token, body=None, receipt=False):
    # Use the literal loopback address, never a proxy or redirect. This token cannot open any other endpoint.
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=8)
    try:
        endpoint = "/api/terminal/" + job_id + ("/receipt" if receipt else "")
        conn.request("GET" if body is None else "POST", endpoint,
                     json.dumps(body).encode() if body else None,
                     {"X-Workbench-Window": token, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status in (401, 404):
            raise WindowClosed()
        if 400 <= response.status < 500:
            raise Rejected("会话已变更或消息被拒绝，请核对目标。")
        if response.status != 200:
            raise OSError("Workbench unavailable")
        return json.loads(response.read())
    finally:
        conn.close()


def banner(snapshot):
    return f"Workbench  ·  {snapshot['project']}  /  {snapshot['agent'].title()}  ·  {snapshot['key'][4:]}"


def lines(snapshot, previous, ui=None):
    """Return just the new public lines, tolerating repeated snapshots and growing partial replies."""
    ui = ui or WindowLanguage()
    turn = snapshot.get("turn")
    if previous.get("turn") != turn:
        previous.clear()
        previous["turn"] = turn
        yield f"\n──── {snapshot['agent'].title()}   ·   {ui.turn(turn)} ────"
    for item in snapshot["items"]:
        key = item["id"]
        text = re.sub(r"[\0-\x08\x0b-\x1f\x7f-\x9f]", "", item["text"])
        if previous.get(key) == text:
            continue
        previous[key] = text
        who = {"user": ui("You", "你"), "assistant": snapshot["agent"].title()}.get(item.get("who"))
        label = who or {"command": ui("Command", "命令"), "output": ui("Output", "输出"), "review": ui("Review", "互审"), "error": ui("Error", "错误")}.get(item["kind"], ui("Info", "信息"))
        yield f"\n{label} › {text}" + (ui(" …[truncated]", " …[截断]") if item.get("truncated") else "")
    state = snapshot["status"], snapshot.get("waiting", 0)
    if previous.get("state") != state:
        previous["state"] = state
        yield f"\n[{ui.status(state[0])}]" + (ui(f"  {state[1]} queued", f"  {state[1]} 条待发送") if state[1] else "")


class Pasted(str):
    """A :paste block. Always a message, even if it reads like a window command."""


def read_input(inbox, stream=None):
    block = None
    try:
        for line in stream or sys.stdin:
            line = line.rstrip("\r\n")
            if block is not None:
                if line.rstrip() == ":send":
                    inbox.put(Pasted("\n".join(block)))
                    block = None
                elif line.rstrip() == ":cancel":
                    block = None
                else:
                    block.append(line)
            elif line.strip() == ":paste":
                block = []
            else:
                inbox.put(line.strip())
    finally:
        inbox.put(":exit")


def run(job_id, port, token):
    inbox, previous = queue.Queue(), {}
    threading.Thread(target=read_input, args=(inbox,), daemon=True).start()
    started = time.monotonic()
    pending = Path(job_id + ".pending")
    ui = WindowLanguage(pending.parent)
    try:
        retry = {"ticket": json.loads(pending.read_bytes())["ticket"]}
    except (ValueError, OSError, KeyError, TypeError):
        retry = None
    title, offline, version = None, False, None
    while True:
        try:
            snapshot = request(port, job_id, token)
            if title != banner(snapshot) or version != snapshot["version"]:
                if title is not None:
                    print(ui("\nThe session changed. Reopen it in Workbench.", "\n目标已更换，已退出原终端。请在 Workbench 重新打开。"))
                    return
                title, version = banner(snapshot), snapshot["version"]
                if os.name == "nt":
                    ctypes.windll.kernel32.SetConsoleTitleW(title)
                print(title, ui(
                    "\nPhone and PC share this session. Enter sends, :paste starts a block, :send sends it. :exit leaves the task running. :lang zh switches to Chinese.",
                    "\n手机与电脑共用同一会话。Enter 发送，:paste 开始多行，:send 整段发送。:exit 关闭窗口，任务继续运行。:lang en 切换为英文。"), sep="")
                if retry:
                    print(ui("Delivery unconfirmed. Use :retry to check the receipt or :forget to stop checking.", "有一条发送未确认。:retry 仅查回执，:forget 放弃查询。"))
            if offline:
                print(ui("\nReconnected.", "\n已重新连接。"))
                offline = False
            fresh = list(lines(snapshot, previous, ui))
            if fresh:
                print("\n".join(fresh), "\n› ", end="", flush=True)
            try:
                line = inbox.get(timeout=1.25)
            except queue.Empty:
                continue
            command = "" if isinstance(line, Pasted) else line
            if command == ":exit":
                break
            if not line.strip():
                continue
            if command.lower().startswith(":lang"):
                # A mistyped language is still a window command, never a message to the CLI.
                tag = {"en": "en", "zh": "zh-CN", "zh-cn": "zh-CN"}.get(line[5:].strip().lower())
                if tag:
                    ui.select(tag)
                    print(ui("Language: English", "界面语言：中文"))
                else:
                    print(ui("Nothing sent. Use :lang en or :lang zh.", "未发送。请输入 :lang en 或 :lang zh。"))
                continue
            if command == ":forget":
                pending.unlink(missing_ok=True)
                retry = None
                print(ui("Stopped checking. Delivered messages were left in place.", "已放弃查询。已送达的消息不会撤回。"))
                continue
            if retry and command != ":retry":
                print(ui("Nothing sent. Use :retry to check the previous message or :forget to stop checking.", "未发送。请先用 :retry 查询原消息，或用 :forget 放弃查询。"))
                continue
            if command == ":retry":
                if not retry:
                    print(ui("No deliveries to check.", "没有待确认的消息。"))
                    continue
                sent = request(port, job_id, token, retry, receipt=True)
            else:
                retry = {"ticket": uuid.uuid4().hex}
                tmp = pending.with_suffix(".pending.tmp")
                tmp.write_text(json.dumps(retry), encoding="utf-8")
                os.replace(tmp, pending)
                sent = request(port, job_id, token, {**retry, "text": line, "version": version})
            if sent["status"] == "accepted":
                pending.unlink(missing_ok=True)
                retry = None
                print(ui("Received and queued.", "已收取，按队列执行。"))
            else:
                print(ui("Unconfirmed. Check the log or use :retry to look up the receipt.", "结果待确认。请先查看记录，输入 :retry 可查原回执。"))
        except Rejected as err:
            pending.unlink(missing_ok=True)
            retry = None
            print(ui("The session changed or rejected the message. Check the recipient.", str(err)))
        except WindowClosed:
            if title or time.monotonic() - started > 8:
                print(ui("Window access expired. Reopen it in Workbench.", "窗口授权已失效，请从 Workbench 重新打开。"))
                return
            time.sleep(.25)  # the service may still be recording the new process
        except (OSError, http.client.HTTPException, ValueError):
            if not offline:
                print(ui("\nDisconnected or delivery unconfirmed. Verify the session when reconnected. :retry checks the receipt.", "\n连接中断或消息未确认。恢复后先核对目标，:retry 只查询原回执。"))
            offline = True
            time.sleep(2)


def display(job_id,port,token):
    # The older mobile service launches python.exe. The upgraded one uses
    # pythonw.exe so each task gets only its own conversation window.
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
    try:
        import tkinter as tk
        from workbench import desktop
    except ImportError:
        pass
    else:
        try:
            return desktop.run(job_id,port,token)
        except tk.TclError:
            pass
    if os.name=="nt" and sys.stdout is None:
        ctypes.windll.kernel32.AllocConsole()
        sys.stdin=open("CONIN$","r",encoding="utf-8")
        sys.stdout=open("CONOUT$","w",encoding="utf-8",buffering=1)
    return run(job_id,port,token)


if __name__ == "__main__":
    try:
        display(sys.argv[1], sys.argv[2], os.environ.pop("WORKBENCH_WINDOW_TOKEN"))
    except KeyboardInterrupt:
        pass
