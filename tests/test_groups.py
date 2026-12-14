"""Groups: switching a set of rules together.

"Turn all the combat rules off" is one call in MUSHclient -- EnableGroup -- and it is the reason
to put a name on a set of rules at all. A group is a name the rules share; membership is read
from the rules when it is asked for, so a reload cannot leave a group pointing at rules that no
longer exist.
"""

from __future__ import annotations

import pytest

from genericmud.automation.engine import AutomationEngine
from genericmud.model.buffer import Line
from genericmud.packs import user_rules
from genericmud.packs.user_rules import (
    UserAlias,
    UserKey,
    UserRules,
    UserTimer,
    UserTrigger,
    UserWatch,
    load_rules,
    save_rules,
)
from genericmud.scripting.api import ScriptApi
from tests.helpers import RecordingSink


def _world(tmp_path, *, triggers=(), aliases=()) -> tuple[RecordingSink, AutomationEngine]:
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    user_rules.register_rules(
        api, UserRules(triggers=list(triggers), aliases=list(aliases))
    )
    return sink, engine


def test_a_group_switches_every_rule_in_it(tmp_path):
    sink, engine = _world(
        tmp_path,
        triggers=[
            UserTrigger(pattern="backup one", send="say one", group="combat"),
            UserTrigger(pattern="backup two", send="say two", group="combat"),
            UserTrigger(pattern="backup three", send="say three", group="other"),
        ],
    )
    assert engine.set_group_enabled("combat", False) == 2
    for line in ("Starting backup one", "Starting backup two", "Starting backup three"):
        engine.process_line(Line(line))
    assert sink.sent == ["say three"]  # only the rule outside the group


def test_a_group_can_be_switched_back_on(tmp_path):
    sink, engine = _world(
        tmp_path,
        triggers=[UserTrigger(pattern="backup", send="look", group="combat")],
    )
    engine.set_group_enabled("combat", False)
    engine.process_line(Line("Starting database backup."))
    assert sink.sent == []
    assert engine.set_group_enabled("combat", True) == 1
    engine.process_line(Line("Starting database backup."))
    assert sink.sent == ["look"]


def test_a_group_covers_aliases_too(tmp_path):
    sink, engine = _world(
        tmp_path,
        aliases=[
            UserAlias(pattern="sh *", send="shoot ${1}", group="combat"),
            UserAlias(pattern="heal", send="cast heal", group="survival"),
        ],
    )
    assert engine.set_group_enabled("combat", False) == 1
    assert engine.process_input("sh goblin") == ["sh goblin"]  # falls through, untouched
    engine.process_input("heal")
    assert sink.sent == ["cast heal"]


def test_a_group_nothing_belongs_to_says_zero_and_is_not_an_error(tmp_path):
    _sink, engine = _world(tmp_path)
    assert engine.set_group_enabled("nothing-here", False) == 0
    assert engine.set_group_enabled("", False) == 0  # a blank group switches nothing


def test_a_rule_without_a_group_is_never_switched_by_one(tmp_path):
    sink, engine = _world(
        tmp_path,
        triggers=[UserTrigger(pattern="backup", send="look")],
    )
    engine.set_group_enabled("combat", False)
    engine.process_line(Line("Starting database backup."))
    assert sink.sent == ["look"]


def test_lua_can_switch_a_group(tmp_path):
    pytest.importorskip("lupa")
    from genericmud.scripting.lua_runtime import LuaPackRuntime

    _sink, engine = _world(
        tmp_path, triggers=[UserTrigger(pattern="backup", send="look", group="combat")]
    )
    runtime = LuaPackRuntime(ScriptApi(engine, source="probe"))
    runtime.run_source('mud.set_group_enabled("combat", false)')
    assert engine.set_group_enabled("combat", False) == 1  # still one rule in the group


def test_the_group_survives_a_saved_rules_file(tmp_path):
    save_rules(
        tmp_path,
        UserRules(
            triggers=[UserTrigger(pattern="a", group="combat")],
            aliases=[UserAlias(pattern="b", group="movement")],
        ),
    )
    loaded = load_rules(tmp_path)
    assert loaded.triggers[0].group == "combat"
    assert loaded.aliases[0].group == "movement"


def test_the_list_says_which_group_a_rule_is_in():
    pytest.importorskip("wx")
    from genericmud.ui.automation_manager import _rule_summary

    summary = _rule_summary("trigger", UserTrigger(pattern="backup", group="combat", send="x"))
    assert "(group combat)" in summary


