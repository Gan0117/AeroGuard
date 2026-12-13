"""Unit tests for TelemetryMessage, RecordingRow, and record.py helpers."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from aeroguard.schemas import RecordingRow, TelemetryMessage


def test_valid_telemetry_with_dht():
    msg = TelemetryMessage(
        device_id="esp32-node-01",
        fw_version="0.1.0",
        seq=0,
        uptime_ms=1000,
        g_raw=450,
        t_c=27.5,
        h_rh=61.2,
        dht_ok=True,
    )
    assert msg.g_raw == 450
    assert msg.dht_ok is True


def test_valid_telemetry_dht_failed():
    msg = TelemetryMessage(
        device_id="esp32-node-01",
        fw_version="0.1.0",
        seq=1,
        uptime_ms=2000,
        g_raw=455,
        t_c=None,
        h_rh=None,
        dht_ok=False,
    )
    assert msg.t_c is None
    assert msg.h_rh is None


def test_invalid_telemetry_out_of_range_g():
    with pytest.raises(ValidationError):
        TelemetryMessage(
            device_id="esp32-node-01",
            fw_version="0.1.0",
            seq=2,
            uptime_ms=3000,
            g_raw=5000,
            t_c=25.0,
            h_rh=50.0,
            dht_ok=True,
        )


def test_invalid_telemetry_dht_inconsistent():
    with pytest.raises(ValidationError):
        TelemetryMessage(
            device_id="esp32-node-01",
            fw_version="0.1.0",
            seq=3,
            uptime_ms=4000,
            g_raw=400,
            t_c=25.0,
            h_rh=50.0,
            dht_ok=False,
        )


def test_recording_row_requires_sub_label_for_interference():
    with pytest.raises(ValidationError):
        RecordingRow(
            received_at_utc=datetime.now(timezone.utc),
            session_id="S20261214_01",
            trial_id="T001",
            device_id="esp32-node-01",
            seq=10,
            uptime_ms=10000,
            g_raw=500,
            t_c=27.0,
            h_rh=75.0,
            dht_ok=True,
            label="interference",
            sub_label="",
            stimulus_onset=True,
        )
