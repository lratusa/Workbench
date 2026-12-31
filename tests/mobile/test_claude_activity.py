"""Run a changing Claude-style screen in a private, hidden stand-in process."""
import os
import subprocess
import sys
import time

import pytest

import native_bridge
from test_project_access import phone, SID, ticket
from workbench import terminal_pad as pad


DISPLAY = r"""
import ctypes as c, os, sys, time
from ctypes import wintypes as w
from pathlib import Path
d = Path(sys.argv[1])
k = c.WinDLL("kernel32")
k.GetStdHandle.restype = w.HANDLE
inp, out = w.HANDLE(k.GetStdHandle(-10)), w.HANDLE(k.GetStdHandle(-11))
assert k.SetConsoleMode(inp, 0x208)
received, version = "", -1
def move(x, y):
    assert k.SetConsoleCursorPosition(out, x | y << 16)
def redraw(index):
    grid = [
        "Running a check", "  sample.log (" + str(index + 10) + "s)", "  (ctrl+b to run in background)",
        "", ("✳" if index % 2 else "✻") + " Seasoning… (4m " + str(index) + "s · ↓ 3." + str(index) + "k tokens)",
        "◎ /goal active (15h)", "─"*52, "❯ " + received, "─"*52,
        "  auto mode on · 3 background tasks · esc to interrupt",
    ]
    if index == 2: grid[0] = "A different command"
    if index == 3: grid[7] = "❯ other input"
    if index == 4: grid[7] = "❯ 1. Allow once"
    if index == 5: grid[9] = "  Enter to confirm · Esc to cancel"
    if index == 6: grid[1] = "  changed.log (16s)"
    if index == 7: grid[4] = "✻ Approve changes? (4m 7s · ↓ 3.7k tokens)"
    if len(sys.argv) > 2:
        grid = ["• Working (2m 8s · esc to interrupt)", "• Queued follow-up inputs",
                "  ? 1 question", "     shift+← to answer", "", "› Ask Codex to do anything",
                "   ← for agents · ? for shortcuts"]
        if index >= 2:
            choice = ["› A", "  B"] if index == 2 else ["  A", "› B"]
            grid = ["Question 1/1 (1 unanswered)", "Which version?", *choice, "", "enter to submit answer"]
        label = "← | ? for shortcuts   " if index < 2 else ""
        grid.append(label + "Persistent (1h 24m " + str(index+16) + "s) | ⚠ 2 warnings · f2 to view")
        grid += [""]*(10-len(grid))
    for y, row in enumerate(grid):
        move(0,y)
        n = w.DWORD()
        s = row.ljust(78)
        assert k.WriteConsoleW(out,s,len(s),c.byref(n),None)
    if len(sys.argv) > 2: move(2, 5)
    else: move(1 if index == 8 else 2+len(received),7)
    (d / ("drawn-" + str(index) + "-" + str(len(received)))).touch()
until = time.monotonic() + 75
while time.monotonic() < until:
    if (d/str(version+1)).exists():
        version += 1
        redraw(version)
    if k.WaitForSingleObject(inp,20) != 0: continue
    raw = (c.c_ubyte*20)()
    amount = w.DWORD()
    if k.ReadConsoleInputW(inp,raw,1,c.byref(amount)) and amount.value and raw[0] == 1 and raw[4]:
        ch = chr(int.from_bytes(bytes(raw[14:16]),"little"))
        received += ch
        if ch == "\r":
            (d/"input.log").write_bytes(received.encode("utf8"))
            break
        redraw(version)
"""


@pytest.mark.skipif(os.name != "nt" or os.environ.get("WORKBENCH_TEST_CONSOLE") != "1",
                    reason="requires isolated Windows console")
