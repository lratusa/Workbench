import asyncio
import json
from pathlib import Path

import psutil
import pytest

from conftest import wait_for
from workbench.jobs import Jobs, JobError
from workbench.router import Route, RoutingError


def sure(text, projects):
    return Route(project="Alpha", agent="claude", prompt=text, title="T", confidence=0.9, reason="r")


@pytest.fixture
def make(settings, fake_build):
    made = []

    def _make(route=sure, **kw):
        jobs = Jobs(settings, route=route, build=fake_build, poll=0.05, **kw)
        jobs.start()
        made.append(jobs)
        return jobs

    yield _make
    for jobs in made:
        for job in jobs.list():
            if job["state"] in ("queued", "running", "routing"):
                jobs.cancel(job["id"])


def until(jobs, job_id, *states):
    return wait_for(lambda: (j := jobs.get(job_id))["state"] in states and j)


def test_job_runs_to_an_answer_with_a_file(make):
    jobs = make()
    job = until(jobs, jobs.submit("make a FILE 请")["id"], "done", "failed")
    assert job["state"] == "done", job
    assert job["turns"][-1]["answer"] == "完成"
    assert [f["name"] for f in job["files"]] == ["报告.txt"]


def test_unsure_route_waits_for_a_choice_then_runs(make):
    jobs = make(lambda t, p: Route("Alpha", "claude", t, "T", 0.2, "r"))
    job = until(jobs, jobs.submit("hm")["id"], "needs_choice")
    assert job["project"] == "Alpha"
    jobs.choose(job["id"], "Beta", "claude")
    assert until(jobs, job["id"], "done")["project"] == "Beta"


def test_router_failure_asks_instead_of_losing_the_message(make):
    def broken(text, projects):
        raise RoutingError("limit reached")
    jobs = make(broken)
    job = until(jobs, jobs.submit("hello there")["id"], "needs_choice")
    assert "limit reached" in job["error"] and job["text"] == "hello there"


def test_picking_both_by_hand_skips_the_router(make):
    def never(text, projects):
        raise AssertionError("router was called")
    jobs = make(never)
    assert until(jobs, jobs.submit("x", project="Beta", agent="claude")["id"], "done")["project"] == "Beta"


def test_picking_only_the_agent_overrides_the_router(make):
    jobs = make(lambda t, p: Route("Beta", "codex", t, "T", 0.9, "r"))
    job = until(jobs, jobs.submit("x", agent="claude")["id"], "done")
    assert (job["project"], job["agent"]) == ("Beta", "claude")


@pytest.mark.parametrize("project,agent", [("..", "claude"), ("Nope", "claude"), ("Alpha", "bash")])
def test_bad_choices_are_refused(make, project, agent):
    with pytest.raises(JobError):
        make().submit("x", project=project, agent=agent)


@pytest.mark.parametrize("text", ["", "   ", "x" * 20001])
def test_empty_or_huge_messages_are_refused(make, text):
    with pytest.raises(JobError):
        make().submit(text)


def test_crash_is_reported_with_the_reason(make):
    jobs = make()
    job = until(jobs, jobs.submit("CRASH")["id"], "done", "failed")
    assert job["state"] == "failed" and "no credit left" in job["error"]


def test_cancel_stops_the_process(make):
    jobs = make()
    job_id = jobs.submit("SLOW")["id"]
    pid = wait_for(lambda: jobs.get(job_id).get("pid"))
    jobs.cancel(job_id)
    assert until(jobs, job_id, "cancelled")
    wait_for(lambda: not psutil.pid_exists(pid))


def test_reply_continues_the_same_session(make):
    jobs = make()
    job_id = jobs.submit("one")["id"]
    until(jobs, job_id, "done")
    jobs.reply(job_id, "two")
    job = wait_for(lambda: (j := jobs.get(job_id))["state"] == "done" and len(j["turns"]) == 2 and j)
    assert job["turns"][1]["answer"] == "resumed 完成"


def test_same_folder_runs_one_at_a_time_but_others_continue(make):
    jobs = make()
    first = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    until(jobs, first, "running")
    second = jobs.submit("x", project="Alpha", agent="claude")["id"]
    other = jobs.submit("x", project="Beta", agent="claude")["id"]
    until(jobs, other, "done")
    assert jobs.get(second)["state"] == "queued"
    jobs.cancel(first)
    until(jobs, second, "done")


def test_too_long_job_is_stopped(make, settings):
    settings.job_timeout = 0.5
    jobs = make()
    assert "too long" in until(jobs, jobs.submit("SLOW")["id"], "failed")["error"]


def test_restart_picks_a_running_job_back_up(make):
    old = make()
    job_id = old.submit("BRIEF")["id"]
    until(old, job_id, "running")
    old.stop()
    assert until(make(), job_id, "done", "failed")["state"] == "done"


def test_restart_reports_a_job_whose_process_vanished(make):
    old = make()
    job_id = old.submit("SLOW")["id"]
    pid = wait_for(lambda: old.get(job_id).get("pid"))
    old.stop()
    psutil.Process(pid).kill()
    assert until(make(), job_id, "failed")["error"]


def test_unknown_job_is_none(make):
    assert make().get("../../etc") is None


