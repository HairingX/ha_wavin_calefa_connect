"""The mappings of a unit, kept so that its diagnostics can show them: what the user said about it,
its identity, the first full scan, what changed at each test after it, the user's comments, and
each value the user wrote down from the unit's display with the read taken as it was saved.

The registers that hold the unit's serial number, its network address and its location's name are
never stored."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, cast

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey
from wavin_calefa_connect import Area, RawAddress, RegisterChange, Snapshot

from .const import DOMAIN, MAPPINGS_KEPT, READINGS_KEPT, STEPS_KEPT

STORAGE_VERSION = 1
"""The version of the stored mappings' shape."""

REDACTED = "**REDACTED**"

IDENTIFYING: frozenset[RawAddress] = frozenset(
    {RawAddress("input", number) for number in (15, 16, 17, 18)}
    | {RawAddress("holding", number) for number in range(10, 26)}
)
"""The registers whose words identify the unit or its owner: the serial number (IR 15-16), the
unit's network address (IR 17-18) and the location's name (HR 10-25)."""

IDENTIFYING_KEYS: frozenset[str] = frozenset({"serial_number", "location_name"})
"""The keys of the points whose values identify the unit or its owner; the serial number's prefix
says only which kind of unit it is."""

_LOCKS: HassKey[dict[str, asyncio.Lock]] = HassKey(f"{DOMAIN}_mapping_locks")
"""One lock per entry, so that two guides of one unit never store over each other."""

type Plain = dict[str, Any]


def plain_snapshot(snapshot: Snapshot) -> Plain:
    """`snapshot` as plain data, with the word of each identifying register replaced."""
    plain: Plain = dict(snapshot.as_plain())
    values = cast(dict[str, dict[str, Any]], plain["values"])
    for address in IDENTIFYING:
        words = values.get(address.space, {})
        if str(address.number) in words:
            words[str(address.number)] = REDACTED
    return plain


def plain_change(change: RegisterChange) -> Plain:
    """`change` as plain data; for an identifying register, only that it changed."""
    plain: Plain = dict(change.as_plain())
    if change.address in IDENTIFYING:
        plain.update({"before": REDACTED, "after": REDACTED, "bits": []})
    return plain


def _store(hass: HomeAssistant, entry_id: str) -> Store[Plain]:
    return Store[Plain](hass, STORAGE_VERSION, f"{DOMAIN}.mappings.{entry_id}")


async def load_mappings(hass: HomeAssistant, entry_id: str) -> list[Plain]:
    """The entry's mappings as stored, the oldest first; none before the first is stored.

    The identifying registers are redacted again, for mappings stored before every one of them
    was redacted.
    """
    stored = await _store(hass, entry_id).async_load()
    return [_redacted(found) for found in stored["mappings"]] if stored is not None else []


def _redacted(stored: Any) -> Any:
    """`stored` with the word of each identifying register replaced, in every snapshot and every
    change it holds."""
    if isinstance(stored, list):
        return [_redacted(item) for item in cast(list[Any], stored)]
    if not isinstance(stored, dict):
        return stored
    found = {key: _redacted(item) for key, item in cast(dict[str, Any], stored).items()}
    if {"space", "number", "before", "after"} <= found.keys():
        if RawAddress(found["space"], found["number"]) in IDENTIFYING:
            found.update({"before": REDACTED, "after": REDACTED, "bits": []})
    elif isinstance(found.get("values"), dict) and "taken_at" in found:
        for address in IDENTIFYING:
            words = found["values"].get(address.space, {})
            if str(address.number) in words:
                words[str(address.number)] = REDACTED
    return found


