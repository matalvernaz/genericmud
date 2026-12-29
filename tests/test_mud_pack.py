"""A world's MUD pack: staging a genericMud pack zip, putting it in place, and taking it out."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from genericmud.automation.owners import (
    MUD_PACK,
    MUD_PACK_RULE_SCRIPTS,
    MUD_PACK_SCRIPTS_PREFIX,
    RESERVED_PACK_IDS,
    mud_packs_own,
    players_own,
)
from genericmud.config.worlds import World
from genericmud.packs import mud_pack
from genericmud.packs.user_rules import (
    UserAlias,
    UserChannel,
    UserKey,
    UserRules,
    UserTimer,
    UserTrigger,
    UserWatch,
    parse_rules_strict,
)
from genericmud.packs.world_share import export_world

_META = {"name": "Crisol", "host": "crisol.example", "port": 4000}
_RULES = json.dumps({"version": 1, "triggers": [{"pattern": "hello", "speak": "hi"}]})


def _zip(tmp_path, files: dict[str, str | bytes], name: str = "pack.zip"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as archive:
        for member, content in files.items():
            archive.writestr(member, content)
    return path


def _pack_zip(tmp_path, prefix: str = "", **extra):
    files = {
        f"{prefix}world.json": json.dumps(_META),
        f"{prefix}rules.json": _RULES,
        f"{prefix}scripts/crisol.lua": "function hello() end",
        f"{prefix}sounds/bell.ogg": b"OggS",
        **extra,
    }
    return _zip(tmp_path, files)


def _stage(tmp_path, zip_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return mud_pack.stage_zip(zip_path, scratch)


def test_a_staged_pack_keeps_rules_scripts_and_sounds_and_nothing_else(tmp_path):
    staged = _stage(tmp_path, _pack_zip(tmp_path, **{
        "LEEME.txt": "read me", "scripts/notes.txt": "x", "plugin.dll": b"MZ",
    }))
    kept = sorted(
        str(path.relative_to(staged.root)).replace(os.sep, "/")
        for path in staged.root.rglob("*") if path.is_file()
    )
    assert kept == ["rules.json", "scripts/crisol.lua", "sounds/bell.ogg"]
    assert staged.meta["name"] == "Crisol"
    world = staged.world()
    assert (world.name, world.host, world.port) == ("Crisol", "crisol.example", 4000)


def test_a_pack_inside_a_wrapper_folder_is_found(tmp_path):
    staged = _stage(tmp_path, _pack_zip(tmp_path, prefix="Crisol genericMud/"))
    assert (staged.root / "scripts" / "crisol.lua").is_file()


def test_a_zip_with_no_world_is_refused_saying_why(tmp_path):
    zip_path = _zip(tmp_path, {"rules.json": _RULES})
    with pytest.raises(mud_pack.NotAGenericMudPack, match="isn't a genericMud pack.*world.json"):
        _stage(tmp_path, zip_path)


def test_a_file_that_isnt_a_zip_is_refused_saying_why(tmp_path):
    path = tmp_path / "pack.zip"
    path.write_bytes(b"<html>not found</html>")
    with pytest.raises(mud_pack.NotAGenericMudPack, match="isn't a zip"):
        _stage(tmp_path, path)


def test_a_world_with_no_host_is_refused(tmp_path):
    zip_path = _zip(tmp_path, {"world.json": json.dumps({"name": "Crisol"})})
    with pytest.raises(mud_pack.NotAGenericMudPack, match="no host"):
        _stage(tmp_path, zip_path)


def test_what_export_a_world_writes_is_a_pack(tmp_path):
    world_dir = tmp_path / "mine"
    (world_dir / "scripts").mkdir(parents=True)
    (world_dir / "rules.json").write_text(_RULES, encoding="utf-8")
    (world_dir / "scripts" / "a.lua").write_text("x = 1", encoding="utf-8")
    zip_path = tmp_path / "shared.zip"
    export_world(World(name="Crisol", host="crisol.example", port=4000), world_dir, zip_path)
    assert mud_pack.is_genericmud_pack_zip(zip_path)
    staged = _stage(tmp_path, zip_path)
    assert (staged.root / "scripts" / "a.lua").read_text(encoding="utf-8") == "x = 1"


def test_a_soundpack_zip_is_not_a_genericmud_pack(tmp_path):
    zip_path = _zip(tmp_path, {"Crisol/Crisol.mcl": "<muclient/>", "Crisol/sounds/a.ogg": b""})
    assert not mud_pack.is_genericmud_pack_zip(zip_path)
    assert mud_pack.is_genericmud_pack_zip(_pack_zip(tmp_path, prefix="Crisol/"))
    # Deeper than one wrapper folder is a world.json some other program keeps, not a pack.
    deep = _zip(tmp_path, {"a/b/world.json": "{}"}, name="deep.zip")
    assert not mud_pack.is_genericmud_pack_zip(deep)


def test_a_folder_holding_a_pack_is_recognised(tmp_path):
    folder = tmp_path / "unzipped" / "Crisol"
    folder.mkdir(parents=True)
    (folder / "world.json").write_text(json.dumps(_META), encoding="utf-8")
    assert mud_pack.is_genericmud_pack(tmp_path / "unzipped")
    (folder / "world.json").write_text("[]", encoding="utf-8")
    assert not mud_pack.is_genericmud_pack(tmp_path / "unzipped")


def test_install_puts_the_pack_and_its_origin_in_place(tmp_path):
    staged = _stage(tmp_path, _pack_zip(tmp_path))
    world_dir = tmp_path / "userpacks" / "Crisol"
    origin = mud_pack.Origin(url="https://x.example/p.zip", version="3", via="mud", name="Crisol")
    installed = mud_pack.install(staged, world_dir, origin)
    installed.keep()
    layer = world_dir / mud_pack.LAYER_DIRNAME
    assert (layer / "scripts" / "crisol.lua").is_file()
    assert mud_pack.read_origin(world_dir) == origin
    assert mud_pack.has_pack(world_dir)
    assert sorted(path.name for path in world_dir.iterdir()) == [mud_pack.LAYER_DIRNAME]


# --- the GMCP packages a pack asks for (issue #154) ---


def _asking_zip(folder, wanted):
    """A pack zip whose world.json asks for ``wanted`` as its gmcp_supports."""
    folder.mkdir(parents=True, exist_ok=True)
    meta = json.dumps({**_META, "gmcp_supports": wanted})
    return _pack_zip(folder, **{"world.json": meta})


def test_an_installed_pack_keeps_the_gmcp_packages_its_world_json_asks_for(tmp_path):
    world_dir = tmp_path / "w"
    staged = _stage(tmp_path, _asking_zip(tmp_path / "zip", ["Char.Cooldowns", "Game 2", 7, "no"]))
    mud_pack.install(staged, world_dir, mud_pack.Origin(url="", version="1", via="file")).keep()
    # Cleaned as a worlds.toml line is, and "no" is a package name as far as anyone can tell.
    assert mud_pack.gmcp_supports(world_dir) == ("Char.Cooldowns 1", "Game 2", "no 1")


def test_the_gmcp_packages_go_back_with_the_old_pack_and_out_with_a_removed_one(tmp_path):
    world_dir = tmp_path / "w"
    origin = mud_pack.Origin(url="", version="1", via="file")
    first = _stage(tmp_path / "a", _asking_zip(tmp_path / "a", ["Char.Cooldowns"]))
    mud_pack.install(first, world_dir, origin).keep()
    second = _stage(tmp_path / "b", _asking_zip(tmp_path / "b", ["Game"]))
    installed = mud_pack.install(second, world_dir, origin)
    assert mud_pack.gmcp_supports(world_dir) == ("Game 1",)
    installed.undo()
    assert mud_pack.gmcp_supports(world_dir) == ("Char.Cooldowns 1",)
    assert mud_pack.remove(world_dir)
    assert mud_pack.gmcp_supports(world_dir) == ()


@pytest.mark.parametrize(
    "note", [None, "not json", '"Char.Cooldowns"', "[" + '"A.B", ' * 40_000 + '"A.C"]'],
    ids=["missing", "damaged", "not-a-list", "huge"],
)
def test_a_pack_whose_gmcp_note_cant_be_used_asks_for_nothing(tmp_path, note):
    # A pack put in by a version before packs kept this has no note at all.
    world_dir = tmp_path / "w"
    staged = _stage(tmp_path, _pack_zip(tmp_path))
    mud_pack.install(staged, world_dir, mud_pack.Origin(url="", version="1", via="file")).keep()
    path = world_dir / mud_pack.LAYER_DIRNAME / mud_pack.GMCP_SUPPORTS_FILENAME
    path.unlink()
    if note is not None:
        path.write_text(note, encoding="utf-8")
    assert mud_pack.gmcp_supports(world_dir) == ()


def test_undo_puts_the_old_pack_back(tmp_path):
    world_dir = tmp_path / "w"
    first = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, first).keep()
    newer = tmp_path / "newer"
    newer.mkdir()
    staged = _stage(newer, _pack_zip(newer, **{"scripts/extra.lua": "y = 2"}))
    second = mud_pack.Origin(url="https://x/2.zip", version="2", via="mud")
    installed = mud_pack.install(staged, world_dir, second)
    assert installed.replaced
    assert mud_pack.read_origin(world_dir) == second
    installed.undo()
    assert mud_pack.read_origin(world_dir) == first
    assert not (world_dir / mud_pack.LAYER_DIRNAME / "scripts" / "extra.lua").exists()
    assert sorted(path.name for path in world_dir.iterdir()) == [mud_pack.LAYER_DIRNAME]


def test_undo_of_a_first_install_leaves_no_pack(tmp_path):
    world_dir = tmp_path / "w"
    origin = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, origin).undo()
    assert not mud_pack.has_pack(world_dir)
    assert mud_pack.read_origin(world_dir) is None


def test_keep_deletes_the_replaced_pack(tmp_path):
    world_dir = tmp_path / "w"
    origin = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, origin).keep()
    again = tmp_path / "again"
    again.mkdir()
    mud_pack.install(_stage(again, _pack_zip(again)), world_dir, origin).keep()
    assert sorted(path.name for path in world_dir.iterdir()) == [mud_pack.LAYER_DIRNAME]


class _Crash(BaseException):
    """The app stopping where it is: nothing after it runs, not even an except OSError."""


def _two_versions(tmp_path):
    """A world with version 1 kept, and version 2 staged to replace it."""
    world_dir = tmp_path / "w"
    first = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, first).keep()
    newer = tmp_path / "newer"
    newer.mkdir()
    staged = _stage(newer, _pack_zip(newer, **{"scripts/extra.lua": "y = 2"}))
    second = mud_pack.Origin(url="https://x/2.zip", version="2", via="mud")
    return world_dir, first, staged, second


def _only_the_pack(world_dir) -> bool:
    return sorted(path.name for path in world_dir.iterdir()) == [mud_pack.LAYER_DIRNAME]


_PACK_FOLDERS = {mud_pack.LAYER_DIRNAME, "mud-pack.old", "mud-pack.staging"}


def _replace_failing(monkeypatch, *, call: int, error: BaseException):
    """os.replace in mud_pack, with its ``call``-th rename of a pack folder (from 1) raising
    ``error``. Files written through os.replace, like the pending mark, aren't counted."""
    real = os.replace
    calls = []

    def replace(source, target):
        if Path(source).name in _PACK_FOLDERS:
            calls.append(source)
            if len(calls) == call:
                raise error
        return real(source, target)

    monkeypatch.setattr(mud_pack.os, "replace", replace)


