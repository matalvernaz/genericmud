"""A script a rule sends to, reading what the rule caught as values.

MUSHclient pastes the captured text into the script before running it, so a MUD line containing
a quote can become code. genericMud refused to do that at all, which left `%1` silently literal in
a rule's script. The two spellings now compile to the ``wildcards`` table instead: the value is
never parsed as source, so the same rule text works and nothing the MUD says can run.
"""

from __future__ import annotations

import pytest

from genericmud.automation.engine import AutomationEngine
from genericmud.model.buffer import Line
from genericmud.packs import user_rules
from genericmud.packs.user_rules import UserRules, UserTrigger
from genericmud.scripting.api import ScriptApi
from genericmud.scripting.rule_scripts import RuleScripts
from tests.helpers import RecordingSink


def _world(tmp_path, send: str) -> tuple[RecordingSink, AutomationEngine]:
    """A player rule that watches a two-wildcard line and runs ``send`` as a script."""
    sink = RecordingSink()
    engine = AutomationEngine(sink)
    api = ScriptApi(engine, source=user_rules.SOURCE, base_dir=str(tmp_path))
    api.scripts = RuleScripts(engine, str(tmp_path))
    user_rules.register_rules(
        api,
        UserRules(
            triggers=[
                UserTrigger(
                    pattern="you pull * from *",
                    match="wildcard",
                    send=send,
                    send_to="script",
                )
            ]
        ),
    )
    return sink, engine


LINE = "you pull an icy trout from the ice"


def test_a_capture_inside_a_quoted_string_arrives_as_its_text(tmp_path):
    sink, engine = _world(tmp_path, 'Send("pulled %1 from %2")')
    engine.process_line(Line(LINE))
    assert sink.sent == ["pulled an icy trout from the ice"]


def test_the_braced_spelling_works_the_same_way(tmp_path):
    sink, engine = _world(tmp_path, 'Send("pulled ${1} from ${2}")')
    engine.process_line(Line(LINE))
    assert sink.sent == ["pulled an icy trout from the ice"]


def test_a_capture_outside_a_string_is_the_value_itself(tmp_path):
    sink, engine = _world(tmp_path, "Send(%1)")
    engine.process_line(Line(LINE))
    assert sink.sent == ["an icy trout"]


def test_a_capture_in_a_long_string_is_concatenated_in(tmp_path):
    sink, engine = _world(tmp_path, "Send([[pulled ]] .. [[%1]] .. [[ out]])")
    engine.process_line(Line(LINE))
    assert sink.sent == ["pulled an icy trout out"]


def test_what_the_mud_said_is_a_value_and_never_code(tmp_path):
    # The capture carries a script fragment built to break out of a string. Pasting it (as
    # MUSHclient does) would run a second Send; as a value it stays inside the one string.
    sink, engine = _world(tmp_path, 'Send("heard: %1")')
    engine.process_line(Line('you pull x") Send("pwned") (" from the ice'))
    assert sink.sent == ['''heard: x") Send("pwned") ("''']


def test_a_wildcard_number_with_no_capture_is_empty(tmp_path):
    sink, engine = _world(tmp_path, 'Send("a[%3]b")')
    engine.process_line(Line(LINE))
    assert sink.sent == ["a[]b"]


def test_the_modulo_operator_is_left_alone(tmp_path):
    sink, engine = _world(tmp_path, 'Send("mod " .. tostring(5 % 2))')
    engine.process_line(Line(LINE))
    assert sink.sent == ["mod 1"]


# --- Lua that already worked keeps working ---
# A rule's script was plain Lua before %1 filled in, so a % that can only be Lua's own must stay
# Lua's: after a value it is the remainder operator, and %% before a digit is MUSHclient's way to
# write a literal %1. A string the capture is cut into stays one value wherever it stands.


@pytest.mark.parametrize(
    ("script", "sent"),
    [
        ('local n = 4; if n%2 == 0 then Send("even") end', ["even"]),
        ("local n = 4; Send(tostring(n %2))", ["0"]),
        ("local t = {7}; Send(tostring(t[1]%2))", ["1"]),
        ("local function f() return 9 end; Send(tostring(f()%2))", ["1"]),
        ('Send(tostring("5"%2))', ["1"]),
        # The rule's Lua is 5.1, where goto is an ordinary name, not a keyword.
        ("local goto = 7; Send(tostring(goto%2))", ["1"]),
    ],
)
def test_a_percent_after_a_value_is_the_remainder(tmp_path, script, sent):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == sent


@pytest.mark.parametrize(
    "script",
    [
        "local function f() return %1 end; Send(f())",
        'if %1 == "an icy trout" then Send(%1) end',
        "local t = {}; t[%1] = true; Send((next(t)))",
        "local t = {%1}; Send(t[1])",
        'Send("" .. %1)',
    ],
)
def test_a_capture_where_lua_expects_a_value_is_the_capture(tmp_path, script):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == ["an icy trout"]


