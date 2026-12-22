"""Reads every address of the unit when it raises a warning or an error that no known alarm bit
explains, and once more when it clears, and keeps what changed in between, so that the bit or
register of the fault can be found.

Every address is also read whenever neither the warning nor the error shows, to compare the next
fault with. The registers that identify the unit or its owner are never read here, so nothing of
them is stored or logged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from wavin_calefa_connect import (
    ALARM,
    Client,
    ClientError,
    DataValue,
    Key,
    Level,
    PointKey,
    RawAddress,
    Snapshot,
    difference,
    known_addresses,
)

from .const import DOMAIN, UNKNOWN_ALARMS_KEPT
from .data import CalefaConfigEntry, value
from .mapping import IDENTIFYING, Plain, plain_snapshot

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
"""The version of the stored shape."""

SUMMARIES: tuple[Key[bool], ...] = (PointKey.SYSTEM_WARNING, PointKey.SYSTEM_ERROR)
"""The unit's aggregated warning and error, whose rise starts the watch."""

DESCRIBED = 20
"""How many candidates the log names; the diagnostics hold them all."""


def _store(hass: HomeAssistant, entry_id: str) -> Store[Plain]:
    return Store[Plain](hass, STORAGE_VERSION, f"{DOMAIN}.unknown_alarms.{entry_id}")


async def load_unknown_alarms(hass: HomeAssistant, entry_id: str) -> Plain:
    """What is stored for the entry: `findings`, the oldest first; `open`, the fault not yet
    cleared, or None; and `before`, the latest read while no fault showed, or None."""
    stored = await _store(hass, entry_id).async_load()
    if stored is None:
        return {"findings": [], "open": None, "before": None}
    return {"findings": list(stored["findings"]), "open": stored["open"], "before": stored["before"]}


async def remove_unknown_alarms(hass: HomeAssistant, entry_id: str) -> None:
    """Remove what is stored for the entry."""
    await _store(hass, entry_id).async_remove()


def addresses_to_read(client: Client) -> dict[RawAddress, int]:
    """Every address the unit's firmware is known to have, but those identifying the unit or its
    owner, each with a word of 0 to read it by."""
    major, minor = value(client, PointKey.SOFTWARE_MAJOR), value(client, PointKey.SOFTWARE_MINOR)
    firmware = (major, minor) if major is not None and minor is not None else None
    known = known_addresses(firmware)
    found: dict[RawAddress, int] = {}
    for table, numbers in known.items():
        space = table(0).space
        for number in numbers:
            address = RawAddress(space, number)
            if address not in IDENTIFYING:
                found[address] = 0
    return found


def from_plain(stored: Plain) -> Snapshot:
    """The snapshot `plain_snapshot` made of a read without identifying registers."""
    values = {RawAddress(space, int(number)): word
              for space, words in stored["values"].items() for number, word in words.items()}
    missing = [RawAddress(space, number)
               for space, numbers in stored["missing"].items() for number in numbers]
    return Snapshot(datetime.fromisoformat(stored["taken_at"]), values, missing)


def finding(before: Snapshot | None, during: Snapshot, after: Snapshot, *, raised: Iterable[str],
            known_on: Iterable[str]) -> Plain:
    """What one unknown fault changed.

    `candidates` are the registers that differ while the fault shows from both the read before it
    and the read after it: what came and went with the fault. Without a read before it, every
    register that differs between the fault and its clearing is a candidate. Those back at their
    value from before the fault come first: a value that only drifts seldom returns.
    """
    cleared = {change.address: change for change in difference(during, after)}
    if before is None:
        came = set(cleared)
    else:
        came = {change.address for change in difference(before, during)}
    candidates: list[Plain] = []
    for address in sorted(came & set(cleared)):
        was = before.values.get(address) if before is not None else None
        candidates.append({
            "space": address.space, "number": address.number, "before": was,
            "during": during.values.get(address), "after": after.values.get(address),
            "returned": before is not None and was == after.values.get(address),
            "bits": list(cleared[address].bits),
        })
    candidates.sort(key=lambda candidate: not candidate["returned"])
    return {
        "raised": sorted(raised),
        "known_alarms_on": sorted(known_on),
        "before_at": before.taken_at.isoformat() if before is not None else None,
        "during_at": during.taken_at.isoformat(),
        "after_at": after.taken_at.isoformat(),
        "changed_when_it_cleared": len(cleared),
        "candidates": candidates,
    }


def describe(candidates: Sequence[Plain]) -> str:
    """The first candidates in one line, such as "discrete_input 7305: 0 -> 1 -> 0"."""
    if not candidates:
        return "none"
    named = "; ".join(f"{c['space']} {c['number']}: {c['before']} -> {c['during']} -> {c['after']}"
                      for c in candidates[:DESCRIBED])
    more = len(candidates) - DESCRIBED
    return f"{named}; and {more} more" if more > 0 else named


