"""Adding a genericMud pack from the native window: the soundpack list and Manage soundpacks."""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from genericmud.config.worlds import World
from genericmud.packs import PackStore, mud_pack, vault
from genericmud.packs.manifest import PackManifest
from genericmud.packs.store import (
    GENERICMUD_FOLDER_REFUSAL,
    GENERICMUD_ZIP_REFUSAL,
    PackError,
)
from genericmud.safepath import world_component

_META = {"name": "Crisol", "host": "crisol.example", "port": 4000}


def _pack_zip(folder: Path, *, script: str = "function hello() end\n") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "Crisol-genericMud.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("world.json", json.dumps(_META))
        archive.writestr("rules.json", json.dumps({"triggers": [{"pattern": "x", "speak": "y"}]}))
        archive.writestr("scripts/crisol.lua", script)
    return path


# --- the store and the Vault, no window needed ---


def test_the_store_refuses_a_genericmud_pack_zip_saying_where_it_goes(tmp_path):
    store = PackStore(tmp_path / "soundpacks")
    with pytest.raises(PackError) as refused:
        store.install(_pack_zip(tmp_path / "dl"))
    assert str(refused.value) == GENERICMUD_ZIP_REFUSAL
    assert store.installed() == []


def test_the_store_refuses_a_genericmud_pack_folder_saying_where_it_goes(tmp_path):
    folder = tmp_path / "unzipped"
    with zipfile.ZipFile(_pack_zip(tmp_path / "dl")) as archive:
        archive.extractall(folder)
    store = PackStore(tmp_path / "soundpacks")
    with pytest.raises(PackError) as refused:
        store.install(folder)
    assert str(refused.value) == GENERICMUD_FOLDER_REFUSAL
    assert store.installed() == []


def test_a_lua_soundpack_still_installs(tmp_path):
    folder = tmp_path / "hunt"
    folder.mkdir()
    (folder / "hunt.lua").write_text('mud.speak("hi")', encoding="utf-8")
    store = PackStore(tmp_path / "soundpacks")
    assert store.install(folder).id == "hunt"


@pytest.mark.parametrize("client", ["genericMud", "GenericMud", "generic mud", "genericmud "])
def test_the_vault_knows_a_genericmud_listing_however_it_is_spelt(client):
    pack = vault.VaultPack(id=1, name="Crisol", mud="Crisol", client=client, version="3",
                           status="active")
    assert pack.is_genericmud and pack.supported


def test_other_clients_are_not_genericmud():
    for client in ("Mush", "VIPMud", "Mudlet"):
        pack = vault.VaultPack(id=1, name="x", mud="x", client=client, version="", status="")
        assert not pack.is_genericmud


# --- the window ---

wx = pytest.importorskip("wx")


@pytest.fixture(scope="module")
def app():
    if sys.platform == "darwin":
        pytest.skip("wx needs a framework-build Python on macOS")
    try:
        application = wx.App(False)
    except BaseException as error:  # noqa: BLE001 - wx raises SystemExit with no display
        pytest.skip(f"wx can't start here: {error}")
    yield application
    del application


def test_a_genericmud_listing_is_always_downloaded_and_checked(app, tmp_path, monkeypatch):
    from genericmud.ui.soundpack_browser import VaultBrowserDialog

    served = _pack_zip(tmp_path / "server")
    fetched: list[str] = []

    def download(url, dest, **_kwargs):
        fetched.append(url)
        shutil.copyfile(served, dest)
        return Path(dest)

    monkeypatch.setattr(vault, "pack_downloads", lambda _id: [
        vault.VaultDownload(url="https://vault.example/crisol.zip", role="mirror", kind="zip"),
    ])
    monkeypatch.setattr(vault, "download", download)
    browser = VaultBrowserDialog.__new__(VaultBrowserDialog)
    said: list[str] = []
    browser._status = said.append
    browser._progress = lambda *_args: None
    # A soundpack of the same name in the store must not stand in for the download.
    browser._store = SimpleNamespace(installed=lambda: [
        PackManifest(id="crisol", name="Crisol", dialect="lua", entry="x.lua"),
    ])
    listing = vault.VaultPack(id=7, name="Crisol", mud="Crisol", client="genericMud",
                              version="3", status="active")

    ready = browser._fetch_and_setup(listing)
    try:
        assert isinstance(ready, mud_pack.ReadyPack)
        assert fetched == ["https://vault.example/crisol.zip"]
        assert (ready.origin.url, ready.origin.version, ready.origin.via) == (
            "https://vault.example/crisol.zip", "3", "list",
        )
        assert ready.world().host == "crisol.example"
        assert (ready.staged.root / "scripts" / "crisol.lua").is_file()
    finally:
        ready.discard()
    assert not ready.scratch.exists()


