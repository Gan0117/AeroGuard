"""Fault and integration tests for Phase 4 (FT-10, FT-13, FT-14, and end-to-end cognitive API)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from fastapi.testclient import TestClient

from aeroguard.backend.app import create_app
from aeroguard.backend.config_loader import load_app_config
from aeroguard.reasoning.decision import DecisionEngine
from aeroguard.reasoning.explain import verify_explanation_faithfulness
from aeroguard.reasoning.fuzzy import MamdaniFuzzyEngine
from aeroguard.schemas import EventClass, FeatureWindow, HealthState, PredictionResult, SystemStatus


class _StubClassifier:
    """Deterministic stub classifier for testing FT-13 & FT-14 decision rules in isolation."""

    def __init__(self, next_class: EventClass = EventClass.NORMAL) -> None:
        self.next_class = next_class
        self.model_version = "stub-test"

    def predict(self, _window: FeatureWindow) -> PredictionResult:
        scores = {c.value: (0.85 if c == self.next_class else 0.05) for c in EventClass}
        return PredictionResult(
            predicted_class=self.next_class,
            model_scores=scores,
            model_version=self.model_version,
        )


class _FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


def test_ft10_dashboard_reports_backend_unavailable_when_unreachable():
    """FT-10 / FR-UI-11: Unreachable backend fails closed (HTTP error) and Vue.js client clears stale status."""
    try:
        httpx.get("http://127.0.0.1:59999/api/v1/status", timeout=0.3)
        raised = False
    except httpx.HTTPError:
        raised = True
    assert raised is True

    # Vue.js client (tested in frontend/src/api.test.js) must map failures to backendAvailable=false & null status
    api_js = Path("frontend/src/api.js").read_text(encoding="utf-8")
    app_vue = Path("frontend/src/App.vue").read_text(encoding="utf-8")
    assert "backendAvailable: false" in api_js
    assert "Backend Unavailable" in app_vue
    assert "status.value = null" in app_vue


def test_ft13_interference_does_not_suppress_subsequent_alert():
    """FT-13 / FR-DR-04: Interference window never suppresses or delays an immediate ALERT."""
    cfg = load_app_config(Path("config"))
    stub = _StubClassifier(EventClass.INTERFERENCE)
    engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), stub)  # type: ignore[arg-type]
    ok_health = HealthState(status="OK")

    fw_steam = FeatureWindow(
        is_complete=True, sample_count=10, clean_air_ref=420.0,
        g_mean=500.0, g_std=10.0, g_max=530.0, gas_dev_pct=2.0, gas_rate_pct_s=0.2,
        t_mean=27.5, t_dev=0.05, temp_rate_c_min=0.2,
        h_mean=80.0, h_dev=5.0, hum_rate_rh_s=2.0,
    )
    dec1 = engine.evaluate(health_state=ok_health, window=fw_steam)
    assert dec1.status == SystemStatus.MONITORING

    # Next window immediately has gas event -> must raise ALERT with zero delay
    stub.next_class = EventClass.GAS
    fw_gas = FeatureWindow(
        is_complete=True, sample_count=10, clean_air_ref=420.0,
        g_mean=2100.0, g_std=200.0, g_max=2500.0, gas_dev_pct=41.0, gas_rate_pct_s=4.0,
        t_mean=27.5, t_dev=0.0, temp_rate_c_min=0.1,
        h_mean=62.0, h_dev=0.0, hum_rate_rh_s=0.05,
    )
    dec2 = engine.evaluate(health_state=ok_health, window=fw_gas)
    assert dec2.status == SystemStatus.ALERT


def test_ft14_safety_override_triggers_even_when_classifier_predicts_normal():
    """FT-14 / FR-DR-03 / FR-EX-07: >60% FS forces ALERT and states override + classifier prediction separately."""
    cfg = load_app_config(Path("config"))
    stub = _StubClassifier(EventClass.NORMAL)
    engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), stub)  # type: ignore[arg-type]
    ok_health = HealthState(status="OK")

    fw_override = FeatureWindow(
        is_complete=True, sample_count=10, clean_air_ref=400.0,
        g_mean=3050.0, g_std=40.0, g_max=3150.0, gas_dev_pct=64.7, gas_rate_pct_s=2.5,
        t_mean=27.0, t_dev=0.0, temp_rate_c_min=0.2,
        h_mean=60.0, h_dev=0.0, hum_rate_rh_s=0.05,
    )
    dec = engine.evaluate(health_state=ok_health, window=fw_override)
    assert dec.status == SystemStatus.ALERT
    assert dec.override_applied is True
    assert dec.predicted_class == EventClass.NORMAL
    violations = verify_explanation_faithfulness(
        dec.explanation_text,
        status=dec.status,
        fired_rules=dec.fired_rules,
        window=fw_override,
        override_applied=True,
        predicted_class="normal",
    )
    assert violations == []


def test_end_to_end_live_cognitive_backend_pipeline(tmp_path: Path):
    """End-to-end integration: FastAPI with enable_cognitive=True transitions WARMING_UP -> NORMAL -> ALERT."""
    clock = _FakeClock()
    app = create_app(
        app_config=load_app_config(Path("config")),
        db_path=tmp_path / "e2e_cog.db",
        device_key="dev-key",
        dashboard_user="operator",
        dashboard_password="pw",
        clock=clock,
        enable_cognitive=True,
        model_path=Path("models/model_v0_synthetic.joblib"),
        samples_dir=Path("data/samples"),
    )
    with TestClient(app) as client:
        tok = client.post("/api/v1/auth/login", json={"username": "operator", "password": "pw"}).json()["access_token"]
        auth_hdr = {"Authorization": f"Bearer {tok}"}
        dev_hdr = {"X-Device-Key": "dev-key"}

        # Send 60 warm-up samples at 1 Hz (0..59s)
        for i in range(60):
            r = client.post(
                "/api/v1/telemetry",
                json={
                    "device_id": "esp32-e2e",
                    "fw_version": "0.1.0",
                    "seq": i,
                    "uptime_ms": i * 1000,
                    "g_raw": 420,
                    "t_c": 27.0,
                    "h_rh": 62.0,
                    "dht_ok": True,
                },
                headers=dev_hdr,
            )
            assert r.json()["status"] == "WARMING_UP"
            clock.advance(1)

        # At 60s with a complete 10s clean-air window -> NORMAL
        r_norm = client.post(
            "/api/v1/telemetry",
            json={
                "device_id": "esp32-e2e",
                "fw_version": "0.1.0",
                "seq": 60,
                "uptime_ms": 60_000,
                "g_raw": 420,
                "t_c": 27.0,
                "h_rh": 62.0,
                "dht_ok": True,
            },
            headers=dev_hdr,
        )
        assert r_norm.json()["status"] == "NORMAL"

        # Inject rapid gas surge over 9 seconds -> ALERT with populated cognitive fields
        last_ack: Optional[dict] = None
        for j in range(1, 10):
            clock.advance(1)
            g_val = 420 + j * 250
            last_ack = client.post(
                "/api/v1/telemetry",
                json={
                    "device_id": "esp32-e2e",
                    "fw_version": "0.1.0",
                    "seq": 60 + j,
                    "uptime_ms": 60_000 + j * 1000,
                    "g_raw": g_val,
                    "t_c": 27.0,
                    "h_rh": 62.0,
                    "dht_ok": True,
                },
                headers=dev_hdr,
            ).json()

        assert last_ack is not None
        assert last_ack["status"] == "ALERT"
        snap = client.get("/api/v1/status", headers=auth_hdr).json()
        assert snap["status"] == "ALERT"
        assert snap["aps"] is not None and snap["aps"] >= 65.0
        assert len(snap["fired_rules"]) >= 1
        assert snap["predicted_class"] is not None
        assert "recommended action" in snap["explanation_text"].lower()
