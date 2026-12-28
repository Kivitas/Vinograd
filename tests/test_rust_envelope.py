"""CLI checks for the rust-guard AEAD envelope (format version 2)."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "build" / "bin" / "rust-guard"


@unittest.skipUnless(GUARD.exists(), "build/bin/rust-guard is not built")
class RustEnvelopeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.key = self.root / "key.hex"
        result = subprocess.run(
            [str(GUARD), "keygen", "--out", str(self.key)], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.plain = self.root / "telemetry.csv"
        self.plain.write_text("timestamp_us,altitude_m\n1000000,12.5\n1010000,13.5\n", encoding="utf-8")
        self.sealed = self.root / "telemetry.tse"

    def run_guard(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(GUARD), *args], capture_output=True, text=True, check=False)

    def seal(self) -> None:
        result = self.run_guard("seal", "--key", str(self.key), "--in", str(self.plain), "--out", str(self.sealed))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["envelope"], "chacha20poly1305")
        self.assertEqual(payload["version"], 2)

    def test_seal_writes_aead_envelope_and_open_roundtrips(self):
        self.seal()
        blob = self.sealed.read_bytes()
        self.assertEqual(blob[:4], b"TSE1")
        self.assertEqual(blob[4], 2)
        self.assertNotIn(b"timestamp_us", blob)
        restored = self.root / "restored.csv"
        opened = self.run_guard("open", "--key", str(self.key), "--in", str(self.sealed), "--out", str(restored))
        self.assertEqual(opened.returncode, 0, opened.stderr)
        output = json.loads(opened.stdout)
        self.assertEqual(output["envelope"], "chacha20poly1305")
        self.assertNotIn("deprecated_format", output)
        self.assertEqual(restored.read_bytes(), self.plain.read_bytes())

    def test_tampering_is_rejected_with_exit_3(self):
        self.seal()
        original = bytearray(self.sealed.read_bytes())
        positions = {"ciphertext": 22, "tag": len(original) - 1, "nonce": 6}
        for name, position in positions.items():
            with self.subTest(field=name):
                tampered = bytearray(original)
                tampered[position] ^= 0x01
                path = self.root / f"tampered-{name}.tse"
                path.write_bytes(bytes(tampered))
                result = self.run_guard(
                    "open", "--key", str(self.key), "--in", str(path), "--out", str(self.root / "out.csv")
                )
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("integrity_check_failed", result.stdout + result.stderr)

    def test_structural_errors_and_unknown_version_exit_2(self):
        self.seal()
        original = self.sealed.read_bytes()
        cases = {
            "bad_magic": b"XSE1" + original[4:],
            "truncated": original[:-1],
            "unknown_version": original[:4] + bytes([7]) + original[5:],
            "legacy_downgrade": original[:4] + bytes([1]) + original[5:],
        }
        for name, blob in cases.items():
            with self.subTest(case=name):
                path = self.root / f"{name}.tse"
                path.write_bytes(blob)
                result = self.run_guard(
                    "open", "--key", str(self.key), "--in", str(path), "--out", str(self.root / "out.csv")
                )
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_wrong_key_and_bad_key_file(self):
        self.seal()
        other = self.root / "other.hex"
        self.assertEqual(self.run_guard("keygen", "--out", str(other)).returncode, 0)
        result = self.run_guard(
            "open", "--key", str(other), "--in", str(self.sealed), "--out", str(self.root / "out.csv")
        )
        self.assertEqual(result.returncode, 3)
        short = self.root / "short.hex"
        short.write_text("00" * 16, encoding="utf-8")
        result = self.run_guard(
            "open", "--key", str(short), "--in", str(self.sealed), "--out", str(self.root / "out.csv")
        )
        self.assertEqual(result.returncode, 2)
        missing = self.run_guard(
            "open",
            "--key",
            str(self.root / "missing.hex"),
            "--in",
            str(self.sealed),
            "--out",
            str(self.root / "out.csv"),
        )
        self.assertEqual(missing.returncode, 2)


if __name__ == "__main__":
    unittest.main()
