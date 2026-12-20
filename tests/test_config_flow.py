"""Adding a unit, and changing where it is reached."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import probatio
import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import Client, Status, UnsupportedDeviceError, port_from_serial_number
from wavin_calefa_connect.testing import SERIAL_NUMBER, SimulatedModbusDevice

from custom_components.wavin_calefa_connect.config_flow import (
    SCHEMA,
    Unit,
    WavinCalefaConnectConfigFlow,
)
from custom_components.wavin_calefa_connect.const import CONF_UNIT_ID, DOMAIN
from custom_components.wavin_calefa_connect.data import CalefaData

from .conftest import HOST, PORT, UNIQUE_ID, entry_data, suggested_values

FLOW = "custom_components.wavin_calefa_connect.config_flow"


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "user"
    return result["flow_id"]


async def _submit(
    hass: HomeAssistant, flow_id: str, user_input: dict[str, Any]
) -> ConfigFlowResult:
    # HA declares the flow manager's user input as a bare `dict`.
    flow: Any = hass.config_entries.flow
    result: ConfigFlowResult = await flow.async_configure(flow_id, user_input)
    return result


async def test_a_unit_is_added_by_its_serial_number_at_its_own_port(
    hass: HomeAssistant, simulated_link: list[Client]
) -> None:
    flow = await _start(hass)
    result = await _submit(hass, flow, {CONF_HOST: f" {HOST} ", CONF_PORT: PORT, CONF_UNIT_ID: 1})
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result.get("title") == "Wavin Calefa II"
    assert result.get("data") == {CONF_HOST: HOST, CONF_PORT: PORT, CONF_UNIT_ID: 1}
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.unique_id == UNIQUE_ID
    await hass.async_block_till_done()
    # The client the flow identified the unit with is let go of.
    assert simulated_link[0].status(Status.CONNECTED).value is False
    await hass.config_entries.async_unload(entry.entry_id)


def test_the_form_asks_for_the_port_and_suggests_unit_id_1() -> None:
    """The unit serves Modbus TCP on a port of its own, so no port is suggested."""
    defaults = {str(key): key.default for key in SCHEMA.schema}
    assert defaults[CONF_PORT] is probatio.UNDEFINED
    assert defaults[CONF_UNIT_ID]() == 1


async def test_an_address_where_nothing_answers_is_reported_and_can_be_corrected(
    hass: HomeAssistant,
) -> None:
    flow = await _start(hass)
    result = await _submit(hass, flow, entry_data(host="nothing.example"))
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {"base": "cannot_connect"}
    result = await _submit(hass, flow, entry_data())
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(hass.config_entries.async_entries(DOMAIN)[0].entry_id)


async def test_an_empty_host_is_refused_before_anything_is_sent(
    hass: HomeAssistant, simulated_link: list[Client]
) -> None:
    flow = await _start(hass)
    result = await _submit(hass, flow, entry_data(host="  "))
    assert result.get("errors") == {CONF_HOST: "invalid_host"}
    assert simulated_link == []


async def test_a_unit_without_a_serial_number_cannot_be_added(
    hass: HomeAssistant, unit: SimulatedModbusDevice
) -> None:
    for address in (14, 15, 16):
        del unit.input_registers[address]
    flow = await _start(hass)
    result = await _submit(hass, flow, entry_data())
    assert result.get("errors") == {"base": "no_serial_number"}


async def test_adding_a_configured_unit_again_moves_it_to_the_new_address(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_HOST: "old.example"}
    )
    flow = await _start(hass)
    result = await _submit(hass, flow, entry_data())
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "already_configured"
    assert config_entry.data[CONF_HOST] == HOST


async def test_reconfigure_shows_the_current_settings(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result.get("type") is FlowResultType.FORM
    assert suggested_values(result) == {CONF_HOST: HOST, CONF_PORT: PORT, CONF_UNIT_ID: 1}


async def test_reconfigure_moves_a_loaded_unit_to_its_new_port(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    result = await config_entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result["flow_id"], {**entry_data(), CONF_PORT: PORT + 1})
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "reconfigure_successful"
    await hass.async_block_till_done()
    assert config_entry.data[CONF_PORT] == PORT + 1
    assert config_entry.state is ConfigEntryState.LOADED


async def test_reconfigure_refuses_another_unit(
    hass: HomeAssistant, config_entry: MockConfigEntry, unit: SimulatedModbusDevice
) -> None:
    config_entry.add_to_hass(hass)
    unit.input_registers[16] += 1
    result = await config_entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result["flow_id"], entry_data())
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "wrong_device"


async def test_reconfigure_reports_an_address_where_nothing_answers(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result["flow_id"], entry_data(host="nothing.example"))
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {"base": "cannot_connect"}
    assert config_entry.data[CONF_HOST] == HOST


async def test_a_device_the_library_does_not_support_is_reported(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unsupported(settings: Mapping[str, Any]) -> Unit:
        raise UnsupportedDeviceError("simulated")

    monkeypatch.setattr(f"{FLOW}.identify", unsupported)
    flow = await _start(hass)
    result = await _submit(hass, flow, entry_data())
    assert result.get("errors") == {"base": "unsupported_device"}


async def test_an_unexpected_error_is_logged_and_reported(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing(settings: Mapping[str, Any]) -> Unit:
        raise RuntimeError("simulated")

    monkeypatch.setattr(f"{FLOW}.identify", failing)
    flow = await _start(hass)
    result = await _submit(hass, flow, entry_data())
    assert result.get("errors") == {"base": "unknown"}
    assert "Unexpected error while connecting to the unit" in caplog.text


async def _searched(hass: HomeAssistant, result: ConfigFlowResult) -> ConfigFlowResult:
    """The form a search for the port returns to, once the search has ended."""
    assert result.get("type") is FlowResultType.SHOW_PROGRESS
    assert result.get("progress_action") == "finding_port"
    assert result.get("description_placeholders") == {CONF_HOST: HOST}
    await hass.async_block_till_done()
    done = await _submit_nothing(hass, result["flow_id"])
    return done


async def _submit_nothing(hass: HomeAssistant, flow_id: str) -> ConfigFlowResult:
    flow: Any = hass.config_entries.flow
    result: ConfigFlowResult = await flow.async_configure(flow_id)
    return result


async def test_a_port_left_empty_is_searched_for_and_filled_in(hass: HomeAssistant) -> None:
    flow = await _start(hass)
    result = await _searched(hass, await _submit(hass, flow, {CONF_HOST: f" {HOST} ", CONF_UNIT_ID: 1}))
    assert result.get("type") is FlowResultType.FORM
    assert result.get("step_id") == "user"
    assert result.get("errors") == {}
    assert suggested_values(result) == {CONF_HOST: HOST, CONF_PORT: PORT, CONF_UNIT_ID: 1}
    result = await _submit(hass, flow, entry_data())
    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result.get("data") == entry_data()
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(hass.config_entries.async_entries(DOMAIN)[0].entry_id)


async def test_the_port_found_is_1_followed_by_the_serial_numbers_last_four_digits() -> None:
    assert port_from_serial_number(SERIAL_NUMBER) == PORT


async def test_a_port_that_is_not_found_is_reported_and_can_be_entered(hass: HomeAssistant) -> None:
    flow = await _start(hass)
    result = await _submit(hass, flow, {CONF_HOST: "nothing.example", CONF_UNIT_ID: 1})
    assert result.get("type") is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    result = await _submit_nothing(hass, flow)
    assert result.get("step_id") == "user"
    assert result.get("errors") == {"base": "port_not_found"}
    assert suggested_values(result) == {CONF_HOST: "nothing.example", CONF_PORT: None, CONF_UNIT_ID: 1}


async def test_a_search_that_fails_is_logged_and_reported(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def failing(host: str, unit_id: int) -> int | None:
        raise RuntimeError("simulated")

    monkeypatch.setattr(f"{FLOW}.search_port", failing)
    flow = await _start(hass)
    result = await _submit(hass, flow, {CONF_HOST: HOST, CONF_UNIT_ID: 1})
    await hass.async_block_till_done()
    result = await _submit_nothing(hass, flow)
    assert result.get("errors") == {"base": "unknown"}
    assert "Unexpected error while searching for the unit's port" in caplog.text


async def test_an_empty_host_without_a_port_is_refused_before_anything_is_sent(
    hass: HomeAssistant, simulated_link: list[Client]
) -> None:
    flow = await _start(hass)
    result = await _submit(hass, flow, {CONF_HOST: "  ", CONF_UNIT_ID: 1})
    assert result.get("errors") == {CONF_HOST: "invalid_host"}
    assert simulated_link == []


async def test_reconfigure_searches_for_a_port_left_empty(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, CONF_PORT: 1})
    result = await config_entry.start_reconfigure_flow(hass)
    result = await _searched(hass, await _submit(hass, result["flow_id"], {CONF_HOST: HOST, CONF_UNIT_ID: 1}))
    assert result.get("step_id") == "reconfigure"
    assert suggested_values(result)[CONF_PORT] == PORT
    result = await _submit(hass, result["flow_id"], entry_data())
    assert result.get("reason") == "reconfigure_successful"
    await hass.async_block_till_done()
    assert config_entry.data[CONF_PORT] == PORT


async def test_the_search_step_without_a_search_ends_the_flow(hass: HomeAssistant) -> None:
    flow = WavinCalefaConnectConfigFlow()
    flow.hass = hass
    result = await flow.async_step_find_port()
    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "unknown"
