"""A line filed under a channel without being shown is for the channel keys alone.

A soundpack's history_add and a world's mud.file put a message in a channel's history without
showing or saying it, mostly because the MUD sends the message twice: once as a line of output
and once as data. The output review keys walk what the output showed, so they pass over a line
like that, and the channel keys still read it. The review used to read it as one more line of
output: the message a second time, or a line the output never had.
"""

from __future__ import annotations

import json

from genericmud.app import EngineApp
from genericmud.bridge import protocol
from genericmud.config.keymap import load_keymap
from genericmud.protocol.telnet import OPT_GMCP, DataReceived, Subnegotiation
from genericmud.scripting.api import ScriptApi
from genericmud.scripting.lua_runtime import LuaPackRuntime
from genericmud.voice.router import VoiceRouter
from tests.helpers import RecordingBackend


class _Window:
    """Stands in for the native window's browser opener."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def open_url(self, url: str, *, announced: bool = False) -> bool:
        self.urls.append(url)
        return True


def _app() -> tuple[EngineApp, RecordingBackend, list[dict]]:
    """A session whose world script files GMCP chat, the way the scripting guide shows."""
    backend = RecordingBackend()
    posted: list[dict] = []
    app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0),
        send=lambda _text: None,
        post=posted.append,
        keymap=load_keymap("vipmud"),
    )
    LuaPackRuntime(ScriptApi(app.engine, source="lua")).run_source(
        'mud.on_data("Comm.Channel.Text", function(name, value)\n'
        "    mud.file(value.channel, value.text)\n"
        "end)"
    )
    return app, backend, posted


def _line(app: EngineApp, text: str) -> None:
    app.on_telnet_event(DataReceived(text.encode() + b"\r\n"))


def _chat(app: EngineApp, channel: str, text: str) -> None:
    """The MUD sends a channel message as GMCP data."""
    value = json.dumps({"channel": channel, "talker": "Bob", "text": text})
    app.on_telnet_event(Subnegotiation(OPT_GMCP, b"Comm.Channel.Text " + value.encode()))


def _said(app: EngineApp, backend: RecordingBackend, key: str) -> str:
    """Press ``key`` and return the last thing said."""
    app._handle_key(key)
    return backend.spoken[-1]


def _found(posted: list[dict]) -> str:
    return [message for message in posted if message["type"] == protocol.FIND_RESULT][-1]["text"]


def test_the_review_keys_pass_over_a_message_filed_from_mud_data():
    # The MUD shows the gossip as a line and sends it as GMCP too, and the world's script files
    # the GMCP copy under its channel. Arrowing through the output hears each line it showed,
    # once, and never the copy.
    app, backend, _posted = _app()
    _line(app, "You are standing in a field.")
    _line(app, "[Gossip] Bob: hi")
    _chat(app, "gossip", "Bob: hi")
    _line(app, "A bird sings.")
    assert _said(app, backend, "alt+up") == "[Gossip] Bob: hi"
    assert _said(app, backend, "alt+up") == "You are standing in a field."
    assert _said(app, backend, "alt+down") == "[Gossip] Bob: hi"
    assert _said(app, backend, "alt+down") == "A bird sings."
    assert _said(app, backend, "alt+down") == "A bird sings."  # the end, not the copy
    # The channel keys still have it.
    assert _said(app, backend, "ctrl+alt+right") == "gossip: Bob: hi"


def test_the_newest_line_reviewed_is_the_newest_line_shown():
    # Data that comes after its line leaves the copy last in the scrollback.
    app, backend, _posted = _app()
    _line(app, "You are standing in a field.")
    _line(app, "[Gossip] Bob: hi")
    _chat(app, "gossip", "Bob: hi")
    assert _said(app, backend, "alt+end") == "[Gossip] Bob: hi"
    assert _said(app, backend, "alt+home") == "You are standing in a field."
    assert _said(app, backend, "ctrl+1") == "[Gossip] Bob: hi"


def test_an_output_holding_only_filed_lines_reviews_as_empty():
    # The data can come before any line has.
    app, backend, _posted = _app()
    _chat(app, "gossip", "Bob: hi")
    assert _said(app, backend, "alt+up") == "no message"
    assert _said(app, backend, "ctrl+1") == "no message"
    assert _said(app, backend, "ctrl+alt+right") == "gossip: Bob: hi"


def test_a_find_passes_over_a_filed_message():
    # The data came before its line, and its words aren't the line's.
    app, _backend, posted = _app()
    _line(app, "a dragon flies over")
    _chat(app, "gossip", "Bob: dragon spotted")
    _line(app, "[Gossip] Bob: look up!")
    posted.clear()
    app.on_ws_message(protocol.find("dragon"))
    assert _found(posted) == "a dragon flies over"


def test_a_find_from_the_caret_starts_on_the_line_shown_not_its_copy():
    # The output box names the reader's line by its words and its distance from the end, and
    # counts only the lines it shows. A copy with the same words sits beside that line in the
    # scrollback, and taking the copy for the reader's line answered a repeated backward
    # search with the line the reader was already on.
    app, _backend, posted = _app()
    _line(app, "brady waves")
    _line(app, "brady: hi")
    _chat(app, "chat", "brady: hi")
    _line(app, "tail brady")
    app.on_ws_message(protocol.find("brady", text="tail brady", from_end=0, restart=True))
    assert _found(posted) == "tail brady"
    # The reader arrows up onto the chat line and asks again.
    app.on_ws_message(protocol.find("brady", text="brady: hi", from_end=1))
    assert _found(posted) == "brady waves"


def test_enter_follows_an_address_on_a_line_whose_copy_was_filed_beside_it():
    # The copy carries none of the line's links, so standing on it found nothing to follow.
    app, backend, _posted = _app()
    window = _Window()
    app.pack_window = window
    text = "Bob: the map is at https://example.com/map"
    _line(app, text)
    _chat(app, "gossip", text)
    app.on_ws_message(
        {"type": protocol.LINK_AT, "text": text, "from_end": 0, "column": text.index("https")}
    )
    assert window.urls == ["https://example.com/map"]
    assert "no link on this line" not in backend.spoken


def test_the_distance_from_the_end_counts_only_the_lines_shown():
    # The same words twice, with copies filed after the newer twin. The box counts only its own
    # lines, so counting the copies as well took a reader on the older twin to be on the newer
    # one, and a search from there found what lay between the two.
    app, _backend, posted = _app()
    _line(app, "same words")
    _line(app, "brady here")
    _line(app, "same words")
    for number in range(3):
        _chat(app, "chat", f"message {number}")
    _line(app, "tail")
    app.on_ws_message(protocol.find("brady", text="tail", from_end=0, restart=True))
    assert _found(posted) == "brady here"
    app.on_ws_message(protocol.find("brady", text="same words", from_end=3))
    assert _found(posted) == ""  # nothing above the older twin
