"""Shared Pydantic schemas for AeroGuard (requirement.md Section 5)."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


class EventClass(str, Enum):
    NORMAL = "normal"
    INTERFERENCE = "interference"
    GAS = "gas"
    SMOKE = "smoke"


class InterferenceSubLabel(str, Enum):
    STEAM = "steam"
    ETHANOL = "ethanol"


class SystemStatus(str, Enum):
    UNAVAILABLE = "UNAVAILABLE"
    FAULT = "FAULT"
    WARMING_UP = "WARMING_UP"
    ALERT = "ALERT"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    MONITORING = "MONITORING"
    NORMAL = "NORMAL"


class TelemetryMessage(BaseModel):
    """Telemetry payload sent by ESP32 node (Section 5.1, FR-BE-01, FR-BE-02)."""

    device_id: str = Field(..., min_length=1, max_length=64)
    fw_version: str = Field(..., min_length=1, max_length=32)
    seq: int = Field(..., ge=0)
    uptime_ms: int = Field(..., ge=0)
    g_raw: int = Field(..., ge=0, le=4095)
    t_c: Optional[float] = Field(default=None, ge=-40.0, le=80.0)
    h_rh: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    dht_ok: bool

    @model_validator(mode="after")
    def validate_dht_consistency(self) -> "TelemetryMessage":
        if self.dht_ok:
            if self.t_c is None or self.h_rh is None:
                raise ValueError("t_c and h_rh must not be null when dht_ok is true")
        else:
            if self.t_c is not None or self.h_rh is not None:
                raise ValueError("t_c and h_rh must be null when dht_ok is false")
        return self


class RecordingRow(BaseModel):
    """Single row in a raw recording CSV (Section 5.2, FR-DC-03)."""

    received_at_utc: datetime
    session_id: str
    trial_id: str = ""
    device_id: str
    seq: int = Field(..., ge=0)
    uptime_ms: int = Field(..., ge=0)
    g_raw: int = Field(..., ge=0, le=4095)
    t_c: Optional[float] = Field(default=None, ge=-40.0, le=80.0)
    h_rh: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    dht_ok: bool
    label: Literal[
        "warmup",
        "recovery",
        "normal",
        "interference",
        "gas",
        "smoke",
    ]
    sub_label: Literal["", "steam", "ethanol"] = ""
    stimulus_onset: bool = False

    @model_validator(mode="after")
    def validate_labels(self) -> "RecordingRow":
        if self.label == "interference" and self.sub_label not in ("steam", "ethanol"):
            raise ValueError("interference trials must specify sub_label: 'steam' or 'ethanol'")
        if self.label != "interference" and self.sub_label != "":
            raise ValueError("sub_label must be empty unless label is 'interference'")
        return self
