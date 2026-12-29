"""The extra GMCP packages a session asks the MUD for: the world's own list, and its pack's."""

from __future__ import annotations

import json
from pathlib import Path

from genericmud.app import EngineApp
from genericmud.packs import mud_pack
from genericmud.protocol import telnet as T
from genericmud.transport.connection import GMCP_SUPPORTS, MudConnection
from tests.test_mud_packs_session import _META, WORLD, _app, _install, _offer, _type, _zip
from tests.test_negotiation import _FakeWriter

WILL_GMCP = T.Negotiation(T.WILL, T.OPT_GMCP)
_OFFER_URL = "https://crisol.example/gm.zip"
_GMCP_START = bytes([T.IAC, T.SB, T.OPT_GMCP])
_GMCP_END = bytes([T.IAC, T.SE])


def _asking(wanted: list) -> dict:
    """A pack's world.json that asks for ``wanted`` as its gmcp_supports."""
    return {**_META, "gmcp_supports": wanted}


def _connected(
    tmp_path: Path, *, world_list: tuple[str, ...] = (), downloads: dict | None = None
) -> tuple[EngineApp, MudConnection, _FakeWriter]:
    """A session on a real connection, wired as the window wires them, the socket just opened.

    The MUD hasn't offered GMCP yet: ``_offer_gmcp`` is the server's WILL.
    """
    connection = MudConnection()
    writer = _FakeWriter()
    connection._writer = writer
    app, _backend, _sent = _app(tmp_path, downloads=downloads, send_raw=connection.send_packet)
    # What SessionPanel._wire_up_connection does; tests/test_native_connection.py runs the real one.
    app.world_gmcp_supports = world_list
    connection.gmcp_extras = app.handshake_gmcp_supports
    connection._on_event = app.on_telnet_event
    app.on_connect(WORLD, socket_open=False)
    app.on_socket_open()
    return app, connection, writer


def _offer_gmcp(connection: MudConnection) -> None:
    connection._dispatch(WILL_GMCP)


def _gmcp_sent(writer: _FakeWriter, name: str) -> list[list[str]]:
    """The package lists of every ``name`` message the client has sent, oldest first."""
    lists = []
    for chunk in bytes(writer.sent).split(_GMCP_START)[1:]:
        payload = chunk.split(_GMCP_END, 1)[0]
        message, _space, body = payload.partition(b" ")
        if message == name.encode():
            lists.append(json.loads(body))
    return lists


def _extras_declared(writer: _FakeWriter) -> list[str]:
    """What the last handshake declared beyond the standard set."""
    declared = _gmcp_sent(writer, "Core.Supports.Set")[-1]
    assert declared[: len(GMCP_SUPPORTS)] == list(GMCP_SUPPORTS)
    return declared[len(GMCP_SUPPORTS):]


# --- at the handshake ---


def test_the_handshake_declares_what_the_worlds_loaded_pack_asks_for(tmp_path):
    # The point of the pack saying so itself: nobody has to hand-edit worlds.toml for it to work.
    app, _backend, _sent = _app(tmp_path)
    _install(tmp_path, app, meta=_asking(["Char.Cooldowns", "Game 2"]))
    app, connection, writer = _connected(tmp_path)
    _offer_gmcp(connection)
    assert _extras_declared(writer) == ["Char.Cooldowns 1", "Game 2"]
    assert _gmcp_sent(writer, "Core.Supports.Add") == []


def test_the_worlds_own_list_comes_first_and_a_package_named_twice_is_asked_for_once(tmp_path):
    app, _backend, _sent = _app(tmp_path)
    _install(tmp_path, app, meta=_asking(["Game 2", "Char.Cooldowns"]))
    app, connection, writer = _connected(tmp_path, world_list=("Game 1", "Char.Afflictions 1"))
    _offer_gmcp(connection)
    assert _extras_declared(writer) == ["Game 1", "Char.Afflictions 1", "Char.Cooldowns 1"]


def test_a_pack_that_is_switched_off_asks_for_nothing(tmp_path):
    app, _backend, _sent = _app(tmp_path)
    _install(tmp_path, app, meta=_asking(["Char.Cooldowns"]))
    mud_pack.write_state(app.user_rules_dir(), mud_pack.PackState(off=True))
    app, connection, writer = _connected(tmp_path)
    _offer_gmcp(connection)
    assert _extras_declared(writer) == []


