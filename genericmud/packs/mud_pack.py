"""A world's MUD pack: a genericMud pack kept beside the world's own rules.

A genericMud pack is the zip File > Export a World writes: world.json, rules.json, sounds/ and
scripts/*.lua (see :mod:`genericmud.packs.world_share`). Import a World makes such a zip the
world's own rules, for the player to change as they like. A pack installed from the soundpack
list, from Manage soundpacks, or because the MUD offered it when you connected goes here
instead: into the world's folder as a layer of its own, so an update replaces it whole without
touching anything the player made, and the player can turn it off or take it out.

Layout, in the world's folder (``userpacks/<world>``)::

    mud-pack/              the pack: rules.json, sounds/..., scripts/*.lua, origin.json,
                           gmcp-supports.json
    mud-pack-state.json    whether the player turned it off, and the offers they turned down

The pack runs as a scripting space of its own, like a MUSHclient plugin (see
``WorldFilesMixin.reload_world_automation``), and never as the player's own rules.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from genericmud.config.atomic import atomic_write_text
from genericmud.config.worlds import World, normalize_gmcp_supports
from genericmud.packs.store import PackError, extract_pack
from genericmud.packs.user_rules import (
    MAX_PACK_RULES_BYTES,
    RULES_FILENAME,
    SOUNDS_DIRNAME,
    UserRules,
    parse_rules_strict,
)
from genericmud.packs.world_share import WORLD_META_FILENAME, read_world_meta, world_from_meta
from genericmud.scripting.user_scripts import SCRIPTS_DIRNAME, normalize_script_name

LAYER_DIRNAME = "mud-pack"
STATE_FILENAME = "mud-pack-state.json"
ORIGIN_FILENAME = "origin.json"
# The extra GMCP packages the pack's world.json asks the MUD for (issue #154). Kept inside the
# pack, like its origin, so it is replaced, rolled back and removed with the pack it belongs to.
GMCP_SUPPORTS_FILENAME = "gmcp-supports.json"
_STAGING_DIRNAME = "mud-pack.staging"
_OLD_DIRNAME = "mud-pack.old"
# Written just before a swap and deleted when it is settled: while it is there, the new pack
# hasn't been confirmed, and recover() puts the old one back.
_PENDING_FILENAME = "mud-pack.pending"
_TRASH_PREFIX = ".mud-pack-trash-"
_MAX_STATE_BYTES = 64 * 1024
_MAX_DECLINED = 50  # versions remembered as turned down; the oldest go first
_MAX_WRAPPER_DEPTH = 4  # "Crisol/genericMud/world.json" is two; nobody nests deeper
# What a MUD's offer may say (GMCP Client.GUI): a version to tell the player, and where the pack is.
_MAX_OFFER_VERSION = 40
_MAX_OFFER_URL = 2000
# Mudlet's own package files. A MUD that sends every client its Mudlet package isn't offering a
# genericMud pack, and the player shouldn't be asked about one.
_MUDLET_EXTENSIONS = (".mpackage", ".mudlet", ".xml", ".trigger")
# A pack's download is capped well under a soundpack's: Crisol's is 6 KB, and one with every
# sound a MUD has is still tens of megabytes.
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024


class NotAGenericMudPack(ValueError):
    """The folder or zip isn't a genericMud pack; the message says why."""


@dataclass(frozen=True)
class Origin:
    """Where an installed pack came from, kept in the pack so it changes only with the pack."""

    url: str
    version: str
    via: str  # "list" (the soundpack list), "file" (Manage soundpacks) or "mud" (its offer)
    name: str = ""  # the world its world.json names


@dataclass
class PackState:
    """What the player decided about this world's MUD pack."""

    off: bool = False  # turned off with /pack off: installed, but not loaded
    never: bool = False  # /pack never: the MUD's offers aren't spoken for this world
    declined: list[str] = field(default_factory=list)  # versions turned down with /pack no


@dataclass(frozen=True)
class StagedPack:
    """A pack unpacked and checked, holding only the files a pack may bring, not yet installed."""

    root: Path
    meta: dict

    def world(self, name: str | None = None) -> World:
        return world_from_meta(self.meta, name)


@dataclass(frozen=True)
class Offer:
    """A MUD's offer of its genericMud pack: GMCP Client.GUI, as Mudlet reads it."""

    version: str
    url: str


