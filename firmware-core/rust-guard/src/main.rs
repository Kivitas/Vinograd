//! rust-guard - memory-safe security and validation core.
//!
//! Subcommands:
//!   validate <csv|-> [--strict]   schema/range/monotonic validation
//!   keygen --out PATH             generate a 32-byte key (0600, hex)
//!   seal --key K --in CSV --out TSE   ChaCha20-Poly1305 envelope (format 2)
//!   open --key K --in TSE --out CSV   authenticate then decrypt (legacy 0/1 read-only)
//!   audit --in CSV --out JSONL        build tamper-evident hash chain
//!   verify-audit <JSONL>              verify a chain
//!   stress [--messages N --threads T] concurrent authenticated messaging
//!   selftest                          crypto/frame/validation self tests
//!
//! Std-only, no unsafe. This is the trust boundary: the C/C++ engine
//! emits, this crate verifies before storage or analytics.

// PR 11 hardening left actuator, crypto and frames untouched (owned
// elsewhere). The allows below name only the lints those files fail
// today, and rustfmt skips them, so `make rust-lint` gates every other
// file and any new lint in these three. Remove both once they are fixed.
#[rustfmt::skip]
#[allow(clippy::collapsible_if)]
mod actuator;
mod audit;
#[rustfmt::skip]
#[allow(clippy::manual_repeat_n, clippy::manual_is_multiple_of)]
mod crypto;
mod csvval;
#[rustfmt::skip]
#[allow(clippy::manual_inspect)]
mod frames;
mod generated_actuator;
mod generated_fields;
mod stress;

use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::process::exit;

// Bounded so a runaway file cannot exhaust memory. 1 GiB covers a 24-hour
// 29-field stream (~261 MB); anything larger should be validated in
// chunks by a caller that streams records.
const MAX_INPUT_BYTES: u64 = 1024 * 1024 * 1024;

fn fail(code: i32, message: &str) -> ! {
    eprintln!("{{\"error\":\"{}\"}}", message.replace('"', "'"));
    exit(code);
}

fn read_input(path: &str) -> Vec<u8> {
    if path == "-" {
        let mut buf = Vec::new();
        io::stdin().take(MAX_INPUT_BYTES).read_to_end(&mut buf).ok();
        return buf;
    }
    match fs::metadata(path) {
        Ok(m) if m.len() > MAX_INPUT_BYTES => fail(2, "input_too_large"),
        Ok(_) => {}
        Err(_) => fail(2, "cannot_stat_input"),
    }
    fs::read(path).unwrap_or_else(|_| fail(2, "cannot_read_input"))
}

fn arg_value(args: &[String], flag: &str) -> Option<String> {
    args.iter()
        .position(|a| a.as_str() == flag)
        .and_then(|i| args.get(i + 1))
        .cloned()
}

fn load_key(path: &str) -> [u8; 32] {
    let text = fs::read_to_string(path).unwrap_or_else(|_| fail(2, "cannot_read_key_file"));
    let bytes = crypto::from_hex(&text).unwrap_or_else(|_| fail(2, "key_not_hex"));
    if bytes.len() != 32 {
        fail(2, "key_must_be_32_bytes");
    }
    let mut key = [0u8; 32];
    key.copy_from_slice(&bytes);
    key
}

fn random_nonce() -> [u8; crypto::AEAD_NONCE_LEN] {
    // /dev/urandom is the only randomness source used outside tests.
    let mut nonce = [0u8; crypto::AEAD_NONCE_LEN];
    let mut f = fs::File::open("/dev/urandom").unwrap_or_else(|_| fail(2, "no_urandom"));
    f.read_exact(&mut nonce)
        .unwrap_or_else(|_| fail(2, "urandom_short_read"));
    nonce
}

