"""Fail-safe pipeline runner, episode/mute state machine, and event logging (NFR-R-01, FR-DR-01, FR-DR-08)."""

from __future__ import annotations

import html
import logging
import math
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from aeroguard.backend.config_loader import AppConfig
from aeroguard.backend.health import DeviceHealthMonitor, IngestResult
from aeroguard.backend.storage import AeroGuardStorage
from aeroguard.schemas import (
    DecisionResult,
    HealthState,
    SourceType,
    StatusResponse,
    SystemStatus,
    TelemetryAck,
    TelemetryMessage,
)

logger = logging.getLogger(__name__)

ReasoningHook = Callable[[TelemetryMessage, HealthState, datetime], DecisionResult]


class PipelineRunner:
    """Coordinates ingestion, health monitoring, fail-safe reasoning, episodes, mute, and event logs."""

    def __init__(
        self,
        app_config: AppConfig,
        storage: AeroGuardStorage,
        health: DeviceHealthMonitor,
        reasoning_fn: Optional[ReasoningHook] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._config = app_config
        self._storage = storage
        self._health = health
        self._reasoning_fn = reasoning_fn
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()

        # Episode & mute state (FR-DR-08, FR-HR-02 to FR-HR-04)
        self._active_episode_id: Optional[str] = None
        self._non_alert_streak: int = 0
        self._muted_until_utc: Optional[datetime] = None

        self._started_at: datetime = self._clock()
        self._current_source: SourceType = "live"
        self._latest_msg: Optional[TelemetryMessage] = None
        self._latest_health: HealthState = self._health.evaluate(self._started_at)
        self._latest_decision: DecisionResult = self._health_to_decision(self._latest_health)

    @property
    def started_at(self) -> datetime:
        return self._started_at

    def _health_to_decision(self, health_state: HealthState) -> DecisionResult:
        status_map = {
            "UNAVAILABLE": SystemStatus.UNAVAILABLE,
            "FAULT": SystemStatus.FAULT,
            "WARMING_UP": SystemStatus.WARMING_UP,
        }
        sys_status = status_map.get(health_state.status, SystemStatus.FAULT)
        cause = health_state.cause or f"Device health state is {sys_status.value}."
        return DecisionResult(
            status=sys_status,
            episode_id=self._active_episode_id,
            health_cause=cause,
            explanation_text=cause,
            model_version="none",
            rule_config_version=self._config.rule_config_version,
        )

    def _expire_mute_if_needed(self, now: datetime) -> None:
        if self._muted_until_utc is not None and now >= self._muted_until_utc:
            ep_id = self._active_episode_id
            self._muted_until_utc = None
            if ep_id is not None:
                self._storage.clear_episode_mute(ep_id)
            self._storage.append_audit(
                time_utc=now,
                action="mute_expired",
                operator_role="system",
                episode_id=ep_id,
                note="Mute duration expired automatically.",
            )

    def _is_muted(self, now: datetime) -> tuple[bool, int]:
        if self._muted_until_utc is None or now >= self._muted_until_utc:
            return False, 0
        rem = int(math.ceil((self._muted_until_utc - now).total_seconds()))
        return True, max(0, rem)

    def _update_episode_state(self, status: SystemStatus, source: SourceType, now: datetime) -> Optional[str]:
        if status == SystemStatus.ALERT:
            self._non_alert_streak = 0
            if self._active_episode_id is None:
                ep_id = f"EP-{uuid.uuid4().hex[:10]}"
                self._storage.create_episode(
                    episode_id=ep_id,
                    started_at=now,
                    source=source,
                    configuration=self._config.system.active_configuration,
                )
                self._active_episode_id = ep_id
                self._muted_until_utc = None
            return self._active_episode_id

        if self._active_episode_id is not None:
            self._non_alert_streak += 1
            if self._non_alert_streak >= self._config.system.decision.episode_end_non_alert_windows:
                ended_ep = self._active_episode_id
                self._storage.end_episode(ended_ep, now)
                if self._muted_until_utc is not None:
                    self._muted_until_utc = None
                    self._storage.clear_episode_mute(ended_ep)
                self._active_episode_id = None
                self._non_alert_streak = 0
        return self._active_episode_id

    def _record_transition(
        self,
        *,
        previous_status: SystemStatus,
        decision: DecisionResult,
        source: SourceType,
        now: datetime,
    ) -> None:
        if decision.status == previous_status:
            return
        self._storage.insert_event(
            time_utc=now,
            source=source,
            configuration=self._config.system.active_configuration,
            previous_status=previous_status.value,
            new_status=decision.status.value,
            episode_id=decision.episode_id,
            predicted_class=decision.predicted_class.value if decision.predicted_class else None,
            class_scores=decision.model_scores,
            aps=decision.aps,
            aps_band=decision.aps_band,
            fired_rules=decision.fired_rules,
            feature_values=decision.feature_values,
            fusion_cell=decision.fusion_cell,
            override_applied=decision.override_applied,
            health_cause=decision.health_cause,
            explanation_text=decision.explanation_text,
            model_version=decision.model_version,
            rule_config_version=decision.rule_config_version or self._config.rule_config_version,
        )

    def process_telemetry(
        self,
        msg: TelemetryMessage,
        *,
        source: SourceType = "live",
        session_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> TelemetryAck:
        """Ingest one validated message, persist it, evaluate health & reasoning, and return node Ack."""
        ref = now or self._clock()
        with self._lock:
            self._expire_mute_if_needed(ref)
            ingest_res: IngestResult = self._health.ingest(msg, received_at=ref)
            if not ingest_res.accepted:
                muted, _ = self._is_muted(ref)
                return TelemetryAck(
                    accepted=False,
                    reason=ingest_res.reason,
                    status=self._latest_decision.status,
                    muted=muted,
                    episode_id=self._active_episode_id,
                )

            self._storage.insert_telemetry(
                msg=msg,
                received_at=ref,
                source=source,
                session_id=session_id,
            )
            self._latest_msg = msg
            self._current_source = source

            previous_status = self._latest_decision.status
            health_state = self._health.evaluate(ref)
            self._latest_health = health_state

            if health_state.status != "OK":
                if health_state.status == "WARMING_UP" and hasattr(self._reasoning_fn, "observe_sample"):
                    try:
                        self._reasoning_fn.observe_sample(msg, health_state, ref)  # type: ignore[attr-defined]
                    except Exception:  # noqa: BLE001
                        logger.exception("Error observing warm-up sample")
                decision = self._health_to_decision(health_state)
            elif self._reasoning_fn is None:
                decision = DecisionResult(
                    status=SystemStatus.NORMAL,
                    episode_id=self._active_episode_id,
                    explanation_text="Normal operating condition.",
                    model_version="none",
                    rule_config_version=self._config.rule_config_version,
                )
            else:
                try:
                    decision = self._reasoning_fn(msg, health_state, ref)
                except Exception as exc:  # noqa: BLE001 — Fail-safe wrapper (NFR-R-01, NFR-R-02)
                    logger.exception("Reasoning pipeline exception: %s", exc)
                    cause = f"Internal reasoning error: {type(exc).__name__}"
                    health_state = HealthState(
                        status="FAULT",
                        cause=cause,
                        warmup_remaining_s=0,
                        seconds_since_last_msg=health_state.seconds_since_last_msg,
                        effective_t_c=health_state.effective_t_c,
                        effective_h_rh=health_state.effective_h_rh,
                    )
                    self._latest_health = health_state
                    decision = DecisionResult(
                        status=SystemStatus.FAULT,
                        episode_id=self._active_episode_id,
                        health_cause=cause,
                        explanation_text=(
                            "An internal reasoning error occurred. The system entered fault state as a precaution."
                        ),
                        model_version="none",
                        rule_config_version=self._config.rule_config_version,
                    )

            ep_id = self._update_episode_state(decision.status, source, ref)
            decision.episode_id = ep_id
            if not decision.rule_config_version:
                decision.rule_config_version = self._config.rule_config_version

            self._latest_decision = decision
            self._record_transition(
                previous_status=previous_status,
                decision=decision,
                source=source,
                now=ref,
            )
            muted, _ = self._is_muted(ref)
            return TelemetryAck(
                accepted=True,
                reason=None,
                status=decision.status,
                muted=muted,
                episode_id=ep_id,
            )

    def poll_status(self, now: Optional[datetime] = None) -> StatusResponse:
        """Evaluate live health/mute timers (detecting staleness without new packets) and build StatusResponse."""
        ref = now or self._clock()
        with self._lock:
            self._expire_mute_if_needed(ref)
            previous_status = self._latest_decision.status
            health_state = self._health.evaluate(ref)
            self._latest_health = health_state

            if health_state.status != "OK" and self._latest_decision.status != SystemStatus.UNAVAILABLE:
                # Transition into UNAVAILABLE / FAULT / WARMING_UP if node timed out
                if health_state.status in ("UNAVAILABLE", "FAULT"):
                    decision = self._health_to_decision(health_state)
                    self._latest_decision = decision
                    self._record_transition(
                        previous_status=previous_status,
                        decision=decision,
                        source=self._current_source,
                        now=ref,
                    )
            elif health_state.status == "UNAVAILABLE":
                # Keep explanation seconds up to date even while remaining UNAVAILABLE
                self._latest_decision = self._health_to_decision(health_state)

            muted, mute_rem = self._is_muted(ref)
            d = self._latest_decision
            return StatusResponse(
                status=d.status,
                episode_id=d.episode_id,
                source=self._current_source,
                configuration=self._config.system.active_configuration,
                predicted_class=d.predicted_class,
                model_scores=d.model_scores,
                aps=d.aps,
                aps_band=d.aps_band,
                fired_rules=d.fired_rules,
                fusion_cell=d.fusion_cell,
                override_applied=d.override_applied,
                explanation_text=d.explanation_text,
                muted=muted,
                mute_remaining_s=mute_rem,
                health=self._latest_health,
                latest_g_raw=self._latest_msg.g_raw if self._latest_msg else None,
                latest_t_c=self._latest_health.effective_t_c,
                latest_h_rh=self._latest_health.effective_h_rh,
                last_message_utc=(
                    self._health.last_valid_rx_at.isoformat()
                    if self._health.last_valid_rx_at
                    else None
                ),
            )

    def confirm_episode(
        self,
        episode_id: str,
        operator_role: str,
        now: Optional[datetime] = None,
    ) -> bool:
        ref = now or self._clock()
        with self._lock:
            if not self._storage.confirm_episode(episode_id, ref):
                return False
            self._storage.append_audit(
                time_utc=ref,
                action="confirm",
                operator_role=operator_role,
                episode_id=episode_id,
                note="Operator confirmed alert episode.",
            )
            return True

    def mute_episode(
        self,
        episode_id: str,
        operator_role: str,
        now: Optional[datetime] = None,
    ) -> Optional[datetime]:
        ref = now or self._clock()
        with self._lock:
            ep = self._storage.get_episode(episode_id)
            if ep is None:
                return None
            muted_until = ref + timedelta(seconds=self._config.system.decision.mute_duration_seconds)
            self._storage.mute_episode(episode_id, muted_until)
            if self._active_episode_id == episode_id:
                self._muted_until_utc = muted_until
            self._storage.append_audit(
                time_utc=ref,
                action="mute",
                operator_role=operator_role,
                episode_id=episode_id,
                note=f"Buzzer muted for {self._config.system.decision.mute_duration_seconds}s.",
            )
            return muted_until

    def mark_false_alarm(
        self,
        episode_id: str,
        operator_role: str,
        note: str = "",
        now: Optional[datetime] = None,
    ) -> bool:
        ref = now or self._clock()
        sanitized = html.escape(note.strip()[:280], quote=True)
        with self._lock:
            if not self._storage.mark_false_alarm(episode_id, sanitized):
                return False
            self._storage.append_audit(
                time_utc=ref,
                action="mark_false_alarm",
                operator_role=operator_role,
                episode_id=episode_id,
                note=sanitized,
            )
            return True
