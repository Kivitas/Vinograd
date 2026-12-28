//! csvval.rs - strict, memory-safe validation of telemetry CSV.
//!
//! All column indexes and ranges come from generated_fields.rs, which
//! is generated from schemas/telemetry.fields.json. There are no
//! numeric literals for column positions anywhere in this file, so a
//! schema change cannot silently shift a validation check onto the
//! wrong column.

use crate::generated_fields::*;

#[derive(Debug)]
pub struct Record {
    pub timestamp_us: u64,
    pub seq: u64,
    pub floats: Vec<Option<f64>>,
    pub ints: Vec<Option<i64>>,
}

fn parse_f64(s: &str) -> Result<f64, String> {
    // Rust parses "nan"/"inf" successfully; finiteness is enforced in
    // validate() so corruption is reported, not silently accepted.
    s.trim()
        .parse::<f64>()
        .map_err(|_| format!("not_a_number:{s}"))
}

fn parse_i64(s: &str) -> Result<i64, String> {
    s.trim()
        .parse::<i64>()
        .map_err(|_| format!("not_an_integer:{s}"))
}

pub fn parse_record(f: &[&str]) -> Result<Record, String> {
    if f.len() != FIELD_COUNT {
        return Err(format!("field_count:{}!={}", f.len(), FIELD_COUNT));
    }
    let timestamp_us = f[COL_TIMESTAMP_US]
        .trim()
        .parse::<u64>()
        .map_err(|_| "timestamp_not_u64".to_string())?;
    let seq = f[COL_SEQ]
        .trim()
        .parse::<u64>()
        .map_err(|_| "seq_not_u64".to_string())?;

    let mut floats: Vec<Option<f64>> = vec![None; FIELD_COUNT];
    let mut ints: Vec<Option<i64>> = vec![None; FIELD_COUNT];
    for &(name, idx, _, _) in FLOAT_FIELDS {
        floats[idx] = Some(parse_f64(f[idx]).map_err(|e| format!("{name}:{e}"))?);
    }
    for &(name, idx, _, _) in INT_FIELDS {
        ints[idx] = Some(parse_i64(f[idx]).map_err(|e| format!("{name}:{e}"))?);
    }
    let rec = Record {
        timestamp_us,
        seq,
        floats,
        ints,
    };
    validate(&rec)?;
    Ok(rec)
}

/// Range/finiteness checks derived from the generated schema tables.
pub fn validate(r: &Record) -> Result<(), String> {
    for &(name, idx, min, max) in FLOAT_FIELDS {
        match r.floats[idx] {
            None => return Err(format!("{name}:missing")),
            Some(v) if !v.is_finite() => return Err(format!("{name}:non_finite")),
            Some(v) if v < min || v > max => return Err(format!("{name}:out_of_range:{v}")),
            Some(_) => {}
        }
    }
    for &(name, idx, min, max) in INT_FIELDS {
        match r.ints[idx] {
            None => return Err(format!("{name}:missing")),
            Some(v) if v < min || v > max => return Err(format!("{name}:out_of_range:{v}")),
            Some(_) => {}
        }
    }
    Ok(())
}

/// Operationally noteworthy but physically valid conditions.
pub fn warnings(r: &Record) -> u32 {
    let mut w = 0;
    if r.ints[COL_SATELLITES] == Some(0) {
        w += 1;
    }
    if r.floats[COL_GNSS_HDOP].unwrap_or(0.0) > 10.0 {
        w += 1;
    }
    if r.floats[COL_VIBRATION_MM_S].unwrap_or(0.0) > 10.0 {
        w += 1;
    }
    if r.ints[COL_FAULTS] != Some(0) {
        w += 1;
    }
    if r.floats[COL_BATTERY_PCT].unwrap_or(100.0) < 25.0 {
        w += 1;
    }
    if r.floats[COL_CPU_TEMP_C].unwrap_or(0.0) > 80.0 {
        w += 1;
    }
    if r.ints[COL_SYS_STATE] != Some(1) {
        w += 1; // anything other than NOMINAL
    }
    w
}

/// Validate a whole CSV document. Pure function: unit-testable without IO.
pub struct Summary {
    pub rows: u64,
    pub errors: u64,
    pub warnings: u32,
    pub first_error: Option<String>,
}

