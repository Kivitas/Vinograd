//! audit.rs - tamper-evident hash chain over telemetry rows.
//!
//! Each entry commits to the SHA-256 of its row AND to the previous
//! entry's hash, so removing, reordering or editing any historical row
//! breaks verification at that index. This is audit logging, not a
//! blockchain: no consensus, no network, just an append-only proof that
//! history was not silently rewritten.

use crate::crypto::{from_hex, sha256, to_hex};

pub struct Entry {
    pub seq: u64,
    pub row_hash: [u8; 32],
    pub prev_hash: [u8; 32],
    pub hash: [u8; 32],
}

fn commit(seq: u64, row_hash: &[u8; 32], prev: &[u8; 32]) -> [u8; 32] {
    let mut buf = Vec::with_capacity(8 + 32 + 32);
    buf.extend_from_slice(&seq.to_le_bytes());
    buf.extend_from_slice(row_hash);
    buf.extend_from_slice(prev);
    sha256(&buf)
}

pub fn build(rows: &[String]) -> Vec<Entry> {
    let mut entries = Vec::with_capacity(rows.len());
    let mut prev = [0u8; 32];
    for (i, row) in rows.iter().enumerate() {
        let row_hash = sha256(row.as_bytes());
        let hash = commit(i as u64, &row_hash, &prev);
        entries.push(Entry {
            seq: i as u64,
            row_hash,
            prev_hash: prev,
            hash,
        });
        prev = hash;
    }
    entries
}

pub fn to_jsonl(entries: &[Entry]) -> String {
    let mut out = String::new();
    for e in entries {
        out.push_str(&format!(
            "{{\"seq\":{},\"row_hash\":\"{}\",\"prev_hash\":\"{}\",\"hash\":\"{}\"}}\n",
            e.seq,
            to_hex(&e.row_hash),
            to_hex(&e.prev_hash),
            to_hex(&e.hash)
        ));
    }
    out
}

/// Very small JSON field reader for our own generated lines.
fn field<'a>(line: &'a str, key: &str) -> Option<&'a str> {
    let needle = format!("\"{key}\":\"");
    let start = line.find(&needle)? + needle.len();
    let end = line[start..].find('"')? + start;
    Some(&line[start..end])
}

fn seq_field(line: &str) -> Option<u64> {
    let needle = "\"seq\":";
    let start = line.find(needle)? + needle.len();
    let end = line[start..]
        .find(|c: char| !c.is_ascii_digit())
        .map(|i| i + start)
        .unwrap_or(line.len());
    line[start..end].parse().ok()
}

/// Verify a chain. Returns the number of verified entries or the index
/// and reason of the first break.
pub fn verify(jsonl: &str) -> Result<usize, String> {
    let mut prev = [0u8; 32];
    let mut count = 0usize;
    for line in jsonl.lines() {
        if line.trim().is_empty() {
            continue;
        }
        let seq = seq_field(line).ok_or_else(|| format!("entry{count}:missing_seq"))?;
        if seq != count as u64 {
            return Err(format!("entry{count}:seq_out_of_order"));
        }
        let row_hash: [u8; 32] = from_hex(field(line, "row_hash").unwrap_or(""))
            .map_err(|_| format!("entry{count}:bad_row_hash"))?
            .try_into()
            .map_err(|_| format!("entry{count}:row_hash_length"))?;
        let claimed: [u8; 32] = from_hex(field(line, "hash").unwrap_or(""))
            .map_err(|_| format!("entry{count}:bad_hash"))?
            .try_into()
            .map_err(|_| format!("entry{count}:hash_length"))?;
        if row_hash == [0u8; 32] {
            return Err(format!("entry{count}:all_zero_row_hash"));
        }
        let expected = commit(seq, &row_hash, &prev);
        if expected != claimed {
            return Err(format!("entry{count}:chain_broken"));
        }
        prev = claimed;
        count += 1;
    }
    if count == 0 {
        return Err("empty_chain".into());
    }
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chain_roundtrip_verifies() {
        let rows = vec!["row0".to_string(), "row1".to_string(), "row2".to_string()];
        let entries = build(&rows);
        let jsonl = to_jsonl(&entries);
        assert_eq!(verify(&jsonl).unwrap(), 3);
    }

    #[test]
    fn tampered_chain_detected() {
        let rows = vec!["a".to_string(), "b".to_string(), "c".to_string()];
        let jsonl = to_jsonl(&build(&rows));
        let mut lines: Vec<String> = jsonl.lines().map(|s| s.to_string()).collect();
        // Flip one hex digit of the middle entry's row_hash.
        let pos = lines[1].find("row_hash\":\"").unwrap() + 11;
        let mut chars: Vec<char> = lines[1].chars().collect();
        chars[pos] = if chars[pos] == 'a' { 'b' } else { 'a' };
        lines[1] = chars.into_iter().collect();
        assert!(verify(&lines.join("\n")).is_err());
    }

    #[test]
    fn removed_entry_detected() {
        let rows = vec!["a".to_string(), "b".to_string(), "c".to_string()];
        let jsonl = to_jsonl(&build(&rows));
        let lines: Vec<&str> = jsonl.lines().collect();
        let spliced = format!("{}\n{}\n", lines[0], lines[2]);
        assert!(verify(&spliced).is_err());
    }
}
