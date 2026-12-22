"""Mapping a unit: the guide in the options, the scans it makes and only those, what it shows and
stores, the user's comments, and what the diagnostics show of it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import probatio
import pytest
import yaml
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry
from wavin_calefa_connect import MAPPING_LIMIT, POINTS, RawAddress, RegisterChange, Snapshot
from wavin_calefa_connect.testing import (
    SERIAL_NUMBER,
    FakeClock,
    FunctionCode,
    SimulatedModbusDevice,
    SimulatedModbusGateway,
)

from custom_components.wavin_calefa_connect import guide as guide_module
from custom_components.wavin_calefa_connect.const import (
    DOMAIN,
    MAPPING_REPORT_URL,
    MAPPINGS_KEPT,
    REGISTER_FIELDS,
)
from custom_components.wavin_calefa_connect.data import CalefaData
from custom_components.wavin_calefa_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.wavin_calefa_connect.guide import (
    READINGS,
    SUGGESTIONS,
    MappingGuide,
    comment_lines,
    parse_comments,
    space_text,
)
from custom_components.wavin_calefa_connect.mapping import (
    REDACTED,
    Mappings,
    load_mappings,
    reading,
    step,
)

from .conftest import HOST, PORT

REPOSITORY = Path(__file__).parents[1]
TRANSLATIONS = REPOSITORY / "custom_components" / "wavin_calefa_connect" / "translations"
LIMIT = 1
"""The scans of these tests read each table only up to the highest address the unit's points
read, so that a scan takes little time."""
UNIT = "Wavin Calefa II"
WRITES = {
    FunctionCode.WRITE_SINGLE_COIL,
    FunctionCode.WRITE_SINGLE_REGISTER,
    FunctionCode.WRITE_MULTIPLE_COILS,
    FunctionCode.WRITE_MULTIPLE_REGISTERS,
    FunctionCode.MASK_WRITE_REGISTER,
}


@pytest.fixture(autouse=True)
def small_scans(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(guide_module, "MAPPING_LIMIT", LIMIT)
    yield


@pytest.fixture(autouse=True)
def answering_everywhere(unit: SimulatedModbusDevice) -> Callable[[], None]:
    """Make the unit answer 0 at every address it lacks below where the scans end, so that a scan
    reads in few requests: an absent address costs a request of its own.

    Returns what makes the unit as it was, absent addresses and all.
    """
    tables = _tables_of(unit)
    added: dict[str, list[int]] = {space: [] for space in tables}
    for space, end in _point_ends().items():
        table = tables[space]
        for number in range(end):
            if number not in table:
                table[number] = 0
                added[space].append(number)

    def restore() -> None:
        for space, numbers in added.items():
            for number in numbers:
                tables[space].pop(number, None)

    return restore


def _tables_of(unit: SimulatedModbusDevice) -> dict[str, dict[int, Any]]:
    tables: dict[str, dict[int, Any]] = {
        "discrete_input": unit.discrete_inputs,
        "holding": unit.holding_registers,
        "input": unit.input_registers,
    }
    return tables


def _point_ends() -> dict[str, int]:
    """One past the highest address the unit's points read or write, in each table."""
    ends: dict[str, int] = {}
    for point in POINTS:
        for access in (point.read, point.write):
            if access is not None:
                end = access.address + point.registers
                ends[access.space] = max(ends.get(access.space, 0), end)
    return ends


def _options(hass: HomeAssistant) -> Any:
    # HA declares the options manager's user input as a bare `dict`.
    options: Any = hass.config_entries.options
    return options


def _translations(language: str) -> dict[str, Any]:
    translations: dict[str, Any] = json.loads(
        (TRANSLATIONS / f"{language}.json").read_text(encoding="utf-8")
    )
    return translations


LABELS = _translations("en")["selector"]["mapping_label"]["options"]


async def _menu(hass: HomeAssistant, entry: MockConfigEntry, option: str) -> ConfigFlowResult:
    """The options of `entry`, at `option` of their menu."""
    flow: ConfigFlowResult = await _options(hass).async_init(entry.entry_id)
    return await _options(hass).async_configure(flow["flow_id"], {"next_step_id": option})


async def _go(hass: HomeAssistant, flow_id: str, option: str) -> ConfigFlowResult:
    return await _options(hass).async_configure(flow_id, {"next_step_id": option})


async def _read(hass: HomeAssistant, result: ConfigFlowResult) -> ConfigFlowResult:
    """The step a scan in progress goes on with, once it has ended."""
    assert result.get("type") is FlowResultType.SHOW_PROGRESS
    assert result.get("progress_action") == "reading"
    await hass.async_block_till_done()
    return await _options(hass).async_configure(result["flow_id"])


async def _scanned(
    hass: HomeAssistant, entry: MockConfigEntry, type_plate: str = "Calefa II DH unit V 40-40 H ITC"
) -> ConfigFlowResult:
    """The guide, past its first scan."""
    start = await _menu(hass, entry, "map_unit")
    return await _read(
        hass, await _options(hass).async_configure(start["flow_id"], {"type_plate": type_plate})
    )


async def _test(
    hass: HomeAssistant,
    flow_id: str,
    title: str,
    suggestion: str = "other",
    change: Callable[[], object] | None = None,
) -> ConfigFlowResult:
    """One test from the menu: chosen and named, the unit read before the change, `change` made,
    and the unit read again; where the read before fails, the step it goes on with."""
    await _go(hass, flow_id, "map_test")
    made = await _read(
        hass,
        await _options(hass).async_configure(flow_id, {"suggestion": suggestion, "change": title}),
    )
    if made.get("step_id") != "map_change":
        return made
    if change is not None:
        change()
    return await _read(hass, await _options(hass).async_configure(flow_id, {}))


async def _write(hass: HomeAssistant, flow_id: str, what: str, value: str = "") -> ConfigFlowResult:
    """One value written down from the display and saved; the step its read goes on with."""
    return await _read(
        hass, await _options(hass).async_configure(flow_id, {"what": what, "value": value})
    )


def _schema(form: ConfigFlowResult) -> list[dict[str, Any]]:
    """The form's fields as the frontend is sent them."""
    fields: Any = probatio.to_field_list(
        form.get("data_schema"), custom_serializer=cv.custom_serializer
    )
    assert isinstance(fields, list)
    return cast(list[dict[str, Any]], fields)


def _ends(data: CalefaData) -> dict[str, int]:
    """Where the scans of these tests end in each table: one past the last address they read."""
    return {area.space: area.start + area.count for area in data.client.mapping_areas(limit=LIMIT)}


def _tables(unit: SimulatedModbusDevice) -> dict[str, dict[int, int]]:
    return {
        "discrete_input": {number: int(bit) for number, bit in unit.discrete_inputs.items()},
        "holding": dict(unit.holding_registers),
        "input": dict(unit.input_registers),
    }