fn cmd_validate(args: &[String]) -> i32 {
    let strict = args.iter().any(|a| a.as_str() == "--strict");
    let path = args
        .iter()
        .skip(2)
        .find(|a| a.as_str() != "--strict")
        .cloned()
        .unwrap_or_else(|| "-".to_string());
    let bytes = read_input(&path);
    let text = String::from_utf8_lossy(&bytes);
    let summary = csvval::validate_document(&text);
    println!(
        "{{\"rows\":{},\"errors\":{},\"warnings\":{},\"first_error\":{}}}",
        summary.rows,
        summary.errors,
        summary.warnings,
        summary
            .first_error
            .map(|e| format!("\"{}\"", e.replace('"', "'")))
            .unwrap_or_else(|| "null".into())
    );
    if strict && summary.errors > 0 {
        1
    } else {
        0
    }
}

fn cmd_validate_actuator(args: &[String]) -> i32 {
    let strict = args.iter().any(|a| a.as_str() == "--strict");
    let path = args
        .iter()
        .skip(2)
        .find(|a| a.as_str() != "--strict")
        .cloned()
        .unwrap_or_else(|| "-".to_string());
    let text = String::from_utf8_lossy(&read_input(&path)).to_string();
    let s = actuator::validate_document(&text);
    println!(
        "{{\"stream\":\"actuator\",\"rows\":{},\"errors\":{},\"first_error\":{}}}",
        s.rows,
        s.errors,
        s.first_error
            .map(|e| format!("\"{}\"", e.replace('"', "'")))
            .unwrap_or_else(|| "null".into())
    );
    if strict && s.errors > 0 {
        1
    } else {
        0
    }
}

fn cmd_keygen(args: &[String]) -> i32 {
    let out = arg_value(args, "--out").unwrap_or_else(|| fail(2, "usage:keygen --out PATH"));
    let mut key = [0u8; 32];
    let mut f = fs::File::open("/dev/urandom").unwrap_or_else(|_| fail(2, "no_urandom"));
    f.read_exact(&mut key)
        .unwrap_or_else(|_| fail(2, "urandom_short_read"));
    let mut file = fs::File::create(&out).unwrap_or_else(|_| fail(2, "cannot_create_key"));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = file.set_permissions(fs::Permissions::from_mode(0o600));
    }
    file.write_all(crypto::to_hex(&key).as_bytes())
        .unwrap_or_else(|_| fail(2, "cannot_write_key"));
    println!("{{\"key\":\"{}\",\"bytes\":32,\"mode\":\"0600\"}}", out);
    0
}

fn cmd_seal(args: &[String]) -> i32 {
    let key_path = arg_value(args, "--key")
        .unwrap_or_else(|| fail(2, "usage:seal --key K --in CSV --out TSE"));
    let in_path = arg_value(args, "--in").unwrap_or_else(|| fail(2, "missing --in"));
    let out_path = arg_value(args, "--out").unwrap_or_else(|| fail(2, "missing --out"));
    let key = load_key(&key_path);
    let plaintext = read_input(&in_path);
    let sealed = crypto::seal_aead(&key, random_nonce(), &plaintext)
        .unwrap_or_else(|_| fail(2, "seal_failed"));
    let mut blob = Vec::with_capacity(
        4 + 1 + crypto::AEAD_NONCE_LEN + 4 + sealed.ciphertext.len() + crypto::AEAD_TAG_LEN,
    );
    blob.extend_from_slice(crypto::ENVELOPE_MAGIC);
    blob.push(crypto::ENVELOPE_VERSION_AEAD);
    blob.extend_from_slice(&sealed.nonce);
    blob.extend_from_slice(&(sealed.ciphertext.len() as u32).to_le_bytes());
    blob.extend_from_slice(&sealed.ciphertext);
    blob.extend_from_slice(&sealed.tag);
    fs::write(&out_path, &blob).unwrap_or_else(|_| fail(2, "cannot_write_sealed"));
    println!(
        "{{\"sealed\":\"{}\",\"plaintext_bytes\":{},\"ciphertext_bytes\":{},\"envelope\":\"chacha20poly1305\",\"version\":2}}",
        out_path,
        plaintext.len(),
        blob.len()
    );
    0
}