def test_a_pack_cant_downgrade_a_package_the_client_declares_itself(tmp_path):
    app, _backend, _sent = _app(tmp_path)
    _install(tmp_path, app, meta=_asking(["Client.Media 1", "Char.Vitals 9", "Char.Cooldowns"]))
    app, connection, writer = _connected(tmp_path)
    _offer_gmcp(connection)
    assert _extras_declared(writer) == ["Char.Cooldowns 1"]


# --- a pack that arrives after the handshake ---


def test_a_pack_added_while_connected_asks_for_its_packages_at_once_and_only_once(tmp_path):
    # Otherwise it loads, waits for data the MUD was never asked to send, and does nothing
    # until the next connect, with nothing to say why.
    zip_path = _zip(tmp_path / "server", meta=_asking(["Char.Cooldowns", "Game 2", "Room 9"]))
    app, connection, writer = _connected(tmp_path, downloads={_OFFER_URL: zip_path})
    _offer_gmcp(connection)
    assert _extras_declared(writer) == []
    _offer(app, url=_OFFER_URL)
    _type(app, "/pack yes")
    # Room is the client's own, so the pack's Room 9 is left out here as it is at a handshake.
    assert _gmcp_sent(writer, "Core.Supports.Add") == [["Char.Cooldowns 1", "Game 2"]]
    _type(app, "/pack off")
    _type(app, "/pack on")
    assert _gmcp_sent(writer, "Core.Supports.Add") == [["Char.Cooldowns 1", "Game 2"]]


def test_a_pack_turned_on_while_connected_asks_for_its_packages(tmp_path):
    app, _backend, _sent = _app(tmp_path)
    _install(tmp_path, app, meta=_asking(["Char.Cooldowns"]))
    mud_pack.write_state(app.user_rules_dir(), mud_pack.PackState(off=True))
    app, connection, writer = _connected(tmp_path)
    _offer_gmcp(connection)
    _type(app, "/pack on")
    assert _gmcp_sent(writer, "Core.Supports.Add") == [["Char.Cooldowns 1"]]


def test_a_pack_that_asks_for_nothing_sends_nothing(tmp_path):
    zip_path = _zip(tmp_path / "server")
    app, connection, writer = _connected(tmp_path, downloads={_OFFER_URL: zip_path})
    _offer_gmcp(connection)
    _offer(app, url=_OFFER_URL)
    _type(app, "/pack yes")
    assert mud_pack.has_pack(app.user_rules_dir())
    assert _gmcp_sent(writer, "Core.Supports.Add") == []


def test_only_the_packages_nobody_asked_for_yet_are_added(tmp_path):
    zip_path = _zip(tmp_path / "server", meta=_asking(["Game 2", "Char.Cooldowns"]))
    app, connection, writer = _connected(
        tmp_path, world_list=("Game 1",), downloads={_OFFER_URL: zip_path}
    )
    _offer_gmcp(connection)
    assert _extras_declared(writer) == ["Game 1"]
    _offer(app, url=_OFFER_URL)
    _type(app, "/pack yes")
    assert _gmcp_sent(writer, "Core.Supports.Add") == [["Char.Cooldowns 1"]]


def test_nothing_goes_to_a_mud_that_hasnt_switched_gmcp_on_and_the_handshake_asks_later(tmp_path):
    # A MUD that never offers GMCP would see the bytes as line noise.
    app, _backend, _sent = _app(tmp_path)
    _install(tmp_path, app, meta=_asking(["Char.Cooldowns"]))
    mud_pack.write_state(app.user_rules_dir(), mud_pack.PackState(off=True))
    app, connection, writer = _connected(tmp_path)
    _type(app, "/pack on")
    assert bytes(writer.sent) == b""
    _offer_gmcp(connection)
    assert _extras_declared(writer) == ["Char.Cooldowns 1"]
    assert _gmcp_sent(writer, "Core.Supports.Add") == []


def test_a_reconnect_declares_the_pack_added_since_in_its_handshake(tmp_path):
    zip_path = _zip(tmp_path / "server", meta=_asking(["Char.Cooldowns"]))
    app, connection, writer = _connected(tmp_path, downloads={_OFFER_URL: zip_path})
    _offer_gmcp(connection)
    _offer(app, url=_OFFER_URL)
    _type(app, "/pack yes")
    # A new socket: the connection forgets what the old one agreed to, as connect() does.
    app.on_connection_status("disconnected")
    connection._remote_enabled.clear()
    app.after_reconnect()
    _offer_gmcp(connection)
    assert len(_gmcp_sent(writer, "Core.Supports.Set")) == 2
    assert _extras_declared(writer) == ["Char.Cooldowns 1"]
    assert len(_gmcp_sent(writer, "Core.Supports.Add")) == 1
