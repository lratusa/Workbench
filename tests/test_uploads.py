import asyncio
import os
import time

import pytest

from workbench.jobs import JobError
from workbench.uploads import TooBig, Uploads, safe_name


@pytest.mark.parametrize("given,kept", [
    ("照片 1.jpg", "照片 1.jpg"), ("../../evil.txt", "evil.txt"), ("C:\\Windows\\x.dll", "x.dll"), ("a:b?.txt", "a_b_.txt"),
    ("CON", "_CON"), ("nul.txt", "_nul.txt"), ("..", "file"), ("", "file"), ("name. ", "name"), ("a\x00b\n.txt", "a_b_.txt")])
def test_names_are_safe_on_windows(given, kept):
    assert safe_name(given) == kept


def test_very_long_names_keep_their_ending():
    name = safe_name("长" * 400 + ".pdf")
    assert name.endswith(".pdf") and len(name) <= 120


async def chunks(*parts):
    for part in parts:
        yield part


def save(uploads, name, *parts):
    return asyncio.run(uploads.save(name, chunks(*parts)))


@pytest.fixture
def uploads(tmp_path):
    return Uploads(tmp_path, max_bytes=100)


def test_upload_then_take(uploads, tmp_path):
    up = save(uploads, "a.txt", b"hel", b"lo")
    assert (up["name"], up["size"]) == ("a.txt", 5)
    assert uploads.take([up["id"]], tmp_path / "in") == [{"name": "a.txt", "size": 5}]
    assert (tmp_path / "in" / "a.txt").read_bytes() == b"hello"


def test_iphone_photos_with_the_same_name_do_not_overwrite_each_other(uploads, tmp_path):
    first, second = save(uploads, "image.jpg", b"1"), save(uploads, "image.jpg", b"2")
    uploads.take([first["id"]], tmp_path / "in")
    assert uploads.take([second["id"]], tmp_path / "in")[0]["name"] == "image-2.jpg"
    assert (tmp_path / "in" / "image.jpg").read_bytes() == b"1"


def test_too_big_is_refused_and_leaves_nothing_behind(uploads, tmp_path):
    with pytest.raises(TooBig):
        save(uploads, "big", b"x" * 60, b"x" * 60)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_broken_connection_leaves_nothing_behind(uploads, tmp_path):
    async def dies():
        yield b"half"
        raise ConnectionError
    with pytest.raises(ConnectionError):
        asyncio.run(uploads.save("a", dies()))
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize("bad", ["nope", "../jobs", "", "a" * 24])
def test_unknown_uploads_are_refused_before_anything_moves(uploads, tmp_path, bad):
    good = save(uploads, "a.txt", b"1")
    with pytest.raises(JobError):
        uploads.take([good["id"], bad], tmp_path / "in")
    assert uploads.take([good["id"]], tmp_path / "in")


def test_same_upload_listed_twice_is_taken_once(uploads, tmp_path):
    up = save(uploads, "a.txt", b"1")
    assert len(uploads.take([up["id"], up["id"]], tmp_path / "in")) == 1


def test_too_many_at_once(uploads, tmp_path):
    with pytest.raises(JobError):
        uploads.take([str(i) for i in range(21)], tmp_path / "in")


def test_uploads_never_sent_are_cleared_after_a_day(uploads, tmp_path):
    old, new = save(uploads, "old", b"1"), save(uploads, "new", b"1")
    os.utime(tmp_path / "uploads" / old["id"], (time.time() - 2 * 86400,) * 2)
    uploads.clean()
    assert [p.name for p in (tmp_path / "uploads").iterdir()] == [new["id"]]
