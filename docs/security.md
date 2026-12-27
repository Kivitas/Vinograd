# Security architecture

## 1. What is protected

| Asset | Control |
|---|---|
| Telemetry at rest | AES-256-CTR + HMAC-SHA256 envelope (`rust-guard seal`) |
| Telemetry in transit (internal) | `TSF1` frames: version, sequence, HMAC tag |
| Message authenticity | HMAC-SHA256, constant-time tag comparison |
| Historical integrity | SHA-256 hash chain (`audit` / `verify-audit`) |
| Operational actions | RBAC matrix + JSONL audit log (Java) |
| Supply chain | SBOM, zero-Rust-crate policy, pinned npm lock, dependency audit |
| Secrets | none in the tree; keys generated with `keygen` (0600) or supplied by path |
| Physical actuator output | not compiled in the default build; opt-in hardware build needs `--hardware --ack` at a TTY and full interlocks (see [safety](safety.md)) |
| Offline bundle integrity | optional `files` SHA-256 map in `manifest.json`; the viewer shows an "Unverified" banner when checksums are absent or do not match (see [threat model](threat-model.md)) |
| Review location privacy | demo bundles use synthetic coordinates; `view --strip-location` removes the track (see [privacy](offline/privacy.md)) |

## 2. Cryptographic construction

```
master key (32 bytes, from file; never logged)
   enc_key = SHA256(master || "enc")
   mac_key = SHA256(master || "mac")
ciphertext = AES-256-CTR(enc_key, nonce)      nonce: 96-bit random + BE32 counter
tag        = HMAC-SHA256(mac_key, magic || version || nonce || len || ciphertext)
```

Encrypt-then-MAC, so a tampered ciphertext is rejected *before* it is
decrypted. Tags are compared in constant time.

## 3. Correctness evidence

The primitives are implemented in std-only Rust (no crates, for offline
and air-gapped build environments) and verified against published vectors
in `rust-guard selftest`:

- SHA-256: FIPS-180-4 `"abc"` and empty-string digests.
- HMAC-SHA256: RFC 4231 test case 1.
- AES-256: FIPS-197 single-block vector.
- Envelope: round-trip plus tamper rejection.
- Frames: round-trip, corruption, truncation, gap accounting.
- Validation: schema bounds, NaN/inf, monotonic timestamps, sequence gaps.

Run it: `./build/bin/rust-guard selftest` → `{"selftest":"passed"}`.

## 4. Explicit limitations

These are stated rather than hidden:

1. **Not side-channel hardened.** Table-based AES and a straightforward
   SHA-256 are not constant-time against cache-timing attackers. The
   envelope interface is designed so a vetted library can replace the
   implementation without touching callers.
2. **No TLS or mTLS in this slice.** TLS-protected and mutually
   authenticated transport is a deployment concern; the frame layer
   provides message-level integrity and identity only.
3. **No key rotation or HSM.** One master key per deployment path.
4. **Local RBAC only.** No identity provider; roles are session inputs.
5. **Broker security not exercised.** Kafka/MQTT ACLs and Redis auth are
   out of scope because those adapters are not implemented.
6. **No claims about real-world telemetry.** Everything protected here is
   simulated data; no operational secrets exist in this repository.

## 5. Verified audit behaviour

- Any single byte changed in a sealed blob → `open` exits 3.
- Any edited, removed or reordered audit entry → `verify-audit` exits 3
  with the failing index.
- Any frame tag mismatch, truncation, version change, gap or duplicate →
  explicit error; the receiver counts gaps (`Receiver::gaps`).
- Corruption in CSV → Rust `--strict`, TypeScript validator and Java
  reporter all fail, and the SQLite recorder quarantines the row (counted,
  never inserted).

Evidence: `tests/run_integration.sh` sections 8–9 and acceptance tests 3–4.