@pytest.mark.parametrize(
    "stopped_at", [1, 2], ids=["setting-the-old-one-aside", "putting-the-new-one-in"]
)
def test_a_swap_the_app_stopped_in_the_middle_of_is_put_back(tmp_path, monkeypatch, stopped_at):
    world_dir, first, staged, second = _two_versions(tmp_path)
    _replace_failing(monkeypatch, call=stopped_at, error=_Crash())
    with pytest.raises(_Crash):
        mud_pack.install(staged, world_dir, second).keep()
    monkeypatch.undo()
    assert mud_pack.unsettled(world_dir)  # it stopped mid swap, not before or after it
    mud_pack.recover(world_dir)
    assert mud_pack.read_origin(world_dir) == first
    assert not (world_dir / mud_pack.LAYER_DIRNAME / "scripts" / "extra.lua").exists()
    assert _only_the_pack(world_dir)


def test_the_app_stopping_before_keep_puts_the_old_pack_back(tmp_path):
    # Never confirmed: no tab got to say it runs.
    world_dir, first, staged, second = _two_versions(tmp_path)
    mud_pack.install(staged, world_dir, second)
    assert mud_pack.unsettled(world_dir)
    mud_pack.recover(world_dir)
    assert mud_pack.read_origin(world_dir) == first and not mud_pack.unsettled(world_dir)
    assert _only_the_pack(world_dir)


