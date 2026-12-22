"""Constants for the Wavin Calefa Connect integration."""

from typing import Final

from wavin_calefa_connect import Level

DOMAIN: Final = "wavin_calefa_connect"

CONF_UNIT_ID: Final = "unit_id"
"""The Modbus unit id of the unit, kept in the config entry next to host and port."""

CONF_LEVEL: Final = "level"
"""The option of which of the unit's values get an entity: a `Level`, stored by its text."""

DEFAULT_LEVEL: Final = Level.DOCUMENTED
"""The level of an entry whose user has not chosen one."""

ATTR_CERTAINTY: Final = "certainty"
"""The state attribute saying how certain the value an entity shows is."""

MAPPINGS_KEPT: Final = 3
"""How many of a unit's latest mappings are stored; the oldest gives way first."""

STEPS_KEPT: Final = 30
"""How many tests one mapping stores."""

UNKNOWN_ALARMS_KEPT: Final = 20
"""How many of a unit's latest unknown faults, each with what came and went with it, are stored."""

READINGS_KEPT: Final = 100
"""How many values written down from the display one mapping stores, each with the read taken
as it was saved."""

REGISTER_FIELDS: Final = 20
"""How many of a test's changed registers get a field of their own for the user's comment; the
rest share one field, a line each."""

VALUES_PER_PAGE: Final = 50
"""How many of a space's registers a page of the values shows."""

PROGRESS_EVERY: Final = 0.5
"""Seconds between two updates of the progress of a mapping's last scan of every address."""

ESTIMATED_FROM: Final = 2.0
"""Seconds the first scan of a mapping took from which the guide tells it in seconds or minutes
and shows the last scan's progress."""

MAPPING_REPORT_URL: Final = (
    "https://github.com/HairingX/ha_wavin_calefa_connect/issues/new?template=mapping.yml"
)
"""Where a user sends the mappings of their unit."""

UNKNOWN_FIRMWARE_ISSUE: Final = "unknown_firmware"
"""The Repairs issue asking the owner of a unit on a firmware whose registers are not known to
map it."""

CONF_CAPTURE: Final = "capture"
"""The option that turns capture on: what the unit's registers did when one of its capture rules
held. A debugging aid, off by default."""

CONF_CAPTURES_PER_RULE: Final = "captures_per_rule"
"""The option of how many captures of each rule are kept."""

CONF_CAPTURE_MAX_MB: Final = "capture_max_megabytes"
"""The option of how large everything captured may grow, in megabytes."""

CAPTURES_PER_RULE: Final = 50
"""Captures of each rule kept unless the user chooses otherwise."""

CAPTURES_PER_RULE_RANGE: Final = (10, 200)
"""The captures of each rule the user may choose to keep: what the library allows."""

CAPTURE_MAX_MB: Final = 10
"""Megabytes everything captured may grow to unless the user chooses otherwise."""

CAPTURE_MAX_MB_RANGE: Final = (1, 20)
"""The megabytes the user may choose: the diagnostics hold all of it, and Home Assistant writes
them out in one piece."""

CAPTURE_SAVE_DELAY: Final = 60.0
"""Seconds from the first change of what is captured until it is saved: every change in between
goes into the same save, as exporting what is captured takes a moment on a full store."""
