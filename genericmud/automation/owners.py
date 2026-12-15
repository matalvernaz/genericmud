"""Which engine sources are the player's own: hand-made rules and the world's own scripts.

Every rule the engine runs carries the source that registered it. Most are a soundpack's. The
player's own are the rules saved in the Automation Manager and whatever the world's own Lua
registers: its script files and the code a rule sends to a script. A MUSHclient world script's
EnableTriggerGroup reaches exactly these, as in MUSHclient a world script reaches the world's
triggers and never a plugin's.

The names are defined here, once, so the places that ask "is this the player's?" cannot drift
apart. ``user_rules.SOURCE``, ``user_scripts.SOURCE_PREFIX`` and ``rule_scripts.RULE_SOURCE``
are these values.
"""

from __future__ import annotations

# Rules the player made by hand, loaded from the world's rules file.
HAND_MADE = "user"
# A world's script files, one generation per reload: "user-script:3".
SCRIPT_FILES_PREFIX = "user-script:"
# What the code a rule sends to a script registers, when no script files are loaded.
RULE_SCRIPTS = "user-rule-script"

# A world's MUD pack (packs/mud_pack.py): a genericMud pack installed from the soundpack list or
# offered by the MUD, kept beside the player's rules. It is a pack, not the player's: none of
# these pass players_own, so the player's scripts can't switch its rules and it can't switch
# theirs. Its rules file, its script files (one generation per reload, "user-mud-pack:3"), and
# what the code its rules send to a script registers.
MUD_PACK = "user-mud-pack"
MUD_PACK_SCRIPTS_PREFIX = "user-mud-pack:"
MUD_PACK_RULE_SCRIPTS = "user-mud-pack-rule-script"


# Pack ids that would land on one of the names above: a pack's rules are filed under its id, so a
# pack called "user" would share the player's source. The store refuses to install a pack under
# one, and the loader won't run one installed before it did. ("user-script:" can't be a pack id:
# ids are slugs, which have no colon.)
RESERVED_PACK_IDS = frozenset({HAND_MADE, RULE_SCRIPTS, MUD_PACK, MUD_PACK_RULE_SCRIPTS})


def players_own(source: str) -> bool:
    """Whether a rule registered under ``source`` is the player's own rather than a pack's.

    "user" is matched exactly, not as a prefix: a pack's id could begin with "user".
    """
    return (
        source == HAND_MADE
        or source == RULE_SCRIPTS
        or source.startswith(SCRIPT_FILES_PREFIX)
    )


def mud_packs_own(source: str) -> bool:
    """Whether a rule registered under ``source`` is the world's MUD pack's."""
    return (
        source == MUD_PACK
        or source == MUD_PACK_RULE_SCRIPTS
        or source.startswith(MUD_PACK_SCRIPTS_PREFIX)
    )