def test_a_first_install_the_app_stopped_before_keep_leaves_no_pack(tmp_path):
    world_dir = tmp_path / "w"
    origin = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, origin)
    mud_pack.recover(world_dir)
    assert not mud_pack.has_pack(world_dir) and list(world_dir.iterdir()) == []


def _holding_open(monkeypatch, held: Path) -> None:
    """Windows with ``held`` open: the folders it is in can't be renamed, and it can't be
    deleted, though everything else around it can."""
    real_replace = os.replace

    def replace(source, target):
        if held.is_relative_to(source):
            raise PermissionError(f"in use: {held}")
        return real_replace(source, target)

    def rmtree(path, ignore_errors=False, **_kwargs):
        for item in sorted(Path(path).rglob("*"), reverse=True):
            if item == held or held.is_relative_to(item):
                continue
            item.rmdir() if item.is_dir() else item.unlink()
        if not held.is_relative_to(path):
            Path(path).rmdir()
        elif not ignore_errors:
            raise PermissionError(f"in use: {held}")

    monkeypatch.setattr(mud_pack.os, "replace", replace)
    monkeypatch.setattr(mud_pack.shutil, "rmtree", rmtree)


def test_an_undo_a_held_file_stops_keeps_the_old_pack_whole_for_the_next_try(
    tmp_path, monkeypatch
):
    world_dir, first, staged, second = _two_versions(tmp_path)
    installed = mud_pack.install(staged, world_dir, second)
    # A sound from the new pack still playing holds its file open.
    _holding_open(monkeypatch, world_dir / mud_pack.LAYER_DIRNAME / "scripts" / "extra.lua")
    with pytest.raises(PermissionError):
        installed.undo()
    monkeypatch.undo()
    assert mud_pack.unsettled(world_dir)
    mud_pack.recover(world_dir)
    assert mud_pack.read_origin(world_dir) == first
    assert (world_dir / mud_pack.LAYER_DIRNAME / "scripts" / "crisol.lua").is_file()
    assert not (world_dir / mud_pack.LAYER_DIRNAME / "scripts" / "extra.lua").exists()
    assert _only_the_pack(world_dir)


