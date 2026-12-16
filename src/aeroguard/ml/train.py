"""Reproducible GroupKFold ML training CLI & Model Card generator (FR-ML-02 to FR-ML-09)."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score, recall_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

from aeroguard.ml.baselines import tune_fixed_threshold
from aeroguard.ml.features import FEATURE_COLUMNS, load_dataset_windows

ModelKind = Literal["random_forest", "logistic_regression", "svm"]


def _build_pipeline(model_kind: ModelKind, seed: int) -> Pipeline:
    if model_kind == "random_forest":
        clf = RandomForestClassifier(
            n_estimators=150,
            max_depth=12,
            random_state=seed,
            n_jobs=1,
        )
    elif model_kind == "logistic_regression":
        clf = LogisticRegression(max_iter=1000, random_state=seed)
    elif model_kind == "svm":
        clf = CalibratedClassifierCV(
            SVC(kernel="rbf", C=1.0, random_state=seed),
            ensemble=False,
        )
    else:
        raise ValueError(f"Unsupported model kind: {model_kind}")

    return Pipeline([("scaler", StandardScaler()), ("clf", clf)])


def _evaluate_cv(
    train_df: pd.DataFrame,
    seed: int,
) -> dict[str, dict[str, float]]:
    x = train_df[FEATURE_COLUMNS].to_numpy(dtype=np.float64)
    y = train_df["label"].to_numpy(dtype=str)
    groups = train_df["session_id"].to_numpy(dtype=str)

    n_sessions = len(np.unique(groups))
    n_splits = min(5, n_sessions)
    if n_splits < 2:
        raise ValueError(f"Need at least 2 training sessions for GroupKFold; got {n_sessions}")

    gkf = GroupKFold(n_splits=n_splits)
    candidates: tuple[ModelKind, ...] = ("random_forest", "logistic_regression", "svm")
    results: dict[str, dict[str, float]] = {}

    for kind in candidates:
        oof_preds = np.empty_like(y, dtype=object)
        t0 = time.perf_counter()
        for tr_idx, va_idx in gkf.split(x, y, groups):
            pipe = _build_pipeline(kind, seed)
            pipe.fit(x[tr_idx], y[tr_idx])
            oof_preds[va_idx] = pipe.predict(x[va_idx])
        elapsed_s = time.perf_counter() - t0

        macro_f1 = float(f1_score(y, oof_preds, average="macro", zero_division=0))
        y_haz = np.isin(y, ["gas", "smoke"])
        p_haz = np.isin(oof_preds, ["gas", "smoke"])
        haz_rec = float(recall_score(y_haz, p_haz, zero_division=0))

        results[kind] = {
            "cv_macro_f1": round(macro_f1, 4),
            "cv_hazard_recall": round(haz_rec, 4),
            "cv_fit_time_s": round(elapsed_s, 4),
        }

    return results


def train_model(
    *,
    data_dir: Path,
    model_dir: Path = Path("models"),
    version: str = "v0_synthetic",
    seed: int = 42,
    held_out_count: int = 2,
    model_type: ModelKind = "random_forest",
    corrections_dir: Optional[Path] = None,
    window_seconds: int = 10,
    hop_seconds: int = 1,
    min_completeness: float = 0.8,
) -> dict[str, Any]:
    """Run leakage-free GroupKFold training and emit versioned .joblib + model_card JSON."""
    df = load_dataset_windows(
        data_dir,
        window_seconds=window_seconds,
        hop_seconds=hop_seconds,
        min_completeness=min_completeness,
        corrections_dir=corrections_dir,
    )
    if df.empty:
        raise ValueError(f"No valid training windows extracted from {data_dir}")

    sessions = sorted(df["session_id"].unique().tolist())
    if len(sessions) <= held_out_count:
        raise ValueError(
            f"Need more than {held_out_count} sessions to hold out test sessions; found {len(sessions)}"
        )

    # FR-ML-04: Lock complete held-out sessions before any tuning or model selection
    held_out_sessions = sessions[-held_out_count:]
    train_sessions = sessions[:-held_out_count]

    train_df = df[df["session_id"].isin(train_sessions)].reset_index(drop=True)
    cv_comparison = _evaluate_cv(train_df, seed=seed)

    # FR-DR-07: Tune fixed-threshold baseline strictly on training sessions
    fixed_params = tune_fixed_threshold(train_df)

    # Fit final selected pipeline on all training sessions
    x_train = train_df[FEATURE_COLUMNS].to_numpy(dtype=np.float64)
    y_train = train_df["label"].to_numpy(dtype=str)

    final_pipe = _build_pipeline(model_type, seed=seed)
    t_train_start = time.perf_counter()
    final_pipe.fit(x_train, y_train)
    cpu_train_time_s = time.perf_counter() - t_train_start

    # Measure single-window CPU inference latency (NFR-E-02)
    sample_count = min(200, len(x_train))
    latencies_ms: list[float] = []
    for i in range(sample_count):
        row_x = x_train[i : i + 1]
        t0 = time.perf_counter()
        final_pipe.predict_proba(row_x)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    class_names = [str(c) for c in final_pipe.classes_]
    model_dir = Path(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / f"model_{version}.joblib"
    card_path = model_dir / f"model_card_{version}.json"

    bundle = {
        "pipeline": final_pipe,
        "feature_columns": FEATURE_COLUMNS,
        "class_names": class_names,
        "model_version": version,
        "selected_model": model_type,
        "seed": seed,
        "train_sessions": train_sessions,
        "held_out_sessions": held_out_sessions,
        "fixed_threshold_params": fixed_params,
    }
    joblib.dump(bundle, model_path)

    is_synthetic = "synthetic" in str(data_dir).lower() or "synthetic" in version.lower()
    model_card = {
        "model_version": version,
        "trained_at_utc": datetime.now(timezone.utc).isoformat(),
        "data_dir": str(data_dir),
        "is_synthetic_placeholder": is_synthetic,
        "seed": seed,
        "selected_model": model_type,
        "selection_rationale": (
            "Random Forest primary candidate (FR-ML-02) wrapped in a StandardScaler sklearn Pipeline "
            "for non-linear multi-sensor boundary separation on laptop CPU."
        ),
        "hyperparameters": final_pipe.named_steps["clf"].get_params(),
        "feature_columns": FEATURE_COLUMNS,
        "class_names": class_names,
        "train_sessions": train_sessions,
        "held_out_sessions": held_out_sessions,
        "train_windows_count": int(len(train_df)),
        "cv_comparison": cv_comparison,
        "fixed_threshold_params": fixed_params,
        "cpu_train_time_s": round(cpu_train_time_s, 4),
        "cpu_inference_median_ms": round(float(np.median(latencies_ms)), 4),
        "cpu_inference_p95_ms": round(float(np.percentile(latencies_ms, 95)), 4),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "scikit_learn": sklearn.__version__,
        },
        "model_artefact": str(model_path),
    }
    card_path.write_text(json.dumps(model_card, indent=2), encoding="utf-8")
    return model_card


def main() -> int:
    parser = argparse.ArgumentParser(description="AeroGuard Reproducible ML Training CLI")
    parser.add_argument("--data-dir", type=Path, default=Path("data/synthetic"))
    parser.add_argument("--corrections-dir", type=Path, default=None)
    parser.add_argument("--model-dir", type=Path, default=Path("models"))
    parser.add_argument("--version", type=str, default="v0_synthetic")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--held-out-count", type=int, default=2)
    parser.add_argument(
        "--model-type",
        choices=["random_forest", "logistic_regression", "svm"],
        default="random_forest",
    )
    args = parser.parse_args()

    card = train_model(
        data_dir=args.data_dir,
        model_dir=args.model_dir,
        version=args.version,
        seed=args.seed,
        held_out_count=args.held_out_count,
        model_type=args.model_type,
        corrections_dir=args.corrections_dir,
    )
    print(f"Trained {card['model_version']} ({card['selected_model']}) in {card['cpu_train_time_s']}s")
    print(f"Held-out sessions locked: {card['held_out_sessions']}")
    print(f"CV comparison: {json.dumps(card['cv_comparison'])}")
    print(f"Saved: {card['model_artefact']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
