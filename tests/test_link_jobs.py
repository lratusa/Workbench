"""One agent directing another: the lead briefs, the worker works, the lead reviews, until it is approved."""
import json
import time

import psutil
import pytest

from conftest import wait_for
from workbench.jobs import JobError, Jobs

LEAD = {"agent": "claude", "session": "lead-1", "job": None}


@pytest.fixture
def told():
    return []


@pytest.fixture
def make(settings, fake_build, told):
    made = []

    def _make(**kw):
        jobs = Jobs(settings, route=lambda *_: 1 / 0, build=fake_build, poll=0.05, tell=lambda job, unread: told.append(job), **kw)
        jobs.start()
        made.append(jobs)
        return jobs

    yield _make
    for jobs in made:
        for job in jobs.list():
            if job["state"] in ("queued", "running", "routing"):
                jobs.cancel(job["id"])


def direct(jobs, settings, text="do it", folder="Alpha", lead=None, **kw):
    return jobs.direct(text, cwd=settings.root / folder, title="Task", lead={**LEAD, **(lead or {})}, **kw)["id"]


def rest(jobs, job_id, turns=1, states=("done", "failed", "cancelled")):
    return wait_for(lambda: (j := jobs.get(job_id))["state"] in states and len(j["turns"]) >= turns and j)


def test_a_brief_runs_in_the_given_folder_and_says_who_is_directing(make, settings):
    job = rest(jobs := make(), direct(jobs, settings, "ECHO please"))
    assert (job["agent"], job["project"], job["title"], job["lead"]["session"]) == ("codex", "Alpha", "Task", "lead-1")
    given = job["turns"][0]["answer"]
    assert given.startswith("ECHO please") and "Claude" in given and "phone" not in given
    assert job["turns"][0]["by"] == "lead"


def test_a_folder_outside_the_projects_works_too(make, tmp_path, settings):
    (tmp_path / "elsewhere").mkdir()
    jobs = make()
    job = rest(jobs, jobs.direct("x", cwd=tmp_path / "elsewhere", title="T", lead=LEAD)["id"])
    assert job["state"] == "done" and job["project"] == "elsewhere"


@pytest.mark.parametrize("wrong", [{"cwd": "nope/nowhere"}, {"agent": "bash"}, {"text": " "}])
def test_impossible_briefs_are_refused(make, settings, wrong):
    with pytest.raises(JobError):
        make().direct(**{"text": "x", "cwd": settings.root / "Alpha", "title": "T", "lead": LEAD, **wrong})


def test_each_round_records_exactly_what_the_worker_changed(make, settings):
    jobs = make()
    (settings.root / "Alpha" / "mine.txt").write_text("mine", encoding="utf-8")
    job_id = direct(jobs, settings, "EDIT one")
    job = rest(jobs, job_id)
    assert [(c["path"], c["status"], c["added"]) for c in job["turns"][0]["changes"]] == [("made.txt", "new", 1)]
    assert "patch" not in job["turns"][0]["changes"][0]  # the job list stays small
    (settings.root / "Alpha" / "mine.txt").write_text("mine, changed between rounds", encoding="utf-8")
    jobs.reply(job_id, "EDIT two", by="lead", review=True)
    job = rest(jobs, job_id, 2)
    assert [(c["path"], c["status"], c["added"]) for c in job["turns"][1]["changes"]] == [("made.txt", "changed", 1)]
    assert "+line for two" in jobs.changes(job_id, 2)[0]["patch"] and "+line for one" in jobs.changes(job_id, 1)[0]["patch"]
    everything = {c["path"]: c for c in jobs.changes(job_id)}
    assert everything["made.txt"]["added"] == 2
    assert jobs.changes(job_id, 9) is None


def test_a_folder_that_cannot_be_tracked_still_gets_the_work_done(make, settings, monkeypatch):
    from workbench.changes import CantTrack

    def refuse(self):
        raise CantTrack("Looking through this folder took too long.")
    monkeypatch.setattr("workbench.changes.Tracker.take", refuse)
    job = rest(jobs := make(), direct(jobs, settings, "EDIT one"))
    assert job["state"] == "done" and "too long" in job["untracked"] and job["turns"][0]["changes"] is None


