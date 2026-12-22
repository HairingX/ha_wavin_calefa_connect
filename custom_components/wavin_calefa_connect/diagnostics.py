"""What a bug report needs to show the unit works: the versions, the unit's model and firmware,
every value with its quality, what is missing, the latest writes with how each ended, how the link
answers, the unit's mappings, the faults no known alarm explained, and what capture recorded."""

from __future__ import annotations

from enum import Enum
from importlib import metadata
from typing import Any, cast

from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from wavin_calefa_connect import (
    Client,
    DataValue,
    Key,
    PointKey,
    Status,
    firmware_version,
    port_from_serial_number,
)

from .capture import redacted
from .const import CONF_CAPTURE, DOMAIN
from .data import CalefaConfigEntry, value
from .mapping import IDENTIFYING_KEYS, load_mappings
from .unknown_alarms import load_unknown_alarms

REDACTED = "**REDACTED**"

REDACTED_SETTINGS = (CONF_HOST, CONF_PORT)
"""The settings that locate or identify the unit: its port holds the last digits of its serial
number."""

REDACTED_VALUES = IDENTIFYING_KEYS
"""The keys whose values identify the unit or its owner."""

LIBRARIES = ("wavin_calefa_connect", "modbus_event_connect", "event_connect")
"""The libraries whose installed versions a report names."""


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: CalefaConfigEntry
) -> dict[str, Any]:
    """The client's picture of the unit and the writes sent to it, without its address or
    identity.

    The entry's unique id is left out: it is the unit's serial number. `port_follows_serial_number`
    says whether the port is 1 followed by the serial number's last four digits. `writes` holds the latest
    writes of each key, the newest last, each with how it ended and the first read of the key
    after it. `mappings` holds the unit's stored mappings, and `unknown_alarms` the faults no known
    alarm bit explained, with what came and went with each. `capture` says whether capture is on
    in the options, then holds everything captured: its `summary` first, with each rule's counters,
    then each rule's occurrences and captures, the map and the latest full read. None of them
    holds the unit's serial number, its network address or its location's name.
    """
    client = entry.runtime_data.client
    integration = await async_get_integration(hass, DOMAIN)
    # A version is read from the package's files, which must not hold up the event loop.
    libraries = await hass.async_add_executor_job(_library_versions)
    link = dict(client.diagnostics())
    level = link.pop("level")
    writes = cast(dict[str, list[dict[str, Any]]], link.pop("writes"))
    return {
        "entry": {
            "version": entry.version,
            "minor_version": entry.minor_version,
            "data": {
                key: REDACTED if key in REDACTED_SETTINGS else setting
                for key, setting in entry.data.items()
            },
        },
        "port_follows_serial_number": _port_follows(client, entry.data[CONF_PORT]),
        "integration_version": None if integration.version is None else str(integration.version),
        "libraries": libraries,
        "model": client.model.name,
        "firmware": firmware_version(client),
        "identity": {
            name: REDACTED if name in REDACTED_VALUES else found
            for name, found in client.identity.items()
        },
        "level": level,
        "status": {status.name: client.status(status).value for status in Status},
        "seconds_until_next_poll": client.seconds_until_next_poll(),
        "silent": client.silent,
        "silent_for": client.silent_for,
        "values": {
            str(key): _hidden(str(key), _value(client, key, current))
            for key, current in sorted(client.values.items())
        },
        "unavailable": {
            str(key): reason for key, reason in sorted(client.unavailable_reasons.items())
        },
        "writes": {
            key: [_write(key, record) for record in records] for key, records in writes.items()
        },
        "link": link,
        "mappings": await load_mappings(hass, entry.entry_id),
        "unknown_alarms": await load_unknown_alarms(hass, entry.entry_id),
        "capture": {
            "enabled": bool(entry.options.get(CONF_CAPTURE, False)),
            **redacted(client.capture.export()),
        },
    }


def _value(client: Client, key: Key[Any], current: DataValue[Any]) -> dict[str, Any]:
    """`current`, the value of `key`, as plain data: when the unit last answered it, and how
    many reads of it have failed since."""
    point = client.points.get(key)
    return {
        "value": _plain(current.value),
        "raw": list(current.raw),
        "quality": current.quality.name,
        "certainty": None if point is None else str(point.certainty),
        "at": current.timestamp.isoformat(),
        "consecutive_failures": client.consecutive_failures(str(key)),
    }


def _write(key: str, record: dict[str, Any]) -> dict[str, Any]:
    """The write `record` of `key`, its read-back included, with what identifies left out."""
    read_back = cast(dict[str, Any] | None, record["read_back"])
    return {**_hidden(key, record), "read_back": None if read_back is None else _hidden(key, read_back)}


def _hidden(key: str, found: dict[str, Any]) -> dict[str, Any]:
    """`found` with its `value` and `raw` left out where `key`'s value identifies the unit or its
    owner; a value that is None stays, as it says nothing."""
    if found["value"] is None or key not in REDACTED_VALUES:
        return found
    return {**found, "value": REDACTED, "raw": REDACTED}


def _plain(value: object) -> object:
    """`value` as JSON holds it: a state by its name."""
    return value.name if isinstance(value, Enum) else value


def _port_follows(client: Client, port: int) -> bool | None:
    number = value(client, PointKey.SERIAL_NUMBER)
    return None if number is None else port == port_from_serial_number(number)


def _library_versions() -> dict[str, str | None]:
    """The installed version of each of `LIBRARIES`; None for one that is not installed."""
    return {name: _version(name) for name in LIBRARIES}


def _version(name: str) -> str | None:
    """The installed version of the package `name`; None if it is not installed."""
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None