def test_a_rule_disabled_in_the_file_can_be_switched_on_by_its_group(tmp_path):
    # A rule the file says is off used to be left out of the engine entirely, so nothing could
    # ever switch it back on: no group, no label, no script. It is registered off instead.
    sink, engine = _world(
        tmp_path,
        triggers=[
            UserTrigger(pattern="potion", send="drink potion", enabled=False, group="combat")
        ],
    )
    engine.process_line(Line("potion"))
    assert sink.sent == []  # off is off

    assert engine.set_group_enabled("combat", True) == 1
    engine.process_line(Line("potion"))
    assert sink.sent == ["drink potion"]


def test_a_disabled_rule_with_a_label_can_be_switched_on_by_name(tmp_path):
    sink, engine = _world(
        tmp_path,
        triggers=[UserTrigger(pattern="potion", send="drink potion", enabled=False, label="drink")],
    )
    engine.process_line(Line("potion"))
    assert sink.sent == []
    assert engine.set_enabled("drink", True) is True
    engine.process_line(Line("potion"))
    assert sink.sent == ["drink potion"]


def test_a_disabled_alias_is_registered_off_and_asks_for_nothing(tmp_path):
    sink, engine = _world(
        tmp_path,
        aliases=[UserAlias(pattern="kk", send="kill orc", enabled=False, group="combat")],
    )
    assert engine.process_input("kk") == ["kk"]  # off: it falls through to the MUD untouched
    assert engine.set_group_enabled("combat", True) == 1
    assert engine.process_input("kk") == []  # the alias takes it now
    assert sink.sent == ["kill orc"]
# --- hotkeys and MUD data rules are rules too, so they join a group as well ------------------


def test_a_group_switches_a_hotkey_off_and_on():
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    fired: list[str] = []
    api = ScriptApi(engine, source=user_rules.SOURCE)
    api.add_key("f2", lambda _ctx: fired.append("f2"), group="combat")
    assert engine.press_key("f2") is True
    assert engine.set_group_enabled("combat", False) == 1
    assert engine.has_key("f2") is False  # the key belongs to the platform again
    assert engine.press_key("f2") is False
    assert engine.set_group_enabled("combat", True) == 1
    assert engine.press_key("f2") is True
    assert fired == ["f2", "f2"]


def test_a_switched_off_hotkey_falls_back_to_an_earlier_binding():
    # Two sources on one combo: switching the later one's group off must leave the combo to the
    # earlier owner, exactly as if the second had never bound it.
    engine = AutomationEngine(RecordingSink())
    fired: list[str] = []
    engine.add_key("f2", lambda _ctx: fired.append("first"), source="pack")
    engine.add_key("f2", lambda _ctx: fired.append("second"), source="user", group="combat")
    engine.press_key("f2")
    assert fired == ["second"]
    engine.set_group_enabled("combat", False)
    engine.press_key("f2")
    assert fired == ["second", "first"]
    engine.set_group_enabled("combat", True)
    engine.press_key("f2")
    assert fired == ["second", "first", "second"]


def test_a_group_switches_a_mud_data_rule_off_and_on():
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    heard: list[tuple[str, object]] = []
    api = ScriptApi(engine, source=user_rules.SOURCE)
    api.add_data_watch(
        "Char.Vitals.hp", lambda name, value: heard.append((name, value)), group="combat"
    )
    engine.data_arrived("gmcp", "Char.Vitals.hp", 90)
    assert heard == [("Char.Vitals.hp", 90)]
    assert engine.set_group_enabled("combat", False) == 1
    engine.data_arrived("gmcp", "Char.Vitals.hp", 80)
    assert heard == [("Char.Vitals.hp", 90)]  # switched off for now
    assert engine.set_group_enabled("combat", True) == 1
    engine.data_arrived("gmcp", "Char.Vitals.hp", 70)
    assert heard == [("Char.Vitals.hp", 90), ("Char.Vitals.hp", 70)]


def test_switching_a_name_does_not_fall_over_a_bound_hotkey():
    # Hotkeys live in their own map and have no name to switch by; the sweep used to iterate
    # that map's keys and ask a plain string for its name.
    engine = AutomationEngine(RecordingSink())
    engine.add_key("f2", lambda _ctx: None, source="pack")
    assert engine.set_enabled("nothing-by-that-name", False) is False


def test_a_hotkey_and_a_data_rule_carry_their_group_from_the_rules_file(tmp_path):
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    user_rules.register_rules(
        api,
        UserRules(
            keys=[UserKey(key="f2", speak="health", group="combat")],
            watches=[UserWatch(name="Char.Vitals.hp", speak="${value}", group="combat")],
        ),
    )
    assert engine.set_group_enabled("combat", False) == 2
    assert engine.has_key("f2") is False


