"""Pack manifest inference + PackStore install/enable/uninstall lifecycle."""

from __future__ import annotations

import json
import zipfile

import pytest

from genericmud.packs import (
    PackError,
    PackExists,
    PackStore,
    UnknownDialect,
    UnknownPack,
    infer_manifest,
    load_manifest,
    slugify,
)


def _bare_pack(tmp_path, name="hunting.lua", body='mud.send("look")'):
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def _manifest_pack(tmp_path):
    """A directory pack with an explicit pack.toml + a .set entry."""
    pack = tmp_path / "cosmic_src"
    pack.mkdir()
    (pack / "pack.toml").write_text(
        'name = "Cosmic Rage Immersion"\n'
        'version = "2.0"\n'
        'dialect = "vipmud"\n'
        'entry = "cosmic.set"\n'
        'worlds = ["cosmicrage.com"]\n',
        encoding="utf-8",
    )
    (pack / "cosmic.set").write_text("#alias hi {say hello}", encoding="utf-8")
    return pack


def test_slugify():
    assert slugify("Cosmic Rage Immersion!") == "cosmic-rage-immersion"
    assert slugify("   ") == "pack"


def test_infer_manifest_by_extension(tmp_path):
    m = infer_manifest(_bare_pack(tmp_path, "Hunting Helper.lua"))
    assert m.dialect == "lua"
    assert m.id == "hunting-helper"
    assert m.entry == "Hunting Helper.lua"


def test_infer_manifest_unknown_extension(tmp_path):
    with pytest.raises(UnknownDialect):
        infer_manifest(_bare_pack(tmp_path, "notes.txt", "x"))


def test_load_manifest_reads_pack_toml(tmp_path):
    m = load_manifest(_manifest_pack(tmp_path))
    assert m.dialect == "vipmud"
    assert m.name == "Cosmic Rage Immersion"
    assert m.version == "2.0"
    assert m.worlds == ("cosmicrage.com",)


def test_load_manifest_ambiguous_dir_without_toml(tmp_path):
    pack = tmp_path / "ambiguous"
    pack.mkdir()
    (pack / "a.lua").write_text("", encoding="utf-8")
    (pack / "b.lua").write_text("", encoding="utf-8")
    with pytest.raises(UnknownDialect):
        load_manifest(pack)


def test_install_bare_file_copies_and_indexes(tmp_path):
    store = PackStore(tmp_path / "store")
    manifest = store.install(_bare_pack(tmp_path, "hunting.lua"))
    assert manifest.id == "hunting"
    assert store.entry_path("hunting").read_text(encoding="utf-8") == 'mud.send("look")'
    assert [m.id for m in store.installed()] == ["hunting"]


def test_install_directory_pack_with_manifest(tmp_path):
    store = PackStore(tmp_path / "store")
    manifest = store.install(_manifest_pack(tmp_path))
    assert manifest.id == "cosmic-rage-immersion"
    assert store.entry_path(manifest.id).name == "cosmic.set"
    assert (store.pack_dir(manifest.id) / "pack.toml").is_file()  # content copied verbatim


def test_reinstall_requires_replace(tmp_path):
    store = PackStore(tmp_path / "store")
    src = _bare_pack(tmp_path, "hunting.lua")
    store.install(src)
    with pytest.raises(PackExists):
        store.install(src)
    src.write_text('mud.send("score")', encoding="utf-8")
    store.install(src, replace=True)  # update in place
    assert store.entry_path("hunting").read_text(encoding="utf-8") == 'mud.send("score")'
    assert len(store.installed()) == 1


def test_failed_replacement_copy_preserves_the_installed_pack(tmp_path, monkeypatch):
    store = PackStore(tmp_path / "store")
    src = _bare_pack(tmp_path, "hunting.lua", 'mud.send("old")')
    store.install(src)
    src.write_text('mud.send("new")', encoding="utf-8")

    def fail_copy(_source, _destination):
        raise OSError("disk full")

    monkeypatch.setattr("genericmud.packs.store.shutil.copy2", fail_copy)
    with pytest.raises(OSError, match="disk full"):
        store.install(src, replace=True)

    assert store.entry_path("hunting").read_text(encoding="utf-8") == 'mud.send("old")'


