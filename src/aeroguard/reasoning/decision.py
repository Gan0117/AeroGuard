"""Decision rules, 3x3 hybrid fusion, safety override, and live pipeline adapter (FR-DR-01 to FR-DR-06)."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from aeroguard.backend.config_loader import AppConfig
from aeroguard.ml.classifier import MLClassifier
from aeroguard.ml.features import SlidingWindowFeatureExtractor
from aeroguard.reasoning.explain import generate_explanation
from aeroguard.reasoning.fuzzy import MamdaniFuzzyEngine
from aeroguard.schemas import (
    DecisionResult,
    EventClass,
    FeatureWindow,
    FuzzyResult,
    HealthState,
    PredictionResult,
    SystemStatus,
    TelemetryMessage,
)

logger = logging.getLogger(__name__)


class DecisionEngine:
    """Applies strict precedence: Device Health -> Safety Override -> Fusion / Mode logic."""

    def __init__(
        self,
        app_config: AppConfig,
        fuzzy_engine: MamdaniFuzzyEngine,
        classifier: Optional[MLClassifier] = None,
    ) -> None:
        self._config = app_config
        self._fuzzy = fuzzy_engine
        self._classifier = classifier

    @property
    def model_version(self) -> str:
        return self._classifier.model_version if self._classifier is not None else "none"

    def evaluate(
        self,
        *,
        health_state: HealthState,
        window: Optional[FeatureWindow],
        mode: Optional[str] = None,
        fixed_threshold_pct: float = 20.0,
    ) -> DecisionResult:
        """Evaluate one window or health state into a DecisionResult with faithful explanation."""
        cfg = self._config
        active_mode = mode or cfg.system.active_configuration

        # 1. Strict Precedence: Device Health (FR-DR-01)
        if health_state.status != "OK":
            status_map = {
                "UNAVAILABLE": SystemStatus.UNAVAILABLE,
                "FAULT": SystemStatus.FAULT,
                "WARMING_UP": SystemStatus.WARMING_UP,
            }
            sys_status = status_map.get(health_state.status, SystemStatus.FAULT)
            explanation = generate_explanation(
                status=sys_status,
                fuzzy_config=cfg.fuzzy,
                health_cause=health_state.cause,
            )
            return DecisionResult(
                status=sys_status,
                health_cause=health_state.cause,
                explanation_text=explanation,
                model_version=self.model_version,
                rule_config_version=cfg.rule_config_version,
            )

        # 2. Incomplete Window Gate (FR-FE-07, FR-DH-05): never produce NORMAL
        if (
            window is None
            or not window.is_complete
            or window.t_mean is None
            or window.h_mean is None
        ):
            cause = "Collecting initial 10-second sliding window before normal screening can resume."
            explanation = generate_explanation(
                status=SystemStatus.REVIEW_REQUIRED,
                fuzzy_config=cfg.fuzzy,
                window=window,
            )
            return DecisionResult(
                status=SystemStatus.REVIEW_REQUIRED,
                feature_values=window.model_dump() if window is not None else None,
                health_cause=cause,
                explanation_text=explanation,
                model_version=self.model_version,
                rule_config_version=cfg.rule_config_version,
            )

        fuzzy_res: Optional[FuzzyResult] = None
        pred_res: Optional[PredictionResult] = None

        if active_mode in ("hybrid", "fuzzy_only"):
            fuzzy_res = self._fuzzy.evaluate_window(window)

        if active_mode in ("hybrid", "ml_only") and self._classifier is not None:
            pred_res = self._classifier.predict(window)

        override_applied = False
        fusion_cell: Optional[str] = None
        health_cause: Optional[str] = None
        override_thresh = cfg.fusion.override_gas_dev_pct

        # 3. Safety Override (FR-DR-03, FT-14)
        if active_mode in ("hybrid", "fuzzy_only") and window.gas_dev_pct > override_thresh:
            status = SystemStatus.ALERT
            override_applied = True
            fusion_cell = "override"
        elif active_mode == "hybrid":
            if pred_res is None or fuzzy_res is None:
                # NFR-R-01: internal reasoning error (missing model) must fail safe to FAULT
                status = SystemStatus.FAULT
                fusion_cell = "missing_model"
                health_cause = "ML classifier model is unavailable; failing safe to FAULT."
            elif not fuzzy_res.fired_rules:
                status = SystemStatus.REVIEW_REQUIRED
                fusion_cell = "no_rule_fired"
            else:
                cls_key = pred_res.predicted_class.value
                status = cfg.fusion.fusion_table[cls_key][fuzzy_res.aps_band]
                fusion_cell = f"{cls_key}:{fuzzy_res.aps_band}"
        elif active_mode == "ml_only":
            if pred_res is None:
                status = SystemStatus.FAULT
                fusion_cell = "missing_model"
                health_cause = "ML classifier model is unavailable; failing safe to FAULT."
            elif pred_res.predicted_class in (EventClass.GAS, EventClass.SMOKE):
                status = SystemStatus.ALERT
            elif pred_res.predicted_class == EventClass.INTERFERENCE:
                status = SystemStatus.MONITORING
            else:
                status = SystemStatus.NORMAL
        elif active_mode == "fuzzy_only":
            assert fuzzy_res is not None
            if not fuzzy_res.fired_rules:
                status = SystemStatus.REVIEW_REQUIRED
                fusion_cell = "no_rule_fired"
            elif fuzzy_res.aps_band == "high":
                status = SystemStatus.ALERT
            elif fuzzy_res.aps_band == "moderate":
                status = SystemStatus.REVIEW_REQUIRED
            else:
                status = SystemStatus.NORMAL
        elif active_mode == "fixed_threshold":
            status = (
                SystemStatus.ALERT
                if window.gas_dev_pct >= fixed_threshold_pct
                else SystemStatus.NORMAL
            )
        else:
            raise ValueError(f"Unsupported active_configuration: {active_mode}")

        explanation = generate_explanation(
            status=status,
            fuzzy_config=cfg.fuzzy,
            window=window,
            prediction=pred_res,
            fuzzy=fuzzy_res,
            override_applied=override_applied,
            override_threshold_pct=override_thresh,
            health_cause=health_cause,
        )

        return DecisionResult(
            status=status,
            predicted_class=pred_res.predicted_class if pred_res else None,
            model_scores=pred_res.model_scores if pred_res else None,
            aps=fuzzy_res.aps if fuzzy_res else None,
            aps_band=fuzzy_res.aps_band if fuzzy_res else None,
            fired_rules=fuzzy_res.fired_rules if fuzzy_res else {},
            feature_values=window.model_dump(),
            fusion_cell=fusion_cell,
            override_applied=override_applied,
            health_cause=health_cause,
            explanation_text=explanation,
            model_version=self.model_version,
            rule_config_version=cfg.rule_config_version,
        )


class LiveCognitivePipeline:
    """Adapter connecting SlidingWindowFeatureExtractor + DecisionEngine to PipelineRunner."""

    def __init__(
        self,
        app_config: AppConfig,
        model_path: Optional[Path] = Path("models/model_v0_synthetic.joblib"),
    ) -> None:
        self._config = app_config
        self._fuzzy = MamdaniFuzzyEngine(app_config.fuzzy)

        classifier: Optional[MLClassifier] = None
        if model_path is not None and Path(model_path).exists():
            classifier = MLClassifier.load(Path(model_path))
            logger.info("Loaded ML classifier %s from %s", classifier.model_version, model_path)
        else:
            logger.warning("ML model artefact not found at %s; hybrid predictions disabled.", model_path)

        self._engine = DecisionEngine(app_config, self._fuzzy, classifier)
        self._extractor = SlidingWindowFeatureExtractor(
            window_seconds=app_config.system.window.window_seconds,
            hop_seconds=app_config.system.window.hop_seconds,
            min_completeness=app_config.system.window.min_completeness,
        )

    @property
    def model_version(self) -> str:
        return self._engine.model_version

    def observe_sample(
        self,
        msg: TelemetryMessage,
        health_state: HealthState,
        now: datetime,
    ) -> None:
        """Push non-OK samples (e.g. WARMING_UP) into window buffer without updating clean_air_ref."""
        self._extractor.push(
            timestamp_s=now.timestamp(),
            g_raw=msg.g_raw,
            t_c=health_state.effective_t_c,
            h_rh=health_state.effective_h_rh,
            status=None,
        )

    def __call__(
        self,
        msg: TelemetryMessage,
        health_state: HealthState,
        now: datetime,
    ) -> DecisionResult:
        """ReasoningHook called by PipelineRunner when device health is OK."""
        self._extractor.push(
            timestamp_s=now.timestamp(),
            g_raw=msg.g_raw,
            t_c=health_state.effective_t_c,
            h_rh=health_state.effective_h_rh,
            status=None,
        )
        window = self._extractor.compute_window(now_s=now.timestamp())
        decision = self._engine.evaluate(health_state=health_state, window=window)

        # FR-FE-05: Update clean_air_ref ONLY when status is NORMAL
        if decision.status == SystemStatus.NORMAL:
            self._extractor.update_clean_air_ref(float(msg.g_raw), SystemStatus.NORMAL)

        return decision
