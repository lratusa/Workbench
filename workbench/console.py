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


def lines(snapshot, previous):
    """Return just the new public lines, tolerating repeated snapshots and growing partial replies."""
    turn = snapshot.get("turn")
    if previous.get("turn") != turn:
        previous.clear()
        previous["turn"] = turn
        yield f"\n──── {snapshot['agent'].title()}   ·   第 {turn} 轮 ────"
    for item in snapshot["items"]:
        key = item["id"]
        text = re.sub(r"[\0-\x08\x0b-\x1f\x7f-\x9f]", "", item["text"])
        if previous.get(key) == text:
            continue
        previous[key] = text
        who = {"user": "你", "assistant": snapshot["agent"].title()}.get(item.get("who"))
        label = who or {"command": "命令", "output": "输出", "review": "互审", "error": "错误"}.get(item["kind"], "信息")
        yield f"\n{label} › {text}" + (" …[截断]" if item.get("truncated") else "")
    state = snapshot["status"], snapshot.get("waiting", 0)
    if previous.get("state") != state:
        previous["state"] = state
        yield f"\n[{state[0]}]" + (f"  {state[1]} 条待发送" if state[1] else "")


def read_input(inbox, stream=None):
    block = None
    try:
        for line in stream or sys.stdin:
            line = line.rstrip("\r\n")
            if block is not None:
                if line == ":send":
                    inbox.put("\n".join(block))
                    block = None
                elif line == ":cancel":
                    block = None
                else:
                    block.append(line)
            elif line == ":paste":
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
                    print("\n目标已更换，已退出原终端。请在 Workbench 重新打开。")
                    return
                title, version = banner(snapshot), snapshot["version"]
                if os.name == "nt":
                    ctypes.windll.kernel32.SetConsoleTitleW(title)
                print(title, "\n手机与电脑共用同一会话。输入消息并按 Enter。:paste 开始多行，:send 整段发送。:exit 关闭窗口，任务继续运行。", sep="")
                if retry:
                    print("有一条发送未确认。:retry 仅查回执，:forget 放弃查询。")
            if offline:
                print("\n已重新连接。")
                offline = False
            fresh = list(lines(snapshot, previous))
            if fresh:
                print("\n".join(fresh), "\n› ", end="", flush=True)
            try:
                line = inbox.get(timeout=1.25)
            except queue.Empty:
                continue
            if line == ":exit":
                break
            if not line:
                continue
            if line == ":forget":
                pending.unlink(missing_ok=True)
                retry = None
                print("已放弃查询。已送达的消息不会撤回。")
                continue
            if retry and line != ":retry":
                print("未发送。请先用 :retry 查询原消息，或用 :forget 放弃查询。")
                continue
            if line == ":retry":
                if not retry:
                    print("没有待确认的消息。")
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
                print("已收取，按队列执行。")
            else:
                print("结果待确认。请先查看记录，输入 :retry 可查原回执。")
        except Rejected as err:
            pending.unlink(missing_ok=True)
            retry = None
            print(str(err))
        except WindowClosed:
            if title or time.monotonic() - started > 8:
                print("窗口授权已失效，请从 Workbench 重新打开。")
                return
            time.sleep(.25)  # the service may still be recording the new process
        except (OSError, http.client.HTTPException, ValueError):
            if not offline:
                print("\n连接中断或消息未确认。恢复后先核对目标，:retry 只查询原回执。")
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
