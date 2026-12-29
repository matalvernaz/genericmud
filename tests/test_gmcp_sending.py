"""A script sends GMCP to the MUD with mud.send_gmcp: what goes out, and what is refused."""

from __future__ import annotations

import json

import pytest

from genericmud.app import EngineApp
from genericmud.packs import PackStore
from genericmud.protocol import telnet as T
from genericmud.protocol.gmcp import MAX_OUTGOING_BYTES, GmcpRefused, encode_gmcp
from genericmud.scripting import user_scripts
from genericmud.voice.router import VoiceRouter
from tests.helpers import RecordingBackend

WILL_GMCP = T.Negotiation(T.WILL, T.OPT_GMCP)
WONT_GMCP = T.Negotiation(T.WONT, T.OPT_GMCP)

# --- the message itself ---


@pytest.mark.parametrize(
    ("name", "data", "payload"),
    [
        ("Char.Skills.Get", {"group": "combat"}, b'Char.Skills.Get {"group": "combat"}'),
        ("Comm.Channel.Players", None, b"Comm.Channel.Players"),
        ("Comm.Channel.Enable", "ooc", b'Comm.Channel.Enable "ooc"'),
        ("IRE.Rift.Request", ["herb", 2, True], b'IRE.Rift.Request ["herb", 2, true]'),
        # Escaped, so it reads the same on a MUD that isn't UTF-8.
        ("Char.Note", "na\u00efve", b'Char.Note "na\\u00efve"'),
        # Only Core itself is the client's own, not every name that starts with those letters.
        ("Corelib.Thing", 1, b"Corelib.Thing 1"),
    ],
    ids=["a-table", "the-name-alone", "text", "a-list", "not-ascii", "starts-like-core"],
)
def test_a_message_is_its_name_then_its_data_as_json(name, data, payload):
    assert encode_gmcp(name, data) == payload


@pytest.mark.parametrize(
    "name",
    ["Core.Supports.Set", "Core.Supports.Add", "Core.Supports.Remove", "Core.Hello",
     "core.supports.set", "CORE.Ping", "Core"],
)
def test_core_messages_are_never_sent(name):
    # A script that sent its own Core.Supports could drop Char.Vitals or Room for the whole
    # session, and things would quietly stop working (issue #154).
    with pytest.raises(GmcpRefused, match="genericMud sends the Core messages itself"):
        encode_gmcp(name, ["Char.Vitals 1"])


@pytest.mark.parametrize(
    "name",
    ["", "Char Vitals", "Char..Vitals", ".Char", "1Char", "Char.Vitals\n{}", "Char.Vitals {}",
     "Char.Vit\u00e4ls", None, 7],
)
def test_a_name_that_isnt_one_is_refused(name):
    # The name ends at the first space on the wire, so anything after one would arrive as data
    # the script never meant to send.
    with pytest.raises(GmcpRefused, match="needs a GMCP message name"):
        encode_gmcp(name, {})


@pytest.mark.parametrize(
    "data", [float("nan"), {"damage": float("inf")}, object(), {"callback": print}],
    ids=["not-a-number", "infinity", "an-object", "a-function"],
)
def test_data_json_cant_carry_is_refused(data):
    with pytest.raises(GmcpRefused, match="can't send that data with Char.Note"):
        encode_gmcp("Char.Note", data)