def test_the_group_on_a_hotkey_and_a_data_rule_survives_a_saved_file(tmp_path):
    save_rules(
        tmp_path,
        UserRules(
            keys=[UserKey(key="f2", group="combat")],
            watches=[UserWatch(name="Char.Vitals.hp", group="combat")],
        ),
    )
    loaded = load_rules(tmp_path)
    assert loaded.keys[0].group == "combat"
    assert loaded.watches[0].group == "combat"


def test_the_list_says_which_group_a_hotkey_or_data_rule_is_in():
    pytest.importorskip("wx")
    from genericmud.ui.automation_manager import _rule_summary

    hotkey = _rule_summary("key", UserKey(key="f2", speak="health", group="combat"))
    assert "(group combat)" in hotkey
    data = _rule_summary(
        "data", UserWatch(name="Char.Vitals.hp", speak="${value}", group="combat")
    )
    assert "(group combat)" in data
    timer = _rule_summary("timer", UserTimer(every=5, send="look", group="combat"))
    assert "(group combat)" in timer


# --- what a script switched shows where the rule is edited ----------------------------------


def test_the_engine_answers_a_rules_live_state_by_name():
    engine = AutomationEngine(RecordingSink())
    api = ScriptApi(engine, source=user_rules.SOURCE)
    api.add_trigger("backup", lambda _ctx: None, name="backup-watch", group="combat")
    api.add_alias("sh *", lambda _ctx: None, name="shoot", group="combat")
    api.add_named_timer("tick", 5, lambda: None, every=5)
    assert engine.is_rule_enabled("trigger", "backup-watch") is True
    assert engine.is_rule_enabled("timer", "tick") is True
    assert engine.set_enabled("backup-watch", False) is True
    assert engine.is_rule_enabled("trigger", "backup-watch") is False
    assert engine.is_rule_enabled("alias", "shoot") is True  # the name, not the group, was used
    engine.set_group_enabled("combat", False)
    assert engine.is_rule_enabled("alias", "shoot") is False
    assert engine.set_timer_enabled("tick", False) is True
    assert engine.is_rule_enabled("timer", "tick") is False


def test_a_rule_the_engine_never_had_answers_nothing():
    # Disabled in the file, or a name that was never registered: the file copy stays the truth.
    engine = AutomationEngine(RecordingSink())
    assert engine.is_rule_enabled("trigger", "not-registered") is None
    assert engine.is_rule_enabled("trigger", "") is None
    assert engine.is_rule_enabled("nonsense", "x") is None


def test_a_hotkey_and_a_data_rule_answer_by_their_own_binding():
    engine = AutomationEngine(RecordingSink())
    api = ScriptApi(engine, source=user_rules.SOURCE)
    api.add_key("f2", lambda _ctx: None, group="combat")
    api.add_data_watch("Char.Vitals.hp", lambda _n, _v: None, group="combat")
    # A pack can bind the same combo; the user's binding is the one the manager shows.
    engine.add_key("f2", lambda _ctx: None, source="pack")
    assert engine.is_rule_enabled("key", "f2", source=user_rules.SOURCE) is True
    assert engine.is_rule_enabled("data", "gmcp.Char.Vitals.hp", source=user_rules.SOURCE) is True
    engine.set_group_enabled("combat", False)
    assert engine.is_rule_enabled("key", "f2", source=user_rules.SOURCE) is False
    assert engine.is_rule_enabled("data", "char.vitals.hp", source=user_rules.SOURCE) is False


def test_the_model_takes_the_engines_word_for_each_rule(tmp_path):
    engine = AutomationEngine(RecordingSink())
    rules = UserRules(
        triggers=[
            UserTrigger(pattern="a", send="look", label="watched"),
            UserTrigger(pattern="b", send="look"),  # unnamed: the file stays the truth
        ],
        aliases=[UserAlias(pattern="sh *", send="shoot ${1}", label="shoot", group="combat")],
        timers=[UserTimer(label="tick", every=5, send="look")],
        keys=[UserKey(key="f2", speak="health", group="combat")],
        watches=[UserWatch(name="Char.Vitals.hp", speak="${value}", group="combat")],
    )
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    user_rules.register_rules(api, rules)
    assert all(rule.enabled for rule in rules.triggers)
    engine.set_enabled("watched", False)
    engine.set_group_enabled("combat", False)
    engine.set_timer_enabled("tick", False)
    user_rules.apply_engine_state(rules, engine)
    assert [rule.enabled for rule in rules.triggers] == [False, True]
    assert rules.aliases[0].enabled is False
    assert rules.timers[0].enabled is False
    assert rules.keys[0].enabled is False
    assert rules.watches[0].enabled is False


