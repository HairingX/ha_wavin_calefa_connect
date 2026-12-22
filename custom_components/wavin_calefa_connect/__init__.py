"""The Wavin Calefa Connect integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from wavin_calefa_connect import (
    CannotConnectError,
    Client,
    Key,
    Level,
    PointKey,
    UnsupportedDeviceError,
    firmware_known,
    firmware_version,
    serial_number,
)

from . import binary_sensor, number, select, sensor, switch
from .capture import CaptureKeeper, remove_captures
from .const import (
    CONF_LEVEL,
    CONF_UNIT_ID,
    DEFAULT_LEVEL,
    DOMAIN,
    MAPPING_REPORT_URL,
    UNKNOWN_FIRMWARE_ISSUE,
)
from .data import CalefaConfigEntry, CalefaData, new_client, value
from .entity import CalefaEntityDescription, left_out, unique_id
from .mapping import remove_mappings
from .unknown_alarms import UnknownAlarmWatch, remove_unknown_alarms

_LOGGER = logging.getLogger(__name__)

DESCRIBED: Mapping[Platform, Callable[[CalefaData], Sequence[CalefaEntityDescription]]] = {
    Platform.BINARY_SENSOR: binary_sensor.described,
    Platform.NUMBER: number.described,
    Platform.SELECT: select.described,
    Platform.SENSOR: sensor.described,
    Platform.SWITCH: switch.described,
}
"""What each platform makes an entity of, for the unit a config entry holds."""

DESCRIPTIONS: Mapping[Platform, Sequence[CalefaEntityDescription]] = {
    Platform.BINARY_SENSOR: binary_sensor.BINARY_SENSORS,
    Platform.NUMBER: number.NUMBERS,
    Platform.SELECT: select.SELECTS,
    Platform.SENSOR: sensor.SENSORS,
    Platform.SWITCH: switch.SWITCHES,
}
"""What each platform can make an entity of, whatever the unit has."""

PLATFORMS: list[Platform] = list(DESCRIBED)


async def async_setup_entry(hass: HomeAssistant, entry: CalefaConfigEntry) -> bool:
    """Connect to the unit, create its entities and start reading it."""
    host: str = entry.data[CONF_HOST]
    level = Level(entry.options.get(CONF_LEVEL, DEFAULT_LEVEL))
    client = new_client(host, entry.data[CONF_PORT], entry.data[CONF_UNIT_ID], level)
    try:
        await client.connect()
    except CannotConnectError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": host},
        ) from err
    except UnsupportedDeviceError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="unsupported_device"
        ) from err

    try:
        found = serial_number(client)
        if found is None or found != entry.unique_id:
            # Another unit now answers at this address; its entities would take over the
            # configured one's.
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="wrong_device",
                translation_placeholders={
                    "expected": str(entry.unique_id),
                    "found": found or "-",
                },
            )
        entry.runtime_data = CalefaData(client=client, serial_number=found)
        _register_the_unit(hass, entry, entry.runtime_data)
        _ask_to_map_an_unknown_firmware(hass, entry, client)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        _remove_lost_entities(hass, entry)
        entry.runtime_data.unknown_alarms = UnknownAlarmWatch(hass, entry)
        await entry.runtime_data.unknown_alarms.async_start()
        entry.runtime_data.capture = CaptureKeeper(hass, entry, client.capture)
        await entry.runtime_data.capture.async_start()
    except BaseException:
        await client.disconnect()
        raise

    _reload_when_the_points_change(hass, entry)
    # With polling disabled in the entry's system options, only what is asked for is read:
    # homeassistant.update_entity, and the read-back of a write. Changing it reloads the entry.
    client.set_scheduled_polling(not entry.pref_disable_polling)
    # Polling starts once the entities have subscribed: the client reads what is wanted.
    entry.runtime_data.poller = entry.async_create_background_task(
        hass, client.run(), f"{DOMAIN} poll {entry.title}"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CalefaConfigEntry) -> bool:
    """Stop reading the unit and let go of it."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    data = entry.runtime_data
    if data.unknown_alarms is not None:
        await data.unknown_alarms.async_stop()
    if data.poller is not None:
        # Stopped before the disconnect, so no read runs against a closing connection, and
        # before the captures' last save, so nothing captured after it is lost.
        data.poller.cancel()
        await asyncio.wait([data.poller])
    if data.capture is not None:
        await data.capture.async_stop()
    await data.client.disconnect()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: CalefaConfigEntry) -> None:
    """Remove the unit's stored mappings, unknown faults and captures with its entry."""
    await remove_mappings(hass, entry.entry_id)
    await remove_unknown_alarms(hass, entry.entry_id)
    await remove_captures(hass, entry.entry_id)