@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_active_cli_accepts_time_changes_but_rejects_new_inputs(phone, monkeypatch, tmp_path, agent):
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    child = subprocess.Popen([sys._base_executable, "-I", "-X", "utf8", "-c", DISPLAY, str(tmp_path)] +
                             (["codex"] if agent == "codex" else []),
                             creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=si)
    try:
        peer = dict(agent=agent, child=child.pid, child_born=native_bridge._identity(child.pid)[0],
                    owners=[], cwd=phone.records[0]["cwd"])
        phone.records[0]["pid"] = child.pid
        phone.src._cached = None
        monkeypatch.setattr(pad, "desktop_peer", lambda r, root: peer if r.get("pid") == child.pid else None)
        url = "/api/pc/" + SID
        if agent == "codex":
            from test_native import use
            registry = use(phone.desk)
            reg = registry.add("codex", "Other", phone.desk.settings.root, "d")
            reg.update(child=child.pid, child_born=peer["child_born"], owners=[])
            registry.states[reg["id"]] = "busy"
            url = "/api/pc/native-" + reg["id"]

        def draw(index, chars=0):
            (tmp_path/str(index)).touch()
            end = time.monotonic() + 5
            ready = tmp_path/f"drawn-{index}-{chars}"
            while not ready.exists() and time.monotonic() < end and child.poll() is None:
                time.sleep(.02)
            assert ready.exists(), (index, chars, child.poll())

        def screen():
            response = phone.get(url + "/screen")
            assert response.status_code == 200
            data = response.json()
            assert "signature" not in data and "editor" not in data and not data["pending"]
            return data

        def send(frame, key, text="", stamp=None):
            return phone.post(url + "/key", json=dict(version=frame["version"], frame=frame["frame"],
                                                       key=key, text=text, ticket=stamp or ticket()))

        draw(0)
        first = screen()
        draw(1)
        if agent == "codex":
            assert first["question"] and not first["answering"]
            opened = send(first, "shift_left")
            assert opened.status_code == 200, opened.text
            draw(1, 6)
            draw(2, 6)
            question = screen()
            assert question["answering"] and not question["question"]
            draw(3, 6)
            assert send(question, "enter").status_code == 409
            updated = screen()
            draw(4, 6)
            submitted = send(updated, "enter")
            assert submitted.status_code == 200, (submitted.text, updated["rows"][:10])
            assert child.wait(4) == 0
            assert (tmp_path/"input.log").read_bytes() == b"\x1b[1;2D\r"
            return
        stamp = ticket()
        typed = send(first, "type", "ok", stamp)
        assert typed.status_code == 200, typed.text
        assert typed.json()["status"] == "typed"
        assert send(first, "type", "ok", stamp).status_code == 200
        draw(1, 2)
        assert any(row.strip() == "❯ ok" for row in screen()["rows"])
        for index in range(2, 10):
            previous = screen()
            draw(index, 2)
            assert send(previous, "enter").status_code == 409, index
        strict = screen()
        draw(10, 2)
        assert send(strict, "down").status_code == 409
        before = screen()
        draw(11, 2)
        submitted = send(before, "enter")
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["status"] == "pressed"
        assert child.wait(4) == 0
        assert (tmp_path/"input.log").read_bytes() == b"ok\r"
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(5)


def _frame(rows, agent, cursor=1, selected=None, tint=None, x=2):
    """Synthetic UTF-16 cells. Never attach to any process."""
    from workbench import win_screen

    class Console:
        def GetConsoleScreenBufferInfo(self, out, info):
            s = info._obj
            s.rect.right, s.rect.bottom = 99, len(rows)-1
            s.cursor.x, s.cursor.y = x, cursor
            return True

        def ReadConsoleOutputW(self, out, chars, *args):
            for i, row in enumerate(rows):
                for j, ch in enumerate(row):
                    chars[i*100+j].u = ord(ch)
                    chars[i*100+j].attr = 0x70 if selected == i else 15 if tint == i else 7
            return True
    return win_screen.snapshot(Console(), None, None, 0x208, agent)


def _accepts(before, after, key="enter"):
    return pad.win_screen._matches(after, dict(key=key, signature=before["signature"],
                                               editor=before.get("editor"), menu=before.get("menu"),
                                               queued=before.get("queued")))


def test_visible_non_ascii_spaces_allowed_and_unsafe_controls_rejected():
    word = "中文\u3000with\u00a0spaces"
    assert pad._valid("type", word)
    assert len(pad.win_screen.records(dict(key="type", text=word))) == 2 * len(word)
    for control in ["\n", "\x1b", "\u202e", "\u2028", "\u200b"]:
        assert not pad._valid("type", control)
        with pytest.raises(ValueError):
            pad.win_screen.records(dict(key="type", text=control))


def test_question_confirmation_plural_and_wrapped_warning():
    assert pad._question_state(["Enter to confirm answers"]) == (False, True)
    rows = ["Enter to confirm answers", "› A", "Persistent (9s)", " | ⚠ 2 warnings · f2 to view"]
    before = _frame(rows, "codex")
    rows[2] = "Persistent (10s)"
    assert _accepts(before, _frame(rows, "codex"))
    rows[3] = " | ⚠ 3 warnings · f2 to view"
    assert not _accepts(before, _frame(rows, "codex"))


