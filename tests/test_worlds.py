"""Saved-worlds config round-trip."""

from __future__ import annotations

import pytest

from genericmud.config.worlds import (
    GMCP_SUPPORTS_MAX,
    World,
    load_worlds,
    normalize_gmcp_supports,
    parse_port,
    save_worlds,
)


def test_worlds_roundtrip(tmp_path):
    path = tmp_path / "worlds.toml"
    worlds = [
        World("Cosmic Rage", "cosmicrage.earth", 3000, True, "C:/sounds"),
        World("Local", "127.0.0.1", 4000),
    ]
    save_worlds(worlds, path)
    assert load_worlds(path) == worlds


def test_gmcp_supports_survives_a_save_and_load(tmp_path):
    # A world's extra GMCP packages are written to and read back from the world file, so a
    # StickMUD world keeps asking for Char.Cooldowns and Game after a restart. Issue #154.
    path = tmp_path / "worlds.toml"
    world = World(
        "StickMUD", "stickmud.org", 7680, gmcp_supports=("Char.Cooldowns 1", "Game 1")
    )
    save_worlds([world], path)
    [loaded] = load_worlds(path)
    assert loaded.gmcp_supports == ("Char.Cooldowns 1", "Game 1")


def test_normalize_gmcp_supports_cleans_good_entries():
    # A bare name defaults to version 1; a given version and stray whitespace are kept tidy.
    assert normalize_gmcp_supports(["Char.Cooldowns"]) == ("Char.Cooldowns 1",)
    assert normalize_gmcp_supports(["Char.Cooldowns 2"]) == ("Char.Cooldowns 2",)
    assert normalize_gmcp_supports(["  Char.Cooldowns   3  "]) == ("Char.Cooldowns 3",)


def test_normalize_gmcp_supports_drops_duplicates_keeping_the_first():
    assert normalize_gmcp_supports(["Char.Cooldowns", "Char.Cooldowns 2"]) == (
        "Char.Cooldowns 1",
    )


def test_normalize_gmcp_supports_rejects_junk():
    # Not a package name, a non-number or out-of-range version, more than name-and-version, and
    # a value that isn't even a list: all left out rather than sent to the server.
    assert normalize_gmcp_supports(["1abc"]) == ()
    assert normalize_gmcp_supports(["Char.Cooldowns x"]) == ()
    assert normalize_gmcp_supports(["Char.Cooldowns -1"]) == ()
    assert normalize_gmcp_supports(["Char.Cooldowns 2 extra"]) == ()
    assert normalize_gmcp_supports("Char.Cooldowns") == ()


def test_normalize_gmcp_supports_caps_the_count():
    many = [f"Pkg{index} 1" for index in range(GMCP_SUPPORTS_MAX + 10)]
    assert len(normalize_gmcp_supports(many)) == GMCP_SUPPORTS_MAX


def test_load_missing_returns_empty(tmp_path):
    assert load_worlds(tmp_path / "nope.toml") == []


def test_load_corrupt_returns_empty_instead_of_crashing_startup(tmp_path):
    path = tmp_path / "worlds.toml"
    path.write_text("[[world]\nnot valid TOML", encoding="utf-8")
    assert load_worlds(path) == []


def test_load_skips_bad_rows_but_keeps_valid_worlds(tmp_path):
    path = tmp_path / "worlds.toml"
    path.write_text(
        """\
[[world]]
name = "Bad"
host = "bad.example"
port = 70000

[[world]]
name = "Good"
host = "good.example"
port = 23
tls = true
""",
        encoding="utf-8",
    )
    assert load_worlds(path) == [World("Good", "good.example", 23, True)]


@pytest.mark.parametrize("value", ("abc", 0, 65536, -1, True, "23.5"))
def test_parse_port_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="1 to 65535"):
        parse_port(value)


def test_parse_port_accepts_numeric_text():
    assert parse_port(" 4000 ") == 4000


def test_a_control_character_cannot_cost_the_other_saved_worlds(tmp_path):
    # TOML forbids raw control characters; one used to make tomllib reject the whole file,
    # so every saved world vanished and the next save kept only the world being saved.
    path = tmp_path / "worlds.toml"
    worlds = [
        World("Aardwolf", "aardmud.org", 4000),
        World("Odd", "odd.example", 23, sounds="C:/snd\x7f\tx"),
    ]
    save_worlds(worlds, path)
    assert load_worlds(path) == worlds


def test_a_world_name_or_host_drops_control_characters():
    world = World("Friend\nMUD\x7f", " mud.example\x00 ", 4000)
    assert (world.name, world.host) == ("Friend MUD", "mud.example")


def test_command_stacking_and_logging_settings_round_trip(tmp_path):
    path = tmp_path / "worlds.toml"
    worlds = [
        World(
            "Chat", "chatmud.com", 7777, command_stacking=False, command_separator="|",
            log_automatically=True, log_files="day", log_commands=False, log_notes=True,
        ),
        World("Local", "127.0.0.1", 4000, log_files="world"),
    ]
    save_worlds(worlds, path)
    assert load_worlds(path) == worlds


