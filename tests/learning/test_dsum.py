import json
import shutil
import sys
from pathlib import Path

import pytest

from teach_me.dsum import DsumError, add_card



@pytest.fixture
def stub(tmp_path):
    f = tmp_path / "stub.py"
    f.write_text("import sys, json, pathlib\npathlib.Path(__file__).with_name('argv.json').write_text(json.dumps(sys.argv[1:]))\n"
                 "if 'BOOM' in sys.argv[2]: sys.exit('坏了')\nsys.stdout.buffer.write('已加入回考队列：1\\n'.encode())\n", encoding="utf-8")
    return [sys.executable, "-X", "utf8", str(f)], tmp_path / "argv.json"


def test_arguments(stub):
    cmd, argv = stub
    assert add_card(cmd, "repo", "-a || b？\n第二行", "x || y") == "已加入回考队列：1"
    assert json.loads(argv.read_text()) == ["cards", "--add-self=-a ｜｜ b？\n第二行||x || y", "--project=repo"]


def test_question_ending_in_a_bar(stub):
    add_card(stub[0], "r", "a |", "b")
    assert json.loads(stub[1].read_text())[1] == "--add-self=a ｜||b"


def test_failures_say_why(stub):
    with pytest.raises(DsumError, match="坏了"):
        add_card(stub[0], "r", "BOOM", "a")
    with pytest.raises(DsumError):
        add_card(["no-such-program"], "r", "q", "a")
