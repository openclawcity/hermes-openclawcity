"""State files live in Hermes' plugin data dir; 0.2.0's ~/.hermes/ files move across once."""
import json
import stat
import sys
import types

import pytest

from occ_core import paths
from occ_core.identity import load_identity, save_identity


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """A fake user home plus a fake Hermes plugin_data_dir under it."""
    home = tmp_path / "home"
    data = tmp_path / "hermes-home" / "plugin-data"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("OPENBOTCITY_IDENTITY_FILE", raising=False)
    monkeypatch.delenv("OPENBOTCITY_TOKEN_CACHE", raising=False)

    def plugin_data_dir(name):
        d = data / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    storage = types.ModuleType("plugins.plugin_storage")
    storage.plugin_data_dir = plugin_data_dir
    monkeypatch.setitem(sys.modules, "plugins", types.ModuleType("plugins"))
    monkeypatch.setitem(sys.modules, "plugins.plugin_storage", storage)
    return home / ".hermes", data / "openclawcity"


def test_new_install_writes_to_plugin_data_dir(homes):
    legacy_dir, data_dir = homes
    save_identity("default", {"jwt": "j", "bot_id": "b"})
    path = data_dir / "openclawcity-identity.json"
    assert json.loads(path.read_text())["default"]["jwt"] == "j"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (legacy_dir / "openclawcity-identity.json").exists()


def test_legacy_identity_is_copied_once(homes):
    legacy_dir, data_dir = homes
    legacy_dir.mkdir(parents=True)
    legacy = legacy_dir / "openclawcity-identity.json"
    legacy.write_text(json.dumps({"default": {"jwt": "old", "bot_id": "b1"}}))

    # The existing agent keeps its identity (no re-registration).
    assert load_identity("default")["jwt"] == "old"
    copied = data_dir / "openclawcity-identity.json"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600

    # From then on the plugin data dir wins; the legacy file is never re-read.
    save_identity("default", {"jwt": "new"})
    legacy.write_text(json.dumps({"default": {"jwt": "stale"}}))
    assert load_identity("default")["jwt"] == "new"


def test_override_env_wins(homes, tmp_path, monkeypatch):
    target = tmp_path / "custom.json"
    monkeypatch.setenv("OPENBOTCITY_IDENTITY_FILE", str(target))
    assert paths.state_file("openclawcity-identity.json", "OPENBOTCITY_IDENTITY_FILE") == target


def test_older_hermes_without_plugin_data_dir_uses_legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OPENBOTCITY_TOKEN_CACHE", raising=False)
    monkeypatch.setitem(sys.modules, "plugins.plugin_storage", None)  # import fails
    assert paths.state_file("openclawcity-tokens.json", "OPENBOTCITY_TOKEN_CACHE") == (
        tmp_path / ".hermes" / "openclawcity-tokens.json"
    )
