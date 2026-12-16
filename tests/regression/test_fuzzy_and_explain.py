"""Regression tests for Mamdani fuzzy inference (S1-S5) and C6 explanation faithfulness."""

from __future__ import annotations

from pathlib import Path

import pytest

from aeroguard.backend.config_loader import load_app_config
from aeroguard.ml.classifier import MLClassifier
from aeroguard.ml.features import load_dataset_windows
from aeroguard.ml.synthetic import generate_synthetic_sessions
from aeroguard.reasoning.decision import DecisionEngine
from aeroguard.reasoning.explain import verify_explanation_faithfulness
from aeroguard.reasoning.fuzzy import MamdaniFuzzyEngine
from aeroguard.schemas import FeatureWindow, HealthState, SystemStatus


@pytest.mark.parametrize(
    "sid,gas_dev,gas_rate,hum_rate,temp_rate,expected_aps,expected_band",
    [
        ("S1", 2.0, 0.05, 0.05, 0.1, 13.2, "low"),
        ("S2", 8.0, 0.30, 2.00, 0.3, 14.3, "low"),
        ("S3", 50.0, 4.00, 0.10, 0.2, 85.9, "high"),
        ("S4", 40.0, 1.50, 0.10, 3.5, 83.7, "high"),
        ("S5", 25.0, 0.10, 0.10, 0.2, 50.0, "moderate"),
    ],
)
def test_fuzzy_s1_to_s5_regression(
    sid: str,
    gas_dev: float,
    gas_rate: float,
    hum_rate: float,
    temp_rate: float,
    expected_aps: float,
    expected_band: str,
):
    """FR-FZ-08: Scenarios S1-S5 match baseline Simulation/fuzzy_rule_simulation_results.csv."""
    cfg = load_app_config(Path("config"))
    engine = MamdaniFuzzyEngine(cfg.fuzzy)

    res = engine.evaluate(gas_dev, gas_rate, hum_rate, temp_rate)
    assert res.aps_band == expected_band, f"{sid} expected {expected_band}, got {res.aps_band}"
    assert res.aps == pytest.approx(expected_aps, abs=0.5), f"{sid} APS mismatch: {res.aps}"
    assert len(res.fired_rules) >= 1


def test_c6_explanation_faithfulness_100_percent(tmp_path: Path):
    """C6 / FR-EX-04: 100% of logged hybrid & fuzzy decisions match fired rules and measurements."""
    cfg = load_app_config(Path("config"))
    fuzzy = MamdaniFuzzyEngine(cfg.fuzzy)
    clf = MLClassifier.load(Path("models/model_v0_synthetic.joblib"))
    decision_engine = DecisionEngine(cfg, fuzzy, clf)

    syn_dir = tmp_path / "syn"
    all_paths = generate_synthetic_sessions(syn_dir, seed=42)
    # Keep held-out sessions SYN_S07 & SYN_S08
    for p in all_paths:
        if p.stem not in ("SYN_S07", "SYN_S08"):
            p.unlink()

    df = load_dataset_windows(syn_dir)
    assert not df.empty

    ok_health = HealthState(status="OK")
    checked = 0
    for _, row in df.iterrows():
        fw = FeatureWindow(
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
        for mode in ("hybrid", "fuzzy_only"):
            dec = decision_engine.evaluate(health_state=ok_health, window=fw, mode=mode)
            violations = verify_explanation_faithfulness(
                dec.explanation_text,
                status=dec.status,
                fired_rules=dec.fired_rules,
                window=fw,
                override_applied=dec.override_applied,
                predicted_class=dec.predicted_class.value if dec.predicted_class else None,
            )
            assert violations == [], f"C6 violation ({mode}): {violations} | text={dec.explanation_text}"
            checked += 1

    assert checked >= 100
