#![no_main]
use libfuzzer_sys::fuzz_target;
use rust_guard::csvval;

fuzz_target!(|data: &[u8]| {
    if let Ok(text) = std::str::from_utf8(data) {
        let _ = csvval::validate_document(text);
    }
});
