"""The units of Calefa values, as Home Assistant spells them."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from homeassistant.const import (
    PERCENTAGE,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfVolumeFlowRate,
)
from wavin_calefa_connect import Client, Key, Unit

HA_UNITS: Mapping[Unit, str] = MappingProxyType(
    {
        Unit.CELSIUS: UnitOfTemperature.CELSIUS,
        Unit.PERCENT: PERCENTAGE,
        Unit.BAR: UnitOfPressure.BAR,
        Unit.LITERS_PER_HOUR: UnitOfVolumeFlowRate.LITERS_PER_HOUR,
    }
)
"""Every unit a Calefa value has."""


def ha_unit(client: Client, key: Key[Any]) -> str | None:
    """The unit of `key`'s value, or None when it has none."""
    (point,) = client.select([key])
    return HA_UNITS[point.unit] if point.unit is not None else None
