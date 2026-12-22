"""Capture: what the unit's registers did when one of its capture rules held, turned on in the
options, kept in a Store of its own per config entry and shown in the diagnostics.

The registers that hold the unit's serial number, its network address and its location's name
are never stored or shown: their words are replaced in what is saved and in the diagnostics.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import Event, HassJob, HomeAssistant, callback
from homeassistant.exceptions import UnsupportedStorageVersionError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.storage import STORAGE_DIR, Store
from homeassistant.util import dt as dt_util
from homeassistant.util.json import json_loads
from wavin_calefa_connect import (
    Capture,
    CaptureFormatError,
    CaptureSettings,
    ClientError,
    RawAddress,
)

from .const import (
    CAPTURE_MAX_MB,
    CAPTURE_SAVE_DELAY,
    CAPTURES_PER_RULE,
    CONF_CAPTURE,
    CONF_CAPTURE_MAX_MB,
    CONF_CAPTURES_PER_RULE,
    DOMAIN,
)
from .data import CalefaConfigEntry
from .mapping import IDENTIFYING, IDENTIFYING_KEYS, REDACTED, Plain

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
"""The version of what is stored: `export`, what capture exports, as JSON text without spaces,
which has its own `format_version`. As text it takes about the size capture holds it to; Home
Assistant would write it out indented, at almost three times that size."""

EXPORT = "export"

BROKEN = "broken"
"""What the name of a stored file that cannot be read is given after its own, with the time it
was set aside."""

MEGABYTE = 1_000_000


def storage_key(entry_id: str) -> str:
    """The key of the entry's Store of captures."""
    return f"{DOMAIN}.capture.{entry_id}"


def capture_settings(options: Mapping[str, Any]) -> CaptureSettings | None:
    """The settings `options` give capture; None while it is off."""
    if not options.get(CONF_CAPTURE, False):
        return None
    return CaptureSettings(
        captures_per_rule=int(options.get(CONF_CAPTURES_PER_RULE, CAPTURES_PER_RULE)),
        max_bytes=int(options.get(CONF_CAPTURE_MAX_MB, CAPTURE_MAX_MB)) * MEGABYTE,
    )


