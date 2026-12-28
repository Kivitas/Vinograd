# Hardware output: backends, BSP and node firmware

**Experimental hardware, opt-in only.** Read [safety](safety.md) and
`LICENSE` (NOTICE FOR AEROSPACE USE) before connecting anything that can
burn, spin or deploy, and never drive an igniter directly from a logic
pin — use a rated driver stage your own bench design provides.

**The default `make` build has no hardware output.** It compiles only the
`null` backend. Serial and Linux sysfs backends live behind
`-DVINOGRAD_HARDWARE=1` (Makefile: `make hardware-build`, built into
`build/hardware/`). ``make hardware-test`` compiles and tests them against a
fake transport (PTY and fake sysfs).

## Layers

```
guidance (requested) ─► hal_actuator_apply (interlocks, slew, clamps)
                              │
                              ├─ applied command ─► actuator CSV / SQLite
                              └─ applied command ─► backend
                                   ├─ null    (default: count frames only)
                                   ├─ serial  (VG1 frames → ESP32/Arduino node)
                                   └─ linux   (sysfs PWM/GPIO on your board)
```

The backend only ever sees the **applied** command. Abort and shutdown
always call `hal_backend_safe()` first: throttle pulse 1000 µs, servos
centred, parachute channel fully out (2000 µs), igniter/arm LOW.

## Selecting a backend

```bash
# simulation only (default build, null backend)
python3 tools/vinograd.py run --anchor 43.7384,7.4246 --duration 40 --guidance --arm

# hardware build required for serial or Linux output:
#   make hardware-build   (builds build/hardware/sim-engine)
# then, from an interactive TTY, opt in explicitly:
./build/hardware/sim-engine run --scenario build/vinograd/mission.json \
        --output build/vinograd/telemetry.csv --actuator build/vinograd/actuator.csv \
        --backend serial --hardware --ack "I have read docs/safety.md" \
        --hardware-config config/hardware.json

./build/hardware/sim-engine run --scenario build/vinograd/mission.json \
        --output build/vinograd/telemetry.csv --actuator build/vinograd/actuator.csv \
        --backend linux --hardware --ack "I have read docs/safety.md" \
        --hardware-config config/hardware.json
```

`tools/vinograd.py run` accepts `--hardware` and `--ack` too, but it forwards
the run to `build/bin/sim-engine`, which is the default build and refuses
non-null backends with exit code 78 and "no hardware backend compiled".
`--realtime` is a timing mode and is independent of the hardware gate.
Interlocks are always `full`; `--interlocks none` was removed in 4.0.0.

Engine flags mirror the console: `--backend`, `--hardware-config`,
`--serial-device`, `--baud`. `make hardware-check` validates the BSP
config and runs the default-build boundary test (null backend only, no
hardware symbols); `make hardware-test` compiles and tests the serial and
sysfs backends against a PTY and a fake sysfs tree.

## BSP: config/hardware.json

Flat JSON, one board per file:

| key | meaning |
|---|---|
| `backend` | `null` \| `serial` \| `linux` |
| `serial_device` | e.g. `/dev/ttyUSB0` (aliases: `device`) |
| `baud` | 9600…921600 (default 115200) |
| `pwm_chip` | `/sys/class/pwm/pwmchip<N>` (linux backend) |
| `throttle_pin`, `pitch_pin`, `yaw_pin`, `fin_pin`, `parachute_pin` | sysfs PWM channel numbers; -1 = unused |
| `igniter_pin`, `arm_pin` | BCM GPIO numbers; -1 = unused |

PWM is 20 ms period, pulses 1000–2000 µs (centre 1500 µs). Throttle maps
0–100 % → 1000–2000 µs; TVC pitch/yaw ±15° → 1000–2000 µs; fin ±45° →
1000–2000 µs; parachute % → 1000–2000 µs. The igniter GPIO goes HIGH
only while armed, not aborted, and throttle > 0; the arm GPIO mirrors
armed && !abort. Export errors (busy = already exported is normal) are
reported with the channel name; a backend that cannot open fails loudly
with `backend_open_failed:<reason>` and produces no output.

