"""Settings of the unit that take one of a set of states: the hot water mode."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from wavin_calefa_connect import DhwMode, Key, PointKey

from .data import CalefaConfigEntry, CalefaData
from .entity import CalefaEntity, CalefaEntityDescription, writable

# The client sends writes in order and folds a queued setting into a newer one, so actions
# are passed to it as they come.
PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class CalefaSelectDescription(CalefaEntityDescription, SelectEntityDescription):
    """A select of one point, and the states it takes."""

    states: type[IntEnum]


def _select(point: Key[Any], states: type[IntEnum], *, config: bool) -> CalefaSelectDescription:
    return CalefaSelectDescription(
        key=str(point),
        translation_key=str(point),
        point=point,
        states=states,
        options=[state.name.lower() for state in states],
        entity_category=EntityCategory.CONFIG if config else None,
    )


SELECTS: tuple[CalefaSelectDescription, ...] = (
    _select(PointKey.DHW_MODE, DhwMode, config=False),
)


def described(data: CalefaData) -> list[CalefaSelectDescription]:
    """The selects the unit gets: those of the points it has and can write."""
    return writable(data, SELECTS)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalefaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a select for every description the unit gets."""
    data = entry.runtime_data
    async_add_entities(CalefaSelect(data, description) for description in described(data))


class CalefaSelect(CalefaEntity, SelectEntity):
    """One state setting, written to the unit."""

    def __init__(self, data: CalefaData, description: CalefaSelectDescription) -> None:
        self._states = description.states
        super().__init__(data, description)

    def _show(self) -> None:
        value = self._current()
        self._attr_current_option = (
            value.name.lower() if isinstance(value, IntEnum) else None
        )

    async def async_select_option(self, option: str) -> None:
        await self._write(self._states[option.upper()])