def test_review_and_words_from_the_person_are_told_apart(make, settings):
    jobs = make()
    job_id = direct(jobs, settings)
    rest(jobs, job_id)
    jobs.reply(job_id, "ECHO fix the tide sign", by="lead", review=True)
    given = rest(jobs, job_id, 2)["turns"][1]
    assert given["review"] and "review" in given["answer"].lower() and "check" in given["answer"].lower()
    jobs.reply(job_id, "ECHO use metres")
    given = rest(jobs, job_id, 3)["turns"][2]
    assert given["by"] == "person" and "outranks" in given["answer"] and given["text"] == "ECHO use metres"


def test_waiting_words_of_different_people_are_not_mixed(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "BRIEF")
    rest(jobs, job_id, states=("running",))
    jobs.reply(job_id, "from claude", by="lead")
    jobs.reply(job_id, "from me")
    job = rest(jobs, job_id, 3)
    assert [(t["by"], t["text"]) for t in job["turns"][1:]] == [("lead", "from claude"), ("person", "from me")]


def test_approval_is_what_the_person_hears_about(make, settings, told):
    jobs = make()
    job_id = direct(jobs, settings)
    assert not rest(jobs, job_id).get("approved")
    assert jobs.unread() == 0
    jobs.approve(job_id, "Checked, tests pass.", 1)
    job = jobs.get(job_id)
    assert job["approved"]["text"] == "Checked, tests pass." and jobs.unread() == 1
    wait_for(lambda: told)
    assert len(told) == 1 and told[0]["approved"]
    jobs.reply(job_id, "one more thing", by="lead")
    assert not rest(jobs, job_id, 2).get("approved")


def test_only_finished_work_can_be_approved(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "SLOW")
    rest(jobs, job_id, states=("running",))
    with pytest.raises(JobError):
        jobs.approve(job_id, "fine", 1)
    failed = direct(jobs, settings, "CRASH", folder="Beta")
    rest(jobs, failed)
    with pytest.raises(JobError):
        jobs.approve(failed, "fine", 1)


def test_when_the_person_stops_it_the_lead_cannot_quietly_go_on(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "SLOW")
    wait_for(lambda: jobs.get(job_id)["session_id"])
    jobs.cancel(job_id)
    assert rest(jobs, job_id)["held"]
    with pytest.raises(JobError, match="stopped"):
        jobs.reply(job_id, "go on", by="lead")
    jobs.reply(job_id, "go on", by="lead", after_stop=True)
    assert not rest(jobs, job_id, 2).get("held")


def test_the_lead_can_stop_and_go_on_by_itself(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "SLOW")
    wait_for(lambda: jobs.get(job_id)["session_id"])
    jobs.cancel(job_id, by="lead")
    rest(jobs, job_id)
    jobs.reply(job_id, "differently", by="lead")
    assert rest(jobs, job_id, 2)["state"] == "done"


def test_a_stop_while_the_folder_is_being_looked_through(make, settings, monkeypatch):
    from workbench.changes import Tracker
    real = Tracker.take
    monkeypatch.setattr(Tracker, "take", lambda self: (time.sleep(1), real(self))[1])
    jobs = make()
    job_id = direct(jobs, settings, "EDIT one")
    rest(jobs, job_id, states=("running",))
    jobs.cancel(job_id, by="lead")
    assert rest(jobs, job_id)["state"] == "cancelled"
    assert not (settings.root / "Alpha" / "made.txt").exists()


def test_a_lead_that_is_a_job_itself_does_not_block_its_worker(make, settings):
    settings.max_parallel = 1  # its lead holds the only place, and the folder
    jobs = make()
    lead = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    rest(jobs, lead, states=("running",))
    job_id = direct(jobs, settings, lead={"job": lead})
    assert rest(jobs, job_id)["state"] == "done"
    assert jobs.get(lead)["state"] == "running"