def test_claude_initial_spinner_gains_a_clock_without_replacing_input():
    bar = "─"*60
    rows = ["Checking", "✻ Puttering…", "  ◐ medium · /effort", bar, "❯", bar,
            "  ⏵⏵ auto mode on (shift+tab to cycle) ·esc to interrupt · ← for agents"]
    initial = _frame(rows,"claude",cursor=4)
    for label in ["✢ Puttering… 17s)", "·Puttering…", "✢ Puttering…", "✳ Puttering… (8s)", "✻ Puttering… (1m 2s · ↓ 500 tokens)"]:
        rows[1] = label
        later = _frame(rows,"claude",cursor=4,tint=1)
        assert _accepts(initial,later,"type") and _accepts(initial,later,"enter")
        assert not _accepts(initial,later,"escape")
    for label in ["✢ Proceed?", "✳ Choosing…", "✻ Puttering… (approve now)", "✢ Puttering… (9s) Allow"]:
        rows[1] = label
        assert not _accepts(initial,_frame(rows,"claude",cursor=4),"enter")


@pytest.mark.parametrize("mode", [
    "⏸ plan mode on (shift+tab to cycle)", "⏸ manual mode on",
    "⏵⏵ auto mode on · 3 background tasks · ← 2 agents · ↓ to manage",
    "⏵⏵ auto mode on · 1 background task",
])
def test_claude_busy_modes_and_background_count_preserve_prompt(mode):
    bar = "─"*64
    rows = ["✻ Thinking… (19s)", "", bar, "❯ hello", bar, "  "+mode]
    before = _frame(rows, "claude", cursor=3)
    rows[0] = "·Thinking… 22s)"
    assert _accepts(before, _frame(rows,"claude",cursor=3),"enter")
    for footer in ["Unknown mode", mode+" · Approve access", mode+" · ← 3 agents", "⏵⏵ auto mode on · 5 background tasks"]:
        assert not _accepts(before, _frame([*rows[:-1],"  "+footer],"claude",cursor=3))
    rows[3] = "❯ 1. Allow"
    assert not _frame(rows,"claude",cursor=3).get("editor")


def test_claude_transient_effort_and_navigation_hint_can_expire():
    bar = "─"*60
    rows = ["✻ Bunning…", "   ◐ medium · /effort", bar, "❯ existing", bar,
            "  ⏵⏵ auto mode on (shift+tab to cycle)"]
    before = _frame(rows, "claude", cursor=3)
    rows[1] = ""
    assert _accepts(before, _frame(rows,"claude",cursor=3), "enter")
    rows[1] = "   ◐ high · /effort"
    assert not _accepts(before, _frame(rows,"claude",cursor=3), "enter")
    rows[1] = ""
    rows[3] = "❯"
    rows[-1] += " · esc to interrupt · ← for agents"
    draft = _frame(rows,"claude",cursor=3)
    rows[-1] = rows[-1].removesuffix(" · ← for agents")
    assert _accepts(draft, _frame(rows,"claude",cursor=3), "type")
    assert not _accepts(draft, _frame([*rows[:-1],rows[-1]+" · ← 2 agents"],"claude",cursor=3))
    assert not _accepts(draft, _frame([*rows[:-1],rows[-1]+" · Confirm?"],"claude",cursor=3))


def test_claude_truncated_interrupt_hint_tied_to_mode_and_busy_line():
    bar = "─"*60
    rows = ["✻ Bunning…(16s)", "", bar, "❯", bar, "  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrup"]
    before = _frame(rows, "claude", cursor=3)
    rows[0] = "·Bunning… 19s)"
    assert _accepts(before, _frame(rows,"claude",cursor=3), "type")
    for footer in ["esc to interrup", rows[-1]+" · Confirm?", rows[-1][:-1]]:
        assert not _frame([*rows[:-1], footer],"claude",cursor=3)["editor"]


def test_claude_composed_text_replaces_interrupt_hint_with_mode_only():
    bar = "─"*61
    rows = ["✢ Leavening… 25s)", "", bar, "❯\xa0中文 test from phone", bar,
            "  ⏵⏵ auto mode on (shift+tab to cycle)"]
    initial = _frame(rows,"claude",cursor=3)
    rows[0] = "✽Leavening… 32s)"
    later = _frame(rows,"claude",cursor=3,tint=0)
    assert _accepts(initial,later) and _accepts(initial,later,"type")
    assert not _accepts(initial,later,"ctrl_c")
    for i, line in [(0,"✽Approving… 32s)"), (2,"Confirm"), (3,"❯ another"), (4,"─"*58),
                    (5,"  ⏵⏵ accept edits on (shift+tab to cycle)"), (5,"  Enter to confirm")]:
        other = list(rows)
        other[i] = line
        assert not _accepts(initial,_frame(other,"claude",cursor=3))
    for i, line in [(3,"❯"), (5,rows[5]+" · Confirm?"), (5,"Unrecognized menu")]:
        other = list(rows)
        other[i] = line
        assert not _frame(other,"claude",cursor=3)["editor"]


