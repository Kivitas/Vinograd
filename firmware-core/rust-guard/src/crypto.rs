//! crypto.rs - SHA-256, HMAC-SHA256, legacy AES-256-CTR and the envelope formats.
//!
//! The sealed telemetry envelope (format version 2, `seal_aead` / `open_aead`) uses
//! ChaCha20-Poly1305 from the pinned RustCrypto `chacha20poly1305` crate (RFC 8439).
//! The magic, version byte and ciphertext length are in the authenticated data.
//!
//! SHA-256, HMAC-SHA256 and AES-256-CTR are hand-written std-only primitives, kept so
//! the audit hash chain, frame tags and legacy envelopes still build offline. They are
//! verified against published test vectors in `selftest()` (FIPS-197, FIPS-180-4,
//! RFC 4231) but are not constant-time and have not been side-channel audited. They are
//! appropriate for a ground-based demonstrator only.
//!
//! Legacy construction (encrypt-then-MAC):
//!   enc_key = SHA256(master || "enc"), mac_key = SHA256(master || "mac")
//!   ciphertext = AES-256-CTR(enc_key, nonce128) over plaintext
//!   tag = HMAC-SHA256(mac_key, header || nonce || ciphertext)
//! CTR blocks are nonce[0..12] || BE32(counter), so a 96-bit random
//! nonce keeps counter blocks unique per message.
//!
//! Envelope format versions:
//!   2 (default) ChaCha20-Poly1305 AEAD (RFC 8439) from the pinned
//!               `chacha20poly1305` crate. The AAD is
//!               magic || version || ciphertext length, so editing the
//!               version byte or the length fails authentication.
//!   1, 0        Legacy AES-256-CTR + HMAC-SHA256. Read-only, deprecated;
//!               still accepted so existing sealed telemetry can be opened
//!               and resealed with `seal`.

use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::{ChaCha20Poly1305, Key, Nonce};

pub struct Sha256 {
    state: [u32; 8],
    buffer: [u8; 64],
    buffered: usize,
    length_bits: u64,
}

impl Default for Sha256 {
    fn default() -> Self {
        Self::new()
    }
}

const K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

impl Sha256 {
    pub fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
                0x5be0cd19,
            ],
            buffer: [0u8; 64],
            buffered: 0,
            length_bits: 0,
        }
    }

    pub fn update(&mut self, mut data: &[u8]) {
        self.length_bits = self.length_bits.wrapping_add((data.len() as u64) * 8);
        if self.buffered > 0 {
            let need = 64 - self.buffered;
            let take = need.min(data.len());
            self.buffer[self.buffered..self.buffered + take].copy_from_slice(&data[..take]);
            self.buffered += take;
            data = &data[take..];
            if self.buffered == 64 {
                let block = self.buffer;
                self.compress(&block);
                self.buffered = 0;
            }
        }
        while data.len() >= 64 {
            let mut block = [0u8; 64];
            block.copy_from_slice(&data[..64]);
            self.compress(&block);
            data = &data[64..];
        }
        if !data.is_empty() {
            self.buffer[..data.len()].copy_from_slice(data);
            self.buffered = data.len();
        }
    }

    fn compress(&mut self, block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                block[i * 4],
                block[i * 4 + 1],
                block[i * 4 + 2],
                block[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let mut a = self.state[0];
        let mut b = self.state[1];
        let mut c = self.state[2];
        let mut d = self.state[3];
        let mut e = self.state[4];
        let mut f = self.state[5];
        let mut g = self.state[6];
        let mut h = self.state[7];
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        self.state[0] = self.state[0].wrapping_add(a);
        self.state[1] = self.state[1].wrapping_add(b);
        self.state[2] = self.state[2].wrapping_add(c);
        self.state[3] = self.state[3].wrapping_add(d);
        self.state[4] = self.state[4].wrapping_add(e);
        self.state[5] = self.state[5].wrapping_add(f);
        self.state[6] = self.state[6].wrapping_add(g);
        self.state[7] = self.state[7].wrapping_add(h);
    }

    pub fn finish(mut self) -> [u8; 32] {
        // Capture the message length BEFORE padding: update() would
        // otherwise count the padding bytes as message data.
        let bits = self.length_bits;
        let rem = (self.buffered + 1) % 64;
        let zeros = (56 + 64 - rem) % 64;
        let mut pad = Vec::with_capacity(1 + zeros);
        pad.push(0x80u8);
        pad.extend(std::iter::repeat_n(0u8, zeros));
        self.update(&pad);
        self.update(&bits.to_be_bytes());
        // After absorbing pad + length, buffered is 0 and every block has
        // been compressed, so `state` is final.
        debug_assert_eq!(self.buffered, 0);
        let mut out = [0u8; 32];
        for i in 0..8 {
            out[i * 4..i * 4 + 4].copy_from_slice(&self.state[i].to_be_bytes());
        }
        out
    }
}