def test_others_still_wait_for_the_folder(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "BRIEF")
    rest(jobs, job_id, states=("running",))
    other = jobs.submit("x", project="Alpha", agent="claude")["id"]
    second = direct(jobs, settings)
    assert jobs.get(other)["state"] == "queued" and jobs.get(second)["state"] == "queued"
    rest(jobs, other), rest(jobs, second)


def test_stopping_the_lead_stops_its_worker(make, settings):
    jobs = make()
    lead = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    rest(jobs, lead, states=("running",))
    job_id = direct(jobs, settings, "SLOW", lead={"job": lead})
    pid = wait_for(lambda: jobs.get(job_id).get("pid"))
    jobs.cancel(lead)
    assert rest(jobs, job_id)["state"] == "cancelled"
    wait_for(lambda: not psutil.pid_exists(pid))


def test_every_agent_knows_which_job_it_is_and_a_worker_cannot_direct(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "WHOAMI")
    assert rest(jobs, job_id)["turns"][0]["answer"] == job_id
    with pytest.raises(JobError, match="direct"):
        direct(jobs, settings, lead={"job": job_id})


def test_a_restart_in_the_middle_of_looking_through_the_folder_starts_the_work(make, settings):
    old = make()
    job_id = direct(old, settings, "x")
    rest(old, job_id)
    old.stop()
    path = settings.data_dir / "jobs" / job_id / "job.json"
    job = json.loads(path.read_text(encoding="utf-8"))
    job.update(state="running", pid=None, pid_started=None)
    job["turns"][0].update(answer="", outcome=None, ended=None)
    path.write_text(json.dumps(job), encoding="utf-8")
    assert rest(make(), job_id)["turns"][0]["answer"]


def test_a_restart_while_the_worker_works_still_records_its_changes(make, settings):
    old = make()
    job_id = direct(old, settings, "BRIEF EDIT one")
    wait_for(lambda: old.get(job_id).get("pid"))
    old.stop()
    job = rest(make(), job_id)
    assert job["state"] == "done" and job["turns"][0]["changes"][0]["path"] == "made.txt"


def test_going_on_from_a_session_open_in_a_terminal_uses_a_copy(make, settings):
    jobs = make()
    session = {"id": "term-1", "agent": "codex", "title": "Alpha", "path": str(settings.root / "Alpha")}
    job = rest(jobs, jobs.direct("ECHO go", title="T", lead=LEAD, session=session)["id"])
    assert job["session_id"] == "copy-of-term-1" and "copy" in job["turns"][0]["answer"]


def test_the_list_shows_who_directs_and_how_far_it_is(make, settings):
    jobs = make()
    job_id = direct(jobs, settings)
    rest(jobs, job_id)
    row = next(j for j in jobs.list() if j["id"] == job_id)
    assert (row["lead"]["agent"], row["rounds"], row["approved"]) == ("claude", 1, False)
    plain = jobs.submit("x", project="Beta", agent="claude")["id"]
    assert next(j for j in jobs.list() if j["id"] == plain)["lead"] is None


def test_a_review_cut_off_before_the_worker_did_anything_is_given_again(make, settings):
    jobs = make()
    job_id = direct(jobs, settings)
    rest(jobs, job_id)
    jobs.reply(job_id, "BRIEF the sign is wrong", by="lead", review=True)
    psutil.Process(wait_for(lambda: len(jobs.get(job_id)["turns"]) == 2 and jobs.get(job_id)["pid"])).kill()
    assert rest(jobs, job_id, 2)["state"] == "failed"
    jobs.reply(job_id, "ECHO go on please", by="lead")
    answer = rest(jobs, job_id, 3)["turns"][2]["answer"]
    assert "the sign is wrong" in answer and "review" in answer and "go on please" in answer


# ---- found in review

def slow_look(monkeypatch, seconds=1.0):
    from workbench.changes import Tracker
    real = Tracker.take
    monkeypatch.setattr(Tracker, "take", lambda self: (time.sleep(seconds), real(self))[1])