def test_a_call_without_parentheses_gets_the_whole_string(tmp_path):
    # Send "got %1" is Lua's call on one string. Cut without parentheses it became
    # Send("got ") .. value, which is not a statement, and the rule failed to load.
    sink, engine = _world(tmp_path, 'Send "got %1"')
    engine.process_line(Line(LINE))
    assert sink.sent == ["got an icy trout"]


def test_the_length_of_a_string_with_a_capture_is_the_whole_strings(tmp_path):
    sink, engine = _world(tmp_path, 'Send(tostring(#"%1"))')
    engine.process_line(Line(LINE))
    assert sink.sent == [str(len("an icy trout"))]


@pytest.mark.parametrize(
    ("script", "sent"),
    [
        ('Send("100%%1")', ["100%1"]),
        ('Send(string.format("%%3d", 7))', ["  7"]),
        ('Send(string.format("%d%%", 50))', ["50%"]),
        ("Send([[%%2]])", ["%2"]),
        # What the release notes give as the way to print the text %5.1f from a format.
        ('Send(string.format("%%" .. "5.1f", 7))', ["%5.1f"]),
    ],
)
def test_a_doubled_percent_before_a_digit_is_a_literal_percent(tmp_path, script, sent):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == sent


@pytest.mark.parametrize(
    "script",
    ['-- the catch is %1\nSend("ok")', '--[[ the catch is %1 ]] Send("ok")'],
)
def test_a_capture_in_a_comment_leaves_the_comment_a_comment(tmp_path, script):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == ["ok"]


def test_a_capture_at_the_end_of_a_line_in_a_long_string_keeps_the_newline(tmp_path):
    # Lua drops a newline straight after a long string's opening bracket, so the piece reopened
    # after the capture would have lost the line break that followed it.
    sink, engine = _world(tmp_path, 'Send(tostring(#[[%1\nx]]))')
    engine.process_line(Line(LINE))
    assert sink.sent == [str(len("an icy trout\nx"))]


@pytest.mark.parametrize(
    ("script", "sent"),
    [
        # A ] (or ]=) right before the capture would have closed a reopened long bracket early.
        ("Send([[a]%1]])", ["a]an icy trout"]),
        ("Send([=[b]=%1]=])", ["b]=an icy trout"]),
        # What a long string holds as typed (quotes, a backslash) comes out as typed.
        ('Send([[say "%1" \\ ok]])', ['say "an icy trout" \\ ok']),
        # The newline straight after the opening bracket is dropped, as Lua drops it.
        ("Send([[\n%1]])", ["an icy trout"]),
    ],
)
def test_a_long_string_cut_around_a_capture_reads_as_typed(tmp_path, script, sent):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == sent


def test_a_doubled_percent_before_a_digit_now_means_the_format_it_spells(tmp_path):
    # A deliberate change: before %1 filled in, "%%5.1f" reached string.format as typed and came
    # out as the literal text %5.1f. %% before a digit is now MUSHclient's escape for a literal
    # %, so the format reads "%5.1f" and formats the number.
    sink, engine = _world(tmp_path, 'Send(string.format("%%5.1f", 7))')
    engine.process_line(Line(LINE))
    assert sink.sent == ["  7.0"]


@pytest.mark.parametrize(
    ("script", "sent"),
    [
        # A function's parameter list ends in ), but what follows is a statement, not a value: a
        # capture can start it.
        (
            "local function f() %1:gsub(' ', function() Send('space') end) end; f()",
            ["space", "space"],
        ),
        ("local t = {}; function t.f(a) %1:len(); Send(a) end; t.f('ran')", ["ran"]),
        ("local t = {}; function t:m() %1:len(); Send('ran') end; t:m()", ["ran"]),
        ("local f = function() %1:len() end; f(); Send('ran')", ["ran"]),
    ],
)
def test_a_capture_after_a_functions_parameters_is_the_capture(tmp_path, script, sent):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == sent


def test_a_remainder_after_a_call_that_takes_a_function_is_still_a_remainder(tmp_path):
    sink, engine = _world(
        tmp_path, "local function g(f) return 9 end; Send(tostring(g(function() end)%2))"
    )
    engine.process_line(Line(LINE))
    assert sink.sent == ["1"]


@pytest.mark.parametrize(
    "script",
    [
        # A name `local` declares isn't a value yet: a declaration without `=` is a whole
        # statement, and the next one may start with a capture.
        "local unused\n%1:len(); Send('ran')",
        "local a, b\n%1:len(); Send('ran')",
        # After a value, a % is a remainder even across a line break, and a ; ends the
        # statement so the next can start with a capture.
        "local x = 1;\n%1:len(); Send('ran')",
        # ${1} is a capture wherever it stands. (It doesn't end the statement before it: after
        # a name, Lua would read its parenthesis as a call, which is why the docs say use a ;.)
        "local x = 1\n${1}:len(); Send('ran')",
    ],
)
def test_a_statement_can_start_with_a_capture(tmp_path, script):
    sink, engine = _world(tmp_path, script)
    engine.process_line(Line(LINE))
    assert sink.sent == ["ran"]
