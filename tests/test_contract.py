"""The integration against what it is built on: every library point and unit, the
translations, the manifest and the Home Assistant it is tested with."""

from __future__ import annotations

import ast
import hashlib
import importlib
import importlib.metadata
import json
import re
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import homeassistant
import pytest
import yaml
from homeassistant.const import __version__ as HA_VERSION
from packaging.version import Version
from wavin_calefa_connect import POINTS, UNITS, PointKey

from custom_components.wavin_calefa_connect import DESCRIBED
from custom_components.wavin_calefa_connect import PLATFORMS as SET_UP
from custom_components.wavin_calefa_connect.binary_sensor import BINARY_SENSORS
from custom_components.wavin_calefa_connect.entity import CalefaEntityDescription
from custom_components.wavin_calefa_connect.number import NUMBERS
from custom_components.wavin_calefa_connect.select import SELECTS
from custom_components.wavin_calefa_connect.sensor import SENSORS
from custom_components.wavin_calefa_connect.switch import SWITCHES
from custom_components.wavin_calefa_connect.units import HA_UNITS

INTEGRATION = Path(__file__).parents[1] / "custom_components" / "wavin_calefa_connect"
REPOSITORY = INTEGRATION.parents[1]

PLATFORMS: dict[str, tuple[CalefaEntityDescription, ...]] = {
    "binary_sensor": BINARY_SENSORS,
    "number": NUMBERS,
    "select": SELECTS,
    "sensor": SENSORS,
    "switch": SWITCHES,
}

NOT_AN_ENTITY: dict[str, str] = {
    "datapoint_major": "the address space version, which decides what is read",
    "datapoint_minor": "the address space version, which decides what is read",
    "device_type": "the unit device's model",
    "hardware_major": "the unit device's hardware version",
    "software_major": "the unit device's firmware version",
    "software_minor": "the unit device's firmware version",
    "serial_number_prefix": "part of the unit device's serial number",
    "serial_number": "the unit device's serial number and the entry's unique id",
}


def _described() -> set[str]:
    return {
        str(description.point)
        for descriptions in PLATFORMS.values()
        for description in descriptions
    }


def test_every_library_point_is_an_entity_or_has_a_reason_not_to_be() -> None:
    library = {str(key) for key in PointKey.all()}
    described = _described()
    excluded = set(NOT_AN_ENTITY)
    assert library - described - excluded == set(), "points no entity handles"
    assert (described | excluded) - library == set(), "points the library does not have"
    assert described & excluded == set()


SHOWN_TWICE: dict[str, str] = {
    "active_fault_code": "shown as its number and, translated, as what it means",
}


def test_no_point_has_two_entities() -> None:
    points = [
        str(description.point)
        for descriptions in PLATFORMS.values()
        for description in descriptions
    ]
    twice = {point for point in points if points.count(point) > 1}
    assert twice == set(SHOWN_TWICE)
    assert all(points.count(point) == 2 for point in twice)


SETTINGS = ("number", "select", "switch")
"""The platforms whose entities write their point."""


def test_every_point_the_library_writes_is_a_setting_and_every_setting_is_written() -> None:
    writable = {str(point.key) for point in POINTS if point.writable}
    settings = {str(description.point) for platform in SETTINGS for description in PLATFORMS[platform]}
    assert settings == writable


def test_every_platform_is_set_up_and_tells_what_it_makes_an_entity_of() -> None:
    """Setup keeps the registered entities its platforms describe, and removes the rest."""
    assert [str(platform) for platform in SET_UP] == [str(platform) for platform in DESCRIBED]
    assert sorted(str(platform) for platform in SET_UP) == sorted(PLATFORMS)
    for platform, described in DESCRIBED.items():
        module = importlib.import_module(f"custom_components.wavin_calefa_connect.{platform}")
        assert described is getattr(module, "described"), platform


def test_every_entity_has_its_own_key() -> None:
    keys = [
        description.key
        for descriptions in PLATFORMS.values()
        for description in descriptions
    ]
    assert len(keys) == len(set(keys))


def test_every_unit_of_the_library_has_its_home_assistant_unit() -> None:
    assert UNITS <= set(HA_UNITS)


