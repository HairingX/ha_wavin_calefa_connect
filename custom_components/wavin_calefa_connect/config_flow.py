"""Set up a Calefa, change where it is reached, map it, and capture what it does."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import selector

from wavin_calefa_connect import (
    DEFAULT_UNIT_ID,
    CannotConnectError,
    Level,
    UnsupportedDeviceError,
    serial_number,
)

from .const import (
    CAPTURE_MAX_MB,
    CAPTURE_MAX_MB_RANGE,
    CAPTURES_PER_RULE,
    CAPTURES_PER_RULE_RANGE,
    CONF_CAPTURE,
    CONF_CAPTURE_MAX_MB,
    CONF_CAPTURES_PER_RULE,
    CONF_LEVEL,
    CONF_UNIT_ID,
    DEFAULT_LEVEL,
    DOMAIN,
    MAPPING_REPORT_URL,
)
from .data import entry_title, new_client, search_port
from .guide import (
    CONF_CHANGE,
    CONF_MORE,
    CONF_SUGGESTION,
    CONF_TYPE_PLATE,
    CONF_VALUE,
    CONF_WHAT,
    OTHER_TEST,
    READING_KINDS,
    READINGS,
    SUGGESTIONS,
    MappingGuide,
)

_LOGGER = logging.getLogger(__name__)

SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        # The unit serves Modbus TCP on a port of its own, so there is no port to suggest; left
        # empty, it is searched for.
        probatio.Optional(CONF_PORT): probatio.All(int, probatio.Range(min=1, max=65535)),
        # A Modbus TCP unit identifier is one byte.
        probatio.Required(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): probatio.All(
            int, probatio.Range(min=0, max=255)
        ),
    }
)

# HA's selector registry declares the classes registered in it without their configuration's
# type, so the class is taken by name and given that type here.
_SELECT = cast(
    type[selector.Selector[selector.SelectSelectorConfig]], getattr(selector, "SelectSelector")
)
_TEXT = cast(
    type[selector.Selector[selector.TextSelectorConfig]], getattr(selector, "TextSelector")
)
_BOOLEAN = cast(
    type[selector.Selector[selector.BooleanSelectorConfig]], getattr(selector, "BooleanSelector")
)
_NUMBER = cast(
    type[selector.Selector[selector.NumberSelectorConfig]], getattr(selector, "NumberSelector")
)
_MULTILINE = selector.TextSelectorConfig(multiline=True)


class NoSerialNumberError(Exception):
    """The unit answered without a serial number, so it cannot be told apart."""


@dataclass(frozen=True)
class Unit:
    """What the flow learns from the unit."""

    serial_number: str
    title: str


async def identify(settings: Mapping[str, Any]) -> Unit:
    """Connect to the unit once, and read its serial number and name.

    Raises:
        CannotConnectError: nothing answered at that address.
        UnsupportedDeviceError: what answered is not a Calefa.
        NoSerialNumberError: the unit gave no serial number.
    """
    client = new_client(settings[CONF_HOST], settings[CONF_PORT], settings[CONF_UNIT_ID])
    await client.connect()
    try:
        found = serial_number(client)
        title = entry_title(client)
    finally:
        await client.disconnect()
    if found is None:
        raise NoSerialNumberError
    return Unit(found, title)


class WavinCalefaConnectConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a unit by its address and port; it is recognised by its serial number."""

    VERSION = 1
    MINOR_VERSION = 1

    _port_search: asyncio.Task[int | None] | None = None
    _searched: Mapping[str, Any] = {}
    _returning_to: str = "user"

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> CalefaOptionsFlow:
        """Map the unit."""
        return CalefaOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask where the unit is, and add it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if CONF_PORT not in user_input and str(user_input[CONF_HOST]).strip():
                return await self._search(user_input, returning_to="user")
            settings = _settings(user_input)
            unit = await self._identify(settings, errors)
            if unit is not None:
                await self.async_set_unique_id(unit.serial_number)
                # The same unit at a new address: move the entry there.
                self._abort_if_unique_id_configured(updates=settings)
                return self.async_create_entry(title=unit.title, data=settings)
        return self._form("user", user_input, errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address, port or unit id of a configured unit."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            if CONF_PORT not in user_input and str(user_input[CONF_HOST]).strip():
                return await self._search(user_input, returning_to="reconfigure")
            settings = _settings(user_input)
            unit = await self._identify(settings, errors)
            if unit is not None:
                await self.async_set_unique_id(unit.serial_number)
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(entry, data_updates=settings)
        return self._form(
            "reconfigure", user_input if user_input is not None else entry.data, errors
        )

    async def async_step_find_port(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the search for the port in progress; when it ends, show what it found."""
        search = self._port_search
        if search is None:
            return self.async_abort(reason="unknown")
        if not search.done():
            return self.async_show_progress(
                step_id="find_port",
                progress_action="finding_port",
                progress_task=search,
                description_placeholders={CONF_HOST: str(self._searched[CONF_HOST])},
            )
        return self.async_show_progress_done(next_step_id="port_searched")

    async def async_step_port_searched(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The form the search started from, with the port it found filled in."""
        search = self._port_search
        self._port_search = None
        errors: dict[str, str] = {}
        settings = dict(self._searched)
        port: int | None = None
        try:
            port = search.result() if search is not None else None
        except Exception:
            _LOGGER.exception("Unexpected error while searching for the unit's port")
            errors["base"] = "unknown"
        else:
            if port is None:
                errors["base"] = "port_not_found"
            else:
                settings[CONF_PORT] = port
        return self._form(self._returning_to, settings, errors)

    async def _search(self, user_input: Mapping[str, Any], *, returning_to: str) -> ConfigFlowResult:
        """Start searching for the port of the unit at the host in `user_input`."""
        self._searched = {
            CONF_HOST: str(user_input[CONF_HOST]).strip(),
            CONF_UNIT_ID: int(user_input[CONF_UNIT_ID]),
        }
        self._returning_to = returning_to
        self._port_search = self.hass.async_create_task(
            search_port(self._searched[CONF_HOST], self._searched[CONF_UNIT_ID]),
            eager_start=False,
        )
        return await self.async_step_find_port()

    def _form(
        self, step_id: str, values: Mapping[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(SCHEMA, values),
            errors=errors,
        )

    async def _identify(
        self, settings: Mapping[str, Any], errors: dict[str, str]
    ) -> Unit | None:
        """The unit at `settings`, or None with the reason put in `errors`."""
        if not settings[CONF_HOST]:
            errors[CONF_HOST] = "invalid_host"
            return None
        try:
            return await identify(settings)
        except CannotConnectError:
            errors["base"] = "cannot_connect"
        except UnsupportedDeviceError:
            errors["base"] = "unsupported_device"
        except NoSerialNumberError:
            errors["base"] = "no_serial_number"
        except Exception:
            _LOGGER.exception("Unexpected error while connecting to the unit")
            errors["base"] = "unknown"
        return None


CAPTURE_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_CAPTURE): _BOOLEAN(selector.BooleanSelectorConfig()),
        probatio.Required(CONF_CAPTURES_PER_RULE): _NUMBER(
            selector.NumberSelectorConfig(
                min=CAPTURES_PER_RULE_RANGE[0],
                max=CAPTURES_PER_RULE_RANGE[1],
                step=1,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        probatio.Required(CONF_CAPTURE_MAX_MB): _NUMBER(
            selector.NumberSelectorConfig(
                min=CAPTURE_MAX_MB_RANGE[0],
                max=CAPTURE_MAX_MB_RANGE[1],
                step=1,
                unit_of_measurement="MB",
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
    }
)


class CalefaOptionsFlow(OptionsFlowWithReload):
    """The level of the values shown, capture, and the guide that maps the unit; a change of the
    options reloads the entry, which reads the unit and starts capture as they say.

    Mapping scans every address of the unit once, then, after each test the user makes on the
    unit and each value the user writes down from its display, only those that answered, and
    stores what changed with the user's comments, and each value with its read.
    """

    _started: MappingGuide | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The level, the guide and capture."""
        return self.async_show_menu(
            step_id="init",
            menu_options=["level", "map_unit", "capture", "capture_clear", "capture_remap"],
        )

    async def async_step_level(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how certain a value must be to get an entity."""
        if user_input is not None:
            return self.async_create_entry(
                data={**self.config_entry.options, CONF_LEVEL: user_input[CONF_LEVEL]}
            )
        levels = _SELECT(
            selector.SelectSelectorConfig(
                options=[str(level) for level in Level],
                translation_key=CONF_LEVEL,
                mode=selector.SelectSelectorMode.LIST,
            )
        )
        current = self.config_entry.options.get(CONF_LEVEL, str(DEFAULT_LEVEL))
        return self.async_show_form(
            step_id="level",
            data_schema=probatio.Schema({probatio.Required(CONF_LEVEL, default=current): levels}),
        )

    async def async_step_capture(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Turn capture on or off, and say how much it keeps."""
        if user_input is not None:
            options = {
                **self.config_entry.options,
                CONF_CAPTURE: bool(user_input[CONF_CAPTURE]),
                CONF_CAPTURES_PER_RULE: int(user_input[CONF_CAPTURES_PER_RULE]),
                CONF_CAPTURE_MAX_MB: int(user_input[CONF_CAPTURE_MAX_MB]),
            }
            return self.async_create_entry(data=options)
        current = self.config_entry.options
        return self.async_show_form(
            step_id="capture",
            data_schema=self.add_suggested_values_to_schema(
                CAPTURE_SCHEMA,
                {
                    CONF_CAPTURE: current.get(CONF_CAPTURE, False),
                    CONF_CAPTURES_PER_RULE: current.get(CONF_CAPTURES_PER_RULE, CAPTURES_PER_RULE),
                    CONF_CAPTURE_MAX_MB: current.get(CONF_CAPTURE_MAX_MB, CAPTURE_MAX_MB),
                },
            ),
        )

    async def async_step_capture_clear(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Forget everything captured, once the user confirms it."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        if user_input is None:
            return self.async_show_form(step_id="capture_clear", data_schema=probatio.Schema({}))
        self.config_entry.runtime_data.client.capture.clear()
        return self.async_abort(reason="capture_cleared")

    async def async_step_capture_remap(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Map the unit again for capture, once the user confirms it."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        if user_input is None:
            return self.async_show_form(step_id="capture_remap", data_schema=probatio.Schema({}))
        self.config_entry.runtime_data.client.capture.remap()
        return self.async_abort(reason="capture_remapped")

    async def async_step_map_unit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Start mapping the unit."""
        return await self.async_step_map_start()

    async def async_step_map_start(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the firmware the unit reports, ask what its type plate says, then scan every
        address of it."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        if user_input is not None:
            guide.type_plate = str(user_input.get(CONF_TYPE_PLATE, "")).strip()
            return await self._read(guide.first_read, on_failure="map_start")
        schema = probatio.Schema({probatio.Optional(CONF_TYPE_PLATE): str})
        await guide.load_labels()
        return self.async_show_form(
            step_id="map_start",
            data_schema=self.add_suggested_values_to_schema(
                schema, {CONF_TYPE_PLATE: guide.type_plate}
            ),
            description_placeholders=self._unit(
                firmware=guide.firmware_text(), report_url=MAPPING_REPORT_URL
            ),
            errors=guide.take_errors(),
        )

    async def async_step_map_read(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the scan in progress; when it ends, go on, or back with its error."""
        guide = self._require_guide()
        task, started = guide.reading()
        # Progress is shown at least once: a scan that fails at once ends as it starts.
        if started or not task.done():
            return self.async_show_progress(
                step_id="map_read",
                progress_action="reading",
                progress_task=task,
                description_placeholders={"total": str(guide.read_total())},
            )
        return self.async_show_progress_done(next_step_id=await guide.finished(task))

    async def async_step_map_found(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """What the first scan found; write down what the display shows, test functions, or
        send it in now."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        return self.async_show_menu(
            step_id="map_found",
            menu_options=["map_reading", "map_test", "map_send"],
            description_placeholders=self._unit(found=self._require_guide().found_text()),
        )

    async def async_step_map_reading(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """One value the display shows, and what it is; saving it reads the unit at once. Both
        left empty end the writing down."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        if user_input is not None:
            guide.what = str(user_input.get(CONF_WHAT) or "").strip()
            guide.value = str(user_input.get(CONF_VALUE) or "").strip()
            if guide.what or guide.value:
                return await self._read(guide.reading_read, on_failure="map_reading")
            if guide.saved_any:
                return await self.async_step_map_tested()
            return await self.async_step_map_found()
        if not guide.room_for_readings:
            return await self.async_step_map_tested()
        kinds = _SELECT(
            selector.SelectSelectorConfig(
                options=list(READINGS),
                translation_key=READING_KINDS,
                mode=selector.SelectSelectorMode.DROPDOWN,
                custom_value=True,
            )
        )
        schema = probatio.Schema(
            {probatio.Optional(CONF_WHAT): kinds, probatio.Optional(CONF_VALUE): str}
        )
        # A value whose read failed is offered again, so that it need not be written anew.
        suggested = {
            key: text for key, text in ((CONF_WHAT, guide.what), (CONF_VALUE, guide.value)) if text
        }
        return self.async_show_form(
            step_id="map_reading",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            description_placeholders=self._unit(saved=guide.saved_text()),
            errors=guide.take_errors(),
        )

    async def async_step_map_test(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to test, and say what changes if wanted; the unit is then read as it is,
        before the change."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        errors = guide.take_errors()
        if user_input is not None:
            guide.suggestion = str(user_input[CONF_SUGGESTION])
            guide.change = str(user_input.get(CONF_CHANGE, "")).strip()
            if guide.change or guide.suggestion != OTHER_TEST:
                return await self._read(guide.before_read, on_failure="map_test")
            errors = {CONF_CHANGE: "describe_other"}
        suggestions = _SELECT(
            selector.SelectSelectorConfig(
                options=[*SUGGESTIONS, OTHER_TEST],
                translation_key="mapping_suggestion",
                mode=selector.SelectSelectorMode.LIST,
            )
        )
        schema = probatio.Schema(
            {
                probatio.Required(CONF_SUGGESTION): suggestions,
                probatio.Optional(CONF_CHANGE): str,
            }
        )
        suggested = {CONF_CHANGE: guide.change}
        if guide.suggestion is not None:
            suggested[CONF_SUGGESTION] = guide.suggestion
        return self.async_show_form(
            step_id="map_test",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            description_placeholders=self._unit(),
            errors=errors,
        )

    async def async_step_map_change(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The unit was read before the change: the user makes it now, then the unit is read
        again."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        if user_input is not None:
            return await self._read(guide.step_read, on_failure="map_change")
        return self.async_show_form(
            step_id="map_change",
            data_schema=probatio.Schema({}),
            description_placeholders=self._unit(),
            errors=guide.take_errors(),
        )

    async def async_step_map_result(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """What the test changed, a field for the user's comment on each register."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        if user_input is not None:
            if not await guide.write_comments(user_input):
                return self.async_abort(reason="mapping_gone_comments")
            return await self.async_step_map_tested()
        # A field's name is its label where no translation names it: the register and its change.
        fields: dict[Any, Any] = {probatio.Optional(name): str for name in guide.register_fields()}
        suggested: dict[str, str] = {}
        if guide.more_changes:
            fields[probatio.Optional(CONF_MORE)] = _TEXT(_MULTILINE)
            suggested[CONF_MORE] = guide.more_lines()
        return self.async_show_form(
            step_id="map_result",
            data_schema=self.add_suggested_values_to_schema(probatio.Schema(fields), suggested),
            description_placeholders=self._unit(result=guide.result_text()),
        )

    async def async_step_map_tested(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Write down what the display shows, the next test, the values, or send it in."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        options = [
            *(["map_reading"] if guide.room_for_readings else []),
            *(["map_test"] if guide.room_for_steps else []),
            "map_values",
            "map_send",
        ]
        return self.async_show_menu(
            step_id="map_tested", menu_options=options, description_placeholders=self._unit()
        )

    async def async_step_map_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A page of the values the scans found; nothing is read for it."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        placeholders = guide.page_placeholders()
        pages = len(guide.pages())
        options = [
            *(["map_values_previous"] if guide.page > 0 else []),
            *(["map_values_next"] if guide.page + 1 < pages else []),
            "map_values_back",
        ]
        return self.async_show_menu(
            step_id="map_values",
            menu_options=options,
            description_placeholders=self._unit(**placeholders),
        )

    async def async_step_map_values_next(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The next page of values."""
        self._require_guide().page += 1
        return await self.async_step_map_values()

    async def async_step_map_values_previous(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The page of values before."""
        self._require_guide().page -= 1
        return await self.async_step_map_values()

    async def async_step_map_values_back(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Back to the next test or sending it in."""
        return await self.async_step_map_tested()

    async def async_step_map_send(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Finish; after a test, once every address has been scanned once more, so that a
        register a test brought is not missed."""
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        guide = self._require_guide()
        if not guide.tested:
            return await self.async_step_map_finish()
        if user_input is not None:
            guide.on_progress = self.async_update_progress
            return await self._read(guide.full_read, on_failure="map_send")
        return self.async_show_form(
            step_id="map_send",
            data_schema=probatio.Schema({}),
            description_placeholders=self._unit(duration=guide.duration_text()),
            errors=guide.take_errors(),
        )

    async def async_step_map_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The mapping is stored: how many tests it holds, and what the last scan changed."""
        guide = self._require_guide()
        return self.async_abort(
            reason="mapping_saved",
            description_placeholders={
                "summary": guide.summary_text(scanned=guide.tested),
                "report_url": MAPPING_REPORT_URL,
            },
        )

    async def async_step_map_gone_test(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The mapping gave way to newer ones of the unit, and took not the last test."""
        return self.async_abort(reason="mapping_gone_test")

    async def async_step_map_gone_reading(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The mapping gave way to newer ones of the unit, and took not the last value from the
        display."""
        return self.async_abort(reason="mapping_gone_reading")

    async def async_step_map_gone_final(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The mapping gave way to newer ones of the unit, and took not the last scan."""
        return self.async_abort(reason="mapping_gone_final")

    async def _read(
        self, read: Callable[[], Awaitable[str]], *, on_failure: str
    ) -> ConfigFlowResult:
        """Start `read`, which gives the step to go on with, and show its progress."""
        self._require_guide().prepare(read, on_failure=on_failure)
        return await self.async_step_map_read()

    def _unit(self, **placeholders: str) -> dict[str, str]:
        """`placeholders`, with the unit the guide maps by its manufacturer and model."""
        return {"unit": entry_title(self.config_entry.runtime_data.client), **placeholders}

    def _loaded(self) -> bool:
        """Whether the unit's entry is set up, which every read needs."""
        return self.config_entry.state is ConfigEntryState.LOADED

    def _require_guide(self) -> MappingGuide:
        """The guide of this flow, made the first time it is needed."""
        if self._started is None:
            self._started = MappingGuide(self.hass, self.config_entry)
        return self._started


def _settings(user_input: Mapping[str, Any]) -> dict[str, Any]:
    return {
        CONF_HOST: str(user_input[CONF_HOST]).strip(),
        # Without a host nothing is reached, so a missing port is never used.
        CONF_PORT: int(user_input.get(CONF_PORT, 0)),
        CONF_UNIT_ID: int(user_input[CONF_UNIT_ID]),
    }
