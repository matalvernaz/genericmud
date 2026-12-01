"""The command input mode is one setting for the whole client.

It used to be read when a session was created, so switching it changed nothing that was on
screen: the menu item looked on, the box in front of the player behaved exactly as before, and
only a tooltip said the change was waiting for a new tab. Now switching converts every open tab
at once, keeping whatever was half-typed, and says what the mode means.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")  # main_window and the panels import wx at module level

from genericmud.config.ui_prefs import UiPrefs  # noqa: E402 - after the importorskip
from genericmud.ui.main_window import GenericMudFrame  # noqa: E402 - ditto


@pytest.fixture(scope="module")
def frame():
    application = wx.App(False)
    window = wx.Frame(None)
    yield window
    window.Destroy()
    del application


# --- the window: one switch, every tab, and something said about it -------------------------


class _Panel:
    """A tab that records what it was asked for."""

    def __init__(self, left_behind: int = 0) -> None:
        self.asked: list[str] = []
        self.left_behind_in_buffer = left_behind

    def apply_command_input_mode(self, mode: str) -> bool:
        self.asked.append(mode)
        return True


class _Book:
    def __init__(self, panels: list[_Panel], selected: int = 0) -> None:
        self.panels = panels
        self.selected = selected

    def GetPageCount(self) -> int:
        return len(self.panels)

    def GetPage(self, index: int) -> _Panel:
        return self.panels[index]

    def GetSelection(self) -> int:
        return self.selected


def _frame(panels: list[_Panel], selected: int = 0) -> SimpleNamespace:
    said: list[str] = []
    saved: list[tuple[str, str]] = []
    frame = SimpleNamespace(
        book=_Book(panels, selected), _prefs=UiPrefs(), announce=said.append
    )

    def save_pref(name: str, value: str) -> None:  # the real one also updates the prefs
        saved.append((name, value))
        setattr(frame._prefs, name, value)

    frame._save_pref = save_pref
    # The real method is used, not a stand-in: the sentence it builds is the thing under test.
    frame._left_in_a_buffer = lambda: GenericMudFrame._left_in_a_buffer(frame)
    frame.said, frame.saved = said, saved
    return frame


def test_switching_converts_every_open_tab_and_saves_the_choice():
    panels = [_Panel(), _Panel(), _Panel()]
    frame = _frame(panels)

    GenericMudFrame._set_command_input_mode(frame, "editable")

    assert [panel.asked for panel in panels] == [["editable"], ["editable"], ["editable"]]
    assert frame.saved == [("command_input_mode", "editable")]
    assert frame._prefs.command_input_mode == "editable"


def test_switching_says_what_the_mode_means():
    frame = _frame([_Panel()])

    GenericMudFrame._set_command_input_mode(frame, "editable")
    assert "for every world" in frame.said[-1]
    # The words have to be true: Shift+Enter sends the line too, it just does not move on. A
    # sentence saying it only starts a line would teach the wrong key.
    assert "Enter sends the line you are on" in frame.said[-1]
    assert "Shift+Enter sends it without moving" in frame.said[-1]
    assert "without sending" not in frame.said[-1]

    GenericMudFrame._set_command_input_mode(frame, "standard")
    assert frame.said[-1] == "The standard command box for every world."


def test_switching_with_no_tabs_open_still_saves_the_choice():
    frame = _frame([])

    GenericMudFrame._set_command_input_mode(frame, "editable")

    assert frame.saved == [("command_input_mode", "editable")]
    assert frame.said  # it was still said, so the switch is never silent


# --- drafts the standard box cannot reach, said where they are -----------------------------


def test_switching_away_says_how_many_drafts_are_still_in_the_buffer():
    # The buffer keeps them, but a player who cannot see a hidden document has no way of knowing
    # it is still there, and Up will not find a draft: it was never sent.
    frame = _frame([_Panel(left_behind=2)])

    GenericMudFrame._set_command_input_mode(frame, "standard")
    assert frame.said[-1] == (
        "The standard command box for every world."
        " 2 unsent lines are still in the editable buffer."
    )


def test_one_draft_says_one_line():
    frame = _frame([_Panel(left_behind=1)])

    GenericMudFrame._set_command_input_mode(frame, "standard")
    assert "1 unsent line is still in the editable buffer." in frame.said[-1]
    assert "lines are" not in frame.said[-1]


def test_a_buffer_with_no_drafts_left_over_says_nothing_extra():
    # Sent commands are in the history, so they need no mention; a buffer holding nothing but
    # those must not produce a sentence about them.
    frame = _frame([_Panel()])

    GenericMudFrame._set_command_input_mode(frame, "standard")
    assert frame.said[-1] == "The standard command box for every world."


def test_the_note_is_about_the_tab_in_front_not_another_one():
    frame = _frame([_Panel(left_behind=0), _Panel(left_behind=3)], selected=1)

    GenericMudFrame._set_command_input_mode(frame, "standard")
    assert "3 unsent lines are still in the editable buffer." in frame.said[-1]


def test_a_tab_with_no_count_at_all_is_left_alone():
    # Not every page is a session, and a page that never had a buffer has nothing to report.
    frame = _frame([SimpleNamespace(apply_command_input_mode=lambda mode: True)])

    GenericMudFrame._set_command_input_mode(frame, "standard")
    assert frame.said[-1] == "The standard command box for every world."


# --- a tab: what happens to the box that is already open -----------------------------------


def _panel(frame, prefs: UiPrefs):
    from genericmud.config.worlds import World
    from genericmud.ui import session_panel

    async def no_session(_panel):
        return None

    session_panel.SessionPanel._start = no_session
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(
        frame, loop, {}, World("Probe", "mud.example", 4000), prefs=prefs
    )
    # A send ends up on the loop thread; here it can run at once and be watched.
    panel._loop = SimpleNamespace(call_soon_threadsafe=lambda fn, *args: fn(*args))
    sent: list[str] = []

    def on_message(message: dict) -> None:
        if message.get("type") == "input":
            sent.append(message["text"])

    panel.app = SimpleNamespace(on_ws_message=on_message)
    return panel, loop, sent


def _enter(panel) -> None:
    event = wx.CommandEvent(wx.wxEVT_TEXT_ENTER, panel.input.GetId())
    event.SetEventObject(panel.input)
    panel.input.GetEventHandler().ProcessEvent(event)


def test_an_open_tab_switches_mode_and_keeps_what_was_typed(frame):
    from genericmud.ui.command_buffer import CommandEntryCtrl

    prefs = UiPrefs()  # standard
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("tell Ariadne meet me at the gate after the raid")
        panel.input.SetInsertionPointEnd()
        assert not isinstance(panel.input, CommandEntryCtrl)

        assert panel.apply_command_input_mode("editable") is True
        assert isinstance(panel.input, CommandEntryCtrl)
        assert panel.input.GetValue() == (
            "tell Ariadne meet me at the gate after the raid"
        )
        assert panel.input.GetName() == "Probe command"  # named again for the screen reader

        # Nothing to do the second time: switching twice is not a rebuild.
        assert panel.apply_command_input_mode("editable") is False

        # The buffer wraps a long command instead of scrolling it off the edge, as VIP Mud and
        # the standard box both do, and wrapping never adds a line break: the editing rules count
        # in the text, where one "\n" is one command, so a wrap that inserted one would send a
        # single command as two.
        assert not panel.input.GetWindowStyle() & wx.TE_DONTWRAP
        long_command = "say " + "x" * 200
        panel.input.SetValue(long_command)
        assert panel.input.GetValue() == long_command
        assert panel.input.line_number() == 0  # still one command, however many display lines

        # And back: only the line the caret is on comes across. The buffer keeps every command
        # it has sent, so carrying the whole document out made the next Enter send the session
        # again -- see the test below for the sequence that showed it.
        panel.input.SetValue("look\nscore")
        panel.input.SetSelection(0, 0)  # caret on the first line
        assert panel.apply_command_input_mode("standard") is True
        assert not isinstance(panel.input, CommandEntryCtrl)
        assert panel.input.GetValue() == "look"
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))  # let the panel's own work settle
        loop.close()


def test_the_box_that_arrives_still_sends(frame):
    from genericmud.ui.command_buffer import CommandEntryCtrl

    prefs = UiPrefs()
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.apply_command_input_mode("editable")
        panel.input.SetValue("say hello")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        assert sent == ["say hello"]
        assert panel.input.GetValue() == "say hello\n"  # the buffer keeps the line and adds one

        # Switching back must not bring the sent command with it, so this presses Enter before
        # touching the box: only the empty tail line the caret was on has come across.
        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == ""
        panel.input.WriteText("look")
        _enter(panel)
        assert sent == ["say hello", "look"]
        panel.input.SetValue("north\nscore")
        _enter(panel)
        assert sent == ["say hello", "look", "north", "score"]  # a block is one per line
        assert panel.input.GetValue() == ""
        assert not isinstance(panel.input, CommandEntryCtrl)
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))  # let the panel's own work settle
        loop.close()


def test_a_tab_showing_a_password_field_is_left_alone_until_it_goes(frame):
    from genericmud.ui.command_buffer import CommandEntryCtrl

    # The password field owns the box while the server hides typing; converting it out from
    # under that would put a secret into the document the buffer keeps.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, _sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("a draft")
        panel._set_input_masked(True)
        assert panel.apply_command_input_mode("standard") is False
        assert panel.input.HasFlag(wx.TE_PASSWORD)
        # When the field goes, the tab catches up with the setting on its own.
        prefs.command_input_mode = "standard"
        panel._set_input_masked(False)
        assert not isinstance(panel.input, CommandEntryCtrl)
        # The document itself is kept, hidden, with the draft in it: a password field standing in
        # for the box is no reason to throw away what the reader wrote.
        assert isinstance(panel._entry_input, CommandEntryCtrl)
        assert panel._entry_input.GetValue() == "a draft"
        assert panel._entry_input is not panel.input
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))  # let the panel's own work settle
        loop.close()


def test_switching_leaves_the_caret_and_the_selection_where_they_were(frame):
    prefs = UiPrefs()
    panel, loop, _sent = _panel(frame, prefs)
    try:
        # One line, so the box's own positions and the text's agree while setting this up; the
        # conversion itself is what has to cope with the difference.
        panel.input.SetValue("score the rat")
        panel.input.SetSelection(0, len("score"))

        panel.apply_command_input_mode("editable")
        # The buffer counts in its own positions, and the same words are still selected.
        assert panel.input.selected_text() == "score"

        panel.apply_command_input_mode("standard")
        assert panel.input.GetStringSelection() == "score"
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_the_focus_stays_in_the_box_after_it_is_replaced(frame):
    # Destroying the focused control first hands focus to whatever Windows picks next, and a
    # screen reader reads that out. The new box takes the focus before the old one goes.
    prefs = UiPrefs()
    panel, loop, _sent = _panel(frame, prefs)
    frame.Show()
    try:
        panel.input.SetFocus()
        if not panel.input.HasFocus():
            # The macOS build runs its tests from a process that is never the active app, so no
            # window there takes the keyboard focus, and there is nothing for this test to check.
            pytest.skip("this display gives no window the keyboard focus")
        panel.apply_command_input_mode("editable")
        assert panel.input.HasFocus()
        panel.apply_command_input_mode("standard")
        assert panel.input.HasFocus()
    finally:
        frame.Hide()
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_switching_back_does_not_re_send_what_the_buffer_still_holds(frame):
    # The repro from the review, in its own order: two commands sent in the buffer, back to the
    # standard box, then look. The MUD got say hello, kill rat, say hello, kill rat, look.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("say hello")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.input.WriteText("kill rat")
        _enter(panel)
        assert sent == ["say hello", "kill rat"]
        assert panel.input.GetValue() == "say hello\nkill rat\n"  # the buffer keeps both

        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == ""  # the caret was on the empty tail
        panel.input.WriteText("look")
        _enter(panel)
        assert sent == ["say hello", "kill rat", "look"]
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_switching_back_carries_the_line_the_caret_is_on(frame):
    # A command the reader has deliberately parked on is the one they meant to work on, so that
    # line comes across alone and Enter sends it once.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("say hello")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.input.WriteText("kill rat")
        _enter(panel)
        assert sent == ["say hello", "kill rat"]

        panel.input.SetSelection(0, 0)  # park on the first line
        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == "say hello"
        _enter(panel)
        assert sent == ["say hello", "kill rat", "say hello"]
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


# --- the buffer is kept, so drafts survive a trip through the standard box ------------------


def test_a_trip_through_the_standard_box_keeps_the_whole_buffer(frame):
    # Sent commands and unsent drafts alike: the buffer is the document, and a switch of box is
    # not a reason to throw it away. The caret is left on the line it was on.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, _sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("say hello")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.input.WriteText("kill rat")
        _enter(panel)
        panel.input.WriteText("a half-typed draft")
        kept = panel.input.GetValue()
        assert kept == "say hello\nkill rat\na half-typed draft"
        assert panel.input.line_number() == 2  # the caret is on the draft

        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == "a half-typed draft"  # that line, and only that line
        panel.apply_command_input_mode("editable")

        assert panel.input.GetValue() == kept
        assert panel.input.line_number() == 2
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_what_is_typed_in_the_standard_box_is_waiting_in_the_buffer(frame):
    # The way back in: the line comes across, and it is a draft in the document, so Enter sends
    # it once -- not twice, which a second set of handlers on a kept buffer would have caused.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("say hello")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == ""  # the empty tail line is what came across

        panel.input.WriteText("look guard")
        panel.apply_command_input_mode("editable")  # a switch, not a send
        assert sent == ["say hello"]
        assert panel.input.current_command() == "look guard"

        _enter(panel)
        assert sent == ["say hello", "look guard"]
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_the_kept_buffer_still_sends_the_line_the_caret_is_on(frame):
    # It is a live document, not a copy of one: after a trip out and back, Enter still sends the
    # row the caret is parked on.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("say hello")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.input.WriteText("kill rat")
        _enter(panel)
        panel.apply_command_input_mode("standard")
        panel.apply_command_input_mode("editable")

        panel.input.SetSelection(0, 0)  # back up to the first row
        _enter(panel)
        assert sent == ["say hello", "kill rat", "say hello"]
        # The row it sent is still in the document, now marked as sent rather than removed.
        assert panel.input.GetValue().startswith("say hello\n")
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_a_command_sent_from_the_standard_box_leaves_the_buffer_draft_in_place(frame):
    # Coming back from an empty standard box writes nothing back. An empty box means the reader
    # sent what was there and has nothing to add, and the line it came from is still theirs.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("look guard")
        panel.input.SetInsertionPointEnd()  # a draft, never sent from here
        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == "look guard"

        _enter(panel)  # sent from the standard box
        assert sent == ["look guard"]
        assert panel.input.GetValue() == ""

        panel.apply_command_input_mode("editable")
        # The line stays, and the caret starts a fresh one below it (see the next test).
        assert panel.input.GetValue() == "look guard\n"
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_what_is_typed_after_coming_back_does_not_join_the_line_the_standard_box_sent(frame):
    # The caret was left at the end of the line the standard box had sent, so the next command
    # was typed onto the end of it and went out as "look guardnorth".
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("look guard")
        panel.input.SetInsertionPointEnd()
        panel.apply_command_input_mode("standard")
        _enter(panel)  # sent from the standard box
        panel.apply_command_input_mode("editable")
        assert panel.input.current_command() == ""

        panel.input.WriteText("north")
        _enter(panel)
        assert sent == ["look guard", "north"]
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_only_drafts_count_as_left_behind(frame):
    # Sent commands are reachable from the standard box through the history, so they are not
    # something the player has lost sight of. The line crossing over is in front of them. What
    # is left is the drafts: three of them here, one on the row the caret is parked on.
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, _sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("look")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.input.WriteText("score")
        _enter(panel)
        panel.input.WriteText("draft one\nnext\ndraft two")
        # In the buffer's own positions, not counted in the text: on Windows a line break is two
        # characters here and one in the text. Park on "next", which is the row that crosses over.
        parked = panel.input.position_from_offset(len("look\nscore\ndraft one\n"))
        panel.input.SetSelection(parked, parked)

        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == "next"  # 'next' went across, so it is not left behind
        assert panel.left_behind_in_buffer == 2  # "draft one" and "draft two"

        # Coming back is not leaving anything behind: the whole document is in front of them.
        panel.apply_command_input_mode("editable")
        assert panel.left_behind_in_buffer == 0
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_a_buffer_of_sent_commands_alone_leaves_nothing_to_mention(frame):
    prefs = UiPrefs(command_input_mode="editable")
    panel, loop, _sent = _panel(frame, prefs)
    try:
        panel.input.SetValue("look")
        panel.input.SetInsertionPointEnd()
        _enter(panel)
        panel.input.WriteText("score")
        _enter(panel)

        panel.apply_command_input_mode("standard")
        assert panel.input.GetValue() == ""  # the empty tail crossed over
        assert panel.left_behind_in_buffer == 0
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()
