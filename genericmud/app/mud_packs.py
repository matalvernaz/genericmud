"""This world's MUD pack: loading it, the MUD's offer of one, and the /pack command.

A MUD pack is a genericMud pack (the zip Export a World writes) kept beside the player's own
rules, in its own Lua state; see :mod:`genericmud.packs.mud_pack`. It comes from the soundpack
list, from Manage soundpacks, or from the MUD itself: a MUD that knows genericMud can offer its
pack with GMCP Client.GUI, as Mudlet's players are offered theirs, and the player says yes or
no with /pack.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import weakref
from pathlib import Path
from urllib.parse import urlsplit

from genericmud.automation.engine import AutomationEngine
from genericmud.automation.owners import (
    MUD_PACK,
    MUD_PACK_RULE_SCRIPTS,
    MUD_PACK_SCRIPTS_PREFIX,
    mud_packs_own,
)
from genericmud.packs import mud_pack, user_rules, vault
from genericmud.scripting import rule_scripts, user_scripts
from genericmud.scripting.api import Confinement, ScriptApi

# Every session that is up, so a change to a world's pack reaches each open tab of that world.
_OPEN: weakref.WeakSet = weakref.WeakSet()

_USAGE = (
    "Pack commands: /pack says what this world's pack is. /pack yes adds the pack the MUD "
    "offers, /pack no turns that version down, /pack never stops the offers, and /pack offers "
    "on brings them back. /pack off, /pack on and /pack remove switch the pack off, on, or "
    "take it out."
)
_BUSY = "{world}'s pack is being changed right now. Try again when that's done."
# Failures that come out the same however often the player says yes.
_FOR_GOOD = (ValueError, vault.DownloadTooLarge, vault.BlockedUrl)
_VIA = {
    "list": "from the soundpack list",
    "file": "from a file",
    "mud": "when the MUD offered it",
}


class MudPacksMixin:
    """This world's MUD pack: loading it, the MUD's offer of one, and the /pack command.

    Part of EngineApp (engine_app.py). Every attribute below starts in its constructor.

    Writes: _mud_pack_runtimes, _mud_pack_generation, _mud_pack_rules_runner,
    _mud_pack_failed, _mud_pack_offer, _mud_pack_offer_heard, _mud_pack_download,
    _mud_pack_runner.

    Reads: _diag, command_separator, engine, name, voice.

    Calls: world_files (user_rules_dir), engine_app
    (_speak_system), gmcp_requests (request_new_gmcp_packages).
    """

    # --- where it lives, and what it may reach ---

    def mud_pack_world_dir(self) -> Path | None:
        """The folder this world's pack and its settings live in; None headless."""
        return self.user_rules_dir()

    def _mud_pack_confinement(self) -> Confinement:
        from genericmud.app.links import typed_refusal

        return Confinement(
            owned=mud_packs_own,
            typed_refusal=lambda line: typed_refusal(line, self.command_separator),
        )

    def _same_world_sessions(self) -> list[MudPacksMixin]:
        """Every open session of this world, this one first."""
        mine = self.mud_pack_world_dir()
        if mine is None:
            return [self]
        return [self, *(session for session in sessions_of(mine) if session is not self)]

    def _join_open_sessions(self) -> None:
        _OPEN.add(self)

    def _leave_open_sessions(self) -> None:
        _OPEN.discard(self)

    # --- loading ---

    def load_mud_pack_at_connect(self) -> None:
        """Load this world's pack at connect, before the player's own rules and scripts.

        A swap a crash cut off is finished first, unless another tab is installing right now.
        """
        self._join_open_sessions()
        world_dir = self.mud_pack_world_dir()
        if world_dir is None:
            return
        lock = mud_pack.world_lock(world_dir)
        if lock.acquire(blocking=False):
            try:
                mud_pack.recover(world_dir)
            except OSError as error:
                self._mud_pack_trace("mud_pack.recover_failed", error=str(error))
                if mud_pack.unsettled(world_dir):
                    # The pack in place is a new one that was never confirmed: not that one.
                    self._mud_pack_failed = True
                    self._speak_system(
                        f"{self._world_label()}'s pack not loaded: an update to it didn't "
                        f"finish, and the old one couldn't be put back yet: {error}",
                        interrupt=False,
                    )
                    return
            finally:
                lock.release()
        refusal = self._load_mud_pack()
        if refusal is not None:
            self._speak_system(
                f"{self._world_label()}'s pack not loaded: {refusal}", interrupt=False
            )

    def _load_mud_pack(self) -> str | None:
        """Make what runs match the pack on disk; None, or why the pack on disk can't run.

        Checked on a throwaway engine first, so a pack that can't run leaves the one that was
        running alone. Off (by /pack off, or for this session after a failed install), or
        missing, means nothing runs.
        """
        world_dir = self.mud_pack_world_dir()
        if world_dir is None:
            return None
        layer = mud_pack.layer_dir(world_dir)
        if self._mud_pack_failed or not layer.is_dir() or mud_pack.read_state(world_dir).off:
            self._unload_mud_pack()
            return None
        try:
            rules = validate_mud_pack(layer, self._mud_pack_confinement())
        except Exception as error:  # noqa: BLE001 - said, and the running pack kept
            reason = _reason(error, layer)
            self._mud_pack_trace("mud_pack.load_refused", reason=reason)
            return reason
        self._unload_mud_pack()
        confinement = self._mud_pack_confinement()
        runner = rule_scripts.RuleScripts(
            self.engine, str(layer), (), source=MUD_PACK_RULE_SCRIPTS, confinement=confinement
        )
        api = ScriptApi(self.engine, source=MUD_PACK, base_dir=str(layer))
        api.confine(confinement)
        # A rule's "send to command" gets the check a MUD's link does, on all of its text: the
        # MUD wrote the whole rule, so there's no part of it that is the player's own.
        api.command_text_refusal = lambda typed, _authored: confinement.typed_refusal(typed)
        api.scripts = runner
        self._mud_pack_rules_runner = runner
        generation = self._mud_pack_generation + 1
        try:
            user_rules.register_rules(api, rules)
            loaded = user_scripts.load_scripts(
                self.engine, layer, source_prefix=f"{MUD_PACK_SCRIPTS_PREFIX}{generation}",
                confinement=confinement,
            )
        except Exception as error:  # noqa: BLE001 - passed the check, failed live: say so
            self._unload_mud_pack()
            reason = _reason(error, layer)
            self._mud_pack_trace("mud_pack.load_failed", reason=reason)
            return reason
        runner.set_scripts(loaded)
        self._mud_pack_runtimes = loaded
        self._mud_pack_generation = generation
        self._mud_pack_trace(
            "mud_pack.loaded", triggers=len(rules.triggers), keys=len(rules.keys),
            scripts=len(loaded),
        )
        self.request_new_gmcp_packages()  # the data its scripts read, if we're connected
        return None

    def _unload_mud_pack(self) -> None:
        self.engine.remove_source(MUD_PACK)
        self.engine.remove_source(MUD_PACK_RULE_SCRIPTS)
        for item in self._mud_pack_runtimes:
            self.engine.remove_source(item.source)
        self._mud_pack_runtimes = []
        self._mud_pack_rules_runner = None

    def reload_mud_pack(self) -> str | None:
        """Load the pack on disk again; None, or why it can't run.

        Only the pack: the player's own rules and scripts keep running as they are, their
        state with them. They still win, without being loaded again: a pack's rules go after
        theirs (engine._rule_order), and its keys count only where theirs don't (_rebuild_keys).
        """
        return self._load_mud_pack()

    def _reload_mud_pack_everywhere(self) -> str | None:
        """Reload the pack in every open tab of this world; this tab's refusal, if any."""
        refusal = None
        for session in self._same_world_sessions():
            outcome = session.reload_mud_pack()
            if session is self:
                refusal = outcome
            elif outcome is not None:
                session._speak_system(
                    f"{session._world_label()}'s pack not loaded: {outcome}", interrupt=False
                )
        return refusal

    # --- the MUD's offer ---

    def _client_gui(self, value: object) -> None:
        """GMCP Client.GUI: a MUD offering its pack. Said once per session, if it is new."""
        try:
            offer = mud_pack.parse_offer(value)
        except ValueError as error:
            self._mud_pack_trace("mud_pack.offer_ignored", reason=str(error))
            return
        if self._mud_pack_offer_heard:
            self._mud_pack_trace("mud_pack.offer_repeated", version=offer.version)
            return
        self._mud_pack_offer_heard = True
        world_dir = self.mud_pack_world_dir()
        if world_dir is None:
            self._mud_pack_trace("mud_pack.offer_ignored", reason="the world has no name")
            return
        state = mud_pack.read_state(world_dir)
        origin = mud_pack.read_origin(world_dir)
        installed = origin.version if origin is not None else None
        if state.never or offer.version in state.declined or offer.version == installed:
            self._mud_pack_trace(
                "mud_pack.offer_quiet", version=offer.version, installed=installed,
                never=state.never,
            )
            return
        self._mud_pack_offer = offer
        world = self._world_label()
        if installed is None:
            text = (
                f"{world} offers its genericMud pack, version {offer.version}. It adds keys, "
                "triggers and scripts to this world, which run whenever you play here. Type "
                "/pack yes to add it, or /pack no to stop being asked about this version."
            )
        else:
            text = (
                f"{world} offers version {offer.version} of its genericMud pack, and you have "
                f"version {installed}. Type /pack yes to update it, or /pack no to stop being "
                "asked about this version."
            )
        self._speak_system(text, interrupt=False)

    # --- /pack ---

    def _pack_command(self, rest: str) -> None:
        words = rest.lower().split()
        world_dir = self.mud_pack_world_dir()
        if world_dir is None:
            self._speak_system("This session has no saved world to keep a pack for.")
            return
        if not words:
            self._speak_system(self._pack_status(world_dir))
        elif words == ["yes"]:
            self._accept_offer(world_dir)
        elif words == ["no"]:
            self._decline_offer(world_dir)
        elif words == ["never"]:
            self._change_state(world_dir, never=True)
            self._speak_system(
                f"{self._world_label()}'s offers won't be mentioned again. "
                "/pack offers on brings them back."
            )
        elif words == ["offers", "on"]:
            self._change_state(world_dir, never=False)
            self._speak_system(f"{self._world_label()}'s offers will be mentioned again.")
        elif words in (["off"], ["on"]):
            self._switch_pack(world_dir, on=words == ["on"])
        elif words == ["remove"]:
            self._remove_pack(world_dir)
        else:
            self._speak_system(_USAGE)

    def _pack_status(self, world_dir: Path) -> str:
        world = self._world_label()
        origin = mud_pack.read_origin(world_dir)
        state = mud_pack.read_state(world_dir)
        parts = []
        if origin is None or not mud_pack.has_pack(world_dir):
            parts.append(f"{world} has no pack.")
        else:
            version = f", version {origin.version}" if origin.version else ""
            where = urlsplit(origin.url).hostname
            source = f", from {where}" if where else ""
            how = f", added {_VIA[origin.via]}" if origin.via in _VIA else ""
            parts.append(f"{world}'s pack{version}{source}{how}.")
            if self._mud_pack_failed:
                parts.append("It's off for this session, because it failed to load.")
            elif state.off:
                parts.append("It's off. /pack on turns it back on.")
            else:
                parts.append("It's on.")
        if self._mud_pack_offer is not None:
            parts.append(
                f"{world} offers version {self._mud_pack_offer.version}: "
                "/pack yes adds it, /pack no turns it down."
            )
        if state.never:
            parts.append(f"Offers from {world} are off. /pack offers on brings them back.")
        return " ".join(parts)

    def _change_state(self, world_dir: Path, **changes: object) -> bool:
        state = mud_pack.read_state(world_dir)
        for name, value in changes.items():
            setattr(state, name, value)
        try:
            mud_pack.write_state(world_dir, state)
        except OSError as error:
            self._speak_system(f"Couldn't save that for {self._world_label()}: {error}")
            return False
        return True

    def _decline_offer(self, world_dir: Path) -> None:
        offer = self._mud_pack_offer
        if offer is None:
            self._speak_system(f"{self._world_label()} isn't offering a pack.")
            return
        state = mud_pack.read_state(world_dir)
        if offer.version not in state.declined:
            if not self._change_state(world_dir, declined=[*state.declined, offer.version]):
                return
        self._mud_pack_offer = None
        self._speak_system(f"You won't be asked about version {offer.version} again.")

    def _switch_pack(self, world_dir: Path, *, on: bool) -> None:
        world = self._world_label()
        if on and not self._settle_before_switching_on(world_dir):
            return
        if not mud_pack.has_pack(world_dir):
            self._speak_system(f"{world} has no pack to switch.")
            return
        if not self._change_state(world_dir, off=not on):
            return
        for session in self._same_world_sessions():
            session._mud_pack_failed = False
        refusal = self._reload_mud_pack_everywhere()
        if not on:
            self._speak_system(f"{world}'s pack is off. /pack on turns it back on.")
        elif refusal is not None:
            self._speak_system(f"{world}'s pack is on, but it didn't load: {refusal}")
        else:
            self._speak_system(f"{world}'s pack is on.")

    def _settle_before_switching_on(self, world_dir: Path) -> bool:
        """Settle an update that didn't finish, as connecting does, before /pack on loads the
        pack: never the new one nobody confirmed. False, having said why, when it can't."""
        world = self._world_label()
        lock = mud_pack.world_lock(world_dir)
        if not lock.acquire(blocking=False):
            self._speak_system(_BUSY.format(world=world))
            return False
        try:
            mud_pack.recover(world_dir)
        except OSError as error:
            self._mud_pack_trace("mud_pack.recover_failed", error=str(error))
            if mud_pack.unsettled(world_dir):
                self._speak_system(
                    f"{world}'s pack is still off: an update to it didn't finish, and the old "
                    f"one couldn't be put back yet: {error}"
                )
                return False
        finally:
            lock.release()
        return True

    def _remove_pack(self, world_dir: Path) -> None:
        world = self._world_label()
        lock = mud_pack.world_lock(world_dir)
        if not lock.acquire(blocking=False):
            self._speak_system(_BUSY.format(world=world))
            return
        try:
            removed = mud_pack.remove(world_dir)
        except OSError as error:
            self._speak_system(f"Couldn't remove {world}'s pack: {error}")
            return
        finally:
            lock.release()
        if not removed:
            self._speak_system(f"{world} has no pack to remove.")
            return
        self._reload_mud_pack_everywhere()
        self._speak_system(f"{world}'s pack is removed.")

    # --- installing what the MUD offered ---

    def _accept_offer(self, world_dir: Path) -> None:
        offer = self._mud_pack_offer
        world = self._world_label()
        if offer is None:
            self._speak_system(f"{world} isn't offering a pack.")
            return
        lock = mud_pack.world_lock(world_dir)
        if not lock.acquire(blocking=False):
            self._speak_system(_BUSY.format(world=world))
            return
        self._mud_pack_offer = None
        try:
            # Downloaded into the world's folder, on disk: a pack can be big for memory, and the
            # swap that puts it in place is then a rename on one drive.
            world_dir.mkdir(parents=True, exist_ok=True)
            scratch = Path(tempfile.mkdtemp(dir=world_dir, prefix=".mud-pack-download-"))
        except OSError as error:
            lock.release()
            self._mud_pack_offer = offer
            self._speak_system(f"Couldn't add {world}'s pack: {error}")
            return
        self._speak_system(f"Getting {world}'s pack, version {offer.version}.")
        download = self._mud_pack_download

        def fetch() -> mud_pack.StagedPack:
            zip_path = scratch / "pack.zip"
            download(offer.url, zip_path, max_bytes=mud_pack.MAX_DOWNLOAD_BYTES)
            staged = mud_pack.stage_zip(zip_path, scratch / "staged")
            validate_mud_pack(staged.root, self._mud_pack_confinement())
            return staged

        def done(outcome: object) -> None:
            try:
                self._offer_fetched(world_dir, offer, outcome)
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
                lock.release()

        if not self._mud_pack_runner(fetch, done):
            shutil.rmtree(scratch, ignore_errors=True)
            lock.release()
            self._mud_pack_offer = offer
            self._speak_system(f"Couldn't add {world}'s pack: this session isn't running.")

    def _offer_fetched(self, world_dir: Path, offer: mud_pack.Offer, outcome: object) -> None:
        world = self._world_label()
        if self._closed:
            self._mud_pack_trace("mud_pack.install_dropped", reason="the tab closed")
            return
        if not isinstance(outcome, mud_pack.StagedPack):
            reason = _reason(outcome) if isinstance(outcome, BaseException) else repr(outcome)
            self._mud_pack_trace("mud_pack.install_failed", reason=reason, url=offer.url)
            if isinstance(outcome, _FOR_GOOD):
                # It will fail the same way every time: don't offer this version again.
                state = mud_pack.read_state(world_dir)
                if offer.version not in state.declined:
                    self._change_state(world_dir, declined=[*state.declined, offer.version])
                self._speak_system(
                    f"{world}'s pack wasn't added: {reason}. You won't be asked about version "
                    f"{offer.version} again."
                )
                return
            self._mud_pack_offer = offer  # the network, most likely: /pack yes tries again
            self._speak_system(f"{world}'s pack wasn't added: {reason}. /pack yes tries again.")
            return
        origin = mud_pack.Origin(
            url=offer.url, version=offer.version, via="mud", name=str(outcome.meta["name"])
        )
        refusal = self.install_staged_pack(world_dir, outcome, origin)
        if refusal is None:
            self._speak_system(f"{world}'s pack, version {offer.version}, is added.")
        else:
            self._mud_pack_offer = offer
            self._speak_system(f"{world}'s pack wasn't added: {refusal}")

    def install_staged_pack(
        self, world_dir: Path, staged: mud_pack.StagedPack, origin: mud_pack.Origin
    ) -> str | None:
        """Put a checked pack in place and load it in every open tab, this one first; None, or
        why not. The caller holds the world's lock. See :func:`install_and_load`."""
        return install_and_load(world_dir, staged, origin, self._same_world_sessions())

    # --- small helpers ---

    def _world_label(self) -> str:
        return self.name or "This world"

    def _mud_pack_trace(self, event: str, **fields: object) -> None:
        if self._diag is not None:
            self._diag.event(event, **fields)