def test_claude_send_now_only_for_unchanged_active_native_queue():
    key = "claude_send_now"
    bar = "─"*70
    rows = ["❯ First request", "❯ Please summarize", "  ⎿  Queued · ctrl+x ctrl+s to send now",
            "✽Working… 17s)", "", bar, "❯\xa0Press up to edit queued messages", bar,
            "  ⏵⏵ auto mode on (shift+tab to cycle) · esc to interrupt"]
    before = _frame(rows,"claude",cursor=6)
    assert pad._valid(key,"") and not pad._valid(key,"hello") and not pad._valid("ctrl_s","")
    assert before.get("queued")
    rows[3] = "✻ Working… (19s)"
    later = _frame(rows,"claude",cursor=6,tint=3)
    assert _accepts(before,later,key)
    events = pad.win_screen.records(dict(key=key))
    assert [(e.down,e.vk,e.char,e.flags) for e in events]==[(1,88,24,8),(0,88,24,8),(1,83,19,8),(0,83,19,8)]
    for i,line in [(2,"  ⎿  Queued"), (6,"❯\xa0new draft"), (6,"❯"),
                   (8,"  Confirm permission?"), (2,"  Quoted: Queued · ctrl+x ctrl+s to send now")]:
        changed = list(rows)
        changed[i] = line
        stale = _frame(changed,"claude",cursor=6)
        assert not stale.get("queued")
        assert not _accepts(stale,stale,key) and not _accepts(before,stale,key)
    changed = list(rows)
    changed[1] = "❯ New request"
    assert not _accepts(before,_frame(changed,"claude",cursor=6),key)
    for agent in ("codex","gemini","kimi"):
        other = _frame(rows,agent,cursor=6)
        assert not other.get("queued") and not _accepts(other,other,key)


def test_thought_summary_and_running_filename_stay_distinct():
    rows = ["✻ Fixing demo.py… (9s · ↓ 1k tokens · thought for 3s)", "─"*22, "❯ text", "─"*22, "esc to interrupt"]
    before = _frame(rows, "claude", cursor=2)
    rows[0] = rows[0].replace("9s", "10s")
    assert _accepts(before, _frame(rows, "claude", cursor=2))
    for old, new in [("3s", "8s"), ("demo.py", "other.py")]:
        changed = [rows[0].replace(old, new), *rows[1:]]
        assert not _accepts(before, _frame(changed, "claude", cursor=2))


def test_codex_queued_deadline_changes_but_question_count_and_context_are_fixed():
    rows = ["• Queued follow-up inputs","  ? 1 question","  shift+← to answer","› Ask Codex to do anything"]
    first = _frame(rows,"codex",cursor=3)
    for text in ["  ? 1 question · 20s","  ? 1 question ·190s","  ? 1 question · 4s"]:
        rows[1] = text
        assert _accepts(first, _frame(rows,"codex",cursor=3),"shift_left")
    rows[1] = "  ? 2 questions · 20s"
    assert not _accepts(first, _frame(rows,"codex",cursor=3),"shift_left")
    rows[0] = "another page"
    before = _frame(rows,"codex",cursor=3)
    rows[1] = "  ? 2 questions · 19s"
    assert not _accepts(before, _frame(rows,"codex",cursor=3),"shift_left")


