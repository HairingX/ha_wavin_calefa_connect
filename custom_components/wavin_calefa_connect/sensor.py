"""Measurements, states and settings of the unit that are shown, not changed."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any, cast

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wavin_calefa_connect import (
    BlockingSource,
    BoostPumpMode,
    CirculationState,
    FaultCode,
    HeatCurveType,
    Key,
    ModbusMode,
    PointKey,
)

from .data import CalefaConfigEntry, CalefaData
from .entity import CalefaEntity, CalefaEntityDescription, present
from .units import ha_unit

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class CalefaSensorDescription(CalefaEntityDescription, SensorEntityDescription):
    """A sensor of one point.

    `meanings` shows a code the point holds as the name of its meaning, and a code it does not
    name as `UNKNOWN_CODE`.
    """

    meanings: type[IntEnum] | None = None


UNKNOWN_CODE = "unknown_code"
"""The state of a code whose meaning is not known; "unknown" is Home Assistant's own state."""


def _enum(
    point: Key[Any],
    states: type[IntEnum],
    *,
    diagnostic: bool = False,
    enabled: bool = True,
) -> CalefaSensorDescription:
    return CalefaSensorDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        device_class=SensorDeviceClass.ENUM,
        options=[state.name.lower() for state in states],
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        entity_registry_enabled_default=enabled,
    )


def _reading(
    point: Key[Any],
    device_class: SensorDeviceClass | None,
    *,
    diagnostic: bool = False,
    enabled: bool = True,
    measurement: bool = True,
    unit: str | None = None,
) -> CalefaSensorDescription:
    return CalefaSensorDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        device_class=device_class,
        # A code is a number without an order, which has no statistics.
        state_class=SensorStateClass.MEASUREMENT if measurement else None,
        native_unit_of_measurement=unit,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        entity_registry_enabled_default=enabled,
    )


def _meaning(key: str, point: Key[Any], meanings: type[IntEnum]) -> CalefaSensorDescription:
    """What a code the point holds means, by name; translated, as any state."""
    return CalefaSensorDescription(
        key=key,
        translation_key=key,
        point=point,
        meanings=meanings,
        device_class=SensorDeviceClass.ENUM,
        options=[*(meaning.name.lower() for meaning in meanings), UNKNOWN_CODE],
    )


def _code(point: Key[Any], *, enabled: bool = True) -> CalefaSensorDescription:
    """A number the unit reports for a state whose meanings are not known."""
    return _reading(point, None, diagnostic=True, enabled=enabled, measurement=False)


_TEMPERATURE = SensorDeviceClass.TEMPERATURE

KELVIN_SECONDS = "K·s"
"""Degrees too warm times the seconds it lasts, which Home Assistant has no unit for."""

