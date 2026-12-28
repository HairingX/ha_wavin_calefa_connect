"""What the entities show, when they are unavailable, and what they write."""

from __future__ import annotations

import asyncio
import dataclasses
import re
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.number.const import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.components.select import ATTR_OPTION, SERVICE_SELECT_OPTION
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import DataValue, DhwMode, InvalidValueError, Point, PointKey, Quality
from wavin_calefa_connect.testing import (
    FakeClock,
    FunctionCode,
    SimulatedModbusDevice,
    SimulatedModbusGateway,
)

from custom_components.wavin_calefa_connect.binary_sensor import BINARY_SENSORS
from custom_components.wavin_calefa_connect.const import CONF_LEVEL, DOMAIN
from custom_components.wavin_calefa_connect.data import CalefaData
from custom_components.wavin_calefa_connect.entity import usable
from custom_components.wavin_calefa_connect.number import NUMBERS, CalefaNumber
from custom_components.wavin_calefa_connect.select import SELECTS, CalefaSelect
from custom_components.wavin_calefa_connect.sensor import SENSORS, CalefaSensor
from custom_components.wavin_calefa_connect.switch import SWITCHES, CalefaSwitch

from .conftest import DEVICE, UNIQUE_ID

OUTDOOR = f"sensor.{DEVICE}_outdoor_temperature"
ROOM_SETPOINT = f"number.{DEVICE}_room_temperature_setpoint"
SLOPE = f"number.{DEVICE}_heat_curve_slope"
STANDBY = f"switch.{DEVICE}_standby"
BLOCK_HOT_WATER = f"switch.{DEVICE}_block_hot_water"
HOT_WATER_MODE = f"select.{DEVICE}_hot_water_mode"


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state.state


def _entity_id(registry: er.EntityRegistry, platform: str, point: str) -> str:
    entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{UNIQUE_ID}_{point}")
    assert entity_id is not None, point
    return entity_id


async def _poll(hass: HomeAssistant, data: CalefaData, clock: FakeClock) -> None:
    clock.advance(3600)
    await data.client.poll()
    await hass.async_block_till_done()


def test_a_value_is_shown_when_the_library_says_its_quality_has_something_to_show(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def only_missing(self: Quality) -> bool:
        return self is Quality.MISSING

    monkeypatch.setattr(Quality, "shows_a_value", property(only_missing))
    now = dt_util.utcnow()
    assert usable(DataValue(None, Quality.MISSING, now))
    assert not usable(DataValue(21.5, Quality.GOOD, now))
    assert not usable(None)


async def test_every_described_point_the_unit_has_is_an_entity_with_its_defaults(
    hass: HomeAssistant, loaded: CalefaData, entity_registry: er.EntityRegistry
) -> None:
    for platform, descriptions in (
        ("sensor", SENSORS),
        ("binary_sensor", BINARY_SENSORS),
        ("number", NUMBERS),
        ("select", SELECTS),
        ("switch", SWITCHES),
    ):
        for description in descriptions:
            unique_id = f"{UNIQUE_ID}_{description.point}"
            found = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)
            assert (found is not None) is loaded.client.has(description.point), description.point
            if found is None:
                continue
            entry = entity_registry.async_get(found)
            assert entry is not None
            assert entry.entity_category == description.entity_category, description.point
            disabled = entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            assert disabled is not description.entity_registry_enabled_default, description.point


async def test_readings_carry_their_units(hass: HomeAssistant, loaded: CalefaData) -> None:
    units = {
        OUTDOOR: "°C",
        f"sensor.{DEVICE}_heating_pressure": "bar",
        f"sensor.{DEVICE}_cold_water_flow": "L/h",
        f"sensor.{DEVICE}_hot_water_valve_opening": "%",
        ROOM_SETPOINT: "°C",
    }
    for entity_id, unit in units.items():
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == unit, entity_id
    slope = hass.states.get(SLOPE)
    assert slope is not None and ATTR_UNIT_OF_MEASUREMENT not in slope.attributes