def test_a_genericmud_listing_that_wont_run_is_refused_and_cleaned_up(app, tmp_path, monkeypatch):
    from genericmud.ui import soundpack_browser
    from genericmud.ui.soundpack_browser import VaultBrowserDialog

    served = _pack_zip(tmp_path / "server", script="function (")
    monkeypatch.setattr(vault, "pack_downloads", lambda _id: [
        vault.VaultDownload(url="https://vault.example/crisol.zip", role="mirror", kind="zip"),
    ])
    monkeypatch.setattr(vault, "download", lambda url, dest, **_k: shutil.copyfile(served, dest))
    scratches: list[Path] = []
    real_mkdtemp = soundpack_browser.tempfile.mkdtemp

    def mkdtemp(**kwargs):
        scratches.append(Path(real_mkdtemp(**kwargs)))
        return str(scratches[-1])

    monkeypatch.setattr(soundpack_browser.tempfile, "mkdtemp", mkdtemp)
    browser = VaultBrowserDialog.__new__(VaultBrowserDialog)
    browser._status = lambda _message: None
    browser._progress = lambda *_args: None
    listing = vault.VaultPack(id=7, name="Crisol", mud="Crisol", client="genericMud",
                              version="3", status="active")
    with pytest.raises(ValueError, match="scripts/crisol.lua"):
        browser._fetch_and_setup(listing)
    assert scratches and not any(path.exists() for path in scratches)


class _FakeWorldDialog:
    """The world dialog without a screen; the class attributes speak for the player."""

    asked: list[dict] = []
    save = True
    connect = True
    cancel = False
    world: World | None = None

    def __init__(self, parent, **kwargs) -> None:
        type(self).asked.append(kwargs)

    def ShowModal(self):
        return wx.ID_CANCEL if type(self).cancel else wx.ID_OK

    def Destroy(self) -> None:
        pass

    def get_world(self):
        return type(self).world

    def should_save(self) -> bool:
        return type(self).save

    def should_connect(self) -> bool:
        return type(self).connect

    def should_trust(self) -> bool:
        return False


@pytest.fixture
def frame(app, tmp_path, monkeypatch):
    from genericmud.ui import main_window, saved_worlds, soundpack_setup

    stub = main_window.GenericMudFrame.__new__(main_window.GenericMudFrame)
    stub._credentials = None
    stub._diag = None
    stub.said = []
    stub.announce = stub.said.append
    stub.opened = []
    stub.saved = []
    stub.save_works = True
    stub._packs = SimpleNamespace(root=tmp_path / "config" / "soundpacks")
    stub.scheduled = []

    def run_on_loop(job, *args):
        # The session loop, run at once: the window waits for its answer.
        stub.scheduled.append(job)
        job(*args)

    stub._loop = SimpleNamespace(call_soon_threadsafe=run_on_loop)

    def open_session(world):
        # Its session loads the pack at connect, so it must be in place by now.
        folder = tmp_path / "config" / "userpacks" / world_component(world.name) / "mud-pack"
        stub.opened.append((world.name, folder.is_dir()))

    def save_world(world, replacing=None):
        if stub.save_works:
            stub.saved.append(world)
        return stub.save_works

    stub.open_session = open_session
    stub._save_world = save_world
    stub.saved_worlds = []
    monkeypatch.setattr(soundpack_setup, "load_worlds", lambda: stub.saved_worlds)
    monkeypatch.setattr(saved_worlds, "WorldDialog", _FakeWorldDialog)
    _FakeWorldDialog.asked = []
    _FakeWorldDialog.save = True
    _FakeWorldDialog.connect = True
    _FakeWorldDialog.cancel = False
    _FakeWorldDialog.world = World("Crisol", "crisol.example", 4000)
    return stub