/// Decode an envelope. Returns (plaintext, used_legacy_format).
/// Errors map to the CLI exit code: "integrity_check_failed" is exit 3,
/// every structural error is exit 2.
fn decode_envelope(key: &[u8; 32], blob: &[u8]) -> Result<(Vec<u8>, bool), &'static str> {
    if blob.len() < 4 + 1 + 4 + crypto::AEAD_TAG_LEN || &blob[..4] != crypto::ENVELOPE_MAGIC {
        return Err("bad_envelope_magic");
    }
    match blob[4] {
        crypto::ENVELOPE_VERSION_AEAD => {
            let len_offset = 5 + crypto::AEAD_NONCE_LEN;
            let header = len_offset + 4;
            if blob.len() < header + crypto::AEAD_TAG_LEN {
                return Err("bad_envelope_length");
            }
            let mut nonce = [0u8; crypto::AEAD_NONCE_LEN];
            nonce.copy_from_slice(&blob[5..len_offset]);
            let len = u32::from_le_bytes([
                blob[len_offset],
                blob[len_offset + 1],
                blob[len_offset + 2],
                blob[len_offset + 3],
            ]) as usize;
            if blob.len() != header + len + crypto::AEAD_TAG_LEN {
                return Err("bad_envelope_length");
            }
            let mut tag = [0u8; crypto::AEAD_TAG_LEN];
            tag.copy_from_slice(&blob[header + len..]);
            let sealed = crypto::SealedAead {
                nonce,
                ciphertext: blob[header..header + len].to_vec(),
                tag,
            };
            crypto::open_aead(key, &sealed)
                .map(|plain| (plain, false))
                .map_err(|_| "integrity_check_failed")
        }
        version @ (0 | crypto::ENVELOPE_VERSION_LEGACY) => {
            let header = 4 + 1 + 16 + 4;
            if blob.len() < header + 32 {
                return Err("bad_envelope_length");
            }
            let mut nonce = [0u8; 16];
            nonce.copy_from_slice(&blob[5..21]);
            let len = u32::from_le_bytes([blob[21], blob[22], blob[23], blob[24]]) as usize;
            if blob.len() != header + len + 32 {
                return Err("bad_envelope_length");
            }
            let mut tag = [0u8; 32];
            tag.copy_from_slice(&blob[header + len..]);
            let sealed = crypto::Sealed {
                nonce,
                ciphertext: blob[header..header + len].to_vec(),
                tag,
            };
            crypto::legacy_open(key, &sealed, version)
                .map(|plain| (plain, true))
                .map_err(|_| "integrity_check_failed")
        }
        _ => Err("unsupported_envelope_version"),
    }
}

fn cmd_open(args: &[String]) -> i32 {
    let key_path = arg_value(args, "--key")
        .unwrap_or_else(|| fail(2, "usage:open --key K --in TSE --out CSV"));
    let in_path = arg_value(args, "--in").unwrap_or_else(|| fail(2, "missing --in"));
    let out_path = arg_value(args, "--out").unwrap_or_else(|| fail(2, "missing --out"));
    let key = load_key(&key_path);
    let blob = read_input(&in_path);
    match decode_envelope(&key, &blob) {
        Ok((plain, legacy)) => {
            fs::write(&out_path, &plain).unwrap_or_else(|_| fail(2, "cannot_write_plaintext"));
            if legacy {
                eprintln!(
                    "warning=deprecated_envelope_format read-only AES-256-CTR+HMAC; reseal to upgrade to format 2"
                );
                println!(
                    "{{\"opened\":\"{}\",\"bytes\":{},\"deprecated_format\":true}}",
                    out_path,
                    plain.len()
                );
            } else {
                println!(
                    "{{\"opened\":\"{}\",\"bytes\":{},\"envelope\":\"chacha20poly1305\"}}",
                    out_path,
                    plain.len()
                );
            }
            0
        }
        Err("integrity_check_failed") => fail(3, "integrity_check_failed"),
        Err(other) => fail(2, other),
    }
}

