"""Automated Fault & Recovery Tests for Module 1 (FT-01..FT-09, FT-11, FT-12, FT-15..FT-17)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pytest
from fastapi.testclient import TestClient

from aeroguard.backend.app import create_app
from aeroguard.backend.config_loader import load_app_config
from aeroguard.schemas import DecisionResult, EventClass, HealthState, SystemStatus, TelemetryMessage


class FakeClock:
    def __init__(self, start: Optional[datetime] = None) -> None:
        self.now = start or datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


DEVICE_KEY = "test-device-key"
USER = "operator"
PASSWORD = "test-password"


def _payload(
    seq: int = 0,
    uptime_ms: int = 0,
    g_raw: int = 420,
    t_c: Optional[float] = 27.5,
    h_rh: Optional[float] = 62.0,
    dht_ok: bool = True,
) -> dict:
    return {
        "device_id": "esp32-node-01",
        "fw_version": "0.1.0",
        "seq": seq,
        "uptime_ms": uptime_ms,
        "g_raw": g_raw,
        "t_c": t_c,
        "h_rh": h_rh,
        "dht_ok": dht_ok,
    }


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": USER, "password": PASSWORD},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _make_client(tmp_path: Path, clock: FakeClock, reasoning_fn=None) -> TestClient:
    app = create_app(
        app_config=load_app_config(Path("config")),
        db_path=tmp_path / "fault_test.db",
        device_key=DEVICE_KEY,
        dashboard_user=USER,
        dashboard_password=PASSWORD,
        clock=clock,
        reasoning_fn=reasoning_fn,
        samples_dir=Path("data/samples"),
    )
    return TestClient(app)


def test_ft01_ft02_ft03_warmup_disconnect_and_reboot_recovery(tmp_path: Path):
    clock = FakeClock()
    with _make_client(tmp_path, clock) as client:
        auth_hdr = _login_headers(client)
        dev_hdr = {"X-Device-Key": DEVICE_KEY}

        # FR-BE-10: boots in UNAVAILABLE
        st0 = client.get("/api/v1/status", headers=auth_hdr).json()
        assert st0["status"] == "UNAVAILABLE"

        # FT-01: power-on -> WARMING_UP -> NORMAL after warmup_seconds (60s)
        r1 = client.post("/api/v1/telemetry", json=_payload(seq=0, uptime_ms=0), headers=dev_hdr)
        assert r1.status_code == 200
        assert r1.json()["status"] == "WARMING_UP"

        clock.advance(60)
        r2 = client.post("/api/v1/telemetry", json=_payload(seq=1, uptime_ms=60_000), headers=dev_hdr)
        assert r2.json()["status"] == "NORMAL"

        # FT-02: node unplugged (>5s) -> UNAVAILABLE with cause
        clock.advance(6)
        st2 = client.get("/api/v1/status", headers=auth_hdr).json()
        assert st2["status"] == "UNAVAILABLE"
        assert "seconds" in st2["explanation_text"].lower()

        # FT-03: node reconnected after reboot -> WARMING_UP -> NORMAL without restart
        r3 = client.post("/api/v1/telemetry", json=_payload(seq=0, uptime_ms=0), headers=dev_hdr)
        assert r3.json()["status"] == "WARMING_UP"

        clock.advance(60)
        r4 = client.post("/api/v1/telemetry", json=_payload(seq=1, uptime_ms=60_000), headers=dev_hdr)
        assert r4.json()["status"] == "NORMAL"


def test_ft04_dht22_stale_fault_and_recovery(tmp_path: Path):
    clock = FakeClock()
    with _make_client(tmp_path, clock) as client:
        auth_hdr = _login_headers(client)
        dev_hdr = {"X-Device-Key": DEVICE_KEY}

        client.post("/api/v1/telemetry", json=_payload(seq=0, uptime_ms=65_000), headers=dev_hdr)

        # Fail DHT22 within 10s limit: reuses previous T/H and remains NORMAL
        for i in range(1, 10):
            clock.advance(1)
            res = client.post(
                "/api/v1/telemetry",
                json=_payload(seq=i, uptime_ms=65_000 + i * 1000, t_c=None, h_rh=None, dht_ok=False),
                headers=dev_hdr,
            )
            assert res.json()["status"] == "NORMAL"

        # Past 10s limit: FAULT (never NORMAL)
        clock.advance(2)
        res_fault = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=10, uptime_ms=76_000, t_c=None, h_rh=None, dht_ok=False),
            headers=dev_hdr,
        )
        assert res_fault.json()["status"] == "FAULT"

        # Auto-recovery when DHT22 recovers (FR-DH-06)
        clock.advance(1)
        res_rec = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=11, uptime_ms=77_000, t_c=27.4, h_rh=61.0, dht_ok=True),
            headers=dev_hdr,
        )
        assert res_rec.json()["status"] == "NORMAL"

        events = client.get("/api/v1/events", headers=auth_hdr).json()["events"]
        statuses = [e["new_status"] for e in events]
        assert "FAULT" in statuses
        assert "NORMAL" in statuses


def test_ft05_g_pinned_fault_and_recovery(tmp_path: Path):
    clock = FakeClock()
    with _make_client(tmp_path, clock) as client:
        dev_hdr = {"X-Device-Key": DEVICE_KEY}

        for i in range(4):
            clock.advance(1)
            r = client.post(
                "/api/v1/telemetry",
                json=_payload(seq=i, uptime_ms=65_000 + i * 1000, g_raw=4095),
                headers=dev_hdr,
            )
            assert r.json()["status"] == "NORMAL"

        # 5th consecutive sample pinned at 4095 -> FAULT
        clock.advance(1)
        r5 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=4, uptime_ms=69_000, g_raw=4095),
            headers=dev_hdr,
        )
        assert r5.json()["status"] == "FAULT"

        # Recovers when non-pinned reading arrives
        clock.advance(1)
        r6 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=5, uptime_ms=70_000, g_raw=430),
            headers=dev_hdr,
        )
        assert r6.json()["status"] == "NORMAL"


def test_ft06_ft07_ft08_validation_auth_and_sequence_filters(tmp_path: Path):
    clock = FakeClock()
    with _make_client(tmp_path, clock) as client:
        auth_hdr = _login_headers(client)
        dev_hdr = {"X-Device-Key": DEVICE_KEY}

        # FT-07: missing/wrong device key -> 401 and counted
        assert client.post("/api/v1/telemetry", json=_payload()).status_code == 401
        assert (
            client.post("/api/v1/telemetry", json=_payload(), headers={"X-Device-Key": "bad"}).status_code
            == 401
        )

        # FT-06: malformed / out-of-range / inconsistent DHT -> 422 and counted
        bad_g = _payload(g_raw=5000)
        assert client.post("/api/v1/telemetry", json=bad_g, headers=dev_hdr).status_code == 422

        bad_dht = _payload(dht_ok=False, t_c=25.0, h_rh=50.0)
        assert client.post("/api/v1/telemetry", json=bad_dht, headers=dev_hdr).status_code == 422

        # Valid messages + FT-08 duplicate and out-of-order seq
        assert client.post("/api/v1/telemetry", json=_payload(seq=10, uptime_ms=65_000), headers=dev_hdr).json()["accepted"] is True
        clock.advance(1)
        dup = client.post("/api/v1/telemetry", json=_payload(seq=10, uptime_ms=66_000), headers=dev_hdr).json()
        assert dup["accepted"] is False and dup["reason"] == "duplicate"

        clock.advance(1)
        ooo = client.post("/api/v1/telemetry", json=_payload(seq=9, uptime_ms=67_000), headers=dev_hdr).json()
        assert ooo["accepted"] is False and ooo["reason"] == "out_of_order"

        health = client.get("/api/v1/health", headers=auth_hdr).json()
        assert health["accepted_count"] == 1
        assert health["rejected_count"] == 4
        assert health["duplicate_count"] == 1
        assert health["out_of_order_count"] == 1


def test_ft09_backend_restart_boots_unavailable_and_resumes(tmp_path: Path):
    clock = FakeClock()
    db_file = tmp_path / "restart.db"
    cfg = load_app_config(Path("config"))

    with TestClient(
        create_app(
            app_config=cfg,
            db_path=db_file,
            device_key=DEVICE_KEY,
            dashboard_user=USER,
            dashboard_password=PASSWORD,
            clock=clock,
        )
    ) as c1:
        c1.post("/api/v1/telemetry", json=_payload(seq=0, uptime_ms=65_000), headers={"X-Device-Key": DEVICE_KEY})

    # Simulate backend restart pointing to same SQLite DB
    with TestClient(
        create_app(
            app_config=cfg,
            db_path=db_file,
            device_key=DEVICE_KEY,
            dashboard_user=USER,
            dashboard_password=PASSWORD,
            clock=clock,
        )
    ) as c2:
        auth_hdr = _login_headers(c2)
        assert c2.get("/api/v1/status", headers=auth_hdr).json()["status"] == "UNAVAILABLE"
        ack = c2.post(
            "/api/v1/telemetry",
            json=_payload(seq=1, uptime_ms=66_000),
            headers={"X-Device-Key": DEVICE_KEY},
        ).json()
        assert ack["status"] == "NORMAL"


def test_ft11_ft12_episode_mute_expiry_and_new_episode(tmp_path: Path):
    clock = FakeClock()

    def alert_when_high(msg: TelemetryMessage, _health: HealthState, _now: datetime) -> DecisionResult:
        if msg.g_raw >= 1500:
            return DecisionResult(
                status=SystemStatus.ALERT,
                predicted_class=EventClass.GAS,
                explanation_text="Gas response increased sharply.",
            )
        return DecisionResult(
            status=SystemStatus.NORMAL,
            predicted_class=EventClass.NORMAL,
            explanation_text="Normal operating condition.",
        )

    with _make_client(tmp_path, clock, reasoning_fn=alert_when_high) as client:
        auth_hdr = _login_headers(client)
        dev_hdr = {"X-Device-Key": DEVICE_KEY}

        # Trigger Episode 1 ALERT
        ack1 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=0, uptime_ms=65_000, g_raw=2000),
            headers=dev_hdr,
        ).json()
        assert ack1["status"] == "ALERT"
        assert ack1["muted"] is False
        ep1 = ack1["episode_id"]
        assert ep1 is not None

        # FT-11: Mute episode -> buzzer muted, status stays ALERT
        mute_resp = client.post(f"/api/v1/episodes/{ep1}/mute", headers=auth_hdr)
        assert mute_resp.status_code == 200

        clock.advance(1)
        ack2 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=1, uptime_ms=66_000, g_raw=2100),
            headers=dev_hdr,
        ).json()
        assert ack2["status"] == "ALERT"
        assert ack2["muted"] is True

        # End episode 1 via 3 consecutive non-ALERT windows
        for i in range(2, 5):
            clock.advance(1)
            client.post(
                "/api/v1/telemetry",
                json=_payload(seq=i, uptime_ms=65_000 + i * 1000, g_raw=420),
                headers=dev_hdr,
            )

        # FT-12: Advance past 300s and trigger Episode 2 -> buzzer sounds again (muted=False)
        clock.advance(301)
        ack_ep2 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=5, uptime_ms=370_000, g_raw=2200),
            headers=dev_hdr,
        ).json()
        assert ack_ep2["status"] == "ALERT"
        assert ack_ep2["episode_id"] != ep1
        assert ack_ep2["muted"] is False


def test_ft15_replay_missing_columns_rejected(tmp_path: Path):
    clock = FakeClock()
    bad_csv = tmp_path / "bad_replay.csv"
    bad_csv.write_text("seq,g_raw\n0,420\n", encoding="utf-8")

    app = create_app(
        app_config=load_app_config(Path("config")),
        db_path=tmp_path / "rpl.db",
        device_key=DEVICE_KEY,
        dashboard_user=USER,
        dashboard_password=PASSWORD,
        clock=clock,
        samples_dir=tmp_path,
    )
    with TestClient(app) as client:
        auth_hdr = _login_headers(client)
        resp = client.post(
            "/api/v1/replay/start",
            json={"filename": "bad_replay.csv", "speed": "max"},
            headers=auth_hdr,
        )
        assert resp.status_code == 400
        assert "missing required column" in resp.json()["detail"].lower()


def test_ft16_reasoning_exception_fails_safe_to_fault(tmp_path: Path):
    clock = FakeClock()
    should_fail = {"flag": True}

    def flaky_reasoning(_msg: TelemetryMessage, _health: HealthState, _now: datetime) -> DecisionResult:
        if should_fail["flag"]:
            raise RuntimeError("Simulated ML crash")
        return DecisionResult(status=SystemStatus.NORMAL, explanation_text="Recovered.")

    with _make_client(tmp_path, clock, reasoning_fn=flaky_reasoning) as client:
        dev_hdr = {"X-Device-Key": DEVICE_KEY}

        r1 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=0, uptime_ms=65_000),
            headers=dev_hdr,
        )
        assert r1.status_code == 200
        assert r1.json()["status"] == "FAULT"

        # Backend keeps running and recovers when reasoning succeeds
        should_fail["flag"] = False
        clock.advance(1)
        r2 = client.post(
            "/api/v1/telemetry",
            json=_payload(seq=1, uptime_ms=66_000),
            headers=dev_hdr,
        )
        assert r2.status_code == 200
        assert r2.json()["status"] == "NORMAL"


def test_ft17_unauthenticated_dashboard_access_rejected(tmp_path: Path):
    clock = FakeClock()
    with _make_client(tmp_path, clock) as client:
        assert client.get("/api/v1/status").status_code == 401
        assert client.get("/api/v1/readings").status_code == 401
        assert client.get("/api/v1/events").status_code == 401
        assert client.get("/api/v1/health").status_code == 401
        assert client.post("/api/v1/episodes/EP-1/confirm").status_code == 401
        assert client.post("/api/v1/episodes/EP-1/mute").status_code == 401
        assert client.post("/api/v1/episodes/EP-1/false-alarm", json={"note": "x"}).status_code == 401
        assert client.post("/api/v1/replay/start", json={"filename": "TEST_MOCK_01.csv"}).status_code == 401
