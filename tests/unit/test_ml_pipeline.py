"""Unit tests for Module 2: features, baselines, reproducible training, and evaluation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from aeroguard.backend.replay import validate_and_load_csv
from aeroguard.ml.baselines import EpisodeTracker, FixedThresholdBaseline, MLOnlyBaseline
from aeroguard.ml.classifier import MLClassifier
from aeroguard.ml.evaluate import run_evaluation, wilson_ci_95
from aeroguard.ml.features import (
    SlidingWindowFeatureExtractor,
    apply_label_corrections,
)
from aeroguard.ml.synthetic import generate_synthetic_sessions
from aeroguard.ml.train import train_model
from aeroguard.schemas import FeatureWindow, SystemStatus


def test_features_sliding_window_math_and_completeness():
    ext = SlidingWindowFeatureExtractor(window_seconds=10, hop_seconds=1, min_completeness=0.8)
    ext.initialize_clean_air_ref(400.0)

    # 7 samples (< 80% of 10) -> incomplete (FR-FE-07)
    for t in range(7):
        ext.push(float(t), g_raw=400 + 10 * t, t_c=25.0 + 0.1 * t, h_rh=60.0 + 0.5 * t)
    fw_inc = ext.compute_window()
    assert fw_inc.is_complete is False
    assert fw_inc.sample_count == 7

    # 8th sample -> complete
    ext.push(7.0, g_raw=470, t_c=25.7, h_rh=63.5)
    fw = ext.compute_window()
    assert fw.is_complete is True
    assert fw.sample_count == 8
    assert fw.g_mean == pytest.approx(435.0, rel=1e-4)
    assert fw.g_max == 470.0
    assert fw.gas_dev_pct == pytest.approx((435.0 - 400.0) / 4095.0 * 100.0, rel=1e-4)
    assert fw.gas_rate_pct_s == pytest.approx(10.0 / 4095.0 * 100.0, rel=1e-4)
    assert fw.temp_rate_c_min == pytest.approx(0.1 * 60.0, rel=1e-4)
    assert fw.hum_rate_rh_s == pytest.approx(0.5, rel=1e-4)


def test_clean_air_ref_updates_only_in_normal():
    ext = SlidingWindowFeatureExtractor(clean_air_alpha=0.5)
    ext.initialize_clean_air_ref(400.0)

    for frozen_status in (
        SystemStatus.WARMING_UP,
        SystemStatus.MONITORING,
        SystemStatus.REVIEW_REQUIRED,
        SystemStatus.ALERT,
        SystemStatus.FAULT,
        SystemStatus.UNAVAILABLE,
    ):
        ext.push(1.0, g_raw=2000, t_c=25.0, h_rh=60.0, status=frozen_status)
        assert ext.clean_air_ref == 400.0

    # Only NORMAL updates clean_air_ref
    ext.push(2.0, g_raw=420, t_c=25.0, h_rh=60.0, status=SystemStatus.NORMAL)
    assert ext.clean_air_ref == pytest.approx(410.0)


def test_label_corrections_in_memory_only(tmp_path: Path):
    raw_csv = tmp_path / "raw.csv"
    raw_csv.write_text(
        "session_id,trial_id,label,sub_label\nS01,T001,gas,\n",
        encoding="utf-8",
    )
    corr_dir = tmp_path / "labels"
    corr_dir.mkdir()
    (corr_dir / "S01_corrections.csv").write_text(
        "session_id,trial_id,label,sub_label\nS01,T001,interference,ethanol\n",
        encoding="utf-8",
    )

    df = pd.read_csv(raw_csv, keep_default_na=False)
    corrected = apply_label_corrections(df, corr_dir)
    assert corrected.loc[0, "label"] == "interference"
    assert corrected.loc[0, "sub_label"] == "ethanol"
    # Raw CSV file untouched (FR-DC-08)
    assert "S01,T001,gas," in raw_csv.read_text(encoding="utf-8")


def test_episode_tracker_and_fixed_threshold_baseline():
    tracker = EpisodeTracker(end_non_alert_windows=3)
    t0 = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)

    assert tracker.step(SystemStatus.ALERT, t0) is True
    assert tracker.episodes_started == 1
    assert tracker.active is True

    # 2 non-ALERT windows do NOT end episode yet
    tracker.step(SystemStatus.NORMAL, t0 + timedelta(seconds=1))
    tracker.step(SystemStatus.NORMAL, t0 + timedelta(seconds=2))
    assert tracker.active is True

    # Re-entering ALERT keeps same episode
    assert tracker.step(SystemStatus.ALERT, t0 + timedelta(seconds=3)) is False
    assert tracker.episodes_started == 1

    # 3 consecutive non-ALERT windows end episode
    for s in range(4, 7):
        tracker.step(SystemStatus.NORMAL, t0 + timedelta(seconds=s))
    assert tracker.active is False

    # Fixed threshold triggers on K consecutive windows above threshold
    ft = FixedThresholdBaseline(gas_dev_threshold_pct=20.0, consecutive_windows=3)
    fw_high = FeatureWindow(
        is_complete=True, sample_count=10, clean_air_ref=400.0,
        g_mean=1400.0, g_std=5.0, g_max=1420.0, gas_dev_pct=24.4, gas_rate_pct_s=0.5,
    )
    assert ft.step(fw_high) == SystemStatus.NORMAL
    assert ft.step(fw_high) == SystemStatus.NORMAL
    assert ft.step(fw_high) == SystemStatus.ALERT


def test_training_reproducibility_zero_leakage_and_eval(tmp_path: Path):
    syn_dir = tmp_path / "syn"
    all_sessions = generate_synthetic_sessions(syn_dir, seed=42)
    # Keep 4 sessions for fast unit test
    for extra in all_sessions[4:]:
        extra.unlink()

    m_dir_1 = tmp_path / "models1"
    m_dir_2 = tmp_path / "models2"
    card1 = train_model(data_dir=syn_dir, model_dir=m_dir_1, version="v_test", seed=42, held_out_count=1)
    card2 = train_model(data_dir=syn_dir, model_dir=m_dir_2, version="v_test", seed=42, held_out_count=1)

    for model_name in card1["cv_comparison"]:
        assert card1["cv_comparison"][model_name]["cv_macro_f1"] == card2["cv_comparison"][model_name]["cv_macro_f1"]
        assert card1["cv_comparison"][model_name]["cv_hazard_recall"] == card2["cv_comparison"][model_name]["cv_hazard_recall"]
    assert card1["fixed_threshold_params"] == card2["fixed_threshold_params"]
    assert card1["held_out_sessions"] == card2["held_out_sessions"]
    assert set(card1["train_sessions"]).isdisjoint(set(card1["held_out_sessions"]))

    clf = MLClassifier.load(m_dir_1 / "model_v_test.joblib")
    fw = FeatureWindow(
        is_complete=True, sample_count=10, clean_air_ref=420.0,
        g_mean=1900.0, g_std=120.0, g_max=2200.0, gas_dev_pct=36.1, gas_rate_pct_s=3.5,
        t_mean=27.0, t_dev=0.05, temp_rate_c_min=0.2,
        h_mean=62.0, h_dev=0.1, hum_rate_rh_s=0.02,
    )
    pred = clf.predict(fw)
    assert sum(pred.model_scores.values()) == pytest.approx(1.0, abs=0.02)

    ml_only = MLOnlyBaseline(clf)
    status, _ = ml_only.step(fw)
    assert status in (SystemStatus.ALERT, SystemStatus.MONITORING, SystemStatus.NORMAL)

    out_dir = tmp_path / "eval_out"
    report = run_evaluation(
        data_dir=syn_dir,
        model_path=m_dir_1 / "model_v_test.joblib",
        out_dir=out_dir,
    )
    assert (out_dir / "evaluation_report.json").exists()
    assert (out_dir / "evaluation_report.md").exists()
    assert "ml_only" in report["configurations"]
    assert "fixed_threshold" in report["configurations"]
    assert len(report["configurations"]["ml_only"]["hazard_recall_ci95"]) == 2
    assert wilson_ci_95(0, 0) == (0.0, 0.0)


def test_curated_sample_csvs_pass_replay_validation():
    for sample_name in ("smoke_replay_sample.csv", "multi_event_demo.csv"):
        rows = validate_and_load_csv(Path("data/samples") / sample_name)
        assert len(rows) >= 40
