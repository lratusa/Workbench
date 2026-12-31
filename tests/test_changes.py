"""What an agent changed, worked out without touching the person's own git repository."""
import subprocess
import time

import pytest

from workbench.changes import CantTrack, Tracker


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                          capture_output=True).stdout.decode("utf-8")


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q")
    git(folder, "config", "core.autocrlf", "false")
    (folder / "a.py").write_bytes(b"one\ntwo\nthree\n")
    (folder / "old.py").write_bytes(b"to be removed\n")
    (folder / ".gitignore").write_bytes(b"ignored/\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "first")
    return folder


@pytest.fixture
def plain(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "a.py").write_bytes(b"one\ntwo\nthree\n")
    return folder


def by_path(changes):
    return {c["path"]: c for c in changes}


@pytest.mark.parametrize("kind", ["repo", "plain"])
def test_only_what_changed_in_between_is_reported(kind, request, tmp_path):
    folder = request.getfixturevalue(kind)
    (folder / "mine.txt").write_bytes(b"I was here before\n")  # the person's own unfinished work
    (folder / "a.py").write_bytes(b"one\nTWO by me\nthree\n")
    tracker = Tracker(tmp_path / "store", folder)
    before = tracker.take()
    (folder / "a.py").write_bytes(b"one\nTWO by me\nthree\nfour\n")
    (folder / "新文件.txt").write_bytes("你好\n".encode())
    changes = by_path(tracker.compare(before, tracker.take()))
    assert set(changes) == {"a.py", "新文件.txt"}
    assert (changes["a.py"]["status"], changes["a.py"]["added"], changes["a.py"]["removed"]) == ("changed", 1, 0)
    assert "+four" in changes["a.py"]["patch"] and "-two" not in changes["a.py"]["patch"]
    assert changes["新文件.txt"]["status"] == "new" and "+你好" in changes["新文件.txt"]["patch"]


def test_the_persons_repository_is_left_exactly_as_it_was(repo, tmp_path):
    (repo / "a.py").write_bytes(b"changed\n")
    (repo / "extra.txt").write_bytes(b"x\n")
    files = lambda: {p.relative_to(repo).as_posix(): p.read_bytes() for p in (repo / ".git").rglob("*") if p.is_file()}
    was = files()
    tracker = Tracker(tmp_path / "store", repo)
    tracker.compare(tracker.take(), tracker.take())
    assert files() == was


def test_removed_renamed_and_binary_files(repo, tmp_path):
    (repo / "long.txt").write_bytes(b"".join(b"line %d\n" % i for i in range(50)))
    tracker = Tracker(tmp_path / "store", repo)
    before = tracker.take()
    (repo / "old.py").unlink()
    (repo / "long.txt").rename(repo / "moved name.txt")
    (repo / "pic.bin").write_bytes(bytes(range(256)))
    changes = by_path(tracker.compare(before, tracker.take()))
    assert changes["old.py"]["status"] == "removed"
    assert (changes["moved name.txt"]["status"], changes["moved name.txt"]["was"]) == ("renamed", "long.txt")
    assert changes["pic.bin"]["binary"] and changes["pic.bin"]["added"] == 0
    assert "long.txt" not in changes


def test_ignored_files_secrets_and_dependencies_are_left_out(repo, tmp_path):
    tracker = Tracker(tmp_path / "store", repo)
    before = tracker.take()
    for name in ("ignored/x.txt", ".env", "sub/.env.local", "node_modules/lib/i.js", ".venv/x.py", "key.pem", ".agent-security/.state/turn-session_abc.json"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(b"secret\n")
    (repo / "ok.txt").write_bytes(b"fine\n")
    assert set(by_path(tracker.compare(before, tracker.take()))) == {"ok.txt"}


def test_line_endings_alone_are_no_change(tmp_path):
    folder = tmp_path / "crlf"
    folder.mkdir()
    git(folder, "init", "-q")
    git(folder, "config", "core.autocrlf", "true")
    (folder / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "first")
    tracker = Tracker(tmp_path / "store", folder)
    before = tracker.take()
    (folder / "a.txt").write_bytes(b"one\r\nTWO\r\nthree\r\n")
    change, = tracker.compare(before, tracker.take())
    assert (change["added"], change["removed"]) == (1, 1)


def test_a_subfolder_of_a_repository_sees_the_whole_repository(repo, tmp_path):
    (repo / "sub").mkdir()
    tracker = Tracker(tmp_path / "store", repo / "sub")
    before = tracker.take()
    (repo / "a.py").write_bytes(b"changed from below\n")
    (repo / "sub" / "b.py").write_bytes(b"new\n")
    assert set(by_path(tracker.compare(before, tracker.take()))) == {"a.py", "sub/b.py"}


def test_a_repository_without_commits(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    git(folder, "init", "-q")
    tracker = Tracker(tmp_path / "store", folder)
    before = tracker.take()
    (folder / "a.py").write_bytes(b"x\n")
    assert set(by_path(tracker.compare(before, tracker.take()))) == {"a.py"}


@pytest.mark.parametrize("limit", [{"max_file": 100}, {"max_total": 100}, {"max_files": 2}])
def test_files_past_the_limits_are_listed_without_their_lines(limit, plain, tmp_path):
    # The tracker admits the smallest files first. Reserve the two content
    # slots for a.py and same.bin even when Windows gives all files one mtime.
    # Both files under test must be metadata-only, independent of Git's -M.
    (plain / "same.bin").write_bytes(b"x" * 900)
    for name in ("touched.bin", "gone.bin"):
        (plain / name).write_bytes(b"x" * 1000)
    tracker = Tracker(tmp_path / "store", plain, **limit)
    before = tracker.take()
    (plain / "touched.bin").write_bytes(b"y" * 1500)
    (plain / "gone.bin").unlink()
    (plain / "made.bin").write_bytes(b"z" * 1200)
    (plain / "a.py").write_bytes(b"one\n")
    changes = by_path(tracker.compare(before, tracker.take()))
    assert {p: c["status"] for p, c in changes.items()} == {
        "a.py": "changed", "touched.bin": "changed", "gone.bin": "removed", "made.bin": "new"}
    assert changes["touched.bin"]["patch"] == "" and changes["touched.bin"]["cut"]
    assert changes["gone.bin"]["patch"] == "" and changes["gone.bin"]["cut"]
    assert "-two" in changes["a.py"]["patch"]
    assert tracker.compare(tracker.take(), tracker.take()) == []


def test_a_folder_that_takes_too_long_says_so(plain, tmp_path):
    with pytest.raises(CantTrack, match="too long"):
        Tracker(tmp_path / "store", plain, patience=0).take()


def test_a_long_patch_is_cut_and_says_so(plain, tmp_path):
    tracker = Tracker(tmp_path / "store", plain, max_patch=500)
    before = tracker.take()
    (plain / "big.txt").write_bytes(b"0123456789\n" * 200)
    change, = tracker.compare(before, tracker.take())
    assert change["cut"] and len(change["patch"]) <= 500 and change["added"] == 200


def test_the_time_limit_holds_even_when_git_has_helpers_of_its_own(plain, tmp_path):
    tracker = Tracker(tmp_path / "store", plain)
    tracker._deadline = time.monotonic() + 1
    began = time.monotonic()
    with pytest.raises(CantTrack, match="too long"):
        tracker._run(["-c", "alias.nap=!sleep 12", "nap"])  # git starts a shell, which starts sleep
    assert time.monotonic() - began < 6


def test_a_message_that_git_does_not_read_cannot_break_the_time_limit(plain, tmp_path):
    tracker = Tracker(tmp_path / "store", plain)
    (tmp_path / "store").mkdir()
    tracker._deadline = time.monotonic() + 1
    began = time.monotonic()
    with pytest.raises(CantTrack, match="too long"):
        tracker._run(["-c", "alias.nap=!sleep 12", "nap"], given=b"x" * 5_000_000)
    assert time.monotonic() - began < 6


def test_secrets_the_repository_tracks_are_listed_without_their_lines(repo, tmp_path):
    (repo / "prod.env.py").write_bytes(b"x = 1\n")
    (repo / ".env").write_bytes(b"PASSWORD=old\n")
    private = repo / ".agent-security/.state/turn-session_xyz.json"
    private.parent.mkdir(parents=True)
    private.write_bytes(b"old state")
    git(repo, "add", "-f", ".env", ".agent-security/.state/turn-session_xyz.json")
    git(repo, "commit", "-qm", "oops")
    tracker = Tracker(tmp_path / "store", repo)
    before = tracker.take()
    (repo / ".env").write_bytes(b"PASSWORD=hunter2\n")
    private.write_bytes(b"new state")
    (repo / "prod.env.py").write_bytes(b"x = 2\n")
    changes = by_path(tracker.compare(before, tracker.take()))
    assert changes[".agent-security/.state/turn-session_xyz.json"]["patch"] == ""
    assert changes[".env"]["secret"] and changes[".env"]["patch"] == ""
    assert "+x = 2" in changes["prod.env.py"]["patch"] and not changes["prod.env.py"]["secret"]
