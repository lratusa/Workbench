from teach_me.sources.tail import Tail


def recs(t):
    return [r for _, r in t.read()]


def test_half_line_waits(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_bytes(b'{"a":1}\n{"b":')
    t = Tail(f)
    assert recs(t) == [{"a": 1}]
    with f.open("ab") as h:
        h.write(b"2}\n")
    assert recs(t) == [{"b": 2}]
    assert t.read() == []


def test_split_inside_a_chinese_character(tmp_path):
    line = '{"a":"中文"}\n'.encode()
    f = tmp_path / "a.jsonl"
    f.write_bytes(line[:7])
    t = Tail(f)
    assert t.read() == []
    with f.open("ab") as h:
        h.write(line[7:])
    assert recs(t) == [{"a": "中文"}]


def test_offsets_point_at_the_line(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_bytes(b'{"a":1}\n{"b":2}\n')
    assert [o for o, _ in Tail(f).read()] == [0, 8]


def test_start_mid_line_skips_to_next_line(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_bytes(b'{"a":1}\n{"b":2}\n')
    assert recs(Tail(f, start=3)) == [{"b": 2}]
    assert recs(Tail(f, start=8)) == [{"b": 2}]


def test_truncated_file_restarts(tmp_path):
    f = tmp_path / "a.jsonl"
    f.write_bytes(b'{"a":1}\n{"b":2}\n')
    t = Tail(f)
    t.read()
    f.write_bytes(b'{"c":3}\n')
    assert recs(t) == [{"c": 3}]


def test_garbage_line_and_missing_file(tmp_path):
    f = tmp_path / "a.jsonl"
    assert Tail(f).read() == []
    f.write_bytes(b'not json\n[1]\n{"b":2}\n')
    assert recs(Tail(f)) == [{"b": 2}]
