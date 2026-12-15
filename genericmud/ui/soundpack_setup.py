"""The main window's soundpack setup: from a folder or the online browser, then connecting.

A set-up pack's world is confirmed in the world dialog before anything connects.
"""

from __future__ import annotations

import concurrent.futures
import shutil
import tempfile
import traceback
from pathlib import Path

import wx

from genericmud.app.mud_packs import install_ready_pack, prepare_pack
from genericmud.app.world_files import resolve_world_path
from genericmud.config.worlds import World, load_worlds
from genericmud.packs import detect_entry, entry_problem, mud_pack, setup_pack
from genericmud.packs.manifest import CODE_EXEC_DIALECTS
from genericmud.packs.store import GENERICMUD_FOLDER_REFUSAL
from genericmud.ui.saved_worlds import _CANCELLED
from genericmud.ui.soundpack_browser import VaultBrowserDialog

_PACK_SOUND_SUFFIXES = frozenset({".wav", ".ogg", ".mp3", ".flac"})  # bundled-audio detection
# How long the window waits for the open tabs to take a genericMud pack before giving up.
_MUD_PACK_INSTALL_TIMEOUT_S = 15.0


def _world_folder(userpacks: Path, name: str, saved: list[World]) -> Path:
    """The folder world ``name`` keeps its rules and pack in: where its session looks, an
    older build's folder included (see world_files.resolve_world_path)."""
    return resolve_world_path(userpacks, name, lambda: [world.name for world in saved])


def _held_by_another_server(world: World, userpacks: Path) -> bool:
    """Whether a saved world on another server keeps its rules in the folder this name uses.

    Connecting without saving leaves that saved world as it is, so its folder is still its own:
    a pack put there would run whenever the player plays that other world.
    """
    saved = load_worlds()
    folder = str(_world_folder(userpacks, world.name, saved)).casefold()
    return any(
        str(_world_folder(userpacks, other.name, saved)).casefold() == folder
        and (other.host, other.port) != (world.host, world.port)
        for other in saved
    )


def _saved_on_same_server(world: World) -> bool:
    """Whether a saved world of this name points at the same server. Logins are kept by world
    name, so a soundpack's world that only shares a saved world's name must not be offered
    that world's login: it would be sent to the pack's server instead."""
    return any(
        saved.name == world.name and saved.host == world.host and saved.port == world.port
        for saved in load_worlds()
    )


