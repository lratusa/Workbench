"""Writing to a job while it works, trying again, and carrying on sessions that were opened on the PC."""
import asyncio
import json
import time

import pytest

from conftest import wait_for
from workbench import agents
from workbench.jobs import JobError, Jobs
from workbench.router import Route


def sure(text, projects):
    return Route(project="Alpha", agent="claude", prompt=text, title="T", confidence=0.9, reason="r")


@pytest.fixture
def make(settings, fake_build):
    made = []

    def _make(route=sure, **kw):
        made.append(Jobs(settings, route=route, build=kw.pop("build", fake_build), poll=0.05, **kw))
        made[-1].start()
        return made[-1]

    yield _make
    for jobs in made:
        for job in jobs.list():
            if job["state"] in ("queued", "running", "routing"):
                jobs.cancel(job["id"])


def until(jobs, job_id, *states):
    return wait_for(lambda: (j := jobs.get(job_id))["state"] in states and j)


def finished(jobs, job_id, turns):
    return wait_for(lambda: (j := jobs.get(job_id))["state"] in ("done", "failed") and len(j["turns"]) == turns and j)


def working(jobs, text="SLOW TALK"):
    job_id = jobs.submit(text, project="Alpha", agent="claude")["id"]
    wait_for(lambda: jobs.get(job_id)["session_id"])
    return job_id


def upload(jobs, name):
    async def once():
        yield b"x"
    return asyncio.run(jobs.uploads.save(name, once()))["id"]


def session(settings, **kw):
    return {"id": "orig-1", "agent": "claude", "title": "Tank level", "path": str(settings.root / "Alpha"), **kw}


# ---- while it works

def test_messages_sent_while_it_works_run_together_afterwards(make):
    jobs = make()
    job_id = working(jobs, "BRIEF")
    jobs.reply(job_id, "ECHO one")
    jobs.reply(job_id, "two", attachments=[upload(jobs, "a.txt")])
    assert [w["text"] for w in jobs.get(job_id)["waiting"]] == ["ECHO one", "two"]
    job = finished(jobs, job_id, 2)
    assert job["waiting"] == [] and [t["outcome"] for t in job["turns"]] == ["done", "done"]
    assert "ECHO one\n\ntwo" in job["turns"][1]["answer"] and "a.txt" in job["turns"][1]["answer"]


def test_send_now_cuts_the_current_step_short_and_keeps_the_session(make):
    jobs = make()
    job_id = working(jobs)
    jobs.reply(job_id, "do this instead", now=True)
    job = finished(jobs, job_id, 2)
    assert [t["outcome"] for t in job["turns"]] == ["redirected", "done"]
    assert job["turns"][0]["said"] == "Looking **into** it"
    assert job["turns"][1]["answer"] == "resumed 完成"


def test_stopping_keeps_waiting_messages_for_later(make):
    jobs = make()
    job_id = working(jobs)
    jobs.reply(job_id, "and this")
    jobs.cancel(job_id)
    job = until(jobs, job_id, "cancelled")
    assert [w["text"] for w in job["waiting"]] == ["and this"] and job["turns"][0]["outcome"] == "cancelled"
    jobs.send_waiting(job_id)
    assert finished(jobs, job_id, 2)["turns"][1]["text"] == "and this"


def test_a_failure_keeps_waiting_messages(make):
    jobs = make()
    first = jobs.submit("SLOW", project="Alpha", agent="claude")["id"]
    second = jobs.submit("CRASH", project="Alpha", agent="claude")["id"]
    jobs.reply(second, "later")
    until(jobs, first, "running")
    jobs.cancel(first)
    assert [w["text"] for w in until(jobs, second, "failed")["waiting"]] == ["later"]


def test_taking_a_message_back(make, settings):
    jobs = make()
    job_id = working(jobs)
    jobs.reply(job_id, "oops", attachments=[upload(jobs, "a.txt")], now=False)
    waiting = jobs.get(job_id)["waiting"][0]
    back = jobs.withdraw(job_id, waiting["id"])
    assert back["text"] == "oops" and [a["name"] for a in back["attachments"]] == ["a.txt"]
    assert jobs.get(job_id)["waiting"] == [] and not (settings.data_dir / "jobs" / job_id / "inbox/a.txt").exists()
    with pytest.raises(JobError):
        jobs.withdraw(job_id, waiting["id"])
    jobs.reply(job_id, "better", attachments=[back["attachments"][0]["id"]])  # its files can be sent again
    assert jobs.get(job_id)["waiting"][0]["attachments"] == [{"name": "a.txt", "size": 1}]


def test_a_waiting_message_survives_a_restart(make):
    old = make()
    job_id = working(old, "BRIEF")
    old.reply(job_id, "next")
    old.stop()
    assert finished(make(), job_id, 2)["turns"][1]["text"] == "next"