def test_a_message_over_the_size_cap_is_refused_and_one_under_it_goes():
    with pytest.raises(GmcpRefused, match=f"the most one message may be is {MAX_OUTGOING_BYTES}"):
        encode_gmcp("Char.Note", "x" * MAX_OUTGOING_BYTES)
    assert len(encode_gmcp("Char.Note", "x" * (MAX_OUTGOING_BYTES // 2))) < MAX_OUTGOING_BYTES


# --- from a world's own script, through the session ---

_SKILLS_ALIAS = """
mud.alias("skills", function()
    local sent, why = mud.send_gmcp("Char.Skills.Get", {group = "combat"})
    mud.echo("sent=" .. tostring(sent) .. " why=" .. tostring(why))
end)
"""


def _session(tmp_path, script: str) -> tuple[EngineApp, list[bytes], RecordingBackend]:
    """A session connected the way the window connects one, with ``script`` as the world's own."""
    packets: list[bytes] = []
    backend = RecordingBackend()
    app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0),
        send=[].append,
        send_raw=packets.append,
        post=[].append,
        keymap={},
        packs=PackStore(tmp_path / "soundpacks"),
        name="Test World",
    )
    user_scripts.save_script(app.user_rules_dir(), "10-gmcp.lua", script)
    app.on_connect("Test World", socket_open=False)
    app.on_socket_open()
    return app, packets, backend


def _last_echo(app: EngineApp) -> str:
    return app.buffer[len(app.buffer) - 1].plain_text


def _gmcp(payload: bytes) -> bytes:
    return T.subnegotiation(T.OPT_GMCP, payload)


def test_a_script_sends_a_gmcp_message_once_the_mud_has_switched_gmcp_on(tmp_path):
    app, packets, _backend = _session(tmp_path, _SKILLS_ALIAS)
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("skills")
    assert packets == [_gmcp(b'Char.Skills.Get {"group": "combat"}')]
    assert _last_echo(app) == "sent=true why=nil"


def test_nothing_is_sent_to_a_mud_that_never_switched_gmcp_on_and_the_script_hears_why(tmp_path):
    # A MUD that doesn't speak GMCP would read the bytes as line noise at best.
    app, packets, _backend = _session(tmp_path, _SKILLS_ALIAS)
    app.engine.process_input("skills")
    assert packets == []
    assert _last_echo(app) == "sent=false why=this MUD hasn't switched GMCP on"


def test_a_mud_that_switches_gmcp_off_again_gets_no_more(tmp_path):
    app, packets, _backend = _session(tmp_path, _SKILLS_ALIAS)
    app.on_telnet_event(WILL_GMCP)
    app.on_telnet_event(WONT_GMCP)
    app.engine.process_input("skills")
    assert packets == []
    assert _last_echo(app) == "sent=false why=this MUD hasn't switched GMCP on"


def test_nothing_is_sent_while_the_mud_is_disconnected(tmp_path):
    app, packets, _backend = _session(tmp_path, _SKILLS_ALIAS)
    app.on_telnet_event(WILL_GMCP)
    app.on_connection_status("disconnected")
    app.engine.process_input("skills")
    assert packets == []
    assert _last_echo(app) == "sent=false why=the MUD isn't connected"


def test_a_reconnect_waits_for_the_new_socket_to_switch_gmcp_on(tmp_path):
    # What the old socket agreed to says nothing about the new one: the server offers GMCP
    # again, and until it has, a message would go out before the handshake.
    app, packets, _backend = _session(tmp_path, _SKILLS_ALIAS)
    app.on_telnet_event(WILL_GMCP)
    app.on_connection_status("disconnected")
    app.after_reconnect()
    app.engine.process_input("skills")
    assert packets == []
    assert _last_echo(app) == "sent=false why=this MUD hasn't switched GMCP on"
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("skills")
    assert packets == [_gmcp(b'Char.Skills.Get {"group": "combat"}')]


def test_a_script_that_sends_a_core_message_is_told_and_nothing_goes_out(tmp_path):
    app, packets, backend = _session(tmp_path, """
        mud.alias("grab", function()
            mud.send_gmcp("Core.Supports.Add", {"Char.Cooldowns 1"})
        end)
    """)
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("grab")
    assert packets == []
    assert backend.spoken[-1] == (
        "A soundpack script error occurred: mud.send_gmcp can't send Core.Supports.Add: "
        "genericMud sends the Core messages itself. To get more data from the MUD, list the "
        "packages in gmcp_supports"
    )


# The example in docs/scripting.md, as written there.
_GUIDE_EXAMPLE = """
mud.alias("skills *", function(line, captures)
    local sent, why = mud.send_gmcp("Char.Skills.Get", {group = captures[1]})
    if not sent then
        mud.speak("Skills not asked for: " .. why)
    end
end)
"""


def test_the_scripting_guides_example_asks_for_the_group_typed_and_says_why_when_it_cant(tmp_path):
    app, packets, backend = _session(tmp_path, _GUIDE_EXAMPLE)
    app.engine.process_input("skills combat")
    assert backend.spoken[-1] == "Skills not asked for: this MUD hasn't switched GMCP on"
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("skills combat")
    assert packets == [_gmcp(b'Char.Skills.Get {"group": "combat"}')]


def test_a_name_the_script_left_out_is_a_script_error_not_a_message_called_none(tmp_path):
    # A value the MUD never sent arrives in Lua as nil, and nil must not go out as the name.
    app, packets, backend = _session(
        tmp_path, 'mud.alias("ask", function() mud.send_gmcp(nil, {group = "combat"}) end)'
    )
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("ask")
    assert packets == []
    assert backend.spoken[-1] == (
        "A soundpack script error occurred: mud.send_gmcp needs a GMCP message name such as "
        "Char.Skills.Get, not None"
    )


def test_tables_inside_tables_go_out_as_lists_and_named_values(tmp_path):
    app, packets, _backend = _session(tmp_path, """
        mud.alias("look in", function()
            mud.send_gmcp("Char.Items.Contents", {ids = {11, 12, 13}, filter = {worn = true}})
        end)
    """)
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("look in")
    assert len(packets) == 1
    name, _space, body = packets[0][3:-2].partition(b" ")
    assert name == b"Char.Items.Contents"
    assert json.loads(body) == {"ids": [11, 12, 13], "filter": {"worn": True}}


def test_the_name_alone_goes_out_with_no_data(tmp_path):
    app, packets, _backend = _session(
        tmp_path, 'mud.alias("who", function() mud.send_gmcp("Comm.Channel.Players") end)'
    )
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("who")
    assert packets == [_gmcp(b"Comm.Channel.Players")]


def test_a_table_that_holds_itself_is_a_script_error_not_a_hang(tmp_path):
    app, packets, backend = _session(tmp_path, """
        mud.alias("loop", function()
            local data = {}
            data.again = data
            mud.send_gmcp("Char.Note", data)
        end)
    """)
    app.on_telnet_event(WILL_GMCP)
    app.engine.process_input("loop")
    assert packets == []
    assert backend.spoken[-1] == (
        "A soundpack script error occurred: a table is nested more than 32 deep, or holds "
        "itself"
    )
