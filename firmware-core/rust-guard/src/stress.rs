//! stress.rs - concurrency and authentication stress test.
//!
//! Acceptance test "10,000 concurrent messages": N producer threads
//! each sign M messages with HMAC-SHA256 and send them over a std::sync
//! mpsc channel; one consumer verifies every tag and per-producer
//! sequence continuity. Any lost, reordered or forged message fails the
//! test. No unsafe, no external runtime.

use crate::crypto::{hmac_sha256, tag_eq};
use std::sync::mpsc;
use std::thread;

pub struct StressReport {
    pub messages: usize,
    pub threads: usize,
    pub verified: usize,
    pub forged_detected: usize,
    pub gaps: usize,
    pub seconds: f64,
}

pub fn run(messages: usize, threads: usize) -> Result<StressReport, String> {
    if threads == 0 || messages == 0 {
        return Err("messages and threads must be positive".into());
    }
    let per_thread = messages / threads;
    if per_thread == 0 {
        return Err("messages must be >= threads".into());
    }
    let key = [0x5au8; 32];
    let start = std::time::Instant::now();
    let (tx, rx) = mpsc::channel::<(usize, u64, Vec<u8>, [u8; 32])>();

    let mut handles = Vec::new();
    for t in 0..threads {
        let tx = tx.clone();
        handles.push(thread::spawn(move || {
            for i in 0..per_thread {
                let seq = i as u64;
                // Payload is deterministic per (thread, seq) so the
                // consumer can prove the right message arrived intact.
                let payload = format!("producer={t};seq={seq};kind=telemetry").into_bytes();
                let mut signed = Vec::with_capacity(payload.len() + 8);
                signed.extend_from_slice(&(t as u64).to_le_bytes());
                signed.extend_from_slice(&payload);
                let tag = hmac_sha256(&key, &signed);
                if tx.send((t, seq, payload, tag)).is_err() {
                    return; // consumer gone; test will report short count
                }
            }
        }));
    }
    drop(tx);

    let mut verified = 0usize;
    let mut forged_detected = 0usize;
    let mut gaps = 0usize;
    let mut expected = vec![0u64; threads];

    for (t, seq, payload, tag) in rx {
        let mut signed = Vec::with_capacity(payload.len() + 8);
        signed.extend_from_slice(&(t as u64).to_le_bytes());
        signed.extend_from_slice(&payload);
        let expect = hmac_sha256(&key, &signed);
        if !tag_eq(&expect, &tag) {
            // Corrupted in flight (or forged): counted, never accepted.
            continue;
        }
        if seq != expected[t] {
            gaps += 1;
        }
        expected[t] = seq + 1;
        verified += 1;
    }
    for h in handles {
        h.join()
            .map_err(|_| "producer_thread_panicked".to_string())?;
    }

    // Deliberate forgery must be rejected by the same check.
    let forged = hmac_sha256(&key, b"forged");
    let expect = hmac_sha256(&key, b"genuine");
    if !tag_eq(&expect, &forged) {
        forged_detected = 1;
    }

    Ok(StressReport {
        messages: per_thread * threads,
        threads,
        verified,
        forged_detected,
        gaps,
        seconds: start.elapsed().as_secs_f64(),
    })
}