pub fn sha256(data: &[u8]) -> [u8; 32] {
    let mut h = Sha256::new();
    h.update(data);
    h.finish()
}

pub fn hmac_sha256(key: &[u8], data: &[u8]) -> [u8; 32] {
    let mut k = [0u8; 64];
    if key.len() > 64 {
        k[..32].copy_from_slice(&sha256(key));
    } else {
        k[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; 64];
    let mut opad = [0x5cu8; 64];
    for i in 0..64 {
        ipad[i] ^= k[i];
        opad[i] ^= k[i];
    }
    let mut inner = Sha256::new();
    inner.update(&ipad);
    inner.update(data);
    let inner_hash = inner.finish();
    let mut outer = Sha256::new();
    outer.update(&opad);
    outer.update(&inner_hash);
    outer.finish()
}

/// Constant-time equality for tags (no early exit).
pub fn tag_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for i in 0..a.len() {
        diff |= a[i] ^ b[i];
    }
    diff == 0
}

/* ---------------- AES-256 ---------------- */

const SBOX: [u8; 256] = [
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5, 0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0, 0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc, 0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a, 0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0, 0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b, 0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85, 0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5, 0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17, 0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88, 0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c, 0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9, 0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6, 0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e, 0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94, 0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68, 0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16,
];

const RCON: [u8; 10] = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36];

pub struct Aes256 {
    round_keys: [[u8; 16]; 15], // 14 rounds + initial
}

fn xtime(x: u8) -> u8 {
    (x << 1) ^ if x & 0x80 != 0 { 0x1b } else { 0x00 }
}

impl Aes256 {
    pub fn new(key: &[u8; 32]) -> Self {
        // AES-256 key schedule: Nk=8, Nr=14.
        let mut w = [[0u8; 4]; 60];
        for i in 0..8 {
            w[i].copy_from_slice(&key[i * 4..i * 4 + 4]);
        }
        for i in 8..60 {
            let mut temp = w[i - 1];
            if i % 8 == 0 {
                temp = [
                    SBOX[temp[1] as usize],
                    SBOX[temp[2] as usize],
                    SBOX[temp[3] as usize],
                    SBOX[temp[0] as usize],
                ];
                temp[0] ^= RCON[i / 8 - 1];
            } else if i % 8 == 4 {
                temp = [
                    SBOX[temp[0] as usize],
                    SBOX[temp[1] as usize],
                    SBOX[temp[2] as usize],
                    SBOX[temp[3] as usize],
                ];
            }
            for j in 0..4 {
                w[i][j] = w[i - 8][j] ^ temp[j];
            }
        }
        let mut round_keys = [[0u8; 16]; 15];
        for r in 0..15 {
            for c in 0..4 {
                round_keys[r][c * 4..c * 4 + 4].copy_from_slice(&w[r * 4 + c]);
            }
        }
        Self { round_keys }
    }

    fn add_round_key(&self, state: &mut [u8; 16], round: usize) {
        for i in 0..16 {
            state[i] ^= self.round_keys[round][i];
        }
    }

    fn sub_bytes(state: &mut [u8; 16]) {
        for b in state.iter_mut() {
            *b = SBOX[*b as usize];
        }
    }

    fn shift_rows(state: &mut [u8; 16]) {
        // State is column-major: state[c*4 + r].
        let copy = *state;
        for r in 1..4 {
            for c in 0..4 {
                state[c * 4 + r] = copy[((c + r) % 4) * 4 + r];
            }
        }
    }

    fn mix_columns(state: &mut [u8; 16]) {
        for c in 0..4 {
            let a0 = state[c * 4];
            let a1 = state[c * 4 + 1];
            let a2 = state[c * 4 + 2];
            let a3 = state[c * 4 + 3];
            let t = a0 ^ a1 ^ a2 ^ a3;
            state[c * 4] = a0 ^ t ^ xtime(a0 ^ a1);
            state[c * 4 + 1] = a1 ^ t ^ xtime(a1 ^ a2);
            state[c * 4 + 2] = a2 ^ t ^ xtime(a2 ^ a3);
            state[c * 4 + 3] = a3 ^ t ^ xtime(a3 ^ a0);
        }
    }

