"""Per-world native Lua scripts: safe storage, validation, and ordered loading."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from genericmud.automation.engine import AutomationEngine
from genericmud.automation.owners import SCRIPT_FILES_PREFIX
from genericmud.config.atomic import atomic_write_text
from genericmud.scripting.api import Confinement
from genericmud.scripting.mushclient_compat import MushclientPack
from genericmud.scripting.world_runtime import world_runtime

SCRIPTS_DIRNAME = "scripts"
# The engine source every rule a world's script registers is filed under, one generation per
# reload: "user-script:3". The manager shows those rules, so the prefix is named here.
SOURCE_PREFIX = SCRIPT_FILES_PREFIX
DEFAULT_SCRIPT_NAME = "main.lua"
_SCRIPT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.lua", re.IGNORECASE)
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

DEFAULT_SCRIPT = """\
-- This world's scripts load alphabetically when the session opens.
--
-- Wildcard capture + multiple commands:
-- mud.alias("combo *", function(line, captures)
--     mud.set_var("target", captures[1])
--     mud.command({"stand", "kill ${target}", "consider ${1}"})
-- end)
--
-- MUD variables come from GMCP, MSDP, or MSSP:
-- mud.trigger("You are hurt", function()
--     mud.command("drink vial at ${mud:HEALTH} health")
-- end)
"""


@dataclass(frozen=True)
class LoadedUserScript:
    name: str
    source: str
    runtime: MushclientPack


def scripts_dir(pack_dir: str | Path) -> Path:
    return Path(pack_dir) / SCRIPTS_DIRNAME


def normalize_script_name(name: str) -> str:
    """Return one portable ``.lua`` filename, or raise for a path/unsafe name."""
    candidate = str(name).strip()
    if not candidate.lower().endswith(".lua"):
        candidate += ".lua"
    if not _SCRIPT_NAME_RE.fullmatch(candidate):
        raise ValueError("script names use only letters, numbers, dot, dash, and underscore")
    if candidate.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
        raise ValueError(f"{candidate} is a reserved filename")
    return candidate


def script_path(pack_dir: str | Path, name: str) -> Path:
    return scripts_dir(pack_dir) / normalize_script_name(name)


def list_scripts(pack_dir: str | Path) -> list[str]:
    root = scripts_dir(pack_dir)
    try:
        names = []
        for path in root.iterdir():
            if not path.is_file() or path.is_symlink() or path.suffix.lower() != ".lua":
                continue
            try:
                if normalize_script_name(path.name) == path.name:
                    names.append(path.name)
            except ValueError:
                continue
    except OSError:
        return []
    return sorted(names, key=lambda name: (name.casefold(), name))


def read_script(pack_dir: str | Path, name: str) -> str:
    return script_path(pack_dir, name).read_text(encoding="utf-8")


def save_script(pack_dir: str | Path, name: str, source: str) -> Path:
    path = script_path(pack_dir, name)
    atomic_write_text(path, str(source))
    return path


def rename_script(pack_dir: str | Path, old_name: str, new_name: str) -> str:
    old_path = script_path(pack_dir, old_name)
    normalized = normalize_script_name(new_name)
    new_path = script_path(pack_dir, normalized)
    existing = {name.casefold(): name for name in list_scripts(pack_dir)}
    occupied = existing.get(normalized.casefold())
    if occupied is not None and occupied.casefold() != old_path.name.casefold():
        raise ValueError(f"a script named {occupied} already exists")
    if old_path.name == normalized:
        return normalized
    old_path.rename(new_path)
    return normalized


def delete_script(pack_dir: str | Path, name: str) -> None:
    script_path(pack_dir, name).unlink()


def validate_script(pack_dir: str | Path, source: str) -> None:
    """Compile/run one candidate against a sinkless engine before replacing its file.

    Run in the world's own kind of state, not a stand-in: a file that leans on ``mud`` or on
    MUSHclient's names has to be able to fail here for the same reasons it would fail live.
    """
    engine = AutomationEngine()
    runtime = world_runtime(engine, pack_dir, source_prefix="user-script-validation")
    try:
        runtime.run_source(str(source))
    finally:
        engine.cancel_timers()


def load_scripts(
    engine: AutomationEngine,
    pack_dir: str | Path,
    *,
    source_prefix: str,
    confinement: Confinement | None = None,
) -> list[LoadedUserScript]:
    """Load every script, in alphabetical order, into ONE Lua state.

    The files are parts of one world's automation, not separate programs: ``10-settings.lua``
    can define a function that ``20-combat.lua`` calls, which is the reason to split a script
    up in the first place. MUSHclient's plugins work the same way -- one state per plugin --
    and the alternative was sharing only through ``mud.set_var``, which cannot carry a function
    or a table.

    The state itself is the world's scripting space (:func:`world_runtime`): the code a rule
    sends to script runs in it too, so ``mud.*`` and MUSHclient's names are there for both, and
    a rule can call a function a file defined.

    Order is the rule that follows from it: a name has to be defined before it is used, and a
    later file that defines the same global wins, exactly as reading the files in that order
    would. A failure anywhere discards the whole set -- the caller keeps the scripts that were
    working -- because half a new state is worse than the old one.
    """
    names = list_scripts(pack_dir)
    if not names:
        return []  # no files, so no state: nothing to load and nothing to leave behind
    runtime = world_runtime(
        engine, pack_dir, source_prefix=source_prefix, confinement=confinement
    )
    loaded: list[LoadedUserScript] = []
    try:
        for name in names:
            runtime.run_file(str(script_path(pack_dir, name)))
            loaded.append(LoadedUserScript(name, source_prefix, runtime))
    except BaseException:
        engine.remove_source(source_prefix)  # every rule the half-loaded set registered
        raise
    return loaded