def _found(data: CalefaData, unit: SimulatedModbusDevice) -> str:
    """What the first scan of `unit` finds, as the guide tells it."""
    names = {
        "discrete_input": "discrete inputs",
        "holding": "holding registers",
        "input": "input registers",
    }
    ends = _ends(data)
    lines: list[str] = []
    for space, table in _tables(unit).items():
        words = [word for number, word in table.items() if number < ends[space]]
        lines.append(
            f"- {names[space]}: {len(words)} answered, {sum(1 for word in words if word)} not 0, "
            f"{ends[space] - len(words)} absent"
        )
    return "\n".join(lines)


def _wrote(unit: SimulatedModbusDevice) -> bool:
    return any(request.function in WRITES for request in unit.requests)


# =========================================================================== translations


@pytest.mark.parametrize("language", ["en", "da"])
def test_the_guide_is_translated_with_its_placeholders_labels_and_suggestions(
    language: str,
) -> None:
    translations = _translations(language)
    options = translations["options"]
    steps = options["step"]
    assert set(steps["init"]["menu_options"]) == {
        "level",
        "map_unit",
        "capture",
        "capture_clear",
        "capture_remap",
    }
    start = steps["map_start"]["description"]
    assert all(f"{{{key}}}" in start for key in ("unit", "firmware", "report_url"))
    assert set(steps["map_start"]["data"]) == set(steps["map_start"]["data_description"]) == {
        "type_plate"
    }
    assert "{found}" in steps["map_found"]["description"]
    assert set(steps["map_found"]["menu_options"]) == {"map_reading", "map_test", "map_send"}
    assert all(
        "{unit}" in steps[name]["description"] for name in steps if name.startswith("map_")
    )
    assert set(steps["map_test"]["data"]) == {"suggestion", "change"}
    assert "{result}" in steps["map_result"]["description"]
    assert set(steps["map_result"]["data"]) == {"more"}
    assert set(steps["map_tested"]["menu_options"]) == {
        "map_reading",
        "map_test",
        "map_values",
        "map_send",
    }
    assert set(steps["map_reading"]["data"]) == set(steps["map_reading"]["data_description"])
    assert "{saved}" in steps["map_reading"]["description"]
    assert set(steps["map_values"]["menu_options"]) == {
        "map_values_previous",
        "map_values_next",
        "map_values_back",
    }
    assert "{values}" in steps["map_values"]["description"]
    assert "{pages}" in steps["map_values"]["title"]
    assert "{duration}" in steps["map_send"]["description"]
    assert "{total}" in options["progress"]["reading"]
    assert all(f"{{{key}}}" in options["abort"]["mapping_saved"] for key in ("summary", "report_url"))
    assert {"read_failed", "unknown", "describe_other"} == set(options["error"])
    selectors = translations["selector"]
    labels = selectors["mapping_label"]["options"]
    assert set(labels) == {
        "unknown", "nothing_changed", "changed", "changed_one", "found_space", "moment",
        "second_one", "second", "minute_one", "minute", "test_one", "test",
        "changed_last_one", "changed_last", "done", "done_scanned",
        *(f"short_{key}" for key in (*SUGGESTIONS, "other")),
        "reading_none", "reading_saved", "reading_one", "reading", "both",
        "firmware_known", "firmware_unknown",
        *(f"{kind}_{space}" for kind in ("space", "spaces")
          for space in ("discrete_input", "holding", "input")),
    }  # fmt: skip
    assert all(f"{{{key}}}" in labels["found_space"] for key in ("space", "answered", "nonzero", "absent"))
    assert all("{firmware}" in labels[key] for key in ("firmware_known", "firmware_unknown"))
    assert list(selectors["mapping_suggestion"]["options"]) == [*SUGGESTIONS, "other"]
    assert list(selectors["mapping_reading"]["options"]) == list(READINGS)
    issue = translations["issues"]["unknown_firmware"]
    assert all(
        f"{{{key}}}" in issue["description"] for key in ("name", "firmware", "report_url")
    )


# ================================================================================= guide


