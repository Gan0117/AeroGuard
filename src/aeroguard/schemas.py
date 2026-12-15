"""Shared Pydantic schemas for AeroGuard (requirement.md Section 5 & system_architecture.md Section 3.3)."""

from __future__ import annotations

import math
from datetime import datetime
from enum import Enum
from typing import Any, Literal, Optional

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


HealthStatus = Literal["OK", "WARMING_UP", "UNAVAILABLE", "FAULT"]
ApsBand = Literal["low", "moderate", "high"]
SourceType = Literal["live", "replay"]
ConfigurationMode = Literal["fixed_threshold", "ml_only", "hybrid", "fuzzy_only"]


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
        if self.t_c is not None and not math.isfinite(self.t_c):
            raise ValueError("t_c must be a finite float")
        if self.h_rh is not None and not math.isfinite(self.h_rh):
            raise ValueError("h_rh must be a finite float")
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


class HealthState(BaseModel):
    """Device-health monitor evaluation result (FR-DH-01 to FR-DH-06)."""

    status: HealthStatus
    cause: Optional[str] = None
    warmup_remaining_s: int = 0
    seconds_since_last_msg: float = 0.0
    effective_t_c: Optional[float] = None
    effective_h_rh: Optional[float] = None


class FeatureWindow(BaseModel):
    """Sliding-window temporal feature vector (FR-FE-01 to FR-FE-08)."""

    is_complete: bool
    sample_count: int
    clean_air_ref: float
    g_mean: float
    g_std: float
    g_max: float
    gas_dev_pct: float
    gas_rate_pct_s: float
    t_mean: Optional[float] = None
    t_dev: Optional[float] = None
    temp_rate_c_min: Optional[float] = None
    h_mean: Optional[float] = None
    h_dev: Optional[float] = None
    hum_rate_rh_s: Optional[float] = None


class PredictionResult(BaseModel):
    """ML classifier output with model scores (FR-ML-06)."""

    predicted_class: EventClass
    model_scores: dict[str, float]
    model_version: str


class FuzzyResult(BaseModel):
    """Mamdani fuzzy inference output (FR-FZ-01, FR-FZ-06, FR-FZ-07)."""

    aps: float = Field(..., ge=0.0, le=100.0)
    aps_band: ApsBand
    fired_rules: dict[str, float]


class DecisionResult(BaseModel):
    """Final decision and faithful explanation payload (FR-DR-01, FR-EX-01 to FR-EX-07)."""

    status: SystemStatus
    episode_id: Optional[str] = None
    predicted_class: Optional[EventClass] = None
    model_scores: Optional[dict[str, float]] = None
    aps: Optional[float] = None
    aps_band: Optional[ApsBand] = None
    fired_rules: dict[str, float] = Field(default_factory=dict)
    feature_values: Optional[dict[str, Any]] = None
    fusion_cell: Optional[str] = None
    override_applied: bool = False
    health_cause: Optional[str] = None
    explanation_text: str
    model_version: str = "none"
    rule_config_version: str = ""


class TelemetryAck(BaseModel):
    """Response returned to node / serial bridge / replay after telemetry ingest."""

    accepted: bool
    reason: Optional[str] = None
    status: SystemStatus
    muted: bool = False
    episode_id: Optional[str] = None


class LoginRequest(BaseModel):
    """Dashboard login payload (FR-UI-10)."""

    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class LoginResponse(BaseModel):
    """Dashboard authentication response."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    operator_role: str


class StatusResponse(BaseModel):
    """Current system status snapshot exposed at GET /api/v1/status (FR-BE-08)."""

    status: SystemStatus
    episode_id: Optional[str] = None
    source: SourceType = "live"
    configuration: str = "hybrid"
    predicted_class: Optional[EventClass] = None
    model_scores: Optional[dict[str, float]] = None
    aps: Optional[float] = None
    aps_band: Optional[ApsBand] = None
    fired_rules: dict[str, float] = Field(default_factory=dict)
    fusion_cell: Optional[str] = None
    override_applied: bool = False
    explanation_text: str
    muted: bool = False
    mute_remaining_s: int = 0
    health: HealthState
    latest_g_raw: Optional[int] = None
    latest_t_c: Optional[float] = None
    latest_h_rh: Optional[float] = None
    last_message_utc: Optional[str] = None
    disclaimer: str = (
        "Supplementary screening prototype only — NOT a certified life-safety gas or smoke alarm."
    )


class HealthResponse(BaseModel):
    """Backend health and diagnostic counters exposed at GET /api/v1/health (FR-BE-09)."""

    uptime_s: float
    last_message_utc: Optional[str] = None
    accepted_count: int
    rejected_count: int
    duplicate_count: int
    out_of_order_count: int
    current_status: SystemStatus
    rule_config_version: str
    model_version: str = "none"


class FalseAlarmRequest(BaseModel):
    """False-alarm review note payload (FR-HR-05, NFR-S-06)."""

    note: str = Field(default="", max_length=280)


class ReplayStartRequest(BaseModel):
    """Start 1x or max-speed replay from data/samples/."""

    filename: str = Field(..., min_length=1, max_length=128)
    speed: Literal["1x", "max"] = "1x"


class ReplayControlResponse(BaseModel):
    """Response for replay start/stop endpoints."""

    running: bool
    filename: Optional[str] = None
    speed: Optional[str] = None
    processed_rows: int = 0
    message: str