def sessions_of(world_dir: Path) -> list[MudPacksMixin]:
    """Every open session of the world whose folder is ``world_dir``."""
    key = os.path.normcase(str(world_dir))
    return [
        session for session in list(_OPEN)
        if not getattr(session, "_closed", False)
        and (theirs := session.mud_pack_world_dir()) is not None
        and os.path.normcase(str(theirs)) == key
    ]


def install_and_load(
    world_dir: Path,
    staged: mud_pack.StagedPack,
    origin: mud_pack.Origin,
    sessions: list[MudPacksMixin],
) -> str | None:
    """Put a checked pack in place and load it in every open tab of its world; None, or why not.

    Run on the session loop, holding the world's lock. The pack is kept only if every open tab
    runs it; otherwise the world's old pack goes back, in all of them, and the reason is the
    first tab's in ``sessions``. If even the old one won't run, the pack is off in those tabs
    for this session, and each says so. Adding a pack is asking for it on, so a pack the player
    had switched off is on again, and off again if the old one goes back.
    """
    try:
        was_off = mud_pack.read_state(world_dir).off
        installed = mud_pack.install(staged, world_dir, origin)
    except OSError as error:
        return f"it couldn't be saved: {error}"
    refusal = None
    if was_off:
        try:
            _set_off(world_dir, False)
        except OSError as error:
            refusal = f"it couldn't be switched on: {error}"
    if refusal is None:
        refusal = _reload_in(sessions)
    if refusal is None:
        try:
            installed.keep()
            return None
        except OSError as error:
            refusal = f"it couldn't be saved: {error}"
    stuck: OSError | None = None
    try:
        installed.undo()
    except OSError as error:
        stuck = error  # the mark stays: the next connect puts the old pack back
    if was_off:
        try:
            _set_off(world_dir, True)
        except OSError:
            pass  # the old pack is back, and on: /pack off still works
    if stuck is None and _reload_in(sessions) is None:
        return refusal
    if stuck is None:
        why = "neither the new one nor the old one would load."
    else:
        why = (
            f"the old one couldn't be put back yet ({stuck}), and goes back when you next "
            "connect."
        )
    for session in sessions:
        session._mud_pack_failed = True
        session.reload_mud_pack()
        session._speak_system(
            f"{session._world_label()}'s pack is off for this session: {why}", interrupt=False
        )
    return refusal