async def test_the_options_open_on_a_menu_of_the_guide_and_capture(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    menu: ConfigFlowResult = await _options(hass).async_init(config_entry.entry_id)
    assert (menu.get("type"), menu.get("menu_options")) == (
        FlowResultType.MENU,
        ["level", "map_unit", "capture", "capture_clear", "capture_remap"],
    )


async def test_a_unit_is_scanned_tested_and_commented_register_by_register_and_every_test_is_stored(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    start = await _menu(hass, config_entry, "map_unit")
    assert (start.get("type"), start.get("step_id")) == (FlowResultType.FORM, "map_start")
    assert start.get("description_placeholders") == {
        "unit": UNIT,
        "firmware": "Firmware 2.12: its registers are known.",
        "report_url": MAPPING_REPORT_URL,
    }
    assert [field["name"] for field in _schema(start)] == ["type_plate"]
    found = await _read(
        hass,
        await _options(hass).async_configure(start["flow_id"], {"type_plate": " Calefa II V "}),
    )
    assert (found.get("step_id"), found.get("menu_options")) == (
        "map_found",
        ["map_reading", "map_test", "map_send"],
    )
    assert found.get("description_placeholders") == {"unit": UNIT, "found": _found(loaded, unit)}

    unknown = unit.input_registers[23]

    def change() -> None:
        unit.input_registers[20] += 5
        unit.holding_registers[27] = 1
        del unit.input_registers[23]

    found = await _scanned(hass, config_entry)
    result = await _test(hass, found["flow_id"], "Vacation on", "setting", change)
    assert result.get("step_id") == "map_result"
    assert result.get("description_placeholders") == {
        "unit": UNIT,
        "result": "3 registers changed during the test.",
    }
    names = [field["name"] for field in _schema(result)]
    outdoor = unit.input_registers[20]
    assert names == [
        "holding register 27: 0 → 1 (Vacation)",
        f"input register 20: {outdoor - 5} → {outdoor} (Outdoor temperature)",
        f"input register 23: {unknown} → –",
    ]
    tested = await _options(hass).async_configure(
        result["flow_id"], {names[0]: "vacation", names[2]: "?"}
    )
    assert (tested.get("step_id"), tested.get("menu_options")) == (
        "map_tested",
        ["map_reading", "map_test", "map_values", "map_send"],
    )

    nothing = await _test(hass, tested["flow_id"], "Nothing")
    assert nothing.get("description_placeholders") == {
        "unit": UNIT,
        "result": LABELS["nothing_changed"],
    }
    assert _schema(nothing) == []
    after = await _options(hass).async_configure(nothing["flow_id"], {})
    send = await _go(hass, after["flow_id"], "map_send")
    assert (send.get("step_id"), _schema(send)) == ("map_send", [])
    assert send.get("description_placeholders") == {"unit": UNIT, "duration": "a moment"}
    scanning = await _options(hass).async_configure(send["flow_id"], {})
    assert scanning.get("description_placeholders") == {"total": str(sum(_ends(loaded).values()))}
    finished = await _read(hass, scanning)
    assert (finished.get("type"), finished.get("reason")) == (FlowResultType.ABORT, "mapping_saved")
    assert finished.get("description_placeholders") == {
        "summary": "Done and saved: 2 tests; 0 registers changed in the last scan.",
        "report_url": MAPPING_REPORT_URL,
    }

    first, stored = await load_mappings(hass, config_entry.entry_id)
    assert first["type_plate"] == "Calefa II V"
    assert (stored["model"], stored["firmware"]) == ("Calefa II", "2.12")
    assert stored["device"] == {
        "manufacturer": "Wavin",
        "model": "Calefa II",
        "sw_version": "2.12",
    }
    assert stored["areas"] == [
        {"space": space, "start": 0, "count": end} for space, end in _ends(loaded).items()
    ]
    assert [(each["title"], each["suggestion"]) for each in stored["steps"]] == [
        ("Vacation on", "setting"),
        ("Nothing", "other"),
    ]
    changes = stored["steps"][0]["changes"]
    assert changes[0] == {
        "space": "holding",
        "number": 27,
        "before": 0,
        "after": 1,
        "bits": [0],
        "comment": "vacation",
    }
    assert "comment" not in changes[1] and changes[2]["comment"] == "?"
    assert stored["steps"][1]["changes"] == [] and stored["final"]["changes"] == []
    assert not _wrote(unit)


async def test_the_first_scan_tells_per_table_what_answered_what_is_not_0_and_what_is_absent(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    answering_everywhere: Callable[[], None],
) -> None:
    answering_everywhere()
    found = await _scanned(hass, config_entry)
    lines = (found.get("description_placeholders") or {})["found"]
    assert lines == _found(loaded, unit)
    assert "- input registers: " in lines and " absent" in lines
    [stored] = await load_mappings(hass, config_entry.entry_id)
    for space, table in _tables(unit).items():
        missing = set(stored["baseline"]["missing"][space])
        assert missing and not missing & set(table), space


async def test_the_first_scan_is_sent_in_at_once_without_scanning_again(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    sent = len(unit.requests)
    finished = await _go(hass, found["flow_id"], "map_send")
    assert (finished.get("type"), finished.get("reason")) == (FlowResultType.ABORT, "mapping_saved")
    assert (finished.get("description_placeholders") or {})["summary"] == "Done and saved: 0 tests."
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["steps"] == [] and "final" not in stored and len(unit.requests) == sent


async def test_a_type_plate_is_not_needed_to_scan(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    start = await _menu(hass, config_entry, "map_unit")
    found = await _read(hass, await _options(hass).async_configure(start["flow_id"], {}))
    assert found.get("step_id") == "map_found"
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["type_plate"] == ""


async def test_the_scans_read_no_coil_which_the_unit_refuses(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "Nothing"))["flow_id"], {}
    )
    send = await _go(hass, found["flow_id"], "map_send")
    await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    assert all(request.function is not FunctionCode.READ_COILS for request in unit.requests)


async def test_the_serial_number_the_network_address_and_the_location_name_are_never_stored(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)

    def change() -> None:
        unit.input_registers[16] += 1
        unit.input_registers[18] += 1
        unit.holding_registers[10] += 1

    result = await _test(hass, found["flow_id"], "Identity", change=change)
    await _options(hass).async_configure(result["flow_id"], {})
    written = await _write(
        hass, (await _go(hass, result["flow_id"], "map_reading"))["flow_id"], "outdoor", "8"
    )
    send = await _go(
        hass, (await _options(hass).async_configure(written["flow_id"], {}))["flow_id"], "map_send"
    )
    await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    [stored] = await load_mappings(hass, config_entry.entry_id)
    for snapshot in (stored["baseline"], stored["readings"][0]["read"], stored["final"]["snapshot"]):
        assert all(snapshot["values"]["input"][str(n)] == REDACTED for n in (15, 16, 17, 18))
        assert all(snapshot["values"]["holding"][str(n)] == REDACTED for n in range(10, 26))
        assert snapshot["values"]["input"]["14"] == unit.input_registers[14]
    assert stored["steps"][0]["changes"] == [
        {"space": "holding", "number": 10, "before": REDACTED, "after": REDACTED, "bits": []},
        {"space": "input", "number": 16, "before": REDACTED, "after": REDACTED, "bits": []},
        {"space": "input", "number": 18, "before": REDACTED, "after": REDACTED, "bits": []},
    ]
    assert str(SERIAL_NUMBER) not in json.dumps(stored)


async def test_a_test_shows_only_what_changed_between_the_reads_just_before_and_after_the_change(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    """An hour after the first scan, the temperatures have drifted by themselves."""
    found = await _scanned(hass, config_entry)
    unit.input_registers[21] += 3
    unit.input_registers[22] += 2
    result = await _test(
        hass, found["flow_id"], "Vacation", change=lambda: unit.holding_registers.update({27: 1})
    )
    assert [field["name"] for field in _schema(result)] == [
        "holding register 27: 0 → 1 (Vacation)"
    ]
    await _options(hass).async_configure(result["flow_id"], {})
    [stored] = await load_mappings(hass, config_entry.entry_id)
    made = stored["steps"][0]
    assert made["changes"] == [
        {"space": "holding", "number": 27, "before": 0, "after": 1, "bits": [0]}
    ]
    assert made["drifted"] == 2
    assert [each["number"] for each in made["drift"]] == [21, 22]
    assert made["before_at"] <= made["at"]


async def test_closing_the_guide_between_the_reads_before_and_after_stores_no_test(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    await _go(hass, found["flow_id"], "map_test")
    change = await _read(
        hass,
        await _options(hass).async_configure(
            found["flow_id"], {"suggestion": "other", "change": "Vacation"}
        ),
    )
    assert change.get("step_id") == "map_change"
    sent = len(unit.requests)
    _options(hass).async_abort(found["flow_id"])
    await hass.async_block_till_done()
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["steps"] == [] and len(unit.requests) == sent


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.029, "a moment"),
        (1.9, "a moment"),
        (2.0, "2 seconds"),
        (6.4, "6 seconds"),
        (59.4, "59 seconds"),
        (61.0, "1 minute"),
        (150.0, "3 minutes"),
    ],
)
async def test_the_time_the_first_scan_took_is_told_in_seconds_or_minutes(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    seconds: float,
    text: str,
) -> None:
    guide = MappingGuide(hass, config_entry)
    await guide.first_read()
    setattr(guide, "_first_seconds", seconds)
    assert guide.duration_text() == text


async def test_the_last_scan_shows_its_progress_by_the_time_the_first_took(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guide_module, "PROGRESS_EVERY", 0.01)
    monkeypatch.setattr(guide_module, "ESTIMATED_FROM", 0.04)
    guide = MappingGuide(hass, config_entry)
    await guide.first_read()
    setattr(guide, "_first_seconds", 0.05)
    told: list[float] = []
    guide.on_progress = told.append
    real = loaded.client.map_areas

    async def slow(*, limit: int) -> Snapshot:
        await asyncio.sleep(0.1)
        return await real(limit=limit)

    monkeypatch.setattr(loaded.client, "map_areas", slow)
    assert await guide.full_read() == "map_finish"
    assert len(told) > 2 and told[0] < told[1] and max(told[:-1]) == 0.95 and told[-1] == 1.0
    setattr(guide, "_first_seconds", 0.03)  # quicker than a bar would say anything
    told.clear()
    await guide.full_read()
    assert told == []


async def test_the_closing_text_counts_tests_and_changes_in_the_singular_and_plural(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    tested = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "One"))["flow_id"], {}
    )
    send = await _go(hass, tested["flow_id"], "map_send")
    unit.input_registers[40] = 1
    finished = await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    assert (finished.get("description_placeholders") or {})["summary"] == (
        "Done and saved: 1 test; 1 register changed in the last scan."
    )


