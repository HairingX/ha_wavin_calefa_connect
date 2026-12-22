"""The client behind a config entry, and how one is made."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

from wavin_calefa_connect import Client, Key, Level, create_client, find_port

from .const import DEFAULT_LEVEL

if TYPE_CHECKING:
    from .capture import CaptureKeeper
    from .unknown_alarms import UnknownAlarmWatch

type CalefaConfigEntry = ConfigEntry[CalefaData]


@dataclass
class CalefaData:
    """What a loaded config entry holds."""

    client: Client
    serial_number: str
    """The unit's serial number, which is also the config entry's unique id."""
    poller: asyncio.Task[None] | None = field(default=None, repr=False)
    unknown_alarms: UnknownAlarmWatch | None = field(default=None, repr=False)
    """What watches the unit for faults no known alarm bit explains, once the entry is set up."""
    capture: CaptureKeeper | None = field(default=None, repr=False)
    """What keeps the unit's captures and turns capture on and off, once the entry is set up."""


def new_client(host: str, port: int, unit_id: int, level: Level = DEFAULT_LEVEL) -> Client:
    """A client for the unit at `host` that reads the values `level` admits, not yet connected."""
    return create_client(host=host, port=port, unit_id=unit_id, level=level)


async def search_port(host: str, unit_id: int) -> int | None:
    """The lowest port at `host` on which a Wavin unit answers, or None; it only reads."""
    return await find_port(host, unit_id=unit_id)


def value[T](client: Client, key: Key[T]) -> T | None:
    """The current value of `key`: None when it was never read or holds no reading."""
    current = client.value(key)
    return current.value if current is not None else None


def entry_title(client: Client) -> str:
    """What the entry is called: the product, such as "Wavin Calefa II"."""
    return f"{client.model.manufacturer} {client.model.name}"
