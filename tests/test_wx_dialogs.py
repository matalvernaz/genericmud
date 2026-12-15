"""Build the native dialogs for real, instead of checking wx_app.py's source text.

The Linux CI jobs install the gui extra and run the suite under xvfb, so these construct
real controls there. They skip wherever wxPython is missing or can't open a display: a
dev host without wx, or a macOS runner, whose uv-provided Python isn't the framework
build wx needs to reach the window server. No dialog is shown modally, so nothing can
wait on a keypress.
"""

from __future__ import annotations

import sys

import pytest

wx = pytest.importorskip("wx")

from genericmud.config.worlds import World  # noqa: E402 - after the wx importorskip
from genericmud.protocol.charset import AUTO, ENCODING_CHOICES  # noqa: E402

_VALUES = [value for value, _label in ENCODING_CHOICES]


@pytest.fixture(scope="module")
def frame():
    if sys.platform == "darwin":
        pytest.skip("wx needs a framework-build Python on macOS")
    try:
        app = wx.App(False)
    except BaseException as error:  # noqa: BLE001 - wx raises SystemExit with no display
        pytest.skip(f"wx can't start here: {error}")
    parent = wx.Frame(None)
    yield parent
    parent.Destroy()
    del app


def _accept(dialog) -> None:
    """Run the dialog's OK handler without a modal loop to end."""
    dialog.EndModal = lambda _code: None
    dialog._on_ok(None)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("interval", [1, 5, 300])
def test_connection_settings_dialog_uses_named_native_controls(frame, enabled, interval):
    from genericmud.config.ui_prefs import UiPrefs
    from genericmud.ui.connect_dialog import ConnectionSettingsDialog

    prefs = UiPrefs(auto_reconnect=enabled, reconnect_interval=interval)
    dialog = ConnectionSettingsDialog(frame, prefs)
    try:
        assert dialog.get_settings() == (enabled, interval)
        assert dialog._auto.GetName() == "Auto reconnect"
        assert dialog._interval.GetName() == "Reconnect every, seconds"
        assert (dialog._interval.GetMin(), dialog._interval.GetMax()) == (1, 300)
        children = list(dialog.GetChildren())
        label = children[children.index(dialog._interval) - 1]
        assert isinstance(label, wx.StaticText) and "seconds" in label.GetLabel()
        assert dialog._interval.IsEnabled() == enabled
        assert dialog.GetAffirmativeId() == wx.ID_OK
        assert dialog.GetEscapeId() == wx.ID_CANCEL
        assert dialog.FindWindowById(wx.ID_OK) is not None
        assert dialog.FindWindowById(wx.ID_CANCEL) is not None

        dialog._auto.SetValue(not enabled)
        event = wx.CommandEvent(wx.wxEVT_CHECKBOX, dialog._auto.GetId())
        dialog._auto.GetEventHandler().ProcessEvent(event)
        assert dialog._interval.IsEnabled() == (not enabled)
        assert dialog.get_settings() == (not enabled, interval)
        # Editing a dialog, then cancelling it, must not mutate the shared preference object.
        assert prefs.auto_reconnect == enabled and prefs.reconnect_interval == interval
    finally:
        dialog.Destroy()


def test_world_dialog_offers_every_encoding_and_starts_on_automatic(frame):
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame)
    try:
        assert dialog._encoding.GetCount() == len(ENCODING_CHOICES)
        assert dialog._encoding.GetSelection() == _VALUES.index(AUTO)
        assert dialog._encoding.GetName() == "Encoding"
    finally:
        dialog.Destroy()


def test_world_dialog_round_trips_the_encoding(frame):
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame, World("Bylins", "bylins.example", 4000, encoding="koi8-r"))
    try:
        assert _VALUES[dialog._encoding.GetSelection()] == "koi8-r"
        dialog._encoding.SetSelection(_VALUES.index("cp1251"))
        _accept(dialog)
        assert dialog.get_world().encoding == "cp1251"
    finally:
        dialog.Destroy()


def test_world_dialog_offers_keeping_soundpack_notes_in_the_log(frame):
    # MUSHclient's Log Notes, off unless a world asks for it. A checkbox carries its own label,
    # and Alt+K is free in this dialog: B, I, L, R, S, T, V, W, X and Y are all taken.
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame, World("Empire", "empire.example", 4000, log_notes=True))
    try:
        assert dialog._log_notes.GetLabel() == "&Keep soundpack notes in the session log"
        assert dialog._log_notes.GetName() == "Keep soundpack notes in the session log"
        assert dialog._log_notes.GetValue() is True
        dialog._log_notes.SetValue(False)
        _accept(dialog)
        assert dialog.get_world().log_notes is False
    finally:
        dialog.Destroy()

    fresh = WorldDialog(frame, World("Local", "127.0.0.1", 4000))
    try:
        assert fresh._log_notes.GetValue() is False  # a new world keeps its log to the MUD
        _accept(fresh)
        assert fresh.get_world().log_notes is False
    finally:
        fresh.Destroy()


def test_world_dialog_offers_staying_quiet_while_another_world_is_in_front(frame):
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(
        frame, World("Empire", "empire.example", 4000, mute_when_unfocused=True)
    )
    try:
        assert dialog._mute_when_unfocused.GetLabel() == "&Quiet while another world is in front"
        assert dialog._mute_when_unfocused.GetName() == "Quiet while another world is in front"
        assert dialog._mute_when_unfocused.GetValue() is True
        dialog._mute_when_unfocused.SetValue(False)
        _accept(dialog)
        assert dialog.get_world().mute_when_unfocused is False
    finally:
        dialog.Destroy()

    fresh = WorldDialog(frame, World("Local", "127.0.0.1", 4000))
    try:
        assert fresh._mute_when_unfocused.GetValue() is False
        _accept(fresh)
        assert fresh.get_world().mute_when_unfocused is False
    finally:
        fresh.Destroy()


def test_world_dialog_label_precedes_the_encoding_choice(frame):
    # NVDA names a control from the StaticText created immediately before it.
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame)
    try:
        children = list(dialog.GetChildren())
        index = children.index(dialog._encoding)
        assert isinstance(children[index - 1], wx.StaticText)
        assert children[index - 1].GetLabel() == "&Encoding:"
    finally:
        dialog.Destroy()


def test_connect_dialog_names_a_non_automatic_encoding(frame):
    from genericmud.ui.connect_dialog import ConnectDialog

    dialog = ConnectDialog(
        frame,
        [World("Aard", "aard.example", 4000), World("Bylins", "bylins.example", 4000,
                                                     encoding="cp1251")],
    )
    try:
        details = {}
        for index, world in enumerate(dialog._saved):
            dialog._choice.SetSelection(index)
            dialog._update_details()
            details[world.name] = dialog._details.GetValue()
        assert "Encoding: Cyrillic, Windows-1251" in details["Bylins"]
        assert "Encoding" not in details["Aard"]
    finally:
        dialog.Destroy()


def test_command_line_world_keeps_every_option():
    # `genericmud host port --sounds DIR` in the native UI used to drop the sounds folder,
    # so a MUD's sound cues had nowhere to resolve from.
    from genericmud.__main__ import _parse_args
    from genericmud.ui.wx_app import _world_from_args

    args = _parse_args(
        ["mud.example", "4000", "--tls", "--sounds", "/sounds", "--encoding", "koi8-r"]
    )
    assert _world_from_args(args) == World(
        "mud.example", "mud.example", 4000, tls=True, sounds="/sounds", encoding="koi8-r"
    )
    assert _world_from_args(_parse_args([])) is None


# --- MUD variables (issue #4) ---


def _rows():
    from genericmud.automation.variables import list_variables

    vitals = {"hp": 90, "mp": 30}
    # Stored the way the engine keeps MUD data: bare name plus a source-prefixed copy.
    return list_variables(
        {"Char.Vitals": vitals, "gmcp.Char.Vitals": vitals, "HEALTH": "500",
         "msdp.HEALTH": "500"},
        {"target": "orc"},
    )


def _labels(dialog) -> list[str]:
    return [child.GetLabel() for child in dialog.GetChildren() if isinstance(child, wx.Button)]


def test_variables_dialog_reads_as_one_row_per_value_and_filters(frame):
    from genericmud.ui.variables_dialog import VariablesDialog

    dialog = VariablesDialog(frame, _rows, world_name="Aard")
    try:
        rows = [dialog._list.GetString(index) for index in range(dialog._list.GetCount())]
        assert rows == [
            "Char.Vitals.hp, 90, GMCP", "Char.Vitals.mp, 30, GMCP",
            "HEALTH, 500, MSDP", "target, orc, script",
        ]
        assert dialog._list_label.GetLabel() == "&Variables (4):"
        assert "Use it as: ${mud:Char.Vitals.hp}" in dialog._details.GetValue()
        dialog._filter.SetValue("VITALS")
        assert dialog._list.GetCount() == 2
        assert dialog._list_label.GetLabel() == "&Variables (2 of 4):"
        dialog._filter.SetValue("nothing matches")
        assert dialog._details.GetValue() == "No variable name contains that text."
        assert not dialog._action.IsEnabled()
    finally:
        dialog.Destroy()


def test_variables_dialog_says_why_it_is_empty(frame):
    from genericmud.ui.variables_dialog import VariablesDialog

    empty = VariablesDialog(frame, lambda: ([], False), world_name="Aard")
    unanswered = VariablesDialog(frame, lambda: None, world_name="Aard")
    try:
        assert "GMCP, MSDP or MSSP" in empty._details.GetValue()
        assert "didn't answer" in unanswered._details.GetValue()
        assert not empty._action.IsEnabled()
    finally:
        empty.Destroy()
        unanswered.Destroy()


def test_variables_dialog_copies_the_reference_and_keeps_the_row_on_refresh(frame):
    from genericmud.ui.variables_dialog import VariablesDialog

    spoken: list[str] = []
    dialog = VariablesDialog(frame, _rows, world_name="Aard", announce=spoken.append)
    try:
        dialog._list.SetSelection(2)
        dialog._show_details()
        dialog._on_activate(None)
        assert spoken[-1] in (
            "Copied the reference to HEALTH.", "The clipboard is busy; try again.",
        )
        if spoken[-1].startswith("Copied") and wx.TheClipboard.Open():
            data = wx.TextDataObject()
            wx.TheClipboard.GetData(data)
            wx.TheClipboard.Close()
            assert data.GetText() == "${mud:HEALTH}"
        dialog._refresh(announce=True)
        assert spoken[-1] == "4 variables."
        assert dialog._list.GetStringSelection() == "HEALTH, 500, MSDP"
    finally:
        dialog.Destroy()


def test_variables_picker_returns_the_chosen_row(frame):
    from genericmud.ui.variables_dialog import VariablesDialog

    dialog = VariablesDialog(frame, _rows, world_name="", pick=True)
    try:
        assert dialog.GetTitle() == "Insert a Variable"
        assert dialog._action.GetId() == wx.ID_OK
        dialog.EndModal = lambda _code: None
        dialog._list.SetSelection(3)
        dialog._on_activate(None)
        assert dialog.chosen is not None and dialog.chosen.reference == "${script:target}"
    finally:
        dialog.Destroy()