def test_a_timer_the_player_never_named_is_still_answered_for(tmp_path):
    # An unnamed timer is registered under a name made from its schedule, and a script can
    # switch it by that name, so the manager has to be able to ask about the same name.
    engine = AutomationEngine(RecordingSink())
    rules = UserRules(timers=[UserTimer(every=30, send="look")])
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    user_rules.register_rules(api, rules)
    # The made-up name carries the timer's place, so two timers on one schedule stay apart.
    assert engine.set_timer_enabled("timer 30s #1", False) is True
    user_rules.apply_engine_state(rules, engine)
    assert rules.timers[0].enabled is False


# --- the rules a script made: the manager can list and switch them, not edit them --------------


def test_the_engine_lists_what_a_script_registered():
    engine = AutomationEngine(RecordingSink())
    from genericmud.scripting import rule_scripts, user_scripts

    source = f"{user_scripts.SOURCE_PREFIX}1"
    api = ScriptApi(engine, source=source)
    api.add_trigger("You see *", lambda _ctx: None)
    api.add_alias("sh *", lambda _ctx: None, name="shoot")
    api.add_key("f2", lambda _ctx: None)
    api.add_named_timer("tick", 5, lambda: None, every=5)
    api.add_data_watch("Char.Vitals.hp", lambda _name, _value: None)
    engine.add_trigger("a pack's line", lambda _ctx: None, source="erion")

    listed = engine.live_rules((user_scripts.SOURCE_PREFIX, rule_scripts.RULE_SOURCE))
    assert [(rule.kind, rule.name) for rule in listed] == [
        ("trigger", ""), ("alias", "shoot"), ("key", ""), ("timer", "tick"), ("data", ""),
    ]
    # The pattern as the script wrote it, not the wildcard translation the engine compiled.
    assert listed[0].summary == "You see *"
    assert listed[1].summary == "sh *"
    assert listed[3].summary == "every 5 seconds"
    assert listed[4].summary == "Char.Vitals.hp"
    assert all(rule.enabled for rule in listed)


def test_a_rule_from_a_rule_s_own_code_is_listed_too():
    engine = AutomationEngine(RecordingSink())
    from genericmud.scripting import rule_scripts, user_scripts

    api = ScriptApi(engine, source=rule_scripts.RULE_SOURCE)
    api.add_trigger("backup", lambda _ctx: None)
    listed = engine.live_rules((user_scripts.SOURCE_PREFIX, rule_scripts.RULE_SOURCE))
    assert [rule.summary for rule in listed] == ["backup"]


def test_a_script_s_rule_can_be_switched_off_and_on_by_its_handle():
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    from genericmud.scripting import user_scripts

    api = ScriptApi(engine, source=f"{user_scripts.SOURCE_PREFIX}1", base_dir=".")
    api.add_trigger("You feel better", lambda _ctx: sink.send("fired"))
    (rule,) = engine.live_rules((user_scripts.SOURCE_PREFIX,))
    assert engine.set_live_enabled(rule.handle, False) is True
    engine.process_line(Line("You feel better"))
    assert sink.sent == []
    assert engine.set_live_enabled(rule.handle, True) is True
    engine.process_line(Line("You feel better"))
    assert sink.sent == ["fired"]


def test_every_kind_a_script_can_register_can_be_switched():
    engine = AutomationEngine(RecordingSink())
    from genericmud.scripting import user_scripts

    api = ScriptApi(engine, source=f"{user_scripts.SOURCE_PREFIX}1")
    api.add_alias("sh *", lambda _ctx: None)
    api.add_key("f2", lambda _ctx: None)
    api.add_named_timer("tick", 5, lambda: None, every=5)
    api.add_data_watch("Char.Vitals.hp", lambda _name, _value: None)
    for rule in engine.live_rules((user_scripts.SOURCE_PREFIX,)):
        assert engine.set_live_enabled(rule.handle, False) is True, rule.kind
        assert engine.live_rules((user_scripts.SOURCE_PREFIX,))[
            [r.kind for r in engine.live_rules((user_scripts.SOURCE_PREFIX,))].index(rule.kind)
        ].enabled is False, rule.kind


def test_switching_a_rule_the_engine_no_longer_has_says_so():
    engine = AutomationEngine(RecordingSink())
    assert engine.set_live_enabled(object(), False) is False


