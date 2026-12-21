"""The settings of the unit written as a number: room temperatures, the heat curve and the
return limiter's maximum."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wavin_calefa_connect import Key, PointKey

from .data import CalefaConfigEntry, CalefaData
from .entity import CalefaEntity, CalefaEntityDescription, present
from .units import ha_unit

# The client sends writes in order and folds a queued setting into a newer one, so actions
# are passed to it as they come.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class CalefaNumberDescription(CalefaEntityDescription, NumberEntityDescription):
    """A number of one point."""


def _number(
    point: Key[Any], device_class: NumberDeviceClass | None, *, config: bool
) -> CalefaNumberDescription:
    return CalefaNumberDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        device_class=device_class,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG if config else None,
    )


_TEMPERATURE = NumberDeviceClass.TEMPERATURE

NUMBERS: tuple[CalefaNumberDescription, ...] = (
    _number(PointKey.ROOM_TEMP_SET, _TEMPERATURE, config=False),
    # The temperatures behind the room modes, set once rather than changed from day to day.
    _number(PointKey.ROOM_TEMP_ECO, _TEMPERATURE, config=True),
    _number(PointKey.ROOM_TEMP_COMFORT, _TEMPERATURE, config=True),
    _number(PointKey.ROOM_TEMP_EXTRA_COMFORT, _TEMPERATURE, config=True),
    _number(PointKey.HEAT_CURVE_SLOPE, None, config=True),
    _number(PointKey.HEAT_CURVE_SUPPLY_MIN, _TEMPERATURE, config=True),
    _number(PointKey.HEAT_CURVE_SUPPLY_MAX, _TEMPERATURE, config=True),
    _number(PointKey.RETURN_LIMITER_MAX_TEMP, _TEMPERATURE, config=True),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalefaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a number for every described point the unit has."""
    data = entry.runtime_data
    async_add_entities(
        CalefaNumber(data, description) for description in present(data, NUMBERS)
    )


class CalefaNumber(CalefaEntity, NumberEntity):
    """One setting, written to the unit within the range its point can be written with."""

    _domain = Platform.NUMBER

    def __init__(self, data: CalefaData, description: CalefaNumberDescription) -> None:
        """Offer the values the point can be written with.

        Raises:
            ValueError: the point cannot be written within a range.
        """
        span = data.client.points[description.point].write_range()
        if span is None:
            raise ValueError(f"{description.point} has no range to be written within")
        self._attr_native_min_value = span.min
        self._attr_native_max_value = span.max
        if span.step is not None:
            self._attr_native_step = span.step
        self._attr_native_unit_of_measurement = ha_unit(data.client, description.point)
        super().__init__(data, description)

    def _show(self) -> None:
        value = self._current()
        self._attr_native_value = (
            value
            if isinstance(value, int | float) and not isinstance(value, bool)
            else None
        )

    async def async_set_native_value(self, value: float) -> None:
        await self._write(value)
