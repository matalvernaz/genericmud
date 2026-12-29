"""The native window's wiring of the GMCP handshake, run through the real session methods."""

from __future__ import annotations

import asyncio

import pytest

from genericmud.config.worlds import World
from genericmud.protocol import telnet as T

pytest.importorskip("wx", reason="native session lifecycle requires wxPython")
from tests.test_native_connection import Panel, Writer, _close_panel  # noqa: E402


async def test_the_handshake_declares_the_worlds_extra_gmcp_packages(monkeypatch):
    # The window is what tells the connection where the extra packages come from. Wired to
    # nothing, the handshake still goes out with the standard set alone, and nothing says the
    # world's list was dropped (issue #154).
    declared = asyncio.Event()

    class HandshakeWriter(Writer):
        def write(self, data):
            super().write(data)
            if b"Core.Supports.Set" in data:
                declared.set()

    class OfferingReader:
        offered = False

        async def read(self, size):
            if not self.offered:
                self.offered = True
                return bytes([T.IAC, T.WILL, T.OPT_GMCP])
            await asyncio.Event().wait()

    writer = HandshakeWriter()

    async def open_connection(*args, **kwargs):
        return OfferingReader(), writer

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    panel = Panel(monkeypatch)
    panel.world = World("Test", "mud.example", 4000, gmcp_supports=("Char.Cooldowns", "Game 2"))
    await panel._start()
    try:
        await asyncio.wait_for(declared.wait(), 1)
        assert b'"Char.Cooldowns 1", "Game 2"]' in b"".join(writer.sent)
    finally:
        await _close_panel(panel, monkeypatch)
