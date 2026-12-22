"""Telnet option-negotiation policy: what the client accepts, and what it deliberately refuses."""

from __future__ import annotations

from genericmud import __version__
from genericmud.protocol import telnet as T
from genericmud.protocol.telnet import Event, Negotiation, Subnegotiation
from genericmud.transport.connection import (
    GMCP_SUPPORTS,
    MTTS_BITS,
    MTTS_SCREEN_READER,
    MudConnection,
    gmcp_supports_with,
)


class _FakeWriter:
    """An asyncio.StreamWriter stand-in that records what the client sends."""

    def __init__(self) -> None:
        self.sent = bytearray()

    def write(self, data: bytes) -> None:
        self.sent.extend(data)

    def is_closing(self) -> bool:
        return False


def _negotiate(*events: Event) -> bytes:
    """Drive the negotiation policy with server-side events; return the client's replies."""
    conn = MudConnection()
    writer = _FakeWriter()
    conn._writer = writer
    for event in events:
        conn._dispatch(event)
    return bytes(writer.sent)


def test_accepts_msp():
    # SMAUG derivatives and most spec-compliant servers hold back every !!SOUND/!!MUSIC
    # tag until the client answers DO, so refusing option 90 silently kills all MSP audio.
    assert bytes([T.IAC, T.DO, T.OPT_MSP]) in _negotiate(Negotiation(T.WILL, T.OPT_MSP))


def test_accepts_the_oob_options():
    sent = _negotiate(
        Negotiation(T.WILL, T.OPT_GMCP),
        Negotiation(T.WILL, T.OPT_MSDP),
        Negotiation(T.WILL, T.OPT_MSSP),
    )
    for option in (T.OPT_GMCP, T.OPT_MSDP, T.OPT_MSSP):
        assert bytes([T.IAC, T.DO, option]) in sent


def test_gmcp_handshake_subscribes_to_packages():
    # Core.Hello alone subscribes to nothing: spec-compliant servers send no GMCP at all
    # until Core.Supports.Set arrives, which leaves room tracking and packs with no data.
    sent = _negotiate(Negotiation(T.WILL, T.OPT_GMCP))
    assert b"Core.Hello" in sent
    assert __version__.encode() in sent  # not a frozen "0.1" that misreports the client
    assert b"Core.Supports.Set" in sent
    for package in GMCP_SUPPORTS:
        assert f'"{package}"'.encode() in sent


def test_a_world_can_ask_for_gmcp_packages_beyond_the_base_set():
    # A server streams only the packages a client declares, so a world's own scripts or a
    # soundpack reach data the base set leaves out (StickMUD's Char.Cooldowns, Game) only if the
    # handshake asks for them. The base set is still declared alongside. Issue #154.
    conn = MudConnection()
    writer = _FakeWriter()
    conn._writer = writer
    conn.extra_gmcp_supports = ("Char.Cooldowns 1", "Game 1")
    conn._dispatch(Negotiation(T.WILL, T.OPT_GMCP))
    sent = bytes(writer.sent)
    assert b'"Char.Cooldowns 1"' in sent
    assert b'"Game 1"' in sent
    for package in GMCP_SUPPORTS:
        assert f'"{package}"'.encode() in sent


def test_gmcp_supports_with_adds_extras_after_the_base():
    merged = gmcp_supports_with(("Char.Cooldowns 1", "Game 1"))
    assert merged[: len(GMCP_SUPPORTS)] == list(GMCP_SUPPORTS)
    assert "Char.Cooldowns 1" in merged
    assert "Game 1" in merged


def test_gmcp_supports_with_wont_let_a_world_downgrade_a_base_package():
    # The base declares Client.Media 2 (it handles version 2); a world listing Client.Media 1 is
    # skipped on the name clash, so it can't drag the client back to a version it has outgrown.
    merged = gmcp_supports_with(("Client.Media 1",))
    assert "Client.Media 2" in merged
    assert "Client.Media 1" not in merged
    assert merged.count("Client.Media 2") == 1


def test_ttype_answers_the_mtts_cycle():
    conn = MudConnection()
    writer = _FakeWriter()
    conn._writer = writer
    replies = []
    for _ in range(4):
        writer.sent.clear()
        conn._dispatch(Subnegotiation(T.OPT_TTYPE, bytes([1])))
        replies.append(bytes(writer.sent))
    assert b"GENERICMUD" in replies[0]
    assert b"ANSI" in replies[1]
    assert f"MTTS {MTTS_BITS}".encode() in replies[2]
    # Repeating the last entry is how MTTS signals the cycle is over.
    assert replies[3] == replies[2]