fn cmd_audit(args: &[String]) -> i32 {
    let in_path =
        arg_value(args, "--in").unwrap_or_else(|| fail(2, "usage:audit --in CSV [--out JSONL]"));
    let out_path = arg_value(args, "--out");
    let text = String::from_utf8_lossy(&read_input(&in_path)).to_string();
    let rows: Vec<String> = text.lines().skip(1).map(|s| s.to_string()).collect();
    let entries = audit::build(&rows);
    let jsonl = audit::to_jsonl(&entries);
    match out_path {
        Some(p) => {
            fs::write(&p, &jsonl).unwrap_or_else(|_| fail(2, "cannot_write_audit"));
            println!("{{\"audit\":\"{}\",\"entries\":{}}}", p, entries.len());
        }
        None => {
            print!("{jsonl}");
            println!(
                "{{\"entries\":{},\"head\":\"{}\"}}",
                entries.len(),
                crypto::to_hex(entries.last().map(|e| &e.hash).unwrap_or(&[0u8; 32]))
            );
        }
    }
    0
}

fn cmd_verify_audit(args: &[String]) -> i32 {
    let path = args
        .get(2)
        .cloned()
        .unwrap_or_else(|| fail(2, "usage:verify-audit JSONL"));
    let text = String::from_utf8_lossy(&read_input(&path)).to_string();
    match audit::verify(&text) {
        Ok(n) => {
            println!("{{\"audit\":\"verified\",\"entries\":{n}}}");
            0
        }
        Err(reason) => {
            println!("{{\"audit\":\"broken\",\"reason\":\"{reason}\"}}");
            3
        }
    }
}

fn cmd_stress(args: &[String]) -> i32 {
    let messages = arg_value(args, "--messages")
        .and_then(|v| v.parse().ok())
        .unwrap_or(10_000usize);
    let threads = arg_value(args, "--threads")
        .and_then(|v| v.parse().ok())
        .unwrap_or(4usize);
    match stress::run(messages, threads) {
        Ok(r) => {
            let ok = r.verified == r.messages && r.gaps == 0 && r.forged_detected == 1;
            println!(
                "{{\"messages\":{},\"threads\":{},\"verified\":{},\"gaps\":{},\"forged_detected\":{},\
                 \"seconds\":{:.4},\"messages_per_second\":{:.1},\"ok\":{}}}",
                r.messages, r.threads, r.verified, r.gaps, r.forged_detected,
                r.seconds, r.messages as f64 / r.seconds.max(1e-9), ok
            );
            if ok {
                0
            } else {
                3
            }
        }
        Err(e) => {
            println!("{{\"error\":\"{e}\"}}");
            2
        }
    }
}

fn cmd_selftest() -> i32 {
    let mut failures = crypto::selftest();
    failures.extend(frames::selftest());
    // Validation-level checks are also covered by #[test], but a
    // binary-level selftest is what runs on a sealed target.
    let doc = format!(
        "{}\n1000000,0,37.7,-122.4,120,0.8,11,0.1,0.2,9.8,0.1,0.1,1.0,0.4,0.1,0.9,19,1005,45,1.2,99,27.9,45,30,120,12,380,0,0,0,0,22.0,0.07,100,1,0\n",
        generated_fields::EXPECTED_HEADER
    );
    let summary = csvval::validate_document(&doc);
    if summary.errors != 0 {
        failures.push(format!(
            "validation_rejects_good_row:{}",
            summary.first_error.unwrap_or_default()
        ));
    }
    if failures.is_empty() {
        println!("{{\"selftest\":\"passed\"}}");
        0
    } else {
        println!("{{\"selftest\":\"failed\",\"failures\":{:?}}}", failures);
        3
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        fail(
            2,
            "usage:rust-guard validate|keygen|seal|open|audit|verify-audit|stress|selftest",
        );
    }
    let code = match args[1].as_str() {
        "validate" => cmd_validate(&args),
        "validate-actuator" => cmd_validate_actuator(&args),
        "keygen" => cmd_keygen(&args),
        "seal" => cmd_seal(&args),
        "open" => cmd_open(&args),
        "audit" => cmd_audit(&args),
        "verify-audit" => cmd_verify_audit(&args),
        "stress" => cmd_stress(&args),
        "selftest" => cmd_selftest(),
        other => fail(2, &format!("unknown_subcommand:{other}")),
    };
    exit(code);
}

#[cfg(test)]
mod tests {
    use super::*;

    const KEY: [u8; 32] = [0x24u8; 32];

