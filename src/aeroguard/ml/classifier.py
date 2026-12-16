"""ML classifier inference wrapper returning predicted class and model scores (FR-ML-01, FR-ML-06)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import joblib
import numpy as np

from aeroguard.ml.features import FEATURE_COLUMNS, feature_window_to_vector
from aeroguard.schemas import EventClass, FeatureWindow, PredictionResult


class MLClassifier:
    """Loads a versioned scikit-learn Pipeline artefact and predicts EventClass + model scores."""

    def __init__(self, bundle: dict[str, Any]) -> None:
        self.pipeline = bundle["pipeline"]
        self.feature_columns: list[str] = list(bundle.get("feature_columns", FEATURE_COLUMNS))
        self.class_names: list[str] = list(bundle["class_names"])
        self.model_version: str = str(bundle["model_version"])
        self.selected_model: str = str(bundle.get("selected_model", "random_forest"))
        self.fixed_threshold_params: dict[str, Any] = dict(
            bundle.get("fixed_threshold_params", {"gas_dev_threshold_pct": 20.0, "consecutive_windows": 3})
        )
        self.held_out_sessions: list[str] = list(bundle.get("held_out_sessions", []))

    @classmethod
    def load(cls, model_path: Path) -> "MLClassifier":
        bundle = joblib.load(Path(model_path))
        return cls(bundle)

    def predict(self, window: FeatureWindow) -> PredictionResult:
        """Predict EventClass and per-class model scores (not danger probabilities, FR-ML-06)."""
        vec = feature_window_to_vector(window)
        x = np.asarray([vec], dtype=np.float64)
        return self.predict_array(x)[0]

    def predict_array(self, x: np.ndarray) -> list[PredictionResult]:
        """Batch inference over a 2D float64 array aligned with FEATURE_COLUMNS."""
        classes = [str(c) for c in getattr(self.pipeline, "classes_", self.class_names)]
        if hasattr(self.pipeline, "predict_proba"):
            probs_matrix = self.pipeline.predict_proba(x)
            preds = [classes[int(np.argmax(row))] for row in probs_matrix]
        else:
            preds = [str(p) for p in self.pipeline.predict(x)]
            probs_matrix = np.zeros((len(preds), len(classes)), dtype=np.float64)
            for i, p in enumerate(preds):
                if p in classes:
                    probs_matrix[i, classes.index(p)] = 1.0

        results: list[PredictionResult] = []
        for pred_label, probs in zip(preds, probs_matrix):
            scores = {cls_name: round(float(val), 4) for cls_name, val in zip(classes, probs)}
            results.append(
                PredictionResult(
                    predicted_class=EventClass(pred_label),
                    model_scores=scores,
                    model_version=self.model_version,
                )
            )
        return results