def _translations(language: str) -> dict[str, Any]:
    path = INTEGRATION / "translations" / f"{language}.json"
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def _paths(tree: Mapping[str, Any], prefix: str = "") -> Iterator[str]:
    """Every leaf of a JSON tree, as its dotted path."""
    for key, value in tree.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _paths(cast(dict[str, Any], value), path)
        else:
            yield path


def _leaves(tree: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    for key, value in tree.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _leaves(cast(dict[str, Any], value), path)
        else:
            yield path, str(value)


def test_danish_translates_exactly_what_english_does() -> None:
    assert set(_paths(_translations("da"))) == set(_paths(_translations("en")))


@pytest.mark.parametrize("language", ["en", "da"])
def test_a_translation_file_is_written_as_json_formats_it(language: str) -> None:
    text = (INTEGRATION / "translations" / f"{language}.json").read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n"


def test_danish_uses_the_placeholders_english_does() -> None:
    english = dict(_leaves(_translations("en")))
    for path, text in _leaves(_translations("da")):
        found = set(re.findall(r"\{(\w+)\}", text))
        assert found == set(re.findall(r"\{(\w+)\}", english[path])), path


@pytest.mark.parametrize("platform", list(PLATFORMS))
def test_every_entity_and_state_has_a_name(platform: str) -> None:
    names = _translations("en")["entity"][platform]
    for description in PLATFORMS[platform]:
        key = description.translation_key
        assert key is not None and key in names, key
        options: list[str] | None = getattr(description, "options", None)
        if options is not None:
            assert set(names[key]["state"]) == set(options), key


SENSOR_FAILURES = {
    "dhw_temp": "dhw_sensor_failure",
    "dhw_cold_water_temp": "dhw_cold_water_sensor_failure",
    "dhw_source_inlet_temp": "dhw_source_inlet_sensor_failure",
    "dhw_source_return_temp": "dhw_source_return_sensor_failure",
    "heating_supply_temp": "heating_inlet_sensor_failure",
    "heating_exchanger_primary_return_temp": "heating_exchanger_primary_return_sensor_failure",
    "outdoor_temp": "outdoor_sensor_failure",
}


@pytest.mark.parametrize("language", ["en", "da"])
def test_a_temperature_and_its_sensor_failure_name_the_same_sensor(language: str) -> None:
    names = _translations(language)["entity"]
    word = {"en": ("temperature", "sensor failure"), "da": ("temperatur", "føler")}[language]
    for temperature, failure in SENSOR_FAILURES.items():
        measured = names["sensor"][temperature]["name"].lower()
        failed = names["binary_sensor"][failure]["name"].lower()
        sensor = measured.removesuffix(word[0]).removesuffix("s").strip()
        assert sensor in failed.replace(word[1], "").replace("fejl på ", ""), (measured, failed)


@pytest.mark.parametrize("language", ["en", "da"])
def test_both_valves_are_named_alike(language: str) -> None:
    names = _translations(language)["entity"]["sensor"]
    hot_water = names["dhw_valve_position"]["name"].split()[-1]
    assert names["heating_valve_position"]["name"].split()[-1] == hot_water


def test_every_named_entity_exists() -> None:
    names = _translations("en")["entity"]
    for platform, entities in names.items():
        keys = {description.translation_key for description in PLATFORMS[platform]}
        assert set(entities) <= keys, platform


def test_every_icon_belongs_to_a_translated_entity() -> None:
    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))
    names = _translations("en")["entity"]
    for platform, entities in icons["entity"].items():
        for key, icon in entities.items():
            assert key in names[platform], f"{platform}.{key}"
            for state in icon.get("state", {}):
                if platform == "sensor":
                    assert state in names[platform][key]["state"], f"{key}.{state}"


def _raised_translation_keys() -> set[str]:
    """The translation keys of every error the integration raises."""
    found: set[str] = set()
    for path in INTEGRATION.rglob("*.py"):
        for raised in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(raised, ast.Raise) or not isinstance(raised.exc, ast.Call):
                continue
            for keyword in raised.exc.keywords:
                if keyword.arg == "translation_key" and isinstance(keyword.value, ast.Constant):
                    found.add(str(keyword.value.value))
    return found


def test_every_error_raised_has_a_message() -> None:
    raised = _raised_translation_keys()
    assert raised
    assert raised - set(_translations("en")["exceptions"]) == set()


def _manifest() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (INTEGRATION / "manifest.json").read_text(encoding="utf-8")
    )
    return loaded