def parse_offer(value: object) -> Offer:
    """The offer a Client.GUI message makes, or ValueError saying why it isn't one we take.

    Mudlet's two forms: ``{"version": "39", "url": "https://..."}``, or the version and the
    address on two lines with no JSON. Only https, so nobody on the way can swap the pack; the
    download checks the address again, and every redirect.
    """
    if isinstance(value, dict):
        version, url = value.get("version"), value.get("url")
    elif isinstance(value, str):
        lines = [line.strip() for line in value.strip().splitlines() if line.strip()]
        if len(lines) != 2:
            raise ValueError("it isn't a version and an address")
        version, url = lines
    else:
        raise ValueError("it isn't a version and an address")
    if isinstance(version, (int, float)) and not isinstance(version, bool):
        version = str(version)
    if not isinstance(version, str) or not isinstance(url, str):
        raise ValueError("it isn't a version and an address")
    version, url = version.strip(), url.strip()
    if not version or len(version) > _MAX_OFFER_VERSION or not version.isprintable():
        raise ValueError("its version isn't one that can be read out")
    if len(url) > _MAX_OFFER_URL or not url.isprintable() or any(c.isspace() for c in url):
        raise ValueError("its address isn't one")
    try:
        parts = urlsplit(url)
    except ValueError as error:
        raise ValueError(f"its address isn't one: {error}") from error
    if parts.path.lower().endswith(_MUDLET_EXTENSIONS):
        raise ValueError("it is a Mudlet package")
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError("its address isn't https")
    return Offer(version=version, url=url)


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def world_lock(world_dir: Path) -> threading.Lock:
    """The lock an install, a removal or a recovery holds for one world's folder.

    One per folder for the whole app, so two tabs of one world, or a tab and the soundpack
    list, can't swap packs under each other.
    """
    key = os.path.normcase(os.path.abspath(world_dir))
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def layer_dir(world_dir: Path) -> Path:
    return Path(world_dir) / LAYER_DIRNAME


def find_pack_root(extracted: Path) -> Path:
    """The folder holding world.json: the top, or inside lone wrapper folders."""
    current = Path(extracted)
    for _ in range(_MAX_WRAPPER_DEPTH):
        if (current / WORLD_META_FILENAME).is_file():
            return current
        entries = [entry for entry in current.iterdir() if not entry.name.startswith(".")]
        if len(entries) != 1 or not entries[0].is_dir() or entries[0].is_symlink():
            return current
        current = entries[0]
    return current


def is_genericmud_pack(folder: Path) -> bool:
    """Whether ``folder`` (or the lone folder inside it) is a genericMud pack."""
    try:
        read_world_meta(find_pack_root(Path(folder)))
    except (OSError, ValueError):
        return False
    return True


def is_genericmud_pack_zip(zip_path: Path) -> bool:
    """Whether a zip holds a genericMud pack: a world.json at its top or in one wrapper folder.

    Reads only the zip's list of names, so it is cheap and can't be made to unpack anything.
    """
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()[:100_000]
    except (OSError, zipfile.BadZipFile):
        return False
    for name in names:
        parts = [part for part in name.replace("\\", "/").split("/") if part]
        if parts and parts[-1] == WORLD_META_FILENAME and len(parts) <= 2:
            return True
    return False


def stage_zip(zip_path: Path, scratch: Path) -> StagedPack:
    """Unpack a pack zip into ``scratch`` and keep only what a pack may bring.

    That is rules.json, regular files under sounds/, and scripts/*.lua with a usable name;
    anything else in the zip is left behind, as Import a World does. Unpacking goes through
    :func:`extract_pack`, which caps the zip's size, file count and compression ratio. Raises
    NotAGenericMudPack, saying why, when the zip isn't one.
    """
    unpacked = Path(scratch) / "unpacked"
    try:
        extract_pack(zip_path, unpacked)
    except zipfile.BadZipFile as error:
        raise NotAGenericMudPack(f"the download isn't a zip ({error})") from error
    except PackError as error:
        raise NotAGenericMudPack(str(error)) from error
    root = find_pack_root(unpacked)
    try:
        meta = read_world_meta(root)
    except ValueError as error:
        raise NotAGenericMudPack(f"it isn't a genericMud pack: {error}") from error
    kept = Path(scratch) / "pack"
    kept.mkdir(parents=True)
    rules = root / RULES_FILENAME
    if rules.is_file() and not rules.is_symlink():
        shutil.copyfile(rules, kept / RULES_FILENAME)
    sounds = root / SOUNDS_DIRNAME
    if sounds.is_dir() and not sounds.is_symlink():
        for path in sorted(sounds.rglob("*")):
            if path.is_file() and not path.is_symlink():
                target = kept / SOUNDS_DIRNAME / path.relative_to(sounds)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
    scripts = root / SCRIPTS_DIRNAME
    if scripts.is_dir() and not scripts.is_symlink():
        for path in sorted(scripts.iterdir()):
            if not path.is_file() or path.is_symlink() or path.suffix.lower() != ".lua":
                continue
            try:
                name = normalize_script_name(path.name)
            except ValueError:
                continue
            target = kept / SCRIPTS_DIRNAME / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    return StagedPack(root=kept, meta=meta)


