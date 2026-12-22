"""Capture: off unless the options turn it on, kept in a Store of its own and saved a minute
after it changed, when Home Assistant stops and when the entry unloads, loaded after a restart,
a broken store set aside, removed with the entry, and in the diagnostics, without what identifies
the unit, also when it is full."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import storage
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from wavin_calefa_connect import CaptureSettings, Client, create_client_on
from wavin_calefa_connect.testing import (
    SERIAL_NUMBER,
    FakeClock,
    SimulatedModbusDevice,
    SimulatedModbusGateway,
    simulated_unit,
)

from custom_components.wavin_calefa_connect.capture import (
    STORAGE_VERSION,
    redacted,
    storage_key,
)
from custom_components.wavin_calefa_connect.const import (
    CONF_CAPTURE,
    CONF_CAPTURE_MAX_MB,
    CONF_CAPTURES_PER_RULE,
    DOMAIN,
)
from custom_components.wavin_calefa_connect.data import CalefaData
from custom_components.wavin_calefa_connect.mapping import REDACTED

from .conftest import UNIQUE_ID, entry_data, suggested_values

type Plain = dict[str, Any]

REAL_STORE_IO: object = getattr(storage, "_FileStoreIO")
"""Home Assistant's own file storage, which the harness replaces with a dictionary."""

type HassClient = Callable[[], Awaitable[TestClient[web.Request, web.Application]]]

ON = {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 50, CONF_CAPTURE_MAX_MB: 10}


def _options(hass: HomeAssistant) -> Any:
    # HA declares the options manager's user input as a bare `dict`.
    options: Any = hass.config_entries.options
    return options


def _entry(options: Mapping[str, Any] | None = None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Wavin Calefa II",
        unique_id=UNIQUE_ID,
        data=entry_data(),
        options=dict(options or {}),
    )


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> CalefaData:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = entry.runtime_data
    return data


async def _reloaded(hass: HomeAssistant, entry: MockConfigEntry) -> CalefaData:
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    data: CalefaData = entry.runtime_data
    return data


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, data: CalefaData, clock: FakeClock, seconds: float = 60) -> None:
    clock.advance(seconds)
    await data.client.poll()
    await hass.async_block_till_done()


async def _a_minute_later(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()


def _summary(client: Client) -> Plain:
    return cast(Plain, client.capture.summary()["summary"])


def _captures(client: Client, rule: str) -> list[Plain]:
    return list(cast(Plain, client.capture.export()["captures"]).get(rule, []))


def _quiet_unit() -> SimulatedModbusDevice:
    """A simulated unit showing no fault and no warning."""
    found = simulated_unit()
    found.input_registers[10670] = 0
    found.discrete_inputs[1] = 0
    found.discrete_inputs[7308] = 0
    return found


@pytest.fixture
def unit() -> SimulatedModbusDevice:
    return _quiet_unit()


# ===================================================================== stored data to start from


async def _settle(client: Client, most: int) -> None:
    passes = 0
    while client.seconds_until_next_poll() == 0:
        await client.poll()
        passes += 1
        assert passes < most


_MAPPED: list[Plain] = []


async def _mapped() -> Plain:
    """What a client that has mapped the simulated unit exports, made once.

    The map reads every gap one address at a time, so only the first 13,000 numbers of each
    table are read, past the unit's highest address, and the map is said to be of the whole
    table, as the integration maps it: the same addresses.
    """
    if not _MAPPED:
        client = create_client_on(
            SimulatedModbusGateway({1: _quiet_unit()}), clock=FakeClock(autojump=True)
        )
        await client.connect()
        client.capture.start(CaptureSettings(map_limit=13_000))
        await _settle(client, 100_000)
        exported = cast(Plain, json.loads(json.dumps(client.capture.export())))
        assert exported["map"]["limit"] == 13_000
        exported["map"]["limit"] = CaptureSettings().map_limit
        _MAPPED.append(exported)
        await client.disconnect()
    return deepcopy(_MAPPED[0])


_FULL: list[Plain] = []


async def _full() -> Plain:
    """An export of 10 MB, the most the default size allows: the fault code shown again and
    again, with hundreds of registers changing at each read. Made once."""
    if not _FULL:
        generator = random.Random(7)
        unit = _quiet_unit()
        clock = FakeClock(autojump=True)
        client = create_client_on(SimulatedModbusGateway({1: unit}), clock=clock)
        await client.connect()
        client.capture.load(await _mapped())
        settings = CaptureSettings(captures_per_rule=200, max_bytes=10_000_000)
        client.capture.start(settings)
        await _settle(client, 1_000)

        def stir() -> None:
            for number in range(10017, 10729):
                if number != 10670:
                    unit.input_registers[number] = generator.randrange(0, 0x10000)

        while cast(Plain, client.capture.export()["summary"])["left_out"]["captures"] == 0:
            unit.input_registers[10670] = 29
            stir()
            clock.advance(30)
            await _settle(client, 1_000)
            unit.input_registers[10670] = 0
            stir()
            clock.advance(30)
            await _settle(client, 1_000)
            clock.advance(120)
            stir()
            await _settle(client, 1_000)
        _FULL.append(cast(Plain, json.loads(json.dumps(client.capture.export()))))
        await client.disconnect()
    return deepcopy(_FULL[0])


def _stored(hass_storage: dict[str, Any], entry: MockConfigEntry, exported: Plain) -> None:
    key = storage_key(entry.entry_id)
    hass_storage[key] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": key,
        "data": {"export": json.dumps(exported, separators=(",", ":"))},
    }