def install_ready_pack(ready: mud_pack.ReadyPack, world_dir: Path) -> str | None:
    """The native window's install: a pack from the soundpack list or a file, for a world that
    may have tabs open. Run on the session loop, holding the world's lock."""
    return install_and_load(world_dir, ready.staged, ready.origin, sessions_of(world_dir))


def _reload_in(sessions: list[MudPacksMixin]) -> str | None:
    """Load the pack on disk again in each session; the first refusal, or None if all run it."""
    refusal = None
    for session in sessions:
        session._mud_pack_failed = False
        outcome = session.reload_mud_pack()
        if refusal is None:
            refusal = outcome
    return refusal


def _set_off(world_dir: Path, off: bool) -> None:
    state = mud_pack.read_state(world_dir)
    state.off = off
    mud_pack.write_state(world_dir, state)


def prepare_pack(zip_path: Path, scratch: Path, *, url: str, version: str, via: str):
    """Unpack and check a genericMud pack zip for the native window; a ReadyPack, or ValueError
    saying why it can't be added. ``scratch`` is the ReadyPack's to delete."""
    staged = mud_pack.stage_zip(zip_path, scratch / "staged")
    check_pack(staged.root)
    origin = mud_pack.Origin(url=url, version=version, via=via, name=str(staged.meta["name"]))
    return mud_pack.ReadyPack(staged=staged, origin=origin, scratch=scratch)


