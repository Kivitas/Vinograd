# ADR 0004 — Replace hand-written crypto with ChaCha20-Poly1305

- Status: Accepted
- Date: 2026-12-27

## Decision

`rust-guard` uses `chacha20poly1305` for new envelopes (format version 2).
Versions 0 and 1 stay readable, but only as deprecated, read-only formats.

## Reasons

- The previous AES-256-CTR plus HMAC implementation was hand-written.
- ChaCha20-Poly1305 is an audited AEAD with a single primitive.
- A version byte keeps old recordings readable during migration.

## Consequences

- New files are smaller and faster to verify.
- Old files log `warning=deprecated_envelope_format`.
- Known-answer tests come from RFC 8439.