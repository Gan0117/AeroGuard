"""Typed YAML config loader and environment secrets loader (DR-05, NFR-M-06, NFR-S-03)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Literal, Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from aeroguard.schemas import ApsBand, ConfigurationMode, SystemStatus


class DeviceHealthConfig(BaseModel):
    warmup_seconds: int = Field(default=60, ge=0)
    stale_g_seconds: int = Field(default=5, ge=1)
    stale_th_seconds: int = Field(default=10, ge=1)
    pinned_g_count: int = Field(default=5, ge=1)


class WindowConfig(BaseModel):
    window_seconds: int = Field(default=10, ge=2)
    hop_seconds: int = Field(default=1, ge=1)
    min_completeness: float = Field(default=0.8, gt=0.0, le=1.0)


class DecisionConfig(BaseModel):
    mute_duration_seconds: int = Field(default=300, ge=1)
    episode_end_non_alert_windows: int = Field(default=3, ge=1)


class SystemConfig(BaseModel):
    config_version: str = "0.2"
    active_configuration: ConfigurationMode = "hybrid"
    device_health: DeviceHealthConfig = Field(default_factory=DeviceHealthConfig)
    window: WindowConfig = Field(default_factory=WindowConfig)
    decision: DecisionConfig = Field(default_factory=DecisionConfig)


class UniverseSpec(BaseModel):
    min: float
    max: float
    step: float


class MembershipFunctionSpec(BaseModel):
    type: Literal["trapmf", "trimf"]
    params: list[float]


class ApsBandThresholds(BaseModel):
    low_max: float = 35.0
    moderate_max: float = 65.0


class FuzzyRuleSpec(BaseModel):
    description: str
    consequent: ApsBand


class FuzzyConfig(BaseModel):
    universes: dict[str, UniverseSpec]
    membership_functions: dict[str, dict[str, MembershipFunctionSpec]]
    aps_bands: ApsBandThresholds = Field(default_factory=ApsBandThresholds)
    rules: dict[str, FuzzyRuleSpec]


class FusionConfig(BaseModel):
    override_gas_dev_pct: float = Field(default=60.0, gt=0.0, le=100.0)
    fusion_table: dict[str, dict[ApsBand, SystemStatus]]


class AppConfig(BaseModel):
    system: SystemConfig
    fuzzy: FuzzyConfig
    fusion: FusionConfig
    rule_config_version: str


class RuntimeSecrets(BaseModel):
    device_key: str
    dashboard_user: str
    dashboard_password: str
    db_path: Path = Path("data/aeroguard.db")
    host: str = "127.0.0.1"
    port: int = 8000


def _read_yaml(path: Path) -> tuple[bytes, dict]:
    if not path.exists():
        raise FileNotFoundError(f"Required config file not found: {path}")
    raw_bytes = path.read_bytes()
    data = yaml.safe_load(raw_bytes) or {}
    return raw_bytes, data


def load_app_config(config_dir: Path = Path("config")) -> AppConfig:
    """Load system, fuzzy, and fusion YAML configs and compute SHA-256 version hash."""
    sys_bytes, sys_data = _read_yaml(config_dir / "system.yaml")
    fuz_bytes, fuz_data = _read_yaml(config_dir / "fuzzy.yaml")
    fus_bytes, fus_data = _read_yaml(config_dir / "fusion.yaml")

    hasher = hashlib.sha256()
    for name, payload in (
        (b"system.yaml", sys_bytes),
        (b"fuzzy.yaml", fuz_bytes),
        (b"fusion.yaml", fus_bytes),
    ):
        hasher.update(name)
        hasher.update(b"\x00")
        hasher.update(payload)
        hasher.update(b"\x00")

    return AppConfig(
        system=SystemConfig.model_validate(sys_data),
        fuzzy=FuzzyConfig.model_validate(fuz_data),
        fusion=FusionConfig.model_validate(fus_data),
        rule_config_version=hasher.hexdigest()[:16],
    )


def load_runtime_secrets(env_file: Optional[Path] = Path(".env")) -> RuntimeSecrets:
    """Load credentials and runtime settings from environment / untracked .env file."""
    if env_file is not None and env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False)
    else:
        load_dotenv(override=False)

    device_key = os.getenv("AEROGUARD_DEVICE_KEY", "").strip()
    dashboard_user = os.getenv("AEROGUARD_DASHBOARD_USER", "operator").strip() or "operator"
    dashboard_password = os.getenv("AEROGUARD_DASHBOARD_PASSWORD", "").strip()

    if not device_key:
        raise ValueError("AEROGUARD_DEVICE_KEY must be set in environment or .env")
    if not dashboard_password:
        raise ValueError("AEROGUARD_DASHBOARD_PASSWORD must be set in environment or .env")

    db_path = Path(os.getenv("AEROGUARD_DB_PATH", "data/aeroguard.db").strip() or "data/aeroguard.db")
    host = os.getenv("AEROGUARD_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("AEROGUARD_PORT", "8000"))

    return RuntimeSecrets(
        device_key=device_key,
        dashboard_user=dashboard_user,
        dashboard_password=dashboard_password,
        db_path=db_path,
        host=host,
        port=port,
    )
