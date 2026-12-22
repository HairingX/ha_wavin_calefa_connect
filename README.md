# Wavin Calefa Connect for Home Assistant

A Home Assistant integration for the **Wavin Calefa II** district heating unit (controller
DHW-212 V ITC), over Modbus TCP on your own network - no cloud. Built on
[wavin_calefa_connect](https://github.com/HairingX/wavin_calefa_connect).

The unit becomes one device with its hot water and heating temperatures, flow, pressure, valve
positions, states and alarms, and the settings whose values are known: the room temperatures,
the heat curve, the return limiter, standby, vacation and the hot water mode.

## What it is for

- See the hot water, district heating and heating circuit temperatures in one place, with
  history.
- Follow the cold water flow, the heating pressure and the valve openings.
- Be told when the unit reports a warning, an error or a fault of a sensor or a motor.
- Change the room temperature, standby, vacation and the hot water mode from an automation or
  your phone, and the installer's settings of the heat curve and the return limiter.

## Supported devices

- **Wavin Calefa II with the controller DHW-212 V ITC**, reached through its own LAN port, on
  firmware 2.6 and 2.12. Its registers have been read on firmware 2.6 and 2.12.
- A unit on another firmware is set up all the same: it shows only the values every known
  firmware has, and Settings > Repairs asks you to [map it](#map-the-unit).
- Not supported: a Calefa reached through a Wavin Sentio controller, and the older Calefa
  controller DHW-201.

## Requirements

- Home Assistant 2026.11.0 or newer.
- A network cable in the LAN port under the Calefa's display. The unit then gets an address over
  DHCP and serves Modbus TCP, unit ID `1`, on a port of its own - not `502`. Give it a fixed
  address in your router.
- The unit's Modbus TCP port. Wavin does not publish it, and each unit has its own. On the unit
  read so far it is 1 followed by the last four digits of its serial number, such as `15678` for
  serial number 12345678. Leave the port empty at setup, and the integration searches for it.

## Installation

### With HACS

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=HairingX&repository=ha_wavin_calefa_connect&category=integration)

1. Select the button to open this repository in [HACS](https://hacs.xyz). Or add it yourself: in
   HACS, the three dots > **Custom repositories**, the repository
   `https://github.com/HairingX/ha_wavin_calefa_connect` and the type **Integration**.
2. Download **Wavin Calefa Connect**.
3. Restart Home Assistant.

HACS offers the releases; a pre-release only with **Show beta versions** switched on for the
repository.

### Manually

1. Download `wavin_calefa_connect.zip` from the
   [latest release](https://github.com/HairingX/ha_wavin_calefa_connect/releases/latest) - not
   the source code, whose manifest carries no version.
2. Unpack it into a new folder `custom_components/wavin_calefa_connect` in your Home Assistant
   configuration.
3. Restart Home Assistant.

## Setup

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=wavin_calefa_connect)

Select the button, or go to Settings > Devices & services > Add integration >
**Wavin Calefa Connect**.

| Field | |
|---|---|
| Host | The unit's IP address or host name. |
| Port | The unit's Modbus TCP port (see Requirements). Leave it empty to have it searched for. |
| Unit ID | The Modbus unit ID; `1`. |

**Leaving the port empty** searches the ports from 10000 to 19999 at the host for a Wavin unit,
several at once; on a port that answers, only the unit's identity is read. That takes from seconds
to a few minutes. The form then comes back with the port found filled in: check it and submit. If
no port answers, the form says so, and you can enter it yourself.

The unit is recognised by its **serial number**, not its address. When it gets a new address or
port, **reconfigure** the entry (Settings > Devices & services > Wavin Calefa Connect > the three
dots > Reconfigure): every entity and its history stays. Reconfigure refuses an address where
another unit answers.

## What you get

The device *Wavin Calefa II*, with its firmware and hardware version and serial number:

- **Hot water**: its temperature and setpoint, the district heating inlet and return
  temperatures, the cold water temperature and flow, the valve opening, and as diagnostics the
  bypass and circulation temperatures, the lowest and highest setpoint the display lets a user
  choose, and the circulation state.
- **Heating**: the inlet temperature and its target, the primary return temperature, the
  pressure, the valve opening, whether heating is active and what blocks it, and as diagnostics
  the offset, the heat curve type, the outdoor temperature above which the heating stops, and how
  far above the maximum inlet temperature, and for how many K·s, the high-temperature cut-off lets
  the inlet be.
- **Room temperatures**: the active target.
- **The outdoor temperature**; its filtered and averaged values are disabled by default.
- **Settings**, each written to the unit and read back from it:
  - the room temperature setpoint (10-30 °C);
  - the hot water mode: schedule, adaptive schedule, eco or comfort;
  - standby and vacation;
  - under Configuration: blocking hot water, which blocks heating the hot water and its bypass;
    the room temperatures for eco, comfort and extra comfort (10-30 °C); the heat curve slope
    (0.1-4.0); the minimum and maximum inlet temperatures (20-55 °C), the minimum never above the
    maximum; and the return limiter's maximum temperature (30-85 °C) and whether it goes before
    the inlet temperature.

  The ranges are those of Wavin's installer guide; its "20/55 °C" for the inlet is taken as the
  span of both the minimum and the maximum. Standby, vacation, blocking hot water and the modes
  have the values of Wavin's Sentio Modbus manual. The return limiter priority is known from a
  report on the Calefa II and from the Sentio manual's equivalent setting for its own controller.
- **The active fault**: what is wrong, in Home Assistant's language ("Heating circuit pressure
  critically low"), and the code the display shows for it (45); "No fault" and 0 while none
  shows. A code whose meaning is not known shows as "Unknown fault"
  beside its number. The meanings are those of Wavin's installer guide.
- **Alarms**: the system warning and error, the heating pressure critically low, low energy, the
  hot water temperature too high, the hot water and heating motors, each temperature, pressure
  and flow sensor, the pressure too high, too low, critically low or missing on the secondary
  side, frost protection of the district heating and heating inlets, and the heating's
  high-temperature cut-off.
- Disabled by default: the temperatures of the thermistor inputs T1-T7, the regulator's
  settings, the Modbus mode, the location name and codes the unit reports whose meanings are not
  known yet.

### How certain a value is

Wavin publishes no register map for the Calefa II, so some values are proven and some are guesses.
Each entity's attribute **Certainty** says which, and Settings > Devices & services > Wavin Calefa
Connect > Configure > **How certain values must be** chooses what you get:

| Choice | Shows |
|---|---|
| Proven | only values seen to follow a unit: its display, its hot water or a change of a setting |
| Documented (default) | also values Wavin's documentation or a report names, not yet checked against a unit |
| Test | also guesses: the heating pump's demand, state and speed; the return limiter's mode and minimum; the boost pump; and what hot water is excluded from, which the sources name in opposite ways |

An alarm is proven once it has been seen on while its fault showed, so *Proven* leaves most
alarms out, and does not look for [unknown faults](#unknown-faults). An entity your choice leaves
out keeps its name and settings, and comes back with a choice that has it. Names of what blocks
the heating are those of Wavin's Sentio manual; only "Nothing" and "High-temperature cut-off" have
been compared with a Calefa II's display.

Only what the unit's firmware is known to have is created. A value the unit no longer has is
removed when the integration finds it gone, and so is the entity of a value now shown as
another kind of entity, such as a setting that was shown as a sensor.

## How data is updated

Home Assistant does not poll the entities. The integration reads the unit over Modbus and updates
an entity when its value changes:

- Each value is read on its own schedule: the system's warning and error most often, then
  temperatures, flow and pressure, then settings, and the other alarms least often. Versions and
  the serial number are read once, when the integration starts. When the warning or the error
  changes, the alarms are read at once.
- When the warning or the error turns on and no known alarm turned on with it, the fault is one
  whose bit is not known yet. Then every address the unit's firmware is known to have is read, and
  once more when the fault clears, so that what came and went with it can be told (see Unknown
  faults below). To compare with, the same is read whenever neither the warning nor the error
  shows: when the integration starts and each time they clear.
- Only what an enabled entity shows is read. Enabling an entity starts reading its value.
- A change made in Home Assistant is read back from the unit, so the entity shows what the unit
  holds.
- With **Enable polling for changes** turned off (the entry's three dots > System options),
  nothing is read on a schedule. `homeassistant.update_entity` reads an entity at once, polling
  on or off.

What an entity shows:

- A value the unit reports as "no reading" - a missing sensor - shows as *unknown*.
- While the unit does not answer, every entity is *unavailable* - only once it has missed several
  readings in a row, so a short network outage goes unnoticed. Meanwhile it is asked again, less
  often the longer it stays silent: the entities are back soon after it answers.

## Examples

Be told what is wrong when the unit shows a fault:

```yaml
automation:
  - alias: "District heating: fault"
    triggers:
      - trigger: state
        entity_id: sensor.wavin_calefa_ii_active_fault   # your unit's Active fault sensor
        not_from: ["unknown", "unavailable"]   # not again when Home Assistant starts
        not_to: ["none", "unknown", "unavailable"]
    actions:
      - action: notify.notify
        data:
          message: >-
            The Calefa shows fault {{ states('sensor.wavin_calefa_ii_active_fault_code') }}:
            {{ state_translated('sensor.wavin_calefa_ii_active_fault') }}
```

`state_translated` gives the text in Home Assistant's language (Settings > System > General), not
in the language of the phone the message goes to.

Be told when the unit reports an error, whatever it is:

```yaml
automation:
  - alias: "District heating: error"
    triggers:
      - trigger: state
        entity_id: binary_sensor.wavin_calefa_ii_system_error   # your unit's System error sensor
        to: "on"
    actions:
      - action: notify.notify
        data:
          message: "The Calefa reports an error. Check its display."
```

Lower the room temperature at night:

```yaml
automation:
  - alias: "District heating: night"
    triggers:
      - trigger: time
        at: "22:30:00"
    actions:
      - action: number.set_value
        target:
          entity_id: number.wavin_calefa_ii_room_temperature_setpoint   # your unit's Room temperature setpoint
        data:
          value: 19
```

## Map the unit

Help us support a firmware or a model we do not know yet: Settings > Devices & services >
Wavin Calefa Connect > Configure > **Map the unit**.

1. The guide names the unit and its firmware, and asks what its type plate says, such as
   "Calefa II DH unit V 40-40 H ITC"; leave it empty if you cannot read it. **Scan** then reads
   every discrete input, holding register and input register from 0 to 65535 once, and says per
   kind how many answered. That takes a few minutes. The scan is saved.
2. **Write what the display shows (easiest)**: choose what a value is, such as the hot water
   temperature, or write your own words, and the value as the display shows it. The unit is read
   when you press **Save**, so save straight away. Leave both fields empty and press **Save** to
   stop.
3. **Make a test**: choose what you will change, press **Start test**, make the change on the
   unit's display, and press **Scan**: the guide shows the registers that changed, and you can
   write what each one is.
4. **Show all values** pages through every register the scans found. **Finish and save** scans
   every address once more, to catch registers that appeared during the tests.

Nothing is written to the unit. The mapping is saved with the unit; nothing is sent anywhere. To
send it to us, download the diagnostics and attach the file to a
[mapping report](https://github.com/HairingX/ha_wavin_calefa_connect/issues/new?template=mapping.yml).
The latest three mappings of a unit are kept, each with up to 30 tests and 100 values from the
display, and are deleted with the integration. A mapping holds the unit's model, firmware and
every value the scans read; never the unit's address, serial number or location name.

## Capture changes (debugging)

A debugging aid, off by default and new, so it may change in any release. Settings > Devices &
services > Wavin Calefa Connect > Configure > **Capture changes (debugging)**: tick it on, and
choose how many captures of each kind to keep (10-200, 50 by default) and how large everything
captured may grow (1-20 MB, 10 by default). While it is off, nothing of it runs.

- When it is turned on, every address of the unit is read once, to find the registers it has;
  that can take a long while, and the unit is read as usual meanwhile.
- Then the integration watches the values it reads anyway. Each time the display shows a fault
  code, an alarm or warning comes on, the heating pump or what it is asked for changes, input
  register 7705 (guessed to be the pump's state) changes, or a setting changes, every register is
  read: when it starts, two minutes later, and when it ends. What changed is kept.
- Of each kind, the first 10 captures are kept, and the latest up to the number chosen. Every
  occurrence is counted, also those not kept. When everything passes the size chosen, the oldest
  captures are left out of what is saved and of the diagnostics.
- What is captured is saved with the unit, at most a minute after it changed, and when Home
  Assistant stops; it survives a restart and is in Home Assistant's backups. Turning capture off
  keeps it; **Clear the captures** in the same menu forgets it, and it is deleted with the entry.
- **Map the unit again for capture** reads every address again. Use it after a firmware update:
  the map is not made again by itself then.
- The captures are in the diagnostics, under `capture`: its `summary` first, with what was
  captured of each kind, then every capture. The serial number, the unit's network address and
  its location name are never saved or shown.
- If the saved captures cannot be read, such as after going back to an older release, the file is
  renamed, not deleted, the log says so, and capture starts empty.
- A change shorter than the time between two reads of what it watches is missed, and a change
  while Home Assistant was not running has nothing to compare with.

## Troubleshooting

- **"Nothing answered at this address, port and unit ID."** Check the network cable in the LAN
  port, the unit's current address, and its port (see Requirements), or leave the port empty to
  have it searched for.
- **"No port from 10000 to 19999 answered as a Wavin unit."** Check the address and the network
  cable. A firewall between Home Assistant and the unit, such as between two VLANs, must let the
  ports from 10000 to 19999 through for the search, or the unit's own port once it is known.
- **The unit got a new address.** Reconfigure the entry (see Setup).
- **"The Calefa did not accept the change."** The unit refused the write, or did not answer it.
  Please open an issue with the diagnostics, which hold the latest writes (see Known limits).
- **A value is missing or looks wrong.** [Map the unit](#map-the-unit) and send us the result.
- Anything else: download the diagnostics and a debug log (below) and open an issue.

## Unknown faults

Not every fault the unit can report has a known alarm bit, so some show only as the system warning
or error. For each such fault, the integration keeps what changed with it: the addresses whose
value differed while the fault showed from both the read before it and the read after it. Those
back at their value from before the fault come first, as a value that only drifts seldom returns.
When the fault clears, the log says at the level *info* which addresses they were, such as
`discrete_input 7305: 0 -> 1 -> 0`; enable debug logging (below) to see it. The diagnostics hold
the latest 20 faults under `unknown_alarms`, with every candidate, the fault still showing, if
any, and the latest read to compare with. Attach the diagnostics to an issue, so the fault can get
an alarm entity of its own.

- Only a rise of the warning or the error starts the reads. A fault that turns on while the same
  summary already shows is not seen, nor one that turns on and clears between two reads of the
  summary.
- A fault that turns on together with any known alarm is taken as that alarm's.
- A second fault that turns on while an unknown one shows is not read on its own; it is kept with
  the first if it clears with it.
- A fault that shows when the integration starts or reloads, with no known alarm on, is taken as
  unknown, with no read before it: everything that changed when it cleared is kept. A fault that
  shows across a restart is closed when it clears after it.
- If the unit does not answer when the fault clears, the clearing is read at the next change of
  the warning or the error; should the fault return first, it is not kept.
- What changed with a fault is only a candidate: a value that happened to change at the same times
  is kept too.
- The serial number, the network address and the location name are never read here.
- With **Enable polling for changes** turned off, nothing is watched.

## Diagnostics and debug logging

- **Download diagnostics** from the integration's menu: the integration's and its libraries'
  versions; the unit's model and firmware; every value the unit reports, with its quality, its raw
  registers, how certain it is, when it was read and how many reads of it have failed in a row;
  under `writes`, the latest writes of each setting; how the link answers; whether the port
  follows the serial number; under `mappings` the unit's mappings; under `unknown_alarms`
  what changed with the faults no known alarm explains; and under `capture` what
  [capture](#capture-changes-debugging) recorded. The address, port, serial number, the
  unit's network address and location name are left out.
- **Enable debug logging** from the same menu to log the integration and the libraries it uses.

## Known limits

- Wavin publishes no register map for the Calefa II. What each value means is known from
  readings of real units, and some only from reports; the codes whose meanings are not known yet
  are shown as numbers.
- Which alarm carries each fault code the display shows is known only for some: 28 (outdoor
  sensor), 29 (high-temperature cut-off) and 45 (heating pressure critically low).
- The active fault has been seen holding warning 45 only. That it holds the display's other
  codes, errors included, is expected, not yet seen. Codes 10-20 and 31-44 are not in Wavin's
  guide and show as an unknown fault.
- Changing the room temperature and the maximum inlet temperature over Modbus TCP has been tried on
  a unit, and the unit follows it. No other setting has been changed on a unit over Modbus TCP yet. That the unit takes the heat
  curve slope is known from a report over its RS-485 port. The other ranges and values follow
  Wavin's installer guide and Sentio Modbus manual, and the return limiter priority a report on
  the Calefa II and the Sentio manual's equivalent setting for its own controller.
- The minimum inlet temperature is checked against the maximum the unit held when it was last
  read; a change made on the display since then is not seen until the next read.
- The hot water setpoint, the bypass temperature, the heating offset, the boost pump mode and what
  hot water is excluded from are shown, not changed: Wavin gives no range for the first three, a
  report names the boost pump mode's register the flow sensor type, and the same report names the
  exclusions the other way round from Wavin's manual.

## Removing the integration

Settings > Devices & services > Wavin Calefa Connect > the three dots > Delete. Uninstall it in
HACS, or delete `custom_components/wavin_calefa_connect`, and restart Home Assistant. The unit's
mappings, its unknown faults and its captures are deleted with the entry.

## Disclaimer

Provided "as is", without warranty of any kind. This project is not affiliated with or endorsed
by Wavin.