def test_failed_replacement_index_write_rolls_back_content(tmp_path, monkeypatch):
    store = PackStore(tmp_path / "store")
    src = _bare_pack(tmp_path, "hunting.lua", 'mud.send("old")')
    store.install(src)
    src.write_text('mud.send("new")', encoding="utf-8")

    def fail_index(_data):
        raise OSError("index locked")

    monkeypatch.setattr(store, "_save_index", fail_index)
    with pytest.raises(OSError, match="index locked"):
        store.install(src, replace=True)

    assert store.entry_path("hunting").read_text(encoding="utf-8") == 'mud.send("old")'


def test_enable_disable_is_per_world(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "hunting.lua"))
    store.enable("hunting", "aardwolf")
    assert store.is_enabled("hunting", "aardwolf")
    assert not store.is_enabled("hunting", "cosmicrage")  # isolation
    assert [m.id for m in store.enabled("aardwolf")] == ["hunting"]
    assert store.enabled("cosmicrage") == []
    store.disable("hunting", "aardwolf")
    assert not store.is_enabled("hunting", "aardwolf")


def test_enabled_preserves_install_order(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "alpha.lua"), world="mud")
    store.install(_bare_pack(tmp_path, "beta.lua"), world="mud")
    assert [m.id for m in store.enabled("mud")] == ["alpha", "beta"]


def test_uninstall_removes_content_index_and_enablement(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "hunting.lua"), world="aardwolf")
    store.uninstall("hunting")
    assert store.installed() == []
    assert not store.pack_dir("hunting").exists()
    assert store.enabled("aardwolf") == []  # dropped from the world's enable list
    with pytest.raises(UnknownPack):
        store.manifest("hunting")


def test_install_from_zip_with_wrapper_dir(tmp_path):
    src = tmp_path / "Cosmic"
    src.mkdir()
    (src / "pack.toml").write_text(
        'name = "Cosmic"\ndialect = "lua"\nentry = "cosmic.lua"\n', encoding="utf-8"
    )
    (src / "cosmic.lua").write_text('mud.send("hi")', encoding="utf-8")
    zip_path = tmp_path / "cosmic.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:  # laid out as Cosmic/<files>
        archive.write(src / "pack.toml", "Cosmic/pack.toml")
        archive.write(src / "cosmic.lua", "Cosmic/cosmic.lua")

    store = PackStore(tmp_path / "store")
    manifest = store.install(zip_path, world="mud")
    assert manifest.id == "cosmic"
    assert store.entry_path("cosmic").read_text(encoding="utf-8") == 'mud.send("hi")'
    assert store.is_enabled("cosmic", "mud")


def test_install_from_flat_zip_single_script(tmp_path):
    script = tmp_path / "hunt.lua"
    script.write_text('mud.send("look")', encoding="utf-8")
    zip_path = tmp_path / "hunt.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.write(script, "hunt.lua")  # flat: script at the archive root

    manifest = PackStore(tmp_path / "store").install(zip_path)
    assert manifest.id == "hunt"


def test_install_bad_zip_raises_packerror(tmp_path):
    bad = tmp_path / "broken.zip"
    bad.write_text("not actually a zip", encoding="utf-8")
    with pytest.raises(PackError):
        PackStore(tmp_path / "store").install(bad)


def test_enable_unknown_pack_raises(tmp_path):
    store = PackStore(tmp_path / "store")
    with pytest.raises(UnknownPack):
        store.enable("ghost", "mud")