def _ready(tmp_path: Path, script: str = "function hello() end\n") -> mud_pack.ReadyPack:
    from genericmud.app.mud_packs import prepare_pack

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return prepare_pack(
        _pack_zip(tmp_path / "dl", script=script), scratch, url="https://vault.example/c.zip",
        version="3", via="list",
    )


def _open_tab(tmp_path: Path, name: str = "Crisol"):
    """A session of world ``name`` that is up, as an open tab's is."""
    from genericmud.app import EngineApp
    from genericmud.voice.router import VoiceRouter
    from tests.helpers import RecordingBackend

    backend = RecordingBackend()
    session = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0),
        send=lambda _text: None,
        post=lambda _message: None,
        keymap={},
        packs=PackStore(tmp_path / "config" / "soundpacks"),
        name=name,
    )
    session.on_connect(name)
    return session, backend


def _old_pack_in(world_dir: Path, tmp_path: Path) -> None:
    """Version 1 of the pack, already in the world's folder."""
    scratch = tmp_path / "old-scratch"
    scratch.mkdir()
    zip_path = _pack_zip(tmp_path / "old-dl", script='function hello() mud.speak("old") end\n')
    staged = mud_pack.stage_zip(zip_path, scratch / "staged")
    origin = mud_pack.Origin(url="https://vault.example/c.zip", version="1", via="list")
    mud_pack.install(staged, world_dir, origin).keep()


def _finish(frame, ready) -> None:
    from genericmud.ui.soundpack_setup import SoundpackSetupMixin

    SoundpackSetupMixin._finish_setup(frame, ready)


def test_the_pack_goes_in_under_the_name_the_world_ends_up_with(frame, tmp_path):
    _FakeWorldDialog.world = World("Crisol Two", "crisol.example", 4000)
    ready = _ready(tmp_path)
    _finish(frame, ready)
    world_dir = tmp_path / "config" / "userpacks" / "Crisol_Two"
    assert mud_pack.read_origin(world_dir).version == "3"
    assert frame.opened == [("Crisol Two", True)]
    assert (world_dir / "mud-pack").is_dir()
    assert len(frame.scheduled) == 1  # put in place on the session loop, once
    assert "Crisol Two's genericMud pack is added." in frame.said
    assert not ready.scratch.exists()
    asked = _FakeWorldDialog.asked[0]
    assert asked["initial"].host == "crisol.example" and asked["show_connect"] is True


def test_the_pack_is_in_place_before_the_session_opens(frame, tmp_path):
    _finish(frame, _ready(tmp_path))
    assert frame.opened == [("Crisol", True)]


def test_connecting_without_saving_onto_another_servers_world_is_refused(frame, tmp_path):
    frame.saved_worlds = [World("Crisol", "elsewhere.example", 23)]
    _FakeWorldDialog.save = False
    ready = _ready(tmp_path)
    _finish(frame, ready)
    assert frame.opened == []
    assert not (tmp_path / "config" / "userpacks" / "Crisol").exists()
    assert any("saved world on another server" in text for text in frame.said)
    assert not ready.scratch.exists()


def test_connecting_without_saving_onto_the_same_server_adds_it(frame, tmp_path):
    frame.saved_worlds = [World("Crisol", "crisol.example", 4000)]
    _FakeWorldDialog.save = False
    _finish(frame, _ready(tmp_path))
    assert frame.opened == [("Crisol", True)]


def test_a_save_that_fails_adds_no_pack_and_connects_nothing(frame, tmp_path):
    frame.save_works = False
    _finish(frame, _ready(tmp_path))
    assert frame.opened == []
    assert not (tmp_path / "config" / "userpacks" / "Crisol").exists()