SENSORS: tuple[CalefaSensorDescription, ...] = (
    # The unit
    _reading(PointKey.OUTDOOR_TEMP, _TEMPERATURE),
    _reading(PointKey.OUTDOOR_TEMP_FILTERED, _TEMPERATURE, enabled=False),
    _reading(PointKey.OUTDOOR_TEMP_AVERAGED, _TEMPERATURE, enabled=False),
    _enum(PointKey.MODBUS_MODE, ModbusMode, diagnostic=True, enabled=False),
    _meaning("active_fault", PointKey.ACTIVE_FAULT_CODE, FaultCode),
    _reading(PointKey.ACTIVE_FAULT_CODE, None, measurement=False),
    CalefaSensorDescription(
        key=str(PointKey.LOCATION_NAME),
        translation_key=str(PointKey.LOCATION_NAME),
        point=PointKey.LOCATION_NAME,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    # Hot water
    _reading(PointKey.DHW_TEMP, _TEMPERATURE),
    _reading(PointKey.DHW_TEMP_SET, _TEMPERATURE),
    _reading(PointKey.DHW_SOURCE_INLET_TEMP, _TEMPERATURE),
    _reading(PointKey.DHW_SOURCE_RETURN_TEMP, _TEMPERATURE),
    _reading(PointKey.DHW_COLD_WATER_TEMP, _TEMPERATURE),
    _reading(PointKey.DHW_COLD_WATER_FLOW, SensorDeviceClass.VOLUME_FLOW_RATE),
    _reading(PointKey.DHW_VALVE_POSITION, None),
    _reading(PointKey.DHW_TEMP_MIN, _TEMPERATURE, diagnostic=True),
    _reading(PointKey.DHW_TEMP_MAX, _TEMPERATURE, diagnostic=True),
    _reading(PointKey.DHW_BYPASS_TEMP, _TEMPERATURE, diagnostic=True),
    _reading(PointKey.DHW_CIRCULATION_INLET_TEMP, _TEMPERATURE, diagnostic=True),
    _enum(PointKey.DHW_CIRCULATION_STATE, CirculationState, diagnostic=True),
    _enum(PointKey.DHW_BOOST_PUMP_MODE, BoostPumpMode, diagnostic=True),
    _code(PointKey.DHW_STATE),
    _code(PointKey.DHW_BLOCKING_SOURCE),
    _code(PointKey.DHW_BOOST_PUMP_STATE),
    _code(PointKey.DHW_REGULATOR_PHASE, enabled=False),
    _code(PointKey.DHW_ACCESS_LEVEL, enabled=False),
    # Room temperatures
    _reading(PointKey.ROOM_TEMP_TARGET_ACTIVE, _TEMPERATURE),
    # Heating
    _reading(PointKey.HEATING_SUPPLY_TEMP, _TEMPERATURE),
    _reading(PointKey.HEATING_SUPPLY_TEMP_TARGET, _TEMPERATURE),
    _reading(PointKey.HEATING_EXCHANGER_PRIMARY_RETURN_TEMP, _TEMPERATURE),
    _reading(PointKey.HEATING_PRESSURE, SensorDeviceClass.PRESSURE),
    _reading(PointKey.HEATING_VALVE_POSITION, None),
    _meaning(
        str(PointKey.HEATING_BLOCKING_SOURCE), PointKey.HEATING_BLOCKING_SOURCE, BlockingSource
    ),
    _enum(PointKey.HEAT_CURVE_TYPE, HeatCurveType, diagnostic=True),
    _reading(PointKey.HEATING_STOP_OUTDOOR_TEMP, _TEMPERATURE, diagnostic=True),
    _reading(PointKey.HEATING_CUTOFF_EXCESS, SensorDeviceClass.TEMPERATURE_DELTA, diagnostic=True),
    _reading(PointKey.HEATING_CUTOFF_DELAY, None, diagnostic=True, unit=KELVIN_SECONDS),
    _reading(PointKey.HEATING_OFFSET, SensorDeviceClass.TEMPERATURE_DELTA, diagnostic=True),
    _reading(PointKey.HEATING_REGULATOR_P_GAIN, None, diagnostic=True, enabled=False),
    _reading(PointKey.HEATING_REGULATOR_I_TIME, None, diagnostic=True, enabled=False),
    _reading(PointKey.RETURN_LIMITER_MIN_TEMP, _TEMPERATURE, diagnostic=True),
    _reading(PointKey.RETURN_LIMITER_MAX_GAIN, None, diagnostic=True, enabled=False),
    _code(PointKey.RETURN_LIMITER_MODE),
    _code(PointKey.HEATING_PUMP_DEMAND),
    _code(PointKey.HEATING_PUMP_STATE),
    _reading(PointKey.HEATING_PUMP_SPEED, None, diagnostic=True),
    # The thermistor inputs, most of which the named temperatures above also read
    _reading(PointKey.THERMISTOR_T1_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
    _reading(PointKey.THERMISTOR_T2_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
    _reading(PointKey.THERMISTOR_T3_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
    _reading(PointKey.THERMISTOR_T4_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
    _reading(PointKey.THERMISTOR_T5_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
    _reading(PointKey.THERMISTOR_T6_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
    _reading(PointKey.THERMISTOR_T7_TEMP, _TEMPERATURE, diagnostic=True, enabled=False),
)


def described(data: CalefaData) -> list[CalefaSensorDescription]:
    """The sensors the unit gets: those of the points it has."""
    return present(data, SENSORS)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalefaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a sensor for every description the unit gets."""
    data = entry.runtime_data
    async_add_entities(CalefaSensor(data, description) for description in described(data))


class CalefaSensor(CalefaEntity, SensorEntity):
    """The value of one point."""

    def __init__(self, data: CalefaData, description: CalefaSensorDescription) -> None:
        self._attr_native_unit_of_measurement = (
            description.native_unit_of_measurement or ha_unit(data.client, description.point)
        )
        super().__init__(data, description)

    def _show(self) -> None:
        """The point's value; a state as its lower-case name, as is a code with a meaning."""
        value = self._current()
        meanings = cast(CalefaSensorDescription, self.entity_description).meanings
        if meanings is not None and isinstance(value, int) and not isinstance(value, bool):
            known = {int(meaning): meaning for meaning in meanings}
            self._attr_native_value = known[value].name.lower() if value in known else UNKNOWN_CODE
        elif isinstance(value, IntEnum):
            self._attr_native_value = value.name.lower()
        elif isinstance(value, int | float | str) and not isinstance(value, bool):
            self._attr_native_value = value
        else:
            self._attr_native_value = None
