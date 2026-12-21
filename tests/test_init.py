"""Loading and unloading a unit's config entry, its device, and what it asks of its owner."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import Client, PollRate, Status, UnsupportedDeviceError
from wavin_calefa_connect.testing import (
    FakeClock,
    FunctionCode,
    SimulatedModbusDevice,
    SimulatedModbusGateway,
)

from custom_components.wavin_calefa_connect.const import DOMAIN, MAPPING_REPORT_URL
from custom_components.wavin_calefa_connect.data import CalefaData

from .conftest import DEVICE, UNIQUE_ID, entry_data

OUTDOOR = f"sensor.{DEVICE}_outdoor_temperature"
PRESSURE = f"sensor.{DEVICE}_heating_pressure"


async def test_a_unit_that_does_not_answer_is_retried_later(
    hass: HomeAssistant, config_entry: MockConfigEntry, gateway: SimulatedModbusGateway
) -> None:
    gateway.link_down = True
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_another_unit_at_the_address_is_not_taken_for_the_configured_one(
    hass: HomeAssistant, config_entry: MockConfigEntry, unit: SimulatedModbusDevice
) -> None:
    unit.input_registers[16] += 1
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.reason is not None and UNIQUE_ID in config_entry.reason


async def test_a_unit_that_gives_no_serial_number_is_not_taken_for_the_configured_one(
    hass: HomeAssistant, config_entry: MockConfigEntry, unit: SimulatedModbusDevice
) -> None:
    for number in (14, 15, 16):
        del unit.input_registers[number]
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_connects_and_unload_stops_reading_and_disconnects(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    data: CalefaData = config_entry.runtime_data
    assert data.client.status(Status.CONNECTED).value is True
    assert data.poller is not None and not data.poller.done()

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert data.poller.cancelled()
    assert data.client.status(Status.CONNECTED).value is False


async def test_the_unit_is_a_device_with_its_model_serial_number_firmware_and_hardware(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    device_registry: dr.DeviceRegistry,
) -> None:
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, UNIQUE_ID), config_entry.entry_id
    )
    assert device is not None
    assert (device.manufacturer, device.model, device.name) == ("Wavin", "Calefa II", "Wavin Calefa II")
    assert (device.serial_number, device.sw_version) == (UNIQUE_ID, "2.12")
    assert device.hw_version == str(unit.input_registers[11])
    assert device.config_entry_id == config_entry.entry_id


async def test_a_unit_on_a_firmware_not_known_asks_its_owner_to_map_it_until_a_known_one(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    issue_registry: ir.IssueRegistry,
) -> None:
    unit.input_registers[13] = 13
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    issue = issue_registry.async_get_issue(DOMAIN, f"unknown_firmware_{config_entry.entry_id}")
    assert issue is not None
    assert (issue.translation_key, issue.severity, issue.is_fixable) == (
        "unknown_firmware",
        ir.IssueSeverity.WARNING,
        False,
    )
    assert issue.learn_more_url == MAPPING_REPORT_URL
    assert issue.translation_placeholders == {
        "name": "Wavin Calefa II",
        "firmware": "2.13",
        "report_url": MAPPING_REPORT_URL,
    }

    unit.input_registers[13] = 12
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, f"unknown_firmware_{config_entry.entry_id}") is None
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_a_unit_on_a_known_firmware_raises_no_issue(
    hass: HomeAssistant, loaded: CalefaData, issue_registry: ir.IssueRegistry
) -> None:
    assert [issue for (domain, _), issue in issue_registry.issues.items() if domain == DOMAIN] == []


async def test_the_poller_reads_what_is_due_when_its_time_comes(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.input_registers[20] = 750
    clock.advance(3600)
    state = None
    for _ in range(100):
        await asyncio.sleep(0)
        state = hass.states.get(OUTDOOR)
        if state is not None and state.state == "7.5":
            break
    assert state is not None and state.state == "7.5"


async def test_unloading_logs_nothing_and_leaves_no_status_followed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A disconnect turns the client's status, which nothing may still follow by then."""
    following: set[object] = set()
    followed_at_disconnect: list[int] = []
    subscribe_status = Client.subscribe_status
    disconnect = Client.disconnect

    def tracked(client: Client, *args: Any, **kwargs: Any) -> Callable[[], None]:
        unsubscribe = subscribe_status(client, *args, **kwargs)
        token = object()
        following.add(token)

        def ending() -> None:
            following.discard(token)
            unsubscribe()

        return ending

    async def disconnecting(client: Client) -> None:
        followed_at_disconnect.append(len(following))
        await disconnect(client)

    monkeypatch.setattr(Client, "subscribe_status", tracked)
    monkeypatch.setattr(Client, "disconnect", disconnecting)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert following
    caplog.clear()
    caplog.set_level(logging.INFO)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert followed_at_disconnect == [0, 0]
    logged = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(
            ("custom_components.wavin_calefa_connect", "modbus_event_connect")
        )
        and record.levelno >= logging.INFO
    ]
    assert logged == []