async def test_a_temperature_shows_the_unit_s_value(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    unit.input_registers[20] = 0x10000 - 125  # the word of -1.25 °C
    await _poll(hass, loaded, clock)
    assert _state(hass, OUTDOOR) == "-1.25"


async def test_a_state_shows_by_its_name(
    hass: HomeAssistant, loaded: CalefaData, entity_registry: er.EntityRegistry
) -> None:
    state = hass.states.get(_entity_id(entity_registry, "sensor", "dhw_circulation_state"))
    assert state is not None
    assert state.state in state.attributes["options"]
    assert state.state == str(state.state).lower() and not state.state.isdigit()


async def test_the_heating_pump_is_on_while_it_runs_and_proven(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    pump = f"binary_sensor.{DEVICE}_heating_pump"
    for raw, expected in ((1, "on"), (0, "off"), (255, STATE_UNKNOWN)):
        unit.input_registers[7705] = raw
        await _poll(hass, loaded, clock)
        assert _state(hass, pump) == expected
    state = hass.states.get(pump)
    assert state is not None
    assert (state.attributes["device_class"], state.attributes["certainty"]) == ("running", "verified")


async def test_no_reading_shows_as_unknown(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    unit.input_registers[20] = 0x7FFF
    await _poll(hass, loaded, clock)
    assert _state(hass, OUTDOOR) == STATE_UNKNOWN


async def test_a_value_of_no_kind_a_sensor_shows_is_unknown(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = next(each for each in SENSORS if each.point == PointKey.OUTDOOR_TEMP)
    sensor = CalefaSensor(loaded, description)
    monkeypatch.setattr(sensor, "_current", lambda: True)
    getattr(sensor, "_show")()
    assert sensor.native_value is None


async def test_everything_is_unavailable_while_the_unit_does_not_answer(
    hass: HomeAssistant,
    loaded: CalefaData,
    gateway: SimulatedModbusGateway,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    before = _state(hass, OUTDOOR)
    gateway.link_down = True
    await _poll(hass, loaded, clock)
    assert _state(hass, OUTDOOR) == before, "one unanswered poll keeps the entities available"
    await _poll(hass, loaded, clock)
    await _poll(hass, loaded, clock)
    assert _state(hass, OUTDOOR) == STATE_UNAVAILABLE
    assert _state(hass, ROOM_SETPOINT) == STATE_UNAVAILABLE

    gateway.link_down = False
    unit.input_registers[20] = 2400
    await _poll(hass, loaded, clock)
    assert _state(hass, OUTDOOR) == "24.0"


async def test_an_alarm_bit_is_a_problem_sensor(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    entity_registry: er.EntityRegistry,
) -> None:
    entity_id = _entity_id(entity_registry, "binary_sensor", "system_error")
    assert _state(hass, entity_id) == "off"
    unit.discrete_inputs[2] = 1
    await _poll(hass, loaded, clock)
    assert _state(hass, entity_id) == "on"
    state = hass.states.get(entity_id)
    assert state is not None and state.attributes["device_class"] == "problem"


async def test_the_active_fault_shows_the_displays_code_and_what_it_means(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    entity_registry: er.EntityRegistry,
) -> None:
    """The simulated unit shows warning 45, as the unit did when it was read."""
    fault = _entity_id(entity_registry, "sensor", "active_fault")
    code = _entity_id(entity_registry, "sensor", "active_fault_code")
    alarm = _entity_id(entity_registry, "binary_sensor", "heating_pressure_critically_low")
    assert (fault, code, alarm) == (
        f"sensor.{DEVICE}_active_fault",
        f"sensor.{DEVICE}_active_fault_code",
        f"binary_sensor.{DEVICE}_heating_pressure_critically_low",
    )
    assert (_state(hass, fault), _state(hass, code), _state(hass, alarm)) == (
        "heating_pressure_critically_low", "45", "on"
    )
    state = hass.states.get(fault)
    assert state is not None and state.attributes["device_class"] == "enum"
    assert "unknown_code" in state.attributes["options"]

    unit.discrete_inputs[1] = 0
    unit.discrete_inputs[7308] = 0
    unit.input_registers[10670] = 0
    await _poll(hass, loaded, clock)
    assert (_state(hass, fault), _state(hass, code), _state(hass, alarm)) == ("none", "0", "off")


async def test_a_code_with_no_known_meaning_shows_as_an_unknown_fault_beside_its_number(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    entity_registry: er.EntityRegistry,
) -> None:
    unit.input_registers[10670] = 12
    await _poll(hass, loaded, clock)
    assert _state(hass, _entity_id(entity_registry, "sensor", "active_fault")) == "unknown_code"
    assert _state(hass, _entity_id(entity_registry, "sensor", "active_fault_code")) == "12"


async def test_a_code_the_unit_does_not_report_shows_as_unknown(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    entity_registry: er.EntityRegistry,
) -> None:
    unit.input_registers[10670] = 255
    await _poll(hass, loaded, clock)
    assert _state(hass, _entity_id(entity_registry, "sensor", "active_fault")) == STATE_UNKNOWN
    assert _state(hass, _entity_id(entity_registry, "sensor", "active_fault_code")) == STATE_UNKNOWN


@pytest.mark.parametrize(("language", "text"), [
    ("en", "Fault 45: Heating circuit pressure critically low"),
    ("da", "Fault 45: Trykket i varmekredsen er kritisk lavt"),
])
async def test_a_message_can_tell_the_fault_in_home_assistants_language(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    language: str,
    text: str,
) -> None:
    """As the README's example: state_translated gives the text in Home Assistant's language.
    The entities are named, and their ids made, in that language too."""
    hass.config.language = language
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    code = _entity_id(entity_registry, "sensor", "active_fault_code")
    fault = _entity_id(entity_registry, "sensor", "active_fault")
    message = Template(
        f"Fault {{{{ states('{code}') }}}}: {{{{ state_translated('{fault}') }}}}", hass
    ).async_render()
    assert message == text
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_a_number_writes_its_value_and_offers_the_range_it_can_be_written_with(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice
) -> None:
    state = hass.states.get(ROOM_SETPOINT)
    assert state is not None
    assert (state.attributes["min"], state.attributes["max"], state.attributes["step"]) == (
        10.0,
        30.0,
        0.01,
    )
    await hass.services.async_call(
        "number",
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: ROOM_SETPOINT, ATTR_VALUE: 21.5},
        blocking=True,
    )
    assert unit.holding_registers[7501] == 2150
    assert _state(hass, ROOM_SETPOINT) == "21.5"


async def test_the_heat_curve_slope_is_a_setting_written_in_tenths(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    entity_registry: er.EntityRegistry,
) -> None:
    entry = entity_registry.async_get(SLOPE)
    assert entry is not None and entry.entity_category is EntityCategory.CONFIG
    await hass.services.async_call(
        "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: SLOPE, ATTR_VALUE: 0.8}, blocking=True
    )
    assert unit.holding_registers[7701] == 8
    assert _state(hass, SLOPE) == "0.8"


async def test_a_write_the_unit_refuses_is_reported(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice
) -> None:
    unit.faults[(FunctionCode.WRITE_SINGLE_REGISTER, 7501)] = 0x04
    unit.faults[(FunctionCode.WRITE_MULTIPLE_REGISTERS, 7501)] = 0x04
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            "number",
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: ROOM_SETPOINT, ATTR_VALUE: 21.5},
            blocking=True,
        )
    assert raised.value.translation_key == "write_refused"


async def test_a_value_the_point_cannot_take_is_a_validation_error(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_: object) -> bool:
        raise InvalidValueError("simulated")

    monkeypatch.setattr(loaded.client, "write", refuse)
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            "number",
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: ROOM_SETPOINT, ATTR_VALUE: 21.5},
            blocking=True,
        )
    assert raised.value.translation_key == "invalid_value"


