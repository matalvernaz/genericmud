"""A script a rule sends to, reading what the rule caught as values.

MUSHclient pastes the captured text into the script before running it, so a MUD line containing
a quote can become code. genericMud refused to do that at all, which left `%1` silently literal in
a rule's script. The two spellings now compile to the ``wildcards`` table instead: the value is
never parsed as source, so the same rule text works and nothing the MUD says can run.
"""

from __future__ import annotations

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