def test_rule_editors_offer_variables_only_with_a_live_session(frame, tmp_path):
    from genericmud.packs.user_rules import UserAlias, UserKey, UserTrigger
    from genericmud.ui.rule_editors import AliasEditorDialog, KeyEditorDialog, TriggerEditorDialog

    makers = (
        lambda fetch: TriggerEditorDialog(frame, tmp_path, UserTrigger(), variables=fetch),
        lambda fetch: AliasEditorDialog(frame, UserAlias(), variables=fetch),
        lambda fetch: KeyEditorDialog(frame, tmp_path, UserKey(), variables=fetch),
    )
    for make in makers:
        with_session, without = make(_rows), make(None)
        try:
            assert "Insert a v&ariable into the speech..." in _labels(with_session)
            assert "Insert a variable into the co&mmands..." in _labels(with_session)
            assert not [label for label in _labels(without) if "variable" in label]
        finally:
            with_session.Destroy()
            without.Destroy()


def test_the_manager_shows_a_rule_a_script_switched_off(frame, tmp_path):
    # MUSHclient's dialogs show the state the engine holds: EnableTrigger, EnableGroup and
    # EnableTimer switch the rule the client runs, so the manager has to ask rather than trust
    # the copy of the rules file it loaded.
    import types
    from dataclasses import replace

    from genericmud.automation.engine import AutomationEngine
    from genericmud.config.keymap import load_keymap
    from genericmud.config.worlds import World
    from genericmud.packs import user_rules
    from genericmud.packs.user_rules import UserRules, UserTrigger, load_rules, save_rules
    from genericmud.scripting.api import ScriptApi
    from genericmud.ui import automation_manager

    engine = AutomationEngine()
    rules = UserRules(
        triggers=[
            UserTrigger(pattern="backup", send="look", label="watched"),
            UserTrigger(pattern="other", send="score"),
        ]
    )
    save_rules(tmp_path, rules)
    user_rules.register_rules(
        ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path)), rules
    )
    engine.set_enabled("watched", False)  # what mud.set_enabled does

    def reloaded() -> None:
        return None

    panel = types.SimpleNamespace(
        world=World("Test", "mud.example", 4000),
        app=types.SimpleNamespace(
            user_rules_dir=lambda: tmp_path, engine=engine, reload_user_rules=reloaded
        ),
        variable_snapshot=None,
        _keymap=load_keymap("vipmud"),
        _loop=types.SimpleNamespace(call_soon_threadsafe=lambda _fn, *_args: None),
    )
    manager = automation_manager.AutomationManagerDialog(frame, panel)
    try:
        rows = [manager._list.GetString(index) for index in range(manager._list.GetCount())]
        assert rows[0].startswith("Disabled."), rows  # the script switched it off
        assert manager._collection("trigger")[0].enabled is False

        # Saving another rule must not switch the script's decision back on.
        edited = replace(manager._collection("trigger")[1], send="score twice")
        manager._collection("trigger")[1] = edited
        assert manager._save_and_reload_rules(1, just_edited=edited)
        assert [rule.enabled for rule in load_rules(tmp_path).triggers] == [False, True]

        # And the rule the player just ticked on keeps the player's answer, not the engine's.
        turned_on = replace(manager._collection("trigger")[0], enabled=True)
        manager._collection("trigger")[0] = turned_on
        assert manager._save_and_reload_rules(0, just_edited=turned_on)
        assert load_rules(tmp_path).triggers[0].enabled is True
    finally:
        manager.Destroy()


def test_the_manager_lists_the_rules_a_script_made_and_only_switches_them(
    frame, tmp_path, monkeypatch
):
    # A rule with no file behind it is invisible otherwise: a trigger a script got wrong either
    # fires when it should not or does nothing, and the diagnostic log is the only other clue.
    import types

    from genericmud.automation.engine import AutomationEngine
    from genericmud.config.keymap import load_keymap
    from genericmud.config.worlds import World
    from genericmud.scripting import user_scripts
    from genericmud.scripting.api import ScriptApi
    from genericmud.ui import automation_manager

    engine = AutomationEngine()
    api = ScriptApi(engine, source=f"{user_scripts.SOURCE_PREFIX}1", base_dir=str(tmp_path))
    api.add_trigger("You see *", lambda _ctx: None)
    api.add_named_timer("tick", 5, lambda: None, every=5)
    api.add_key("f2", lambda _ctx: None)

    spoken: list[str] = []
    panel = types.SimpleNamespace(
        world=World("Test", "mud.example", 4000),
        app=types.SimpleNamespace(
            user_rules_dir=lambda: tmp_path, engine=engine, reload_user_rules=lambda: None
        ),
        variable_snapshot=None,
        _keymap=load_keymap("vipmud"),
        # The list reads and switches these on the session's loop; this one runs what it is
        # handed at once. test_automation_dialogs runs them on a real loop thread.
        _loop=types.SimpleNamespace(call_soon_threadsafe=lambda fn, *args: fn(*args)),
    )
    monkeypatch.setattr(automation_manager.AutomationManagerDialog, "_last_category", 0)
    manager = automation_manager.AutomationManagerDialog(frame, panel, announce=spoken.append)
    try:
        kinds = [entry[0] for entry in manager._CATEGORIES]
        manager._category.SetSelection(kinds.index("live"))
        manager._on_category(None)
        rows = [manager._list.GetString(index) for index in range(manager._list.GetCount())]
        assert len(rows) == 3, rows
        assert "Trigger from a script" in rows[0] and "You see *" in rows[0]
        assert "Hotkey from a script" in rows[1] and "f2" in rows[1]
        assert "Timer from a script" in rows[2] and "tick" in rows[2]

        # Read-only: there is no file to create, edit or delete, but a switch is the point.
        assert manager._buttons["new"].IsEnabled() is False
        assert manager._buttons["edit"].IsEnabled() is False
        assert manager._buttons["duplicate"].IsEnabled() is False
        assert manager._buttons["delete"].IsEnabled() is False
        assert manager._buttons["toggle"].IsEnabled() is True

        manager._list.SetSelection(0)
        manager._on_toggle(None)
        wx.GetApp().ProcessPendingEvents()  # what the switch did comes back by wx.CallAfter
        assert engine.live_rules((user_scripts.SOURCE_PREFIX,))[0].enabled is False
        rows = [manager._list.GetString(index) for index in range(manager._list.GetCount())]
        assert rows[0].startswith("Disabled."), rows[0]
        assert spoken == ["Script rule You see * disabled."]

        # The keyboard paths that would edit one say why not, and leave the list as it was.
        manager._on_edit(None)
        manager._on_delete(None)
        manager._on_duplicate(None)
        manager._on_new(None)
        assert manager._list.GetCount() == 3
        assert len(spoken) == 5
    finally:
        manager.Destroy()


def test_every_rule_editor_shows_whether_the_rule_is_enabled(frame, tmp_path):
    # The manager could switch a rule off, but the dialog is where a rule is written: "is this
    # one on?" belongs there, and a rule can be kept and parked.
    from genericmud.packs.user_rules import (
        UserAlias,
        UserChannel,
        UserKey,
        UserTimer,
        UserTrigger,
        UserWatch,
    )
    from genericmud.ui import rule_editors

    makers = {
        "trigger": lambda rule: rule_editors.TriggerEditorDialog(frame, tmp_path, rule),
        "alias": lambda rule: rule_editors.AliasEditorDialog(frame, rule),
        "hotkey": lambda rule: rule_editors.KeyEditorDialog(frame, tmp_path, rule),
        "data": lambda rule: rule_editors.DataRuleEditorDialog(frame, tmp_path, rule),
        "timer": lambda rule: rule_editors.TimerEditorDialog(frame, rule),
        "channel": lambda rule: rule_editors.ChannelEditorDialog(frame, rule),
    }
    rules = {
        "trigger": UserTrigger(pattern="backup", send="look", enabled=False),
        "alias": UserAlias(pattern="sh", send="shoot", enabled=False),
        "hotkey": UserKey(key="f2", speak="health", enabled=False),
        "data": UserWatch(name="Char.Vitals.hp", speak="${value}", enabled=False),
        "timer": UserTimer(label="tick", every=5, send="look", enabled=False),
        "channel": UserChannel(name="chat", enabled=False),
    }
    for kind, make in makers.items():
        dialog = make(rules[kind])
        try:
            assert dialog._enabled.GetLabel() == "&Enabled", kind
            assert dialog._enabled.GetValue() is False, kind
            assert dialog.result().enabled is False, kind
            dialog._enabled.SetValue(True)
            assert dialog.result().enabled is True, kind
        finally:
            dialog.Destroy()


def test_the_trigger_and_alias_editors_round_trip_every_field(frame, tmp_path):
    # The engine's order and keep-checking are covered by test_sequencing; this is the dialog's
    # half of it, which nothing checked: a field that reads out but does not save back is the
    # same as a field that is not there.
    from genericmud.packs.user_rules import UserAlias, UserTrigger
    from genericmud.ui.rule_editors import AliasEditorDialog, TriggerEditorDialog

    trigger = UserTrigger(
        pattern="backup", send="say ${1}", send_to="output", speak="backup ${1}",
        label="watch-backups", group="combat", order=20, keep_evaluating=False,
        interrupt=True, match="wildcard", omit_log=True, channel="chat",
        stop_channel="ambience", sound="sounds/warn.ogg", volume=40, pan=-30, loop=True,
    )
    dialog = TriggerEditorDialog(frame, tmp_path, trigger)
    try:
        assert dialog.result() == trigger
    finally:
        dialog.Destroy()

    alias = UserAlias(
        pattern="sh *", send="shoot ${1}", send_to="output", variable="",
        speak="shooting ${1}", label="shoot", group="combat", order=20,
        keep_evaluating=False, interrupt=True,
    )
    dialog = AliasEditorDialog(frame, alias)
    try:
        assert dialog.result() == alias
    finally:
        dialog.Destroy()


def test_a_hotkey_and_a_data_rule_keep_their_group(frame, tmp_path):
    from genericmud.packs.user_rules import UserKey, UserWatch
    from genericmud.ui.rule_editors import DataRuleEditorDialog, KeyEditorDialog

    hotkey = KeyEditorDialog(
        frame, tmp_path,
        UserKey(key="f2", send="say f2", send_to="output", variable="", speak="health",
                sound="sounds/ping.ogg", group="combat"),
    )
    try:
        assert hotkey._group.GetValue() == "combat"
        assert hotkey.result().group == "combat"
        hotkey._group.SetValue("movement")
        assert hotkey.result().group == "movement"
        # The target the key gained with the rest of the rules.
        assert hotkey.result().send_to == "output"
    finally:
        hotkey.Destroy()

    rule = UserWatch(
        name="Char.Vitals.hp", speak="${value}", send="$1", send_to="output", variable="",
        sound="sounds/warn.ogg", volume=40, pan=10, group="combat", interrupt=True,
    )
    data = DataRuleEditorDialog(frame, tmp_path, rule)
    try:
        assert data._group.GetValue() == "combat"
        assert data.result() == rule
    finally:
        data.Destroy()


def test_a_rule_editor_keeps_the_variable_its_target_stores_under(frame, tmp_path):
    from genericmud.packs.user_rules import UserTrigger
    from genericmud.ui.rule_editors import TriggerEditorDialog

    rule = UserTrigger(pattern="backup", send="${1}", send_to="variable", variable="pager")
    dialog = TriggerEditorDialog(frame, tmp_path, rule)
    try:
        assert dialog._variable.GetValue() == "pager"
        result = dialog.result()
        assert (result.send_to, result.variable) == ("variable", "pager")
    finally:
        dialog.Destroy()