def test_switching_a_rule_a_script_has_since_dropped_says_so():
    # The manager acts on the list it drew, so the engine has to say when a rule on it is gone,
    # or the button reports a switch that changed nothing.
    engine = AutomationEngine(RecordingSink())
    api = ScriptApi(engine, source="user-script:1")
    trigger = api.add_trigger("backup", lambda _ctx: None)
    api.add_key("f2", lambda _ctx: None)
    watch = api.add_data_watch("Char.Vitals.hp", lambda _name, _value: None)
    timer = api.add_named_timer("tick", 5, lambda: None, every=5)
    binding = engine.live_rules(("user-script:",))
    handles = [rule.handle for rule in binding]
    engine.remove_source("user-script:1")
    assert all(engine.set_live_enabled(handle, False) is False for handle in handles)
    assert len(handles) == 4 and trigger in handles and watch in handles and timer in handles


def test_a_script_can_name_and_group_the_rules_it_makes(tmp_path):
    # What the manager shows as "from your scripts" only reads well if a script can say what its
    # rules are called and which set they belong to, as MUSHclient's AddTriggerEx can.
    pytest.importorskip("lupa")
    from genericmud.scripting import user_scripts
    from genericmud.scripting.lua_runtime import LuaPackRuntime

    engine = AutomationEngine(RecordingSink())
    runtime = LuaPackRuntime(
        ScriptApi(engine, source=f"{user_scripts.SOURCE_PREFIX}1", base_dir=str(tmp_path))
    )
    runtime.run_source(
        '''
        mud.trigger("You feel better", function() end, {label="heal-watch", group="combat"})
        mud.alias("sh *", function() end, {label="shoot", group="combat"})
        mud.key("f2", function() end, {group="combat"})
        '''
    )
    listed = engine.live_rules((user_scripts.SOURCE_PREFIX,))
    assert [(rule.kind, rule.name, rule.group) for rule in listed] == [
        ("trigger", "heal-watch", "combat"),
        ("alias", "shoot", "combat"),
        ("key", "", "combat"),
    ]
    # And they are switchable the ways a rule's name and group are meant to be.
    assert engine.set_enabled("heal-watch", False) is True
    assert engine.is_rule_enabled("trigger", "heal-watch") is False
    assert engine.set_group_enabled("combat", False) == 3


def test_a_hotkey_and_a_data_rule_off_in_the_file_come_on_with_their_group(tmp_path):
    # Registered in the off state, as triggers, aliases and timers are, so a group a script
    # parked (and the manager then saved as off) can still be switched back on.
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    user_rules.register_rules(
        api,
        UserRules(
            keys=[UserKey(key="ctrl+shift+f9", send="flee", group="combat", enabled=False)],
            watches=[
                UserWatch(name="Char.Vitals.hp", send="say hp ${value}", group="combat",
                          only_changes=False, enabled=False)
            ],
        ),
    )
    engine.connected = True
    assert engine.has_key("ctrl+shift+f9") is False
    engine.data_arrived("gmcp", "Char.Vitals.hp", 90)
    assert sink.sent == []
    assert engine.set_group_enabled("combat", True) == 2
    assert engine.press_key("ctrl+shift+f9") is True
    engine.data_arrived("gmcp", "Char.Vitals.hp", 80)
    assert sink.sent == ["flee", "say hp 80"]


def test_a_hotkey_off_in_the_file_leaves_the_combo_to_a_pack_that_binds_it(tmp_path):
    engine = AutomationEngine(RecordingSink())
    fired: list[str] = []
    engine.add_key("f2", lambda _ctx: fired.append("pack"), source="pack")
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    user_rules.register_rules(api, UserRules(keys=[UserKey(key="f2", send="flee", enabled=False)]))
    engine.press_key("f2")
    assert fired == ["pack"]

# --- a world script's group switches, as MUSHclient's work ---


def _world_with_scripts(tmp_path, *, triggers=(), aliases=(), timers=()):
    """A world whose rules run scripts in its own MUSHclient space, as the app does."""
    from genericmud.scripting.rule_scripts import RuleScripts

    sink = RecordingSink()
    engine = AutomationEngine(sink)
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    api.scripts = RuleScripts(engine, str(tmp_path))
    user_rules.register_rules(
        api,
        UserRules(
            triggers=list(triggers), aliases=list(aliases), timers=list(timers)
        ),
    )
    return sink, engine, api


