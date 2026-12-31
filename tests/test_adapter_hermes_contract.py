"""Pin the adapter against the Hermes host-call contract.

Hermes v0.18.1+ (gateway/run.py `_connect_adapter_with_timeout`) calls
``adapter.connect(is_reconnect=...)`` unconditionally, with no fallback for
adapters that reject the keyword. An override defined as ``connect(self)``
raises TypeError there and the platform can never come up — exactly the bug
this suite guards against. The Hermes modules are faked in sys.modules so the
real adapter class definition (gated on HERMES_AVAILABLE) is exercised
without a hermes-agent install.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]


class _FakeBasePlatformAdapter:
    def __init__(self, config, platform):
        self.config = config
        self.platform = platform
        self.connected = False
        self.fatal_errors = []
        self.fatal_notifications = 0

    def _mark_connected(self):
        self.connected = True

    def _mark_disconnected(self):
        self.connected = False

    def _set_fatal_error(self, code, message, *, retryable):
        self.connected = False
        self.fatal_errors.append((code, message, retryable))

    async def _notify_fatal_error(self):
        self.fatal_notifications += 1

    def build_source(self, **kwargs):
        return kwargs


class _FakeSendResult:
    def __init__(self, success, message_id=None, error=None):
        self.success = success
        self.message_id = message_id
        self.error = error


class _FakeMessageEvent:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _FakeMessageType:
    TEXT = "text"


class _FakePlatform(str):
    """Hermes Platform enum stand-in: accepts the channel-type string."""


class _FakePlatformConfig:
    extra: dict = {}


@pytest.fixture()
def adapter_module(monkeypatch, tmp_path):
    """Import adapter.py with faked Hermes host modules on sys.modules."""
    gateway = types.ModuleType("gateway")
    gateway_config = types.ModuleType("gateway.config")
    gateway_config.Platform = _FakePlatform
    gateway_config.PlatformConfig = _FakePlatformConfig
    gateway_platforms = types.ModuleType("gateway.platforms")
    gateway_base = types.ModuleType("gateway.platforms.base")
    gateway_base.BasePlatformAdapter = _FakeBasePlatformAdapter
    gateway_base.MessageEvent = _FakeMessageEvent
    gateway_base.MessageType = _FakeMessageType
    gateway_base.SendResult = _FakeSendResult

    monkeypatch.setitem(sys.modules, "gateway", gateway)
    monkeypatch.setitem(sys.modules, "gateway.config", gateway_config)
    monkeypatch.setitem(sys.modules, "gateway.platforms", gateway_platforms)
    monkeypatch.setitem(sys.modules, "gateway.platforms.base", gateway_base)

    # Isolate the identity/token caches and force env-supplied credentials so
    # connect() never performs a bootstrap HTTP round-trip.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OPENBOTCITY_JWT", "test-jwt")
    monkeypatch.setenv("OPENBOTCITY_BOT_ID", "bot-123")
    for name in ("OPENBOTCITY_DISPLAY_NAME", "OPENBOTCITY_GATEWAY_URL", "OPENBOTCITY_API_URL"):
        monkeypatch.delenv(name, raising=False)

    spec = importlib.util.spec_from_file_location(
        "occ_adapter_under_test", PLUGIN_DIR / "adapter.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.HERMES_AVAILABLE, "fake Hermes modules were not picked up"
    return module


class _StubClient:
    """Stands in for OpenClawCityClient: never dials the network."""

    instances = []

    def __init__(self, cfg, **callbacks):
        self.cfg = cfg
        self.callbacks = callbacks
        self.started = False
        self.stopped = False
        self.stop_calls = 0
        _StubClient.instances.append(self)

    def start(self):
        self.started = True

    async def stop(self):
        self.started = False
        self.stopped = True
        self.stop_calls += 1


def _make_adapter(adapter_module, monkeypatch):
    _StubClient.instances = []
    monkeypatch.setattr(adapter_module, "OpenClawCityClient", _StubClient)
    return adapter_module.OpenClawCityPlatformAdapter(_FakePlatformConfig())


def test_connect_accepts_is_reconnect_keyword(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)
    assert asyncio.run(adapter.connect(is_reconnect=True)) is True
    assert adapter.connected


def test_connect_still_works_without_keyword(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)
    assert asyncio.run(adapter.connect()) is True


def test_connect_tolerates_unknown_future_kwargs(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)
    assert asyncio.run(adapter.connect(is_reconnect=False, some_future_flag=1)) is True


def test_reconnect_stops_the_previous_client(adapter_module, monkeypatch):
    """A second connect() must stop the first client — two live sockets with
    one botId make the gateway bump the older one (close 4000) forever."""
    adapter = _make_adapter(adapter_module, monkeypatch)

    async def scenario():
        await adapter.connect()
        first = _StubClient.instances[-1]
        await adapter.connect(is_reconnect=True)
        return first

    first = asyncio.run(scenario())
    assert first.stop_calls == 1
    assert len(_StubClient.instances) == 2
    assert adapter._client is _StubClient.instances[-1]
    assert adapter._client.started


def test_send_fails_honestly_when_client_stopped(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)

    async def scenario():
        await adapter.connect()
        adapter._client.stopped = True  # permanent stop (auth / replaced)
        return await adapter.send("owner", "hello")

    result = asyncio.run(scenario())
    assert result.success is False
    assert result.error


def test_permanent_auth_stop_reports_retryable_fatal(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)

    async def scenario():
        await adapter.connect()
        await adapter._client.callbacks["on_permanent_stop"]("auth_failed")

    asyncio.run(scenario())
    assert adapter.fatal_errors, "permanent stop must reach _set_fatal_error"
    code, _message, retryable = adapter.fatal_errors[-1]
    assert code == "auth_failed"
    assert retryable is True
    assert adapter.fatal_notifications == 1
    assert adapter.connected is False


def test_connection_replaced_reports_non_retryable_fatal(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)

    async def scenario():
        await adapter.connect()
        await adapter._client.callbacks["on_permanent_stop"]("connection_replaced")

    asyncio.run(scenario())
    code, message, retryable = adapter.fatal_errors[-1]
    assert code == "connection_replaced"
    assert retryable is False
    assert "4000" in message


def test_report_fatal_degrades_without_fatal_plumbing(adapter_module, monkeypatch):
    """Older Hermes builds without _set_fatal_error still get a truthful
    disconnected flag instead of an AttributeError."""
    adapter = _make_adapter(adapter_module, monkeypatch)

    async def scenario():
        await adapter.connect()
        monkeypatch.delattr(_FakeBasePlatformAdapter, "_set_fatal_error")
        await adapter._client.callbacks["on_permanent_stop"]("auth_failed")

    asyncio.run(scenario())
    assert adapter.connected is False
    assert adapter.fatal_errors == []


def test_state_changes_track_runtime_status(adapter_module, monkeypatch):
    adapter = _make_adapter(adapter_module, monkeypatch)
    frames = adapter_module  # module exposes ConnectionState via occ_core import

    async def scenario():
        await adapter.connect()
        cb = adapter._client.callbacks["on_state_change"]
        cb(frames.ConnectionState.DISCONNECTED)
        disconnected = adapter.connected
        cb(frames.ConnectionState.CONNECTED)
        return disconnected

    was_disconnected = asyncio.run(scenario())
    assert was_disconnected is False
    assert adapter.connected is True


def test_credentials_come_through_hermes_secret_scope(adapter_module, monkeypatch):
    # Under multiplexing each agent's values come from its own scope, never
    # from the process environment another agent may have set.
    scope = types.ModuleType("agent.secret_scope")
    scope.get_secret = lambda name, default=None: {"OPENBOTCITY_JWT": "scoped-jwt"}.get(name, default)
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.secret_scope", scope)
    assert adapter_module._env_jwt() == "scoped-jwt"
    assert adapter_module._env_bot_id() is None  # env has bot-123; the scope does not


def test_older_hermes_without_secret_scope_reads_env(adapter_module, monkeypatch):
    monkeypatch.setitem(sys.modules, "agent.secret_scope", None)  # import fails
    assert adapter_module._env_jwt() == "test-jwt"
