"""GMCP (Generic Mud Communication Protocol) messages: reading the MUD's, writing a script's.

GMCP rides telnet option 201. Each subnegotiation payload is a package name
followed by an optional JSON document, e.g. ``Char.Vitals {"hp":42}``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# A GMCP package or message name: dot-separated words, each starting with a letter (Char,
# Char.Cooldowns, Char.Skills.Get). The one rule for names a world file, a pack or a script gives.
PACKAGE_NAME = re.compile(r"\A[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*)*\Z")
# Core is the client's own: Core.Hello says who it is, and Core.Supports decides which data the
# MUD sends at all. A script that sent its own could switch off Char.Vitals or Room for the
# whole session, and things would quietly stop working (issue #154).
_CLIENT_OWNED_PACKAGE = "core"
# The most one message a script sends may weigh. What a client sends is a name and a line or
# two of JSON; the cap is there so a script bug can't push megabytes at the MUD in one call.
MAX_OUTGOING_BYTES = 16 * 1024


class GmcpRefused(ValueError):
    """A GMCP message that can't be sent as written. The text is for the script's author, and
    is spoken as a script error, so it says what to change."""


def is_client_owned(package: str) -> bool:
    """Whether ``package`` is Core or inside it, in any letter case, as servers read names."""
    name = package.casefold()
    return name == _CLIENT_OWNED_PACKAGE or name.startswith(_CLIENT_OWNED_PACKAGE + ".")


def encode_gmcp(package: object, data: object = None) -> bytes:
    """The payload of one message a script sends: the name, then ``data`` as JSON if there is any.

    ``data`` is plain Python (a dict, a list, text, a number, True or False); None sends the name
    alone. Text is sent as a JSON string, quotes and all. Everything outside ASCII is escaped, so
    the message reads the same whatever encoding the MUD uses. Raises GmcpRefused for a name that
    isn't one, a Core message, data JSON can't carry, or a message over the size cap.
    """
    # Text only: a script that passes nil here must not send a message called "None".
    if not isinstance(package, str) or not PACKAGE_NAME.match(package):
        raise GmcpRefused(
            f"mud.send_gmcp needs a GMCP message name such as Char.Skills.Get, not {package!r}"
        )
    if is_client_owned(package):
        raise GmcpRefused(
            f"mud.send_gmcp can't send {package}: genericMud sends the Core messages itself. "
            "To get more data from the MUD, list the packages in gmcp_supports"
        )
    if data is None:
        return package.encode("ascii")
    try:
        body = json.dumps(data, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise GmcpRefused(f"mud.send_gmcp can't send that data with {package}: {error}") from error
    payload = f"{package} {body}".encode("ascii")
    if len(payload) > MAX_OUTGOING_BYTES:
        raise GmcpRefused(
            f"mud.send_gmcp can't send {package}: the message is {len(payload)} bytes, and the "
            f"most one message may be is {MAX_OUTGOING_BYTES}"
        )
    return payload


def link_refusal(connected: bool, gmcp_on: bool) -> str | None:
    """Why no GMCP can go to the MUD right now, or None when it can.

    In words a script can hand straight on to the player, after its own "not sent:".
    """
    if not connected:
        return "the MUD isn't connected"
    if not gmcp_on:
        return "this MUD hasn't switched GMCP on"
    return None


@dataclass(frozen=True)
class GmcpMessage:
    package: str
    data: Any  # parsed JSON (dict/list/scalar) or None when the package has no body


# The package name ends at the first space, or at a line break when one comes first: a few
# servers put the JSON on the next line ("Char.Vitals\n{...}").
_PACKAGE_END = re.compile(r"[ \t\r\n]")


def _utf8(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def parse_gmcp(payload: bytes, decode: Callable[[bytes], str] = _utf8) -> GmcpMessage:
    """Split a payload into package and JSON body. ``decode`` turns the bytes into text:
    GMCP is UTF-8 by spec, but the session can supply a fallback for servers that aren't."""
    # A byte order mark is not part of the package name, though some servers send one.
    text = decode(payload).removeprefix("\ufeff")
    split = _PACKAGE_END.search(text)
    if split is None:
        return GmcpMessage(text.strip(), None)
    package = text[: split.start()].strip()
    body = text[split.end() :].strip()
    if not body:
        return GmcpMessage(package, None)
    try:
        # strict=False lets control characters stand inside strings: IRE games send ANSI colour
        # escapes inside Comm.Channel.Text, and strict JSON refused the whole message, so none
        # of its fields could be read.
        return GmcpMessage(package, json.loads(body, strict=False))
    except json.JSONDecodeError:
        # Tolerate non-conforming servers: keep the raw body rather than drop it.
        return GmcpMessage(package, body)