    pub fn encrypt_block(&self, block: &[u8; 16]) -> [u8; 16] {
        let mut state = *block;
        self.add_round_key(&mut state, 0);
        for round in 1..14 {
            Self::sub_bytes(&mut state);
            Self::shift_rows(&mut state);
            Self::mix_columns(&mut state);
            self.add_round_key(&mut state, round);
        }
        Self::sub_bytes(&mut state);
        Self::shift_rows(&mut state);
        self.add_round_key(&mut state, 14);
        state
    }
}

/// AES-256-CTR: counter block = nonce[0..12] || BE32(block_index).
pub fn aes256_ctr(key: &[u8; 32], nonce: &[u8; 16], data: &[u8]) -> Vec<u8> {
    let cipher = Aes256::new(key);
    let mut out = Vec::with_capacity(data.len());
    for (block_index, chunk) in data.chunks(16).enumerate() {
        let mut ctr = [0u8; 16];
        ctr[..12].copy_from_slice(&nonce[..12]);
        ctr[12..].copy_from_slice(&(block_index as u32).to_be_bytes());
        let stream = cipher.encrypt_block(&ctr);
        for (i, b) in chunk.iter().enumerate() {
            out.push(b ^ stream[i]);
        }
    }
    out
}

/* ---------------- envelope ---------------- */

pub const ENVELOPE_MAGIC: &[u8; 4] = b"TSE1";

/// Encrypt-then-MAC sealed blob.
pub struct Sealed {
    pub nonce: [u8; 16],
    pub ciphertext: Vec<u8>,
    pub tag: [u8; 32],
}

pub fn derive_keys(master: &[u8; 32]) -> ([u8; 32], [u8; 32]) {
    let mut enc_input = master.to_vec();
    enc_input.extend_from_slice(b"enc");
    let mut mac_input = master.to_vec();
    mac_input.extend_from_slice(b"mac");
    (sha256(&enc_input), sha256(&mac_input))
}

pub const ENVELOPE_VERSION_LEGACY: u8 = 1;
pub const ENVELOPE_VERSION_AEAD: u8 = 2;
pub const AEAD_NONCE_LEN: usize = 12;
pub const AEAD_TAG_LEN: usize = 16;

/// ChaCha20-Poly1305 sealed blob (envelope format version 2).
pub struct SealedAead {
    pub nonce: [u8; AEAD_NONCE_LEN],
    pub ciphertext: Vec<u8>,
    pub tag: [u8; AEAD_TAG_LEN],
}

/// Additional authenticated data: magic || format version || ciphertext
/// length (little-endian u32). The version byte is authenticated, so a
/// downgrade or a version edit cannot be accepted.
pub fn aead_aad(version: u8, ciphertext_len: usize) -> [u8; 9] {
    let mut aad = [0u8; 9];
    aad[..4].copy_from_slice(ENVELOPE_MAGIC);
    aad[4] = version;
    aad[5..].copy_from_slice(&(ciphertext_len as u32).to_le_bytes());
    aad
}

pub fn seal_aead(
    master: &[u8; 32],
    nonce: [u8; AEAD_NONCE_LEN],
    plaintext: &[u8],
) -> Result<SealedAead, String> {
    let cipher = ChaCha20Poly1305::new(Key::from_slice(master));
    let aad = aead_aad(ENVELOPE_VERSION_AEAD, plaintext.len());
    let mut combined = cipher
        .encrypt(
            Nonce::from_slice(&nonce),
            Payload {
                msg: plaintext,
                aad: &aad,
            },
        )
        .map_err(|_| "seal_failed".to_string())?;
    if combined.len() < AEAD_TAG_LEN {
        return Err("seal_failed".to_string());
    }
    let tag_start = combined.len() - AEAD_TAG_LEN;
    let tag_bytes = combined.split_off(tag_start);
    let mut tag = [0u8; AEAD_TAG_LEN];
    tag.copy_from_slice(&tag_bytes);
    Ok(SealedAead {
        nonce,
        ciphertext: combined,
        tag,
    })
}