def test_inserting_a_variable_puts_its_reference_at_the_caret(frame, tmp_path, monkeypatch):
    from genericmud.packs.user_rules import UserKey
    from genericmud.ui import rule_editors, variables_dialog

    def choose_first(picker):
        picker.chosen = picker._shown[0]
        return wx.ID_OK

    monkeypatch.setattr(variables_dialog.VariablesDialog, "ShowModal", choose_first)
    editor = rule_editors.KeyEditorDialog(frame, tmp_path, UserKey(key="f2", speak="HP "),
                                    variables=_rows)
    try:
        editor._speak.SetInsertionPointEnd()
        editor._insert_variable(editor._speak)
        assert editor.result().speak == "HP ${mud:Char.Vitals.hp}"
    finally:
        editor.Destroy()


def test_focus_returns_to_the_field_only_after_the_picker_has_closed(frame, tmp_path,
                                                                        monkeypatch):
    from genericmud.packs.user_rules import UserKey
    from genericmud.ui import rule_editors, variables_dialog

    deferred: list = []
    monkeypatch.setattr(variables_dialog.VariablesDialog, "ShowModal", lambda _picker: wx.ID_CANCEL)
    monkeypatch.setattr(wx, "CallAfter", lambda func, *args: deferred.append((func, args)))
    editor = rule_editors.KeyEditorDialog(frame, tmp_path, UserKey(), variables=_rows)
    try:
        focused: list = []
        monkeypatch.setattr(editor._speak, "SetFocus", lambda: focused.append(True))
        editor._insert_variable(editor._speak)
        assert focused == []  # not while the picker is still being torn down
        func, args = deferred[-1]
        func(*args)
        assert focused == [True]
    finally:
        editor.Destroy()


def test_deferred_focus_on_a_closed_window_is_harmless(frame):
    from genericmud.ui.variables_dialog import _focus_if_alive

    field = wx.TextCtrl(frame)
    field.Destroy()
    _focus_if_alive(field)  # the editor closed before the deferred call ran


def test_a_password_typed_at_a_hidden_prompt_stays_out_of_the_command_history(frame,
                                                                             monkeypatch):
    import asyncio

    from genericmud.bridge import protocol
    from genericmud.ui import session_panel

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("Test", "mud.example", 4000))
    try:
        panel._handle_message(protocol.input_masked(True))
        panel.input.SetValue("hunter2")
        panel._on_send(None)
        panel._handle_message(protocol.input_masked(False))
        panel.input.SetValue("look")
        panel._on_send(None)
        assert panel._history == ["look"]
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))  # let the no-op session start finish
        loop.close()


def test_disconnecting_at_a_password_prompt_makes_typing_ordinary_again(frame, monkeypatch):
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.bridge import protocol
    from genericmud.protocol import telnet as T
    from genericmud.ui import session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("Test", "mud.example", 4000))
    posted: list[dict] = []
    try:
        voice = VoiceRouter(RecordingBackend(), clock=lambda: 0.0)
        panel.app = EngineApp(voice, post=posted.append, keymap={})
        panel.app.on_telnet_event(T.Negotiation(T.WILL, T.OPT_ECHO))
        panel._do_disconnect()  # the transport stays quiet; the panel reports it itself
        assert protocol.input_masked(False) in posted
    finally:
        panel.app = None
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


@pytest.mark.parametrize(
    ("combo", "reason"),
    [
        ("alt+up", "Alt+Up is already genericMud's key for reviewing the output"),
        ("F11", "F11 is already genericMud's key for speech"),
        ("ctrl+c", "Ctrl+C is kept for the menus and text editing"),
        ("ctrl+space", "Ctrl+Space completes words in the command box"),
    ],
)
def test_a_hotkey_on_a_key_genericmud_keeps_says_why_it_would_never_run(frame, combo, reason):
    from genericmud.config.keymap import load_keymap
    from genericmud.ui.keyboard import _hotkey_taken

    message = _hotkey_taken(combo, load_keymap("vipmud"))
    assert message is not None and message.startswith(reason)
    assert _hotkey_taken("f2", load_keymap("vipmud")) is None


def test_the_automation_manager_refuses_a_hotkey_genericmud_already_uses(
    frame, tmp_path, monkeypatch
):
    # A hotkey saved on Ctrl+1, Alt+Up or F11 never fired (the keymap answers first) and
    # nothing said so. The editor now stays open with the reason instead of saving it.
    import types

    from genericmud.config.keymap import load_keymap
    from genericmud.packs.user_rules import UserKey
    from genericmud.ui import automation_manager, rule_editors

    panel = types.SimpleNamespace(
        world=World("Test", "mud.example", 4000),
        app=types.SimpleNamespace(user_rules_dir=lambda: tmp_path),
        variable_snapshot=None,
        _keymap=load_keymap("vipmud"),
    )
    answers = iter([wx.ID_OK, wx.ID_CANCEL])  # press OK, read the refusal, then cancel
    monkeypatch.setattr(rule_editors.KeyEditorDialog, "ShowModal", lambda _editor: next(answers))
    told: list[str] = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *_args: told.append(text))
    manager = automation_manager.AutomationManagerDialog(frame, panel)
    try:
        assert manager._edit_rule("key", UserKey(key="alt+up", send="score")) is None
        assert len(told) == 1 and "Alt+Up" in told[0]
        free = UserKey(key="f2", send="score")
        answers = iter([wx.ID_OK])
        assert manager._edit_rule("key", free) == free
    finally:
        manager.Destroy()


# --- soundpack questions (VIPMud #Pick/#Prompt, MUSHclient utils dialogs) ---


def test_a_pick_list_starts_on_the_packs_item_and_answers_its_index(frame):
    from genericmud.ui.pack_dialogs import PackQuestionDialog

    request = {
        "kind": "choice", "title": "select monster", "prompt": "select monster",
        "items": ["rabbit", "fox", "badger"], "selected": 1,
    }
    dialog = PackQuestionDialog(frame, request, "select monster")
    try:
        assert dialog.GetTitle() == "select monster"
        assert dialog._control.GetName() == "select monster"
        assert [dialog._control.GetString(i) for i in range(3)] == ["rabbit", "fox", "badger"]
        assert dialog.answer() == 1
        dialog._control.SetSelection(2)
        assert dialog.answer() == 2
    finally:
        dialog.Destroy()


def test_a_list_with_no_item_named_starts_with_nothing_selected(frame):
    # MUSHclient's listbox selects nothing without a default, and OK alone answers nil:
    # the mapper's "Choose exit to delete" deletes whatever comes back.
    from genericmud.ui.pack_dialogs import PackQuestionDialog

    request = {"kind": "choice", "title": "", "prompt": "", "items": ["a", "b"], "selected": None}
    dialog = PackQuestionDialog(frame, request, "Miriani")
    try:
        assert dialog.answer() is None
        assert dialog._control.GetName() == "Miriani"  # no prompt: named after the title
        dialog._control.SetSelection(1)
        assert dialog.answer(wx.ID_CANCEL) is None
    finally:
        dialog.Destroy()


def test_a_several_item_list_ticks_the_defaults_and_answers_every_selected_index(frame):
    from genericmud.ui.pack_dialogs import PackQuestionDialog

    request = {
        "kind": "choices", "title": "Food", "prompt": "Pick",
        "items": ["apple", "pepper", "potato"], "selected": [0],
    }
    dialog = PackQuestionDialog(frame, request, "Food")
    try:
        assert dialog.answer() == [0]
        dialog._control.SetSelection(2)
        assert dialog.answer() == [0, 2]
    finally:
        dialog.Destroy()


def test_a_text_question_fills_in_the_default_and_answers_what_was_typed(frame):
    from genericmud.ui.pack_dialogs import PackQuestionDialog

    request = {"kind": "text", "title": "Who", "prompt": "Name & rank?", "default": "Bob",
               "multiline": False}
    dialog = PackQuestionDialog(frame, request, "Who")
    try:
        assert dialog._control.GetValue() == "Bob"
        assert not dialog._control.IsMultiLine()
        assert dialog._control.GetName() == "Name & rank?"
        dialog._control.SetValue("Alice")
        assert dialog.answer() == "Alice"
    finally:
        dialog.Destroy()
    request = {**request, "multiline": True}
    dialog = PackQuestionDialog(frame, request, "Notes")
    try:
        assert dialog._control.IsMultiLine()
    finally:
        dialog.Destroy()


@pytest.mark.parametrize(
    ("buttons", "default", "labels", "escape"),
    [
        ("ok", 1, ["OK"], "ID_OK"),
        ("yesno", 2, ["Yes", "No"], "ID_NONE"),
        ("okcancel", 2, ["OK", "Cancel"], "ID_CANCEL"),
        ("yesnocancel", 1, ["Yes", "No", "Cancel"], "ID_CANCEL"),
        ("retrycancel", 1, ["Retry", "Cancel"], "ID_CANCEL"),
        ("abortretryignore", 3, ["Abort", "Retry", "Ignore"], "ID_NONE"),
    ],
)
def test_a_msgbox_has_mushclients_buttons_default_and_escape(
    frame, buttons, default, labels, escape
):
    # Escape is Cancel where there is one and OK on a lone OK; on Yes/No and
    # Abort/Retry/Ignore it does nothing, as on Windows' own message boxes.
    from genericmud.scripting.api import MESSAGE_BUTTONS
    from genericmud.ui.pack_dialogs import PackMessageDialog

    request = {"kind": "message", "title": "Q", "prompt": "Sure & certain?", "buttons": buttons,
               "icon": "?", "default": default}
    dialog = PackMessageDialog(frame, request, "Q")
    try:
        assert [button.GetLabel().replace("&", "") for button in dialog._buttons] == labels
        assert dialog.GetDefaultItem() is dialog._buttons[default - 1]
        assert dialog.GetEscapeId() == getattr(wx, escape)
        for button, name in zip(dialog._buttons, MESSAGE_BUTTONS[buttons], strict=True):
            assert dialog.answer(button.GetId()) == name
        assert dialog.answer(wx.ID_HELP) is None  # closed some other way
    finally:
        dialog.Destroy()


def _question_panel(frame, monkeypatch, parent=None):
    import asyncio

    from genericmud.ui import session_panel

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(
        parent or frame, loop, {}, World("Test", "mud.example", 4000)
    )
    return panel, loop


def _close_question_panel(panel, loop) -> None:
    import asyncio

    panel.Destroy()
    loop.run_until_complete(asyncio.sleep(0.01))
    loop.close()


def _ask_on_another_thread(panel, request, while_waiting=None):
    import threading

    outcome: dict = {}
    worker = threading.Thread(
        target=lambda: outcome.setdefault(
            "answer", panel._ask_from_pack(request, while_waiting)
        ),
        daemon=True,
    )
    worker.start()
    return worker, outcome


def _pump_until_done(worker, seconds=10.0) -> None:
    import time

    deadline = time.monotonic() + seconds
    while worker.is_alive() and time.monotonic() < deadline:
        wx.GetApp().ProcessPendingEvents()
        worker.join(0.01)


def test_a_packs_question_is_shown_on_the_ui_thread_and_answered_to_the_loop_thread(
    frame, monkeypatch
):
    import time

    from genericmud.ui import pack_dialogs

    shown: list[str] = []

    def answer_fox(dialog):
        shown.append(dialog.GetTitle())
        dialog._control.SetSelection(1)
        return wx.ID_OK

    monkeypatch.setattr(pack_dialogs.PackQuestionDialog, "ShowModal", answer_fox)
    panel, loop = _question_panel(frame, monkeypatch)
    try:
        request = {"kind": "choice", "title": "", "prompt": "Choose an item",
                   "items": ["rabbit", "fox"], "selected": None}
        worker, outcome = _ask_on_another_thread(panel, request)
        deadline = time.monotonic() + 5
        while worker.is_alive() and time.monotonic() < deadline:
            wx.GetApp().ProcessPendingEvents()
            worker.join(0.01)
        assert outcome == {"answer": 1}
        assert shown == ["Test"]  # no title from the pack: the world's name
        assert panel._questions == []
    finally:
        _close_question_panel(panel, loop)


