# Safety: what the code can and cannot do

Vinograd is a ground simulation experiment. It is not flight software, and
it is not a control system. This page states exactly what the default build
can do, what the optional hardware build can do, and which controls stand
between software and a physical output.

## The one-line summary

**The default build has no hardware output capability.** It compiles only
the `null` actuator backend. Serial and Linux sysfs output live behind a
separate, non-default build (`VINOGRAD_HARDWARE=1`) and a runtime gate.
Software interlocks cannot be disabled.

## Layers of protection

| Layer | Where | What it does |
|---|---|---|
| Interlock policy | `simulation/cpp-engine/include/guidance.hpp` | Arms only with the ARM switch held and nominal health; aborts on unsafe health, geofence breach, over-g and the abort button. There is one profile: `full`. |
| Actuator HAL | `firmware-core/c-hal/src/actuators.c` | Refuses motion while disarmed; latches abort and the parachute; clamps every channel to its physical range and slew rate; cuts throttle after the maximum total on-time; runs the dead-man watchdog. |
| Hard constants | `firmware-core/c-hal/include/actuators.h` | Maximum throttle 100 %, TVC ±15°, fin ±45°, slew 150 %/s and 90 °/s, total on-time 60 s per run, watchdog timeout 0.25 s, maximum hardware run 600 s. Tests assert every value. |
| Compile-time boundary | `firmware-core/c-hal/src/actuator_backend.c` | The default build has one backend (`null`). Serial and sysfs code is not compiled. A non-null request exits with code 78 (`EX_CONFIG`) and "no hardware backend compiled". |
| Runtime gate | `simulation/cpp-engine/src/main.cpp`, `tools/vinograd.py` | A non-null backend needs **all** of: the hardware build, `--hardware`, `--ack "I have read docs/safety.md"` typed at an interactive TTY, the full interlock policy, and a run no longer than 600 s. |
| Safe state | `actuator_backend.c` | Abort and shutdown call `hal_backend_safe()`: throttle 1000 µs, servos centred, parachute 100 %, igniter and arm GPIO low. |

## Why `--interlocks none` was removed

Before 4.0.0, `--interlocks none` and a matching panel toggle disabled all
four software gates. The setting persisted in `config/hardware.json`-style
panel state, so an old saved value could arm the vehicle with no switch and
no health check on the next run. Removing the option silently would have
produced an "unrecognized argument" error; instead the flag still parses and
exits with a tombstone message:

```
$ python3 tools/vinograd.py run --guidance --arm --interlocks none
error: --interlocks none was removed in 4.0.0 and cannot be re-enabled.
       Interlocks are always full. See docs/safety.md.
       (To run without hardware, use --backend null, which is the default.)
```

A stored `"none"` in panel settings loads as `"full"` and logs
`W_CFG_INTERLOCKS_COERCED` with the source and raw value. Saving writes
`"full"` back. A scenario JSON that sets any `interlock_*` flag to anything
other than `true` is refused when the scenario is loaded (exit 2,
`interlocks_always_full:<key>`), and the engine always builds the full
policy.

## Hardware output is opt-in and separate from `--realtime`

`--realtime` is a timing mode (wall-clock pacing for a bench session). It is
not a safety mode, and the hardware gate is independent of it.

A real output requires a separate build and explicit operator actions:

```bash
make hardware-test                       # compiles and tests hardware outputs with a fake transport
make -C . hardware-build                 # build/hardware/sim-engine (NOT part of `make`)
./build/hardware/sim-engine run --scenario mission.json --output telemetry.csv \
    --actuator actuator.csv --backend serial --hardware \
    --ack "I have read docs/safety.md" --hardware-config config/hardware.json
```

The default `make` target, the Docker image and release artifacts never
include the hardware build. CI compiles and tests it in a separate job
against a pseudo-terminal and a fake sysfs tree, so the code cannot rot.

## What is not a safety control (read this)

- **There is no physical arming switch in this repository.** Arming is
  simulated (`--arm` or the panel ARM action). A real bench needs a physical
  switch or key in series with the actuator supply, outside this software.
- **The software interlock is one layer.** It is enforced in one process. A
  bug in the engine, a bad scenario or a modified binary can still produce
  the command the interlock allows.
- **No two-channel hardware agreement and no independent safety PLC.** The
  enable path is: hardware build + `--hardware` + TTY acknowledgement + full
  interlocks. It is deliberately redundant in software, not certified.
- **No fault de-energises the hardware.** A dead-man watchdog cuts throttle
  and centres servos in the actuator layer, and the node firmware drops to
  its safe state after 500 ms of host silence, CRC errors or a sequence gap.
  That is best-effort, not a guarantee.
- **No verification on real boards.** The node sketches compile but have not
  been run on real boards. Bench-test with servos only before connecting
  anything that can burn, spin or deploy.

## Mechanical boundary (cannot be loosened by a tuning patch)

`hal_actuator_apply()` is the only path from guidance requests to applied
commands. It applies fixed constants for range, slew and total on-time. The
self-test checks the constants and the watchdog; `make test` runs
`test_backend`, which asserts them as well. A change to any value is a
documented safety change, not a tuning change.

## Out of scope

Guidance laws, TVC/fin tuning, apogee or impact targeting, actuator drive
strength or timing, and sensor-node firmware capability are out of scope for
engineering work on this repository. The only accepted changes in that area
are ones that restrict or remove capability.
