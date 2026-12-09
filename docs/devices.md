# Devices and the custom motherboard

`hal.h` is the sensor contract a native BSP implements; `sensors.c` is
its simulated implementation. Hardware *output* ships too: applied
commands reach Linux PWM/GPIO or ESP32/Arduino nodes through
`actuator_backend.c`. See [hardware](hardware.md) for the full picture.

## What the C HAL already exposes

- IMU, magnetometer, GNSS, environment (temperature, pressure, humidity).
- Range sensors: `lidar_m`, `sonar_m`, `radar_m` (0 means "no return").
- Health state machine, boot diagnostics, watchdog, battery/power model.
- Actuator request/apply split with slew, range and abort latching.
- Six debounced panel buttons with press/release/hold events.

A board support package implements the `hal_read`-side sources; the
shipped actuator backends cover the output side for SBC-Linux boards
and serial nodes (docs/hardware.md).

## Bench device link

`tools/devicesim.py` simulates device classes over TCP:

```
{"device":"lidar","seq":12,"ts_us":1767225601200000,
 "range_m":118.412,"mac":"<hmac-sha256 hex>"}
```

`mac = HMAC-SHA256(key, "device|seq|ts_us|range_m")` with `range_m` at
three decimals. `host-services/go-orchestrator/cmd/vinograd-link` is a Go
client that verifies each frame, rejects sequence gaps and exits non-zero
on any invalid frame. It retries the connection for a few seconds, so the
documented sequence (simulator backgrounded, client started immediately)
does not race the server's `listen()`.

```bash
python3 -c "import secrets;open('build/device.key','w').write(secrets.token_hex(32))"
python3 tools/vinograd.py devices --port 47010 --frames 500 --keyfile build/device.key &
./build/bin/go-link --addr 127.0.0.1:47010 --keyfile build/device.key --expect 500
```

Verified: 50-frame and 500-frame runs, zero errors. A tampered frame is
counted as an error by design (see `vinograd-link`).

## ESP32 / Arduino

Both appear as device classes in the simulator, and both now have real
node firmware in `firmware/`: they receive the host's applied commands
as CRC-checked, sequence-checked VG1 frames, drive servo/igniter pins,
and report sonar/lidar/buttons back as JSON. They are bench nodes, not
flight hardware; keep HMAC keys (for the TCP device link) off the
device's public flash, and treat the igniter pin as logic-level only.

## SQL

`device_events` stores timestamp, device, sequence, range and
`mac_verified`. It is populated by a link client, not by the simulator
directly.
