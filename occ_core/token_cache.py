"""Persistence for automatically-refreshed JWTs.

Port of packages/nanoclaw-channel/src/token-cache.ts, kept in Hermes' plugin
data directory (see paths.py) instead of ~/.openclaw/.

Hermes has no config-write API for plugin env vars, so a token refreshed at
runtime (client self-heal on token_expired) would be lost on restart and the
account would boot with the old config token again. We cache the refreshed
JWT on disk, keyed by a hash of the CONFIG token it was derived from: if the
owner deliberately re-keys the config, the cache no longer matches and is
ignored — a manual rotation always wins.

File I/O only in this module (no network).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from .paths import TOKEN_CACHE_FILE, TOKEN_CACHE_OVERRIDE_ENV, default_state_file, write_owner_only


def _cache_file(path: Optional[Path] = None) -> Path:
    return path if path is not None else default_state_file(TOKEN_CACHE_FILE, TOKEN_CACHE_OVERRIDE_ENV)


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _read_cache(path: Optional[Path] = None) -> Dict[str, Any]:
    try:
        return json.loads(_cache_file(path).read_text(encoding="utf-8"))
    except Exception:
        return {}



def load_refreshed_token(
    account_id: str, config_api_key: str, *, path: Optional[Path] = None
) -> Optional[str]:
    """Return a previously-refreshed JWT for this account, but ONLY if the
    config token is still the one that refresh chain started from."""
    entry = _read_cache(path).get(account_id)
    if not isinstance(entry, dict):
        return None
    if entry.get("sourceKeyHash") != _hash_key(config_api_key):
        return None  # config was re-keyed — respect it
    return entry.get("jwt") or None


def save_refreshed_token(
    account_id: str, config_api_key: str, jwt: str, *, path: Optional[Path] = None
) -> None:
    try:
        cache = _read_cache(path)
        cache[account_id] = {
            "sourceKeyHash": _hash_key(config_api_key),
            "jwt": jwt,
            "savedAt": datetime.now(timezone.utc).isoformat(),
        }
        write_owner_only(_cache_file(path), json.dumps(cache, indent=2))
    except Exception:
        # Best-effort: in-memory token still works for this process lifetime
        pass