async def test_a_device_the_library_does_not_support_is_not_retried(
    hass: HomeAssistant, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unsupported(self: Client) -> None:
        raise UnsupportedDeviceError("simulated")

    monkeypatch.setattr(Client, "connect", unsupported)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_the_unit_stays_connected_when_its_entities_cannot_be_unloaded(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = config_entry.runtime_data

    async def refuse(*_: object) -> bool:
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", refuse)
    assert not await hass.config_entries.async_unload(config_entry.entry_id)
    assert data.client.status(Status.CONNECTED).value is True
    assert data.poller is not None and not data.poller.done()

    # Home Assistant will not unload the entry again, so the test lets go of the unit.
    data.poller.cancel()
    await asyncio.wait([data.poller])
    await data.client.disconnect()


async def test_every_subscription_ends_when_the_entry_reloads_or_unloads(
    hass: HomeAssistant, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    live: set[int] = set()
    made = 0

    def tracked(subscribe: Callable[..., Callable[[], None]]) -> Callable[..., Callable[[], None]]:
        def subscribing(client: Client, *args: Any, **kwargs: Any) -> Callable[[], None]:
            nonlocal made
            unsubscribe = subscribe(client, *args, **kwargs)
            made += 1
            token = made
            live.add(token)

            def ending() -> None:
                live.discard(token)
                unsubscribe()

            return ending

        return subscribing

    for name in ("subscribe", "subscribe_points", "subscribe_status"):
        monkeypatch.setattr(Client, name, tracked(getattr(Client, name)))
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert made > 0
    assert live == set()


async def test_with_polling_disabled_nothing_is_read_on_a_schedule(
    hass: HomeAssistant, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Wavin Calefa II",
        unique_id=UNIQUE_ID,
        data=entry_data(),
        pref_disable_polling=True,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = entry.runtime_data
    assert data.client.seconds_until_next_poll() is None
    before = hass.states.get(OUTDOOR)
    unit.input_registers[20] = 750
    clock.advance(3600)
    await data.client.poll()
    after = hass.states.get(OUTDOOR)
    assert before is not None and after is not None and after.state == before.state != "7.5"
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("polling", [True, False])
async def test_update_entity_reads_that_entity_from_the_unit(
    hass: HomeAssistant,
    unit: SimulatedModbusDevice,
    gateway: SimulatedModbusGateway,
    polling: bool,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Wavin Calefa II",
        unique_id=UNIQUE_ID,
        data=entry_data(),
        pref_disable_polling=not polling,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    watch = entry.runtime_data.unknown_alarms
    assert watch is not None
    await watch.async_idle()
    assert await async_setup_component(hass, "homeassistant", {})
    unit.input_registers[20] = 750
    gateway.requests.clear()
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": OUTDOOR}, blocking=True
    )
    state = hass.states.get(OUTDOOR)
    assert state is not None and state.state == "7.5"
    assert {(r.address, r.count) for _, r in gateway.requests} == {(20, 1)}
    await hass.config_entries.async_unload(entry.entry_id)


async def test_an_unchanged_unit_is_not_reloaded(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    simulated_link: list[Client],
) -> None:
    await loaded.client.refresh(PollRate.RARE)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(simulated_link) == 1


async def test_a_point_the_unit_no_longer_has_reloads_the_entry_and_loses_its_entity(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    simulated_link: list[Client],
    entity_registry: er.EntityRegistry,
) -> None:
    assert entity_registry.async_get(PRESSURE) is not None
    del unit.input_registers[7310]
    await loaded.client.refresh()
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(simulated_link) == 2
    assert entity_registry.async_get(PRESSURE) is None
    assert entity_registry.async_get(OUTDOOR) is not None


async def test_a_disabled_entity_the_unit_still_has_is_kept(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    kept = entity_registry.async_get(f"sensor.{DEVICE}_t1_temperature")
    assert kept is not None and kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize(("old", "new", "point"), [
    ("binary_sensor", "switch", "standby_enable"),
    ("sensor", "select", "dhw_mode"),
    ("sensor", "number", "heat_curve_supply_max"),
])
async def test_the_entity_of_a_point_now_shown_in_another_domain_is_removed(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    old: str,
    new: str,
    point: str,
) -> None:
    """The unique id stays the point's, so only the domain tells the old entity from the new."""
    config_entry.add_to_hass(hass)
    unique_id = f"{UNIQUE_ID}_{point}"
    stale = entity_registry.async_get_or_create(
        old, DOMAIN, unique_id, config_entry=config_entry
    ).entity_id
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(stale) is None
    assert entity_registry.async_get_entity_id(old, DOMAIN, unique_id) is None
    assert entity_registry.async_get_entity_id(new, DOMAIN, unique_id) is not None
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_the_entities_of_a_platform_that_fails_to_set_up_are_kept(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    standby = entity_registry.async_get_entity_id("switch", DOMAIN, f"{UNIQUE_ID}_standby_enable")
    assert standby is not None
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    async def fail(*_: object) -> None:
        raise RuntimeError("simulated")

    monkeypatch.setattr("custom_components.wavin_calefa_connect.switch.async_setup_entry", fail)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert "simulated" in caplog.text
    assert entity_registry.async_get(standby) is not None
    assert entity_registry.async_get(OUTDOOR) is not None
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


_READS = frozenset({
    FunctionCode.READ_DISCRETE_INPUTS,
    FunctionCode.READ_HOLDING_REGISTERS,
    FunctionCode.READ_INPUT_REGISTERS,
})


async def test_setup_and_reload_write_nothing_to_the_unit(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert unit.requests
    assert {request.function for request in unit.requests} <= _READS
