//! frames.rs - authenticated transport framing with failure detection.
//!
//! Models what an internal message bus must do: every frame carries a
//! schema version, a monotonic sequence number and an HMAC-SHA256 tag.
//! A dropped frame shows up as a sequence gap, a corrupted frame as a
//! tag mismatch - never as silently accepted bad data. This is the
//! validation layer a real MQTT/gRPC/ZeroMQ adapter must reuse; it does
//! not pretend to be a broker.

use crate::crypto::{derive_keys, hmac_sha256, tag_eq};

pub const MAGIC: &[u8; 4] = b"TSF1";
pub const SCHEMA_VERSION: u16 = 2;
const HEADER_LEN: usize = 4 + 2 + 8 + 4;
const TAG_LEN: usize = 32;

#[derive(Debug, PartialEq)]
pub enum FrameError {
    Malformed(&'static str),
    BadTag,
    Magic,
    Version(u16),
}

#[derive(Debug, Clone)]
pub struct Frame {
    pub schema_version: u16,
    pub seq: u64,
    pub payload: Vec<u8>,
}

pub fn encode(master: &[u8; 32], seq: u64, payload: &[u8]) -> Vec<u8> {
    let (_, mac_key) = derive_keys(master);
    let mut out = Vec::with_capacity(HEADER_LEN + payload.len() + TAG_LEN);
    out.extend_from_slice(MAGIC);
    out.extend_from_slice(&SCHEMA_VERSION.to_le_bytes());
    out.extend_from_slice(&seq.to_le_bytes());
    out.extend_from_slice(&(payload.len() as u32).to_le_bytes());
    out.extend_from_slice(payload);
    let tag = hmac_sha256(&mac_key, &out);
    out.extend_from_slice(&tag);
    out
}

pub fn decode(master: &[u8; 32], bytes: &[u8]) -> Result<Frame, FrameError> {
    if bytes.len() < HEADER_LEN + TAG_LEN {
        return Err(FrameError::Malformed("too_short"));
    }
    if &bytes[..4] != MAGIC {
        return Err(FrameError::Magic);
    }
    let version = u16::from_le_bytes([bytes[4], bytes[5]]);
    if version != SCHEMA_VERSION {
        return Err(FrameError::Version(version));
    }
    let seq = u64::from_le_bytes(
        bytes[6..14]
            .try_into()
            .map_err(|_| FrameError::Malformed("seq"))?,
    );
    let len = u32::from_le_bytes(
        bytes[14..18]
            .try_into()
            .map_err(|_| FrameError::Malformed("len"))?,
    ) as usize;
    if bytes.len() != HEADER_LEN + len + TAG_LEN {
        return Err(FrameError::Malformed("length_mismatch"));
    }
    let (signed, tag) = bytes.split_at(HEADER_LEN + len);
    let (_, mac_key) = derive_keys(master);
    let expect = hmac_sha256(&mac_key, signed);
    if !tag_eq(&expect, tag) {
        return Err(FrameError::BadTag);
    }
    Ok(Frame {
        schema_version: version,
        seq,
        payload: signed[HEADER_LEN..].to_vec(),
    })
}

/// Receiver-side continuity check: gaps and replays are explicit errors.
#[derive(Default)]
pub struct Receiver {
    last_seq: Option<u64>,
    pub gaps: u64,
    pub duplicates: u64,
}

impl Receiver {
    pub fn accept(&mut self, frame: &Frame) -> Result<(), String> {
        match self.last_seq {
            None => Ok(()),
            Some(prev) if frame.seq == prev + 1 => Ok(()),
            Some(prev) if frame.seq > prev + 1 => {
                self.gaps += 1;
                Err(format!("gap:expected:{}:got:{}", prev + 1, frame.seq))
            }
            Some(_) => {
                self.duplicates += 1;
                Err("duplicate_or_replay".into())
            }
        }
        .inspect(|_| {
            self.last_seq = Some(frame.seq);
        })
    }
}

pub fn selftest() -> Vec<String> {
    let mut failures = Vec::new();
    let key = [3u8; 32];

    let frame = encode(&key, 1, b"{\"msg\":\"ping\"}");
    match decode(&key, &frame) {
        Ok(f)
            if f.seq == 1
                && f.schema_version == SCHEMA_VERSION
                && f.payload == b"{\"msg\":\"ping\"}" => {}
        _ => failures.push("frame_roundtrip".into()),
    }

    let mut corrupted = frame.clone();
    let last = corrupted.len() - 1;
    corrupted[last] ^= 0x01;
    if !matches!(decode(&key, &corrupted), Err(FrameError::BadTag)) {
        failures.push("frame_accepts_corruption".into());
    }

    let mut truncated = frame.clone();
    truncated.truncate(frame.len() - 5);
    if !matches!(decode(&key, &truncated), Err(FrameError::Malformed(_))) {
        failures.push("frame_accepts_truncation".into());
    }

    let mut rx = Receiver::default();
    let _ = rx.accept(&decode(&key, &encode(&key, 1, b"a")).unwrap());
    if rx
        .accept(&decode(&key, &encode(&key, 3, b"c")).unwrap())
        .is_ok()
    {
        failures.push("receiver_ignores_gap".into());
    }
    if rx.gaps != 1 {
        failures.push("receiver_gap_not_counted".into());
    }

    failures
}

#[cfg(test)]
mod tests {
    use super::*;

    fn next(state: &mut u64) -> u64 {
        *state ^= *state << 13;
        *state ^= *state >> 7;
        *state ^= *state << 17;
        *state
    }

    #[test]
    fn decode_never_panics_on_arbitrary_bytes() {
        let master = [0x11u8; 32];
        let valid = encode(&master, 1, b"payload");
        let mut state: u64 = 0x9e37_79b9_7f4a_7c15;
        for length in 0..=valid.len() + 8 {
            for _ in 0..150 {
                let mut bytes = vec![0u8; length];
                for byte in bytes.iter_mut() {
                    *byte = (next(&mut state) & 0xff) as u8;
                }
                assert!(decode(&master, &bytes).is_err());
            }
        }
        for _ in 0..500 {
            let mut bytes = valid.clone();
            let index = (next(&mut state) as usize) % bytes.len();
            bytes[index] ^= (next(&mut state) as u8) | 1;
            let _ = decode(&master, &bytes);
        }
        assert_eq!(decode(&master, &valid).expect("valid frame").seq, 1);
    }
}