class SoundpackSetupMixin:
    """The main window's soundpack setup, for GenericMudFrame (main_window.py).

    Uses _credentials, _diag and _packs from GenericMudFrame.__init__, the window's announce and
    open_session, and saved_worlds' _save_world.
    """

    def _on_setup_pack(self, _event: wx.CommandEvent) -> None:
        """Wizard: pick an extracted pack folder, derive its world, confirm, connect."""
        with wx.DirDialog(self, "Choose an already-unzipped soundpack folder") as dialog:
            if dialog.ShowModal() != wx.ID_OK:
                return
            folder = dialog.GetPath()
        if mud_pack.is_genericmud_pack(Path(folder)):
            # Its scripts folder looks like a Lua pack's, so it would half-install as one.
            wx.MessageBox(GENERICMUD_FOLDER_REFUSAL, "Set up a soundpack", wx.OK | wx.ICON_ERROR)
            return
        entry = detect_entry(folder)
        if entry is None:
            wx.MessageBox(
                f"Can't set up this folder: {entry_problem(folder)}.",
                "Set up a soundpack", wx.OK | wx.ICON_ERROR,
            )
            return
        self.announce("Setting up the soundpack.")
        try:
            result = setup_pack(self._packs, folder, entry=entry)
        except Exception as error:  # noqa: BLE001 - a refusal of ANY type must be said, not dropped
            # As with the pack manager's Install button: the store raises plain ValueErrors
            # (UnknownDialect) as well as PackError, and an exception that escapes a wx handler
            # shows nothing at all. The log keeps the trace, the player gets the reason.
            if self._diag is not None:
                self._diag.event("setup.failed", source=folder, error=repr(error),
                                 trace="".join(traceback.format_exception(error)))
            wx.MessageBox(str(error), "Set up failed", wx.OK | wx.ICON_ERROR)
            return
        self._finish_setup(result)

    def _on_browse_online(self, _event: wx.CommandEvent) -> None:
        """Browse mudsoundpack.com, download a pack, then confirm the world and connect."""
        dialog = VaultBrowserDialog(self, self._packs, self.announce, self._diag)
        completed = dialog.ShowModal() == wx.ID_OK
        result = dialog.result
        dialog.Destroy()
        if completed and result is not None:
            # Defer off the dialog-teardown stack: opening another window here, while the screen
            # reader is still issuing input-synchronous COM queries against the closing dialog,
            # raised RPC_E_CANTCALLOUT_ININPUTSYNCCALL (0x8001010d). A fresh loop turn is clean.
            wx.CallAfter(self._finish_setup, result)

    def _finish_setup(self, result) -> None:
        """Ask about the pack's world in the ordinary world dialog, with the trust box added.

        New World, Connect and soundpack setup all go through saved_worlds'
        _show_world_dialog: the same fields, the same "When I press OK" choice, the same
        announcements, so setting a pack up cannot drift from creating a world by hand. The
        pack is enabled and trusted from ``on_ok``, which runs before anything is saved or the
        session opens, so the session the player asks for already has its sounds.
        """
        if isinstance(result, mud_pack.ReadyPack):
            self._finish_mud_pack_setup(result)
            return
        manifest, world = result.manifest, result.world
        bundle_note = f"The {world.name if world else manifest.name} soundpack is installed"
        if world is None:
            note = f"{bundle_note}. It doesn't name a MUD: enter the host and port to connect."
        elif not world.host:
            note = (
                f"{bundle_note}, but it doesn't say where its MUD is. Enter the MUD's host and "
                "port to connect."
            )
        elif not self._pack_bundles_sounds(result):
            # e.g. Cosmic Rage streams its cues and ships its sounds separately.
            note = (
                f"{bundle_note}. It ships no sounds of its own: set the Sounds folder to where "
                "you keep them, then connect."
            )
        else:
            note = f"{bundle_note}, with its own sounds: the Sounds folder can stay blank."
        needs_trust = (
            manifest.dialect in CODE_EXEC_DIALECTS and not self._packs.is_trusted(manifest.id)
        )

        def bind(chosen: World, trusted: bool) -> None:
            """On the chosen world, before the session opens, so its sounds are there."""
            self._packs.enable(manifest.id, chosen.name)  # (re)bind to the final name
            if trusted:
                self._packs.trust(manifest.id)  # consent to run its scripts, so sounds load

        done = self._show_world_dialog(
            show_connect=True,
            initial=world,
            title="Finish Setting Up",
            note=note,
            offer_trust=needs_trust,
            replacing=world.name if world is not None else None,
            prefill_login=world is not None and _saved_on_same_server(world),
            on_ok=bind,
        )
        if done.outcome == _CANCELLED:
            # Cancelling saves no world, so the Connect menu doesn't have it. Both callers only
            # get here after the pack was installed, so say that, and the two ways back to it.
            self.announce(
                f"No world was saved. The {manifest.name} soundpack is still installed: set it up "
                "again from the Soundpacks menu, or turn it on for a saved world in Manage "
                "installed soundpacks, Control P."
            )

    def add_mud_pack_file(self, path: str) -> None:
        """Add a genericMud pack zip from the disk (Manage soundpacks, Install file)."""
        scratch = Path(tempfile.mkdtemp(prefix="genericmud-pack-"))
        try:
            ready = prepare_pack(Path(path), scratch, url="", version="", via="file")
        except Exception as error:  # noqa: BLE001 - any refusal is said, not dropped
            shutil.rmtree(scratch, ignore_errors=True)
            if self._diag is not None:
                self._diag.event("mud_pack.file_refused", source=path, error=repr(error))
            wx.MessageBox(
                f"This pack can't be added: {error}", "Add a genericMud pack",
                wx.OK | wx.ICON_ERROR,
            )
            return
        self._finish_mud_pack_setup(ready)

    def _finish_mud_pack_setup(self, ready: mud_pack.ReadyPack) -> None:
        """Ask which world a genericMud pack goes with, then put it in that world's folder.

        The pack is put in place by the world dialog's before_connect, once the world has the
        name it ends up with, and before its session opens, so the session loads it. Tabs of
        that world that are already open load it too.
        """
        world = ready.world()
        added: list[str] = []

        def put_in_place(chosen: World, saved: bool) -> bool:
            userpacks = Path(self._packs.root).parent / "userpacks"
            if not saved and _held_by_another_server(chosen, userpacks):
                self.announce(
                    f"{chosen.name} is the name of a saved world on another server, so its pack "
                    "wasn't added. Save this world, or give it another name, to add the pack."
                )
                return False
            world_dir = _world_folder(userpacks, chosen.name, load_worlds())
            refusal = self._install_mud_pack(ready, world_dir)
            if refusal is not None:
                if self._diag is not None:
                    self._diag.event("mud_pack.add_failed", world=chosen.name, error=refusal)
                what = f"{chosen.name} saved, but its" if saved else f"{chosen.name}'s"
                self.announce(f"{what} pack wasn't added: {refusal}")
                return False
            added.append(chosen.name)
            self.announce(f"{chosen.name}'s genericMud pack is added.")
            return True

        try:
            done = self._show_world_dialog(
                show_connect=True,
                initial=world,
                title="Finish Setting Up",
                note=(
                    f"The {world.name} genericMud pack is ready. Its keys, triggers and scripts "
                    "go with this world, beside your own rules, and run whenever you play it."
                ),
                replacing=world.name,
                prefill_login=_saved_on_same_server(world),
                before_connect=put_in_place,
            )
        finally:
            ready.discard()
        if done.world is None:  # cancelled in the dialog: nothing else has been said
            self.announce(f"No world was saved, and the {world.name} pack wasn't added.")

    def _install_mud_pack(self, ready: mud_pack.ReadyPack, world_dir: Path) -> str | None:
        """Put a pack in a world's folder on the session loop, and wait; None, or why not.

        On the loop because open tabs of that world load it there, and it is only kept if they
        all can (see app.mud_packs.install_and_load). A wait that runs out before the job has
        started cancels it, so nothing is changed behind a "wasn't added".
        """
        lock = mud_pack.world_lock(world_dir)
        if not lock.acquire(blocking=False):
            return "that world's pack is being changed in an open tab right now"
        answer: concurrent.futures.Future = concurrent.futures.Future()

        def job() -> None:
            if not answer.set_running_or_notify_cancel():
                return  # the window stopped waiting, and has let go of the lock
            try:
                answer.set_result(install_ready_pack(ready, world_dir))
            except Exception as error:  # noqa: BLE001 - reported to the window, not lost
                answer.set_exception(error)
            finally:
                lock.release()

        try:
            self._loop.call_soon_threadsafe(job)
        except RuntimeError as error:  # the loop has closed: genericMud is shutting down
            lock.release()
            return f"genericMud's sessions aren't running: {error}"
        try:
            try:
                return answer.result(timeout=_MUD_PACK_INSTALL_TIMEOUT_S)
            except concurrent.futures.TimeoutError:
                if answer.cancel():
                    lock.release()
                    return "the open tabs were too busy to take it. Try again in a moment"
                return answer.result()  # it had started, and finishes on its own
        except Exception as error:  # noqa: BLE001 - an unexpected failure is said, not swallowed
            return f"it couldn't be added: {error}"

    def _pack_bundles_sounds(self, result) -> bool:
        """True if the installed pack carries its own audio. A pack with none (Cosmic Rage
        streams cues, keeping sounds in a separate download) needs the world's Sounds folder
        pointed at a local copy first, which the dialog's note says."""
        try:
            pack_dir = self._packs.pack_dir(result.manifest.id)
        except Exception:  # noqa: BLE001 - if we can't tell, say sounds must be pointed at
            return False
        return any(p.suffix.lower() in _PACK_SOUND_SUFFIXES for p in pack_dir.rglob("*"))