async def test_every_step_of_the_guide_names_the_unit_it_maps(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    found = await _scanned(hass, config_entry)
    test = await _go(hass, found["flow_id"], "map_test")
    change = await _read(
        hass,
        await _options(hass).async_configure(
            test["flow_id"], {"suggestion": "other", "change": "Vacation"}
        ),
    )
    result = await _read(hass, await _options(hass).async_configure(change["flow_id"], {}))
    tested = await _options(hass).async_configure(result["flow_id"], {})
    values = await _go(hass, tested["flow_id"], "map_values")
    tested = await _go(hass, values["flow_id"], "map_values_back")
    written = await _go(hass, tested["flow_id"], "map_reading")
    tested = await _options(hass).async_configure(written["flow_id"], {})
    send = await _go(hass, tested["flow_id"], "map_send")
    for shown in (found, test, change, result, tested, values, written, send):
        assert (shown.get("description_placeholders") or {})["unit"] == UNIT, shown.get("step_id")


async def test_a_test_is_chosen_from_the_suggestions_and_other_needs_a_description(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    found = await _scanned(hass, config_entry)
    form = await _go(hass, found["flow_id"], "map_test")
    fields = _schema(form)
    assert [field["name"] for field in fields] == ["suggestion", "change"]
    assert fields[0]["required"] is True and "default" not in fields[0]
    assert fields[0]["selector"]["select"]["options"] == [*SUGGESTIONS, "other"]
    again = await _options(hass).async_configure(
        form["flow_id"], {"suggestion": "other", "change": "  "}
    )
    assert (again.get("step_id"), again.get("errors")) == ("map_test", {"change": "describe_other"})
    assert _schema(again)[0]["description"]["suggested_value"] == "other"


@pytest.mark.parametrize(
    ("suggestion", "change", "title"),
    [
        ("tap", "", "A hot water tap"),
        ("mode", "", "The hot water mode"),
        ("mode", "eco → comfort", "eco → comfort"),
        ("other", "standby by hand", "standby by hand"),
    ],
)
async def test_a_tests_title_is_what_the_user_changes_or_else_the_kind_of_test(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    suggestion: str,
    change: str,
    title: str,
) -> None:
    found = await _scanned(hass, config_entry)
    await _go(hass, found["flow_id"], "map_test")
    made = await _read(
        hass,
        await _options(hass).async_configure(
            found["flow_id"], {"suggestion": suggestion, "change": change}
        ),
    )
    assert made.get("step_id") == "map_change"
    await _read(hass, await _options(hass).async_configure(found["flow_id"], {}))
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert (stored["steps"][0]["title"], stored["steps"][0]["suggestion"]) == (title, suggestion)


def _bump(unit: SimulatedModbusDevice, count: int) -> list[int]:
    """Add 1 to the first `count` holding registers outside the location's name; their
    numbers."""
    numbers = [n for n in sorted(unit.holding_registers) if not 10 <= n < 26]
    assert len(numbers) >= count
    for number in numbers[:count]:
        unit.holding_registers[number] += 1
    return numbers[:count]


async def test_registers_beyond_those_given_a_field_share_one_a_line_each(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    changed: list[int] = []
    result = await _test(
        hass,
        found["flow_id"],
        "Many at once",
        change=lambda: changed.extend(_bump(unit, REGISTER_FIELDS + 2)),
    )
    fields = _schema(result)
    assert len(fields) == REGISTER_FIELDS + 1 and fields[-1]["name"] == "more"
    more: str = fields[-1]["description"]["suggested_value"]
    lines = more.splitlines()
    assert len(lines) == 2 and lines[0].startswith(f"holding register {changed[REGISTER_FIELDS]}: ")
    assert lines[0].endswith(" = ")
    await _options(hass).async_configure(
        result["flow_id"], {"more": f"{lines[0]}eco mode\n{lines[1]}"}
    )
    [stored] = await load_mappings(hass, config_entry.entry_id)
    comments = [change.get("comment") for change in stored["steps"][0]["changes"]]
    assert comments == [None] * REGISTER_FIELDS + ["eco mode", None]


async def test_in_danish_the_guide_names_the_tables_in_danish_and_stores_them_by_the_protocols_names(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    hass.config.language = "da"
    found = await _scanned(hass, config_entry)
    shown = (found.get("description_placeholders") or {})["found"].splitlines()
    assert [line.split(":")[0] for line in shown] == [
        "- diskrete indgange",
        "- holding-registre",
        "- input-registre",
    ]
    changed: list[int] = []
    result = await _test(
        hass,
        found["flow_id"],
        "Mange på én gang",
        change=lambda: changed.extend(_bump(unit, REGISTER_FIELDS + 1)),
    )
    fields = _schema(result)
    assert all(field["name"].startswith("holding-register ") for field in fields[:-1])
    more: str = fields[-1]["description"]["suggested_value"]
    assert more.startswith(f"holding-register {changed[REGISTER_FIELDS]}: ")
    tested = await _options(hass).async_configure(
        result["flow_id"], {fields[0]["name"]: "tilstand", "more": more + "eco"}
    )
    [stored] = await load_mappings(hass, config_entry.entry_id)
    made = stored["steps"][0]["changes"]
    assert {change["space"] for change in made} == {"holding"}
    assert (made[0]["comment"], made[-1]["comment"]) == ("tilstand", "eco")
    values = (await _go(hass, tested["flow_id"], "map_values")).get(
        "description_placeholders"
    ) or {}
    assert values["values"].startswith("- diskret indgang ")


async def test_after_a_test_sending_in_scans_every_address_once_more_so_no_register_a_test_brought_is_missed(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    unit.input_registers.pop(40, None)
    found = await _scanned(hass, config_entry)
    result = await _test(  # 27 gone at the test, back at the end
        hass, found["flow_id"], "Vacation", change=lambda: unit.holding_registers.pop(27)
    )
    tested = await _options(hass).async_configure(result["flow_id"], {})
    send = await _go(hass, tested["flow_id"], "map_send")
    unit.holding_registers[27] = 0
    unit.input_registers[40] = 7  # brought by the test
    finished = await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    assert (finished.get("type"), finished.get("reason")) == (FlowResultType.ABORT, "mapping_saved")
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["steps"][0]["changes"] == [
        {"space": "holding", "number": 27, "before": 0, "after": None, "bits": []}
    ]
    assert stored["final"]["changes"] == [
        {"space": "holding", "number": 27, "before": None, "after": 0, "bits": []},
        {"space": "input", "number": 40, "before": None, "after": 7, "bits": []},
    ]
    assert stored["final"]["snapshot"]["values"]["input"]["40"] == 7


async def test_all_values_are_shown_page_by_page_without_reading_the_unit(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guide_module, "VALUES_PER_PAGE", 10000)
    found = await _scanned(hass, config_entry)
    tested = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "Nothing"))["flow_id"], {}
    )
    sent = len(unit.requests)
    first = await _go(hass, tested["flow_id"], "map_values")
    assert first.get("menu_options") == ["map_values_next", "map_values_back"]
    shown = first.get("description_placeholders") or {}
    ends = _ends(loaded)
    pages = sum(
        -(-sum(1 for number in table if number < ends[space]) // 10000)
        for space, table in _tables(unit).items()
    )
    assert (shown["page"], shown["pages"]) == ("1", str(pages))
    rows = shown["values"].splitlines()
    assert rows[0] == "- discrete input 0: 0 · unknown"
    assert rows[1] == f"- discrete input 1: {int(unit.discrete_inputs[1])} · System warning"
    second = await _go(hass, first["flow_id"], "map_values_next")
    assert second.get("menu_options") == [
        "map_values_previous",
        "map_values_next",
        "map_values_back",
    ]
    assert (second.get("description_placeholders") or {})["values"].startswith("- holding register ")
    previous = await _go(hass, second["flow_id"], "map_values_previous")
    assert (previous.get("description_placeholders") or {})["page"] == "1"
    back = await _go(hass, previous["flow_id"], "map_values_back")
    assert back.get("step_id") == "map_tested"
    assert len(unit.requests) == sent


async def test_the_values_shown_follow_a_scan_that_has_fewer(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guide_module, "VALUES_PER_PAGE", 5000)
    found = await _scanned(hass, config_entry)
    tested = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "Nothing"))["flow_id"], {}
    )
    shown = await _go(hass, tested["flow_id"], "map_values")
    while "map_values_next" in (shown.get("menu_options") or []):
        shown = await _go(hass, shown["flow_id"], "map_values_next")
    last = int((shown.get("description_placeholders") or {})["page"])
    await _go(hass, shown["flow_id"], "map_values_back")
    read = {
        point.read.address + offset
        for point in POINTS
        if point.read is not None and point.read.space == "input"
        for offset in range(point.registers)
    }
    surplus = len(unit.input_registers) % 5000 or 5000  # the input registers of their last page
    for number in [n for n in unit.input_registers if n not in read][:surplus]:
        del unit.input_registers[number]
    again = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "Fewer"))["flow_id"], {}
    )
    page = (await _go(hass, again["flow_id"], "map_values")).get("description_placeholders") or {}
    assert int(page["pages"]) == last - 1 and page["page"] == "1"