def test_files_outside_the_outbox_are_never_served(make, settings):
    jobs = make()
    job_id = until(jobs, jobs.submit("FILE")["id"], "done")["id"]
    assert jobs.file(job_id, "报告.txt").read_text() == "result"
    for name in ("../job.json", "..\\job.json", str(settings.data_dir / "auth.json"), "missing.txt", "", "."):
        assert jobs.file(job_id, name) is None


def test_most_recently_active_job_is_listed_first(make):
    jobs = make()
    first = jobs.submit("one")["id"]
    until(jobs, first, "done")
    second = jobs.submit("two")["id"]
    until(jobs, second, "done")
    jobs.reply(first, "again")
    until(jobs, first, "done")
    assert [j["id"] for j in jobs.list()] == [first, second]


def upload(jobs, name, data=b"x"):
    async def once():
        yield data
    return asyncio.run(jobs.uploads.save(name, once()))["id"]


def test_attachments_reach_the_agent_as_real_files(make):
    jobs = make()
    job = until(jobs, jobs.submit("ECHO", attachments=[upload(jobs, "照片.jpg", b"pic")])["id"], "done")
    line = next(ln for ln in job["turns"][0]["answer"].splitlines() if ln.endswith("照片.jpg"))
    assert Path(line.lstrip("- ")).read_bytes() == b"pic"
    assert job["turns"][0]["attachments"] == [{"name": "照片.jpg", "size": 3}]


def test_attachments_on_a_follow_up(make):
    jobs = make()
    job_id = jobs.submit("one", attachments=[upload(jobs, "a.txt")])["id"]
    until(jobs, job_id, "done")
    jobs.reply(job_id, "ECHO", attachments=[upload(jobs, "b.txt")])
    job = wait_for(lambda: (j := jobs.get(job_id))["state"] == "done" and len(j["turns"]) == 2 and j)
    assert "b.txt" in job["turns"][1]["answer"] and "a.txt" not in job["turns"][1]["answer"]


def test_attachments_survive_waiting_for_a_choice(make):
    jobs = make(lambda t, p: Route("Alpha", "claude", t, "T", 0.1, "r"))
    job = until(jobs, jobs.submit("ECHO", attachments=[upload(jobs, "a.txt")])["id"], "needs_choice")
    assert job["attachments"][0]["name"] == "a.txt"
    jobs.choose(job["id"], "Beta", "claude")
    assert "a.txt" in until(jobs, job["id"], "done")["turns"][0]["answer"]


def test_router_is_told_what_is_attached(make):
    seen = []
    jobs = make(lambda t, p: seen.append(t) or sure(t, p))
    until(jobs, jobs.submit("look", attachments=[upload(jobs, "钻孔表.xlsx")])["id"], "done")
    assert "钻孔表.xlsx" in seen[0]


def test_bad_attachment_creates_no_job(make):
    jobs = make()
    with pytest.raises(JobError):
        jobs.submit("x", attachments=["nope"])
    assert jobs.list() == []


def test_a_refused_follow_up_keeps_the_upload(make):
    jobs = make(lambda t, p: Route("Alpha", "claude", t, "T", 0.1, "r"))
    job_id = jobs.submit("x")["id"]
    until(jobs, job_id, "needs_choice")
    up = upload(jobs, "a.txt")
    with pytest.raises(JobError):
        jobs.reply(job_id, "x", attachments=[up])
    jobs.submit("y", project="Beta", agent="claude", attachments=[up])


def test_attachments_are_not_listed_as_results(make):
    jobs = make()
    assert until(jobs, jobs.submit("x", attachments=[upload(jobs, "a.txt")])["id"], "done")["files"] == []


def test_jobs_saved_before_attachments_existed_still_open(make, settings):
    jobs = make()
    job_id = until(jobs, jobs.submit("x")["id"], "done")["id"]
    jobs.stop()
    path = settings.data_dir / "jobs" / job_id / "job.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    old.pop("attachments"), old["turns"][0].pop("attachments")
    path.write_text(json.dumps(old), encoding="utf-8")
    again = make()
    again.reply(job_id, "more")
    until(again, job_id, "done")


def test_a_job_carries_on_while_another_program_has_its_record_open(make, settings):
    jobs = make()
    job_id = jobs.submit("BRIEF TALK", project="Alpha", agent="claude")["id"]
    wait_for(lambda: jobs.get(job_id)["state"] == "running")
    record = settings.data_dir / "jobs" / job_id / "job.json"
    with open(record, "rb"):  # on Windows nothing can replace the file meanwhile
        assert wait_for(lambda: (j := jobs.get(job_id))["state"] == "done" and j)["turns"][0]["answer"] == "完成"
    wait_for(lambda: json.loads(record.read_text(encoding="utf-8"))["state"] == "done")


def test_a_problem_while_following_a_job_ends_it_instead_of_leaving_it_stuck(make, monkeypatch):
    jobs = make()
    monkeypatch.setattr("workbench.agents.Reader.feed", lambda *_: 1 / 0)
    first = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    second = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    for job_id in (first, second):  # the folder is free again too
        job = wait_for(lambda: (j := jobs.get(job_id))["state"] == "failed" and j)
        assert "Try again" in job["error"] and job["turns"][0]["outcome"] == "failed"