def test_an_undo_stopped_half_way_is_finished_by_the_next_try(tmp_path, monkeypatch):
    world_dir, first, staged, second = _two_versions(tmp_path)
    installed = mud_pack.install(staged, world_dir, second)
    # The new pack moved aside, then the old one couldn't be moved back in.
    _replace_failing(monkeypatch, call=2, error=PermissionError("in use"))
    with pytest.raises(PermissionError):
        installed.undo()
    monkeypatch.undo()
    mud_pack.recover(world_dir)
    assert mud_pack.read_origin(world_dir) == first
    assert _only_the_pack(world_dir)


def test_a_failed_install_leaves_the_world_as_it_was(tmp_path, monkeypatch):
    world_dir, first, staged, second = _two_versions(tmp_path)
    # The pack in place has a file open, so it can't be set aside.
    _replace_failing(monkeypatch, call=1, error=PermissionError("in use"))
    with pytest.raises(PermissionError):
        mud_pack.install(staged, world_dir, second)
    monkeypatch.undo()
    assert mud_pack.read_origin(world_dir) == first and not mud_pack.unsettled(world_dir)
    assert _only_the_pack(world_dir)


def test_an_old_pack_keep_couldnt_delete_goes_and_the_new_one_stays(tmp_path, monkeypatch):
    world_dir, _first, staged, second = _two_versions(tmp_path)
    installed = mud_pack.install(staged, world_dir, second)
    monkeypatch.setattr(mud_pack.shutil, "rmtree", lambda *_a, **_k: None)
    installed.keep()
    monkeypatch.undo()
    assert (world_dir / "mud-pack.old").is_dir() and not mud_pack.unsettled(world_dir)
    mud_pack.recover(world_dir)
    assert mud_pack.read_origin(world_dir) == second
    assert _only_the_pack(world_dir)


def test_a_damaged_pending_mark_keeps_the_pack_in_place(tmp_path):
    # It can't say whether the pack in place is the new one or the old: it isn't deleted.
    world_dir, first, _staged, _second = _two_versions(tmp_path)
    (world_dir / "mud-pack.pending").write_text("{not json", encoding="utf-8")
    mud_pack.recover(world_dir)
    assert mud_pack.read_origin(world_dir) == first and not mud_pack.unsettled(world_dir)


def test_remove_takes_the_pack_out_and_keeps_what_the_player_decided(tmp_path):
    world_dir = tmp_path / "w"
    origin = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, origin).keep()
    mud_pack.write_state(world_dir, mud_pack.PackState(never=True, declined=["2"]))
    assert mud_pack.remove(world_dir)
    assert not mud_pack.has_pack(world_dir)
    assert mud_pack.read_state(world_dir) == mud_pack.PackState(never=True, declined=["2"])
    assert sorted(path.name for path in world_dir.iterdir()) == [mud_pack.STATE_FILENAME]
    assert not mud_pack.remove(world_dir)


