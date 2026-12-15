"""Which open worlds are allowed to speak.

Nine worlds, one in front. Before this setting only that one spoke, which meant the other
eight could burn down unnoticed. The setting is the tab-level twin of Background silence and
composes with it: it is asked first, and self-voice and app focus still have the last word.

These call the real ``_update_active`` through a stub frame, so the decision is exercised
rather than just grepped for.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")  # main_window imports wx at module level
from genericmud.config.ui_prefs import UiPrefs  # noqa: E402 - after the importorskip
from genericmud.ui.main_window import GenericMudFrame  # noqa: E402 - ditto


class _Panel:
    def __init__(self, mute_when_unfocused: bool = False) -> None:
        self.active: bool | None = None
        self.world = SimpleNamespace(mute_when_unfocused=mute_when_unfocused)

    def set_active(self, active: bool) -> None:
        self.active = active


class _Book:
    def __init__(self, count: int, selected: int, mutes: list[bool] | None = None) -> None:
        self.pages = [
            _Panel(mutes[index] if mutes is not None else False) for index in range(count)
        ]
        self._selected = selected

    def GetSelection(self) -> int:
        return self._selected

    def GetPageCount(self) -> int:
        return len(self.pages)

    def GetPage(self, index: int) -> _Panel:
        return self.pages[index]


def _frame(*, worlds: int = 3, selected: int = 0, self_voice: bool = True,
           focused: bool = True, mutes: list[bool] | None = None,
           **prefs: bool) -> SimpleNamespace:
    """A frame-shaped object: just the attributes _update_active reads."""
    return SimpleNamespace(
        book=_Book(worlds, selected, mutes),
        _prefs=UiPrefs(**prefs),
        _self_voice=self_voice,
        _app_focused=focused,
    )


def _speaking(frame: SimpleNamespace) -> list[bool]:
    GenericMudFrame._update_active(frame)
    return [page.active for page in frame.book.pages]


def test_by_default_only_the_world_in_front_speaks():
    assert _speaking(_frame()) == [True, False, False]
    assert _speaking(_frame(selected=1)) == [False, True, False]


def test_every_open_world_speaks_when_the_player_asks_for_them():
    assert _speaking(_frame(silence_other_worlds=False)) == [True, True, True]
    assert _speaking(_frame(selected=2, silence_other_worlds=False)) == [True, True, True]


def test_a_world_can_stay_quiet_while_another_world_is_in_front():
    frame = _frame(silence_other_worlds=False, selected=0, mutes=[False, True, False])
    assert _speaking(frame) == [True, False, True]

    front = _frame(silence_other_worlds=False, selected=1, mutes=[False, True, False])
    assert _speaking(front) == [True, True, True]


def test_the_per_world_quiet_setting_changes_nothing_while_only_the_front_speaks():
    assert _speaking(_frame(selected=0, mutes=[False, True, False])) == [True, False, False]


def test_self_voice_still_silences_them_all():
    assert _speaking(_frame(self_voice=False, silence_other_worlds=False)) == [
        False,
        False,
        False,
    ]


def test_background_silence_still_wins_when_the_app_is_behind():
    # The two settings compose: asking to hear every world doesn't override "be quiet while
    # another window has focus", and the reverse is true too.
    frame = _frame(silence_other_worlds=False, background_silence=True, focused=False)
    assert _speaking(frame) == [False, False, False]
    still_focused = _frame(silence_other_worlds=False, background_silence=True)
    assert _speaking(still_focused) == [True, True, True]
    # And with background silence off, losing focus costs nothing at all.
    assert _speaking(_frame(silence_other_worlds=False, focused=False)) == [True, True, True]


def test_a_new_world_opened_while_the_setting_is_off_speaks_too():
    # _update_active is what every tab change and every session start goes through, so a
    # ninth world added later is covered without anything else knowing about the setting.
    assert _speaking(_frame(worlds=9, selected=8, silence_other_worlds=False)) == [True] * 9


def test_the_menu_toggle_saves_and_announces_what_changed():
    saved: list[tuple[str, bool]] = []
    said: list[str] = []
    frame = _frame()

    def save_pref(name: str, value: bool) -> None:  # the real one also updates the prefs
        saved.append((name, value))
        setattr(frame._prefs, name, value)

    frame._save_pref = save_pref
    frame.announce = said.append
    frame._update_active = lambda: GenericMudFrame._update_active(frame)
    frame._other_worlds_item = SimpleNamespace(IsChecked=lambda: False)

    GenericMudFrame._on_toggle_other_worlds(frame, None)

    assert saved == [("silence_other_worlds", False)]
    assert frame._prefs.silence_other_worlds is False
    # Unchecked now means every world speaks, so every panel is active.
    assert [page.active for page in frame.book.pages] == [True, True, True]
    assert said[-1] == "Every open world speaks now."


def _quiet_app(window=None):
    from genericmud.app import EngineApp
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    posted: list[dict] = []
    app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0),
        send=[].append,
        post=posted.append,
        keymap={},
        name="gw",
    )
    app.pack_window = window
    return app, backend, posted


def test_the_quiet_command_asks_the_window_and_leaves_the_announcement_to_it():
    class Window:
        def __init__(self) -> None:
            self.toggles = 0

        def toggle_quiet_when_unfocused(self) -> bool:
            self.toggles += 1
            return True

    window = Window()
    app, backend, _posted = _quiet_app(window)

    assert app._client_command("/quiet") is True
    assert window.toggles == 1
    assert backend.spoken == []


def test_the_quiet_command_says_where_to_change_it_without_a_window():
    app, backend, posted = _quiet_app()

    assert app._client_command("/quiet") is True
    assert "Quiet while another world is in front" in backend.spoken[-1]
    assert "details" in backend.spoken[-1]
    assert posted[-1]["text"].startswith("* ")


def test_the_quiet_command_toggles_the_saved_world_and_says_what_it_is(monkeypatch):
    from genericmud.config.worlds import World
    from genericmud.ui import session_connection, session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    panel = session_panel.SessionPanel.__new__(session_panel.SessionPanel)
    panel._alive = True
    panel.world = World("gw", "old.example", 9500)
    panel._voice = VoiceRouter(backend, clock=lambda: 0.0)
    posts: list[dict] = []
    panel._post = posts.append

    saved: list[tuple[World, str | None]] = []
    applied: list[tuple[str, World]] = []

    class Frame:
        def _save_world(self, world, *, replacing=None):
            saved.append((world, replacing))
            return True

        def _apply_to_open_tabs(self, name, world):
            applied.append((name, world))

    monkeypatch.setattr(wx, "GetTopLevelParent", lambda _window: Frame())
    monkeypatch.setattr(wx, "CallAfter", lambda function, *args: function(*args))
    monkeypatch.setattr(
        session_connection,
        "load_worlds",
        lambda: [World("gw", "gw.example", 9500)],
    )

    assert panel.toggle_quiet_when_unfocused() is True
    assert [changed for changed, _replacing in saved] == [
        World("gw", "gw.example", 9500, mute_when_unfocused=True)
    ]
    assert saved[0][1] == "gw"
    assert applied == [("gw", saved[0][0])]
    assert backend.spoken[-1] == "Quiet while another world is in front: on."
    assert posts[-1]["text"] == "* Quiet while another world is in front: on."


@pytest.mark.parametrize("quiet", [False, True])
def test_the_quiet_command_reports_the_state_it_left_the_world_in(monkeypatch, quiet):
    from genericmud.config.worlds import World
    from genericmud.ui import session_connection, session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    panel = session_panel.SessionPanel.__new__(session_panel.SessionPanel)
    panel._alive = True
    panel.world = World("gw", "gw.example", 9500)
    panel._voice = VoiceRouter(backend, clock=lambda: 0.0)
    panel._post = [].append
    saved_world = World("gw", "gw.example", 9500, mute_when_unfocused=quiet)

    class Frame:
        def _save_world(self, world, *, replacing=None):
            return True

        def _apply_to_open_tabs(self, name, world):
            pass

    monkeypatch.setattr(wx, "GetTopLevelParent", lambda _window: Frame())
    monkeypatch.setattr(wx, "CallAfter", lambda function, *args: function(*args))
    monkeypatch.setattr(session_connection, "load_worlds", lambda: [saved_world])

    panel.toggle_quiet_when_unfocused()

    expected = "off" if quiet else "on"
    assert backend.spoken[-1] == f"Quiet while another world is in front: {expected}."


def test_the_quiet_command_works_for_a_world_that_was_not_saved(monkeypatch):
    from genericmud.config.worlds import World
    from genericmud.ui import session_connection, session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    panel = session_panel.SessionPanel.__new__(session_panel.SessionPanel)
    panel._alive = True
    panel.world = World("gw", "gw.example", 9500)
    panel._voice = VoiceRouter(backend, clock=lambda: 0.0)
    panel._post = [].append
    applied: list[tuple[str, World]] = []

    class Frame:
        def _save_world(self, world, *, replacing=None):
            raise AssertionError("saved a world the player did not save")

        def _apply_to_open_tabs(self, name, world):
            applied.append((name, world))

    monkeypatch.setattr(wx, "GetTopLevelParent", lambda _window: Frame())
    monkeypatch.setattr(wx, "CallAfter", lambda function, *args: function(*args))
    monkeypatch.setattr(session_connection, "load_worlds", lambda: [])

    assert panel.toggle_quiet_when_unfocused() is True
    assert applied == [
        ("gw", World("gw", "gw.example", 9500, mute_when_unfocused=True))
    ]
    assert backend.spoken[-1] == "Quiet while another world is in front: on."


def test_the_quiet_command_changes_nothing_when_the_world_cannot_be_saved(monkeypatch):
    from genericmud.config.worlds import World
    from genericmud.ui import session_connection, session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    panel = session_panel.SessionPanel.__new__(session_panel.SessionPanel)
    panel._alive = True
    panel.world = World("gw", "gw.example", 9500)
    panel._voice = VoiceRouter(backend, clock=lambda: 0.0)
    posts: list[dict] = []
    panel._post = posts.append

    class Frame:
        def _save_world(self, world, *, replacing=None):
            return False

        def _apply_to_open_tabs(self, name, world):
            raise AssertionError("applied a world whose save failed")

    monkeypatch.setattr(wx, "GetTopLevelParent", lambda _window: Frame())
    monkeypatch.setattr(wx, "CallAfter", lambda function, *args: function(*args))
    monkeypatch.setattr(
        session_connection,
        "load_worlds",
        lambda: [World("gw", "gw.example", 9500)],
    )

    assert panel.toggle_quiet_when_unfocused() is True
    assert backend.spoken == []
    assert posts == []