    fn aead_blob(plaintext: &[u8]) -> Vec<u8> {
        let sealed =
            crypto::seal_aead(&KEY, [6u8; crypto::AEAD_NONCE_LEN], plaintext).expect("seal");
        let mut blob = Vec::new();
        blob.extend_from_slice(crypto::ENVELOPE_MAGIC);
        blob.push(crypto::ENVELOPE_VERSION_AEAD);
        blob.extend_from_slice(&sealed.nonce);
        blob.extend_from_slice(&(sealed.ciphertext.len() as u32).to_le_bytes());
        blob.extend_from_slice(&sealed.ciphertext);
        blob.extend_from_slice(&sealed.tag);
        blob
    }

    fn legacy_blob(plaintext: &[u8], version: u8) -> Vec<u8> {
        let sealed = crypto::legacy_seal_version(&KEY, [4u8; 16], plaintext, version);
        let mut blob = Vec::new();
        blob.extend_from_slice(crypto::ENVELOPE_MAGIC);
        blob.push(version);
        blob.extend_from_slice(&sealed.nonce);
        blob.extend_from_slice(&(sealed.ciphertext.len() as u32).to_le_bytes());
        blob.extend_from_slice(&sealed.ciphertext);
        blob.extend_from_slice(&sealed.tag);
        blob
    }

    #[test]
    fn aead_envelope_roundtrip() {
        let blob = aead_blob(b"telemetry,1,2,3\n");
        assert_eq!(blob[4], crypto::ENVELOPE_VERSION_AEAD);
        let (plain, legacy) = decode_envelope(&KEY, &blob).expect("decode");
        assert_eq!(plain, b"telemetry,1,2,3\n");
        assert!(!legacy);
    }

    #[test]
    fn aead_tamper_and_version_edits_are_rejected() {
        let blob = aead_blob(b"telemetry");
        // Flip one ciphertext byte.
        let mut bad = blob.clone();
        let cipher_index = 5 + crypto::AEAD_NONCE_LEN + 4;
        bad[cipher_index] ^= 0x01;
        assert!(decode_envelope(&KEY, &bad).is_err());
        // Flip one tag byte.
        let mut bad_tag = blob.clone();
        let last = bad_tag.len() - 1;
        bad_tag[last] ^= 0x01;
        assert_eq!(
            decode_envelope(&KEY, &bad_tag),
            Err("integrity_check_failed")
        );
        // Wrong key.
        assert_eq!(
            decode_envelope(&[0u8; 32], &blob),
            Err("integrity_check_failed")
        );
        // Version byte edit to an unknown version.
        let mut unknown = blob.clone();
        unknown[4] = 9;
        assert_eq!(
            decode_envelope(&KEY, &unknown),
            Err("unsupported_envelope_version")
        );
        // Version byte downgrade to a legacy version is never accepted.
        for version in [0u8, crypto::ENVELOPE_VERSION_LEGACY] {
            let mut downgraded = blob.clone();
            downgraded[4] = version;
            assert!(decode_envelope(&KEY, &downgraded).is_err());
        }
        // Bad magic and truncated bodies.
        let mut bad_magic = blob.clone();
        bad_magic[0] = b'X';
        assert_eq!(decode_envelope(&KEY, &bad_magic), Err("bad_envelope_magic"));
        assert_eq!(
            decode_envelope(&KEY, &blob[..20]),
            Err("bad_envelope_magic")
        );
        assert_eq!(
            decode_envelope(&KEY, &blob[..blob.len() - 1]),
            Err("bad_envelope_length")
        );
    }

    #[test]
    fn legacy_envelopes_remain_readable_and_are_flagged() {
        for version in [0u8, crypto::ENVELOPE_VERSION_LEGACY] {
            let blob = legacy_blob(b"old sealed telemetry", version);
            let (plain, legacy) = decode_envelope(&KEY, &blob).expect("legacy decode");
            assert_eq!(plain, b"old sealed telemetry");
            assert!(legacy);
        }
        let mut tampered = legacy_blob(b"old sealed telemetry", 1);
        tampered[30] ^= 0x01;
        assert_eq!(
            decode_envelope(&KEY, &tampered),
            Err("integrity_check_failed")
        );
    }
}