async def remove_mappings(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the entry's stored mappings, once no guide is storing, and the lock guides store
    under."""
    async with _lock(hass, entry_id):
        await _store(hass, entry_id).async_remove()
    hass.data.setdefault(_LOCKS, {}).pop(entry_id, None)


def _lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    return hass.data.setdefault(_LOCKS, {}).setdefault(entry_id, asyncio.Lock())


def mapping(
    *,
    started_at: datetime,
    type_plate: str,
    model: str,
    firmware: str | None,
    identity: dict[str, Any],
    device: dict[str, str | None],
    areas: Sequence[Area],
    baseline: Snapshot,
    seconds: float,
) -> Plain:
    """A new mapping, with its first full scan and how many seconds it took, and no tests or
    readings yet; `type_plate` is the unit as the user read it off its type plate."""
    return {
        "started_at": started_at.isoformat(),
        "type_plate": type_plate,
        "model": model,
        "firmware": firmware,
        "identity": identity,
        "device": device,
        "areas": [{"space": area.space, "start": area.start, "count": area.count} for area in areas],
        "baseline": plain_snapshot(baseline),
        "baseline_seconds": seconds,
        "steps": [],
        "readings": [],
    }


def step(at: datetime, title: str, suggestion: str | None, changes: Sequence[RegisterChange]) -> Plain:
    """One test of a mapping: what the user tested, the suggestion it followed if any, and what the
    scan after it changed."""
    return {"at": at.isoformat(), "title": title, "suggestion": suggestion,
            "changes": [plain_change(change) for change in changes]}


def reading(what: str, value: str, read: Snapshot) -> Plain:
    """A value the user wrote down from the unit's display, as written, with every register read
    as it was saved."""
    return {"at": read.taken_at.isoformat(), "what": what, "value": value, "read": plain_snapshot(read)}


class Mappings:
    """Adds to the entry's stored mappings, each time saved at once, so that a guide closed part
    way keeps what it found until then."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._store = _store(hass, entry_id)
        self._lock = _lock(hass, entry_id)

    async def async_start(self, found: Plain) -> None:
        """Store `found` as the newest mapping; the oldest gives way beyond the latest kept."""
        async with self._lock:
            kept = [*await load_mappings(self._hass, self._entry_id), found][-MAPPINGS_KEPT:]
            await self._store.async_save({"mappings": kept})

    async def async_add_step(self, started_at: str, added: Plain) -> bool:
        """Add `added` to the mapping that started at `started_at`, unless it has the most steps
        kept; whether it was added. A mapping that gave way to newer ones takes none."""
        return await self._update(started_at, lambda found: _append(found["steps"], added, STEPS_KEPT))

    async def async_add_reading(self, started_at: str, added: Plain) -> bool:
        """Add `added` to the readings of the mapping that started at `started_at`, unless it has
        the most readings kept; whether it was added. A mapping that gave way to newer ones takes
        none."""
        return await self._update(started_at, lambda found: _append(found["readings"], added, READINGS_KEPT))

    async def async_annotate(self, started_at: str, index: int, comments: Mapping[str, str]) -> bool:
        """Store the user's comment on each change of step `index` that `comments` names by its
        address's text; whether the mapping still has the step."""

        def annotate(found: Plain) -> bool:
            if not 0 <= index < len(found["steps"]):
                return False
            for change in found["steps"][index]["changes"]:
                comment = comments.get(f"{change['space']} {change['number']}")
                if comment is not None:
                    change["comment"] = comment
            return True
        return await self._update(started_at, annotate)

    async def async_finish(self, started_at: str, final: Plain) -> bool:
        """Store what the full read at the end of the mapping that started at `started_at` found;
        whether the mapping is still kept."""

        def set_final(found: Plain) -> bool:
            found["final"] = final
            return True
        return await self._update(started_at, set_final)

    async def _update(self, started_at: str, change: Callable[[Plain], bool]) -> bool:
        async with self._lock:
            kept = await load_mappings(self._hass, self._entry_id)
            found = next((each for each in kept if each["started_at"] == started_at), None)
            if found is None or not change(found):
                return False
            await self._store.async_save({"mappings": kept})
            return True


def _append(kept: list[Plain], added: Plain, most: int) -> bool:
    if len(kept) >= most:
        return False
    kept.append(added)
    return True
