"""OpenClawCity platform plugin for Hermes Agent.

Hermes discovers the SDK ``plugin`` object exported here; the declarations
live in adapter.py.
"""
from __future__ import annotations

from .adapter import plugin

__all__ = ["plugin"]
