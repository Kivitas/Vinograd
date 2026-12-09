# actuator field contract

Schema version **1.0** — generated from `schemas/actuator.fields.json`.

| # | field | type | unit | min | max | notes |
|---|---|---|---|---|---|---|
| 0 | `timestamp_us` | u64 | us |  |  |  |
| 1 | `seq` | u64 | records |  |  |  |
| 2 | `flight_phase` | u32 | enum | 0 | 8 | 0 PAD 1 ARMED 2 ASCENT 3 GRAVITY_TURN 4 COAST 5 APOGEE 6 DESCENT 7 LANDED 8 ABORT |
| 3 | `guidance_mode` | u32 | enum | 0 | 4 | 0 OFF 1 MANUAL 2 ATTITUDE_HOLD 3 GRAVITY_TURN 4 ABORT |
| 4 | `armed` | u32 | bool | 0 | 1 |  |
| 5 | `abort` | u32 | bool | 0 | 1 |  |
| 6 | `throttle_pct` | f64 | % | 0 | 100 |  |
| 7 | `tvc_pitch_deg` | f64 | deg | -15 | 15 |  |
| 8 | `tvc_yaw_deg` | f64 | deg | -15 | 15 |  |
| 9 | `fin_roll_deg` | f64 | deg | -45 | 45 |  |
| 10 | `parachute_pct` | f64 | % | 0 | 100 |  |
| 11 | `commanded_accel_mps2` | f64 | m/s^2 | -20 | 200 |  |
| 12 | `g_load` | f64 | g | 0 | 30 |  |

SPDX-License-Identifier: LGPL-3.0-or-later — Copyright (C) 2026 kivitas