def test_state_persists_across_store_instances(tmp_path):
    root = tmp_path / "store"
    PackStore(root).install(_bare_pack(tmp_path, "hunting.lua"), world="mud")
    reopened = PackStore(root)
    assert [m.id for m in reopened.enabled("mud")] == ["hunting"]
    # index.json is human-readable JSON, not a pickle
    assert "hunting" in json.loads((root / "index.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("filename", ("index.json", "worlds.json", "trust.json"))
def test_corrupt_store_state_degrades_to_empty_instead_of_crashing(tmp_path, filename):
    root = tmp_path / "store"
    root.mkdir()
    (root / filename).write_text("{not valid json", encoding="utf-8")
    store = PackStore(root)

    assert store.installed() == []
    assert store.enabled("mud") == []
    assert store.is_trusted("pack") is False


def test_malformed_store_rows_are_ignored_without_losing_valid_rows(tmp_path):
    root = tmp_path / "store"
    store = PackStore(root)
    store.install(_bare_pack(tmp_path, "hunting.lua"))
    (root / "index.json").write_text(
        json.dumps(
            {
                "hunting": store.manifest("hunting").to_dict(),
                "broken": 7,
                "wrong-key": {
                    **store.manifest("hunting").to_dict(),
                    "id": "different-key",
                },
            }
        ),
        encoding="utf-8",
    )
    (root / "worlds.json").write_text(
        json.dumps({"mud": ["hunting", 7], "broken": 7}),
        encoding="utf-8",
    )
    (root / "trust.json").write_text(
        json.dumps({"trusted": "hunting"}),
        encoding="utf-8",
    )

    assert [manifest.id for manifest in store.installed()] == ["hunting"]
    assert [manifest.id for manifest in store.enabled("mud")] == ["hunting"]
    assert store.enabled("broken") == []
    assert store.is_trusted("hunting") is False


def test_install_is_untrusted_by_default(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "hunting.lua"))
    assert store.is_trusted("hunting") is False


def test_install_with_trust_flag(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "hunting.lua"), trust=True)
    assert store.is_trusted("hunting") is True


def test_trust_and_untrust_roundtrip(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "hunting.lua"))
    store.trust("hunting")
    assert store.is_trusted("hunting")
    store.untrust("hunting")
    assert not store.is_trusted("hunting")


def test_trust_unknown_pack_raises(tmp_path):
    with pytest.raises(UnknownPack):
        PackStore(tmp_path / "store").trust("ghost")


def test_uninstall_clears_trust(tmp_path):
    store = PackStore(tmp_path / "store")
    store.install(_bare_pack(tmp_path, "hunting.lua"), trust=True)
    store.uninstall("hunting")
    store.install(_bare_pack(tmp_path, "hunting.lua"))  # reinstall
    assert not store.is_trusted("hunting")  # trust didn't linger after uninstall


# --- #4: trust does not survive a remote content replacement over cleartext http ---


def _mush(tmp_path):
    pack = tmp_path / "mush"
    pack.mkdir()
    (pack / "main.xml").write_text("<muclient></muclient>", encoding="utf-8")
    return pack


def test_replacing_trusted_mushclient_over_http_drops_trust(tmp_path):
    store = PackStore(tmp_path / "store")
    pack = _mush(tmp_path)
    m = store.install(pack, entry="main.xml", origin="http://packs.example/x.zip")
    store.trust(m.id)
    store.install(pack, entry="main.xml", replace=True, origin="http://packs.example/x.zip")
    assert not store.is_trusted(m.id)  # cleartext replace of code-exec content -> must re-vouch


def test_failed_trust_revoke_does_not_replace_cleartext_code(tmp_path, monkeypatch):
    store = PackStore(tmp_path / "store")
    pack = _mush(tmp_path)
    (pack / "main.xml").write_text("<muclient>old</muclient>", encoding="utf-8")
    manifest = store.install(
        pack,
        entry="main.xml",
        origin="http://packs.example/x.zip",
        trust=True,
    )
    (pack / "main.xml").write_text("<muclient>new</muclient>", encoding="utf-8")

    def fail_trust(_trusted):
        raise OSError("trust locked")

    monkeypatch.setattr(store, "_save_trust", fail_trust)
    with pytest.raises(OSError, match="trust locked"):
        store.install(
            pack,
            entry="main.xml",
            replace=True,
            origin="http://packs.example/x.zip",
        )

    assert store.entry_path(manifest.id).read_text(encoding="utf-8") == "<muclient>old</muclient>"


