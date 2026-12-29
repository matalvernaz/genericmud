"""Lua tables become Python lists and dicts by one rule, wherever a script hands data out."""

from __future__ import annotations

import pytest
from lupa.lua51 import LuaRuntime  # the dialect a world's own scripts run in

from genericmud.scripting.lua_values import MAX_TABLE_DEPTH, from_lua


def _lua(source: str) -> object:
    return LuaRuntime(unpack_returned_tuples=True).eval(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("{10, 20, 30}", [10, 20, 30]),
        ("{name = 'Miriani', enabled = true}", {"name": "Miriani", "enabled": True}),
        ("{rows = {{1, 2}, {3}}, meta = {deep = {deeper = 'x'}}}",
         {"rows": [[1, 2], [3]], "meta": {"deep": {"deeper": "x"}}}),
        # A gap means the keys aren't 1, 2, 3, so it isn't a list.
        ("{[1] = 'a', [3] = 'c'}", {"1": "a", "3": "c"}),
        ("{'first', name = 'x'}", {"1": "first", "name": "x"}),
        ("{}", []),
    ],
    ids=["a-list", "named-values", "nested", "a-gap", "mixed-keys", "empty"],
)
def test_a_table_is_a_list_when_its_keys_count_from_one_and_named_values_otherwise(
    source, expected
):
    assert from_lua(_lua(source)) == expected


@pytest.mark.parametrize("value", ["text", 7, 2.5, True, None])
def test_anything_that_isnt_a_table_comes_through_as_it_is(value):
    assert from_lua(value) is value


def test_a_table_that_holds_itself_is_refused_instead_of_followed_for_ever():
    with pytest.raises(ValueError, match="holds itself"):
        from_lua(_lua("(function() local t = {}; t.me = t; return t end)()"))


def _nested(levels: int) -> object:
    """A table inside a table, ``levels`` tables in all."""
    return _lua(f"(function() local t = {{}} for _ = 2, {levels} do t = {{t}} end return t end)()")


def test_the_deepest_table_allowed_still_converts_and_one_deeper_does_not():
    converted = from_lua(_nested(MAX_TABLE_DEPTH))
    for _level in range(MAX_TABLE_DEPTH - 1):
        converted = converted[0]
    assert converted == []
    with pytest.raises(ValueError, match=f"more than {MAX_TABLE_DEPTH} deep"):
        from_lua(_nested(MAX_TABLE_DEPTH + 1))
