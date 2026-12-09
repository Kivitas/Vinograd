#!/usr/bin/env python3
"""devicesim.py - simulated sensor/board link for bench testing.

Speaks a newline-delimited JSON protocol over TCP and authenticates every
frame with HMAC-SHA256, so the Go client (`vinograd-link`) is tested as a
real protocol peer rather than reading the simulator's memory.

Frame:
  {"device":"lidar|sonar|radar|esp32|arduino","seq":N,"ts_us":T,
   "range_m":X,"mac":"<hex>"}
mac = HMAC-SHA256(key, "device|seq|ts_us|range_m") where range_m is
formatted with 3 decimals.

Devices are SIMULATED. Nothing here talks to hardware.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import socket
import sys
import time

DEVICES = ("lidar", "sonar", "radar", "esp32", "arduino")


def frame_mac(key: bytes, device: str, seq: int, ts_us: int, range_m: float) -> str:
    payload = f"{device}|{seq}|{ts_us}|{range_m:.3f}".encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def make_frame(key: bytes, device: str, seq: int, ts_us: int) -> dict:
    # Deterministic simulated ranges per device class, with noise.
    base = {"lidar": 120.0, "sonar": 12.0, "radar": 380.0,
            "esp32": 0.0, "arduino": 0.0}[device]
    r = base + 8.0 * math.sin(seq / 25.0) + (0.05 * ((seq * 37) % 11))
    r = round(max(0.0, r), 3)
    frame = {"device": device, "seq": seq, "ts_us": ts_us, "range_m": r}
    if device == "radar":
        frame["vel_mps"] = round(15.0 * math.cos(seq / 20.0), 2)
    elif device == "lidar":
        frame["flux"] = int(1000 + 500 * math.sin(seq / 10.0))
    elif device in ("esp32", "arduino"):
        frame["temp_c"] = round(25.0 + 5.0 * math.sin(seq / 50.0), 2)
        frame["pressure_hpa"] = round(1013.25 + 10.0 * math.cos(seq / 50.0), 2)
        frame["btn_arm"] = 0
        frame["btn_abort"] = 0
    frame["mac"] = frame_mac(key, device, seq, ts_us, r)
    return frame



def serve(args) -> int:
    try:
        with open(args.keyfile, "rb") as fh:
            key = bytes.fromhex(fh.read().decode().strip())
    except Exception as exc:
        print(json.dumps({"error": "keyfile", "reason": str(exc)}), file=sys.stderr)
        return 2
    if len(key) < 16:
        print(json.dumps({"error": "key_too_short"}), file=sys.stderr)
        return 2

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.port))
    srv.listen(1)
    print(json.dumps({"listening": f"127.0.0.1:{args.port}",
                      "frames": args.frames, "devices": list(DEVICES)}), flush=True)
    try:
        conn, _addr = srv.accept()
    except KeyboardInterrupt:
        return 130
    interval = 1.0 / max(args.rate_hz, 1.0)
    sent = 0
    ts0 = 1767225600000000
    with conn:
        for i in range(args.frames):
            device = DEVICES[i % len(DEVICES)]
            frame = make_frame(key, device, i, ts0 + int(i * interval * 1e6))
            try:
                conn.sendall((json.dumps(frame) + "\n").encode())
            except (BrokenPipeError, ConnectionResetError):
                break
            sent += 1
            time.sleep(interval)
    srv.close()
    print(json.dumps({"sent": sent}), flush=True)
    return 0
