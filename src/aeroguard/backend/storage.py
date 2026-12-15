"""SQLite (WAL mode) persistence layer for AeroGuard (Section 3.2, FR-HR-06, DR-01)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from aeroguard.schemas import SourceType, TelemetryMessage


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id      TEXT PRIMARY KEY,
    started_at_utc  TEXT NOT NULL,
    ended_at_utc    TEXT,
    location        TEXT NOT NULL,
    ventilation     TEXT NOT NULL,
    warmup_seconds  INTEGER NOT NULL,
    notes           TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS telemetry (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at_utc TEXT NOT NULL,
    device_id       TEXT NOT NULL,
    fw_version      TEXT NOT NULL,
    session_id      TEXT REFERENCES sessions(session_id),
    seq             INTEGER NOT NULL,
    uptime_ms       INTEGER NOT NULL,
    g_raw           INTEGER NOT NULL CHECK (g_raw BETWEEN 0 AND 4095),
    t_c             REAL CHECK (t_c IS NULL OR (t_c BETWEEN -40.0 AND 80.0)),
    h_rh            REAL CHECK (h_rh IS NULL OR (h_rh BETWEEN 0.0 AND 100.0)),
    dht_ok          INTEGER NOT NULL CHECK (dht_ok IN (0, 1)),
    source          TEXT NOT NULL CHECK (source IN ('live', 'replay'))
);
CREATE INDEX IF NOT EXISTS idx_telemetry_time ON telemetry(received_at_utc);
CREATE INDEX IF NOT EXISTS idx_telemetry_session ON telemetry(session_id, received_at_utc);

CREATE TABLE IF NOT EXISTS episodes (
    episode_id         TEXT PRIMARY KEY,
    started_at_utc     TEXT NOT NULL,
    ended_at_utc       TEXT,
    source             TEXT NOT NULL CHECK (source IN ('live', 'replay')),
    configuration      TEXT NOT NULL CHECK (configuration IN ('fixed_threshold', 'ml_only', 'hybrid', 'fuzzy_only')),
    is_active          INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    confirmed_at_utc   TEXT,
    muted_until_utc    TEXT,
    marked_false_alarm INTEGER NOT NULL DEFAULT 0 CHECK (marked_false_alarm IN (0, 1)),
    false_alarm_note   TEXT
);

CREATE TABLE IF NOT EXISTS event_log (
    event_id            TEXT PRIMARY KEY,
    episode_id          TEXT REFERENCES episodes(episode_id),
    time_utc            TEXT NOT NULL,
    source              TEXT NOT NULL CHECK (source IN ('live', 'replay')),
    configuration       TEXT NOT NULL,
    previous_status     TEXT NOT NULL,
    new_status          TEXT NOT NULL,
    predicted_class     TEXT,
    class_scores_json   TEXT,
    aps                 REAL,
    aps_band            TEXT,
    fired_rules_json    TEXT,
    feature_values_json TEXT,
    fusion_cell         TEXT,
    override_applied    INTEGER NOT NULL DEFAULT 0 CHECK (override_applied IN (0, 1)),
    health_cause        TEXT,
    explanation_text    TEXT NOT NULL,
    model_version       TEXT NOT NULL,
    rule_config_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_time ON event_log(time_utc);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id       TEXT PRIMARY KEY,
    time_utc       TEXT NOT NULL,
    action         TEXT NOT NULL CHECK (action IN ('confirm', 'mute', 'mute_expired', 'mark_false_alarm', 'login', 'config_change')),
    episode_id     TEXT REFERENCES episodes(episode_id),
    operator_role  TEXT NOT NULL CHECK (operator_role IN ('operator', 'supervisor', 'maintainer', 'experimenter', 'system')),
    note           TEXT DEFAULT ''
);

CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
"""