def test_an_unanswered_question_gives_up_as_cancelled(frame, monkeypatch):
    from genericmud.ui import pack_window

    monkeypatch.setattr(pack_window, "_PACK_QUESTION_SHOW_TIMEOUT_S", 0.05)
    panel, loop = _question_panel(frame, monkeypatch)
    try:
        request = {"kind": "text", "title": "Name", "prompt": "Name?", "default": "",
                   "multiline": False}
        worker, outcome = _ask_on_another_thread(panel, request)
        worker.join(5)  # nothing pumps the UI, so the dialog never comes up
        assert outcome == {"answer": None}
        wx.GetApp().ProcessPendingEvents()  # the late show finds it already over
    finally:
        _close_question_panel(panel, loop)


def test_closing_the_tab_frees_a_script_waiting_on_its_question(frame, monkeypatch):
    import types

    panel, loop = _question_panel(frame, monkeypatch)
    try:
        request = {"kind": "message", "title": "Q", "prompt": "Sure?", "buttons": "yesno",
                   "icon": "?", "default": 1}
        worker, outcome = _ask_on_another_thread(panel, request)
        while not panel._questions and worker.is_alive():
            worker.join(0.01)
        # The variables window doesn't wait on a loop that's busy waiting on the player.
        panel.app = types.SimpleNamespace()
        assert panel.variable_snapshot() is None
        panel.app = None
        panel.close()
        worker.join(5)
        assert outcome == {"answer": None}
    finally:
        _close_question_panel(panel, loop)


def test_the_world_is_named_on_a_question_when_several_are_open(frame, monkeypatch):
    book = wx.Simplebook(frame)
    panel, loop = _question_panel(frame, monkeypatch, parent=book)
    try:
        book.AddPage(panel, "Test")
        assert panel._question_title({"title": "Are you sure?"}) == "Are you sure?"
        book.AddPage(wx.Panel(book), "Other")
        assert panel._question_title({"title": "Are you sure?"}) == "Are you sure? - Test"
        assert panel._question_title({"title": ""}) == "Test"
    finally:
        book.RemovePage(0)
        _close_question_panel(panel, loop)
        book.Destroy()


def test_the_asking_packs_timers_get_their_turns_while_it_waits(frame, monkeypatch):
    from genericmud.ui import pack_window

    monkeypatch.setattr(pack_window, "_PACK_QUESTION_SHOW_TIMEOUT_S", 0.3)
    panel, loop = _question_panel(frame, monkeypatch)
    try:
        turns: list[int] = []
        request = {"kind": "text", "title": "Name", "prompt": "Name?", "default": "",
                   "multiline": False}
        worker, outcome = _ask_on_another_thread(panel, request, lambda: turns.append(1))
        worker.join(5)
        assert outcome == {"answer": None}
        assert len(turns) >= 2
    finally:
        _close_question_panel(panel, loop)


def test_a_question_on_screen_isnt_given_up_on_like_one_that_never_appeared(
    frame, monkeypatch
):
    import time

    from genericmud.ui import pack_dialogs, pack_window

    monkeypatch.setattr(pack_window, "_PACK_QUESTION_SHOW_TIMEOUT_S", 0.2)

    def slow_reader(dialog):
        time.sleep(0.6)  # reading Cosmic Rage's paragraphs
        dialog._control.SetSelection(0)
        return wx.ID_OK

    monkeypatch.setattr(pack_dialogs.PackQuestionDialog, "ShowModal", slow_reader)
    panel, loop = _question_panel(frame, monkeypatch)
    try:
        request = {"kind": "choice", "title": "Gags", "prompt": "Gags",
                   "items": ["Create a new gag"], "selected": 0}
        worker, outcome = _ask_on_another_thread(panel, request)
        _pump_until_done(worker)
        assert outcome == {"answer": 0}
    finally:
        _close_question_panel(panel, loop)


def test_closing_the_tab_takes_down_a_message_box_on_screen(frame, monkeypatch):
    import asyncio

    panel, loop = _question_panel(frame, monkeypatch)
    torn_down: list[bool] = []
    monkeypatch.setattr(panel, "_teardown", lambda: torn_down.append(True))

    def end_any_dialog_left() -> None:  # so a failure can't hang the suite
        for window in wx.GetTopLevelWindows():
            if isinstance(window, wx.Dialog) and window.IsModal():
                window.EndModal(wx.ID_CANCEL)

    try:
        request = {"kind": "message", "title": "Q", "prompt": "Sure?", "buttons": "yesno",
                   "icon": "?", "default": 1}
        worker, outcome = _ask_on_another_thread(panel, request)
        wx.CallLater(300, panel.close)  # fires inside the dialog's own modal loop
        wx.CallLater(5000, end_any_dialog_left)
        _pump_until_done(worker)
        assert outcome == {"answer": None}
        loop.run_until_complete(asyncio.sleep(0.01))
        assert torn_down == [True]
    finally:
        _close_question_panel(panel, loop)


def test_closing_the_tab_tears_the_session_down_even_if_a_question_wont_close(
    frame, monkeypatch
):
    import asyncio

    from genericmud.ui import pack_dialogs

    panel, loop = _question_panel(frame, monkeypatch)
    torn_down: list[bool] = []
    monkeypatch.setattr(panel, "_teardown", lambda: torn_down.append(True))

    def broken(_question):
        raise RuntimeError("the dialog wouldn't close")

    monkeypatch.setattr(panel, "_withdraw_question", broken)
    try:
        panel._questions.append(pack_dialogs._PackQuestion({"kind": "text"}))
        panel.close()
        loop.run_until_complete(asyncio.sleep(0.01))
        assert torn_down == [True]
    finally:
        panel._questions.clear()
        _close_question_panel(panel, loop)


def test_world_dialog_round_trips_command_stacking_and_logging(frame):
    from genericmud.ui.world_dialog import WorldDialog

    world = World(
        "Chat", "chatmud.com", 7777, command_stacking=False, command_separator="|",
        log_automatically=True, log_files="world", log_commands=False, download_sounds=False,
    )
    dialog = WorldDialog(frame, world)
    try:
        assert dialog._download_sounds.GetName() == "Download sounds the MUD offers"
        assert not dialog._download_sounds.GetValue()
        assert dialog._separator.GetName() == "Command separator"
        assert dialog._log_files.GetName() == "Log files"
        assert dialog._log_files.GetStringSelection() == "One file for this world"
        _accept(dialog)
        assert dialog.get_world() == world
    finally:
        dialog.Destroy()


def test_world_dialog_refuses_a_separator_that_cant_work(frame, monkeypatch):
    from genericmud.ui import world_dialog

    told: list[str] = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *_args: told.append(text))
    dialog = world_dialog.WorldDialog(frame, World("A", "a.example", 23))
    try:
        dialog._separator.SetValue("/")
        _accept(dialog)
        assert told == ["The command separator can't be /, which starts genericMud's own commands."]
        with pytest.raises(RuntimeError):
            dialog.get_world()  # not accepted
        dialog._stacking.SetValue(False)  # with stacking off it doesn't matter
        _accept(dialog)
        assert dialog.get_world().command_separator == ";"
    finally:
        dialog.Destroy()


def test_editing_a_world_changes_its_open_tab_at_once(frame, monkeypatch):
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.ui import session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("W", "w.example", 23))
    try:
        panel.app = EngineApp(VoiceRouter(RecordingBackend(), clock=lambda: 0.0), keymap={})
        edited = World(
            "W", "new.example", 4000, encoding="cp1251", sounds="C:/sounds",
            command_separator="|", log_commands=False, echo_input=True, download_sounds=False,
            connect_method="prompts", post_connect_commands="look\nscore", mxp=False,
            mute_when_unfocused=True,
        )
        panel.apply_world_settings(edited)
        loop.run_until_complete(asyncio.sleep(0.01))
        assert panel.app.command_separator == "|"
        assert panel.app.log_commands is False
        assert panel.app.echo_input is True
        # MXP is parsed engine-side, so turning it off reaches the running tab rather than
        # waiting for a reconnect.
        assert panel.app.mxp_enabled is False
        assert panel.app.download_media is False
        # A reconnect from this tab reads the login settings again, so an edit has to land in
        # the running session rather than only in the world file.
        assert panel.app.connect_method == "prompts"
        assert panel.app.post_connect_commands == "look\nscore"
        # How the tab connects stays as it opened until the world is opened again, so a
        # reconnect (Ctrl+D) can't mix a new host with the old encoding and sounds.
        assert (panel.world.host, panel.world.port) == ("w.example", 23)
        assert (panel.world.encoding, panel.world.sounds) == ("auto", None)
        assert panel.world.command_separator == "|" and not panel.world.log_commands
        assert panel.world.echo_input is True
        assert panel.world.mute_when_unfocused is True
    finally:
        panel.app = None
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_saving_a_world_mutes_its_open_tab_at_once(frame, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from genericmud.ui import session_panel
    from genericmud.ui.main_window import GenericMudFrame

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("W", "w.example", 23))
    updated: list[bool] = []

    class _Book:
        def GetPageCount(self) -> int:
            return 1

        def GetPage(self, _index: int):
            return panel

    fake = SimpleNamespace(
        book=_Book(),
        _update_title=lambda: None,
        _update_active=lambda: updated.append(True),
    )
    try:
        GenericMudFrame._apply_to_open_tabs(
            fake, "W", World("W", "w.example", 23, mute_when_unfocused=True)
        )
        assert panel.world.mute_when_unfocused is True
        assert updated == [True]
    finally:
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_the_connection_menu_item_names_what_it_will_do():
    # One item, relabelled: Ctrl+D has to mean "drop it" while connected and "bring it
    # back" once it is down, so the label has to follow the tab, not the menu.
    from genericmud.ui.main_window import _connection_menu_label

    assert _connection_menu_label(True) == "&Disconnect\tCtrl+D"
    assert _connection_menu_label(False) == "&Reconnect\tCtrl+D"


class _FakeMudReader:
    """The first link the server drops at once; every later one stays up, saying nothing."""

    def __init__(self, ended: bool) -> None:
        self._ended = ended

    async def read(self, _n):
        import asyncio

        if not self._ended:
            await asyncio.Event().wait()
        return b""


class _FakeMudWriter:
    def __init__(self) -> None:
        self.closed = False

    def write(self, _data) -> None:
        pass

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


