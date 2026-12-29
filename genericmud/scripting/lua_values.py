"""Lua values as plain Python ones, for data a script hands out of its sandbox.

A Lua table has no type of its own for "a list" and "a set of named values"; JSON does, and so
does everything on the Python side. The rule here is the one LuaJSON uses, which packs already
rely on: a table whose keys are exactly 1, 2, 3 and so on is a list, and any other is named
values. An empty table has no keys to go by and counts as an empty list.
"""

from __future__ import annotations

# Tables inside tables. Nothing a script sends is this deep, and a table that holds itself
# would otherwise be followed for ever.
MAX_TABLE_DEPTH = 32


def from_lua(value: object, depth: int = 0) -> object:
    """``value`` with every Lua table in it turned into a list or a dict; anything else as is.

    ValueError for tables nested past MAX_TABLE_DEPTH, which is what a table that holds itself
    looks like from here.
    """
    if not hasattr(value, "items"):
        return value
    if depth >= MAX_TABLE_DEPTH:
        raise ValueError(
            f"a table is nested more than {MAX_TABLE_DEPTH} deep, or holds itself"
        )
    items = list(value.items())
    integer_keys = [key for key, _item in items if isinstance(key, int)]
    is_list = len(integer_keys) == len(items) and sorted(integer_keys) == list(
        range(1, len(items) + 1)
    )
    if is_list:
        by_key = dict(items)
        return [from_lua(by_key[index], depth + 1) for index in range(1, len(items) + 1)]
    return {str(key): from_lua(item, depth + 1) for key, item in items}
