"""Config-driven Mamdani fuzzy inference engine (FR-FZ-01 to FR-FZ-08)."""

from __future__ import annotations

from typing import Optional

import numpy as np
import skfuzzy as fuzz

from aeroguard.backend.config_loader import FuzzyConfig, MembershipFunctionSpec, UniverseSpec
from aeroguard.schemas import ApsBand, FeatureWindow, FuzzyResult


def _build_universe(spec: UniverseSpec) -> np.ndarray:
    # Include upper endpoint consistently with np.arange(min, max + step/2, step)
    return np.arange(spec.min, spec.max + spec.step * 0.5, spec.step, dtype=np.float64)


def _build_mf(universe: np.ndarray, spec: MembershipFunctionSpec) -> np.ndarray:
    if spec.type == "trapmf":
        if len(spec.params) != 4:
            raise ValueError(f"trapmf requires 4 parameters, got {spec.params}")
        return fuzz.trapmf(universe, spec.params)
    if spec.type == "trimf":
        if len(spec.params) != 3:
            raise ValueError(f"trimf requires 3 parameters, got {spec.params}")
        return fuzz.trimf(universe, spec.params)
    raise ValueError(f"Unsupported membership function type: {spec.type}")


class MamdaniFuzzyEngine:
    """Evaluates Mamdani fuzzy rules R1-R6 from config/fuzzy.yaml and reports firing strengths."""

    def __init__(self, config: FuzzyConfig) -> None:
        self._config = config
        self._universes: dict[str, np.ndarray] = {
            name: _build_universe(spec) for name, spec in config.universes.items()
        }
        self._mfs: dict[str, dict[str, np.ndarray]] = {}
        for var_name, terms in config.membership_functions.items():
            u = self._universes[var_name]
            self._mfs[var_name] = {
                term: _build_mf(u, mf_spec) for term, mf_spec in terms.items()
            }

    def _clamp(self, var_name: str, value: float) -> float:
        spec = self._config.universes[var_name]
        return float(max(spec.min, min(spec.max, value)))

    def _deg(self, var_name: str, term: str, value: float) -> float:
        u = self._universes[var_name]
        mf = self._mfs[var_name][term]
        return float(fuzz.interp_membership(u, mf, value))

    def aps_to_band(self, aps: float) -> ApsBand:
        if aps < self._config.aps_bands.low_max:
            return "low"
        if aps < self._config.aps_bands.moderate_max:
            return "moderate"
        return "high"

    def evaluate(
        self,
        gas_dev: float,
        gas_rate: float,
        hum_rate: float,
        temp_rate: float,
    ) -> FuzzyResult:
        """Compute Mamdani centroid APS (0-100), APS band, and per-rule firing strengths."""
        gd = self._clamp("gas_dev", gas_dev)
        gr = self._clamp("gas_rate", gas_rate)
        hr = self._clamp("hum_rate", hum_rate)
        tr = self._clamp("temp_rate", temp_rate)

        gd_low = self._deg("gas_dev", "low", gd)
        gd_mod = self._deg("gas_dev", "moderate", gd)
        gd_high = self._deg("gas_dev", "high", gd)

        gr_slow = self._deg("gas_rate", "slow", gr)
        gr_rapid = self._deg("gas_rate", "rapid", gr)

        hr_stable = self._deg("hum_rate", "stable", hr)
        hr_rapid = self._deg("hum_rate", "rapid", hr)

        tr_stable = self._deg("temp_rate", "stable", tr)
        tr_rising = self._deg("temp_rate", "rising", tr)

        # Rules R1-R6 matching Simulation/fuzzy_rule_simulation.py & config/fuzzy.yaml
        strengths: dict[str, float] = {
            "R1": min(gd_low, gr_slow, hr_stable),
            "R2": min(gd_low, hr_rapid, tr_stable),
            "R3": min(gr_rapid, max(gd_mod, gd_high), tr_stable),
            "R4": min(max(gd_mod, gd_high), tr_rising),
            "R5": min(gd_mod, gr_slow, tr_stable),
            "R6": gd_high,
        }

        aps_u = self._universes["aps"]
        aps_mfs = self._mfs["aps"]
        aggregated = np.zeros_like(aps_u, dtype=np.float64)

        for rid, strength in strengths.items():
            if strength <= 0.0:
                continue
            consequent_term = self._config.rules[rid].consequent
            clipped = np.fmin(strength, aps_mfs[consequent_term])
            aggregated = np.maximum(aggregated, clipped)

        if float(np.sum(aggregated)) <= 1e-12:
            aps_score = 0.0
        else:
            aps_score = float(fuzz.defuzz(aps_u, aggregated, "centroid"))

        aps_score = max(0.0, min(100.0, aps_score))
        fired = {
            rid: round(float(val), 4)
            for rid, val in strengths.items()
            if val > 1e-6
        }
        return FuzzyResult(
            aps=round(aps_score, 2),
            aps_band=self.aps_to_band(aps_score),
            fired_rules=fired,
        )

    def evaluate_window(self, window: FeatureWindow) -> FuzzyResult:
        """Evaluate a FeatureWindow directly."""
        return self.evaluate(
            gas_dev=window.gas_dev_pct,
            gas_rate=window.gas_rate_pct_s,
            hum_rate=window.hum_rate_rh_s if window.hum_rate_rh_s is not None else 0.0,
            temp_rate=window.temp_rate_c_min if window.temp_rate_c_min is not None else 0.0,
        )
