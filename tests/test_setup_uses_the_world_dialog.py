"""Setting a soundpack up asks about its world in the ordinary world dialog.

The setup wizard used to build its own cut-down version of the world dialog: no "When I press
OK" choice, so OK always connected, and its own save/connect/trust sequence beside New World's.
Nothing kept the two in step, and a player who wanted to set the pack up now and connect later
had no way to say so. Both now come through saved_worlds' _show_world_dialog.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from genericmud.config.worlds import World  # noqa: E402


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


class _Packs:
    """The pack store as the wizard uses it: enabling, trusting, and finding the audio."""

    def __init__(self, bundles_sounds: bool, trusted: bool = False) -> None:
        self._bundles_sounds = bundles_sounds
        self.trusted = trusted
        self.calls: list[tuple] = []

    def is_trusted(self, pack_id: str) -> bool:
        return self.trusted

    def enable(self, pack_id: str, world: str) -> None:
        self.calls.append(("enable", pack_id, world))

    def trust(self, pack_id: str) -> None:
        self.trusted = True
        self.calls.append(("trust", pack_id))

    def pack_dir(self, pack_id: str):
        return _PackDir(self._bundles_sounds)


class _PackDir:
    def __init__(self, bundles_sounds: bool) -> None:
        self._bundles_sounds = bundles_sounds

    def rglob(self, _pattern: str):
        return [SimpleNamespace(suffix=".ogg")] if self._bundles_sounds else []


@pytest.fixture
def frame(monkeypatch):
    from genericmud.ui import main_window, saved_worlds

    stub = main_window.GenericMudFrame.__new__(main_window.GenericMudFrame)
    stub._credentials = None
    stub.said: list[str] = []
    stub.announce = stub.said.append
    stub.opened: list[World] = []
    stub.open_session = stub.opened.append
    stub.saved: list[World] = []
    stub._save_world = lambda world, replacing=None: stub.saved.append(world) or True
    stub._packs = _Packs(bundles_sounds=True)
    stub._diag = None
    monkeypatch.setattr(saved_worlds, "WorldDialog", _FakeWorldDialog)
    _FakeWorldDialog.asked = []
    _FakeWorldDialog.save = True
    _FakeWorldDialog.connect = True
    _FakeWorldDialog.trust = True
    _FakeWorldDialog.world = World("Clok", "clok.contrarium.net", 4000)
    return stub


class _FakeWorldDialog:
    """The world dialog without a screen; the class attributes speak for the player."""

    asked: list[dict] = []
    save = True
    connect = True
    trust = True
    world: World | None = None

    def __init__(self, parent, **kwargs) -> None:
        type(self).asked.append({"parent": parent, **kwargs})
        self._world = type(self).world

    def ShowModal(self):
        return wx.ID_OK

    def Destroy(self) -> None:
        pass

    def get_world(self):
        return self._world

    def should_save(self) -> bool:
        return type(self).save

    def should_connect(self) -> bool:
        return type(self).connect

    def should_trust(self) -> bool:
        return type(self).trust


def _result(world: World | None) -> SimpleNamespace:
    manifest = SimpleNamespace(id="clok-bundle", name="Clok", dialect="mushclient")
    return SimpleNamespace(manifest=manifest, world=world)


def _finish(frame, world: World | None) -> None:
    from genericmud.ui.soundpack_setup import SoundpackSetupMixin

    SoundpackSetupMixin._finish_setup(frame, _result(world))


def test_the_setup_dialog_offers_the_same_choices_as_new_world(app, frame):
    _finish(frame, World("Clok", "clok.contrarium.net", 4000))
    [asked] = _FakeWorldDialog.asked
    assert asked["show_save"] is True
    assert asked["show_connect"] is True
    assert asked["save_default"] is True


def test_the_setup_dialog_still_offers_trust_for_a_mushclient_pack(app, frame):
    _finish(frame, World("Clok", "clok.contrarium.net", 4000))
    assert _FakeWorldDialog.asked[0]["offer_trust"] is True


def test_a_set_up_pack_can_be_saved_without_connecting(app, frame):
    _FakeWorldDialog.connect = False
    _finish(frame, World("Clok", "clok.contrarium.net", 4000))
    assert frame.opened == []
    assert frame.saved == [_FakeWorldDialog.world]
    assert frame.said == ["Clok saved. Press Control O when you want to connect to it."]


def test_the_pack_is_bound_to_the_world_before_its_session_opens(app, frame):
    order: list[str] = []
    frame.open_session = lambda world: order.append(f"connect {world.name}")
    frame._packs.enable = lambda pack_id, world: order.append(f"enable {pack_id} {world}")
    _finish(frame, World("Clok", "clok.contrarium.net", 4000))
    assert order == ["enable clok-bundle Clok", "connect Clok"]
    assert frame._packs.trusted is True  # the trust box was ticked, so its scripts may run


def test_a_pack_whose_sounds_are_separate_says_where_to_point_them(app, frame):
    frame._packs = _Packs(bundles_sounds=False)
    _finish(frame, World("Cosmic Rage", "cosmic.example", 4000))
    note = _FakeWorldDialog.asked[0]["note"]
    assert "ships no sounds of its own" in note and "Sounds folder" in note


def test_cancelling_says_nothing_was_saved_and_connects_nothing(app, frame):
    world = World("Clok", "clok.contrarium.net", 4000)
    _FakeWorldDialog.world = world

    class _Cancelled(_FakeWorldDialog):
        def ShowModal(self):
            return wx.ID_CANCEL

    from genericmud.ui import saved_worlds

    saved_worlds.WorldDialog = _Cancelled
    _finish(frame, world)
    assert frame.opened == [] and frame.saved == []
    # No world is saved, so the Connect menu doesn't have it: the announcement must not send the
    # player there. (Whatever installing the pack did before this stays as it was: Cancel
    # adds nothing to it.)
    assert frame._packs.calls == []
    assert frame.said == [
        "No world was saved. The Clok soundpack is still installed: set it up again from the "
        "Soundpacks menu, or turn it on for a saved world in Manage installed soundpacks, "
        "Control P."
    ]
