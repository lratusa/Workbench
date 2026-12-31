import json
import os

from teach_me.sources.discover import Discoverer


def write(path, recs, age=0, now=1_800_000_000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    os.utime(path, (now - age, now - age))


def claude(home, sid, cwd, **kw):
    write(home / f".claude/projects/slug-{sid}/{sid}.jsonl", [{"type": "mode"}, {"type": "user", "cwd": cwd, "sessionId": sid}], **kw)


def codex(home, sid, cwd, **kw):
    write(home / f".codex/sessions/2026/12/22/rollout-2026-12-22T18-40-56-{sid}.jsonl",
          [{"type": "session_meta", "payload": {"id": sid, "cwd": cwd}}], **kw)


def ids(home, repo, since=0, exclude="Z:/none"):
    return [(s.source, s.session_id) for s in Discoverer(home, exclude).find(repo, since)]


def test_finds_claude_and_codex_newest_first(tmp_path):
    claude(tmp_path, "c1", "D:\\w\\repo", age=50)
    codex(tmp_path, "x1", "D:\\w\\repo", age=10)
    assert ids(tmp_path, "D:/w/repo") == [("codex", "x1"), ("claude", "c1")]


def test_windows_case_and_slashes_match(tmp_path):
    claude(tmp_path, "c1", "d:\\W\\Repo\\")
    assert ids(tmp_path, "D:/w/repo") == [("claude", "c1")]


def test_subfolder_matches_sibling_does_not(tmp_path):
    claude(tmp_path, "c1", "D:\\w\\repo\\src")
    claude(tmp_path, "c2", "D:\\w\\repo2")
    assert ids(tmp_path, "D:/w/repo") == [("claude", "c1")]


def test_tutor_sessions_excluded(tmp_path):
    claude(tmp_path, "c1", "D:\\w\\repo\\data\\repos\\x\\home")
    assert ids(tmp_path, "D:/w/repo", exclude="D:/w/repo/data") == []


def test_older_than_since_excluded(tmp_path):
    claude(tmp_path, "c1", "D:\\w\\repo", age=100)
    assert ids(tmp_path, "D:/w/repo", since=1_800_000_000 - 50) == []


def test_cwd_appearing_later_is_picked_up(tmp_path):
    d = Discoverer(tmp_path, "Z:/none")
    f = tmp_path / ".claude/projects/s/c1.jsonl"
    write(f, [{"type": "mode"}])
    assert d.find("D:/w/repo", 0) == []
    write(f, [{"type": "mode"}, {"type": "user", "cwd": "D:/w/repo"}])
    assert len(d.find("D:/w/repo", 0)) == 1


def test_no_agents_installed(tmp_path):
    assert ids(tmp_path, "D:/w/repo") == []


def test_repeat_search_does_not_resolve_every_session(tmp_path, monkeypatch):
    from test_files import count_resolves
    for i in range(50):
        claude(tmp_path, f"c{i}", "D:\\w\\repo")
    d = Discoverer(tmp_path, "Z:/none")
    d.find("D:/w/repo", 0)
    n = count_resolves(monkeypatch)
    assert len(d.find("D:/w/repo", 0)) == 50 and len(n) < 5