## Serial protocol VG1

One ASCII line per control period (115200 8N1):

```
VG1,<seq>,<armed>,<abort>,<thr_x10>,<pitch_x100>,<yaw_x100>,<fin_x100>,<chute_x10>,<crc32>\r\n
```

CRC-32/ISO-HDLC covers the text before the final comma. The safe frame
is seq `4294967295`, armed 0, abort 1, throttle 0, angles 0, chute 1000.

## Node firmware (firmware/)

- `firmware/esp32/vinograd_node/` — ESP32 (Arduino core, ESP32Servo).
  Servo ESC outputs, HC-SR04 sonar (non-blocking ISR), TF-Luna lidar on Serial2 (with flux check), FMCW/LD2410 radar on Serial1 (GPIO 34 RX), auto-probed BMP280/BME280 & MPU-6050 via remapped I2C (SDA=GPIO 4, SCL=GPIO 17), ARM/ABORT buttons; reports JSON telemetry back.
- `firmware/arduino/vinograd_node/` — Uno/Nano-class (Servo library).
  Same protocol and failsafes; non-blocking INT0 sonar ISR + buttons reporting.

Both nodes: 500 ms of host silence, CRC errors, sequence gaps or an
abort frame force the safe state. A gap is logged before applying, so
bench traces remain explicable. `hal_backend_poll_node()` handles bidirectional node telemetry polling.

## Physical buttons on the host side

`config/panel.json` + `tools/vinograd.py panel` drive the real C
debounce state machine (ARM, DISARM, ABORT, MODE_NEXT, DEPLOY,
SELFTEST). Pin assignments for buttons are board-specific; the panel
simulator is the contract test for whatever harness you wire. `--realtime` HIL pacing ensures hardware simulation synchronizes with wall-clock time.

## What was verified here

- `test_backend`: frame encoding, CRC recomputation, PWM mapping edge
  cases, NULL-backend inertness, bad-baud rejection.
- `tools/hardware_check.py`: BSP validation (null backend passes;
  serial without a device is reported, not hidden).
- Serial end-to-end over a pseudo-terminal pair: the engine's applied
  stream decodes frame-by-frame with correct CRCs and safe shutdown.
- `test_linux_backend`: the sysfs backend against a fake tree
  (`VINOGRAD_SYSFS_ROOT=<dir>` maps `/sys/...` to a directory; unset, the
  real `/sys` is used). Checks the 20 ms period, 1000-2000 us pulses, that
  the igniter GPIO is high only when armed and throttling, that abort drops
  it, and that close forces igniter, arm and throttle to the safe state.
- `tests/crc_parity.sh`: CRC-32 of the Arduino sketch, ESP32 sketch, C HAL
  and `tools/hardware_check.py` compared on 203 vectors (0 mismatches).
- Both node sketches **compile**: Arduino Uno (`arduino:avr:uno`, Servo
  1.3.0) 13,308 bytes / 41% flash, 666 bytes RAM; ESP32
  (`esp32:esp32:esp32`, core 3.3.12, ESP32Servo 6.0.0) 330,535 bytes / 25%
  flash, 25,200 bytes RAM.

## GPIO numbering

The Linux backend and the menu buttons use the sysfs GPIO ABI, whose numbers
are global. On recent kernels (Raspberry Pi 5 and others) they start at the
gpiochip base: read `/sys/class/gpio/gpiochip*/base` and use `base + pin`
in `config/hardware.json`, or pass `--gpio-base` to the menu.

## Not verified

- The sketches have **not been run on real boards**. Compiling proves
  syntax and linkage, not servo behaviour, sensor wiring or the 500 ms
  silence failsafe. Bench-test with servos only (no igniter, no
  propellant) before connecting anything that can burn, spin or deploy.
- The TF-Luna and HC-SR04 sensor paths are untested against real sensors.

