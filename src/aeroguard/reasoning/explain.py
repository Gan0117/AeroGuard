"""Faithful deterministic plain-language explanation generator and C6 verifier (FR-EX-01 to FR-EX-07)."""

from __future__ import annotations

import re
from typing import Optional

from aeroguard.backend.config_loader import FuzzyConfig
from aeroguard.schemas import FeatureWindow, FuzzyResult, PredictionResult, SystemStatus

FORBIDDEN_EXPLANATION_TERMS: tuple[str, ...] = (
    "g_raw",
    "gas_dev_pct",
    "gas_rate_pct_s",
    "hum_rate_rh_s",
    "temp_rate_c_min",
    "aps_band",
    "t_c",
    "h_rh",
    "ppm",
    "probability of danger",
)


def describe_measurements(window: FeatureWindow) -> tuple[str, dict[str, str]]:
    """Convert FeatureWindow metrics into plain-language phrases and direction tags."""
    if window.gas_dev_pct < 5.0:
        gas_level = "near the clean-air baseline"
        gas_level_tag = "low"
    elif window.gas_dev_pct < 25.0:
        gas_level = "slightly elevated above baseline"
        gas_level_tag = "moderate"
    else:
        gas_level = "strongly elevated above baseline"
        gas_level_tag = "high"

    if window.gas_rate_pct_s >= 0.5:
        gas_trend = "increased rapidly"
        gas_dir_tag = "rising_rapid"
    elif window.gas_rate_pct_s >= 0.1:
        gas_trend = "increased"
        gas_dir_tag = "rising"
    elif window.gas_rate_pct_s <= -0.1:
        gas_trend = "decreased"
        gas_dir_tag = "falling"
    else:
        gas_trend = "remained steady"
        gas_dir_tag = "steady"

    hr = window.hum_rate_rh_s if window.hum_rate_rh_s is not None else 0.0
    if hr >= 0.4:
        hum_trend = "rose rapidly"
        hum_dir_tag = "rising_rapid"
    elif hr >= 0.1:
        hum_trend = "rose"
        hum_dir_tag = "rising"
    elif hr <= -0.1:
        hum_trend = "dropped"
        hum_dir_tag = "falling"
    else:
        hum_trend = "remained stable"
        hum_dir_tag = "steady"

    tr = window.temp_rate_c_min if window.temp_rate_c_min is not None else 0.0
    if tr >= 1.0:
        temp_trend = "rose noticeably"
        temp_dir_tag = "rising"
    elif tr >= 0.3:
        temp_trend = "rose slightly"
        temp_dir_tag = "rising_slight"
    elif tr <= -0.3:
        temp_trend = "cooled"
        temp_dir_tag = "falling"
    else:
        temp_trend = "remained stable"
        temp_dir_tag = "steady"

    sentence = (
        f"Gas-sensor response is {gas_level} ({window.gas_dev_pct:.1f}% above baseline) and {gas_trend}, "
        f"while humidity {hum_trend} and temperature {temp_trend}."
    )
    tags = {
        "gas_level": gas_level_tag,
        "gas_dir": gas_dir_tag,
        "hum_dir": hum_dir_tag,
        "temp_dir": temp_dir_tag,
        "gas_trend_phrase": gas_trend,
        "hum_trend_phrase": hum_trend,
        "temp_trend_phrase": temp_trend,
    }
    return sentence, tags


def _recommended_action(status: SystemStatus) -> str:
    if status == SystemStatus.ALERT:
        return "Recommended action: investigate the area immediately and ventilate if safe to do so."
    if status == SystemStatus.REVIEW_REQUIRED:
        return "Recommended action: inspect the sensor surroundings and review the recent trend charts."
    if status == SystemStatus.MONITORING:
        return "Recommended action: no immediate intervention needed; the system will keep watching."
    if status == SystemStatus.FAULT:
        return "Recommended action: check the sensor wiring, power connection, and backend model or configuration before relying on readings."
    if status == SystemStatus.UNAVAILABLE:
        return "Recommended action: check the USB cable and verify the serial bridge is running."
    if status == SystemStatus.WARMING_UP:
        return "Recommended action: wait for the sensor warm-up period to finish."
    return "No action required."


