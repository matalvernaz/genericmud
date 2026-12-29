"""Asyncio MUD transport: TCP/TLS socket + telnet option negotiation.

Owns the network read loop, feeds bytes through :class:`TelnetParser`, applies a
minimal-but-correct option-negotiation policy (the bits needed to bring up
MCCP/GMCP/MSDP/MSSP/MXP/TTYPE/NAWS against a real MUD), and forwards every
parsed event to a consumer callback. TLS is just an ``ssl`` context passed to
``asyncio.open_connection`` — transparent to everything above this layer.
"""

from __future__ import annotations

import asyncio
import json
import math
import ssl
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from genericmud import __version__
from genericmud.protocol import telnet as T
from genericmud.protocol.charset import ServerTextCodec
from genericmud.protocol.telnet import (
    Event,
    Negotiation,
    Subnegotiation,
    TelnetParser,
)
from genericmud.tls import client_context, put_refusal_in_words

_READ_CHUNK = 4096
CLIENT_NAME = "genericMud"
DEFAULT_COLUMNS = 120
DEFAULT_ROWS = 40
_TTYPE_SEND = 1  # IAC SB TTYPE SEND ... — server requests our terminal type
_TTYPE_IS = 0  # IAC SB TTYPE IS <name> IAC SE — our reply

# MTTS (MUD Terminal Type Standard) capability bits. Only claim what we actually do:
# ANSI/256/truecolour because render/ansi.py parses all three, UTF-8 because that's the
# decode we try first (unless the world is set to another encoding -- see _next_ttype),
# SSL because connect() takes a TLS context. VT100 cursor control, mouse tracking, OSC
# palette, MNES and MSLP are unimplemented, so their bits stay clear.
MTTS_ANSI = 1
MTTS_UTF8 = 4
MTTS_256_COLORS = 8
# The reason this whole handshake matters here: MUDs that honour the screen-reader bit
# suppress ASCII art, maps and progress bars, which is exactly what a self-voicing client
# wants. genericMud is always a screen-reader client, so this bit is never conditional.
MTTS_SCREEN_READER = 64
MTTS_TRUECOLOR = 256
MTTS_SSL = 2048
MTTS_BITS = (
    MTTS_ANSI | MTTS_UTF8 | MTTS_256_COLORS | MTTS_SCREEN_READER | MTTS_TRUECOLOR | MTTS_SSL
)
# MTTS answers successive TTYPE SEND requests with client name, then terminal type, then the
# capability bitvector; repeating the last entry is how a client signals the cycle has ended.
TTYPE_CYCLE = (CLIENT_NAME.upper().encode(), b"ANSI", f"MTTS {MTTS_BITS}".encode())
# The same cycle for a world set to a non-UTF-8 encoding: a server that honours the UTF-8
# bit switches its output to UTF-8, which is exactly what a KOI8-R world can't read.
TTYPE_CYCLE_NO_UTF8 = (
    CLIENT_NAME.upper().encode(), b"ANSI", f"MTTS {MTTS_BITS & ~MTTS_UTF8}".encode()
)

# GMCP packages we ask the server to send. Servers that follow the spec (Aardwolf, the IRE
# MUDs and most Evennia games) stream nothing at all until this arrives, so the parser and
# every consumer above it stay dark without it. Only list packages something here can use:
# Room drives navigation ("where am I", adaptive safe-walk), the rest reach soundpacks via
# dispatch_gmcp. Media packages we can't play are deliberately absent.
GMCP_SUPPORTS = (
    "Char 1",
    "Char.Items 1",
    "Char.Skills 1",
    "Char.Vitals 1",
    "Client.Media 2",
    "Comm.Channel 1",
    "Group 1",
    "Room 1",
)


def extras_beyond_base(extra: Iterable[str]) -> list[str]:
    """``extra`` without the entries whose package the base set already declares.

    A world or a pack can ask the server for packages the base set leaves out (StickMUD's
    Char.Cooldowns, the Game modules), but not downgrade the ones the client needs.
    """
    base_names = {package.split(" ", 1)[0] for package in GMCP_SUPPORTS}
    return [package for package in extra if package.split(" ", 1)[0] not in base_names]