def test_a_world_scripts_enable_trigger_group_reaches_the_players_own_rules(tmp_path):
    # The reported bug: the alias ran, said "Fishing Disabled!", and the Fish trigger kept
    # firing because EnableTriggerGroup only looked at a soundpack's rules, not the player's.
    sink, engine, _api = _world_with_scripts(
        tmp_path,
        triggers=[UserTrigger(pattern="flag on the tipup springs up", send="pull", group="Fish")],
        aliases=[
            UserAlias(pattern="fishon", send='EnableTriggerGroup("Fish", 1)',
                      send_to="script"),
            UserAlias(pattern="fishoff", send='EnableTriggerGroup("Fish", 0)',
                      send_to="script"),
        ],
    )
    engine.process_line(Line("You notice that the flag on the tipup springs up!"))
    assert sink.sent == ["pull"]

    sink.sent.clear()
    engine.process_input("fishoff")
    engine.process_line(Line("You notice that the flag on the tipup springs up!"))
    assert sink.sent == []  # switched off, and it stays off for the next line

    engine.process_input("fishon")
    engine.process_line(Line("You notice that the flag on the tipup springs up!"))
    assert sink.sent == ["pull"]


def test_an_enable_trigger_group_leaves_an_alias_in_that_group_alone(tmp_path):
    # MUSHclient has one call per list; only EnableGroup reaches all of them.
    sink, engine = _world(
        tmp_path,
        triggers=[UserTrigger(pattern="backup", send="look", group="combat")],
        aliases=[UserAlias(pattern="sh *", send="shoot ${1}", group="combat")],
    )
    assert engine.set_group_enabled("combat", False, kind="trigger") == 1
    engine.process_input("sh goblin")
    engine.process_line(Line("Starting database backup."))
    assert sink.sent == ["shoot goblin"]  # the alias still worked; the trigger did not fire


def test_a_world_scripts_enable_alias_group_reaches_the_players_own_alias(tmp_path):
    sink, engine, _api = _world_with_scripts(
        tmp_path,
        aliases=[
            UserAlias(pattern="sh *", send="shoot ${1}", group="combat"),
            UserAlias(pattern="heal", send='EnableAliasGroup("combat", 0)', send_to="script"),
        ],
    )
    engine.process_input("sh goblin")
    assert sink.sent == ["shoot goblin"]

    engine.process_input("heal")
    assert engine.process_input("sh goblin") == ["sh goblin"]  # no longer an alias


def test_a_world_scripts_enable_timer_group_reaches_the_players_own_timer(tmp_path):
    from genericmud.packs.user_rules import timer_name

    timer = UserTimer(label="buffs", every=60, send="check buffs", group="Fish")
    _sink, engine, _api = _world_with_scripts(
        tmp_path,
        aliases=[UserAlias(pattern="fishoff", send='EnableTimerGroup("Fish", 0)',
                           send_to="script")],
        timers=[timer],
    )
    assert engine.is_rule_enabled("timer", timer_name(timer, 0)) is True
    engine.process_input("fishoff")
    assert engine.is_rule_enabled("timer", timer_name(timer, 0)) is False


def test_a_world_scripts_enable_trigger_reaches_a_named_rule_of_its_own(tmp_path):
    sink, engine, _api = _world_with_scripts(
        tmp_path,
        triggers=[
            UserTrigger(
                pattern="flag on the tipup springs up", send="pull", label="fish-flag"
            )
        ],
        aliases=[
            UserAlias(
                pattern="fishoff", send='EnableTrigger("fish-flag", 0)', send_to="script"
            )
        ],
    )
    line = Line("You notice that the flag on the tipup springs up!")
    engine.process_line(line)
    assert sink.sent == ["pull"]

    sink.sent.clear()
    engine.process_input("fishoff")
    engine.process_line(line)
    assert sink.sent == []


def test_an_enable_trigger_by_name_leaves_an_alias_of_that_name_alone(tmp_path):
    sink, engine = _world(
        tmp_path,
        triggers=[UserTrigger(pattern="backup", send="look", label="same")],
        aliases=[UserAlias(pattern="sh *", send="shoot ${1}", label="same")],
    )
    assert engine.set_enabled("same", False, kind="trigger") is True
    assert engine.is_rule_enabled("trigger", "same") is False
    assert engine.is_rule_enabled("alias", "same") is True
    engine.process_line(Line("Starting database backup."))
    engine.process_input("sh goblin")
    assert sink.sent == ["shoot goblin"]  # the alias still works, the trigger did not fire


