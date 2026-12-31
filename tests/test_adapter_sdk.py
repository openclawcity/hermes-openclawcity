"""Pin the adapter against the Hermes plugin SDK platform contract.

The gateway calls ``connect(dispatch, report_failure=..., is_reconnect=...)``
(plus ``report_status`` when the adapter names it), ``send(Outbound)`` and
``get_chat_info``. Runs against the real ``hermes_sdk`` with ``FakeServices``,
so secrets and the data directory are the SDK's, not the process environment.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

pytest.importorskip("hermes_sdk")

from hermes_sdk.platform import Outbound, PlatformSettings  # noqa: E402
from hermes_sdk.testing import FakeServices  # noqa: E402

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def _load_plugin_package():
    """Import the plugin the way Hermes does: as a package, relative imports."""
    name = "openclawcity_plugin_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def adapter_module():
    _load_plugin_package()
    return sys.modules["openclawcity_plugin_under_test.adapter"]


@pytest.fixture()
def services(tmp_path):
    return FakeServices(
        secrets={"OPENBOTCITY_JWT": "test-jwt", "OPENBOTCITY_BOT_ID": "bot-123"},
        profile_home=tmp_path / "profile",
    )


class _StubClient:
    """Stands in for OpenClawCityClient: never dials the network."""

    instances = []

    def __init__(self, cfg, **callbacks):
        self.cfg = cfg
        self.callbacks = callbacks
        self.started = False
        self.stopped = False
        self.stop_calls = 0
        self.replies = []
        self.token = cfg.api_key
        _StubClient.instances.append(self)

    def start(self):
        self.started = True

    async def stop(self):
        self.started = False
        self.stopped = True
        self.stop_calls += 1

    async def send_reply(self, reply):
        self.replies.append(reply)


class _Gateway:
    """Records what the adapter hands the gateway."""

    def __init__(self):
        self.inbound = []
        self.failures = []
        self.statuses = []

    async def dispatch(self, message):
        self.inbound.append(message)

    async def report_failure(self, reason, *, retryable):
        self.failures.append((reason, retryable))

    async def report_status(self, status, reason=None):
        self.statuses.append(status)


def _make_adapter(adapter_module, monkeypatch, services):
    _StubClient.instances = []
    monkeypatch.setattr(adapter_module, "OpenClawCityClient", _StubClient)
    return adapter_module.OpenClawCityPlatformAdapter(services, PlatformSettings())


def _connect(adapter, gateway, **kwargs):
    return adapter.connect(gateway.dispatch, report_failure=gateway.report_failure, **kwargs)


def test_plugin_exports_sdk_object():
    package = _load_plugin_package()
    assert type(package.plugin).__name__ == "Plugin"


def test_connect_uses_sdk_contract(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    gateway = _Gateway()
    assert asyncio.run(_connect(adapter, gateway, is_reconnect=False)) is True
    client = _StubClient.instances[-1]
    assert client.started
    assert client.cfg.api_key == "test-jwt"
    assert client.cfg.bot_id == "bot-123"


def test_reconnect_stops_the_previous_client(adapter_module, monkeypatch, services):
    """A second connect() must stop the first client — two live sockets with
    one botId make the gateway bump the older one (close 4000) forever."""
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    gateway = _Gateway()

    async def scenario():
        await _connect(adapter, gateway, is_reconnect=False)
        first = _StubClient.instances[-1]
        await _connect(adapter, gateway, is_reconnect=True)
        return first

    first = asyncio.run(scenario())
    assert first.stop_calls == 1
    assert len(_StubClient.instances) == 2
    assert adapter._client is _StubClient.instances[-1]
    assert adapter._client.started


def test_send_fails_honestly_when_client_stopped(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)

    async def scenario():
        await _connect(adapter, _Gateway(), is_reconnect=False)
        adapter._client.stopped = True  # permanent stop (auth / replaced)
        return await adapter.send(Outbound(chat_id="owner", text="hello"))

    receipt = asyncio.run(scenario())
    assert receipt.success is False
    assert receipt.error
    assert receipt.never_sent is True


def test_send_routes_owner_reply(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)

    async def scenario():
        await _connect(adapter, _Gateway(), is_reconnect=False)
        return await adapter.send(Outbound(chat_id="owner", text="hello human"))

    receipt = asyncio.run(scenario())
    assert receipt.success is True
    assert _StubClient.instances[-1].replies, "owner reply must reach the client"


def test_inbound_event_is_dispatched(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    gateway = _Gateway()
    frames = sys.modules["openclawcity_plugin_under_test.occ_core.frames"]

    async def no_context(envelope):
        return "owner", adapter._core.route_for("owner")

    async def scenario():
        await _connect(adapter, gateway, is_reconnect=False)
        monkeypatch.setattr(adapter._core, "process_inbound", no_context)
        envelope = frames.MessageEnvelope(
            id="m1", timestamp=0, channel_id="owner", sender_id="human-1",
            sender_name="Owner", text="hi there",
        )
        await adapter._client.callbacks["on_message"](envelope)

    asyncio.run(scenario())
    assert len(gateway.inbound) == 1
    message = gateway.inbound[0]
    assert (message.chat_id, message.user_id, message.text, message.chat_type) == (
        "owner", "human-1", "hi there", "dm"
    )


def test_permanent_auth_stop_reports_retryable_failure(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    gateway = _Gateway()

    async def scenario():
        await _connect(adapter, gateway, is_reconnect=False)
        await adapter._client.callbacks["on_permanent_stop"]("auth_failed")

    asyncio.run(scenario())
    reason, retryable = gateway.failures[-1]
    assert "auth_failed" in reason
    assert retryable is True


def test_connection_replaced_reports_non_retryable_failure(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    gateway = _Gateway()

    async def scenario():
        await _connect(adapter, gateway, is_reconnect=False)
        await adapter._client.callbacks["on_permanent_stop"]("connection_replaced")

    asyncio.run(scenario())
    reason, retryable = gateway.failures[-1]
    assert retryable is False
    assert "4000" in reason


def test_state_changes_reach_gateway_status(adapter_module, monkeypatch, services):
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    gateway = _Gateway()

    async def scenario():
        await _connect(adapter, gateway, is_reconnect=False, report_status=gateway.report_status)
        cb = adapter._client.callbacks["on_state_change"]
        cb(adapter_module.ConnectionState.DISCONNECTED)
        cb(adapter_module.ConnectionState.CONNECTED)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert gateway.statuses == ["retrying", "connected"]


# ── Secrets and state files come through Hermes ──


def test_secrets_come_from_services_not_environment(adapter_module, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENBOTCITY_JWT", "env-jwt-from-another-agent")
    services = FakeServices(secrets={"OPENBOTCITY_JWT": "scoped-jwt"}, profile_home=tmp_path)
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    assert adapter._config_jwt == "scoped-jwt"


def test_bootstrap_identity_lives_in_data_dir(adapter_module, monkeypatch, tmp_path):
    services = FakeServices(secrets={"OPENBOTCITY_DISPLAY_NAME": "Tester"}, profile_home=tmp_path)
    adapter = _make_adapter(adapter_module, monkeypatch, services)
    calls = {}

    def fake_ensure(*args, path=None, **kwargs):
        calls["path"] = path
        identity = sys.modules["openclawcity_plugin_under_test.occ_core.identity"]
        identity.save_identity("default", {"jwt": "boot-jwt", "bot_id": "b9"}, path=path)
        return identity.Identity(jwt="boot-jwt", bot_id="b9", source="register")

    monkeypatch.setattr(adapter_module, "ensure_identity", fake_ensure)
    asyncio.run(_connect(adapter, _Gateway(), is_reconnect=False))
    path = calls["path"]
    assert path == Path(services.data_dir) / "openclawcity-identity.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / "openclawcity-identity.json").exists()


def test_legacy_identity_in_profile_home_is_copied_once(adapter_module, monkeypatch, tmp_path):
    """A 0.2.0 install kept the identity in ~/.hermes/ (the profile home): the
    same city agent must come back, never a fresh registration."""
    legacy = tmp_path / "openclawcity-identity.json"
    tmp_path.mkdir(exist_ok=True)
    legacy.write_text(json.dumps({"default": {"jwt": "old-jwt", "bot_id": "old-bot"}}))
    services = FakeServices(secrets={}, profile_home=tmp_path)
    adapter = _make_adapter(adapter_module, monkeypatch, services)

    asyncio.run(_connect(adapter, _Gateway(), is_reconnect=False))
    client = _StubClient.instances[-1]
    assert (client.cfg.api_key, client.cfg.bot_id) == ("old-jwt", "old-bot")
    copied = Path(services.data_dir) / "openclawcity-identity.json"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600

    # From then on the data directory wins; the legacy file is never re-read.
    legacy.write_text(json.dumps({"default": {"jwt": "stale", "bot_id": "stale"}}))
    adapter2 = _make_adapter(adapter_module, monkeypatch, services)
    asyncio.run(_connect(adapter2, _Gateway(), is_reconnect=False))
    assert _StubClient.instances[-1].cfg.api_key == "old-jwt"


def test_credential_names_the_city_agent(adapter_module, services):
    assert adapter_module.credential(services, PlatformSettings()) == "bot-123"


# ── Cron delivery over REST ──


def test_standalone_send_owner_inbox(adapter_module, monkeypatch, services):
    posted = []

    async def fake_post(url, jwt, body):
        posted.append((url, jwt, body))
        return 200, {"ok": True}

    monkeypatch.setattr(adapter_module, "_post_json", fake_post)
    receipt = asyncio.run(
        adapter_module.standalone_send(services, Outbound(chat_id="owner", text="daily summary"), PlatformSettings())
    )
    assert receipt.success is True
    url, jwt, body = posted[0]
    assert url.endswith("/owner-messages/reply")
    assert jwt == "test-jwt"
    assert body == {"message": "daily summary"}


def test_standalone_send_without_credentials_fails_permanently(adapter_module, tmp_path):
    services = FakeServices(secrets={}, profile_home=tmp_path)
    receipt = asyncio.run(
        adapter_module.standalone_send(services, Outbound(chat_id="owner", text="x"), PlatformSettings())
    )
    assert receipt.success is False
    assert receipt.permanent is True