def generate_explanation(
    *,
    status: SystemStatus,
    fuzzy_config: FuzzyConfig,
    window: Optional[FeatureWindow] = None,
    prediction: Optional[PredictionResult] = None,
    fuzzy: Optional[FuzzyResult] = None,
    override_applied: bool = False,
    override_threshold_pct: float = 60.0,
    health_cause: Optional[str] = None,
) -> str:
    """Generate a 100%-faithful plain-language explanation from logged inputs and fired rules."""
    if status in (SystemStatus.UNAVAILABLE, SystemStatus.FAULT, SystemStatus.WARMING_UP):
        cause = health_cause or f"System status is {status.value}."
        return f"{cause} {_recommended_action(status)}"

    if status == SystemStatus.NORMAL:
        return "Sensor readings remain near the clean-air baseline. No action required."

    parts: list[str] = []

    if window is not None:
        meas_sentence, _ = describe_measurements(window)
        parts.append(meas_sentence)
    else:
        parts.append("Insufficient complete sensor samples were available to evaluate the full window.")

    if override_applied:
        parts.append(
            f"Safety override triggered because the gas-sensor response exceeded "
            f"{override_threshold_pct:.0f}% of full scale."
        )
        if prediction is not None:
            score = prediction.model_scores.get(prediction.predicted_class.value, 0.0)
            parts.append(
                f"Separately, the classifier predicted a possible {prediction.predicted_class.value} "
                f"event (model score {score:.2f})."
            )
    elif prediction is not None:
        score = prediction.model_scores.get(prediction.predicted_class.value, 0.0)
        parts.append(
            f"The classifier predicted a possible {prediction.predicted_class.value} event "
            f"(model score {score:.2f})."
        )

    if fuzzy is not None:
        if fuzzy.fired_rules:
            rule_clauses: list[str] = []
            for rid in sorted(fuzzy.fired_rules.keys()):
                desc = fuzzy_config.rules[rid].description if rid in fuzzy_config.rules else ""
                strength = fuzzy.fired_rules[rid]
                if desc:
                    rule_clauses.append(f"{rid} (strength {strength:.2f}: {desc})")
                else:
                    rule_clauses.append(f"{rid} (strength {strength:.2f})")
            parts.append("Fired fuzzy rules: " + "; ".join(rule_clauses) + ".")
        else:
            parts.append("No fuzzy rule matched the current sensor pattern; manual review is required.")
        parts.append(
            f"Alert priority score is {fuzzy.aps:.1f} out of 100 ({fuzzy.aps_band} priority band)."
        )

    parts.append(_recommended_action(status))
    return " ".join(parts)


def verify_explanation_faithfulness(
    explanation: str,
    *,
    status: SystemStatus,
    fired_rules: dict[str, float],
    window: Optional[FeatureWindow] = None,
    override_applied: bool = False,
    predicted_class: Optional[str] = None,
) -> list[str]:
    """Automated C6 verifier: returns a list of faithfulness violations (empty means 100% faithful)."""
    violations: list[str] = []
    lower = explanation.lower()

    if not explanation.strip():
        violations.append("Explanation is empty.")
        return violations

    # NFR-U-02 & NFR-R-05: forbid internal variable names, ppm, and danger probability
    for term in FORBIDDEN_EXPLANATION_TERMS:
        if re.search(rf"\b{re.escape(term)}\b", lower):
            violations.append(f"Contains forbidden internal/misleading term: {term}")

    # FR-EX-03 & FR-EX-04: fired rule IDs in explanation must match logged fired_rules
    expected_ids = {rid for rid, val in fired_rules.items() if val > 0.0}
    mentioned_ids = set(re.findall(r"\b(R[1-6])\b", explanation))

    if status in (SystemStatus.MONITORING, SystemStatus.REVIEW_REQUIRED, SystemStatus.ALERT):
        missing = expected_ids - mentioned_ids
        extra = mentioned_ids - expected_ids
        if missing:
            violations.append(f"Missing fired rule ID(s): {sorted(missing)}")
        if extra:
            violations.append(f"Mentioned unfired rule ID(s): {sorted(extra)}")

        if window is not None and window.is_complete:
            _, tags = describe_measurements(window)
            if tags["gas_trend_phrase"] not in lower:
                violations.append(f"Missing gas direction phrase '{tags['gas_trend_phrase']}'")
            if f"humidity {tags['hum_trend_phrase']}" not in lower:
                violations.append(f"Missing humidity direction phrase '{tags['hum_trend_phrase']}'")
            if f"temperature {tags['temp_trend_phrase']}" not in lower:
                violations.append(f"Missing temperature direction phrase '{tags['temp_trend_phrase']}'")

    if override_applied:
        if "override" not in lower:
            violations.append("Override applied but explanation does not state override.")
        if predicted_class and predicted_class.lower() not in lower:
            violations.append(
                f"Override applied but separate classifier prediction '{predicted_class}' missing."
            )

    return violations
