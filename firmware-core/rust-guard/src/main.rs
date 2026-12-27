//! rust-guard - memory-safe security and validation core.
//!
//! Subcommands:
//!   validate <csv|-> [--strict]   schema/range/monotonic validation
//!   keygen --out PATH             generate a 32-byte key (0600, hex)
//!   seal --key K --in CSV --out TSE   AES-256-CTR + HMAC envelope
//!   open --key K --in TSE --out CSV   verify tag, then decrypt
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

fn random_nonce() -> [u8; 16] {
    // /dev/urandom is the only randomness source used outside tests.
    let mut nonce = [0u8; 16];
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
    let sealed = crypto::seal(&key, random_nonce(), &plaintext);
    let mut blob = Vec::with_capacity(4 + 1 + 16 + 4 + sealed.ciphertext.len() + 32);
    blob.extend_from_slice(crypto::ENVELOPE_MAGIC);
    blob.push(1);
    blob.extend_from_slice(&sealed.nonce);
    blob.extend_from_slice(&(sealed.ciphertext.len() as u32).to_le_bytes());
    blob.extend_from_slice(&sealed.ciphertext);
    blob.extend_from_slice(&sealed.tag);
    fs::write(&out_path, &blob).unwrap_or_else(|_| fail(2, "cannot_write_sealed"));
    println!(
        "{{\"sealed\":\"{}\",\"plaintext_bytes\":{},\"ciphertext_bytes\":{}}}",
        out_path,
        plaintext.len(),
        blob.len()
    );
    0
}

fn cmd_open(args: &[String]) -> i32 {
    let key_path = arg_value(args, "--key")
        .unwrap_or_else(|| fail(2, "usage:open --key K --in TSE --out CSV"));
    let in_path = arg_value(args, "--in").unwrap_or_else(|| fail(2, "missing --in"));
    let out_path = arg_value(args, "--out").unwrap_or_else(|| fail(2, "missing --out"));
    let key = load_key(&key_path);
    let blob = read_input(&in_path);
    if blob.len() < 4 + 1 + 16 + 4 + 32 || &blob[..4] != crypto::ENVELOPE_MAGIC {
        fail(2, "bad_envelope_magic");
    }
    if blob[4] != 1 {
        fail(2, "unsupported_envelope_version");
    }
    let mut nonce = [0u8; 16];
    nonce.copy_from_slice(&blob[5..21]);
    let len = u32::from_le_bytes([blob[21], blob[22], blob[23], blob[24]]) as usize;
    if blob.len() != 25 + len + 32 {
        fail(2, "bad_envelope_length");
    }
    let ciphertext = blob[25..25 + len].to_vec();
    let mut tag = [0u8; 32];
    tag.copy_from_slice(&blob[25 + len..]);
    let sealed = crypto::Sealed {
        nonce,
        ciphertext,
        tag,
    };
    match crypto::open(&key, &sealed) {
        Ok(plain) => {
            fs::write(&out_path, &plain).unwrap_or_else(|_| fail(2, "cannot_write_plaintext"));
            println!("{{\"opened\":\"{}\",\"bytes\":{}}}", out_path, plain.len());
            0
        }
        Err(_) => fail(3, "integrity_check_failed"),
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