def test_state_reads_back_and_forgets_the_oldest_declined_versions(tmp_path):
    state = mud_pack.PackState(off=True, declined=[str(n) for n in range(60)])
    mud_pack.write_state(tmp_path, state)
    back = mud_pack.read_state(tmp_path)
    assert back.off and not back.never
    assert back.declined == [str(n) for n in range(10, 60)]


# Named, so the huge one's name stays short: pytest keeps the running test's name in an
# environment variable, and Windows refuses one over 32,767 characters.
@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"off": "yes"}', "x" * 70_000],
    ids=["not-json", "a-list", "off-not-true-or-false", "huge"],
)
def test_a_damaged_state_file_reads_as_nothing_decided(tmp_path, content):
    (tmp_path / mud_pack.STATE_FILENAME).write_text(content, encoding="utf-8")
    assert mud_pack.read_state(tmp_path) == mud_pack.PackState()


def test_the_mud_packs_sources_are_its_own_not_the_players():
    for source in (MUD_PACK, MUD_PACK_RULE_SCRIPTS, f"{MUD_PACK_SCRIPTS_PREFIX}3"):
        assert mud_packs_own(source)
        assert not players_own(source)
    for source in ("user", "user-rule-script", "user-script:3", "user-mud-packs", "crisol"):
        assert not mud_packs_own(source)
    # A soundpack can't be installed under the layer's name and share its rules.
    assert {MUD_PACK, MUD_PACK_RULE_SCRIPTS} <= RESERVED_PACK_IDS


def test_every_kind_the_manager_saves_passes_the_strict_reader():
    rules = UserRules(
        triggers=[UserTrigger(pattern="x", order=5)],
        timers=[UserTimer(every=2, label="t"), UserTimer(at="10:00:00")],
        aliases=[UserAlias(pattern="y")],
        keys=[UserKey(key="ctrl+h", send="look")],
        channels=[UserChannel(name="tells")],
        watches=[UserWatch(name="Char.Vitals.hp")],
    )
    assert parse_rules_strict(rules.to_json()) == rules


_STRICT_CASES = [
    ("{", "isn't valid"),
    ("[]", "isn't a set of rules"),
    ('{"triggers": {"pattern": "x"}}', "triggers that aren't a list"),
    ('{"aliases": ["look"]}', "aliases that aren't rules"),
    ('{"triggers": [{"pattern": 5}]}', "trigger whose pattern isn't a str"),
    ('{"triggers": [{"pattern": "x", "volume": "loud"}]}', "volume isn't a int"),
    ('{"timers": [{"every": true}]}', "every isn't a float"),
    ('{"keys": [{"key": "f1", "enabled": "yes"}]}', "enabled isn't a bool"),
    ('{"triggers": [' + ",".join(['{"pattern": "x"}'] * 5001) + "]}", "more than 5000"),
]


# Named by the reason, not the text: one text is 5001 triggers long (see the state file test).
@pytest.mark.parametrize(
    ("text", "reason"), _STRICT_CASES, ids=[reason for _text, reason in _STRICT_CASES]
)
def test_the_strict_reader_says_what_is_wrong(text, reason):
    with pytest.raises(ValueError, match=reason):
        parse_rules_strict(text)


def test_the_strict_reader_ignores_fields_it_doesnt_know():
    rules = parse_rules_strict('{"triggers": [{"pattern": "x", "from_the_future": [1]}]}')
    assert rules.triggers[0].pattern == "x"


def test_export_a_world_leaves_the_mud_pack_out(tmp_path):
    world_dir = tmp_path / "userpacks" / "Crisol"
    world_dir.mkdir(parents=True)
    (world_dir / "rules.json").write_text(_RULES, encoding="utf-8")
    origin = mud_pack.Origin(url="https://x/1.zip", version="1", via="list")
    mud_pack.install(_stage(tmp_path, _pack_zip(tmp_path)), world_dir, origin).keep()
    mud_pack.write_state(world_dir, mud_pack.PackState(declined=["2"]))
    zip_path = tmp_path / "shared.zip"
    export_world(World(name="Crisol", host="crisol.example", port=4000), world_dir, zip_path)
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
    assert "rules.json" in names
    assert not any("mud-pack" in name or "origin.json" in name for name in names)
