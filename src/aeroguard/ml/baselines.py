"""Baseline detectors and shared episode state tracker (FR-DR-06 to FR-DR-09)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd

from aeroguard.ml.classifier import MLClassifier
from aeroguard.schemas import EventClass, FeatureWindow, PredictionResult, SystemStatus


class EpisodeTracker:
    """Tracks alert episodes: starts on first ALERT, ends after N consecutive non-ALERT windows."""

    def __init__(self, end_non_alert_windows: int = 3) -> None:
        self.end_non_alert_windows = end_non_alert_windows
        self.episodes_started: int = 0
        self.active: bool = False
        self.non_alert_streak: int = 0
        self.first_alert_utc: Optional[datetime] = None

    def reset(self) -> None:
        self.episodes_started = 0
        self.active = False
        self.non_alert_streak = 0
        self.first_alert_utc = None

    def step(self, status: SystemStatus, timestamp: Optional[datetime] = None) -> bool:
        """Advance episode state by one window; returns True when a new episode starts."""
        if status == SystemStatus.ALERT:
            self.non_alert_streak = 0
            if not self.active:
                self.active = True
                self.episodes_started += 1
                if self.first_alert_utc is None and timestamp is not None:
                    self.first_alert_utc = timestamp
                return True
            return False

        if self.active:
            self.non_alert_streak += 1
            if self.non_alert_streak >= self.end_non_alert_windows:
                self.active = False
                self.non_alert_streak = 0
        return False


class FixedThresholdBaseline:
    """Fixed-threshold baseline raising ALERT after K consecutive windows above threshold (FR-DR-07)."""

    def __init__(
        self,
        gas_dev_threshold_pct: float = 20.0,
        consecutive_windows: int = 3,
    ) -> None:
        self.gas_dev_threshold_pct = float(gas_dev_threshold_pct)
        self.consecutive_windows = int(consecutive_windows)
        self._streak: int = 0

    def reset(self) -> None:
        self._streak = 0

    def step(self, window: FeatureWindow) -> SystemStatus:
        if window.is_complete and window.gas_dev_pct >= self.gas_dev_threshold_pct:
            self._streak += 1
        else:
            self._streak = 0

        if self._streak >= self.consecutive_windows:
            return SystemStatus.ALERT
        return SystemStatus.NORMAL


class MLOnlyBaseline:
    """ML-only baseline raising ALERT on gas/smoke predictions (FR-DR-09)."""

    def __init__(self, classifier: MLClassifier) -> None:
        self._classifier = classifier

    def step(self, window: FeatureWindow) -> tuple[SystemStatus, PredictionResult]:
        pred = self._classifier.predict(window)
        if pred.predicted_class in (EventClass.GAS, EventClass.SMOKE):
            return SystemStatus.ALERT, pred
        if pred.predicted_class == EventClass.INTERFERENCE:
            return SystemStatus.MONITORING, pred
        return SystemStatus.NORMAL, pred


def tune_fixed_threshold(
    train_df: pd.DataFrame,
    *,
    end_non_alert_windows: int = 3,
) -> dict[str, float | int]:
    """Tune fixed-threshold parameters strictly on training sessions (FR-DR-07)."""
    thresholds = [10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0]
    consecutives = [2, 3, 4, 5]

    best_score = -1e9
    best_params: dict[str, float | int] = {
        "gas_dev_threshold_pct": 20.0,
        "consecutive_windows": 3,
    }

    trials = list(train_df.groupby(["session_id", "trial_id"], sort=False))
    for thresh in thresholds:
        for consec in consecutives:
            haz_total = 0
            haz_detected = 0
            int_total = 0
            int_fa = 0

            for (_, _), tdf in trials:
                lbl = str(tdf["label"].iloc[0])
                detector = FixedThresholdBaseline(thresh, consec)
                tracker = EpisodeTracker(end_non_alert_windows=end_non_alert_windows)

                for gas_dev in tdf["gas_dev_pct"].tolist():
                    fw = FeatureWindow(
                        is_complete=True,
                        sample_count=10,
                        clean_air_ref=400.0,
                        g_mean=400.0,
                        g_std=0.0,
                        g_max=400.0,
                        gas_dev_pct=float(gas_dev),
                        gas_rate_pct_s=0.0,
                    )
                    tracker.step(detector.step(fw))

                if lbl in ("gas", "smoke"):
                    haz_total += 1
                    if tracker.episodes_started > 0:
                        haz_detected += 1
                elif lbl == "interference":
                    int_total += 1
                    if tracker.episodes_started > 0:
                        int_fa += 1

            haz_rec = (haz_detected / haz_total) if haz_total > 0 else 0.0
            int_far = (int_fa / int_total) if int_total > 0 else 0.0
            score = haz_rec - 0.5 * int_far
            if score > best_score:
                best_score = score
                best_params = {
                    "gas_dev_threshold_pct": thresh,
                    "consecutive_windows": consec,
                }

    return best_params