def gmcp_supports_with(extra: Iterable[str]) -> list[str]:
    """The base GMCP packages plus the extra ones asked for, the base winning a name clash.

    The two are declared together in one Core.Supports.Set. ``extra`` is already cleaned by
    config.worlds.normalize_gmcp_supports.
    """
    return [*GMCP_SUPPORTS, *extras_beyond_base(extra)]

# Remote (server-side WILL) options we accept by replying DO.
# MSP carries no subnegotiation of its own — the cues are inline !!SOUND/!!MUSIC tags —
# but spec-compliant servers still gate those tags behind DO MSP, so it has to be here.
# MXP is accepted now that protocol/mxp.py strips every tag. It used to be left out on
# purpose: advertising DO MXP without a parser made servers send markup that reached the
# output as literal "<b>" in the text a blind user was hearing.
# ECHO is how a server hides a password (WILL ECHO) and shows typing again after it
# (WONT ECHO). Refusing it made servers that track option state (FluffOS, via libtelnet)
# count echo as never on, so they never sent the WONT and the client thought every later
# command was a password. Accepting it is what MUSHclient does.
_ACCEPT_REMOTE = frozenset(
    {T.OPT_MCCP2, T.OPT_GMCP, T.OPT_MSDP, T.OPT_MSSP, T.OPT_MSP, T.OPT_MXP, T.OPT_EOR,
     T.OPT_SGA, T.OPT_ECHO}
)
# Local (our-side) options we offer by replying WILL when the server says DO.
_ENABLE_LOCAL = frozenset({T.OPT_TTYPE, T.OPT_NAWS})

# A server-initiated close (the read loop hits EOF) is indistinguishable from a network
# drop, so a logout the player asked for would otherwise auto-reconnect. We treat the link
# as deliberately closed when one of these commands was sent just before it dropped.
DEFAULT_QUIT_COMMANDS = frozenset({"quit", "qq", "logout", "rent"})
_QUIT_GRACE_SECONDS = 30.0  # a quit older than this no longer suppresses reconnect


@dataclass
class ReconnectPolicy:
    """Backoff or fixed-interval schedule for auto-reconnect."""

    base_delay: float = 1.0
    max_delay: float = 30.0
    max_attempts: int = 6  # 0 = retry forever
    fixed_interval: float | None = None  # native connection settings; None keeps backoff

    def delay_for(self, attempt: int) -> float | None:
        """Seconds to wait before ``attempt`` (1-based), or None once exhausted."""
        if self.max_attempts and attempt > self.max_attempts:
            return None
        if self.fixed_interval is not None:
            return self.fixed_interval
        if self.base_delay == 0:
            return min(self.max_delay, 0.0)
        try:
            delay = math.ldexp(self.base_delay, attempt - 1)
        except OverflowError:
            # The exponential delay (or its exponent) has outgrown a float, past the cap.
            return self.max_delay
        return min(self.max_delay, delay)