# ---- trying again

def test_try_again_continues_the_same_session(make):
    jobs = make()
    job_id = working(jobs)
    jobs.cancel(job_id)
    until(jobs, job_id, "cancelled")
    jobs.retry(job_id)
    assert finished(jobs, job_id, 2)["turns"][1]["answer"] == "resumed 完成"


def test_another_agent_is_told_the_whole_story(make, fake_build):
    seen = []

    def build(agent, **kw):
        seen.append((agent, kw))
        return fake_build(agent, **kw)

    jobs = make(build=build)
    job_id = jobs.submit("count fish TALK CRASH", project="Alpha", agent="claude", attachments=[upload(jobs, "a.txt")])["id"]
    until(jobs, job_id, "failed")
    jobs.retry(job_id, agent="codex")
    until(jobs, job_id, "failed")
    wait_for(lambda: len(seen) == 2)
    agent, kw = seen[1]
    assert agent == "codex" and kw["session_id"] is None
    assert all(bit in kw["prompt"] for bit in ("count fish", "Looking **into** it", "a.txt", "Another session already worked"))


def test_nothing_is_lost_when_stopped_before_the_session_was_known(make):
    jobs = make()
    job_id = jobs.submit("MUTE first", project="Alpha", agent="claude")["id"]
    until(jobs, job_id, "running")
    jobs.cancel(job_id)
    until(jobs, job_id, "cancelled")
    jobs.get(job_id)
    jobs._jobs[job_id]["turns"][0]["text"] = jobs._jobs[job_id]["text"] = jobs._jobs[job_id]["prompt"] = "first"
    jobs.reply(job_id, "ECHO second")
    answer = finished(jobs, job_id, 2)["turns"][1]["answer"]
    assert "first\n\nECHO second" in answer and "Another session" not in answer


def test_a_message_stopped_while_it_waited_its_turn_is_still_delivered(make):
    jobs = make()
    job_id = jobs.submit("hello", project="Alpha", agent="claude")["id"]
    until(jobs, job_id, "done")
    blocker = working(jobs)
    jobs.reply(job_id, "ECHO important")
    assert jobs.get(job_id)["state"] == "queued"
    jobs.cancel(job_id)
    jobs.retry(job_id)
    jobs.cancel(blocker)
    assert "ECHO important" in finished(jobs, job_id, 3)["turns"][2]["answer"]


def test_try_again_when_it_never_got_a_project(make):
    jobs = make(lambda t, p: Route("Alpha", "claude", t, "T", 0.1, "r"))
    job_id = until(jobs, jobs.submit("hm")["id"], "needs_choice")["id"]
    jobs.cancel(job_id)
    jobs.reply(job_id, "ECHO I meant Beta")
    assert until(jobs, job_id, "needs_choice")["text"] == "hm\n\nECHO I meant Beta"


def test_only_a_stopped_or_failed_job_can_be_tried_again(make):
    jobs = make()
    job_id = until(jobs, jobs.submit("x")["id"], "done")["id"]
    with pytest.raises(JobError):
        jobs.retry(job_id)


# ---- sessions opened on the PC

def test_continuing_a_session_works_in_a_copy(make, settings):
    jobs = make()
    job = finished(jobs, jobs.continue_session(session(settings), "how far?")["id"], 1)
    assert job["turns"][0]["answer"] == "copied 完成" and job["session_id"] == "copy-of-orig-1"
    assert (job["project"], job["source"]) == ("Alpha", "Tank level")
    jobs.reply(job["id"], "and now?")
    assert finished(jobs, job["id"], 2)["turns"][1]["answer"] == "resumed 完成"


def test_the_original_is_never_resumed_even_when_the_copy_failed(make, settings, fake_build):
    seen = []

    def build(agent, **kw):
        seen.append((kw["session_id"], kw["copy_of"]))
        return fake_build(agent, **kw)

    jobs = make(build=build)
    job_id = jobs.continue_session(session(settings), "MUTE")["id"]
    until(jobs, job_id, "running")
    jobs.reply(job_id, "MUTE again", now=True)
    wait_for(lambda: len(seen) == 2)
    assert seen == [(None, "orig-1"), (None, "orig-1")]


def test_the_copy_is_told_not_to_take_over_unfinished_work(make, settings):
    jobs = make()
    answer = finished(jobs, jobs.continue_session(session(settings), "ECHO status?")["id"], 1)["turns"][0]["answer"]
    assert answer.startswith("ECHO status?") and "may still be working" in answer