def test_codex_numbered_queue_parks_on_empty_corner_and_elapsed_cells_only():
    rows = ["• Working (8s • esc to interrupt)", "• Queued follow-up inputs", "Which connection?",
            "  › 1. Wi-Fi", "    2. USB", "    3. Other", "  enter submit   ctrl+] skip   shift+→ main prompt", ""]
    corner = _frame(rows, "codex", cursor=7, x=99, selected=3)
    rows[0] = "◦ Working (10s • esc to interrupt)"
    spinner = _frame(rows, "codex", cursor=0, x=1, selected=3)
    timer = _frame(rows, "codex", cursor=0, x=12, selected=3)
    for key in ("down", "up", "enter", "shift_right"):
        assert _accepts(corner, spinner, key) and _accepts(spinner, timer, key) and _accepts(timer, corner, key)
    for key in ("type", "escape", "shift_left", "ctrl_c", "space", "tab"):
        assert not _accepts(corner, spinner, key)
    for x, y in [(4, 7), (99, 6), (1, 3), (1, 2), (1, 1)]:
        assert not _accepts(spinner, _frame(rows, "codex", cursor=y, x=x, selected=3))
    assert not _accepts(corner, _frame(rows, "codex", cursor=0, x=12, selected=4))
    assert not _accepts(corner, _frame(rows, "codex", cursor=0, x=12, selected=3, tint=4))
    for i, changed in [(0, "◦ Running (10s • esc to interrupt)"), (1, "Transcript"),
                       (2, "Allow overwrite?"), (3, "  › 1. Delete"), (6, "Press Enter to confirm")]:
        other = list(rows)
        other[i] = changed
        assert not _accepts(corner, _frame(other, "codex", cursor=0, x=12, selected=3))
    rows[3] = "   1. Wi-Fi"
    assert not _accepts(_frame(rows, "codex", cursor=7, x=99, selected=3),
                        _frame(rows, "codex", cursor=0, x=12, selected=3))


@pytest.mark.parametrize("footer", [
    [], ["Persistent (59s)"], ["⚠ 2 warnings · f2 to view"],
    ["Persistent (59s)", " | ⚠ 2 warnings · f2 to view", ""],
])
def test_codex_queued_choice_fills_last_row_or_sits_above_clock(footer):
    rows = ["• Working (59s • esc to interrupt)", "• Queued follow-up inputs", "Connection?",
            "  › 1. Wi-Fi", "    2. USB", "  enter submit   ctrl+] skip   shift+→ main prompt", *footer]
    old = _frame(rows,"codex",cursor=len(rows)-1,x=99,selected=3)
    changed = [r.replace("59s","1m 0s") for r in rows]
    assert _accepts(old,_frame(changed,"codex",cursor=0,x=12,selected=3),"down")
    assert not _accepts(old,_frame(changed,"codex",cursor=0,x=12,selected=4))
    assert not _accepts(old,_frame([*changed,"Confirm changes?"],"codex",cursor=0,selected=3))
    unknown = [*rows,"press enter to overwrite"]
    assert not _frame(unknown,"codex",cursor=0,x=12,selected=3)["menu"]


def test_codex_queued_choice_accepts_caret_only_inside_the_footer_clock():
    rows = ["• Working (58s • esc to interrupt)", "• Queued follow-up inputs", "Connection?",
            "  › 1. Wi-Fi", "    2. USB", "  enter submit   ctrl+] skip   shift+→ main prompt",
            "Persistent (58s)", " | ⚠ 2 warnings · f2 to view", ""]
    corner = _frame(rows, "codex", cursor=8, x=99, selected=3)
    rows[6] = "Persistent (1m 0s)"
    clock = _frame(rows, "codex", cursor=6, x=15, selected=3)
    for key in ("down", "up", "enter", "shift_right"):
        assert _accepts(corner, clock, key) and _accepts(clock, corner, key)
    assert not _accepts(corner, clock, "space")
    for x,y in [(2,6), (28,6), (15,7), (15,5)]:
        assert not _accepts(corner, _frame(rows,"codex",cursor=y,x=x,selected=3))
    assert not _accepts(corner, _frame(rows,"codex",cursor=6,x=15,selected=4))
    for i, text in [(2,"Other connection?"),(6,"Persistent (1m 0s)  Allow?"), (7," | ⚠ 3 warnings · f2 to view")]:
        changed = list(rows)
        changed[i] = text
        assert not _accepts(corner, _frame(changed,"codex",cursor=6,x=15,selected=3))


def test_codex_queued_choice_parks_cursor_on_spinner():
    rows = ["• Working (8s • esc to interrupt)", "• Queued follow-up inputs", "Which connection?",
            "  › 1. Wi-Fi", "    2. USB", "    3. Other", "  enter submit   ctrl+] skip   shift+→ main prompt"]
    before = _frame(rows, "codex", cursor=0, selected=3)
    rows[0] = "◦ Working (10s • esc to interrupt)"
    assert _accepts(before, _frame(rows, "codex", cursor=0, selected=3), "down")
    assert not _accepts(before, _frame(rows, "codex", cursor=0, selected=4))
    assert not _accepts(before, _frame(rows, "codex", cursor=1, selected=3))
    changed = [*rows]
    changed[2] = "Another question?"
    assert not _accepts(before, _frame(changed, "codex", cursor=0, selected=3))
    # Without the queue and controls, the cursor line is always significant.
    rows[1] = "Example transcript"
    current = _frame(rows, "codex", cursor=0, selected=3)
    rows[0] = "◦ Working (11s • esc to interrupt)"
    assert not _accepts(current, _frame(rows, "codex", cursor=0, selected=3))