def test_a_reconnect_waits_for_a_connect_already_under_way(frame, monkeypatch):
    # Ctrl+D and "Reconnect now?" are offered whenever the tab isn't connected, which
    # includes the transport's own backoff between tries. A second connect() there opened
    # a second socket: the two read loops tore down each other's and restarted the backoff
    # without end, saying "reconnected" twice a second.
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.transport.connection import MudConnection, ReconnectPolicy
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    opened: list[str] = []

    async def fake_open_connection(host, port, ssl=None):
        opened.append(host)
        return _FakeMudReader(ended=len(opened) == 1), _FakeMudWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    panel, loop = _question_panel(frame, monkeypatch)
    backend = RecordingBackend()
    voice = VoiceRouter(backend, clock=lambda: 0.0)
    connection = MudConnection()
    connection.auto_reconnect = True
    connection.reconnect_policy = ReconnectPolicy(base_delay=0.2, max_attempts=1)

    async def scenario() -> None:
        panel._voice = voice
        panel.app = EngineApp(voice, post=lambda _m: None, keymap={}, name="Test")
        connection.on_status = panel.app.on_connection_status
        panel._connection = connection
        await connection.connect("mud.example", 4000)
        await asyncio.sleep(0.05)  # the link drops; the backoff waits before its first try
        await panel._reconnect()  # Ctrl+D, or "Reconnect now?" answered
        await asyncio.sleep(0.4)  # the backoff's own try
        await connection.close()

    try:
        loop.run_until_complete(scenario())
        assert opened == ["mud.example", "mud.example"]  # the first link, then the backoff's
        assert "Still connecting to Test." in backend.spoken
    finally:
        panel.app = None
        _close_question_panel(panel, loop)


def test_a_vipmud_pack_hears_a_reconnect_made_from_the_window(frame, monkeypatch, tmp_path):
    # VIPMud packs load their settings and switch their sounds on in OnConnect, and save
    # them in OnDisconnect. The window's Reconnect skipped OnConnect, and the state that
    # left made the next Disconnect skip OnDisconnect as well, so nothing was saved.
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.packs import PackStore
    from genericmud.transport.connection import MudConnection
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    async def fake_open_connection(host, port, ssl=None):
        return _FakeMudReader(ended=False), _FakeMudWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    store = PackStore(tmp_path / "store")
    pack_source = tmp_path / "pack.set"
    pack_source.write_text(
        "#alias OnConnect {#say ready}\n#alias OnDisconnect {#say gone}\n", encoding="latin-1"
    )
    store.install(pack_source, world="Test", trust=True)
    panel, loop = _question_panel(frame, monkeypatch)
    backend = RecordingBackend()
    voice = VoiceRouter(backend, clock=lambda: 0.0)

    async def scenario() -> list[list[str]]:
        panel._voice = voice
        panel.app = EngineApp(voice, post=lambda _m: None, keymap={}, packs=store, name="Test")
        panel._connection = MudConnection(on_event=panel.app.on_telnet_event)
        panel._connection.on_status = panel.app.on_connection_status
        panel.app.on_connect("Test")
        await panel._connection.connect("mud.example", 4000)
        heard: list[list[str]] = []
        for step in ("disconnect", "reconnect", "disconnect"):
            backend.spoken.clear()
            if step == "disconnect":
                panel._do_disconnect()  # Ctrl+D while connected
            else:
                await panel._reconnect()  # Ctrl+D once it isn't
            await asyncio.sleep(0.01)
            heard.append(list(backend.spoken))
        return heard

    try:
        disconnected, reconnected, disconnected_again = loop.run_until_complete(scenario())
        assert "gone" in disconnected
        # OnConnect runs once, after the reconnect is said, so the pack's welcome stands.
        assert reconnected.count("ready") == 1
        assert reconnected.index("Reconnected to Test.") < reconnected.index("ready")
        assert "gone" in disconnected_again
    finally:
        panel.app = None
        _close_question_panel(panel, loop)


def _closing_panel_session(panel):
    """A disconnected session on ``panel``, speaking into the returned recording backend."""
    from genericmud.app import EngineApp
    from genericmud.transport.connection import MudConnection
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    voice = VoiceRouter(backend, clock=lambda: 0.0)
    panel._voice = voice
    panel.app = EngineApp(voice, post=lambda _m: None, keymap={}, name="Test")
    panel.app.engine.connected = False  # the tab's link is down
    panel._connection = MudConnection()
    return backend


@pytest.mark.parametrize(
    ("closed_by", "settled_first", "refused"),
    [("tab", True, False), ("tab", False, False), ("connection", True, False),
     ("tab", True, True)],
    ids=["tab-closed", "tab-closing", "connection-closed", "tab-closed-refused"],
)
def test_a_reconnect_closed_during_its_handshake_says_nothing_untrue(
    frame, monkeypatch, closed_by, settled_first, refused
):
    # Ctrl+D on a dead tab, then Ctrl+W while the MUD hasn't answered yet: the closed tab
    # still said "Reconnected to Test." with no socket live, and marked its shut-down
    # engine connected. The same goes for the connection being closed under it, which
    # connect() answers by cancelling the handshake, or dropping a socket already on its way.
    # "tab-closing" lets the MUD answer before asynchronous close can cancel the handshake;
    # the other cases cancel it before a socket or refusal can arrive.
    import asyncio

    handshake_started = asyncio.Event()
    release_handshake = asyncio.Event()
    handshake_cancelled = asyncio.Event()
    attempts: list[str] = []
    writers: list[_FakeMudWriter] = []

    async def held_open_connection(host, port, ssl=None):
        attempts.append(host)
        handshake_started.set()
        try:
            await release_handshake.wait()
        except asyncio.CancelledError:
            handshake_cancelled.set()
            raise
        if refused:
            raise ConnectionRefusedError("Connection refused")
        writers.append(_FakeMudWriter())
        return _FakeMudReader(ended=False), writers[-1]

    monkeypatch.setattr(asyncio, "open_connection", held_open_connection)
    panel, loop = _question_panel(frame, monkeypatch)

    async def scenario():
        backend = _closing_panel_session(panel)
        panel._connection.on_status = panel.app.on_connection_status
        close_started = loop.create_future()
        close = panel._connection.close

        async def observed_close():
            close_started.set_result(asyncio.current_task())
            await close()

        monkeypatch.setattr(panel._connection, "close", observed_close)
        reconnecting = asyncio.ensure_future(panel._reconnect())  # Ctrl+D
        await asyncio.wait_for(handshake_started.wait(), 1)
        if closed_by == "tab":
            panel.close()  # Ctrl+W before the MUD answers
        else:
            asyncio.create_task(panel._connection.close())
        if settled_first:
            closing = await asyncio.wait_for(close_started, 1)
            await asyncio.wait_for(asyncio.shield(closing), 1)
        release_handshake.set()
        if settled_first:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(reconnecting), 1)
            assert reconnecting.cancelled()
        else:
            await asyncio.wait_for(asyncio.shield(reconnecting), 1)
            assert not reconnecting.cancelled()
        closing = await asyncio.wait_for(close_started, 1)
        await asyncio.wait_for(asyncio.shield(closing), 1)
        assert handshake_cancelled.is_set() == settled_first
        assert not panel._connection.connected and not panel._connection.connecting
        assert asyncio.all_tasks() == {asyncio.current_task()}
        return backend

    try:
        backend = loop.run_until_complete(scenario())
        assert backend.spoken == ["Reconnecting to Test."]  # said before the close only
        assert panel.app.engine.connected is False
        assert all(writer.closed for writer in writers)  # a late socket was dropped
        assert len(writers) == (0 if settled_first else 1)
        assert attempts == ["mud.example"]
    finally:
        panel.app = None
        _close_question_panel(panel, loop)


def test_a_reconnect_whose_turn_comes_after_the_tab_closed_does_nothing(frame, monkeypatch):
    # Ctrl+D then Ctrl+W at once: the reconnect queued on the loop runs after the close, and
    # opened a socket for a tab that no longer exists, announcing it as it went.
    import asyncio

    opened: list[str] = []

    async def fake_open_connection(host, port, ssl=None):
        opened.append(host)
        return _FakeMudReader(ended=False), _FakeMudWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    panel, loop = _question_panel(frame, monkeypatch)

    async def scenario():
        backend = _closing_panel_session(panel)
        panel.close()
        await panel._reconnect()
        await asyncio.sleep(0.01)
        return backend

    try:
        backend = loop.run_until_complete(scenario())
        assert opened == []
        assert backend.spoken == []
    finally:
        panel.app = None
        _close_question_panel(panel, loop)


def test_a_disconnected_tab_still_runs_genericmuds_own_commands(frame, monkeypatch):
    # "/to Bob say hi" goes out through Bob's session and "/aliases" only reads this
    # world's aliases; neither needs this tab's connection. The "Reconnect now?" question
    # stopped both, and Cancel keeps the line in the box, so they could not run at all.
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.session.hub import SessionHub
    from genericmud.transport.connection import MudConnection
    from genericmud.ui import session_panel
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    asked: list[str] = []
    monkeypatch.setattr(
        session_panel.SessionPanel, "_prompt_reconnect",
        lambda panel: asked.append(panel.input.GetValue()),
    )
    panel, loop = _question_panel(frame, monkeypatch)
    hub = SessionHub()
    bob_heard: list[str] = []
    hub.register("Bob", bob_heard.append)  # another tab, still connected
    backend = RecordingBackend()
    panel.app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0), post=lambda _m: None, keymap={},
        name="Test", hub=hub,
    )
    panel._connection = MudConnection()  # this tab's link is down
    panel._connect_finished = True
    try:
        for typed in ("/to Bob say hi", "/aliases", "look"):
            panel.input.SetValue(typed)
            panel._on_send(None)
            loop.run_until_complete(asyncio.sleep(0.01))  # the engine's turn on the loop
        assert bob_heard == ["say hi"]
        assert "no aliases" in backend.spoken
        assert asked == ["look"]  # a line for the MUD still asks first
        assert panel.input.GetValue() == "look"  # and stays in the box meanwhile
    finally:
        panel.app = None
        _close_question_panel(panel, loop)