def test_kimi_makes_its_copy_first_and_a_failed_copy_can_be_tried_again(make, settings, fake_build):
    launched, tries = [], []

    def build(agent, **kw):
        launched.append((agent, kw["session_id"], kw["copy_of"], "how far?" in kw["prompt"], "may still be working" in kw["prompt"]))
        return fake_build(agent, **kw)

    def copying(sid, cwd):
        tries.append((sid, cwd))
        if len(tries) == 1:
            raise OSError("no such session")
        return f"made-from-{sid}"

    jobs = make(build=build, copy_session=copying)
    job_id = jobs.continue_session(session(settings, agent="kimi"), "how far?")["id"]
    assert "no such session" in until(jobs, job_id, "failed")["error"] and launched == []
    jobs.retry(job_id)
    wait_for(lambda: launched)
    assert launched == [("kimi", "made-from-orig-1", None, True, True)]
    assert tries == [("orig-1", settings.root / "Alpha")] * 2


@pytest.mark.parametrize("change", [{"id": None}, {"path": "Z:\\gone"}, {"path": None}, {"agent": "bash"}])
def test_sessions_that_cannot_be_continued(make, settings, change):
    jobs = make()
    with pytest.raises(JobError):
        jobs.continue_session(session(settings, **change), "x")
    assert jobs.list() == []


def test_folders_go_by_their_project_name(make, settings, tmp_path):
    jobs = make()
    (settings.root / "Alpha/deep/er").mkdir(parents=True)
    named = {p: jobs._project_of(p) for p in (settings.root / "Alpha/deep/er", settings.root, tmp_path)}
    assert list(named.values()) == ["Alpha", "(all projects)", tmp_path.name]


# ---- unread, news, search, putting away

def test_news_is_told_once_when_nobody_is_looking(make):
    told = []
    jobs = make(tell=lambda job, unread: told.append((job["title"], job["state"], unread)))
    job_id = until(jobs, jobs.submit("x")["id"], "done")["id"]
    wait_for(lambda: told)
    assert told == [("T", "done", 1)] and jobs.list()[0]["unread"]
    jobs.open(job_id)
    assert not jobs.list()[0]["unread"]


def test_no_news_when_the_page_shows_the_result_itself(make):
    told = []
    jobs = make(tell=lambda *a: told.append(a))
    job_id = working(jobs, "BRIEF")
    wait_for(lambda: jobs.open(job_id)["state"] == "done")
    time.sleep(0.6)
    assert told == []


def test_news_still_comes_if_the_phone_is_locked_just_before_the_end(make):
    told = []
    jobs = make(tell=lambda *a: told.append(a))
    job_id = working(jobs, "BRIEF")
    jobs.open(job_id)
    wait_for(lambda: told)


def test_no_news_about_stopping_or_about_a_step_with_more_to_come(make):
    told = []
    jobs = make(tell=lambda job, unread: told.append(len(job["turns"])))
    stopped = working(jobs)
    jobs.cancel(stopped)
    until(jobs, stopped, "cancelled")
    job_id = working(jobs, "BRIEF")
    jobs.reply(job_id, "next")
    finished(jobs, job_id, 2)
    wait_for(lambda: told)
    time.sleep(0.3)
    assert told == [2]


def test_reading_a_result_does_not_move_the_job(make):
    jobs = make()
    first = until(jobs, jobs.submit("one")["id"], "done")["id"]
    second = until(jobs, jobs.submit("two")["id"], "done")["id"]
    jobs.open(first)
    jobs.put_away(first, True)
    assert [(j["id"], j["away"]) for j in jobs.list()] == [(second, False), (first, True)]
    jobs.reply(first, "more")
    assert not until(jobs, first, "done").get("away")


def test_search_looks_at_messages_answers_and_file_names(make):
    jobs = make()
    first = until(jobs, jobs.submit("Fish FILE", project="Beta", agent="claude")["id"], "done")["id"]
    until(jobs, jobs.submit("birds", project="Alpha", agent="claude")["id"], "done")
    for query in ("fish", "报告", "FISH beta", "  fish  "):
        assert [j["id"] for j in jobs.list(query)] == [first], query
    assert len(jobs.list("完成")) == 2 and jobs.list("fish alpha") == []


def test_old_jobs_open_and_count_as_read(make, settings):
    jobs = make()
    job_id = until(jobs, jobs.submit("x")["id"], "done")["id"]
    jobs.stop()
    path = settings.data_dir / "jobs" / job_id / "job.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    for key in ("waiting", "seen", "redirect", "away", "stopped_by"):
        old.pop(key, None)
    for key in ("said", "outcome", "retry"):
        old["turns"][0].pop(key)
    path.write_text(json.dumps(old), encoding="utf-8")
    again = make()
    assert not again.list()[0]["unread"] and again.open(job_id)["state"] == "done"
    again.reply(job_id, "more")
    assert finished(again, job_id, 2)["turns"][1]["answer"] == "resumed 完成"