class AeroGuardStorage:
    """Thread-safe SQLite WAL storage for telemetry, episodes, events, and audit logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ensure_session(
        self,
        session_id: str,
        started_at: datetime,
        location: str = "unspecified",
        ventilation: str = "unspecified",
        warmup_seconds: int = 60,
        notes: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO sessions (
                    session_id, started_at_utc, ended_at_utc, location,
                    ventilation, warmup_seconds, notes
                ) VALUES (?, ?, NULL, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    started_at.isoformat(),
                    location,
                    ventilation,
                    warmup_seconds,
                    notes,
                ),
            )
            self._conn.commit()

    def insert_telemetry(
        self,
        msg: TelemetryMessage,
        received_at: datetime,
        source: SourceType = "live",
        session_id: Optional[str] = None,
    ) -> int:
        with self._lock:
            if session_id is not None:
                self.ensure_session(session_id, started_at=received_at)
            cur = self._conn.execute(
                """
                INSERT INTO telemetry (
                    received_at_utc, device_id, fw_version, session_id,
                    seq, uptime_ms, g_raw, t_c, h_rh, dht_ok, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    received_at.isoformat(),
                    msg.device_id,
                    msg.fw_version,
                    session_id,
                    msg.seq,
                    msg.uptime_ms,
                    msg.g_raw,
                    msg.t_c,
                    msg.h_rh,
                    1 if msg.dht_ok else 0,
                    source,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_recent_telemetry(
        self,
        minutes: int = 5,
        now: Optional[datetime] = None,
    ) -> list[dict[str, Any]]:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(minutes=minutes)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, received_at_utc, device_id, fw_version, session_id,
                       seq, uptime_ms, g_raw, t_c, h_rh, dht_ok, source
                FROM telemetry
                WHERE received_at_utc >= ?
                ORDER BY id ASC
                """,
                (cutoff,),
            ).fetchall()
        return [
            {
                **dict(r),
                "dht_ok": bool(r["dht_ok"]),
            }
            for r in rows
        ]

    def create_episode(
        self,
        episode_id: str,
        started_at: datetime,
        source: SourceType,
        configuration: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO episodes (
                    episode_id, started_at_utc, ended_at_utc, source,
                    configuration, is_active, marked_false_alarm
                ) VALUES (?, ?, NULL, ?, ?, 1, 0)
                """,
                (episode_id, started_at.isoformat(), source, configuration),
            )
            self._conn.commit()

    def end_episode(self, episode_id: str, ended_at: datetime) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE episodes
                SET ended_at_utc = ?, is_active = 0
                WHERE episode_id = ?
                """,
                (ended_at.isoformat(), episode_id),
            )
            self._conn.commit()

    def get_episode(self, episode_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM episodes WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["is_active"] = bool(d["is_active"])
        d["marked_false_alarm"] = bool(d["marked_false_alarm"])
        return d

    def get_active_episode(self) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM episodes WHERE is_active = 1 ORDER BY started_at_utc DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["is_active"] = bool(d["is_active"])
        d["marked_false_alarm"] = bool(d["marked_false_alarm"])
        return d

    def confirm_episode(self, episode_id: str, confirmed_at: datetime) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE episodes SET confirmed_at_utc = ? WHERE episode_id = ?",
                (confirmed_at.isoformat(), episode_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def mute_episode(self, episode_id: str, muted_until: datetime) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE episodes SET muted_until_utc = ? WHERE episode_id = ?",
                (muted_until.isoformat(), episode_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def clear_episode_mute(self, episode_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE episodes SET muted_until_utc = NULL WHERE episode_id = ?",
                (episode_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def mark_false_alarm(self, episode_id: str, note: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE episodes
                SET marked_false_alarm = 1, false_alarm_note = ?
                WHERE episode_id = ?
                """,
                (note, episode_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def insert_event(
        self,
        *,
        time_utc: datetime,
        source: SourceType,
        configuration: str,
        previous_status: str,
        new_status: str,
        explanation_text: str,
        model_version: str,
        rule_config_version: str,
        episode_id: Optional[str] = None,
        predicted_class: Optional[str] = None,
        class_scores: Optional[dict[str, float]] = None,
        aps: Optional[float] = None,
        aps_band: Optional[str] = None,
        fired_rules: Optional[dict[str, float]] = None,
        feature_values: Optional[dict[str, Any]] = None,
        fusion_cell: Optional[str] = None,
        override_applied: bool = False,
        health_cause: Optional[str] = None,
    ) -> str:
        event_id = f"EVT-{uuid.uuid4().hex[:12]}"
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO event_log (
                    event_id, episode_id, time_utc, source, configuration,
                    previous_status, new_status, predicted_class, class_scores_json,
                    aps, aps_band, fired_rules_json, feature_values_json,
                    fusion_cell, override_applied, health_cause,
                    explanation_text, model_version, rule_config_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    episode_id,
                    time_utc.isoformat(),
                    source,
                    configuration,
                    previous_status,
                    new_status,
                    predicted_class,
                    json.dumps(class_scores) if class_scores is not None else None,
                    aps,
                    aps_band,
                    json.dumps(fired_rules) if fired_rules is not None else None,
                    json.dumps(feature_values) if feature_values is not None else None,
                    fusion_cell,
                    1 if override_applied else 0,
                    health_cause,
                    explanation_text,
                    model_version,
                    rule_config_version,
                ),
            )
            self._conn.commit()
        return event_id

    def get_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT e.*, ep.confirmed_at_utc, ep.muted_until_utc,
                       ep.marked_false_alarm, ep.false_alarm_note
                FROM event_log e
                LEFT JOIN episodes ep ON e.episode_id = ep.episode_id
                ORDER BY e.time_utc DESC, e.rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["class_scores"] = (
                json.loads(d["class_scores_json"]) if d["class_scores_json"] else None
            )
            d["fired_rules"] = (
                json.loads(d["fired_rules_json"]) if d["fired_rules_json"] else {}
            )
            d["feature_values"] = (
                json.loads(d["feature_values_json"]) if d["feature_values_json"] else None
            )
            d["override_applied"] = bool(d["override_applied"])
            d["marked_false_alarm"] = bool(d["marked_false_alarm"]) if d["marked_false_alarm"] is not None else False
            results.append(d)
        return results

    def append_audit(
        self,
        *,
        time_utc: datetime,
        action: str,
        operator_role: str,
        episode_id: Optional[str] = None,
        note: str = "",
    ) -> str:
        audit_id = f"AUD-{uuid.uuid4().hex[:12]}"
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_log (
                    audit_id, time_utc, action, episode_id, operator_role, note
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (audit_id, time_utc.isoformat(), action, episode_id, operator_role, note),
            )
            self._conn.commit()
        return audit_id

    def get_audit_log(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT audit_id, time_utc, action, episode_id, operator_role, note
                FROM audit_log
                ORDER BY time_utc DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