async def remove_captures(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the entry's captures, and any of its files set aside as unreadable."""
    key = storage_key(entry_id)
    await Store[Plain](hass, STORAGE_VERSION, key).async_remove()
    await hass.async_add_executor_job(_remove_set_aside, Path(hass.config.path(STORAGE_DIR)), key)


def _remove_set_aside(directory: Path, key: str) -> None:
    """Remove the files of `key` that it or Home Assistant set aside, as `key.<what>.<when>`."""
    for path in directory.glob(f"{key}.*"):
        path.unlink(missing_ok=True)


def _set_aside(path: str, when: datetime) -> str:
    """Rename the stored file at `path`, so that it is kept and a new one can be written; the new
    name."""
    kept = f"{path}.{BROKEN}.{when.strftime('%Y%m%dT%H%M%S%fZ')}"
    os.replace(path, kept)
    return kept


class CaptureKeeper:
    """Loads what was captured for a config entry, turns capture on as its options say, and saves
    what is captured: at most `CAPTURE_SAVE_DELAY` after it changed, at Home Assistant's final
    write when it stops, and when the entry unloads."""

    def __init__(self, hass: HomeAssistant, entry: CalefaConfigEntry, capture: Capture) -> None:
        self._hass = hass
        self._entry = entry
        self._capture = capture
        # Serialized in the executor: what is handed over is text no one changes.
        self._store = Store[dict[str, str]](
            hass, STORAGE_VERSION, storage_key(entry.entry_id), serialize_in_event_loop=False
        )
        self._saving = asyncio.Lock()
        self._unsaved = False
        self._cancel_save: Callable[[], None] | None = None
        self._unsubscribe: list[Callable[[], None]] = []

    async def async_start(self) -> None:
        """Load what was captured before, and turn capture on if the options say so.

        Stored data that cannot be read is renamed and kept, with a warning; capture then starts
        empty. Capture that cannot start, such as with options out of range, stays off and
        unsaved until the entry is set up again, with a warning.
        """
        await self._async_load()
        # Saved at the final write, as by then Home Assistant has stopped every background task,
        # polling among them: nothing captured after the save is lost.
        self._unsubscribe = [
            self._capture.subscribe(self._changed),
            self._hass.bus.async_listen(EVENT_HOMEASSISTANT_FINAL_WRITE, self._async_final_write),
        ]
        try:
            settings = capture_settings(self._entry.options)
            if settings is not None:
                self._capture.start(settings)
        except (ValueError, ClientError) as err:
            self._capture.stop()
            self._unsubscribe_all()
            _LOGGER.warning(
                "Capture of %s cannot start (%s); it stays off until the entry is set up again",
                self._entry.title,
                err,
            )

    async def async_stop(self) -> None:
        """Stop saving, and save what is not saved yet; called once the unit is no longer
        polled, so that nothing captured after the save is lost."""
        self._unsubscribe_all()
        await self.async_save()

    def _unsubscribe_all(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []

    async def async_save(self) -> None:
        """Save what is captured now, if it changed since it was last saved."""
        if self._cancel_save is not None:
            self._cancel_save()
            self._cancel_save = None
        # One save at a time, so that an older export is never written over a newer one.
        async with self._saving:
            if not self._unsaved:
                return
            self._unsaved = False
            # An export is a copy that nothing changes once it is given, so the executor may
            # write it out while polling goes on.
            exported = redacted(self._capture.export())
            text = await self._hass.async_add_executor_job(json_dumps, exported)
            await self._store.async_save({EXPORT: text})

    @callback
    def _changed(self) -> None:
        self._unsaved = True
        if self._cancel_save is None:
            self._cancel_save = async_call_later(
                self._hass,
                CAPTURE_SAVE_DELAY,
                HassJob(self._save_due, "capture save", cancel_on_shutdown=True),
            )

    @callback
    def _save_due(self, _now: datetime) -> None:
        self._cancel_save = None
        self._entry.async_create_task(self._hass, self.async_save(), "capture save")

    async def _async_final_write(self, _event: Event) -> None:
        await self.async_save()

    async def _async_load(self) -> None:
        problem: str | None = None
        try:
            stored = await self._store.async_load()
            if stored is not None:
                exported = await self._hass.async_add_executor_job(json_loads, stored[EXPORT])
                self._capture.load(cast(Mapping[str, object], exported))
        except (
            UnsupportedStorageVersionError, CaptureFormatError, KeyError, TypeError, ValueError
        ) as err:
            problem = str(err) or type(err).__name__
        if problem is None:
            return
        kept = await self._hass.async_add_executor_job(
            _set_aside, self._store.path, dt_util.utcnow()
        )
        _LOGGER.warning(
            "The captures of %s cannot be read (%s); they are kept as %s, and capture starts "
            "empty",
            self._entry.title,
            problem,
            kept,
        )


def redacted(exported: Mapping[str, Any]) -> Plain:
    """`exported`, what capture exports, with the words of the identifying registers and the
    values of the identifying points replaced; what is not replaced is shared with it."""
    found: Plain = dict(exported)
    found_map = cast(Plain | None, found.get("map"))
    if found_map is not None:
        found["map"] = {**found_map, "identity": _identity(found_map["identity"])}
    baseline = cast(Plain | None, found.get("baseline"))
    if baseline is not None:
        found["baseline"] = {**baseline, "values": _words(baseline["values"])}
    captures = cast(dict[str, list[Plain]], found.get("captures", {}))
    found["captures"] = {
        rule: [_capture(capture) for capture in records] for rule, records in captures.items()
    }
    return found


def _identity(identity: Mapping[str, Any]) -> Plain:
    return {key: REDACTED if key in IDENTIFYING_KEYS else found for key, found in identity.items()}


def _words(values: Mapping[str, Mapping[str, Any]]) -> Plain:
    """`values`, words by space and number, with the identifying registers' replaced."""
    found: Plain = dict(values)
    for space in {address.space for address in IDENTIFYING} & set(values):
        found[space] = {
            number: REDACTED if RawAddress(space, int(number)) in IDENTIFYING else word
            for number, word in values[space].items()
        }
    return found


def _capture(capture: Plain) -> Plain:
    found = {**capture, "identity": _identity(capture.get("identity") or {})}
    changed = cast(list[Plain] | None, capture.get("changed"))
    if changed is not None:
        found["changed"] = [
            {**change, "old": REDACTED, "new": REDACTED}
            if change["key"] in IDENTIFYING_KEYS or _raw_identifying(change["key"])
            else change
            for change in changed
        ]
    for read in ("start", "follow_up", "end"):
        plain = cast(Plain | None, capture.get(read))
        if plain is not None:
            found[read] = {**plain, "changes": [_change(change) for change in plain["changes"]]}
    return found


def _change(change: Plain) -> Plain:
    if RawAddress(change["space"], change["number"]) in IDENTIFYING:
        return {**change, "old": REDACTED, "new": REDACTED, "points": []}
    points = cast(list[Plain] | None, change.get("points"))
    if points is None or not any(point["key"] in IDENTIFYING_KEYS for point in points):
        return change
    return {
        **change,
        "points": [
            {**point, "old": REDACTED, "new": REDACTED}
            if point["key"] in IDENTIFYING_KEYS
            else point
            for point in points
        ],
    }


def _raw_identifying(key: str) -> bool:
    """Whether `key`, a raw register as a `Changed` names it, is an identifying register."""
    space, _, number = key.rpartition(" ")
    return number.isdigit() and RawAddress(space, int(number)) in IDENTIFYING
