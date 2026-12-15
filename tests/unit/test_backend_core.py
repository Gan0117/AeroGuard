"""Unit tests for Module 1 backend core components."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from aeroguard.backend.auth import AuthManager
from aeroguard.backend.config_loader import load_app_config
from aeroguard.backend.health import DeviceHealthMonitor
from aeroguard.backend.pipeline_runner import PipelineRunner
from aeroguard.backend.replay import ReplayRunner
from aeroguard.backend.serial_bridge import generate_mock_telemetry
from aeroguard.backend.storage import AeroGuardStorage
from aeroguard.schemas import SystemStatus, TelemetryMessage


class FakeClock:
    def __init__(self, start: Optional[datetime] = None) -> None:
        self.now = start or datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


from typing import Optional  # noqa: E402


def _msg(seq: int = 0, uptime_ms: int = 0, g_raw: int = 420, dht_ok: bool = True) -> TelemetryMessage:
    return TelemetryMessage(
        device_id="esp32-test-01",
        fw_version="0.1.0",
        seq=seq,
        uptime_ms=uptime_ms,
        g_raw=g_raw,
        t_c=27.5 if dht_ok else None,
        h_rh=62.0 if dht_ok else None,
        dht_ok=dht_ok,
    )


def test_config_loader_loads_yamls_and_hash():
    cfg = load_app_config(Path("config"))
    cfg2 = load_app_config(Path("config"))
    assert cfg.system.device_health.warmup_seconds == 60
    assert cfg.fusion.override_gas_dev_pct == 60.0
    assert "R1" in cfg.fuzzy.rules
    assert len(cfg.rule_config_version) == 16
    assert cfg.rule_config_version == cfg2.rule_config_version


def test_storage_wal_and_append_only_audit_log(tmp_path: Path):
    db_path = tmp_path / "test.db"
    store = AeroGuardStorage(db_path)
    try:
        mode = store._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
        store.insert_telemetry(_msg(seq=0, uptime_ms=1000), received_at=now, source="live")
        recent = store.get_recent_telemetry(minutes=5, now=now)
        assert len(recent) == 1
        assert recent[0]["g_raw"] == 420

        audit_id = store.append_audit(
            time_utc=now,
            action="login",
            operator_role="operator",
            note="unit test",
        )
        assert audit_id.startswith("AUD-")

        # FR-HR-06: enforce BEFORE UPDATE / BEFORE DELETE abort triggers
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._conn.execute("UPDATE audit_log SET note = 'tampered' WHERE audit_id = ?", (audit_id,))
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            store._conn.execute("DELETE FROM audit_log WHERE audit_id = ?", (audit_id,))
    finally:
        store.close()


def test_auth_manager_device_key_and_tokens():
    auth = AuthManager(device_key="dev-secret", dashboard_user="operator", dashboard_password="pw")
    assert auth.verify_device_key("dev-secret") is True
    assert auth.verify_device_key("wrong") is False
    assert auth.verify_device_key(None) is False

    assert auth.authenticate("operator", "wrong") is None
    res = auth.authenticate("operator", "pw")
    assert res is not None
    token, role = res
    assert role == "operator"
    assert auth.verify_token(token) == "operator"
    assert auth.verify_token("bad-token") is None


def test_health_monitor_transitions_and_recovery():
    cfg = load_app_config(Path("config"))
    clock = FakeClock()
    health = DeviceHealthMonitor(cfg.system.device_health, clock=clock)

    assert health.evaluate().status == "UNAVAILABLE"

    health.ingest(_msg(seq=0, uptime_ms=0), received_at=clock())
    st = health.evaluate()
    assert st.status == "WARMING_UP"
    assert st.warmup_remaining_s == 60

    clock.advance(60)
    health.ingest(_msg(seq=1, uptime_ms=60_000), received_at=clock())
    assert health.evaluate().status == "OK"


def test_replay_runner_tags_source_replay_and_sleeps_on_1x(tmp_path: Path):
    cfg = load_app_config(Path("config"))
    clock = FakeClock()
    store = AeroGuardStorage(tmp_path / "replay.db")
    try:
        health = DeviceHealthMonitor(cfg.system.device_health, clock=clock)
        runner = PipelineRunner(cfg, store, health, clock=clock)
        replay = ReplayRunner(runner)

        sample_csv = Path("data/samples/TEST_MOCK_01.csv")
        # Create a small 4-row subset in tmp_path to test 1x sleep cleanly
        small_csv = tmp_path / "small.csv"
        lines = sample_csv.read_text(encoding="utf-8").splitlines()[:5]
        small_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

        sleeps: list[float] = []
        processed = replay.run_sync(small_csv, speed="1x", sleep_fn=sleeps.append)
        assert processed == 4
        assert sleeps == [1.0, 1.0, 1.0]

        rows = store.get_recent_telemetry(minutes=5, now=clock())
        assert len(rows) == 4
        assert all(r["source"] == "replay" for r in rows)

        events = store.get_events(limit=10)
        assert len(events) >= 1
        assert all(e["source"] == "replay" for e in events)
    finally:
        store.close()


def test_serial_bridge_mock_generator_scenarios():
    clean = list(generate_mock_telemetry("clean_air", skip_warmup=True, max_packets=3))
    assert len(clean) == 3
    assert clean[0].uptime_ms >= 65_000

    dht_fail = list(generate_mock_telemetry("dht_fail", max_packets=4))
    assert dht_fail[0].dht_ok is True
    assert dht_fail[2].dht_ok is False and dht_fail[2].t_c is None and dht_fail[2].h_rh is None

    pinned = list(generate_mock_telemetry("g_pinned", max_packets=4))
    assert pinned[2].g_raw == 4095 and pinned[3].g_raw == 4095

    reboot = list(generate_mock_telemetry("reboot", max_packets=6))
    assert reboot[3].seq == 3
    assert reboot[4].seq == 0 and reboot[4].uptime_ms == 0

    disc = list(generate_mock_telemetry("disconnect", max_packets=10))
    assert len(disc) == 4
