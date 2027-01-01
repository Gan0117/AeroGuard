"""Unit and boundary tests for Module 3: fuzzy.py, decision.py, and explain.py (Gate A4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from aeroguard.backend.config_loader import load_app_config
from aeroguard.reasoning.decision import DecisionEngine
from aeroguard.reasoning.explain import verify_explanation_faithfulness
from aeroguard.reasoning.fuzzy import MamdaniFuzzyEngine
from aeroguard.schemas import EventClass, FeatureWindow, HealthState, PredictionResult, SystemStatus


class _FixedClassifier:
    def __init__(self, cls: EventClass) -> None:
        self.cls = cls
        self.model_version = "unit-stub"

    def predict(self, _window: FeatureWindow) -> PredictionResult:
        scores = {c.value: (0.88 if c == self.cls else 0.04) for c in EventClass}
        return PredictionResult(predicted_class=self.cls, model_scores=scores, model_version=self.model_version)


def _win(
    *,
    gas_dev_pct: float = 2.0,
    gas_rate_pct_s: float = 0.05,
    hum_rate_rh_s: float = 0.05,
    temp_rate_c_min: float = 0.1,
    is_complete: bool = True,
) -> FeatureWindow:
    return FeatureWindow(
        is_complete=is_complete,
        sample_count=10 if is_complete else 4,
        clean_air_ref=400.0,
        g_mean=400.0 + gas_dev_pct * 40.95,
        g_std=5.0,
        g_max=400.0 + gas_dev_pct * 40.95,
        gas_dev_pct=gas_dev_pct,
        gas_rate_pct_s=gas_rate_pct_s,
        t_mean=27.0,
        t_dev=0.1,
        temp_rate_c_min=temp_rate_c_min,
        h_mean=60.0,
        h_dev=0.2,
        hum_rate_rh_s=hum_rate_rh_s,
    )


def test_fuzzy_aps_band_boundaries():
    cfg = load_app_config(Path("config"))
    engine = MamdaniFuzzyEngine(cfg.fuzzy)

    assert engine.aps_to_band(0.0) == "low"
    assert engine.aps_to_band(34.99) == "low"
    assert engine.aps_to_band(35.0) == "moderate"
    assert engine.aps_to_band(64.99) == "moderate"
    assert engine.aps_to_band(65.0) == "high"
    assert engine.aps_to_band(100.0) == "high"


def test_fuzzy_clamps_negative_and_extreme_inputs_while_window_keeps_signed_slopes():
    cfg = load_app_config(Path("config"))
    fuzzy = MamdaniFuzzyEngine(cfg.fuzzy)
    engine = DecisionEngine(cfg, fuzzy, _FixedClassifier(EventClass.NORMAL))  # type: ignore[arg-type]

    fw = _win(gas_dev_pct=2.0, gas_rate_pct_s=-3.5, hum_rate_rh_s=-1.2, temp_rate_c_min=-0.8)
    dec = engine.evaluate(health_state=HealthState(status="OK"), window=fw)
    assert dec.status == SystemStatus.NORMAL
    assert dec.feature_values is not None
    assert dec.feature_values["gas_rate_pct_s"] == -3.5
    assert dec.feature_values["hum_rate_rh_s"] == -1.2
    assert dec.feature_values["temp_rate_c_min"] == -0.8


def test_missing_model_fails_safe_to_fault_per_nfr_r01():
    cfg = load_app_config(Path("config"))
    engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), classifier=None)
    fw = _win(gas_dev_pct=2.0)

    for mode in ("hybrid", "ml_only"):
        dec = engine.evaluate(health_state=HealthState(status="OK"), window=fw, mode=mode)
        assert dec.status == SystemStatus.FAULT
        assert dec.fusion_cell == "missing_model"
        assert dec.health_cause is not None and "unavailable" in dec.health_cause.lower()
        assert verify_explanation_faithfulness(dec.explanation_text, status=dec.status, fired_rules=dec.fired_rules) == []


def test_no_rule_fired_routes_conservatively_to_review_required():
    """Unmatched input (low gas_dev + rapid gas_rate + stable hum_rate) must not return NORMAL."""
    cfg = load_app_config(Path("config"))
    fuzzy = MamdaniFuzzyEngine(cfg.fuzzy)
    fw = _win(gas_dev_pct=2.0, gas_rate_pct_s=4.0, hum_rate_rh_s=0.05, temp_rate_c_min=0.1)

    res = fuzzy.evaluate_window(fw)
    assert res.fired_rules == {}

    for mode in ("hybrid", "fuzzy_only"):
        engine = DecisionEngine(cfg, fuzzy, _FixedClassifier(EventClass.NORMAL))  # type: ignore[arg-type]
        dec = engine.evaluate(health_state=HealthState(status="OK"), window=fw, mode=mode)
        assert dec.status == SystemStatus.REVIEW_REQUIRED
        assert dec.fusion_cell == "no_rule_fired"
        assert "no fuzzy rule matched" in dec.explanation_text.lower()
        violations = verify_explanation_faithfulness(
            dec.explanation_text,
            status=dec.status,
            fired_rules=dec.fired_rules,
            window=fw,
            predicted_class=dec.predicted_class.value if dec.predicted_class else None,
        )
        assert violations == []


def test_safety_override_exact_60_percent_boundary():
    """FR-DR-03: > 60.0% FS triggers override; <= 60.0% FS follows 3x3 fusion."""
    cfg = load_app_config(Path("config"))
    engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), _FixedClassifier(EventClass.NORMAL))  # type: ignore[arg-type]
    ok = HealthState(status="OK")

    at_60 = engine.evaluate(health_state=ok, window=_win(gas_dev_pct=60.0, gas_rate_pct_s=2.0))
    assert at_60.override_applied is False
    assert at_60.status == SystemStatus.REVIEW_REQUIRED  # normal + high APS

    above_60 = engine.evaluate(health_state=ok, window=_win(gas_dev_pct=60.01, gas_rate_pct_s=2.0))
    assert above_60.override_applied is True
    assert above_60.status == SystemStatus.ALERT
    assert above_60.fusion_cell == "override"

    # Safety override still raises ALERT even if ML model artefact is missing
    no_model_engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), classifier=None)
    dec_nomodel = no_model_engine.evaluate(health_state=ok, window=_win(gas_dev_pct=65.0, gas_rate_pct_s=2.0))
    assert dec_nomodel.status == SystemStatus.ALERT
    assert dec_nomodel.override_applied is True
    assert verify_explanation_faithfulness(
        dec_nomodel.explanation_text,
        status=dec_nomodel.status,
        fired_rules=dec_nomodel.fired_rules,
        window=_win(gas_dev_pct=65.0, gas_rate_pct_s=2.0),
        override_applied=True,
    ) == []


def test_device_health_precedence_and_incomplete_window_never_normal():
    cfg = load_app_config(Path("config"))
    engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), _FixedClassifier(EventClass.GAS))  # type: ignore[arg-type]
    fw_high = _win(gas_dev_pct=75.0, gas_rate_pct_s=5.0)

    for hs, expected in (
        ("UNAVAILABLE", SystemStatus.UNAVAILABLE),
        ("FAULT", SystemStatus.FAULT),
        ("WARMING_UP", SystemStatus.WARMING_UP),
    ):
        dec = engine.evaluate(health_state=HealthState(status=hs, cause=f"{hs} active"), window=fw_high)
        assert dec.status == expected

    dec_inc = engine.evaluate(health_state=HealthState(status="OK"), window=_win(is_complete=False))
    assert dec_inc.status != SystemStatus.NORMAL


@pytest.mark.parametrize(
    "cls,gas_dev,gas_rate,expected",
    [
        (EventClass.NORMAL, 2.0, 0.05, SystemStatus.NORMAL),
        (EventClass.NORMAL, 25.0, 0.1, SystemStatus.REVIEW_REQUIRED),
        (EventClass.NORMAL, 50.0, 4.0, SystemStatus.REVIEW_REQUIRED),
        (EventClass.INTERFERENCE, 2.0, 0.05, SystemStatus.MONITORING),
        (EventClass.INTERFERENCE, 25.0, 0.1, SystemStatus.REVIEW_REQUIRED),
        (EventClass.INTERFERENCE, 50.0, 4.0, SystemStatus.REVIEW_REQUIRED),
        (EventClass.GAS, 2.0, 0.05, SystemStatus.REVIEW_REQUIRED),
        (EventClass.GAS, 25.0, 0.1, SystemStatus.ALERT),
        (EventClass.SMOKE, 50.0, 4.0, SystemStatus.ALERT),
    ],
)
def test_all_nine_hybrid_fusion_cells(cls: EventClass, gas_dev: float, gas_rate: float, expected: SystemStatus):
    cfg = load_app_config(Path("config"))
    engine = DecisionEngine(cfg, MamdaniFuzzyEngine(cfg.fuzzy), _FixedClassifier(cls))  # type: ignore[arg-type]
    dec = engine.evaluate(health_state=HealthState(status="OK"), window=_win(gas_dev_pct=gas_dev, gas_rate_pct_s=gas_rate))
    assert dec.status == expected


def test_c6_verifier_catches_forbidden_terms():
    violations = verify_explanation_faithfulness(
        "g_raw spiked to 500 ppm with high probability of danger.",
        status=SystemStatus.ALERT,
        fired_rules={"R3": 0.9},
    )
    assert len(violations) >= 4
