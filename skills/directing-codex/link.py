#!/usr/bin/env python3
"""Directs another coding agent on this PC through Workbench. No window, no clipboard. Messages come on standard input.

  link.py start --title "Fix the tide parser" < brief      begin; waits, then reports
  link.py send ID [--review] [--now] < message             corrections or the next step; waits, then reports
  link.py wait ID                                          wait again, for example after an interruption
  link.py changes ID [--round N] [--only PATH] [--stat]    exactly what the worker changed
  link.py approve ID --round N < verdict                   you checked round N and it is good
  link.py stop ID | show ID | list | sessions [ID]
"""
# Standard library only, Python 3.9 or later: it runs with whatever python the lead finds.
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("WORKBENCH_DATA") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Workbench")
RESTING = ("done", "failed", "cancelled")
NAMES = {"claude": "Claude", "codex": "Codex", "kimi": "Kimi", "gemini": "Gemini"}
DONE, MISTAKE, NOT_FINISHED, STILL_WORKING = 0, 1, 2, 3
PIECE = 540  # inside a job nobody wakes the lead, and one command may take ten minutes at most
_web = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a proxy must not come between this PC and itself


class Problem(Exception):
    pass


def say(*words):
    print(*words, flush=True)


def call(path: str, body: dict | None = None, patience: float = 10):
    """Allow an in-progress restart to finish. Service startup belongs to the owner."""
    until = time.monotonic() + patience
    while True:
        try:
            link = json.loads((DATA / "link.json").read_text(encoding="utf-8"))
            request = urllib.request.Request(link["url"] + "/api/link/" + path, headers={"Authorization": "Bearer " + link["key"]})
            if body is not None:
                request.data = json.dumps(body).encode()
                request.add_header("Content-Type", "application/json")
            with _web.open(request, timeout=60) as answer:
                return json.loads(answer.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("detail")
            except ValueError:
                detail = None
            raise Problem(detail if isinstance(detail, str) else f"Workbench refused that ({exc.code}).") from None
        except (OSError, ValueError, KeyError):  # not there, or going down in the middle of an answer
            if time.monotonic() >= until:
                raise Problem(f"Workbench is unavailable. In {PROJECT}, check WORKBENCH_DATA, run setup "
                              "on first use, then start with uv run --locked python -m workbench run.") from None
            time.sleep(1)


def message(args) -> str:
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8-sig")
    elif sys.stdin is None or sys.stdin.isatty():
        raise Problem("Give the message on standard input, or with --file.")
    else:
        text = sys.stdin.buffer.read().decode("utf-8-sig", "replace")
    if not text.strip():
        raise Problem("The message is empty. Give it on standard input, or with --file.")
    return text


def page(job_id: str) -> str:
    return json.loads((DATA / "link.json").read_text(encoding="utf-8"))["url"] + "/#/job/" + job_id


def span(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min" if seconds < 3600 else f"{seconds // 3600} h {seconds % 3600 // 60} min"


# ---- telling the lead

def file_lines(changes: list, more: int = 0) -> list:
    lines = []
    for c in changes:
        count = "binary" if c["binary"] else "" if c["cut"] and not c["added"] and not c["removed"] else f"+{c['added']} -{c['removed']}"
        lines.append(f"  {c['status']:<8} {c['path']}" + (f"  (was {c['was']})" if c["was"] else "") + (f"  {count}" if count else ""))
    return lines + ([f"  and {more} more"] if more > 0 else [])


def round_lines(job: dict, i: int) -> list:
    turn, worker = job["turns"][i], NAMES.get(job["agent"], job["agent"])
    lines = []
    if turn.get("by") == "person":
        lines += ["", f"--- The person wrote to {worker} themselves on the Workbench page. That outranks you: ---", turn["text"]]
    words = turn["answer"] or turn["said"]
    lines += ["", f"--- {worker}, round {i + 1}" + ("" if turn["answer"] else ", unfinished, the last thing it said") + " ---", words or "(nothing)"]
    if turn["denied"]:
        lines.append(f"({turn['denied']} actions were blocked by {worker}'s own safety check.)")
    if turn["changes"]:
        lines += ["", f"--- Changed in round {i + 1} ---", *file_lines(turn["changes"], turn.get("changed", 0) - len(turn["changes"]))]
    elif turn["changes"] is not None:
        lines += ["", f"--- No files changed in round {i + 1} ---"]
    return lines


def report(job: dict) -> int:
    turns, state, worker, me = job["turns"], job["state"], NAMES.get(job["agent"], job["agent"]), f'python "{Path(__file__).as_posix()}"'
    if not turns:
        say(f"{worker} could not begin: {job['error'] or 'it was stopped'} [{job['id']}] {job['title']}")
        return NOT_FINISHED
    mine = [i for i, t in enumerate(turns) if t.get("by") != "person"]
    last = turns[-1]
    took = f" in {span(last['ended'] - last['started'])}" if last["ended"] and last["started"] else ""
    head = {"done": f"{worker} finished round {len(turns)}{took}.", "failed": f"{worker} failed in round {len(turns)}: {job['error']}",
            "cancelled": f"{worker} was stopped in round {len(turns)}."}[state]
    say(f"{head} [{job['id']}] {job['title']}")
    for i in range(mine[-2] + 1 if len(mine) > 1 else 0, len(turns)):  # also what the person said in between
        if turns[i]["started"]:
            say("\n".join(round_lines(job, i)))
    if job.get("untracked"):
        say(f"\nChanges were not recorded: {job['untracked']} Look at the folder yourself.")
    if job.get("waiting"):
        say(f"\n{len(job['waiting'])} message(s) were not sent. Anything you send now goes along with them.")
    say("")
    if state == "cancelled" and job.get("held"):
        say("The person stopped this on the Workbench page. Ask them what they want before you do anything else with it.")
    elif state == "done":
        say(f"Next: read the lines with   {me} changes {job['id']} --round {len(turns)}\n"
            f"and run the checks yourself. Then   {me} send {job['id']} --review   with what is wrong, or   {me} approve {job['id']} --round {len(turns)}")
    else:
        say(f"To carry on in the same session:   {me} send {job['id']}")
    return DONE if state == "done" else NOT_FINISHED


def wait(job_id: str, limit: float | None) -> int:
    if limit is None:
        limit = PIECE if os.environ.get("WORKBENCH_JOB") else 0
    began, told = time.monotonic(), False
    while True:
        job = call("jobs/" + job_id, patience=120)
        if job["state"] in RESTING:
            return report(job)
        if job["state"] == "queued" and not told:
            told = True
            say(f"Waiting its turn: another job is using {job['cwd']}, or too many jobs are running.")
        if limit and time.monotonic() - began > limit:
            now = (job["turns"][-1]["activity"] or ["starting"])[-1] if job["turns"] else "starting"
            say(f"Still working after {span(time.monotonic() - began)}: {now}\nWait again with   python \"{Path(__file__).as_posix()}\" wait {job_id}")
            return STILL_WORKING
        time.sleep(1 if time.monotonic() - began < 30 else 2)


# ---- the commands

def lead_identity(agent=None, session=None):
    name = agent or os.environ.get("WORKBENCH_AGENT")
    if not name:
        name = "codex" if os.environ.get("CODEX_THREAD_ID") and not os.environ.get("CLAUDE_CODE_SESSION_ID") else "claude"
    if name not in NAMES:
        raise Problem("Unknown lead. Specify --lead with an agent name.")
    field = {"claude": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_THREAD_ID"}.get(name)
    if not session and field:
        session = os.environ.get(field) or None
    return {"agent": name, "session": session, "job": os.environ.get("WORKBENCH_JOB") or None}


def start(args) -> int:
    lead = lead_identity(args.lead, args.lead_session)
    body = {"text": message(args), "title": args.title, "agent": args.agent, "lead": lead, "ticket": uuid.uuid4().hex}
    body.update({"session": args.copy_of} if args.copy_of else {"cwd": str(Path(args.cwd or os.getcwd()).absolute())})
    job = call("jobs", body)
    say(f"Started [{job['id']}] {NAMES.get(job['agent'], job['agent'])} in {job['cwd']}\nThe person can watch at {page(job['id'])}\n")
    return wait(job["id"], args.max_wait)


def send(args) -> int:
    call(f"jobs/{args.id}/reply", {"text": message(args), "review": args.review, "now": args.now, "after_stop": args.after_stop,
                                   "ticket": uuid.uuid4().hex})
    say(f"Sent to [{args.id}]\n")
    return wait(args.id, args.max_wait)


def changes(args) -> int:
    found = call(f"jobs/{args.id}/changes" + (f"?round={args.round}" if args.round else ""))
    if args.only:
        wanted = [p.replace("\\", "/").rstrip("/") for p in args.only]
        found = [c for c in found if any(c["path"] == w or c["path"].startswith(w + "/") for w in wanted)]
    if not found:
        say("Nothing changed." if not args.only else "Nothing changed there.")
        return DONE
    say("\n".join([f"{len(found)} file{'' if len(found) == 1 else 's'}, +{sum(c['added'] for c in found)} -{sum(c['removed'] for c in found)}", *file_lines(found)]))
    if not args.stat:
        for c in found:
            say("\n" + c["patch"].rstrip("\n") if c["patch"] else f"\n{c['path']}: not shown, " + ("it may hold passwords or keys" if c["secret"] else "too big, look at the file itself"))
            if c["patch"] and c["cut"]:
                say(f"[cut here: the rest of {c['path']} is not shown, read the file itself]")
    return DONE


def approve(args) -> int:
    job = call(f"jobs/{args.id}/approve", {"text": message(args), "round": args.round})
    say(f"Approved [{job['id']}] {job['title']} after {len(job['turns'])} round(s). The person sees it on the Workbench page.")
    return DONE


def stop(args) -> int:
    call(f"jobs/{args.id}/cancel", {})
    say(f"Stopping [{args.id}].")
    return DONE


def show(args) -> int:
    job = call("jobs/" + args.id)
    say(f"[{job['id']}] {job['title']}\n{NAMES.get(job['agent'], job['agent'])} in {job['cwd']}: {job['state']}, round {len(job['turns'])}\n{page(job['id'])}")
    for i, turn in enumerate(job["turns"]):
        if turn.get("by") != "person":
            say("\n".join(["", f"--- You{', reviewing' if turn.get('review') else ''} ---", turn["text"]]))
        if turn["started"]:
            say("\n".join(round_lines(job, i)))
    if job["state"] not in RESTING:
        say("\nSteps so far:\n" + "\n".join("  " + a for a in job["turns"][-1]["activity"][-12:]))
    if job.get("approved"):
        say("\n--- You approved it ---\n" + job["approved"]["text"])
    return DONE


def list_jobs(args) -> int:
    rows, me = call("jobs"), lead_identity()["session"]
    rows.sort(key=lambda j: j["lead"].get("session") != me)
    for j in rows[:20]:
        state = "approved" if j["approved"] else "waiting for review" if j["state"] == "done" else j["state"]
        say(f"[{j['id']}] {state}, round {j['rounds']}, {j['project']}: {j['title']}" + ("  (yours)" if me and j["lead"].get("session") == me else ""))
    if not rows:
        say("Nothing has been directed yet.")
    return DONE


def list_sessions(args) -> int:
    if args.id:
        s = call("sessions/" + args.id)
        say(f"{s['title']} ({s['agent']}, {s['status']}) in {s['path']}\n")
        for m in s["recent"]:
            say(f"--- {'The person' if m['who'] == 'user' else NAMES.get(s['agent'], s['agent'])} ---\n{m['text']}\n")
        return DONE
    rows = [s for s in call("sessions") if s["id"]]
    for s in rows:
        say(f"{s['id']}  {s['agent']}, {s['status']}, {s['path']}\n    {' '.join((s['last'] or '').split())[:160]}")
    if not rows:
        say("No identified session is open on this PC.")
    return DONE


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name, run, text=False, waits=False, job=True):
        c = commands.add_parser(name)
        c.set_defaults(run=run)
        if job:
            c.add_argument("id", **({"nargs": "?"} if job == "maybe" else {}))
        if text:
            c.add_argument("--file", help="read the message from this file instead of standard input")
        if waits:
            c.add_argument("--max-wait", type=float, metavar="SECONDS", help="come back after this long even if it is still working")
        return c

    c = add("start", start, text=True, waits=True, job=False)
    c.add_argument("--title", required=True, help="a few words the person will recognise")
    c.add_argument("--cwd", help="the folder to work in (default: this one)")
    c.add_argument("--agent", default="codex", choices=list(NAMES))
    c.add_argument("--lead", choices=list(NAMES), help="agent requesting the review")
    c.add_argument("--lead-session", help="thread id of the requesting agent, if known")
    c.add_argument("--copy-of", metavar="SESSION", help="carry on from a session open in a terminal, in a copy (see: sessions)")
    c = add("send", send, text=True, waits=True)
    c.add_argument("--review", action="store_true", help="these are findings from your review")
    c.add_argument("--now", action="store_true", help="interrupt what it is doing")
    c.add_argument("--after-stop", action="store_true", help="the person stopped it and has now told you to carry on")
    add("wait", lambda args: wait(args.id, args.max_wait), waits=True)
    c = add("changes", changes)
    c.add_argument("--round", type=int, help="only this round (default: everything since the start)")
    c.add_argument("--only", action="append", metavar="PATH", help="only this file or folder")
    c.add_argument("--stat", action="store_true", help="only the list of files")
    c = add("approve", approve, text=True)
    c.add_argument("--round", type=int, required=True, help="the round you reviewed; refused if there is a newer one")
    add("stop", stop)
    add("show", show)
    add("list", list_jobs, job=False)
    add("sessions", list_sessions, job="maybe")
    args = parser.parse_args()
    try:
        return args.run(args)
    except Problem as exc:
        say(f"That didn't work: {exc}")
    except OSError as exc:
        say(f"That didn't work: {exc}")
    return MISTAKE


if __name__ == "__main__":
    sys.exit(main())
