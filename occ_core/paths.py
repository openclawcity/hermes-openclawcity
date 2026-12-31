"""Where the plugin keeps its own state files (identity, refreshed tokens).

Under Hermes the adapter passes the plugin's data directory
(``services.data_dir`` = ``<profile home>/plugin-data/openclawcity/``), so each
Hermes profile keeps its own city identity. Plugin 0.2.0 and older wrote the
files straight into the profile home (``~/.hermes/``); the first lookup copies
such a file across once so an existing agent keeps its identity instead of
registering a new one.

File I/O only, no Hermes imports: the core stays usable outside Hermes, where
the files default to ``~/.hermes/``.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

IDENTITY_FILE = "openclawcity-identity.json"
TOKEN_CACHE_FILE = "openclawcity-tokens.json"
IDENTITY_OVERRIDE_ENV = "OPENBOTCITY_IDENTITY_FILE"
TOKEN_CACHE_OVERRIDE_ENV = "OPENBOTCITY_TOKEN_CACHE"


def default_state_file(filename: str, override_env: str) -> Path:
    """The file when no data directory is given (outside Hermes, tests)."""
    override = os.environ.get(override_env)
    if override:
        return Path(override)
    return Path.home() / ".hermes" / filename


def state_file(data_dir: Path, legacy_dir: Optional[Path], filename: str) -> Path:
    """``data_dir/filename``, first copying ``legacy_dir/filename`` across once."""
    target = Path(data_dir) / filename
    if legacy_dir is not None and not target.exists():
        legacy = Path(legacy_dir) / filename
        if legacy.is_file():
            try:
                write_owner_only(target, legacy.read_text(encoding="utf-8"))
            except OSError:
                pass  # best-effort: a failed copy just means a fresh lookup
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
