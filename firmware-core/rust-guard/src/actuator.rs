//! actuator.rs - validation of the actuator command stream.
//!
//! The flight computer may *request* anything; this layer checks what was
//! actually logged. It enforces three classes of rule:
//!   1. schema bounds (generated from schemas/actuator.fields.json),
//!   2. physical rate limits between consecutive records,
//!   3. safety consistency: no motion while disarmed, abort implies
//!      throttle cut and recovery deployed, ABORT phase implies abort=1.
//!
//! A violation is an error, not a warning: an actuator log that claims
//! impossible behaviour is evidence of a bug or tampering.

use crate::generated_actuator::*;

#[derive(Debug)]
#[allow(dead_code)] // fields exist for logging/debugging even when unused
pub struct Command {
    pub timestamp_us: u64,
    pub seq: u64,
    pub phase: u32,
    pub mode: u32,
    pub armed: u32,
    pub abort: u32,
    pub throttle: f64,
    pub tvc_pitch: f64,
    pub tvc_yaw: f64,
    pub fin_roll: f64,
    pub parachute: f64,
    pub accel: f64,
    pub g_load: f64,
}

// Same values as HAL_ACT_MAX_THROTTLE_RATE_PCT_S / HAL_ACT_MAX_SERVO_RATE_DEG_S
// in firmware-core/c-hal/include/actuators.h (hard constants).
const MAX_THROTTLE_RATE_PCT_S: f64 = 150.0;
const MAX_SERVO_RATE_DEG_S: f64 = 90.0;

pub fn parse_record(f: &[&str]) -> Result<Command, String> {
    if f.len() != FIELD_COUNT {
        return Err(format!("field_count:{}!={}", f.len(), FIELD_COUNT));
    }
    let get = |idx: usize, name: &str| -> Result<f64, String> {
        f[idx]
            .trim()
            .parse::<f64>()
            .map_err(|_| format!("{name}:not_a_number"))
    };
    for &(name, idx, min, max) in FLOAT_FIELDS {
        let v = get(idx, name)?;
        if !v.is_finite() {
            return Err(format!("{name}:non_finite"));
        }
        if v < min || v > max {
            return Err(format!("{name}:out_of_range:{v}"));
        }
    }
    for &(name, idx, min, max) in INT_FIELDS {
        let v = get(idx, name)?;
        if v.fract() != 0.0 {
            return Err(format!("{name}:not_integer"));
        }
        if v < min as f64 || v > max as f64 {
            return Err(format!("{name}:out_of_range:{v}"));
        }
    }
    let ts = f[COL_TIMESTAMP_US]
        .trim()
        .parse::<u64>()
        .map_err(|_| "timestamp_not_u64".to_string())?;
    let seq = f[COL_SEQ]
        .trim()
        .parse::<u64>()
        .map_err(|_| "seq_not_u64".to_string())?;
    let cmd = Command {
        timestamp_us: ts,
        seq,
        phase: get(COL_FLIGHT_PHASE, "flight_phase")? as u32,
        mode: get(COL_GUIDANCE_MODE, "guidance_mode")? as u32,
        armed: get(COL_ARMED, "armed")? as u32,
        abort: get(COL_ABORT, "abort")? as u32,
        throttle: get(COL_THROTTLE_PCT, "throttle_pct")?,
        tvc_pitch: get(COL_TVC_PITCH_DEG, "tvc_pitch_deg")?,
        tvc_yaw: get(COL_TVC_YAW_DEG, "tvc_yaw_deg")?,
        fin_roll: get(COL_FIN_ROLL_DEG, "fin_roll_deg")?,
        parachute: get(COL_PARACHUTE_PCT, "parachute_pct")?,
        accel: get(COL_COMMANDED_ACCEL_MPS2, "commanded_accel_mps2")?,
        g_load: get(COL_G_LOAD, "g_load")?,
    };
    check_semantics(&cmd)?;
    Ok(cmd)
}

/// Rules that are not expressible as per-field bounds.
pub fn check_semantics(c: &Command) -> Result<(), String> {
    /* Abort outranks arming: recovery deployment is allowed (and
     * required) even when armed is 0 after an abort. */
    if c.abort == 1 {
        if c.throttle > 0.0 {
            return Err("abort_with_throttle".into());
        }
        if c.parachute < 100.0 {
            return Err("abort_without_recovery".into());
        }
    } else if c.armed == 0
        && (c.throttle > 0.0
            || c.tvc_pitch != 0.0
            || c.tvc_yaw != 0.0
            || c.fin_roll != 0.0
            || c.parachute > 0.0)
    {
        return Err("motion_while_disarmed".into());
    }
    if c.phase == 8 && c.abort != 1 {
        return Err("abort_phase_without_flag".into());
    }
    if c.mode == 4 && c.abort != 1 {
        return Err("abort_mode_without_flag".into());
    }
    Ok(())
}

/// Rate limits between consecutive commands (dt from timestamps).
pub fn check_rates(prev: &Command, cur: &Command) -> Result<(), String> {
    if cur.timestamp_us <= prev.timestamp_us {
        return Err("timestamp_not_monotonic".into());
    }
    let dt = (cur.timestamp_us - prev.timestamp_us) as f64 / 1e6;
    /* An abort is an emergency cut: it is deliberately not slew-limited.
     * Everything else must respect the actuator rates. */
    if cur.abort == 0 {
        if (cur.throttle - prev.throttle).abs() > MAX_THROTTLE_RATE_PCT_S * dt + 1e-6 {
            return Err("throttle_rate_exceeded".into());
        }
        for (name, a, b) in [
            ("tvc_pitch_deg", prev.tvc_pitch, cur.tvc_pitch),
            ("tvc_yaw_deg", prev.tvc_yaw, cur.tvc_yaw),
            ("fin_roll_deg", prev.fin_roll, cur.fin_roll),
        ] {
            if (b - a).abs() > MAX_SERVO_RATE_DEG_S * dt + 1e-6 {
                return Err(format!("{name}:rate_exceeded"));
            }
        }
    }
    // Recovery deployment is one-way: once out, never retracted in flight.
    if cur.parachute + 1e-9 < prev.parachute && prev.parachute >= 100.0 {
        return Err("parachute_retracted_in_flight".into());
    }
    Ok(())
}

