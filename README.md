# Wavin Calefa Connect for Home Assistant

Home Assistant integration for the Wavin Calefa II district heating unit (controller DHW-212 V
ITC), over Modbus TCP on your own network - no cloud. Built on the `wavin_calefa_connect` library.

Status: in development.

## Connecting the unit

Put a network cable in the LAN port under the Calefa's display. The unit then serves Modbus TCP,
unit id 1, on a port of its own (not 502). Give the unit a fixed address in your router.