class MudConnection:
    """A single live connection to a MUD server.

    Pass ``on_event`` to receive every :class:`Event` in stream order. Option
    negotiation is handled internally before forwarding, so consumers see a
    clean data/GMCP/MSDP/MXP/MSP event stream.
    """

    def __init__(self, on_event: Callable[[Event], None] | None = None) -> None:
        self._on_event = on_event
        self._parser = TelnetParser()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._handshakes: set[asyncio.Task] = set()  # connect() callers waiting on the network
        self._reconnect_task: asyncio.Task[None] | None = None  # the backoff loop, once started
        # Why the attempt that handed over to the backoff loop failed, said in its first status.
        self._reconnect_detail = ""
        self._remote_enabled: set[int] = set()
        self._local_enabled: set[int] = set()
        self._ttype_cycle = 0  # position in TTYPE_CYCLE; per-connection, reset in connect()
        # Auto-reconnect (off by default; the UI enables it and wires on_status).
        self.auto_reconnect = False
        self.reconnect_policy = ReconnectPolicy()
        self.on_status: Callable[[str], None] | None = None
        self._closing = False  # intentional/terminal stop; only a manual connect clears it
        # Quit commands seen on this connection suppress reconnect on the close that follows.
        self.quit_commands = set(DEFAULT_QUIT_COMMANDS)
        self._quit_sent_at: float | None = None  # monotonic time of the last quit command
        self._server_closing = False  # the server announced a deliberate close (see below)
        self._target: tuple[str, int, bool, ssl.SSLContext | None] | None = None
        # Asked before each automatic reconnect where to dial; set by the window, which is what
        # knows the world. It must outlive a connect, so it lives here, not in connect().
        self._target_provider: Callable[[], tuple[str, int, bool] | None] | None = None
        self._dispatch_fault_seen = False  # speak the first consumer fault, then stay quiet
        # The world's text codec (the UI shares the engine's, so commands go out in the
        # encoding the output is read in). None = UTF-8, as before per-world encodings.
        self.text_codec: ServerTextCodec | None = None
        # Asked at each handshake for the extra GMCP packages to declare on top of
        # GMCP_SUPPORTS, so a reconnect declares what the session wants by then: a pack added
        # since asks for its own. Nothing extra until the window wires it, and in web mode,
        # which has no world file to keep a list or a pack for.
        self.gmcp_extras: Callable[[], Iterable[str]] = tuple

    @property
    def parser(self) -> TelnetParser:
        return self._parser

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    @property
    def connecting(self) -> bool:
        """A connection is pending, or its old read loop is still being stopped.

        Calling connect() in either state opens a second socket. The two read loops then read
        whichever socket is newest, tear down each other's, and restart the backoff without
        end, so anything that offers to connect has to check this first.
        """
        if (self._read_task is not None and not self._read_task.done()
                and (self._closing or self._writer is not None and self._writer.is_closing())):
            return True  # the cancelled reader must finish before a new socket can replace it
        if self._handshakes:
            return True
        return self._reconnect_task is not None and not self._reconnect_task.done()

    async def connect(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._closing = False
        self._quit_sent_at = None  # a prior session's quit must not suppress this one's drops
        self._server_closing = False
        self._target = (host, port, tls, ssl_context)
        # A reconnect reuses this object, so every connection must start from clean protocol
        # state. Otherwise the previous link's MCCP (zlib) stream stays "active" and the new
        # server's plaintext greeting is fed through a dead decompressor -> protocol error and a
        # terminal drop; and the still-"enabled" option sets suppress the DO replies that re-arm
        # GMCP/MSDP, so OOB soundpack cues silently stop after a reconnect.
        self._parser = TelnetParser()
        self._remote_enabled.clear()
        self._local_enabled.clear()
        self._ttype_cycle = 0  # else a reconnect answers the first SEND with the MTTS bits
        ctx: ssl.SSLContext | None = None
        if tls or ssl_context is not None:
            ctx = ssl_context or client_context()
        task = asyncio.current_task()
        assert task is not None
        cancellations = task.cancelling()
        self._handshakes.add(task)
        try:
            reader, writer = await asyncio.open_connection(host, port, ssl=ctx)
        except OSError as error:
            put_refusal_in_words(error)
            if self._closing or task.cancelling() > cancellations:
                return  # a handshake that fails after cancellation is no longer reportable
            raise
        finally:
            self._handshakes.discard(task)
        if self._closing or task.cancelling() > cancellations:
            # A network operation may finish despite cancellation. Drop its late socket
            # instead of going live behind the user who just disconnected.
            writer.close()
            return
        self._reader, self._writer = reader, writer
        self._read_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        assert self._reader is not None
        protocol_error: str | None = None
        try:
            while True:
                raw = await self._reader.read(_READ_CHUNK)
                if not raw:
                    break
                try:
                    events = self._parser.receive(raw)
                except Exception as exc:  # noqa: BLE001 - hostile/malformed stream (bomb, no-SE flood)
                    # A parse failure means the parser state is now unreliable AND reconnecting
                    # would hit the same bytes, so stop and DON'T auto-reconnect. Tell the user --
                    # for a blind user, silence here is worse than the disconnect itself.
                    protocol_error = f"{type(exc).__name__}: {exc}"
                    break
                for event in events:
                    try:
                        self._dispatch(event)
                    except Exception as exc:  # noqa: BLE001 - one bad event mustn't drop the session
                        # Consumer/parser-of-payload fault (e.g. a malformed OOB payload). Keep the
                        # connection up and surface it once, rather than dying or spamming.
                        if not self._dispatch_fault_seen:
                            self._dispatch_fault_seen = True
                            self._status(f"error handling server data: {type(exc).__name__}")
        except (OSError, asyncio.IncompleteReadError):
            pass  # a network drop (TimeoutError/ConnectionReset are OSErrors): reconnect below
        finally:
            self._teardown()
            closing = self._closing  # UI close already announced itself; server logout hasn't
            if self._server_closing or (
                self._quit_sent_at is not None
                and time.monotonic() - self._quit_sent_at <= _QUIT_GRACE_SECONDS
            ):
                self._closing = True  # don't revive a completed logout when settings change
            if protocol_error is not None:
                self._closing = True  # only a manual reconnect may retry an unreadable stream
                self._status(f"protocol error, disconnected: {protocol_error}")
            elif self._should_reconnect():
                self.start_reconnect()
            elif not closing:
                # A drop we won't reconnect (quit/auto_reconnect off); confirm it to the user.
                # A user-initiated close() stays quiet -- the UI already announced it.
                self._status("disconnected")

    def _dispatch(self, event: Event) -> None:
        if isinstance(event, Negotiation):
            self._handle_negotiation(event)
        elif isinstance(event, Subnegotiation):
            self._handle_subnegotiation(event)
        if self._on_event is not None:
            self._on_event(event)

    def _handle_negotiation(self, neg: Negotiation) -> None:
        cmd, opt = neg.command, neg.option
        if cmd == T.WILL:
            if opt in _ACCEPT_REMOTE and opt not in self._remote_enabled:
                self._remote_enabled.add(opt)
                self._send_command(T.DO, opt)
                if opt == T.OPT_GMCP:
                    self._send_gmcp_handshake()
            elif opt not in _ACCEPT_REMOTE:
                self._send_command(T.DONT, opt)
        elif cmd == T.DO:
            if opt in _ENABLE_LOCAL and opt not in self._local_enabled:
                self._local_enabled.add(opt)
                self._send_command(T.WILL, opt)
                if opt == T.OPT_NAWS:
                    self._send_naws(DEFAULT_COLUMNS, DEFAULT_ROWS)
            elif opt not in _ENABLE_LOCAL:
                self._send_command(T.WONT, opt)
        elif cmd == T.WONT:
            if opt in self._remote_enabled:
                # Acknowledge, or a state-tracking server waits for the DONT forever and
                # never offers the option again (no WILL ECHO for the next password).
                self._remote_enabled.discard(opt)
                self._send_command(T.DONT, opt)
        elif cmd == T.DONT:
            self._local_enabled.discard(opt)
            if opt == T.OPT_TTYPE:
                # A copyover is announced with DONT TTYPE, and the spec has the client reset
                # its TTYPE state, not just drop the option. Without this the first SEND after
                # the hotboot answers with the capability bitvector, which the server files as
                # our client *name* -- so the screen-reader bit is never parsed and any server
                # that strips ASCII art and progress bars for us stops doing it, silently, for
                # the rest of the session. Same hazard connect() already guards for reconnects.
                self._ttype_cycle = 0

    def _handle_subnegotiation(self, sub: Subnegotiation) -> None:
        # The server asks for our terminal type; answer the next step of the MTTS cycle.
        if sub.option == T.OPT_TTYPE and sub.payload[:1] == bytes([_TTYPE_SEND]):
            self.send_subnegotiation(T.OPT_TTYPE, bytes([_TTYPE_IS]) + self._next_ttype())

    def _next_ttype(self) -> bytes:
        """The MTTS response for this SEND. Once the cycle is exhausted every further
        SEND repeats the last entry, which is the standard's end-of-cycle signal."""
        utf8 = self.text_codec is None or self.text_codec.advertises_utf8
        cycle = TTYPE_CYCLE if utf8 else TTYPE_CYCLE_NO_UTF8
        reply = cycle[min(self._ttype_cycle, len(cycle) - 1)]
        self._ttype_cycle += 1
        return reply

    # --- outbound helpers ---

    def _raw_write(self, data: bytes) -> None:
        if self._writer is None:
            raise ConnectionError("not connected")
        self._writer.write(data)

    def _send_command(self, command: int, option: int) -> None:
        self._raw_write(bytes([T.IAC, command, option]))

    def withdraw_remote(self, option: int) -> None:
        """Tell the server to turn off an option it has on (DONT), and forget it was on.

        Forgetting matters as much as saying it: the server's next WILL is then answered
        as a fresh request instead of ignored as a repeat.
        """
        if option not in self._remote_enabled:
            return
        self._remote_enabled.discard(option)
        try:
            self._send_command(T.DONT, option)
        except ConnectionError:
            pass  # the link is gone, and the option with it

    def send_subnegotiation(self, option: int, payload: bytes) -> None:
        """Send ``IAC SB <option> <payload> IAC SE`` with payload IAC-escaped."""
        self._raw_write(T.subnegotiation(option, payload))

    def send_packet(self, data: bytes) -> None:
        """Send a pre-framed telnet packet verbatim (MUSHclient ``SendPkt`` semantics:
        the caller built the full IAC framing itself, e.g. an MSDP REPORT)."""
        self._raw_write(data)

    def _send_gmcp_handshake(self) -> None:
        hello = json.dumps({"client": CLIENT_NAME, "version": __version__})
        self.send_subnegotiation(T.OPT_GMCP, b"Core.Hello " + hello.encode())
        packages = gmcp_supports_with(self.gmcp_extras())
        self.send_subnegotiation(
            T.OPT_GMCP, b"Core.Supports.Set " + json.dumps(packages).encode()
        )

    def _send_naws(self, columns: int, rows: int) -> None:
        payload = bytes([columns >> 8, columns & 0xFF, rows >> 8, rows & 0xFF])
        self.send_subnegotiation(T.OPT_NAWS, payload)

    def send_line(self, text: str) -> None:
        """Send a user command line (CRLF-terminated, IAC-escaped).

        Escaping comes after encoding on purpose: 0xFF is a letter in several legacy
        encodings (Windows-1251's я), and it has to reach the server doubled or the server
        reads the rest of the command as a telnet control sequence.
        """
        if self.text_codec is not None:
            encoded = self.text_codec.encode(text)
        else:
            encoded = text.encode("utf-8", errors="replace")
        data = encoded.replace(bytes([T.IAC]), bytes([T.IAC, T.IAC]))
        self._raw_write(data + b"\r\n")
        if text.strip().lower() in self.quit_commands:
            self._quit_sent_at = time.monotonic()  # the close that follows is intentional

    def request_close(self) -> asyncio.Task[None]:
        """Mark an intentional close now, before asynchronous cleanup gets its turn."""
        self._closing = True
        return asyncio.create_task(self.close())

    async def close(self) -> None:
        """Deliberately disconnect; this suppresses auto-reconnect."""
        self._closing = True
        # A handshake belongs to its connect() caller (startup, manual reconnect or the
        # backoff task). Cancel and drain each owner once, without cancelling ourselves.
        tasks = self._handshakes | {self._read_task, self._reconnect_task}
        tasks.discard(None)
        tasks.discard(asyncio.current_task())
        for task in tasks:
            task.cancel()
        self._teardown()
        await asyncio.gather(*tasks, return_exceptions=True)

    def peer_address(self) -> str:
        """The IP address this connection reached, or "" while it isn't connected."""
        if self._writer is None:
            return ""
        peer = self._writer.get_extra_info("peername")
        return str(peer[0]) if peer else ""

    def _teardown(self) -> None:
        if self._writer is not None and not self._writer.is_closing():
            self._writer.close()
        self._writer = None
        self._reader = None

    def suppress_reconnect(self) -> None:
        """The server announced it is closing this link on purpose (GMCP ``Core.Goodbye``:
        a kick, a ban, a shutdown, a duplicate login). The drop that follows is
        indistinguishable from a network failure, so without this the backoff loop
        reconnects straight into whatever just rejected us."""
        self._server_closing = True

    def _should_reconnect(self) -> bool:
        if not self.auto_reconnect or self._closing or self._server_closing:
            return False
        if self._quit_sent_at is not None:
            return time.monotonic() - self._quit_sent_at > _QUIT_GRACE_SECONDS
        return True

    def _status(self, message: str) -> None:
        if self.on_status is not None:
            self.on_status(message)

    def configure_reconnect(self, enabled: bool, interval: int) -> None:
        """Apply native settings on the loop thread, without stopping a live/manual connection."""
        if type(interval) is not int or not 1 <= interval <= 300:
            raise ValueError("reconnect interval must be an integer from 1 to 300")
        self.auto_reconnect = enabled
        self.reconnect_policy = ReconnectPolicy(max_attempts=0, fixed_interval=interval)
        if not enabled:
            if self._reconnect_task is not None and not self.connected:
                self._reconnect_task.cancel()  # interrupts both sleep and automatic handshake
        else:
            self.start_reconnect()

    def start_reconnect(self, detail: str = "") -> bool:
        """Start one recovery task for this target, unless stopped or already busy.

        ``detail`` is why the connect that came before failed. The loop's first status carries
        it, because that status is what is spoken: said separately, it would be cut off by it.
        """
        if (self._target is None or not self._should_reconnect()
                or self.connected or self.connecting):
            return False
        if (self._read_task is not None and not self._read_task.done()
                and self._read_task is not asyncio.current_task()):
            return False
        self._reconnect_detail = detail
        task = asyncio.create_task(self._reconnect_loop())
        self._reconnect_task = task
        task.add_done_callback(self._reconnect_finished)
        return True

    def _reconnect_finished(self, task: asyncio.Task[None]) -> None:
        if self._reconnect_task is not task:
            return
        self._reconnect_task = None
        if task.cancelling() and not self._closing:
            if self.auto_reconnect:
                # Off then On while cancellation was still draining: resume only once done.
                self.start_reconnect()
            elif not self.connected and not self._handshakes:
                self._status("disconnected")

    def set_target_provider(
        self, provider: Callable[[], tuple[str, int, bool] | None]
    ) -> None:
        """Ask this before each automatic reconnect where to dial, or None to keep the target.

        A world can be edited while a link is up, and the drop that follows was nobody's
        decision: without this the backoff loop redials the address it last connected to, and
        the edit waits for a reconnect the player has to ask for.
        """
        self._target_provider = provider

    def _provided_target(self) -> tuple[str, int, bool] | None:
        """What the provider says, if anything. A fault here must not stop a reconnect."""
        if self._target_provider is None:
            return None
        try:
            return self._target_provider()
        except Exception:  # noqa: BLE001 - a broken provider is not a reason to stay offline
            return None

    async def _reconnect_loop(self) -> None:
        assert self._target is not None
        host, port, tls, ssl_context = self._target
        attempt = 1
        reason = "connection unavailable" if self._read_task is None else "connection lost"
        detail = self._reconnect_detail
        if detail:
            # A typo in the host or a refused certificate would otherwise retry for ever
            # with nobody told why.
            reason = f"{reason}: {detail}"
        last_delay = None
        while not self._closing and not asyncio.current_task().cancelling():
            delay = self.reconnect_policy.delay_for(attempt)
            if delay is None:
                self._status("reconnect failed; giving up")
                return
            if self.reconnect_policy.fixed_interval is None:
                self._status(f"{reason}; reconnecting in {int(delay)}s (attempt {attempt})")
            elif delay != last_delay:
                self._status(f"{reason}; reconnecting every {int(delay)}s")
                last_delay = delay
            await asyncio.sleep(delay)
            if self._closing:  # user disconnected during the backoff wait
                return
            provided = self._provided_target()
            if provided is not None:
                host, port, tls, ssl_context = (*provided, None)
            try:
                await self.connect(host, port, tls=tls, ssl_context=ssl_context)
            except OSError as error:
                attempt += 1
                # A reason other than the one last said is news too: a MUD that comes back up
                # refusing connections, or a host name that stops resolving. The next round's
                # status says it; the same reason again says nothing.
                failure = str(error) or type(error).__name__
                if failure != detail:
                    detail = failure
                    reason = f"connection unavailable: {detail}"
                    last_delay = None
                continue
            if self._closing or not self.connected or asyncio.current_task().cancelling():
                # A cancelled handshake may still return; connect() drops its late socket.
                return
            self._status("reconnected")
            return