def _released(version: str, direct_url: str | None) -> bool:
    """Whether a library installed at `version` can be a release: one built from a branch carries
    a local part, such as `+g1c7097c`, which PyPI refuses, or, from a source download of a
    repository with no tag yet, was installed from its URL, which pip records in `direct_url`."""
    return Version(version).local is None and direct_url is None


def _installed(library: str) -> tuple[str, str | None]:
    distribution = importlib.metadata.distribution(library)
    return distribution.version, distribution.read_text("direct_url.json")


def test_a_library_built_from_a_branch_is_not_a_release() -> None:
    assert _released("0.4.2", None)
    assert not _released("0.4.3.dev3+g1c7097c", None)
    branch = '{"url": "https://github.com/HairingX/wavin_calefa_connect/archive/1c7097c.tar.gz"}'
    assert not _released("0.0", branch)


PINNED = ("wavin_calefa_connect", "modbus_event_connect")
"""The libraries the manifest pins: Home Assistant installs a requirement only while the version
installed does not meet it, so modbus_event_connect is pinned too, as another integration's older
copy may be installed."""


def test_the_manifest_pins_nothing_but_the_libraries() -> None:
    assert [line.split("==")[0] for line in _manifest()["requirements"]] == list(PINNED)


@pytest.mark.parametrize("library", PINNED)
def test_the_manifest_pins_the_library_version_the_tests_run(library: str) -> None:
    installed, direct_url = _installed(library)
    if not _released(installed, direct_url):
        pytest.skip(f"{library} {installed} is built from a branch, so no release pins it yet")
    assert f"{library}=={installed}" in _manifest()["requirements"]


def test_the_test_requirements_pin_what_the_manifest_requires() -> None:
    lines = (REPOSITORY / "requirements-test.txt").read_text(encoding="utf-8").splitlines()
    assert set(_manifest()["requirements"]) <= set(lines)


def _libraries() -> list[str]:
    settings = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))
    libraries: list[str] = settings["tool"]["hairingx-workflows"]["libraries"]
    return libraries


def test_the_libraries_developed_alongside_are_listed_in_the_order_they_are_installed() -> None:
    """Each library requires the one before it, so a development branch is tested with all."""
    libraries = _libraries()
    assert libraries == ["event_connect", "modbus_event_connect", "wavin_calefa_connect"]
    for needed, library in zip(libraries, libraries[1:]):
        requires = importlib.metadata.requires(library) or []
        assert any(line.startswith(needed) for line in requires), (library, needed)


def test_the_conventions_name_the_libraries_developed_alongside() -> None:
    conventions = (REPOSITORY / "CLAUDE.md").read_text(encoding="utf-8")
    found = re.search(
        r"libraries developed alongside it are (.+?), in that order", conventions, re.S
    )
    assert found is not None
    assert re.findall(r"`(\w+)`", found.group(1)) == _libraries()


def test_the_tests_run_the_pymodbus_home_assistant_installs() -> None:
    """Home Assistant installs requirements under its package constraints, pymodbus among them."""
    constraints = Path(homeassistant.__file__).parent / "package_constraints.txt"
    pins = [
        line
        for line in constraints.read_text(encoding="utf-8").splitlines()
        if line.startswith("pymodbus==")
    ]
    assert pins == [f"pymodbus=={importlib.metadata.version('pymodbus')}"]


def test_hacs_requires_no_newer_home_assistant_than_the_tests_run() -> None:
    hacs = json.loads((REPOSITORY / "hacs.json").read_text(encoding="utf-8"))
    assert Version(hacs["homeassistant"]) <= Version(HA_VERSION)


def test_the_readme_requires_the_home_assistant_hacs_does() -> None:
    hacs = json.loads((REPOSITORY / "hacs.json").read_text(encoding="utf-8"))
    readme = (REPOSITORY / "README.md").read_text(encoding="utf-8")
    assert re.findall(r"Home Assistant (\S+) or newer", readme) == [hacs["homeassistant"]]


def test_the_library_is_imported_from_its_package_not_from_the_integration() -> None:
    import wavin_calefa_connect

    assert INTEGRATION not in Path(wavin_calefa_connect.__file__).parents