async def test_a_change_of_one_register_is_told_in_the_singular(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    result = await _test(
        hass, found["flow_id"], "Vacation", change=lambda: unit.holding_registers.update({27: 1})
    )
    assert result.get("description_placeholders") == {"unit": UNIT, "result": LABELS["changed_one"]}


async def test_guides_storing_at_once_lose_nothing_of_each_other(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _scanned(hass, config_entry)
    started_at = (await load_mappings(hass, config_entry.entry_id))[0]["started_at"]

    async def slow(hass: HomeAssistant, entry_id: str) -> list[dict[str, Any]]:
        """Loading as a slow disk does, so that the guides' stores overlap."""
        found = await load_mappings(hass, entry_id)
        await asyncio.sleep(0.01)
        return found

    monkeypatch.setattr("custom_components.wavin_calefa_connect.mapping.load_mappings", slow)
    guides = [Mappings(hass, config_entry.entry_id) for _ in range(5)]
    added = await asyncio.gather(
        *(
            guide.async_add_step(started_at, {"title": str(n), "changes": []})
            for n, guide in enumerate(guides)
        )
    )
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert added == [True] * 5
    assert sorted(each["title"] for each in stored["steps"]) == ["0", "1", "2", "3", "4"]


async def test_a_scan_that_goes_unanswered_returns_to_its_form_with_the_reason(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    gateway: SimulatedModbusGateway,
    clock: FakeClock,
) -> None:
    start = await _menu(hass, config_entry, "map_unit")
    gateway.link_down = True
    back = await _read(
        hass, await _options(hass).async_configure(start["flow_id"], {"type_plate": ""})
    )
    assert (back.get("step_id"), back.get("errors")) == ("map_start", {"base": "read_failed"})
    assert await load_mappings(hass, config_entry.entry_id) == []
    gateway.link_down = False
    clock.advance(60)  # past the client's wait before it asks the unit again
    found = await _read(
        hass, await _options(hass).async_configure(back["flow_id"], {"type_plate": ""})
    )
    gateway.link_down = True
    failed = await _test(hass, found["flow_id"], "Vacation")
    assert (failed.get("step_id"), failed.get("errors")) == ("map_test", {"base": "read_failed"})
    gateway.link_down = False
    clock.advance(60)
    change = await _read(
        hass,
        await _options(hass).async_configure(
            failed["flow_id"], {"suggestion": "other", "change": "Vacation"}
        ),
    )
    assert change.get("step_id") == "map_change"
    gateway.link_down = True
    after = await _read(hass, await _options(hass).async_configure(change["flow_id"], {}))
    assert (after.get("step_id"), after.get("errors")) == ("map_change", {"base": "read_failed"})
    gateway.link_down = False
    clock.advance(60)
    result = await _read(hass, await _options(hass).async_configure(after["flow_id"], {}))
    tested = await _options(hass).async_configure(result["flow_id"], {})
    send = await _go(hass, tested["flow_id"], "map_send")
    gateway.link_down = True
    again = await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    assert (again.get("step_id"), again.get("errors")) == ("map_send", {"base": "read_failed"})
    gateway.link_down = False
    clock.advance(60)


async def test_an_unexpected_error_in_a_scan_returns_to_its_form(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*, limit: int) -> Snapshot:
        raise RuntimeError("broken")

    monkeypatch.setattr(loaded.client, "map_areas", broken)
    start = await _menu(hass, config_entry, "map_unit")
    back = await _read(hass, await _options(hass).async_configure(start["flow_id"], {}))
    assert (back.get("step_id"), back.get("errors")) == ("map_start", {"base": "unknown"})


async def test_closing_the_guide_during_a_scan_stops_it_and_keeps_the_tests_made(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = await _scanned(hass, config_entry)
    tested = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "Vacation"))["flow_id"], {}
    )
    flow_id = tested["flow_id"]
    await _go(hass, flow_id, "map_test")
    scanning = asyncio.Event()
    stopped = asyncio.Event()

    async def hanging(found: Snapshot) -> Snapshot:
        scanning.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        return found

    monkeypatch.setattr(loaded.client, "read_mapped", hanging)
    progress = await _options(hass).async_configure(
        flow_id, {"suggestion": "other", "change": "Standby"}
    )
    assert progress.get("type") is FlowResultType.SHOW_PROGRESS
    await scanning.wait()
    _options(hass).async_abort(flow_id)
    await asyncio.wait_for(stopped.wait(), 1)
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert [each["title"] for each in stored["steps"]] == ["Vacation"]


