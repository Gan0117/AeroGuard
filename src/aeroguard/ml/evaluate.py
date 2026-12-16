"""Held-out evaluation runner for AeroGuard configurations (FR-EV-01 to FR-EV-07, C1-C4, RAI-03)."""

from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
from sklearn.metrics import classification_report, confusion_matrix, f1_score

from aeroguard.backend.config_loader import load_app_config
from aeroguard.ml.baselines import EpisodeTracker, FixedThresholdBaseline, MLOnlyBaseline
from aeroguard.ml.classifier import MLClassifier
from aeroguard.ml.features import FEATURE_COLUMNS, load_dataset_windows
from aeroguard.reasoning.decision import DecisionEngine
from aeroguard.reasoning.explain import verify_explanation_faithfulness
from aeroguard.reasoning.fuzzy import MamdaniFuzzyEngine
from aeroguard.schemas import FeatureWindow, HealthState, SystemStatus

CLASSES = ["normal", "interference", "gas", "smoke"]


def wilson_ci_95(successes: int, total: int) -> tuple[float, float]:
    """95% Wilson score confidence interval (safe when total == 0)."""
    if total <= 0:
        return 0.0, 0.0
    z = 1.959963984540054
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def _row_to_feature_window(row: pd.Series) -> FeatureWindow:
    return FeatureWindow(
        is_complete=True,
        sample_count=int(row["sample_count"]),
        clean_air_ref=float(row["clean_air_ref"]),
        g_mean=float(row["g_mean"]),
        g_std=float(row["g_std"]),
        g_max=float(row["g_max"]),
        gas_dev_pct=float(row["gas_dev_pct"]),
        gas_rate_pct_s=float(row["gas_rate_pct_s"]),
        t_mean=float(row["t_mean"]),
        t_dev=float(row["t_dev"]),
        temp_rate_c_min=float(row["temp_rate_c_min"]),
        h_mean=float(row["h_mean"]),
        h_dev=float(row["h_dev"]),
        hum_rate_rh_s=float(row["hum_rate_rh_s"]),
    )


def _humidity_bucket(h_mean: float) -> str:
    if h_mean < 60.0:
        return "<60%"
    if h_mean <= 70.0:
        return "60-70%"
    return ">70%"


