"""USB Serial (115200 baud) bridge and --mock live telemetry simulator (OI-01, FR-SN-10)."""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from typing import Iterator, Literal, Optional

import httpx
import serial
from dotenv import load_dotenv
from pydantic import ValidationError

from aeroguard.schemas import TelemetryMessage

MockScenario = Literal[
    "clean_air",
    "steam",
    "ethanol",
    "gas",
    "smoke",
    "dht_fail",
    "g_pinned",
    "reboot",
    "disconnect",
]


def generate_mock_telemetry(
    scenario: MockScenario = "clean_air",
    *,
    skip_warmup: bool = False,
    max_packets: Optional[int] = None,
) -> Iterator[TelemetryMessage]:
    """Yield 1 Hz synthetic TelemetryMessage objects for hardware-free testing."""
    seq = 0
    uptime_ms = 65_000 if skip_warmup else 0
    g_val = 420.0
    t_val = 27.5
    h_val = 62.0
    rng = random.Random(42)

    step = 0
    while max_packets is None or step < max_packets:
        if scenario == "disconnect" and step >= 4:
            # Stop emitting after 4 samples to trigger backend UNAVAILABLE (>5 s)
            break

        if scenario == "reboot" and step == 4:
            # Reset seq & uptime_ms to trigger backend reboot detection (FR-BE-05)
            seq = 0
            uptime_ms = 0

        dht_ok = True
        t_out: Optional[float] = round(t_val, 2)
        h_out: Optional[float] = round(h_val, 2)

        if scenario == "clean_air":
            target_g, target_t, target_h = 420.0, 27.5, 62.0
        elif scenario == "steam":
            target_g, target_t, target_h = (520.0 if step >= 3 else 420.0), 27.8, (86.0 if step >= 3 else 62.0)
        elif scenario == "ethanol":
            target_g, target_t, target_h = (1150.0 if step >= 3 else 420.0), 27.5, 65.0
        elif scenario == "gas":
            target_g, target_t, target_h = (2200.0 if step >= 3 else 420.0), 27.5, 62.0
        elif scenario == "smoke":
            target_g, target_t, target_h = (1750.0 if step >= 3 else 420.0), (31.0 if step >= 3 else 27.5), 60.0
        elif scenario == "dht_fail":
            target_g, target_t, target_h = 420.0, 27.5, 62.0
            if step >= 2:
                dht_ok = False
                t_out = None
                h_out = None
        elif scenario == "g_pinned":
            target_g, target_t, target_h = (4095.0 if step >= 2 else 420.0), 27.5, 62.0
        else:
            target_g, target_t, target_h = 420.0, 27.5, 62.0

        if scenario == "g_pinned" and step >= 2:
            g_out = 4095
        else:
            g_val += (target_g - g_val) * 0.35 + rng.uniform(-6.0, 6.0)
            g_out = max(0, min(4095, int(round(g_val))))

        if dht_ok:
            t_val += (target_t - t_val) * 0.25 + rng.uniform(-0.05, 0.05)
            h_val += (target_h - h_val) * 0.25 + rng.uniform(-0.2, 0.2)
            t_out = round(max(-40.0, min(80.0, t_val)), 2)
            h_out = round(max(0.0, min(100.0, h_val)), 2)

        yield TelemetryMessage(
            device_id="esp32-mock-01",
            fw_version="0.1.0-mock",
            seq=seq,
            uptime_ms=uptime_ms,
            g_raw=g_out,
            t_c=t_out,
            h_rh=h_out,
            dht_ok=dht_ok,
        )

        seq += 1
        uptime_ms += 1000
        step += 1


def run_mock_bridge(
    *,
    url: str,
    device_key: str,
    scenario: MockScenario,
    interval: float = 1.0,
    duration: float = 0.0,
    skip_warmup: bool = False,
) -> int:
    """Send simulated 1 Hz telemetry over HTTP to the FastAPI backend."""
    endpoint = f"{url.rstrip('/')}/api/v1/telemetry"
    headers = {"X-Device-Key": device_key}
    start = time.monotonic()

    with httpx.Client(timeout=5.0) as client:
        for msg in generate_mock_telemetry(scenario, skip_warmup=skip_warmup):
            if duration > 0 and (time.monotonic() - start) >= duration:
                break
            try:
                resp = client.post(endpoint, json=msg.model_dump(), headers=headers)
                if resp.status_code == 200:
                    ack = resp.json()
                    t_str = f"{msg.t_c:.1f}C" if msg.t_c is not None else "NULL"
                    h_str = f"{msg.h_rh:.1f}%" if msg.h_rh is not None else "NULL"
                    print(
                        f"[mock:{scenario}] seq={msg.seq} up={msg.uptime_ms}ms "
                        f"G={msg.g_raw} T={t_str} H={h_str} "
                        f"-> status={ack['status']} muted={ack['muted']}"
                    )
                else:
                    print(f"[mock:{scenario}] HTTP {resp.status_code}: {resp.text}")
            except httpx.HTTPError as exc:
                print(f"[mock:{scenario}] Backend unreachable: {exc}")

            if duration > 0 and (time.monotonic() - start + interval) >= duration:
                break
            time.sleep(interval)

    if scenario == "disconnect":
        print("[mock:disconnect] Stopped sending telemetry (node unplugged simulation).")
    return 0