# ---- commands

@pytest.mark.parametrize("agent,expected", [("claude", ["--resume", "abc", "--fork-session"]), ("codex", ["fork", "abc"])])
def test_copy_commands(settings, agent, expected):
    args = agents.build_command(agent, cwd=settings.root, outbox=settings.root, prompt="hi", copy_of="abc").args
    assert [a for a in args if a in expected] == expected
    resumed = agents.build_command(agent, cwd=settings.root, outbox=settings.root, prompt="hi", session_id="s", copy_of="abc").args
    assert "s" in resumed and not {"abc", "fork", "--fork-session"} & set(resumed)


def test_kimi_never_starts_on_the_original(settings):
    with pytest.raises(ValueError):
        agents.build_command("kimi", cwd=settings.root, outbox=settings.root, prompt="hi", copy_of="abc")


def test_a_follow_up_goes_before_other_jobs_waiting_for_the_folder(make):
    jobs = make()
    job_id = working(jobs)
    other = jobs.submit("other", project="Alpha", agent="claude")["id"]
    jobs.reply(job_id, "SLOW this first", now=True)
    wait_for(lambda: len(jobs.get(job_id)["turns"]) == 2 and jobs.get(job_id)["state"] == "running")
    assert jobs.get(other)["state"] == "queued"
    jobs.cancel(job_id)
    until(jobs, other, "done")


def test_a_copy_that_reports_the_original_id_is_never_resumed(make, settings):
    jobs = make()
    job_id = jobs.continue_session(session(settings), "SAMEID")["id"]
    assert until(jobs, job_id, "done")["session_id"] is None
    jobs.reply(job_id, "more")
    assert finished(jobs, job_id, 2)["turns"][1]["answer"] == "copied 完成"


# ---- the phone lost the answer and sends the same thing again

def test_a_job_sent_twice_starts_once(make, settings):
    jobs = make()
    given = [upload(jobs, "a.txt")]
    first = jobs.submit("x", project="Alpha", agent="claude", attachments=given, ticket="t1")["id"]
    assert jobs.submit("x", project="Alpha", agent="claude", attachments=given, ticket="t1")["id"] == first
    copy = jobs.continue_session(session(settings), "y", ticket="t2")["id"]
    assert jobs.continue_session(session(settings), "y", ticket="t2")["id"] == copy
    assert len(jobs.list()) == 2 and jobs.submit("x", ticket="t3")["id"] != first


def test_a_follow_up_sent_twice_counts_once(make):
    jobs = make()
    job_id = until(jobs, jobs.submit("x", project="Alpha", agent="claude")["id"], "done")["id"]
    for _ in range(2):
        jobs.reply(job_id, "BRIEF more", ticket="t1")
    assert jobs.get(job_id)["waiting"] == []
    until(jobs, job_id, "done")
    jobs.reply(job_id, "BRIEF more", ticket="t1")
    assert len(jobs.get(job_id)["turns"]) == 2 and jobs.get(job_id)["state"] == "done"


def test_sending_it_again_can_still_interrupt(make):
    jobs = make()
    job_id = working(jobs)
    jobs.reply(job_id, "ECHO this", ticket="t1")
    jobs.reply(job_id, "ECHO this", ticket="t1", now=True)
    done = finished(jobs, job_id, 2)
    assert done["turns"][0]["outcome"] == "redirected" and done["turns"][1]["answer"].count("ECHO this") == 1


# ---- a guess saved by an earlier version

@pytest.mark.parametrize("state", ["needs_choice", "cancelled"])
def test_an_old_guess_is_not_taken_for_a_choice(make, settings, state):
    folder = settings.data_dir / "jobs/aaaaaaaaaaaa"
    (folder / "files").mkdir(parents=True)
    old = {"id": "aaaaaaaaaaaa", "text": "tidy", "title": "Tidy", "state": state, "project": "Alpha", "agent": "codex", "prompt": "Tidy.",
           "reason": "Alpha or Beta", "created": 1.0, "updated": 1.0, "error": None, "session_id": None, "pid": None, "pid_started": None,
           "cancel": False, "turns": [], "attachments": []}
    (folder / "job.json").write_text(json.dumps(old), encoding="utf-8")
    jobs = make(route=lambda t, p: Route("Beta", "claude", t, "T", 0.9, "r"))
    if state == "needs_choice":
        assert jobs.get("aaaaaaaaaaaa")["project"] == "Alpha"  # still what the form suggests
        jobs.cancel("aaaaaaaaaaaa")
    jobs.retry("aaaaaaaaaaaa")
    done = until(jobs, "aaaaaaaaaaaa", "done")
    assert (done["project"], done["agent"]) == ("Beta", "claude")