pub fn validate_document(text: &str) -> Summary {
    let mut summary = Summary {
        rows: 0,
        errors: 0,
        warnings: 0,
        first_error: None,
    };
    let mut lines = text.lines();
    let header = lines.next().unwrap_or("");
    if header.trim() != EXPECTED_HEADER {
        summary.errors += 1;
        summary.first_error = Some("header_mismatch".into());
    }
    let mut prev_ts: Option<u64> = None;
    let mut prev_seq: Option<u64> = None;
    for (i, line) in lines.enumerate() {
        if line.trim().is_empty() {
            continue;
        }
        summary.rows += 1;
        let fields: Vec<&str> = line.split(',').collect();
        match parse_record(&fields) {
            Ok(rec) => {
                let ts_regression = prev_ts.map(|p| rec.timestamp_us <= p).unwrap_or(false);
                // The first parsed row may start anywhere; after that,
                // sequence must increase by exactly one.
                let seq_gap = prev_seq.map(|p| rec.seq != p + 1).unwrap_or(false);
                if ts_regression || seq_gap {
                    summary.errors += 1;
                    if summary.first_error.is_none() {
                        summary.first_error = Some(format!(
                            "line{}:{}",
                            i + 2,
                            if ts_regression {
                                "timestamp_not_monotonic"
                            } else {
                                "seq_gap"
                            }
                        ));
                    }
                } else {
                    summary.warnings += warnings(&rec);
                }
                prev_ts = Some(rec.timestamp_us);
                prev_seq = Some(rec.seq);
            }
            Err(reason) => {
                summary.errors += 1;
                if summary.first_error.is_none() {
                    summary.first_error = Some(format!("line{}:{reason}", i + 2));
                }
            }
        }
    }
    summary
}

#[cfg(test)]
mod tests {
    use super::*;

    fn header() -> String {
        format!("{EXPECTED_HEADER}\n")
    }

    fn good_row() -> String {
        let mut v = vec!["0".to_string(); FIELD_COUNT];
        v[COL_TIMESTAMP_US] = "1000000".into();
        v[COL_SEQ] = "0".into();
        v[COL_LAT_DEG] = "37.7749".into();
        v[COL_LON_DEG] = "-122.4194".into();
        v[COL_ALTITUDE_M] = "120.0".into();
        v[COL_GNSS_HDOP] = "0.8".into();
        v[COL_SATELLITES] = "11".into();
        v[COL_ACCEL_X] = "0.0".into();
        v[COL_ACCEL_Y] = "0.1".into();
        v[COL_ACCEL_Z] = "9.8".into();
        v[COL_GYRO_X] = "0.0".into();
        v[COL_GYRO_Y] = "0.0".into();
        v[COL_GYRO_Z] = "1.0".into();
        v[COL_MAG_X] = "0.4".into();
        v[COL_MAG_Y] = "0.1".into();
        v[COL_MAG_Z] = "0.9".into();
        v[COL_TEMP_C] = "19.5".into();
        v[COL_PRESSURE_HPA] = "1005.0".into();
        v[COL_HUMIDITY_PCT] = "45.0".into();
        v[COL_VIBRATION_MM_S] = "1.3".into();
        v[COL_BATTERY_PCT] = "99.0".into();
        v[COL_BUS_VOLTAGE_V] = "27.9".into();
        v[COL_CPU_TEMP_C] = "45.0".into();
        v[COL_RAM_USED_PCT] = "30.0".into();
        v[COL_SYS_STATE] = "1".into();
        v[COL_FAULTS] = "0".into();
        v.join(",")
    }

    #[test]
    fn accepts_valid_document() {
        let doc = format!("{}{}\n", header(), good_row());
        let s = validate_document(&doc);
        assert_eq!(s.rows, 1);
        assert_eq!(s.errors, 0, "{:?}", s.first_error);
    }

    #[test]
    fn rejects_out_of_range_lat() {
        let bad = good_row().replace("37.7749", "1000.0");
        let doc = format!("{}{}\n", header(), bad);
        let s = validate_document(&doc);
        assert_eq!(s.errors, 1);
        assert!(s.first_error.unwrap().contains("lat_deg"));
    }

    #[test]
    fn rejects_nan() {
        let bad = good_row().replace(",0.0,0.1,9.8,", ",nan,0.1,9.8,");
        let s = validate_document(&format!("{}{}\n", header(), bad));
        assert_eq!(s.errors, 1);
    }

    #[test]
    fn detects_sequence_gap() {
        let mut second = good_row().replace("1000000", "1100000");
        second = second.replace(",0,37.7749", ",2,37.7749");
        let s = validate_document(&format!("{}{}\n{}\n", header(), good_row(), second));
        assert_eq!(s.errors, 1);
        assert!(s.first_error.unwrap().contains("seq_gap"));
    }
}

#[cfg(test)]
mod fuzz_smoke {
    use super::*;

    fn next(state: &mut u64) -> u64 {
        *state ^= *state << 13;
        *state ^= *state >> 7;
        *state ^= *state << 17;
        *state
    }

    #[test]
    fn random_documents_never_panic() {
        let alphabet: Vec<char> = "0123456789,-+.eE\n\r abcXYZ".chars().collect();
        let mut state: u64 = 0x1234_5678_9abc_def0;
        let header = format!("{}\n", crate::generated_fields::EXPECTED_HEADER);
        let mut document = String::new();
        for _ in 0..300 {
            document.clear();
            if next(&mut state) & 1 == 0 {
                document.push_str(&header);
            }
            let length = (next(&mut state) % 400) as usize;
            for _ in 0..length {
                let index = (next(&mut state) as usize) % alphabet.len();
                document.push(alphabet[index]);
            }
            let summary = validate_document(&document);
            assert!(summary.errors <= summary.rows.max(1) * 8 + 1);
        }
    }
}
