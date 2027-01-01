"""Interactive data collection & labelling CLI for AeroGuard (FR-DC-01 to FR-DC-08).

Usage examples:
  1. List available serial ports:
       python -m aeroguard.ml.record --list-ports

  2. Record live from ESP32 on COM3:
       python -m aeroguard.ml.record --port COM3 --session-id S20261214_01

  3. Dry-run / practice without hardware using mock telemetry:
       python -m aeroguard.ml.record --mock --warmup-seconds 5
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import serial
from pydantic import ValidationError
from serial.tools import list_ports

from aeroguard.schemas import RecordingRow, TelemetryMessage

CSV_COLUMNS = [
    "received_at_utc",
    "session_id",
    "trial_id",
    "device_id",
    "seq",
    "uptime_ms",
    "g_raw",
    "t_c",
    "h_rh",
    "dht_ok",
    "label",
    "sub_label",
    "stimulus_onset",
]

SHORTCUTS: dict[str, tuple[str, str]] = {
    "n": ("normal", ""),
    "normal": ("normal", ""),
    "st": ("interference", "steam"),
    "steam": ("interference", "steam"),
    "et": ("interference", "ethanol"),
    "ethanol": ("interference", "ethanol"),
    "g": ("gas", ""),
    "gas": ("gas", ""),
    "sm": ("smoke", ""),
    "smoke": ("smoke", ""),
}


@dataclass
class RecorderState:
    session_id: str
    warmup_seconds: int
    recovery_tol: float
    csv_path: Path
    meta_path: Path

    lock: threading.Lock = field(default_factory=threading.Lock)
    stop_event: threading.Event = field(default_factory=threading.Event)

    session_start_monotonic: float = field(default_factory=time.monotonic)
    current_label: str = "warmup"
    current_sub_label: str = ""
    current_trial_id: str = ""
    trial_counter: int = 0
    pending_onset: bool = False

    baseline_g: Optional[float] = None
    recent_g: deque[int] = field(default_factory=lambda: deque(maxlen=10))

    latest_msg: Optional[TelemetryMessage] = None
    accepted_count: int = 0
    rejected_count: int = 0
    trial_counts: Counter = field(default_factory=Counter)

    def warmup_remaining_s(self) -> int:
        elapsed = time.monotonic() - self.session_start_monotonic
        rem = int(math.ceil(self.warmup_seconds - elapsed))
        return max(0, rem)

    def is_recovered(self) -> tuple[bool, str]:
        if self.latest_msg is None:
            return False, "No telemetry received yet."
        if self.baseline_g is None:
            return False, "Clean-air baseline not set yet (wait for warm-up or run 'baseline')."
        diff = abs(self.latest_msg.g_raw - self.baseline_g)
        if diff <= self.recovery_tol:
            return True, f"Recovered (g_raw={self.latest_msg.g_raw}, baseline={self.baseline_g:.1f}, |diff|={diff:.1f} <= {self.recovery_tol})."
        return False, f"NOT recovered (g_raw={self.latest_msg.g_raw}, baseline={self.baseline_g:.1f}, |diff|={diff:.1f} > {self.recovery_tol})."


def list_serial_ports() -> None:
    ports = list(list_ports.comports())
    if not ports:
        print("No serial ports detected.")
        return
    print("Available serial ports:")
    for p in ports:
        print(f"  {p.device:<8} - {p.description}")


def _mock_telemetry_generator(state: RecorderState):
    """Yields 1 Hz realistic JSON lines for hardware-free practice."""
    seq = 0
    start = time.monotonic()
    g_val = 420.0
    t_val = 27.5
    h_val = 62.0

    while not state.stop_event.is_set():
        with state.lock:
            lbl = state.current_label
            sub = state.current_sub_label

        target_g = 420.0
        target_h = 62.0
        if lbl == "gas":
            target_g = 1800.0
        elif lbl == "smoke":
            target_g = 1500.0
        elif lbl == "interference" and sub == "steam":
            target_g = 520.0
            target_h = 85.0
        elif lbl == "interference" and sub == "ethanol":
            target_g = 1100.0

        g_val += (target_g - g_val) * 0.25 + random.uniform(-8, 8)
        h_val += (target_h - h_val) * 0.20 + random.uniform(-0.3, 0.3)
        t_val += random.uniform(-0.05, 0.05)

        payload = {
            "device_id": "esp32-mock-01",
            "fw_version": "0.1.0-mock",
            "seq": seq,
            "uptime_ms": int((time.monotonic() - start) * 1000),
            "g_raw": max(0, min(4095, int(round(g_val)))),
            "t_c": round(t_val, 2),
            "h_rh": round(max(0.0, min(100.0, h_val)), 2),
            "dht_ok": True,
        }
        seq += 1
        yield json.dumps(payload)
        time.sleep(1.0)


def _serial_telemetry_generator(port: str, baud: int, state: RecorderState):
    """Yields newline-delimited JSON lines from an ESP32 serial port.

    Keeps DTR/RTS de-asserted on open so CP210x/CH340 ESP32 auto-reset circuits
    do not hold the board in reset on Windows.
    """
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baud
    ser.timeout = 1.0
    ser.dtr = False
    ser.rts = False
    ser.open()
    try:
        ser.reset_input_buffer()
        while not state.stop_event.is_set():
            raw_bytes = ser.readline()
            if not raw_bytes:
                continue
            line = raw_bytes.decode("utf-8", errors="replace").strip()
            if line:
                yield line
    finally:
        ser.close()


def _reader_worker(line_iter, state: RecorderState, csv_writer: csv.DictWriter, csv_file) -> None:
    for line in line_iter:
        if state.stop_event.is_set():
            break
        if not line.startswith("{"):
            # Ignore ESP32 bootloader text lines
            continue

        try:
            data = json.loads(line)
            msg = TelemetryMessage.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as exc:
            with state.lock:
                state.rejected_count += 1
            print(f"\n[WARN] Rejected invalid telemetry: {exc}")
            continue

        now_utc = datetime.now(timezone.utc)

        with state.lock:
            state.latest_msg = msg
            state.recent_g.append(msg.g_raw)

            # Auto-transition from warmup -> recovery once warm-up finishes
            if state.current_label == "warmup" and state.warmup_remaining_s() == 0:
                state.current_label = "recovery"
                if state.baseline_g is None and len(state.recent_g) > 0:
                    state.baseline_g = sum(state.recent_g) / len(state.recent_g)
                print(
                    f"\n[INFO] Warm-up complete! Clean-air baseline initialized to "
                    f"{state.baseline_g:.1f}. Ready for trials."
                )

            onset_flag = False
            if state.pending_onset and state.current_trial_id:
                onset_flag = True
                state.pending_onset = False

            row = RecordingRow(
                received_at_utc=now_utc,
                session_id=state.session_id,
                trial_id=state.current_trial_id,
                device_id=msg.device_id,
                seq=msg.seq,
                uptime_ms=msg.uptime_ms,
                g_raw=msg.g_raw,
                t_c=msg.t_c,
                h_rh=msg.h_rh,
                dht_ok=msg.dht_ok,
                label=state.current_label,  # type: ignore[arg-type]
                sub_label=state.current_sub_label,  # type: ignore[arg-type]
                stimulus_onset=onset_flag,
            )

            csv_writer.writerow(
                {
                    "received_at_utc": row.received_at_utc.isoformat(),
                    "session_id": row.session_id,
                    "trial_id": row.trial_id,
                    "device_id": row.device_id,
                    "seq": row.seq,
                    "uptime_ms": row.uptime_ms,
                    "g_raw": row.g_raw,
                    "t_c": "" if row.t_c is None else row.t_c,
                    "h_rh": "" if row.h_rh is None else row.h_rh,
                    "dht_ok": row.dht_ok,
                    "label": row.label,
                    "sub_label": row.sub_label,
                    "stimulus_onset": row.stimulus_onset,
                }
            )
            csv_file.flush()
            state.accepted_count += 1


def _print_help() -> None:
    print(
        "\nCommands:\n"
        "  s | status                  Show live sensor values, baseline & trial counts\n"
        "  b | baseline                Set/update clean-air baseline from recent readings\n"
        "  start <type> [--force]      Start trial. Types:\n"
        "                                n / normal\n"
        "                                st / steam     (interference + steam)\n"
        "                                et / ethanol   (interference + ethanol)\n"
        "                                g / gas\n"
        "                                sm / smoke\n"
        "  o | onset                   Mark stimulus_onset=True on the next sample\n"
        "  e | end                     End current trial & enter clean-air recovery\n"
        "  h | help                    Show this help message\n"
        "  q | quit                    Stop recording and save session summary\n"
    )


def _print_status(state: RecorderState) -> None:
    with state.lock:
        msg = state.latest_msg
        rem = state.warmup_remaining_s()
        rec_ok, rec_msg = state.is_recovered()
        print("\n--- Live Status ---")
        print(f"Session      : {state.session_id}")
        print(f"State        : {state.current_label}" + (f" ({state.current_sub_label})" if state.current_sub_label else ""))
        print(f"Active Trial : {state.current_trial_id or '(none)'}")
        if rem > 0:
            print(f"Warm-up left : {rem} s")
        if msg:
            t_str = f"{msg.t_c:.2f} C" if msg.t_c is not None else "NULL"
            h_str = f"{msg.h_rh:.2f} %RH" if msg.h_rh is not None else "NULL"
            print(f"Latest       : seq={msg.seq} | G={msg.g_raw} | T={t_str} | H={h_str} | dht_ok={msg.dht_ok}")
        else:
            print("Latest       : (waiting for first packet...)")
        print(f"Recovery     : {'OK' if rec_ok else 'WAIT'} - {rec_msg}")
        print(f"Samples      : accepted={state.accepted_count}, rejected={state.rejected_count}")
        print(f"Trials done  : {dict(state.trial_counts)}")
        print("-------------------")


def run_cli(args: argparse.Namespace) -> int:
    if args.list_ports:
        list_serial_ports()
        return 0

    if not args.mock and not args.port:
        print("Error: Please specify --port <COMx> (use --list-ports to find it) or --mock.", file=sys.stderr)
        return 2

    session_id = args.session_id or datetime.now().strftime("S%Y%m%d_%H%M%S")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    csv_path = out_dir / f"{session_id}.csv"
    meta_path = out_dir / f"{session_id}_meta.json"
    if csv_path.exists():
        print(f"Error: {csv_path} already exists! Raw recordings are immutable (FR-DC-08). Use a new --session-id.", file=sys.stderr)
        return 1

    # Collect session setup metadata (FR-DC-01)
    location = args.location or input("Location (e.g. Lab A / Bedroom): ").strip() or "unspecified"
    ventilation = args.ventilation or input("Ventilation (e.g. window open / AC / fan): ").strip() or "unspecified"
    notes = args.notes or input("Session notes (optional): ").strip()

    meta = {
        "session_id": session_id,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "ended_at_utc": None,
        "source": "mock" if args.mock else f"serial:{args.port}@{args.baud}",
        "location": location,
        "ventilation": ventilation,
        "warmup_seconds": args.warmup_seconds,
        "recovery_tolerance_adc": args.recovery_tol,
        "notes": notes,
        "trial_counts": {},
        "accepted_samples": 0,
        "rejected_samples": 0,
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    state = RecorderState(
        session_id=session_id,
        warmup_seconds=args.warmup_seconds,
        recovery_tol=args.recovery_tol,
        csv_path=csv_path,
        meta_path=meta_path,
    )

    print(f"\n[AeroGuard Recorder] Session {session_id}")
    print(f"  CSV  : {csv_path}")
    print(f"  Meta : {meta_path}")
    print(f"  Warm-up: {args.warmup_seconds} s | Recovery tolerance: +/- {args.recovery_tol} ADC")
    _print_help()

    with csv_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        csv_file.flush()

        line_iter = (
            _mock_telemetry_generator(state)
            if args.mock
            else _serial_telemetry_generator(args.port, args.baud, state)
        )
        worker = threading.Thread(
            target=_reader_worker,
            args=(line_iter, state, writer, csv_file),
            daemon=True,
        )
        worker.start()

        try:
            while True:
                raw_cmd = input("\nrecord> ").strip()
                if not raw_cmd:
                    continue
                parts = raw_cmd.split()
                cmd = parts[0].lower()

                if cmd in ("h", "help"):
                    _print_help()
                elif cmd in ("s", "status"):
                    _print_status(state)
                elif cmd in ("b", "baseline"):
                    with state.lock:
                        if state.current_trial_id:
                            print("[WARN] Cannot update baseline during an active trial. Run 'end' first.")
                        elif not state.recent_g:
                            print("[WARN] No readings received yet.")
                        else:
                            state.baseline_g = sum(state.recent_g) / len(state.recent_g)
                            if state.current_label == "warmup":
                                state.current_label = "recovery"
                            print(f"[OK] Clean-air baseline set to {state.baseline_g:.1f} (from {len(state.recent_g)} samples).")
                elif cmd == "start" or cmd in SHORTCUTS:
                    if cmd == "start":
                        if len(parts) < 2 or parts[1].lower() not in SHORTCUTS:
                            print("[ERR] Usage: start <n|st|et|g|sm> [--force]")
                            continue
                        key = parts[1].lower()
                        force = "--force" in parts[2:]
                    else:
                        key = cmd
                        force = "--force" in parts[1:]

                    label, sub_label = SHORTCUTS[key]
                    with state.lock:
                        if state.current_trial_id:
                            print(f"[WARN] Trial {state.current_trial_id} is already running. Run 'end' first.")
                            continue
                        if state.warmup_remaining_s() > 0 and not force:
                            print(f"[BLOCKED] Warm-up still in progress ({state.warmup_remaining_s()} s left). Pass --force to override.")
                            continue
                        rec_ok, rec_msg = state.is_recovered()
                        if not rec_ok and not force:
                            print(f"[BLOCKED] Recovery gate (FR-DC-04): {rec_msg} Wait until recovered or pass --force.")
                            continue
                        state.trial_counter += 1
                        state.current_trial_id = f"T{state.trial_counter:03d}"
                        state.current_label = label
                        state.current_sub_label = sub_label
                        state.pending_onset = False
                        count_key = f"{label}:{sub_label}" if sub_label else label
                        state.trial_counts[count_key] += 1
                        print(f"[START] {state.current_trial_id} -> {count_key}. Type 'o' at stimulus onset, 'e' to end.")
                elif cmd in ("o", "onset"):
                    with state.lock:
                        if not state.current_trial_id:
                            print("[WARN] No active trial. Start a trial first.")
                        else:
                            state.pending_onset = True
                            print(f"[ONSET] Marked stimulus_onset=True for next sample in {state.current_trial_id}.")
                elif cmd in ("e", "end"):
                    with state.lock:
                        if not state.current_trial_id:
                            print("[WARN] No active trial to end.")
                        else:
                            ended = state.current_trial_id
                            state.current_trial_id = ""
                            state.current_label = "recovery"
                            state.current_sub_label = ""
                            state.pending_onset = False
                            print(f"[END] {ended} finished. Now in clean-air recovery (ventilate until baseline).")
                elif cmd in ("q", "quit", "exit"):
                    with state.lock:
                        if state.current_trial_id:
                            print(f"[WARN] Ending active trial {state.current_trial_id} before quitting.")
                            state.current_trial_id = ""
                            state.current_label = "recovery"
                            state.current_sub_label = ""
                    break
                else:
                    print(f"[ERR] Unknown command '{raw_cmd}'. Type 'help' for options.")
        except (KeyboardInterrupt, EOFError):
            print("\n[INFO] Stopping recorder...")
        finally:
            state.stop_event.set()
            worker.join(timeout=2.5)

    # Finalize metadata
    meta["ended_at_utc"] = datetime.now(timezone.utc).isoformat()
    meta["trial_counts"] = dict(state.trial_counts)
    meta["accepted_samples"] = state.accepted_count
    meta["rejected_samples"] = state.rejected_count
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    tc = state.trial_counts
    print("\n=== Session Complete ===")
    print(f"Saved immutable CSV : {csv_path} ({state.accepted_count} samples)")
    print(f"Saved metadata JSON : {meta_path}")
    print("\nCopy this row into docs/dataset_log.md:")
    print(
        f"| {session_id} | {datetime.now().strftime('%Y-%m-%d')} | {location} | {ventilation} | "
        f"{tc.get('normal', 0)} | {tc.get('interference:steam', 0)} | {tc.get('interference:ethanol', 0)} | "
        f"{tc.get('gas', 0)} | {tc.get('smoke', 0)} | pending | {notes or '-'} |"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AeroGuard Data Collection & Labelling CLI")
    parser.add_argument("--list-ports", action="store_true", help="List available serial COM ports and exit")
    parser.add_argument("--port", type=str, default=None, help="Serial port (e.g. COM3)")
    parser.add_argument("--baud", type=int, default=115200, help="Serial baud rate (default: 115200)")
    parser.add_argument("--mock", action="store_true", help="Use synthetic 1 Hz telemetry for testing without hardware")
    parser.add_argument("--session-id", type=str, default=None, help="Unique session ID (default: SYYYYMMDD_HHMMSS)")
    parser.add_argument("--warmup-seconds", type=int, default=180, help="Warm-up duration in seconds (default: 180)")
    parser.add_argument("--recovery-tol", type=float, default=80.0, help="Clean-air recovery tolerance in ADC counts (default: 80)")
    parser.add_argument("--out-dir", type=str, default="data/raw", help="Output directory for raw CSVs (default: data/raw)")
    parser.add_argument("--location", type=str, default=None, help="Session location")
    parser.add_argument("--ventilation", type=str, default=None, help="Ventilation condition")
    parser.add_argument("--notes", type=str, default=None, help="Session notes")
    return parser


def main() -> None:
    parser = build_parser()
    sys.exit(run_cli(parser.parse_args()))


if __name__ == "__main__":
    main()
