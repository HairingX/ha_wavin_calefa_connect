"""Alarms of the unit, and what it reports as on or off."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wavin_calefa_connect import Key, PointKey

from .data import CalefaConfigEntry, CalefaData
from .entity import CalefaEntity, CalefaEntityDescription, present

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class CalefaBinarySensorDescription(CalefaEntityDescription, BinarySensorEntityDescription):
    """A binary sensor of one point."""


def _binary(
    point: Key[Any],
    device_class: BinarySensorDeviceClass | None,
    *,
    diagnostic: bool = True,
) -> CalefaBinarySensorDescription:
    return CalefaBinarySensorDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        device_class=device_class,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
    )


_PROBLEM = BinarySensorDeviceClass.PROBLEM

BINARY_SENSORS: tuple[CalefaBinarySensorDescription, ...] = (
    _binary(PointKey.SYSTEM_WARNING, _PROBLEM),
    _binary(PointKey.SYSTEM_ERROR, _PROBLEM),
    _binary(PointKey.DHW_LOW_ENERGY, _PROBLEM),
    _binary(PointKey.DHW_TEMP_HIGH, _PROBLEM),
    _binary(PointKey.DHW_MOTOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_SOURCE_INLET_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_SOURCE_RETURN_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_COLD_WATER_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_PRESSURE_HIGH, _PROBLEM),
    _binary(PointKey.DHW_PRESSURE_LOW, _PROBLEM),
    _binary(PointKey.DHW_PRESSURE_CRITICAL_LOW, _PROBLEM),
    _binary(PointKey.DHW_NO_SECONDARY_PRESSURE, _PROBLEM),
    _binary(PointKey.DHW_PRESSURE_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_FLOW_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.DHW_SOURCE_INLET_FROST_PROTECTION, _PROBLEM),
    _binary(PointKey.DHW_MOTOR_STUCK, _PROBLEM),
    _binary(PointKey.HEATING_INLET_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.HEATING_EXCHANGER_PRIMARY_RETURN_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.OUTDOOR_SENSOR_FAILURE, _PROBLEM),
    _binary(PointKey.HEATING_MOTOR_FAILURE, _PROBLEM),
    _binary(PointKey.HEATING_HIGH_TEMP_CUTOFF, _PROBLEM),
    _binary(PointKey.HEATING_INLET_FROST_PROTECTION, _PROBLEM),
    _binary(PointKey.HEATING_PRESSURE_CRITICALLY_LOW, _PROBLEM),
    _binary(PointKey.HEATING_ACTIVE, BinarySensorDeviceClass.RUNNING, diagnostic=False),
    _binary(PointKey.HEATING_PUMP_RUNNING, BinarySensorDeviceClass.RUNNING, diagnostic=False),
    _binary(PointKey.DHW_CIRCULATION_PUMP_PRESENT, None),
    _binary(PointKey.DHW_EXCLUDE_FROM_VACATION, None),
    _binary(PointKey.DHW_EXCLUDE_FROM_STANDBY, None),
)


def described(data: CalefaData) -> list[CalefaBinarySensorDescription]:
    """The binary sensors the unit gets: those of the points it has."""
    return present(data, BINARY_SENSORS)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalefaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a binary sensor for every description the unit gets."""
    data = entry.runtime_data
    async_add_entities(CalefaBinarySensor(data, description) for description in described(data))


class CalefaBinarySensor(CalefaEntity, BinarySensorEntity):
    """One point that is on or off."""

    def _show(self) -> None:
        value = self._current()
        self._attr_is_on = value if isinstance(value, bool) else None