def test_a_world_saved_by_an_older_build_keeps_todays_behaviour(tmp_path):
    path = tmp_path / "worlds.toml"
    path.write_text('[[world]]\nname = "Old"\nhost = "old.example"\nport = 23\n',
                    encoding="utf-8")
    (world,) = load_worlds(path)
    assert world.command_stacking and world.command_separator == ";"
    assert not world.log_automatically
    assert world.log_files == "session"
    assert world.log_commands
    assert not world.log_notes  # MUSHclient's Log Notes, off until a world asks for it
    save_worlds([world], path)  # and a default world writes none of the new settings
    text = path.read_text(encoding="utf-8")
    assert "command_" not in text and "log_" not in text


def test_a_separator_that_cant_work_falls_back_to_a_semicolon(tmp_path):
    from genericmud.config.worlds import separator_problem

    assert World("A", "h", 23, command_separator=" ").command_separator == ";"
    assert World("A", "h", 23, command_separator="/").command_separator == ";"
    assert World("A", "h", 23, command_separator="ab").command_separator == ";"
    assert World("A", "h", 23, command_separator="|").command_separator == "|"
    assert World("A", "h", 23, log_files="weekly").log_files == "session"
    assert separator_problem("") == "The command separator has to be one character."
    assert separator_problem("/").startswith("The command separator can't be /")
    assert separator_problem("|") is None
    path = tmp_path / "worlds.toml"
    path.write_text(
        '[[world]]\nname = "A"\nhost = "h"\nport = 23\ncommand_separator = "  "\n'
        'log_files = "hourly"\n',
        encoding="utf-8",
    )
    (world,) = load_worlds(path)
    assert world.command_separator == ";" and world.log_files == "session"


def test_downloading_the_muds_sounds_is_on_unless_a_world_turns_it_off(tmp_path):
    path = tmp_path / "worlds.toml"
    worlds = [
        World("Quiet", "q.example", 23, download_sounds=False),
        World("Loud", "l.example", 23),
    ]
    save_worlds(worlds, path)
    assert "download_sounds = false" in path.read_text(encoding="utf-8")
    assert load_worlds(path) == worlds
    assert World("New", "n.example", 23).download_sounds


def test_muting_a_world_while_another_world_is_in_front_round_trips(tmp_path):
    path = tmp_path / "worlds.toml"
    worlds = [
        World("Quiet", "q.example", 23, mute_when_unfocused=True),
        World("Chatty", "c.example", 23),
    ]
    save_worlds(worlds, path)
    assert "mute_when_unfocused = true" in path.read_text(encoding="utf-8")
    assert load_worlds(path) == worlds
    assert World("New", "n.example", 23).mute_when_unfocused is False


def test_connect_method_and_after_connect_commands_round_trip(tmp_path):
    path = tmp_path / "worlds.toml"
    worlds = [
        World("Diku", "d.example", 23, connect_method="diku", post_connect_commands="look\nscore"),
        World("Plain", "p.example", 23),
    ]
    save_worlds(worlds, path)
    text = path.read_text(encoding="utf-8")
    assert 'connect_method = "diku"' in text
    assert 'post_connect_commands = ["look", "score"]' in text
    assert "connect_method" not in text.split('[[world]]')[-1]  # defaults stay out of the file
    assert load_worlds(path) == worlds


def test_an_unknown_connect_method_falls_back_to_no_auto_connect(tmp_path):
    # A hand-edited or future world file must not make a session log in by some method the
    # player never chose.
    path = tmp_path / "worlds.toml"
    path.write_text(
        '[[world]]\nname = "Odd"\nhost = "o.example"\nport = 23\nconnect_method = "zmodem"\n',
        encoding="utf-8",
    )
    assert load_worlds(path)[0].connect_method == "none"


def test_after_connect_commands_are_one_per_line_with_blanks_dropped(tmp_path):
    path = tmp_path / "worlds.toml"
    world = World(
        "Multi", "m.example", 23, post_connect_commands="  look  \n\n\t\nscore\n"
    )
    save_worlds([world], path)
    loaded = load_worlds(path)[0]
    assert loaded.post_connect_commands == "look\nscore"


def test_after_connect_commands_read_a_hand_written_multiline_string(tmp_path):
    # The world file may be hand-edited, so a plain string is accepted as well as an array.
    path = tmp_path / "worlds.toml"
    path.write_text(
        '[[world]]\nname = "Hand"\nhost = "h.example"\nport = 23\n'
        'post_connect_commands = """look\nscore"""\n',
        encoding="utf-8",
    )
    assert load_worlds(path)[0].post_connect_commands == "look\nscore"


def test_a_world_file_without_the_setting_does_not_log_in(tmp_path):
    # Absent means no auto-connect: with no login stored there is nothing to send, and
    # nothing in the UI ever wrote a credential before this setting existed, so no world can
    # be relying on the old behaviour.
    path = tmp_path / "worlds.toml"
    path.write_text('[[world]]\nname = "Old"\nhost = "o.example"\nport = 23\n', encoding="utf-8")
    assert load_worlds(path)[0].connect_method == "none"

