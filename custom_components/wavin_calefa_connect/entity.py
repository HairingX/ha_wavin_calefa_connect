"""What an entity is made of, and the entity every platform builds on."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription

from wavin_calefa_connect import DataValue, InvalidValueError, Key, Status

from .const import ATTR_CERTAINTY, DOMAIN
from .data import CalefaData, value


@dataclass(frozen=True, kw_only=True)
class CalefaEntityDescription(EntityDescription):
    """Describes the entity of one point of the unit."""

    point: Key[Any]


def present[D: CalefaEntityDescription](
    data: CalefaData, descriptions: Iterable[D]
) -> list[D]:
    """The descriptions of the points the unit has: those its firmware is known to have, at
    the level of certainty the client reads."""
    return [description for description in descriptions if data.client.has(description.point)]


def writable[D: CalefaEntityDescription](
    data: CalefaData, descriptions: Iterable[D]
) -> list[D]:
    """The descriptions of the points the unit has and can be written."""
    return [
        description for description in descriptions if data.client.can_write(description.point)
    ]


def left_out[D: CalefaEntityDescription](data: CalefaData, descriptions: Iterable[D]) -> list[D]:
    """The descriptions of the points the unit has, but not at the level the client reads."""
    absent = set(data.client.unavailable_reasons)
    return [
        description
        for description in descriptions
        if not data.client.has(description.point) and description.point not in absent
    ]


def unique_id(data: CalefaData, description: CalefaEntityDescription) -> str:
    """The unique id of the entity `description` describes: it never changes."""
    return f"{data.serial_number}_{description.key}"


def usable(current: DataValue[Any] | None) -> bool:
    """Whether a value was read and its quality has something to show: a reading, that there is
    none, or the last good one."""
    return current is not None and current.quality.shows_a_value


class CalefaEntity(Entity):
    """An entity kept current by the client's subscriptions; it is never polled by HA.

    A subclass sets its `_attr_` values in `_show`, which runs here, before HA reads the
    entity's capabilities, and then on every change of its point and of whether the unit
    answers. What `_show` uses is set before calling this constructor.

    Its state attribute `certainty` is how certain the point's value is.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    # It changes only with the libraries, which a restart loads.
    _unrecorded_attributes = frozenset({ATTR_CERTAINTY})

    def __init__(self, data: CalefaData, description: CalefaEntityDescription) -> None:
        self.entity_description = description
        self._client = data.client
        self._key = description.point
        self._attr_unique_id = unique_id(data, description)
        self._attr_extra_state_attributes = {
            ATTR_CERTAINTY: str(data.client.points[description.point].certainty)
        }
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, data.serial_number)})
        self._added = False
        self._changed()

    async def async_update(self) -> None:
        """Read this entity's value from the unit now."""
        await self._client.refresh([self._key])

    def _show(self) -> None:
        """Set this entity's state from the client's current value."""

    async def async_added_to_hass(self) -> None:
        """Follow the point and whether the unit answers."""
        self.async_on_remove(self._client.subscribe(self._key, self._on_value))
        self.async_on_remove(
            self._client.subscribe_status(Status.CONNECTED, self._on_status)
        )
        # Each subscription has told its current value; HA writes the state once this returns.
        self._added = True

    @callback
    def _on_value(
        self, key: Key[Any], old: DataValue[Any] | None, new: DataValue[Any]
    ) -> None:
        self._changed()

    @callback
    def _on_status(
        self, status: Status, old: DataValue[bool] | None, new: DataValue[bool]
    ) -> None:
        self._changed()

    @callback
    def _changed(self) -> None:
        """Recompute the state: available while the unit answers and the value can be shown."""
        self._attr_available = self._client.status(
            Status.CONNECTED
        ).value is True and usable(self._client.value(self._key))
        self._show()
        if self._added:
            self.async_write_ha_state()

    def _current(self) -> Any:
        return value(self._client, self._key)

    async def _write(self, new: Any) -> None:
        """Write `new` to the point, raising an error the user can read when it is not taken."""
        try:
            accepted = await self._client.write(self._key, new)
        except InvalidValueError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_value",
                translation_placeholders={"value": str(new)},
            ) from err
        if not accepted:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="write_refused"
            )