async def test_a_mapping_reads_every_address_of_the_three_tables_the_unit_answers(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closed as soon as it starts, so that the scan of 196608 addresses is not made."""
    monkeypatch.setattr(guide_module, "MAPPING_LIMIT", MAPPING_LIMIT)
    started = asyncio.Event()

    async def hanging(*, limit: int) -> Snapshot:
        assert limit == 65536
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(loaded.client, "map_areas", hanging)
    start = await _menu(hass, config_entry, "map_unit")
    progress = await _options(hass).async_configure(start["flow_id"], {})
    assert progress.get("description_placeholders") == {"total": str(3 * 65536)}
    await started.wait()
    _options(hass).async_abort(start["flow_id"])
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "step_id",
    [
        "map_start",
        "map_found",
        "map_reading",
        "map_test",
        "map_change",
        "map_result",
        "map_tested",
        "map_values",
        "map_send",
    ],
)
async def test_every_step_of_a_unit_no_longer_set_up_ends_the_guide(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry, step_id: str
) -> None:
    found = await _scanned(hass, config_entry)
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    flow: Any = getattr(_options(hass), "_progress")[found["flow_id"]]
    ended: ConfigFlowResult = await getattr(flow, f"async_step_{step_id}")()
    assert (ended.get("type"), ended.get("reason")) == (FlowResultType.ABORT, "not_loaded")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_a_unit_keeps_its_latest_mappings_and_one_that_gave_way_says_so(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    oldest = await _scanned(hass, config_entry, "mapping 0")
    result = await _test(
        hass, oldest["flow_id"], "Vacation", change=lambda: unit.holding_registers.update({27: 1})
    )
    for number in range(1, MAPPINGS_KEPT + 1):
        await _scanned(hass, config_entry, f"mapping {number}")
    stored = await load_mappings(hass, config_entry.entry_id)
    assert [each["type_plate"] for each in stored] == [
        f"mapping {n}" for n in range(1, MAPPINGS_KEPT + 1)
    ]
    gone = await _options(hass).async_configure(
        result["flow_id"], {"holding register 27: 0 → 1 (Vacation)": "vacation"}
    )
    assert (gone.get("type"), gone.get("reason")) == (FlowResultType.ABORT, "mapping_gone_comments")
    other = await _scanned(hass, config_entry, "mapping 4")
    for number in range(5, 5 + MAPPINGS_KEPT):
        await _scanned(hass, config_entry, f"mapping {number}")
    gone = await _test(hass, other["flow_id"], "Vacation")
    assert (gone.get("type"), gone.get("reason")) == (FlowResultType.ABORT, "mapping_gone_test")


async def test_a_mapping_takes_no_more_tests_than_are_kept(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guide_module, "STEPS_KEPT", 2)
    monkeypatch.setattr("custom_components.wavin_calefa_connect.mapping.STEPS_KEPT", 2)
    found = await _scanned(hass, config_entry)
    first = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "one"))["flow_id"], {}
    )
    assert first.get("menu_options") == ["map_reading", "map_test", "map_values", "map_send"]
    second = await _options(hass).async_configure(
        (await _test(hass, first["flow_id"], "two"))["flow_id"], {}
    )
    assert second.get("menu_options") == ["map_reading", "map_values", "map_send"]
    started_at = (await load_mappings(hass, config_entry.entry_id))[0]["started_at"]
    mappings = Mappings(hass, config_entry.entry_id)
    assert not await mappings.async_add_step(started_at, {"title": "three"})
    assert not await mappings.async_annotate(started_at, 5, {})
    assert not await mappings.async_finish("gone", {})


async def test_a_last_scan_for_a_mapping_that_gave_way_says_so(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    found = await _scanned(hass, config_entry, "mapping 0")
    tested = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "x"))["flow_id"], {}
    )
    send = await _go(hass, tested["flow_id"], "map_send")
    for number in range(1, MAPPINGS_KEPT + 1):
        await _scanned(hass, config_entry, f"mapping {number}")
    gone = await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    assert (gone.get("type"), gone.get("reason")) == (FlowResultType.ABORT, "mapping_gone_final")


async def test_a_mapping_of_a_unit_whose_device_is_gone_says_nothing_of_the_device(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, config_entry.entry_id):
        registry.async_remove_device(device.id)
    await _scanned(hass, config_entry)
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["device"] == {"manufacturer": None, "model": None, "sw_version": None}


async def test_a_unit_not_loaded_cannot_be_mapped(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    ended = await _menu(hass, config_entry, "map_unit")
    assert (ended.get("type"), ended.get("reason")) == (FlowResultType.ABORT, "not_loaded")


async def test_nothing_is_read_for_a_mapping_unless_the_guide_scans(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    """The unit is read only at the addresses of its points, the guide's first form and the
    diagnostics included."""
    known = {
        (point.read.space, point.read.address + offset)
        for point in POINTS
        if point.read is not None
        for offset in range(point.registers)
    }
    spaces = {
        FunctionCode.READ_DISCRETE_INPUTS: "discrete_input",
        FunctionCode.READ_HOLDING_REGISTERS: "holding",
        FunctionCode.READ_INPUT_REGISTERS: "input",
    }
    unit.requests.clear()
    await loaded.client.refresh()
    await _menu(hass, config_entry, "map_unit")
    await async_get_config_entry_diagnostics(hass, config_entry)
    read = {
        (spaces[request.function], request.address + offset)
        for request in unit.requests
        for offset in range(request.count)
    }
    assert read and read <= known


async def test_the_first_scan_holds_every_address_it_reads(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    await _scanned(hass, config_entry)
    [stored] = await load_mappings(hass, config_entry.entry_id)
    baseline = stored["baseline"]
    for space in ("discrete_input", "holding", "input"):
        held = {int(n) for n in baseline["values"].get(space, {})} | set(
            baseline["missing"].get(space, [])
        )
        assert held == set(range(_ends(loaded)[space])), space


async def test_the_diagnostics_show_the_stored_mappings_and_comments_without_reading_the_unit(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    result = await _test(
        hass, found["flow_id"], "Vacation", change=lambda: unit.holding_registers.update({27: 1})
    )
    await _options(hass).async_configure(
        result["flow_id"], {"holding register 27: 0 → 1 (Vacation)": "vacation"}
    )
    sent = len(unit.requests)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert len(unit.requests) == sent
    assert diagnostics["mappings"] == await load_mappings(hass, config_entry.entry_id)
    assert diagnostics["mappings"][0]["steps"][0]["changes"][0]["comment"] == "vacation"
    text = json.dumps(diagnostics)
    assert HOST not in text and str(PORT) not in text and str(SERIAL_NUMBER) not in text


async def test_the_mappings_are_removed_with_the_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _scanned(hass, config_entry)
    assert await load_mappings(hass, config_entry.entry_id)
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert await load_mappings(hass, config_entry.entry_id) == []
    assert config_entry.entry_id not in hass.data.get(f"{DOMAIN}_mapping_locks", {})


async def test_a_unit_on_a_firmware_not_known_is_mapped_and_says_so(
    hass: HomeAssistant, config_entry: MockConfigEntry, unit: SimulatedModbusDevice
) -> None:
    unit.input_registers[13] = 13
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    start = await _menu(hass, config_entry, "map_unit")
    assert (start.get("description_placeholders") or {})["firmware"] == LABELS[
        "firmware_unknown"
    ].replace("{firmware}", "2.13")
    found = await _read(hass, await _options(hass).async_configure(start["flow_id"], {}))
    assert found.get("step_id") == "map_found"
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["firmware"] == "2.13" and stored["baseline"]["values"]["input"]
    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_a_unit_whose_firmware_is_unreadable_is_mapped_with_an_unknown_firmware(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(client: object) -> str | None:
        return None

    monkeypatch.setattr(guide_module, "firmware_version", unreadable)
    start = await _menu(hass, config_entry, "map_unit")
    assert (start.get("description_placeholders") or {})["firmware"] == LABELS[
        "firmware_known"
    ].replace("{firmware}", "unknown")


# ======================================================================= from the display


async def test_a_value_from_the_display_is_stored_as_written_with_every_register_read_as_it_was_saved(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    form = await _go(hass, found["flow_id"], "map_reading")
    assert (form.get("type"), form.get("step_id")) == (FlowResultType.FORM, "map_reading")
    fields = _schema(form)
    assert [field["name"] for field in fields] == ["what", "value"]
    assert not any(field.get("required") for field in fields) and "default" not in fields[0]
    assert fields[0]["selector"]["select"]["custom_value"] is True
    assert fields[0]["selector"]["select"]["options"] == list(READINGS)
    assert form.get("description_placeholders") == {"unit": UNIT, "saved": LABELS["reading_none"]}

    unit.input_registers[20] = 80
    unit.requests.clear()
    first = await _write(hass, form["flow_id"], "outdoor", " 8,0 ")
    assert unit.requests and not _wrote(unit)
    assert (first.get("step_id"), first.get("errors")) == ("map_reading", {})
    assert first.get("description_placeholders") == {
        "unit": UNIT,
        "saved": "Saved: **Outdoor temperature** 8,0 (1 so far).",
    }
    assert all("suggested_value" not in field.get("description", {}) for field in _schema(first))
    unit.input_registers[20] = 81
    second = await _write(hass, first["flow_id"], "I set comfort")
    assert (second.get("description_placeholders") or {})["saved"] == (
        "Saved: **I set comfort** (2 so far)."
    )
    menu = await _options(hass).async_configure(second["flow_id"], {"what": " ", "value": ""})
    assert (menu.get("step_id"), menu.get("menu_options")) == (
        "map_tested",
        ["map_reading", "map_test", "map_values", "map_send"],
    )

    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert [(each["what"], each["value"]) for each in stored["readings"]] == [
        ("outdoor", "8,0"),
        ("I set comfort", ""),
    ]
    assert [each["read"]["values"]["input"]["20"] for each in stored["readings"]] == [80, 81]
    assert set(stored["readings"][0]["read"]["values"]["input"]) == set(
        stored["baseline"]["values"]["input"]
    )
    assert all(each["at"] == each["read"]["taken_at"] for each in stored["readings"])
    assert stored["steps"] == []
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["mappings"][0]["readings"] == stored["readings"]

    sent = len(unit.requests)
    finished = await _go(hass, menu["flow_id"], "map_send")
    assert (finished.get("type"), finished.get("reason")) == (FlowResultType.ABORT, "mapping_saved")
    assert (finished.get("description_placeholders") or {})["summary"] == (
        "Done and saved: 2 values from the display."
    )
    assert len(unit.requests) == sent


async def test_nothing_written_down_returns_to_the_first_menu_without_reading(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    unit: SimulatedModbusDevice,
) -> None:
    found = await _scanned(hass, config_entry)
    form = await _go(hass, found["flow_id"], "map_reading")
    sent = len(unit.requests)
    back = await _options(hass).async_configure(form["flow_id"], {})
    assert (back.get("step_id"), back.get("menu_options")) == (
        "map_found",
        ["map_reading", "map_test", "map_send"],
    )
    assert len(unit.requests) == sent
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["readings"] == []


async def test_the_closing_text_counts_the_values_from_the_display_with_the_tests(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    found = await _scanned(hass, config_entry)
    tested = await _options(hass).async_configure(
        (await _test(hass, found["flow_id"], "One"))["flow_id"], {}
    )
    written = await _write(
        hass, (await _go(hass, tested["flow_id"], "map_reading"))["flow_id"], "room_setpoint", "21,5"
    )
    tested = await _options(hass).async_configure(written["flow_id"], {})
    send = await _go(hass, tested["flow_id"], "map_send")
    finished = await _read(hass, await _options(hass).async_configure(send["flow_id"], {}))
    assert (finished.get("description_placeholders") or {})["summary"] == (
        "Done and saved: 1 test and 1 value from the display; 0 registers changed in the last scan."
    )


async def test_a_value_whose_read_goes_unanswered_is_offered_again_with_the_reason(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    gateway: SimulatedModbusGateway,
    clock: FakeClock,
) -> None:
    found = await _scanned(hass, config_entry)
    form = await _go(hass, found["flow_id"], "map_reading")
    gateway.link_down = True
    back = await _write(hass, form["flow_id"], "T5", "45,5")
    assert (back.get("step_id"), back.get("errors")) == ("map_reading", {"base": "read_failed"})
    assert [field["description"]["suggested_value"] for field in _schema(back)] == ["T5", "45,5"]
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["readings"] == []
    gateway.link_down = False
    clock.advance(60)
    saved = await _write(hass, back["flow_id"], "T5", "45,5")
    assert (saved.get("description_placeholders") or {})["saved"] == "Saved: **T5** 45,5 (1 so far)."


async def test_a_value_from_the_display_for_a_mapping_that_gave_way_says_so(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    found = await _scanned(hass, config_entry, "mapping 0")
    form = await _go(hass, found["flow_id"], "map_reading")
    for number in range(1, MAPPINGS_KEPT + 1):
        await _scanned(hass, config_entry, f"mapping {number}")
    gone = await _write(hass, form["flow_id"], "outdoor", "8")
    assert (gone.get("type"), gone.get("reason")) == (FlowResultType.ABORT, "mapping_gone_reading")


async def test_a_mapping_takes_no_more_values_from_the_display_than_are_kept(
    hass: HomeAssistant,
    loaded: CalefaData,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(guide_module, "READINGS_KEPT", 1)
    monkeypatch.setattr("custom_components.wavin_calefa_connect.mapping.READINGS_KEPT", 1)
    found = await _scanned(hass, config_entry)
    written = await _write(
        hass, (await _go(hass, found["flow_id"], "map_reading"))["flow_id"], "outdoor", "8"
    )
    assert (written.get("step_id"), written.get("menu_options")) == (
        "map_tested",
        ["map_test", "map_values", "map_send"],
    )
    started_at = (await load_mappings(hass, config_entry.entry_id))[0]["started_at"]
    assert not await Mappings(hass, config_entry.entry_id).async_add_reading(
        started_at, {"what": "two"}
    )


async def test_in_danish_a_value_from_the_display_is_named_in_danish_and_stored_by_its_key(
    hass: HomeAssistant, loaded: CalefaData, config_entry: MockConfigEntry
) -> None:
    hass.config.language = "da"
    found = await _scanned(hass, config_entry)
    written = await _write(
        hass, (await _go(hass, found["flow_id"], "map_reading"))["flow_id"], "outdoor", "8"
    )
    assert (written.get("description_placeholders") or {})["saved"] == (
        "Gemt: **Udetemperatur** 8 (1 indtil nu)."
    )
    [stored] = await load_mappings(hass, config_entry.entry_id)
    assert stored["readings"][0]["what"] == "outdoor"


# =============================================================================== comments


CHANGES = (
    RegisterChange(RawAddress("holding", 6505), 0, 1, (0,)),
    RegisterChange(RawAddress("input", 40), 70, None, ()),
)


def test_the_other_registers_are_offered_a_line_each() -> None:
    assert comment_lines(CHANGES) == "holding 6505: 0 → 1 = \ninput 40: 70 → – = "


def test_a_space_of_another_object_keeps_its_object_in_any_language() -> None:
    assert space_text("holding:1", {"holding": "holding-register"}) == "holding-register:1"


@pytest.mark.parametrize(
    ("text", "comments"),
    [
        ("holding 6505: 0 → 1 = mode\ninput 40: 70 → – = gone", {"holding 6505": "mode", "input 40": "gone"}),
        ("holding 6505: 0 → 1 = \ninput 40: 70 → – = ", {}),
        ("input 40: 70 → – = gone", {"input 40": "gone"}),
        ("holding 6505: 0 → 1 = the\n  hot water mode", {"holding 6505": "the\nhot water mode"}),
        ("before any line\nholding 6505: 0 → 1 = \n  on its own", {"holding 6505": "on its own"}),
        ("holding 9: 0 → 1 = not changed\n  nor this", {}),
    ],
    ids=["each", "left-empty", "deleted-line", "continued", "own-line", "not-a-change"],
)
def test_the_comments_are_taken_by_the_address_on_their_line(
    text: str, comments: dict[str, str]
) -> None:
    found = parse_comments(text, CHANGES)
    assert {str(address): comment for address, comment in found.items()} == comments


@pytest.mark.parametrize(
    "names", [{"holding": "holding register"}, {"holding": "holding-register"}]
)
def test_the_comments_are_taken_where_a_space_is_named_in_more_than_one_word(
    names: dict[str, str],
) -> None:
    lines = comment_lines(CHANGES[:1], names)
    found = parse_comments(f"{lines}the hot water mode", CHANGES, names)
    assert {str(address): comment for address, comment in found.items()} == {
        "holding 6505": "the hot water mode"
    }


def test_the_mapping_form_is_the_one_the_guide_links_to() -> None:
    form_name = MAPPING_REPORT_URL.rsplit("template=", 1)[1]
    form = yaml.safe_load(
        (REPOSITORY / ".github" / "ISSUE_TEMPLATE" / form_name).read_text(encoding="utf-8")
    )
    fields = {field.get("id"): field for field in form["body"]}
    assert {"model", "firmware", "integration_version", "diagnostics"} <= set(fields)
    assert form["name"] == "Mapping"


def test_a_test_is_plain_data() -> None:
    at = FakeClock().now()
    assert step(at, "Vacation", "setting", CHANGES[:1]) == {
        "at": at.isoformat(),
        "title": "Vacation",
        "suggestion": "setting",
        "changes": [{"space": "holding", "number": 6505, "before": 0, "after": 1, "bits": [0]}],
    }


def test_a_value_from_the_display_is_plain_data() -> None:
    at = FakeClock().now()
    read = Snapshot(at, {RawAddress("input", 20): 80}, [RawAddress("holding", 3)])
    assert reading("outdoor", "8,0", read) == {
        "at": at.isoformat(),
        "what": "outdoor",
        "value": "8,0",
        "read": {
            "taken_at": at.isoformat(),
            "values": {"input": {"20": 80}},
            "missing": {"holding": [3]},
        },
    }