async def test_a_number_without_a_value_shows_none(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = CalefaNumber(loaded, NUMBERS[0])
    monkeypatch.setattr(number, "_current", lambda: None)
    getattr(number, "_show")()
    assert number.native_value is None


async def test_a_number_of_a_point_written_with_any_value_in_its_range_has_no_step_of_its_own(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    point = loaded.client.points[NUMBERS[0].point]
    span = point.write_range()
    assert span is not None

    def any_value(self: Point[Any]) -> Any:
        return dataclasses.replace(span, step=None)

    monkeypatch.setattr(type(point), "write_range", any_value)
    number = CalefaNumber(loaded, NUMBERS[0])
    assert not hasattr(number, "_attr_native_step")


async def test_a_number_of_a_point_without_a_range_to_write_is_refused(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_range(self: Point[Any]) -> None:
        return None

    point = NUMBERS[0].point
    monkeypatch.setattr(type(loaded.client.points[point]), "write_range", no_range)
    with pytest.raises(ValueError, match=str(point)):
        CalefaNumber(loaded, NUMBERS[0])


async def test_the_entities_of_points_the_unit_lacks_are_not_made(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    entity_registry: er.EntityRegistry,
) -> None:
    del unit.holding_registers[7701]
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get_entity_id("number", DOMAIN, f"{UNIQUE_ID}_heat_curve_slope") is None
    assert entity_registry.async_get(ROOM_SETPOINT) is not None
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_the_readmes_examples_name_entities_the_unit_gets(hass: HomeAssistant, loaded: CalefaData) -> None:
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    examples = re.findall(r"entity_id: (\S+)\s+# your unit's (.+?)(?: sensor)?$", readme, re.MULTILINE)
    assert examples
    for entity_id, name in examples:
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.attributes.get(ATTR_FRIENDLY_NAME) == f"Wavin Calefa II {name}", entity_id


@pytest.mark.parametrize(("point", "register", "value", "raw", "span"), [
    ("room_temp_eco", 7502, 17.5, 1750, (10.0, 30.0)),
    ("room_temp_comfort", 7503, 21.0, 2100, (10.0, 30.0)),
    ("room_temp_extra_comfort", 7504, 24.0, 2400, (10.0, 30.0)),
    ("heat_curve_supply_min", 7706, 22.0, 2200, (20.0, 55.0)),
    ("heat_curve_supply_max", 7707, 50.0, 5000, (20.0, 55.0)),
    ("return_limiter_max_temp", 7716, 42.5, 4250, (30.0, 85.0)),
])
async def test_a_temperature_setting_is_a_config_number_written_within_the_guides_range(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    entity_registry: er.EntityRegistry,
    point: str,
    register: int,
    value: float,
    raw: int,
    span: tuple[float, float],
) -> None:
    entity_id = _entity_id(entity_registry, "number", point)
    entry = entity_registry.async_get(entity_id)
    assert entry is not None and entry.entity_category is EntityCategory.CONFIG
    state = hass.states.get(entity_id)
    assert state is not None
    assert (state.attributes["min"], state.attributes["max"]) == span
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "°C"
    await hass.services.async_call(
        "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: value}, blocking=True
    )
    assert unit.holding_registers[register] == raw
    assert _state(hass, entity_id) == str(value)


@pytest.mark.parametrize(("point", "register", "category"), [
    ("standby_enable", 26, None),
    ("vacation_enable", 27, None),
    ("dhw_block_request", 6519, EntityCategory.CONFIG),
    ("return_limiter_priority", 7718, EntityCategory.CONFIG),
])
async def test_an_on_off_setting_is_a_switch_written_as_1_and_0(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    entity_registry: er.EntityRegistry,
    point: str,
    register: int,
    category: EntityCategory | None,
) -> None:
    entity_id = _entity_id(entity_registry, "switch", point)
    entry = entity_registry.async_get(entity_id)
    assert entry is not None and entry.entity_category is category
    await hass.services.async_call("switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True)
    assert unit.holding_registers[register] == 1
    assert _state(hass, entity_id) == "on"
    await hass.services.async_call("switch", SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True)
    assert unit.holding_registers[register] == 0
    assert _state(hass, entity_id) == "off"


@pytest.mark.parametrize(("entity_id", "name", "register"), [
    (STANDBY, "Standby", 26),
    (BLOCK_HOT_WATER, "Block hot water", 6519),
])
async def test_a_switch_shows_under_its_name_what_the_unit_holds(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    entity_id: str,
    name: str,
    register: int,
) -> None:
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_FRIENDLY_NAME] == f"Wavin Calefa II {name}"
    assert state.state == "off"
    unit.holding_registers[register] = 1
    await _poll(hass, loaded, clock)
    assert _state(hass, entity_id) == "on"
    unit.holding_registers[register] = 255
    await _poll(hass, loaded, clock)
    assert _state(hass, entity_id) == STATE_UNKNOWN


@pytest.mark.parametrize("point", ["dhw_exclude_from_vacation", "dhw_exclude_from_standby"])
async def test_what_hot_water_is_excluded_from_is_shown_not_changed_and_only_at_the_test_level(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    point: str,
) -> None:
    """A report names these registers the other way round from the Sentio manual."""
    unique_id = f"{UNIQUE_ID}_{point}"
    assert entity_registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id) is None
    hass.config_entries.async_update_entry(config_entry, options={CONF_LEVEL: "test"})
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    entity_id = _entity_id(entity_registry, "binary_sensor", point)
    assert _state(hass, entity_id) == "on"
    assert entity_registry.async_get_entity_id("switch", DOMAIN, f"{UNIQUE_ID}_{point}") is None


INLET_MIN = f"number.{DEVICE}_minimum_inlet_temperature"
INLET_MAX = f"number.{DEVICE}_maximum_inlet_temperature"


@pytest.mark.parametrize(("entity_id", "value", "key"), [
    (INLET_MIN, 45.5, "above_maximum"),
    (INLET_MAX, 24.5, "below_minimum"),
])
async def test_an_inlet_limit_that_would_pass_the_other_is_refused(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    entity_id: str,
    value: float,
    key: str,
) -> None:
    """The simulated unit holds a minimum of 25 °C and a maximum of 45 °C."""
    before = dict(unit.holding_registers)
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: value}, blocking=True
        )
    assert raised.value.translation_key == key
    assert raised.value.translation_placeholders == {
        "value": str(value), "limit": "45.0" if entity_id == INLET_MIN else "25.0"
    }
    assert unit.holding_registers == before