def test_dont_ttype_resets_the_cycle_so_a_hotboot_still_hears_screen_reader():
    # A copyover is announced with DONT TTYPE. If the cycle isn't reset, the first SEND after
    # the hotboot answers with the bitvector, the server records that as our client NAME, and
    # the screen-reader bit is never parsed -- so servers that strip ASCII art and progress
    # bars for us quietly stop, for the rest of the session, on the same TCP connection.
    conn = MudConnection()
    writer = _FakeWriter()
    conn._writer = writer
    for _ in range(4):  # exhaust the cycle, as a full pre-copyover handshake would
        conn._dispatch(Subnegotiation(T.OPT_TTYPE, bytes([1])))

    conn._dispatch(Negotiation(T.DONT, T.OPT_TTYPE))
    conn._dispatch(Negotiation(T.DO, T.OPT_TTYPE))
    writer.sent.clear()
    conn._dispatch(Subnegotiation(T.OPT_TTYPE, bytes([1])))

    assert b"GENERICMUD" in bytes(writer.sent)
    assert f"MTTS {MTTS_BITS}".encode() not in bytes(writer.sent)


def test_server_sb_mccp3_does_not_start_inflating_plaintext():
    # MCCP3 compresses the client's output, so the client sends SB 87; we never offer it.
    # Acting on a server's unsolicited SB 87 feeds plaintext to zlib, and the MCCPError that
    # follows ends the session with auto-reconnect deliberately suppressed.
    parser = T.TelnetParser()
    parser.receive(bytes([T.IAC, T.SB, T.OPT_MCCP3, T.IAC, T.SE]))
    assert not parser.mccp.active


def test_mtts_declares_a_screen_reader():
    # The bit MUDs read to suppress ASCII art, maps and progress bars. This client is
    # always driving a screen reader, so it is never conditional.
    assert MTTS_BITS & MTTS_SCREEN_READER


def test_accepts_mxp_now_that_it_is_parsed():
    # It was refused on purpose while nothing parsed it, because servers then sent markup
    # that reached the output as literal tags. protocol/mxp.py strips every tag, which is
    # what makes accepting it safe.
    sent = _negotiate(Negotiation(T.WILL, T.OPT_MXP))
    assert bytes([T.IAC, T.DO, T.OPT_MXP]) in sent
    assert bytes([T.IAC, T.DONT, T.OPT_MXP]) not in sent


def test_refuses_unknown_options():
    unknown = 137
    assert bytes([T.IAC, T.DONT, unknown]) in _negotiate(Negotiation(T.WILL, unknown))


def test_accepts_the_echo_a_server_hides_a_password_with():
    # Answering DONT made servers that track option state (FluffOS, through libtelnet)
    # treat echo as never on, so the WONT ECHO that ends the password prompt never came.
    assert _negotiate(Negotiation(T.WILL, T.OPT_ECHO)) == bytes([T.IAC, T.DO, T.OPT_ECHO])


def test_acknowledges_the_end_of_the_servers_echo_once():
    # Without the DONT, a state-tracking server waits for it forever and never sends the
    # WILL ECHO that hides the next password (a retry, or changing it later).
    sent = _negotiate(
        Negotiation(T.WILL, T.OPT_ECHO),
        Negotiation(T.WONT, T.OPT_ECHO),
        Negotiation(T.WONT, T.OPT_ECHO),  # already off: answering again could start a loop
        Negotiation(T.WILL, T.OPT_ECHO),  # the next password prompt
    )
    do_echo = bytes([T.IAC, T.DO, T.OPT_ECHO])
    dont_echo = bytes([T.IAC, T.DONT, T.OPT_ECHO])
    assert sent == do_echo + dont_echo + do_echo


def test_does_not_answer_a_wont_for_an_option_that_was_never_on():
    assert _negotiate(Negotiation(T.WONT, T.OPT_ECHO)) == b""


def test_withdrawing_the_servers_echo_says_dont_once_and_accepts_it_again_later():
    # When a password prompt times out, the server hears DONT ECHO, so its next WILL ECHO
    # is a fresh request the client answers again.
    conn = MudConnection()
    writer = _FakeWriter()
    conn._writer = writer
    conn._dispatch(Negotiation(T.WILL, T.OPT_ECHO))
    conn.withdraw_remote(T.OPT_ECHO)
    conn.withdraw_remote(T.OPT_ECHO)  # already off: nothing more on the wire
    conn._dispatch(Negotiation(T.WILL, T.OPT_ECHO))
    do_echo = bytes([T.IAC, T.DO, T.OPT_ECHO])
    assert bytes(writer.sent) == do_echo + bytes([T.IAC, T.DONT, T.OPT_ECHO]) + do_echo

