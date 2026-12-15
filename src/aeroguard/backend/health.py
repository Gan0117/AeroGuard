"""Device-health monitor and sequence/reboot validator (FR-BE-04, FR-BE-05, FR-DH-01 to FR-DH-06)."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from aeroguard.backend.config_loader import DeviceHealthConfig
from aeroguard.schemas import HealthState, TelemetryMessage


@dataclass
class IngestResult:
    accepted: bool
    reason: Optional[str] = None  # "duplicate" | "out_of_order"
    restarted: bool = False


class DeviceHealthMonitor:
    """Tracks node connectivity, warm-up, reboots, pinned G, and DHT22 staleness."""

    def __init__(
        self,
        config: DeviceHealthConfig,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._config = config
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()

        # Counters (FR-BE-02, FR-BE-04, FR-BE-09)
        self.accepted_count: int = 0
        self.rejected_count: int = 0
        self.duplicate_count: int = 0
        self.out_of_order_count: int = 0

        # Node tracking state
        self.last_seq: Optional[int] = None
        self.last_uptime_ms: Optional[int] = None
        self.last_valid_rx_at: Optional[datetime] = None
        self.boot_rx_at: Optional[datetime] = None

        self.last_g_raw: Optional[int] = None
        self.pinned_g_streak: int = 0

        self.last_valid_dht_at: Optional[datetime] = None
        self.last_valid_t_c: Optional[float] = None
        self.last_valid_h_rh: Optional[float] = None

    def increment_rejected(self) -> None:
        with self._lock:
            self.rejected_count += 1

    def ingest(
        self,
        msg: TelemetryMessage,
        received_at: Optional[datetime] = None,
    ) -> IngestResult:
        """Validate sequence/reboot continuity and update device-health state."""
        now = received_at or self._clock()
        with self._lock:
            restarted = False
            if self.last_uptime_ms is not None and (
                msg.uptime_ms < self.last_uptime_ms
                or (msg.seq == 0 and self.last_seq is not None and self.last_seq > 0)
            ):
                # FR-BE-05: node restart detected; reset sequence and DHT baseline
                restarted = True
                self.last_seq = None
                self.pinned_g_streak = 0
                self.last_valid_dht_at = None
                self.last_valid_t_c = None
                self.last_valid_h_rh = None
                self.boot_rx_at = now

            if not restarted and self.last_seq is not None:
                if msg.seq == self.last_seq:
                    self.duplicate_count += 1
                    return IngestResult(accepted=False, reason="duplicate", restarted=False)
                if msg.seq < self.last_seq:
                    self.out_of_order_count += 1
                    return IngestResult(accepted=False, reason="out_of_order", restarted=False)

            self.accepted_count += 1
            self.last_seq = msg.seq
            self.last_uptime_ms = msg.uptime_ms
            self.last_valid_rx_at = now
            if self.boot_rx_at is None:
                self.boot_rx_at = now

            self.last_g_raw = msg.g_raw
            if msg.g_raw in (0, 4095):
                self.pinned_g_streak += 1
            else:
                self.pinned_g_streak = 0

            if msg.dht_ok and msg.t_c is not None and msg.h_rh is not None:
                self.last_valid_dht_at = now
                self.last_valid_t_c = msg.t_c
                self.last_valid_h_rh = msg.h_rh

            return IngestResult(accepted=True, reason=None, restarted=restarted)

    def evaluate(self, now: Optional[datetime] = None) -> HealthState:
        """Evaluate current device health in strict precedence: UNAVAILABLE > FAULT > WARMING_UP > OK."""
        ref = now or self._clock()
        with self._lock:
            if self.last_valid_rx_at is None:
                return HealthState(
                    status="UNAVAILABLE",
                    cause="No telemetry has been received from the sensor node yet.",
                    warmup_remaining_s=self._config.warmup_seconds,
                    seconds_since_last_msg=0.0,
                )

            elapsed_rx = max(0.0, (ref - self.last_valid_rx_at).total_seconds())
            if elapsed_rx > self._config.stale_g_seconds:
                return HealthState(
                    status="UNAVAILABLE",
                    cause=f"No data from the sensor node for {elapsed_rx:.1f} seconds.",
                    warmup_remaining_s=0,
                    seconds_since_last_msg=elapsed_rx,
                )

            # Check DHT22 freshness (FR-DH-03, FR-DH-04)
            dht_stale = False
            if self.last_valid_dht_at is None:
                boot_elapsed = (
                    max(0.0, (ref - self.boot_rx_at).total_seconds())
                    if self.boot_rx_at is not None
                    else 0.0
                )
                if boot_elapsed >= self._config.stale_th_seconds:
                    dht_stale = True
            else:
                dht_elapsed = max(0.0, (ref - self.last_valid_dht_at).total_seconds())
                if dht_elapsed > self._config.stale_th_seconds:
                    dht_stale = True

            eff_t = None if dht_stale else self.last_valid_t_c
            eff_h = None if dht_stale else self.last_valid_h_rh

            # Pinned gas sensor check (FR-DH-03)
            if self.pinned_g_streak >= self._config.pinned_g_count:
                return HealthState(
                    status="FAULT",
                    cause=(
                        f"Gas sensor reading stayed pinned at {self.last_g_raw} "
                        f"for {self.pinned_g_streak} consecutive samples."
                    ),
                    warmup_remaining_s=0,
                    seconds_since_last_msg=elapsed_rx,
                    effective_t_c=eff_t,
                    effective_h_rh=eff_h,
                )

            if dht_stale:
                return HealthState(
                    status="FAULT",
                    cause=(
                        f"Temperature and humidity readings were unavailable or stale "
                        f"for more than {self._config.stale_th_seconds} seconds."
                    ),
                    warmup_remaining_s=0,
                    seconds_since_last_msg=elapsed_rx,
                    effective_t_c=None,
                    effective_h_rh=None,
                )

            # Warm-up check (FR-DH-01)
            warmup_ms = self._config.warmup_seconds * 1000
            if self.last_uptime_ms is not None and self.last_uptime_ms < warmup_ms:
                rem_s = int(math.ceil((warmup_ms - self.last_uptime_ms) / 1000.0))
                return HealthState(
                    status="WARMING_UP",
                    cause=f"Sensor is warming up ({rem_s} seconds remaining). Readings are not yet trusted.",
                    warmup_remaining_s=rem_s,
                    seconds_since_last_msg=elapsed_rx,
                    effective_t_c=eff_t,
                    effective_h_rh=eff_h,
                )

            return HealthState(
                status="OK",
                cause=None,
                warmup_remaining_s=0,
                seconds_since_last_msg=elapsed_rx,
                effective_t_c=eff_t,
                effective_h_rh=eff_h,
            )