def _saved(hass_storage: dict[str, Any], entry: MockConfigEntry) -> Plain:
    """What is saved: an export, as text without spaces, the size capture holds it to."""
    text = cast(str, hass_storage[storage_key(entry.entry_id)]["data"]["export"])
    assert text == json.dumps(json.loads(text), separators=(",", ":"), ensure_ascii=False)
    return cast(Plain, json.loads(text))


@pytest.fixture
async def capturing(
    hass: HomeAssistant, hass_storage: dict[str, Any], clock: FakeClock
) -> AsyncIterator[tuple[MockConfigEntry, CalefaData]]:
    """An entry with capture on, whose unit was mapped before, with its first full read taken."""
    entry = _entry(ON)
    _stored(hass_storage, entry, await _mapped())
    data = await _set_up(hass, entry)
    await _poll(hass, data, clock)
    summary = _summary(data.client)
    assert summary["running"] and summary["map"]["state"] == "complete"
    assert summary["baseline_at"] is not None
    yield entry, data
    if entry.state is ConfigEntryState.LOADED:
        await _unload(hass, entry)


# ===================================================================================== off


async def _diagnostics(
    hass: HomeAssistant, hass_client: HassClient, entry: MockConfigEntry
) -> Plain:
    """The entry's diagnostics as Home Assistant's own endpoint gives them for download."""
    assert await async_setup_component(hass, "diagnostics", {})
    client = await hass_client()
    response = await client.get(f"/api/diagnostics/config_entry/{entry.entry_id}")
    assert response.status == 200
    found = cast(Plain, json.loads(await response.text()))
    return cast(Plain, found["data"])


