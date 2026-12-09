# telemetry field contract

Schema version **4.0** — generated from `schemas/telemetry.fields.json`.

| # | field | type | unit | min | max | notes |
|---|---|---|---|---|---|---|
| 0 | `timestamp_us` | u64 | us |  |  | UTC epoch microseconds; strictly increasing |
| 1 | `seq` | u64 | records |  |  | increases by exactly 1 per record |
| 2 | `lat_deg` | f64 | deg | -90 | 90 |  |
| 3 | `lon_deg` | f64 | deg | -180 | 180 |  |
| 4 | `altitude_m` | f64 | m | -500 | 50000 |  |
| 5 | `gnss_hdop` | f64 | ratio | 0 | 999 |  |
| 6 | `satellites` | i32 | count | 0 | 64 |  |
| 7 | `accel_x` | f64 | m/s^2 | -300 | 300 |  |
| 8 | `accel_y` | f64 | m/s^2 | -300 | 300 |  |
| 9 | `accel_z` | f64 | m/s^2 | -300 | 300 |  |
| 10 | `gyro_x` | f64 | deg/s | -2000 | 2000 |  |
| 11 | `gyro_y` | f64 | deg/s | -2000 | 2000 |  |
| 12 | `gyro_z` | f64 | deg/s | -2000 | 2000 |  |
| 13 | `mag_x` | f64 | unitless | -3 | 3 |  |
| 14 | `mag_y` | f64 | unitless | -3 | 3 |  |
| 15 | `mag_z` | f64 | unitless | -3 | 3 |  |
| 16 | `temp_c` | f64 | C | -80 | 90 |  |
| 17 | `pressure_hpa` | f64 | hPa | 0 | 1100 |  |
| 18 | `humidity_pct` | f64 | % | 0 | 100 |  |
| 19 | `vibration_mm_s` | f64 | mm/s | 0 | 1000 |  |
| 20 | `battery_pct` | f64 | % | 0 | 100 |  |
| 21 | `bus_voltage_v` | f64 | V | 0 | 60 |  |
| 22 | `cpu_temp_c` | f64 | C | -40 | 150 |  |
| 23 | `ram_used_pct` | f64 | % | 0 | 100 |  |
| 24 | `lidar_m` | f64 | m | 0 | 5000 | simulated lidar range; 0 = no return |
| 25 | `sonar_m` | f64 | m | 0 | 100 | simulated sonar range; 0 = no return |
| 26 | `radar_m` | f64 | m | 0 | 20000 | simulated radar range; 0 = no return |
| 27 | `vertical_speed_mps` | f64 | m/s | -2000 | 2000 | flight-dynamics vertical velocity (+up) |
| 28 | `pitch_deg` | f64 | deg | -90 | 90 | body pitch from vertical, from the guidance plant |
| 29 | `roll_deg` | f64 | deg | -180 | 180 |  |
| 30 | `thrust_n` | f64 | N | 0 | 50000 | simulated thrust actually produced |
| 31 | `mass_kg` | f64 | kg | 0 | 1000 | dry + remaining propellant |
| 32 | `mach` | f64 | ratio | 0 | 10 | speed / speed of sound, first-order ISA |
| 33 | `dynamic_pressure_pa` | f64 | Pa | 0 | 200000 | 0.5 * rho * v^2 |
| 34 | `sys_state` | u32 | enum | 0 | 5 | 0 BOOT 1 NOMINAL 2 DEGRADED 3 SAFE 4 FAULT 5 RECOVERY |
| 35 | `faults` | u32 | bitmask | 0 | 255 | HAL_FAULT_* bits 0..7 |

SPDX-License-Identifier: LGPL-3.0-or-later — Copyright (C) 2026 kivitas
