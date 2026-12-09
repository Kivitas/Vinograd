# Guidance and actuator simulation

**Experiment only.** This document describes a simulation. The actuator
layer can drive real hardware (PWM/GPIO/serial backends, see
[hardware](hardware.md)); that does not make the guidance law any more
flight-worthy. See `LICENSE`.

## Layers and who may refuse whom

```
interlock policy (arm-switch / health / geofence / over-g flags)
        │
physical ARM switch ──► flight computer (guidance.cpp)  ── request ──►
        │                    phases, PID, policy checks               │
        │                                                              ▼
        └──────────────────────────────────────────► actuator HAL (actuators.c)
                                                     disarmed refusal, slew,
                                                     range clamp, abort latch
                                                              │
                                                     applied command (logged)
                                                              │
                                    hardware backend (null / serial / linux)
```

Guidance computes a *request*. `hal_actuator_apply()` decides what is
*applied*. The actuator CSV records the applied values, so an audit shows
what the vehicle did.

## Arming

There is no scenario permission. Whether arming needs the switch and/or
nominal health is `InterlockPolicy` (`guidance.hpp`), set per scenario
(`interlock_*` booleans, or `--interlocks full|none` in the console):

- **full** (default): ARM switch held *and* `health.state == NOMINAL`.
- **none**: neither — arms on the first control period. Intended for
  headless bench/full-envelope runs; the abort button and actuator HAL
  refusal still exist underneath.

Under the full policy a missing condition leaves the vehicle on the pad
with zero commands. There is no abort reason for a withheld switch: the
log simply never leaves PAD.

## Phases

`PAD → ARMED → ASCENT → GRAVITY_TURN → COAST → APOGEE → DESCENT → LANDED`,
with `ABORT` reachable from any phase. `APOGEE` lasts one control period so
it appears in the log before recovery deployment; `DESCENT` holds the
parachute at 100 %.

The pitch program: 0° from vertical for the first 15 % of the burn, then a
linear ramp to `max_pitch_deg` (default 20°). A bounded PD + slow integral
drives TVC, with finite attitude authority
(`attitude_rate_deg_s_per_deg`). This is a teaching model of a gravity
turn, not a validated 6-DOF trajectory.

## Abort and recovery

Latched on: abort button, health SAFE/FAULT, geofence breach (default
2 km), or over-g (default 12 g) — each rule can be switched off by the
policy (`--interlocks none` switches all four off; the abort button
remains). An abort sets throttle to 0, parachute to 100 %, and `abort=1`;
the actuator HAL keeps the abort and parachute latched even if guidance
later requests otherwise.

## Plant model boundaries (honest list)

- One translational axis (altitude / vertical speed). Horizontal motion is
  still the scenario's kinematic path.
- Thrust acts along the body axis; only the vertical component is modelled.
- Constant-density drag with a fixed `Cd·A`.
- No wind, no aeroelasticity, no propellant slosh, no TVC actuator dynamics
  beyond first-order slew limits.
- Mass decreases linearly with burn time.

Those simplifications are why this cannot be used to predict a real flight.

## What the validators enforce

- Field bounds from `schemas/actuator.fields.json`.
- No motion while `armed=0`.
- `abort=1` requires throttle 0 and parachute 100.
- `flight_phase=ABORT` or `guidance_mode=ABORT` requires `abort=1`.
- Throttle and servo rate limits between records, and sequence continuity.
- Parachute never retracts after full deployment.

Two implementations (Rust and TypeScript) check the same rules on purpose.