async def test_capture_is_off_by_default_and_nothing_of_it_runs(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    unit.input_registers[10670] = 29
    await _poll(hass, loaded, clock, 3600)
    await _a_minute_later(hass)
    capture = loaded.client.capture
    assert not capture.running
    assert _summary(loaded.client)["map"]["state"] == "none"
    assert _summary(loaded.client)["rules"] == []
    # The map starts at address 0, which no point reads.
    assert not [request for request in unit.requests if request.address == 0]
    assert storage_key(config_entry.entry_id) not in hass_storage


# ================================================================================= options


async def test_the_options_turn_capture_on_with_its_settings_and_off_again(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    loaded: CalefaData,
    config_entry: MockConfigEntry,
) -> None:
    _stored(hass_storage, config_entry, await _mapped())
    flow = await _options(hass).async_init(config_entry.entry_id)
    assert flow["type"] is FlowResultType.MENU
    assert flow["menu_options"] == ["level", "map_unit", "capture", "capture_clear", "capture_remap"]
    form = await _options(hass).async_configure(flow["flow_id"], {"next_step_id": "capture"})
    assert form["type"] is FlowResultType.FORM and form["step_id"] == "capture"
    suggested = suggested_values(form)
    assert suggested == {CONF_CAPTURE: False, CONF_CAPTURES_PER_RULE: 50, CONF_CAPTURE_MAX_MB: 10}
    done = await _options(hass).async_configure(
        form["flow_id"],
        {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 20, CONF_CAPTURE_MAX_MB: 5},
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.options == {
        CONF_CAPTURE: True,
        CONF_CAPTURES_PER_RULE: 20,
        CONF_CAPTURE_MAX_MB: 5,
    }
    data: CalefaData = config_entry.runtime_data
    assert data is not loaded and config_entry.state is ConfigEntryState.LOADED
    capture = data.client.capture
    assert capture.running
    assert (capture.settings.captures_per_rule, capture.settings.max_bytes) == (20, 5_000_000)
    assert _summary(data.client)["map"]["state"] == "complete"

    flow = await _options(hass).async_init(config_entry.entry_id)
    form = await _options(hass).async_configure(flow["flow_id"], {"next_step_id": "capture"})
    suggested = suggested_values(form)
    assert suggested == {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 20, CONF_CAPTURE_MAX_MB: 5}
    await _options(hass).async_configure(
        form["flow_id"],
        {CONF_CAPTURE: False, CONF_CAPTURES_PER_RULE: 20, CONF_CAPTURE_MAX_MB: 5},
    )
    await hass.async_block_till_done()
    data = config_entry.runtime_data
    assert not data.client.capture.running
    # What was captured stays: the map, and every rule's counters.
    assert _summary(data.client)["map"]["state"] == "complete"


@pytest.mark.parametrize(
    "user_input",
    [
        {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 9, CONF_CAPTURE_MAX_MB: 10},
        {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 201, CONF_CAPTURE_MAX_MB: 10},
        {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 50, CONF_CAPTURE_MAX_MB: 0},
        {CONF_CAPTURE: True, CONF_CAPTURES_PER_RULE: 50, CONF_CAPTURE_MAX_MB: 21},
    ],
)
async def test_the_options_refuse_settings_out_of_their_range(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    user_input: dict[str, Any],
) -> None:
    flow = await _options(hass).async_init(config_entry.entry_id)
    form = await _options(hass).async_configure(flow["flow_id"], {"next_step_id": "capture"})
    with pytest.raises(InvalidData):
        await _options(hass).async_configure(form["flow_id"], user_input)
    assert config_entry.options == {}


async def test_clearing_forgets_every_capture_once_confirmed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    capturing: tuple[MockConfigEntry, CalefaData],
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    entry, data = capturing
    unit.input_registers[10670] = 29
    await _poll(hass, data, clock)
    assert _captures(data.client, "fault_code")
    flow = await _options(hass).async_init(entry.entry_id)
    form = await _options(hass).async_configure(flow["flow_id"], {"next_step_id": "capture_clear"})
    assert form["type"] is FlowResultType.FORM and form["step_id"] == "capture_clear"
    assert _captures(data.client, "fault_code")
    done = await _options(hass).async_configure(form["flow_id"], {})
    assert (done["type"], done.get("reason")) == (FlowResultType.ABORT, "capture_cleared")
    assert not _captures(data.client, "fault_code")
    assert all(rule["count"] == 0 for rule in _summary(data.client)["rules"])
    await _a_minute_later(hass)
    assert _saved(hass_storage, entry)["captures"]["fault_code"] == []


async def test_mapping_again_maps_the_unit_once_confirmed(
    hass: HomeAssistant, capturing: tuple[MockConfigEntry, CalefaData]
) -> None:
    entry, data = capturing
    flow = await _options(hass).async_init(entry.entry_id)
    form = await _options(hass).async_configure(flow["flow_id"], {"next_step_id": "capture_remap"})
    assert form["type"] is FlowResultType.FORM and form["step_id"] == "capture_remap"
    assert _summary(data.client)["map"]["state"] == "complete"
    done = await _options(hass).async_configure(form["flow_id"], {})
    assert (done["type"], done.get("reason")) == (FlowResultType.ABORT, "capture_remapped")
    assert _summary(data.client)["map"]["state"] == "mapping"
    await _unload(hass, entry)


@pytest.mark.parametrize("step", ["capture_clear", "capture_remap"])
async def test_a_unit_not_loaded_cannot_be_cleared_or_mapped_again(
    hass: HomeAssistant, config_entry: MockConfigEntry, step: str
) -> None:
    config_entry.add_to_hass(hass)
    flow = await _options(hass).async_init(config_entry.entry_id)
    ended = await _options(hass).async_configure(flow["flow_id"], {"next_step_id": step})
    assert (ended.get("type"), ended.get("reason")) == (FlowResultType.ABORT, "not_loaded")


# ================================================================================== saving


async def test_a_capture_is_saved_a_minute_after_it_changed_and_loaded_after_a_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    capturing: tuple[MockConfigEntry, CalefaData],
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    entry, data = capturing
    unit.input_registers[10670] = 29
    await _poll(hass, data, clock)
    [capture] = _captures(data.client, "fault_code")
    assert capture["start"]["complete"]
    assert not _saved(hass_storage, entry)["captures"].get("fault_code")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert not _saved(hass_storage, entry)["captures"].get("fault_code")
    await _a_minute_later(hass)
    saved = _saved(hass_storage, entry)
    [stored] = saved["captures"]["fault_code"]
    assert stored["started_at"] == capture["started_at"]
    assert saved["baseline"]["values"]["input"]["15"] == REDACTED

    data = await _reloaded(hass, entry)
    [loaded] = _captures(data.client, "fault_code")
    assert loaded["started_at"] == capture["started_at"]
    assert data.client.capture.running
    assert _summary(data.client)["map"]["state"] == "complete"


def _watch_the_last_export(data: CalefaData, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether the unit was still polled at each export from now on."""
    polled: list[bool] = []
    capture = data.client.capture
    export = capture.export

    def watched() -> dict[str, object]:
        polled.append(data.poller is not None and not data.poller.done())
        return export()

    monkeypatch.setattr(capture, "export", watched)
    return polled


async def test_what_is_not_saved_yet_is_saved_when_the_entry_unloads_once_polling_stopped(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    capturing: tuple[MockConfigEntry, CalefaData],
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, data = capturing
    unit.input_registers[10670] = 29
    await _poll(hass, data, clock)
    polled_while_saving = _watch_the_last_export(data, monkeypatch)
    await _unload(hass, entry)
    assert len(_saved(hass_storage, entry)["captures"]["fault_code"]) == 1
    assert polled_while_saving == [False]


async def test_what_is_not_saved_yet_is_saved_when_home_assistant_stops_once_polling_stopped(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    capturing: tuple[MockConfigEntry, CalefaData],
    unit: SimulatedModbusDevice,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, data = capturing
    unit.input_registers[10670] = 29
    await _poll(hass, data, clock)
    polled_while_saving = _watch_the_last_export(data, monkeypatch)
    await hass.async_stop()
    assert len(_saved(hass_storage, entry)["captures"]["fault_code"]) == 1
    assert polled_while_saving == [False]


async def test_capture_that_cannot_start_stays_off_and_the_entry_sets_up(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = _entry({**ON, CONF_CAPTURES_PER_RULE: 5})
    _stored(hass_storage, entry, await _mapped())
    data = await _set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert not data.client.capture.running
    assert "cannot start" in caplog.text
    # Nothing of this run is saved: what was stored stays as it was.
    hass_storage.pop(storage_key(entry.entry_id))
    data.client.capture.clear()
    await _a_minute_later(hass)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    await _unload(hass, entry)
    assert storage_key(entry.entry_id) not in hass_storage


async def test_nothing_is_saved_while_nothing_changed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    capturing: tuple[MockConfigEntry, CalefaData],
) -> None:
    entry, _ = capturing
    await _a_minute_later(hass)
    hass_storage.pop(storage_key(entry.entry_id))
    await _unload(hass, entry)
    assert storage_key(entry.entry_id) not in hass_storage


async def test_removing_the_entry_removes_its_captures(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    capturing: tuple[MockConfigEntry, CalefaData],
) -> None:
    entry, _ = capturing
    assert storage_key(entry.entry_id) in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert storage_key(entry.entry_id) not in hass_storage


# ================================================================= stored data that is broken


@pytest.fixture
def real_files(
    hass: HomeAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Home Assistant's own file storage, in a directory of the test's own; its directory."""
    monkeypatch.setattr(storage, "_FileStoreIO", REAL_STORE_IO)
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    directory = tmp_path / storage.STORAGE_DIR
    directory.mkdir()
    return directory


def _envelope(entry: MockConfigEntry, data: object, version: int = STORAGE_VERSION) -> str:
    key = storage_key(entry.entry_id)
    return json.dumps({"version": version, "minor_version": 1, "key": key, "data": data})


def _exported(data: object) -> dict[str, str]:
    return {"export": json.dumps(data)}


@pytest.mark.parametrize(
    "kind", ["newer store", "newer captures", "not captures", "not json", "no export", "a list"]
)
async def test_stored_captures_that_cannot_be_read_are_kept_aside_and_capture_starts_empty(
    hass: HomeAssistant,
    real_files: Path,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    entry = _entry(ON)
    exported = await _mapped()
    exported["summary"]["rules"][0]["count"] = 3
    text = {
        "newer store": _envelope(entry, _exported(exported), version=STORAGE_VERSION + 1),
        "newer captures": _envelope(entry, _exported({**exported, "format_version": 99})),
        "not captures": _envelope(entry, _exported({"format_version": 1, "summary": []})),
        "not json": _envelope(entry, {"export": json.dumps(exported)[:-1]}),
        "no export": _envelope(entry, exported),
        "a list": _envelope(entry, [exported]),
    }[kind]
    stored = real_files / storage_key(entry.entry_id)
    stored.write_text(text, encoding="utf-8")

    data = await _set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    [kept] = list(real_files.glob(f"{stored.name}.broken.*"))
    assert kept.read_text(encoding="utf-8") == text
    assert "cannot be read" in caplog.text and kept.name in caplog.text
    capture = data.client.capture
    assert capture.running
    assert all(rule["count"] == 0 for rule in _summary(data.client)["rules"])
    await _unload(hass, entry)


async def test_a_truncated_store_is_kept_aside_by_home_assistant_and_capture_starts_empty(
    hass: HomeAssistant, real_files: Path
) -> None:
    entry = _entry()
    stored = real_files / storage_key(entry.entry_id)
    stored.write_text(_envelope(entry, _exported(await _mapped()))[:5000], encoding="utf-8")
    data = await _set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert len(list(real_files.glob(f"{stored.name}.corrupt.*"))) == 1
    assert _summary(data.client)["rules"] == []
    await _unload(hass, entry)


async def test_removing_the_entry_removes_its_captures_and_those_kept_aside(
    hass: HomeAssistant, real_files: Path
) -> None:
    entry = _entry(ON)
    stored = real_files / storage_key(entry.entry_id)
    stored.write_text(_envelope(entry, _exported({"format_version": 99})), encoding="utf-8")
    other = real_files / storage_key("another_entry")
    other.write_text(_envelope(entry, _exported(await _mapped())), encoding="utf-8")
    await _set_up(hass, entry)
    await _unload(hass, entry)
    assert stored.exists() and list(real_files.glob(f"{stored.name}.broken.*"))
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not list(real_files.glob(f"{stored.name}*"))
    assert other.exists()


# ============================================================================= diagnostics


async def test_the_diagnostics_hold_the_captures_after_their_summary_without_the_serial(
    hass: HomeAssistant,
    hass_client: HassClient,
    capturing: tuple[MockConfigEntry, CalefaData],
    unit: SimulatedModbusDevice,
    clock: FakeClock,
) -> None:
    entry, data = capturing
    unit.input_registers[10670] = 29
    await _poll(hass, data, clock)
    diagnostics = await _diagnostics(hass, hass_client, entry)
    capture = cast(Plain, diagnostics["capture"])
    assert list(capture) == [
        "enabled",
        "format_version",
        "summary",
        "occurrences",
        "captures",
        "map",
        "baseline",
    ]
    assert capture["enabled"] is True
    [fault] = capture["captures"]["fault_code"]
    assert fault["condition"] == "active_fault_code != 0"
    assert capture["baseline"]["values"]["input"]["15"] == REDACTED
    assert capture["baseline"]["values"]["holding"]["10"] == REDACTED
    text = json.dumps(diagnostics)
    assert str(SERIAL_NUMBER) not in text and UNIQUE_ID not in text


async def test_the_diagnostics_say_capture_is_off(
    hass: HomeAssistant,
    hass_client: HassClient,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
) -> None:
    diagnostics = await _diagnostics(hass, hass_client, config_entry)
    capture = cast(Plain, diagnostics["capture"])
    assert capture["enabled"] is False
    assert capture["summary"]["running"] is False


async def test_the_diagnostics_of_a_full_store_are_valid_json_within_its_size(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    hass_client: HassClient,
    clock: FakeClock,
) -> None:
    full = await _full()
    entry = _entry({**ON, CONF_CAPTURES_PER_RULE: 200})
    _stored(hass_storage, entry, full)
    data = await _set_up(hass, entry)
    await _poll(hass, data, clock)

    gaps: list[float] = []

    async def watch() -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    watcher = hass.async_create_background_task(watch(), "watch the event loop")
    started = time.perf_counter()
    diagnostics = await _diagnostics(hass, hass_client, entry)
    took = time.perf_counter() - started
    watcher.cancel()
    capture = cast(Plain, diagnostics["capture"])
    size = len(json.dumps({k: v for k, v in capture.items() if k != "enabled"},
                          separators=(",", ":"), ensure_ascii=False).encode())
    print(f"full diagnostics: {took:.2f} s, longest block of the event loop {max(gaps):.2f} s, "
          f"capture {size / 1e6:.2f} MB")
    assert 9_000_000 < size <= 10_000_000 + 1_000
    assert len(capture["captures"]["fault_code"]) > 40
    assert str(SERIAL_NUMBER) not in json.dumps(diagnostics)
    await _unload(hass, entry)
    envelope = json.dumps(hass_storage[storage_key(entry.entry_id)], indent=2).encode()
    print(f"saved {len(envelope) / 1e6:.2f} MB")
    assert len(envelope) < 1.25 * 10_000_000


# =============================================================================== redacting


def test_what_identifies_the_unit_is_redacted_and_nothing_else() -> None:
    change = {"space": "input", "number": 20, "old": 1, "new": 2, "points": [
        {"key": "outdoor_temp", "old": 0.01, "new": 0.02}]}
    serial = {"space": "input", "number": 15, "old": 1, "new": 2, "points": [
        {"key": "serial_number", "old": 1, "new": 2}]}
    named = {"space": "holding", "number": 30, "old": 1, "new": 2, "points": [
        {"key": "location_name", "old": "a", "new": "b"},
        {"key": "standby_enable", "old": False, "new": True}]}
    exported: Plain = {
        "format_version": 1,
        "summary": {"rules": []},
        "captures": {"rule": [{
            "identity": {"serial_number": 1, "model": "x"},
            "changed": [
                {"key": "serial_number", "old": 1, "new": 2},
                {"key": "input 16", "old": 1, "new": 2},
                {"key": "input 20", "old": 1, "new": 2},
                {"key": "heating_active", "old": False, "new": True},
            ],
            "start": {"changes": [change, serial, named]},
            "follow_up": None,
            "end": None,
        }]},
        "map": {"identity": {"location_name": "home"}, "addresses": {}},
        "baseline": {"values": {"input": {"15": 7, "20": 8}, "discrete_input": {"1": 1}}},
    }
    before = deepcopy(exported)
    found = redacted(exported)
    assert exported == before
    [capture] = found["captures"]["rule"]
    assert capture["identity"] == {"serial_number": REDACTED, "model": "x"}
    assert [entry["old"] for entry in capture["changed"]] == [REDACTED, REDACTED, 1, False]
    start = capture["start"]["changes"]
    assert start[0] is change
    assert start[1] == {"space": "input", "number": 15, "old": REDACTED, "new": REDACTED,
                        "points": []}
    assert start[2]["points"] == [
        {"key": "location_name", "old": REDACTED, "new": REDACTED},
        {"key": "standby_enable", "old": False, "new": True},
    ]
    assert found["map"]["identity"] == {"location_name": REDACTED}
    assert found["baseline"]["values"] == {"input": {"15": REDACTED, "20": 8},
                                           "discrete_input": {"1": 1}}


def test_an_export_with_nothing_captured_yet_is_redacted_as_it_is() -> None:
    exported: Plain = {"format_version": 1, "summary": {}, "captures": {}, "map": None,
                       "baseline": None}
    assert redacted(exported) == exported

