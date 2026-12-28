#!/usr/bin/env python3
"""Bench-check a hardware configuration without energising anything.

Validates config/hardware.json (or a path given with --config), verifies
the serial device exists when backend=serial, recomputes a VG1 frame CRC
exactly the way the ESP32/Arduino nodes do, and prints the effective
pin map. Exit 0 = configuration is plausible; 2 = operator must fix it.

Run `make hardware-check`. This tool never opens the serial device for
writing; pass --probe to additionally open it read/write at the configured
baud and send nothing but the safe frame, which centres every servo.
"""

from __future__ import annotations

import argparse
import json
import os
import sys


# CRC-32/ISO-HDLC, identical to hal_crc32 and the node firmware.
def crc32(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


def encode_frame(
    seq: int, armed: int, abort: int, thr_x10: int, pitch_x100: int, yaw_x100: int, fin_x100: int, chute_x10: int
) -> bytes:
    body = f"VG1,{seq},{armed},{abort},{thr_x10},{pitch_x100},{yaw_x100},{fin_x100},{chute_x10}"
    return f"{body},{crc32(body.encode()):08x}\r\n".encode()


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return None


def check(cfg: object) -> tuple[bool, list[str]]:
    if not isinstance(cfg, dict):
        return False, ["config must be a JSON object"]
    problems: list[str] = []
    backend = cfg.get("backend", "null")
    if backend not in ("null", "serial", "linux"):
        problems.append(f"unknown backend {backend!r}")
    raw_baud = cfg.get("baud", 115200)
    baud = _as_int(raw_baud)
    if baud is None:
        problems.append(f"unsupported baud {raw_baud!r}")
    elif baud not in (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600):
        problems.append(f"unsupported baud {baud}")
    if backend == "serial":
        device = str(cfg.get("serial_device", ""))
        if not device:
            problems.append("serial backend without serial_device")
        elif not os.path.exists(device):
            problems.append(f"serial device {device} does not exist")
    if backend == "linux":
        for key in ("throttle_pin", "pitch_pin", "yaw_pin", "fin_pin", "parachute_pin"):
            pin = _as_int(cfg.get(key, -1))
            if pin is None or pin < 0:
                problems.append(f"linux backend needs {key}")
    return not problems, problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=os.path.join("config", "hardware.json"))
    ap.add_argument("--probe", action="store_true", help="open the serial device and send only the safe frame")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": "config_unreadable", "path": args.config, "reason": str(exc)}))
        return 2

    if not isinstance(cfg, dict):
        print(json.dumps({"ok": False, "config": args.config, "problems": ["config must be a JSON object"]}, indent=2))
        return 2
    ok, problems = check(cfg)
    safe_frame = encode_frame(0xFFFFFFFF, 0, 1, 0, 0, 0, 0, 1000).decode().strip()
    report = {
        "ok": ok,
        "config": args.config,
        "backend": cfg.get("backend", "null"),
        "baud": cfg.get("baud", 115200),
        "serial_device": cfg.get("serial_device", ""),
        "pwm_chip": cfg.get("pwm_chip"),
        "pins": {
            k: cfg.get(k)
            for k in ("throttle_pin", "pitch_pin", "yaw_pin", "fin_pin", "parachute_pin", "igniter_pin", "arm_pin")
        },
        "problems": problems,
        "safe_frame_example": safe_frame,
    }
    if args.probe and cfg.get("backend") == "serial" and ok:
        import termios

        baud_map = {
            9600: termios.B9600,
            19200: termios.B19200,
            38400: termios.B38400,
            57600: termios.B57600,
            115200: termios.B115200,
            230400: termios.B230400,
            460800: termios.B460800,
            921600: termios.B921600,
        }
        fd = os.open(cfg["serial_device"], os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            attrs = termios.tcgetattr(fd)
            speed = baud_map[int(cfg.get("baud", 115200))]
            attrs[4] = attrs[5] = speed
            attrs[0] = attrs[1] = attrs[3] = 0  # raw in/out/local flags
            attrs[2] = (
                (attrs[2] & ~(termios.PARENB | termios.CSTOPB | termios.CSIZE))
                | termios.CS8
                | termios.CLOCAL
                | termios.CREAD
            )
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            os.write(fd, (safe_frame + "\r\n").encode())
            report["probe"] = "safe_frame_sent"
        finally:
            os.close(fd)
    print(json.dumps(report, indent=2))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