@pytest.mark.parametrize(("entity_id", "value", "register"), [
    (INLET_MIN, 45.0, 7706),
    (INLET_MAX, 25.0, 7707),
])
async def test_an_inlet_limit_may_equal_the_other(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    entity_id: str,
    value: float,
    register: int,
) -> None:
    await hass.services.async_call(
        "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: value}, blocking=True
    )
    assert unit.holding_registers[register] == round(value * 100)


async def test_two_inlet_limits_set_at_once_never_leave_the_minimum_above_the_maximum(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice
) -> None:
    """The simulated unit holds 25 and 45 °C; each new limit alone is within the other's."""

    async def set_value(entity_id: str, value: float) -> None:
        await hass.services.async_call(
            "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: value}, blocking=True
        )

    results = await asyncio.gather(
        set_value(INLET_MIN, 44.0), set_value(INLET_MAX, 40.0), return_exceptions=True
    )
    assert results[0] is None
    refused = results[1]
    assert isinstance(refused, ServiceValidationError)
    assert refused.translation_key == "below_minimum"
    assert (unit.holding_registers[7706], unit.holding_registers[7707]) == (4400, 4500)


async def test_an_inlet_limit_is_refused_while_the_other_has_no_value(
    hass: HomeAssistant, loaded: CalefaData, unit: SimulatedModbusDevice, clock: FakeClock
) -> None:
    unit.holding_registers[7707] = 0x7FFF
    await _poll(hass, loaded, clock)
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: INLET_MIN, ATTR_VALUE: 30.0}, blocking=True
        )
    assert raised.value.translation_key == "limit_not_read"
    assert unit.holding_registers[7706] == 2500


