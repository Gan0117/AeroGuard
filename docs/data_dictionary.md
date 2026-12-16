# AeroGuard — Feature & Data Dictionary (`FR-FE-08`)

This document defines the shared sliding-window features computed in [src/aeroguard/ml/features.py](../src/aeroguard/ml/features.py) and passed via `FeatureWindow` (`src/aeroguard/schemas.py`) to the ML classifier, fuzzy inference engine, baselines, and explanation generator.

---

## 1. Windowing & Clean-Air Reference Rules (`FR-FE-01`, `FR-FE-05`–`07`)

| Rule | Configuration Key (`config/system.yaml`) | Default | Behaviour |
| --- | --- | :---: | --- |
| **Window Length** | `window.window_seconds` | `10` s | Rolling lookback over `(t_now - window_seconds, t_now]`. |
| **Hop Interval** | `window.hop_seconds` | `1` s | Evaluation cadence (matches 1 Hz MQ-2 sampling). |
| **Completeness Gate** | `window.min_completeness` | `0.8` | Window is `is_complete = True` iff `sample_count >= ceil(10 * 0.8) = 8`. Incomplete windows can never produce `NORMAL` (`FR-DH-05`). |
| **Clean-Air Reference ($G_{\text{ref}}$)** | `clean_air_alpha` | `0.05` | Exponential moving average $G_{\text{ref}} \leftarrow (1-\alpha) G_{\text{ref}} + \alpha G$ updated **strictly while status is `NORMAL`**; frozen in all other states (`WARMING_UP`, `MONITORING`, `REVIEW_REQUIRED`, `ALERT`, `FAULT`, `UNAVAILABLE`). |

---

## 2. `FeatureWindow` Field Definitions

| Feature Name | Used By | Unit | Formula / Definition |
| --- | --- | --- | --- |
| `is_complete` | Pipeline, Decision | boolean | `sample_count >= ceil(window_seconds * min_completeness)` |
| `sample_count` | Diagnostics | samples | Number of accepted telemetry samples inside the active window |
| `clean_air_ref` | Features, UI | ADC counts | Current frozen or updated clean-air baseline $G_{\text{ref}}$ |
| `g_mean` | ML Classifier | ADC counts (`0–4095`) | Arithmetic mean $\bar{G}_W = \frac{1}{N}\sum_{i=1}^{N} G_i$ |
| `g_std` | ML Classifier | ADC counts | Population standard deviation $\sqrt{\frac{1}{N}\sum_{i=1}^{N}(G_i - \bar{G}_W)^2}$ |
| `g_max` | ML Classifier | ADC counts (`0–4095`) | Maximum raw MQ-2 reading $\max_{i} G_i$ in window |
| `gas_dev_pct` | ML, Fuzzy, Override, Baseline | % of ADC full scale (`0–100+`) | $\max\!\left(0,\; \frac{\bar{G}_W - G_{\text{ref}}}{4095} \times 100\right)$ |
| `gas_rate_pct_s` | ML, Fuzzy | % FS / s | $\frac{\text{OLS slope}(t, G)}{4095} \times 100$ |
| `t_mean` | ML Classifier | °C | Mean of non-null temperature samples in window |
| `t_dev` | ML Classifier | °C | Window-end minus window-start temperature $T_{\text{end}} - T_{\text{start}}$ |
| `temp_rate_c_min` | ML, Fuzzy | °C / min | $\text{OLS slope}(t, T) \times 60$ |
| `h_mean` | ML, Subgroup Eval | %RH | Mean of non-null humidity samples in window |
| `h_dev` | ML Classifier | %RH | Window-end minus window-start humidity $H_{\text{end}} - H_{\text{start}}$ |
| `hum_rate_rh_s` | ML, Fuzzy | %RH / s | $\text{OLS slope}(t, H)$ |

> **Units Note (`FR-ML-06`, `NFR-R-05`):** $G$ and `gas_dev_pct` measure raw MQ-2 ADC response relative to the clean-air reference, **not** calibrated gas concentration (`ppm`).
