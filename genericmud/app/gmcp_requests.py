"""The extra GMCP packages this session asks the MUD for: the world's own, and its pack's."""

from __future__ import annotations

import json

from genericmud.config.worlds import normalize_gmcp_supports
from genericmud.packs import mud_pack
from genericmud.protocol import telnet as T
from genericmud.protocol.gmcp import link_refusal
from genericmud.transport.connection import extras_beyond_base


class GmcpRequestsMixin:
    """The extra GMCP packages this session asks the MUD for: the world's own, and its pack's.

    A MUD sends only the packages a client declares. The connection declares them in its
    handshake, and asks handshake_gmcp_supports() what to add to the standard set; a pack that
    arrives after that asks for its own with request_new_gmcp_packages().

    Part of EngineApp (engine_app.py). The two attributes start here, as class defaults, and
    are only ever replaced whole.

    Writes: _gmcp_asked, world_gmcp_supports.

    Reads: _diag, _mud_pack_rules_runner, engine, sink.

    Calls: mud_packs (mud_pack_world_dir).
    """

    # The world's own gmcp_supports list, as it stood when the tab opened. Set by the window.
    world_gmcp_supports: tuple[str, ...] = ()
    # The names of the extra packages the MUD has been asked for on this socket.
    _gmcp_asked: frozenset[str] = frozenset()

    def wanted_gmcp_supports(self) -> list[str]:
        """The extra packages to ask for now: the world's own list, then its loaded pack's.

        Cleaned as one list, so the cap covers both, a package named twice is asked for once
        (the world's version wins), and a package the client declares itself is left out.
        """
        wanted = list(self.world_gmcp_supports)
        world_dir = self.mud_pack_world_dir()
        if world_dir is not None and self._mud_pack_rules_runner is not None:
            wanted.extend(mud_pack.gmcp_supports(world_dir))
        return extras_beyond_base(normalize_gmcp_supports(wanted))

    def handshake_gmcp_supports(self) -> list[str]:
        """What the connection's handshake declares beyond the standard set, noted as asked."""
        wanted = self.wanted_gmcp_supports()
        self._gmcp_asked = frozenset(_names(wanted))
        return wanted

    def request_new_gmcp_packages(self) -> None:
        """Ask the MUD for the packages a pack that just loaded needs and nobody asked for yet.

        Without this a pack the player adds or turns on while connected would load, wait for
        data the MUD was never asked to send, and do nothing until the next connect. Before
        the handshake there is nothing to do here: it declares everything wanted.
        """
        if link_refusal(self.engine.connected, self.engine.gmcp_on) is not None:
            return
        wanted = self.wanted_gmcp_supports()
        new = [entry for entry in wanted if _name(entry) not in self._gmcp_asked]
        if not new:
            return
        self._gmcp_asked = self._gmcp_asked | frozenset(_names(new))
        payload = b"Core.Supports.Add " + json.dumps(new).encode("ascii")
        self.sink.send_packet(T.subnegotiation(T.OPT_GMCP, payload))
        if self._diag is not None:
            self._diag.event("gmcp.supports_added", packages=" ".join(new))


def _name(entry: str) -> str:
    """The package name of a cleaned entry such as "Char.Cooldowns 1"."""
    return entry.split(" ", 1)[0]


def _names(entries: list[str]) -> list[str]:
    return [_name(entry) for entry in entries]