pub struct Summary {
    pub rows: u64,
    pub errors: u64,
    pub first_error: Option<String>,
}

pub fn validate_document(text: &str) -> Summary {
    let mut s = Summary {
        rows: 0,
        errors: 0,
        first_error: None,
    };
    let mut lines = text.lines();
    let header = lines.next().unwrap_or("");
    if header.trim() != EXPECTED_HEADER {
        s.errors += 1;
        s.first_error = Some("header_mismatch".into());
    }
    let mut prev: Option<Command> = None;
    for (i, line) in lines.enumerate() {
        if line.trim().is_empty() {
            continue;
        }
        s.rows += 1;
        let fields: Vec<&str> = line.split(',').collect();
        match parse_record(&fields) {
            Ok(cur) => {
                if let Some(p) = &prev {
                    if cur.seq != p.seq + 1 {
                        s.errors += 1;
                        s.first_error
                            .get_or_insert_with(|| format!("line{}:seq_gap", i + 2));
                    }
                    if let Err(reason) = check_rates(p, &cur) {
                        s.errors += 1;
                        s.first_error
                            .get_or_insert_with(|| format!("line{}:{reason}", i + 2));
                    }
                }
                prev = Some(cur);
            }
            Err(reason) => {
                s.errors += 1;
                s.first_error
                    .get_or_insert_with(|| format!("line{}:{reason}", i + 2));
            }
        }
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(armed: u32, abort: u32, phase: u32, throttle: f64, chute: f64) -> String {
        format!("1000000,0,{phase},3,{armed},{abort},{throttle},0.0,0.0,0.0,{chute},9.8,2.0")
    }

    fn doc(body: &str) -> String {
        format!("{EXPECTED_HEADER}\n{body}")
    }

    #[test]
    fn accepts_disarmed_zeros() {
        let s = validate_document(&doc(&format!("{}\n", row(0, 0, 0, 0.0, 0.0))));
        assert_eq!(s.errors, 0, "{:?}", s.first_error);
    }

    #[test]
    fn rejects_motion_while_disarmed() {
        let s = validate_document(&doc(&format!("{}\n", row(0, 0, 0, 100.0, 0.0))));
        assert_eq!(s.errors, 1);
        assert!(s.first_error.unwrap().contains("motion_while_disarmed"));
    }

    #[test]
    fn rejects_abort_with_throttle() {
        let s = validate_document(&doc(&format!("{}\n", row(1, 1, 8, 100.0, 100.0))));
        assert_eq!(s.errors, 1);
        assert!(s.first_error.unwrap().contains("abort_with_throttle"));
    }

    #[test]
    fn accepts_abort_while_disarmed_with_chute() {
        let s = validate_document(&doc(&format!("{}\n", row(0, 1, 8, 0.0, 100.0))));
        assert_eq!(s.errors, 0, "{:?}", s.first_error);
    }

    #[test]
    fn accepts_abort_with_recovery() {
        let s = validate_document(&doc(&format!("{}\n", row(1, 1, 8, 0.0, 100.0))));
        assert_eq!(s.errors, 0, "{:?}", s.first_error);
    }

    #[test]
    fn rejects_abort_mode_without_flag() {
        let body = "1000000,0,0,4,0,0,0.0,0.0,0.0,0.0,0.0,9.8,2.0";
        let s = validate_document(&doc(&format!("{body}\n")));
        assert_eq!(s.errors, 1);
        assert!(s.first_error.unwrap().contains("abort_mode_without_flag"));
    }

    #[test]
    fn rejects_parachute_retraction() {
        let a = row(1, 0, 6, 0.0, 100.0);
        let b = "2000000,1,6,3,1,0,0.0,0.0,0.0,0.0,50.0,9.8,2.0";
        let s = validate_document(&doc(&format!("{a}\n{b}\n")));
        assert_eq!(s.errors, 1);
        assert!(s
            .first_error
            .unwrap()
            .contains("parachute_retracted_in_flight"));
    }

    #[test]
    fn rate_limit_matches_hal_hard_constants() {
        // 0.5 s apart: 100 % throttle is 200 %/s and exceeds the 150 %/s limit.
        let a = "1000000,0,2,3,1,0,0.0,0.0,0.0,0.0,0.0,9.8,2.0";
        let b = "1500000,1,2,3,1,0,100.0,0.0,0.0,0.0,0.0,9.8,2.0";
        let s = validate_document(&doc(&format!("{a}\n{b}\n")));
        assert_eq!(s.errors, 1);
        assert!(s.first_error.unwrap().contains("throttle_rate_exceeded"));
    }

    #[test]
    fn rejects_throttle_slew_spike() {
        let a = row(1, 0, 2, 0.0, 0.0);
        let b = "1000000,1,2,3,1,0,100.0,0.0,0.0,0.0,0.0,9.8,2.0";
        // Same timestamp => dt=0, which also fails monotonicity first.
        let s = validate_document(&doc(&format!("{a}\n{b}\n")));
        assert_eq!(s.errors, 1);
    }
}