async def test_a_switch_whose_point_has_no_value_is_neither_on_nor_off(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch = CalefaSwitch(loaded, SWITCHES[0])
    monkeypatch.setattr(switch, "_current", lambda: None)
    getattr(switch, "_show")()
    assert switch.is_on is None


async def test_the_hot_water_mode_is_a_select_written_as_its_number(
    hass: HomeAssistant,
    loaded: CalefaData,
    unit: SimulatedModbusDevice,
    entity_registry: er.EntityRegistry,
) -> None:
    entry = entity_registry.async_get(HOT_WATER_MODE)
    assert entry is not None and entry.entity_category is None
    state = hass.states.get(HOT_WATER_MODE)
    assert state is not None and state.state == "eco"
    assert state.attributes["options"] == ["schedule", "schedule_adaptive", "eco", "comfort"]
    await hass.services.async_call(
        "select",
        SERVICE_SELECT_OPTION,
        {ATTR_ENTITY_ID: HOT_WATER_MODE, ATTR_OPTION: "comfort"},
        blocking=True,
    )
    assert unit.holding_registers[6517] == int(DhwMode.COMFORT)
    assert _state(hass, HOT_WATER_MODE) == "comfort"


async def test_a_select_whose_point_has_no_value_shows_no_option(
    hass: HomeAssistant, loaded: CalefaData, monkeypatch: pytest.MonkeyPatch
) -> None:
    select = CalefaSelect(loaded, SELECTS[0])
    monkeypatch.setattr(select, "_current", lambda: None)
    getattr(select, "_show")()
    assert select.current_option is None
