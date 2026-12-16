"""Shared temporal feature extraction for live, replay, training, and evaluation (FR-FE-01 to FR-FE-08)."""

from __future__ import annotations

import math
from collections import deque
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

from aeroguard.schemas import FeatureWindow, SystemStatus

ADC_FULL_SCALE: float = 4095.0

FEATURE_COLUMNS: list[str] = [
    "g_mean",
    "g_std",
    "g_max",
    "gas_dev_pct",
    "gas_rate_pct_s",
    "t_mean",
    "t_dev",
    "temp_rate_c_min",
    "h_mean",
    "h_dev",
    "hum_rate_rh_s",
]


def linear_slope(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Ordinary least-squares slope dy/dx; returns 0.0 when underdetermined."""
    if len(xs) < 2 or len(xs) != len(ys):
        return 0.0
    x_arr = np.asarray(xs, dtype=np.float64)
    y_arr = np.asarray(ys, dtype=np.float64)
    x_mean = float(np.mean(x_arr))
    dx = x_arr - x_mean
    denom = float(np.dot(dx, dx))
    if denom <= 1e-12:
        return 0.0
    y_mean = float(np.mean(y_arr))
    return float(np.dot(dx, y_arr - y_mean) / denom)


class SlidingWindowFeatureExtractor:
    """Computes 10 s sliding-window features with a NORMAL-only clean-air reference (FR-FE-05, FR-FE-06)."""

    def __init__(
        self,
        window_seconds: int = 10,
        hop_seconds: int = 1,
        min_completeness: float = 0.8,
        clean_air_alpha: float = 0.05,
    ) -> None:
        self.window_seconds = window_seconds
        self.hop_seconds = hop_seconds
        self.min_completeness = min_completeness
        self.clean_air_alpha = clean_air_alpha

        self._samples: deque[tuple[float, int, Optional[float], Optional[float]]] = deque()
        self._clean_air_ref: Optional[float] = None
        self._last_timestamp_s: Optional[float] = None

    @property
    def clean_air_ref(self) -> Optional[float]:
        return self._clean_air_ref

    def reset_window(self) -> None:
        self._samples.clear()
        self._last_timestamp_s = None

    def initialize_clean_air_ref(self, value: float) -> None:
        self._clean_air_ref = float(value)

    def update_clean_air_ref(self, g_raw: float, status: SystemStatus) -> None:
        """Update clean_air_ref ONLY when status is NORMAL; freeze in all other states (FR-FE-05)."""
        if status != SystemStatus.NORMAL:
            return
        if self._clean_air_ref is None:
            self._clean_air_ref = float(g_raw)
        else:
            a = self.clean_air_alpha
            self._clean_air_ref = (1.0 - a) * self._clean_air_ref + a * float(g_raw)

    def _prune(self, ref_ts: float) -> None:
        cutoff = ref_ts - float(self.window_seconds)
        while self._samples and self._samples[0][0] <= cutoff:
            self._samples.popleft()

    def push(
        self,
        timestamp_s: float,
        g_raw: int,
        t_c: Optional[float],
        h_rh: Optional[float],
        status: Optional[SystemStatus] = None,
    ) -> None:
        """Append one sample and optionally update clean_air_ref if status is NORMAL."""
        ts = float(timestamp_s)
        self._samples.append((ts, int(g_raw), t_c, h_rh))
        self._last_timestamp_s = ts
        self._prune(ts)
        if status is not None:
            self.update_clean_air_ref(float(g_raw), status)

    def compute_window(self, now_s: Optional[float] = None) -> FeatureWindow:
        """Compute FeatureWindow over samples within the active window."""
        ref_t = float(now_s) if now_s is not None else self._last_timestamp_s
        if ref_t is not None:
            self._prune(ref_t)

        n = len(self._samples)
        min_required = int(math.ceil(self.window_seconds * self.min_completeness))
        is_complete = n >= min_required

        if n == 0:
            ref = self._clean_air_ref if self._clean_air_ref is not None else 0.0
            return FeatureWindow(
                is_complete=False,
                sample_count=0,
                clean_air_ref=ref,
                g_mean=0.0,
                g_std=0.0,
                g_max=0.0,
                gas_dev_pct=0.0,
                gas_rate_pct_s=0.0,
            )

        ts_list = [s[0] for s in self._samples]
        g_arr = np.asarray([s[1] for s in self._samples], dtype=np.float64)
        g_mean = float(np.mean(g_arr))
        g_std = float(np.std(g_arr, ddof=0))
        g_max = float(np.max(g_arr))

        ref = self._clean_air_ref if self._clean_air_ref is not None else g_mean
        gas_dev_pct = max(0.0, (g_mean - ref) / ADC_FULL_SCALE * 100.0)
        gas_rate_pct_s = linear_slope(ts_list, g_arr) / ADC_FULL_SCALE * 100.0

        t_pairs = [(s[0], float(s[2])) for s in self._samples if s[2] is not None]
        if t_pairs:
            t_ts = [p[0] for p in t_pairs]
            t_vals = [p[1] for p in t_pairs]
            t_mean: Optional[float] = float(np.mean(t_vals))
            t_dev: Optional[float] = float(t_vals[-1] - t_vals[0])
            temp_rate_c_min: Optional[float] = linear_slope(t_ts, t_vals) * 60.0
        else:
            t_mean = None
            t_dev = None
            temp_rate_c_min = None

        h_pairs = [(s[0], float(s[3])) for s in self._samples if s[3] is not None]
        if h_pairs:
            h_ts = [p[0] for p in h_pairs]
            h_vals = [p[1] for p in h_pairs]
            h_mean: Optional[float] = float(np.mean(h_vals))
            h_dev: Optional[float] = float(h_vals[-1] - h_vals[0])
            hum_rate_rh_s: Optional[float] = linear_slope(h_ts, h_vals)
        else:
            h_mean = None
            h_dev = None
            hum_rate_rh_s = None

        return FeatureWindow(
            is_complete=is_complete,
            sample_count=n,
            clean_air_ref=float(ref),
            g_mean=g_mean,
            g_std=g_std,
            g_max=g_max,
            gas_dev_pct=gas_dev_pct,
            gas_rate_pct_s=gas_rate_pct_s,
            t_mean=t_mean,
            t_dev=t_dev,
            temp_rate_c_min=temp_rate_c_min,
            h_mean=h_mean,
            h_dev=h_dev,
            hum_rate_rh_s=hum_rate_rh_s,
        )


def feature_window_to_vector(fw: FeatureWindow) -> list[float]:
    """Convert a complete FeatureWindow into the ordered feature vector for ML inference."""
    if not fw.is_complete:
        raise ValueError("Cannot convert incomplete FeatureWindow to ML vector.")
    if fw.t_mean is None or fw.t_dev is None or fw.temp_rate_c_min is None:
        raise ValueError("Temperature features are missing in FeatureWindow.")
    if fw.h_mean is None or fw.h_dev is None or fw.hum_rate_rh_s is None:
        raise ValueError("Humidity features are missing in FeatureWindow.")
    return [
        fw.g_mean,
        fw.g_std,
        fw.g_max,
        fw.gas_dev_pct,
        fw.gas_rate_pct_s,
        fw.t_mean,
        fw.t_dev,
        fw.temp_rate_c_min,
        fw.h_mean,
        fw.h_dev,
        fw.hum_rate_rh_s,
    ]


def apply_label_corrections(
    df: pd.DataFrame,
    corrections_dir: Optional[Path],
) -> pd.DataFrame:
    """Apply separate label-correction CSVs in memory without mutating raw CSVs (FR-DC-08)."""
    if corrections_dir is None or not Path(corrections_dir).exists():
        return df

    out = df.copy()
    for corr_file in sorted(Path(corrections_dir).glob("*.csv")):
        corr_df = pd.read_csv(corr_file, keep_default_na=False)
        required = {"session_id", "trial_id", "label"}
        if not required.issubset(set(corr_df.columns)):
            continue
        for _, crow in corr_df.iterrows():
            mask = (out["session_id"] == str(crow["session_id"])) & (
                out["trial_id"] == str(crow["trial_id"])
            )
            if mask.any():
                out.loc[mask, "label"] = str(crow["label"])
                if "sub_label" in corr_df.columns:
                    out.loc[mask, "sub_label"] = str(crow["sub_label"])
    return out


def extract_windows_from_csv(
    csv_path: Path,
    *,
    window_seconds: int = 10,
    hop_seconds: int = 1,
    min_completeness: float = 0.8,
    corrections_dir: Optional[Path] = None,
) -> pd.DataFrame:
    """Run the shared SlidingWindowFeatureExtractor over a Section 5.2 CSV file (FR-FE-06)."""
    df = pd.read_csv(csv_path, keep_default_na=False)
    df = apply_label_corrections(df, corrections_dir)

    if df.empty:
        return pd.DataFrame()

    timestamps = pd.to_datetime(df["received_at_utc"], utc=True)
    t0 = timestamps.iloc[0]
    rel_seconds = (timestamps - t0).dt.total_seconds().tolist()

    # Map trial_id -> earliest stimulus_onset_utc if marked
    trial_onset_map: dict[str, str] = {}
    for idx, row in df.iterrows():
        tid = str(row.get("trial_id", "")).strip()
        onset_raw = str(row.get("stimulus_onset", "")).strip().lower()
        if tid and onset_raw in ("true", "1", "yes") and tid not in trial_onset_map:
            trial_onset_map[tid] = str(row["received_at_utc"])

    extractor = SlidingWindowFeatureExtractor(
        window_seconds=window_seconds,
        hop_seconds=hop_seconds,
        min_completeness=min_completeness,
    )

    rows_out: list[dict] = []
    last_emit_s: Optional[float] = None

    for idx, row in df.iterrows():
        ts_s = float(rel_seconds[idx])
        lbl = str(row["label"]).strip()
        sub_lbl = str(row.get("sub_label", "")).strip()
        trial_id = str(row.get("trial_id", "")).strip()
        session_id = str(row["session_id"]).strip()

        dht_raw = str(row["dht_ok"]).strip().lower()
        dht_ok = dht_raw in ("true", "1", "yes")
        t_c = float(row["t_c"]) if dht_ok and str(row["t_c"]).strip() != "" else None
        h_rh = float(row["h_rh"]) if dht_ok and str(row["h_rh"]).strip() != "" else None

        # Only update clean_air_ref in clean-air steady conditions (recovery / normal)
        if lbl in ("normal", "recovery"):
            row_status = SystemStatus.NORMAL
        elif lbl == "warmup":
            row_status = SystemStatus.WARMING_UP
        elif lbl == "interference":
            row_status = SystemStatus.MONITORING
        else:
            row_status = SystemStatus.ALERT

        extractor.push(
            timestamp_s=ts_s,
            g_raw=int(row["g_raw"]),
            t_c=t_c,
            h_rh=h_rh,
            status=row_status,
        )

        if lbl not in ("normal", "interference", "gas", "smoke"):
            continue

        if last_emit_s is not None and (ts_s - last_emit_s) < (hop_seconds - 1e-6):
            continue

        fw = extractor.compute_window(now_s=ts_s)
        if not fw.is_complete or fw.t_mean is None or fw.h_mean is None:
            continue

        last_emit_s = ts_s
        rows_out.append(
            {
                "session_id": session_id,
                "trial_id": trial_id,
                "label": lbl,
                "sub_label": sub_lbl,
                "window_end_utc": str(row["received_at_utc"]),
                "stimulus_onset_utc": trial_onset_map.get(trial_id, ""),
                "sample_count": fw.sample_count,
                "clean_air_ref": fw.clean_air_ref,
                "g_mean": fw.g_mean,
                "g_std": fw.g_std,
                "g_max": fw.g_max,
                "gas_dev_pct": fw.gas_dev_pct,
                "gas_rate_pct_s": fw.gas_rate_pct_s,
                "t_mean": fw.t_mean,
                "t_dev": fw.t_dev,
                "temp_rate_c_min": fw.temp_rate_c_min,
                "h_mean": fw.h_mean,
                "h_dev": fw.h_dev,
                "hum_rate_rh_s": fw.hum_rate_rh_s,
            }
        )

    return pd.DataFrame(rows_out)


def load_dataset_windows(
    data_dir: Path,
    *,
    window_seconds: int = 10,
    hop_seconds: int = 1,
    min_completeness: float = 0.8,
    corrections_dir: Optional[Path] = None,
) -> pd.DataFrame:
    """Load and extract sliding-window features from all CSV files in data_dir."""
    frames: list[pd.DataFrame] = []
    for csv_path in sorted(Path(data_dir).glob("*.csv")):
        part = extract_windows_from_csv(
            csv_path,
            window_seconds=window_seconds,
            hop_seconds=hop_seconds,
            min_completeness=min_completeness,
            corrections_dir=corrections_dir,
        )
        if not part.empty:
            frames.append(part)

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)