def test_ctrl_d_works_in_the_first_tab_after_a_menu_was_opened_with_none(
    frame, monkeypatch, tmp_path
):
    # At a blank launch, Alt+F to find Connect is a natural first move. Opening any menu
    # with no tab open greys the File item out, a greyed item's Ctrl+D never fires, and
    # opening a tab didn't bring it back: Ctrl+D did nothing until a menu was opened again.
    import asyncio

    from genericmud.ui import main_window, session_panel
    from tests.helpers import RecordingBackend

    monkeypatch.setenv("HOME", str(tmp_path))  # the frame reads and writes its config
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(main_window, "make_voice_backend", RecordingBackend)
    monkeypatch.setattr(main_window, "make_diagnostic_log", lambda: None)

    startup_finished = asyncio.Event()

    async def no_session(panel):
        panel._connect_finished = True  # a completed but disconnected startup
        startup_finished.set()

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    pressed: list[str] = []
    monkeypatch.setattr(
        session_panel.SessionPanel, "reconnect", lambda panel: pressed.append(panel.world.name)
    )
    loop = asyncio.new_event_loop()
    main = main_window.GenericMudFrame(loop, {})
    try:
        item = main._connection_item
        menu_open = wx.MenuEvent(wx.wxEVT_MENU_OPEN, 0, main.GetMenuBar().GetMenu(0))
        main._on_menu_open(menu_open)
        assert not item.IsEnabled()  # no tab: nothing to disconnect or reconnect
        main.open_session(World("Test", "mud.example", 4000))
        loop.run_until_complete(asyncio.wait_for(startup_finished.wait(), 1))
        assert not main._active_panel().is_connecting()
        assert item.IsEnabled()
        main.ProcessCommand(item.GetId())  # the route wx gives the Ctrl+D accelerator
        assert pressed == ["Test"]  # the tab isn't connected, so Ctrl+D reconnects it
        main._on_close_tab(None)
        assert not item.IsEnabled()  # the last tab closed: greyed out again
    finally:
        main.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_the_soundpacks_menu_opens_a_notepad_the_player_picks(frame, tmp_path, monkeypatch):
    import asyncio

    from genericmud.ui import main_window, session_panel
    from tests.helpers import RecordingBackend

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(main_window, "make_voice_backend", RecordingBackend)
    monkeypatch.setattr(main_window, "make_diagnostic_log", lambda: None)

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)

    class _Chooser:
        def __init__(self, _parent, _message, _caption, choices):
            self.choices = choices

        def ShowModal(self):
            return wx.ID_OK

        def GetSelection(self):
            return self.choices.index("comlog")

        def Destroy(self):
            pass

    monkeypatch.setattr(wx, "SingleChoiceDialog", _Chooser)
    loop = asyncio.new_event_loop()
    main = main_window.GenericMudFrame(loop, {})
    try:
        spoken: list[str] = []
        monkeypatch.setattr(main, "announce", spoken.append)
        main._on_pack_notepads(None)
        assert spoken == ["Open a session first; notepads belong to a world's soundpacks."]
        main.open_session(World("Test", "mud.example", 4000))
        panel = main.book.GetPage(0)
        monkeypatch.setattr(panel, "notepad_snapshot", lambda: {})
        main._on_pack_notepads(None)
        assert spoken[-1] == "No soundpack notepads yet. Packs write to them as you play."
        monkeypatch.setattr(
            panel, "notepad_snapshot", lambda: {"map": "n", "comlog": "Bob: hi\r\n"}
        )
        main._on_pack_notepads(None)
        window = panel._notepad_windows["comlog"]
        assert window.text.GetValue().replace("\r", "") == "Bob: hi\n"
    finally:
        main.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_a_pack_update_from_its_repository_says_what_it_did(monkeypatch):
    # What the Manage Soundpacks dialog shows once an update from a pack's repository is done.
    from types import SimpleNamespace

    from genericmud.packs import GitUpdateResult
    from genericmud.ui.soundpack_manager import PackManagerDialog

    shown: list[str] = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *_args: shown.append(text))
    manager = SimpleNamespace(_alive=True, _diag=None, _refresh_packs=lambda: None)

    def message_for(result: GitUpdateResult) -> str:
        shown.clear()
        PackManagerDialog._on_updated(manager, result.name, result)
        return shown[0]

    assert message_for(GitUpdateResult("Erion", up_to_date=True)) == "Erion is up to date."
    message = message_for(GitUpdateResult(
        "Toastush", up_to_date=False, written=34, removed=2,
        new_versions=["worlds/Miriani.MCL"],
    ))
    assert message == (
        "Updated Toastush: 34 files updated, 2 removed. You'd changed worlds/Miriani.MCL, so "
        "your copy stayed, and the pack's new version is next to it as worlds/Miriani.MCL.new. "
        "Reconnect to apply."
    )
    several = message_for(GitUpdateResult(
        "Erion", up_to_date=False, written=1, new_versions=["a.mcl", "b.ini"],
    ))
    assert several == (
        "Updated Erion: 1 file updated. You'd changed 2 of its files, so your copies stayed, "
        "and the pack's new version of each is next to it with .new on the end: a.mcl, b.ini. "
        "Reconnect to apply."
    )



def test_a_pack_update_that_brings_nothing_new_says_so(frame, monkeypatch, tmp_path):
    # Update on a pack from the Vault's copy fetched the same files again and said "Updated".
    # This goes through the dialog's own Update, the way the button does.
    import shutil
    import zipfile

    from genericmud.packs import PackStore, setup_pack, vault
    from genericmud.ui import soundpack_manager
    from genericmud.ui.soundpack_manager import PackManagerDialog

    source = tmp_path / "mypack"
    source.mkdir()
    (source / "main.set").write_text("#trigger {hello} {#say hi}", encoding="utf-8")
    store = PackStore(tmp_path / "store")
    setup_pack(store, source, entry="main.set", origin="https://example.test/mypack.zip")
    download = tmp_path / "same.zip"
    with zipfile.ZipFile(download, "w") as bundle:
        bundle.write(source / "main.set", "main.set")
    monkeypatch.setattr(vault, "download", lambda _url, dest, **_opts: shutil.copy(download, dest))
    monkeypatch.setattr(soundpack_manager, "_run_async", lambda work, done: done(work()))
    shown: list[str] = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *_args, **_opts: shown.append(text))
    dialog = PackManagerDialog(frame, store, [World("Test", "mud.example", 4000)], "Test")
    try:
        dialog._on_update(None)
    finally:
        dialog.Destroy()

    assert shown == ["Nothing new for mypack: its download is the same as what you have."]

def test_a_search_goes_from_the_line_the_reader_is_standing_on(frame, monkeypatch):
    # The engine keeps a cursor of its own, and the output keeps a caret. Searching from the
    # engine's cursor instead of the caret skipped matches between them, and a fresh Find went
    # back to the newest match the reader had already read however far up they had scrolled.
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.bridge import protocol
    from genericmud.protocol.telnet import DataReceived
    from genericmud.ui import session_panel
    from genericmud.ui.scrollback import FindState
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("Test", "mud.example", 4000))
    posted: list[dict] = []
    try:
        voice = VoiceRouter(RecordingBackend(), clock=lambda: 0.0)
        panel.app = EngineApp(voice, post=posted.append, keymap={})
        for text in ("first dragon", "a road", "second dragon", "a hill", "third dragon"):
            panel.app.on_telnet_event(DataReceived(text.encode() + b"\r\n"))
            panel._handle_message(protocol.line(text))
        panel._flush_output()
        posted.clear()

        def search(action) -> None:
            action()
            loop.run_until_complete(asyncio.sleep(0))  # the engine's turn
            for message in posted:
                if message["type"] == protocol.FIND_RESULT:
                    panel._handle_message(message)
            posted.clear()

        def caret_line() -> str:
            _found, _column, line = panel.output.PositionToXY(panel.output.GetInsertionPoint())
            return panel.output.GetLineText(line)

        def stand_on(line: str) -> None:
            lines = panel.output.GetValue().split("\n")
            offset = panel.output.XYToPosition(0, lines.index(line))
            panel.output.SetInsertionPoint(offset)

        panel._find = FindState(term="dragon")

        panel.output.SetInsertionPointEnd()  # where tabbing into the output leaves the reader
        search(lambda: panel._run_find(False, restart=True))
        assert caret_line() == "third dragon"

        stand_on("a road")  # above the last hit, on a line that does not match
        search(lambda: panel._run_find(False, restart=True))
        assert caret_line() == "first dragon"  # the nearest match above that line

        stand_on("a hill")
        search(lambda: panel._find_again(reverse=False))
        assert caret_line() == "second dragon"  # on from the caret, not back to the newest

        search(lambda: panel._find_again(reverse=False))
        assert caret_line() == "first dragon"
    finally:
        panel.app = None
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_after_the_output_puts_the_reader_back_at_the_bottom_f3_searches_from_there(
    frame, monkeypatch
):
    # Find a line, go away and come back: the output puts you at the newest line, and F3
    # then searches from there instead of carrying on from the line it found last. Back
    # finds the newest match; forward finds nothing past the bottom, and going back after
    # that still starts from the bottom.
    import asyncio

    from genericmud.app import EngineApp
    from genericmud.bridge import protocol
    from genericmud.protocol.telnet import DataReceived
    from genericmud.ui import session_panel
    from genericmud.ui.scrollback import FindState
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("Test", "mud.example", 4000))
    posted: list[dict] = []
    try:
        voice = VoiceRouter(RecordingBackend(), clock=lambda: 0.0)
        panel.app = EngineApp(voice, post=posted.append, keymap={})
        lines = (
            "first dragon", "a road", "second dragon", "a field", "third dragon", "a hill"
        )
        for text in lines:
            panel.app.on_telnet_event(DataReceived(text.encode() + b"\r\n"))
            panel._handle_message(protocol.line(text))
        panel._flush_output()
        posted.clear()

        def search(action) -> None:
            action()
            loop.run_until_complete(asyncio.sleep(0))  # the engine's turn
            for message in posted:
                if message["type"] == protocol.FIND_RESULT:
                    panel._handle_message(message)
            posted.clear()

        def caret_line() -> str:
            _found, _column, line = panel.output.PositionToXY(panel.output.GetInsertionPoint())
            return panel.output.GetLineText(line)

        def come_back() -> None:
            panel._on_output_focus(wx.FocusEvent(wx.wxEVT_SET_FOCUS))

        panel._find = FindState(term="dragon")
        search(lambda: panel._run_find(False, restart=True))
        search(lambda: panel._find_again(reverse=False))
        assert caret_line() == "second dragon"
        come_back()
        assert caret_line() == ""  # at the bottom, below the newest line
        search(lambda: panel._find_again(reverse=False))
        assert caret_line() == "third dragon"
        search(lambda: panel._find_again(reverse=False))
        assert caret_line() == "second dragon"  # and on from there

        panel._find = FindState(term="dragon", forward=True)
        come_back()
        search(lambda: panel._find_again(reverse=False))
        assert caret_line() == ""  # nothing past the bottom
        search(lambda: panel._find_again(reverse=True))
        assert caret_line() == "third dragon"
    finally:
        panel.app = None
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