def unit_identifier(data: CalefaData) -> tuple[str, str]:
    """The identifier of the unit's device."""
    return (DOMAIN, data.serial_number)


@callback
def _register_the_unit(hass: HomeAssistant, entry: CalefaConfigEntry, data: CalefaData) -> None:
    """Register the unit as a device, with the firmware and hardware it reports now."""
    client = data.client
    hardware = value(client, PointKey.HARDWARE_MAJOR)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={unit_identifier(data)},
        manufacturer=client.model.manufacturer,
        model=client.model.name,
        translation_key="unit",
        serial_number=data.serial_number,
        sw_version=firmware_version(client),
        hw_version=str(hardware) if hardware is not None else None,
    )


@callback
def _ask_to_map_an_unknown_firmware(
    hass: HomeAssistant, entry: CalefaConfigEntry, client: Client
) -> None:
    """For a unit on a firmware whose registers are not known, raise an issue asking its owner to
    map it; for any other, remove it, so that it goes once a release knows the firmware.

    It is not removed when the entry unloads, which would forget that the user ignored it; Home
    Assistant removes it with the entry.
    """
    issue_id = f"{UNKNOWN_FIRMWARE_ISSUE}_{entry.entry_id}"
    if firmware_known(client):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        learn_more_url=MAPPING_REPORT_URL,
        severity=ir.IssueSeverity.WARNING,
        translation_key=UNKNOWN_FIRMWARE_ISSUE,
        translation_placeholders={
            "name": entry.title,
            "firmware": firmware_version(client) or "-",
            "report_url": MAPPING_REPORT_URL,
        },
    )


@callback
def _remove_lost_entities(hass: HomeAssistant, entry: CalefaConfigEntry) -> None:
    """Remove the entities of points the unit no longer has, such as after a firmware update,
    and those of a domain a point is no longer shown in.

    An entity the chosen level leaves out stays in the registry, with its name and settings, for
    a level that has it again.

    What is kept is worked out from the descriptions, not from the entities made, so the
    entities of a platform that failed to set up are kept.
    """
    registry = er.async_get(hass)
    data = entry.runtime_data
    described = {
        (str(platform), unique_id(data, description))
        for platform, descriptions in DESCRIBED.items()
        for description in descriptions(data)
    } | {
        (str(platform), unique_id(data, description))
        for platform, descriptions in DESCRIPTIONS.items()
        for description in left_out(data, descriptions)
    }
    for found in er.async_entries_for_config_entry(registry, entry.entry_id):
        if (found.domain, found.unique_id) not in described:
            registry.async_remove(found.entity_id)


def _reload_when_the_points_change(hass: HomeAssistant, entry: CalefaConfigEntry) -> None:
    """Reload the entry when the unit gains or loses points, as a firmware update can make it."""
    reloading = False

    @callback
    def points_changed(gained: frozenset[Key[Any]], lost: frozenset[Key[Any]]) -> None:
        nonlocal reloading
        if not reloading:
            reloading = True
            _LOGGER.info("The points of %s have changed; reloading it", entry.title)
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(entry.runtime_data.client.subscribe_points(points_changed))