def run_serial_bridge(
    *,
    port: str,
    baud: int,
    url: str,
    device_key: str,
) -> int:
    """Bridge USB Serial JSON telemetry from ESP32 to FastAPI and relay STATUS:<STATE>:<MUTED> back."""
    endpoint = f"{url.rstrip('/')}/api/v1/telemetry"
    headers = {"X-Device-Key": device_key}

    with httpx.Client(timeout=5.0) as client:
        while True:
            try:
                ser = serial.Serial()
                ser.port = port
                ser.baudrate = baud
                ser.timeout = 1.0
                ser.dtr = False
                ser.rts = False
                ser.open()
                try:
                    ser.reset_input_buffer()
                    print(f"[serial_bridge] Connected to {port} @ {baud} baud -> {endpoint}")
                    while True:
                        raw_bytes = ser.readline()
                        if not raw_bytes:
                            continue
                        line = raw_bytes.decode("utf-8", errors="replace").strip()
                        if not line.startswith("{"):
                            continue

                        try:
                            data = json.loads(line)
                            msg = TelemetryMessage.model_validate(data)
                        except (json.JSONDecodeError, ValidationError) as exc:
                            print(f"[serial_bridge] Ignored invalid line: {exc}")
                            continue

                        try:
                            resp = client.post(endpoint, json=msg.model_dump(), headers=headers)
                            if resp.status_code == 200:
                                ack = resp.json()
                                muted_flag = 1 if ack.get("muted") else 0
                                cmd = f"STATUS:{ack['status']}:{muted_flag}\n"
                                ser.write(cmd.encode("ascii"))
                                ser.flush()
                                print(
                                    f"[serial] seq={msg.seq} G={msg.g_raw} -> {cmd.strip()}"
                                )
                            else:
                                print(f"[serial_bridge] HTTP {resp.status_code}: {resp.text}")
                        except httpx.HTTPError as exc:
                            print(f"[serial_bridge] Backend connection error: {exc}")
                finally:
                    ser.close()
            except serial.SerialException as exc:
                print(f"[serial_bridge] Serial disconnected ({exc}); retrying in 2s...")
                time.sleep(2.0)
            except KeyboardInterrupt:
                print("\n[serial_bridge] Stopped by user.")
                return 0


def main() -> int:
    load_dotenv(override=False)
    parser = argparse.ArgumentParser(description="AeroGuard USB Serial Bridge & Mock Simulator")
    parser.add_argument("--port", type=str, default=None, help="ESP32 serial port (e.g. COM3)")
    parser.add_argument("--baud", type=int, default=115200, help="Serial baud rate (default: 115200)")
    parser.add_argument("--mock", action="store_true", help="Run hardware-free mock simulator")
    parser.add_argument(
        "--scenario",
        choices=[
            "clean_air",
            "steam",
            "ethanol",
            "gas",
            "smoke",
            "dht_fail",
            "g_pinned",
            "reboot",
            "disconnect",
        ],
        default="clean_air",
        help="Mock simulation scenario",
    )
    parser.add_argument("--interval", type=float, default=1.0, help="Mock send interval in seconds")
    parser.add_argument("--duration", type=float, default=0.0, help="Mock duration in seconds (0=forever)")
    parser.add_argument("--skip-warmup", action="store_true", help="Start mock uptime past warm-up")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Backend base URL")
    parser.add_argument(
        "--device-key",
        default=os.getenv("AEROGUARD_DEVICE_KEY", ""),
        help="X-Device-Key (defaults to AEROGUARD_DEVICE_KEY env var)",
    )
    args = parser.parse_args()

    if not args.device_key:
        print("Error: --device-key or AEROGUARD_DEVICE_KEY must be set.", file=sys.stderr)
        return 2

    if args.mock:
        try:
            return run_mock_bridge(
                url=args.url,
                device_key=args.device_key,
                scenario=args.scenario,
                interval=args.interval,
                duration=args.duration,
                skip_warmup=args.skip_warmup,
            )
        except KeyboardInterrupt:
            print("\n[mock] Stopped by user.")
            return 0

    if not args.port:
        print("Error: Specify --port <COMx> or --mock.", file=sys.stderr)
        return 2

    return run_serial_bridge(
        port=args.port,
        baud=args.baud,
        url=args.url,
        device_key=args.device_key,
    )


if __name__ == "__main__":
    sys.exit(main())
