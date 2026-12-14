"""The main window's soundpack setup: from a folder or the online browser, then connecting.

A set-up pack's world is confirmed in the world dialog before anything connects.
"""

from __future__ import annotations

import traceback

import wx

from genericmud.config.worlds import World, load_worlds
from genericmud.packs import detect_entry, entry_problem, setup_pack
from genericmud.packs.manifest import CODE_EXEC_DIALECTS
from genericmud.ui.saved_worlds import _CANCELLED
from genericmud.ui.soundpack_browser import VaultBrowserDialog

_PACK_SOUND_SUFFIXES = frozenset({".wav", ".ogg", ".mp3", ".flac"})  # bundled-audio detection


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

    def _pack_bundles_sounds(self, result) -> bool:
        """True if the installed pack carries its own audio. A pack with none (Cosmic Rage
        streams cues, keeping sounds in a separate download) needs the world's Sounds folder
        pointed at a local copy first, which the dialog's note says."""
        try:
            pack_dir = self._packs.pack_dir(result.manifest.id)
        except Exception:  # noqa: BLE001 - if we can't tell, say sounds must be pointed at
            return False
        return any(p.suffix.lower() in _PACK_SOUND_SUFFIXES for p in pack_dir.rglob("*"))
