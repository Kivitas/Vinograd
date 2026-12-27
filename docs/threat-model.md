# Threat model

This is a short, honest threat model for a ground simulation experiment. Its
purpose is to set the scale of the security work: what is defended, against
whom, by which control, and what is left open.

## Assets and threats

| Asset | Threat | Who | Existing control | Plan item | Residual risk |
|---|---|---|---|---|---|
| Physical actuator output | Software drives pins without a human present | Operator error, malicious contributor | Interlocks (previously bypassable with `--interlocks none`), abort latch, safe state | Compile-time boundary (default build is null only), runtime `--hardware --ack` at a TTY, one-member interlock enum, tombstone, watchdog, hard clamps, max on-time and run duration ([safety](safety.md)) | **Accepted within the hardware build.** Software cannot prove a human is present; there is no physical arming switch or independent safety PLC in this repository. |
| Command / guard key material | Forged or replayed commands | Network-adjacent attacker | Hand-written AES-256-CTR + HMAC-SHA256 envelope, constant-time tag compare | RustCrypto AEAD (`chacha20poly1305 = \"=0.10.1\"`, `Cargo.lock`, `deny.toml`), authenticated version byte and length in the AAD, RFC 8439 known-answer tests, legacy versions 0/1 read-only, key source documented and fail-closed ([security](security.md)) | **Reduced.** AEAD is in place with tests. Key management is still file-based with no rotation or HSM; an attacker with the key file can seal and open. |
| Telemetry bundle | Tampered log presented as real flight data | Anyone who can edit the files | None | Optional `files` SHA-256 map in `manifest.json`; the reader verifies it and the page shows an "Unverified" banner when checksums are absent or do not match | **Open by design unless the producer signs the manifest.** SHA-256 detects accidental or naive tampering, not a forger who rewrites both the file and the checksum. |
| Review HTML | Leaks GPS track or test-site coordinates | Whoever the file is shared with | None | Demo bundles use synthetic coordinates; `view --strip-location` and `export --strip-location` remove the track ([privacy](offline/privacy.md)) | Accepted. A user who shares an unstripped page with real coordinates publishes the location. |
| Build artifact | Compromised dependency or action | Supply-chain attacker | None | Actions pinned to commit SHAs, read-only workflow tokens, `Cargo.lock` committed, SBOM built in release, SLSA provenance on the offline package, Scorecard on a schedule | Reduced. C and C++ have no lockfile; SBOM lists their files by SHA-256. |
| CI token | Push to `main` | Malicious pull request | Unknown | `permissions: contents: read` at workflow level, release publish job is the only write job and runs no project code, Dependabot keeps pins current | Reduced. Branch protection is out of reach with the default token (see [release](release.md)). |
| Offline review page (XSS) | Bundle text executes script in the page | Malicious bundle | Escaped JSON data block | Hash-based CSP (`default-src 'none'`, `script-src 'sha256-…'`, `style-src 'sha256-…'`, `connect-src 'none'`), no inline handlers or style attributes, offline E2E test that `fetch` is blocked | Low. The data block is `application/json` and is not executable. |

## What this repository is not defending against

- A local operator with root who edits binaries or config. The hardware gate
  is a software control.
- A physical attacker at the bench. Use a key switch in series with the
  actuator supply.
- Side-channel attacks on the crypto implementation (see
  [security](security.md)).
- Anyone who wants to simulate a missile badly. This is a simulator.

## Review trigger

Revisit this table when any of these change: a new output backend, a new
network transport, a new file format that is shared externally, or a second
maintainer joins.
