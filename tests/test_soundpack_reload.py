"""Reloading soundpacks in place, without reconnecting the world."""

from __future__ import annotations

from genericmud.app import EngineApp
from genericmud.model.buffer import Line
from genericmud.packs import PackStore
from genericmud.voice.router import VoiceRouter
from tests.helpers import RecordingBackend

_PLUGIN = """<?xml version="1.0" encoding="iso-8859-1"?>
<muclient><plugin name="probe" id="probe">
<script><![CDATA[
local function bump(name)
  local n = tonumber(GetVariable(name) or "0") or 0
  SetVariable(name, tostring(n + 1))
end
function OnPluginInstall() bump("installs") end
function OnPluginConnect() bump("connects") end
function OnPluginDisconnect()
  bump("disconnects")
  SetVariable("disconnect_connected", IsConnected() and "1" or "0")
end
function OnPluginClose() bump("closes") end
]]></script>
</plugin></muclient>
"""


def _install_lua(store, tmp_path, body: str) -> None:
    source = tmp_path / "alerts.lua"
    source.write_text(body, encoding="utf-8")
    store.install(source, world="mud", trust=True)


def _app(store: PackStore) -> tuple[EngineApp, RecordingBackend, list[str]]:
    backend = RecordingBackend()
    sent: list[str] = []
    app = EngineApp(
        VoiceRouter(backend, clock=lambda: 0.0),
        send=sent.append,
        post=[].append,
        packs=store,
        name="mud",
    )
    return app, backend, sent


def _said(backend: RecordingBackend, needle: str) -> bool:
    return any(needle in line for line in backend.spoken)


def test_the_reload_command_reads_changed_packs_without_losing_the_connection(tmp_path):
    store = PackStore(tmp_path / "store")
    _install_lua(store, tmp_path, 'mud.trigger("ping", function() mud.send("old") end)')
    app, backend, sent = _app(store)
    app.on_connect("mud")
    app.engine.set_var("usersetting", "mine")
    app.engine.process_line(Line("ping"))
    assert sent == ["old"]

    store.entry_path("alerts").write_text(
        'mud.trigger("ping", function() mud.send("new") end)', encoding="utf-8"
    )
    assert app._client_command("/reload") is True
    assert app.engine.connected is True
    app.engine.process_line(Line("ping"))
    assert sent == ["old", "new"]
    assert app.engine.get_var("usersetting") == "mine"
    assert _said(backend, "1 soundpack reloaded")


def test_reload_closes_the_old_mushclient_pack_and_connects_the_new_one(tmp_path):
    store = PackStore(tmp_path / "store")
    source = tmp_path / "probe.xml"
    source.write_text(_PLUGIN, encoding="latin-1")
    store.install(source, world="mud", trust=True)
    app, _backend, _sent = _app(store)
    app.on_connect("mud")
    assert app.engine.get_var("installs") == "1"
    assert app.engine.get_var("connects") == "1"

    app._client_command("/reload")

    assert app.engine.get_var("installs") == "2"
    assert app.engine.get_var("connects") == "2"
    assert app.engine.get_var("disconnects") == "1"
    assert app.engine.get_var("closes") == "1"
    # The old pack hears a disconnect, not a live connection it should keep playing on.
    assert app.engine.get_var("disconnect_connected") == "0"


def test_reload_closes_a_vipmud_pack_and_runs_its_connect_hook_again(tmp_path):
    store = PackStore(tmp_path / "store")
    source = tmp_path / "probe.set"
    source.write_text(
        "#alias OnConnect {#say ready}\n#alias OnDisconnect {#say gone}\n",
        encoding="latin-1",
    )
    store.install(source, world="mud", trust=True)
    app, backend, _sent = _app(store)
    app.on_connect("mud")
    backend.spoken.clear()

    app._client_command("/reload")

    assert "gone" in backend.spoken
    assert "ready" in backend.spoken


def test_reload_unloads_a_pack_that_was_disabled_since_it_loaded(tmp_path):
    store = PackStore(tmp_path / "store")
    _install_lua(store, tmp_path, 'mud.trigger("ping", function() mud.send("pong") end)')
    app, backend, sent = _app(store)
    app.on_connect("mud")
    app.engine.process_line(Line("ping"))
    assert sent == ["pong"]

    store.disable("alerts", "mud")
    app._client_command("/reload")
    app.engine.process_line(Line("ping"))

    assert sent == ["pong"]
    assert _said(backend, "No soundpacks are enabled for this world.")

    store.enable("alerts", "mud")
    app._client_command("/reload")
    app.engine.process_line(Line("ping"))

    assert sent == ["pong", "pong"]
    assert _said(backend, "1 soundpack reloaded")


def test_reload_says_why_a_broken_pack_does_not_come_back(tmp_path):
    store = PackStore(tmp_path / "store")
    _install_lua(store, tmp_path, 'mud.trigger("ping", function() mud.send("old") end)')
    app, backend, sent = _app(store)
    app.on_connect("mud")
    app.engine.process_line(Line("ping"))
    assert sent == ["old"]

    store.entry_path("alerts").write_text("this is not lua (((", encoding="utf-8")
    app._client_command("/reload")
    app.engine.process_line(Line("ping"))

    assert sent == ["old"]
    assert app.engine.connected is True
    assert _said(backend, "alerts failed to load")


def test_reload_without_a_soundpack_store_says_so():
    backend = RecordingBackend()
    app = EngineApp(VoiceRouter(backend, clock=lambda: 0.0))

    assert app._client_command("/reload") is True

    assert _said(backend, "no soundpacks to reload")