def test_a_worker_whose_number_was_never_saved_is_not_started_twice(make, settings):
    old = make()
    job_id = direct(old, settings, "BRIEF EDIT one")
    wait_for(lambda: old.get(job_id).get("pid"))
    old.stop()
    time.sleep(0.2)
    path = settings.data_dir / "jobs" / job_id / "job.json"  # as if another program had it open just then
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "pid": None, "pid_started": None}), encoding="utf-8")
    assert rest(make(), job_id)["state"] == "done"
    assert (settings.root / "Alpha" / "made.txt").read_text(encoding="utf-8").count("line") == 1


def test_a_stop_survives_a_restart_while_the_folder_is_being_looked_through(make, settings, monkeypatch):
    slow_look(monkeypatch)
    old = make()
    job_id = direct(old, settings, "EDIT one")
    rest(old, job_id, states=("running",))
    old.cancel(job_id)
    old.stop()
    job = rest(make(), job_id)
    assert job["state"] == "cancelled" and job["held"]
    time.sleep(1.2)
    assert not (settings.root / "Alpha" / "made.txt").exists()


def test_a_stop_by_the_lead_does_not_undo_the_persons_stop(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "SLOW")
    wait_for(lambda: jobs.get(job_id)["session_id"])
    with jobs._lock:
        jobs.cancel(job_id)
        jobs.cancel(job_id, by="lead")
    assert rest(jobs, job_id)["held"]


def test_a_ticket_never_leads_from_a_directed_job_to_an_ordinary_one(make, settings):
    jobs = make()
    other = jobs.submit("private", project="Beta", agent="claude", ticket="t1")["id"]
    job_id = direct(jobs, settings, ticket="t1")
    assert job_id != other and direct(jobs, settings, ticket="t1") == job_id


def test_only_the_round_that_was_reviewed_can_be_approved(make, settings):
    jobs = make()
    job_id = direct(jobs, settings)
    rest(jobs, job_id)
    jobs.reply(job_id, "and in metres")  # the person, while the lead is still reading round 1
    rest(jobs, job_id, 2)
    with pytest.raises(JobError, match="round 2"):
        jobs.approve(job_id, "fine", 1)
    jobs.approve(job_id, "fine", 2)


def test_a_message_stopped_before_it_was_given_is_given_when_tried_again(make, settings, monkeypatch):
    jobs = make()
    job_id = direct(jobs, settings)
    rest(jobs, job_id)
    slow_look(monkeypatch)
    jobs.reply(job_id, "ECHO the sign is wrong", by="lead", review=True)
    jobs.cancel(job_id)
    assert rest(jobs, job_id, 2)["state"] == "cancelled"
    jobs.retry(job_id)
    assert "the sign is wrong" in rest(jobs, job_id, 3)["turns"][2]["answer"]


def test_two_leads_working_in_each_others_folder_do_not_block_each_other(make, settings):
    jobs = make()
    a = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    b = jobs.submit("SLOW", project="Beta", agent="claude")["id"]
    rest(jobs, a, states=("running",)), rest(jobs, b, states=("running",))
    in_b = direct(jobs, settings, folder="Beta", lead={"job": a})
    in_a = direct(jobs, settings, folder="Alpha", lead={"job": b})
    assert rest(jobs, in_a)["state"] == "done" and rest(jobs, in_b)["state"] == "done"


def test_results_are_written_down_only_while_nobody_reads_them(make, settings):
    jobs = make()
    job_id = direct(jobs, settings, "EDIT one")
    rest(jobs, job_id)

    class Guarded(dict):
        def __setitem__(self, *_):
            raise AssertionError("use update, under the lock")

        def update(self, *a, **kw):
            assert jobs._lock._is_owned()
            super().update(*a, **kw)
    job = jobs._jobs[job_id]
    turn = Guarded({k: v for k, v in job["turns"][0].items() if k != "changed"})
    jobs._note_changes(job, turn)
    assert turn.get("changed") == 1 and job["untracked"] is None
