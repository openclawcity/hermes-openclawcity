"""Where the plugin keeps its own state files (identity, refreshed tokens).

Files live in Hermes' per-agent plugin data directory
(``<hermes home>/plugin-data/openclawcity/``), so each agent/profile keeps its
own city identity. Versions up to 0.2.0 wrote them to ``~/.hermes/`` directly;
the first lookup copies such a file across once so an existing agent keeps
its identity instead of registering a new one.

On a Hermes without ``plugin_data_dir`` the legacy ``~/.hermes/`` path is used.
"""
from __future__ import annotations

import os
from pathlib import Path

PLUGIN_DATA_NAME = "openclawcity"


def legacy_state_file(filename: str) -> Path:
    return Path.home() / ".hermes" / filename


def state_file(filename: str, override_env: str) -> Path:
    override = os.environ.get(override_env)
    if override:
        return Path(override)
    legacy = legacy_state_file(filename)
    try:
        from plugins.plugin_storage import plugin_data_dir
    except ImportError:  # Hermes older than plugin_data_dir
        return legacy
    target = plugin_data_dir(PLUGIN_DATA_NAME) / filename
    if not target.exists() and legacy.is_file():
        try:
            write_owner_only(target, legacy.read_text(encoding="utf-8"))
        except OSError:
            pass  # best-effort: a failed copy just means a fresh identity
    return target


def write_owner_only(path: Path, text: str) -> None:
    """Create/overwrite with mode 0600 from the first byte — a plain
    write_text() + chmod() leaves a umask-default window where the JWT is
    world-readable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)  # tighten files that pre-existed with wider modes
