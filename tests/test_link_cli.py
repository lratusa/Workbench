"""The command Claude uses. Runs for real, against a real server on a real port."""
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from conftest import wait_for
from test_app import app  # noqa: F401

LINK = Path(__file__).parents[1] / "skills/directing-codex/link.py"


@pytest.fixture
def server(settings, request):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        settings.port = s.getsockname()[1]
    running = uvicorn.Server(uvicorn.Config(request.getfixturevalue("app"), host="127.0.0.1", port=settings.port, log_level="error"))
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    wait_for(lambda: running.started)
    yield running
    running.should_exit = True
    thread.join(10)


@pytest.fixture
def link(server, settings):
    def run(*args, text=None, cwd=None, env=None, wait=True):
        proc = subprocess.Popen([sys.executable, str(LINK), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, cwd=cwd or settings.root / "Alpha",
                                env={**{k: v for k, v in os.environ.items() if k != "WORKBENCH_JOB"}, "WORKBENCH_DATA": str(settings.data_dir),
                                     "CLAUDE_CODE_SESSION_ID": "me", "HTTP_PROXY": "http://127.0.0.1:9", **(env or {})})
        if not wait:
            proc.stdin.write((text or "").encode())
            proc.stdin.close()
            return proc
        out = proc.communicate((text or "").encode("utf-8"), timeout=40)[0].decode("utf-8")
        return proc.returncode, out.replace("\r\n", "\n")
    return run


def started(out):
    return next(w.strip("[]") for w in out.split() if w.startswith("["))


def test_start_waits_and_reports_answer_changes_and_what_to_do_next(link):
    code, out = link("start", "--title", "潮汐 parser", text="EDIT one 请")
    assert code == 0, out
    assert "完成" in out and "made.txt" in out and "+1" in out and "round 1" in out
    assert "/#/job/" + started(out) in out and "--review" in out and "approve" in out


def test_a_review_round_then_the_lines_then_approval(link):
    job_id = started(link("start", "--title", "T", text="EDIT one")[1])
    code, out = link("send", job_id, "--review", text="EDIT two")
    assert code == 0 and "round 2" in out
    assert "+line for two" in link("changes", job_id, "--round", "2")[1]
    every = link("changes", job_id)[1]
    assert "+line for one" in every and "+line for two" in every
    assert "+line" not in link("changes", job_id, "--stat")[1]
    assert "+line for one" in link("changes", job_id, "--only", "made.txt")[1]
    assert "Nothing" in link("changes", job_id, "--only", "other.txt")[1]
    code, out = link("approve", job_id, "--round", "2", text="Checked.")
    assert code == 0 and "Approved" in out
    assert "approved" in link("list")[1]
    assert "Checked." in link("show", job_id)[1] and "EDIT two" in link("show", job_id)[1]


def test_words_from_the_person_reach_the_lead(link, server, settings):
    job_id = started(link("start", "--title", "T", text="x")[1])
    server.config.app.state.jobs.reply(job_id, "use metres please")
    code, out = link("wait", job_id)
    assert code == 0 and "use metres please" in out and "person" in out.lower()


def test_failure_and_stop_are_said_plainly(link, server):
    code, out = link("start", "--title", "T", text="CRASH")
    assert code == 2 and "no credit left" in out
    proc = link("start", "--title", "T", text="SLOW", wait=False)
    jobs = server.config.app.state.jobs
    job = wait_for(lambda: next((j for j in jobs.list() if j["state"] == "running" and jobs.get(j["id"])["session_id"]), None))
    jobs.cancel(job["id"])
    out = proc.stdout.read().decode("utf-8")
    assert proc.wait(20) == 2 and "person stopped" in out and "Ask them" in out
    code, out = link("send", job["id"], text="go on")
    assert code == 1 and "person stopped" in out


def test_a_long_job_can_be_waited_for_in_pieces(link):
    code, out = link("start", "--title", "T", "--max-wait", "1", text="BRIEF BRIEF TALK")
    assert code == 3 and "wait " + started(out) in out
    code, out = link("wait", started(out))
    assert code == 0 and "完成" in out


def test_inside_a_workbench_job_it_names_that_job_and_waits_in_pieces(link, server):
    jobs = server.config.app.state.jobs
    lead = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    wait_for(lambda: jobs.get(lead)["state"] == "running")
    code, out = link("start", "--title", "T", text="x", env={"WORKBENCH_JOB": lead})
    assert code == 0 and jobs.get(started(out))["lead"]["job"] == lead
    jobs.cancel(lead)


def test_mistakes_are_explained(link, tmp_path):
    assert link("start", "--title", "T", text="  ")[0] == 1
    code, out = link("start", "--title", "T", "--cwd", str(tmp_path / "nope"), text="x")
    assert code == 1 and "no folder" in out
    code, out = link("send", "nope", text="x")
    assert code == 1 and "does not exist" in out and "Traceback" not in out


def test_a_message_can_come_from_a_file(link, tmp_path):
    (tmp_path / "brief.md").write_text("ECHO 从文件来", encoding="utf-8-sig")
    out = link("start", "--title", "T", "--file", str(tmp_path / "brief.md"))[1]
    assert "ECHO 从文件来" in out


def test_waiting_survives_a_restart_of_workbench(link, server, settings, fake_build):
    proc = link("start", "--title", "T", text="BRIEF BRIEF", wait=False)
    jobs = server.config.app.state.jobs
    wait_for(lambda: any(j["state"] == "running" for j in jobs.list()))
    server.should_exit = True
    wait_for(lambda: not server.started or server.force_exit or not _open(settings.port))
    time.sleep(1.5)
    from second_server import again
    second = again(settings, fake_build)
    out = proc.stdout.read().decode("utf-8")
    second.should_exit = True
    assert proc.wait(20) == 0 and "完成" in out


def _open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_without_workbench_it_says_so(settings, tmp_path):
    done = subprocess.run([sys.executable, str(LINK), "list"], capture_output=True, timeout=30,
                          env={**os.environ, "WORKBENCH_DATA": str(tmp_path)})
    assert done.returncode == 1 and b"uv run --locked python -m workbench run" in done.stdout and b"Traceback" not in done.stderr


def test_a_job_that_failed_before_its_first_round_is_reported(capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("link_command", LINK)
    command = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(command)
    assert command.report({"id": "j", "title": "T", "agent": "kimi", "state": "failed", "error": "Could not copy the session: gone",
                           "turns": [], "waiting": [], "held": False}) == 2
    assert "Could not copy the session" in capsys.readouterr().out


def test_codex_can_ask_gemini_and_be_identified_by_thread(link, server):
    code, out = link("start", "--lead", "codex", "--agent", "gemini", "--title", "Review",
                     text="请复核", env={"CODEX_THREAD_ID": "thread-a"})
    assert code == 0, out
    job = server.config.app.state.jobs.get(started(out))
    assert job["agent"] == "gemini"
    assert job["lead"] == {"agent": "codex", "job": None, "session": "thread-a"}


def test_link_uses_the_managed_lead_and_never_the_inherited_claude_session(link, server):
    code, out = link("start", "--agent", "claude", "--title", "Review",
                     text="请复核", env={"WORKBENCH_AGENT": "gemini"})
    assert code == 0, out
    job = server.config.app.state.jobs.get(started(out))
    assert job["lead"] == {"agent": "gemini", "job": None, "session": None}
