"""On/off settings of the unit: standby, vacation, blocking hot water, and the installer's."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wavin_calefa_connect import Key, PointKey

from .data import CalefaConfigEntry
from .entity import CalefaEntity, CalefaEntityDescription, present

# The client sends writes in order and folds a queued setting into a newer one, so actions
# are passed to it as they come.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class CalefaSwitchDescription(CalefaEntityDescription, SwitchEntityDescription):
    """A switch of one point that is on or off."""


def _switch(point: Key[bool], *, config: bool) -> CalefaSwitchDescription:
    return CalefaSwitchDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        entity_category=EntityCategory.CONFIG if config else None,
    )


SWITCHES: tuple[CalefaSwitchDescription, ...] = (
    _switch(PointKey.STANDBY_ENABLE, config=False),
    _switch(PointKey.VACATION_ENABLE, config=False),
    _switch(PointKey.DHW_BLOCK_REQUEST, config=False),
    _switch(PointKey.DHW_EXCLUDE_FROM_VACATION, config=True),
    _switch(PointKey.DHW_EXCLUDE_FROM_STANDBY, config=True),
    _switch(PointKey.RETURN_LIMITER_PRIORITY, config=True),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalefaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a switch for every described point the unit has."""
    data = entry.runtime_data
    async_add_entities(
        CalefaSwitch(data, description) for description in present(data, SWITCHES)
    )


class CalefaSwitch(CalefaEntity, SwitchEntity):
    """One on/off setting, written to the unit."""

    _domain = Platform.SWITCH

    def _show(self) -> None:
        value = self._current()
        self._attr_is_on = value if isinstance(value, bool) else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._write(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._write(False)