def test_replacing_trusted_mushclient_over_https_keeps_trust(tmp_path):
    store = PackStore(tmp_path / "store")
    pack = _mush(tmp_path)
    m = store.install(pack, entry="main.xml", origin="https://packs.example/x.zip")
    store.trust(m.id)
    store.install(pack, entry="main.xml", replace=True, origin="https://packs.example/x.zip")
    assert store.is_trusted(m.id)  # authenticated channel: routine updates keep trust


def test_replacing_trusted_vipmud_over_http_keeps_trust(tmp_path):
    store = PackStore(tmp_path / "store")
    pack = tmp_path / "vip"
    pack.mkdir()
    (pack / "main.set").write_text("#TRIGGER hi {#say hi}", encoding="utf-8")
    m = store.install(pack, entry="main.set", origin="http://packs.example/x.zip")
    store.trust(m.id)
    store.install(pack, entry="main.set", replace=True, origin="http://packs.example/x.zip")
    assert store.is_trusted(m.id)  # sandboxed dialect: replacement can't grant new capability


# --- a pack's id never lands on the player's own rules ---
# The engine files a pack's rules under its id, and the player's own under "user" and
# "user-rule-script". A pack under one of those would have its rules dropped when the player's
# rules reload, and switched by a world script's EnableTriggerGroup, so the store refuses the name
# and says why, and the loader won't run a pack installed under one before that.


def test_a_bare_script_called_user_is_refused_with_the_reason(tmp_path):
    store = PackStore(tmp_path / "store")
    with pytest.raises(PackError, match="keeps for your own rules"):
        store.install(_bare_pack(tmp_path, "user.lua"))
    assert store.installed() == []


def test_a_pack_toml_that_asks_for_the_players_id_is_refused(tmp_path):
    pack = tmp_path / "rules_src"
    pack.mkdir()
    (pack / "pack.toml").write_text(
        'id = "user-rule-script"\nname = "Rules"\ndialect = "lua"\nentry = "main.lua"\n',
        encoding="utf-8",
    )
    (pack / "main.lua").write_text('mud.send("look")', encoding="utf-8")
    store = PackStore(tmp_path / "store")
    with pytest.raises(PackError, match="user-rule-script"):
        store.install(pack)


def test_registering_synced_content_under_the_players_id_is_refused(tmp_path):
    # The curated packs are synced into packs/<id> and then registered, the other way into the
    # index; it refuses the same names install does.
    store = PackStore(tmp_path / "store")
    synced = store.pack_dir("user")
    synced.mkdir(parents=True)
    (synced / "main.lua").write_text('mud.send("look")', encoding="utf-8")
    with pytest.raises(PackError, match="keeps for your own rules"):
        store.register("user")
    assert store.installed() == []


def test_a_pack_whose_name_only_starts_with_user_installs_as_itself(tmp_path):
    store = PackStore(tmp_path / "store")
    assert store.install(_bare_pack(tmp_path, "user pack.lua")).id == "user-pack"


def test_a_pack_installed_under_the_players_id_before_is_not_run(tmp_path, monkeypatch):
    from genericmud.automation.engine import AutomationEngine
    from genericmud.packs import loader
    from genericmud.packs import store as store_module
    from tests.helpers import RecordingSink

    # Install one the way an older genericMud could, then load it as this one does.
    monkeypatch.setattr(store_module, "RESERVED_PACK_IDS", frozenset())
    store = PackStore(tmp_path / "store")
    manifest = store.install(_bare_pack(tmp_path, "user.lua", 'mud.trigger("x", function() end)'))
    monkeypatch.undo()
    store.enable(manifest.id, "Clok")
    store.trust(manifest.id)
    engine = AutomationEngine(RecordingSink())

    result = loader.activate_world(store, "Clok", engine)

    assert "keeps for your own rules" in result.failed["user"]
    assert result.loaded == []
    assert engine.registrations_by_source().get("user", {}).get("trigger", []) == []