def test_codex_keeps_console_repaint_tail_but_ignores_seconds():
    rows = ["• Working (6s • esc to interrupt)", "› Ask Codex to do anything",
            "  ← for agents|· ? for shortcuts              Persistent (6s)t"]
    first = _frame(rows, "codex")
    rows[0] = "◦ Working (8s • esc to interrupt)"
    rows[2] = rows[2].replace("6s", "8s")
    assert _accepts(first, _frame(rows, "codex"), "shift_left")
    rows[-1] = rows[-1][:-1] + "X"
    assert not _accepts(first, _frame(rows, "codex"), "shift_left")


@pytest.mark.parametrize("suffix", ["", " • ⚠ 2 warnings · f2 to view", " | ⚠ 2 warnings · f2 to view"])
def test_codex_timer_rollover_distinguishes_warning_selection_and_real_words(suffix):
    rows = ["• Checking files (59s · esc to interrupt)", "› Ask Codex to do anything",
            "  ← for agents | ? for shortcuts    Persistent (59s)" + suffix]
    next_rows = ["◦ Checking files (1m 00s · esc to interrupt)", rows[1],
                 "  ← for agents | ? for shortcuts Persistent (1m 00s)" + suffix]
    initial = _frame(rows, "codex")
    assert _accepts(initial, _frame(next_rows, "codex"), "shift_left")
    before = _frame([rows[0]+" · 1 background job", *rows[1:]], "codex")
    assert _accepts(before, _frame([next_rows[0]+" · 1 background job", *next_rows[1:]], "codex"))
    assert not _accepts(before, _frame([next_rows[0]+" · 2 background jobs", *next_rows[1:]], "codex"))
    for i, changed in [(0, "• Running a new action (59s · esc to interrupt)"),
                       (1, "› New input"), (2, "Persistent (1m 00s) | ⚠ 4 warnings")]:
        other = list(next_rows)
        other[i] = changed
        assert not _accepts(initial, _frame(other, "codex"))
    assert not _accepts(initial, _frame(rows, "codex", selected=1))
    assert not _accepts(_frame(rows, "kimi"), _frame(next_rows, "kimi"))
    q = ["Question 1/1 (1 unanswered)", "› A", "  B", "enter to submit answer", "Persistent (9s)"]
    current = _frame(q, "codex", cursor=4, selected=1)
    q[-1] = "Persistent (10s)"
    assert _accepts(current, _frame(q, "codex", cursor=4, selected=1))
    assert not _accepts(current, _frame(q, "codex", cursor=4, selected=2))
    sample = ["Run sleep 10s · esc to interrupt", "›", "done"]
    assert not _accepts(_frame(sample, "codex"), _frame([sample[0].replace("10s", "60s"), *sample[1:]], "codex"))


@pytest.mark.parametrize("name", ["Running tests", "Sautéing", "Seasoning"])
@pytest.mark.parametrize("mode", ["auto mode on", "bypass permissions on", "accept edits on"])
def test_claude_activity_cannot_change_verb_prompt_approval_or_target(name, mode):
    line = "─"*48
    rows = ["∗ " + name + "… (59s · thinking)", line, "❯ hello", line, "  " + mode + " · esc to interrupt"]
    later = ["✳ " + name + "… (1m 0s · thinking)", *rows[1:]]
    old = _frame(rows, "claude", cursor=2)
    recent = _frame(later, "claude", cursor=2, tint=0)
    assert _accepts(old, recent, "type") and _accepts(old, recent)
    assert not _accepts(old, recent, "down") and not _accepts(old, recent, "escape")
    assert not _accepts(old, _frame(later, "claude", cursor=2, selected=0))
    assert not _accepts(old, _frame(later, "claude", cursor=1))
    for i, changed in [(0, "✻ Deleting… (1m 0s · thinking)"), (2, "❯ modified"), (3, "Confirm?"),
                       (4, "Confirm permission · esc to interrupt"), (4, "Enter to submit · esc to cancel")]:
        other = list(later)
        other[i] = changed
        assert not _accepts(old, _frame(other, "claude", cursor=2))
