# Security architecture

## 1. What is protected

| Asset | Control |
|---|---|
| Telemetry at rest | ChaCha20-Poly1305 AEAD envelope (`rust-guard seal`, format version 2); legacy AES-256-CTR + HMAC-SHA256 (versions 0 and 1) is read-only and deprecated |
| Telemetry in transit (internal) | `TSF1` frames: version, sequence, HMAC tag |
| Message authenticity (frames, audit) | HMAC-SHA256, constant-time tag comparison |
| Historical integrity | SHA-256 hash chain (`audit` / `verify-audit`) |
| Operational actions | RBAC matrix + JSONL audit log (Java) |
| Supply chain | SBOM, one pinned Rust crate (`chacha20poly1305 = "=0.10.1"`) with a committed `Cargo.lock` and `deny.toml` policy, pinned npm lockfiles (host services and viewer build tooling), dependency audit |
| Secrets | none in the tree; keys generated with `keygen` (0600) or supplied by path (see section 4) |
| Physical actuator output | not compiled in the default build; opt-in hardware build needs `--hardware --ack` at a TTY and full interlocks (see [safety](safety.md)) |
| Offline bundle integrity | optional `files` SHA-256 map in `manifest.json`; the viewer shows an "Unverified" banner when checksums are absent or do not match (see [threat model](threat-model.md)) |
| Review location privacy | demo bundles use synthetic coordinates; `view --strip-location` removes the track (see [privacy](offline/privacy.md)) |

## 2. Cryptographic construction

### Envelope format version 2 (current, `rust-guard seal`)

```
master key (32 bytes, hex key file; never logged)
nonce = 12 random bytes from /dev/urandom, fresh per seal
aad   = "TSE1" || u8 version=2 || u32le ciphertext_len
ciphertext || tag[16] = ChaCha20-Poly1305(key=master, nonce, plaintext, aad)
blob = "TSE1" || u8 version=2 || nonce[12] || u32le ciphertext_len || ciphertext || tag[16]
```

The AEAD comes from the RustCrypto `chacha20poly1305` crate, pinned to
`=0.10.1` in `Cargo.toml` and locked in `Cargo.lock`. The version byte and
the length are part of the authenticated data, so editing either one fails
authentication; `rust-guard open` also rejects unknown version bytes with
exit code 2 before any decryption. A tampered nonce, ciphertext, tag or AAD
fails authentication and exits 3 (`integrity_check_failed`).

### Envelope format versions 1 and 0 (legacy, read-only)

```
enc_key = SHA256(master || "enc"), mac_key = SHA256(master || "mac")
ciphertext = AES-256-CTR(enc_key, nonce[0..12] || BE32(counter))
tag = HMAC-SHA256(mac_key, "TSE1" || u8 version || nonce[16] || u32le len || ciphertext)
blob = "TSE1" || u8 version(0 or 1) || nonce[16] || u32le len || ciphertext || tag[32]
```

`open` still reads these files so existing sealed telemetry is not lost. It
writes a `warning=deprecated_envelope_format ... reseal to upgrade` line to
stderr and adds `"deprecated_format":true` to its JSON result. Version 1 is
what 3.x wrote; version 0 names the same construction in older notes. Re-seal
with `rust-guard seal` to move to format version 2 (new key stream, 12-byte
nonce, authenticated length and version).

## 3. Correctness evidence

`cargo test` in `firmware-core/rust-guard` and `rust-guard selftest` cover:

- SHA-256: FIPS-180-4 `"abc"` and empty-string digests.
- HMAC-SHA256: RFC 4231 test case 1.
- AES-256: FIPS-197 single-block vector (legacy read path only).
- AEAD: RFC 8439 section 2.8.2 known-answer vector (key, nonce, AAD,
  plaintext, ciphertext and tag).
- Envelope v2: round-trip; wrong key, flipped ciphertext byte, flipped tag
  byte, truncated body, bad magic and unknown version all rejected; version
  byte edits to 0 or 1 are rejected and a downgraded AAD fails
  authentication.
- Envelope v1/v0: legacy blobs still open and are flagged deprecated; a
  legacy tag over a different version byte is rejected; tampering is
  rejected.
- Frames: round-trip, corruption, truncation, gap accounting.
- Validation: schema bounds, NaN/inf, monotonic timestamps, sequence gaps.

Run them: `cargo test --manifest-path firmware-core/rust-guard/Cargo.toml`
and `./build/bin/rust-guard selftest` -> `{"selftest":"passed"}`.

## 4. Key sources and handling

- `rust-guard keygen --out PATH` reads 32 bytes from `/dev/urandom` and
  writes the key as 64 lowercase hex characters to `PATH` with mode 0600.
  Refuse to proceed if `/dev/urandom` is unavailable (`no_urandom`).
- `seal` and `open` take exactly one key path with `--key PATH`. A missing
  or unreadable file exits 2 (`cannot_read_key_file`), non-hex content exits
  2 (`key_not_hex`), and a length other than 32 bytes exits 2
  (`key_must_be_32_bytes`). There is no default key, no key in the
  environment and no key in the repository; tests use fixed test keys only.
- Keep the key file off shared media and out of backups that hold the sealed
  telemetry. The tool never prints or logs key bytes.
- Nonces come from `/dev/urandom` for every `seal` call. Never reuse a
  (key, nonce) pair; with random 96-bit nonces the collision risk is
  negligible for the message counts this demonstrator seals.
- Not implemented: key rotation, key wrapping, HSM or smart-card storage,
  multi-recipient envelopes and key revocation. Losing the key file makes
  sealed files unrecoverable.

## 5. Explicit limitations

These are stated rather than hidden:

1. **Custom code is not side-channel hardened.** SHA-256, HMAC and the
   legacy AES-256-CTR used by frames, audit and legacy envelopes are
   straightforward implementations, not constant-time against cache-timing
   attackers. The AEAD path uses the RustCrypto crate; it has not been
   independently audited for this project.
2. **No TLS or mTLS in this slice.** TLS-protected and mutually
   authenticated transport is a deployment concern; the frame layer
   provides message-level integrity and identity only.
3. **No key rotation or HSM.** One key file per deployment path (section 4).
4. **Local RBAC only.** No identity provider; roles are session inputs.
5. **Broker security not exercised.** Kafka/MQTT ACLs and Redis auth are
   out of scope because those adapters are not implemented.
6. **No claims about real-world telemetry.** Everything protected here is
   simulated data; no operational secrets exist in this repository.

## 6. Verified audit behaviour

- Any single byte changed in a sealed blob → `open` exits 3 for format 2,
  and for legacy versions 0 and 1. An unknown version byte or a truncated
  blob exits 2.
- Any edited, removed or reordered audit entry → `verify-audit` exits 3
  with the failing index.
- Any frame tag mismatch, truncation, version change, gap or duplicate →
  explicit error; the receiver counts gaps (`Receiver::gaps`).