pub fn open_aead(master: &[u8; 32], sealed: &SealedAead) -> Result<Vec<u8>, String> {
    let cipher = ChaCha20Poly1305::new(Key::from_slice(master));
    let aad = aead_aad(ENVELOPE_VERSION_AEAD, sealed.ciphertext.len());
    let mut combined = Vec::with_capacity(sealed.ciphertext.len() + AEAD_TAG_LEN);
    combined.extend_from_slice(&sealed.ciphertext);
    combined.extend_from_slice(&sealed.tag);
    cipher
        .decrypt(
            Nonce::from_slice(&sealed.nonce),
            Payload {
                msg: &combined,
                aad: &aad,
            },
        )
        .map_err(|_| "integrity_tag_mismatch".to_string())
}

/// Legacy AES-256-CTR + HMAC-SHA256 sealing, kept for tests and tooling.
/// Production sealing uses `seal_aead`.
pub fn legacy_seal(master: &[u8; 32], nonce: [u8; 16], plaintext: &[u8]) -> Sealed {
    legacy_seal_version(master, nonce, plaintext, ENVELOPE_VERSION_LEGACY)
}

pub fn legacy_seal_version(
    master: &[u8; 32],
    nonce: [u8; 16],
    plaintext: &[u8],
    version: u8,
) -> Sealed {
    let (enc_key, mac_key) = derive_keys(master);
    let ciphertext = aes256_ctr(&enc_key, &nonce, plaintext);
    let mut mac_input = Vec::with_capacity(4 + 1 + 16 + 4 + ciphertext.len());
    mac_input.extend_from_slice(ENVELOPE_MAGIC);
    mac_input.push(version);
    mac_input.extend_from_slice(&nonce);
    mac_input.extend_from_slice(&(ciphertext.len() as u32).to_le_bytes());
    mac_input.extend_from_slice(&ciphertext);
    let tag = hmac_sha256(&mac_key, &mac_input);
    Sealed {
        nonce,
        ciphertext,
        tag,
    }
}

/// Deprecated read path for envelope versions 0 and 1.
pub fn legacy_open(master: &[u8; 32], sealed: &Sealed, version: u8) -> Result<Vec<u8>, String> {
    let (_, mac_key) = derive_keys(master);
    let mut mac_input = Vec::with_capacity(4 + 1 + 16 + 4 + sealed.ciphertext.len());
    mac_input.extend_from_slice(ENVELOPE_MAGIC);
    mac_input.push(version);
    mac_input.extend_from_slice(&sealed.nonce);
    mac_input.extend_from_slice(&(sealed.ciphertext.len() as u32).to_le_bytes());
    mac_input.extend_from_slice(&sealed.ciphertext);
    let expect = hmac_sha256(&mac_key, &mac_input);
    if !tag_eq(&expect, &sealed.tag) {
        return Err("integrity_tag_mismatch".into());
    }
    let (enc_key, _) = derive_keys(master);
    Ok(aes256_ctr(&enc_key, &sealed.nonce, &sealed.ciphertext))
}

pub fn to_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push(HEX[(b >> 4) as usize] as char);
        s.push(HEX[(b & 0xf) as usize] as char);
    }
    s
}

pub fn from_hex(text: &str) -> Result<Vec<u8>, String> {
    let t = text.trim();
    if t.len() % 2 != 0 {
        return Err("hex_odd_length".into());
    }
    let mut out = Vec::with_capacity(t.len() / 2);
    let bytes = t.as_bytes();
    for i in (0..bytes.len()).step_by(2) {
        let hi = (bytes[i] as char).to_digit(16).ok_or("hex_invalid_digit")?;
        let lo = (bytes[i + 1] as char)
            .to_digit(16)
            .ok_or("hex_invalid_digit")?;
        out.push(((hi << 4) | lo) as u8);
    }
    Ok(out)
}

/* ---------------- self test (published vectors) ---------------- */