def test_a_world_scripts_enable_timer_by_name_reaches_the_players_own_timer(tmp_path):
    from genericmud.packs.user_rules import timer_name

    timer = UserTimer(label="buffs", every=60, send="check buffs")
    _sink, engine, _api = _world_with_scripts(
        tmp_path,
        aliases=[
            UserAlias(pattern="stopbuffs", send='EnableTimer("buffs", 0)', send_to="script")
        ],
        timers=[timer],
    )
    assert engine.is_rule_enabled("timer", timer_name(timer, 0)) is True
    engine.process_input("stopbuffs")
    assert engine.is_rule_enabled("timer", timer_name(timer, 0)) is False


def test_a_soundpacks_group_switch_stays_inside_the_pack(tmp_path):
    # Only the world's own scripting space reaches the player's rules. A soundpack's world-level
    # script is the pack's script, and its plugins' calls stay in their plugin, as MUSHclient's do.
    from genericmud.scripting.mushclient_compat import MushclientPack

    sink, engine = _world(
        tmp_path,
        triggers=[
            UserTrigger(
                pattern="flag on the tipup springs up", send="pull", label="fish-flag"
            )
        ],
    )
    line = Line("You notice that the flag on the tipup springs up!")

    pack = MushclientPack(ScriptApi(engine, source="a-pack", base_dir=str(tmp_path)))
    pack._enable_trigger_group("Fish", 0)  # the pack's own world-level script
    engine.process_line(line)
    assert sink.sent == ["pull"]

    sink.sent.clear()
    pack._current_plugin = "a-plugin"
    pack._enable_trigger_group("Fish", 0)  # and one of its plugins
    engine.process_line(line)
    assert sink.sent == ["pull"]

    sink.sent.clear()
    pack._enable_trigger("fish-flag", 0)  # by name, from a plugin, reaches nothing of the player's
    engine.process_line(line)
    assert sink.sent == ["pull"]


# --- a world script reaches the player's own rules, and no pack's ---


def _a_pack_in_the_same_group(engine):
    """A native Lua pack, under its own source, with one of each switchable thing in "combat".

    Its trigger and alias are named "hit", the same name the player's rules use below, and its
    timer holds the name "pack-tick". A world script's MUSHclient calls must leave all of it alone:
    in MUSHclient a world script's EnableTriggerGroup reaches the world's triggers, never a
    plugin's, and a soundpack here is what a plugin is there.
    """
    pack = ScriptApi(engine, source="some-pack", base_dir="")
    fired: list[str] = []
    rules = {
        "trigger": pack.add_trigger(
            "the pack hears this", lambda *_: fired.append("trigger"), name="hit", group="combat"
        ),
        "alias": pack.add_alias(
            "packcmd", lambda *_: fired.append("alias"), name="hit", group="combat"
        ),
        "timer": pack.add_named_timer("pack-tick", 60, lambda: None, every=60, group="combat"),
        "data": pack.add_data_watch("Char.Vitals", lambda *_: None, group="combat"),
    }
    pack.add_key("f5", lambda *_: None, group="combat")
    return rules


def _players_own_in_the_same_group():
    """The player's trigger, alias and timer in "combat", the trigger and alias named "hit"."""
    return {
        "triggers": [UserTrigger(pattern="mine fires", send="mine", group="combat", label="hit")],
        "aliases": [UserAlias(pattern="myhit", send="punch", group="combat", label="hit")],
        "timers": [UserTimer(label="buffs", every=60, send="check buffs", group="combat")],
    }


@pytest.mark.parametrize(
    ("call", "reaches"),
    [
        ('EnableTriggerGroup("combat", 0)', {"trigger"}),
        ('EnableAliasGroup("combat", 0)', {"alias"}),
        ('EnableTimerGroup("combat", 0)', {"timer"}),
        ('EnableGroup("combat", 0)', {"trigger", "alias", "timer"}),
    ],
)
def test_a_world_scripts_group_switch_leaves_a_packs_rules_in_that_group_alone(
    tmp_path, call, reaches
):
    from genericmud.packs.user_rules import timer_name

    own = _players_own_in_the_same_group()
    own["aliases"].append(UserAlias(pattern="groupoff", send=call, send_to="script"))
    _sink, engine, _api = _world_with_scripts(tmp_path, **own)
    pack = _a_pack_in_the_same_group(engine)

    engine.process_input("groupoff")

    # Nothing of the pack's was switched: not its trigger, alias, timer, data watch or hotkey.
    assert {kind: rule.enabled for kind, rule in pack.items()} == {
        "trigger": True, "alias": True, "timer": True, "data": True,
    }
    assert engine.is_rule_enabled("key", "f5", source="some-pack") is True
    # And the call still did its job on the player's own rules of the kinds it covers.
    players = {
        "trigger": [r.enabled for r in engine._triggers if r.source == user_rules.SOURCE],
        "alias": [r.enabled for r in engine._aliases if r.source == user_rules.SOURCE
                  and r.name == "hit"],
        "timer": [engine.is_rule_enabled("timer", timer_name(own["timers"][0], 0))],
    }
    assert {kind for kind, states in players.items() if states == [False]} == reaches


