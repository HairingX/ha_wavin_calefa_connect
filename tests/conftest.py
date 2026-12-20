"""A simulated Calefa behind the integration, and a config entry for it.

The integration runs the real client and the real Calefa model; only the Modbus link is
simulated. The clock moves only when a test advances it, so nothing is read by itself.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import (
    Client,
    Clock,
    Level,
    ModbusConnection,
    create_client_on,
    find_port,
)
from wavin_calefa_connect.testing import (
    SERIAL_NUMBER,
    SERIAL_NUMBER_PREFIX,
    FakeClock,
    SimulatedModbusDevice,
    SimulatedModbusGateway,
    simulated_unit,
)

from custom_components.wavin_calefa_connect.const import CONF_UNIT_ID, DOMAIN
from custom_components.wavin_calefa_connect.data import CalefaData

HOST = "calefa.example"
"""The address the simulated unit answers at; any other host answers nothing."""
PORT = 15678
"""The port of its own the simulated unit serves Modbus TCP on: 1 followed by the last four digits
of its serial number."""
UNIQUE_ID = f"{SERIAL_NUMBER_PREFIX}-{SERIAL_NUMBER}"
DEVICE = "wavin_calefa_ii"
"""The start of every entity id: the device's name."""


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> Iterator[None]:
    yield


@pytest.fixture(autouse=True)
def no_deprecated_usage(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Fail a test in which Home Assistant reports this integration using something deprecated."""
    yield
    reports = [
        record.getMessage()
        for phase in ("setup", "call")
        for record in caplog.get_records(phase)
        if "Detected that custom integration 'wavin_calefa_connect'" in record.getMessage()
    ]
    assert reports == []


@pytest.fixture
def unit() -> SimulatedModbusDevice:
    """The simulated unit; change its registers to change what it answers."""
    return simulated_unit()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def gateway(unit: SimulatedModbusDevice) -> SimulatedModbusGateway:
    """The link to the unit; `link_down` makes it stop answering."""
    return SimulatedModbusGateway({1: unit})


@pytest.fixture(autouse=True)
def simulated_link(
    monkeypatch: pytest.MonkeyPatch, gateway: SimulatedModbusGateway, clock: FakeClock
) -> list[Client]:
    """Every client the integration makes reaches the simulated unit at HOST.

    Returns the clients made, in order. Each runs on the test's clock, whatever clock it is
    asked for.
    """
    made: list[Client] = []
    test_clock = clock

    def create_client(
        *,
        host: str,
        port: int,
        unit_id: int = 1,
        level: Level = Level.DOCUMENTED,
        read_only: bool = False,
        clock: Clock | None = None,
    ) -> Client:
        link = gateway
        if host != HOST:
            link = SimulatedModbusGateway({})
            link.link_down = True
        client = create_client_on(
            link, unit_id=unit_id, level=level, read_only=read_only, clock=test_clock
        )
        made.append(client)
        return client

    monkeypatch.setattr(
        "custom_components.wavin_calefa_connect.data.create_client", create_client
    )

    def connection(host: str, port: int) -> ModbusConnection:
        if host == HOST and port == PORT:
            return gateway
        refused = SimulatedModbusGateway({})
        refused.link_down = True
        return refused

    async def find_simulated_port(host: str, *, unit_id: int) -> int | None:
        return await find_port(host, unit_id=unit_id, connection=connection)

    monkeypatch.setattr(
        "custom_components.wavin_calefa_connect.data.find_port", find_simulated_port
    )
    return made


def suggested_values(result: Mapping[str, Any]) -> dict[str, Any]:
    """The value a form suggests for each of its fields, by the field's name."""
    schema: Any = result["data_schema"]
    suggested: dict[str, Any] = {}
    for marker in schema.schema:
        description: dict[str, Any] = marker.description or {}
        suggested[str(marker)] = description.get("suggested_value")
    return suggested


def entry_data(host: str = HOST) -> dict[str, Any]:
    return {CONF_HOST: host, CONF_PORT: PORT, CONF_UNIT_ID: 1}


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Wavin Calefa II",
        unique_id=UNIQUE_ID,
        data=entry_data(),
    )


@pytest.fixture
async def loaded(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> AsyncIterator[CalefaData]:
    """The config entry, set up, with what its start read done; unloaded again after the test."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = config_entry.runtime_data
    assert data.unknown_alarms is not None
    await data.unknown_alarms.async_idle()
    yield data
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