WAVIN_LOGO = {
    "icon.png": "6382ed76947fb678a79e061a179795a50613967eeaf48f2611e5a23af052c062",
    "logo.png": "26f33a90bddf08f45f03cf2ea48c18b9fefd3f3a28da7e2a020b853cfc07cf2a",
}
"""Wavin's own logo, as wavin.com shows it: a brand icon shows the brand or the product, and is
never one made for the integration."""


@pytest.mark.parametrize(("name", "digest"), WAVIN_LOGO.items())
def test_the_brand_images_are_wavins_logo(name: str, digest: str) -> None:
    found = hashlib.sha256((INTEGRATION / "brand" / name).read_bytes()).hexdigest()
    assert found == digest


QUALITY_SCALE_RULES = frozenset({
    # Bronze
    "action-setup", "appropriate-polling", "brands", "common-modules",
    "config-flow-test-coverage", "config-flow", "dependency-transparency", "docs-actions",
    "docs-conditions", "docs-high-level-description", "docs-installation-instructions",
    "docs-removal-instructions", "docs-triggers", "entity-event-setup", "entity-unique-id",
    "has-entity-name", "runtime-data", "test-before-configure", "test-before-setup",
    "unique-config-entry",
    # Silver
    "action-exceptions", "config-entry-unloading", "docs-configuration-parameters",
    "docs-installation-parameters", "entity-unavailable", "integration-owner",
    "log-when-unavailable", "parallel-updates", "reauthentication-flow", "test-coverage",
    # Gold
    "devices", "diagnostics", "discovery-update-info", "discovery", "docs-data-update",
    "docs-examples", "docs-known-limitations", "docs-supported-devices",
    "docs-supported-functions", "docs-troubleshooting", "docs-use-cases", "dynamic-devices",
    "entity-category", "entity-device-class", "entity-disabled-by-default",
    "entity-translations", "exception-translations", "icon-translations",
    "reconfiguration-flow", "repair-issues", "stale-devices",
    # Platinum
    "async-dependency", "inject-websession", "strict-typing",
})
"""The rules of Home Assistant's Integration Quality Scale, as its developer documentation lists
them. hassfest does not check this file for a custom integration, so this test does."""


def test_the_quality_scale_states_every_rule_and_explains_every_exemption() -> None:
    text = (INTEGRATION / "quality_scale.yaml").read_text(encoding="utf-8")
    rules = cast(dict[str, Any], yaml.safe_load(text)["rules"])
    assert set(rules) == QUALITY_SCALE_RULES
    for rule, state in rules.items():
        if state == "done":
            continue
        assert isinstance(state, dict), rule
        entry = cast(dict[str, Any], state)
        assert entry["status"] in ("done", "exempt", "todo"), rule
        if entry["status"] != "done":
            assert entry.get("comment"), f"{rule} is {entry['status']} without a reason"


def _python_files() -> list[Path]:
    return [*INTEGRATION.rglob("*.py"), *Path(__file__).parent.rglob("*.py")]


def test_nothing_imports_modbus_event_connect_itself() -> None:
    """wavin_calefa_connect gives the integration and its tests everything they use."""
    found: list[str] = []
    for path in _python_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules = (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else []
            )
            found += [f"{path.name}: {m}" for m in modules if m.startswith("modbus_event_connect")]
    assert found == []


def _deprecated_names(path: Path) -> list[str]:
    """The names Home Assistant marks deprecated that a module imports or reads from one of its
    modules."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: dict[str, ModuleType] = {}
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("homeassistant"):
            source = importlib.import_module(node.module or "")
            for alias in node.names:
                if hasattr(source, f"_DEPRECATED_{alias.name}"):
                    found.append(f"{path.name}: {node.module}.{alias.name}")
                if isinstance(member := getattr(source, alias.name, None), ModuleType):
                    modules[alias.asname or alias.name] = member
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("homeassistant") and alias.asname:
                    modules[alias.asname] = importlib.import_module(alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module = modules.get(node.value.id)
            if module is not None and hasattr(module, f"_DEPRECATED_{node.attr}"):
                found.append(f"{path.name}: {module.__name__}.{node.attr}")
    return found


def test_nothing_uses_a_name_home_assistant_has_deprecated() -> None:
    """Home Assistant reports a deprecated name once, when it is first imported: often before a
    test runs."""
    found = [name for path in _python_files() for name in _deprecated_names(path)]
    assert found == []
