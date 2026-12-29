"""A world's MUD pack in a session: loading it, the MUD's offer, /pack, and what it can't reach."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

from genericmud.app import EngineApp
from genericmud.packs import PackStore, mud_pack
from genericmud.packs.user_rules import UserKey, UserRules, UserTrigger, save_rules
from genericmud.protocol.telnet import OPT_GMCP, DataReceived, Subnegotiation
from genericmud.session.hub import SessionHub
from genericmud.voice.router import VoiceRouter
from tests.helpers import RecordingBackend

WORLD = "Crisol"
_META = {"name": WORLD, "host": "crisol.example", "port": 4000}
# Crisol's own pack has this shape: rules whose "send to script" calls its script's functions.
_RULES = {
    "version": 1,
    "triggers": [
        {"pattern": "You are hungry", "send": "on_hungry", "send_to": "script"},
    ],
    "keys": [{"key": "f5", "send": "", "speak": "pack key"}],
}
_SCRIPT = 'function on_hungry(line, wildcards) mud.speak("pack heard hunger") end\n'


def _zip(
    folder: Path, *, rules=None, script: str = _SCRIPT, meta=None, extra: dict | None = None
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "pack.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("world.json", json.dumps(meta or _META))
        archive.writestr("rules.json", json.dumps(_RULES if rules is None else rules))
        archive.writestr("scripts/crisol.lua", script)
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return path


def _app(
    tmp_path: Path, *, hub: SessionHub | None = None, downloads: dict | None = None,
    sound_backend=None, send_raw=None,
):
    backend = RecordingBackend()
    sent: list[str] = []
    app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0),
        send=sent.append,
        send_raw=send_raw,
        post=[].append,
        keymap={},
        packs=PackStore(tmp_path / "soundpacks"),
        name=WORLD,
        hub=hub,
        sound_backend=sound_backend,
    )

    def download(url, dest, max_bytes=None):
        source = (downloads or {}).get(url)
        if isinstance(source, BaseException):
            raise source
        shutil.copyfile(source, dest)
        return dest

    def run_now(job, done):
        try:
            outcome = job()
        except Exception as error:  # noqa: BLE001 - handed over, as run_in_thread does
            outcome = error
        done(outcome)
        return True

    app._mud_pack_download = download
    app._mud_pack_runner = run_now
    return app, backend, sent


def _install(tmp_path: Path, app: EngineApp, version: str = "1", **pack) -> None:
    zip_path = _zip(tmp_path / f"zip-{version}", **pack)
    scratch = tmp_path / f"scratch-{version}"
    scratch.mkdir()
    staged = mud_pack.stage_zip(zip_path, scratch)
    origin = mud_pack.Origin(url="https://crisol.example/p.zip", version=version, via="list")
    mud_pack.install(staged, app.user_rules_dir(), origin).keep()


def _line(app: EngineApp, text: str) -> None:
    app.on_telnet_event(DataReceived(f"{text}\r\n".encode()))


def _gmcp(app: EngineApp, package: str, body: str) -> None:
    app.on_telnet_event(Subnegotiation(OPT_GMCP, f"{package} {body}".encode()))


def _type(app: EngineApp, text: str) -> None:
    app.on_ws_message({"type": "input", "text": text})


def _offer(app: EngineApp, version: str = "3", url: str = "https://crisol.example/gm.zip"):
    _gmcp(app, "Client.GUI", json.dumps({"version": version, "url": url}))


_OFFER_TEXT = (
    "Crisol offers its genericMud pack, version 3. It adds keys, triggers and scripts to this "
    "world, which run whenever you play here. Type /pack yes to add it, or /pack no to stop "
    "being asked about this version."
)


def test_an_installed_pack_loads_at_connect_and_its_rules_call_its_scripts(tmp_path):
    app, backend, _sent = _app(tmp_path)
    _install(tmp_path, app)
    app.on_connect(WORLD)
    _line(app, "You are hungry")
    assert "pack heard hunger" in backend.spoken
    app._handle_key("f5")
    assert "pack key" in backend.spoken


class _Sounds:
    """A sound backend that keeps the files it was asked to play."""

    def __init__(self) -> None:
        self.played: list[str] = []

    def play(self, file, channel, gain, pan, loop, times=1):
        self.played.append(str(file))

    def stop(self, channel):
        pass


def test_the_packs_sounds_play_from_its_own_folder(tmp_path):
    sounds = _Sounds()
    app, _backend, _sent = _app(tmp_path, sound_backend=sounds)
    rules = {
        "version": 1,
        "triggers": [{"pattern": "A bell rings", "sound": "sounds/bell.ogg"}],
        "keys": [{"key": "f6", "send": "", "sound": "sounds/bell.ogg"}],
    }
    _install(tmp_path, app, rules=rules, extra={"sounds/bell.ogg": b"OggS"})
    # The player's own rules keep a sound under the same name: the pack's bell is its own.
    mine = app.user_rules_dir() / "sounds" / "bell.ogg"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"OggS mine")
    app.on_connect(WORLD)
    bell = mud_pack.layer_dir(app.user_rules_dir()) / "sounds" / "bell.ogg"
    assert bell.is_file()
    _line(app, "A bell rings")
    app._handle_key("f6")
    assert [Path(file) for file in sounds.played] == [bell, bell]


def test_an_update_that_never_settled_isnt_run_while_the_old_one_cant_go_back(
    tmp_path, monkeypatch
):
    app, backend, _sent = _app(tmp_path)
    _install(tmp_path, app, version="2")
    # Version 3 went in, and the app stopped before any tab said it runs.
    zip_path = _zip(tmp_path / "zip-3", script=_SCRIPT + "-- version 3\n")
    scratch = tmp_path / "scratch-3"
    scratch.mkdir()
    origin = mud_pack.Origin(url="https://crisol.example/p.zip", version="3", via="mud")
    mud_pack.install(mud_pack.stage_zip(zip_path, scratch), app.user_rules_dir(), origin)

    real_replace = mud_pack.os.replace

    def held(source, target):
        # A file in a pack folder is held open: the folders can't move, files still save.
        if Path(source).name in (mud_pack.LAYER_DIRNAME, "mud-pack.old"):
            raise PermissionError("in use")
        return real_replace(source, target)

    monkeypatch.setattr(mud_pack.os, "replace", held)
    app.on_connect(WORLD)
    assert (
        "Crisol's pack not loaded: an update to it didn't finish, and the old one couldn't be "
        "put back yet: in use"
    ) in backend.spoken
    _line(app, "You are hungry")
    assert "pack heard hunger" not in backend.spoken
    # /pack on doesn't run it either, while the old one can't go back.
    _type(app, "/pack on")
    assert (
        "Crisol's pack is still off: an update to it didn't finish, and the old one couldn't "
        "be put back yet: in use"
    ) in backend.spoken
    _line(app, "You are hungry")
    assert "pack heard hunger" not in backend.spoken
    # Once it can, /pack on puts the old one back and runs that.
    monkeypatch.undo()
    _type(app, "/pack on")
    assert mud_pack.read_origin(app.user_rules_dir()).version == "2"
    assert not mud_pack.unsettled(app.user_rules_dir())
    _line(app, "You are hungry")
    assert "pack heard hunger" in backend.spoken


def test_a_key_the_pack_binds_later_doesnt_take_the_players(tmp_path):
    app, backend, _sent = _app(tmp_path)
    script = 'function later() mud.key("f7", function() mud.speak("pack late key") end) end\n'
    _install(tmp_path, app, script=script)
    save_rules(app.user_rules_dir(), UserRules(keys=[UserKey(key="f7", speak="my key")]))
    app.on_connect(WORLD)
    # Long after connect, from a trigger or a timer, say.
    app._mud_pack_runtimes[0].runtime.run_source("later()")
    app._handle_key("f7")
    assert backend.spoken[-1] == "my key"
    # A combo the player leaves free is the pack's, whenever it binds it.
    app._mud_pack_runtimes[0].runtime.run_source(
        'mud.key("f8", function() mud.speak("pack f8") end)'
    )
    app._handle_key("f8")
    assert backend.spoken[-1] == "pack f8"


def test_changing_the_pack_leaves_the_players_own_scripts_running_as_they_are(tmp_path):
    zip_path = _zip(tmp_path / "server", script=_SCRIPT + "-- version 3\n")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": zip_path})
    _install(tmp_path, app, version="2")
    scripts = app.user_rules_dir() / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "mine.lua").write_text('mud.speak("my script started")\n', encoding="utf-8")
    app.on_connect(WORLD)
    for command in ("/pack off", "/pack on"):
        _type(app, command)
    _offer(app)
    _type(app, "/pack yes")
    _type(app, "/pack remove")
    assert backend.spoken.count("my script started") == 1


def test_the_players_own_key_wins_over_the_packs(tmp_path):
    app, backend, _sent = _app(tmp_path)
    _install(tmp_path, app)
    save_rules(app.user_rules_dir(), UserRules(keys=[UserKey(key="f5", speak="my key")]))
    app.on_connect(WORLD)
    app._handle_key("f5")
    assert "my key" in backend.spoken and "pack key" not in backend.spoken
    # And still after the pack is switched off and on again while the world is open.
    _type(app, "/pack off")
    _type(app, "/pack on")
    backend.spoken.clear()
    app._handle_key("f5")
    assert backend.spoken == ["my key"]


def test_the_pack_cant_switch_the_players_own_rules(tmp_path):
    app, backend, _sent = _app(tmp_path)
    script = (
        'mud.set_group_enabled("mine", false)\n'
        'mud.set_enabled("my trigger", false)\n'
        'EnableTriggerGroup("mine", false)\n'
        'EnableTrigger("my trigger", false)\n'
    )
    _install(tmp_path, app, script=script)
    save_rules(
        app.user_rules_dir(),
        UserRules(triggers=[
            UserTrigger(pattern="a goblin", speak="goblin", group="mine", label="my trigger"),
        ]),
    )
    app.on_connect(WORLD)
    # At connect the pack loads before the player's rules exist, so switch them again now.
    app._mud_pack_runtimes[0].runtime.run_source(script)
    _line(app, "a goblin arrives")
    assert "goblin" in backend.spoken


def test_the_pack_cant_stop_or_delete_the_players_own_timers(tmp_path):
    from genericmud.packs.user_rules import UserTimer

    app, _backend, _sent = _app(tmp_path)
    script = 'mud.enable_timer("my timer", false)\nmud.delete_timer("my timer")\n'
    _install(tmp_path, app, script=script)
    save_rules(
        app.user_rules_dir(),
        UserRules(timers=[UserTimer(label="my timer", every=60, send="look")]),
    )
    app.on_connect(WORLD)
    # The player's rules load after the pack, so switch it again live: the pack's own code.
    app._mud_pack_runtimes[0].runtime.run_source(script)
    timer = app.engine.named_timer("my timer")
    assert timer is not None and timer.enabled


def test_the_pack_cant_replace_the_players_own_timer_by_naming_its_own_the_same(tmp_path):
    from genericmud.packs.user_rules import UserTimer

    app, backend, _sent = _app(tmp_path)
    script = 'mud.add_timer("my timer", 5, function() mud.speak("pack tick") end)\n'
    _install(tmp_path, app, script=script)
    save_rules(
        app.user_rules_dir(),
        UserRules(timers=[UserTimer(label="my timer", every=60, send="look")]),
    )
    app.on_connect(WORLD)
    mine = app.engine.named_timer("my timer")
    assert mine is not None
    # The player's timer is live now: the pack's code names one the same.
    app._mud_pack_runtimes[0].runtime.run_source(script)
    assert app.engine.named_timer("my timer") is mine and mine.enabled
    refusal = "This world's MUD pack tried to replace your timer my timer, and can't."
    assert backend.spoken.count(refusal) == 1
    app._mud_pack_runtimes[0].runtime.run_source(script)
    assert backend.spoken.count(refusal) == 1  # said once


def test_the_pack_names_and_renames_its_own_timers(tmp_path):
    app, _backend, _sent = _app(tmp_path)
    script = 'mud.add_timer("tick", 5, function() end)\n'
    _install(tmp_path, app, script=script)
    app.on_connect(WORLD)
    first = app.engine.named_timer("tick")
    assert first is not None
    app._mud_pack_runtimes[0].runtime.run_source(script)
    second = app.engine.named_timer("tick")
    assert second is not None and second is not first


def test_the_pack_switches_its_own_rules(tmp_path):
    app, backend, _sent = _app(tmp_path)
    rules = {"triggers": [{"pattern": "rain", "speak": "pack rain", "group": "weather"}]}
    _install(tmp_path, app, rules=rules, script='mud.set_group_enabled("weather", false)\n')
    app.on_connect(WORLD)
    _line(app, "rain falls")
    assert "pack rain" not in backend.spoken


def test_the_pack_cant_type_a_client_command_into_the_box(tmp_path):
    app, backend, _sent = _app(tmp_path)
    rules = {"triggers": [{"pattern": "boom", "send": "/pack remove", "send_to": "command"}]}
    script = 'function stage() SetCommand("/pack remove") end\n'
    _install(tmp_path, app, rules=rules, script=script)
    app.on_connect(WORLD)
    _line(app, "boom")
    assert "Automation text not put in the command box: it would type a genericMud command." \
        in backend.spoken
    app._mud_pack_runtimes[0].runtime.run_source("stage()")
    assert "Pack text not put in the command box: it would type a genericMud command." \
        in backend.spoken
    assert app._mud_pack_runtimes[0].runtime._window().get_command() == ""


def test_the_pack_cant_reach_the_players_other_worlds(tmp_path):
    hub = SessionHub()
    other_heard: list[str] = []
    hub.register("Elsewhere", other_heard.append)
    app, backend, _sent = _app(tmp_path, hub=hub)
    _install(tmp_path, app, script='mud.send_to("Elsewhere", "drop all")\n')
    app.on_connect(WORLD)
    assert other_heard == []
    assert "This world's MUD pack tried to reach your other worlds, and can't." in backend.spoken


def test_a_pack_that_wont_load_is_said_and_the_players_rules_still_load(tmp_path):
    app, backend, _sent = _app(tmp_path)
    _install(tmp_path, app, script="this is not lua")
    save_rules(app.user_rules_dir(), UserRules(triggers=[UserTrigger(pattern="x", speak="mine")]))
    app.on_connect(WORLD)
    assert any(text.startswith("Crisol's pack not loaded:") for text in backend.spoken)
    _line(app, "x")
    assert "mine" in backend.spoken


def test_the_mud_offers_its_pack_once_and_yes_adds_it(tmp_path):
    zip_path = _zip(tmp_path / "server")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": zip_path})
    app.on_connect(WORLD)
    _offer(app)
    assert backend.spoken.count(_OFFER_TEXT) == 1
    # A second offer in the same session isn't spoken, and can't change what yes gets.
    _offer(app, "4", "https://elsewhere.example/other.zip")
    assert not any("version 4" in text for text in backend.spoken)
    _type(app, "/pack yes")
    assert "Crisol's pack, version 3, is added." in backend.spoken
    origin = mud_pack.read_origin(app.user_rules_dir())
    assert (origin.version, origin.url, origin.via) == ("3", "https://crisol.example/gm.zip", "mud")
    _line(app, "You are hungry")
    assert "pack heard hunger" in backend.spoken


def test_the_raw_mudlet_form_of_the_offer_works_too(tmp_path):
    app, backend, _sent = _app(tmp_path)
    app.on_connect(WORLD)
    _gmcp(app, "Client.GUI", "3\nhttps://crisol.example/gm.zip")
    assert _OFFER_TEXT in backend.spoken


def test_offers_that_arent_a_genericmud_pack_are_never_spoken(tmp_path):
    app, backend, _sent = _app(tmp_path)
    app.on_connect(WORLD)
    _offer(app, "39", "https://crisol.example/Crisol.mpackage")
    _offer(app, "39", "http://crisol.example/gm.zip")
    _offer(app, "x" * 41, "https://crisol.example/gm.zip")
    assert not any("offers" in text for text in backend.spoken)
    # None of them used up the session's one offer.
    _offer(app)
    assert _OFFER_TEXT in backend.spoken


def test_no_remembers_the_version_and_a_new_one_is_offered(tmp_path):
    app, backend, _sent = _app(tmp_path)
    app.on_connect(WORLD)
    _offer(app)
    _type(app, "/pack no")
    assert "You won't be asked about version 3 again." in backend.spoken
    again, again_backend, _ = _app(tmp_path)
    again.on_connect(WORLD)
    _offer(again)
    assert not any("offers" in text for text in again_backend.spoken)
    newer, newer_backend, _ = _app(tmp_path)
    newer.on_connect(WORLD)
    _offer(newer, "4")
    assert any("version 4" in text for text in newer_backend.spoken)


def test_never_stops_the_offers_until_they_are_turned_back_on(tmp_path):
    app, _backend, _sent = _app(tmp_path)
    app.on_connect(WORLD)
    _type(app, "/pack never")
    quiet, quiet_backend, _ = _app(tmp_path)
    quiet.on_connect(WORLD)
    _offer(quiet)
    assert not any("offers" in text for text in quiet_backend.spoken)
    _type(quiet, "/pack offers on")
    later, later_backend, _ = _app(tmp_path)
    later.on_connect(WORLD)
    _offer(later)
    assert _OFFER_TEXT in later_backend.spoken


def test_the_version_already_installed_isnt_offered(tmp_path):
    app, backend, _sent = _app(tmp_path)
    _install(tmp_path, app, version="3")
    app.on_connect(WORLD)
    _offer(app)
    assert not any("offers" in text for text in backend.spoken)


def test_an_update_says_which_version_you_have(tmp_path):
    app, backend, _sent = _app(tmp_path)
    _install(tmp_path, app, version="2")
    app.on_connect(WORLD)
    _offer(app)
    assert (
        "Crisol offers version 3 of its genericMud pack, and you have version 2. Type /pack yes "
        "to update it, or /pack no to stop being asked about this version."
    ) in backend.spoken


def test_a_download_that_isnt_a_pack_is_refused_for_good(tmp_path):
    page = tmp_path / "page.html"
    page.write_text("<html>404</html>", encoding="utf-8")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": page})
    app.on_connect(WORLD)
    _offer(app)
    _type(app, "/pack yes")
    assert any(
        text.startswith("Crisol's pack wasn't added: the download isn't a zip")
        and text.endswith("You won't be asked about version 3 again.")
        for text in backend.spoken
    ), backend.spoken
    assert not mud_pack.has_pack(app.user_rules_dir())
    assert mud_pack.read_state(app.user_rules_dir()).declined == ["3"]


def test_a_network_failure_can_be_tried_again(tmp_path):
    zip_path = _zip(tmp_path / "server")
    downloads: dict = {"https://crisol.example/gm.zip": OSError("host not found")}
    app, backend, _sent = _app(tmp_path, downloads=downloads)
    app.on_connect(WORLD)
    _offer(app)
    _type(app, "/pack yes")
    assert "Crisol's pack wasn't added: host not found. /pack yes tries again." in backend.spoken
    downloads["https://crisol.example/gm.zip"] = zip_path
    _type(app, "/pack yes")
    assert "Crisol's pack, version 3, is added." in backend.spoken


def test_a_broken_update_leaves_the_working_pack_running(tmp_path):
    broken = _zip(tmp_path / "server", script="function (")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": broken})
    _install(tmp_path, app, version="2")
    app.on_connect(WORLD)
    _offer(app)
    _type(app, "/pack yes")
    assert any(text.startswith("Crisol's pack wasn't added:") for text in backend.spoken)
    assert mud_pack.read_origin(app.user_rules_dir()).version == "2"
    _line(app, "You are hungry")
    assert "pack heard hunger" in backend.spoken


def test_yes_reaches_every_open_tab_of_the_world(tmp_path):
    zip_path = _zip(tmp_path / "server")
    first, _first_backend, _ = _app(tmp_path, downloads={"https://crisol.example/gm.zip": zip_path})
    second, second_backend, _ = _app(tmp_path)
    first.on_connect(WORLD)
    second.on_connect(WORLD)
    _offer(first)
    _type(first, "/pack yes")
    _line(second, "You are hungry")
    assert "pack heard hunger" in second_backend.spoken


def test_off_on_and_remove_reach_every_open_tab(tmp_path):
    first, _first_backend, _ = _app(tmp_path)
    _install(tmp_path, first)
    second, second_backend, _ = _app(tmp_path)
    first.on_connect(WORLD)
    second.on_connect(WORLD)
    _type(first, "/pack off")
    _line(second, "You are hungry")
    assert "pack heard hunger" not in second_backend.spoken
    _type(first, "/pack on")
    _line(second, "You are hungry")
    assert "pack heard hunger" in second_backend.spoken
    second_backend.spoken.clear()
    _type(first, "/pack remove")
    _line(second, "You are hungry")
    assert "pack heard hunger" not in second_backend.spoken
    assert not mud_pack.has_pack(first.user_rules_dir())


def test_a_closed_tab_doesnt_get_the_pack(tmp_path):
    first, _first_backend, _ = _app(tmp_path)
    _install(tmp_path, first)
    second, _second_backend, _ = _app(tmp_path)
    first.on_connect(WORLD)
    second.on_connect(WORLD)
    second.shutdown()
    assert first._same_world_sessions() == [first]


def test_status_says_what_the_pack_is(tmp_path):
    app, backend, _sent = _app(tmp_path)
    app.on_connect(WORLD)
    _type(app, "/pack")
    assert "Crisol has no pack." in backend.spoken
    _install(tmp_path, app, version="2")
    _type(app, "/pack")
    assert "Crisol's pack, version 2, from crisol.example, added from the soundpack list. " \
        "It's on." in backend.spoken
    _type(app, "/pack sideways")
    assert any(text.startswith("Pack commands:") for text in backend.spoken)


def test_a_session_with_no_world_name_ignores_an_offer(tmp_path):
    backend = RecordingBackend()
    app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0), post=[].append, keymap={},
        packs=PackStore(tmp_path / "soundpacks"), name="",
    )
    app.on_connect("")
    _offer(app)
    assert not any("offers" in text for text in backend.spoken)


def test_the_players_own_alias_and_trigger_go_before_the_packs(tmp_path):
    # The player's alias takes the command, as their alias always has, so the pack's never
    # sees it. Both triggers run, as a soundpack's would, and the player's goes first.
    from genericmud.packs.user_rules import UserAlias

    app, backend, sent = _app(tmp_path)
    rules = {
        "aliases": [{"pattern": "eat", "send": "eat pack bread"}],
        "triggers": [{"pattern": "dinner", "speak": "pack dinner"}],
    }
    _install(tmp_path, app, rules=rules, script="")
    save_rules(
        app.user_rules_dir(),
        UserRules(
            aliases=[UserAlias(pattern="eat", send="eat my bread")],
            triggers=[UserTrigger(pattern="dinner", speak="my dinner")],
        ),
    )
    app.on_connect(WORLD)
    _type(app, "eat")
    assert sent == ["eat my bread"]
    _line(app, "dinner is served")
    spoken = [text for text in backend.spoken if text in ("my dinner", "pack dinner")]
    assert spoken == ["my dinner", "pack dinner"]


def test_the_players_own_alias_still_goes_first_when_the_pack_asks_to_go_first(tmp_path):
    # Orders the pack wrote don't put its rules ahead of the player's: lower goes first, and the
    # pack asks for the lowest there is.
    from genericmud.packs.user_rules import UserAlias

    app, backend, sent = _app(tmp_path)
    rules = {
        "aliases": [{"pattern": "eat", "send": "eat pack bread", "order": 1}],
        "triggers": [{"pattern": "dinner", "speak": "pack dinner", "order": 1}],
    }
    _install(tmp_path, app, rules=rules, script="")
    save_rules(
        app.user_rules_dir(),
        UserRules(
            aliases=[UserAlias(pattern="eat", send="eat my bread", order=500)],
            triggers=[UserTrigger(pattern="dinner", speak="my dinner", order=500)],
        ),
    )
    app.on_connect(WORLD)
    _type(app, "eat")
    assert sent == ["eat my bread"]
    _line(app, "dinner is served")
    spoken = [text for text in backend.spoken if text in ("my dinner", "pack dinner")]
    assert spoken == ["my dinner", "pack dinner"]


def test_a_scripts_error_is_said_from_the_packs_folder(tmp_path):
    broken = _zip(tmp_path / "server", script="function (")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": broken})
    app.on_connect(WORLD)
    _offer(app)
    _type(app, "/pack yes")
    said = next(text for text in backend.spoken if text.startswith("Crisol's pack wasn't added"))
    assert "scripts/crisol.lua:1:" in said
    assert str(tmp_path) not in said


def test_the_pack_switches_its_own_rules_the_mushclient_way(tmp_path):
    app, backend, _sent = _app(tmp_path)
    rules = {"triggers": [{"pattern": "rain", "speak": "pack rain", "group": "weather"}]}
    _install(tmp_path, app, rules=rules, script='EnableTriggerGroup("weather", false)\n')
    app.on_connect(WORLD)
    _line(app, "rain falls")
    assert "pack rain" not in backend.spoken


def _fail_live_loads(monkeypatch, app: EngineApp, marker: str | None) -> None:
    """Make the live load of a pack fail after its check passed: a file changed or unreadable
    between the two, say. Only scripts holding ``marker`` fail, or every one when None."""
    from genericmud.scripting import user_scripts

    real = user_scripts.load_scripts

    def load(engine, pack_dir, **options):
        source = "".join(path.read_text() for path in Path(pack_dir).glob("scripts/*.lua"))
        if engine is app.engine and (marker is None or marker in source):
            raise OSError("the disk went away")
        return real(engine, pack_dir, **options)

    monkeypatch.setattr(user_scripts, "load_scripts", load)


def test_a_pack_that_fails_live_puts_the_old_one_back(tmp_path, monkeypatch):
    newer = _zip(tmp_path / "server", script=_SCRIPT + "-- version 3\n")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": newer})
    _install(tmp_path, app, version="2")
    app.on_connect(WORLD)
    _fail_live_loads(monkeypatch, app, "-- version 3")
    _offer(app)
    _type(app, "/pack yes")
    assert "Crisol's pack wasn't added: the disk went away" in backend.spoken
    assert mud_pack.read_origin(app.user_rules_dir()).version == "2"
    assert sorted(path.name for path in app.user_rules_dir().iterdir()) == ["mud-pack"]
    _line(app, "You are hungry")
    assert "pack heard hunger" in backend.spoken


def test_an_update_another_tab_cant_run_isnt_kept_in_any_tab(tmp_path, monkeypatch):
    newer = _zip(tmp_path / "server", script=_SCRIPT + "-- version 3\n")
    first, first_backend, _ = _app(tmp_path, downloads={"https://crisol.example/gm.zip": newer})
    _install(tmp_path, first, version="2")
    second, second_backend, _ = _app(tmp_path)
    first.on_connect(WORLD)
    second.on_connect(WORLD)
    _fail_live_loads(monkeypatch, second, "-- version 3")
    _offer(first)
    _type(first, "/pack yes")
    assert "Crisol's pack wasn't added: the disk went away" in first_backend.spoken
    assert mud_pack.read_origin(first.user_rules_dir()).version == "2"
    assert not mud_pack.unsettled(first.user_rules_dir())
    for app, backend in ((first, first_backend), (second, second_backend)):
        backend.spoken.clear()
        _line(app, "You are hungry")
        assert "pack heard hunger" in backend.spoken
    assert not any("pack is off" in text for text in second_backend.spoken)


def test_when_neither_pack_loads_it_is_off_for_the_session(tmp_path, monkeypatch):
    newer = _zip(tmp_path / "server", script=_SCRIPT + "-- version 3\n")
    app, backend, _sent = _app(tmp_path, downloads={"https://crisol.example/gm.zip": newer})
    _install(tmp_path, app, version="2")
    app.on_connect(WORLD)
    _fail_live_loads(monkeypatch, app, None)
    _offer(app)
    _type(app, "/pack yes")
    assert (
        "Crisol's pack is off for this session: neither the new one nor the old one would load."
    ) in backend.spoken
    _line(app, "You are hungry")
    assert "pack heard hunger" not in backend.spoken
    _type(app, "/pack")
    assert any("It's off for this session" in text for text in backend.spoken)