def _evaluate_configuration(
    config_name: str,
    held_out_df: pd.DataFrame,
    classifier: MLClassifier,
    fixed_params: dict[str, Any],
    decision_engine: Optional[DecisionEngine] = None,
) -> dict[str, Any]:
    """Evaluate one configuration across held-out trials."""
    fixed_det = FixedThresholdBaseline(
        gas_dev_threshold_pct=float(fixed_params["gas_dev_threshold_pct"]),
        consecutive_windows=int(fixed_params["consecutive_windows"]),
    )
    ml_det = MLOnlyBaseline(classifier)
    ok_health = HealthState(status="OK")

    y_true_win: list[str] = []
    y_pred_win: list[str] = []
    latencies_ms: list[float] = []
    c6_checked = 0
    c6_passed = 0

    hazard_total = 0
    hazard_detected = 0
    int_total = 0
    int_fa = 0
    int_by_sub: dict[str, dict[str, int]] = {}
    session_stats: dict[str, dict[str, int]] = {}
    humidity_stats: dict[str, dict[str, int]] = {}
    stim_to_alert_s: list[float] = []
    error_analysis: list[dict[str, Any]] = []

    for (session_id, trial_id), tdf in held_out_df.groupby(["session_id", "trial_id"], sort=False):
        lbl = str(tdf["label"].iloc[0])
        sub_lbl = str(tdf["sub_label"].iloc[0])
        onset_raw = str(tdf["stimulus_onset_utc"].iloc[0]).strip()
        onset_dt = datetime.fromisoformat(onset_raw) if onset_raw else None
        h_bucket = _humidity_bucket(float(tdf["h_mean"].iloc[0]))

        fixed_det.reset()
        tracker = EpisodeTracker(end_non_alert_windows=3)
        pred_classes_in_trial: list[str] = []
        last_explanation = ""
        first_alert_explanation = ""

        for _, row in tdf.iterrows():
            fw = _row_to_feature_window(row)
            win_dt = datetime.fromisoformat(str(row["window_end_utc"]))

            t0 = time.perf_counter()
            if config_name == "fixed_threshold":
                status = fixed_det.step(fw)
                pred_lbl = "gas" if status == SystemStatus.ALERT else "normal"
                exp_text = f"Fixed threshold check ({fw.gas_dev_pct:.1f}% >= {fixed_params['gas_dev_threshold_pct']}%)."
            elif config_name == "ml_only":
                status, pred = ml_det.step(fw)
                pred_lbl = pred.predicted_class.value
                exp_text = f"ML-only predicted {pred_lbl}."
            elif config_name in ("hybrid", "fuzzy_only"):
                assert decision_engine is not None
                dec = decision_engine.evaluate(health_state=ok_health, window=fw, mode=config_name)
                status = dec.status
                if dec.predicted_class is not None:
                    pred_lbl = dec.predicted_class.value
                else:
                    pred_lbl = "gas" if status == SystemStatus.ALERT else "normal"
                exp_text = dec.explanation_text
                c6_checked += 1
                violations = verify_explanation_faithfulness(
                    dec.explanation_text,
                    status=dec.status,
                    fired_rules=dec.fired_rules,
                    window=fw,
                    override_applied=dec.override_applied,
                    predicted_class=dec.predicted_class.value if dec.predicted_class else None,
                )
                if not violations:
                    c6_passed += 1
            else:
                raise ValueError(f"Unsupported config: {config_name}")
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

            started_now = tracker.step(status, timestamp=win_dt)
            if started_now and not first_alert_explanation:
                first_alert_explanation = exp_text
            last_explanation = exp_text
            y_true_win.append(lbl)
            y_pred_win.append(pred_lbl)
            pred_classes_in_trial.append(pred_lbl)

        # Aggregate trial-level & subgroup stats (RAI-03, FR-EV-03, FR-EV-05)
        s_entry = session_stats.setdefault(str(session_id), {"hazard_total": 0, "hazard_detected": 0, "int_total": 0, "int_fa": 0})
        h_entry = humidity_stats.setdefault(h_bucket, {"hazard_total": 0, "hazard_detected": 0, "int_total": 0, "int_fa": 0})

        if lbl in ("gas", "smoke"):
            hazard_total += 1
            s_entry["hazard_total"] += 1
            h_entry["hazard_total"] += 1
            if tracker.episodes_started > 0:
                hazard_detected += 1
                s_entry["hazard_detected"] += 1
                h_entry["hazard_detected"] += 1
                if onset_dt is not None and tracker.first_alert_utc is not None:
                    delta = (tracker.first_alert_utc - onset_dt).total_seconds()
                    if delta >= 0:
                        stim_to_alert_s.append(delta)
            else:
                error_analysis.append(
                    {
                        "session_id": str(session_id),
                        "trial_id": str(trial_id),
                        "label": lbl,
                        "sub_label": sub_lbl,
                        "error_type": "FN",
                        "window_predictions": sorted(set(pred_classes_in_trial)),
                        "explanation": last_explanation or f"No ALERT episode raised during {lbl} trial.",
                    }
                )
        elif lbl == "interference":
            int_total += 1
            s_entry["int_total"] += 1
            h_entry["int_total"] += 1
            sub_key = sub_lbl or "unknown"
            sub_entry = int_by_sub.setdefault(sub_key, {"trials": 0, "false_alarm_episodes": 0})
            sub_entry["trials"] += 1
            if tracker.episodes_started > 0:
                int_fa += tracker.episodes_started
                s_entry["int_fa"] += tracker.episodes_started
                h_entry["int_fa"] += tracker.episodes_started
                sub_entry["false_alarm_episodes"] += tracker.episodes_started
                error_analysis.append(
                    {
                        "session_id": str(session_id),
                        "trial_id": str(trial_id),
                        "label": lbl,
                        "sub_label": sub_lbl,
                        "error_type": "FA",
                        "window_predictions": sorted(set(pred_classes_in_trial)),
                        "explanation": first_alert_explanation or f"Raised {tracker.episodes_started} false-alarm episode(s) on {sub_key} interference.",
                    }
                )
        elif lbl == "normal" and tracker.episodes_started > 0:
            error_analysis.append(
                {
                    "session_id": str(session_id),
                    "trial_id": str(trial_id),
                    "label": lbl,
                    "sub_label": "",
                    "error_type": "FA",
                    "window_predictions": sorted(set(pred_classes_in_trial)),
                    "explanation": first_alert_explanation or f"Raised {tracker.episodes_started} false-alarm episode(s) during clean air.",
                }
            )

    haz_recall = round((hazard_detected / hazard_total), 4) if hazard_total else 0.0
    ci_low, ci_high = wilson_ci_95(hazard_detected, hazard_total)
    macro_f1 = round(float(f1_score(y_true_win, y_pred_win, labels=CLASSES, average="macro", zero_division=0)), 4)
    cls_rep = classification_report(
        y_true_win, y_pred_win, labels=CLASSES, output_dict=True, zero_division=0
    )
    cm = confusion_matrix(y_true_win, y_pred_win, labels=CLASSES).tolist()

    return {
        "configuration": config_name,
        "macro_f1": macro_f1,
        "per_class": {
            c: {
                "precision": round(float(cls_rep[c]["precision"]), 4),
                "recall": round(float(cls_rep[c]["recall"]), 4),
                "f1": round(float(cls_rep[c]["f1-score"]), 4),
                "support": int(cls_rep[c]["support"]),
            }
            for c in CLASSES
        },
        "confusion_matrix_labels": CLASSES,
        "confusion_matrix": cm,
        "hazard_trials_total": hazard_total,
        "hazard_trials_detected": hazard_detected,
        "hazard_recall": haz_recall,
        "hazard_recall_ci95": [ci_low, ci_high],
        "interference_trials_total": int_total,
        "interference_false_alarm_episodes": int_fa,
        "interference_by_sub_label": int_by_sub,
        "latency_median_ms": round(float(np.median(latencies_ms)), 4) if latencies_ms else 0.0,
        "latency_p95_ms": round(float(np.percentile(latencies_ms, 95)), 4) if latencies_ms else 0.0,
        "stimulus_to_alert_median_s": round(float(np.median(stim_to_alert_s)), 2) if stim_to_alert_s else None,
        "c6_faithfulness": (
            {"checked": c6_checked, "passed": c6_passed, "rate": round(c6_passed / c6_checked, 4) if c6_checked else 1.0}
            if c6_checked > 0
            else None
        ),
        "subgroups": {
            "by_session": session_stats,
            "by_humidity_range": humidity_stats,
        },
        "error_analysis": error_analysis,
    }