def test_cancelling_says_the_pack_wasnt_added_and_cleans_up(frame, tmp_path):
    _FakeWorldDialog.cancel = True
    ready = _ready(tmp_path)
    _finish(frame, ready)
    assert frame.said == ["No world was saved, and the Crisol pack wasn't added."]
    assert not ready.scratch.exists()
    assert not (tmp_path / "config" / "userpacks").exists()


def test_a_pack_that_cant_go_in_after_saving_says_so(frame, tmp_path):
    world_dir = tmp_path / "config" / "userpacks" / "Crisol"
    lock = mud_pack.world_lock(world_dir)
    assert lock.acquire(blocking=False)  # an open tab is changing the pack right now
    try:
        _finish(frame, _ready(tmp_path))
    finally:
        lock.release()
    assert frame.opened == []
    assert (
        "Crisol saved, but its pack wasn't added: that world's pack is being changed in an "
        "open tab right now"
    ) in frame.said


def test_an_open_tab_that_cant_run_the_new_pack_keeps_the_old_one(frame, tmp_path, monkeypatch):
    from genericmud.scripting import user_scripts

    world_dir = tmp_path / "config" / "userpacks" / "Crisol"
    _old_pack_in(world_dir, tmp_path)
    session, backend = _open_tab(tmp_path)
    try:
        real = user_scripts.load_scripts

        def load(engine, pack_dir, **options):
            # The open tab can't run version 3, though it passed its check.
            text = "".join(path.read_text() for path in Path(pack_dir).glob("scripts/*.lua"))
            if engine is session.engine and "version 3" in text:
                raise OSError("the disk went away")
            return real(engine, pack_dir, **options)

        monkeypatch.setattr(user_scripts, "load_scripts", load)
        _finish(frame, _ready(tmp_path, script="-- version 3\nfunction hello() end\n"))
        assert "Crisol saved, but its pack wasn't added: the disk went away" in frame.said
        assert frame.opened == []
        assert mud_pack.read_origin(world_dir).version == "1"
        assert not mud_pack.unsettled(world_dir)
        session._mud_pack_runtimes[0].runtime.run_source("hello()")
        assert "old" in backend.spoken
    finally:
        session.shutdown()


def test_an_open_tab_of_the_world_runs_the_new_pack(frame, tmp_path):
    world_dir = tmp_path / "config" / "userpacks" / "Crisol"
    _old_pack_in(world_dir, tmp_path)
    session, backend = _open_tab(tmp_path)
    try:
        _finish(frame, _ready(tmp_path, script='function hello() mud.speak("new") end\n'))
        assert mud_pack.read_origin(world_dir).version == "3"
        session._mud_pack_runtimes[0].runtime.run_source("hello()")
        assert backend.spoken[-1] == "new"
    finally:
        session.shutdown()


def test_a_world_kept_in_an_older_builds_folder_gets_the_pack_there(frame, tmp_path):
    # Older builds filed "Café" as "Caf". Its open tab reads its rules from there, and the
    # pack has to go there too, or the tab never loads it and a new tab loses the rules.
    from genericmud.packs.user_rules import UserRules, UserTrigger, save_rules
    from genericmud.safepath import legacy_world_component

    legacy = tmp_path / "config" / "userpacks" / legacy_world_component("Café")
    legacy.mkdir(parents=True)
    save_rules(legacy, UserRules(triggers=[UserTrigger(pattern="hi", speak="mine")]))
    session, backend = _open_tab(tmp_path, "Café")
    try:
        assert session.user_rules_dir() == legacy
        _FakeWorldDialog.world = World("Café", "crisol.example", 4000)
        _finish(frame, _ready(tmp_path, script='function hello() mud.speak("pack") end\n'))
        assert mud_pack.read_origin(legacy).version == "3"
        assert not (tmp_path / "config" / "userpacks" / world_component("Café")).exists()
        session._mud_pack_runtimes[0].runtime.run_source("hello()")
        assert backend.spoken[-1] == "pack"
    finally:
        session.shutdown()


