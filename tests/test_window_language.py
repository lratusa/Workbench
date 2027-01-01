"""Language changes only redraw Workbench labels, never the agent or a delivery."""
import io

import pytest

from workbench import console


def snapshot():
    return dict(project="学习", agent="codex", status="running", key="job-123456789abc",
                version="test", turn=1, waiting=1, can_send=True, can_steer=True,
                items=[{"id": "u", "kind": "chat", "who": "user", "text": "提交 / Send"},
                       {"id": "a", "kind": "chat", "who": "assistant", "text": "已完成 / Done"},
                       {"id": "cmd", "kind": "command", "text": "echo Hello"},
                       {"id": "out", "kind": "output", "text": "output / 你好"}])


def test_terminal_localizes_labels_without_touching_output(tmp_path):
    lang = console.WindowLanguage(tmp_path)
    raw = "\n".join(console.lines(snapshot(), {}, lang))
    assert "Turn 1" in raw and "Command" in raw and "提交 / Send" in raw
    lang.select("zh-CN")
    restored = console.WindowLanguage(tmp_path)
    raw = "\n".join(console.lines(snapshot(), {}, restored))
    assert "第 1 轮" in raw and "命令" in raw and "已完成 / Done" in raw
    assert "output / 你好" in raw
    assert not list(tmp_path.glob("*.pending"))


def test_first_window_creates_its_preferences_directory(tmp_path):
    location = tmp_path / "windows"
    console.WindowLanguage(location).select("zh-CN")
    assert console.WindowLanguage(location).tag == "zh-CN"
    assert [item.name for item in location.iterdir()] == ["workbench-ui.language"]


def test_console_language_is_local_not_a_message(tmp_path, monkeypatch):
    requests = []

    def request(*args, **kwargs):
        requests.append(args)
        return snapshot()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(console, "request", request)
    monkeypatch.setattr(console.sys, "stdin", io.StringIO(":lang EN\n:lang zh-CN\n:lang xx\n:lang\n:lang=en\n:language en\n:exit\n"))
    console.run("123456789abc", 1234, "test")
    assert all(len(args) == 3 for args in requests)
    assert console.WindowLanguage(tmp_path).tag == "zh-CN"
    assert not list(tmp_path.glob("*.pending"))


def test_pasted_text_is_a_message_even_when_it_looks_like_a_command(tmp_path, monkeypatch):
    sent = []

    def request(port, job_id, token, body=None, receipt=False):
        if body:
            sent.append(body["text"])
            return {"status": "accepted"}
        return snapshot()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(console, "request", request)
    monkeypatch.setattr(console.sys, "stdin", io.StringIO(
        ":paste \n:lang zh\nsecond line\n:send \n:paste\n\n\n:send\n:paste\ndropped\n:cancel \n"
        ":paste\n:lang zh\n:send\n:paste\n:exit\n:send\n:paste\n:forget\n:send\nafter\n:exit\n"))
    console.run("123456789abc", 1234, "test")
    assert sent == [":lang zh\nsecond line", ":lang zh", ":exit", ":forget", "after"]
    assert console.WindowLanguage(tmp_path).tag == "en"


def test_hidden_pc_window_switch_preserves_draft_and_offline_state(tmp_path):
    tk = pytest.importorskip("tkinter")
    from workbench import desktop
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("No window system")
    root.withdraw()
    try:
        app = desktop.Display(root, "123456789abc", tmp_path / "fixture.pending")
        app.events.put(("offline", None))
        app.poll()
        app.language_button.invoke()
        assert "重连" in app.status["text"] and not app.online
        app.language_button.invoke()
        app.paint(snapshot())
        app.expand()
        app.entry.insert("1.0", "未发送")
        assert app.now["text"] == "Send now" and "Turn 1" in app.round["text"]
        assert "output / 你好" in app.log.get("1.0", "end")
        app.language_button.invoke()
        assert app.now["text"] == "立即插话" and "第 1 轮" in app.round["text"]
        assert "已完成 / Done" in app.log.get("1.0", "end")
        assert app.entry.get("1.0", "end-1c") == "未发送"
        app.events.put(("offline", None))
        app.poll()
        assert "重连" in app.status["text"] and not app.online
        assert "排队" not in app.round["text"]
        app.language_button.invoke()
        assert "queued" not in app.round["text"]
        assert "Reconnecting" in app.status["text"] and "Running" not in app.status["text"]
        assert app.entry.get("1.0", "end-1c") == "未发送"
        assert app.submit["state"] == "disabled" and not app.online
        assert app.outgoing.empty() and not app.pending.exists()
        app.paint(snapshot())
        assert "Running" in app.status["text"] and app.online
        assert "1 queued" in app.round["text"]
        assert "output / 你好" in app.log.get("1.0", "end")
    finally:
        root.destroy()
