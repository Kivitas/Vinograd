-- Historical telemetry storage (SQLite dialect; PostgreSQL notes below).
--
-- Schema version 3.0 (user_version) matches telemetry schema 4.0. Column names
-- and order are the same as the CSV contract so the recorder, analytics
-- and SQL queries cannot disagree about what a row means.
--
-- Design rules:
--   * timestamps are integer microseconds (UTC epoch), never floats;
--   * every row keeps the fault bitmask and system state for correlation;
--   * indexes match the real query shapes: time range, scenario replay,
--     fault review and state review;
--   * nothing in this schema deletes or rewrites history.
--
-- PostgreSQL port: identity() instead of AUTOINCREMENT, bigint for ids,
-- timestamptz optional (µs integer remains the canonical value), and a
-- partial index equivalent to idx_telemetry_faults.
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA user_version = 3;

CREATE TABLE IF NOT EXISTS scenarios (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    seed           INTEGER NOT NULL,
    region         TEXT NOT NULL DEFAULT '',
    schema_version TEXT NOT NULL DEFAULT '4.0',
    created_at_us  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS telemetry (
    id              INTEGER PRIMARY KEY,
    scenario_id     INTEGER NOT NULL REFERENCES scenarios(id),
    seq             INTEGER NOT NULL,
    timestamp_us    INTEGER NOT NULL,
    lat_deg         REAL NOT NULL,
    lon_deg         REAL NOT NULL,
    altitude_m      REAL NOT NULL,
    gnss_hdop       REAL NOT NULL,
    satellites      INTEGER NOT NULL,
    accel_x         REAL NOT NULL,
    accel_y         REAL NOT NULL,
    accel_z         REAL NOT NULL,
    gyro_x          REAL NOT NULL,
    gyro_y          REAL NOT NULL,
    gyro_z          REAL NOT NULL,
    mag_x           REAL NOT NULL,
    mag_y           REAL NOT NULL,
    mag_z           REAL NOT NULL,
    temp_c          REAL NOT NULL,
    pressure_hpa    REAL NOT NULL,
    humidity_pct    REAL NOT NULL,
    vibration_mm_s  REAL NOT NULL,
    battery_pct     REAL NOT NULL,
    bus_voltage_v   REAL NOT NULL,
    cpu_temp_c      REAL NOT NULL,
    ram_used_pct    REAL NOT NULL,
    lidar_m         REAL NOT NULL DEFAULT 0,
    sonar_m         REAL NOT NULL DEFAULT 0,
    radar_m         REAL NOT NULL DEFAULT 0,
    vertical_speed_mps REAL NOT NULL DEFAULT 0,
    pitch_deg       REAL NOT NULL DEFAULT 0,
    roll_deg        REAL NOT NULL DEFAULT 0,
    thrust_n        REAL NOT NULL DEFAULT 0,
    mass_kg         REAL NOT NULL DEFAULT 0,
    mach            REAL NOT NULL DEFAULT 0,
    dynamic_pressure_pa REAL NOT NULL DEFAULT 0,
    sys_state       INTEGER NOT NULL,
    faults          INTEGER NOT NULL DEFAULT 0,
    UNIQUE (scenario_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_telemetry_time ON telemetry(timestamp_us);
CREATE INDEX IF NOT EXISTS idx_telemetry_scenario_seq ON telemetry(scenario_id, seq);
CREATE INDEX IF NOT EXISTS idx_telemetry_faults ON telemetry(faults) WHERE faults <> 0;
CREATE INDEX IF NOT EXISTS idx_telemetry_state ON telemetry(sys_state) WHERE sys_state <> 1;

CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY,
    scenario_id   INTEGER NOT NULL REFERENCES scenarios(id),
    timestamp_us  INTEGER NOT NULL,
    kind          TEXT NOT NULL,          -- fault_window, lifecycle, boot, recovery
    detail        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_scenario ON events(scenario_id, timestamp_us);

/* Applied actuator commands (post-interlock). One row per telemetry
 * record when the guidance experiment is enabled. */
CREATE TABLE IF NOT EXISTS actuator_commands (
    id                    INTEGER PRIMARY KEY,
    scenario_id           INTEGER NOT NULL REFERENCES scenarios(id),
    timestamp_us          INTEGER NOT NULL,
    seq                   INTEGER NOT NULL,
    flight_phase          INTEGER NOT NULL,
    guidance_mode         INTEGER NOT NULL,
    armed                 INTEGER NOT NULL CHECK (armed IN (0,1)),
    abort                 INTEGER NOT NULL CHECK (abort IN (0,1)),
    throttle_pct          REAL NOT NULL,
    tvc_pitch_deg         REAL NOT NULL,
    tvc_yaw_deg           REAL NOT NULL,
    fin_roll_deg          REAL NOT NULL,
    parachute_pct         REAL NOT NULL,
    commanded_accel_mps2  REAL NOT NULL,
    g_load                REAL NOT NULL,
    UNIQUE (scenario_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_actuator_scenario_seq
    ON actuator_commands(scenario_id, seq);
CREATE INDEX IF NOT EXISTS idx_actuator_abort
    ON actuator_commands(abort) WHERE abort <> 0;

/* Device link events (lidar/sonar/radar/esp32/arduino), signed frames. */
CREATE TABLE IF NOT EXISTS device_events (
    id            INTEGER PRIMARY KEY,
    scenario_id   INTEGER REFERENCES scenarios(id),
    timestamp_us  INTEGER NOT NULL,
    device        TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    range_m       REAL NOT NULL,
    mac_verified  INTEGER NOT NULL CHECK (mac_verified IN (0,1))
);
CREATE INDEX IF NOT EXISTS idx_device_events_scenario
    ON device_events(scenario_id, timestamp_us);

CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY,
    timestamp_us  INTEGER NOT NULL,
    actor         TEXT NOT NULL,          -- local tool name; no credentials stored
    action        TEXT NOT NULL,
    detail        TEXT NOT NULL DEFAULT ''
);