def _reasoning_available() -> bool:
    try:
        importlib.import_module("aeroguard.reasoning.fuzzy")
        importlib.import_module("aeroguard.reasoning.decision")
        return True
    except ModuleNotFoundError:
        return False


def _format_markdown_report(report: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# AeroGuard Held-Out Evaluation Report ({report['model_version']})",
        "",
        f"- **Generated:** {report['evaluated_at_utc']}",
        f"- **Data Directory:** `{report['data_dir']}`",
        f"- **Held-Out Sessions (Locked):** {', '.join(report['held_out_sessions'])}",
        "",
        "## 1. Cross-Validation vs Held-Out Summary (FR-EV-06)",
        "",
        "### Training-Fold GroupKFold CV (from Model Card)",
        "",
        "| Candidate | CV Macro F1 | CV Hazard Recall | Fit Time (s) |",
        "| --- | :---: | :---: | :---: |",
    ]
    for name, metrics in report.get("cv_comparison", {}).items():
        lines.append(
            f"| `{name}` | {metrics['cv_macro_f1']} | {metrics['cv_hazard_recall']} | {metrics['cv_fit_time_s']} |"
        )

    lines.extend(
        [
            "",
            "### Held-Out Test Set Comparison",
            "",
            "| Configuration | Macro F1 (C2) | Hazard Recall (C1) | 95% CI | Interference FA Episodes (C3) | Latency p95 (ms) |",
            "| --- | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for cfg_name, res in report["configurations"].items():
        ci = res["hazard_recall_ci95"]
        lines.append(
            f"| `{cfg_name}` | {res['macro_f1']} | {res['hazard_recall']} | [{ci[0]}, {ci[1]}] | "
            f"{res['interference_false_alarm_episodes']} / {res['interference_trials_total']} | {res['latency_p95_ms']} |"
        )

    if report.get("pending_configurations"):
        lines.append("")
        lines.append(
            f"> Pending Phase 4 reasoning module: {', '.join(report['pending_configurations'])}"
        )

    lines.extend(["", "## 2. Interference False Alarms by Sub-Label (FR-EV-03)", ""])
    for cfg_name, res in report["configurations"].items():
        lines.append(f"- **`{cfg_name}`:** `{json.dumps(res['interference_by_sub_label'])}`")

    lines.extend(["", "## 3. Error Analysis (FN / FA Trials, FR-EV-05)", ""])
    for cfg_name, res in report["configurations"].items():
        lines.append(f"### `{cfg_name}`")
        if not res["error_analysis"]:
            lines.append("- No false negatives or false alarms on held-out trials.")
        else:
            for err in res["error_analysis"]:
                lines.append(
                    f"- **{err['error_type']}** `{err['session_id']}/{err['trial_id']}` "
                    f"({err['label']}/{err['sub_label'] or '-'}): {err['explanation']}"
                )
        lines.append("")
    return "\n".join(lines)


def run_evaluation(
    *,
    data_dir: Path,
    model_path: Path,
    out_dir: Path,
    corrections_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Run held-out evaluation across available configurations and write JSON & MD reports."""
    classifier = MLClassifier.load(model_path)
    held_out = classifier.held_out_sessions
    if not held_out:
        raise ValueError("Model artefact does not specify locked held_out_sessions.")

    card_path = model_path.parent / f"model_card_{classifier.model_version}.json"
    cv_comparison: dict[str, Any] = {}
    if card_path.exists():
        card_data = json.loads(card_path.read_text(encoding="utf-8"))
        cv_comparison = card_data.get("cv_comparison", {})

    df = load_dataset_windows(data_dir, corrections_dir=corrections_dir)
    held_out_df = df[df["session_id"].isin(held_out)].reset_index(drop=True)
    if held_out_df.empty:
        raise ValueError(f"No held-out windows found for sessions {held_out} in {data_dir}")

    app_cfg = load_app_config(Path("config"))
    fuzzy_engine = MamdaniFuzzyEngine(app_cfg.fuzzy)
    decision_engine = DecisionEngine(app_cfg, fuzzy_engine, classifier)

    configs_out: dict[str, Any] = {}
    for cfg_name in ("fixed_threshold", "ml_only", "hybrid", "fuzzy_only"):
        configs_out[cfg_name] = _evaluate_configuration(
            cfg_name,
            held_out_df,
            classifier,
            classifier.fixed_threshold_params,
            decision_engine=decision_engine,
        )

    pending: list[str] = []

    report: dict[str, Any] = {
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model_version": classifier.model_version,
        "data_dir": str(data_dir),
        "held_out_sessions": held_out,
        "held_out_windows_count": int(len(held_out_df)),
        "fixed_threshold_params": classifier.fixed_threshold_params,
        "cv_comparison": cv_comparison,
        "configurations": configs_out,
        "pending_configurations": pending,
    }

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "evaluation_report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    (out_dir / "evaluation_report.md").write_text(
        _format_markdown_report(report), encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="AeroGuard Evaluation Report CLI")
    parser.add_argument("--data-dir", type=Path, default=Path("data/synthetic"))
    parser.add_argument("--model", type=Path, default=Path("models/model_v0_synthetic.joblib"))
    parser.add_argument("--out-dir", type=Path, default=Path("reports/eval_v0_synthetic"))
    parser.add_argument("--corrections-dir", type=Path, default=None)
    args = parser.parse_args()

    report = run_evaluation(
        data_dir=args.data_dir,
        model_path=args.model,
        out_dir=args.out_dir,
        corrections_dir=args.corrections_dir,
    )
    for cfg_name, res in report["configurations"].items():
        print(
            f"[{cfg_name}] Macro F1={res['macro_f1']} | Hazard Recall={res['hazard_recall']} "
            f"CI95={res['hazard_recall_ci95']} | Interference FA={res['interference_false_alarm_episodes']} | "
            f"p95={res['latency_p95_ms']} ms"
        )
    print(f"Reports saved to {args.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
