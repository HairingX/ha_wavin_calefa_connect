"""Faults no known alarm bit explains: every address is read when one shows and when it clears,
and what came and went with it is kept."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import PointKey
from wavin_calefa_connect.testing import (
    SERIAL_NUMBER,
    FakeClock,
    FunctionCode,
    SimulatedModbusDevice,
    SimulatedModbusGateway,
    simulated_unit,
)

from custom_components.wavin_calefa_connect.const import DOMAIN, UNKNOWN_ALARMS_KEPT
from custom_components.wavin_calefa_connect.data import CalefaData
from custom_components.wavin_calefa_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.wavin_calefa_connect.mapping import REDACTED, load_mappings
from custom_components.wavin_calefa_connect.unknown_alarms import (
    DESCRIBED,
    UnknownAlarmWatch,
    describe,
    load_unknown_alarms,
)

from .conftest import UNIQUE_ID, entry_data

UNKNOWN_BIT = 7305
"""A discrete input the unit has that no point reads."""
PRESSURE = 7310
"""The input register of the heating pressure, in hundredths of a bar."""
PRESSURE_ALARM = 7308
"""The discrete input of the warning "heating pressure critically low", which the simulated unit
shows."""
FAULT_CODE = 10670
"""The input register of the code the display shows."""


@pytest.fixture
def unit() -> SimulatedModbusDevice:
    """A unit that shows no warning, and the pressure of a full heating circuit."""
    found = simulated_unit()
    found.discrete_inputs[1] = 0
    found.discrete_inputs[PRESSURE_ALARM] = 0
    found.input_registers[FAULT_CODE] = 0
    found.input_registers[PRESSURE] = 120
    return found


def _watch(data: CalefaData) -> UnknownAlarmWatch:
    assert data.unknown_alarms is not None
    return data.unknown_alarms


async def _poll(hass: HomeAssistant, data: CalefaData, clock: FakeClock) -> None:
    clock.advance(3600)
    await data.client.poll()
    await hass.async_block_till_done()
    await _watch(data).async_idle()


def _read_everything(unit: SimulatedModbusDevice) -> bool:
    """Whether the unit was asked for an address no point reads, as only a read of every address
    asks."""
    return any(
        request.function is FunctionCode.READ_DISCRETE_INPUTS
        and request.address <= UNKNOWN_BIT < request.address + request.count
        for request in unit.requests
    )


async def _raise_unknown(hass: HomeAssistant, data: CalefaData, clock: FakeClock,
                         unit: SimulatedModbusDevice) -> None:
    unit.discrete_inputs[1] = 1
    unit.discrete_inputs[UNKNOWN_BIT] = 1
    unit.input_registers[PRESSURE] = 70
    await _poll(hass, data, clock)


async def _clear(hass: HomeAssistant, data: CalefaData, clock: FakeClock,
                 unit: SimulatedModbusDevice) -> None:
    unit.discrete_inputs[1] = 0
    unit.discrete_inputs[UNKNOWN_BIT] = 0
    unit.input_registers[PRESSURE] = 80
    await _poll(hass, data, clock)


async def test_a_warning_no_known_alarm_explains_keeps_what_came_and_went_with_it(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    unit.input_registers[12801] += 100  # a temperature that only drifts, and stays drifted
    with caplog.at_level(logging.INFO):
        await _raise_unknown(hass, loaded, clock, unit)
        assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is not None
        assert "raised system_warning, which no known alarm explains" in caplog.text
        await _clear(hass, loaded, clock, unit)
    stored = await load_unknown_alarms(hass, config_entry.entry_id)
    assert stored["open"] is None
    [found] = stored["findings"]
    assert found["raised"] == ["system_warning"]
    assert found["known_alarms_on"] == []
    assert [
        (c["space"], c["number"], c["before"], c["during"], c["after"], c["returned"])
        for c in found["candidates"]
    ] == [
        ("discrete_input", 1, 0, 1, 0, True),
        ("discrete_input", UNKNOWN_BIT, 0, 1, 0, True),
        ("input", PRESSURE, 120, 70, 80, False),
    ]
    assert f"discrete_input {UNKNOWN_BIT}: 0 -> 1 -> 0" in caplog.text


async def test_a_warning_a_known_alarm_explains_reads_nothing_more(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.requests.clear()
    unit.discrete_inputs[1] = 1
    unit.discrete_inputs[7703] = 1  # the outdoor sensor failure
    await _poll(hass, loaded, clock)
    assert not _read_everything(unit)
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is None


async def test_an_error_rising_beside_a_known_warning_is_read(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.discrete_inputs[1] = 1
    unit.discrete_inputs[7703] = 1
    await _poll(hass, loaded, clock)
    unit.requests.clear()
    unit.discrete_inputs[2] = 1
    await _poll(hass, loaded, clock)
    assert _read_everything(unit)
    stored = await load_unknown_alarms(hass, config_entry.entry_id)
    assert stored["open"] is not None
    assert stored["open"]["raised"] == ["system_error"]
    assert stored["open"]["known_alarms_on"] == ["outdoor_sensor_failure"]
    unit.discrete_inputs[2] = 0
    await _poll(hass, loaded, clock)
    [found] = (await load_unknown_alarms(hass, config_entry.entry_id))["findings"]
    assert found["raised"] == ["system_error"]
    candidates = {(c["space"], c["number"]) for c in found["candidates"]}
    assert ("discrete_input", 2) in candidates
    assert ("discrete_input", 7703) not in candidates  # it stays on after the error cleared


async def test_a_warning_showing_at_start_with_no_known_alarm_is_taken_as_unknown(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.discrete_inputs[1] = 1
    unit.discrete_inputs[UNKNOWN_BIT] = 1
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = config_entry.runtime_data
    await _watch(data).async_idle()
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is not None
    await _clear(hass, data, clock, unit)
    [found] = (await load_unknown_alarms(hass, config_entry.entry_id))["findings"]
    assert found["before_at"] is None
    assert ("discrete_input", UNKNOWN_BIT) in {(c["space"], c["number"]) for c in found["candidates"]}
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_a_fault_showing_over_a_restart_is_closed_after_it(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _watch(config_entry.runtime_data).async_idle()
    await _raise_unknown(hass, config_entry.runtime_data, clock, unit)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = config_entry.runtime_data
    await _watch(data).async_idle()
    await _clear(hass, data, clock, unit)
    stored = await load_unknown_alarms(hass, config_entry.entry_id)
    [found] = stored["findings"]
    assert found["before_at"] is not None  # the read before the fault outlived the restart
    assert ("input", PRESSURE, 120, 70, 80) in {
        (c["space"], c["number"], c["before"], c["during"], c["after"]) for c in found["candidates"]
    }
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_the_registers_that_identify_the_unit_are_never_read_or_kept(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.requests.clear()
    await _raise_unknown(hass, loaded, clock, unit)
    await _clear(hass, loaded, clock, unit)
    identifying = {*range(15, 19)}
    asked = {
        request.address + offset
        for request in unit.requests
        if request.function is FunctionCode.READ_INPUT_REGISTERS
        for offset in range(request.count)
    }
    assert not identifying & asked
    held = {
        request.address + offset
        for request in unit.requests
        if request.function is FunctionCode.READ_HOLDING_REGISTERS
        for offset in range(request.count)
    }
    assert not set(range(10, 26)) & held
    stored = await load_unknown_alarms(hass, config_entry.entry_id)
    assert stored["before"] is not None
    assert not identifying & {int(number) for number in stored["before"]["values"]["input"]}
    assert not set(range(10, 26)) & {int(number) for number in stored["before"]["values"]["holding"]}
    assert str(SERIAL_NUMBER) not in json.dumps(stored)


async def test_a_read_that_fails_is_logged_and_the_watch_goes_on(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    gateway: SimulatedModbusGateway,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    unit.discrete_inputs[1] = 1
    clock.advance(3600)
    await loaded.client.poll()  # the summary is read while the link still answers
    gateway.link_down = True
    await hass.async_block_till_done()
    await _watch(loaded).async_idle()
    assert "Could not read the addresses" in caplog.text
    gateway.link_down = False
    await _clear(hass, loaded, clock, unit)
    await _raise_unknown(hass, loaded, clock, unit)
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is not None


async def test_only_the_latest_faults_are_kept(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    for _ in range(UNKNOWN_ALARMS_KEPT + 1):
        await _raise_unknown(hass, loaded, clock, unit)
        await _clear(hass, loaded, clock, unit)
    findings = (await load_unknown_alarms(hass, config_entry.entry_id))["findings"]
    assert len(findings) == UNKNOWN_ALARMS_KEPT


async def test_nothing_is_read_by_itself_with_polling_disabled(
    hass: HomeAssistant, unit: SimulatedModbusDevice
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Wavin Calefa II", unique_id=UNIQUE_ID,
                            data=entry_data(), pref_disable_polling=True)
    unit.discrete_inputs[1] = 1
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _watch(entry.runtime_data).async_idle()
    assert not _read_everything(unit)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_the_diagnostics_show_the_unknown_faults(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    await _raise_unknown(hass, loaded, clock, unit)
    await _clear(hass, loaded, clock, unit)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["unknown_alarms"] == await load_unknown_alarms(hass, config_entry.entry_id)
    assert len(diagnostics["unknown_alarms"]["findings"]) == 1


async def test_the_unknown_faults_are_removed_with_the_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _watch(config_entry.runtime_data).async_idle()
    await _raise_unknown(hass, config_entry.runtime_data, clock, unit)
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is not None
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    stored = await load_unknown_alarms(hass, config_entry.entry_id)
    assert stored == {"findings": [], "open": None, "before": None}


async def test_a_summary_the_unit_refuses_starts_nothing(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.faults[(FunctionCode.READ_DISCRETE_INPUTS, 1)] = 2  # illegal data address
    unit.discrete_inputs[UNKNOWN_BIT] = 1
    unit.requests.clear()
    await _poll(hass, loaded, clock)
    assert loaded.client.value(PointKey.SYSTEM_WARNING) is not None
    assert not _read_everything(unit)
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is None


async def test_a_fault_whose_clearing_could_not_be_read_is_not_mixed_with_the_next(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    gateway: SimulatedModbusGateway,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _raise_unknown(hass, loaded, clock, unit)
    unit.discrete_inputs[1] = 0
    clock.advance(3600)
    await loaded.client.poll()  # the clearing is read while the link still answers
    gateway.link_down = True
    await hass.async_block_till_done()
    await _watch(loaded).async_idle()
    gateway.link_down = False
    await _raise_unknown(hass, loaded, clock, unit)
    assert "cleared while it could not be read, so it is not kept" in caplog.text
    second = (await load_unknown_alarms(hass, config_entry.entry_id))["open"]
    assert second is not None
    await _clear(hass, loaded, clock, unit)
    [found] = (await load_unknown_alarms(hass, config_entry.entry_id))["findings"]
    assert found["started_at"] == second["read"]["taken_at"]


async def test_every_address_is_read_again_when_a_known_warning_clears(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    first = (await load_unknown_alarms(hass, config_entry.entry_id))["before"]
    unit.discrete_inputs[1] = 1
    unit.discrete_inputs[7703] = 1
    await _poll(hass, loaded, clock)
    unit.requests.clear()
    unit.discrete_inputs[1] = 0
    unit.discrete_inputs[7703] = 0
    await _poll(hass, loaded, clock)
    assert _read_everything(unit)
    again = (await load_unknown_alarms(hass, config_entry.entry_id))["before"]
    assert first is not None and again is not None
    assert again["taken_at"] > first["taken_at"]


async def test_an_unexpected_error_is_logged_and_the_watch_goes_on(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    read_mapped = loaded.client.read_mapped

    async def broken(snapshot: object) -> object:
        raise ValueError("broken")

    monkeypatch.setattr(loaded.client, "read_mapped", broken)
    await _raise_unknown(hass, loaded, clock, unit)
    assert "Unexpected error watching Wavin Calefa II for an unknown fault" in caplog.text
    monkeypatch.setattr(loaded.client, "read_mapped", read_mapped)
    await _poll(hass, loaded, clock)
    await _clear(hass, loaded, clock, unit)
    await _raise_unknown(hass, loaded, clock, unit)
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is not None


async def test_a_read_still_running_is_stopped_before_the_unit_is_let_go(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = config_entry.runtime_data
    await _watch(data).async_idle()
    reading = asyncio.Event()

    async def slow(snapshot: object) -> object:
        reading.set()
        await asyncio.Event().wait()
        raise AssertionError("never answered")

    monkeypatch.setattr(data.client, "read_mapped", slow)
    unit.discrete_inputs[1] = 1
    clock.advance(3600)
    await data.client.poll()
    await reading.wait()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert "Could not read the addresses" not in caplog.text
    assert "Unexpected error" not in caplog.text
    assert (await load_unknown_alarms(hass, config_entry.entry_id))["open"] is None


def test_the_log_names_only_the_first_candidates() -> None:
    candidates = [{"space": "input", "number": n, "before": 0, "during": 1, "after": 0}
                  for n in range(DESCRIBED + 5)]
    described = describe(candidates)
    assert described.startswith("input 0: 0 -> 1 -> 0; ")
    assert f"input {DESCRIBED}:" not in described
    assert described.endswith("; and 5 more")
    assert describe(candidates[:1]) == "input 0: 0 -> 1 -> 0"
    assert describe([]) == "none"


async def test_mappings_stored_before_the_network_address_was_redacted_are_redacted(
    hass: HomeAssistant, hass_storage: dict[str, object]
) -> None:
    taken_at = datetime(2026, 12, 1, tzinfo=UTC).isoformat()
    hass_storage[f"{DOMAIN}.mappings.old"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.mappings.old",
        "data": {"mappings": [{
            "baseline": {"taken_at": taken_at, "values": {"input": {"14": 3, "17": 49320, "18": 1345}},
                         "missing": {}},
            "steps": [{"changes": [
                {"space": "input", "number": 18, "before": 1345, "after": 1346, "bits": [0]},
                {"space": "input", "number": 14, "before": 3, "after": 4, "bits": [0, 1, 2]},
            ]}],
            "title": "kept as it is",
        }]},
    }
    [found] = await load_mappings(hass, "old")
    assert found["baseline"]["values"]["input"] == {"14": 3, "17": REDACTED, "18": REDACTED}
    assert found["steps"][0]["changes"] == [
        {"space": "input", "number": 18, "before": REDACTED, "after": REDACTED, "bits": []},
        {"space": "input", "number": 14, "before": 3, "after": 4, "bits": [0, 1, 2]},
    ]
    assert found["title"] == "kept as it is"