pub fn selftest() -> Vec<String> {
    let mut failures = Vec::new();

    // FIPS-180-4: SHA-256("abc")
    let expected_abc =
        from_hex("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad").expect("hex");
    if sha256(b"abc").to_vec() != expected_abc {
        failures.push("sha256_abc_vector".to_string());
    }

    // FIPS-180-4: SHA-256("") = e3b0c442...
    let expected_empty =
        from_hex("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855").expect("hex");
    if sha256(b"").to_vec() != expected_empty {
        failures.push("sha256_empty_vector".to_string());
    }

    // RFC 4231 test case 1
    let key = vec![0x0b_u8; 20];
    let expected_hmac =
        from_hex("b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7").expect("hex");
    if hmac_sha256(&key, b"Hi There").to_vec() != expected_hmac {
        failures.push("hmac_rfc4231_case1".to_string());
    }

    // FIPS-197 AES-256 single block
    let key_bytes: Vec<u8> =
        from_hex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f").expect("hex");
    let mut key32 = [0u8; 32];
    key32.copy_from_slice(&key_bytes);
    let mut pt = [0u8; 16];
    pt.copy_from_slice(&from_hex("00112233445566778899aabbccddeeff").expect("hex"));
    let ct = Aes256::new(&key32).encrypt_block(&pt);
    let expected_ct = from_hex("8ea2b7ca516745bfeafc49904b496089").expect("hex");
    if ct.to_vec() != expected_ct {
        failures.push("aes256_fips197_vector".to_string());
    }

    // Legacy CTR+HMAC round-trip + tamper detection (read-only format)
    let nonce = [7u8; 16];
    let sealed = legacy_seal(&key32, nonce, b"telemetry record payload");
    match legacy_open(&key32, &sealed, ENVELOPE_VERSION_LEGACY) {
        Ok(pt) if pt == b"telemetry record payload" => {}
        _ => failures.push("legacy_envelope_roundtrip".to_string()),
    }
    let mut tampered = Sealed {
        nonce: sealed.nonce,
        ciphertext: sealed.ciphertext.clone(),
        tag: sealed.tag,
    };
    tampered.ciphertext[0] ^= 0xff;
    if legacy_open(&key32, &tampered, ENVELOPE_VERSION_LEGACY).is_ok() {
        failures.push("legacy_envelope_accepts_tamper".to_string());
    }

    // RFC 8439 section 2.8.2 AEAD test vector (ChaCha20-Poly1305)
    let rfc_key =
        from_hex("808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f").expect("hex");
    let mut rfc_key32 = [0u8; 32];
    rfc_key32.copy_from_slice(&rfc_key);
    let rfc_nonce = from_hex("070000004041424344454647").expect("hex");
    let rfc_aad = from_hex("50515253c0c1c2c3c4c5c6c7").expect("hex");
    let rfc_plain = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.";
    let rfc_expected_ct = from_hex(
        "d31a8d34648e60db7b86afbc53ef7ec2a4aded51296e08fea9e2b5a736ee62d6\
         3dbea45e8ca9671282fafb69da92728b1a71de0a9e060b2905d6a5b67ecd3b36\
         92ddbd7f2d778b8c9803aee328091b58fab324e4fad675945585808b4831d7bc\
         3ff4def08e4b7a9de576d26586cec64b6116",
    )
    .expect("hex");
    let rfc_expected_tag = from_hex("1ae10b594f09e26a7e902ecbd0600691").expect("hex");
    let cipher = ChaCha20Poly1305::new(Key::from_slice(&rfc_key32));
    match cipher.encrypt(
        Nonce::from_slice(&rfc_nonce),
        Payload {
            msg: rfc_plain,
            aad: &rfc_aad,
        },
    ) {
        Ok(out) => {
            if out.len() != rfc_expected_ct.len() + AEAD_TAG_LEN
                || out[..rfc_expected_ct.len()] != rfc_expected_ct[..]
                || out[rfc_expected_ct.len()..] != rfc_expected_tag[..]
            {
                failures.push("aead_rfc8439_vector".to_string());
            }
        }
        Err(_) => failures.push("aead_rfc8439_vector".to_string()),
    }

    // AEAD envelope round-trip, tamper and version binding
    let nonce12 = [9u8; AEAD_NONCE_LEN];
    match seal_aead(&key32, nonce12, b"telemetry record payload") {
        Ok(aead) => match open_aead(&key32, &aead) {
            Ok(pt) if pt == b"telemetry record payload" => {}
            _ => failures.push("aead_envelope_roundtrip".to_string()),
        },
        Err(_) => failures.push("aead_envelope_roundtrip".to_string()),
    }
    if let Ok(aead) = seal_aead(&key32, nonce12, b"telemetry record payload") {
        let bad_ct = SealedAead {
            nonce: aead.nonce,
            ciphertext: aead.ciphertext.clone(),
            tag: aead.tag,
        };
        let mut bad_ct = bad_ct;
        bad_ct.ciphertext[0] ^= 0xff;
        if open_aead(&key32, &bad_ct).is_ok() {
            failures.push("aead_envelope_accepts_tamper".to_string());
        }
        let mut bad_tag = SealedAead {
            nonce: aead.nonce,
            ciphertext: aead.ciphertext.clone(),
            tag: aead.tag,
        };
        bad_tag.tag[0] ^= 0xff;
        if open_aead(&key32, &bad_tag).is_ok() {
            failures.push("aead_envelope_accepts_bad_tag".to_string());
        }
        // Re-labelling the ciphertext as a legacy version must fail: the
        // version byte is part of the authenticated data.
        let mut combined = aead.ciphertext.clone();
        combined.extend_from_slice(&aead.tag);
        let version_one_aad = aead_aad(ENVELOPE_VERSION_LEGACY, aead.ciphertext.len());
        let downgraded = cipher.decrypt(
            Nonce::from_slice(&aead.nonce),
            Payload {
                msg: &combined,
                aad: &version_one_aad,
            },
        );
        if downgraded.is_ok() {
            failures.push("aead_version_not_authenticated".to_string());
        }
    }

    failures
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key() -> [u8; 32] {
        [0x42u8; 32]
    }

    #[test]
    fn rfc8439_aead_vector() {
        let key_bytes =
            from_hex("808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f")
                .expect("hex");
        let mut key32 = [0u8; 32];
        key32.copy_from_slice(&key_bytes);
        let nonce = from_hex("070000004041424344454647").expect("hex");
        let aad = from_hex("50515253c0c1c2c3c4c5c6c7").expect("hex");
        let plain = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.";
        let cipher = ChaCha20Poly1305::new(Key::from_slice(&key32));
        let out = cipher
            .encrypt(
                Nonce::from_slice(&nonce),
                Payload {
                    msg: plain,
                    aad: &aad,
                },
            )
            .expect("encrypt");
        assert_eq!(
            to_hex(&out[..out.len() - AEAD_TAG_LEN]),
            "d31a8d34648e60db7b86afbc53ef7ec2a4aded51296e08fea9e2b5a736ee62d6\
             3dbea45e8ca9671282fafb69da92728b1a71de0a9e060b2905d6a5b67ecd3b36\
             92ddbd7f2d778b8c9803aee328091b58fab324e4fad675945585808b4831d7bc\
             3ff4def08e4b7a9de576d26586cec64b6116"
        );
        assert_eq!(
            to_hex(&out[out.len() - AEAD_TAG_LEN..]),
            "1ae10b594f09e26a7e902ecbd0600691"
        );
    }

    #[test]
    fn aead_envelope_roundtrip_and_tamper() {
        let sealed = seal_aead(&key(), [5u8; AEAD_NONCE_LEN], b"payload").expect("seal");
        assert_eq!(open_aead(&key(), &sealed).expect("open"), b"payload");
        assert!(open_aead(&[0u8; 32], &sealed).is_err());
        let mut bad = SealedAead {
            nonce: sealed.nonce,
            ciphertext: sealed.ciphertext,
            tag: sealed.tag,
        };
        bad.tag[0] ^= 1;
        assert!(open_aead(&key(), &bad).is_err());
    }

    #[test]
    fn legacy_envelope_still_opens_with_matching_version_byte() {
        for version in [0u8, ENVELOPE_VERSION_LEGACY] {
            let sealed = legacy_seal_version(&key(), [3u8; 16], b"old telemetry", version);
            let mut mac_input = Vec::new();
            mac_input.extend_from_slice(ENVELOPE_MAGIC);
            mac_input.push(version);
            mac_input.extend_from_slice(&sealed.nonce);
            mac_input.extend_from_slice(&(sealed.ciphertext.len() as u32).to_le_bytes());
            mac_input.extend_from_slice(&sealed.ciphertext);
            let (_, mac_key) = derive_keys(&key());
            assert_eq!(hmac_sha256(&mac_key, &mac_input), sealed.tag);
            assert_eq!(
                legacy_open(&key(), &sealed, version).expect("legacy open"),
                b"old telemetry"
            );
            let other = if version == 0 { 1 } else { 0 };
            assert!(legacy_open(&key(), &sealed, other).is_err());
        }
    }

    #[test]
    fn aead_aad_binds_magic_version_and_length() {
        let base = aead_aad(ENVELOPE_VERSION_AEAD, 10);
        assert_eq!(&base[..4], ENVELOPE_MAGIC);
        assert_eq!(base[4], 2);
        assert_ne!(base, aead_aad(ENVELOPE_VERSION_LEGACY, 10));
        assert_ne!(base, aead_aad(ENVELOPE_VERSION_AEAD, 11));
    }
}