@pytest.mark.parametrize("connects", [True, False])
def test_the_window_tells_packs_the_mud_connected_only_once_it_has(frame, monkeypatch, tmp_path,
                                                                   connects):
    # Packs are ready before the connection opens, and hear the MUD connected once it has:
    # what a pack sends on connect reaches the MUD, and a connection that fails is never
    # announced to them.
    import asyncio

    from genericmud.packs import PackStore
    from genericmud.ui import session_connection, session_panel
    from tests.helpers import RecordingBackend

    store = PackStore(tmp_path / "store")
    source = tmp_path / "pack.xml"
    source.write_text(
        "<muclient><plugin id='hooks' name='hooks'/><script><![CDATA[\n"
        "function OnPluginConnect() Note('the pack heard it') Send('hello mud') end\n"
        "]]></script></muclient>",
        encoding="latin-1",
    )
    store.install(source, world="Test", trust=True)
    backend = RecordingBackend()

    class _Connection:
        sent: list[str] = []

        def __init__(self) -> None:
            self.connected = False
            self.text_codec = None
            self._on_event = None
            self.auto_reconnect = False
            self.on_status = None

        def peer_address(self) -> str:
            return ""

        def configure_reconnect(self, enabled, interval) -> None:
            self.auto_reconnect = enabled

        def start_reconnect(self, detail: str = "") -> bool:
            return False  # this test exercises one-shot startup, not automatic recovery

        def suppress_reconnect(self, *_args) -> None:
            pass

        def withdraw_remote(self, *_args) -> None:
            pass

        def set_target_provider(self, _provider) -> None:
            self.target_provider = _provider

        async def connect(self, _host, _port, tls=False) -> None:
            if not connects:
                raise OSError("Connection refused")
            self.connected = True

        def send_line(self, text: str) -> None:
            if not self.connected:
                raise ConnectionError("not connected")
            _Connection.sent.append(text)

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    monkeypatch.setattr(session_connection, "MudConnection", _Connection)
    monkeypatch.setattr(session_connection, "make_voice_backend", lambda: backend)
    monkeypatch.setattr(session_connection, "make_sound_backend", lambda **_kwargs: None)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(
        frame, loop, {}, World("Test", "mud.example", 4000), packs=store
    )
    panel._prefs.auto_reconnect = False
    try:
        loop.run_until_complete(panel._start_inner())
        if connects:
            assert _Connection.sent == ["hello mud"]
            assert backend.spoken.count("the pack heard it") == 1
        else:
            assert _Connection.sent == []
            assert "the pack heard it" not in backend.spoken
    finally:
        panel.app = None
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_the_world_in_front_is_the_selected_tab_while_genericmud_is(frame, tmp_path, monkeypatch):
    # Packs hear their world come to the front or go behind, as MUSHclient tells them: the
    # world in front is the selected tab, while genericMud's window, or a dialog of its own,
    # is the active one.
    import asyncio

    from genericmud.ui import main_window, session_panel
    from tests.helpers import RecordingBackend

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(main_window, "make_voice_backend", RecordingBackend)
    monkeypatch.setattr(main_window, "make_diagnostic_log", lambda: None)

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    told: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        session_panel.SessionPanel, "set_focused",
        lambda panel, focused: told.append((panel.world.name, focused)),
    )
    in_front = [True]
    loop = asyncio.new_event_loop()
    main = main_window.GenericMudFrame(loop, {})
    monkeypatch.setattr(main, "_world_in_front", lambda: in_front[0])
    try:
        main.open_session(World("One", "one.example", 4000))
        main.open_session(World("Two", "two.example", 4000))
        assert told[-2:] == [("One", False), ("Two", True)]
        told.clear()
        main._switch_session(0)
        assert told == [("One", True), ("Two", False)]
        told.clear()
        in_front[0] = False  # another program came to the front
        main._update_focus()
        assert told == [("One", False), ("Two", False)]
    finally:
        main.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_a_session_tells_its_packs_each_change_in_front_once(frame, monkeypatch):
    import asyncio

    from genericmud.ui import session_panel

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("Test", "mud.example", 4000))

    class _App:
        heard: list[bool] = []

        def on_focus_changed(self, focused: bool) -> None:
            _App.heard.append(focused)

    try:
        panel.app = _App()
        for focused in (True, True, False, True):
            panel.set_focused(focused)
        loop.run_until_complete(asyncio.sleep(0))
        assert _App.heard == [True, False, True]
    finally:
        panel.app = None
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_genericmud_is_in_front_while_it_is_the_active_program(frame, tmp_path, monkeypatch):
    # A native message box is no window of ours to wx, but genericMud is still the program in
    # front, as MUSHclient's own dialogs leave its world in front. A pack's notepad window
    # puts the world behind, as a notepad does in MUSHclient.
    import asyncio

    from genericmud.ui import main_window
    from tests.helpers import RecordingBackend

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(main_window, "make_voice_backend", RecordingBackend)
    monkeypatch.setattr(main_window, "make_diagnostic_log", lambda: None)

    class _Notepad:
        pass

    monkeypatch.setattr(main_window, "PackNotepadFrame", _Notepad)
    active_program = [True]
    monkeypatch.setattr(wx.GetApp(), "IsActive", lambda: active_program[0])
    loop = asyncio.new_event_loop()
    main = main_window.GenericMudFrame(loop, {})
    try:
        monkeypatch.setattr(wx, "GetActiveWindow", lambda: None)  # a native message box
        assert main._world_in_front()
        monkeypatch.setattr(wx, "GetActiveWindow", lambda: main)
        assert main._world_in_front()
        monkeypatch.setattr(wx, "GetActiveWindow", lambda: _Notepad())
        assert not main._world_in_front()
        monkeypatch.setattr(wx, "GetActiveWindow", lambda: main)
        active_program[0] = False  # another program is in front
        assert not main._world_in_front()
    finally:
        main.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_the_sounds_folder_says_what_blank_means(frame):
    # After installing a soundpack the box was blank and nothing said why, which read as
    # "this world has no sounds". Blank means the pack plays its own.
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame)
    try:
        children = list(dialog.GetChildren())
        label = children[children.index(dialog._sounds) - 1]
        assert isinstance(label, wx.StaticText)  # still the label NVDA names the box by
        assert label.GetLabel() == "So&unds folder (blank uses the soundpack's own sounds):"
        assert dialog._sounds.GetValue() == ""
    finally:
        dialog.Destroy()


def test_the_world_dialog_prefills_saves_and_moves_a_stored_login(frame, tmp_path):
    from genericmud.config.worlds import World
    from genericmud.session.credentials import PlaintextCredentialStore
    from genericmud.ui.world_dialog import WorldDialog

    store = PlaintextCredentialStore(tmp_path / "c.json")
    store.set("Old", "hero", "secret")
    dialog = WorldDialog(frame, World("Old", "h.example", 4000), credentials=store)
    try:
        _accept(dialog)  # EndModal on a dialog that was never shown
        # Pre-filled rather than blank, so leaving it alone can't mean "forget my password".
        assert dialog._username.GetValue() == "hero"
        assert dialog._password_value() == "secret"
        dialog._name.SetValue("New")  # a rename must move the login with the world
        dialog._on_ok(wx.CommandEvent())
        assert store.get("New") == ("hero", "secret")
        assert store.get("Old") is None
    finally:
        dialog.Destroy()


def test_a_soundpack_world_on_another_server_gets_no_saved_login(frame, tmp_path):
    # Logins are kept by world name. A pack whose world merely shares a saved world's name
    # must not be handed that login, and renaming it must not take the original's login away.
    from genericmud.config.worlds import World
    from genericmud.session.credentials import PlaintextCredentialStore
    from genericmud.ui.world_dialog import WorldDialog

    store = PlaintextCredentialStore(tmp_path / "c.json")
    store.set("Erion", "hero", "secret")
    dialog = WorldDialog(
        frame,
        World("Erion", "pack.example", 4000),
        credentials=store,
        prefill_login=False,
    )
    try:
        assert dialog._username.GetValue() == ""
        assert dialog._password_value() == ""
        dialog._name.SetValue("Erion pack")
        _accept(dialog)
        assert store.get("Erion") == ("hero", "secret")
        assert store.get("Erion pack") is None
    finally:
        dialog.Destroy()


def test_a_login_the_store_refuses_keeps_the_dialog_open_and_says_why(frame, monkeypatch):
    from genericmud.config.worlds import World
    from genericmud.ui.world_dialog import WorldDialog

    class LockedStore:
        def get(self, world):
            return None

        def set(self, world, username, password):
            raise RuntimeError("the keychain is locked")

        def delete(self, world):
            pass

    told: list[str] = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *_args: told.append(text))
    dialog = WorldDialog(frame, World("gw", "h.example", 4000), credentials=LockedStore())
    ended: list[int] = []
    dialog.EndModal = ended.append
    try:
        dialog._username.SetValue("hero")
        dialog._password.SetValue("secret")
        dialog._on_ok(None)
        assert ended == []
        assert told and "the keychain is locked" in told[0]
    finally:
        dialog.Destroy()


def test_a_world_dialog_note_comes_first_and_labels_no_control(frame):
    # NVDA reads a dialog's text that labels no control as the dialog opens.
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame, note="The pack is in. Press Enter & connect.")
    plain = WorldDialog(frame)
    try:
        children = list(dialog.GetChildren())
        assert children[0] is dialog._note
        assert dialog._note.GetLabelText() == "The pack is in. Press Enter & connect."
        assert isinstance(children[1], wx.StaticText)  # the Name label, then the Name box
        assert children[2] is dialog._name
        assert plain._note is None
    finally:
        dialog.Destroy()
        plain.Destroy()


def test_installing_a_pack_with_its_own_sounds_says_the_folder_can_stay_blank(
    frame, monkeypatch, tmp_path
):
    import asyncio
    from types import SimpleNamespace

    from genericmud.ui import main_window, saved_worlds
    from tests.helpers import RecordingBackend

    monkeypatch.setenv("HOME", str(tmp_path))  # the frame reads and writes its config
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(main_window, "make_voice_backend", RecordingBackend)
    monkeypatch.setattr(main_window, "make_diagnostic_log", lambda: None)
    shown: list[dict] = []

    class _Dialog:
        def __init__(self, _parent, **kwargs):
            shown.append(kwargs)

        def ShowModal(self):
            return wx.ID_CANCEL

        def Destroy(self):
            pass

    loop = asyncio.new_event_loop()
    main = main_window.GenericMudFrame(loop, {})
    try:
        # The pack's sounds are found already; the note explains why the folder can stay blank.
        monkeypatch.setattr(saved_worlds, "WorldDialog", _Dialog)
        monkeypatch.setattr(main, "_pack_bundles_sounds", lambda _result: True)
        pack = SimpleNamespace(id="sc", name="Star Conquest", dialect="vipmud")
        main._finish_setup(
            SimpleNamespace(manifest=pack, world=World("Star Conquest", "squidsoft.net", 7777))
        )
        assert shown[0]["title"] == "Finish Setting Up"
        assert shown[0]["show_connect"] is True  # the same choice New World offers
        assert "Star Conquest soundpack is installed, with its own sounds" in shown[0]["note"]
        assert "can stay blank" in shown[0]["note"]
    finally:
        main.Destroy()
        loop.close()


def test_revealing_the_password_keeps_what_was_typed(frame, tmp_path):
    from genericmud.config.worlds import World
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame, World("W", "h.example", 4000))
    try:
        assert dialog._password.IsShown() and not dialog._password_plain.IsShown()
        dialog._password.SetValue("hunter2")
        dialog._reveal.SetValue(True)
        dialog._on_reveal(wx.CommandEvent())
        assert dialog._password_plain.IsShown() and not dialog._password.IsShown()
        assert dialog._password_value() == "hunter2"
        # Typing while revealed, then hiding again, must keep what was typed.
        dialog._password_plain.SetValue("hunter3")
        dialog._reveal.SetValue(False)
        dialog._on_reveal(wx.CommandEvent())
        assert dialog._password_value() == "hunter3"
    finally:
        dialog.Destroy()


def test_clearing_both_login_fields_forgets_the_stored_login(frame, tmp_path):
    from genericmud.config.worlds import World
    from genericmud.session.credentials import PlaintextCredentialStore
    from genericmud.ui.world_dialog import WorldDialog

    store = PlaintextCredentialStore(tmp_path / "c.json")
    store.set("Gone", "hero", "secret")
    dialog = WorldDialog(frame, World("Gone", "h.example", 4000), credentials=store)
    try:
        _accept(dialog)
        dialog._username.SetValue("")
        dialog._password.SetValue("")
        dialog._password_plain.SetValue("")
        dialog._on_ok(wx.CommandEvent())
        assert store.get("Gone") is None  # blank means forget, not "keep the old one"
    finally:
        dialog.Destroy()


def test_a_new_world_starts_on_no_auto_connect(frame):
    # With the login boxes empty there is nothing to send, so a new world must not offer to
    # send one; Automatic is a deliberate switch once a login has been stored.
    from genericmud.ui.world_dialog import WorldDialog

    dialog = WorldDialog(frame)
    try:
        chosen = dialog._connect.GetStringSelection()
        assert chosen.startswith("No auto-connect")
    finally:
        dialog.Destroy()


def test_the_copy_box_opens_with_the_whole_line_selected_and_copies_a_part(frame):
    from genericmud.ui import output_dialogs

    line = "Zugg tells you, the code is 4521"
    dialog = output_dialogs.CopyLineDialog(frame, line)
    try:
        assert dialog._line.GetValue() == line
        assert dialog._line.GetStringSelection() == line  # Enter alone copies all of it
        assert dialog.chosen() == line
        dialog._line.SetSelection(28, 32)
        assert dialog.chosen() == "4521"
        dialog._line.SetSelection(0, 0)  # nothing selected is the whole line again
        assert dialog.chosen() == line
    finally:
        dialog.Destroy()


