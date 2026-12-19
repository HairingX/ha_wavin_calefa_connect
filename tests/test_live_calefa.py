"""The integration against a real Calefa, read-only: added through its config flow, loaded with
its readings, and unloaded again.

Skipped unless a unit is configured, as its IP address and Modbus port:

    CALEFA_HOST=<device-ip> CALEFA_PORT=<port>          (environment variables)
    CALEFA_HOST = "<device-ip>"; CALEFA_PORT = <port>    (in mysecrets.py, which is gitignored)

The client is read-only, so every write is refused before it reaches the unit.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Iterator
from typing import Any

import pytest
import pytest_socket
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from wavin_calefa_connect import Client, Status, create_client

from custom_components.wavin_calefa_connect.const import CONF_UNIT_ID, DOMAIN
from custom_components.wavin_calefa_connect.data import CalefaData


def _setting(name: str) -> str | None:
    if found := os.environ.get(name):
        return found
    try:
        secrets = importlib.import_module("mysecrets")
    except ModuleNotFoundError:
        return None
    value = getattr(secrets, name, None)
    return None if value is None else str(value)


HOST = _setting("CALEFA_HOST")
PORT = _setting("CALEFA_PORT")
UNIT_ID = int(_setting("CALEFA_UNIT_ID") or "1")

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        HOST is None or PORT is None, reason="no Calefa configured (CALEFA_HOST, CALEFA_PORT)"
    ),
]


@pytest.fixture
def real_link(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Client]]:
    """Every client the integration makes reaches the real unit, read-only."""
    assert HOST is not None
    pytest_socket.enable_socket()
    pytest_socket.socket_allow_hosts([HOST, "127.0.0.1"])
    made: list[Client] = []

    def read_only(*, host: str, port: int, unit_id: int, **_: Any) -> Client:
        client = create_client(host=host, port=port, unit_id=unit_id, read_only=True)
        made.append(client)
        return client

    monkeypatch.setattr("custom_components.wavin_calefa_connect.data.create_client", read_only)
    yield made


async def test_a_real_unit_is_added_with_its_readings(
    hass: HomeAssistant, real_link: list[Client]
) -> None:
    assert PORT is not None
    started = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    # HA declares the flow manager's user input as a bare `dict`.
    flow: Any = hass.config_entries.flow
    result: ConfigFlowResult = await flow.async_configure(
        started["flow_id"], {CONF_HOST: HOST, CONF_PORT: int(PORT), CONF_UNIT_ID: UNIT_ID}
    )
    assert result.get("type") is FlowResultType.CREATE_ENTRY, result
    entry = result.get("result")
    assert isinstance(entry, ConfigEntry)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    data: CalefaData = entry.runtime_data
    assert data.client.status(Status.CONNECTED).value is True
    sensors = hass.states.async_all("sensor")
    assert sensors
    assert any(state.state not in ("unavailable", "unknown") for state in sensors)
    assert all(not client.status(Status.WRITE_PENDING).value for client in real_link)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert data.client.status(Status.CONNECTED).value is False
