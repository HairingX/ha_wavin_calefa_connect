"""The settings of the unit written as a number: room temperatures, the heat curve and the
return limiter's maximum."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wavin_calefa_connect import Key, PointKey

from .const import DOMAIN
from .data import CalefaConfigEntry, CalefaData, value
from .entity import CalefaEntity, CalefaEntityDescription, writable
from .units import ha_unit

# One action at a time: the minimum inlet temperature is checked against the maximum, and the
# maximum against the minimum, so a write must not be checked before an earlier one is taken.
PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class CalefaNumberDescription(CalefaEntityDescription, NumberEntityDescription):
    """A number of one point, and the points whose current value it may not be above or below."""

    at_most: Key[float] | None = None
    at_least: Key[float] | None = None


def _number(
    point: Key[Any],
    device_class: NumberDeviceClass | None,
    *,
    config: bool,
    at_most: Key[float] | None = None,
    at_least: Key[float] | None = None,
) -> CalefaNumberDescription:
    return CalefaNumberDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        device_class=device_class,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG if config else None,
        at_most=at_most,
        at_least=at_least,
    )


_TEMPERATURE = NumberDeviceClass.TEMPERATURE

NUMBERS: tuple[CalefaNumberDescription, ...] = (
    _number(PointKey.ROOM_TEMP_SET, _TEMPERATURE, config=False),
    # The temperatures behind the room modes, set once rather than changed from day to day.
    _number(PointKey.ROOM_TEMP_ECO, _TEMPERATURE, config=True),
    _number(PointKey.ROOM_TEMP_COMFORT, _TEMPERATURE, config=True),
    _number(PointKey.ROOM_TEMP_EXTRA_COMFORT, _TEMPERATURE, config=True),
    _number(PointKey.HEAT_CURVE_SLOPE, None, config=True),
    _number(
        PointKey.HEAT_CURVE_SUPPLY_MIN,
        _TEMPERATURE,
        config=True,
        at_most=PointKey.HEAT_CURVE_SUPPLY_MAX,
    ),
    _number(
        PointKey.HEAT_CURVE_SUPPLY_MAX,
        _TEMPERATURE,
        config=True,
        at_least=PointKey.HEAT_CURVE_SUPPLY_MIN,
    ),
    _number(PointKey.RETURN_LIMITER_MAX_TEMP, _TEMPERATURE, config=True),
)


def described(data: CalefaData) -> list[CalefaNumberDescription]:
    """The numbers the unit gets: those of the points it has and can write."""
    return writable(data, NUMBERS)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalefaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a number for every description the unit gets."""
    data = entry.runtime_data
    async_add_entities(CalefaNumber(data, description) for description in described(data))


class CalefaNumber(CalefaEntity, NumberEntity):
    """One setting, written to the unit within the range its point can be written with."""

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
        self._check_against_its_limits(value)
        await self._write(value)

    def _check_against_its_limits(self, new: float) -> None:
        """Refuse `new` when it would pass the current value of a point it may not pass.

        Raises:
            ServiceValidationError: `new` would pass it, or that point has no value to check
                against.
        """
        description = cast(CalefaNumberDescription, self.entity_description)
        if description.at_most is not None:
            limit = self._limit(description.at_most, new)
            if new > limit:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="above_maximum",
                    translation_placeholders={"value": str(new), "limit": str(limit)},
                )
        if description.at_least is not None:
            limit = self._limit(description.at_least, new)
            if new < limit:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="below_minimum",
                    translation_placeholders={"value": str(new), "limit": str(limit)},
                )

    def _limit(self, key: Key[float], new: float) -> float:
        """The current value of `key`, which `new` is checked against."""
        limit = value(self._client, key)
        if limit is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="limit_not_read",
                translation_placeholders={"value": str(new)},
            )
        return limit