@pytest.mark.parametrize(
    ("answer", "clipboard_free", "copied", "said"),
    [
        (wx.ID_OK, True, ["A wolf howls"], ["Copied"]),
        (wx.ID_OK, False, ["A wolf howls"], ["The clipboard is busy; try again."]),
        (wx.ID_CANCEL, True, [], []),
    ],
)
def test_the_copy_box_fills_the_clipboard_and_says_so(
    frame, monkeypatch, answer, clipboard_free, copied, said
):
    import asyncio

    from genericmud.bridge import protocol
    from genericmud.ui import output_box, output_dialogs, session_panel

    async def no_session(_panel):
        return None

    monkeypatch.setattr(session_panel.SessionPanel, "_start", no_session)
    monkeypatch.setattr(output_dialogs.CopyLineDialog, "ShowModal", lambda _self: answer)
    clipboard: list[str] = []

    def set_clipboard(text: str) -> bool:
        clipboard.append(text)
        return clipboard_free

    monkeypatch.setattr(output_box, "_set_clipboard_text", set_clipboard)
    spoken: list[str] = []
    frame.announce = spoken.append  # the real window speaks through its announcer
    loop = asyncio.new_event_loop()
    panel = session_panel.SessionPanel(frame, loop, {}, World("Test", "mud.example", 4000))
    try:
        panel._handle_message(protocol.copy_line("A wolf howls"))
        assert clipboard == copied
        assert spoken == said
    finally:
        del frame.announce
        panel.Destroy()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


# --- MUD data rules (the Automation Manager's sixth category) ---


def test_the_mud_data_editor_round_trips_a_rule(frame, tmp_path):
    from genericmud.packs.user_rules import UserWatch
    from genericmud.ui import rule_editors

    rule = UserWatch(name="Char.Vitals.hp", only_changes=False, speak="${value} health")
    dialog = rule_editors.DataRuleEditorDialog(frame, tmp_path, rule)
    try:
        assert dialog.result() == rule
        assert dialog._only_changes.GetValue() is False
    finally:
        dialog.Destroy()


def test_the_manager_offers_mud_data_sixth_and_makes_a_rule(frame, tmp_path, monkeypatch):
    import types

    from genericmud.packs.user_rules import UserWatch
    from genericmud.ui import automation_manager, rule_editors

    panel = types.SimpleNamespace(
        world=World("Test", "mud.example", 4000),
        app=types.SimpleNamespace(user_rules_dir=lambda: tmp_path),
        variable_snapshot=None,
        _keymap={},
    )
    monkeypatch.setattr(rule_editors.DataRuleEditorDialog, "ShowModal", lambda _editor: wx.ID_OK)
    manager = automation_manager.AutomationManagerDialog(frame, panel)
    try:
        assert manager._category.GetString(5).startswith("MUD data")
        rule = UserWatch(name="Char.Vitals.hp", speak="${value}")
        assert manager._edit_rule("data", rule) == rule
        told: list[str] = []
        monkeypatch.setattr(wx, "MessageBox", lambda text, *_args: told.append(text))
        answers = iter([wx.ID_OK, wx.ID_CANCEL])
        monkeypatch.setattr(
            rule_editors.DataRuleEditorDialog, "ShowModal", lambda _e: next(answers)
        )
        assert manager._edit_rule("data", UserWatch(name="")) is None  # a name is required
        assert told and "the name of a value the MUD sends" in told[0]
    finally:
        manager.Destroy()


def _aged_rows():
    from genericmud.automation.variables import list_variables

    return list_variables(
        {"Char.Vitals": {"hp": 90}, "gmcp.Char.Vitals": {"hp": 90}, "Room.Info": {"num": 7},
         "gmcp.Room.Info": {"num": 7}},
        {"target": "orc"},
        arrivals={"char.vitals": 95.0, "room.info": 40.0},
        now=100.0,
    )


def test_variables_most_recent_first_says_how_long_ago(frame):
    from genericmud.ui.variables_dialog import VariablesDialog

    dialog = VariablesDialog(frame, _aged_rows, world_name="Aard")
    try:
        dialog._recent.SetValue(True)
        dialog._populate()
        rows = [dialog._list.GetString(index) for index in range(dialog._list.GetCount())]
        assert rows == [
            "Char.Vitals.hp, 90, GMCP, 5 seconds ago",
            "Room.Info.num, 7, GMCP, 1 minute ago",
            "target, orc, script",
        ]
    finally:
        dialog.Destroy()


def test_watch_this_makes_a_rule_for_a_mud_value_but_not_a_script_one(frame):
    from genericmud.ui.variables_dialog import VariablesDialog

    watched: list[str] = []
    dialog = VariablesDialog(
        frame, _aged_rows, world_name="Aard",
        on_watch=lambda _parent, name: watched.append(name),
    )
    try:
        assert dialog._watch is not None and dialog._watch.IsEnabled()
        dialog._on_watch_selected(None)
        assert watched == ["Char.Vitals.hp"]
        dialog._list.SetSelection(dialog._list.GetCount() - 1)  # the script value
        dialog._show_details()
        assert not dialog._watch.IsEnabled()
    finally:
        dialog.Destroy()


def test_typing_while_it_retries_by_itself_says_still_connecting_instead_of_asking(
    frame, monkeypatch
):
    # Automatic reconnection keeps trying for as long as the MUD is down. "Reconnect now?"
    # during that time could only ever be answered with "Still connecting", so it is said
    # straight away, and what was typed stays in the box for when the link is back.
    import asyncio

    from genericmud.transport.connection import MudConnection
    from genericmud.ui import session_panel

    asked: list[str] = []
    monkeypatch.setattr(
        session_panel.SessionPanel, "_prompt_reconnect",
        lambda panel: asked.append(panel.input.GetValue()),
    )
    panel, loop = _question_panel(frame, monkeypatch)
    posted: list[dict] = []
    panel._post = posted.append
    panel.app = object()  # _reconnect only needs there to be one
    panel._connection = MudConnection()
    panel._connection._reconnect_task = loop.create_future()  # the retries are running
    panel._connect_finished = True
    try:
        panel.input.SetValue("look")
        panel._on_send(None)
        loop.run_until_complete(asyncio.sleep(0.01))  # the loop's turn
        assert asked == []
        assert [message.get("text") for message in posted] == ["* Still connecting to Test"]
        assert panel.input.GetValue() == "look"
    finally:
        panel.app = None
        panel._connection._reconnect_task = None
        _close_question_panel(panel, loop)


def test_a_new_timer_opens_on_every_so_often_and_switches_fields_by_kind(frame):
    from genericmud.packs.user_rules import UserTimer
    from genericmud.ui.rule_editors import TimerEditorDialog

    dialog = TimerEditorDialog(frame, UserTimer())
    try:
        assert dialog._kind.GetSelection() == 0  # "Every so often", not a daily time
        assert dialog._every.IsEnabled() and not dialog._at.IsEnabled()
        dialog._kind.SetSelection(1)
        dialog._on_kind()
        assert dialog._at.IsEnabled() and not dialog._every.IsEnabled()
    finally:
        dialog.Destroy()


def test_a_timer_with_no_schedule_is_refused_with_the_dialog_open(frame):
    from genericmud.packs.user_rules import UserTimer
    from genericmud.ui.rule_editors import TimerEditorDialog

    dialog = TimerEditorDialog(frame, UserTimer(send="drink water"))
    try:
        refusal = dialog._refusal()
        assert refusal is not None
        message, widget = refusal
        assert "number of seconds" in message
        assert widget is dialog._every

        dialog._kind.SetSelection(1)
        dialog._on_kind()
        dialog._at.SetValue("25:99")
        refusal = dialog._refusal()
        assert refusal is not None and "03:00" in refusal[0]

        dialog._at.SetValue("03:00")
        assert dialog._refusal() is None
        assert dialog.result().at == "03:00"
        assert dialog.result().every == 0.0  # one shape or the other, never both
    finally:
        dialog.Destroy()


def test_a_daily_timer_cannot_keep_an_interval_in_its_pocket(frame):
    # "Once a day at noon" with 30 left in the Every box used to save both, and fired every 30
    # seconds while listing as a daily timer.
    from genericmud.packs.user_rules import UserTimer
    from genericmud.ui.rule_editors import TimerEditorDialog

    dialog = TimerEditorDialog(frame, UserTimer(send="backup", every=30, at="", one_shot=False))
    try:
        dialog._kind.SetSelection(1)
        dialog._on_kind()
        dialog._at.SetValue("12:00")
        assert dialog._refusal() is None
        saved = dialog.result()
        assert (saved.at, saved.every) == ("12:00", 0.0)
    finally:
        dialog.Destroy()


def test_the_timer_editor_keeps_its_group(frame):
    from genericmud.packs.user_rules import UserTimer
    from genericmud.ui.rule_editors import TimerEditorDialog

    dialog = TimerEditorDialog(frame, UserTimer(send="look", every=5, group="combat"))
    try:
        assert dialog._group.GetValue() == "combat"
        assert dialog.result().group == "combat"
        dialog._group.SetValue("movement")
        assert dialog.result().group == "movement"
    finally:
        dialog.Destroy()


def test_the_timer_editor_refuses_a_label_another_timer_has(frame):
    from genericmud.packs.user_rules import UserTimer
    from genericmud.ui.rule_editors import TimerEditorDialog

    dialog = TimerEditorDialog(frame, UserTimer(send="look", every=5), labels={"drink"})
    try:
        dialog._label.SetValue("drink")
        refusal = dialog._refusal()
        assert refusal is not None
        assert "already called" in refusal[0]
        assert refusal[1] is dialog._label
        dialog._label.SetValue("drink-water")
        assert dialog._refusal() is None
    finally:
        dialog.Destroy()


def test_the_order_field_refuses_words_and_keeps_the_dialog_open(frame, tmp_path):
    from genericmud.packs.user_rules import UserTrigger
    from genericmud.ui.rule_editors import TriggerEditorDialog

    dialog = TriggerEditorDialog(frame, tmp_path, UserTrigger(pattern="backup", send="look"))
    try:
        dialog._order.SetValue("1o")
        refusal = dialog._refusal()
        assert refusal is not None
        message, widget = refusal
        assert "whole number" in message and "1o" in message
        assert widget is dialog._order
        assert dialog._order.GetValue() == "1o"  # what was typed is still there

        dialog._order.SetValue("20")
        assert dialog._refusal() is None
        dialog._order.SetValue("")
        assert dialog._refusal() is None  # empty means the default
        assert dialog._order_value(dialog._order) == 100
    finally:
        dialog.Destroy()

def test_the_interrupt_switches_are_named_for_a_screen_reader(frame, tmp_path):
    # Every control needs a name of its own for a screen reader to read; these three
    # checkboxes were given only a label, so the name a reader would announce was empty.
    from genericmud.packs.user_rules import UserAlias, UserTimer, UserTrigger
    from genericmud.ui.rule_editors import AliasEditorDialog, TimerEditorDialog, TriggerEditorDialog

    dialogs = [
        TriggerEditorDialog(frame, tmp_path, UserTrigger(pattern="backup")),
        AliasEditorDialog(frame, UserAlias(pattern="sh")),
        TimerEditorDialog(frame, UserTimer(label="tick", every=30)),
    ]
    try:
        for dialog in dialogs:
            spoken = dialog._interrupt.GetLabel().replace("&", "")
            assert dialog._interrupt.GetName() == spoken
    finally:
        for dialog in dialogs:
            dialog.Destroy()