def read_rules(root: Path) -> UserRules:
    """A pack's rules, or none when it has no rules.json; ValueError, saying why, when damaged."""
    path = Path(root) / RULES_FILENAME
    if not path.exists() and not path.is_symlink():
        return UserRules()
    if path.is_symlink() or not path.is_file():
        raise ValueError("its rules.json isn't a file")
    if path.stat().st_size > MAX_PACK_RULES_BYTES:
        raise ValueError("its rules.json is too big")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("its rules.json isn't text") from error
    return parse_rules_strict(text)


def read_origin(world_dir: Path) -> Origin | None:
    """Where this world's installed pack came from, or None with no pack (or an unreadable note)."""
    path = layer_dir(world_dir) / ORIGIN_FILENAME
    try:
        if path.stat().st_size > _MAX_STATE_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return Origin(
        url=str(data.get("url") or ""),
        version=str(data.get("version") or ""),
        via=str(data.get("via") or ""),
        name=str(data.get("name") or ""),
    )


def gmcp_supports(world_dir: Path) -> tuple[str, ...]:
    """The extra GMCP packages this world's installed pack asks the MUD for.

    None when there is no pack, when it was installed before packs kept this, or when the note
    can't be read. Cleaned on the way out as well as on the way in, since the file sits in a
    folder anything could have written to.
    """
    path = layer_dir(world_dir) / GMCP_SUPPORTS_FILENAME
    try:
        if path.stat().st_size > _MAX_STATE_BYTES:
            return ()
        return normalize_gmcp_supports(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return ()


def has_pack(world_dir: Path) -> bool:
    return layer_dir(world_dir).is_dir()


def read_state(world_dir: Path) -> PackState:
    """What the player decided about this world's pack; the defaults when nothing is saved."""
    path = Path(world_dir) / STATE_FILENAME
    try:
        if path.stat().st_size > _MAX_STATE_BYTES:
            return PackState()
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return PackState()
    if not isinstance(data, dict):
        return PackState()
    declined = data.get("declined")
    return PackState(
        off=data.get("off") is True,
        never=data.get("never") is True,
        declined=[str(item) for item in declined][-_MAX_DECLINED:]
        if isinstance(declined, list) else [],
    )


def write_state(world_dir: Path, state: PackState) -> None:
    state.declined = state.declined[-_MAX_DECLINED:]
    atomic_write_text(Path(world_dir) / STATE_FILENAME, json.dumps(asdict(state), indent=2))


def recover(world_dir: Path) -> None:
    """Settle a swap that wasn't settled, so the world has one whole pack or none.

    An install writes a pending mark, renames the old pack aside and the new one in. keep()
    confirms it by deleting the mark; undo() puts the old pack back. A mark still there means
    the new pack was never confirmed (the app stopped, or undo couldn't move it), so the old
    one goes back now. Without a mark, an old pack left over is one keep() couldn't finish
    deleting, and goes. OSError if a file in the way is held open: nothing is lost, the mark
    stays, and the next try finishes the job.
    """
    world_dir = Path(world_dir)
    pending = world_dir / _PENDING_FILENAME
    if pending.exists():
        _roll_back(world_dir, _replaced_by_pending(pending))
    elif (world_dir / _OLD_DIRNAME).exists():
        shutil.rmtree(world_dir / _OLD_DIRNAME, ignore_errors=True)
    shutil.rmtree(world_dir / _STAGING_DIRNAME, ignore_errors=True)
    _empty_trash(world_dir)


def unsettled(world_dir: Path) -> bool:
    """Whether the pack in place is a new one that was never confirmed (see recover)."""
    return (Path(world_dir) / _PENDING_FILENAME).exists()


def _replaced_by_pending(pending: Path) -> bool:
    """Whether the unsettled swap set an old pack aside. When the mark can't be read, yes: the
    pack in place is then kept rather than deleted, as it may be the old one."""
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    replaced = data.get("replaced") if isinstance(data, dict) else None
    return replaced if isinstance(replaced, bool) else True


def _roll_back(world_dir: Path, replaced: bool) -> None:
    """Put back what the world had before an unsettled swap, then drop the mark.

    Each step leaves the world in a state the next try starts from: with an old pack, it is in
    place already if there's nothing set aside; without one, any pack in place is the new one.
    """
    layer, old = layer_dir(world_dir), world_dir / _OLD_DIRNAME
    if replaced:
        if old.is_dir():
            if layer.exists():
                _move_to_trash(world_dir, layer)
            os.replace(old, layer)
    elif layer.exists():
        _move_to_trash(world_dir, layer)
    (world_dir / _PENDING_FILENAME).unlink(missing_ok=True)


def _move_to_trash(world_dir: Path, path: Path) -> None:
    """Rename ``path`` out of the way in one step; it is deleted by _empty_trash. A folder that
    can't be fully deleted (a file held open on Windows) is then at least no longer loaded."""
    bin_dir = Path(tempfile.mkdtemp(dir=world_dir, prefix=_TRASH_PREFIX))
    try:
        os.replace(path, bin_dir / path.name)
    except OSError:
        shutil.rmtree(bin_dir, ignore_errors=True)
        raise


def _empty_trash(world_dir: Path) -> None:
    for bin_dir in Path(world_dir).glob(f"{_TRASH_PREFIX}*"):
        shutil.rmtree(bin_dir, ignore_errors=True)


class Installed:
    """A pack just put in place, which can still be taken back until it is kept."""

    def __init__(self, world_dir: Path, replaced: bool) -> None:
        self._world_dir = Path(world_dir)
        self.replaced = replaced  # the world had a pack before, now set aside

    def keep(self) -> None:
        """Confirm the new pack, then delete the one it replaced.

        Deleting the mark is the confirmation. An old pack that can't be fully deleted is
        harmless after that, and recover() finishes it. OSError if the mark can't go: the new
        pack then isn't confirmed, and the caller should undo().
        """
        (self._world_dir / _PENDING_FILENAME).unlink(missing_ok=True)
        shutil.rmtree(self._world_dir / _OLD_DIRNAME, ignore_errors=True)

    def undo(self) -> None:
        """Put the world back the way it was: its old pack, or none.

        OSError if a file held open stops it; the mark stays, so the next recover() (at the
        next connect, or the next install) puts the old pack back.
        """
        _roll_back(self._world_dir, self.replaced)
        _empty_trash(self._world_dir)


def install(staged: StagedPack, world_dir: Path, origin: Origin) -> Installed:
    """Put a staged pack in the world's folder in place of any it had.

    The new pack is copied in beside the old one first and swapped in by renaming, so the
    world is never left with half a pack. Call ``keep()`` once it has loaded, or ``undo()``.
    OSError if it can't be put in place; the world then has what it had.
    """
    world_dir = Path(world_dir)
    world_dir.mkdir(parents=True, exist_ok=True)
    recover(world_dir)
    staging = world_dir / _STAGING_DIRNAME
    try:
        shutil.copytree(staged.root, staging)
        atomic_write_text(staging / ORIGIN_FILENAME, json.dumps(asdict(origin), indent=2))
        wanted = normalize_gmcp_supports(staged.meta.get("gmcp_supports"))
        atomic_write_text(staging / GMCP_SUPPORTS_FILENAME, json.dumps(list(wanted)))
        layer, old = layer_dir(world_dir), world_dir / _OLD_DIRNAME
        replaced = layer.exists()
        atomic_write_text(world_dir / _PENDING_FILENAME, json.dumps({"replaced": replaced}))
        try:
            if replaced:
                os.replace(layer, old)
            os.replace(staging, layer)
        except OSError:
            try:
                _roll_back(world_dir, replaced)
            except OSError:
                pass  # the mark stays: the next recover() puts the old pack back
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return Installed(world_dir, replaced)


@dataclass
class ReadyPack:
    """A pack fetched and checked, waiting for the world it goes with.

    The native window's path: the soundpack list or Manage soundpacks gets the pack first, then
    the world dialog says which world it goes with, and only then is it put in place.
    """

    staged: StagedPack
    origin: Origin
    scratch: Path  # everything fetched and unpacked; delete with discard()

    def world(self) -> World:
        return self.staged.world()

    def discard(self) -> None:
        shutil.rmtree(self.scratch, ignore_errors=True)


def remove(world_dir: Path) -> bool:
    """Take the world's pack out; False when it had none. What the player decided is kept."""
    world_dir = Path(world_dir)
    recover(world_dir)
    layer = layer_dir(world_dir)
    if not layer.exists():
        return False
    _move_to_trash(world_dir, layer)
    _empty_trash(world_dir)
    return True