def test_a_loop_too_busy_to_answer_changes_nothing(frame, tmp_path, monkeypatch):
    from genericmud.ui import soundpack_setup

    monkeypatch.setattr(soundpack_setup, "_MUD_PACK_INSTALL_TIMEOUT_S", 0.05)
    late: list[threading.Timer] = []

    def busy_loop(job, *args):
        # The loop gets to it, but only after the window has stopped waiting.
        late.append(threading.Timer(0.5, job, args))
        late[0].start()

    frame._loop = SimpleNamespace(call_soon_threadsafe=busy_loop)
    _finish(frame, _ready(tmp_path))
    late[0].join(timeout=5)
    assert (
        "Crisol saved, but its pack wasn't added: the open tabs were too busy to take it. Try "
        "again in a moment"
    ) in frame.said
    # The job ran late and did nothing, and the world is free to change.
    world_dir = tmp_path / "config" / "userpacks" / "Crisol"
    assert not mud_pack.has_pack(world_dir)
    lock = mud_pack.world_lock(world_dir)
    assert lock.acquire(blocking=False)
    lock.release()


def test_manage_soundpacks_hands_a_pack_zip_to_the_world_dialog(app, tmp_path, monkeypatch):
    from genericmud.ui import soundpack_manager
    from genericmud.ui.soundpack_manager import PackManagerDialog

    pack = _pack_zip(tmp_path / "dl")
    handed: list[str] = []

    class _Chooser:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def ShowModal(self):
            return wx.ID_OK

        def GetPath(self):
            return str(pack)

    monkeypatch.setattr(soundpack_manager.wx, "FileDialog", _Chooser)
    boxes: list[str] = []  # a real one would wait for a key nobody presses
    monkeypatch.setattr(
        soundpack_manager.wx, "MessageBox", lambda message, *a, **k: boxes.append(message)
    )
    store = PackStore(tmp_path / "soundpacks")
    dialog = PackManagerDialog(None, store, [], None, add_mud_pack=handed.append)
    elsewhere = wx.Button(dialog, label="elsewhere")
    stage = "away"
    failure: list[str] = []
    deadline = time.monotonic() + 5

    def poll():
        nonlocal stage
        try:
            assert time.monotonic() < deadline, (stage, wx.Window.FindFocus())
            if stage == "away":
                if elsewhere.HasFocus():
                    stage = "install"
                    dialog._on_install_file(None)  # the world dialog has come and gone
                    stage = "back"
                else:
                    elsewhere.SetFocus()
            elif stage == "back" and dialog._list.HasFocus():
                stage = "done"
        except AssertionError as error:
            failure.append(str(error))
            stage = "done"
        if stage == "done":
            timer.Stop()
            app.ExitMainLoop()

    timer = wx.Timer()
    timer.Bind(wx.EVT_TIMER, lambda _event: poll())
    try:
        dialog.Show()
        dialog.Raise()
        timer.Start(20)
        app.MainLoop()
    finally:
        timer.Stop()
        dialog.Destroy()
    assert failure == []
    assert boxes == []
    assert handed == [str(pack)]
    assert store.installed() == []


def test_the_setup_wizard_refuses_a_genericmud_folder(app, tmp_path, monkeypatch):
    from genericmud.ui import soundpack_setup

    folder = tmp_path / "unzipped"
    with zipfile.ZipFile(_pack_zip(tmp_path / "dl")) as archive:
        archive.extractall(folder)
    boxes: list[str] = []
    monkeypatch.setattr(
        soundpack_setup.wx, "MessageBox", lambda message, *a, **k: boxes.append(message)
    )

    class _FolderDialog:
        def __init__(self, *_args) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def ShowModal(self):
            return wx.ID_OK

        def GetPath(self):
            return str(folder)

    monkeypatch.setattr(soundpack_setup.wx, "DirDialog", _FolderDialog)
    wizard = SimpleNamespace(announce=lambda _t: None, _diag=None, _packs=None)
    soundpack_setup.SoundpackSetupMixin._on_setup_pack(wizard, None)
    assert boxes == [GENERICMUD_FOLDER_REFUSAL]