def check_pack(root: Path) -> user_rules.UserRules:
    """Check a pack outside a session, with the separator a world starts with."""
    from genericmud.app.links import typed_refusal

    return validate_mud_pack(
        root, Confinement(owned=mud_packs_own, typed_refusal=lambda line: typed_refusal(line, ";"))
    )


def validate_mud_pack(root: Path, confinement: Confinement) -> user_rules.UserRules:
    """Check a pack can run, on a throwaway engine; its rules, or ValueError saying why not.

    Its rules are read strictly and registered, and its scripts run, as they would live, in a
    session that sends nothing anywhere.
    """
    rules = mud_pack.read_rules(root)
    engine = AutomationEngine()
    try:
        api = ScriptApi(engine, source=MUD_PACK, base_dir=str(root))
        api.confine(confinement)
        user_rules.register_rules(api, rules)
        user_scripts.load_scripts(
            engine, root, source_prefix=f"{MUD_PACK_SCRIPTS_PREFIX}check",
            confinement=confinement,
        )
    except Exception as error:  # noqa: BLE001 - any failure is the pack's, said as a reason
        raise ValueError(_reason(error, root)) from error
    finally:
        engine.cancel_timers()
    return rules


def _reason(error: BaseException, root: Path | None = None) -> str:
    """An error as a player hears it: its message, or its kind when it has none.

    A Lua error names the file by its whole path; under ``root`` it is said from there,
    "scripts/crisol.lua:3", not from the top of the disk.
    """
    text = str(error).strip()
    if root is not None:
        for prefix in {f"{root}{os.sep}", f"{root}/", f"{Path(root).as_posix()}/"}:
            text = text.replace(prefix, "")
    if isinstance(error, (ValueError, OSError)) and text:
        return text
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


