#![no_main]
use libfuzzer_sys::fuzz_target;
use rust_guard::frames;

fuzz_target!(|data: &[u8]| {
    let master = [0x11u8; 32];
    let _ = frames::decode(&master, data);
});