def test_a_world_scripts_enable_by_name_leaves_a_packs_rule_of_that_name_alone(tmp_path):
    from genericmud.scripting.mushclient_rules import E_TIMER_NOT_FOUND

    own = _players_own_in_the_same_group()
    own["aliases"].append(
        UserAlias(
            pattern="nameoff",
            send='EnableTrigger("hit", 0)\nEnableAlias("hit", 0)\n'
            'Send("timer " .. EnableTimer("pack-tick", 0))',
            send_to="script",
        )
    )
    sink, engine, _api = _world_with_scripts(tmp_path, **own)
    pack = _a_pack_in_the_same_group(engine)

    engine.process_input("nameoff")

    # The pack's "hit" trigger and alias still work, and its timer was never the world's to
    # switch: EnableTimer answers that the world has no timer of that name.
    assert sink.sent == [f"timer {E_TIMER_NOT_FOUND}"]
    assert pack["trigger"].enabled is True
    assert pack["alias"].enabled is True
    assert pack["timer"].enabled is True
    # The player's own "hit" trigger and alias are off.
    sink.sent.clear()
    engine.process_line(Line("mine fires"))
    assert sink.sent == []
    assert engine.process_input("myhit") == ["myhit"]  # no longer an alias


def test_a_world_scripts_group_switch_reaches_the_rules_its_own_scripts_made(tmp_path):
    # The world's scripting is the player's too: a trigger a script file made with mud.trigger,
    # and one a rule's own script made, are switched with the player's hand-made rules.
    from genericmud.scripting.user_scripts import SOURCE_PREFIX, load_scripts, scripts_dir

    scripts_dir(tmp_path).mkdir()
    (scripts_dir(tmp_path) / "main.lua").write_text(
        'mud.trigger("from a file", function() end, {group = "combat", label = "file-made"})\n',
        encoding="utf-8",
    )
    _sink, engine, _api = _world_with_scripts(
        tmp_path,
        aliases=[
            UserAlias(
                pattern="make",
                send='mud.trigger("from a rule", function() end, '
                '{group = "combat", label = "rule-made"})',
                send_to="script",
            ),
            UserAlias(pattern="groupoff", send='EnableTriggerGroup("combat", 0)',
                      send_to="script"),
        ],
    )
    load_scripts(engine, tmp_path, source_prefix=f"{SOURCE_PREFIX}1")
    engine.process_input("make")
    assert engine.is_rule_enabled("trigger", "file-made") is True
    assert engine.is_rule_enabled("trigger", "rule-made") is True

    engine.process_input("groupoff")

    assert engine.is_rule_enabled("trigger", "file-made") is False
    assert engine.is_rule_enabled("trigger", "rule-made") is False


def test_a_trigger_a_world_script_added_can_be_switched_by_name(tmp_path):
    sink, engine, _api = _world_with_scripts(
        tmp_path,
        aliases=[
            UserAlias(pattern="make", send='AddTrigger("t", "zap", "zapped", 1, -1, 0, "", "")',
                      send_to="script"),
            UserAlias(pattern="off", send='EnableTrigger("t", 0)', send_to="script"),
        ],
    )
    engine.process_input("make")
    engine.process_line(Line("zap"))
    assert sink.sent == ["zapped"]

    sink.sent.clear()
    engine.process_input("off")
    engine.process_line(Line("zap"))
    assert sink.sent == []


def test_mud_set_group_enabled_still_reaches_every_source(tmp_path):
    # mud.set_group_enabled is genericMud's own call, and switching a pack's group from a world
    # script is what it is for; only MUSHclient's names keep to the world's own rules.
    _sink, engine, _api = _world_with_scripts(
        tmp_path,
        aliases=[UserAlias(pattern="alloff", send='mud.set_group_enabled("combat", false)',
                           send_to="script")],
    )
    pack = _a_pack_in_the_same_group(engine)
    engine.process_input("alloff")
    assert {kind: rule.enabled for kind, rule in pack.items()} == {
        "trigger": False, "alias": False, "timer": False, "data": False,
    }
    assert engine.is_rule_enabled("key", "f5", source="some-pack") is False
