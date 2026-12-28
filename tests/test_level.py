"""The level the user chooses: which values get an entity, and how certain each says it is."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import POINTS, Certainty, Level
from wavin_calefa_connect.testing import SimulatedModbusDevice

from custom_components.wavin_calefa_connect import DESCRIPTIONS
from custom_components.wavin_calefa_connect.const import (
    ATTR_CERTAINTY,
    CONF_CAPTURE,
    CONF_LEVEL,
    DOMAIN,
)
from custom_components.wavin_calefa_connect.unknown_alarms import load_unknown_alarms

from .conftest import DEVICE, UNIQUE_ID

TRANSLATIONS = Path(__file__).parents[1] / "custom_components" / DOMAIN / "translations"
CERTAINTY = {str(point.key): point.certainty for point in POINTS}
ADMITTED = {
    None: {Certainty.VERIFIED, Certainty.REPORTED},
    "verified": {Certainty.VERIFIED},
    "documented": {Certainty.VERIFIED, Certainty.REPORTED},
    "test": set(Certainty),
}
PUMP = f"sensor.{DEVICE}_pump_demand_code"


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry, options: dict[str, Any]) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _choose(hass: HomeAssistant, entry: MockConfigEntry, level: str) -> None:
    """Choose `level` in the options, as a user does."""
    options: Any = hass.config_entries.options
    flow: ConfigFlowResult = await options.async_init(entry.entry_id)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "level"})
    await options.async_configure(flow["flow_id"], {CONF_LEVEL: level})
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("level", list(ADMITTED))
@pytest.mark.parametrize("capture", [False, True])
async def test_a_level_shows_the_values_as_certain_as_it_asks_for(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    level: str | None,
    capture: bool,
) -> None:
    chosen = {} if level is None else {CONF_LEVEL: level}
    await _set_up(hass, config_entry, {**chosen, CONF_CAPTURE: capture})
    expected = {
        (str(platform), f"{UNIQUE_ID}_{description.key}")
        for platform, descriptions in DESCRIPTIONS.items()
        for description in descriptions
        if CERTAINTY[str(description.point)] in ADMITTED[level]
    }
    found = er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    assert {(entity.domain, entity.unique_id) for entity in found} == expected
    assert [record for record in caplog.records if record.levelname in ("WARNING", "ERROR")
            and "wavin" in record.name] == []
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_every_entity_says_how_certain_its_value_is(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    entity_registry_enabled_by_default: None,
) -> None:
    await _set_up(hass, config_entry, {CONF_LEVEL: "test"})
    points = {f"{UNIQUE_ID}_{description.key}": str(description.point)
              for descriptions in DESCRIPTIONS.values() for description in descriptions}
    shown: set[str] = set()
    for entity in er.async_entries_for_config_entry(entity_registry, config_entry.entry_id):
        state = hass.states.get(entity.entity_id)
        assert state is not None, entity.entity_id
        assert state.attributes[ATTR_CERTAINTY] == CERTAINTY[points[entity.unique_id]], entity.entity_id
        shown.add(state.attributes[ATTR_CERTAINTY])
    assert shown == {str(certainty) for certainty in Certainty}
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_an_entity_a_level_leaves_out_keeps_its_name_and_the_other_options_stay(
    hass: HomeAssistant, config_entry: MockConfigEntry, entity_registry: er.EntityRegistry
) -> None:
    await _set_up(hass, config_entry, {CONF_LEVEL: "test", CONF_CAPTURE: False, "captures_per_rule": 20})
    entity_registry.async_update_entity(PUMP, name="My pump")
    await _choose(hass, config_entry, "documented")
    assert dict(config_entry.options) == {
        CONF_LEVEL: "documented", CONF_CAPTURE: False, "captures_per_rule": 20}
    kept = entity_registry.async_get(PUMP)
    assert kept is not None and kept.name == "My pump"
    state = hass.states.get(PUMP)
    assert state is None or state.state == "unavailable"
    await _choose(hass, config_entry, "test")
    state = hass.states.get(PUMP)
    assert state is not None and (state.state, state.name) == ("1", "Wavin Calefa II My pump")
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_an_entity_the_unit_lacks_is_removed_at_every_level(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    entity_registry: er.EntityRegistry,
) -> None:
    await _set_up(hass, config_entry, {CONF_LEVEL: "test"})
    assert entity_registry.async_get(PUMP) is not None
    del unit.input_registers[7704]
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(PUMP) is None
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_a_known_fault_is_not_taken_for_an_unknown_one_where_its_alarm_is_left_out(
    hass: HomeAssistant, config_entry: MockConfigEntry, unit: SimulatedModbusDevice
) -> None:
    unit.discrete_inputs[6503] = 1
    await _set_up(hass, config_entry, {CONF_LEVEL: "verified"})
    watch = config_entry.runtime_data.unknown_alarms
    assert watch is not None
    await watch.async_idle()
    stored = await load_unknown_alarms(hass, config_entry.entry_id)
    assert (stored["findings"], stored["open"], stored["before"]) == ([], None, None)
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(("code", "state"), [
    (0, "none"), (4, "low_energy"), (9, "high_temp_cutoff"), (99, "unknown_code"),
])
async def test_what_blocks_the_heating_shows_by_name(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    code: int,
    state: str,
) -> None:
    unit.input_registers[7707] = code
    await _set_up(hass, config_entry, {})
    shown = hass.states.get(f"sensor.{DEVICE}_heating_blocked_by")
    assert shown is not None and shown.state == state
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_the_cut_offs_limit_is_in_kelvin_seconds(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    await _set_up(hass, config_entry, {})
    limit = hass.states.get(f"sensor.{DEVICE}_high_temperature_cut_off_limit")
    assert limit is not None
    assert (limit.state, limit.attributes["unit_of_measurement"]) == ("2500", "K·s")
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize("language", ["en", "da"])
def test_every_level_and_certainty_is_translated_alike(language: str) -> None:
    text: dict[str, Any] = json.loads((TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8"))
    levels = text["selector"]["level"]["options"]
    assert set(levels) == {str(level) for level in Level}
    for entities in text["entity"].values():
        for key, entity in entities.items():
            shown = entity["state_attributes"][ATTR_CERTAINTY]["state"]
            assert shown == {"verified": levels["verified"], "reported": levels["documented"],
                             "inferred": levels["test"]}, key