class UnknownAlarmWatch:
    """Watches the unit's warning and error for a rise no known alarm bit explains."""

    def __init__(self, hass: HomeAssistant, entry: CalefaConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._client = entry.runtime_data.client
        self._store = _store(hass, entry.entry_id)
        self._lock = asyncio.Lock()
        self._alarms: tuple[Key[Any], ...] = tuple(point.key for point in self._client.select(ALARM))
        self._raised: frozenset[str] | None = None
        """The summaries on when last looked at; None before the first look."""
        self._known_on: frozenset[str] = frozenset()
        self._before: Snapshot | None = None
        """The latest read while neither summary was on."""
        self._open: Plain | None = None
        """The unknown fault showing now: its read, what raised it and the known alarms then on."""
        self._findings: list[Plain] = []
        self._looking: set[asyncio.Task[None]] = set()

    async def async_start(self) -> None:
        """Load what was stored, and look at the summaries now and at every change of them; with
        polling disabled in the entry's system options, nothing is read by itself, so not this
        either. At a level that leaves out an alarm, a known fault would pass for an unknown one,
        so nothing is watched."""
        if self._entry.pref_disable_polling or self._client.level is Level.VERIFIED:
            return
        stored = await load_unknown_alarms(self._hass, self._entry.entry_id)
        self._findings, self._open = stored["findings"], stored["open"]
        self._before = from_plain(stored["before"]) if stored["before"] is not None else None
        for key in SUMMARIES:
            self._entry.async_on_unload(self._client.subscribe(key, self._changed))

    async def async_stop(self) -> None:
        """Stop every look, so that none reads from a closing connection or stores after the
        entry is removed."""
        for task in self._looking:
            task.cancel()
        await self.async_idle()

    async def async_idle(self) -> None:
        """Wait until every look started so far has ended."""
        while self._looking:
            await asyncio.wait(set(self._looking))

    @callback
    def _changed(self, _key: Key[bool], _old: DataValue[bool] | None, _new: DataValue[bool]) -> None:
        task = self._entry.async_create_background_task(
            self._hass, self._look(), f"{DOMAIN} unknown fault watch {self._entry.title}"
        )
        self._looking.add(task)
        task.add_done_callback(self._looking.discard)

    async def _look(self) -> None:
        """Compare the summaries and the known alarm bits with the last look, and read every
        address when a summary rose that no known alarm bit rose with, when such a fault cleared,
        or when nothing shows."""
        async with self._lock:
            current = [self._client.value(key) for key in SUMMARIES]
            if not all(found is not None and found.is_good for found in current):
                # Not read, or not answered lately: looked at again once it is.
                return
            raised = frozenset(str(key) for key, found in zip(SUMMARIES, current, strict=True)
                               if found is not None and found.value)
            try:
                await self._client.refresh(ALARM)
                known_on = frozenset(str(key) for key in self._alarms if value(self._client, key) is True)
                await self._act(raised, known_on)
            except ClientError as err:
                _LOGGER.warning("Could not read the addresses of %s for an unknown fault: %s",
                                self._entry.title, err)
                if self._open is not None:
                    # The clearing is seen even unread: the next look reads it, and a new rise
                    # of the same summary is not taken for this fault.
                    self._raised = raised
                return
            except Exception:
                # A background task: what goes wrong is logged, and the next change is looked at.
                _LOGGER.exception("Unexpected error watching %s for an unknown fault", self._entry.title)
                return
            self._raised, self._known_on = raised, known_on

    async def _act(self, raised: frozenset[str], known_on: frozenset[str]) -> None:
        first = self._raised is None
        rose = raised - (self._raised or frozenset())
        if self._open is not None:
            if set(self._open["raised"]) - raised:
                await self._close(raised)
                return
            if first or not rose & set(self._open["raised"]):
                return
            _LOGGER.warning("The unknown %s of %s cleared while it could not be read, so it is not "
                            "kept", " and ".join(self._open["raised"]), self._entry.title)
            self._open = None
        if rose and not known_on - (frozenset() if first else self._known_on):
            during = await self._read()
            self._open = {"read": plain_snapshot(during), "raised": sorted(rose),
                          "known_alarms_on": sorted(known_on)}
            await self._save()
            _LOGGER.info("%s raised %s, which no known alarm explains; every address was read",
                         self._entry.title, " and ".join(sorted(rose)))
        elif not raised:
            self._before = await self._read()
            await self._save()

    async def _close(self, raised: frozenset[str]) -> None:
        assert self._open is not None
        after = await self._read()
        found = {"started_at": self._open["read"]["taken_at"],
                 **finding(self._before, from_plain(self._open["read"]), after,
                           raised=self._open["raised"], known_on=self._open["known_alarms_on"])}
        self._findings = [*self._findings, found][-UNKNOWN_ALARMS_KEPT:]
        self._open = None
        self._before = after if not raised else None
        await self._save()
        _LOGGER.info("The unknown %s of %s cleared; what came and went with it: %s",
                     " and ".join(found["raised"]), self._entry.title, describe(found["candidates"]))

    async def _read(self) -> Snapshot:
        wanted = Snapshot(dt_util.utcnow(), addresses_to_read(self._client), ())
        return await self._client.read_mapped(wanted)

    async def _save(self) -> None:
        before = plain_snapshot(self._before) if self._before is not None else None
        await self._store.async_save({"findings": self._findings, "open": self._open, "before": before})
