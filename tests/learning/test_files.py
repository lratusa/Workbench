import hashlib
import subprocess

import pytest

from teach_me.sources.files import FileWatcher


def git(repo, *a):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


@pytest.fixture(params=["git", "plain"])
def repo(request, tmp_path):
    (tmp_path / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/m.js").write_text("1")
    (tmp_path / ".gitignore").write_text("node_modules/\n")
    if request.param == "git":
        git(tmp_path, "init", "-q")
        git(tmp_path, "add", "a.py", ".gitignore")
        git(tmp_path, "commit", "-qm", "x")
    return tmp_path


def names(evs):
    return sorted((e.tool, e.files[0].replace("\\", "/").rsplit("/", 1)[-1]) for e in evs)


def test_first_scan_is_a_baseline_then_edit_gives_diff(repo):
    w = FileWatcher(repo)
    assert w.scan() == [] and w.scan() == []
    (repo / "a.py").write_text("one\n二二\n", encoding="utf-8")
    [e] = w.scan()
    assert (e.kind, e.source) == ("file_change", "git")
    assert "-two" in e.diff and "+二二" in e.diff and " one" in e.diff
    assert w.scan() == []


def test_new_and_deleted_files(repo):
    w = FileWatcher(repo)
    w.scan()
    (repo / "b.py").write_text("hi\n")
    assert names(w.scan()) == [("新建", "b.py")]
    (repo / "b.py").unlink()
    (repo / "a.py").unlink()
    assert names(w.scan()) == [("删除", "a.py"), ("删除", "b.py")]


def test_ignored_and_sensitive_files_never_reported(repo):
    w = FileWatcher(repo)
    w.scan()
    (repo / "node_modules/m.js").write_text("222")
    (repo / ".env").write_text("K=v")
    assert w.scan() == []


def test_excluded_dir_skipped(repo):
    w = FileWatcher(repo, exclude=repo / "store")
    w.scan()
    (repo / "store").mkdir()
    (repo / "store/x.txt").write_text("x")
    assert w.scan() == []


def test_binary_and_big_files_have_no_diff(repo):
    w = FileWatcher(repo)
    w.scan()
    (repo / "x.bin").write_bytes(b"\0\1\2")
    (repo / "big.txt").write_text("x" * 300_000)
    assert [e.diff for e in w.scan()] == [None, None]


def test_touch_without_change_is_silent(repo):
    w = FileWatcher(repo)
    w.scan()
    (repo / "a.py").write_bytes((repo / "a.py").read_bytes())
    assert w.scan() == []


def test_git_index_untouched(tmp_path):
    (tmp_path / "a.py").write_text("x")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "a.py")
    idx = tmp_path / ".git/index"
    state = lambda: (idx.stat().st_mtime_ns, hashlib.sha1(idx.read_bytes()).hexdigest(), sorted(p.name for p in (tmp_path / ".git").iterdir()))
    before, w = state(), FileWatcher(tmp_path)
    for i in range(10):
        (tmp_path / "a.py").write_text("x" * i)
        w.scan()
    assert state() == before


def test_change_before_content_is_loaded_is_still_reported(repo):
    w = FileWatcher(repo, warm_budget_s=0)
    w.scan()
    (repo / "a.py").write_text("changed\n")
    [e] = w.scan()
    assert (e.tool, e.diff) == ("修改", None)
    (repo / "a.py").write_text("changed again\n")
    [e] = w.scan()
    assert "+changed again" in e.diff


def test_change_racing_with_content_loading_is_not_lost(repo):
    w = FileWatcher(repo, warm_budget_s=0)
    w.scan()
    (repo / "a.py").write_text("changed\n")
    w.warm(5)
    assert names(w.scan()) == [("修改", "a.py")]


def test_newest_files_are_loaded_first(repo):
    import os
    for i in range(3):
        (repo / f"f{i}.py").write_text("x")
        os.utime(repo / f"f{i}.py", (1000 + i, 1000 + i))
    w = FileWatcher(repo, warm_budget_s=0)
    w.scan()
    order = [r for r in reversed(w._cold) if r.startswith("f")]
    assert order == ["f2.py", "f1.py", "f0.py"]


def count_resolves(monkeypatch):
    from pathlib import Path
    real, n = Path.resolve, []
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: n.append(1) or real(self, *a, **k))
    return n


def test_scan_does_not_resolve_every_file(repo, monkeypatch):
    for i in range(50):
        (repo / f"f{i}.py").write_text("x")
    w = FileWatcher(repo, exclude=repo / "store")
    w.scan()
    n = count_resolves(monkeypatch)
    w.scan()
    assert len(n) < 5


def test_failed_listing_reports_nothing(tmp_path, monkeypatch):
    from teach_me.sources import files
    (tmp_path / "a.py").write_text("x")
    (tmp_path / ".gitignore").write_text("junk/\n")
    (tmp_path / "junk").mkdir()
    (tmp_path / "junk/z.txt").write_text("z")
    git(tmp_path, "init", "-q")
    w = FileWatcher(tmp_path)
    w.scan()
    real = subprocess.run

    def broken(*a, **k):
        raise subprocess.TimeoutExpired("git", 30)
    monkeypatch.setattr(files.subprocess, "run", broken)
    assert w.scan() == []
    monkeypatch.setattr(files.subprocess, "run", real)
    assert w.scan() == []
    (tmp_path / "a.py").write_text("y")
    assert names(w.scan()) == [("修改", "a.py")]


def test_more_files_than_one_pass_checks(repo, monkeypatch):
    from teach_me.sources import files
    monkeypatch.setattr(files, "HOT", 5)
    monkeypatch.setattr(files, "SLICE", 5)
    for i in range(40):
        (repo / f"m{i:02}.py").write_text("x")
    w = FileWatcher(repo)
    w.scan()
    (repo / "new.py").write_text("x")
    assert names(w.scan()) == [("新建", "new.py")]
    (repo / "m07.py").write_text("changed")
    (repo / "m31.py").unlink()
    seen = [n for _ in range(12) for n in names(w.scan())]
    assert sorted(seen) == [("修改", "m07.py"), ("删除", "m31.py")]
