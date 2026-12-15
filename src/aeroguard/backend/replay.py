"""CSV replay engine and CLI for AeroGuard (FR-RP-01 to FR-RP-05, FT-15)."""

from __future__ import annotations

import argparse
import csv
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Literal, Optional

import httpx
from dotenv import load_dotenv
from pydantic import ValidationError

from aeroguard.backend.pipeline_runner import PipelineRunner
from aeroguard.ml.record import CSV_COLUMNS
from aeroguard.schemas import TelemetryMessage


class ReplayValidationError(ValueError):
    """Raised when a replay CSV file is missing required columns or has invalid values."""


def _parse_bool(raw: str, field_name: str, row_num: int) -> bool:
    norm = raw.strip().lower()
    if norm in ("true", "1", "yes"):
        return True
    if norm in ("false", "0", "no"):
        return False
    raise ReplayValidationError(f"Row {row_num}: invalid boolean for '{field_name}': {raw!r}")


def _parse_optional_float(raw: str, field_name: str, row_num: int) -> Optional[float]:
    cleaned = raw.strip()
    if cleaned == "" or cleaned.lower() in ("null", "none", "nan"):
        return None
    try:
        return float(cleaned)
    except ValueError as exc:
        raise ReplayValidationError(
            f"Row {row_num}: invalid float for '{field_name}': {raw!r}"
        ) from exc


def validate_and_load_csv(csv_path: Path) -> list[tuple[TelemetryMessage, str]]:
    """Validate CSV headers and every row against TelemetryMessage (FR-RP-03, FT-15)."""
    path = Path(csv_path)
    if not path.exists() or not path.is_file():
        raise ReplayValidationError(f"Replay file not found: {path}")

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise ReplayValidationError("Replay CSV file is empty or missing a header row.")

        missing_cols = [c for c in CSV_COLUMNS if c not in reader.fieldnames]
        if missing_cols:
            raise ReplayValidationError(
                f"Replay CSV is missing required column(s): {', '.join(missing_cols)}"
            )

        rows: list[tuple[TelemetryMessage, str]] = []
        for idx, raw_row in enumerate(reader, start=2):
            try:
                dht_ok = _parse_bool(raw_row["dht_ok"], "dht_ok", idx)
                t_c = _parse_optional_float(raw_row["t_c"], "t_c", idx)
                h_rh = _parse_optional_float(raw_row["h_rh"], "h_rh", idx)
                msg = TelemetryMessage(
                    device_id=str(raw_row["device_id"]).strip(),
                    fw_version="replay",
                    seq=int(raw_row["seq"]),
                    uptime_ms=int(raw_row["uptime_ms"]),
                    g_raw=int(raw_row["g_raw"]),
                    t_c=t_c,
                    h_rh=h_rh,
                    dht_ok=dht_ok,
                )
            except ReplayValidationError:
                raise
            except (ValueError, TypeError, ValidationError) as exc:
                raise ReplayValidationError(f"Row {idx}: invalid telemetry values ({exc})") from exc

            session_id = str(raw_row.get("session_id", "")).strip() or "replay"
            rows.append((msg, session_id))

    if not rows:
        raise ReplayValidationError("Replay CSV contains zero telemetry rows.")
    return rows


class ReplayRunner:
    """Streams validated CSV rows through PipelineRunner at 1x or max speed."""

    def __init__(self, pipeline_runner: PipelineRunner) -> None:
        self._runner = pipeline_runner
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running: bool = False
        self._filename: Optional[str] = None
        self._speed: Optional[str] = None
        self._processed_rows: int = 0
        self._last_error: Optional[str] = None

    def status(self) -> dict:
        with self._lock:
            return {
                "running": self._running,
                "filename": self._filename,
                "speed": self._speed,
                "processed_rows": self._processed_rows,
                "last_error": self._last_error,
            }

    def run_sync(
        self,
        csv_path: Path,
        speed: Literal["1x", "max"] = "max",
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> int:
        """Validate and replay all rows synchronously; returns processed count."""
        rows = validate_and_load_csv(csv_path)
        count = 0
        for msg, session_id in rows:
            if self._stop_event.is_set():
                break
            self._runner.process_telemetry(
                msg,
                source="replay",
                session_id=session_id,
            )
            count += 1
            with self._lock:
                self._processed_rows = count
            if speed == "1x" and count < len(rows):
                sleep_fn(1.0)
        return count

    def start_async(self, csv_path: Path, speed: Literal["1x", "max"] = "1x") -> None:
        """Validate CSV first, then stream rows in a background thread."""
        rows = validate_and_load_csv(csv_path)
        with self._lock:
            if self._running:
                self.stop()
            self._stop_event.clear()
            self._running = True
            self._filename = Path(csv_path).name
            self._speed = speed
            self._processed_rows = 0
            self._last_error = None

            def _worker() -> None:
                try:
                    for idx, (msg, session_id) in enumerate(rows):
                        if self._stop_event.is_set():
                            break
                        self._runner.process_telemetry(
                            msg,
                            source="replay",
                            session_id=session_id,
                        )
                        with self._lock:
                            self._processed_rows = idx + 1
                        if speed == "1x" and idx + 1 < len(rows):
                            if self._stop_event.wait(1.0):
                                break
                except Exception as exc:  # noqa: BLE001
                    with self._lock:
                        self._last_error = str(exc)
                finally:
                    with self._lock:
                        self._running = False

            self._thread = threading.Thread(target=_worker, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        with self._lock:
            self._running = False


def run_http_replay(
    csv_path: Path,
    url: str,
    device_key: str,
    speed: Literal["1x", "max"] = "1x",
) -> int:
    """Replay a validated CSV file over HTTP to a running FastAPI backend."""
    rows = validate_and_load_csv(csv_path)
    endpoint = f"{url.rstrip('/')}/api/v1/telemetry"
    headers = {"X-Device-Key": device_key}
    count = 0
    with httpx.Client(timeout=5.0) as client:
        for msg, session_id in rows:
            resp = client.post(
                endpoint,
                params={"source": "replay", "session_id": session_id},
                json=msg.model_dump(),
                headers=headers,
            )
            resp.raise_for_status()
            ack = resp.json()
            count += 1
            print(
                f"[replay {count}/{len(rows)}] seq={msg.seq} g={msg.g_raw} "
                f"-> status={ack['status']} muted={ack['muted']}"
            )
            if speed == "1x" and count < len(rows):
                time.sleep(1.0)
    return count


def main() -> int:
    load_dotenv(override=False)
    parser = argparse.ArgumentParser(description="AeroGuard CSV Replay CLI")
    parser.add_argument("--file", required=True, type=Path, help="Path to recorded CSV file")
    parser.add_argument("--speed", choices=["1x", "max"], default="1x", help="Replay speed")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Backend base URL")
    parser.add_argument(
        "--device-key",
        default=os.getenv("AEROGUARD_DEVICE_KEY", ""),
        help="X-Device-Key (defaults to AEROGUARD_DEVICE_KEY env var)",
    )
    args = parser.parse_args()

    if not args.device_key:
        print("Error: --device-key or AEROGUARD_DEVICE_KEY is required.", file=sys.stderr)
        return 2

    try:
        total = run_http_replay(args.file, args.url, args.device_key, args.speed)
        print(f"Replay completed: {total} rows processed.")
        return 0
    except ReplayValidationError as exc:
        print(f"Replay validation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
