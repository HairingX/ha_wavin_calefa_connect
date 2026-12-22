"""A bug report's diagnostics: complete, with the unit's model and firmware, without its address
or serial number."""

from __future__ import annotations

import json
import threading
from importlib import metadata

import pytest
from homeassistant.components.number.const import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect.testing import (
    SERIAL_NUMBER,
    SERIAL_NUMBER_PREFIX,
    FakeClock,
    SimulatedModbusDevice,
)

from custom_components.wavin_calefa_connect.const import DOMAIN
from custom_components.wavin_calefa_connect.data import CalefaData
from custom_components.wavin_calefa_connect.diagnostics import (
    REDACTED,
    async_get_config_entry_diagnostics,
)

from .conftest import DEVICE, HOST, PORT, UNIQUE_ID, entry_data

DIAGNOSTICS = "custom_components.wavin_calefa_connect.diagnostics"

ROOM_SETPOINT = f"number.{DEVICE}_room_temperature_setpoint"


def _words(text: str) -> list[int]:
    """`text` as the unit holds a string: two characters a register, the first in the high
    byte."""
    data = text.encode("ascii")
    data += b"\0" * (len(data) % 2)
    return [data[at] << 8 | data[at + 1] for at in range(0, len(data), 2)]


async def test_diagnostics_hold_the_model_firmware_and_every_value_but_not_the_address_or_serial(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    text = json.dumps(diagnostics)  # raises for anything JSON cannot hold
    assert HOST not in text
    assert UNIQUE_ID not in text and str(SERIAL_NUMBER) not in text
    assert (diagnostics["model"], diagnostics["firmware"], diagnostics["level"]) == (
        "Calefa II",
        "2.12",
        "documented",
    )
    assert diagnostics["entry"]["data"] == {**entry_data(), "host": REDACTED, "port": REDACTED}
    assert str(PORT) not in text
    assert diagnostics["port_follows_serial_number"] is True
    values = diagnostics["values"]
    for key in ("device_type", "hardware_major", "software_major", "software_minor"):
        assert values[key]["quality"] == "GOOD", key
    assert values["software_minor"]["value"] == 12
    assert values["serial_number_prefix"]["value"] == SERIAL_NUMBER_PREFIX
    assert values["serial_number"]["value"] == values["serial_number"]["raw"] == REDACTED
    assert values["location_name"]["value"] == values["location_name"]["raw"] == REDACTED
    assert values["outdoor_temp"] == {
        "value": unit.input_registers[20] / 100,
        "raw": [unit.input_registers[20]],
        "quality": "GOOD",
        "certainty": "verified",
        "at": values["outdoor_temp"]["at"],
        "consecutive_failures": 0,
    }
    assert diagnostics["status"] == {"CONNECTED": True, "WRITE_PENDING": False}
    assert diagnostics["mappings"] == []


async def test_diagnostics_say_how_the_link_answers_and_the_versions(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["integration_version"] == "0.0.0"
    assert diagnostics["libraries"] == {
        "wavin_calefa_connect": metadata.version("wavin_calefa_connect"),
        "modbus_event_connect": metadata.version("modbus_event_connect"),
        "event_connect": metadata.version("event_connect"),
    }
    assert (diagnostics["silent"], diagnostics["silent_for"]) == (False, 0.0)
    assert diagnostics["seconds_until_next_poll"] is not None
    link = diagnostics["link"]
    assert link["requests"] > 0
    assert not {"level", "writes"} & set(link)


async def test_the_library_versions_are_not_read_in_the_event_loop(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[int] = []

    def version(name: str) -> str:
        threads.append(threading.get_ident())
        return "1.2.3"

    monkeypatch.setattr(metadata, "version", version)
    await async_get_config_entry_diagnostics(hass, config_entry)
    assert threads
    assert threading.get_ident() not in threads


async def test_a_library_not_installed_has_no_version(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> str:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert set(diagnostics["libraries"].values()) == {None}


async def test_a_write_shows_that_the_unit_took_it_and_what_it_read_back(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry, clock: FakeClock
) -> None:
    await hass.services.async_call(
        "number",
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: ROOM_SETPOINT, ATTR_VALUE: 22.5},
        blocking=True,
    )
    clock.advance(3600)
    await loaded.client.poll()
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    (record,) = diagnostics["writes"]["room_temp_set"]
    assert (record["value"], record["raw"], record["attempts"]) == (22.5, [2250], 1)
    assert (record["outcome"], record["detail"]) == ("taken", "")
    read_back = record["read_back"]
    assert (read_back["value"], read_back["quality"], read_back["raw"]) == (22.5, "GOOD", [2250])


LOCATION = "Recognisable Holiday Cottage"
SERIAL = 3_141_592_653


async def test_diagnostics_hold_nothing_that_locates_or_identifies(
    hass: HomeAssistant, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    """The serial number and the location's name are recognisable, as text and as registers."""
    unit.input_registers.update({15: SERIAL >> 16, 16: SERIAL & 0xFFFF})
    unit.holding_registers.update(dict(enumerate(_words(LOCATION), start=10)))
    serial = f"{SERIAL_NUMBER_PREFIX}-{SERIAL}"
    entry = MockConfigEntry(
        domain=DOMAIN, title="Wavin Calefa II", unique_id=serial, data=entry_data()
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = entry.runtime_data.client
    clock.advance(3600)
    await client.refresh()
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    found = json.dumps(diagnostics)
    assert set(diagnostics["values"]) == {
        str(key) for key, point in client.points.items() if point.readable
    }
    registers = ", ".join(str(word) for word in _words(LOCATION)[:2])
    for secret in (HOST, LOCATION, serial, str(SERIAL), f"{SERIAL >> 16}, {SERIAL & 0xFFFF}", registers):
        assert secret not in found, secret
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_diagnostics_say_when_the_port_does_not_follow_the_serial_number(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**entry_data(), "port": PORT + 1})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["port_follows_serial_number"] is False
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_diagnostics_cannot_say_whether_the_port_follows_a_serial_number_never_read(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never_read(client: object, key: object) -> None:
        return None

    monkeypatch.setattr(f"{DIAGNOSTICS}.value", never_read)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["port_follows_serial_number"] is None
