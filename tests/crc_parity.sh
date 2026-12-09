#!/usr/bin/env bash
# CRC-32 parity: Arduino sketch, ESP32 sketch, C HAL and tools/hardware_check.py
# must produce identical checksums and VG1 frames.
set -euo pipefail
cd "$(dirname "$0")/.."
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
for n in arduino esp32; do
  awk '/^static uint32_t crc32_iso/{p=1} p{print} p&&/^}/{exit}' firmware/$n/vinograd_node/vinograd_node.ino > "$T/crc_$n.inc"
  [ -s "$T/crc_$n.inc" ] || { echo "cannot extract crc32_iso from $n"; exit 1; }
done
# C has no namespaces: rename the sketch functions via macros
cat > "$T/p.c" <<'C'
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stddef.h>
#include "hal.h"
#define crc32_iso crc_ard
#include "crc_arduino.inc"
#undef crc32_iso
#define crc32_iso crc_esp
#include "crc_esp32.inc"
#undef crc32_iso
int main(void) {
  char line[512];
  while (fgets(line, sizeof line, stdin)) {
    size_t n = strcspn(line, "\r\n"); line[n] = 0;
    uint32_t a = crc_ard(line, n), e = crc_esp(line, n), h = hal_crc32(line, n);
    printf("%08x %08x %08x\n", a, e, h);
  }
  return 0;
}
C
HAL=firmware-core/c-hal
gcc -std=c11 -I"$HAL/include" -I"$T" "$T/p.c" "$HAL/src/"*.c -o "$T/p" -lm 2>"$T/err" || { cat "$T/err"; exit 1; }
python3 - "$T/p" <<'PY'
import subprocess, sys, zlib, random
sys.path.insert(0, "tools")
import hardware_check as hc
vec = ["", "123456789", "VG1,0,0,1,0,0,0,0,1000"]
random.seed(1)
for i in range(200):
    vec.append("VG1,%d,%d,%d,%d,%d,%d,%d,%d" % (random.randrange(2**32), random.randint(0,1),
        random.randint(0,1), random.randint(0,1000), random.randint(-3000,3000),
        random.randint(-3000,3000), random.randint(-3000,3000), random.randint(0,2000)))
out = subprocess.run([sys.argv[1]], input="\n".join(vec)+"\n", text=True, capture_output=True, check=True).stdout.split("\n")
bad = 0
for v, o in zip(vec, out):
    exp = "%08x" % zlib.crc32(v.encode())
    got = o.split()
    if len(got) != 3 or any(g != exp for g in got) or hc.crc32(v.encode()) != int(exp, 16):
        bad += 1; print("MISMATCH", repr(v), exp, got)
assert zlib.crc32(b"123456789") == 0xCBF43926
print("crc parity:", len(vec), "vectors,", bad, "mismatches")
sys.exit(1 if bad else 0)
PY
