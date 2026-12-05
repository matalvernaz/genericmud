"""A soundpack genericMud refuses says why, in the log and out loud.

The pack store raises plain ValueErrors as well as its own PackError -- an unrecognised folder
is UnknownDialect. A handler that catches only PackError/OSError lets that escape into the wx
event loop, which has nowhere to show it: the player heard nothing and the log stopped at
install.start. Installing a downloaded MUSHclient bundle (a folder with two loose scripts and
the real world inside worlds/) did exactly that.
"""

from __future__ import annotations

import sys

import pytest

wx = pytest.importorskip("wx")

from genericmud.packs.manifest import PackManifest, UnknownDialect  # noqa: E402
from tests.helpers import RecordingDiag  # noqa: E402

_PROBLEM = (
    r"C:\Users\me\Downloads\clok_bundle has no pack.toml and 2 script files "
    "(need exactly one, or pass entry= to pick the load script)"
)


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


@pytest.fixture
def said(monkeypatch):
    """The message boxes the player would have had to dismiss."""
    boxes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        wx, "MessageBox", lambda message, caption="", *a, **k: boxes.append((message, caption))
    )
    return boxes


class _Store:
    """A pack store whose install either works or refuses the way the real one does."""

    def __init__(self, error: Exception | None) -> None:
        self._error = error

    def installed(self):
        return []

    def install(self, source, replace=False):
        if self._error is not None:
            raise self._error
        return PackManifest(id="clok", name="Clok", dialect="mushclient", entry="world.MCL")


class _Wizard:
    """The soundpack setup mixin with just the pieces the install step touches."""

    def __init__(self) -> None:
        self.announced: list[str] = []
        self._diag = RecordingDiag()
        self._packs = None

    def announce(self, text: str) -> None:
        self.announced.append(text)


def _manager(store):
    from genericmud.ui.soundpack_manager import PackManagerDialog

    return PackManagerDialog(None, store, [], None, diag=RecordingDiag())


def test_the_install_button_says_why_a_folder_is_not_a_pack(app, said):
    dialog = _manager(_Store(UnknownDialect(_PROBLEM)))
    try:
        dialog._install(r"C:\Users\me\Downloads\clok_bundle")
    finally:
        dialog.Destroy()
    assert [message for message, _caption in said] == [_PROBLEM]
    assert said[0][1] == "Install failed"


def test_the_install_button_logs_the_refusal_it_says(app, said):
    dialog = _manager(_Store(UnknownDialect(_PROBLEM)))
    try:
        dialog._install(r"C:\Users\me\Downloads\clok_bundle")
    finally:
        dialog.Destroy()
    diag = dialog._diag
    assert "UnknownDialect" in diag.fields("install.failed")["error"]
    assert diag.fields("install.failed")["source"] == r"C:\Users\me\Downloads\clok_bundle"
    assert "install.done" not in diag.stages()


def test_a_good_folder_still_installs_and_says_so(app, said):
    dialog = _manager(_Store(None))
    try:
        dialog._install(r"C:\Users\me\Downloads\clok_folder")
    finally:
        dialog.Destroy()
    assert said[0][1] == "Installed"
    assert dialog._diag.fields("install.done")["id"] == "clok"


def test_the_setup_wizard_says_why_it_could_not_set_a_pack_up(app, said, monkeypatch, tmp_path):
    from genericmud.ui import soundpack_setup

    folder = tmp_path / "clok_bundle"
    folder.mkdir()
    (folder / "world.MCL").write_text("<!-- a world the wizard can find -->", encoding="utf-8")

    class _FolderDialog:
        def __init__(self, _parent, _title) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def ShowModal(self):
            return wx.ID_OK

        def GetPath(self):
            return str(folder)

    def refuse(*_args, **_kwargs):
        raise UnknownDialect(_PROBLEM)

    monkeypatch.setattr(soundpack_setup.wx, "DirDialog", _FolderDialog)
    monkeypatch.setattr(soundpack_setup, "setup_pack", refuse)
    wizard = _Wizard()
    soundpack_setup.SoundpackSetupMixin._on_setup_pack(wizard, None)

    assert wizard.announced == ["Setting up the soundpack."]
    assert [message for message, _caption in said] == [_PROBLEM]
    assert said[0][1] == "Set up failed"
    assert "UnknownDialect" in wizard._diag.fields("setup.failed")["error"]
